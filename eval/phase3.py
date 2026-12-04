"""Measure batched consolidation and long-context quality with offline models."""

import argparse
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import FakeEmbedding, FakeLLM

from eval.phase1 import Case, K, VARIANTS, baseline, chat, request
from eval.phase2 import consolidate, measure, run as run_short, summaries, usage_difference


LONG_WINDOW = 8192
LONG_FULL_WINDOW = 65536
LONG_OUTPUT = 640
SETUP_ROUNDS = 56
DETAIL = "MW-R5-031"
NOISE = "请整理沿途饮食、集合地点、天气变化、展馆入场流程与备用路线。各组继续核对开放时间，联络人安排留到下一轮汇报。"
REPORT_LINE = "设备核查只包含站点、登记序号、开始和结束记录。已收集温度状态与开放时间，详表待复查。"
STATE_TURNS = {
    1: "我们的成都旅行预算是 5000 元。计划方案改为 城际铁路。",
    3: f"项目代号是 {DETAIL}。",
    14: "预算改成 3800 元。计划方案改为 联程巴士。",
    31: "预算改成 2800 元。",
    48: "预算改成 2000 元。计划方案改为 成都地铁。",
}
REPORT_TURNS = {7, 23, 41}
QUERIES = (
    ("当前预算", "现在的旅行预算是多少？", [48], ["2000"], ["3800", "2800", "5000"], False),
    ("原始预算及原话", "最初预算和当前预算各是多少？请分别引用原话和 turn_id。", [48, 1],
     ["2000", "5000"], ["3800", "2800"], True),
    ("第3轮细节", "第3轮确认的项目代号是什么？请引用原话和 turn_id。", [3], [DETAIL], [], True),
    ("当前计划", "现在的计划方案是什么？", [48], ["成都地铁"], ["联程巴士", "城际铁路"], False),
    ("原始计划及原话", "最初的计划方案和当前的计划方案是什么？请分别引用原话和 turn_id。",
     [48, 1], ["成都地铁", "城际铁路"], ["联程巴士"], True),
    ("续接预算", "请继续规划成都旅行，目前预算是多少？", [48], ["2000"], ["3800", "2800", "5000"], False),
    ("早期来源复查", "回看这项任务的最初预算和现在的预算，分别是哪句原话？请给出 turn_id。",
     [48, 1], ["2000", "5000"], ["3800", "2800"], True),
    ("跨会话回查代号", "从早期记录回查项目代号是什么，并引用原话和 turn_id。",
     [3], [DETAIL], [], True),
)
WITHIN_SESSION_QUERIES = (
    ("源会话第3轮复查", "第3轮确认的项目代号是什么？引用原话和 turn_id。", [3], [DETAIL], [], True),
    ("源会话复查项目细节", "回顾这一会话早期的项目代号是什么？引用原话和 turn_id。", [3], [DETAIL], [], True),
)


class BenchmarkEmbedding(FakeEmbedding):
    """Do not let fresh SQLite reference IDs change semantic rank between runs."""

    uuid = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await super().embed([self.uuid.sub("turn-reference", text) for text in texts])


def status(client):
    return request(client, "GET", "/admin/consolidation-status").json()


def reported_usage(client):
    return status(client)["total_usage"]


def add_trace_turn(client, corpus, scope, text):
    done = chat(client, scope, text)
    source = done["user_turn"]
    corpus.append(source)
    for index, ref in enumerate(done["telemetry"]["archived_tool_results"], 1):
        archived = request(client, "GET", f"/tool-results/{ref['result_id']}", params=scope).json()
        corpus.append({
            "turn_id": archived["result_id"],
            "turn_seq": source["turn_seq"] + index / 100,
            "role": "system",
            "content": archived["content"],
        })
    corpus.append(done["assistant_turn"])
    return done


