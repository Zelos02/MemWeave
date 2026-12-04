"""Measure the graph channel against matched local baselines, with no provider clients."""

import argparse
import asyncio
import hashlib
import json
import math
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from eval.benchmark_data import dataset_rows, load_questions, longmemeval_question
from eval.phase4 import answer_prompt, recall, replay, source_units
from eval.phase4_diagnose import LexicalMemoryService, cached_repository
from eval.v3_3_replay import DATASETS, authority_path, case_scope
from eval.v4_holdout_manifest import file_hash
from memweave.agent.chat import READ_TOOLS, READ_TOOLS_EN, VERBATIM_REQUEST, ChatAgent
from memweave.config import Settings
from memweave.core.budget import Assembler, TokenCounter, can_cite_source
from memweave.core.language import question_language
from memweave.core.router import route_query
from memweave.schemas import Memory
from memweave.storage.sqlite_store import SQLiteRepository

CONTEXT_WINDOW = 4096
OUTPUT_TOKENS = 640
SAMPLE_GROUPS = ("old_regression", "locomo_holdout", "longmemeval_holdout")
METRICS = ("pre_rerank_recall_at_20", "primary_recall_at_5", "paired_recall_at_5", "injection_hit_rate")


def read_inputs(data_dir, report_dir):
    """Use the existing frozen manifests and online reports to identify questions only."""
    path = report_dir / "v4_holdout_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    digest = manifest.pop("manifest_payload_sha256")
    canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != digest:
        raise ValueError("The frozen holdout manifest payload digest differs")
    for dataset in manifest["source_datasets"].values():
        if file_hash(data_dir / dataset["file"]) != dataset["sha256"]:
            raise ValueError(f"The frozen raw corpus differs: {dataset['file']}")

    old_cases = {}
    for name in DATASETS:
        path_online = report_dir / f"phase4_{name}_live_v3_2.json"
        frozen = json.loads(path_online.read_text(encoding="utf-8"))
        window = frozen["context_windows"]
        if (window["same_budget"], window["output"]) != (CONTEXT_WINDOW, OUTPUT_TOKENS):
            raise ValueError(f"Unexpected frozen window in {path_online.name}")
        old_cases.update({case["question_id"]: case for case in frozen["cases"]})
    holdout = {name: [entry for corpus in group["corpora"] for entry in corpus["questions"]]
               for name, group in manifest["benchmarks"].items()}
    long_ids = {entry["question_id"] for entry in holdout["longmemeval"]}
    long_ids.update(ref for ref, case in old_cases.items() if case["benchmark"] == "longmemeval")
    questions = {q.ref: q for q in load_questions(data_dir / DATASETS["locomo"][0], "locomo")}
    questions.update({row["question_id"]: longmemeval_question(row)
                      for row in dataset_rows(data_dir / DATASETS["longmemeval"][0]) if row["question_id"] in long_ids})
    for ref, case in old_cases.items():
        q = questions[ref]
        if (q.text, q.task, q.evidence, q.evidence_unit) != (case["question"], case["task"],
                                                         tuple(case["evidence_ids"]), case["evidence_unit"]):
            raise ValueError(f"Historical case differs from public metadata: {ref}")
    for benchmark, block in manifest["benchmarks"].items():
        for corpus in block["corpora"]:
            for entry in corpus["questions"]:
                q = questions[entry["question_id"]]
                if (q.benchmark, q.corpus, q.task, q.evidence_unit) != (
                    benchmark, corpus["corpus_id"], entry["task"], entry["evidence_unit"],
                ):
                    raise ValueError(f"Holdout question differs from manifest: {q.ref}")
    groups = {"old_regression": list(old_cases), "locomo_holdout": [e["question_id"] for e in holdout["locomo"]],
              "longmemeval_holdout": [e["question_id"] for e in holdout["longmemeval"]]}
    if tuple(len(group) for group in groups.values()) != (26, 30, 12) or len({ref for group in groups.values() for ref in group}) != 68:
        raise ValueError("The declared 26/30/12 question groups are incomplete or overlap")
    return questions, groups, old_cases, file_hash(path)


