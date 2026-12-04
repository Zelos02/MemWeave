"""Run the gate-checked v4.0d live comparisons with one DeepSeek budget."""

import argparse
import asyncio
import json
import os
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from eval import phase4, qa_cross_domain, qa_live
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.phase1 import percentiles, similarity
from eval.phase4_diagnose import cached_repository
from eval.qa_v3_3_1 import DEEPSEEK_HOST
from eval.v3_3_replay import authority_path, case_scope
from eval.v4_0a_shadow import CONTEXT_WINDOW, OUTPUT_TOKENS, read_inputs
from eval.v4_0d_budget import Budget, TOKEN_LIMIT
from eval.v4_holdout_manifest import file_hash
from memweave.agent.chat import ChatAgent
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.memory import MemoryService
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics

DATA = Path("data/benchmarks")
EVAL = Path("eval")
STATE = DATA / "v4_0d_live_state"
NEW_CACHE = DATA / "replay-cache-locomo-conv41"
OUTPUT = EVAL / "v4_0d_live_results.json"
SHADOW = EVAL / "v4_0d_shadow_results.json"
STAGE_NAMES = ("old-locomo", "old-longmemeval", "conv-41", "qa_cross_domain", "qa_live")
GATE_NAMES = {"1_old_channel_limit_rescue_and_no_net_loss", "2_unseen_nonnegative_and_at_least_one_gain",
              "3_ppr_latency_and_authority", "4_real_pg_and_offline_regressions"}
ARMS = ("arm3_on", "arm3_off", "naive_rag")
MEASURES = ("pre_rerank_recall_at_20", "primary_recall_at_5", "paired_recall_at_5", "naive_rag_recall_at_m",
            "injection_hit_rate")
FOCUS_SOURCES = {"conv-26:1": "D1:12", "0a995998": "answer_afa9873b_2:11"}


def preflight():
    gates = json.loads(SHADOW.read_text(encoding="utf-8"))["shadow_gates"]
    if set(gates) != GATE_NAMES or set(gates.values()) != {"PASS"}:
        raise ValueError(f"Live stage requires four PASS results. Recorded gates: {gates}")
    setup = Settings.from_env()
    if setup.mode != "openai" or setup.local_followup or setup.allow_explicit_writes:
        raise ValueError("Live evaluation requires provider mode, standard retrieval and read-only foreground tools")
    for name in ("chat", "consolidation", "embedding", "rerank"):
        route = getattr(setup, name)
        route.require(name.upper())
        origin = urlsplit(route.base_url)
        if origin.scheme != "https" or not origin.hostname:
            raise ValueError(f"Invalid {name} HTTPS provider origin")
        if name in ("chat", "consolidation") and origin.hostname != DEEPSEEK_HOST:
            raise ValueError(f"Invalid {name} DeepSeek origin")
    if setup.rerank.model.lower() != "qwen3-rerank":
        raise ValueError("The configured reranker is not qwen3-rerank")

    questions, groups, archive, manifest = read_inputs(DATA, EVAL)
    old = [questions[ref] for ref in groups["old_regression"]]
    conv41 = [questions[ref] for ref in groups["locomo_holdout"] if questions[ref].corpus == "conv-41"]
    if len(conv41) != 15:
        raise ValueError("The frozen holdout must contain 15 conv-41 questions")
    missing = [q.ref for q in old if not isinstance(archive[q.ref]["results"]["MemWeave"].get("hypothesis"), str)
               or not archive[q.ref]["results"]["MemWeave"]["hypothesis"].strip()]
    if missing:
        raise ValueError(f"Frozen answers missing from the paired Judge denominator: {missing}")
    checked = set()
    for q in old:
        authority = authority_path(DATA, q)
        if authority in checked:
            continue
        checked.add(authority)
        with cached_repository(authority) as repo:
            repo.initialize()
            try:
                counts = repo.job_counts()
            finally:
                repo.close()
        if not counts["done"] or any(counts[key] for key in ("running", "pending", "failed")):
            raise ValueError(f"The frozen replay is incomplete for {q.corpus}")
        if q.benchmark == "longmemeval":
            derived = DATA / "replay-cache-longmemeval-v3" / authority.parent.name
            if file_hash(authority) != file_hash(derived / authority.name):
                raise ValueError(f"The derived raw-turn index differs from the frozen replay for {q.corpus}")
        else:
            derived = authority.parent
        if not (derived / "qdrant" / "turns").is_dir():
            raise ValueError(f"The derived raw-turn index is missing for {q.corpus}")
    decomposition_path = EVAL / "v3_3_baseline_decomposition.json"
    decomposition = json.loads(decomposition_path.read_text(encoding="utf-8"))
    frozen_m = {row["question_id"]: row for group in decomposition["datasets"].values() for row in group["cases"]}
    if set(frozen_m) != set(archive):
        raise ValueError("The frozen equal-count recall report differs from the v3.2 questions")
    signature = phase4.identifier(json.dumps({
        "version": "v4.0d.live.1", "shadow": file_hash(SHADOW), "manifest": manifest,
        "frozen": [file_hash(EVAL / f"phase4_{name}_live_v3_2.json") for name in ("locomo", "longmemeval")],
        "frozen_m": file_hash(decomposition_path),
        "questions": [q.ref for q in [*old, *conv41]], "judge": [phase4.JUDGE_REVISION, 0],
        "routes": [[name, route.base_url, route.model, route.thinking] for name, route in (
            ("chat", setup.chat), ("consolidation", setup.consolidation), ("embedding", setup.embedding),
            ("rerank", setup.rerank),
        )],
        "bandwidth": [CONTEXT_WINDOW, OUTPUT_TOKENS, setup.token_encoding, setup.retrieval_limit, setup.max_tokens,
                      setup.output_tokens, setup.recent_turns], "budget": TOKEN_LIMIT,
    }, sort_keys=True))
    return setup, old, conv41, archive, frozen_m, manifest, signature


