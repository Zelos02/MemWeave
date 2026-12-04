"""Validate the v4.5.1 treatment using only local frozen receipts and corpus copies."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from contextvars import ContextVar
import json
from pathlib import Path
from types import SimpleNamespace

from eval import phase4, v4_5_locomo100 as previous
from eval.v4_4_locomo100_strategies import backfill
from eval.v4_5_locomo100_diagnose import AssemblyProbe, FrozenEmbedding, RecordedReranker, measure, summarize, test_receipt
from eval.v4_5_1_locomo100_protection import STATE, atomic_json, capture_protection
from memweave.config import Settings


OUTPUT = Path("eval/v4_5_1_locomo100_stage0.json")
MAX_FIRST_INPUT = 1_450
MIN_INJECTION_PERCENT = 70.56
WATCHED = {
    "conv-41:35": ("D18:3",),
    "conv-26:76": ("D18:15", "D18:16", "D18:17"),
    "conv-26:85": ("D2:8",),
    "conv-41:67": ("D1:12",),
    "conv-41:47": ("D1:4",),
    "conv-41:5": ("D3:15",),
    "conv-41:6": (),
    "conv-26:37": (),
}


class ToolSchemaProbe(AssemblyProbe):
    def __init__(self):
        self.names = ContextVar("first_turn_tool_names")

    async def stream(self, messages, *, tools, max_tokens):
        self.names.set(sorted(tool["function"]["name"] for tool in tools))
        async for delta in super().stream(messages, tools=tools, max_tokens=max_tokens):
            yield delta


class ArchiveObservation:
    def __init__(self, chat):
        self.chat = chat
        self.telemetry = None

    async def events(self, *args, **kwargs):
        async for event, payload in self.chat.events(*args, **kwargs):
            if event == "done":
                self.telemetry = payload["telemetry"]
            yield event, payload


def assess(rows, summary):
    by_qid = {row["question_id"]: row for row in rows}
    watched = {}
    for qid, sources in WATCHED.items():
        row = by_qid[qid]
        injected = set(row.get("raw_archival_sources", ()))
        untruncated = set(row.get("complete_raw_archival_sources", ()))
        watched[qid] = {
            "required_source_ids": list(sources),
            "present_source_ids": sorted(injected.intersection(sources)),
            "untruncated_source_ids": sorted(untruncated.intersection(sources)),
            "direct_answer_reason": row["direct_answer_reason"],
            "compact_read_tools": row["compact_read_tools"],
            "first_turn_tool_names": row["first_turn_tool_names"],
        }
    injection, = [item for item in summary["retrieval"]["all_paired"] if item["metric"] == "injection_hit_rate"]
    local_input = summary["first_turn_input_tokens"]["v4_5_all_mean"]
    required_tools = ["get_task_history", "search_turns"]
    # Compare at the same precision as the published iter3 first-turn baseline.
    injection_percent = round(100 * injection["v4_5"], 2)
    checks = {
        "conv_41_35_d18_3_untruncated": watched["conv-41:35"]["untruncated_source_ids"] == ["D18:3"],
        "conv_26_76_all_three_turns": watched["conv-26:76"]["untruncated_source_ids"] == list(WATCHED["conv-26:76"]),
        "conv_26_85_d2_8_restored": watched["conv-26:85"]["untruncated_source_ids"] == ["D2:8"],
        "conv_41_67_d1_12_restored": watched["conv-41:67"]["untruncated_source_ids"] == ["D1:12"],
        "conv_41_47_d1_4_restored": watched["conv-41:47"]["untruncated_source_ids"] == ["D1:4"],
        "conv_41_5_d3_15_restored": watched["conv-41:5"]["untruncated_source_ids"] == ["D3:15"],
        "conv_41_6_compact_tools": (watched["conv-41:6"]["direct_answer_reason"] is None
                                   and watched["conv-41:6"]["compact_read_tools"]
                                   and watched["conv-41:6"]["first_turn_tool_names"] == required_tools),
        "conv_26_37_compact_tools": (watched["conv-26:37"]["direct_answer_reason"] is None
                                    and watched["conv-26:37"]["compact_read_tools"]
                                    and watched["conv-26:37"]["first_turn_tool_names"] == required_tools),
        "mean_first_input_at_most_1450": local_input <= MAX_FIRST_INPUT,
        "paired_injection_at_least_70_56_percent": injection["n"] == 75 and injection_percent >= MIN_INJECTION_PERCENT,
    }
    return {
        "checks": checks,
        "passed": all(checks.values()),
        "watched_questions": watched,
        "mean_local_input_tokens": local_input,
        "paired_injection_count": injection["n"],
        "paired_mean_injection": injection["v4_5"],
        "paired_mean_injection_percent": injection_percent,
    }


async def diagnose(*, pytest_log, output):
    settings = Settings.from_env()
    protection = capture_protection()
    if not protection["complete"] or protection["matched"] != 187:
        raise ValueError("The protected baseline or historical archive differs from its snapshot")
    signature = previous.evidence_fingerprint(settings)
    _, cohorts, frozen = previous.load_frozen_inputs()
    questions = {q.ref: q for cohort in cohorts.values() for q in cohort}
    if len(questions) != 100:
        raise ValueError("Expected all 100 frozen LoCoMo questions")
    old = {row["question_id"]: row for row in frozen["cases"] if row["strategy"] == previous.STRATEGY}
    embedding = FrozenEmbedding(questions, settings.embedding)
    reranker = RecordedReranker(settings.rerank.model)
    tests = test_receipt(pytest_log)
    probe = ToolSchemaProbe()

    async with AsyncExitStack() as stack:
        corpora = await previous.open_corpora(stack, settings, cohorts, llm=probe,
                                             embedding=embedding, reranker=reranker)
        backfills = {label: await backfill(app.state.memory, replay) for label, (app, replay) in corpora.items()}
        semaphore = asyncio.Semaphore(4)

        async def one(question):
            async with semaphore:
                app, replay = corpora[question.corpus]
                observation = ArchiveObservation(app.state.chat)
                view = SimpleNamespace(state=SimpleNamespace(chat=observation))
                row = await measure(view, replay, question)
                row["first_turn_tool_names"] = probe.names.get()
                info = observation.telemetry
                visible_turns = [item.turn_id for item in info.injected]
                available_turns = [item.turn_id for item in info.evidence_trace
                                   if item.stage in {"selected_for_assembly", "adjacent_turn", "adjacent_backreference"}
                                   and item.drop_reason is None]
                row["recall_before_archival_budget"] = phase4.recall(
                    question, replay.turns, visible_turns + available_turns,
                )
                if question.ref not in WATCHED:
                    return row
                raw = [(item, replay.turns[item.turn_id]) for item in info.injected
                       if item.layer == "L3" and item.kind == "turn" and item.turn_id in replay.turns]
                row["raw_archival_sources"] = [source.ref for _, source in raw]
                row["complete_raw_archival_sources"] = [
                    source.ref for item, source in raw
                    if source.turn is not None and item.content == source.turn.content
                ]
                row["watched_source_trace"] = [
                    {**item.model_dump(exclude_none=True), "source_id": replay.turns[item.turn_id].ref}
                    for item in info.evidence_trace if item.turn_id in replay.turns
                    and replay.turns[item.turn_id].ref in WATCHED[question.ref]
                ]
                return row

        rows = await asyncio.gather(*(one(question) for question in questions.values()))
    if capture_protection() != protection or previous.evidence_fingerprint(settings) != signature:
        raise ValueError("Protected inputs or production sources changed during the replay")
    if any(row["new_turn_embeddings"] for row in backfills.values()) or reranker.fetched or len(reranker.used) != 99:
        raise ValueError("Unexpected provider route or frozen Rerank coverage")
    summary = summarize(rows, old)
    summary["v451_checks"] = assessment = assess(rows, summary)
    status = ("passed" if assessment["passed"] else "held") if tests else "diagnosed"
    result = {
        "status": status, "questions": len(rows), "evidence_fingerprint": signature, "pytest": tests,
        "deepseek_requests": 0, "new_consolidation_requests": 0, "new_raw_turn_embeddings": 0,
        "frozen_query_embeddings": len(embedding.vectors), "rerank": reranker.bill(), "protection": protection,
        "backfills_on_copies": backfills, "summary": summary, "cases": rows,
    }
    atomic_json(output, result)
    print(json.dumps({"status": status, "assessment": assessment, "rerank": result["rerank"],
                      "protected_sha256_match": protection["matched"], "pytest": tests}, indent=2))
    return int(status == "held")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pytest-log", type=Path, help="seal Stage 0 with a complete pytest receipt")
    mode.add_argument("--preview", action="store_true", help="write provisional results in the new state directory")
    options = parser.parse_args()
    return asyncio.run(diagnose(pytest_log=options.pytest_log,
                               output=STATE / "stage0-preview.json" if options.preview else OUTPUT))


if __name__ == "__main__":
    raise SystemExit(main())
