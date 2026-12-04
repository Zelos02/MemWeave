import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.llm import LLMDelta, ToolCall

from test_phase1 import SCOPE, call, chat, get_turn, search


TRAVEL_PROFILE = Path(__file__).resolve().parents[1] / "eval" / "fixtures" / "qa_travel_profile.json"


def settings_for(path, *, auto_consolidate=False, **settings):
    return Settings(
        mode="fake",
        auto_consolidate=auto_consolidate,
        sqlite_path=path / "memweave.db",
        qdrant_path=path / "qdrant",
        **settings,
    )


def test_failed_model_stream_keeps_first_transaction_only(tmp_path):
    settings = settings_for(tmp_path)

    class InterruptedLLM:
        async def stream(self, messages, *, tools, max_tokens):
            with sqlite3.connect(settings.sqlite_path) as db:
                assert db.execute("SELECT role, content FROM turns").fetchall() == [
                    ("user", "用户原话先落盘")
                ]
            yield LLMDelta(text="partial")
            raise RuntimeError("stream interrupted")

    with TestClient(create_app(settings, llm=InterruptedLLM())) as client:
        response = client.post("/api/v1/chat/stream", json={**SCOPE, "message": "用户原话先落盘"})
        assert response.status_code == 200
        assert "event: user_turn" in response.text
        assert "partial" in response.text
        assert "event: error" in response.text
        assert "event: done" not in response.text
        transcript = call(client, "GET", "/turns", params=SCOPE)
        assert [(turn["role"], turn["content"]) for turn in transcript["turns"]] == [
            ("user", "用户原话先落盘")
        ]
        with sqlite3.connect(settings.sqlite_path) as db:
            assert db.execute("SELECT count(*) FROM consolidation_jobs").fetchone() == (0,)


def test_second_transaction_rolls_back_assistant_if_outbox_insert_fails(tmp_path):
    settings = settings_for(tmp_path)
    with TestClient(create_app(settings)) as client:
        with sqlite3.connect(settings.sqlite_path) as db:
            db.execute(
                """
                CREATE TRIGGER reject_job BEFORE INSERT ON consolidation_jobs
                BEGIN SELECT RAISE(ABORT, 'fixture rejects job'); END
                """
            )
        response = client.post("/api/v1/chat/stream", json={**SCOPE, "message": "保存这次对话。"})
        assert "event: error" in response.text
        assert "event: done" not in response.text
        with sqlite3.connect(settings.sqlite_path) as db:
            assert db.execute("SELECT role FROM turns").fetchall() == [("user",)]
            assert db.execute("SELECT count(*) FROM consolidation_jobs").fetchone() == (0,)


def test_model_tools_write_with_current_source_turn(tmp_path):
    class ExplicitWriteLLM:
        async def stream(self, messages, *, tools, max_tokens):
            if messages[-1]["role"] == "tool":
                yield LLMDelta(text="状态和记忆均已记下。")
                return
            names = {schema["function"]["name"] for schema in tools}
            assert names >= {"upsert_task_state", "record_memory", "get_task_history", "get_source_turn"}
            yield LLMDelta(
                tool_call=ToolCall(
                    id="update-1",
                    name="upsert_task_state",
                    arguments={"slot_key": "trip_budget", "value": 5000, "expected_version": 0},
                )
            )
            yield LLMDelta(
                tool_call=ToolCall(
                    id="record-1",
                    name="record_memory",
                    arguments={
                        "content": "行程以高铁为主",
                        "visibility": "task",
                        "memory_type": "fact",
                        "expected_version": 0,
                    },
                )
            )

    settings = settings_for(tmp_path, profile="qa_travel", profile_path=TRAVEL_PROFILE)
    with TestClient(create_app(settings, llm=ExplicitWriteLLM(), allow_explicit_writes=True)) as client:
        written = chat(client, "请记下预算 5000 元，行程以高铁为主。")["user_turn"]
        rows = search(client)["memories"]
        assert len(rows) == 2
        assert {memory["created_by"] for memory in rows} == {"explicit_tool"}
        assert {memory["source_turn_id"] for memory in rows} == {written["turn_id"]}
        assert {memory["source_turn_seq"] for memory in rows} == {written["turn_seq"]}
        assert [memory["value"] for memory in rows if memory["slot_key"] == "budget"] == [5000]


def test_history_budget_truncates_prompt_but_preserves_sqlite_source(tmp_path):
    with TestClient(create_app(settings_for(tmp_path, max_tokens=5000, output_tokens=192))) as client:
        long_message = "首段标记" + " 很长的对话段落。" * 1800 + "尾段标记"
        first = chat(client, long_message)
        assert first["telemetry"]["budget_warnings"]
        turn = first["user_turn"]
        follow_up = chat(client, "可以继续下一步吗？")
        telemetry = follow_up["telemetry"]
        assert turn["turn_id"] in telemetry["truncated_turn_ids"]
        injected = [ref for ref in telemetry["injected"] if ref.get("turn_id") == turn["turn_id"]]
        assert len(injected) == 1
        excerpt = injected[0]["content"]
        assert "首段标记" in excerpt and "尾段标记" in excerpt
        assert f"turn_id={turn['turn_id']}" in excerpt
        assert len(excerpt) < len(long_message)
        assert get_turn(client, turn["turn_id"])["content"] == long_message