async def assembled_arm(repo, service, assembler, settings, question, corpus, blocks, core_memories):
    scope = case_scope(question)
    route = route_query(question.text)
    agent = ChatAgent(service, None, settings, assembler.count)
    user = agent._transient_turn(scope, "user", answer_prompt(question))
    tools = READ_TOOLS_EN if question_language(question.text) == "en" else READ_TOOLS
    active_blocks = [block for block in blocks if route.as_of is None or block.updated_at <= route.as_of]
    trace = []
    prompt = assembler.assemble(user, active_blocks, [], [], [], tools, core_memories, query_mode=route.mode,
                                query=question.text, defer_ranked_core=True, trace=trace)
    ranked, selected, sources, pairs = await service.search_joint(
        scope, question.text, mode=route.mode, as_of=route.as_of, before_seq=None,
        exclude_turn_ids=set(), limit=settings.retrieval_limit, has_memories=bool(core_memories),
        has_history=bool(corpus), trace=trace,
    )
    prompt.telemetry.candidates = ranked
    assembler.add_ranked_core(prompt, user, active_blocks, core_memories, question.text, allow_writes=False)
    if route.mode == "history" and VERBATIM_REQUEST.search(question.text):
        relevant = [row for row in selected if isinstance(row, Memory)]
        endpoints = await agent._history_source_turns(scope, prompt, [*relevant, *core_memories])
        assembler.add_archival(prompt, user, endpoints, {}, allow_full_budget=True)
    assembler.add_archival(prompt, user, selected, sources, pairs=pairs)
    assembler.extend_ranked_core(prompt, user, active_blocks, core_memories, question.text, allow_writes=False)
    assembler.remove_redundant_core(prompt, core_memories, allow_writes=False)
    return prompt.telemetry, route


def trace_dict(event, corpus):
    details = event.model_dump(exclude_none=True)
    if event.turn_id in corpus:
        details["source_ref"] = corpus[event.turn_id].ref
    if event.paired_turn_id in corpus:
        details["paired_source_ref"] = corpus[event.paired_turn_id].ref
    return details


def audit_authority(repo, question, route, corpus, graph_events, injected):
    scope = case_scope(question)
    graph_only_turns = {item.turn_id for item in graph_events if not item.memory_id and item.turn_id}
    graph_only_memories = {item.memory_id for item in graph_events if item.memory_id}
    raw_l3 = {item.turn_id for item in injected if item.kind == "turn" and item.layer == "L3" and item.turn_id}
    audited_turns = graph_only_turns | raw_l3
    visible = {turn.turn_id for turn in repo.get_visible_turns(scope, list(audited_turns), as_of=route.as_of)
               if can_cite_source(turn, scope) and turn.turn_id in corpus}
    memories = repo.get_visible_memories(scope, list(graph_only_memories), route.mode, route.as_of)
    authorized_memories = {item.memory_id for item in memories if can_cite_source(item, scope)}
    inactive_turns = (repo.inactive_source_turn_ids(scope, list(audited_turns))
                      if route.mode == "current" and audited_turns else set())
    stale_memories = {item.memory_id for item in memories if item.status != "active" and route.mode == "current"}
    return {"scope_or_visibility_failures": sorted((audited_turns - visible) | (graph_only_memories - authorized_memories)),
            "inactive_failures": sorted(set(inactive_turns) | stale_memories)}


def arm_result(repo, question, corpus, telemetry, route):
    trace = telemetry.evidence_trace
    prepool = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
    if len(prepool) > 20 or [event.rank for event in prepool] != list(range(1, len(prepool) + 1)):
        raise ValueError("Pre-rerank trace must match the first 20 rerank slots")
    pre_ids = [item.turn_id for item in prepool if item.turn_id]
    top = telemetry.candidates[:5]
    primary = [item.turn_id for item in top]
    expanded = list(dict.fromkeys(key for item in top for key in (item.turn_id, item.paired_turn_id) if key))
    injected = [item.turn_id for item in telemetry.injected]
    graph_events = [item for item in (*prepool, *telemetry.candidates) if item.graph_rank is not None]
    stats = [event.model_dump(exclude_none=True) for event in trace if event.stage == "graph_summary"]
    if any(event.get("drop_reason") == "entity_graph_unavailable" for event in stats):
        raise RuntimeError("The graph arm fell back during the offline comparison")
    component_violations = [item.memory_id or item.turn_id for item in telemetry.candidates if
                            (item.rrf_score or 0) != (item.fts_rrf or 0) + (item.dense_rrf or 0)]
    data = {
        "pre_rerank_recall_at_20": recall(question, corpus, pre_ids),
        "primary_recall_at_5": recall(question, corpus, primary),
        "paired_recall_at_5": recall(question, corpus, expanded),
        "injection_hit_rate": recall(question, corpus, injected),
        "pre_rerank_sources": source_units(question, corpus, pre_ids),
        "primary_sources": source_units(question, corpus, primary),
        "paired_sources": source_units(question, corpus, expanded),
        "injected_sources": source_units(question, corpus, injected),
        "expanded_turn_count_m": len(expanded),
        "assembly_layer_tokens": telemetry.layers,
        "pre_rerank": [trace_dict(item, corpus) for item in prepool],
        "graph_summary": stats,
        "graph_trace": [trace_dict(event, corpus) for event in trace if event.stage in {"graph_channel", "graph_eligibility"}],
        "rrf_violations": component_violations,
    }
    return {**data, **audit_authority(repo, question, route, corpus, graph_events, telemetry.injected)}


