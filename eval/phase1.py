"""Run the four Phase 1 baselines with the same offline model and fixtures."""

import argparse
import asyncio
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.llm import FakeEmbedding, FakeLLM


VARIANTS = ("Recent-Truncate", "Naive-RAG", "Full-Context", "MemWeave")
WINDOW = 4096
FULL_WINDOW = 16384
OUTPUT = 384
K = 5
SUBJECTS = ("成都", "厦门", "苏州", "杭州", "西安", "昆明", "武汉", "青岛", "天津", "南京")
PREFERENCES = ("简洁答复", "先给结论")
SYSTEM = "根据用户已确认的信息回答问题。需要溯源时，引用原话和对应的 turn_id。"
DISTRACTION = (
    "接下来汇总沿途用餐、预约开放时间、步行安排和备选路线。请确认出发时段、"
    "集合地点、各组联系人、天气变化和行程替代选项。若资料尚未齐备，先登记、"
    "归档并持续追踪。到达后还需要核对展馆入场规则并划分各景点停留时长。"
)


@dataclass
class Case:
    name: str
    scope: dict
    question: str
    expected: list[str]
    historical: bool = False
    forbidden: list[str] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    corpus: list[dict] = field(default_factory=list)
    update_checks: list[bool] = field(default_factory=list)
    stale_rejected: bool | None = None
    foreground_seed_tokens: int = 0


def request(client, method, route, **kwargs):
    response = client.request(method, f"/api/v1{route}", **kwargs)
    response.raise_for_status()
    return response


def chat(client, scope, message):
    response = request(client, "POST", "/chat/stream", json={**scope, "message": message})
    for event in response.text.split("\n\n"):
        label, _, payload = event.partition("\ndata: ")
        if label == "event: done":
            return json.loads(payload)
    raise RuntimeError(response.text)


def append(client, case, text, scope=None):
    done = chat(client, scope or case.scope, text)
    case.corpus.extend((done["user_turn"], done["assistant_turn"]))
    case.foreground_seed_tokens += done["telemetry"]["usage"]["total_tokens"]
    return done["user_turn"]


def source_fields(turn, version):
    return dict(
        source_turn_id=turn["turn_id"], source_turn_seq=turn["turn_seq"], expected_version=version
    )


def seed_budget_case(client, index, subject, *, consolidate=None):
    task_id = f"task-{index:02d}"
    scope = dict(user_id="benchmark", project_id="travel", task_id=task_id, session_id="planning")
    history = index % 2 == 0
    original = 5000 + 130 * index
    latest = 2000 + 110 * index
    values = [original, latest]
    if index % 3 == 0:
        values.insert(1, 3200 + 150 * index)
    question = f"继续推进{subject}旅行计划，目前预算是多少？"
    if history:
        question += "最初预算是多少？分别是我哪句话说的？"
    expected = [str(latest), str(original)] if history else [str(latest)]
    forbidden = [str(v) for v in values[:-1] if not history or v != original]
    case = Case(subject, scope, question, expected, history, forbidden)
    sources = []
    for version, value in enumerate(values):
        update = "预算改为" if version else "最初预算是"
        turn = append(client, case, f"{subject}旅行计划{update} {value} 元。")
        sources.append(turn)
        if consolidate is None:
            result = request(
                client,
                "PATCH",
                f"/tasks/{task_id}/state",
                json={**scope, **source_fields(turn, version), "slot_key": "budget", "value": value},
            ).json()
        else:
            consolidate(client)
            chain = request(
                client, "POST", "/memories/search",
                json={**scope, "slot_key": "budget", "query_mode": "history"},
            ).json()["memories"]
            if len(chain) != version + 1 or chain[-1]["source_turn_id"] != turn["turn_id"]:
                raise RuntimeError(f"Automatic consolidation did not write {subject} budget version {version + 1}")
            result = {"memory": chain[-1], "old_memory": chain[-2] if version else None}
        if version:
            old, new = result["old_memory"], result["memory"]
            case.update_checks.append(
                old["value"] == values[version - 1]
                and old["status"] == "superseded"
                and old["superseded_by"] == new["memory_id"]
                and old["valid_to"] == new["valid_from"]
                and new["version"] == version + 1
                and new["value"] == value
            )
    stale = client.patch(
        f"/api/v1/tasks/{task_id}/state",
        json={**scope, **source_fields(sources[0], len(sources)), "slot_key": "budget", "value": original},
    )
    case.stale_rejected = (
        stale.status_code == 409 and stale.json()["detail"]["audit"]["action"] == "REJECTED_STALE"
    )
    case.evidence = [sources[-1], sources[0]] if history else [sources[-1]]
    for number in range(1, 7):
        append(client, case, f"{subject}第{number}轮规划。{DISTRACTION * 5}")
    case.scope = {**scope, "session_id": "follow-up"}
    return case


