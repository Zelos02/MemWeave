"""Opt-in provider storage, independent local selection, offline pair scoring."""
import asyncio
import builtins
import json
import os
import sqlite3
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from memweave.api.app import create_app
from memweave.api.mcp_server import IngestArguments, RecallContextArguments, TurnSearchArguments, ToolError
from memweave.config import Provider, Settings
from memweave.core.local_fusion import LocalFusion, split_channels
from memweave.local_rerank import DEFAULT_MODEL, WEIGHTS, LocalONNXReranker
from memweave.schemas import Evidence
from memweave.storage.sqlite_vec_store import SQLiteVecStore

SCOPE = dict(tenant_id="tenant", project_id="project", user_id="alice", task_id="jobs", session_id="day", agent_id="codex")


def test_modes_are_explicit(monkeypatch, tmp_path):
    for mode in ("fake", "openai"):
        assert Settings(mode=mode).vector_backend == "qdrant"
        with pytest.raises(ValueError, match="requires SQLite"):
            Settings(mode=mode, vector_backend="sqlite_vec", postgres_dsn="unused")
        assert Settings(mode=mode, vector_backend="pgvector", postgres_dsn="unused").vector_backend == "pgvector"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    monkeypatch.setenv("MEMWEAVE_LOCAL_RERANK", "1")
    assert not Settings.from_env().local_rerank
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED", "true")
    cfg = Settings.from_env()
    assert cfg.local_rerank and cfg.local_calibrated and cfg.local_rerank_model == DEFAULT_MODEL
    with pytest.raises(ValueError, match="calibration"):
        replace(cfg, local_embed_model="elsewhere")
    monkeypatch.setenv("MEMWEAVE_MODE", "openai")
    monkeypatch.setenv("MEMWEAVE_VECTOR_BACKEND", "sqlite_vec")
    assert Settings.from_env().vector_backend == "sqlite_vec" and not Settings.from_env().local_rerank


