"""Reliability of opt-in distillation on SQLite and PostgreSQL."""
import json
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from memweave.core.local_observer import LocalObserver, parse
from memweave.core.local_reflector import LocalReflector, _Capsule, _clusters, merge_pairs
from test_cognitive_memory import CFG, answer, response
from test_dual_granularity import SCOPE, query, repo, run


@pytest.mark.parametrize("first", [TimeoutError(), ("{", {"completion_tokens": 2560})])
def test_nested_single_retry_and_strict_sources(repo, first):
    turn = repo.append_user_turn(SCOPE, "marble color blue", 4)
    payload = json.loads(answer("marble:color", "blue")[0])
    fact, = payload.pop("facts")
    payload["scene"]["facts"] = [fact, {**fact, "turn_ref": "T2"}, {**fact, "op": "invent"}]
    complete = AsyncMock(side_effect=[first, response(payload)])
    obs = LocalObserver(repo, CFG, complete=complete)
    st = run(obs.consolidate(SCOPE))
    assert st["nested_facts_recovered"] == st["retried"] == st["committed"] == st["ADD"] == 1
    assert st["invalid_refs"] == st["invalid_fields"] == 1
    a, b = [call.args[0] for call in complete.await_args_list]
    assert a == b and a["max_tokens"] == 2560 and "top level" in a["messages"][0]["content"]
    assert repo.list_memories(SCOPE)[0].source_turn_id == turn.turn_id
    with pytest.raises(ValueError):
        parse(json.dumps(payload), [(turn, 0)], False, Counter())
    for value, expected in [(None, 1), ([], 0)]:
        stats = Counter()
        _, rows = parse(json.dumps(dict(payload, facts=value)), [(turn, 0)], False, stats, v2=True)
        assert len(rows) == stats["nested_facts_recovered"] == expected
    repo.append_user_turn(SCOPE, "marble green", 3)
    obs.complete = AsyncMock(return_value=("{}", {}))
    st = run(obs.consolidate(SCOPE))
    assert obs.complete.await_count == 2 and st["parse_failed"] == st["retried"] == 1
    assert "committed" not in st and len(repo.observed_fragments(SCOPE)) == 1


def test_simultaneous_alias_history(repo):
    a = repo.append_user_turn(SCOPE, "marble color blue", 4)
    with repo._connection(write=True) as conn:
        b = repo._insert_turn(conn, SCOPE, "user", "marble color red", 4, repo._observer_stamp(a.created_at))
    facts = [json.loads(answer("marble:color", "blue")[0])["facts"][0],
             dict(json.loads(answer("marble:hue", "red")[0])["facts"][0], turn_ref="T2")]
    obs = LocalObserver(repo, CFG, complete=AsyncMock(return_value=response(dict(scene={"points": []}, facts=facts))))
    assert run(obs.consolidate(SCOPE))["ADD"] == 2
    old, new = sorted(repo.list_memories(SCOPE), key=lambda m: m.source_turn_seq)
    at = old.valid_from
    assert at == new.valid_from == a.created_at
    proposal = dict(older="M1", newer="M2", reason="later_update", canonical_slot_key=new.slot_key)
    for left, right in [(new, old), (old, new.model_copy(update={"source_turn_seq": old.source_turn_seq})),
                        (old.model_copy(update={"valid_from": at + timedelta(seconds=1)}), new)]:
        assert not merge_pairs([proposal], [left, right], Counter())
        assert not repo.commit_aliases(SCOPE, [(left, right, new.slot_key)])
    assert not repo.commit_aliases(SCOPE.model_copy(update={"task_id": "other"}), [(old, new, old.slot_key)])
    cb = AsyncMock(side_effect=[TimeoutError(), response(dict(supersede=[proposal]))])
    st = run(LocalReflector(repo, CFG, complete=cb).consolidate(SCOPE))
    assert st["merged"] == st["merge_retried"] == 1 and st["merge_requests"] == 2
    assert repo.list_memories(SCOPE) == [new]
    before = at - timedelta(microseconds=1)
    assert not repo.list_memories(SCOPE, "as_of", before)
    assert [x.memory_id for x in repo.list_memories(SCOPE, "as_of", at)] == [new.memory_id]
    prior = next(x for x in repo.list_memories(SCOPE, "history") if x.memory_id == old.memory_id)
    assert prior.valid_to == at and prior.superseded_by == new.memory_id
    mcp, auto = query(repo, before)
    assert not mcp["memories"] and not auto.get("active_facts")
    assert not mcp["turns"] and not auto["turns"]
    mcp, auto = query(repo, at)
    assert [m.content for m in mcp["memories"]] == ["red"]
    assert [m["content"] for m in auto["active_facts"]] == ["red"]


def test_entity_overlap_and_local_semantics():
    names = ["Alice:city"] + [f"item{i}:size" for i in range(251)] + ["ALICE_Smith:residence", "alias:town"]
    rows = [SimpleNamespace(slot_key=name, source_turn_seq=i, memory_id=i) for i, name in enumerate(names)]
    class Encoder:
        def encode(self, texts):
            assert texts[-2] == "alice smith residence"
            return [[1., 0.] if t in {"alice city", "alias town"} else [0., 1.] for t in texts]
    lexical = list(_clusters(rows))
    assert rows[-2] in lexical[0]
    pytest.importorskip("numpy")
    groups = list(_clusters(rows[::-1], Encoder()))
    assert rows[-1] in groups[0] and rows[-2] in groups[0]
    assert all(0 < len(g) <= 120 and g == sorted(g, key=lambda a: a.source_turn_seq) for g in groups)
    assert {m.memory_id for g in groups for m in g} == set(range(len(rows)))
    assert any(m in groups[1] for m in groups[0])


def test_rechunk_and_fallback(repo):
    turns = [repo.append_user_turn(SCOPE, f"marble {i}", 3) for i in range(4)]
    rows = [_Capsule("color", [t.content], t.turn_seq, t.turn_seq, "", [t.turn_id]) for t in turns]
    sources = {t.turn_id: t for t in turns}
    sizes = []
    async def complete(body):
        n = len(json.loads(body["messages"][1]["content"]))
        sizes.append(n)
        if len(sizes) <= 2:
            return "{", {}
        return response(dict(topics=[], timeline=[dict(text="marble", scene_refs=[f"S{i+1}" for i in range(n)])]))
    ref = LocalReflector(repo, CFG, complete=complete)
    count = ref.count
    ref.count = lambda s: 3000 if s.startswith("[") else count(s)
    stats = Counter()
    result, = run(ref._summarize(rows, sources, stats))
    assert sizes == [4, 4, 2, 2, 2] and stats["rechunked"] == stats["topics_retried"] == 1
    assert result["source_turn_ids"] == list(sources) and result["session_id"].startswith("topic:global_timeline:")
    ref.complete = AsyncMock(return_value=response(dict(topics=[], timeline=[])))
    stats = Counter()
    fallback, = run(ref._summarize(rows, sources, stats))
    assert stats["extractive_timeline"] == 1 and ref.complete.await_count == 4
    assert [p.text for p in fallback["summary_json"].points] == [t.content for t in turns]
    assert fallback["source_turn_ids"] == list(sources)
    assert not run(ref._summarize([], sources, stats))
