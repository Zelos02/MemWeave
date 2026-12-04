"""Run the gated v4.3 live matrix against disposable copies of the frozen replays."""

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

import httpx

from eval import phase4, qa_cross_domain, qa_live
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.phase1 import percentiles
from eval.phase4_diagnose import cached_repository
from eval.qa_v3_3_1 import REJECTED_BEFORE_GENERATION
from eval.v3_3_replay import authority_path, case_scope
from eval.v4_0a_shadow import CONTEXT_WINDOW, OUTPUT_TOKENS, read_inputs
from eval.v4_0d_budget import Budget
from eval.v4_0d_live import judge_answer, memweave_case, run_lock
from eval.v4_0e_live import ObservedAgent, validate_origin
from eval.v4_2_live import CheckedTransport, DEEPSEEK_FRAMING_MARGIN
from eval.v4_holdout_manifest import file_hash
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics


LIMIT = 280_000
EVAL = Path("eval")
DATA = Path("data/benchmarks")
OUTPUT = EVAL / "v4_3_results.json"
STATE = DATA / "v4_3_live_state"
STAGE1_GATES = {"pg_regression", "offline_fixtures", "shadow_recall_safety_latency", "protection_no_cost"}
PUBLIC_COUNTS = {"old-longmemeval": 6, "old-locomo": 20, "conv-41": 15}
QA = {"qa_cross_domain": (qa_cross_domain.CrossDomainAcceptance, tuple(qa_cross_domain.CASE_IDS), ("A2", "C2")),
      "qa_live": (qa_live.Acceptance, tuple(qa_live.CASES), ("S1", "S2", "S10", "E1", "E2"))}
ORDER = ("old-longmemeval", "qa_cross_domain", "qa_live", "old-locomo", "conv-41")
FOCUS = {"0a995998": ("answer_afa9873b_2:11",), "gpt4_59149c77": ("answer_d00ba6d0_1:1",), "8a2466db": ()}
MEASURES = ("pre_rerank_recall_at_20", "pre_rerank_recall_at_26", "pre_rerank_recall_at_32",
            "primary_recall_at_5", "paired_recall_at_5", "injection_hit_rate")


class MatrixBudget(Budget):
    def _apply(self, row):
        super()._apply(row)
        if row.get("status") in REJECTED_BEFORE_GENERATION and row.get("tokens") is None:
            self.charged += self.started[row["id"]]["reserve"]
        if self.charged > LIMIT:
            self.stop_reason = "DeepSeek reported usage beyond the v4.3 hard budget"

    def admit(self, stage, route, reserve):
        self.check()
        if stage not in ORDER:
            raise ValueError("Unknown provider stage in the v4.3 matrix")
        if stage in PUBLIC_COUNTS and route == "consolidation":
            raise RuntimeError("Public matrix consolidation is disabled")
        if reserve:
            reserve += DEEPSEEK_FRAMING_MARGIN
        if self.charged + reserve > LIMIT:
            self._append({"stop": "DeepSeek budget cannot reserve the next request under the 280,000-token cap"})
            self.check()
        key = len(self.started) + 1
        self._append({"id": key, "stage": stage, "route": route, "reserve": reserve})
        return key

    def snapshot(self, stage=None):
        result = {**super().snapshot(stage), "limit": LIMIT}
        for key, row in self.finished.items():
            start = self.started[key]
            if (stage is None or stage == start["stage"]) and row["status"] in REJECTED_BEFORE_GENERATION and row["tokens"] is None:
                route = result["routes"][start["route"]]
                route["unreported_requests"] += 1
                route["unreported_deepseek_reserve"] += start["reserve"]
        return result

    def transport(self, stage, *, judge=False, inner=None):
        return CheckedTransport(self, stage, judge, inner or httpx.AsyncHTTPTransport())


