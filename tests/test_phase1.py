import json
import os
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier

import httpx
import pytest


ROOT = Path(__file__).resolve().parents[1]
SCOPE = dict(user_id="u1", project_id="p1", task_id="t1", session_id="session-a")
FIRST = "我们要做成都旅行计划，最初的预算是 5000 元。"
SECOND = "更正一下：成都旅行计划的预算改为 2000 元。"
QUESTION = "继续推进刚才的计划，目前预算是多少？之前最初定的预算又是多少，分别是我哪句话说的？"


@contextmanager
def live_server(directory, label, *, crash=False, **settings):
    port_file = directory / f"{label}.port"
    stop_file = directory / f"{label}.stop"
    log_file = directory / f"{label}.log"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MEMWEAVE_", "CHAT_", "CONSOLIDATION_", "EMBEDDING_", "QDRANT_", "POSTGRES_"))
    }
    env.update(
        MEMWEAVE_MODE="fake",
        MEMWEAVE_SQLITE_PATH=str(directory / "memweave.db"),
        MEMWEAVE_QDRANT_PATH=str(directory / "qdrant"),
        MEMWEAVE_AUTO_CONSOLIDATE="false",
        PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT / "src"), os.environ.get("PYTHONPATH")))),
        PYTHONUTF8="1",
    )
    env.update(settings)
    with log_file.open("wb") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "tests" / "server.py"),
                str(port_file),
                str(stop_file),
                "memweave.api.app:app",
            ],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        with httpx.Client(trust_env=False, timeout=10) as http:
            deadline = time.monotonic() + 30
            while process.poll() is None and time.monotonic() < deadline:
                port = port_file.read_text(encoding="ascii") if port_file.exists() else ""
                if port.isdigit():
                    http.base_url = httpx.URL(f"http://127.0.0.1:{port}")
                    try:
                        if http.get("/healthz", timeout=0.25).is_success:
                            break
                    except httpx.TransportError:
                        pass
                time.sleep(0.05)
            else:
                pytest.fail(f"Server failed to start.\n{log_file.read_text(encoding='utf-8')}")
            yield http, process.pid
            if crash:
                marker = stop_file.with_suffix(".next")
                marker.write_text("crash", encoding="ascii")
                marker.replace(stop_file)
            else:
                stop_file.touch()
            assert process.wait(timeout=10) == (85 if crash else 0), log_file.read_text(encoding="utf-8")
    finally:
        if process.poll() is None:
            stop_file.touch()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def call(client, method, route, expected=200, **kwargs):
    response = client.request(method, f"/api/v1{route}", **kwargs)
    assert response.status_code == expected, response.text
    return response.json()