def seed_preference_case(client, index, preference, *, consolidate=None):
    scope = dict(
        user_id=f"preference-{index}", project_id="first", task_id="onboarding", session_id="intro"
    )
    case = Case(f"用户偏好 {index}", scope, "我的答复风格偏好是什么？", [preference])
    turn = append(client, case, f"我偏好{preference}。")
    case.evidence = [turn]
    if consolidate is None:
        request(
            client,
            "POST",
            "/memories",
            json={
                **scope,
                **source_fields(turn, 0),
                "content": preference,
                "slot_key": "style",
                "visibility": "user",
                "memory_type": "preference",
            },
        )
    else:
        consolidate(client)
    case.scope = {**scope, "project_id": "other", "task_id": "research", "session_id": "work"}
    for number in range(1, 7):
        append(client, case, f"第{number}轮资料整理。{DISTRACTION * 5}")
    return case


def baseline_message(turn):
    return {"role": turn["role"], "name": turn["turn_id"], "content": turn["content"]}


def fit_history(ranked_turns, history_budget, count_tokens, *, stop_on_overflow=False):
    chosen = []
    remaining = history_budget
    for turn in ranked_turns:
        cost = count_tokens.message(baseline_message(turn))
        if cost <= remaining:
            chosen.append(turn)
            remaining -= cost
        elif stop_on_overflow:
            break
    return sorted(chosen, key=lambda turn: turn["turn_seq"])


def similarity(left, right):
    norm = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
    return sum(a * b for a, b in zip(left, right, strict=True)) / norm if norm else 0


async def complete(llm, messages, max_tokens=OUTPUT):
    pieces = []
    first = None
    async for event in llm.stream(messages, tools=[], max_tokens=max_tokens):
        if first is None and event.text:
            first = perf_counter()
        if event.text:
            pieces.append(event.text)
    return "".join(pieces), first


def token_present(token, text):
    if token.isnumeric():
        return bool(re.search(rf"(?<!\d){token}(?!\d)\s*元", text))
    return token in text


def metrics(case, candidates, injected, answer, tokens, assembly, ttft):
    relevant = {turn["turn_id"] for turn in case.evidence}
    hits = relevant.intersection(injected)
    numeric_or_preference_correct = all(token_present(value, answer) for value in case.expected)
    polluted = any(token_present(value, answer) for value in case.forbidden)
    sources_correct = all(
        turn["turn_id"] in answer and turn["content"] in answer for turn in case.evidence
    )
    return {
        "recall_at_5": len(relevant.intersection(candidates[:K])) / len(relevant)
        if candidates is not None else None,
        "injection_hit_rate": len(hits) / len(relevant),
        "answer_correct": numeric_or_preference_correct and not polluted
        and (not case.historical or sources_correct),
        "superseded_value_pollution": polluted if case.forbidden else None,
        "total_tokens": tokens,
        "assembly_ms": round(assembly, 3),
        "ttft_ms": round(ttft, 3) if ttft is not None else None,
    }


def baseline(case, variant, history_budget, count_tokens, model, embedder, *, evaluate=metrics,
             full_window=FULL_WINDOW, output_reserve=OUTPUT):
    started = perf_counter()
    newest_first = list(reversed(case.corpus))
    if variant == "Naive-RAG":
        query, *vectors = asyncio.run(
            embedder.embed([case.question, *(turn["content"] for turn in newest_first)])
        )
        ranked = sorted(
            zip(newest_first, vectors, strict=True),
            key=lambda item: similarity(item[1], query),
            reverse=True,
        )
        candidates = [turn for turn, _ in ranked[:K]]
        chosen = fit_history(candidates, history_budget, count_tokens)
    elif variant == "Full-Context":
        candidates = newest_first
        overhead = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": case.question},
        ]
        remaining = full_window - output_reserve - count_tokens.messages(overhead)
        chosen = fit_history(candidates, remaining, count_tokens)
        if len(chosen) != len(candidates):
            raise ValueError(f"Fixture {case.name} exceeds the full-context window")
    else:
        candidates = newest_first
        chosen = fit_history(candidates, history_budget, count_tokens, stop_on_overflow=True)
    messages = [
        {"role": "system", "content": SYSTEM},
        *(baseline_message(turn) for turn in chosen),
        {"role": "user", "content": case.question},
    ]
    assembled = perf_counter()
    answer, first = asyncio.run(complete(model, messages, output_reserve))
    tokens = count_tokens.messages(messages)
    return evaluate(
        case,
        [turn["turn_id"] for turn in candidates] if variant != "Full-Context" else None,
        {turn["turn_id"] for turn in chosen},
        answer,
        tokens + count_tokens(answer),
        (assembled - started) * 1000,
        (first - started) * 1000 if first is not None else None,
    )


