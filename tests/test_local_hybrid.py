"""Offline integration. CPU model checks require an explicitly provisioned verification cache."""
import asyncio
import builtins
import os
from pathlib import Path

import pytest

from memweave.api.app import create_app
from memweave.api.mcp_server import IngestArguments, RecallContextArguments, ToolError, TurnSearchArguments
from memweave.config import Settings
from memweave.local_embed import LocalONNXEmbedding

S = dict(user_id="iris", task_id="field", session_id="one", project_id="trees", agent_id="codex")


def test_flags_and_no_optional_modules(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    monkeypatch.setenv("MEMWEAVE_VECTOR_BACKEND", "sqlite_vec")
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_OFFLINE", "1")
    assert Settings.from_env().local_embed
    monkeypatch.setenv("MEMWEAVE_VECTOR_BACKEND", "qdrant")
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED", "1")
    assert Settings.from_env().vector_backend == "sqlite_vec"
    monkeypatch.setenv("MEMWEAVE_MODE", "fake")
    assert not Settings.from_env().local_embed
    original = builtins.__import__

    def block(name, *args, **kwargs):
        if name in {"sqlite_vec", "onnxruntime", "tokenizers"}:
            raise ModuleNotFoundError(name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block)
    with pytest.raises(RuntimeError, match="local-embed"):
        LocalONNXEmbedding(cache_dir=tmp_path)


def test_offline_missing_or_corrupt(tmp_path):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("sqlite_vec")
    pytest.importorskip("tokenizers")
    from memweave.local_embed import DEFAULT_MODEL, WEIGHTS
    with pytest.raises(FileNotFoundError, match="No download"):
        LocalONNXEmbedding(cache_dir=tmp_path)
    directory = tmp_path / DEFAULT_MODEL
    directory.mkdir(parents=True)
    (directory / WEIGHTS).write_bytes(b"bad")
    with pytest.raises(ValueError, match="SHA-256"):
        LocalONNXEmbedding(cache_dir=tmp_path)
    with pytest.raises(ValueError, match="model ID"):
        LocalONNXEmbedding("../unsafe", cache_dir=tmp_path)


@pytest.fixture
def config(tmp_path):
    pytest.importorskip("sqlite_vec")
    if not (cache := os.getenv("MEMWEAVE_TEST_EMBED_CACHE")):
        pytest.skip("Set MEMWEAVE_TEST_EMBED_CACHE for the real offline E5 tests")
    return Settings(mode="local", local_embed=True, local_embed_cache_dir=Path(cache),
                    local_embed_strict=True, sqlite_path=tmp_path / "authority.db")


def test_cpu_prefix_pooling_singleton(config):
    from math import hypot
    model = LocalONNXEmbedding(cache_dir=config.local_embed_cache_dir)
    other = LocalONNXEmbedding(cache_dir=config.local_embed_cache_dir)
    assert model.runtime[0] is other.runtime[0]
    assert model.runtime[0].get_providers() == ["CPUExecutionProvider"]
    text = "Rotate the shelves."
    q = asyncio.run(model.embed_query(text))
    doc, long = asyncio.run(model.embed_documents([text, "长内容" * 500]))
    assert q != doc
    assert all(len(v) == 384 and hypot(*v) == pytest.approx(1, abs=1e-5) for v in [q, doc, long])


def test_hybrid_real_dual_entry_and_authority(config, monkeypatch):
    async def run():
        app = create_app(config)
        async with app.router.lifespan_context(app):
            memory, tools = app.state.memory, app.state.mcp.memory_tools
            assert app.state.consolidation is app.state.chat is memory.reranker is None
            query = "Where was the luggage stored?"
            old = "At the railway station I left my suitcase inside the locker."
            new = "I stored the suitcase in a locker at the airport."
            scope = dict(S, session_id="two")
            async def put(text, version):
                return await tools.ingest(IngestArguments(**S, slot_key="case", content=text, expected_version=version))

            await put(old, 0)
            first = memory.repo.iter_turns()[0]
            assert memory.vectors.has_turn_vectors() and memory.vectors.has_memory_vectors()
            await put(new, 1)
            with pytest.raises(ToolError):
                await put("The luggage is in a shed.", 1)
            assert len(memory.repo.iter_turns()) == 3
            assert len(memory.vectors.search_turns(TurnSearchArguments(**S, query=query).scope(),
                                                   await memory.embedding.embed_query(query), 20)) == 2
            for args, expected, excluded in [
                ({}, new, old), ({"as_of": first.created_at, "query_mode": "as_of"}, old, new),
            ]:
                reply = await tools.search_turns(TurnSearchArguments(**scope, query=query, limit=20, **args))
                assert [t.content for t in reply["turns"]] == [expected]
                result = await tools.recall_context(RecallContextArguments(
                    **scope, query=query, token_budget=6000, limit=20, **args,
                ))
                assert result["token_count"] <= result["token_budget"] == 1800
                assert expected in result["context_markdown"] and excluded not in str(result)
                assert "shed" not in str(result)
            assert await memory.rebuild_vector_index() > 0
            for key in ("user_id", "tenant_id", "project_id", "task_id"):
                other = dict(scope, **{key: "elsewhere"})
                assert not (await tools.search_turns(TurnSearchArguments(**other, query=query)))["turns"]
                assert not (await tools.recall_context(RecallContextArguments(**other, query=query)))["citations"]
            def fail(*args, **kwargs):
                raise ValueError("derived write failed")
            monkeypatch.setattr(memory.vectors, "write_source", fail)
            with pytest.raises(ValueError, match="derived"):
                await put("airport transaction rollback", 2)
            assert len(memory.repo.iter_turns()) == 3
            monkeypatch.setattr(memory.vectors, "search_turns", fail)
            with pytest.raises(ValueError, match="derived"):
                await tools.search_turns(TurnSearchArguments(**scope, query=query))
            memory.strict = False
            result = await tools.search_turns(TurnSearchArguments(**scope, query="airport"))
            assert result["turns"][0].content == new and memory.hybrid_status == "lexical_on_vector_error"

        base = create_app(Settings(mode="local", sqlite_path=config.sqlite_path))
        async with base.router.lifespan_context(base):
            assert len(base.state.memory.repo.iter_turns()) == 3
        assert not list(config.sqlite_path.parent.rglob("*.lock"))

    asyncio.run(run())