@pytest.mark.parametrize("mode", ["fake", "openai"])
def test_provider_missing_wheel(monkeypatch, tmp_path, mode):
    original = builtins.__import__

    def block(name, *a, **kw):
        if name == "sqlite_vec":
            raise ModuleNotFoundError(name)
        return original(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", block)
    cfg = provider_config(mode, tmp_path)

    async def run():
        app = create_app(cfg, start_worker=False)
        with pytest.raises(RuntimeError, match=r"^Install memweave-ai\[sqlite-vec\] or memweave-ai\[local-embed\] "):
            async with app.router.lifespan_context(app):
                pytest.fail("Unexpected startup")

    asyncio.run(run())


def provider_config(mode, root):
    route = Provider("https://mock.invalid/v1", "mock", "model")
    return Settings(mode=mode, vector_backend="sqlite_vec", sqlite_path=root / "index.db",
                    qdrant_path=root / "qdrant", embedding=route, chat=route, consolidation=route,
                    auto_consolidate=False)


@pytest.mark.parametrize("mode", ["fake", "openai"])
def test_provider_ingest_restart_and_rollback(tmp_path, mode, monkeypatch):
    pytest.importorskip("sqlite_vec")
    cfg = provider_config(mode, tmp_path)
    size = [5]

    def respond(req):
        assert req.url.path == "/v1/embeddings"
        texts = json.loads(req.content)["input"]
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [1.] * size[0]} for i in range(len(texts))
        ]})

    def make(settings=cfg):
        return create_app(settings, start_worker=False, provider_transport=httpx.MockTransport(respond))

    async def run():
        app = make()
        async with app.router.lifespan_context(app):
            memory, tools = app.state.memory, app.state.mcp.memory_tools
            vectors = memory.vectors
            assert isinstance(vectors, SQLiteVecStore) and vectors.path == memory.repo.path

            async def put(text, expected):
                await tools.ingest(IngestArguments(**SCOPE, slot_key="map", content=text, expected_version=expected))

            original = vectors._put

            def interrupt(db, kind, *args, **kwargs):
                if kind == "memory":
                    assert db.execute("SELECT count(*) FROM mw_vec_turn_rowids").fetchone()[0] == 1
                    raise sqlite3.OperationalError("simulated")
                return original(db, kind, *args, **kwargs)

            with monkeypatch.context() as mp:
                mp.setattr(vectors, "_put", interrupt)
                with pytest.raises(sqlite3.OperationalError, match="simulated"):
                    await put("rollback", 0)
            with memory.repo._connection() as db:
                for table in ("turns", "turns_fts", "turns_stem_fts", "memories", "memory_audit_logs"):
                    assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
            assert not vectors.has_turn_vectors()
            assert vectors.dimension == (64 if mode == "fake" else None)
            await put("map cabinet", 0)
            assert vectors.dimension == (64 if mode == "fake" else 5)
            scope = TurnSearchArguments(**SCOPE, query="cabinet").scope()
            query, = await memory.embedding.embed(["cabinet"])
            assert len(vectors.search(scope, query, 10)) == len(vectors.search_turns(scope, query, 10)) == 1
            assert not vectors.search(scope.model_copy(update={"task_id": "other"}), query, 10)
            with pytest.raises(ValueError, match="dimension"):
                vectors.search(scope, [1.], 10)
            if mode == "openai":
                size[0] = 7
                with pytest.raises(ValueError, match="dimension"):
                    await put("incompatible size", 1)
                size[0] = 5
                assert len(memory.repo.iter_turns()) == 1
            with pytest.raises(ToolError):
                await put("outdated", 0)
            assert len(vectors.search_turns(scope, query, 10)) == 1
            old_ids = [m.memory_id for m in vectors.search(scope, query, 10)]

            def fail_rebuild(db, kind, *args, **kwargs):
                if kind == "turn":
                    raise ValueError("second collection")
                return original(db, kind, *args, **kwargs)
            with monkeypatch.context() as mp:
                mp.setattr(vectors, "_put", fail_rebuild)
                with pytest.raises(ValueError, match="second collection"):
                    await memory.rebuild_vector_index()
            assert [m.memory_id for m in vectors.search(scope, query, 10)] == old_ids
        app = make()
        async with app.router.lifespan_context(app):
            assert await app.state.memory.rebuild_vector_index() == 1
            out = await app.state.mcp.memory_tools.recall_context(RecallContextArguments(**SCOPE, query="map cabinet"))
            assert "cabinet" in out["context_markdown"] and "outdated" not in str(out)
        other = make(replace(cfg, mode="openai" if mode == "fake" else "fake"))
        with pytest.raises(ValueError, match="fingerprint"):
            async with other.router.lifespan_context(other):
                pass
        assert not cfg.qdrant_path.exists() and not list(tmp_path.rglob("*.lock"))

    asyncio.run(run())


def item(text, score=None, rank=None):
    return Evidence(kind="turn", layer="L3", turn_id=text, content=text,
                    dense_score=score, dense_rank=1 if score else None,
                    fts_rank=rank, fts_rrf=1 / (60 + rank) if rank else None)


def test_distribution_gate_anchor_protection_and_limits():
    assert not split_channels([item("solo", .88)])[1]
    lex, add = split_channels([item("lex", .88, 1), item("supp", .87), item("edge", .841),
                               item("low", .82), item("low2", .81), item("low3", .79)])
    assert lex[0].rrf_score == 1 / 61 and lex[0].dense_rank is None
    assert [x.content for x in add] == ["supp"]
    _, add = split_channels([item(str(i), .91) for i in range(8)])
    for k in range(6):
        anchors = [item(str(i + 10)) for i in range(k)]
        got = asyncio.run(LocalFusion().select("sample", anchors, add, capacity=4, pool=8))
        assert got[:k] == anchors and len(got[k:]) == min(2 if k <= 1 else 1, max(0, 4 - k))


@pytest.mark.parametrize(("query", "n"), [("梅良的计划", 2), ("梅良和宋齐的计划", 3), ("转述梅良的计划", 3)])
def test_speaker_clues_only_when_unambiguous(query, n):
    rows = [item("梅良：周五"), item("宋齐：周六"), item("宋齐：转述梅良的安排")]
    result = asyncio.run(LocalFusion().select(query, rows, [], capacity=4, pool=8))
    assert len(result) == n and rows[-1] in result


