"""Audit v4.3b on the same 68 questions and four retrieval arms as v4.3."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from eval import v4_3_shadow as previous
from eval.v4_1b_shadow import augment_graph_timing, cpu_samples, sha256_file


BASELINE_REPORT = "v4_3_results.json"
FOCUS_QUESTIONS = previous.FOCUS_QUESTIONS | {"0862e8bf_abs", "conv-26:7", "conv-41:8", "conv-41:63", "conv-41:88"}
frozen_shadow = previous.frozen_shadow


def finalize(result, baseline, baseline_path, started, before, after):
    augment_graph_timing(result)
    equality = previous.compare_to_frozen(result, baseline)
    summary = result["combined"]
    baseline_summary = baseline["combined"]
    safety = {key: value for key, value in summary["safety"].items() if key != "frozen_v4_0e_mismatches"}
    timing = {
        name: {**row, "baseline_p95_ms": baseline["latency_checks"][name]["p95_ms"],
               "pass": row["p95_ms"] is not None and row["p95_ms"] <= row["limit_ms"]}
        for name, row in result["latency_checks"].items()
    }
    setup_matches = all(result[field] == baseline[field] for field in (
        "manifest_sha256", "context_window", "output_tokens", "retrieval_limit", "arms",
    ))
    budgets = [arm["budget_check"] for group in result["groups"].values() for case in group["cases"]
               if case["status"] == "ok" for arm in case["arms"].values()]
    non_temporal = summary["ok"] - summary["temporal_triggered"]
    checks = {
        "frozen_retrieval": equality["retrieval_and_routing_exact"] and setup_matches,
        "safety": (summary["ok"] == 68 and non_temporal == 61 and not any(safety.values())
                   and result["temporal_triggers"] == baseline["temporal_triggers"]),
        "budget": equality["budgets_pass"],
        "latency": summary["ok"] == 68 and all(row["pass"] for row in timing.values()),
        "zero_provider_cost": result["provider_requests"] == result["consolidation_provider_tokens"] == 0,
    }
    injection = {}
    for arm in frozen_shadow.ARM_FLAGS:
        earlier = baseline_summary["metrics"][arm]["injection_hit_rate"]
        observed = summary["metrics"][arm]["injection_hit_rate"]
        injection[arm] = {
            "v4_3": earlier, "v4_3b": observed, "delta": observed - earlier if observed is not None else None,
            "baseline_annotated": baseline_summary["annotated"], "annotated": summary["annotated"],
        }
    result.update({
        "pass": all(checks.values()), "component_checks": checks, "equivalence": equality,
        "baseline": {"file": str(baseline_path), "record": "stage1.shadow", "sha256": sha256_file(baseline_path)},
        "safety": safety, "non_temporal_questions": non_temporal, "latency_checks": timing,
        "shadow_checks": checks, "shadow_gates": {name: "PASS" if passed else "FAIL" for name, passed in checks.items()},
        "injection_macro_by_arm": injection,
        "budget_summary": {
            "checked_arms": len(budgets), "passing_arms": equality["budget_pass_arms"],
            "max_rendered_total_with_output_reserve": max((row["rendered_total_with_output_reserve"] for row in budgets),
                                                          default=None),
            "min_rendered_context_slack": min((row["max_tokens"] - row["rendered_total_with_output_reserve"]
                                               for row in budgets), default=None),
        },
        "measurement": {
            "started_utc": started, "finished_utc": datetime.now(UTC).isoformat(),
            "host_cpu_busy_percent_before": before, "host_cpu_busy_percent_after": after,
            "shadow_method": "Same cached-authority copies and raw-only holdout staging as v4.3. "
                             "Retrieval timers unchanged; budget inspected after assembly.",
        },
    })
    return result


async def run(data_dir, report_dir):
    baseline_path = report_dir / BASELINE_REPORT
    started = datetime.now(UTC).isoformat()
    before = cpu_samples()
    collect, finish = previous.instrument_budget()
    with (patch.object(frozen_shadow, "Assembler", previous.BudgetAuditedAssembler),
          patch.object(frozen_shadow, "assembled_arm", collect), patch.object(frozen_shadow, "arm_result", finish),
          patch.object(previous, "FOCUS_QUESTIONS", FOCUS_QUESTIONS)):
        result = await frozen_shadow.run(data_dir, report_dir)
    after = cpu_samples()
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))["stage1"]["shadow"]
    return finalize(result, baseline, baseline_path, started, before, after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Refusing to overwrite {args.output}")
    result = asyncio.run(run(args.data_dir, args.report_dir))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({
        "pass": result["pass"], "checks": result["component_checks"], "latency": result["latency_checks"],
        "matched_arms": result["equivalence"]["retrieval_matched_arms"], "budget": result["budget_summary"],
        "injection_macro": result["injection_macro_by_arm"],
        "injection_regressions": result["equivalence"]["injection_regressions"],
    }, ensure_ascii=False), flush=True)
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