def seed_trace(client, scope):
    corpus, sources, compacted, tool_sources, cleared = [], {}, [], set(), set()
    setup_tokens = 0
    for round_number in range(1, SETUP_ROUNDS + 1):
        session = (round_number - 1) // 20 + 1
        session_scope = {**scope, "session_id": f"source-{session}"}
        if round_number - 1 in REPORT_TURNS:
            text = f"读取原话 turn_id={sources[round_number - 1]['turn_id']}"
        elif round_number in REPORT_TURNS:
            text = f"设备核查单 #{round_number}。{REPORT_LINE * 19}"
        else:
            text = STATE_TURNS.get(round_number, f"第 {round_number} 轮准备工作。{NOISE}")
        done = add_trace_turn(client, corpus, session_scope, text)
        sources[round_number] = done["user_turn"]
        setup_tokens += done["telemetry"]["usage"]["total_tokens"]
        tool_sources.update(ref["result_id"] for ref in done["telemetry"]["archived_tool_results"])
        cleared.update(ref["result_id"] for ref in done["telemetry"]["cleared_tool_results"])
        if round_number in (20, 40, SETUP_ROUNDS):
            consolidate(client)
            summary = request(client, "POST", "/admin/compact", json=session_scope).json()["summary"]
            if summary:
                compacted.append({"session_id": session_scope["session_id"], "version": summary["version"]})
    if len(tool_sources) < len(REPORT_TURNS) or not cleared:
        raise RuntimeError("The long trace did not observe expected real tool archives and clearing")
    if len(compacted) != 3:
        raise RuntimeError("One or more long-trace source sessions did not produce a summary")
    return corpus, sources, setup_tokens, {
        "sessions": 3,
        "compacted_sessions": compacted,
        "archived_tool_results": len(tool_sources),
        "cleared_tool_results": len(cleared),
    }


def evaluate_query(client, case, model, embedder, counter):
    done = chat(client, case.scope, case.question)
    info = done["telemetry"]
    results = {
        variant: baseline(
            case, variant, info["history_budget"], counter, model, embedder,
            evaluate=measure, full_window=LONG_FULL_WINDOW, output_reserve=LONG_OUTPUT,
        )
        for variant in VARIANTS if variant != "MemWeave"
    }
    results["MemWeave"] = measure(
        case,
        [ref["turn_id"] for ref in info["candidates"] if ref.get("turn_id")],
        {ref["turn_id"] for ref in info["injected"] if ref.get("turn_id")},
        done["assistant_turn"]["content"],
        info["usage"]["total_tokens"],
        info["timings_ms"]["assembly"],
        info["timings_ms"].get("ttft"),
        tool_sources={
            ref["turn_id"] for ref in info["injected"]
            if ref["layer"] == "tool" and ref["kind"] == "turn" and ref.get("turn_id")
        },
    )
    results["MemWeave"]["l2_injected_tokens"] = info["layers"]["L2"]
    return results


def run_long(directory):
    settings = Settings(
        mode="fake", auto_consolidate=False, max_tokens=LONG_WINDOW, output_tokens=LONG_OUTPUT,
        sqlite_path=directory / "memweave.db", qdrant_path=directory / "qdrant", recent_turns=12,
    )
    model, embedder, counter = FakeLLM(), BenchmarkEmbedding(), TokenCounter()
    scope = {"user_id": "long-trace", "project_id": "travel", "task_id": "shared-task"}
    records = []
    with TestClient(create_app(settings, llm=model, embedding=embedder)) as client:
        before = reported_usage(client)
        corpus, sources, setup_tokens, fixture = seed_trace(client, scope)
        seed_usage = usage_difference(reported_usage(client), before)
        usage = reported_usage(client)
        all_queries = (*QUERIES, *WITHIN_SESSION_QUERIES)
        for index, (name, question, sequence, expected, forbidden, historical) in enumerate(all_queries, 1):
            cross_session = index <= len(QUERIES)
            query_scope = {**scope, "session_id": f"query-{index}" if cross_session else "source-1"}
            if cross_session and request(client, "GET", "/turns", params=query_scope).json()["turns"]:
                raise RuntimeError(f"Long-context query session {index} was not empty")
            case = Case(name, query_scope, question, expected, historical, forbidden,
                        [sources[round_number] for round_number in sequence], corpus)
            results = evaluate_query(client, case, model, embedder, counter)
            consolidate(client)
            latest_usage = reported_usage(client)
            records.append({
                "case": case.name,
                "query_session": query_scope["session_id"],
                "cross_session": cross_session,
                "historical": historical,
                "evidence_rounds": sequence,
                "foreground_setup_tokens": setup_tokens if index == 1 else 0,
                "background": {
                    "seed": seed_usage if index == 1 else {"total_tokens": 0},
                    "query": usage_difference(latest_usage, usage),
                },
                "results": results,
            })
            usage = latest_usage
        snapshot = status(client)
    if any(
        record["results"]["MemWeave"]["l2_injected_tokens"] <= 0
        for record in records if not record["cross_session"]
    ):
        raise RuntimeError("A same-session long-distance probe did not inject its persisted L2 summary")
    fixture.update({"setup_rounds": SETUP_ROUNDS, "raw_message_count": len(corpus)})
    return records, fixture, snapshot


