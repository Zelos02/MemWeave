import asyncio
import json

import pytest

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.llm import LLMDelta, ToolCall
from memweave.schemas import Scope, TokenUsage


@pytest.mark.parametrize("lookup", [None, "Cinder", "Beetle"])
def test_opt_in_multihop_records_results_and_complete_followup_usage(tmp_path, lookup):
    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            tool_message = next((row for row in messages if row["role"] == "tool"), None)
            if lookup and tool_message is None:
                assert any(row["function"]["name"] == "search_turns" for row in tools)
                yield LLMDelta(tool_call=ToolCall("lookup", "search_turns", {"query": lookup}))
                yield LLMDelta(usage=TokenUsage(prompt_tokens=80, output_tokens=10))
                return
            if tool_message:
                sources = json.loads(tool_message["content"])["sources"]
                text = "Drawer 17." if sources else "The record does not identify a drawer."
            else:
                text = "The archive can be checked if needed."
            yield LLMDelta(text=text, usage=TokenUsage(prompt_tokens=113, output_tokens=7))

    settings = Settings(sqlite_path=tmp_path / "test.db", qdrant_path=tmp_path / "vectors", auto_consolidate=False)
    app = create_app(settings, llm=Reader(), start_worker=False)
    scope = Scope(tenant_id="test", user_id="test", project_id="test", task_id="test", session_id="question")

    async def run():
        async with app.router.lifespan_context(app):
            old = scope.model_copy(update={"session_id": "prior"})
            evidence = app.state.memory.repo.append_user_turn(old, "Cinder received drawer 17.", 8)
            events = [event async for event in app.state.chat.events(
                scope, "Please identify its storage location.", read_only=True, persist_turn=False,
                collect_evidence_trace=True,
            )]
            result = dict(events)["done"]
            return evidence, result["telemetry"], result["assistant_turn"].content

    evidence, info, answer = asyncio.run(run())
    assert info.multihop_tool_calls == (1 if lookup else 0)
    assert info.new_evidence_turn_ids == ([evidence.turn_id] if lookup == "Cinder" else [])
    assert info.added_tool_tokens == (120 if lookup else 0)
    assert info.added_tool_token_source == ("provider" if lookup else None)
    if lookup == "Beetle":
        assert "does not identify" in answer