@pytest.mark.parametrize("pool", [8, 12])
def test_one_bounded_batch_anchor_cutoff_stable_order(pool):
    class Stub:
        calls = 0

        async def rerank(self, query, documents):
            self.calls += 1
            assert len(documents) == pool
            return [.15, .149, .2, .8, .8] + [0.] * (pool - 5)

    ranker = Stub()
    rows = [item(str(i)) for i in range(19)]
    got = asyncio.run(LocalFusion(ranker).select("test", rows, [], capacity=4, pool=pool))
    assert ranker.calls == 1 and [x.content for x in got] == ["0", "3", "4", "2"]


def test_pair_cache_and_real_cpu(tmp_path):
    pytest.importorskip("sqlite_vec")
    pytest.importorskip("onnxruntime")
    with pytest.raises(FileNotFoundError, match="No download"):
        LocalONNXReranker(cache_dir=tmp_path, offline=False)
    folder = tmp_path / DEFAULT_MODEL
    folder.mkdir(parents=True)
    (folder / WEIGHTS).write_bytes(b"bad")
    with pytest.raises(ValueError, match="SHA-256"):
        LocalONNXReranker(cache_dir=tmp_path)
    with pytest.raises(ValueError, match="model ID"):
        LocalONNXReranker("../other", tmp_path)
    if not (cache := os.getenv("MEMWEAVE_TEST_RERANK_CACHE")):
        pytest.skip("No verification cache")
    ranker = LocalONNXReranker(cache_dir=cache)
    assert ranker.runtime[0].get_providers() == ["CPUExecutionProvider"]
    docs = ["Fog blocks light.", "栈内存需要释放。" * 100, "report.csv"]
    values = asyncio.run(ranker.rerank("释放内存", docs))
    assert len(values) == 3 and all(0 <= s <= 1 for s in values)
    with pytest.raises(ValueError, match="12"):
        ranker.score("too many", docs * 5)


@pytest.mark.parametrize("rerank", [False, True])
def test_authorized_input_only_and_literal_bypass(tmp_path, rerank, monkeypatch):
    pytest.importorskip("sqlite_vec")
    if not (cache := os.getenv("MEMWEAVE_TEST_RERANK_CACHE")):
        pytest.skip("No verification cache")
    cfg = Settings(mode="local", sqlite_path=tmp_path / "authority.db", local_embed=True, local_embed_strict=True,
                   local_embed_cache_dir=Path(cache), local_calibrated=True, local_rerank=rerank,
                   local_rerank_cache_dir=Path(cache))

    async def run():
        app = create_app(cfg)
        async with app.router.lifespan_context(app):
            m, tools = app.state.memory, app.state.mcp.memory_tools
            calls = []
            assert m.reranker is None
            if rerank:
                async def record(query, docs):
                    calls.append(docs)
                    return [.9] * len(docs)
                monkeypatch.setattr(m.fusion.reranker, "rerank", record)

            async def put(text, version, scope=SCOPE):
                await tools.ingest(IngestArguments(**scope, content=text, slot_key="room", expected_version=version))

            await put("winter shed open_cabinet", 0)
            stamp = m.repo.iter_turns()[0].created_at
            await put("summer shed open_cabinet", 1)
            await put("secret shed", 0, dict(SCOPE, tenant_id="hidden"))
            with pytest.raises(ToolError):
                await put("stale shed", 0)
            await m.rebuild_vector_index()
            for options, expected, wrong in [({}, "summer", "winter"),
                                             (dict(query_mode="as_of", as_of=stamp), "winter", "summer")]:
                calls.clear()
                for query in ("open_cabinet", "shed"):
                    kw = dict(SCOPE, **options, query=query)
                    auto = await tools.search_turns(TurnSearchArguments(**kw))
                    active = await tools.recall_context(RecallContextArguments(**kw))
                    for obj in (auto, active):
                        assert expected in str(obj) and all(t not in str(obj) for t in (wrong, "secret", "stale"))
                    if query == "open_cabinet":
                        assert not calls
                assert len(calls) == (2 if rerank else 0)
                assert all(expected in doc for batch in calls for doc in batch)

    asyncio.run(run())