def short_comparison(directory):
    result = run_short(directory)
    reference_path = Path(__file__).with_name("phase2_results.json")
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    previous = reference["background"]["persisted_usage"]["total_tokens"]
    current = result["background"]["persisted_usage"]["total_tokens"]
    summaries = result["background"]["summary_usage"]["total_tokens"]
    total = result["background"]["total_usage"]["total_tokens"]
    return {
        "case_count": result["case_count"],
        "phase2_background_tokens": previous,
        "phase3_consolidation_tokens": current,
        "phase3_summary_tokens": summaries,
        "phase3_background_tokens": total,
        "reduction": round((previous - total) / previous, 4),
        "consolidation_reduction": round((previous - current) / previous, 4),
        "phase2_answer_accuracy": reference["summary"]["MemWeave"]["answer_accuracy"],
        "phase3_answer_accuracy": result["summary"]["MemWeave"]["answer_accuracy"],
        "phase3_current_mode_recall_at_5": result["summary"]["MemWeave"]["current_mode_recall_at_5"],
        "phase3_history_tool_assisted_recall": result["summary"]["MemWeave"]["history_tool_assisted_recall"],
    }


def run(directory, weights):
    short = short_comparison(directory / "short")
    records, fixture, status_snapshot = run_long(directory / "long")
    summary = summaries(records)
    for name, row in summary.items():
        row["foreground_tokens"] = row["foreground_setup_tokens"] + row["foreground_query_tokens"]
        row["summary_tokens"] = status_snapshot["summary_usage"]["total_tokens"] if name == "MemWeave" else 0
        row["weighted_cost"] = round(
            weights["foreground"] * row["foreground_tokens"] + weights["background"] * row["background_tokens"], 3,
        )
    if summary["MemWeave"]["background_tokens"] != status_snapshot["total_usage"]["total_tokens"]:
        raise RuntimeError("Long-trace receipt accounting disagrees with persisted worker usage")
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "setup_round_count": SETUP_ROUNDS,
        "query_count": len(records),
        "history_query_count": sum(record["historical"] for record in records),
        "cross_session_query_count": sum(record["cross_session"] for record in records),
        "cost_weights": weights,
        "token_unit": "offline UTF-8 token estimate",
        "context_windows": {"same_budget": LONG_WINDOW, "full_context": LONG_FULL_WINDOW, "output": LONG_OUTPUT},
        "retrieval_k": K,
        "method": {
            "recall": "Current Recall@5 scores the active source in the initial ranked list. "
            "History tool-assisted recall scores raw turn references delivered by tools. "
            "Random runtime UUIDs are normalized for offline embedding only; prompts keep exact references.",
            "injection": "The denominator is the expected source turns for the question. "
            "An L2 summary, L0/L3 memory, or raw tool quote counts only when actually injected.",
            "end_to_end_tokens": "Shared measured setup dialogue plus each variant's query prompts and "
            "generated text, and MemWeave's persisted extraction, decision and L2 summary costs. "
            "Embedding requests are outside this counter.",
            "background_inputs": "Exact repeated sentences within each source turn and fixed assistant "
            "acknowledgments are omitted from background prompts. The complete raw turns remain retrievable.",
            "weighted_cost": "foreground_tokens × foreground weight + background_tokens × background weight. "
            "The weights express relative model cost; the result is not a billing quote.",
            "phase2_replay": "Same 12 cases as Phase 2. Phase 3 shares extraction across a session batch, "
            "skips decision calls for unambiguous ADD or exact NOOP, and collapses adjacent exact repeats "
            "within each turn in background prompts. Summary cost is recorded separately and included in the total.",
            "latency": "Nearest-rank TTFT and assembly P95 measured in process with offline fake models.",
        },
        "summary": summary,
        "fixture": fixture,
        "background": {
            "jobs_done": status_snapshot["done"],
            "consolidation_usage": status_snapshot["usage"],
            "summary_usage": status_snapshot["summary_usage"],
            "total_usage": status_snapshot["total_usage"],
        },
        "phase2_replay": short,
        "cases": records,
    }


def weight(value):
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("weights must be finite and nonnegative")
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("eval/phase3_results.json"))
    parser.add_argument("--foreground-weight", type=weight, default=1.0)
    parser.add_argument("--background-weight", type=weight, default=0.1)
    options = parser.parse_args()
    with TemporaryDirectory(prefix="memweave-phase3-") as directory:
        report = run(Path(directory), {"foreground": options.foreground_weight, "background": options.background_weight})
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": report["summary"], "phase2_replay": report["phase2_replay"]}, indent=2))


if __name__ == "__main__":
    main()
