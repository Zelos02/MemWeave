"""Verify front-end evidence changes on the frozen four-arm offline cohort."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from eval import v4_1_shadow as frozen_shadow
from eval.v4_1b_shadow import (
    PORTABLE_CASE_FIELDS, augment_graph_timing, compare_arm, cpu_samples, portable_value, sha256_file,
)
from memweave.llm import json_text


BASELINE = "v4_1b_shadow_results.json"
INJECTION_FIELDS = {"injection_hit_rate", "injected_sources", "assembly_layer_tokens"}
FOCUS_QUESTIONS = {"0a995998", "gpt4_59149c77", "8a2466db"}
EXPECTED_ARMS = 68 * len(frozen_shadow.ARM_FLAGS)


class BudgetAuditedAssembler(frozen_shadow.Assembler):
    def assemble(self, user, blocks, recent, memories, candidates, tools, core_memories, **kwargs):
        self.protected_layer_changes = []
        self.prompt = super().assemble(user, blocks, recent, memories, candidates, tools, core_memories, **kwargs)
        self.tools = tools
        return self.prompt

    def add_archival(self, prompt, user, entries, sources, **kwargs):
        before = self._protected_layers(prompt)
        super().add_archival(prompt, user, entries, sources, **kwargs)
        after = self._protected_layers(prompt)
        self.protected_layer_changes.extend(key for key in before if before[key] != after[key])

    @staticmethod
    def _protected_layers(prompt):
        return {key: (prompt.telemetry.layers[key], json_text(messages)) for key, messages in (
            ("L0", prompt.core), ("L1", prompt.working), ("L2", prompt.summary),
        )}

    def budget_evidence(self, telemetry):
        if self.prompt.telemetry is not telemetry:
            raise RuntimeError("Budget record does not correspond to the measured prompt")
        reserved = telemetry.reserved
        layer_total = sum(telemetry.layers.values())
        rendered_input = self.count.messages(self.prompt.messages()) + (self.count(json_text(self.tools)) if self.tools else 0)
        rendered_total = rendered_input + self.output_tokens
        layer_total_with_reserve = layer_total + sum(reserved.values())
        problems = []
        if telemetry.history_budget < 0 or layer_total > telemetry.history_budget:
            problems.append("history_budget_exceeded")
        if max(rendered_total, layer_total_with_reserve) > telemetry.max_tokens:
            problems.append("context_window_exceeded")
        if any(value < 0 for value in telemetry.layers.values()):
            problems.append("negative_layer_usage")
        if self.protected_layer_changes:
            problems.append("protected_layer_changed_during_archive_packing")
        return {
            "max_tokens": telemetry.max_tokens, "history_budget": telemetry.history_budget,
            "history_tokens": layer_total, "reserved": reserved, "rendered_input_tokens": rendered_input,
            "rendered_total_with_output_reserve": rendered_total, "layer_total_with_reserve": layer_total_with_reserve,
            "protected_layer_changes": sorted(set(self.protected_layer_changes)), "violations": problems,
        }


def instrument_budget():
    assemble = frozen_shadow.assembled_arm
    finish = frozen_shadow.arm_result
    budget = {}

    async def assemble_and_count(repo, service, assembler, settings, question, corpus, blocks, memories):
        telemetry, route = await assemble(repo, service, assembler, settings, question, corpus, blocks, memories)
        budget[id(telemetry)] = assembler.budget_evidence(telemetry)
        return telemetry, route

    def arm_with_budget(repo, question, corpus, telemetry, route, arm, reads):
        evidence = budget.pop(id(telemetry))
        result, pool = finish(repo, question, corpus, telemetry, route, arm, reads)
        result["budget_check"] = evidence
        if question.ref in FOCUS_QUESTIONS:
            result["l3_trace"] = [frozen_shadow.trace_dict(event, corpus) for event in telemetry.evidence_trace
                                  if event.layer == "L3" and event.stage == "assembly"]
        return result, pool

    return assemble_and_count, arm_with_budget


def primary_identity(arm, *, cached):
    if cached:
        return [tuple(key) for key in arm["primary_top5_keys"]]
    source_refs = {row["turn_id"]: row["source_ref"] for row in arm["pre_rerank"]
                   if row.get("turn_id") and row.get("source_ref")}
    return [(kind, source_refs.get(key, key) if kind == "turn" else key) for kind, key in arm["primary_top5_keys"]]


def categorize_case(case, baseline, *, cached):
    current_keys = set(PORTABLE_CASE_FIELDS) - {"frozen_v4_0e_mismatches"}
    metadata_changes = [key for key in sorted(current_keys) if portable_value(case, key) != portable_value(baseline, key)]
    historical_retrieval_changes = [entry for entry in case["frozen_v4_0e_mismatches"]
                                    if entry.partition(".")[2] not in INJECTION_FIELDS]
    if historical_retrieval_changes:
        metadata_changes.append("frozen_v4_0e_retrieval")
    arms = {}
    gold = set(case["evidence_ids"])
    for arm in frozen_shadow.ARM_FLAGS:
        current, old = case["arms"][arm], baseline["arms"][arm]
        equality = compare_arm(current, old, cached=cached)
        mismatches = sorted(set(equality["mismatches"]) - INJECTION_FIELDS)
        if primary_identity(current, cached=cached) != primary_identity(old, cached=cached):
            mismatches.append("primary_identity_order")
        earlier, observed = old["injection_hit_rate"], current["injection_hit_rate"]
        delta = observed - earlier if observed is not None and earlier is not None else None
        before_gold, after_gold = gold.intersection(old["injected_sources"]), gold.intersection(current["injected_sources"])
        budget = current["budget_check"]
        arms[arm] = {
            **equality, "matched": not mismatches, "mismatches": mismatches,
            "baseline_injection": earlier, "observed_injection": observed, "injection_delta": delta,
            "injection_non_regression": (delta >= 0 if delta is not None else observed is earlier is None),
            "injected_gold_gained": sorted(after_gold - before_gold), "injected_gold_lost": sorted(before_gold - after_gold),
            "assembly_layer_token_delta": {layer: tokens - old["assembly_layer_tokens"][layer]
                                           for layer, tokens in current["assembly_layer_tokens"].items()},
            "budget_pass": not budget["violations"],
        }
    return {"question_id": case["question_id"], "metadata_changes": metadata_changes,
            "historical_retrieval_changes": historical_retrieval_changes, "arms": arms}


def compare_to_frozen(result, baseline):
    expected = {row["question_id"]: (group, row) for group, values in baseline["groups"].items() for row in values["cases"]}
    actual = [(group, row) for group, values in result["groups"].items() for row in values["cases"]]
    seen = Counter(row["question_id"] for _, row in actual)
    identical_coverage = len(actual) == len(expected) == 68 and seen == Counter(dict.fromkeys(expected, 1))
    details = []
    for group, case in actual:
        prior = expected.get(case["question_id"])
        if case["status"] != "ok" or prior is None or group != prior[0]:
            details.append({"question_id": case["question_id"], "metadata_changes": ["unavailable_or_wrong_cohort"], "arms": {}})
            continue
        details.append(categorize_case(case, prior[1], cached=group == "old_regression"))
    rows = [(case["question_id"], arm, row) for case in details for arm, row in case["arms"].items()]
    order_matches = sum(row["matched"] for _, _, row in rows)
    budgets = sum(row["budget_pass"] for _, _, row in rows)
    changes = [{"question_id": question, "arm": arm, "delta": row["injection_delta"],
                "gold_gained": row["injected_gold_gained"], "gold_lost": row["injected_gold_lost"]}
               for question, arm, row in rows if row["injection_delta"] or row["injected_gold_gained"] or row["injected_gold_lost"]]
    return {
        "coverage_matches": identical_coverage,
        "expected_question_arms": EXPECTED_ARMS, "observed_question_arms": len(rows),
        "retrieval_matched_arms": order_matches, "budget_pass_arms": budgets,
        "retrieval_and_routing_exact": identical_coverage and order_matches == EXPECTED_ARMS
        and not any(case["metadata_changes"] for case in details),
        "budgets_pass": identical_coverage and budgets == EXPECTED_ARMS,
        "budget_failures": [{"question_id": question, "arm": arm} for question, arm, row in rows if not row["budget_pass"]],
        "injection_non_regression": identical_coverage and len(rows) == EXPECTED_ARMS
        and all(row["injection_non_regression"] for _, _, row in rows),
        "injection_regressions": [{"question_id": question, "arm": arm, "before": row["baseline_injection"],
                                   "after": row["observed_injection"], "gold_lost": row["injected_gold_lost"]}
                                  for question, arm, row in rows if not row["injection_non_regression"]],
        "injection_changes": changes, "cases": details,
    }


async def run(data_dir, report_dir):
    baseline_path = report_dir / BASELINE
    start = datetime.now(UTC).isoformat()
    before = cpu_samples()
    collect, finish = instrument_budget()
    with (patch.object(frozen_shadow, "Assembler", BudgetAuditedAssembler),
          patch.object(frozen_shadow, "assembled_arm", collect), patch.object(frozen_shadow, "arm_result", finish)):
        result = await frozen_shadow.run(data_dir, report_dir)
    after = cpu_samples()
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    augment_graph_timing(result)
    checks = compare_to_frozen(result, baseline)
    summary = result["combined"]
    safety = {key: value for key, value in summary["safety"].items() if key != "frozen_v4_0e_mismatches"}
    timing = {name: {**row, "baseline_p95_ms": baseline["latency_checks"][name]["p95_ms"],
                     "pass": row["p95_ms"] is not None and row["p95_ms"] <= row["limit_ms"]}
              for name, row in result["latency_checks"].items()}
    setup_matches = all(result[field] == baseline[field] for field in (
        "manifest_sha256", "context_window", "output_tokens", "retrieval_limit", "arms",
    ))
    budgets = [arm["budget_check"] for group in result["groups"].values() for case in group["cases"]
               if case["status"] == "ok" for arm in case["arms"].values()]
    component_checks = {
        "safety": (summary["ok"] == 68 and not any(safety.values()) and summary["temporal_triggered"] == 7
                   and result["temporal_triggers"] == baseline["temporal_triggers"] and setup_matches
                   and checks["retrieval_and_routing_exact"]),
        "retrieval_and_injection": checks["retrieval_and_routing_exact"] and checks["injection_non_regression"]
        and checks["budgets_pass"],
        "latency": summary["ok"] == 68 and all(row["pass"] for row in timing.values()),
        "zero_provider_cost": result["provider_requests"] == result["consolidation_provider_tokens"] == 0,
    }
    result.update({
        "pass": all(component_checks.values()), "component_checks": component_checks, "equivalence": checks,
        "baseline": {"file": str(baseline_path), "sha256": sha256_file(baseline_path)},
        "safety": safety, "latency_checks": timing,
        "shadow_checks": component_checks,
        "shadow_gates": {name: "PASS" if passed else "FAIL" for name, passed in component_checks.items()},
        "budget_summary": {
            "checked_arms": len(budgets), "passing_arms": checks["budget_pass_arms"],
            "max_rendered_total_with_output_reserve": max((row["rendered_total_with_output_reserve"] for row in budgets),
                                                          default=None),
            "min_rendered_context_slack": min((row["max_tokens"] - row["rendered_total_with_output_reserve"]
                                               for row in budgets), default=None),
        },
        "measurement": {"started_utc": start, "finished_utc": datetime.now(UTC).isoformat(),
                        "host_cpu_busy_percent_before": before, "host_cpu_busy_percent_after": after,
                        "shadow_method": "Same cached-authority copies and raw-only holdout staging as v4.1b. "
                                         "Retrieval timers unchanged; budget inspected after assembly."},
    })
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    if options.output.exists():
        parser.error(f"Refusing to overwrite {options.output}")
    result = asyncio.run(run(options.data_dir, options.report_dir))
    with options.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    checks = result["equivalence"]
    print(json.dumps({"pass": result["pass"], "checks": result["component_checks"], "latency": result["latency_checks"],
                      "matched_arms": checks["retrieval_matched_arms"], "budget_pass_arms": checks["budget_pass_arms"],
                      "injection_regressions": checks["injection_regressions"]}, ensure_ascii=False), flush=True)
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
