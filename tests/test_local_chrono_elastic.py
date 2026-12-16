import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from memweave.config import Provider, Settings
from memweave.core.local_evidence import CHRONO_HINT, chronological_key
from memweave.core.local_fusion import diverse_anchors
from memweave.core.local_listwise import LocalListwise, Option, build_pool, parse_selection
from memweave.core.local_memory import LocalMemory
from memweave.core.paired_render import protected_section
from memweave.schemas import Evidence, Scope, Turn

SCOPE = Scope(user_id="a", project_id="p", task_id="work", session_id="s")


def row(i, text="word", **kw):
    v = dict(SCOPE.model_dump(exclude={"agent_id"}), turn_id=f"t{i}", turn_seq=i,
             created_at=datetime(2023, 1, 1, tzinfo=UTC)+timedelta(hours=i), content=text,
             role="user", token_count=1)
    return Turn(**(v | kw))


def evidence(i):
    return Evidence(kind="turn", layer="L3", turn_id=f"t{i}", content=f"evidence {i}", session_id="s",
                    fts_rank=i, fts_rrf=1/(60+i), rrf_score=1/(60+i))


def test_cap_and_order():
    rows = [row(i, session_id=s) for i, s in enumerate(["x","x","x","y","y","z"], 1)]
    assert [t.turn_seq for t in diverse_anchors("word", rows, 2)] == [1,2,4,5,6,3]
    assert chronological_key(None, 2) < chronological_key("2020-01-01", 1)
    assert chronological_key("2025-04-02T04:00:00+08:00", 2) < chronological_key("2025-04-02T01:00:00Z", 1)


def test_elastic_preserves_all_and_rank():
    a, b = row(1, "apple"*300), row(2, "orange"*350, role="assistant")
    early = row(3,"hello",created_at=a.created_at-timedelta(days=1))
    items = [(b,[b,a]), (early,[early])]
    def render(size, **kw):
        text, kept = protected_section([], [], items, "word", size, len, dates=True, **kw)
        assert kept == [0,1] and len(text)<=size and text.count("[turn:")==3
        return text
    first=render(1900,elastic=False)
    assert b.content not in first and a.content not in first
    expanded=render(2800)
    assert len(expanded)>len(first) and "orange"*200 in expanded
    full=render(4500,chrono_order=True)
    assert a.content in full and b.content in full and full.count(CHRONO_HINT)==1
    assert full.index("step 3]")<full.index("step 1]")<full.index("step 2]")
    assert " step 2][assistant]" in full and "[turn:t2]" in full
    assert len(render(900,elastic=False)) <= len(render(900)) <= 900


def test_sequence_without_dates():
    a,b=row(1),row(2,role="assistant")
    t,_=protected_section([],[],[(b,[b,a])],"word",1500,len,chrono_order=True)
    assert t.count(CHRONO_HINT)==1 and "date=" not in t
    assert t.index("[step 1]")<t.index("[step 2]")
    one,_=protected_section([],[],[(a,[a])],"word",500,len,chrono_order=True)
    assert CHRONO_HINT not in one and "[step 1]" in one


@pytest.mark.parametrize("raw,invalid", [
    ('{"selected":[-4,1,0,1,2,31]}',[-4,0,31]),('{"selected":[1,2,2,1]}',[]),
])
def test_filter_indices(raw, invalid):
    info={}
    assert parse_selection(raw,30,2,trace=info)==[1,2]
    assert info["raw_invalid_indices"]==invalid and info["raw_invalid_count"]==len(invalid)
    with pytest.raises(ValueError):
        parse_selection('{"selected":[33,true]}',30,2)
    with pytest.raises(ValueError):
        parse_selection('{"selected":[-1,31]}',30,2,trace=info)
    assert info["raw_invalid_count"]==2


