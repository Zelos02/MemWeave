"""Compare the same frozen questions with capped and append-only rerank pools."""

import argparse
import asyncio
import json
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from eval.v4_0a_shadow import (
    CONTEXT_WINDOW, OUTPUT_TOKENS, SAMPLE_GROUPS, Assembler, LexicalMemoryService, Settings,
    SQLiteRepository, TokenCounter, assembled_arm, audit_authority, authority_path, cached_repository,
    case_scope, gate_results, read_inputs, recall, replay, source_units, summarize, trace_dict,
)


BASELINE_CAP = 20
EXPANDED_CAP = 26
TIMINGS = ("ppr_ms", "graph_cold_ms", "graph_connection_ms", "graph_sql_ms", "graph_construct_ms")


def candidate_key(item):
    return ("memory", item.memory_id) if item.memory_id else ("turn", item.turn_id)


def measure_arm(repo, question, corpus, telemetry, route, cap):
    trace = telemetry.evidence_trace
    pool = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
    if len(pool) > cap or [item.rank for item in pool] != list(range(1, len(pool) + 1)):
        raise ValueError(f"Expected contiguous pre-rerank ranks within the {cap}-candidate cap")
    top = telemetry.candidates[:5]
    primary = [item.turn_id for item in top]
    expanded = list(dict.fromkeys(key for item in top for key in (item.turn_id, item.paired_turn_id) if key))
    injected = [item.turn_id for item in telemetry.injected]
    graph_events = [item for item in (*pool, *telemetry.candidates) if item.graph_rank is not None]
    stats = [event.model_dump(exclude_none=True) for event in trace if event.stage == "graph_summary"]
    if any(event.get("drop_reason") == "entity_graph_unavailable" for event in stats):
        raise RuntimeError("The graph arm fell back during the offline comparison")
    if cap == EXPANDED_CAP and (len(stats) != 1 or any(stats[0].get(field) is None for field in TIMINGS)):
        raise RuntimeError("The graph arm did not report its cold and per-stage timings")
    violations = [item.memory_id or item.turn_id for item in telemetry.candidates
                  if (item.rrf_score or 0) != (item.fts_rrf or 0) + (item.dense_rrf or 0)]
    data = {
        "primary_recall_at_5": recall(question, corpus, primary),
        "paired_recall_at_5": recall(question, corpus, expanded),
        "injection_hit_rate": recall(question, corpus, injected),
        "primary_sources": source_units(question, corpus, primary),
        "paired_sources": source_units(question, corpus, expanded),
        "injected_sources": source_units(question, corpus, injected),
        "expanded_turn_count_m": len(expanded),
        "assembly_layer_tokens": telemetry.layers,
        "pre_rerank": [trace_dict(item, corpus) for item in pool],
        "pre_rerank_pool_size": len(pool),
        "graph_summary": stats,
        "graph_trace": [trace_dict(event, corpus) for event in trace if event.stage in {"graph_channel", "graph_eligibility"}],
        "rrf_violations": violations,
    }
    for size in (BASELINE_CAP, EXPANDED_CAP):
        ids = [item.turn_id for item in pool[:size] if item.turn_id]
        data[f"pre_rerank_recall_at_{size}"] = recall(question, corpus, ids)
        data[f"pre_rerank_sources_at_{size}"] = source_units(question, corpus, ids)
    data["pre_rerank_sources"] = data[f"pre_rerank_sources_at_{BASELINE_CAP}"]
    return {**data, **audit_authority(repo, question, route, corpus, graph_events, telemetry.injected)}, pool, top


def historical_gold(question, corpus, frozen):
    if frozen is None:
        return []
    expected = set(question.evidence)
    return [
        {"source": ref, "channel": event["stage"], "historical_rank": event["rank"]}
        for event in frozen["results"]["MemWeave"]["evidence_trace"] if event.get("drop_reason") == "channel_limit"
        for ref in source_units(question, corpus, [event.get("turn_id")]) if ref in expected
    ]


