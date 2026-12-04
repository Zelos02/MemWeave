"""Apply the v3.2 judge to frozen Phase 4 answers without generating new answers."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

from eval.benchmark_data import load_questions
from eval.benchmark_runtime import BenchmarkStopped, BenchmarkTransport, CaseCheckpoint
from eval.phase4 import JUDGE_REVISION, identifier, is_disputed_reference, judge_response, route_snapshot, rule_score, summaries
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIConsolidation, ProviderMetrics, json_text


DATASETS = {"locomo": "locomo10.json", "longmemeval": "longmemeval_s_cleaned.json"}
VERSIONS = ("v2", "v3_1")


def frozen_answers(data_dir: Path, report_dir: Path) -> tuple[dict, dict, dict]:
    reports, questions, requests = {}, {}, {}
    for dataset, filename in DATASETS.items():
        by_ref = {question.ref: question for question in load_questions(data_dir / filename, dataset)}
        for version in VERSIONS:
            path = report_dir / f"phase4_{dataset}_live_{version}.json"
            raw = path.read_text(encoding="utf-8")
            original = json.loads(raw)
            reports[dataset, version] = (path, identifier(raw), original)
            for case in original["cases"]:
                question = by_ref[case["question_id"]]
                if (question.text, question.answer, question.task) != (case["question"], case["answer"], case["task"]):
                    raise ValueError(f"Published case differs from frozen report: {dataset}/{question.ref}")
                questions[dataset, question.ref] = question
                for item in case["results"].values():
                    if "skipped" not in item:
                        key = answer_key(dataset, question.ref, item["hypothesis"])
                        requests[key] = (question, item["hypothesis"])
    return reports, questions, requests


def answer_key(dataset: str, ref: str, hypothesis: str) -> str:
    return identifier(json_text([dataset, ref, hypothesis]))


def apply_verdicts(reports: dict, questions: dict, checkpoint: CaseCheckpoint) -> dict:
    results = {}
    for (dataset, version), (path, _, original) in reports.items():
        rescored = []
        for row in original["cases"]:
            question = questions[dataset, row["question_id"]]
            variants = {}
            for variant, previous in row["results"].items():
                item = previous.copy()
                if "skipped" not in item:
                    verdict = checkpoint.cases.get(answer_key(dataset, question.ref, item["hypothesis"]))
                    item.update(old_judge_correct=previous["judge_correct"], old_rule_correct=previous["rule_correct"],
                                judge_correct=verdict["correct"] if verdict else None,
                                judge_tokens=verdict["judge_tokens"] if verdict else 0,
                                rule_correct=rule_score(question, item["hypothesis"]))
                variants[variant] = item
            rescored.append({**row, "results": variants, "disputed_reference": is_disputed_reference(question)})
        results.setdefault(dataset, {})[version] = {
            "source_report": path.as_posix(), "old_summary": original["summary"],
            "new_summary": summaries(rescored, original["cost_weights"], True), "cases": rescored,
        }
    return results


async def rejudge(options) -> dict:
    reports, questions, requests = frozen_answers(options.data_dir, options.report_dir)
    settings = Settings.from_env()
    settings.consolidation.require("CONSOLIDATION")
    signature = identifier(json_text({
        "judge": [JUDGE_REVISION, settings.consolidation.base_url, settings.consolidation.model,
                  settings.consolidation.thinking],
        "sources": [digest for _, digest, _ in reports.values()], "requests": list(requests),
    }))
    checkpoint = CaseCheckpoint(options.checkpoint, signature)
    previous_tokens = sum(row["reported_model_tokens"] for row in checkpoint.cases.values())
    transport = BenchmarkTransport(options.max_provider_tokens)
    transport.reported = previous_tokens
    metrics = ProviderMetrics()
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    error = None
    async with httpx.AsyncClient(transport=transport, timeout=60) as client:
        async def judge(key: str, request: tuple) -> None:
            measured = ProviderMetrics()
            model = OpenAIConsolidation(client, settings.consolidation, counter, measured, retry_transient=False)
            try:
                correct, judge_tokens = await judge_response(model, *request)
                usage = measured.snapshot()["consolidation"]["usage"] or {}
                checkpoint.save({"question_id": key, "correct": correct, "judge_tokens": judge_tokens,
                                 "reported_model_tokens": usage.get("total_tokens", 0)})
            finally:
                metrics.calls["consolidation"].extend(measured.calls["consolidation"])

        pending = [(key, request) for key, request in requests.items() if key not in checkpoint.cases]
        for start in range(0, len(pending), 3):
            done = await asyncio.gather(*(judge(*item) for item in pending[start:start + 3]), return_exceptions=True)
            failure = next((item for item in done if isinstance(item, BaseException)), None)
            if failure is not None:
                if not isinstance(failure, (BenchmarkStopped, httpx.HTTPError, RuntimeError, ValueError)):
                    raise failure
                error = transport.stop_reason or str(failure)
                break
            if start % 30 == 0 or len(checkpoint.cases) == len(requests):
                print(f"Frozen responses judged: {len(checkpoint.cases)}/{len(requests)}", flush=True)

    return {
        "created_at": datetime.now(UTC).isoformat(), "complete": len(checkpoint.cases) == len(requests),
        "judge": {"version": JUDGE_REVISION, "model": settings.consolidation.model, "temperature": 0}, "failure": error,
        "unique_requests": len(requests), "unique_completed": len(checkpoint.cases),
        "provider_budget": transport.snapshot(), "carried_judge_tokens": previous_tokens,
        "current_run_judge": route_snapshot(metrics)["consolidation"],
        "datasets": apply_verdicts(reports, questions, checkpoint),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--checkpoint", type=Path, default=Path("data/benchmarks/phase4.v3.2.rejudge.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("eval/phase4_v3_2_rejudge.json"))
    parser.add_argument("--max-provider-tokens", type=int, default=60_000)
    options = parser.parse_args()
    if options.max_provider_tokens <= 0:
        parser.error("--max-provider-tokens must be positive")
    report = asyncio.run(rejudge(options))
    options.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = options.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(options.output)
    print(f"Report: {options.output} · {report['provider_budget']}", flush=True)
    if not report["complete"]:
        raise SystemExit(report["failure"] or "Rejudge incomplete")


if __name__ == "__main__":
    main()
