import asyncio
import json
from datetime import UTC, datetime

import pytest

from memweave.agent.chat import TOOL_TRANSCRIPT_COMPACTED_WARNING
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter, turn_evidence
from memweave.llm import LLMDelta, ToolCall, json_text
from memweave.schemas import Scope, Turn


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

    app = create_app(settings_for(tmp_path), llm=Reader(), start_worker=False)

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