@contextmanager
def run_lock(path):
    with path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


async def memweave_case(agent, q, corpus, metrics, graph_enabled):
    offset = len(metrics.calls["chat"])
    rerank_offset = len(metrics.calls["rerank"])
    done = None
    async for event, payload in agent.events(
        case_scope(q), phase4.answer_prompt(q), read_only=True, persist_turn=False,
        retrieval_query=q.text, collect_evidence_trace=True,
    ):
        if event == "done":
            done = payload
        if event == "error":
            raise RuntimeError(f"MemWeave chat failed for {q.ref}")
    if done is None:
        raise RuntimeError(f"MemWeave chat did not complete for {q.ref}")
    telemetry = done["telemetry"]
    trace = telemetry.evidence_trace or []
    if graph_enabled and any(item.drop_reason == "entity_graph_unavailable" for item in trace):
        raise RuntimeError(f"The entity graph fell back for {q.ref}")
    reranks = metrics.calls["rerank"][rerank_offset:]
    if reranks and not any(call["successful"] for call in reranks):
        raise RuntimeError(f"The provider reranker fell back for {q.ref}")
    pre = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
    top = telemetry.candidates[:5]
    if len(pre) > 1 and not any(item.rerank_score is not None for item in top):
        raise RuntimeError(f"The ranked candidates carry no provider scores for {q.ref}")
    primary = [item.turn_id for item in top]
    paired = list(dict.fromkeys(key for item in top for key in (item.turn_id, item.paired_turn_id) if key in corpus))
    injected = [item.turn_id for item in telemetry.injected]
    row = {
        "hypothesis": done["assistant_turn"].content,
        "pre_rerank_recall_at_20": phase4.recall(q, corpus, [item.turn_id for item in pre]),
        "primary_recall_at_5": phase4.recall(q, corpus, primary),
        "paired_recall_at_5": phase4.recall(q, corpus, paired),
        "injection_hit_rate": phase4.recall(q, corpus, injected),
        "pre_rerank_source_ids": phase4.source_units(q, corpus, [item.turn_id for item in pre]),
        "primary_source_ids": phase4.source_units(q, corpus, primary),
        "paired_source_ids": phase4.source_units(q, corpus, paired),
        "injected_source_ids": phase4.source_units(q, corpus, injected),
        "post_rerank_shortlist": [
            {"rank": rank, "source_id": corpus[item.turn_id].ref if item.turn_id in corpus else None,
             "paired_source_id": corpus[item.paired_turn_id].ref if item.paired_turn_id in corpus else None,
             "rerank_score": item.rerank_score}
            for rank, item in enumerate(telemetry.candidates, 1)
        ],
        "expanded_turn_count_m": len(paired),
        "assembly_ms": telemetry.timings_ms.get("assembly"), "ttft_ms": telemetry.timings_ms.get("ttft"),
        "history_budget": max(0, telemetry.history_budget),
        "foreground_tokens": telemetry.usage["total_tokens"], "rerank_successful_requests": sum(
            entry["successful"] for entry in reranks),
        "evidence_trace": [
            {**item.model_dump(exclude_none=True),
             **({"source_id": corpus[item.turn_id].ref} if item.turn_id in corpus else {})}
            for item in trace
        ],
    }
    phase4.attach_chat_usage(row, metrics, offset)
    return row