def require_stage1(document):
    stage = document.get("stage1", {})
    gates = stage.get("gates", {})
    requests = stage.get("provider_requests")
    if set(gates) != STAGE1_GATES or set(gates.values()) != {"PASS"} or type(requests) is not int or requests != 0:
        raise ValueError(f"Stage 2 requires the four offline gates to pass with zero provider requests: {gates}")
    return phase4.identifier(json.dumps(stage, sort_keys=True))


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def add_frozen(destination, label, rows, questions, *, variant, require_all=True):
    intended = {q.ref: q for q in questions}
    recorded = set()
    for case in rows:
        ref = case["question_id"]
        if ref not in intended or ref in recorded:
            raise ValueError(f"{label} has an unexpected or duplicate question {ref}")
        recorded.add(ref)
        q = intended[ref]
        if (case["question"], case["answer"], case["task"], case["corpus_id"]) != (q.text, q.answer, q.task, q.corpus):
            raise ValueError(f"Frozen question {label}/{ref} differs from the identical public source")
        if (tuple(case["evidence_ids"]), case["evidence_unit"]) != (q.evidence, q.evidence_unit):
            raise ValueError(f"Frozen evidence {label}/{ref} differs from the public metadata")
        row = case["results"][variant]
        if (type(row.get("judge_correct")) is not bool or type(row.get("foreground_tokens")) is not int
                or row.get("foreground_token_source") != "provider" or not row.get("hypothesis", "").strip()):
            raise ValueError(f"The frozen Judge/Chat receipt is incomplete for {label}/{ref}")
        destination[ref][label] = row
    if require_all and recorded != intended.keys():
        raise ValueError(f"The archive {label} does not cover its matched frozen questions")


def freeze_cohorts(setup):
    questions, groups, _, holdout_hash = read_inputs(DATA, EVAL)
    cohorts = {"old-longmemeval": [questions[ref] for ref in groups["old_regression"] if questions[ref].benchmark == "longmemeval"],
               "old-locomo": [questions[ref] for ref in groups["old_regression"] if questions[ref].benchmark == "locomo"],
               "conv-41": [questions[ref] for ref in groups["locomo_holdout"] if questions[ref].corpus == "conv-41"]}
    if any(len(cohorts[key]) != count for key, count in PUBLIC_COUNTS.items()):
        raise ValueError("The frozen public cohorts must contain precisely 6, 20 and 15 questions")
    archived = defaultdict(dict)
    prior_paths = [EVAL / f"v4_0{revision}_live_results.json" for revision in ("d", "e")]
    previous_d, previous_e = map(read, prior_paths)
    for prior in (previous_d, previous_e):
        judge = prior["judge"]
        if (judge["revision"], judge["temperature"], judge["model"]) != (phase4.JUDGE_REVISION, 0, setup.consolidation.model):
            raise ValueError("Frozen Judge revision, temperature or model differs from the v4.3 protocol")
    for stage in ("old-longmemeval", "old-locomo"):
        path = EVAL / f"phase4_{stage.removeprefix('old-')}_live_v3_2.json"
        prior_paths.append(path)
        report = read(path)
        if (report["judge"], report["judge_revision"], report["provider_mode"]) != ("llm", phase4.JUDGE_REVISION, "openai"):
            raise ValueError(f"Invalid v3.2 scoring protocol in {path.name}")
        add_frozen(archived, "v3_2", previous_d["stages"][stage]["cases"], cohorts[stage], variant="v3_2")
        add_frozen(archived, "v4_0d", previous_d["stages"][stage]["cases"], cohorts[stage], variant="arm3_on")
        if stage == "old-locomo":
            add_frozen(archived, "full_context", report["cases"], cohorts[stage], variant="Full-Context")
        else:
            add_frozen(archived, "v4_0e", previous_e["stages"][stage]["cases"], cohorts[stage], variant="arm3_on")
    controls = previous_e["stages"]["conv-41"]
    if not controls["complete"] or previous_e.get("holdout_manifest_sha256") != holdout_hash:
        raise ValueError("The same frozen holdout and complete v4.0e conv-41 controls are required")
    for arm in ("arm3_on", "arm3_off", "naive_rag"):
        add_frozen(archived, arm, controls["cases"], cohorts["conv-41"], variant=arm)
    required = {"arm3_on": 11, "arm3_off": 9, "naive_rag": 9}
    if any(sum(archived[q.ref][arm]["judge_correct"] for q in cohorts["conv-41"]) != score for arm, score in required.items()):
        raise ValueError("Frozen conv-41 Judge results do not match their stated denominators")
    if sum(archived[q.ref]["arm3_off"]["foreground_tokens"] for q in cohorts["conv-41"]) != 59_157:
        raise ValueError("Frozen conv-41 OFF foreground receipt differs")
    return cohorts, dict(archived), prior_paths, holdout_hash


