import asyncio
import importlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from memweave.api.app import create_app
from memweave.api.mcp_server import RecallContextArguments, TurnSearchArguments
from memweave.config import Settings
from memweave.core.local_evidence import DATE_HINT, hook_query, record_day
from memweave.core.local_fusion import LocalFusion, split_channels
from memweave.core.local_hop import LocalHop, supplement
from memweave.core.sufficiency import local_gap
from memweave.schemas import Evidence, Scope, Turn

SC = Scope(user_id="u", project_id="lab", task_id="notes", session_id="s")


def ev(i, score=None, rank=None, text=None):
    return Evidence(kind="turn", layer="L3", turn_id=str(i), session_id="s", content=text or str(i),
                    rrf_score=(1/(60+i) if i else 0) + (1/(60+rank) if rank else 0),
                    fts_rank=i or None, fts_rrf=1/(60+i) if i else None, dense_rank=rank,
                    dense_score=score, dense_rrf=1/(60+rank) if rank else None)


def ranked(pool, size=4, query="gardening"):
    strong = set()
    lex, dense = split_channels(pool, v2=True, strong_ids=strong)
    lex.sort(key=lambda x: -x.rrf_score)
    return asyncio.run(LocalFusion(v2=True).select(query, lex, dense, capacity=size, pool=12, strong_ids=strong))


def turn(n, text, session="s"):
    return Turn(**dict(SC.model_dump(exclude={"agent_id"}), session_id=session), turn_id=str(n),
                turn_seq=n, content=text, role="user", token_count=5,
                created_at=datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=n))


@pytest.mark.parametrize("size", [4, 8])
def test_consensus_and_full_pool_guard(size):
    rows = [ev(i) for i in range(1, 10)] + [ev(10, .87, 1)]
    chosen = ranked(rows, size)
    assert len(chosen) == size and chosen[0].fts_rank == 1
    assert chosen[1].dense_rank == 1 and chosen[1].fts_rank == 10
    assert chosen[1].rrf_score == 1/70 + 1/61 and chosen[1].dense_rrf == 1/61
    assert not split_channels(rows)[0][-1].dense_rank
    rows = [ev(i, .77, i+1) for i in range(1, 12)]
    for score in [.70, .85, .899]:
        assert all(x.fts_rank for x in ranked(rows + [ev(0, score, 1)], size))
    chosen = ranked(rows + [ev(0, .94, 1)], size)
    assert [v.fts_rank for v in chosen] == [*range(1, size), None]
    assert all(x.fts_rank for x in ranked([ev(i, .93, i+1) for i in range(1, 10)] + [ev(0, .94, 1)], size))


def test_dedup_and_original_speaker():
    rows = [ev(1, text="Ken: pine"), ev(2, text="Ken:  pine"), ev(3, text="Sam: oak")]
    rows.append(ev(4, text="Ken: pine").model_copy(update={"session_id": "elsewhere"}))
    assert [x.turn_id for x in ranked(rows, query="Ken tree")] == ["1", "4"]
    assert len(ranked(rows, query="Ken and Sam")) == 3
    assert not LocalFusion(v2=True, bge=True).v2