async def measure_case(repo, services, assembler, settings, question, corpus, blocks, memories, frozen):
    arms, pools, shortlists = {}, {}, {}
    for name, cap in (("off", BASELINE_CAP), ("on", EXPANDED_CAP)):
        telemetry, route = await assembled_arm(repo, services[name], assembler, settings, question, corpus, blocks, memories)
        arms[name], pool, shortlist = measure_arm(repo, question, corpus, telemetry, route, cap)
        pools[name] = [candidate_key(item) for item in pool]
        shortlists[name] = [candidate_key(item) for item in shortlist]

    drops = historical_gold(question, corpus, frozen)
    previously_dropped = {event["source"] for event in drops}
    gold = set(question.evidence)
    findings = {}
    for size in (BASELINE_CAP, EXPANDED_CAP):
        source_key = f"pre_rerank_sources_at_{size}"
        gained = gold.intersection(set(arms["on"][source_key]) - set(arms["off"][source_key]))
        graph_ids = [item.get("turn_id") for item in arms["on"]["pre_rerank"][:size] if item.get("graph_rank") is not None]
        from_graph = gained.intersection(source_units(question, corpus, graph_ids))
        findings[f"new_graph_gold_at_{size}"] = sorted(from_graph)
        findings[f"recovered_historical_channel_limit_gold_at_{size}"] = sorted(from_graph & previously_dropped)

    baseline_count = len(pools["off"])
    on_prefix = pools["on"][:baseline_count]
    new_candidates = pools["on"][baseline_count:]
    appended_events = arms["on"]["pre_rerank"][baseline_count:]
    return {
        "question_id": question.ref, "benchmark": question.benchmark, "corpus_id": question.corpus,
        "task": question.task, "evidence_unit": question.evidence_unit, "evidence_ids": list(question.evidence),
        "status": "ok", "query_mode": route.mode, "arms": arms,
        "historical_channel_limit_gold": drops,
        "recovered_historical_channel_limit_gold": findings[f"recovered_historical_channel_limit_gold_at_{BASELINE_CAP}"],
        **findings,
        "pool_contract": {
            "top5_prefix_equal": on_prefix[:5] == pools["off"][:5],
            "top20_prefix_equal": on_prefix == pools["off"],
            "added_count": len(new_candidates),
            "append_only_graph_nominations": len(set(new_candidates)) == len(new_candidates)
            and not set(new_candidates).intersection(pools["off"])
            and all(event.get("graph_rank") is not None for event in appended_events),
            "primary_top5_equal": shortlists["on"] == shortlists["off"],
        },
    }


def summarize_comparison(cases):
    result = summarize(cases)
    valid = [case for case in cases if case["status"] == "ok"]
    annotated = [case for case in valid if case["evidence_ids"]]
    metric = f"pre_rerank_recall_at_{EXPANDED_CAP}"
    for arm in ("off", "on"):
        result["metrics"][arm][metric] = mean(case["arms"][arm][metric] for case in annotated) if annotated else None
    result["delta"][metric] = round(result["metrics"]["on"][metric] - result["metrics"]["off"][metric], 12) if annotated else None
    result["pool_contract"] = {
        key: [case["question_id"] for case in valid if not case["pool_contract"][value]]
        for key, value in (
            ("top5_prefix_displaced", "top5_prefix_equal"),
            ("top20_prefix_displaced", "top20_prefix_equal"),
            ("non_graph_or_duplicate_appends", "append_only_graph_nominations"),
            ("primary_top5_changed", "primary_top5_equal"),
        )
    }
    result["pool_contract"]["added_candidates"] = sum(case["pool_contract"]["added_count"] for case in valid)
    result["pool_contract"]["cases_with_appends"] = sum(case["pool_contract"]["added_count"] > 0 for case in valid)
    for key in ("new_graph_gold_at_26", "recovered_historical_channel_limit_gold_at_26"):
        result[key] = {case["question_id"]: case[key] for case in valid if case[key]}
    return result


