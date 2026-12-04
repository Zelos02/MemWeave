"""Run the frozen 68-question four-arm retrieval shadow without provider clients."""

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from eval.v4_0a_shadow import (
    CONTEXT_WINDOW, OUTPUT_TOKENS, SAMPLE_GROUPS, Assembler, LexicalMemoryService, Settings,
    SQLiteRepository, TokenCounter, assembled_arm, audit_authority, authority_path, cached_repository,
    case_scope, measure_stats, read_inputs, recall, replay, source_units, trace_dict,
)
from eval.v4_0e_shadow import candidate_key


ARM_FLAGS = {
    "base": (False, False),
    "arm3": (True, False),
    "arm4": (False, True),
    "arm3_4": (True, True),
}
CUTOFFS = (20, 26, 32)
METRICS = (
    *(f"pre_rerank_recall_at_{size}" for size in CUTOFFS),
    "primary_recall_at_5", "paired_recall_at_5", "injection_hit_rate",
)
COLLECTED_TEMPORAL_TIMINGS = (
    "temporal_read_ms", "temporal_elapsed_ms", "temporal_connection_ms", "temporal_sql_ms", "temporal_construct_ms",
    "temporal_anchor_read_ms", "temporal_visibility_ms", "temporal_scoring_ms",
)
AUTHORITY_CHECKS = ("scope_or_visibility_failures", "inactive_failures", "rrf_violations")
PAIR_BASELINES = {"arm4": "base", "arm3_4": "arm3"}
FOCUS_QUESTIONS = (
    "conv-42:16", "gpt4_2f8be40d", "conv-26:11", "conv-26:85", "conv-26:153", "conv-26:0",
    "conv-26:1", "conv-26:5", "conv-26:6", "conv-41:1", "conv-41:20", "conv-41:63", "conv-42:6",
    "conv-42:29", "gpt4_59149c77", "gpt4_7ca326fa", "dcfa8644",
)


def count_reads(repo):
    calls = Counter()
    for name in ("temporal_read_snapshot", "get_latest_recorded_ms", "search_temporal_spans", "get_temporal_targets"):
        original = getattr(repo, name)

        def counted(*args, name=name, original=original, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)

        setattr(repo, name, counted)
    return calls