def test_settings_opt_in(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for k in ["LOCAL_FUSION_V2", "EVIDENCE_DATES", "QUERY_HEAD_TAIL"]:
        monkeypatch.setenv("MEMWEAVE_"+k, "1")
    for mode in ["fake", "openai", "local"]:
        monkeypatch.setenv("MEMWEAVE_MODE", mode)
        monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED", "1")
        s = Settings.from_env()
        assert (s.local_fusion_v2, s.evidence_dates, s.query_head_tail) == (mode == "local",)*3
        assert s.local_calibrated == (mode == "local")
        assert not s.adaptive_hop


def test_coverage_rewrite_one_replacement_and_no_visibility_bypass():
    first = [turn(i, word) for i, word in enumerate(("mint", "amber", "extra", "empty"), 1)]
    cross = turn(6, "mint amber fennel").model_copy(update={"task_id": "private"})
    extra = turn(7, "amber fennel sage", "other")
    pool = [[cross, first[0], extra, turn(8, "mint sage")]]
    assert supplement(first, pool, 4, SC) == first
    assert supplement(first, pool, 4, SC, query="mint amber fennel sage") == first[:3]+[extra]
    assert supplement(first, [[cross]], 4, SC, query="fennel") == first


def test_coverage_not_capacity():
    full = ["plant seed"] * 4
    assert local_gap("when did I plant basil?", "current", None, full, 4, v2=True)
    assert local_gap("how many plant seeds?", "current", None, ["plant seeds"]*4, 4,
                     v2=True, sessions=["s"]*4) == "incomplete"
    assert not local_gap("how many plant seeds?", "current", None, ["plant seeds"]*4, 4,
                         v2=True, sessions=["s", "other"]*2)
    assert not local_gap("plant seed", "current", None, full, 4, v2=True)
    assert not local_gap("plant seed", "history", None, [], 4, v2=True)
    assert not local_gap("plant seed", "as_of", datetime.now(UTC), [], 4, v2=True)
    assert local_gap("plum apple pear", "current", None, full, 4, v2=True) == "weak"


@pytest.mark.parametrize("query", ["app_config", "v3.6.2", "src/widget.py", "ERR-523"])
def test_literal_shield(query):
    from memweave.core.local_hybrid import HybridMemory

    assert HybridMemory.local_fusion(None, query) is None
    assert local_gap(query, "current", None, [], 4, v2=True) is None


@pytest.mark.parametrize("query", ["", "  hello   ", "x"*600, "短句", "A"*601,
                                  "例文\n"*250+"最后的问题", "traceback foo.py\n"*75+"fix this error?",
                                  "def f(): pass\n"*75+"为什么会报错？"])
def test_shared_query_boundary(query):
    q = hook_query(query, head_tail=True)
    assert hook_query(query) == query[:600]
    if len(query) <= 600:
        assert q == query
    else:
        assert q == query[:180] + "\n…\n" + query[-417:] and len(q) == 600


def test_date_hook_omits_unknown_and_preserves_body(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    hook = importlib.import_module("memory_hooks")
    rows = [turn(n, "字"*840).model_dump(mode="json") for n in [2, 1, 3, 4, 5]]
    rows[2].pop("created_at")
    rows[3]["created_at"] = "invalid"
    out = hook.hook_evidence(rows, structured=True, dates=True)
    assert len(out) == 4 and all(len(x["excerpt"]) == 760 for x in out)
    assert out[0]["date"] == "2025-01-02" and out[1]["date"] == "2025-01-03"
    assert "date" not in out[2] and "date" not in out[3] and not record_day(None)
    assert DATE_HINT in str(hook.evidence_context(out))
    assert DATE_HINT not in str(hook.evidence_context(out[:1]))
    assert "date" not in hook.hook_evidence(rows, structured=True)[0]


def test_mcp_day_pair_budget_and_asof(tmp_path):
    async def run():
        app = create_app(Settings(mode="local", sqlite_path=tmp_path/"scope.db", mcp_paired_render=True,
                                  evidence_dates=True, query_head_tail=True, adaptive_hop=True, local_fusion_v2=True))
        async with app.router.lifespan_context(app):
            tools, m = app.state.mcp.memory_tools, app.state.memory
            assert m.adaptive_hop.v2
            early = turn(1, "the red gate")
            late = turn(2, "the blue gate").model_copy(update={"role": "assistant"})
            async def display(selected, link, **kw):
                m.search_joint = AsyncMock(return_value=([], [selected], {}, {selected.turn_id: link}))
                m.adaptive_hop.rewrite = AsyncMock(return_value=("{}", 1))
                r = await tools.recall_context(RecallContextArguments(**SC.model_dump(), query="gate", **kw))
                assert tools.count(r["context_markdown"]) == r["token_count"] <= r["token_budget"]
                return r["context_markdown"]
            md = await display(late, early)
            assert DATE_HINT in md and md.index("2025-01-02") < md.index("2025-01-03")
            assert "gate [turn:1]" in md and "gate [turn:2]" in md
            md = await display(early, late, query_mode="as_of", as_of=early.created_at)
            assert "blue" not in md and "2025-01-03" not in md and DATE_HINT not in md
            md = await display(early.model_copy(update={"content": "apple "*900}), late, token_budget=200)
            assert "[turn:1]" in md and "2025-01-02" in md and "blue" not in md
            tools._first_turns = AsyncMock(return_value=[early]*4)
            q = "x"*700 + " final intent"
            await tools.search_turns(TurnSearchArguments(**SC.model_dump(), query=q))
            assert tools._first_turns.await_args.args[1].query == hook_query(q, head_tail=True)
    asyncio.run(run())


def test_query_only_single_round():
    hop = LocalHop(None, v2=True)
    hop.rewrite = AsyncMock(return_value=('{"queries":["amber flowers","bloom time"]}', 15))
    q = "when did amber flowers bloom?"
    rows = [turn(n, "unrelated wine") for n in range(4)]
    out, status = asyncio.run(hop.plan(q, "current", None, rows, 4))
    assert status["triggered"] and len(out) == 2
    hop.rewrite.assert_awaited_once_with(q)
