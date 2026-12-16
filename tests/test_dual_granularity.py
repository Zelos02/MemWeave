import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from memweave.api.mcp_server import MemoryTools, RecallContextArguments, TurnSearchArguments
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.dual_recall import HOOK_PREFIX, compact, layers
from memweave.core.local_memory import LocalMemory
from memweave.core.local_observer import LocalObserver
from memweave.core.paired_render import protected_section, sequence_tag
from memweave.schemas import Scope
from memweave.storage.sqlite_store import SQLiteRepository

SCOPE = Scope(user_id="winter", project_id="marble", task_id="work", session_id="a")
CONFIG = Settings(mode="local", dual_granularity=True, observer_consolidate=True, evidence_dates=True)


@pytest.fixture(params=["sqlite", "pg16"])
def repo(request, tmp_path):
    if request.param == "sqlite":
        store = SQLiteRepository(tmp_path / "dual.sqlite3")
        store.initialize()
        try:
            yield store
        finally:
            store.close()
        return
    if not (dsn := os.getenv("MEMWEAVE_TEST_PG_DSN")):
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql

    from memweave.storage.pg_store import PostgresRepository

    name = "mw_dual_" + uuid4().hex
    store = PostgresRepository(dsn, schema=name)
    try:
        store.initialize()
        yield store
    finally:
        store.close()
        with psycopg.connect(dsn) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))


def reply(content, op="ADD", ref="T1", refs=None):
    return json.dumps({
        "scene": {"title": "marble colors", "points": [{"text": content, "turn_refs": refs or [ref]}]},
        "facts": [{"slot_key": "marble:color", "op": op, "content": content, "memory_type": "fact",
                   "turn_ref": ref}],
    }), {}


def run(coro):
    return asyncio.run(coro)


def query(repo, at=None, project=None):
    memory = LocalMemory(repo, CONFIG)
    tools = MemoryTools(memory, TokenCounter(offline_only=True))
    kw = SCOPE.model_dump() | dict(query="marble color", query_mode="as_of" if at else "current", as_of=at)
    if project:
        kw.update(project_id=project)
    mcp = run(tools.recall_context(RecallContextArguments(**kw)))
    auto = run(tools.search_turns(TurnSearchArguments(**kw)))
    return mcp, auto


def test_versions_snapshots_and_watermark(repo):
    complete = AsyncMock(side_effect=[reply("marble color indigo"), reply("marble color red", "UPDATE"),
                                      reply("marble color withdrawn", "RETRACT")])
    observer = LocalObserver(repo, CONFIG, complete=complete)
    first = repo.append_user_turn(SCOPE, "marble color indigo", 4)
    assert run(observer.consolidate(SCOPE))["ADD"] == 1
    second = repo.append_user_turn(SCOPE, "marble color red", 4)
    assert run(observer.consolidate(SCOPE))["UPDATE"] == 1
    payload = json.loads(complete.await_args.args[0]["messages"][1]["content"])
    assert payload["active_slots"] == ["marble:color: marble color indigo"]
    assert run(observer.consolidate(SCOPE, session_id="a")) == {}
    assert complete.await_count == 2
    a, b = repo.list_memories(SCOPE, "history")
    assert a.valid_from == first.created_at and a.valid_to == b.valid_from == second.created_at
    assert a.status == "superseded" and a.superseded_by == b.memory_id and b.version == 2
    update = next(log for log in repo.task_history(SCOPE) if log.action == "UPDATE")
    assert (update.old_memory_id, update.target_memory_id) == (a.memory_id, b.memory_id)
    for moment, expected in ((first.created_at, "indigo"), (second.created_at, "red"), (None, "red")):
        mcp, auto = query(repo, moment)
        assert expected in mcp["memories"][0].content and expected in auto["active_facts"][0]["content"]
        if moment == first.created_at:
            assert second.turn_id not in str((mcp, auto)) and "marble color red" not in str((mcp, auto))
        else:
            assert first.turn_id not in str((mcp, auto))
    mcp, auto = query(repo, project="separate")
    assert not mcp["context_markdown"] and not auto["evidence"] and "active_facts" not in auto
    third = repo.append_user_turn(SCOPE, "marble color withdrawn", 4)
    assert run(observer.consolidate(SCOPE))["DELETE"] == 1
    assert not repo.list_memories(SCOPE)
    assert repo.list_memories(SCOPE, "history")[-1].valid_to == third.created_at
    assert repo.list_memories(SCOPE, "as_of", second.created_at)[0].memory_id == b.memory_id
    assert any(log.action == "DELETE" and log.old_memory_id == b.memory_id for log in repo.task_history(SCOPE))