async def judge_answer(judge, checkpoint, q, row):
    answer = row["hypothesis"]
    key = phase4.identifier(json.dumps([q.benchmark, q.ref, answer], ensure_ascii=False))
    if key not in checkpoint.cases:
        correct, tokens = await phase4.judge_response(judge, q, answer)
        checkpoint.save({"question_id": key, "correct": correct, "tokens": tokens})
    scored = checkpoint.cases[key]
    row.update(judge_correct=scored["correct"], judge_tokens=scored["tokens"],
               judge_checkpoint_id=key, rule_correct=phase4.rule_score(q, answer))


def frozen_result(old, decomposition):
    before = old["results"]["MemWeave"]
    return {**before, "pre_rerank_recall_at_20": None, "original_judge_correct": before.get("judge_correct"),
            **{key: decomposition[key] for key in (*MEASURES[1:], "expanded_turn_count_m",
                                                   "naive_rag_recall_at_m_bounds", "naive_rag_recall_at_m_status")}}


async def evaluate_corpus(stage, bundle, workspace, setup, budget, checkpoint, answers, judgments, archive, frozen_m):
    old = stage.startswith("old-")
    path = workspace / "benchmark.db"
    reuse = path.is_file()
    settings = Settings(mode="openai", sqlite_path=path, qdrant_path=workspace / "qdrant",
                        chat=setup.chat, consolidation=setup.consolidation, embedding=setup.embedding,
                        rerank=setup.rerank, token_encoding=setup.token_encoding,
                        max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS, batch_max_turns=16,
                        retrieval_limit=setup.retrieval_limit, auto_consolidate=False, enable_entity_graph=True)
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    metrics = ProviderMetrics()
    async with httpx.AsyncClient(transport=budget.transport(stage), timeout=90) as client, httpx.AsyncClient(
        transport=budget.transport(stage, judge=True), timeout=60,
    ) as judge_client:
        writer = OpenAIConsolidation(client, setup.consolidation, counter, metrics, retry_transient=False,
                                     batch_output_tokens=4096)
        judge = OpenAIConsolidation(judge_client, setup.consolidation, counter, retry_transient=False)
        chat = OpenAIChat(client, setup.chat, metrics)
        embedding = OpenAIEmbedding(client, setup.embedding, metrics, retry_transient=False)
        app = create_app(settings, llm=chat, embedding=embedding, consolidation=writer, compaction=writer,
                         reranker=OpenAIReranker(client, setup.rerank, metrics, retry_transient=False),
                         provider_metrics=metrics, start_worker=not old)
        first = bundle[0]
        scope = case_scope(first)
        async with app.router.lifespan_context(app):
            state = app.state
            repo = state.memory.repo
            corpus = await phase4.replay(first, scope, repo, counter, reuse=reuse, enqueue_consolidation=not old)
            if old:
                snapshot = await state.consolidation.status()
                await state.memory.backfill_entity_graph(scope)
            else:
                snapshot = await state.consolidation.drain(compact=False)
            if not snapshot["done"] or any(snapshot[k] for k in ("running", "pending", "failed")):
                raise RuntimeError(f"Consolidation was incomplete for {first.corpus}")
            dense = await state.memory.index_turns(scope, [item.turn for item in corpus.values()], concurrency=2)
            if dense.keys() != corpus.keys():
                raise RuntimeError(f"The raw-turn index does not cover {first.corpus}")
            if not old:
                off_settings = replace(settings, enable_entity_graph=False)
                off_service = MemoryService(repo, state.memory.vectors,
                    OpenAIEmbedding(client, setup.embedding, metrics, retry_transient=False),
                    OpenAIReranker(client, setup.rerank, metrics, retry_transient=False), enable_entity_graph=False)
                off_agent = ChatAgent(off_service, chat, off_settings, counter, default_profile=state.profiles.default)
            share, remainder = divmod(snapshot["total_usage"].total_tokens, len(bundle))
            for index, q in enumerate(bundle):
                if q.ref in checkpoint.cases:
                    continue
                budget.check()
                arms = {}
                order = [("arm3_on", state.chat)]
                if not old:
                    order.append(("arm3_off", off_agent))
                    if index % 2:
                        order.reverse()
                for name, agent in order:
                    key = f"{q.ref}:{name}"
                    if key not in answers.cases:
                        row = await memweave_case(agent, q, corpus, metrics, name == "arm3_on")
                        answers.save({"question_id": key, "result": row})
                    arms[name] = answers.cases[key]["result"].copy()
                if old:
                    arms["v3_2"] = frozen_result(archive[q.ref], frozen_m[q.ref])
                else:
                    key = f"{q.ref}:naive_rag"
                    if key not in answers.cases:
                        offset = len(metrics.calls["chat"])
                        naive = await phase4.baseline("Naive-RAG", chat, embedding, corpus, dense, q,
                            phase4.answer_prompt(q), arms["arm3_off"]["history_budget"], counter, 131072, OUTPUT_TOKENS)
                        phase4.attach_chat_usage(naive, metrics, offset)
                        naive["primary_recall_at_5"] = naive["paired_recall_at_5"] = naive["current_mode_recall_at_5"]
                        answers.save({"question_id": key, "result": naive})
                    arms["naive_rag"] = answers.cases[key]["result"].copy()
                query_vector, = await embedding.embed([q.text])
                ranked = sorted(reversed(corpus), key=lambda key: similarity(query_vector, dense[key]), reverse=True)
                for name in ("arm3_on",) if old else ("arm3_on", "arm3_off"):
                    row = arms[name]
                    row["naive_rag_recall_at_m"] = phase4.recall(q, corpus, ranked[:row["expanded_turn_count_m"]])
                if not old:
                    arms["naive_rag"].update(naive_rag_recall_at_m=arms["arm3_on"]["naive_rag_recall_at_m"],
                                             naive_rag_recall_at_m_off=arms["arm3_off"]["naive_rag_recall_at_m"])
                for row in arms.values():
                    await judge_answer(judge, judgments, q, row)
                checkpoint.save({"question_id": q.ref, "benchmark": q.benchmark, "corpus_id": q.corpus,
                    "task": q.task, "evidence_ids": list(q.evidence), "evidence_unit": q.evidence_unit,
                    "disputed_reference": phase4.is_disputed_reference(q), "question": q.text, "answer": q.answer,
                    "historical_amortized_tokens": share + (index < remainder) if old else 0,
                    "new_consolidation_amortized_tokens": share + (index < remainder) if not old else 0,
                    "results": arms})
                print(f"{stage}: {q.ref} · {budget.charged:,}/{TOKEN_LIMIT:,} DeepSeek tokens committed", flush=True)


