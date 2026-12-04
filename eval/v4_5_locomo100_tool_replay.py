"""Replay recorded first Chat responses to compare tool continuation inputs locally."""

import asyncio
import base64
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from statistics import mean
from unittest.mock import patch

import httpx

from eval import phase4
from eval.v3_3_replay import case_scope
from eval.v4_4_locomo100_strategies import backfill
from eval.v4_5_locomo100 import load_frozen_inputs, open_corpora
from eval.v4_5_locomo100_diagnose import FrozenEmbedding, RecordedReranker
from eval.v4_5_locomo100_protection import STATE, atomic_json, capture_protection
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import LLMDelta, OpenAIChat


ATTEMPT = STATE / "attempt-1"
RESULTS = Path("eval/v4_5_locomo100_results.json")
OUTPUT = Path("eval/v4_5_locomo100_iteration2_tool_replay.json")


@dataclass
class Replay:
    request: dict
    receipt: dict
    first_input_matches: bool = False
    continuation_input_tokens: int = 0


current = ContextVar("current_replay")


def receipts(question_ids):
    first = {}
    for line in (ATTEMPT / "provider_ledger.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["kind"] == "start" and row["route"] == "chat" and row["target"] in question_ids:
            first.setdefault(row["target"], row)
    by_request = {row["id"]: qid for qid, row in first.items()}
    out = {}
    for line in (ATTEMPT / "wire_responses.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if (qid := by_request.get(row["request_id"])) is not None:
            if row["status"] != 200 or row["fingerprint"] != first[qid]["fingerprint"]:
                raise ValueError("Invalid recorded first response")
            out[qid] = (first[qid], row)
    if out.keys() != question_ids:
        raise ValueError("Missing first Chat receipts")
    return out


async def local_transport(request):
    state = current.get()
    wire = await request.aread()
    fingerprint = hashlib.sha256(request.url.path.encode("utf-8") + b"\0" + wire).hexdigest()
    state.first_input_matches = fingerprint == state.request["fingerprint"]
    return httpx.Response(200, headers={"content-type": state.receipt["type"]},
                          content=base64.b64decode(state.receipt["body"], validate=True))


class ChatReplay:
    def __init__(self, llm, counter):
        self.llm, self.counter = llm, counter

    async def stream(self, messages, *, tools, max_tokens):
        if any(message["role"] == "tool" for message in messages):
            if tools:
                raise RuntimeError("The continuation unexpectedly exposed tool schemas")
            current.get().continuation_input_tokens = self.counter.messages(messages)
            yield LLMDelta(text="Local continuation input captured.")
            return
        async for delta in self.llm.stream(messages, tools=tools, max_tokens=max_tokens):
            yield delta


async def run():
    settings = Settings.from_env()
    _, cohorts, _ = load_frozen_inputs()
    questions = {question.ref: question for rows in cohorts.values() for question in rows}
    old = json.loads(RESULTS.read_text(encoding="utf-8"))
    if old["attempt"] != ATTEMPT.name or old["phase"] != "canary":
        raise ValueError("The replay requires the original canary attempt")
    tool_rows = {row["question_id"]: row for row in old["cases"] if row["tool_rounds"] == 1}
    wires = receipts(tool_rows.keys())
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(transport=httpx.MockTransport(local_transport)))
        chat = ChatReplay(OpenAIChat(client, settings.chat, temperature=0.0), counter)
        corpora = await open_corpora(
            stack, settings, cohorts, llm=chat, embedding=FrozenEmbedding(questions, settings.embedding),
            reranker=RecordedReranker(settings.rerank.model),
        )
        for app, corpus in corpora.values():
            await backfill(app.state.memory, corpus)

        async def measure(qid):
            question = questions[qid]
            app, corpus = corpora[question.corpus]
            state = Replay(*wires[qid])
            token = current.set(state)
            try:
                async for event, payload in app.state.chat.events(
                    case_scope(question), phase4.answer_prompt(question), read_only=True, persist_turn=False,
                    retrieval_query=question.text, collect_evidence_trace=True,
                ):
                    if event == "done" and state.continuation_input_tokens:
                        info = payload["telemetry"]
                        return {
                            "same_first_request_as_live": state.first_input_matches,
                            "continuation_input_tokens": state.continuation_input_tokens,
                            "injected_gold": sorted(set(question.evidence).intersection(
                                phase4.source_units(question, corpus.turns, [item.turn_id for item in info.injected]))),
                        }
            finally:
                current.reset(token)
            raise RuntimeError(f"No tool continuation for {qid}")

        async def measure_all():
            return dict(zip(tool_rows, await asyncio.gather(*(measure(qid) for qid in tool_rows)), strict=True))

        with patch("memweave.agent.chat._is_unkeyed_history", return_value=False):
            control = await measure_all()
        capped = await measure_all()
    paired = {qid: {"without_history_cap": control[qid], "with_history_cap": capped[qid]} for qid in tool_rows}
    matched = [row for row in paired.values() if row["with_history_cap"]["same_first_request_as_live"]]
    if not matched:
        raise RuntimeError("No recorded first requests matched the local replay")
    protection = capture_protection()
    result = {
        "deepseek_requests": 0,
        "continuation_inputs_only": True,
        "matched_first_requests": len(matched),
        "recorded_tool_cases": len(paired),
        "matched_mean_without_history_cap": mean(row["without_history_cap"]["continuation_input_tokens"] for row in matched),
        "matched_mean_with_history_cap": mean(row["with_history_cap"]["continuation_input_tokens"] for row in matched),
        "matched_gold_losses": [qid for qid, row in paired.items()
                                if row["with_history_cap"]["same_first_request_as_live"] and
                                not set(row["without_history_cap"]["injected_gold"]).issubset(row["with_history_cap"]["injected_gold"])],
        "protection": protection,
        "cases": paired,
    }
    if not protection["complete"]:
        raise ValueError("Protected files changed")
    atomic_json(OUTPUT, result)
    print(json.dumps({key: value for key, value in result.items() if key != "cases"}, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