def corpus_path(question):
    if question.corpus == "conv-41":
        return DATA / "replay-cache-locomo-conv41" / phase4.identifier("locomo|conv-41") / "benchmark.db"
    return authority_path(DATA, question)


def corpus_derivatives(question):
    return DATA / "replay-cache-longmemeval-v3" if question.benchmark == "longmemeval" else None


def validate_caches(cohorts):
    result = {}
    for questions in cohorts.values():
        for q in questions:
            path = corpus_path(q)
            if path.as_posix() in result:
                continue
            with cached_repository(path) as repo:
                try:
                    repo.initialize()
                    counts = repo.job_counts()
                finally:
                    repo.close()
            if counts["done"] <= 0 or any(counts[key] for key in ("failed", "running", "pending")):
                raise ValueError(f"The frozen consolidation replay for {q.corpus} is incomplete")
            if q.corpus == "conv-41" and counts["done"] != 663:
                raise ValueError("The conv-41 authority does not contain all 663 completed jobs")
            derivative = corpus_derivatives(q)
            root = path.parent if derivative is None else derivative / path.parent.name
            digest = file_hash(path)
            if derivative is not None and file_hash(root / path.name) != digest:
                raise ValueError(f"The cached LongMemEval vectors for {q.corpus} do not match the authority DB")
            for collection in (root / "qdrant", root / "qdrant" / "turns"):
                if not collection.is_dir():
                    raise ValueError(f"Missing frozen vector collection for {q.corpus}")
            result[path.as_posix()] = {"sha256": digest, "completed_jobs": counts["done"]}
    return result


def preflight(document):
    gate_digest = require_stage1(document)
    settings = Settings.from_env()
    validate_origin(settings)
    if any(route.thinking != "disabled" for route in (settings.chat, settings.consolidation)):
        raise ValueError("Both bounded DeepSeek routes must explicitly disable thinking")
    cohorts, archived, frozen_paths, manifest_hash = freeze_cohorts(settings)
    caches = validate_caches(cohorts)
    signature = phase4.identifier(json.dumps({
        "revision": "v4.3-live.1", "stage1": gate_digest, "limit": LIMIT,
        "holdout_manifest": manifest_hash, "caches": caches, "frozen": [file_hash(path) for path in frozen_paths],
        "questions": {suite: [q.ref for q in rows] for suite, rows in cohorts.items()},
        "qa": {suite: spec[1] for suite, spec in QA.items()},
        "routes": [[row.base_url, row.model, row.thinking] for row in
                   (settings.chat, settings.consolidation, settings.embedding, settings.rerank)],
        "windows": [CONTEXT_WINDOW, OUTPUT_TOKENS, settings.max_tokens, settings.output_tokens, settings.recent_turns],
        "token_encoding": settings.token_encoding, "retrieval_limit": settings.retrieval_limit,
    }, sort_keys=True))
    return settings, cohorts, archived, caches, manifest_hash, gate_digest, signature


def archived_fields(row):
    fields = ("hypothesis", "judge_correct", "rule_correct", "foreground_tokens", "foreground_token_source",
              "assembly_ms", "ttft_ms", "provider_calls", "tool_calls", "search_turns_tool_calls",
              "multihop_tool_calls", "added_tool_tokens", "injection_hit_rate", "injected_source_ids",
              "pre_rerank_source_ids", "pre_rerank_source_ids_at_20", "pre_rerank_source_ids_at_26",
              "top5_source_ids", "primary_source_ids", "post_rerank_shortlist", *MEASURES)
    return {key: row[key] for key in fields if key in row}


