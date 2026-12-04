import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from memweave.agent.chat import EVIDENCE_GAP, TOOL_TRANSCRIPT_COMPACTED_WARNING, _readonly_completion
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter, turn_evidence
from memweave.llm import LLMDelta, ToolCall, json_text
from memweave.schemas import Scope, TokenUsage, Turn


def settings_for(tmp_path):
    return Settings(
        mode="fake", sqlite_path=tmp_path / "memory.db", qdrant_path=tmp_path / "vectors",
        auto_consolidate=False, max_tokens=4096, output_tokens=640,
    )


@pytest.mark.parametrize("use_minimal", [False, True])
def test_multistep_parallel_results_are_compacted_without_breaking_tool_pairs(tmp_path, monkeypatch, use_minimal):
    count = TokenCounter()
    scope = Scope(user_id="reader", project_id="project", task_id="task", session_id="session")
    quotation = "A long quotation. " * 12
    source = Turn(**scope.model_dump(), turn_id="source", turn_seq=1, role="user",
                  content=quotation, token_count=count(quotation), created_at=datetime.now(UTC))
    received = []

    def pending_call(call_id, tool, args):
        return {"id": call_id, "type": "function", "function": {"name": tool, "arguments": args}}

    def result_frame(call_id, result):
        return {"role": "tool", "tool_call_id": call_id, "content": json_text(result)}

    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            received.append((messages, json_text(tools)))
            limit = 4096 - max_tokens - count(json_text(tools))
            assert count.messages(messages) <= limit
            if len(received) == 1:
                yield LLMDelta(tool_call=ToolCall("original", "get_source_turn", {"turn_id": "source"}))
            elif len(received) == 2:
                original = messages[-1]
                assert json.loads(original["content"])["content"] == source.content
                parallel = [
                    pending_call("history", "get_task_history", ""),
                    pending_call("exact-one", "get_source_turn", '{"turn_id":"north"}'),
                    pending_call("exact-two", "get_source_turn", '{"turn_id":"south"}'),
                ]
                predicted = [
                    result_frame("history", {"memories": []}),
                    result_frame("exact-one", {"error": "Source is unavailable"}),
                    result_frame("exact-two", {"error": "Source is unavailable"}),
                ]
                assistant = {"role": "assistant", "content": None, "tool_calls": parallel}
                minimal = result_frame("original", {"truncated_for_budget": True})
                overflow = count.message(original) - count.message(minimal) - 1 if use_minimal else 16
                padding = limit - count.messages([*messages, assistant, *predicted]) + overflow
                assert padding > 2
                parallel[0]["function"]["arguments"] = "{" + " " * (padding - 2) + "}"
                for call in parallel:
                    yield LLMDelta(tool_call=ToolCall(call["id"], call["function"]["name"], call["function"]["arguments"]))
            else:
                yield LLMDelta(text="The requested record could not be confirmed.")

    app = create_app(replace(settings_for(tmp_path), readonly_max_tool_rounds=3), llm=Reader(), start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            agent = app.state.chat

            async def read_tool(_scope, _user, call, *_rest):
                if call.id == "original":
                    return agent._source_payload(source), [turn_evidence(source, "tool")]
                if call.id == "history":
                    return {"memories": []}, []
                return {"error": "Source is unavailable"}, []

            monkeypatch.setattr(agent, "_tool", read_tool)
            return [event async for event in agent.events(scope, "What evidence is available?", read_only=True)]

    events = asyncio.run(run())
    assert len(received) == 3
    assert len({schema for _, schema in received}) == 1
    assert [payload["text"] for event, payload in events if event == "delta"] == [
        "The requested record could not be confirmed.",
    ]
    last = received[-1][0]
    assistant_index = next(index for index, message in enumerate(last) if message.get("tool_calls"))
    calls_and_results = last[assistant_index:]
    assert [message["role"] for message in calls_and_results] == ["assistant", "tool", "assistant", "tool", "tool", "tool"]
    for assistant, outputs in [(calls_and_results[0], calls_and_results[1:2]), (calls_and_results[2], calls_and_results[3:])]:
        assert [call["id"] for call in assistant["tool_calls"]] == [message["tool_call_id"] for message in outputs]
        assert all(isinstance(json.loads(message["content"]), dict) for message in outputs)
    first_result = json.loads(calls_and_results[1]["content"])
    if use_minimal:
        assert first_result == {"truncated_for_budget": True}
    else:
        assert "cleared_tool_result" in first_result
    info = dict(events)["done"]["telemetry"]
    assert info.usage["provider_calls"] == 3
    assert TOOL_TRANSCRIPT_COMPACTED_WARNING in info.budget_warnings
    assert len(info.cleared_tool_results) == 1 and info.cleared_tool_results[0].tool_name == "get_source_turn"
    assert info.cleared_tool_results[0].result_id in {row.result_id for row in info.archived_tool_results}


def test_oversized_initial_message_keeps_existing_error(tmp_path):
    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            pytest.fail("An oversized initial message must never reach the model")
            yield

    app = create_app(settings_for(tmp_path), llm=Reader(), start_worker=False)
    scope = Scope(user_id="reader", project_id="project", task_id="task", session_id="session")

    async def run():
        async with app.router.lifespan_context(app):
            return [event async for event in app.state.chat.events(scope, "too long " * 500, read_only=True)]

    events = asyncio.run(run())
    assert dict(events)["done"]["assistant_turn"].content == "当前输入超过上下文预算，请缩短消息后重试。"
    info = dict(events)["done"]["telemetry"]
    assert info.usage["provider_calls"] == 0
    assert TOOL_TRANSCRIPT_COMPACTED_WARNING not in info.budget_warnings


@pytest.mark.parametrize("tag", ["<|DSML|", "<||DSML||", "<｜DSML｜", "<｜｜DSML｜｜", "</｜｜DSML｜｜"])
def test_final_read_filters_tool_marker_at_every_chunk_boundary(tag):
    answer = "The change took effect in June. "
    usage = TokenUsage(prompt_tokens=37, output_tokens=12)

    async def verify():
        for offset in range(len(tag) + 1):
            async def deltas():
                yield LLMDelta(text=answer + tag[:offset])
                yield LLMDelta(text=tag[offset:] + ' calls>\n  <invoke name="get_task_history">')
                yield LLMDelta(text="Tool parameters must stay out of the answer.", usage=usage)

            clean = [piece async for piece in _readonly_completion(deltas(), "en")]
            assert "".join(piece.text for piece in clean) == answer
            assert [piece.usage for piece in clean if piece.usage is not None] == [usage]
            assert all(piece.tool_call is None for piece in clean)

    asyncio.run(verify())


def test_final_read_preserves_false_marker_prefixes_and_small_comparisons():
    parts = ("A <", " B; <em>HTML remains</em>; an invalid <||DS", "MLX> remains; final comparator <")

    async def deltas():
        for part in parts:
            yield LLMDelta(text=part)

    async def collect():
        return [piece.text async for piece in _readonly_completion(deltas(), "en")]

    assert "".join(asyncio.run(collect())) == "".join(parts)


@pytest.mark.parametrize("suffix", ["<||DSM", "</｜｜DSML"])
@pytest.mark.parametrize("answer", ["", "The change was in May."])
def test_final_read_suppresses_an_obvious_truncated_marker_at_eof(suffix, answer):
    usage = TokenUsage(prompt_tokens=31, output_tokens=8)

    async def deltas():
        yield LLMDelta(text=answer)
        for char in suffix:
            yield LLMDelta(text=char)
        yield LLMDelta(usage=usage)

    async def collect():
        return [piece async for piece in _readonly_completion(deltas(), "en")]

    clean = asyncio.run(collect())
    assert "".join(piece.text for piece in clean) == (answer or EVIDENCE_GAP["en"])
    assert [piece.usage for piece in clean if piece.usage is not None] == [usage]


def test_final_read_double_fullwidth_tool_only_returns_gap_and_records_usage(tmp_path, monkeypatch):
    requests, executed = [], []
    first_usage = TokenUsage(prompt_tokens=40, output_tokens=7)
    last_usage = TokenUsage(prompt_tokens=51, output_tokens=11)
    scope = Scope(user_id="reader", project_id="project", task_id="task", session_id="session")

    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            requests.append(tools)
            if len(requests) == 1:
                yield LLMDelta(tool_call=ToolCall("history", "get_task_history", {}), usage=first_usage)
            else:
                for char in '\n<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="get_task_history">':
                    yield LLMDelta(text=char)
                yield LLMDelta(usage=last_usage)

    app = create_app(settings_for(tmp_path), llm=Reader(), start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            async def read_tool(_scope, _user, call, *_rest):
                executed.append(call.name)
                return {"memories": []}, []

            agent = app.state.chat
            monkeypatch.setattr(agent, "_tool", read_tool)
            return [event async for event in agent.events(scope, "When did this change?", read_only=True, persist_turn=False)]

    events = asyncio.run(run())
    done = dict(events)["done"]
    assert executed == ["get_task_history"]
    assert len(requests) == 2 and requests[0] and requests[1] == []
    assert "".join(payload["text"] for event, payload in events if event == "delta").strip() == EVIDENCE_GAP["en"]
    assert done["assistant_turn"].content.strip() == EVIDENCE_GAP["en"]
    assert done["telemetry"].provider_usage == first_usage + last_usage
