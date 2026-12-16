import asyncio
import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from memweave.api.mcp_server import MemoryTools, RecallContextArguments, TurnSearchArguments
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter
from memweave.core.dual_recall import layers
from memweave.core.local_listwise import request_body, thinking_params
from memweave.core.local_memory import LocalMemory
from memweave.core.local_observer import LocalObserver, _slots_v2, parse
from memweave.core.local_planner import LocalPlanner
from memweave.core.local_reflector import LocalReflector
from test_dual_granularity import SCOPE, repo, run

CFG = Settings(mode="local", observer_v2=True, reflector_consolidate=True, dual_granularity=True,
               context_budget=4800, hook_token_budget=2400, evidence_dates=True)


def response(x):
    return json.dumps(x), {}


def answer(slot, value):
    return response(dict(scene=dict(title="residence", points=[dict(text=value, turn_refs=["T1"])]),
                         facts=[dict(op="ADD", slot_key=slot, content=value, turn_ref="T1", memory_type="fact")]))


def test_endpoints_and_flags(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval

    for flag in ("CONTEXT_BUDGET", "HOOK_TOKEN_BUDGET", "OBSERVER_V2", "REFLECTOR_CONSOLIDATE", "QUERY_PLANNER"):
        monkeypatch.delenv("MEMWEAVE_" + flag, raising=False)
    default = Settings.from_env()
    assert (default.context_budget, default.hook_token_budget) == (1800, 1250)
    assert not (default.observer_v2 or default.reflector_consolidate or default.query_planner)
    for name, value in zip(("CONTEXT_BUDGET", "HOOK_TOKEN_BUDGET", "OBSERVER_V2", "REFLECTOR_CONSOLIDATE", "QUERY_PLANNER"),
                           ("4800", "2400", "1", "1", "1")):
        cfg = {"MEMWEAVE_MODE": "local"}
        key = "MEMWEAVE_" + name
        assert _retrieval(cfg) != _retrieval({**cfg, key: value})
        monkeypatch.setenv(key, value)
    assert Settings.from_env().observer_v2 and Settings.from_env().context_budget == 4800
    for n in (199, 8001):
        with pytest.raises(ValueError):
            Settings(mode="local", context_budget=n)
    for host in ("https://service.aliyuncs.com/v1", "https://A.ALIYUNCS.COM./v1"):
        assert thinking_params(host) == {"enable_thinking": False}
        assert thinking_params(host, enabled=True) == {"enable_thinking": True}
        body = request_body("model", "q", [], 4, False, base_url=host)
        assert body["enable_thinking"] is False and "thinking" not in body
    for host in ("https://api.deepseek.com", "https://a.aliyuncs.com.example.org", "https://example.org/.aliyuncs.com"):
        assert thinking_params(host) == {"thinking": {"type": "disabled"}}


def seed(repo):
    obs = LocalObserver(repo, CFG, complete=AsyncMock(side_effect=[
        answer("marble:city", "marble residence Venice"), answer("marble:residence", "marble residence Kyoto")]))
    a = repo.append_user_turn(SCOPE, "marble residence Venice", 4)
    assert run(obs.consolidate(SCOPE))["ADD"] == 1
    b = repo.append_user_turn(SCOPE.model_copy(update={"session_id": "b"}), "marble residence Kyoto", 4)
    assert run(obs.consolidate(SCOPE))["ADD"] == 1
    return a, b, repo.list_memories(SCOPE)


def test_reflect_and_revisit(repo, monkeypatch):
    a, b, (old, new) = seed(repo)
    assert not repo.commit_aliases(SCOPE, [(new, old, old.slot_key)])
    assert not repo.commit_aliases(SCOPE.model_copy(update={"project_id": "other"}), [(old, new, old.slot_key)])
    assert not repo.commit_aliases(SCOPE, [(old, new, "unrelated")])
    audit = repo._audit
    monkeypatch.setattr(repo, "_audit", lambda *args: (_ for _ in ()).throw(RuntimeError("rollback")))
    with pytest.raises(RuntimeError):
        repo.commit_aliases(SCOPE, [(old, new, old.slot_key)])
    monkeypatch.setattr(repo, "_audit", audit)
    assert len(repo.list_memories(SCOPE)) == 2
    reply = response(dict(supersede=[
        dict(older="M8", newer="M1", canonical_slot_key=new.slot_key, reason="later_update"),
        dict(older="M1", newer="M2", canonical_slot_key=new.slot_key, reason="later_update")]))
    topics = response(dict(topics=[dict(slug="cities", title="marble", points=[
        dict(text="marble Kyoto", scene_refs=["S1"]), dict(text="invalid", scene_refs=["S42"])])],
        timeline=[dict(text="marble Kyoto", scene_refs=["S1"])]))
    reflect = LocalReflector(repo, CFG, complete=AsyncMock(side_effect=[reply, topics]))
    stats = run(reflect.consolidate(SCOPE))
    assert stats["merged"] == stats["timeline"] == stats["topics"] == stats["invalid_scene_refs"] == 1
    assert stats["rejected_merges"] == 1
    prior = repo.list_memories(SCOPE, "history")[0]
    assert prior.status == "superseded" and prior.superseded_by == new.memory_id and prior.valid_to == b.created_at
    assert any(e.action == "UPDATE" and e.reason.startswith("reflector_merge:") for e in repo.task_history(SCOPE))
    before = repo.list_memories(SCOPE, "as_of", a.created_at)
    assert len(before) == 1 and before[0].valid_to is None and before[0].superseded_by is None
    assert repo.list_memories(SCOPE, "as_of", b.created_at)[0].memory_id == new.memory_id
    memory = LocalMemory(repo, CFG)
    assert not run(layers(memory, SCOPE, "marble", a.created_at))[1]
    topics = [row for row, _ in run(layers(memory, SCOPE, "marble", b.created_at))[1] if row.session_id.startswith("topic:")]
    assert len(topics) == 2 and all(t.source_turn_ids == [b.turn_id] for t in topics)
    assert any(t.session_id.startswith("topic:global_timeline:") for t in topics)


def test_density_and_prior_slots(repo):
    obs = LocalObserver(repo, CFG)
    for n in range(2):
        t = repo.append_user_turn(SCOPE, "marble blue", 3)
        body = dict(scene=dict(title="marble", points=[dict(text="blue", turn_refs=["T1"])] * 7),
                    facts=[dict(op="ADD", slot_key=f"marble:tile{n}-{i}", memory_type="fact",
                                content="blue " + str(i), turn_ref="T1") for i in range(11)])
        body["facts"].append({**body["facts"][0], "turn_ref": "T11"})
        obs.complete = AsyncMock(return_value=response(body))
        st = run(obs.consolidate(SCOPE))
        assert st["ADD"] == 10 and st["invalid_fields"] == 2 and st["invalid_refs"] == 1
    assert len(repo.get_session_scenes(SCOPE)[0].summary_json.points) == 6
    assert len(run(_slots_v2(repo, SCOPE, [(t, 0)]))) == 10
    later = repo.append_user_turn(SCOPE, "marble", 1)
    class Encoder:
        embed_query = AsyncMock(return_value=[1.])
    class Index:
        def search(self, scope, vector, limit):
            self.seen = True
            return repo.list_memories(scope)[::-1]
    index = Index()
    values = run(_slots_v2(repo, SCOPE, [(later, 0)], index, Encoder()))
    assert index.seen and len(values) == 15 and all(" | fact | " in x for x in values)


def test_multiview_and_budget(repo):
    for i in range(14):
        repo.append_user_turn(SCOPE, ("marble tile " if i % 2 else "porcelain kiln ") + str(i) + " 东" * 800, 500)
    cfg = replace(CFG, query_planner=True)
    memory = LocalMemory(repo, cfg)
    question = "marble"
    complete = AsyncMock(return_value=response(dict(intent="temporal", sub_queries=["porcelain", "kiln"])))
    memory.planner.complete = complete
    count = TokenCounter(offline_only=True)
    tools = MemoryTools(memory, count)
    kw = SCOPE.model_dump() | dict(query=question)
    mcp = run(tools.recall_context(RecallContextArguments(**kw)))
    auto = run(tools.search_turns(TurnSearchArguments(**kw)))
    assert all(call.args[0]["messages"][1] == {"role": "user", "content": question} for call in complete.await_args_list)
    assert mcp["planner"]["views"] == auto["planner"]["views"] == 3
    assert 1800 < mcp["token_count"] <= 4800 and mcp["packing"]["available"] == 4800
    assert len(mcp["turns"]) <= 12 and "kiln" in mcp["context_markdown"]
    assert len(auto["evidence"]) == 6
    assert run(tools.recall_context(RecallContextArguments(**kw, token_budget=400)))["token_count"] <= 400
    assert run(LocalPlanner(Provider(), complete=AsyncMock(side_effect=TimeoutError())).plan(question)).fallback
    assert run(LocalPlanner(Provider(), complete=AsyncMock(return_value=response(dict(intent="unknown")))).plan(question)).fallback
