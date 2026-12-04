"""Run the gate-checked v4.0e evaluation and resume conv-41 in place."""

import argparse
import asyncio
import json
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from eval import phase4, qa_live
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.phase1 import similarity
from eval.phase4_diagnose import cached_repository
from eval.qa_v3_3_1 import DEEPSEEK_HOST
from eval.v3_3_replay import authority_path, case_scope
from eval.v4_0a_shadow import CONTEXT_WINDOW, OUTPUT_TOKENS, read_inputs
from eval.v4_0d_live import (ARMS, FOCUS_SOURCES, GATE_NAMES, frozen_result,
                           judge_answer, memweave_case, paired, qa_stage, run_lock, summarize)
from eval.v4_0e_budget import Budget, TOKEN_LIMIT
from eval.v4_holdout_manifest import file_hash
from memweave.agent.chat import ChatAgent
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.memory import MemoryService
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics

DATA = Path("data/benchmarks")
EVAL = Path("eval")
STATE = DATA / "v4_0e_live_state"
HOLDOUT_ROOT = DATA / "replay-cache-locomo-conv41"
OUTPUT = EVAL / "v4_0e_live_results.json"
SHADOW = EVAL / "v4_0e_shadow_results.json"
PREVIOUS_LIVE = EVAL / "v4_0d_live_results.json"
PREVIOUS_JUDGMENTS = DATA / "v4_0d_live_state" / "judgments.jsonl"
MANDATORY_STAGES = ("old-longmemeval", "conv-41", "qa_cross_domain", "qa_live")
STAGE_NAMES = (*MANDATORY_STAGES, "old-locomo")
LEGACY_JOBS = {"pending": 252, "running": 0, "done": 411, "failed": 0}
LEGACY_CONV41_TOKENS = 225_700
QUERY_GATES = {"old-longmemeval": (14_489, 14_303), "old-locomo": (48_536, 43_616)}
FOCUS_EVIDENCE = {**FOCUS_SOURCES, "gpt4_59149c77": "answer_d00ba6d0_1:1", "conv-26:11": "D4:3"}
LOCOMO_SPOT_GROUPS = (("conv-26:11", "conv-26:1"), ("conv-26:11", "conv-26:1", "conv-26:2", "conv-26:14"))


def holdout_path():
    return HOLDOUT_ROOT / phase4.identifier("locomo|conv-41")


def cache_snapshot(path):
    with cached_repository(path) as repo:
        try:
            repo.initialize()
            return {"job_counts": repo.job_counts(), "local_consolidation_ledger_tokens": repo.job_usage().total_tokens}
        finally:
            repo.close()


def validate_origin(setup):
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


def archived_verdicts(previous, setup, archive):
    expected = {"temperature": 0, "revision": phase4.JUDGE_REVISION, "model": setup.consolidation.model}
    if previous["judge"] != expected or not PREVIOUS_JUDGMENTS.is_file():
        return {}
    rows = {}
    with PREVIOUS_JUDGMENTS.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row.pop("checkpoint_signature", None) != previous["signature"]:
                raise ValueError("The frozen Judge checkpoint differs from the recorded v4.0d evaluation")
            rows[row["question_id"]] = row
    matched = {}
    for stage in ("old-longmemeval", "old-locomo"):
        for case in previous["stages"][stage]["cases"]:
            reference = case["question_id"]
            old = archive[reference]["results"]["MemWeave"]
            judged = case["results"]["v3_2"]
            key = phase4.identifier(json.dumps([case["benchmark"], reference, old["hypothesis"]], ensure_ascii=False))
            if (judged["hypothesis"], judged["judge_checkpoint_id"]) != (old["hypothesis"], key):
                raise ValueError(f"Frozen question/answer Judge key differs for {reference}")
            row = rows.get(key)
            if row and type(row["correct"]) is bool and row["correct"] == judged["judge_correct"]:
                matched[reference] = row
    return matched