async def measure_case(repo, services, assembler, settings, question, corpus, blocks, core_memories, historic):
    rows = {}
    for label, service in services.items():
        telemetry, route = await assembled_arm(repo, service, assembler, settings, question, corpus, blocks, core_memories)
        rows[label] = arm_result(repo, question, corpus, telemetry, route)
        if label == "on" and (len(rows[label]["graph_summary"]) != 1 or any(
                rows[label]["graph_summary"][0].get(field) is None for field in
                ("ppr_ms", "graph_cold_ms", "graph_connection_ms", "graph_sql_ms", "graph_construct_ms"))):
            raise RuntimeError("The graph arm did not report its cold and per-stage timings")
    expected = set(question.evidence)
    historical_drops = []
    if historic:
        for event in historic["results"]["MemWeave"]["evidence_trace"]:
            if event.get("drop_reason") != "channel_limit":
                continue
            refs = source_units(question, corpus, [event.get("turn_id")])
            historical_drops.extend({"source": ref, "channel": event["stage"], "historical_rank": event["rank"]}
                                    for ref in refs if ref in expected)
    gained = expected.intersection(set(rows["on"]["pre_rerank_sources"]) - set(rows["off"]["pre_rerank_sources"]))
    graph_sources = [hit.get("turn_id") for hit in rows["on"]["pre_rerank"] if hit.get("graph_rank") is not None]
    graph_gained = gained.intersection(source_units(question, corpus, graph_sources))
    recovered = graph_gained.intersection(event["source"] for event in historical_drops)
    return {"question_id": question.ref, "benchmark": question.benchmark, "corpus_id": question.corpus,
            "task": question.task, "evidence_unit": question.evidence_unit, "evidence_ids": list(question.evidence),
            "status": "ok", "query_mode": route.mode, "arms": rows,
            "historical_channel_limit_gold": historical_drops, "new_graph_gold_at_20": sorted(graph_gained),
            "recovered_historical_channel_limit_gold": sorted(recovered)}


def measure_stats(values):
    if not values:
        return {"samples": 0, "p50": None, "p95": None}
    values = sorted(values)
    return {"samples": len(values), "p50": values[math.ceil(len(values) * 0.5) - 1],
            "p95": values[math.ceil(len(values) * 0.95) - 1]}


def summarize(cases):
    ok = [row for row in cases if row["status"] == "ok"]
    annotated = [row for row in ok if row["evidence_ids"]]
    metrics = {arm: {key: mean(row["arms"][arm][key] for row in annotated) if annotated else None for key in METRICS}
               for arm in ("off", "on")}
    stats = [entry for row in ok for entry in row["arms"]["on"]["graph_summary"]]
    return {
        "total": len(cases), "ok": len(ok), "errors": len(cases) - len(ok), "annotated": len(annotated),
        "corpora": len({row["corpus_id"] for row in cases}), "as_of_cases": sum(row["query_mode"] == "as_of" for row in ok),
        "metrics": metrics,
        "delta": {key: round(metrics["on"][key] - metrics["off"][key], 12) if annotated else None for key in METRICS},
        "ppr_ms": measure_stats([row["ppr_ms"] for row in stats if row.get("ppr_ms") is not None]),
        "graph_cold_ms": measure_stats([row["graph_cold_ms"] for row in stats if row.get("graph_cold_ms") is not None]),
        "graph_read_ms": measure_stats([row["graph_read_ms"] for row in stats if row.get("graph_read_ms") is not None]),
        **{field: measure_stats([row[field] for row in stats if row.get(field) is not None]) for field in
           ("graph_connection_ms", "graph_sql_ms", "graph_construct_ms")},
        "graph_edge_count": measure_stats([row["graph_edge_count"] for row in stats if row.get("graph_edge_count") is not None]),
        "graph_channel_ms": measure_stats([row["graph_elapsed_ms"] for row in stats if row.get("graph_elapsed_ms") is not None]),
        "recovered_old_channel_limit": {row["question_id"]: row["recovered_historical_channel_limit_gold"]
                                        for row in ok if row["recovered_historical_channel_limit_gold"]},
        "new_graph_gold": {row["question_id"]: row["new_graph_gold_at_20"] for row in ok if row["new_graph_gold_at_20"]},
        **{key: sum(len(row["arms"][arm][key]) for row in ok for arm in ("off", "on"))
           for key in ("scope_or_visibility_failures", "inactive_failures", "rrf_violations")},
    }


