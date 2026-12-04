import json

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.llm import LLMDelta, ToolCall

from test_phase1 import SCOPE, chat, get_turn, patch_state, record_memory, search
from test_stream import settings_for


def test_inherited_preference_cannot_open_another_tasks_mixed_source(tmp_path):
    class SourceSeekingLLM:
        foreign_turn_id = None
        own_turn_id = None
        results = {}

        async def stream(self, messages, *, tools, max_tokens):
            if messages[-1]["role"] == "tool":
                self.results = {
                    message["tool_call_id"]: json.loads(message["content"])
                    for message in messages
                    if message["role"] == "tool"
                }
                yield LLMDelta(text="预算暂无记录。你偏好简洁回答。")
                return
            if self.foreign_turn_id is None:
                yield LLMDelta(text="收到。")
                return
            yield LLMDelta(tool_call=ToolCall("one", "get_source_turn", {"turn_id": self.foreign_turn_id}))
            yield LLMDelta(tool_call=ToolCall(
                "batch", "get_source_turns",
                {"turn_ids": [self.foreign_turn_id, self.own_turn_id]},
            ))
            yield LLMDelta(tool_call=ToolCall(
                "history", "get_task_history", {"include_preferences": True, "include_sources": True},
            ))

    llm = SourceSeekingLLM()
    original = "这个任务的预算是 5000 元，以后回复尽量简洁。"
    other_task = {**SCOPE, "task_id": "t2"}
    same_task_session = {**SCOPE, "session_id": "session-b"}

    with TestClient(create_app(settings_for(tmp_path), llm=llm)) as client:
        mixed_source = chat(client, original)["user_turn"]
        patch_state(client, mixed_source, 5000, 0)
        preference = record_memory(
            client, mixed_source, "答复风格：简洁",
            visibility="user", memory_type="preference", slot_key="response_style", value="简洁",
        )
        assert [item["memory_id"] for item in search(client, other_task)["memories"]] == [preference["memory_id"]]
        assert get_turn(client, mixed_source["turn_id"], same_task_session)["content"] == original
        assert get_turn(client, mixed_source["turn_id"], other_task, expected=404) == {"detail": "Source turn not found"}

        own_source = chat(client, "开启独立的任务。", other_task)["user_turn"]
        llm.foreign_turn_id = mixed_source["turn_id"]
        llm.own_turn_id = own_source["turn_id"]
        chat(client, "我的预算是多少，偏好是什么？请给出原话。", other_task)

        assert llm.results["one"] == {"error": "来源轮次不可见"}
        assert [source["turn_id"] for source in llm.results["batch"]["sources"]] == [own_source["turn_id"]]
        assert llm.results["history"]["memories"] == []
        assert llm.results["history"]["sources"] == []
        assert [item["value"] for item in llm.results["history"]["preferences"]] == ["简洁"]
        assert original not in json.dumps(llm.results, ensure_ascii=False)
