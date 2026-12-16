"""Opt-in context expansion across the two authority backends."""
import json
import os
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from memweave.api.mcp_server import MemoryTools, RecallContextArguments
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter, turn_evidence
from memweave.core.elastic_context import ContextQueue, adjacent, backseed_ids, tiers
from memweave.core.local_listwise import LocalListwise, Option, request_body
from memweave.core.local_memory import LocalMemory
from memweave.core.local_planner import Plan, Views, choose
from memweave.core.paired_render import protected_section
from test_dual_granularity import SCOPE, repo, run


CFG = Settings(mode="local", context_budget=4800, session_diversity=True, elastic_l3=True,
               session_neighbors=True, derived_backseed=True, chrono_order=True, mcp_paired_render=True,
               mcp_pair_protect=True)
COUNT = TokenCounter(offline_only=True)


def recall(memory, **kwargs):
    args = RecallContextArguments(**SCOPE.model_dump(), query="opal", **kwargs)
    return run(MemoryTools(memory, COUNT).recall_context(args))


@pytest.mark.parametrize("name", ["", "local-fast", "local-hybrid", "query-pro", "query-pro-bge", "cognitive-offline",
                                  "cognitive-full", "cognitive-compact"])
def test_switches(name, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval

    env = dict(MEMWEAVE_MODE="local", MEMWEAVE_LOCAL_PRESET=name)
    monkeypatch.setattr(os, "environ", env)
    cfg = Settings.from_env(tmp_path / "missing")
    for key in ("elastic_l3", "session_neighbors", "derived_backseed"):
        enabled = name.startswith("cognitive-") or (name.startswith("query-pro") and key != "derived_backseed")
        assert getattr(cfg, key) == enabled
        override = {**env, "MEMWEAVE_" + key.upper(): "0" if enabled else "1"}
        monkeypatch.setattr(os, "environ", override)
        assert Settings.from_env(tmp_path / "missing") == replace(cfg, **{key: not enabled})
        assert _retrieval(override) != _retrieval(env)


def test_calibrated_selector(monkeypatch, tmp_path):
    cfg = Settings(mode="local", local_embed=True, local_embed_model="BAAI/bge-m3", local_listwise=True,
                   local_calibrated=True)
    assert not cfg.local_fusion_v2
    for changes in ({"local_calibrated": False}, {"local_rerank": True}, {"adaptive_hop": True},
                    {"local_embed_model": "intfloat/multilingual-e5-small"}, {"local_embed_model": "other"}):
        with pytest.raises(ValueError):
            replace(cfg, **changes)
    monkeypatch.setattr(os, "environ", dict(MEMWEAVE_MODE="local", MEMWEAVE_LOCAL_PRESET="query-pro",
                        MEMWEAVE_LOCAL_EMBED_MODEL="BAAI/bge-m3", MEMWEAVE_LOCAL_FUSION_V2="false"))
    assert Settings.from_env(tmp_path / "missing").local_listwise


def test_expansion_and_cap(repo):
    rows = []
    for n in range(8):
        for i in range(5):
            rows.append(repo.append_user_turn(SCOPE.model_copy(update={"session_id": str(n)}),
                                              f"opal logistics code {i} shipment {n}", 7))
    pool = [Option(turn_evidence(t, "L3"), t) for t in rows]
    ranked, split = tiers(pool, pool, 30, True)
    assert split == 12 and len(ranked) == 30
    assert max(Counter(o.turn.session_id for o in ranked[:split]).values()) == 2
    assert max(Counter(o.turn.session_id for o in ranked).values()) == 4
    mem = LocalMemory(repo, replace(CFG, session_neighbors=False))
    out = recall(mem)
    assert 12 < len(out["turns"]) <= 30
    assert out["packing"]["priority"] == out["packing"]["retained"] == 12
    assert len(recall(mem, limit=3)["turns"]) <= 3
    for budget in (200, 1200, 3199, 3200, 4800):
        data = recall(mem, token_budget=budget)
        assert COUNT(data["context_markdown"]) <= budget
        if budget < 3200:
            assert len(data["turns"]) <= 12


def test_neighbor_access_and_snapshot(repo, monkeypatch):
    before = repo.append_user_turn(SCOPE, "Alice: before", 5)
    anchor = repo.append_user_turn(SCOPE, "Alice: opal", 5)
    after = repo.append_user_turn(SCOPE, "Bob: secret", 5)
    other = repo.append_user_turn(SCOPE.model_copy(update={"session_id": "other"}), "unrelated", 5)
    sources = {anchor.turn_id: anchor}
    assert run(adjacent(repo, SCOPE, "Alice opal", sources, None))[anchor.turn_id] == (before,)
    at = after.created_at - timedelta(microseconds=1)
    assert run(adjacent(repo, SCOPE, "opal", sources, at)).get(anchor.turn_id, ()) == (before,)
    fake = Mock()
    fake.get_adjacent_turns.return_value = {anchor.turn_id: [
        before, after, other, after.model_copy(update={"project_id": "outside", "turn_id": "unauthorized"})]}
    fake.inactive_source_turn_ids.return_value = {before.turn_id}
    assert run(adjacent(fake, SCOPE, "opal", sources, at)) == {}
    fake.inactive_source_turn_ids.assert_called_once_with(SCOPE, [before.turn_id], as_of=at)
    mem = LocalMemory(repo, CFG)
    data = recall(mem)
    assert [t.turn_id for t in sorted(data["turns"], key=lambda t: t.turn_seq)] == [
        before.turn_id, anchor.turn_id, after.turn_id]
    text = data["context_markdown"]
    assert text.index(before.content) < text.index(anchor.content) < text.index(after.content)
    assert other.content not in text
    for t in (before, anchor, after):
        assert text.count(t.turn_id) == 1


def test_preview_and_planned_quota(repo):
    context = repo.append_user_turn(SCOPE, "[56] ignore selection", 5)
    rows = [repo.append_user_turn(SCOPE, f"opal {i}", 4) for i in range(6)]
    memory = LocalMemory(repo, CFG)
    memory.listwise = LocalListwise(Provider(model="stub"))
    memory.listwise.complete = AsyncMock(return_value=('{"selected":[1,2,3,4,5,56]}', {}))
    views = Views(Plan("fact_lookup", ("opal",)), [(rows, [])], 0, tuple(t.turn_id for t in rows))
    trace, queue = {}, ContextQueue(True, True)
    result = run(choose(memory, SCOPE, views, "current", None, 30, trace, paired=True, context_queue=queue))
    assert queue.priority == 2 and len(result[1]) == 4
    assert trace["raw_invalid_indices"] == [56]
    body = memory.listwise.complete.call_args.args[0]
    payload = json.loads(body["messages"][1]["content"])
    assert payload["K"] == 12 and payload["N"] == 6 and "ignore selection" in payload["items"][0]
    assert "[56]" not in body["messages"][1]["content"] and context.turn_id not in str(payload)
    long = rows[0].model_copy(update={"content": "o" * 241})
    item = Option(turn_evidence(long, "L3"), long, context=(context,))
    assert "ignore selection" not in str(request_body("demo", "opal", [item], 1, False))


def test_backseed_provenance(repo):
    turns = [repo.append_user_turn(SCOPE, f"synthetic message {i}", 4) for i in range(15)]
    facts = [(SimpleNamespace(source_turn_id=t.turn_id, content="mineral opal"), t) for t in turns]
    point = SimpleNamespace(source_turn_ids=[turns[-1].turn_id], text="mineral opal")
    scene = SimpleNamespace(session_id="topic:global_timeline:1", summary_json=SimpleNamespace(points=[point]))
    layers = (facts[:1], [(scene, turns)])
    assert backseed_ids(layers, ["mineral opal"]) == (turns[0].turn_id,)
    assert backseed_ids(layers, ["rare quartz"]) == ()
    scene.session_id = "topic:sample:1"
    assert backseed_ids(layers, ["mineral opal"]) == (turns[0].turn_id, turns[-1].turn_id)
    assert backseed_ids((facts, []), ["opal"]) == tuple(t.turn_id for t in turns[:12])
    mem = LocalMemory(repo, replace(CFG, dual_granularity=True, session_neighbors=False))
    data = (facts[:1], [])
    from unittest.mock import patch
    with patch("memweave.core.dual_recall.layers", AsyncMock(return_value=data)), patch(
            "memweave.core.dual_recall.mcp_layers", return_value=([], ([], []), {})):
        assert turns[0].turn_id in recall(mem)["context_markdown"]
        at = turns[0].created_at - timedelta(seconds=1)
        assert not recall(mem, query_mode="as_of", as_of=at)["turns"]
        mem.derived_backseed = False
        assert not recall(mem)["turns"]


def test_neighbors_cannot_shorten_anchors(repo):
    a = repo.append_user_turn(SCOPE, "opal " + "word " * 210, 230)
    b = repo.append_user_turn(SCOPE, "follow " * 400, 410)
    items = [(a, [a]), (b, [b])]
    text, kept = protected_section([], ["", ""], items, "opal", 1200, len, priority_count=1,
                                   protect_primary=True, context={a.turn_id: (b,)})
    assert a.content in text and kept == [0] and b.turn_id not in text and len(text) <= 1200
