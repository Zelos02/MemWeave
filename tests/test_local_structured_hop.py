import asyncio
import importlib
import json
import math
import os
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from memweave.api.app import create_app
from memweave.api.mcp_server import RecallContextArguments, TurnSearchArguments
from memweave.config import Settings
from memweave.core.local_fusion import split_channels
from memweave.core.local_hop import LocalHop
from memweave.core.sufficiency import local_gap
from memweave.local_embed import BGE_MODEL, LocalONNXEmbedding
from memweave.schemas import Evidence, Scope
from memweave.storage.sqlite_vec_store import SQLiteVecStore

SCOPE = dict(user_id="omar", tenant_id="tenant", task_id="library", project_id="p", session_id="capture")


def test_flags_and_structure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    monkeypatch.setenv("CHAT_MODEL", "offline-test")
    assert not Settings.from_env().chat.model
    for key in ("MCP_PAIRED_RENDER", "ADAPTIVE_HOP"):
        monkeypatch.setenv("MEMWEAVE_" + key, "1")
    cfg = Settings.from_env()
    assert cfg.adaptive_hop and cfg.mcp_paired_render and cfg.chat.model == "offline-test"
    assert not cfg.local_embed and not cfg.auto_consolidate
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    hook = importlib.import_module("memory_hooks")
    data = [dict(content="一"*800, turn_id=str(i), turn_seq=i, session_id=s, role="user")
            for i,s in [(5,"e"), (1,"b"), (4,"e"), (2,"b"), (6,"f")]]
    assert [x["source_turn_id"] for x in hook.hook_evidence(data)] == ["5","1","4","2"]
    out = hook.hook_evidence(data, structured=True)
    assert [x["turn_seq"] for x in out] == [4,5,1,2]
    assert all(len(x["excerpt"]) == 760 and len(x) == 5 for x in out)


def test_w1_two_pass_guard_and_authority(tmp_path):
    async def run():
        app = create_app(Settings(mode="local", sqlite_path=tmp_path/"fiction.db", mcp_paired_render=True))
        async with app.router.lifespan_context(app):
            m = app.state.memory
            tools = app.state.mcp.memory_tools
            repo = m.repo
            scope = Scope(**SCOPE)
            old = repo.append_user_turn(scope, "question zebra", 3)
            reply = repo.finish_turn(scope, old, "answer river", 3, enqueue=False)
            tail = repo.append_user_turn(scope, "second anchor", 3)
            other = repo.append_user_turn(scope.model_copy(update={"task_id": "t2"}), "not allowed", 1)

            async def render(pair, selected=None, **kwargs):
                m.search_joint = AsyncMock(return_value=([], selected or [reply,tail], {}, {reply.turn_id:pair}))
                return await tools.recall_context(RecallContextArguments(**SCOPE, query="river", **kwargs))

            packet = await render(old)
            text = packet["context_markdown"]
            assert text.index(old.content) < text.index(reply.content) < text.index(tail.content)
            assert f"[turn:{old.turn_id}]" in text and " #" not in text
            assert (await render(old, [reply,old]))["context_markdown"].count(old.turn_id) == 1
            huge = old.model_copy(update={"content":"long "*500})
            tight = await render(huge, token_budget=200)
            assert "long " not in tight["context_markdown"] and tail.content in tight["context_markdown"]
            assert tight["token_count"] == tools.count(tight["context_markdown"]) <= 200
            assert other.content not in (await render(other))["context_markdown"]
            wrong_session = old.model_copy(update={"session_id":"elsewhere"})
            assert old.content not in (await render(wrong_session))["context_markdown"]
            future = old.model_copy(update={"created_at":tail.created_at})
            past = await render(future, [reply], query_mode="as_of", as_of=reply.created_at)
            assert old.content not in past["context_markdown"]
            repo.inactive_source_turn_ids = lambda scope, ids: {old.turn_id}
            assert old.content not in (await render(old))["context_markdown"]
            assert old.content in (await render(old, [reply], query_mode="as_of", as_of=reply.created_at))["context_markdown"]
    asyncio.run(run())


