"""Identical visibility and collection contracts for the current and optional local stores."""
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from memweave.schemas import Episode, Memory, Scope, SessionScene, Turn
from memweave.storage.sqlite_vec_store import SQLiteVecStore

NOW = datetime.now(UTC)
S = Scope(tenant_id="tenant:田", user_id="u-a", project_id="very-long-project" * 5, task_id="k", session_id="s")
Q = [1.0, 0.0, 0.0]


def obj(kind, scope=S, visibility="task"):
    fields = scope.model_dump()
    key = str(uuid4())
    if kind == "memory":
        return Memory(**fields, memory_id=key, memory_type="fact", visibility=visibility, status="active",
                      slot_key=None, version=3, content="test", source_turn_id=key, source_turn_seq=1,
                      valid_from=NOW, valid_to=None, superseded_by=None, created_by="explicit_tool")
    if kind == "turn":
        return Turn(**fields, turn_id=key, created_at=NOW, turn_seq=1, role="user", content="test", token_count=1)
    if kind == "episode":
        return Episode(**fields, episode_id=key, turn_ids=[key], content="test", token_count=1,
                       start_turn_seq=1, end_turn_seq=1, created_at=NOW)
    return SessionScene(**fields, scene_id=key, version=1, dirty=False, title="scene", content="test",
                        start_turn_seq=1, end_turn_seq=1, updated_at=NOW, summary_json={"title": "scene"})


@pytest.fixture(params=["sqlite_vec", "qdrant"])
def store(request, tmp_path):
    if request.param == "sqlite_vec":
        pytest.importorskip("sqlite_vec")
        index = SQLiteVecStore(tmp_path / "authority.db")
    else:
        from memweave.storage.qdrant_store import QdrantVectorStore
        index = QdrantVectorStore(tmp_path / "local")
    try:
        yield index
    finally:
        index.close()


def test_visibility_native_top_k(store):
    others = [S.model_copy(update={field: getattr(S, field) + "x"}) for field in
              ("tenant_id", "user_id", "project_id", "task_id", "session_id")]
    outside = [obj("memory", scope, v) for idx, scope in enumerate(others) for v in
               (["user", "task", "session"] if idx < 2 else ["task", "session"] if idx < 4 else ["session"])]
    expected = [obj("memory", others[2], "user"), obj("memory", others[4]), obj("memory", S, "session")]
    entries = [(item, Q) for item in outside] + [(item, [1., float(i+1), 0.]) for i, item in enumerate(expected)]
    assert store.rebuild(entries, 3) == len(entries)
    hits = store.search(S, Q, 3)
    assert [h.memory_id for h in hits] == [m.memory_id for m in expected]
    assert all(h.version == 3 for h in hits)
    store.upsert(expected[-1].model_copy(update={"version": 4}), Q)
    assert store.search(S, Q, 1)[0].version == 4
    assert store.rebuild([], 3) == 0 and store.search(S, Q, 4) == []


@pytest.mark.parametrize("kind", ["turn", "episode", "scene"])
def test_task_collections(store, kind):
    allowed = obj(kind, S.model_copy(update={"session_id": "other"}))
    key = getattr(allowed, kind + "_id")
    outside = [obj(kind, S.model_copy(update={field: getattr(S, field) + "X"}))
               for field in ("tenant_id", "user_id", "project_id", "task_id")]
    put = getattr(store, f"upsert_{kind}s")
    get = getattr(store, f"get_{kind}_vectors")
    search = getattr(store, f"search_{kind}s")
    has = getattr(store, f"has_{kind}_vectors")
    rebuild = getattr(store, f"rebuild_{kind}s")
    assert put([(x, Q) for x in outside] + [(allowed, [0., 1., 0.])]) == 5
    assert has(S) and has()
    assert [getattr(x, kind + "_id") for x in search(S, Q, 1)] == [key]
    other = S.model_copy(update={"user_id": "other"})
    assert not get(other, [key]) and not has(other)
    put([(allowed, Q)])
    assert get(S, [key])[key] == pytest.approx(Q)
    if kind != "turn":
        delete = getattr(store, f"delete_{kind}s")
        delete(other, [key])
        assert has(S)
        delete(S, [key])
        assert not has(S)
    with pytest.raises(ValueError):
        rebuild([(allowed, Q), (outside[0], [float("nan"), 1., 0.])], 3)
    assert has()
    assert rebuild([], 3) == 0 and not has()


def test_sqlite_model_lock_atomicity_and_extension(tmp_path):
    pytest.importorskip("sqlite_vec")
    import sqlite3
    path = tmp_path / "a.db"
    t = obj("turn")
    m = obj("memory")
    store = SQLiteVecStore(path, 3, fingerprint="model1")
    try:
        with pytest.raises(sqlite3.OperationalError, match="not authorized"):
            store._db.execute("SELECT load_extension('untrusted')")
        store.upsert_turn(t, Q)
        store.upsert(m, Q)
        with pytest.raises(ValueError):
            store.rebuild_turns([(t, [1., 2.])], 3)
        assert store.get_turn_vectors(S, [t.turn_id])[t.turn_id] == Q
        other = S.model_copy(update={"task_id": "hidden"})
        store.delete_turns(other, [t.turn_id])
        store.delete_memories(other, [m.memory_id])
        assert store.has_turn_vectors() and store.has_memory_vectors()
        store.delete_turns(S, [t.turn_id])
        store.delete_memories(S, [m.memory_id])
        assert not store.has_memory_vectors() and not store.has_turn_vectors()
    finally:
        store.close()
    for dim, tag in ((3, "model2"), (4, "model1")):
        with pytest.raises(ValueError, match="fingerprint"):
            SQLiteVecStore(path, dim, fingerprint=tag)
    assert not list(tmp_path.rglob("*.lock"))