def frozen_local_equivalence(groups, frozen):
    fields = ("primary_sources", "paired_sources", "injected_sources", "expanded_turn_count_m", "assembly_layer_tokens")
    checks = {}
    for name, group in groups.items():
        baseline = {case["question_id"]: case for case in frozen["groups"][name]["cases"]}
        failures = []
        for case in group["cases"]:
            ref = case["question_id"]
            earlier = baseline.get(ref)
            if case["status"] != "ok" or earlier is None or earlier["status"] != "ok":
                failures.append([ref, "case", "unavailable"])
                continue
            failures.extend([ref, arm, key] for arm in ("on", "off") for key in fields
                            if case["arms"][arm][key] != earlier["arms"][arm][key])
        checks[name] = {"cases": len(group["cases"]), "local_assembly_mismatches": failures}
    return checks


async def measure_groups(data_dir, report_dir):
    questions, groups, historic, manifest_hash = read_inputs(data_dir, report_dir)
    configured = Settings.from_env()
    counter = TokenCounter(configured.token_encoding, calibrated=True)
    settings = Settings(max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS, retrieval_limit=configured.retrieval_limit)
    assembler = Assembler(counter, CONTEXT_WINDOW, OUTPUT_TOKENS)
    evaluated = {}
    with TemporaryDirectory(prefix="memweave-v40e-shadow-") as directory:
        temp = Path(directory)
        for group_name, references in groups.items():
            by_corpus = defaultdict(list)
            for key in references:
                by_corpus[questions[key].corpus].append(questions[key])
            graph_sizes, cases = {}, []
            for cluster, bundle in by_corpus.items():
                first = bundle[0]
                cached = group_name == "old_regression"
                database = authority_path(data_dir, first) if cached else temp / f"{cluster}.sqlite"
                handle = cached_repository(database) if cached else nullcontext(SQLiteRepository(database))
                with handle as repo:
                    try:
                        repo.initialize()
                        scope = case_scope(first)
                        corpus = await replay(first, scope, repo, counter, reuse=cached, enqueue_consolidation=False)
                        blocks, memories = repo.get_core_blocks(scope), repo.list_memories(scope)
                        if not cached and (memories or repo.job_usage().total_tokens
                                           or any(repo.job_counts()[name] for name in ("pending", "running", "failed"))):
                            raise RuntimeError("Unseen shadow must remain raw-only with no runnable consolidation jobs")
                        services = {arm: LexicalMemoryService(repo, None, None, enable_entity_graph=(arm == "on"))
                                    for arm in ("off", "on")}
                        graph_sizes[cluster] = await services["on"].backfill_entity_graph(scope)
                    except Exception as exc:
                        cases.extend({"question_id": q.ref, "corpus_id": cluster, "status": "error",
                                      "error": f"{type(exc).__name__}: {exc}"} for q in bundle)
                    else:
                        for q in bundle:
                            try:
                                cases.append(await measure_case(repo, services, assembler, settings, q, corpus, blocks,
                                                                memories, historic.get(q.ref)))
                            except Exception as exc:
                                cases.append({"question_id": q.ref, "corpus_id": cluster, "status": "error",
                                              "error": f"{type(exc).__name__}: {exc}"})
                    finally:
                        repo.close()
                print(f"{group_name} {cluster}: {len(cases)}/{len(references)}", flush=True)
            evaluated[group_name] = {
                "summary": summarize_comparison(cases), "graph_sizes": graph_sizes, "cases": cases,
                "by_corpus": {cluster: summarize_comparison([row for row in cases if row["corpus_id"] == cluster])
                              for cluster in by_corpus},
            }
    return evaluated, manifest_hash, settings.retrieval_limit


