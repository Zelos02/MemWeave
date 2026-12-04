"""Run the Phase 1 corpus with automatic memory writes and measured outbox cost."""

import argparse
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import FakeEmbedding, FakeLLM

from eval.phase1 import (
    FULL_WINDOW,
    K,
    OUTPUT,
    PREFERENCES,
    SUBJECTS,
    VARIANTS,
    WINDOW,
    baseline,
    chat,
    metrics,
    percentiles,
    request,
    seed_budget_case,
    seed_preference_case,
)


def measure(case, candidates, injected, answer, tokens, assembly, ttft, *, tool_sources=None):
    score = metrics(case, candidates, injected, answer, tokens, assembly, ttft)
    del score["recall_at_5"]
    score["foreground_query_tokens"] = score.pop("total_tokens")
    current_source = case.evidence[0]["turn_id"]
    score["current_mode_recall_at_5"] = (
        float(current_source in candidates[:K]) if candidates is not None else None
    )
    if case.historical and tool_sources is not None:
        expected = {turn["turn_id"] for turn in case.evidence}
        score["history_tool_assisted_recall"] = len(expected.intersection(tool_sources)) / len(expected)
    else:
        score["history_tool_assisted_recall"] = None
    return score


def consolidate(client):
    status = request(client, "POST", "/admin/consolidate").json()
    if status["failed"] or status["pending"] or status["running"]:
        raise RuntimeError(f"Phase 2 outbox did not drain cleanly: {status}")
    return status


def usage_difference(after, before):
    return {name: after.get(name, 0) - before.get(name, 0) for name in after}


def mean_or_null(values):
    measured = [value for value in values if value is not None]
    return round(mean(measured), 4) if measured else None


def summaries(records):
    summary = {}
    setup = sum(record["foreground_setup_tokens"] for record in records)
    for variant in VARIANTS:
        rows = [record["results"][variant] for record in records]
        foreground = sum(row["foreground_query_tokens"] for row in rows)
        background = sum(
            record["background"][phase]["total_tokens"]
            for record in records for phase in ("seed", "query")
        ) if variant == "MemWeave" else 0
        summary[variant] = {
            "current_mode_recall_at_5": mean_or_null(row["current_mode_recall_at_5"] for row in rows),
            "history_tool_assisted_recall": mean_or_null(
                row["history_tool_assisted_recall"] for row in rows
            ),
            "injection_hit_rate": mean_or_null(row["injection_hit_rate"] for row in rows),
            "answer_accuracy": mean_or_null(row["answer_correct"] for row in rows),
            "superseded_value_pollution_rate": mean_or_null(
                row["superseded_value_pollution"] for row in rows
            ),
            "assembly_p95_ms": percentiles(row["assembly_ms"] for row in rows),
            "ttft_p95_ms": percentiles(row["ttft_ms"] for row in rows),
            "foreground_setup_tokens": setup,
            "foreground_query_tokens": foreground,
            "background_tokens": background,
            "foreground_query_plus_background_tokens": foreground + background,
            "end_to_end_tokens": setup + foreground + background,
        }
    return summary


def run(directory):
    settings = Settings(
        mode="fake",
        auto_consolidate=False,
        sqlite_path=directory / "memweave.db",
        qdrant_path=directory / "qdrant",
        max_tokens=WINDOW,
        output_tokens=OUTPUT,
    )
    counter = TokenCounter()
    model, embedder = FakeLLM(), FakeEmbedding()
    records = []
    with TestClient(create_app(settings, llm=model, embedding=embedder)) as client:
        usage = request(client, "GET", "/admin/consolidation-status").json()["usage"]
        fixtures = [
            (seed_budget_case, index, subject) for index, subject in enumerate(SUBJECTS, 1)
        ] + [
            (seed_preference_case, index, preference) for index, preference in enumerate(PREFERENCES, 1)
        ]
        cases = []
        for seed, index, text in fixtures:
            case = seed(client, index, text, consolidate=consolidate)
            after_seed = consolidate(client)["usage"]
            cases.append((case, usage_difference(after_seed, usage)))
            usage = after_seed

        for case, seed_cost in cases:
            done = chat(client, case.scope, case.question)
            telemetry = done["telemetry"]
            background = consolidate(client)
            query_cost = usage_difference(background["usage"], usage)
            usage = background["usage"]
            results = {
                variant: baseline(
                    case, variant, telemetry["history_budget"], counter, model, embedder,
                    evaluate=measure,
                )
                for variant in VARIANTS if variant != "MemWeave"
            }
            results["MemWeave"] = measure(
                case,
                [ref["turn_id"] for ref in telemetry["candidates"] if ref.get("turn_id")],
                {ref["turn_id"] for ref in telemetry["injected"] if ref.get("turn_id")},
                done["assistant_turn"]["content"],
                telemetry["usage"]["total_tokens"],
                telemetry["timings_ms"]["assembly"],
                telemetry["timings_ms"].get("ttft"),
                tool_sources={
                    ref["turn_id"] for ref in telemetry["injected"]
                    if ref["layer"] == "tool" and ref["kind"] == "turn" and ref.get("turn_id")
                },
            )
            records.append({
                "case": case.name,
                "foreground_setup_tokens": case.foreground_seed_tokens,
                "background": {"seed": seed_cost, "query": query_cost},
                "results": results,
            })
    update_checks = [check for case, _ in cases for check in case.update_checks]
    stale_checks = [case.stale_rejected for case, _ in cases if case.stale_rejected is not None]
    return {
        "provider": "Offline fake chat, consolidation and embedding",
        "phase1_reference": "eval/phase1_results.json",
        "case_count": len(records),
        "history_case_count": sum(case.historical for case, _ in cases),
        "online_window": WINDOW,
        "full_context_window": FULL_WINDOW,
        "output_reserve": OUTPUT,
        "retrieval_k": K,
        "method": {
            "current_mode_recall_at_5": "Recall of the latest active evidence in initial ranked "
            "candidates. Earlier values are omitted from this denominator.",
            "history_tool_assisted_recall": "For historical requests, recall of expected source turns "
            "in evidence actually sent by the history and provenance tools.",
            "injection_hit_rate": "Recall of expected source turns across every prompt and tool layer.",
            "tokens": "Foreground chat estimates use the shared offline UTF-8 counter. Background "
            "extraction and decision usage comes from the persisted consolidation status API after "
            "draining all fixture and query jobs. Embedding requests are outside these counters.",
            "end_to_end_tokens": "Each variant is charged the same measured foreground fixture dialogue "
            "before its own query and any consolidation costs. Query-plus-background is reported separately.",
            "latency": "In-process, fake-provider timings with nearest-rank P95.",
        },
        "summary": summaries(records),
        "background": {
            "jobs_done": background["done"],
            "persisted_usage": background["usage"],
            **({"summary_usage": background["summary_usage"], "total_usage": background["total_usage"]}
               if "summary_usage" in background else {}),
        },
        "state_update_checks": {
            "automatic_soft_supersession": {"passed": sum(update_checks), "attempted": len(update_checks)},
            "explicit_late_source_rejection": {"passed": sum(stale_checks), "attempted": len(stale_checks)},
        },
        "cases": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("eval/phase2_results.json"))
    options = parser.parse_args()
    with TemporaryDirectory(prefix="memweave-phase2-") as directory:
        report = run(Path(directory))
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