def arm_result(repo, question, corpus, telemetry, route, arm, reads):
    graph, temporal = ARM_FLAGS[arm]
    cap = 20 + 6 * (graph + temporal)
    trace = telemetry.evidence_trace
    prepool = sorted((row for row in trace if row.stage == "pre_rerank"), key=lambda row: row.rank)
    if len(prepool) > cap or [row.rank for row in prepool] != list(range(1, len(prepool) + 1)):
        raise ValueError(f"Invalid pre-rerank ranks for {arm} (cap {cap})")
    graph_summary = [row.model_dump(exclude_none=True) for row in trace if row.stage == "graph_summary"]
    temporal_summary = [row.model_dump(exclude_none=True) for row in trace if row.stage == "temporal_summary"]
    joint_summary = [row.model_dump(exclude_none=True) for row in trace if row.stage == "auxiliary_summary"]
    if any("unavailable" in (row.get("drop_reason") or "") for row in (*graph_summary, *temporal_summary)):
        raise RuntimeError(f"A retrieval channel fell back in {arm}")
    if graph and (len(graph_summary) != 1 or graph_summary[0].get("graph_cold_ms") is None):
        raise RuntimeError(f"Missing graph cold-start sample in {arm}")
    graph_cold = graph_summary[0]["graph_cold_ms"] if graph_summary else 0.0
    expected_temporal = temporal and route.temporal_query is not None
    if expected_temporal and (len(temporal_summary) != 1 or any(
            temporal_summary[0].get(field) is None for field in ("temporal_read_ms", "temporal_elapsed_ms"))):
        raise RuntimeError(f"Missing temporal cold-start sample in {arm}")
    if graph and expected_temporal:
        if len(joint_summary) != 1 or joint_summary[0].get("temporal_joint_elapsed_ms") is None:
            raise RuntimeError("Missing parallel graph and temporal wall time")
        combined_cold_ms = joint_summary[0]["temporal_joint_elapsed_ms"]
    else:
        combined_cold_ms = temporal_summary[0]["temporal_elapsed_ms"] if temporal_summary else graph_cold
    top = telemetry.candidates[:5]
    primary = [row.turn_id for row in top]
    expanded = list(dict.fromkeys(key for row in top for key in (row.turn_id, row.paired_turn_id) if key))
    injected = [row.turn_id for row in telemetry.injected]
    audited = [row for row in (*prepool, *telemetry.candidates)
               if row.graph_rank is not None or row.temporal_rank is not None]
    violations = [row.memory_id or row.turn_id for row in telemetry.candidates
                  if row.rrf_score != (row.fts_rrf or 0) + (row.dense_rrf or 0)]
    result = {
        "pre_rerank": [trace_dict(row, corpus) for row in prepool],
        "pre_rerank_pool_size": len(prepool),
        "primary_recall_at_5": recall(question, corpus, primary),
        "paired_recall_at_5": recall(question, corpus, expanded),
        "injection_hit_rate": recall(question, corpus, injected),
        "primary_sources": source_units(question, corpus, primary),
        "paired_sources": source_units(question, corpus, expanded),
        "injected_sources": source_units(question, corpus, injected),
        "expanded_turn_count_m": len(expanded),
        "assembly_layer_tokens": telemetry.layers,
        "primary_top5_keys": [candidate_key(row) for row in top],
        "graph_summary": graph_summary,
        "temporal_summary": temporal_summary,
        "auxiliary_summary": joint_summary,
        "temporal_trace": [trace_dict(row, corpus) for row in trace
                           if row.stage in {"temporal_channel", "temporal_eligibility"}],
        "temporal_storage_reads": dict(reads),
        "combined_cold_ms": combined_cold_ms,
        "rrf_violations": violations,
        **audit_authority(repo, question, route, corpus, audited, telemetry.injected),
    }
    for size in CUTOFFS:
        ids = [row.turn_id for row in prepool[:size] if row.turn_id]
        result[f"pre_rerank_recall_at_{size}"] = recall(question, corpus, ids)
        result[f"pre_rerank_sources_at_{size}"] = source_units(question, corpus, ids)
    return result, prepool


def prefix_violations(arms, pools):
    violations = []
    for enabled, disabled, channel in (("arm3", "base", "graph_rank"), ("arm4", "base", "temporal_rank"),
                                       ("arm3_4", "arm3", "temporal_rank")):
        prefix = pools[disabled]
        appended = pools[enabled][len(prefix):]
        if pools[enabled][:len(prefix)] != prefix:
            violations.append(f"{enabled} changed {disabled} prefix")
        if (len(appended) > 6 or len(set(appended)) != len(appended) or set(appended).intersection(prefix)
                or any(row.get(channel) is None for row in arms[enabled]["pre_rerank"][len(prefix):])):
            violations.append(f"{enabled} appended invalid {channel} nominations")
    return violations


def timed_gold_gains(question, corpus, arms, prepool):
    gold = set(question.evidence)
    changes = {}
    for enabled, disabled in PAIR_BASELINES.items():
        temporal_turns = [row.turn_id for row in prepool[enabled] if row.temporal_rank is not None and row.turn_id]
        known = set(arms[disabled]["pre_rerank_sources_at_32"])
        changes[enabled] = sorted((gold & set(source_units(question, corpus, temporal_turns))) - known)
    return changes


def order_signature(arm):
    return [(row.get("memory_id"), row.get("source_ref"), row.get("slot_key"), row.get("graph_rank"), row.get("graph_score"))
            for row in arm["pre_rerank"]]


LOCAL_FIELDS = ("primary_sources", "paired_sources", "injected_sources", "expanded_turn_count_m", "assembly_layer_tokens")