def gate_results(groups):
    base = groups["old_regression"]["summary"]
    held = [groups[key]["summary"] for key in SAMPLE_GROUPS[1:]]
    required = ("pre_rerank_recall_at_20", "primary_recall_at_5")
    gate1 = (not base["errors"] and bool(base["recovered_old_channel_limit"])
             and base["delta"]["pre_rerank_recall_at_20"] is not None
             and base["delta"]["pre_rerank_recall_at_20"] > 0 and base["delta"]["injection_hit_rate"] >= 0)
    gate2 = (all(not item["errors"] and all(item["delta"][key] is not None and item["delta"][key] >= 0 for key in required)
                 for item in held)
             and any(item["delta"][key] > 0 for item in held for key in required))
    all_cases = [row for key in SAMPLE_GROUPS for row in groups[key]["cases"]]
    total = summarize(all_cases)
    p95 = total["graph_cold_ms"]["p95"]
    gate3 = (not total["errors"] and p95 is not None and total["graph_cold_ms"]["samples"] == total["total"] and p95 <= 15 and
             not any(total[key] for key in ("scope_or_visibility_failures", "inactive_failures", "rrf_violations")))
    return {"1_old_channel_limit_rescue_and_no_net_loss": "PASS" if gate1 else "FAIL",
            "2_unseen_nonnegative_and_at_least_one_gain": "PASS" if gate2 else "FAIL",
            "3_ppr_latency_and_authority": "PASS" if gate3 else "FAIL"}, total


async def run(data_dir, report_dir):
    questions, groups, historic, manifest_hash = read_inputs(data_dir, report_dir)
    configured = Settings.from_env()
    counter = TokenCounter(configured.token_encoding, calibrated=True)
    settings = Settings(max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS, retrieval_limit=configured.retrieval_limit)
    assembler = Assembler(counter, CONTEXT_WINDOW, OUTPUT_TOKENS)
    evaluated = {}
    with TemporaryDirectory(prefix="memweave-v40a-unseen-") as directory:
        temp = Path(directory)
        for group_name, references in groups.items():
            bundles = defaultdict(list)
            for key in references:
                bundles[questions[key].corpus].append(questions[key])
            cases, graph_sizes = [], {}
            for cluster, bundle in bundles.items():
                first = bundle[0]
                cached = group_name == "old_regression"
                raw_authority = authority_path(data_dir, first) if cached else temp / f"{cluster}.sqlite"
                # The repository below is a temporary clone or a brand-new raw-only database.
                handle = cached_repository(raw_authority) if cached else nullcontext(SQLiteRepository(raw_authority))
                with handle as repo:
                    try:
                        repo.initialize()
                        scope = case_scope(first)
                        corpus = await replay(first, scope, repo, counter, reuse=cached, enqueue_consolidation=False)
                        blocks, memories = repo.get_core_blocks(scope), repo.list_memories(scope)
                        if not cached and (memories or repo.job_usage().total_tokens
                                           or any(repo.job_counts()[key] for key in ("pending", "running", "failed"))):
                            raise ValueError("Unseen shadow must remain raw-only with no runnable consolidation jobs")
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
            evaluated[group_name] = {"summary": summarize(cases), "graph_sizes": graph_sizes,
                                     "by_corpus": {cluster: summarize([row for row in cases if row["corpus_id"] == cluster])
                                                   for cluster in bundles}, "cases": cases}
    gates, total = gate_results(evaluated)
    return {"provider_requests": 0, "manifest_sha256": manifest_hash, "context_window": CONTEXT_WINDOW,
            "output_tokens": OUTPUT_TOKENS, "retrieval_limit": settings.retrieval_limit,
            "baseline": {"old_regression": "Matched v3.4 local FTS for turns and memories on authoritative copies. "
                                          "Historical live channel-limit labels are observational only. "
                                          "Archived reports do not preserve dense query vectors or pre-rerank order.",
                         "holdout": "Raw turn FTS only vs the identical raw turn FTS plus the local entity graph. "
                                    "No stored memories, historical model scores, provider rerank or generated answer."},
            "metrics": {"pre_rerank": "Actual first 20 entries offered to the reranker before pairing or diversification.",
                        "injection": "Actual local final assembly, excluding any subsequent model-initiated tool calls.",
                         "timing": "Cold measures seed extraction, a new indexed storage read without an application cache, and local PPR. Local PPR excludes storage. The complete graph channel also includes authority checks. The host filesystem is not flushed.",
                         "holdout_gate": "Both benchmark-level macros must be nonnegative on both recall measures. Corpus-level results are retained for inspection."},
            "groups": evaluated, "combined": total, "shadow_gates": gates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v4_0b_shadow_results.json"))
    options = parser.parse_args()
    if options.output.exists():
        parser.error(f"Refusing to overwrite an existing shadow report: {options.output}")
    report = asyncio.run(run(options.data_dir, options.report_dir))
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(report["shadow_gates"], flush=True)


if __name__ == "__main__":
    main()
