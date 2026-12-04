import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.llm import ModelReply
from memweave.schemas import TokenUsage
from memweave.storage import sqlite_store
from memweave.storage.lexical import index_terms
from memweave.storage.sqlite_store import SQLiteRepository

from test_phase1 import SCOPE, call, chat, get_turn, live_server, patch_state, record_memory, search
from test_stream import settings_for


INITIAL = "去成都预算 5000，偏好简洁回答"
CORRECTION = "预算改成 2000"
QUESTION = "继续推进成都旅行，目前预算是多少，最初预算是多少？分别引用我的原话和 turn_id，我的回答偏好是什么？"


def status(client):
    return call(client, "GET", "/admin/consolidation-status")


def drain(client, count):
    result = call(client, "POST", "/admin/consolidate")
    assert result["processed"] == count, result
    assert result["pending"] == result["running"] == result["failed"] == 0, result
    return result


def task_history(client, scope=SCOPE):
    return call(client, "GET", f"/tasks/{scope['task_id']}/history", params=scope)


def budget_history(client, scope=SCOPE):
    return search(client, scope, slot_key="budget", query_mode="history")["memories"]


def test_phase2_natural_language_golden_after_real_restart(tmp_path):
    with live_server(tmp_path, "natural-before") as (client, before_pid):
        first = chat(client, INITIAL)["user_turn"]
        assert status(client)["pending"] == 1
        first_run = drain(client, 1)
        assert first_run["usage"]["prompt_tokens"] > 0
        assert first_run["usage"]["output_tokens"] > 0
        assert first_run["usage"]["total_tokens"] == (
            first_run["usage"]["prompt_tokens"] + first_run["usage"]["output_tokens"]
        )
        original = search(client, slot_key="budget")["memories"]
        assert [(row["value"], row["version"], row["source_turn_id"]) for row in original] == [
            (5000, 1, first["turn_id"])
        ]
        profile = next(
            row for row in search(client)["memories"] if row["memory_type"] == "preference"
        )
        assert profile["visibility"] == "user"
        assert profile["source_turn_id"] == first["turn_id"]
        assert "简洁" in profile["content"]
        second = chat(client, CORRECTION)["user_turn"]
        second_run = drain(client, 1)
        assert second_run["usage"]["total_tokens"] > first_run["usage"]["total_tokens"]
        old, latest = budget_history(client)
        assert old["status"] == "superseded"
        assert old["valid_to"] == latest["valid_from"]
        assert old["superseded_by"] == latest["memory_id"]
        assert (latest["value"], latest["version"], latest["source_turn_id"]) == (
            2000, 2, second["turn_id"]
        )
        assert {old["created_by"], latest["created_by"], profile["created_by"]} == {"sleep_worker"}
        for row, source in ((old, first), (profile, first), (latest, second)):
            assert row["source_turn_seq"] == source["turn_seq"]

    with live_server(tmp_path, "natural-after") as (client, after_pid):
        assert after_pid != before_pid
        followup = {**SCOPE, "session_id": "session-b"}
        assert call(client, "GET", "/turns", params=followup)["turns"] == []
        assert status(client)["usage"] == second_run["usage"]
        reply = chat(client, QUESTION, followup)
        assert reply["telemetry"]["usage"]["provider_calls"] == 2
        answer = reply["assistant_turn"]["content"]
        for expected in ("5000", "2000", "简洁", INITIAL, CORRECTION, first["turn_id"], second["turn_id"]):
            assert expected in answer
        assert {first["turn_id"], second["turn_id"]} <= {
            ref.get("turn_id") for ref in reply["telemetry"]["injected"]
        }
        for source in (first, second):
            assert get_turn(client, source["turn_id"], followup)["content"] == source["content"]
        audits = task_history(client, followup)["audit_logs"]
        assert [log["action"] for log in audits if log.get("memory") and log["memory"]["slot_key"] == "budget"] == [
            "ADD", "UPDATE"
        ]
        assert any(log["action"] == "ADD" and log["target_memory_id"] == profile["memory_id"] for log in audits)
        foreign = {**followup, "task_id": "t2"}
        assert search(client, foreign, slot_key="budget")["memories"] == []
        assert profile["memory_id"] in {row["memory_id"] for row in search(client, foreign)["memories"]}


