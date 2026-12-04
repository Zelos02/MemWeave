"""Measure the v4.1b retrieval changes against the frozen v4.1 four-arm shadow."""

import argparse
import asyncio
import ctypes
import hashlib
import json
import os
import platform
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from time import sleep
from unittest.mock import patch

from eval import v4_1_shadow as shadow


GRAPH_TIMINGS = (
    "ppr_ms", "graph_read_ms", "graph_connection_ms", "graph_sql_ms", "graph_construct_ms",
    "graph_cold_ms", "graph_elapsed_ms",
)
POOL_SCORE_FIELDS = (
    "rank", "graph_rank", "graph_score", "temporal_rank", "temporal_score", "rerank_score", "slot_key",
)
EXACT_ARM_FIELDS = (
    *shadow.METRICS, *shadow.LOCAL_FIELDS, "pre_rerank_pool_size", "temporal_storage_reads",
    *(f"pre_rerank_sources_at_{size}" for size in shadow.CUTOFFS),
)
PORTABLE_CASE_FIELDS = (
    "benchmark", "corpus_id", "evidence_ids", "evidence_unit", "query_mode", "temporal_query",
    "temporal_gold_gained", "prefix_violations", "frozen_v4_0e_mismatches", "non_temporal_mismatches",
    "unintended_temporal_access_arms",
)
FOCUS_CONTROLS = ("conv-42:27", "conv-42:229", "conv-42:66", "conv-41:37", "conv-26:82")


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pool_signature(arm, *, cached):
    result = []
    for row in arm["pre_rerank"]:
        source = row.get("source_ref")
        if cached or row.get("memory_id"):
            result.append(("memory" if row.get("memory_id") else "turn",
                           row.get("memory_id") or row["turn_id"], source))
        else:
            if not source:
                raise ValueError("A raw holdout candidate is missing its canonical source reference")
            result.append(("turn", source))
    return result