async def measure_case(repo, services, calls, assembler, settings, question, corpus, blocks, memories, frozen):
    arms, prepool = {}, {}
    for arm, service in services.items():
        calls.clear()
        telemetry, route = await assembled_arm(repo, service, assembler, settings, question, corpus, blocks, memories)
        arms[arm], prepool[arm] = arm_result(repo, question, corpus, telemetry, route, arm, calls)
    pools = {arm: [candidate_key(row) for row in pool] for arm, pool in prepool.items()}
    triggered = route.temporal_query is not None
    violations = prefix_violations(arms, pools)
    frozen_mismatches, non_temporal_mismatches = [], []
    for arm, old_arm in (("base", "off"), ("arm3", "on")):
        previous = frozen["arms"][old_arm]
        current = arms[arm]
        fields = (*METRICS[:2], *METRICS[3:], *LOCAL_FIELDS)
        frozen_mismatches.extend(f"{arm}.{key}" for key in fields if current[key] != previous[key])
        if order_signature(current) != order_signature(previous):
            frozen_mismatches.append(f"{arm}.pre_rerank_order")
    if not triggered:
        for enabled, disabled in PAIR_BASELINES.items():
            fields = (*METRICS, *LOCAL_FIELDS, "primary_top5_keys", "pre_rerank")
            non_temporal_mismatches.extend(f"{enabled}.{key}" for key in fields
                                           if arms[enabled][key] != arms[disabled][key])
    unintended = [arm for arm, (_, enabled) in ARM_FLAGS.items()
                  if (not enabled or not triggered) and any(arms[arm][field] for field in (
                      "temporal_storage_reads", "temporal_summary", "auxiliary_summary",
                  ))]
    return {
        "question_id": question.ref, "question": question.text, "benchmark": question.benchmark,
        "corpus_id": question.corpus, "status": "ok", "query_mode": route.mode,
        "evidence_ids": list(question.evidence), "evidence_unit": question.evidence_unit,
        "temporal_query": asdict(route.temporal_query) if triggered else None,
        "arms": arms,
        "temporal_gold_gained": timed_gold_gains(question, corpus, arms, prepool),
        "prefix_violations": violations,
        "frozen_v4_0e_mismatches": frozen_mismatches,
        "non_temporal_mismatches": non_temporal_mismatches,
        "unintended_temporal_access_arms": unintended,
    }


def timing_stats(values):
    return {**measure_stats(values), "max": max(values) if values else None}


def summarize(cases):
    ok = [case for case in cases if case["status"] == "ok"]
    annotated = [case for case in ok if case["evidence_ids"]]
    triggered = [case for case in ok if case["temporal_query"] is not None]
    metrics = {
        arm: {key: mean(case["arms"][arm][key] for case in annotated) if annotated else None for key in METRICS}
        for arm in ARM_FLAGS
    }
    timings = {}
    for arm, (graph, temporal) in ARM_FLAGS.items():
        timing = {"combined_cold_ms": timing_stats([case["arms"][arm]["combined_cold_ms"] for case in ok])}
        if graph:
            timing["graph_cold_ms"] = timing_stats([case["arms"][arm]["graph_summary"][0]["graph_cold_ms"] for case in ok])
        if temporal:
            for name, subset in (("triggered", triggered), ("all", ok)):
                summaries = [case["arms"][arm]["temporal_summary"] for case in subset]
                timing[name] = {field: timing_stats(
                    [rows[0][field] for rows in summaries if rows and rows[0].get(field) is not None]
                    + [0.0] * sum(not rows for rows in summaries)
                ) for field in COLLECTED_TEMPORAL_TIMINGS}
        timings[arm] = timing
    return {
        "total": len(cases), "ok": len(ok), "errors": len(cases) - len(ok), "annotated": len(annotated),
        "temporal_triggered": len(triggered),
        "metrics": metrics, "timings": timings,
        "temporal_gold_gained": {arm: {case["question_id"]: case["temporal_gold_gained"][arm]
                                       for case in ok if case["temporal_gold_gained"][arm]} for arm in PAIR_BASELINES},
        "safety": {
            **{key: sum(len(case["arms"][arm][key]) for case in ok for arm in ARM_FLAGS) for key in AUTHORITY_CHECKS},
            **{key: {case["question_id"]: case[key] for case in ok if case[key]} for key in (
                "prefix_violations", "frozen_v4_0e_mismatches", "non_temporal_mismatches", "unintended_temporal_access_arms",
            )},
            "non_temporal_read_calls": sum(
                sum(case["arms"][arm]["temporal_storage_reads"].values())
                for case in ok if case["temporal_query"] is None for arm in ARM_FLAGS
            ),
        },
    }


