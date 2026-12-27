"""The bare installation exercises the same scoped vector API as the durable indexes."""

import importlib.util
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from memweave import MemWeaveClient, Scope
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.schemas import Episode, Memory, SessionScene, Turn
from memweave.storage.base import VectorStore
from memweave.storage.memory_vector_store import InMemoryVectorStore
from memweave.storage.qdrant_store import QdrantVectorStore

SCOPE = Scope(tenant_id="tenant", user_id="reader", project_id="p", task_id="t", session_id="session")
QUERY = [1.0, 0.0, 0.0]
BOUNDARY = ("tenant_id", "user_id", "project_id", "task_id")


def other(field):
    return SCOPE.model_copy(update={field: "outside"})


def item(kind, scope=SCOPE, visibility="task"):
    fields = scope.model_dump()
    key = str(uuid4())
    now = datetime.now(UTC)
    if kind == "memory":
        return Memory(**fields, memory_id=key, memory_type="fact", visibility=visibility, status="active",
                      slot_key=None, version=3, content="test", source_turn_id=key, source_turn_seq=1,
                      valid_from=now, valid_to=None, superseded_by=None, created_by="explicit_tool")
    if kind == "turn":
        return Turn(**fields, turn_id=key, created_at=now, turn_seq=1, role="user", content="test", token_count=1)
    if kind == "episode":
        return Episode(**fields, episode_id=key, turn_ids=[key], content="test", token_count=1,
                       start_turn_seq=1, end_turn_seq=1, created_at=now)
    return SessionScene(**fields, scene_id=key, version=1, dirty=False, title="scene", content="test",
                        start_turn_seq=1, end_turn_seq=1, updated_at=now, summary_json={"title": "scene"})


def test_visibility_before_ranking_and_atomic_rebuild(record_property):
    store = InMemoryVectorStore()
    methods = [n for n, f in vars(VectorStore).items() if not n.startswith("_") and callable(f)]
    assert len(methods) == 22 and all(callable(getattr(store, name)) for name in methods)
    visible = [item("memory", other("project_id"), "user"),
               item("memory", other("session_id")), item("memory", visibility="session")]
    hidden = [item("memory", other(field), level)
              for field in (*BOUNDARY, "session_id")
              for level in ("user", "task", "session")
              if level == "session" or field in BOUNDARY[:2] or (level == "task" and field in BOUNDARY)]
    batch = [(row, QUERY) for row in hidden] + [(row, [1, i, 0]) for i, row in enumerate(visible, 1)]
    assert store.rebuild(iter(batch), 3) == len(batch)
    before = store.search(SCOPE, QUERY, 50)
    assert [h.memory_id for h in before] == [row.memory_id for row in visible]
    assert before[0].score == pytest.approx(2 ** -0.5)
    for bad in ([], [1, 0], [float("inf"), 0, 0], [0, float("nan"), 0], [1, True, 0]):
        with pytest.raises(ValueError):
            store.rebuild([(item("memory"), QUERY), (item("memory"), bad)], 3)
        assert store.search(SCOPE, QUERY, 50) == before
    store.upsert(visible[-1].model_copy(update={"version": 4}), QUERY)
    store.upsert(item("memory"), [1, 0])
    store.upsert(item("memory"), [0, 0, 0])
    assert store.search(SCOPE, QUERY, 1)[0].version == 4
    assert len(store.search(SCOPE, QUERY, 50)) == 3
    assert not store.search(SCOPE, [0, 0, 0], 5)
    assert store.rebuild([], None) == 0 and not store.search(SCOPE, QUERY, 1)
    store.close()
    record_property("memory_contract", f"methods={len(methods)},visible={len(before)},hidden={len(hidden)}")


