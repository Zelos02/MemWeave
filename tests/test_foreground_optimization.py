import json

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.llm import FakeEmbedding, LLMDelta, ToolCall, json_text
from memweave.schemas import TokenUsage

from test_phase1 import SCOPE, call, chat, record_memory
from test_stream import settings_for


def stream_events(client, message):
    response = client.post("/api/v1/chat/stream", json={**SCOPE, "message": message})
    assert response.status_code == 200
    frames = [frame.splitlines() for frame in response.text.strip().split("\n\n")]
    return [(event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for event, data in frames]


def test_tool_drafts_reset_and_only_final_chunks_are_committed(tmp_path):
    class ToolThenAnswer:
        async def stream(self, messages, *, tools, max_tokens):
            step = sum(message["role"] == "tool" for message in messages)
            assert max_tokens == 24
            if messages[-1]["content"] == "直接答复":
                yield LLMDelta(text="直接")
                yield LLMDelta(text="答复。")
                return
            if step == 0:
                yield LLMDelta(text="x" * max_tokens)
                yield LLMDelta(usage=TokenUsage(prompt_tokens=10, output_tokens=6))
                yield LLMDelta(tool_call=ToolCall("first", "get_task_history", {}))
            elif step == 1:
                yield LLMDelta(tool_call=ToolCall("second", "get_source_turns", {"turn_ids": ["missing"]}))
            else:
                yield LLMDelta(text="最终")
                yield LLMDelta(text="答复。")
                yield LLMDelta(usage=TokenUsage(prompt_tokens=20, output_tokens=4))

    with TestClient(create_app(settings_for(tmp_path, output_tokens=24, readonly_max_tool_rounds=3), llm=ToolThenAnswer())) as client:
        events = stream_events(client, "回查历史")
        assert events[1:-2] == [
            ("delta", {"text": "x" * 24}),
            ("status", {"phase": "tool_call", "tools": ["get_task_history"], "reset_draft": True}),
            ("status", {"phase": "tool_call", "tools": ["get_source_turns"], "reset_draft": False}),
            ("delta", {"text": "最终"}),
            ("delta", {"text": "答复。"}),
        ]
        assert [event for event, _ in events] == [
            "user_turn", "delta", "status", "status", "delta", "delta", "telemetry", "done",
        ]
        done = events[-1][1]
        assert done["assistant_turn"]["content"] == "最终答复。"
        assert done["telemetry"] == events[-2][1]
        assert done["telemetry"]["provider_usage"] == {
            "prompt_tokens": 30, "output_tokens": 10, "total_tokens": 40,
        }
        assert call(client, "GET", "/turns", params=SCOPE)["turns"][-1]["content"] == "最终答复。"

        direct = stream_events(client, "直接答复")
        assert [event for event, _ in direct] == ["user_turn", "delta", "delta", "telemetry", "done"]
        assert direct[1:3] == [("delta", {"text": "直接"}), ("delta", {"text": "答复。"})]
        assert direct[-1][1]["assistant_turn"]["content"] == "直接答复。"
        assert direct[-1][1]["telemetry"]["provider_usage"] is None


@pytest.mark.parametrize("tight", [False, True])
def test_tool_calls_preserve_prompt_prefix_until_optional_history_must_trim(tmp_path, monkeypatch, tight):
    seed = "Earlier context " + "h" * 400
    requests = []

    class CaptureLLM:
        async def stream(self, messages, *, tools, max_tokens):
            if messages[-1]["content"] == seed:
                yield LLMDelta(text="Earlier answer.")
                return
            step = len(requests)
            requests.append((messages, tools, max_tokens))
            if step < 2:
                yield LLMDelta(tool_call=ToolCall(f"step-{step}", "get_task_history", {}))
            else:
                yield LLMDelta(text="Final answer.")

    settings = settings_for(tmp_path, max_tokens=4200, output_tokens=64, readonly_max_tool_rounds=3)
    app = create_app(settings, llm=CaptureLLM())

    async def tool_result(scope, user, tool_call, profile, active_slots, route):
        content = "history"
        if tight and tool_call.id == "step-0":
            counter = app.state.chat.count
            messages, tools, output = requests[0]
            assistant_call = {"role": "assistant", "content": None, "tool_calls": [
                {"id": tool_call.id, "type": "function", "function": {"name": tool_call.name, "arguments": "{}"}},
            ]}
            empty_tool_frame = {"role": "tool", "tool_call_id": tool_call.id,
                                "content": json_text({"memories": [{"memory_id": "m1", "content": ""}]})}
            free = settings.max_tokens - output - counter(json_text(tools)) - counter.messages([*messages, assistant_call])
            content = "x" * (free - counter.message(empty_tool_frame) + 1)
        return {"memories": [{"memory_id": "m1", "content": content}]}, []

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.chat, "_tool", tool_result)
        chat(client, seed)
        done = chat(client, "Check history.")

    assert done["assistant_turn"]["content"] == "Final answer."
    first, second, third = [messages for messages, _, _ in requests]
    assert first[1]["content"].startswith("Earlier context ")
    assert json_text(second[:-2]) == json_text([first[0], *first[2:]] if tight else first)
    assert json_text(third[:len(second)]) == json_text(second)
    assert not done["telemetry"]["budget_warnings"]


def test_empty_scope_skips_embedding_and_active_scope_keeps_hybrid_search(tmp_path):
    class CountingEmbedding(FakeEmbedding):
        def __init__(self):
            self.calls = []

        async def embed(self, texts):
            self.calls.append(texts)
            return await super().embed(texts)

    embedder = CountingEmbedding()
    with TestClient(create_app(settings_for(tmp_path), embedding=embedder)) as client:
        first = chat(client, "测试需要保留固定种子。")
        assert first["telemetry"]["candidates"] == []
        assert embedder.calls == []

        memory = record_memory(client, first["user_turn"], "测试需要保留固定种子。")
        query = "测试需要保留什么？"
        second = chat(client, query)
        assert embedder.calls == [[memory["content"]], [query]]
        assert memory["memory_id"] in {item["memory_id"] for item in second["telemetry"]["candidates"]}