async def measured_case(agent, question, corpus, metrics):
    observer = ObservedAgent(agent)
    offsets = {name: len(metrics.calls[name]) for name in ("chat", "embedding", "rerank")}
    row = await memweave_case(observer, question, corpus, metrics, True)
    telemetry = observer.telemetry
    trace = telemetry.evidence_trace or []
    if not row["hypothesis"].strip():
        raise RuntimeError(f"Empty answer for {question.ref}")
    if any(item.drop_reason in {"temporal_index_unavailable", "entity_graph_unavailable"} for item in trace):
        raise RuntimeError(f"Combined retrieval degraded for {question.ref}")
    embeddings = metrics.calls["embedding"][offsets["embedding"]:]
    if embeddings and not any(call["successful"] for call in embeddings):
        raise RuntimeError(f"The query embedding fell back for {question.ref}")
    pre = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
    if len(pre) > 32 or [item.rank for item in pre] != list(range(1, len(pre) + 1)):
        raise RuntimeError(f"Invalid combined pre-rerank pool for {question.ref}")
    for cutoff in (20, 26, 32):
        ids = [item.turn_id for item in pre[:cutoff]]
        row[f"pre_rerank_recall_at_{cutoff}"] = phase4.recall(question, corpus, ids)
        row[f"pre_rerank_source_ids_at_{cutoff}"] = phase4.source_units(question, corpus, ids)
    requested = observer.tool_calls.count("search_turns")
    executed = telemetry.multihop_tool_calls
    row.update({"pre_rerank_candidate_count": len(pre), "provider_calls": telemetry.usage["provider_calls"],
                "provider_http_attempts": {name: len(metrics.calls[name]) - offset for name, offset in offsets.items()},
                "tool_calls": observer.tool_calls, "search_turns_tool_calls": executed, "search_turns_requested": requested,
                "search_turns_blocked": max(0, requested - executed), "executed_search_tools": ["search_turns"] * executed,
                "added_tool_tokens": telemetry.added_tool_tokens,
                "added_tool_token_source": telemetry.added_tool_token_source, "assembly_layer_tokens": telemetry.layers,
                "assembly_quotas": telemetry.quotas, "new_evidence_source_ids": phase4.source_units(question, corpus, telemetry.new_evidence_turn_ids),
                "truncated_source_ids": phase4.source_units(question, corpus, telemetry.truncated_turn_ids)})
    return row


def public_settings(settings, path):
    return Settings(mode="openai", sqlite_path=path / "benchmark.db", qdrant_path=path / "qdrant",
                    max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS, auto_consolidate=False,
                    batch_max_turns=16, retrieval_limit=settings.retrieval_limit, token_encoding=settings.token_encoding,
                    chat=settings.chat, consolidation=settings.consolidation, embedding=settings.embedding,
                    rerank=settings.rerank, enable_entity_graph=True, enable_temporal_index=True)