def test_invalid_batch_and_recovery(repo):
    for _ in range(31):
        repo.append_user_turn(SCOPE, "marble color", 4)
    complete = AsyncMock(side_effect=[TimeoutError(), ("{", {}), reply("forged", ref="T0", refs=["T2", "T11"]),
                                      reply("marble color blue")])
    observer = LocalObserver(repo, CONFIG, complete=complete)
    stats = run(observer.consolidate(SCOPE))
    assert stats["transport_failed"] == stats["parse_failed"] == 1 and stats["invalid_refs"] == 2
    assert len(repo.get_session_scenes(SCOPE)) == len(repo.list_memories(SCOPE)) == 1
    assert len(repo.list_task_turns(SCOPE)) == 31 and len(repo.observed_fragments(SCOPE)) == 11
    assert run(LocalObserver(repo, Settings(mode="local"), complete=complete).consolidate(SCOPE))["disabled"]


def test_rollback(repo, monkeypatch):
    repo.append_user_turn(SCOPE, "marble color indigo", 4)
    obs = LocalObserver(repo, CONFIG, complete=AsyncMock(side_effect=[reply("indigo"), reply("red", "UPDATE")]))
    run(obs.consolidate(SCOPE))
    repo.append_user_turn(SCOPE, "marble color red", 4)

    def fail(*args, **kwargs):
        raise RuntimeError("rollback")

    monkeypatch.setattr(repo, "upsert_session_scene", fail)
    with pytest.raises(RuntimeError, match="rollback"):
        run(obs.consolidate(SCOPE))
    assert [(m.content, m.status) for m in repo.list_memories(SCOPE, "history")] == [("indigo", "active")]
    assert len(repo.observed_fragments(SCOPE)) == 1
    assert not any(log.action == "UPDATE" for log in repo.task_history(SCOPE))


