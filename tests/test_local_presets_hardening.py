"""Local opt-in presets, bounded slot ranking and permission-checked summary fallback."""
import json
import os
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from memweave.config import Settings
from memweave.core.dual_recall import layers
from memweave.core.local_memory import LocalMemory
from memweave.core.local_observer import LocalObserver, PROMPT_COMPACT, _slots_v2, parse, windows, windows_compact
from test_dual_granularity import SCOPE, reply, repo, run


HYBRID = {"local_embed", "local_calibrated", "local_fusion_v2", "evidence_dates", "query_head_tail",
          "evidence_window", "mcp_paired_render", "mcp_pair_protect", "session_diversity", "chrono_order"}
WIDE = HYBRID | {"elastic_l3", "session_neighbors"}
QUERY = {"local_listwise", "query_planner"}
COGNITIVE = {"observer_v2", "reflector_consolidate", "dual_granularity", "derived_backseed"}
COMPACT = {"observer_compact"}
ALL = WIDE | QUERY | COGNITIVE | COMPACT


@pytest.mark.parametrize("name,flags", [
    ("", set()), ("local-fast", set()), ("local-hybrid", HYBRID),
    ("query-pro", WIDE | QUERY), ("query-pro-bge", WIDE | QUERY),
    ("cognitive-offline", WIDE | COGNITIVE), ("cognitive-full", WIDE | COGNITIVE | QUERY),
    ("cognitive-compact", ALL),
])
def test_preset_matrix(name, flags, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval, _hybrid_requested

    env = dict(MEMWEAVE_MODE="local", MEMWEAVE_LOCAL_PRESET=name, CHAT_MODEL="demo")
    monkeypatch.setattr(os, "environ", env)
    cfg = Settings.from_env(tmp_path / "absent")
    assert {k for k in ALL if getattr(cfg, k)} == flags
    assert cfg.local_preset == name and _hybrid_requested(env) == cfg.local_embed
    assert cfg.local_embed_model == ("BAAI/bge-m3" if name == "query-pro-bge" else "intfloat/multilingual-e5-small")
    assert (cfg.context_budget, cfg.hook_token_budget) == ((4800, 2400) if flags & QUERY.union(COGNITIVE) else (1800, 1250))
    assert bool(cfg.chat.model) == bool(flags & QUERY.union(COGNITIVE))
    # The example file must not silently override the chosen preset.
    example = Settings.from_env(Path(__file__).resolve().parents[1] / ".env.example")
    assert {k for k in ALL if getattr(example, k)} == flags
    assert example.local_embed_model == cfg.local_embed_model
    assert (example.context_budget, example.hook_token_budget) == (cfg.context_budget, cfg.hook_token_budget)
    assert replace(cfg) == cfg
    assert replace(cfg, context_budget=3111, chrono_order=False).context_budget == 3111
    assert not replace(cfg, chrono_order=False).chrono_order
    assert (_retrieval(env) != _retrieval({"MEMWEAVE_MODE": "local"})) == bool(name)
    if name == "cognitive-offline":
        memory = LocalMemory(None, cfg)
        assert memory.observer and memory.reflector and not memory.planner and not memory.listwise
    if name:
        with pytest.raises(ValueError, match="PRESET"):
            replace(cfg, mode="fake")
    if flags:
        for key in flags:
            override = {**env, "MEMWEAVE_" + key.upper(): "false", "MEMWEAVE_CONTEXT_BUDGET": "3700",
                        "MEMWEAVE_HOOK_TOKEN_BUDGET": "2200"}
            monkeypatch.setattr(os, "environ", override)
            other = Settings.from_env(tmp_path / "absent")
            assert not getattr(other, key)
            assert (other.context_budget, other.hook_token_budget) == (3700, 2200)
        assert _retrieval(env) != _retrieval({**env, "MEMWEAVE_CHRONO_ORDER": "0"})


@pytest.mark.parametrize("name", ["local-fast", "local-hybrid"])
def test_offline_preset_discard_chat_before_validation(name, tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(MEMWEAVE_MODE="local", MEMWEAVE_LOCAL_PRESET=name,
                        CHAT_MODEL="unused", CHAT_THINKING="invalid", CHAT_BASE_URL="https://example.invalid"))
    cfg = Settings.from_env(tmp_path / "missing")
    assert cfg.chat == Settings().chat
    assert not cfg.local_listwise and not cfg.query_planner and not cfg.observer_v2


def test_bge_selector_uses_effective_model_and_explicit_overrides(tmp_path, monkeypatch):
    env = dict(MEMWEAVE_MODE="local", MEMWEAVE_LOCAL_PRESET="query-pro-bge",
               CHAT_MODEL="demo", CHAT_BASE_URL="https://example.invalid", CHAT_API_KEY="placeholder")

    def load(**overrides):
        monkeypatch.setattr(os, "environ", {**env, **overrides})
        return Settings.from_env(tmp_path / "missing")

    bge = load(MEMWEAVE_LOCAL_FUSION_V2="0")
    assert bge.local_listwise and bge.local_calibrated and bge.query_planner
    assert bge.chat.model == "demo" and bge.chat.api_key == "placeholder" and bge.chat.base_url == env["CHAT_BASE_URL"]
    assert not load(MEMWEAVE_LOCAL_CALIBRATED="false").local_listwise
    assert not load(MEMWEAVE_LOCAL_EMBED="0").local_listwise
    with pytest.raises(ValueError, match="Listwise"):
        load(MEMWEAVE_LOCAL_LISTWISE="true", MEMWEAVE_LOCAL_CALIBRATED="false")
    e5 = dict(MEMWEAVE_LOCAL_EMBED_MODEL="intfloat/multilingual-e5-small")
    assert load(**e5).local_listwise
    assert not load(**e5, MEMWEAVE_LOCAL_FUSION_V2="0").local_listwise


@pytest.mark.parametrize("mode,name", [("fake", "local-fast"), ("openai", "query-pro"), ("local", "oops")])
def test_illegal_preset(mode, name, tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(MEMWEAVE_MODE=mode, MEMWEAVE_LOCAL_PRESET=name))
    with pytest.raises(ValueError, match="PRESET"):
        Settings.from_env(tmp_path / "absent")


def test_compact_project_rules_and_schema(repo):
    assert "Facts for durable entities, states, rules" in PROMPT_COMPACT
    assert "Root siblings scene and facts" in PROMPT_COMPACT
    turns = [repo.append_user_turn(SCOPE, "Document rule: validate before publication.", 8) for _ in range(12)]
    assert len(list(windows(turns, set()))) == 2 and len(list(windows_compact(turns, set()))) == 1
    packet = json.loads(reply(turns[0].content)[0])
    packet["facts"][0]["slot_key"] = "document:validation"
    packet["facts"].append({**packet["facts"][0], "turn_ref": "T13"})
    stats = Counter()
    scene, facts = parse(json.dumps(packet), [(t, 0) for t in turns], True, stats, v2=True)
    assert len(facts) == stats["invalid_refs"] == 1
    assert facts[0][1].source_turn_id == turns[0].turn_id and scene
    del packet["facts"]
    with pytest.raises(ValueError):
        parse(json.dumps(packet), [], True, stats, v2=True)


def test_empty_pool_summary_and_snapshot(repo, monkeypatch):
    cfg = Settings(mode="local", observer_v2=True, dual_granularity=True)
    memory = LocalMemory(repo, cfg)
    complete = AsyncMock()
    observer = LocalObserver(repo, cfg, complete=complete)
    turns = []
    for i in range(5):
        turn = repo.append_user_turn(SCOPE, f"Station {i} ready", 5)
        turns.append(turn)
        packet = json.loads(reply(turn.content)[0])
        packet["facts"] = []
        complete.return_value = json.dumps(packet), {}
        run(observer.consolidate(SCOPE))
    monkeypatch.setattr(repo, "search_fts", lambda *a, **k: [])
    monkeypatch.setattr(repo, "search_session_scenes_fts", lambda *a, **k: [])
    for q in ("Did Alice visit Mars?", "Which station?", "火星有水吗？"):
        assert run(layers(memory, SCOPE, q)) == ([], [])
    for q in ("Summarize the whole story", "梳理脉络"):
        _, found = run(layers(memory, SCOPE, q))
        assert [sources[0].turn_id for _, sources in found] == [turns[i].turn_id for i in (0, 2, 4)]
        assert not run(layers(memory, SCOPE, q, turns[0].created_at - timedelta(microseconds=1)))[1]
        assert not run(layers(memory, SCOPE.model_copy(update={"project_id": "other"}), q))[1]
        assert not run(layers(memory, SCOPE, q, scenes=False))[1]
    monkeypatch.setattr(repo, "inactive_source_turn_ids", lambda *a, **k: {t.turn_id for t in turns})
    assert not run(layers(memory, SCOPE, "recap"))[1]


def test_slot_batches_reject_and_refill():
    now = SimpleNamespace(created_at=1, turn_seq=501, content="status")
    group_sizes = []
    entries = [dict(memory_id=str(i), slot_key="rule", content="status", source_turn_seq=i) for i in range(240)]
    common = {k: getattr(SCOPE, k) for k in ("tenant_id", "user_id", "project_id", "task_id")}

    def visible(scope, mids, *args):
        group_sizes.append(len(mids))
        return [SimpleNamespace(**entries[int(i)], **common, valid_from=0, source_turn_id=i, status="active",
                                memory_type="fact") for i in mids]

    mock = SimpleNamespace(
        observer_slot_candidates=lambda *a: entries,
        search_fts=lambda *a: [SimpleNamespace(memory_id=str(i)) for i in range(60)],
        get_visible_memories=visible,
        inactive_source_turn_ids=lambda scope, ids: set(ids) if len(group_sizes) == 1 else set(),
        multi_source_memory_ids=lambda scope, mids: set(),
        get_visible_turns=lambda scope, ids, **k: [
            SimpleNamespace(turn_id=i, turn_seq=int(i), created_at=0, **common) for i in ids],
    )
    assert len(run(_slots_v2(mock, SCOPE, [(now, 0)]))) == 15
    assert group_sizes == [60, 60]
    assert len(mock._slot_terms[1]) == 240
    assert all(isinstance(token, int) for item in mock._slot_terms[1].values() for token in item[2])
    entries[0]["content"] = "updated"
    run(_slots_v2(mock, SCOPE, [(now, 0)]))
    assert mock._slot_terms[1]["0"][2] == {hash("updated")}


def test_observer_rank_projection(repo):
    observer = LocalObserver(repo, Settings(mode="local", observer_v2=True),
                             complete=AsyncMock(return_value=reply("bright indigo")))
    t = repo.append_user_turn(SCOPE, "bright indigo", 3)
    run(observer.consolidate(SCOPE))
    other = SCOPE.model_copy(update={"project_id": "hidden"})
    assert not repo.observer_slot_candidates(other, t.created_at, t.turn_seq + 1)
    assert not repo.observer_slot_candidates(SCOPE, t.created_at, t.turn_seq)
    assert len(repo.observer_slot_candidates(SCOPE, t.created_at, t.turn_seq + 1)) == 1
    if hasattr(repo, "observer_lexical_ids"):
        hits = repo.search_fts(SCOPE, "indigo", "current", None, None, 60)
        assert hits and [m.memory_id for m in hits] == repo.observer_lexical_ids(SCOPE, "indigo", 60)
        assert repo.observer_visibilities(SCOPE) == {"task"}
        assert not repo.observer_visibilities(other)


def test_summary_example_dates_and_explicit_snapshot(repo):
    from memweave.api.mcp_server import MemoryTools, RecallContextArguments
    from memweave.core.budget import TokenCounter
    from memweave.core.dual_recall import summary_instruction
    from memweave.core.router import route_query

    text = "Provide an overview.\n\nExample:\nOn 1950-04-12 an unrelated workshop opened."
    assert route_query(summary_instruction(text)).as_of is None
    assert route_query(summary_instruction("Facts on 1950-04-12")).as_of
    assert route_query(summary_instruction(text + "\nAs of 2010-01-05")).as_of.year == 2010
    cfg = Settings(mode="local", observer_v2=True, dual_granularity=True)
    turn = repo.append_user_turn(SCOPE, "The station opened.", 4)
    run(LocalObserver(repo, cfg, complete=AsyncMock(return_value=reply(turn.content))).consolidate(SCOPE))
    tools = MemoryTools(LocalMemory(repo, cfg), TokenCounter(offline_only=True))
    req = RecallContextArguments(**SCOPE.model_dump(), query=text)
    assert run(tools.recall_context(req))["scenes"]
    explicit = req.model_copy(update={"query_mode": "as_of", "as_of": turn.created_at - timedelta(seconds=1)})
    assert not run(tools.recall_context(explicit))["context_markdown"]