async def run_corpus(stage, questions, settings, budget, checkpoint, answers, verdicts, archived, errors):
    first = questions[0]
    authority = corpus_path(first)
    with TemporaryDirectory(prefix="memweave-v43-public-") as directory:
        copy = Path(directory) / "corpus"
        await asyncio.to_thread(phase4.copy_cached_corpus, authority.parent, copy, authority.name, "qdrant", corpus_derivatives(first))
        benchmark = public_settings(settings, copy)
        metrics = ProviderMetrics()
        counter = TokenCounter(benchmark.token_encoding, calibrated=True)
        async with httpx.AsyncClient(transport=budget.transport(stage), timeout=90) as client, httpx.AsyncClient(
            transport=budget.transport(stage, judge=True), timeout=60,
        ) as judge_client:
            chat = OpenAIChat(client, settings.chat, metrics)
            embedding = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
            reranker = OpenAIReranker(client, settings.rerank, metrics, retry_transient=False)
            judge = OpenAIConsolidation(judge_client, settings.consolidation, counter, retry_transient=False)
            app = create_app(benchmark, llm=chat, embedding=embedding, reranker=reranker, provider_metrics=metrics,
                             start_worker=False, allow_explicit_writes=False)
            scope = case_scope(first)
            async with app.router.lifespan_context(app):
                state = app.state
                if not state.memory.enable_entity_graph or not state.memory.enable_temporal_index:
                    raise RuntimeError("The live application did not enable both retrieval channels")
                repo = state.memory.repo
                corpus = await phase4.replay(first, scope, repo, counter, reuse=True, enqueue_consolidation=False)
                vectors = await asyncio.to_thread(state.memory.vectors.get_turn_vectors, scope, list(corpus))
                if vectors.keys() != corpus.keys():
                    raise RuntimeError(f"The frozen raw-turn vector index is incomplete for {first.corpus}")
                del vectors
                graph = await state.memory.backfill_entity_graph(scope)
                temporal = await state.memory.backfill_temporal_index(scope)
                if not graph["edges"] or not temporal["inserted_spans"]:
                    raise RuntimeError(f"Local four-route backfill did not cover {first.corpus}")
                local = {"graph": graph, "temporal": temporal,
                         "historical_consolidation_tokens": repo.job_usage().total_tokens}
                for question in questions:
                    if question.ref in checkpoint.cases:
                        continue
                    try:
                        budget.check()
                        if question.ref not in answers.cases:
                            row = await measured_case(state.chat, question, corpus, metrics)
                            answers.save({"question_id": question.ref, "result": row})
                        row = answers.cases[question.ref]["result"].copy()
                        await judge_answer(judge, verdicts, question, row)
                        checkpoint.save({"question_id": question.ref, "corpus_id": question.corpus,
                                         "question": question.text, "answer": question.answer, "task": question.task,
                                         "evidence_ids": list(question.evidence), "evidence_unit": question.evidence_unit,
                                         "backfill": local, "results": {"arm3_4": row, **{
                                             label: archived_fields(old) for label, old in archived[question.ref].items()
                                         }}})
                        print(f"{stage}: {question.ref} | {budget.charged:,}/{LIMIT:,} DeepSeek tokens committed", flush=True)
                    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                        errors.append({"question_id": question.ref, "reason": safe_error(exc)})


def safe_error(exc):
    return str(exc) if isinstance(exc, (BenchmarkStopped, ValueError, RuntimeError)) else type(exc).__name__


def summarize(rows):
    return {"evaluated": len(rows), "judge_correct": sum(row["judge_correct"] for row in rows),
            "foreground_tokens": sum(row["foreground_tokens"] for row in rows),
            "provider_counted_cases": sum(row.get("foreground_token_source") == "provider" for row in rows),
            "assembly_p95_ms": percentiles(row.get("assembly_ms") for row in rows),
            "ttft_p95_ms": percentiles(row.get("ttft_ms") for row in rows),
            "recall": {metric: mean(values) if (values := [row[metric] for row in rows if row.get(metric) is not None]) else None
                       for metric in MEASURES}}


def paired(cases, comparator):
    records = [{"question_id": case["question_id"], "arm3_4": case["results"]["arm3_4"]["judge_correct"],
                "control": case["results"][comparator]["judge_correct"]} for case in cases if comparator in case["results"]]
    return {"paired": len(records), "arm3_4_only": [row["question_id"] for row in records if row["arm3_4"] and not row["control"]],
            "control_only": [row["question_id"] for row in records if row["control"] and not row["arm3_4"]],
            "both_correct": sum(row["arm3_4"] and row["control"] for row in records),
            "both_incorrect": sum(not row["arm3_4"] and not row["control"] for row in records), "rows": records}


def focused(case, archived):
    ids = FOCUS[case["question_id"]] or tuple(case["evidence_ids"])
    current = case["results"]["arm3_4"]
    history = {name: {**archived_fields(row), "trace": [item for item in row.get("evidence_trace", []) if item.get("source_id") in ids]}
               for name, row in archived[case["question_id"]].items()}
    return {"evidence_source_ids": list(ids), "current": {**archived_fields(current),
            "trace": [item for item in current["evidence_trace"] if item.get("source_id") in ids],
            "search_turns_requested": current["search_turns_requested"], "search_turns_blocked": current["search_turns_blocked"],
            "executed_search_tools": current["executed_search_tools"],
            "source_injected": [key for key in ids if key in current["injected_source_ids"]],
            "source_truncated": [key for key in ids if key in current["truncated_source_ids"]],
            "assembly_quotas": current["assembly_quotas"], "assembly_layer_tokens": current["assembly_layer_tokens"]},
            "frozen": history}