def signature_digest(signature):
    blob = json.dumps(signature, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def temporal_scope(arm):
    return [{key: event.get(key) for key in (
        "temporal_anchor_ms", "temporal_query_start_ms", "temporal_query_end_ms", "temporal_hit_count", "drop_reason",
    )} for event in arm["temporal_summary"]]


def compare_arm(current, baseline, *, cached):
    new_order = pool_signature(current, cached=cached)
    original_order = pool_signature(baseline, cached=cached)
    differences = [key for key in EXACT_ARM_FIELDS if current[key] != baseline[key]]
    differences.extend(key for key in shadow.AUTHORITY_CHECKS if len(current[key]) != len(baseline[key]))
    if new_order != original_order:
        differences.append("pre_rerank_identity_order")
    if [tuple(row.get(key) for key in POOL_SCORE_FIELDS) for row in current["pre_rerank"]] != [
        tuple(row.get(key) for key in POOL_SCORE_FIELDS) for row in baseline["pre_rerank"]
    ]:
        differences.append("pre_rerank_scores_ranks")
    if temporal_scope(current) != temporal_scope(baseline):
        differences.append("temporal_scope")
    return {
        "matched": not differences,
        "mismatches": differences,
        "baseline_pre_rerank_count": len(original_order),
        "actual_pre_rerank_count": len(new_order),
        "baseline_pre_rerank_order_sha256": signature_digest(original_order),
        "actual_pre_rerank_order_sha256": signature_digest(new_order),
    }


def compare_synthetic(current, baseline):
    backends = {}
    for name in ("sqlite", "postgresql"):
        actual = current[name]
        expected = baseline[name]
        differences = ["cases"] if actual["cases"] != expected["cases"] else []
        differences.extend(key for key in ("count", "hits", "strict_gain") if actual[key] != expected[key])
        backends[name] = {
            "matched": not differences and actual["count"] == 12 and actual["hits"] == {"base": 0, "arm4": 12},
            "mismatches": differences,
            "cases": actual["count"],
            "hits": actual["hits"],
        }
    return {
        "matched": current["provider_requests"] == baseline["provider_requests"] == 0
        and current["identical_cases"] and all(row["matched"] for row in backends.values()),
        "checks": "Full ordered case records including ranks, pool sizes, endpoints and anchors, independently for both backends.",
        "backends": backends,
    }


def portable_value(case, key):
    value = case[key]
    if key == "temporal_query" and value is not None and value.get("relative_spec") is not None:
        # The live dataclass carries a tuple. Frozen JSON stores the same values in an array.
        return {**value, "relative_spec": list(value["relative_spec"])}
    return value


def equivalence(result, frozen, *, focus):
    expected = {case["question_id"]: (group, case)
                for group, value in frozen["groups"].items() for case in value["cases"]}
    actual_cases = [(group, case) for group, value in result["groups"].items() for case in value["cases"]]
    completed = {case["question_id"] for _, case in actual_cases}
    expected_coverage = set(expected) if focus is None else focus
    coverage_matches = completed == expected_coverage and len(actual_cases) == len(expected_coverage)
    details = []
    for group, case in actual_cases:
        question = case["question_id"]
        if question not in expected or case["status"] != "ok":
            details.append({"question_id": question, "matched": False, "mismatches": ["case_unavailable"], "arms": {}})
            continue
        previous_group, previous = expected[question]
        differences = [key for key in PORTABLE_CASE_FIELDS if portable_value(case, key) != portable_value(previous, key)]
        if previous_group != group:
            differences.append("sample_group")
        arms = {name: compare_arm(case["arms"][name], previous["arms"][name], cached=group == "old_regression")
                for name in shadow.ARM_FLAGS}
        details.append({"question_id": question, "matched": not differences and all(row["matched"] for row in arms.values()),
                        "mismatches": differences, "arms": arms})
    return {
        "baseline": "eval/v4_1_shadow_results.json",
        "identity_scheme": "Cached candidates use the frozen authority UUID. Rebuilt raw holdouts use unique corpus-local source references in place of temporary UUIDs.",
        "expected_questions": len(expected_coverage),
        "observed_questions": len(actual_cases),
        "expected_arms": len(expected_coverage) * len(shadow.ARM_FLAGS),
        "matched_arms": sum(sum(row["matched"] for row in case["arms"].values()) for case in details),
        "matched_questions": sum(case["matched"] for case in details),
        "matched": coverage_matches and all(case["matched"] for case in details),
        "unmatched_questions": sorted(case["question_id"] for case in details if not case["matched"]),
        "cases": details,
    }


def graph_timing(cases, arm, field):
    samples = [case["arms"][arm]["graph_summary"][0][field] for case in cases if case["status"] == "ok"
               and case["arms"][arm]["graph_summary"] and field in case["arms"][arm]["graph_summary"][0]]
    return shadow.timing_stats(samples)


def all_cases(result):
    return [case for cohort in result["groups"].values() for case in cohort["cases"]]


def augment_graph_timing(result):
    bundles = [(result["combined"], all_cases(result)), (result["unseen"], [
        case for group in shadow.SAMPLE_GROUPS[1:] for case in result["groups"][group]["cases"]
    ])]
    for group in result["groups"].values():
        bundles.append((group["summary"], group["cases"]))
        bundles.extend((summary, [case for case in group["cases"] if case["corpus_id"] == corpus])
                       for corpus, summary in group["by_corpus"].items())
    for summary, cases in bundles:
        for arm in ("arm3", "arm3_4"):
            summary["timings"][arm].update({field: graph_timing(cases, arm, field) for field in GRAPH_TIMINGS})


def paired_timings(result, baseline):
    comparison = {}
    baseline_cases = all_cases(baseline)
    for arm in ("arm3", "arm4", "arm3_4"):
        earlier = baseline["combined"]["timings"][arm]
        later = result["combined"]["timings"][arm]
        pairs = {"combined_cold_ms": {"v4_1": earlier["combined_cold_ms"], "v4_1b": later["combined_cold_ms"]}}
        for field in GRAPH_TIMINGS:
            if field in later:
                pairs[field] = {"v4_1": graph_timing(baseline_cases, arm, field), "v4_1b": later[field]}
        if "triggered" in later:
            for field, measured in later["triggered"].items():
                pairs[field] = {"v4_1": earlier["triggered"][field], "v4_1b": measured}
        comparison[arm] = pairs
    return comparison


def cpu_samples():
    if os.name != "nt":
        return []
    from ctypes.wintypes import FILETIME

    system_times = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemTimes

    def sample():
        idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
        if not system_times(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise ctypes.WinError(ctypes.get_last_error())
        return tuple((value.dwHighDateTime << 32) | value.dwLowDateTime for value in (idle, kernel, user))

    rates = []
    previous = sample()
    for _ in range(4):
        sleep(0.4)
        current = sample()
        idle, kernel, user = (new - old for new, old in zip(current, previous))
        if kernel + user > 0:
            rates.append(round(100 * (1 - idle / (kernel + user)), 2))
        previous = current
    return rates


def collect_schedule_probe(alternates):
    original = shadow.measure_case
    triggered_cases = 0

    async def measure(repo, services, calls, assembler, settings, question, corpus, blocks, memories, frozen):
        nonlocal triggered_cases
        service = services["arm3_4"]
        first_parallel = triggered_cases % 2 == 0
        with patch.object(service, "_parallel_joint_reads", lambda: first_parallel):
            current = await original(repo, services, calls, assembler, settings, question, corpus, blocks, memories, frozen)
        if current["temporal_query"] is None:
            return current
        triggered_cases += 1
        calls.clear()
        with patch.object(service, "_parallel_joint_reads", lambda: not first_parallel):
            telemetry, route = await shadow.assembled_arm(repo, service, assembler, settings, question, corpus, blocks, memories)
            other, _ = shadow.arm_result(repo, question, corpus, telemetry, route, "arm3_4", calls)
        first = current["arms"]["arm3_4"]
        alternates.append({
            "question_id": question.ref,
            "first": "parallel" if first_parallel else "serial",
            "parallel_ms": (first if first_parallel else other)["combined_cold_ms"],
            "serial_ms": (other if first_parallel else first)["combined_cold_ms"],
            "equivalence": compare_arm(other, first, cached=True),
        })
        return current

    return measure


async def run(data_dir, report_dir, *, focus_only=False, compare_schedules=False):
    baseline_path = report_dir / "v4_1_shadow_results.json"
    focus = None
    if focus_only:
        triggers = json.loads(baseline_path.read_text(encoding="utf-8"))["temporal_triggers"]
        focus = {row["question_id"] for row in triggers} | set(FOCUS_CONTROLS)
    start = datetime.now(UTC).isoformat()
    before = cpu_samples()
    alternates = []
    with ExitStack() as stack:
        if focus is not None:
            read_all = shadow.read_inputs

            def read_focused(data, reports):
                questions, groups, historical, digest = read_all(data, reports)
                return questions, {group: [ref for ref in refs if ref in focus] for group, refs in groups.items()}, historical, digest

            stack.enter_context(patch.object(shadow, "read_inputs", read_focused))
        if compare_schedules:
            stack.enter_context(patch.object(shadow, "measure_case", collect_schedule_probe(alternates)))
        result = await shadow.run(data_dir, report_dir)
    after = cpu_samples()
    frozen = json.loads(baseline_path.read_text(encoding="utf-8"))
    augment_graph_timing(result)
    result["equivalence"] = equivalence(result, frozen, focus=focus)
    result["equivalence"]["baseline_sha256"] = sha256_file(baseline_path)
    if focus is None:
        result["timing_comparison_v4_1_to_v4_1b"] = paired_timings(result, frozen)
    result["measurement"] = {
        "kind": "focused_diagnostic" if focus is not None else "frozen_68_stage1",
        "started_utc": start, "finished_utc": datetime.now(UTC).isoformat(),
        "system": platform.platform(), "logical_cpus": os.cpu_count(),
        "host_cpu_busy_percent_before": before, "host_cpu_busy_percent_after": after,
        "host_samples": "Four 400 ms Windows whole-system CPU samples before and after the measured evaluation.",
        "sqlite_method": "Ordinary service entry points on copied or temporary databases. No result-cache priming or filesystem cache flush.",
    }
    if compare_schedules:
        result["joint_schedule_probe"] = {
            "cases": alternates,
            "matched_case_arms": sum(case["equivalence"]["matched"] for case in alternates),
            **{name: shadow.timing_stats([case[f"{name}_ms"] for case in alternates]) for name in ("parallel", "serial")},
        }
    if focus is not None:
        result["shadow_gates"] = dict.fromkeys(result["shadow_gates"], "NOT_EVALUATED")
    elif not result["equivalence"]["matched"]:
        result["shadow_gates"]["2_recall_and_non_regression"] = "FAIL"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v4_1b_shadow_results.json"))
    parser.add_argument("--focus", action="store_true")
    parser.add_argument("--compare-schedules", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Refusing to overwrite an existing report: {args.output}")
    if args.focus and args.output == Path("eval/v4_1b_shadow_results.json"):
        parser.error("Focused diagnostics need a separate output path")
    if args.compare_schedules and not args.focus:
        parser.error("The paired schedule probe uses a focused cohort")
    result = asyncio.run(run(args.data_dir, args.report_dir, focus_only=args.focus, compare_schedules=args.compare_schedules))
    with args.output.open("x", encoding="utf-8") as destination:
        json.dump(result, destination, ensure_ascii=False, indent=2)
        destination.write("\n")
    print(result["shadow_gates"], flush=True)
    alternate = result.get("joint_schedule_probe")
    schedules_match = alternate is None or all(case["equivalence"]["matched"] for case in alternate["cases"])
    return 0 if result["equivalence"]["matched"] and schedules_match else 1


if __name__ == "__main__":
    raise SystemExit(main())