@pytest.mark.parametrize("kind", ["turn", "episode", "scene"])
def test_cross_session_task_index(kind):
    store = InMemoryVectorStore()
    put = getattr(store, f"upsert_{kind}s")
    search = getattr(store, f"search_{kind}s")
    has = getattr(store, f"has_{kind}_vectors")
    get = getattr(store, f"get_{kind}_vectors")
    rebuild = getattr(store, f"rebuild_{kind}s")
    row = item(kind, other("session_id"))
    key = getattr(row, kind + "_id")
    raw = [0.0, 1.0, 0.0]
    assert put([(row, raw)]) == 1
    raw[0] = 10
    get(SCOPE, [key])[key].clear()
    assert has() and has(SCOPE) and get(SCOPE, [key]) == {key: [0, 1, 0]}
    assert search(SCOPE, QUERY, 3)[0].score == 0
    for field in BOUNDARY:
        outside = other(field)
        assert not has(outside) and not get(outside, [key]) and not search(outside, QUERY, 1)
        put([(row.model_copy(update={field: "outside"}), QUERY)])
        assert get(SCOPE, [key])[key] == [0, 1, 0]
    with pytest.raises(ValueError):
        put([(row, QUERY), (item(kind), [1])])
    assert get(SCOPE, [key])[key] == [0, 1, 0]
    assert rebuild([(row, QUERY)], None) == 1
    put([(item(kind), [1, 0])])
    assert len(search(SCOPE, QUERY, 5)) == 1
    assert getattr(search(SCOPE, QUERY, 1)[0], kind + "_id") == key
    assert not search(SCOPE, [0, 0, 0], 5)
    if kind != "turn":
        delete = getattr(store, f"delete_{kind}s")
        delete(other("user_id"), [key])
        assert get(SCOPE, [key])[key] == QUERY
        delete(SCOPE, [key])
        assert not get(SCOPE, [key])
    assert rebuild([], 3) == 0 and not has()
    store.close()


def test_threaded_turn_writes_and_close():
    store = InMemoryVectorStore()
    rows = [item("turn") for _ in range(64)]

    def write(row):
        store.upsert_turn(row, [1e308, 1e308])
        return store.get_turn_vectors(SCOPE, [row.turn_id])[row.turn_id]

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(write, rows)) == [[1e308, 1e308]] * len(rows)
    hits = store.search_turns(SCOPE, [1, 1], 100)
    assert len(hits) == len(rows) and all(hit.score == pytest.approx(1) for hit in hits)
    store.close()
    store.close()
    assert not store.has_turn_vectors()


def test_missing_driver_fake_flow(tmp_path, monkeypatch, record_property):
    find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **kw: None if name == "qdrant_client" else find(name, *a, **kw))
    cfg = Settings(mode="fake", sqlite_path=tmp_path / "fake.db",
                   qdrant_path=tmp_path / "vectors", auto_consolidate=False)
    app = create_app(cfg, start_worker=False)
    scope = SCOPE.model_dump()
    with TestClient(app) as service, MemWeaveClient(transport=httpx.ASGITransport(app=app)) as sdk:
        assert cfg.vector_backend == "qdrant" and isinstance(app.state.memory.vectors, InMemoryVectorStore)
        reply = sdk.chat(scope, "项目预算定为5000元。")
        assert reply.text and reply.events[-1][0] == "done"
        saved = sdk.update_task_state(scope, "budget", 5000, expected_version=0,
                                      source_turn_id=reply.user_turn["turn_id"],
                                      source_turn_seq=reply.user_turn["turn_seq"])
        hits = sdk.search_memories(scope, "预算", slot_key="budget")["memories"]
        assert saved["memory"]["value"] == hits[0]["value"] == 5000
        demo = service.post("/api/v1/admin/demo", json=dict(scope, scenario="campus_service"))
        assert demo.status_code == 200 and demo.json()["turns"] > 0
        assert not cfg.qdrant_path.exists()
        record_property("memory_flow", f"chat=done,hits={len(hits)},demo_turns={demo.json()['turns']}")
    expected = "Install memweave-ai[qdrant] to use Qdrant vector storage"
    with pytest.raises(RuntimeError) as missing:
        with TestClient(create_app(Settings(mode="openai", sqlite_path=tmp_path / "unused.db"))):
            pytest.fail("Expected a missing dependency error")
    assert str(missing.value) == expected
    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    with pytest.raises(RuntimeError) as direct:
        QdrantVectorStore(cfg.qdrant_path)
    assert str(direct.value) == expected and not cfg.qdrant_path.exists()


def test_explicit_memory_with_driver_available(tmp_path):
    config = Settings(mode="fake", vector_backend="memory", sqlite_path=tmp_path / "demo.db",
                      qdrant_path=tmp_path, auto_consolidate=False)
    app = create_app(config, start_worker=False)
    with TestClient(app):
        assert isinstance(app.state.memory.vectors, InMemoryVectorStore)