def test_w3_single_call_no_recursion_scope_inactive_and_timeout(tmp_path):
    async def run():
        app = create_app(Settings(mode="local", sqlite_path=tmp_path/"fiction.db", adaptive_hop=True))
        async with app.router.lifespan_context(app):
            m = app.state.memory
            tools = app.state.mcp.memory_tools
            repo = m.repo
            scope = Scope(**SCOPE)
            good = repo.append_user_turn(scope, "birdhouse zebra", 2)
            bad = repo.append_user_turn(scope.model_copy(update={"project_id":"other"}), "birdhouse leak", 2)
            old = repo.append_user_turn(scope, "birdhouse expired", 2)
            repo.inactive_source_turn_ids = lambda scope, ids: {old.turn_id}
            hop = m.adaptive_hop
            hop.rewrite = AsyncMock(return_value=(json.dumps({"queries":["birdhouse","zebra"]}), 34))
            for handler, arg in [(tools.search_turns, TurnSearchArguments), (tools.recall_context, RecallContextArguments)]:
                hop.rewrite.reset_mock()
                result = await handler(arg(**SCOPE, query="ornithology"))
                assert result["adaptive_hop"]["tokens"] == 34
                assert hop.rewrite.await_count == 1
                ids = [t.turn_id for t in result["turns"]]
                assert ids == [good.turn_id] and bad.turn_id not in ids and old.turn_id not in ids
                await handler(arg(**SCOPE, query="zebra"))
                await handler(arg(**SCOPE, query="ornithology", query_mode="as_of", as_of=good.created_at))
                assert hop.rewrite.await_count == 1
            async def slow(query):
                await asyncio.sleep(.2)
            hop.rewrite = slow
            hop.timeout = .002
            first = await tools.search_turns(TurnSearchArguments(**SCOPE, query="zebra unknown other remote missing"))
            assert [t.turn_id for t in first["turns"]] == [good.turn_id]
            assert first["adaptive_hop"]["triggered"] and first["adaptive_hop"]["queries"] == 0
            hop.rewrite = AsyncMock(return_value=('{"queries":["same","same"]}', 2))
            assert not (await hop.plan("something", "current", None, [], 4))[0]
    asyncio.run(run())
    assert local_gap("when was it?", "current", None, [], 4) is None
    assert local_gap("exact", "current", None, ["exact"], 4) is None
    assert LocalHop.timeout == 3


def test_bge_separate_calibration():
    items = [Evidence(kind="turn", layer="L3", turn_id=str(i), dense_score=s, content="example")
             for i,s in enumerate([.66,.55,.40])]
    assert not split_channels(items)[1]
    assert split_channels(items, bge=True)[1] == items[:1]


@pytest.mark.parametrize("dim", [384,1024])
def test_vec_ddl_contract(dim,tmp_path):
    pytest.importorskip("sqlite_vec")
    path = tmp_path/"dim.db"
    SQLiteVecStore(path,dim,fingerprint="f").close()
    with pytest.raises(ValueError, match="fingerprint"):
        SQLiteVecStore(path,dim,fingerprint="different")
    other = 384 if dim==1024 else 1024
    with pytest.raises(ValueError, match="dimension"):
        SQLiteVecStore(path,other,fingerprint="f")
    with sqlite3.connect(path) as db:
        db.execute("update mw_vec_meta set dim=?", (other,))
    with pytest.raises(ValueError, match="vec0"):
        SQLiteVecStore(path,other,fingerprint="f")


def test_real_bge_cpu():
    pytest.importorskip("sqlite_vec")
    if not (cache := os.getenv("MEMWEAVE_TEST_BGE_CACHE")):
        pytest.skip("Offline BGE cache unavailable")
    model = LocalONNXEmbedding(BGE_MODEL, cache)
    vector = model.encode(["a glass sculpture"])[0]
    assert len(vector)==1024 and math.isclose(math.hypot(*vector),1,rel_tol=1e-5)
    assert not model.e5 and vector == model.encode(["a glass sculpture"], is_query=True)[0]
    assert model.runtime[0].get_providers()==["CPUExecutionProvider"]
