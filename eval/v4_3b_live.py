"""Run the gated v4.3b public-only matrix with deterministic provider settings."""

import argparse
import asyncio
import json
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from eval import phase4, qa_live, v4_3_live as previous
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.qa_v3_3_1 import DEEPSEEK_HOST
from eval.v3_3_replay import case_scope
from eval.v4_0a_shadow import CONTEXT_WINDOW, OUTPUT_TOKENS
from eval.v4_0d_live import judge_answer, run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_2_live import CheckedTransport, DEEPSEEK_FRAMING_MARGIN
from eval.v4_holdout_manifest import file_hash
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics


LIMIT = 150_000
OUTPUT = Path("eval/v4_3b_results.json")
STATE = Path("data/benchmarks/v4_3b_live_state")
PREVIOUS = Path("eval/v4_3_results.json")
STAGE1_GATES = {"pg_regression", "offline_fixtures", "shadow_recall_safety_latency", "focus_protection_no_cost"}
ORDER = tuple(previous.PUBLIC_COUNTS)
FOCUS = {**previous.FOCUS, "0862e8bf_abs": (), "conv-26:4": (), "conv-26:7": (), "conv-26:14": (),
         "conv-41:8": (), "conv-41:63": (), "conv-41:88": ()}


class DeterministicTransport(CheckedTransport):
    async def handle_async_request(self, request):
        if request.url.host == DEEPSEEK_HOST:
            payload = json.loads(await request.aread())
            temperature = payload.get("temperature")
            if type(temperature) not in (int, float) or temperature != 0:
                raise ValueError("The public Chat and Judge wire requests must explicitly use temperature zero")
        return await super().handle_async_request(request)


class PublicBudget(previous.MatrixBudget):
    def _apply(self, row):
        super()._apply(row)
        if self.charged > LIMIT:
            self.stop_reason = "DeepSeek reported usage beyond the v4.3b hard budget"

    def admit(self, stage, route, reserve):
        self.check()
        if stage not in ORDER or route == "consolidation":
            raise RuntimeError("v4.3b permits only the three read-only public suites and no consolidation")
        framing = DEEPSEEK_FRAMING_MARGIN if reserve else 0
        if self.charged + reserve + framing > LIMIT:
            self._append({"stop": "DeepSeek budget cannot reserve the next request under the 150,000-token cap"})
            self.check()
        # The existing matrix admission applies the framing reserve once and journals it before sending.
        return super().admit(stage, route, reserve)

    def snapshot(self, stage=None):
        return {**super().snapshot(stage), "limit": LIMIT}

    def transport(self, stage, *, judge=False, inner=None):
        return DeterministicTransport(self, stage, judge, inner or httpx.AsyncHTTPTransport())


def stage1_digest(document):
    stage = document.get("stage1", {})
    gates = stage.get("gates", {})
    requests = stage.get("provider_requests")
    if set(gates) != STAGE1_GATES or set(gates.values()) != {"PASS"} or type(requests) is not int or requests != 0:
        raise ValueError(f"Stage 2 requires the four offline gates to pass with zero provider requests: {gates}")
    return phase4.identifier(json.dumps(stage, sort_keys=True))


def older_matrix(settings, cohorts, archived):
    record = previous.read(PREVIOUS)
    stage2 = record["stage2"]
    judge = stage2["judge"]
    if (judge["revision"], judge["temperature"], judge["model"]) != (phase4.JUDGE_REVISION, 0, settings.consolidation.model):
        raise ValueError("The v4.3 judge is incompatible with the frozen paired protocol")
    if (stage2.get("arm3"), stage2.get("arm4"), stage2.get("complete"), stage2.get("completed")) != (True, True, True, 65):
        raise ValueError("The v4.3 comparison requires the complete, jointly enabled 65-case matrix")
    if record.get("stage3", {}).get("gates", {}).get("G2") != "PASS":
        raise ValueError("The frozen v4.3 QA verdict does not qualify for reuse")
    inherited = {}
    for name, (_, expected, critical) in previous.QA.items():
        prior = stage2["stages"][name]
        states = {row["id"]: row["status"] for row in prior["cases"]}
        if (not prior["complete"] or prior["passed"] != len(expected) or tuple(states) != expected
                or len(prior["cases"]) != len(expected) or set(states.values()) != {"PASS"}):
            raise ValueError(f"The frozen v4.3 QA receipt differs for {name}")
        inherited[name] = {"complete": True, "passed": prior["passed"], "expected": len(expected),
                           "case_status": states, "critical_cases": {key: states[key] for key in critical}}
    for name in ORDER:
        if not stage2["stages"][name]["complete"]:
            raise ValueError(f"The frozen v4.3 cohort is incomplete for {name}")
        previous.add_frozen(archived, "v4_3", stage2["stages"][name]["cases"], cohorts[name], variant="arm3_4")
    return {"source": PREVIOUS.as_posix(), "source_sha256": file_hash(PREVIOUS), "provider_requests": 0,
            "prior_gate_result": "PASS", "suites": inherited}