def test_fill_priority_and_wide_excerpt():
    selector=LocalListwise(Provider(model="stub"))
    selector.complete=AsyncMock(return_value=('{"selected":[31,5]}',{}))
    lex=[Option(evidence(i),row(i,"z"*801)) for i in range(1,40)]
    pool=build_pool(lex,[],size=50)
    assert len(pool)==30 and len(build_pool(lex,[],20))==20
    info={}
    result=asyncio.run(selector.select("word",pool,4,["t1","t3","t2","t4"],info))
    assert [x.turn.turn_id for x in result]==["t5","t1","t3","t2"]
    assert result.priority_count==info["priority_count"]==1
    assert info["filled_count"]==3 and info["raw_invalid_indices"]==[31]
    data=json.loads(selector.complete.await_args.args[0]["messages"][-1]["content"])
    assert len(data["items"])==30 and data["items"][0]=="[1] [user] "+"z"*180
    assert len(pool[0].excerpt(1,"word",False))==len("[1] [user] ")+240


def test_user_first_bidirectional_and_authority():
    mem=LocalMemory(Mock())
    mem.listwise=LocalListwise(Provider(model="stub"),dates=True)
    mem.listwise.complete=AsyncMock(return_value=('{"selected":[1]}',{}))
    user=row(1,"user fact "+"x"*150)
    assistant=row(2,"answer "+"y"*300,role="assistant")
    mem.repo.inactive_source_turn_ids.return_value=set()
    mem.repo.get_adjacent_turns.return_value={"t1":[assistant]}
    def choose(rows, pairs, at=None):
        ranks=[evidence(t.turn_seq) for t in rows]
        return asyncio.run(mem.select_turns(SCOPE,"answer",ranks,{t.turn_id:t for t in rows},ranks,8,{},as_of=at,pairs=pairs))
    result=choose([user,assistant],{"t2":user})
    assert len(result)==1 and result[0].neighbor==assistant
    assert result[0].identifiers=={"t1","t2"}
    for x in (result[0],choose([assistant],{"t2":user})[0]):
        text=x.excerpt(1,"word",True,wide=True)
        assert text.index("[user]")<text.index("[assistant]") and len(text)<=240
    assert choose([user],{})[0].neighbor==assistant
    assert choose([user],{},user.created_at)[0].neighbor is None
    mem.repo.inactive_source_turn_ids.return_value={"t2"}
    assert choose([user],{})[0].neighbor is None
    mem.repo.inactive_source_turn_ids.return_value=set()
    mem.repo.get_adjacent_turns.return_value={"t1":[assistant.model_copy(update={"session_id":"else"})]}
    assert choose([user],{})[0].neighbor is None


def test_hook_time_sort_and_effective_signature(monkeypatch,tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"integrations/codex"))
    from launcher import _retrieval
    from memory_hooks import hook_evidence,evidence_context
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_MODE","local")
    assert not Settings.from_env().chrono_order
    monkeypatch.setenv("MEMWEAVE_CHRONO_ORDER","1")
    assert Settings.from_env().chrono_order
    cfg={"MEMWEAVE_MODE":"local","MEMWEAVE_LOCAL_LISTWISE":"1"}
    assert _retrieval(cfg)!=_retrieval({**cfg,"MEMWEAVE_CHRONO_ORDER":"1"})
    assert _retrieval(cfg)!=_retrieval({**cfg,"MEMWEAVE_LISTWISE_POOL":"20"})
    data=[row(1,session_id="a"),row(3,session_id="b"),row(2,session_id="b")]
    data[0].created_at=data[2].created_at+timedelta(days=1)
    turns=[r.model_dump(mode="json") for r in data]
    old=hook_evidence(turns,structured=True)
    assert [t["turn_seq"] for t in old]==[1,2,3]
    new=hook_evidence(turns,structured=True,chrono_order=True)
    assert [t["turn_seq"] for t in new]==[2,3,1]
    assert CHRONO_HINT in str(evidence_context(new,chrono_order=True))