def preflight():
    gates = json.loads(SHADOW.read_text(encoding="utf-8"))["shadow_gates"]
    if set(gates) != GATE_NAMES or set(gates.values()) != {"PASS"}:
        raise ValueError(f"Live stage requires four PASS results. Recorded gates: {gates}")
    setup = Settings.from_env()
    validate_origin(setup)
    questions, groups, archive, manifest = read_inputs(DATA, EVAL)
    old = [questions[ref] for ref in groups["old_regression"]]
    conv41 = [questions[ref] for ref in groups["locomo_holdout"] if questions[ref].corpus == "conv-41"]
    if len(conv41) != 15 or len(old) != 26:
        raise ValueError("Expected 26 frozen pairs and 15 conv-41 questions")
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
        counts = cache_snapshot(authority)["job_counts"]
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
    previous = json.loads(PREVIOUS_LIVE.read_text(encoding="utf-8"))
    archived_judges = archived_verdicts(previous, setup, archive)
    previous_locomo = previous["stages"]["old-locomo"]
    prior_locomo = previous_locomo["bill"]["routes"]
    locomo_forecast = sum(prior_locomo[name]["reported_tokens"] for name in ("chat", "judge"))
    locomo_costs = {
        case["question_id"]: case["results"]["arm3_on"]["foreground_tokens"] + case["results"]["arm3_on"]["judge_tokens"]
        for case in previous_locomo["cases"]
    }
    expected = previous["stages"]["conv-41"]["consolidation_checkpoint"]
    if (expected["job_counts"], expected["local_consolidation_ledger_tokens"]) != (LEGACY_JOBS, LEGACY_CONV41_TOKENS):
        raise ValueError("The v4.0d continuation record differs from the expected 411/663 checkpoint")
    path = holdout_path()
    if not (path / "benchmark.db").is_file() or not (path / "qdrant" / "turns").is_dir():
        raise ValueError("The exact conv-41 SQLite and vector continuation stores are required")
    current = cache_snapshot(path / "benchmark.db")
    if not (STATE / "signature").is_file() and current != {
        "job_counts": LEGACY_JOBS, "local_consolidation_ledger_tokens": LEGACY_CONV41_TOKENS,
    }:
        raise ValueError(f"The conv-41 continuation no longer matches the v4.0d checkpoint: {current}")
    if sum(current["job_counts"].values()) != sum(LEGACY_JOBS.values()) or current["job_counts"]["done"] < LEGACY_JOBS["done"]:
        raise ValueError("The conv-41 continuation lost existing work")

    signature = phase4.identifier(json.dumps({
        "version": "v4.0e.live.1", "shadow": file_hash(SHADOW), "manifest": manifest,
        "historical_v4_0d": file_hash(PREVIOUS_LIVE),
        "historical_judgments": file_hash(PREVIOUS_JUDGMENTS) if archived_judges else None,
        "frozen": [file_hash(EVAL / f"phase4_{name}_live_v3_2.json") for name in ("locomo", "longmemeval")],
        "frozen_m": file_hash(decomposition_path), "questions": [q.ref for q in [*old, *conv41]],
        "judge": [phase4.JUDGE_REVISION, 0],
        "routes": [[route.base_url, route.model, route.thinking] for route in
                   (setup.chat, setup.consolidation, setup.embedding, setup.rerank)],
        "windows": [CONTEXT_WINDOW, OUTPUT_TOKENS, setup.max_tokens, setup.output_tokens, setup.recent_turns],
        "token_encoding": setup.token_encoding, "retrieval_limit": setup.retrieval_limit, "budget": TOKEN_LIMIT,
    }, sort_keys=True))
    return setup, old, conv41, archive, frozen_m, manifest, signature, archived_judges, locomo_forecast, locomo_costs


class ObservedAgent:
    def __init__(self, agent):
        self.agent = agent
        self.tool_calls = []
        self.telemetry = None

    async def events(self, *args, **kwargs):
        async for event, payload in self.agent.events(*args, **kwargs):
            if event == "status" and payload.get("phase") == "tool_call":
                self.tool_calls.extend(payload["tools"])
            if event == "done":
                self.telemetry = payload["telemetry"]
            yield event, payload