def preflight(document):
    digest = stage1_digest(document)
    setup = Settings.from_env()
    validate_origin(setup)
    if any(route.thinking != "disabled" for route in (setup.chat, setup.consolidation)):
        raise ValueError("Both bounded DeepSeek routes must explicitly disable thinking")
    cohorts, archived, frozen_paths, holdout_hash = previous.freeze_cohorts(setup)
    inherited_qa = older_matrix(setup, cohorts, archived)
    caches = previous.validate_caches(cohorts)
    signature = phase4.identifier(json.dumps({
        "revision": "v4.3b-live.1", "stage1": digest, "limit": LIMIT, "holdout_manifest": holdout_hash,
        "caches": caches, "frozen": [file_hash(path) for path in (*frozen_paths, PREVIOUS)],
        "questions": {suite: [q.ref for q in rows] for suite, rows in cohorts.items()}, "qa": inherited_qa,
        "routes": [[row.base_url, row.model, row.thinking] for row in
                   (setup.chat, setup.consolidation, setup.embedding, setup.rerank)],
        "windows": [CONTEXT_WINDOW, OUTPUT_TOKENS], "retrieval_limit": setup.retrieval_limit,
        "token_encoding": setup.token_encoding, "chat_temperature": 0.0, "judge_temperature": 0.0,
    }, sort_keys=True))
    return setup, cohorts, archived, inherited_qa, caches, holdout_hash, digest, signature


async def audited_case(agent, question, corpus, metrics):
    history = []
    original = agent._tool

    async def observe(scope, user, call, profile, active_slots):
        result, evidence = await original(scope, user, call, profile, active_slots)
        if call.name == "get_task_history":
            try:
                arguments = json.loads(call.arguments) if isinstance(call.arguments, str) else call.arguments
            except ValueError:
                arguments = None
            history.append({"tool_call_id": call.id, "slot_key": arguments.get("slot_key") if isinstance(arguments, dict) else None,
                            "memories": len(result.get("memories", [])), "preferences": len(result.get("preferences", [])),
                            "sources": len(result.get("sources", [])), "error": result.get("error")})
        return result, evidence

    with patch.object(agent, "_tool", observe):
        result = await previous.measured_case(agent, question, corpus, metrics)
    requested = result["tool_calls"].count("get_task_history")
    executed = len(history)
    if not 0 <= executed <= min(1, requested):
        raise RuntimeError(f"Unbounded task-history tool execution for {question.ref}")
    result.update({"get_task_history_requested": requested, "get_task_history_executed": executed,
                   "get_task_history_blocked": requested - executed, "task_history_results": history})
    return result


def compact_archived(row):
    compact = previous.archived_fields(row)
    for key in ("search_turns_requested", "search_turns_blocked", "executed_search_tools", "assembly_quotas",
                "assembly_layer_tokens", "truncated_source_ids", "pre_rerank_source_ids_at_32",
                "get_task_history_requested", "get_task_history_executed", "get_task_history_blocked", "task_history_results"):
        if key in row:
            compact[key] = row[key]
    if "tool_calls" in row and "get_task_history_requested" not in compact:
        compact["get_task_history_requested"] = row["tool_calls"].count("get_task_history")
    return compact