def summarize(cases, arm):
    rows = [case["results"][arm] for case in cases if arm in case["results"]]
    def measure(key):
        values = [row[key] for row in rows if row.get(key) is not None]
        return {"value": mean(values) if values else None, "denominator": len(values)}
    provider_count = sum(row["foreground_token_source"] == "provider" for row in rows)
    return {"evaluated": len(rows), "judge": measure("judge_correct"), "rule": measure("rule_correct"),
            **{key: measure(key) for key in MEASURES},
            "foreground_tokens": sum(row["foreground_tokens"] for row in rows),
            "provider_counted_cases": provider_count, "all_foreground_tokens_provider_counted": provider_count == len(rows),
            "assembly_p95_ms": percentiles(row["assembly_ms"] for row in rows),
            "ttft_p95_ms": percentiles(row["ttft_ms"] for row in rows)}


def paired(cases, trial, control):
    rows, wins, losses = [], [], []
    for case in cases:
        arm, baseline = (case["results"].get(name, {}) for name in (trial, control))
        left, right = arm.get("judge_correct"), baseline.get("judge_correct")
        if left is not None and right is not None:
            row = {"question_id": case["question_id"], "trial_judge": left, "control_judge": right}
            rows.append(row)
            if left and not right:
                wins.append(case["question_id"])
            if right and not left:
                losses.append(case["question_id"])
    return {"denominator": len(rows), "rows": rows, "trial_only_wins": wins, "control_only_wins": losses}


