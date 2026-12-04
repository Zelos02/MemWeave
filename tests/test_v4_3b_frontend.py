import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from eval.phase4 import make_report, parse_args
from memweave.agent.chat import ChatAgent
from memweave.api.app import create_app
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter
from memweave.llm import LLMDelta, OpenAIChat, ToolCall, json_text
from memweave.profiles import GENERAL
from memweave.schemas import Memory, Scope, Turn


@pytest.mark.parametrize("temperature", [None, 0.0])
def test_openai_chat_temperature_is_opt_in(temperature):
    bodies = []

    def reply(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"ready"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    async def stream():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            route = Provider("https://provider.invalid/v1", "test", "reader")
            chat = OpenAIChat(client, route) if temperature is None else OpenAIChat(client, route, temperature=temperature)
            return [delta.text async for delta in chat.stream([{"role": "user", "content": "question"}], tools=[], max_tokens=12)]

    assert asyncio.run(stream()) == ["ready"]
    assert len(bodies) == 1
    if temperature is None:
        assert "temperature" not in bodies[0]
    else:
        assert bodies[0]["temperature"] == 0.0


def test_phase4_reports_configured_chat_temperature():
    options = parse_args(["--fixture", "--live", "--chat-temperature", "0"])
    assert make_report([], options, {})["chat_temperature"] == 0.0


@pytest.mark.parametrize(("same_step", "question", "notice"), [
    (True, "What did we decide?",
     "get_task_history has already been used once this turn. Answer directly from the gathered evidence or state any remaining gap."),
    (False, "这项工作最初决定了什么？", "本轮已执行过一次 get_task_history 回查，请直接依据已获取证据作答或如实说明缺口。"),
])
def test_task_history_limit_does_not_change_tool_schema(tmp_path, monkeypatch, same_step, question, notice):
    class Reader:
        def __init__(self):
            self.schemas = []
            self.denials = []

        async def stream(self, messages, *, tools, max_tokens):
            self.schemas.append(json_text(tools))
            results = {row["tool_call_id"]: json.loads(row["content"]) for row in messages if row["role"] == "tool"}
            if "first" not in results:
                yield LLMDelta(tool_call=ToolCall("first", "get_task_history", {}))
                if same_step:
                    yield LLMDelta(tool_call=ToolCall("repeat", "get_task_history", {"include_sources": True}))
            elif "repeat" not in results:
                yield LLMDelta(tool_call=ToolCall("repeat", "get_task_history", {"include_sources": True}))
            else:
                self.denials.append(results["repeat"])
                yield LLMDelta(text="Completed.")

    reader = Reader()
    settings = Settings(mode="fake", sqlite_path=tmp_path / "state.db", qdrant_path=tmp_path / "vectors",
                        auto_consolidate=False, readonly_max_tool_rounds=3)
    app = create_app(settings, llm=reader, start_worker=False)
    scope = Scope(user_id="reader", project_id="project", task_id="task", session_id="question")
    executions = []

    async def run():
        async with app.router.lifespan_context(app):
            agent = app.state.chat
            actual_tool = agent._tool

            async def observe(owner, user, call, *rest):
                executions.append(call.id)
                return await actual_tool(owner, user, call, *rest)

            monkeypatch.setattr(agent, "_tool", observe)
            events = [item async for item in agent.events(scope, question, read_only=True)]
            archive = agent.repo.recent_tool_results(scope, 10)
            return dict(events)["done"]["telemetry"], archive

    info, archive = asyncio.run(run())
    assert executions == ["first"]
    assert reader.denials == [{"status": "limit_reached", "message": notice}]
    assert len(reader.schemas) == (2 if same_step else 3)
    assert len(set(reader.schemas)) == 1
    assert "get_task_history" in {tool["function"]["name"] for tool in json.loads(reader.schemas[0])}
    assert len(info.archived_tool_results) == len(archive) == 1
    assert archive[0].tool_name == "get_task_history"


@pytest.mark.parametrize(("history_count", "preference_count", "slot", "expected"), [
    (16, 12, None, (16, 12, 12)),
    (23, 15, None, (16, 12, 6)),
    (16, 13, None, (16, 12, 6)),
    (20, 15, "lunar_thermal", (20, 15, 12)),
])
def test_task_history_only_caps_large_unscoped_results(history_count, preference_count, slot, expected):
    stamp = datetime(2025, 1, 1, tzinfo=UTC)
    scope = Scope(user_id="reader", project_id="project", task_id="task", session_id="session")
    sources = {}

    def seed(index, key, version, *, active=True, content, kind="task_state"):
        source_id = f"source-{index}"
        sources[source_id] = Turn(**scope.model_dump(), turn_id=source_id, turn_seq=index, role="user",
                                  content=content, token_count=8, created_at=stamp)
        return Memory(**scope.model_dump(), memory_id=f"memory-{index}", slot_key=key,
                      visibility="user" if kind == "preference" else "task", memory_type=kind, content=content,
                      version=version, status="active" if active else "superseded", valid_from=stamp, valid_to=None,
                      superseded_by=None, source_turn_id=source_id, source_turn_seq=index, created_by="sleep_worker")

    history = [seed(index, "lunar_thermal" if slot else (
        "lunar_thermal" if index <= 3 else f"unrelated_{index}"), index if slot or index <= 3 else 1,
        active=index == history_count if slot else index != 1 and index != 2,
        content="Lunar thermal original and deadline" if index <= 3 else "Other project",)
               for index in range(1, history_count + 1)]
    prefs = [seed(100 + index, f"preference_{index}", 1, content="Lunar thermal deadline" if index == 1 else "Other preferences",
                  kind="preference") for index in range(1, preference_count + 1)]

    class Authority:
        def list_memories(self, owner, mode="current", at=None, key=None, *, memory_type):
            assert owner == scope
            if memory_type == "task_state":
                assert mode == "history" and key == slot
                return history
            assert memory_type == "preference" and mode == "current"
            return prefs

        def get_source_turns(self, owner, ids):
            assert owner == scope
            return [sources[key] for key in ids]

    agent = ChatAgent(SimpleNamespace(repo=Authority()), None, Settings(mode="fake"), TokenCounter())
    user = Turn(**scope.model_dump(), turn_id="query", turn_seq=500, role="user",
                content="What was the original Lunar thermal deadline?", token_count=8, created_at=stamp)
    payload = {"include_preferences": True, "include_sources": True, **({"slot_key": slot} if slot else {})}
    result, evidence = asyncio.run(agent._tool(scope, user, ToolCall("history", "get_task_history", payload), GENERAL, {}))
    assert tuple(len(result[key]) for key in ("memories", "preferences", "sources")) == expected
    assert len(evidence) == sum(expected)
    if history_count <= 16 or slot:
        assert result["memories"] == [agent._history_payload(row, scope) for row in history]
    else:
        assert [(row["slot_key"], row["version"]) for row in result["memories"][:2]] == [("lunar_thermal", 1), ("lunar_thermal", 3)]
        assert sources["source-1"].turn_id in {row["turn_id"] for row in result["sources"]}
        assert sources["source-3"].turn_id in {row["turn_id"] for row in result["sources"]}
    if preference_count <= 12 or slot:
        assert result["preferences"] == [agent._history_payload(row, scope) for row in prefs]
    else:
        assert result["preferences"][0]["slot_key"] == "preference_1"
    if expected[2] == 12:
        priority = history[:1] + history[-1:] + prefs + history[1:-1]
        assert result["sources"] == [agent._source_payload(sources[row.source_turn_id], compact=True) for row in priority[:12]]