async def measured_case(agent, q, corpus, metrics, graph_enabled):
    observed = ObservedAgent(agent)
    offsets = {name: len(metrics.calls[name]) for name in ("chat", "embedding", "rerank")}
    row = await memweave_case(observed, q, corpus, metrics, graph_enabled)
    pre = sorted((item for item in observed.telemetry.evidence_trace if item.stage == "pre_rerank"),
                 key=lambda item: item.rank)
    if len(pre) > 26 or [item.rank for item in pre] != list(range(1, len(pre) + 1)):
        raise RuntimeError(f"The pre-rerank trace is not one ordered pool of up to 26 candidates for {q.ref}")
    for count in (20, 26):
        ids = [item.turn_id for item in pre[:count]]
        row[f"pre_rerank_recall_at_{count}"] = phase4.recall(q, corpus, ids)
        row[f"pre_rerank_source_ids_at_{count}"] = phase4.source_units(q, corpus, ids)
    row.update({"pre_rerank_candidate_count": len(pre), "provider_calls": observed.telemetry.usage["provider_calls"],
                "provider_http_attempts": {name: len(metrics.calls[name]) - offset for name, offset in offsets.items()},
                "tool_calls": observed.tool_calls, "search_turns_tool_calls": observed.telemetry.multihop_tool_calls,
                "added_tool_tokens": observed.telemetry.added_tool_tokens,
                "assembly_layer_tokens": observed.telemetry.layers})
    return row


def benchmark_settings(setup, path):
    return Settings(mode="openai", sqlite_path=path / "benchmark.db", qdrant_path=path / "qdrant",
                    chat=setup.chat, consolidation=setup.consolidation, embedding=setup.embedding, rerank=setup.rerank,
                    token_encoding=setup.token_encoding, max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS,
                    batch_max_turns=16, retrieval_limit=setup.retrieval_limit, auto_consolidate=False,
                    enable_entity_graph=True)


async def evaluate_corpus(stage, bundle, workspace, setup, budget, checkpoint, answers, judgments, archive, frozen_m,
                          archived_judges):
    old = stage.startswith("old-")
    settings = benchmark_settings(setup, workspace)
    if not settings.sqlite_path.is_file():
        raise ValueError(f"Missing existing replay at {workspace}")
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
            corpus = await phase4.replay(first, scope, repo, counter, reuse=True, enqueue_consolidation=False)
            if old:
                snapshot = await state.consolidation.status()
                await state.memory.backfill_entity_graph(scope)
                historical = snapshot["total_usage"].total_tokens
                new_local_ledger = 0
            else:
                try:
                    snapshot = await state.consolidation.drain(compact=False)
                finally:
                    # A stopped reservation can leave a batch claimed before any vendor request.
                    await asyncio.to_thread(repo.recover_jobs)
                if snapshot["done"] != sum(LEGACY_JOBS.values()):
                    raise RuntimeError(f"The conv-41 continuation completed {snapshot['done']} of {sum(LEGACY_JOBS.values())} jobs")
                historical = LEGACY_CONV41_TOKENS
                new_local_ledger = snapshot["total_usage"].total_tokens - historical
                if new_local_ledger < 0:
                    raise RuntimeError("The conv-41 local consolidation ledger regressed")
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
            historical_share, historical_remainder = divmod(historical, len(bundle))
            new_share, new_remainder = divmod(new_local_ledger, len(bundle))
            for index, q in enumerate(bundle):
                if q.ref in checkpoint.cases:
                    continue
                budget.check()
                order = [("arm3_on", state.chat)]
                if not old:
                    order.append(("arm3_off", off_agent))
                    if index % 2:
                        order.reverse()
                arms = {}
                for name, agent in order:
                    key = f"{q.ref}:{name}"
                    if key not in answers.cases:
                        row = await measured_case(agent, q, corpus, metrics, name == "arm3_on")
                        answers.save({"question_id": key, "result": row})
                    arms[name] = answers.cases[key]["result"].copy()
                if old:
                    arms["v3_2"] = frozen_result(archive[q.ref], frozen_m[q.ref])
                else:
                    key = f"{q.ref}:naive_rag"
                    if key not in answers.cases:
                        offset = len(metrics.calls["chat"])
                        naive = await phase4.baseline("Naive-RAG", chat, embedding, corpus, dense, q,
                            phase4.answer_prompt(q), arms["arm3_off"]["history_budget"], counter,
                            CONTEXT_WINDOW, OUTPUT_TOKENS)
                        phase4.attach_chat_usage(naive, metrics, offset)
                        naive["primary_recall_at_5"] = naive["paired_recall_at_5"] = naive["current_mode_recall_at_5"]
                        answers.save({"question_id": key, "result": naive})
                    arms["naive_rag"] = answers.cases[key]["result"].copy()
                query_vector, = await embedding.embed([q.text])
                ranked = sorted(reversed(corpus), key=lambda key: similarity(query_vector, dense[key]), reverse=True)
                for name, _ in order:
                    row = arms[name]
                    row["naive_rag_recall_at_m"] = phase4.recall(q, corpus, ranked[:row["expanded_turn_count_m"]])
                if not old:
                    arms["naive_rag"].update(naive_rag_recall_at_m=arms["arm3_on"]["naive_rag_recall_at_m"],
                                             naive_rag_recall_at_m_off=arms["arm3_off"]["naive_rag_recall_at_m"],
                                             dense_recall_at_20=phase4.recall(q, corpus, ranked[:20]),
                                             dense_recall_at_26=phase4.recall(q, corpus, ranked[:26]))
                for name, row in arms.items():
                    if name == "v3_2" and q.ref in archived_judges:
                        scored = archived_judges[q.ref]
                        row.update(judge_correct=scored["correct"], judge_tokens=0,
                                   judge_checkpoint_id=scored["question_id"], historical_judge_tokens=scored["tokens"],
                                   judge_source="v4.0d temperature=0 frozen-answer checkpoint")
                    else:
                        await judge_answer(judge, judgments, q, row)
                        row["judge_source"] = "v4.0e temperature=0 checkpoint"
                checkpoint.save({"question_id": q.ref, "benchmark": q.benchmark, "corpus_id": q.corpus,
                    "task": q.task, "evidence_ids": list(q.evidence), "evidence_unit": q.evidence_unit,
                    "disputed_reference": phase4.is_disputed_reference(q), "question": q.text, "answer": q.answer,
                    "historical_amortized_tokens": historical_share + (index < historical_remainder),
                    "new_consolidation_amortized_tokens": new_share + (index < new_remainder), "results": arms})
                print(f"{stage}: {q.ref} | {budget.charged:,}/{TOKEN_LIMIT:,} DeepSeek tokens committed", flush=True)