def focused_evidence(case):
    source = FOCUS_SOURCES[case["question_id"]]
    current, frozen = (case["results"][name] for name in ("arm3_on", "v3_2"))
    return {"evidence_source": source, "current_answer": current["hypothesis"],
            "frozen_answer": frozen["hypothesis"], "current_judge": current["judge_correct"],
            "frozen_judge": frozen["judge_correct"],
            "current_injected": source in current["injected_source_ids"],
            "frozen_injected": source in frozen["injected_source_ids"],
            "rerank_successful_requests": current["rerank_successful_requests"],
            "post_rerank_shortlist": [row for row in current["post_rerank_shortlist"]
                                      if source in (row["source_id"], row["paired_source_id"])],
            "trace": [event for event in current["evidence_trace"] if event.get("source_id") == source]}


async def public_stage(stage, questions, setup, budget, signature, archive, frozen_m):
    checkpoint = CaseCheckpoint(STATE / f"{stage}.jsonl", signature)
    answers = CaseCheckpoint(STATE / f"{stage}.answers.jsonl", signature)
    judgments = CaseCheckpoint(STATE / "judgments.jsonl", signature)
    clusters = defaultdict(list)
    for question in questions:
        clusters[question.corpus].append(question)
    errors = []
    for bundle in clusters.values():
        if all(q.ref in checkpoint.cases for q in bundle):
            continue
        try:
            budget.check()
            first = bundle[0]
            if stage.startswith("old-"):
                authority = authority_path(DATA, first)
                with TemporaryDirectory(prefix="memweave-v40d-old-") as temporary:
                    copy = Path(temporary) / "corpus"
                    phase4.copy_cached_corpus(authority.parent, copy, authority.name, "qdrant",
                        DATA / "replay-cache-longmemeval-v3" if first.benchmark == "longmemeval" else None)
                    await evaluate_corpus(stage, bundle, copy, setup, budget, checkpoint, answers, judgments, archive, frozen_m)
            else:
                work = NEW_CACHE / phase4.identifier(f"{first.benchmark}|{first.corpus}")
                work.mkdir(parents=True, exist_ok=True)
                await evaluate_corpus(stage, bundle, work, setup, budget, checkpoint, answers, judgments, archive, frozen_m)
        except (BenchmarkStopped, ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
            reason = (str(exc) if isinstance(exc, (BenchmarkStopped, ValueError, RuntimeError)) else type(exc).__name__)
            errors.append({"corpus_id": bundle[0].corpus, "reason": budget.stop_reason or reason})
            if budget.stop_reason:
                break
    cases = [checkpoint.cases[q.ref] for q in questions if q.ref in checkpoint.cases]
    arms = ("v3_2", "arm3_on") if stage.startswith("old-") else ARMS
    comparisons = [("arm3_on", "v3_2")] if stage.startswith("old-") else [
        ("arm3_on", "arm3_off"), ("arm3_on", "naive_rag"), ("arm3_off", "naive_rag"),
    ]
    complete = len(cases) == len(questions) and not errors
    summary = {arm: summarize(cases, arm) for arm in arms}
    foreground_limit = {"old-locomo": 48_536, "old-longmemeval": 14_489}.get(stage)
    hard_token_gate = None if foreground_limit is None else (
        complete and summary["arm3_on"]["all_foreground_tokens_provider_counted"]
        and summary["arm3_on"]["foreground_tokens"] <= foreground_limit
    )
    return {"expected": len(questions), "completed": len(cases), "complete": complete,
            "missing_paired_judge_ids": [q.ref for q in questions if q.ref not in checkpoint.cases],
            "unpaired_answer_ids": [key for key in answers.cases if key.rsplit(":", 1)[0] not in checkpoint.cases],
            "cases": cases, "errors": errors, "summary": summary,
            "foreground_hard_limit": foreground_limit, "foreground_token_gate_pass": hard_token_gate,
            "focused_evidence": {case["question_id"]: focused_evidence(case) for case in cases
                                 if case["question_id"] in FOCUS_SOURCES},
            "cluster_pairs": {cluster: {f"{a}_vs_{b}": paired([row for row in cases if row["corpus_id"] == cluster], a, b)
                                       for a, b in comparisons} for cluster in clusters},
            "pairs": {f"{a}_vs_{b}": paired(cases, a, b) for a, b in comparisons},
            "historical_amortized_tokens": sum(row["historical_amortized_tokens"] for row in cases),
            "new_consolidation_amortized_tokens": sum(row["new_consolidation_amortized_tokens"] for row in cases),
            "bill": budget.snapshot(stage)}


async def qa_stage(stage, setup, budget):
    if stage == "qa_cross_domain":
        suite, expected = qa_cross_domain.CrossDomainAcceptance, len(qa_cross_domain.CASE_IDS)
    else:
        suite, expected = qa_live.Acceptance, len(qa_live.CASES)
    stopped = None
    with TemporaryDirectory(prefix=f"memweave-v40d-{stage}-") as directory:
        runner = suite(replace(setup, enable_entity_graph=True), Path(directory), None,
                       provider_transport=lambda: budget.transport(stage))
        try:
            budget.check()
            await runner.run()
        except (BenchmarkStopped, ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
            stopped = budget.stop_reason or type(exc).__name__
        passed = sum(case["status"] == "PASS" for case in runner.cases)
        return {"expected": expected, "completed": len(runner.cases), "complete": len(runner.cases) == expected,
                "passed": passed, "error": stopped, "cases": runner.cases, "bill": budget.snapshot(stage),
                "provider_routes": qa_live.snapshot_calls(runner.metrics)}


async def run(prepared):
    setup, old, conv41, archive, frozen_m, manifest, signature = prepared
    STATE.mkdir(exist_ok=True)
    with run_lock(STATE / "lock"):
        signature_path = STATE / "signature"
        if signature_path.exists():
            if signature_path.read_text(encoding="utf-8") != signature:
                raise ValueError("Live evaluation inputs differ from the saved run")
        else:
            if OUTPUT.exists() or NEW_CACHE.exists() or (STATE / "provider_ledger.jsonl").exists():
                raise ValueError("An existing live artifact has no matching evaluation signature")
            signature_path.write_text(signature, encoding="utf-8")
        report = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {
            "signature": signature, "holdout_manifest_sha256": manifest, "stages": {},
            "judge": {"temperature": 0, "revision": phase4.JUDGE_REVISION, "model": setup.consolidation.model},
            "rerank_model": setup.rerank.model,
            "naive_rag_history_budget": "Arm 3 OFF same-question history allowance; generation uses dense Top 5, recall at M uses the untruncated dense ranks.",
            "billing": "Actual provider token totals are summed from the shared attempt ledger; historical replay ledger totals are separately amortized.",
        }
        if report["signature"] != signature:
            raise ValueError("The saved report does not match this live run")
        budget = Budget(STATE / "provider_ledger.jsonl", setup)
        for stage in STAGE_NAMES:
            if report["stages"].get(stage, {}).get("complete"):
                continue
            if stage.startswith("qa_"):
                result = await qa_stage(stage, setup, budget)
            else:
                questions = conv41 if stage == "conv-41" else [q for q in old if q.benchmark == stage[4:]]
                result = await public_stage(stage, questions, setup, budget, signature, archive, frozen_m)
            report["stages"][stage] = result
            report["deepseek_budget"] = budget.snapshot()
            report["complete"] = all(report["stages"].get(name, {}).get("complete", False) for name in STAGE_NAMES)
            qa_live.write_report(OUTPUT, report)
            print(f"{stage}: {result['completed']}/{result['expected']} · {budget.charged:,}/{TOKEN_LIMIT:,}", flush=True)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Submit provider requests after preflight")
    args = parser.parse_args()
    try:
        prepared = preflight()
        if not args.execute:
            print(f"Preflight passed: 26 frozen pairs, 15 conv-41 triples, 24 live QA cases, {TOKEN_LIMIT:,} token cap")
            return 0
        return int(not asyncio.run(run(prepared))["complete"])
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Live evaluation blocked: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