async def public_stage(stage, selected, settings, budget, signature, archived):
    checkpoint = CaseCheckpoint(STATE / f"{stage}.jsonl", signature)
    answers = CaseCheckpoint(STATE / f"{stage}.answers.jsonl", signature)
    verdicts = CaseCheckpoint(STATE / "judgments.jsonl", signature)
    groups = defaultdict(list)
    for q in selected:
        groups[q.corpus].append(q)
    errors = []
    for cluster, questions in groups.items():
        if all(q.ref in checkpoint.cases for q in questions):
            continue
        try:
            budget.check()
            await run_corpus(stage, questions, settings, budget, checkpoint, answers, verdicts, archived, errors)
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            errors.append({"corpus_id": cluster, "reason": budget.stop_reason or safe_error(exc)})
            if budget.stop_reason:
                break
    refs = [q.ref for q in selected]
    cases = [checkpoint.cases[ref] for ref in refs if ref in checkpoint.cases]
    comparators = list(dict.fromkeys(label for ref in refs for label in archived[ref]))
    summary = summarize([case["results"]["arm3_4"] for case in cases])
    historical = {case["corpus_id"]: case["backfill"]["historical_consolidation_tokens"] for case in cases}
    return {"expected_ids": refs, "expected": len(refs), "completed": len(cases), "complete": len(cases) == len(refs) and not errors,
            "cases": cases, "errors": errors, "unpaired_answer_ids": [ref for ref in refs if ref in answers.cases and ref not in checkpoint.cases],
            "summary": summary, "frozen_summaries": {label: summarize([archived[ref][label] for ref in refs if label in archived[ref]])
                                                     for label in comparators},
            "pairings": {label: paired(cases, label) for label in comparators},
            "focused_evidence": {case["question_id"]: focused(case, archived) for case in cases if case["question_id"] in FOCUS},
            "historical_consolidation_tokens_by_corpus": historical,
            "bill": budget.snapshot(stage)}


