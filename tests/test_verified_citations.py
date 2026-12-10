import json
from datetime import UTC, datetime

import pytest

from memweave.agent.chat import state_change
from memweave.core.citations import match_reply_sources
from memweave.schemas import Scope
from memweave.storage import sqlite_store

SCOPE = Scope(user_id="reader", project_id="project", task_id="task", session_id="query-session")


def _seed(repo, scope, slot, value, text, version=0):
    source = repo.append_user_turn(scope, text, 12)
    repo.finish_turn(scope, source, "收到。", 2, enqueue=False)
    change = state_change(slot, value, source_turn_id=source.turn_id,
                          source_turn_seq=source.turn_seq, expected_version=version)
    repo.write_memory(scope, change, task_state=True)
    return source


def _ask(api, text, *, scope=SCOPE, profile="general"):
    response = api.post("/api/v1/chat/stream", json={**scope.model_dump(), "message": text, "profile_id": profile})
    response.raise_for_status()
    return next(json.loads(frame.split("\ndata: ", 1)[1])
                for frame in response.text.split("\n\n") if frame.startswith("event: done\n"))


@pytest.mark.parametrize(("profile", "slot", "label", "old", "current"), [
    ("general", "deadline", "截止日期", "6 月 1 日", "6 月 15 日"),
    ("coding", "tech_stack", "技术栈", "FastAPI", "Go Gin"),
    ("academic", "baseline", "实验基线", "Naive-RAG", "BM25"),
])
def test_current_verbatim_quote_survives_stale_results_and_session_switch(api, profile, slot, label, old, current):
    repo = api.app.state.memory.repo
    writer = SCOPE.model_copy(update={"session_id": "write-session"})
    first = _seed(repo, writer, slot, old, f"最初{label}是 {old}。")
    latest = _seed(repo, writer, slot, current, f"复核后，{label}改为 {current}。", 1)
    stale = repo.append_user_turn(SCOPE, f"能找到{label}的历史吗？", 10)
    repo.archive_tool_result(SCOPE, stale, "get_task_history", '{"memories":[],"sources":[]}', 10)
    repo.finish_turn(SCOPE, stale, "没找到原话。", 5, enqueue=False)

    result = _ask(api, f"当前{label}是什么？请逐字引用原话并给出完整 turn_id。", profile=profile)
    turn = result["assistant_turn"]
    assert latest.content in turn["content"] and latest.turn_id in turn["content"]
    assert first.content not in turn["content"] and first.turn_id not in turn["content"]
    assert turn["source_turn_ids"] == result["telemetry"]["source_turn_ids"] == [latest.turn_id]
    assert result["telemetry"]["usage"]["provider_calls"] == 0
    rows = api.get("/api/v1/turns", params=SCOPE.model_dump()).json()["turns"]
    assert rows[-1]["source_turn_ids"] == [latest.turn_id]
    assert api.get(f"/api/v1/turns/{latest.turn_id}", params=SCOPE.model_dump()).json()["content"] == latest.content


def test_verbatim_history_uses_timestamp_and_asks_about_multiple_previous_versions(api, monkeypatch):
    original_timestamp = sqlite_store._timestamp
    clock = [datetime(2026, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr(sqlite_store, "_timestamp", lambda value=None: original_timestamp(value or clock[0]))
    repo = api.app.state.memory.repo
    first = _seed(repo, SCOPE, "budget", 1000, "初始预算为 1000 元。")
    clock[0] = datetime(2026, 1, 2, tzinfo=UTC)
    second = _seed(repo, SCOPE, "budget", 1200, "预算第一次改为 1200 元。", 1)
    clock[0] = datetime(2026, 1, 3, tzinfo=UTC)
    latest = _seed(repo, SCOPE, "budget", 1500, "预算最终改为 1500 元。", 2)

    historical = _ask(api, "截至2026年1月1日预算是多少？请逐字引用原话。")
    assert historical["assistant_turn"]["source_turn_ids"] == [first.turn_id]
    first_version = _ask(api, "第一版预算是多少？请引用原话。")
    assert first_version["assistant_turn"]["source_turn_ids"] == [first.turn_id]
    ambiguous = _ask(api, "之前预算是多少？请逐字引用原话。")
    assert ambiguous["assistant_turn"]["source_turn_ids"] == [second.turn_id, first.turn_id]
    assert "请确认" in ambiguous["assistant_turn"]["content"]
    assert latest.turn_id not in ambiguous["assistant_turn"]["content"]


def test_unavailable_source_keeps_verified_value_without_exposing_foreign_turn(api, monkeypatch):
    repo = api.app.state.memory.repo
    _seed(repo, SCOPE, "budget", 1500, "预算上限为 1500 元。")
    foreign_scope = SCOPE.model_copy(update={"task_id": "other-task"})
    foreign = _seed(repo, foreign_scope, "budget", 9999, "另一任务的预算是 9999 元。")

    result = _ask(api, f"查看原话 turn_id={foreign.turn_id}")
    assert result["assistant_turn"]["content"] == "原话暂无法核验。"
    assert "source_turn_ids" not in result["assistant_turn"]

    monkeypatch.setattr(repo, "get_visible_turns", lambda *args, **kwargs: [])
    result = _ask(api, "当前预算上限是多少？请逐字引用原话。")
    assert "1500" in result["assistant_turn"]["content"]
    assert "原话暂无法核验" in result["assistant_turn"]["content"]
    assert "source_turn_ids" not in result["assistant_turn"]


def test_match_reply_sources_does_not_guess_between_identical_quotes(api):
    repo = api.app.state.memory.repo
    text = "该项目必须使用本地模型。"
    first = repo.append_user_turn(SCOPE, text, 9)
    second = repo.append_user_turn(SCOPE, text, 9)
    assert match_reply_sources(f'原话："{text}"。', [first, second]) == []
    assert match_reply_sources(f'原话："{text}"。来源 {second.turn_id}。', [first, second]) == [second]