def test_budget_and_mixed_time_scene(repo, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from memory_hooks import dual_context

    a = repo.append_user_turn(SCOPE, "marble color " + "点呀" * 500, 500)
    b = repo.append_user_turn(SCOPE, "marble color " + "细节" * 500, 500)
    empty, _ = query(repo)
    assert empty["token_budget"] == 1800 and not any(empty["layer_tokens"].values())
    obs = LocalObserver(repo, CONFIG, complete=AsyncMock(return_value=reply("marble color", refs=["T1", "T2"])))
    run(obs.consolidate(SCOPE))
    memory = LocalMemory(repo, CONFIG)
    assert not run(layers(memory, SCOPE, "marble", a.created_at))[1]
    assert run(layers(memory, SCOPE, "marble", b.created_at))[1]
    mcp, auto = query(repo)
    assert mcp["scenes"] and mcp["memories"] and mcp["turns"]
    assert 0 < mcp["layer_tokens"]["Active State"] <= 400
    assert 0 < mcp["layer_tokens"]["Observations"] <= 550
    count = TokenCounter(offline_only=True)
    assert count(mcp["context_markdown"]) == mcp["token_count"] <= 1800
    hook = dual_context(auto)["hookSpecificOutput"]["additionalContext"]
    assert hook.startswith(HOOK_PREFIX) and count(hook) <= 1250
    for k, cap in (("active_facts", 220), ("observations", 260)):
        assert auto[k] and count(compact({k: auto[k]})) <= cap


def test_priority_and_reverse(repo):
    a = repo.append_user_turn(SCOPE, "x" * 1600, 200)
    b = repo.append_user_turn(SCOPE, "y" * 4000, 200).model_copy(update={"role": "assistant"})
    c = repo.append_user_turn(SCOPE, "z" * 3000, 200)
    args = [(a, [a, b]), (c, [c])]
    ids = set()
    text, kept = protected_section([], [], args, "", 1000, len, priority_count=1,
                                   chrono_order=True, packed_ids=ids)
    assert kept == [0] and ids == {a.turn_id} and "x" * 760 in text
    assert len(text) <= 1000 and "x" * 800 in text
    assert "[#" not in text and sequence_tag(a, False) == f"[step {a.turn_seq}]"
    assert f", step {a.turn_seq}]" in sequence_tag(a, True)


def test_atomic_observer_vectors(repo):
    if isinstance(repo, SQLiteRepository):
        pytest.importorskip("sqlite_vec")
        from memweave.storage.sqlite_vec_store import SQLiteVecStore

        vectors = SQLiteVecStore(repo.path, dimension=3)
    else:
        from memweave.storage.pg_store import PgVectorStore

        vectors = PgVectorStore(repo)

    class Encoder:
        @staticmethod
        def encode(texts):
            return [[1., 0., 0.] for _ in texts]

    try:
        repo.append_user_turn(SCOPE, "marble color indigo", 3)
        observer = LocalObserver(repo, CONFIG, vectors=vectors, encoder=Encoder(),
                                 complete=AsyncMock(return_value=reply("marble color indigo")))
        assert run(observer.consolidate(SCOPE))["committed"] == 1
        assert vectors.search(SCOPE, [1., 0., 0.], 2)[0].memory_id == repo.list_memories(SCOPE)[0].memory_id
        assert vectors.search_scenes(SCOPE, [1., 0., 0.], 2)[0].scene_id == repo.get_session_scenes(SCOPE)[0].scene_id
    finally:
        vectors.close()


def test_opt_in_and_signature(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    cfg = {"MEMWEAVE_MODE": "local"}
    for flag in ("MEMWEAVE_DUAL_GRANULARITY", "MEMWEAVE_OBSERVER_CONSOLIDATE"):
        monkeypatch.delenv(flag, raising=False)
    plain = Settings.from_env()
    assert not plain.dual_granularity and not plain.observer_consolidate
    for key in ("MEMWEAVE_DUAL_GRANULARITY", "MEMWEAVE_OBSERVER_CONSOLIDATE"):
        monkeypatch.setenv(key, "1")
        assert _retrieval(cfg) != _retrieval({**cfg, key: "1"})
        for mode in ("openai", "fake"):
            provider = {"MEMWEAVE_MODE": mode, "MEMWEAVE_VECTOR_BACKEND": "sqlite_vec"}
            assert _retrieval(provider) == "sqlite_vec"
            assert _retrieval({**provider, key: "1"}) != _retrieval(provider)
            assert _retrieval({**provider, key: "1"}) != _retrieval({**cfg, key: "1"})
    opts = Settings.from_env()
    assert opts.observer_consolidate and opts.dual_granularity


def test_exact_cost_equivalence(tmp_path):
    repo = SQLiteRepository(tmp_path / "counter.sqlite")
    repo.initialize()
    try:
        turns = [repo.append_user_turn(SCOPE, ("α-42\n- [val] ' \r\n🙂三三x " * 120) + str(j), 300)
                 for j in range(5)]
        counter = TokenCounter(offline_only=True)
        for budget in (200, 900, 1800):
            args = (["## preface\n- [unit] x"], [], [(t, [t]) for t in turns], "val", budget)
            actual = protected_section(*args, counter, priority_count=2, chrono_order=True)
            full = protected_section(*args, lambda s: counter(s), priority_count=2, chrono_order=True)
            assert actual == full
            assert counter("\n\n".join([*args[0], actual[0]])) <= budget
    finally:
        repo.close()


def test_long_turn_idempotent_with_partial_failure(repo):
    turn = repo.append_user_turn(SCOPE, "grain" * 3500, 4500)
    complete = AsyncMock(side_effect=[reply("grain alpha"), TimeoutError(), reply("grain beta"), reply("grain middle")])
    observer = LocalObserver(repo, CONFIG, complete=complete)
    stats = run(observer.consolidate(SCOPE))
    assert stats["windows"] == 3 and stats["committed"] == 2 and stats["transport_failed"] == 1
    assert repo.observed_fragments(SCOPE) == {(turn.turn_seq, 0), (turn.turn_seq, 16000)}
    assert run(observer.consolidate(SCOPE))["windows"] == 1
    assert run(observer.consolidate(SCOPE)) == {}
    assert complete.await_count == 4
    bodies = [json.loads(c.args[0]["messages"][1]["content"]) for c in complete.await_args_list]
    assert [len(b["turns"][0]["content"]) for b in bodies] == [8000, 8000, 1500, 8000]
    assert repo.observed_fragments(SCOPE) == {(turn.turn_seq, i) for i in (0, 8000, 16000)}


def test_provider_service_observer_snapshot(repo, tmp_path):
    from memweave.api.app import create_app

    if isinstance(repo, SQLiteRepository):
        pytest.importorskip("sqlite_vec")
        cfg = Settings(mode="fake", vector_backend="sqlite_vec", sqlite_path=repo.path,
                       dual_granularity=True, observer_consolidate=True, auto_consolidate=False)
    else:
        cfg = Settings(mode="fake", vector_backend="pgvector", postgres_dsn=os.environ["MEMWEAVE_TEST_PG_DSN"],
                       postgres_schema=repo.schema, dual_granularity=True, observer_consolidate=True, auto_consolidate=False)

    async def exercise():
        app = create_app(cfg, start_worker=False)
        async with app.router.lifespan_context(app):
            memory = app.state.memory
            tools = app.state.mcp.memory_tools
            memory.observer.complete = AsyncMock(side_effect=[reply("marble color indigo"), reply("marble color red", "UPDATE")])
            before = memory.repo.append_user_turn(SCOPE, "marble color indigo", 3)
            assert (await memory.observer.consolidate(SCOPE))["ADD"] == 1
            after = memory.repo.append_user_turn(SCOPE, "marble color red", 3)
            assert (await memory.observer.consolidate(SCOPE))["UPDATE"] == 1
            for at, allowed, forbidden in [(before.created_at, before, after), (None, after, before)]:
                kw = SCOPE.model_dump() | dict(query="marble color", query_mode="as_of" if at else "current", as_of=at)
                mcp = await tools.recall_context(RecallContextArguments(**kw))
                auto = await tools.search_turns(TurnSearchArguments(**kw))
                assert mcp["memories"][0].source_turn_id == allowed.turn_id
                assert auto["active_facts"][0]["source_turn_id"] == allowed.turn_id
                assert forbidden.turn_id not in str((mcp, auto))
                assert mcp["token_count"] <= 1800

    run(exercise())