def percentiles(results):
    available = sorted(value for value in results if value is not None)
    return round(available[math.ceil(len(available) * 0.95) - 1], 3) if available else None


def summaries(records):
    report = {}
    for variant in VARIANTS:
        rows = [record["results"][variant] for record in records]
        applicable = [row["superseded_value_pollution"] for row in rows if row["superseded_value_pollution"] is not None]
        recall = [row["recall_at_5"] for row in rows if row["recall_at_5"] is not None]
        report[variant] = {
            "recall_at_5": round(mean(recall), 4) if recall else None,
            "injection_hit_rate": round(mean(row["injection_hit_rate"] for row in rows), 4),
            "answer_accuracy": round(mean(row["answer_correct"] for row in rows), 4),
            "superseded_value_pollution_rate": round(mean(applicable), 4) if applicable else None,
            "assembly_p95_ms": percentiles(row["assembly_ms"] for row in rows),
            "ttft_p95_ms": percentiles(row["ttft_ms"] for row in rows),
            "total_tokens": sum(row["total_tokens"] for row in rows),
        }
    return report


def run(directory):
    from memweave.core.budget import TokenCounter

    settings = Settings(
        mode="fake",
        auto_consolidate=False,
        sqlite_path=directory / "memweave.db",
        qdrant_path=directory / "qdrant",
        max_tokens=WINDOW,
        output_tokens=OUTPUT,
    )
    records = []
    count_tokens = TokenCounter()
    model, embedder = FakeLLM(), FakeEmbedding()
    with TestClient(create_app(settings, llm=model, embedding=embedder)) as client:
        cases = [
            seed_budget_case(client, index, subject)
            for index, subject in enumerate(SUBJECTS, 1)
        ]
        cases.extend(
            seed_preference_case(client, index, preference)
            for index, preference in enumerate(PREFERENCES, 1)
        )
        for case in cases:
            done = chat(client, case.scope, case.question)
            telemetry = done["telemetry"]
            results = {
                variant: baseline(
                    case, variant, telemetry["history_budget"], count_tokens, model, embedder
                )
                for variant in VARIANTS
                if variant != "MemWeave"
            }
            results["MemWeave"] = metrics(
                case,
                list(dict.fromkeys(ref["turn_id"] for ref in telemetry["candidates"] if ref.get("turn_id"))),
                {ref["turn_id"] for ref in telemetry["injected"] if ref.get("turn_id")},
                done["assistant_turn"]["content"],
                telemetry["usage"]["total_tokens"],
                telemetry["timings_ms"]["assembly"],
                telemetry["timings_ms"]["ttft"],
            )
            records.append({"case": case.name, "results": results})
    update_checks = [check for case in cases for check in case.update_checks]
    stale_checks = [case.stale_rejected for case in cases if case.stale_rejected is not None]
    return {
        "provider": "FakeLLM / FakeEmbedding",
        "case_count": len(records),
        "online_window": WINDOW,
        "full_context_window": FULL_WINDOW,
        "output_reserve": OUTPUT,
        "retrieval_k": K,
        "method": {
            "recall_at_5": "Macro-average source-turn recall in the initial ranked candidate list. "
            "Tool evidence recalled after initial assembly contributes to injection hit rate. "
            "Full-Context has no retrieval rank.",
            "injection_hit_rate": "Macro-average relevant source-turn IDs in the final prompt or tool results.",
            "answer_accuracy": "Rule-based check of expected values and historical source quotations.",
            "total_tokens": "Estimated with the service's offline UTF-8 byte counter, including Phase 1 "
            "model/tool requests. The setup turns are outside the measured query.",
            "latency": "In-process offline timings in milliseconds. P95 uses nearest rank.",
        },
        "summary": summaries(records),
        "state_update_checks": {
            "soft_supersession": {"passed": sum(update_checks), "attempted": len(update_checks)},
            "late_source_rejection": {"passed": sum(stale_checks), "attempted": len(stale_checks)},
        },
        "cases": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("eval/phase1_results.json"))
    options = parser.parse_args()
    with TemporaryDirectory(prefix="memweave-phase1-") as directory:
        report = run(Path(directory))
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