def extended_summary(cases, arm):
    summary = summarize(cases, arm)
    keys = ("dense_recall_at_20", "dense_recall_at_26") if arm == "naive_rag" else ("pre_rerank_recall_at_26",)
    for key in keys:
        values = [case["results"][arm][key] for case in cases
                  if case["results"].get(arm, {}).get(key) is not None]
        summary[key] = {"value": mean(values) if values else None, "denominator": len(values)}
    return summary


def extended_pairs(cases, treatment, comparator):
    result = paired(cases, treatment, comparator)
    for row, case in zip(result["rows"], cases, strict=True):
        for cutoff in (20, 26):
            field = f"pre_rerank_recall_at_{cutoff}"
            row[f"trial_r{cutoff}"] = case["results"][treatment].get(field)
            row[f"control_r{cutoff}"] = case["results"][comparator].get(field)
    return result


def focused_evidence(case):
    source = FOCUS_EVIDENCE[case["question_id"]]
    current, frozen = (case["results"][name] for name in ("arm3_on", "v3_2"))
    return {"evidence_source": source, "current_answer": current["hypothesis"],
            "frozen_answer": frozen["hypothesis"], "current_judge": current["judge_correct"],
            "frozen_judge": frozen["judge_correct"], "current_provider_calls": current["provider_calls"],
            "current_tool_calls": current["tool_calls"], "current_foreground_tokens": current["foreground_tokens"],
            "current_injected": source in current["injected_source_ids"],
            "frozen_injected": source in frozen["injected_source_ids"],
            "rerank_successful_requests": current["rerank_successful_requests"],
            "post_rerank_shortlist": [row for row in current["post_rerank_shortlist"]
                                      if source in (row["source_id"], row["paired_source_id"])],
            "trace": [event for event in current["evidence_trace"] if event.get("source_id") == source]}