async def qa_stage(stage, settings, budget):
    suite, refs, critical = QA[stage]
    setup = replace(settings, enable_entity_graph=True, enable_temporal_index=True)
    error = None
    with TemporaryDirectory(prefix=f"memweave-v43-{stage}-") as directory:
        runner = suite(setup, Path(directory), None, provider_transport=lambda: budget.transport(stage))
        try:
            budget.check()
            await runner.run()
        except (BenchmarkStopped, ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
            error = budget.stop_reason or safe_error(exc)
    cases = runner.cases
    return {"expected_ids": list(refs), "expected": len(refs), "completed": len(cases),
            "complete": not error and [row["id"] for row in cases] == list(refs),
            "passed": sum(row["status"] == "PASS" for row in cases), "errors": [error] if error else [],
            "critical_cases": {row["id"]: row for row in cases if row["id"] in critical}, "cases": cases,
            "provider_routes": qa_live.snapshot_calls(runner.metrics), "bill": budget.snapshot(stage)}


def receipt_account(stage2, budget):
    stages = stage2["stages"]
    bill = budget.snapshot()
    routes = bill["routes"]
    deepseek = sum(routes[name]["reported_tokens"] for name in ("chat", "consolidation", "judge"))
    receipted = (len(budget.finished) == len(budget.started) and all(row["tokens"] is not None for row in budget.finished.values()))
    public_writes = sum(budget.snapshot(stage)["routes"]["consolidation"]["requests"] for stage in PUBLIC_COUNTS)
    stage2.update({"complete": all(stages.get(stage, {}).get("complete") for stage in ORDER),
                   "expected": sum(PUBLIC_COUNTS.values()) + sum(len(spec[1]) for spec in QA.values()),
                   "completed": sum(row["completed"] for row in stages.values()), "bill": bill,
                   "deepseek_reported_tokens": deepseek, "all_requests_receipted": receipted,
                   "public_consolidation_requests": public_writes})
    stage2["status"] = "complete" if stage2["complete"] else "partial"
    evidence = {"G2": {name: {"complete": stages.get(name, {}).get("complete", False),
                              "passed": stages.get(name, {}).get("passed", 0)} for name in QA}, "G6": {
        "limit": LIMIT, "actual_deepseek_tokens": deepseek, "all_requests_receipted": receipted,
        "public_consolidation_requests": public_writes, "budget_stop": budget.stop_reason,
    }}
    for key, stage, wins, cap in (("G3", "old-locomo", 17, 48_000), ("G4", "old-longmemeval", 4, 18_000),
                                  ("G5", "conv-41", 11, 59_157)):
        report = stages.get(stage, {})
        summary = report.get("summary", {})
        evidence[key] = {"complete": report.get("complete", False), "expected": PUBLIC_COUNTS[stage],
                         "actual": summary, "required_judge_correct": wins, "foreground_token_cap": cap}
    stage2["live_gate_evidence"] = evidence


async def execute(prepared):
    settings, cohorts, archived, caches, manifest_hash, gate_digest, signature = prepared

    def document():
        current = read(OUTPUT)
        if require_stage1(current) != gate_digest:
            raise ValueError("Stage 1 evidence changed after the Stage 2 preflight")
        return current

    document()
    STATE.mkdir(exist_ok=True)
    with run_lock(STATE / "lock"):
        state_signature = STATE / "signature"
        ledger = STATE / "provider_ledger.jsonl"
        if state_signature.exists():
            if state_signature.read_text(encoding="utf-8") != signature:
                raise ValueError("The persisted live matrix belongs to different inputs")
        else:
            if ledger.exists():
                raise ValueError("The live ledger has no matching run signature")
            state_signature.write_text(signature, encoding="utf-8")
        source = document()
        stage2 = source.get("stage2") or {}
        if stage2.get("signature", signature) != signature:
            raise ValueError("Saved Stage 2 output belongs to different input artifacts")
        stage2.update({"signature": signature, "holdout_manifest_sha256": manifest_hash, "authority_caches": caches,
                       "arm3": True, "arm4": True, "judge": {"revision": phase4.JUDGE_REVISION, "temperature": 0,
                       "model": settings.consolidation.model}, "provider_ledger": ledger.as_posix()})
        stages = stage2.setdefault("stages", {})
        budget = MatrixBudget(ledger, settings)
        for stage in ORDER:
            document()
            if stages.get(stage, {}).get("complete"):
                continue
            if stage in QA:
                if stage in stages or any(row["stage"] == stage for row in budget.started.values()):
                    if stage not in stages:
                        refs = QA[stage][1]
                        stages[stage] = {"expected_ids": list(refs), "expected": len(refs), "completed": 0,
                                         "complete": False, "passed": 0, "cases": [], "critical_cases": {},
                                         "errors": ["A previous invocation stopped without a complete QA report"],
                                         "bill": budget.snapshot(stage)}
                else:
                    stages[stage] = await qa_stage(stage, settings, budget)
            else:
                stages[stage] = await public_stage(stage, cohorts[stage], settings, budget, signature, archived)
            receipt_account(stage2, budget)
            qa_live.write_report(OUTPUT, {**document(), "stage2": stage2})
            result = stages[stage]
            print(f"{stage}: {result['completed']}/{result['expected']} | {budget.charged:,}/{LIMIT:,}", flush=True)
        return stage2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Submit provider requests after four verified offline PASS results")
    options = parser.parse_args()
    try:
        prepared = preflight(read(OUTPUT))
        if options.execute:
            return int(not asyncio.run(execute(prepared))["complete"])
        _, cohorts, _, caches, _, _, _ = prepared
        print(json.dumps({"public_questions": {stage: [q.ref for q in items] for stage, items in cohorts.items()},
                          "qa_cases": {stage: row[1] for stage, row in QA.items()}, "cache_count": len(caches), "budget": LIMIT},
                         ensure_ascii=False))
        return 0
    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"Stage 2 blocked: {safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