async def run_corpus(stage, questions, settings, budget, saved, answers, judges, archived, errors):
    first = questions[0]
    path = previous.corpus_path(first)
    with TemporaryDirectory(prefix="memweave-v43b-public-") as directory:
        copy = Path(directory) / "corpus"
        await asyncio.to_thread(phase4.copy_cached_corpus, path.parent, copy, path.name, "qdrant", previous.corpus_derivatives(first))
        benchmark = previous.public_settings(settings, copy)
        metrics = ProviderMetrics()
        counter = TokenCounter(benchmark.token_encoding, calibrated=True)
        async with httpx.AsyncClient(transport=budget.transport(stage), timeout=90) as client, httpx.AsyncClient(
            transport=budget.transport(stage, judge=True), timeout=60,
        ) as judge_client:
            chat = OpenAIChat(client, settings.chat, metrics, temperature=0.0)
            embedding = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
            reranker = OpenAIReranker(client, settings.rerank, metrics, retry_transient=False)
            judge = OpenAIConsolidation(judge_client, settings.consolidation, counter, retry_transient=False)
            app = create_app(benchmark, llm=chat, embedding=embedding, reranker=reranker, provider_metrics=metrics,
                             start_worker=False, allow_explicit_writes=False)
            scope = case_scope(first)
            async with app.router.lifespan_context(app):
                memory = app.state.memory
                if not memory.enable_entity_graph or not memory.enable_temporal_index:
                    raise RuntimeError("Both live retrieval channels must be enabled")
                corpus = await phase4.replay(first, scope, memory.repo, counter, reuse=True, enqueue_consolidation=False)
                raw_vectors = await asyncio.to_thread(memory.vectors.get_turn_vectors, scope, list(corpus))
                if raw_vectors.keys() != corpus.keys():
                    raise RuntimeError(f"The frozen raw-turn vector index is incomplete for {first.corpus}")
                del raw_vectors
                graph = await memory.backfill_entity_graph(scope)
                temporal = await memory.backfill_temporal_index(scope)
                if not graph["edges"] or not temporal["inserted_spans"]:
                    raise RuntimeError(f"Local four-route backfill did not cover {first.corpus}")
                backfill = {"graph": graph, "temporal": temporal,
                            "historical_consolidation_tokens": memory.repo.job_usage().total_tokens}
                for question in questions:
                    if question.ref in saved.cases:
                        continue
                    try:
                        budget.check()
                        if question.ref not in answers.cases:
                            row = await audited_case(app.state.chat, question, corpus, metrics)
                            answers.save({"question_id": question.ref, "result": row})
                        row = answers.cases[question.ref]["result"].copy()
                        await judge_answer(judge, judges, question, row)
                        saved.save({"question_id": question.ref, "corpus_id": question.corpus, "question": question.text,
                                    "answer": question.answer, "task": question.task, "evidence_ids": list(question.evidence),
                                    "evidence_unit": question.evidence_unit, "backfill": backfill,
                                    "results": {"arm3_4": row, **{key: compact_archived(old) for key, old in archived[question.ref].items()}}})
                        print(f"{stage}: {question.ref} | {budget.charged:,}/{LIMIT:,} DeepSeek tokens committed", flush=True)
                    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                        errors.append({"question_id": question.ref, "reason": previous.safe_error(exc)})


def focus_evidence(case, frozen):
    refs = FOCUS[case["question_id"]] or tuple(case["evidence_ids"])
    live = case["results"]["arm3_4"]

    def diagnostics(row):
        return {**compact_archived(row), "trace": [event for event in row.get("evidence_trace", []) if event.get("source_id") in refs]}

    return {"evidence_source_ids": list(refs), "current": {**diagnostics(live),
            "source_injected": [ref for ref in refs if ref in live["injected_source_ids"]],
            "source_truncated": [ref for ref in refs if ref in live["truncated_source_ids"]]},
            "frozen": {key: diagnostics(row) for key, row in frozen[case["question_id"]].items()}}