def test_tight_budget_keeps_first_and_latest_source_after_three_versions(tmp_path):
    app = create_app(settings_for(tmp_path, max_tokens=4096, output_tokens=384))
    with TestClient(app) as client:
        turns = []
        utterances = (
            "昆明旅行计划最初预算是 5780 元。",
            "昆明旅行计划预算改为 4100 元。",
            "昆明旅行计划预算改为 2660 元。",
        )
        for utterance in utterances:
            turns.append(chat(client, utterance)["user_turn"])
            drain(client, 1)
        followup = {**SCOPE, "session_id": "session-b"}
        reply = chat(client, "继续推进昆明旅行计划，目前预算是多少？最初预算是多少？分别是我哪句话说的？", followup)
        content = reply["assistant_turn"]["content"]
        assert reply["telemetry"]["usage"]["provider_calls"] == 2
        for source in (turns[0], turns[-1]):
            assert source["turn_id"] in content and source["content"] in content
        assert "4100 元" not in content


def test_queued_old_update_cannot_overwrite_newer_explicit_state(tmp_path):
    decision_started = Event()
    release_decision = Event()

    class PausedConsolidation:
        async def complete(self, messages, *, operation):
            payload = json.loads(messages[-1]["content"])
            if operation == "extract":
                value = int(payload["user_text"].rsplit(" ", 1)[-1])
                reply = {"candidates": [{
                    "memory_type": "task_state", "visibility": "task", "slot_key": "budget",
                    "content": f"预算：{value} 元", "value": value, "confidence": 0.95,
                    "source_turn_id": payload["source_turn_id"], "source_turn_seq": payload["source_turn_seq"],
                    "intent": "assert", "source_quote": payload["user_text"],
                }]}
            else:
                current = payload["current"]
                if payload["candidate"]["value"] == 3500:
                    assert current["version"] == 1
                    decision_started.set()
                    assert await asyncio.to_thread(release_decision.wait, 10)
                reply = {
                    "action": "UPDATE" if current else "ADD",
                    "target_memory_id": current["memory_id"] if current else None,
                    "reason": "核对本轮明确预算",
                }
            return ModelReply(json.dumps(reply), TokenUsage(prompt_tokens=10, output_tokens=5))

    app = create_app(settings_for(tmp_path), consolidation=PausedConsolidation())
    with TestClient(app) as client:
        first = chat(client, "去成都预算 5000")["user_turn"]
        first_run = drain(client, 1)
        assert first_run["usage"]["total_tokens"] == 15
        earlier = chat(client, "预算改成 3500")["user_turn"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            draining = pool.submit(drain, client, 2)
            try:
                assert decision_started.wait(timeout=5)
                newer = chat(client, CORRECTION)["user_turn"]
                write = patch_state(client, newer, 2000, 1)
                assert write["memory"]["version"] == 2
                pending = status(client)
                assert (pending["pending"], pending["running"]) == (1, 1)
            finally:
                release_decision.set()
            assert draining.result(timeout=10)["usage"]["total_tokens"] == 60

        audits = task_history(client)["audit_logs"]
        stale = [log for log in audits if log["action"] == "REJECTED_STALE"]
        assert len(stale) == 1
        assert (stale[0]["source_turn_id"], stale[0]["source_turn_seq"]) == (
            earlier["turn_id"], earlier["turn_seq"]
        )
        assert stale[0]["source_turn_seq"] < newer["turn_seq"]
        assert stale[0]["target_memory_id"] == write["memory"]["memory_id"]
        old, latest = budget_history(client)
        assert (old["value"], old["source_turn_id"]) == (5000, first["turn_id"])
        assert (latest["value"], latest["version"], latest["source_turn_id"]) == (
            2000, 2, newer["turn_id"]
        )


def test_background_noop_low_confidence_and_delete_preserve_version_history(api):
    first = chat(api, "去成都预算 5000")["user_turn"]
    drain(api, 1)
    repeated = chat(api, "去成都预算 5000")["user_turn"]
    drain(api, 1)
    uncertain = chat(api, "预算可能改成 9999")["user_turn"]
    drain(api, 1)
    active, = search(api, slot_key="budget")["memories"]
    assert (active["value"], active["version"], active["source_turn_id"]) == (
        5000, 1, first["turn_id"]
    )
    assert len(budget_history(api)) == 1

    deletion = chat(api, "取消预算")["user_turn"]
    drain(api, 1)
    assert search(api, query="预算", slot_key="budget")["memories"] == []
    past = search(api, slot_key="budget", query_mode="as_of", as_of=active["valid_from"])["memories"]
    assert [row["value"] for row in past] == [5000]
    audits = {audit["source_turn_id"]: audit for audit in task_history(api)["audit_logs"]}
    assert audits[repeated["turn_id"]]["action"] == "NOOP"
    assert audits[uncertain["turn_id"]]["action"] == "NOOP"
    deleted = audits[deletion["turn_id"]]
    assert deleted["action"] == "DELETE"
    assert deleted["old_memory_id"] == active["memory_id"]
    old = next(row for row in budget_history(api) if row["memory_id"] == active["memory_id"])
    assert old["status"] == "superseded"
    assert old["valid_to"] and old["superseded_by"]


def test_persisted_pending_and_running_resume_after_crash_without_duplicates(tmp_path):
    repository = SQLiteRepository(tmp_path / "memweave.db")
    with live_server(tmp_path, "crash-before", crash=True) as (client, before_pid):
        first = chat(client, "去成都预算 5000")
        second = chat(client, CORRECTION)
        assert status(client)["pending"] == 2
        claimed = repository.claim_job()
        assert claimed.turn_id == first["assistant_turn"]["turn_id"]
        assert (status(client)["pending"], status(client)["running"]) == (1, 1)

    with live_server(tmp_path, "crash-after") as (client, after_pid):
        assert after_pid != before_pid
        resumed = drain(client, 2)
        assert resumed["done"] == 2
        assert drain(client, 0)["usage"] == resumed["usage"]
        history = budget_history(client)
        assert [(row["value"], row["version"], row["source_turn_id"]) for row in history] == [
            (5000, 1, first["user_turn"]["turn_id"]),
            (2000, 2, second["user_turn"]["turn_id"]),
        ]
        assert [audit["action"] for audit in task_history(client)["audit_logs"]] == ["ADD", "UPDATE"]

    with live_server(tmp_path, "crash-idempotence") as (client, _):
        assert drain(client, 0)["usage"] == resumed["usage"]
        assert budget_history(client) == history
        assert [audit["action"] for audit in task_history(client)["audit_logs"]] == ["ADD", "UPDATE"]


def test_enabled_worker_drains_after_startup_and_after_new_turn(tmp_path, monkeypatch):
    committed = Event()
    original = SQLiteRepository.apply_job

    with TestClient(create_app(settings_for(tmp_path))) as disabled:
        first = chat(disabled, "去成都预算 5000")["user_turn"]
        assert status(disabled)["pending"] == 1

    def observe_commit(repository, *args, **kwargs):
        results = original(repository, *args, **kwargs)
        committed.set()
        return results

    monkeypatch.setattr(SQLiteRepository, "apply_job", observe_commit)
    app = create_app(settings_for(tmp_path, auto_consolidate=True))
    with TestClient(app) as client:
        assert committed.wait(timeout=5)
        current, = search(client, slot_key="budget")["memories"]
        assert (current["value"], current["source_turn_id"]) == (5000, first["turn_id"])
        assert status(client)["done"] == 1
        committed.clear()
        second = chat(client, CORRECTION)["user_turn"]
        assert committed.wait(timeout=5)
        current, = search(client, slot_key="budget")["memories"]
        assert (current["value"], current["source_turn_id"]) == (2000, second["turn_id"])
        assert status(client)["done"] == 2


def test_phase1_database_keeps_legacy_memory_and_resumes_existing_outbox(tmp_path):
    settings = settings_for(tmp_path)
    schema = Path(sqlite_store.__file__).with_name("schema.sql").read_text(encoding="utf-8")
    origin = "2026-01-01T00:00:00.000000+00:00"
    scope_key = '["default","u1","p1","t1"]'
    original_memory_id = "00000000-0000-0000-0000-000000000001"
    with sqlite3.connect(settings.sqlite_path) as db:
        db.executescript(schema)
        db.executemany(
            """INSERT INTO turns (
                 turn_seq, turn_id, tenant_id, user_id, project_id, task_id, session_id,
                 role, content, token_count, created_at
            ) VALUES (?, ?, 'default', 'u1', 'p1', 't1', 'session-a', ?, ?, 30, ?)""",
            [
                (1, "old-user-turn", "user", INITIAL, origin),
                (2, "correction-user-turn", "user", CORRECTION, origin),
                (3, "correction-assistant-turn", "assistant", "已收到。", origin),
            ],
        )
        db.execute(
            """INSERT INTO core_blocks VALUES ('old-core', ?, 'task_state', '{"budget":5000}', 1, 1, ?)""",
            (scope_key, origin),
        )
        db.execute(
            """INSERT INTO memories VALUES (
                 ?, ?, 'default', 'u1', 'p1', 't1', 'session-a', 'context_manager',
                 'task', 'task_state', 'budget', '预算：5000 元', '5000', 1, 'active', ?,
                 NULL, NULL, 'old-user-turn', 1, 'explicit_api'
            )""",
            (original_memory_id, scope_key, origin),
        )
        db.execute(
            "INSERT INTO memories_fts VALUES (?, ?, ?)",
            (original_memory_id, *index_terms("预算：5000 元 budget")),
        )
        db.execute(
            "INSERT INTO consolidation_jobs VALUES ('old-job', 'correction-assistant-turn', 2, 'pending', 0, ?)",
            (origin,),
        )

    with TestClient(create_app(settings)) as client:
        assert [row["memory_id"] for row in search(client, slot_key="budget")["memories"]] == [original_memory_id]
        assert status(client)["pending"] == 1
        assert drain(client, 1)["usage"]["total_tokens"] > 0
        old, latest = budget_history(client)
        assert (old["memory_id"], old["status"], old["superseded_by"]) == (
            original_memory_id, "superseded", latest["memory_id"]
        )
        assert (latest["version"], latest["value"], latest["source_turn_id"]) == (
            2, 2000, "correction-user-turn"
        )
        assert get_turn(client, "old-user-turn")["content"] == INITIAL


def test_hybrid_ranks_track_routes_and_actual_injection(api):
    turn = chat(api, "请保留这个指标回归样本。")["user_turn"]
    metric = record_memory(api, turn, "采用冲突消解机制并提高R@5。")
    for place in ("成都", "杭州", "苏州", "青岛", "南京", "武汉", "深圳", "厦门"):
        source = chat(api, f"候选地点在{place}。")["user_turn"]
        record_memory(api, source, f"会议地点在{place}。")
    found = search(api, query="R@5", limit=1)
    assert [row["memory_id"] for row in found["memories"]] == [metric["memory_id"]]
    candidate = next(row for row in found["candidates"] if row["memory_id"] == metric["memory_id"])
    assert candidate["fts_rank"] == 1
    assert candidate["dense_rank"] >= 1
    assert candidate["rrf_score"] == pytest.approx(
        1 / (60 + candidate["fts_rank"]) + 1 / (60 + candidate["dense_rank"])
    )
    assert candidate["injected"] is False
    telemetry = chat(api, "R@5")["telemetry"]
    candidate = next(row for row in telemetry["candidates"] if row["memory_id"] == metric["memory_id"])
    assert candidate["injected"] is True
    assert metric["memory_id"] in {row["memory_id"] for row in telemetry["injected"]}
    assert any(not row["injected"] for row in telemetry["candidates"])
    assert all(
        row["injected"] == (row["memory_id"] in {ref["memory_id"] for ref in telemetry["injected"]})
        for row in telemetry["candidates"]
    )