def audit_recall(old, unseen, all_cases):
    comparisons = {}
    for enabled, baseline in PAIR_BASELINES.items():
        metric = f"pre_rerank_recall_at_{26 if enabled == 'arm4' else 32}"
        pool = all_cases["metrics"]
        non_regression = {}
        for name, cohort in (("old_regression", old), ("unseen", unseen)):
            scores = cohort["metrics"]
            non_regression[name] = {
                key: (scores[enabled][key] is not None and scores[baseline][key] is not None
                      and scores[enabled][key] >= scores[baseline][key])
                for key in ("primary_recall_at_5", "injection_hit_rate")
            }
        growth = pool[enabled][metric] is not None and pool[baseline][metric] is not None and pool[enabled][metric] >= pool[baseline][metric]
        comparisons[enabled] = {
            "baseline": baseline, "expanded_metric": metric, "expanded_pool_nonnegative": growth,
            "recovered_temporal_evidence_count": sum(map(len, all_cases["temporal_gold_gained"][enabled].values())),
            "non_regression": non_regression,
        }
    return comparisons


async def run(data_dir, report_dir):
    questions, all_groups, _, manifest_hash = read_inputs(data_dir, report_dir)
    old = json.loads((report_dir / "v4_0e_shadow_results.json").read_text(encoding="utf-8"))
    frozen = {case["question_id"]: case for group in old["groups"].values() for case in group["cases"]}
    configured = Settings.from_env()
    counter = TokenCounter(configured.token_encoding, calibrated=True)
    settings = Settings(max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS, retrieval_limit=configured.retrieval_limit)
    assembler = Assembler(counter, CONTEXT_WINDOW, OUTPUT_TOKENS)
    evaluated = {}
    with TemporaryDirectory(prefix="memweave-v41-shadow-") as directory:
        temp = Path(directory)
        for group, references in all_groups.items():
            by_corpus = defaultdict(list)
            for ref in references:
                by_corpus[questions[ref].corpus].append(questions[ref])
            sizes, cases = {}, []
            for cluster, bundle in by_corpus.items():
                first = bundle[0]
                cached = group == "old_regression"
                handle = (cached_repository(authority_path(data_dir, first)) if cached
                          else nullcontext(SQLiteRepository(temp / f"{cluster}.sqlite")))
                with handle as repo:
                    try:
                        repo.initialize()
                        scope = case_scope(first)
                        corpus = await replay(first, scope, repo, counter, reuse=cached, enqueue_consolidation=False)
                        blocks, memories = repo.get_core_blocks(scope), repo.list_memories(scope)
                        if not cached and (memories or repo.job_usage().total_tokens
                                           or any(repo.job_counts()[name] for name in ("pending", "running", "failed"))):
                            raise RuntimeError("Holdout shadow must stay raw-only without runnable consolidation")
                        services = {arm: LexicalMemoryService(repo, None, None, enable_entity_graph=graph,
                                                             enable_temporal_index=temporal)
                                    for arm, (graph, temporal) in ARM_FLAGS.items()}
                        sizes[cluster] = {
                            "graph": await services["arm3_4"].backfill_entity_graph(scope),
                            "temporal": await services["arm3_4"].backfill_temporal_index(scope),
                        }
                        calls = count_reads(repo)
                        for q in bundle:
                            try:
                                cases.append(await measure_case(repo, services, calls, assembler, settings, q, corpus,
                                                                blocks, memories, frozen[q.ref]))
                            except Exception as exc:
                                cases.append({"question_id": q.ref, "corpus_id": cluster,
                                              "status": "error", "error": f"{type(exc).__name__}: {exc}"})
                    finally:
                        repo.close()
                print(f"{group} {cluster}: {len(cases)}/{len(references)}", flush=True)
            evaluated[group] = {
                "summary": summarize(cases), "index_sizes": sizes, "cases": cases,
                "by_corpus": {cluster: summarize([row for row in cases if row["corpus_id"] == cluster]) for cluster in by_corpus},
            }
    concatenated = [case for name in SAMPLE_GROUPS for case in evaluated[name]["cases"]]
    combined = summarize(concatenated)
    unseen = summarize([case for name in SAMPLE_GROUPS[1:] for case in evaluated[name]["cases"]])
    recall_checks = audit_recall(evaluated["old_regression"]["summary"], unseen, combined)
    shadow_g1 = combined["ok"] == 68 and not any(combined["safety"].values())
    shadow_g2 = combined["ok"] == 68 and all(
        row["expanded_pool_nonnegative"] and row["recovered_temporal_evidence_count"] > 0
        and all(result for group in row["non_regression"].values() for result in group.values())
        for row in recall_checks.values()
    )
    triggers = []
    for case in concatenated:
        if case["status"] != "ok" or case["temporal_query"] is None:
            continue
        row = case["arms"]["arm3_4"]["temporal_summary"][0]
        anchor = row.get("temporal_anchor_ms")
        triggers.append({
            "question_id": case["question_id"], "start_ms": row.get("temporal_query_start_ms"),
            "end_ms": row.get("temporal_query_end_ms"), "anchor_ms": anchor,
            "anchor_date": datetime.fromtimestamp(anchor / 1000, UTC).date().isoformat() if anchor is not None else None,
        })
    timings = combined["timings"]
    temporal_p95 = timings["arm4"]["triggered"]["temporal_elapsed_ms"]["p95"]
    graph_p95 = timings["arm3"]["graph_cold_ms"]["p95"]
    joint_p95 = timings["arm3_4"]["combined_cold_ms"]["p95"]
    shadow_g3 = (combined["ok"] == 68 and temporal_p95 is not None and temporal_p95 <= 10
                 and graph_p95 is not None and graph_p95 <= 15 and joint_p95 is not None and joint_p95 <= 18)
    return {
        "provider_requests": 0, "consolidation_provider_tokens": 0, "manifest_sha256": manifest_hash,
        "context_window": CONTEXT_WINDOW, "output_tokens": OUTPUT_TOKENS, "retrieval_limit": settings.retrieval_limit,
        "arms": {arm: {"enable_entity_graph": graph, "enable_temporal_index": temporal}
                 for arm, (graph, temporal) in ARM_FLAGS.items()},
        "metrics": {
            "recall": "Annotated-question macro average. Cutoffs use the available prefix of each actual pre-rerank pool.",
            "base": "Deterministic lexical FTS with frozen local memories where available. No live query vectors, model reranking or generated answers.",
            "timing": "For triggered arm3_4 queries, combined cold is measured wall time through both parallel channels, including graph authority. For untriggered arm3_4 queries it is the graph cold-start sample.",
            "timing_percentiles": "Nearest rank at each specified percentile. For seven triggered samples, P95 equals the observed maximum.",
            "no_intent": "A skipped temporal channel contributes zero milliseconds to all-question distributions.",
            "inputs": "Old cases use authoritative SQLite clones with prior memories. Unseen cases use fresh raw-only temporary SQLite databases for v4.0e comparability.",
        },
        "groups": evaluated, "combined": combined, "unseen": unseen, "temporal_triggers": triggers,
        "focus_questions": list(FOCUS_QUESTIONS),
        "recall_checks": recall_checks,
        "latency_checks": {
            "arm4_triggered": {"p95_ms": temporal_p95, "limit_ms": 10},
            "arm3_all_questions": {"p95_ms": graph_p95, "limit_ms": 15},
            "arm3_4_all_questions": {"p95_ms": joint_p95, "limit_ms": 18},
        },
        "shadow_checks": {"1_safety": shadow_g1, "2_recall_and_non_regression": shadow_g2, "3_latency": shadow_g3},
        "shadow_gates": {
            "1_correctness_and_safety": "PENDING" if shadow_g1 else "FAIL",
            "2_recall_and_non_regression": "PENDING" if shadow_g2 else "FAIL",
            "3_latency": "PASS" if shadow_g3 else "FAIL",
            "4_full_offline_regressions": "PENDING",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v4_1_shadow_results.json"))
    options = parser.parse_args()
    if options.output.exists():
        parser.error(f"Refusing to overwrite an existing shadow report: {options.output}")
    result = asyncio.run(run(options.data_dir, options.report_dir))
    with options.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(result["shadow_gates"], flush=True)


if __name__ == "__main__":
    main()