async def run(data_dir, report_dir):
    groups, manifest_hash, retrieval_limit = await measure_groups(data_dir, report_dir)
    gates, _ = gate_results(groups)
    combined = summarize_comparison([case for key in SAMPLE_GROUPS for case in groups[key]["cases"]])
    with (report_dir / "v4_0d_shadow_results.json").open(encoding="utf-8") as stream:
        frozen = json.load(stream)
    floor = frozen["groups"]["old_regression"]["summary"]["metrics"]["off"]["injection_hit_rate"]
    old = groups["old_regression"]["summary"]
    injection = old["metrics"]["on"]["injection_hit_rate"]
    passes_injection = injection is not None and injection >= floor
    if not passes_injection:
        gates["1_old_channel_limit_rescue_and_no_net_loss"] = "FAIL"
    pool = combined["pool_contract"]
    preserved = not combined["errors"] and not any(pool[key] for key in (
        "top5_prefix_displaced", "top20_prefix_displaced", "non_graph_or_duplicate_appends",
    ))
    recall_26 = "pre_rerank_recall_at_26"
    holdout = [groups[name]["summary"] for name in SAMPLE_GROUPS[1:]]
    holdout_metrics = (recall_26, "primary_recall_at_5")
    expanded_gate1 = (preserved and not old["errors"] and passes_injection
                      and bool(old["recovered_historical_channel_limit_gold_at_26"])
                      and old["delta"][recall_26] is not None and old["delta"][recall_26] > 0)
    expanded_gate2 = (preserved and all(not group["errors"] and all(
        group["delta"][key] is not None and group["delta"][key] >= 0 for key in holdout_metrics
    ) for group in holdout) and any(group["delta"][key] > 0 for group in holdout for key in holdout_metrics))
    pending_gate4 = {"4_real_pg_and_offline_regressions": "PENDING"}
    acceptance = {**gates, "1_old_channel_limit_rescue_and_no_net_loss": "PASS" if expanded_gate1 else "FAIL"}
    return {
        "provider_requests": 0, "manifest_sha256": manifest_hash, "context_window": CONTEXT_WINDOW,
        "output_tokens": OUTPUT_TOKENS, "retrieval_limit": retrieval_limit,
        "rerank_caps": {"off": BASELINE_CAP, "on": EXPANDED_CAP},
        "old_injection_floor": floor, "groups": groups, "combined": combined,
        "append_only_pool_contract": "PASS" if preserved else "FAIL",
        "frozen_v4_0d_local_equivalence": frozen_local_equivalence(groups, frozen),
        "gate_policy": {
            "1": "Original OFF prefix is unchanged. Complete ON pool recall strictly improves and recovers historical channel-limit evidence, with injection at or above the frozen floor.",
            "2": "Fixed R@20 and Primary R@5 must be nonnegative for both unseen benchmarks, with at least one strict improvement.",
        },
        "shadow_gates": {**acceptance, **pending_gate4},
        "fixed_cutoff_gates": {**gates, **pending_gate4},
        "expanded_pool_gate_diagnostics": {
            "1_old_channel_limit_rescue_and_no_net_loss_at_26": "PASS" if expanded_gate1 else "FAIL",
            "2_unseen_nonnegative_and_at_least_one_gain_at_26": "PASS" if expanded_gate2 else "FAIL",
            "3_ppr_latency_and_authority": gates["3_ppr_latency_and_authority"],
            **pending_gate4,
        },
        "metrics": {
            "pre_rerank_at_20": "Recall at the first 20 actual candidate slots in each arm, before pairing or diversification.",
            "pre_rerank_at_26": "Recall at the first 26 actual candidate slots. OFF retains its cap of 20. Gate 1 uses these complete pools; Gate 2 remains fixed at 20.",
            "injection": "Actual local final assembly, excluding hypothetical model-initiated tool calls.",
            "timing": "Cold includes seed extraction, a new application-uncached indexed read and local PPR. Host filesystem caches are left in their normal state.",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v4_0e_shadow_results.json"))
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
