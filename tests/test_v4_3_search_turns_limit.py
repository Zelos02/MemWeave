import asyncio
import json

import pytest

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.llm import LLMDelta, ToolCall, json_text
from memweave.schemas import Scope, TokenUsage


@pytest.mark.parametrize(("same_step", "question", "notice"), [
    (True, "What did the initial record say?",
     "search_turns has already been used once this turn. Answer directly from the gathered evidence or state any remaining gap."),
    (False, "请核对这项工作的起始记录。", "本轮已执行过一次 search_turns 补查，请直接依据已获取证据作答或如实说明缺口。"),
])
def test_search_turns_is_limited_without_changing_tool_schema(tmp_path, monkeypatch, same_step, question, notice):
    class Reader:
        def __init__(self):
            self.schemas = []
            self.denials = []

        async def stream(self, messages, *, tools, max_tokens):
            self.schemas.append(json_text(tools))
            # Only messages in the present tool transcript carry these call IDs.
            results = {row["tool_call_id"]: json.loads(row["content"]) for row in messages if row["role"] == "tool"}
            if "first" not in results:
                yield LLMDelta(tool_call=ToolCall("first", "search_turns", {"query": "meridian"}))
                if same_step:
                    yield LLMDelta(tool_call=ToolCall("repeat", "search_turns", {"query": "tamarind"}))
            elif "repeat" not in results:
                yield LLMDelta(tool_call=ToolCall("repeat", "search_turns", {"query": "tamarind"}))
            else:
                self.denials.append(results["repeat"])
                yield LLMDelta(text="Completed.")
            yield LLMDelta(usage=TokenUsage(prompt_tokens=80, output_tokens=10))

    reader = Reader()
    settings = Settings(mode="fake", sqlite_path=tmp_path / "state.db", qdrant_path=tmp_path / "vectors",
                        auto_consolidate=False, readonly_max_tool_rounds=3)
    app = create_app(settings, llm=reader, start_worker=False)
    scope = Scope(user_id="reader", project_id="project", task_id="task", session_id="question")
    looked_up = []

    async def run():
        async with app.router.lifespan_context(app):
            repo = app.state.memory.repo
            old = scope.model_copy(update={"session_id": "prior"})
            repo.append_user_turn(old, "The meridian record is approved.", 9)
            denied = repo.append_user_turn(old, "The tamarind record is irrelevant.", 9)
            search = repo.search_turns_fts

            def observe(search_scope, query, *args, **kwargs):
                if query in {"meridian", "tamarind"}:
                    looked_up.append(query)
                return search(search_scope, query, *args, **kwargs)

            monkeypatch.setattr(repo, "search_turns_fts", observe)
            events = [item async for item in app.state.chat.events(scope, question, read_only=True)]
            done = dict(events)["done"]
            archives = repo.recent_tool_results(scope, 10)
            return done["telemetry"], archives, denied.turn_id

    info, archives, denied_turn = asyncio.run(run())
    assert looked_up == ["meridian"]
    assert reader.denials == [{"status": "limit_reached", "message": notice}]
    assert len(reader.schemas) == (2 if same_step else 3)
    assert len(set(reader.schemas)) == 1
    assert "search_turns" in {row["function"]["name"] for row in json.loads(reader.schemas[0])}
    assert info.multihop_tool_calls == 1
    assert info.added_tool_tokens == 90
    assert denied_turn not in info.new_evidence_turn_ids
    assert len(info.archived_tool_results) == len(archives) == 1
    assert archives[0].tool_name == "search_turns"
    assert "limit_reached" not in archives[0].content