def chat(client, message, scope=SCOPE, **fields):
    events = []
    with client.stream(
        "POST", "/api/v1/chat/stream", json={**scope, "message": message, **fields}
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        name = None
        data = []
        for line in response.iter_lines():
            if line.startswith("event:"):
                name = line.partition(":")[2].strip()
            elif line.startswith("data:"):
                data.append(line.partition(":")[2].lstrip())
            elif not line and data:
                assert name
                events.append((name, json.loads("\n".join(data))))
                name = None
                data = []
    assert events[0][0] == "user_turn"
    assert events[-1][0] == "done", events
    done = events[-1][1]
    assert "".join(data["text"] for name, data in events if name == "delta") == done[
        "assistant_turn"
    ]["content"]
    assert [data for name, data in events if name == "telemetry"] == [done["telemetry"]]
    return done


def source_fields(turn, expected_version):
    return {
        "expected_version": expected_version,
        "source_turn_id": turn["turn_id"],
        "source_turn_seq": turn["turn_seq"],
    }


def patch_state(client, turn, value, version, scope=SCOPE, expected=200, **override):
    payload = {
        **scope,
        "slot_key": "budget",
        "value": value,
        **source_fields(turn, version),
        **override,
    }
    return call(
        client, "PATCH", f"/tasks/{scope['task_id']}/state", expected=expected, json=payload
    )


def record_memory(client, turn, content, scope=SCOPE, **fields):
    payload = {
        **scope,
        "content": content,
        "visibility": "task",
        "memory_type": "fact",
        **source_fields(turn, 0),
        **fields,
    }
    return call(client, "POST", "/memories", json=payload)["memory"]


def search(client, scope=SCOPE, **search_fields):
    return call(client, "POST", "/memories/search", json={**scope, **search_fields})


def get_turn(client, turn_id, scope=SCOPE, expected=200):
    return call(client, "GET", f"/turns/{turn_id}", expected=expected, params=scope)


def test_phase1_golden_actual_fastapi_restart(tmp_path):
    with live_server(tmp_path, "before-restart") as (client, first_pid):
        original = chat(client, FIRST)
        first = original["user_turn"]
        add = patch_state(client, first, 5000, 0)
        assert add["memory"]["version"] == 1
        assert add["audit"]["action"] == "ADD"
        correction = chat(client, SECOND)
        second = correction["user_turn"]
        update = patch_state(client, second, 2000, 1)
        initial_memory, latest_memory = update["old_memory"], update["memory"]
        assert update["audit"]["action"] == "UPDATE"
        assert initial_memory["status"] == "superseded"
        assert initial_memory["valid_to"] == latest_memory["valid_from"]
        assert initial_memory["superseded_by"] == latest_memory["memory_id"]
        assert latest_memory["version"] == 2
        assert second["turn_seq"] > first["turn_seq"]
        other_task = {**SCOPE, "task_id": "t2", "session_id": "other-a"}
        other_reply = chat(client, "另一个任务的预算为 3500 元。", other_task)
        other = other_reply["user_turn"]
        patch_state(client, other, 3500, 0, other_task)

    with live_server(tmp_path, "after-restart") as (client, second_pid):
        assert second_pid != first_pid
        new_session = {**SCOPE, "session_id": "session-b"}
        before = call(client, "GET", "/turns", params=new_session)
        assert before["turns"] == []
        reply = chat(client, QUESTION, new_session)
        answer = reply["assistant_turn"]["content"]
        for expected in ("2000", "5000", first["turn_id"], second["turn_id"], FIRST, SECOND):
            assert expected in answer
        refs = reply["telemetry"]["injected"]
        assert {first["turn_id"], second["turn_id"]} <= {
            ref.get("turn_id") for ref in refs
        }
        assert latest_memory["memory_id"] in {ref.get("memory_id") for ref in refs}
        for turn, raw in ((first, FIRST), (second, SECOND)):
            assert get_turn(client, turn["turn_id"], new_session)["content"] == raw
        assert reply["user_turn"]["turn_seq"] > other["turn_seq"]

        for version in (1, 2):
            rejection = patch_state(client, first, 5000, version, new_session, expected=409)
            assert rejection["detail"]["audit"]["action"] == "REJECTED_STALE"
        history = call(client, "GET", "/tasks/t1/history", params=new_session)
        audits = history["audit_logs"]
        assert sorted(audit["action"] for audit in audits) == [
            "ADD",
            "REJECTED_STALE",
            "REJECTED_STALE",
            "UPDATE",
        ]
        core = next(block for block in history["core_blocks"] if block["block_type"] == "task_state")
        assert core["version"] == 2
        assert core["last_source_turn_seq"] == second["turn_seq"]
        assert core["content_json"]["budget"] == 2000
        assert [m["memory_id"] for m in search(client, new_session, slot_key="budget")["memories"]] == [
            latest_memory["memory_id"]
        ]
        other_session = {**other_task, "session_id": "other-b"}
        others = search(client, other_session, slot_key="budget", query_mode="history")["memories"]
        assert [m["value"] for m in others] == [3500]
        other_answer = chat(client, "目前预算是多少？", other_session)["assistant_turn"]["content"]
        assert "3500" in other_answer and "2000" not in other_answer and "5000" not in other_answer

    with sqlite3.connect(tmp_path / "memweave.db") as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        for completed in (original, correction, other_reply, reply):
            user_turn = completed["user_turn"]
            assistant_turn = completed["assistant_turn"]
            assert db.execute(
                "SELECT source_turn_seq, status, attempts FROM consolidation_jobs WHERE turn_id = ?",
                (assistant_turn["turn_id"],),
            ).fetchone() == (user_turn["turn_seq"], "pending", 0)
        assert db.execute(
            "SELECT content FROM turns WHERE turn_id = ?",
            (reply["assistant_turn"]["turn_id"],),
        ).fetchone() == (answer,)


def test_time_slice_has_half_open_bounds_and_checks_scope(api):
    first = chat(api, FIRST)["user_turn"]
    original = patch_state(api, first, 5000, 0)["memory"]
    second = chat(api, SECOND)["user_turn"]
    latest = patch_state(api, second, 2000, 1)["memory"]
    wrong_version = patch_state(api, second, 50, 1, expected=409)
    assert wrong_version["detail"]["audit"]["action"] == "REJECTED_STALE"

    def at(instant):
        return search(api, query_mode="as_of", as_of=instant, slot_key="budget")["memories"]

    assert [memory["value"] for memory in at(original["valid_from"])] == [5000]
    assert [memory["value"] for memory in at(latest["valid_from"])] == [2000]
    historical = search(api, slot_key="budget", query_mode="history")["memories"]
    assert {(m["value"], m["status"]) for m in historical} == {
        (2000, "active"),
        (5000, "superseded"),
    }

    for field, value in (("tenant_id", "other"), ("user_id", "u2"), ("project_id", "p2")):
        stranger = {**SCOPE, field: value}
        assert search(api, stranger, query_mode="history", slot_key="budget")["memories"] == []
        get_turn(api, first["turn_id"], stranger, expected=404)


def test_forged_source_cannot_be_used_for_task_write(api):
    source = chat(api, FIRST)["user_turn"]
    outsider = {**SCOPE, "task_id": "t2"}
    for scope, source_seq in ((SCOPE, source["turn_seq"] + 1), (outsider, source["turn_seq"])):
        response = api.patch(
            f"/api/v1/tasks/{scope['task_id']}/state",
            json={
                **scope,
                **source_fields(source, 0),
                "source_turn_seq": source_seq,
                "slot_key": "budget",
                "value": 5000,
            },
        )
        assert 400 <= response.status_code < 500
        assert search(api, scope, slot_key="budget")["memories"] == []


def test_concurrent_updates_with_same_version_only_commit_once(api):
    first = chat(api, FIRST)["user_turn"]
    patch_state(api, first, 5000, 0)
    second = chat(api, SECOND)["user_turn"]
    third = chat(api, "将预算改为 3000 元。")["user_turn"]
    start = Barrier(2)

    def update(source, value):
        start.wait(timeout=5)
        payload = {**SCOPE, **source_fields(source, 1), "slot_key": "budget", "value": value}
        return api.patch("/api/v1/tasks/t1/state", json=payload)

    with ThreadPoolExecutor(max_workers=2) as threads:
        pending = [threads.submit(update, source, value) for source, value in ((second, 2000), (third, 3000))]
        responses = [result.result(timeout=10) for result in pending]
    assert sorted(response.status_code for response in responses) == [200, 409]
    succeeded = next(response.json()["memory"] for response in responses if response.status_code == 200)
    assert succeeded["version"] == 2
    assert [memory["memory_id"] for memory in search(api, slot_key="budget")["memories"]] == [
        succeeded["memory_id"]
    ]
    versions = search(api, query_mode="history", slot_key="budget")["memories"]
    assert {(memory["version"], memory["status"]) for memory in versions} == {
        (1, "superseded"),
        (2, "active"),
    }


def test_user_preference_cross_project_and_session_memory_isolation(api):
    source = chat(api, "我偏好简洁答复。")["user_turn"]
    preference = record_memory(
        api, source, "偏好简洁答复", visibility="user", memory_type="preference", slot_key="style"
    )
    session_fact = record_memory(
        api, source, "仅此会话记住这条记录", visibility="session", slot_key="session-note"
    )
    same_user = {**SCOPE, "project_id": "p2", "task_id": "another", "session_id": "new"}
    different_user = {**same_user, "user_id": "u2"}
    assert [m["memory_id"] for m in search(api, same_user)["memories"]] == [preference["memory_id"]]
    assert search(api, different_user)["memories"] == []
    assert {m["memory_id"] for m in search(api)["memories"]} == {
        preference["memory_id"],
        session_fact["memory_id"],
    }
    in_project = {**SCOPE, "session_id": "session-b"}
    assert [m["memory_id"] for m in search(api, in_project)["memories"]] == [preference["memory_id"]]


def test_fts5_contiguous_chinese_and_short_symbol_tokens(api, tmp_path):
    from memweave.schemas import Scope
    from memweave.storage.sqlite_store import SQLiteRepository

    fixture = chat(api, "请保存词法回归样本。")["user_turn"]
    originals = {
        content: record_memory(api, fixture, content)
        for content in (
            "采用冲突消解机制并提高R@5。",
            "预算 5000 改为 2000",
            "成都开发任务 task_01 采用 Mem0g。",
            "冲突发生后再消解，报告 R@50、R5 和 task_010。",
        )
    }
    repo = SQLiteRepository(tmp_path / "memweave.db")
    scope = Scope(**SCOPE)
    expected = {
        "冲突消解": "采用冲突消解机制并提高R@5。",
        "R@5": "采用冲突消解机制并提高R@5。",
        "预算": "预算 5000 改为 2000",
        "5000": "预算 5000 改为 2000",
        "成都": "成都开发任务 task_01 采用 Mem0g。",
        "task_01": "成都开发任务 task_01 采用 Mem0g。",
        "Mem0g": "成都开发任务 task_01 采用 Mem0g。",
    }
    for query, result in expected.items():
        hits = repo.search_fts(scope, query, limit=5)
        assert [hit.content for hit in hits] == [result], query
        assert hits[0].memory_id == originals[result]["memory_id"]


def test_only_sqlite_decides_vector_candidates_and_rebuild_repairs_index(tmp_path):
    import asyncio

    from fastapi.testclient import TestClient

    from memweave.api.app import create_app
    from memweave.config import Settings
    from memweave.llm import FakeEmbedding
    from memweave.schemas import Memory
    from memweave.storage.qdrant_store import QdrantVectorStore

    vector_path = tmp_path / "qdrant"
    foreign_scope = {**SCOPE, "task_id": "t2", "session_id": "foreign-a"}
    with live_server(tmp_path, "before-drift") as (client, _):
        with pytest.raises(RuntimeError, match="one worker"):
            QdrantVectorStore(vector_path)
        source = chat(client, "记录测试数据。")["user_turn"]
        foreign_turn = chat(client, "记录另一个任务的数据。", foreign_scope)["user_turn"]
        valid = Memory.model_validate(record_memory(client, source, "allowed"))
        wrong_version = Memory.model_validate(record_memory(client, source, "versioned"))
        wrong_scope = Memory.model_validate(
            record_memory(client, foreign_turn, "outside scope", foreign_scope)
        )

    query = "probe-anchor"
    vector = asyncio.run(FakeEmbedding().embed([query]))[0]
    index = QdrantVectorStore(vector_path)
    try:
        index.upsert(valid, vector)
        index.upsert(wrong_version.model_copy(update={"version": wrong_version.version + 1}), vector)
        index.upsert(wrong_scope.model_copy(update={"task_id": SCOPE["task_id"]}), vector)
    finally:
        index.close()

    with live_server(tmp_path, "after-drift") as (client, _):
        result = search(client, query=query)
        assert [m["memory_id"] for m in result["memories"]] == [valid.memory_id]
        assert {candidate["memory_id"] for candidate in result["candidates"]} == {valid.memory_id}
        rebuild = call(client, "POST", "/admin/rebuild-vector-index")
        assert rebuild["indexed"] == 3
        repaired = search(client, query="versioned")
        assert repaired["memories"][0]["memory_id"] == wrong_version.memory_id

    index_subdir = (vector_path / "active-index").read_text(encoding="ascii").strip()
    (vector_path / index_subdir / "meta.json").write_text("corrupt metadata", encoding="ascii")
    settings = Settings(
        sqlite_path=tmp_path / "memweave.db",
        qdrant_path=vector_path,
        auto_consolidate=False,
    )
    with TestClient(create_app(settings)) as client:
        assert search(client, query="versioned")["memories"][0]["memory_id"] == wrong_version.memory_id
        assert call(client, "POST", "/admin/rebuild-vector-index")["indexed"] == 3