async def public_stage(stage, questions, setup, budget, signature, archive, frozen_m, archived_judges):
    checkpoint = CaseCheckpoint(STATE / f"{stage}.jsonl", signature)
    answers = CaseCheckpoint(STATE / f"{stage}.answers.jsonl", signature)
    judgments = CaseCheckpoint(STATE / "judgments.jsonl", signature)
    clusters = defaultdict(list)
    for question in questions:
        clusters[question.corpus].append(question)
    errors = []
    old = stage.startswith("old-")
    for bundle in clusters.values():
        if all(q.ref in checkpoint.cases for q in bundle):
            continue
        first = bundle[0]
        try:
            budget.check()
            if old:
                authority = authority_path(DATA, first)
                with TemporaryDirectory(prefix="memweave-v40e-old-") as temporary:
                    copy = Path(temporary) / "corpus"
                    phase4.copy_cached_corpus(authority.parent, copy, authority.name, "qdrant",
                        DATA / "replay-cache-longmemeval-v3" if first.benchmark == "longmemeval" else None)
                    await evaluate_corpus(stage, bundle, copy, setup, budget, checkpoint, answers, judgments, archive,
                                          frozen_m, archived_judges)
            else:
                await evaluate_corpus(stage, bundle, holdout_path(), setup, budget, checkpoint, answers, judgments,
                                      archive, frozen_m, archived_judges)
        except (BenchmarkStopped, ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
            reason = (str(exc) if isinstance(exc, (BenchmarkStopped, ValueError, RuntimeError)) else type(exc).__name__)
            errors.append({"corpus_id": first.corpus, "reason": budget.stop_reason or reason})
            if budget.stop_reason:
                break
    cases = [checkpoint.cases[q.ref] for q in questions if q.ref in checkpoint.cases]
    arms = ("v3_2", "arm3_on") if old else ARMS
    comparisons = [("arm3_on", "v3_2")] if old else [("arm3_on", "arm3_off"), ("arm3_on", "naive_rag"), ("arm3_off", "naive_rag")]
    complete = len(cases) == len(questions) and not errors
    summary = {arm: extended_summary(cases, arm) for arm in arms}
    token_limits = QUERY_GATES.get(stage)
    token_gate = None if token_limits is None else (
        complete and summary["arm3_on"]["all_foreground_tokens_provider_counted"]
        and summary["arm3_on"]["foreground_tokens"] <= token_limits[0]
    )
    if old:
        historical = sum(row["historical_amortized_tokens"] for row in cases)
        cache = None
    else:
        historical = LEGACY_CONV41_TOKENS
        cache = cache_snapshot(holdout_path() / "benchmark.db")
        cache.update({"baseline_job_counts": LEGACY_JOBS, "baseline_ledger_tokens": historical,
                      "new_local_ledger_tokens": cache["local_consolidation_ledger_tokens"] - historical,
                      "path": holdout_path().as_posix()})
    return {"expected": len(questions), "completed": len(cases), "complete": complete,
            "missing_paired_judge_ids": [q.ref for q in questions if q.ref not in checkpoint.cases],
            "unpaired_answer_ids": [key for key in answers.cases if key.rsplit(":", 1)[0] not in checkpoint.cases],
            "cases": cases, "errors": errors, "summary": summary,
            "foreground_hard_limit": token_limits[0] if token_limits else None,
            "foreground_preferred_limit": token_limits[1] if token_limits else None,
            "foreground_token_gate_pass": token_gate,
            "focused_evidence": {case["question_id"]: focused_evidence(case) for case in cases
                                 if case["question_id"] in FOCUS_EVIDENCE},
            "cluster_pairs": {cluster: {f"{a}_vs_{b}": extended_pairs(
                [row for row in cases if row["corpus_id"] == cluster], a, b) for a, b in comparisons} for cluster in clusters},
            "pairs": {f"{a}_vs_{b}": extended_pairs(cases, a, b) for a, b in comparisons},
            "historical_amortized_tokens": historical,
            "new_consolidation_amortized_tokens": sum(row["new_consolidation_amortized_tokens"] for row in cases),
            "consolidation_checkpoint": cache, "bill": budget.snapshot(stage)}


def choose_locomo(questions, report, budget, forecast, prior_costs):
    selection_path = STATE / "locomo_selection.json"
    if selection_path.exists():
        selection = json.loads(selection_path.read_text(encoding="utf-8"))
        by_ref = {q.ref: q for q in questions}
        return [by_ref[ref] for ref in selection["question_ids"]], selection["status"]
    if budget.stop_reason or any(not report["stages"].get(name, {}).get("complete") for name in MANDATORY_STAGES):
        return [], "unverified"
    remaining = TOKEN_LIMIT - budget.charged
    if remaining >= forecast:
        selected, status = list(questions), "full_cohort"
    else:
        # Admission still reserves each request. Leave room beyond the archived billed estimate for
        # a long generation request's conservative UTF-8 and output reservation.
        spot = next((refs for refs in reversed(LOCOMO_SPOT_GROUPS)
                     if all(ref in prior_costs for ref in refs) and remaining >= 12_000 + sum(prior_costs[r] for r in refs)), ())
        by_ref = {q.ref: q for q in questions}
        selected, status = [by_ref[ref] for ref in spot], "spot_check" if spot else "unverified"
    if selected:
        qa_live.write_report(selection_path, {"question_ids": [q.ref for q in selected], "status": status})
    return selected, status


async def run(prepared):
    setup, old, conv41, archive, frozen_m, manifest, signature, archived_judges, locomo_forecast, locomo_costs = prepared
    STATE.mkdir(exist_ok=True)
    with run_lock(STATE / "lock"):
        signature_path = STATE / "signature"
        if signature_path.exists():
            if signature_path.read_text(encoding="utf-8") != signature:
                raise ValueError("Live evaluation inputs differ from the saved run")
        else:
            if OUTPUT.exists() or (STATE / "provider_ledger.jsonl").exists():
                raise ValueError("An existing v4.0e live artifact has no matching evaluation signature")
            signature_path.write_text(signature, encoding="utf-8")
        report = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {
            "signature": signature, "holdout_manifest_sha256": manifest, "stages": {},
            "judge": {"temperature": 0, "revision": phase4.JUDGE_REVISION, "model": setup.consolidation.model,
                      "source": "New arms use v4.0e judgments. Only matching v3.2 frozen answers may use v4.0d judgments.",
                      "archived_frozen_verdicts_available": len(archived_judges),
                      "archived_frozen_verdicts_path": PREVIOUS_JUDGMENTS.as_posix() if archived_judges else None},
            "rerank_model": setup.rerank.model,
            "billing": "The 360,000-token cap includes new DeepSeek Chat, consolidation and Judge attempts only.",
            "conv41_historical_consolidation_tokens": LEGACY_CONV41_TOKENS,
        }
        if report["signature"] != signature:
            raise ValueError("The saved report does not match this live run")
        budget = Budget(STATE / "provider_ledger.jsonl", setup)
        for stage in STAGE_NAMES:
            saved = report["stages"].get(stage, {})
            if saved.get("complete") or saved.get("spot_check_complete"):
                continue
            if stage.startswith("qa_"):
                result = await qa_stage(stage, setup, budget)
            else:
                selected = conv41 if stage == "conv-41" else [q for q in old if q.benchmark == stage[4:]]
                if stage != "old-locomo":
                    result = await public_stage(stage, selected, setup, budget, signature, archive, frozen_m, archived_judges)
                else:
                    cohort = selected
                    selected, status = choose_locomo(cohort, report, budget, locomo_forecast, locomo_costs)
                    if selected:
                        result = await public_stage(stage, selected, setup, budget, signature, archive, frozen_m, archived_judges)
                    else:
                        result = {"completed": 0, "complete": False, "cases": [], "bill": budget.snapshot(stage),
                                  "error": budget.stop_reason or "Optional LoCoMo run lacked mandatory completion or request capacity"}
                    result.update({"status": status, "expected": len(cohort), "selected_count": len(selected),
                                   "selected_question_ids": [q.ref for q in selected],
                                   "unselected_question_ids": [q.ref for q in cohort if q not in selected],
                                   "v4_0d_chat_and_judge_forecast": locomo_forecast,
                                   "remaining_budget": TOKEN_LIMIT - budget.charged})
                    if status == "spot_check":
                        result.update(spot_check_complete=result["complete"], complete=False, foreground_token_gate_pass=None)
            report["stages"][stage] = result
            report["deepseek_budget"] = budget.snapshot()
            report["mandatory_complete"] = all(report["stages"].get(name, {}).get("complete", False) for name in MANDATORY_STAGES)
            report["complete"] = all(report["stages"].get(name, {}).get("complete", False) for name in STAGE_NAMES)
            qa_live.write_report(OUTPUT, report)
            print(f"{stage}: {result['completed']}/{result['expected']} | {budget.charged:,}/{TOKEN_LIMIT:,}", flush=True)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Submit provider requests after preflight")
    args = parser.parse_args()
    try:
        prepared = preflight()
        if not args.execute:
            print(f"Preflight passed: 26 frozen pairs, 15 conv-41 triples, 24 live QA cases, {TOKEN_LIMIT:,} new tokens")
            return 0
        return int(not asyncio.run(run(prepared))["complete"])
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Live evaluation blocked: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
