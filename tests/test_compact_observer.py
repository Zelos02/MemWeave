"""Compact history never changes turn text or time and never crosses a session boundary."""
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from memweave.config import Settings
from memweave.core.local_memory import LocalMemory
from memweave.core.local_observer import LocalObserver, PROMPT_COMPACT, PROMPT_V2, windows_compact
from test_dual_granularity import SCOPE, query, reply, repo, run

COMPACT = Settings(mode="local", observer_compact=True, dual_granularity=True)


def test_compact_opt_in_and_signature(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval

    key = "MEMWEAVE_OBSERVER_COMPACT"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    monkeypatch.setenv("CHAT_MODEL", "fixture")
    base = {"MEMWEAVE_MODE": "local"}
    assert not Settings.from_env().observer_compact
    assert _retrieval(base) == _retrieval({**base, key: "0"})
    monkeypatch.setenv(key, "1")
    assert Settings.from_env().observer_compact and Settings.from_env().chat.model == "fixture"
    assert _retrieval(base) != _retrieval({**base, key: "1"})
    assert _retrieval({**base, "MEMWEAVE_OBSERVER_V2": "1"}) != _retrieval({**base, key: "1"})


@pytest.mark.parametrize("lengths,sizes", [
    ([750] * 32, [32]), ([620] * 33, [24, 9]), ([12000] * 2, [2]),
    ([12000, 12001], [1, 1]), ([10000, 10000, 5000], [2, 1]), ([40003], [1, 1, 1]),
])
def test_compact_limits(lengths, sizes):
    turns = [SimpleNamespace(session_id="a", turn_seq=i, content="x" * n) for i, n in enumerate(lengths)]
    batches = list(windows_compact(reversed(turns), set()))
    assert list(map(len, batches)) == sizes
    assert "".join(t.content[i:i+20000] for b in batches for t, i in b) == "x" * sum(lengths)


def test_no_join_through_filtered_session():
    raw = [SimpleNamespace(session_id=s, turn_seq=n, content=c)
           for n, (s, c) in enumerate([("a", "color blue"), ("b", "Thanks!"), ("a", "color red")])]
    skipped = []
    batches = list(windows_compact(raw, set(), skipped=skipped))
    assert batches == [[(raw[0], 0)], [(raw[2], 0)]]
    assert skipped == [(raw[1], 0)]


def test_watermark_only_no_cloud(repo):
    for greeting in ("Thanks!", "好的", "收到"):
        repo.append_user_turn(SCOPE, greeting, 2)
    before = repo.list_task_turns(SCOPE)
    obs = LocalMemory(repo, COMPACT).observer
    assert obs.compact and obs.v2
    obs.complete = AsyncMock()
    assert run(obs.consolidate(SCOPE)) == {"chitchat_skipped": 3}
    assert run(obs.consolidate(SCOPE)) == {}
    assert repo.observed_fragments(SCOPE) == {(t.turn_seq, 0) for t in before}
    assert not repo.list_memories(SCOPE) and not repo.get_session_scenes(SCOPE)
    assert repo.list_task_turns(SCOPE) == before
    obs.complete.assert_not_awaited()


def test_compact_as_of_and_authorized_retry(repo):
    a = repo.append_user_turn(SCOPE, "marble color indigo", 4)
    greeting = repo.append_user_turn(SCOPE, "谢谢", 2)
    other = SCOPE.model_copy(update={"session_id": "b"})
    b = repo.append_user_turn(other, "marble color red", 4)
    value = json.loads(reply("marble color indigo")[0])
    fact, = value.pop("facts")
    value["scene"]["facts"] = [fact, {**fact, "turn_ref": "T2"}]
    complete = AsyncMock(side_effect=[TimeoutError(), (json.dumps(value), {}), reply("marble color red", "UPDATE")])
    obs = LocalObserver(repo, COMPACT, complete=complete)
    stats = run(obs.consolidate(SCOPE))
    assert stats["chitchat_skipped"] == stats["retried"] == stats["nested_facts_recovered"] == stats["invalid_refs"] == 1
    assert stats["windows"] == stats["committed"] == 2
    first, retry, last = [c.args[0] for c in complete.await_args_list]
    assert first == retry and first["max_tokens"] == 2048
    assert first["messages"][0] == last["messages"][0] == dict(role="system", content=PROMPT_COMPACT)
    for body, turn in ((first, a), (last, b)):
        data = json.loads(body["messages"][1]["content"])
        assert [v["content"] for v in data["turns"]] == [turn.content]
        assert len(data["active_slots"]) <= 15 and all(len(v) <= 100 for v in data["active_slots"])
    assert not repo.list_memories(SCOPE, "as_of", a.created_at - timedelta(microseconds=1))
    mcp, hook = query(repo, greeting.created_at)
    assert b.turn_id not in str((mcp, hook)) and b.content not in str((mcp, hook))
    assert mcp["memories"][0].superseded_by is None and mcp["memories"][0].valid_to is None
    assert query(repo, b.created_at)[0]["memories"][0].source_turn_id == b.turn_id
    assert run(obs.consolidate(SCOPE)) == {}


def test_long_source_payload_and_resume(repo):
    text = "A" * 20000 + "B" * 20000 + "end"
    repo.append_user_turn(SCOPE, text, 123)
    empty = (json.dumps(dict(scene=dict(points=[]), facts=[])), {})
    complete = AsyncMock(side_effect=[empty, ("{", {}), ("{", {}), empty, empty])
    obs = LocalObserver(repo, COMPACT, complete=complete)
    result = run(obs.consolidate(SCOPE))
    assert result["windows"] == 3 and result["parse_failed"] == 1 and result["committed"] == 2
    assert run(obs.consolidate(SCOPE))["windows"] == 1 and run(obs.consolidate(SCOPE)) == {}
    seen = [json.loads(c.args[0]["messages"][1]["content"])["turns"][0]["content"]
            for c in complete.await_args_list]
    assert seen == [text[:20000], text[20000:40000], text[20000:40000], "end", text[20000:40000]]


def test_compact_off_exact_v2_shape(repo):
    repo.append_user_turn(SCOPE, "Thanks!", 2)
    complete = AsyncMock(return_value=(json.dumps(dict(scene=dict(points=[]), facts=[])), {}))
    obs = LocalObserver(repo, replace(COMPACT, observer_compact=False, observer_v2=True), complete=complete)
    assert run(obs.consolidate(SCOPE))["committed"] == 1
    request = complete.await_args.args[0]
    assert request["max_tokens"] == 2560 and request["messages"][0]["content"] == PROMPT_V2
    assert request["messages"][1]["content"].startswith('{"turns":[{"ref":"T1"')
    assert 'Thanks!' in request["messages"][1]["content"]