async def public_stage(stage, selected, settings, budget, signature, archived):
    saved = CaseCheckpoint(STATE / f"{stage}.jsonl", signature)
    answers = CaseCheckpoint(STATE / f"{stage}.answers.jsonl", signature)
    judges = CaseCheckpoint(STATE / "judgments.jsonl", signature)
    by_corpus = defaultdict(list)
    for q in selected:
        by_corpus[q.corpus].append(q)
    errors = []
    for corpus, questions in by_corpus.items():
        if all(q.ref in saved.cases for q in questions):
            continue
        try:
            budget.check()
            await run_corpus(stage, questions, settings, budget, saved, answers, judges, archived, errors)
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            errors.append({"corpus_id": corpus, "reason": budget.stop_reason or previous.safe_error(exc)})
            if budget.stop_reason:
                break
    ids = [q.ref for q in selected]
    cases = [saved.cases[ref] for ref in ids if ref in saved.cases]
    controls = list(dict.fromkeys(key for ref in ids for key in archived[ref]))
    return {"expected_ids": ids, "expected": len(ids), "completed": len(cases), "complete": len(cases) == len(ids) and not errors,
            "cases": cases, "errors": errors, "unpaired_answer_ids": [ref for ref in ids if ref in answers.cases and ref not in saved.cases],
            "summary": previous.summarize([case["results"]["arm3_4"] for case in cases]),
            "frozen_summaries": {key: previous.summarize([archived[ref][key] for ref in ids if key in archived[ref]]) for key in controls},
            "pairings": {key: previous.paired(cases, key) for key in controls},
            "focused_evidence": {case["question_id"]: focus_evidence(case, archived) for case in cases if case["question_id"] in FOCUS},
            "historical_consolidation_tokens_by_corpus": {case["corpus_id"]: case["backfill"]["historical_consolidation_tokens"]
                                                          for case in cases},
            "bill": budget.snapshot(stage)}


def settle_report(result, budget):
    stages = result["stages"]
    bill = budget.snapshot()
    deepseek = sum(bill["routes"][key]["reported_tokens"] for key in ("chat", "judge", "consolidation"))
    receipt_complete = (len(budget.finished) == len(budget.started) and all(row["tokens"] is not None for row in budget.finished.values()))
    complete = all(stages.get(stage, {}).get("complete") for stage in ORDER)
    result.update({"status": "complete" if complete else "partial", "complete": complete,
                   "completed": sum(row["completed"] for row in stages.values()), "expected": sum(previous.PUBLIC_COUNTS.values()),
                   "deepseek_reported_tokens": deepseek, "all_requests_receipted": receipt_complete,
                   "public_consolidation_requests": bill["routes"]["consolidation"]["requests"],
                   "real_qa_provider_requests": sum(row["stage"] not in ORDER for row in budget.started.values()), "bill": bill})


async def execute(prepared):
    setup, cohorts, archived, inherited, caches, holdout, digest, signature = prepared

    def document():
        source = previous.read(OUTPUT)
        if stage1_digest(source) != digest:
            raise ValueError("Stage 1 evidence changed after the Stage 2 preflight")
        return source

    document()
    STATE.mkdir(exist_ok=True)
    with run_lock(STATE / "lock"):
        ledger = STATE / "provider_ledger.jsonl"
        stamp = STATE / "signature"
        if stamp.exists():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("The persisted live matrix does not match these inputs")
        elif ledger.exists():
            raise ValueError("The existing live ledger has no corresponding signature")
        else:
            stamp.write_text(signature, encoding="utf-8")
        source = document()
        outcome = source.get("stage2") or {}
        if outcome.get("signature", signature) != signature:
            raise ValueError("The existing Stage 2 report does not match these inputs")
        outcome.update(signature=signature, holdout_manifest_sha256=holdout, authority_caches=caches,
                       arm3=True, arm4=True, chat_temperature=0.0, provider_ledger=ledger.as_posix(),
                       judge={"revision": phase4.JUDGE_REVISION, "model": setup.consolidation.model, "temperature": 0.0},
                       inherited_qa=inherited)
        stages = outcome.setdefault("stages", {})
        budget = PublicBudget(ledger, setup)
        for stage in ORDER:
            document()
            if stages.get(stage, {}).get("complete"):
                continue
            stages[stage] = await public_stage(stage, cohorts[stage], setup, budget, signature, archived)
            settle_report(outcome, budget)
            qa_live.write_report(OUTPUT, {**document(), "stage2": outcome})
            report = stages[stage]
            print(f"{stage}: {report['completed']}/{report['expected']} | {budget.charged:,}/{LIMIT:,}", flush=True)
        return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Send the 41 public questions after verified offline PASS results")
    options = parser.parse_args()
    try:
        prepared = preflight(previous.read(OUTPUT))
        if options.execute:
            return int(not asyncio.run(execute(prepared))["complete"])
        _, cohorts, _, inherited, caches, _, _, _ = prepared
        print(json.dumps({"questions": {stage: [q.ref for q in bundle] for stage, bundle in cohorts.items()},
                          "inherited_qa": inherited, "cache_count": len(caches), "limit": LIMIT,
                          "chat_temperature": 0.0, "judge_temperature": 0.0}, ensure_ascii=False))
        return 0
    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"Stage 2 blocked: {previous.safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
