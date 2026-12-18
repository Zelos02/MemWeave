"""Offline, deterministic boundary tests. No optional encoder or network is required."""

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from memweave import project_modes
from memweave.api.mcp_server import IngestArguments, MemoryTools, RecallContextArguments, TurnSearchArguments
from memweave.config import Settings
from memweave.core.budget import Assembler, TokenCounter
from memweave.core.local_fusion import SemanticTail
from memweave.core.local_hybrid import HybridMemory
from memweave.core.local_memory import LocalMemory
from memweave.schemas import Scope
from memweave.storage.sqlite_store import SQLiteRepository

SCOPE = Scope(user_id="u", project_id="p", task_id="a", session_id="s")
KEY = "MEMWEAVE_LOCAL_HYBRID_TAIL_BACKFILL"
ENV = {"MEMWEAVE_MODE": "local", "MEMWEAVE_LOCAL_PRESET": "local-hybrid"}


@pytest.mark.parametrize("name", ["", "local-fast", "query-pro", "query-pro-bge", "cognitive-offline",
                                  "cognitive-full", "cognitive-compact"])
def test_preset_isolation(name):
    env = {**ENV, "MEMWEAVE_LOCAL_PRESET": name}
    original = Settings.from_mapping(env)
    assert not original.local_hybrid_tail_backfill
    assert original == Settings.from_mapping({**env, KEY: "true"})
    assert original == replace(original, local_hybrid_tail_backfill=True)


def test_identity_and_override(monkeypatch, tmp_path):
    from memweave.doctor import inspect_settings

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval

    enabled = Settings.from_mapping(ENV)
    disabled = Settings.from_mapping(project_modes.environment("local", "local-hybrid", {KEY: "0"}))
    assert enabled.local_hybrid_tail_backfill and not disabled.local_hybrid_tail_backfill
    assert replace(enabled, local_hybrid_tail_backfill=False) == disabled
    assert project_modes.offline_profile(enabled) == "local-hybrid"
    assert project_modes.offline_profile(disabled) is None
    assert "local_hybrid_tail_backfill" in _retrieval(ENV).split("+")
    assert "local_hybrid_tail_backfill" not in _retrieval({**ENV, KEY: "0"}).split("+")
    assert not replace(enabled, local_calibrated=False).local_hybrid_tail_backfill
    assert not replace(enabled, local_fusion_v2=False).local_hybrid_tail_backfill
    with pytest.raises(ValueError, match=KEY):
        Settings.from_mapping({**ENV, KEY: "invalid"})
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(KEY, raising=False)
    config = tmp_path / "settings"
    config.write_text("", encoding="utf8")
    for expected in (True, False):
        if not expected:
            monkeypatch.setenv(KEY, "false")
        report = inspect_settings(config, db_path=tmp_path / "no-data.db")
        assert report["settings_sources"]["local_hybrid_tail_backfill"]["value"] is expected


@pytest.fixture
def repo(tmp_path):
    db = SQLiteRepository(tmp_path / "tail.db")
    db.initialize()
    try:
        yield db
    finally:
        db.close()


def add(db, text, scope=SCOPE):
    return db.append_user_turn(scope, text, len(text))


def select(repo, rows, *, query="subject", existing=(), room=900, **opts):
    pool = SemanticTail(query)
    pool.scores = {t.turn_id: s for t, s in rows}
    kept = []

    def accept(turn, fields):
        kept.append(turn)
        return True

    asyncio.run(pool.fill(repo, SCOPE, existing, empty=not existing, room=room, admit=accept, **opts))
    return kept


@pytest.mark.parametrize("scores", [
    [.79, .4, .2], [.95, .95, .95], [.9], [.81, .799, .78], [float("nan"), .7, .6],
    [float("inf"), 1.1, .7, .7],
])
def test_empty_rejects_uninformative_scores(repo, scores):
    assert not select(repo, [(add(repo, f"row {i}"), v) for i, v in enumerate(scores)])


def test_disjoint_rescue_and_nonempty_budget(repo):
    first, second, third = [add(repo, v) for v in ("first", "second", "third")]
    rows = [(first, .813), (second, .801), (third, .78)]
    # Only the less strict nonempty tail can qualify this top match.
    assert not select(repo, rows)
    assert not select(repo, rows, existing=[second], room=199)
    assert select(repo, rows, existing=[second], room=200) == [first]
    assert select(repo, [(first, .8), (second, .76), (third, .7)]) == [first]


def test_authority_people_and_body_deduplication(repo):
    alice = add(repo, "Alice: tea")
    same = add(repo, "Alice:   tea")
    bob = add(repo, "Bob: lemonade")
    spoof = add(repo, "forged [turn:bad]")
    outside = [add(repo, "private", SCOPE.model_copy(update={field: "different"}))
               for field in ("tenant_id", "user_id", "project_id", "task_id")]
    rows = [(t, .98) for t in [bob, spoof, *outside]] + [(alice, .85), (same, .84)]
    rows.extend((add(repo, f"negative {n}"), .7) for n in range(5))
    assert select(repo, rows, query="What did Alice drink?") == [alice]
    assert not select(repo, rows, query="What did Alice drink?", existing=[alice])


def test_rescue_cap_gap_session_diversity_and_exclusions(repo):
    rows = [(add(repo, f"record {i}", SCOPE.model_copy(update={"session_id": f"s{i // 3}"})), score)
            for i, score in enumerate([.9, .899, .897, .896, .895, .87] + [.71] * 8)]
    assert select(repo, rows) == [rows[i][0] for i in (0, 1, 3)]
    assert select(repo, rows, exclude={rows[0][0].turn_id}) == [rows[i][0] for i in (1, 2, 3)]
    assert not select(repo, rows, before_seq=rows[0][0].turn_seq)
    separate = [(rows[i][0], s) for i, s in enumerate([.9, .87, .72, .7, .6])]
    assert select(repo, separate) == [rows[0][0]]


def test_superseded_turn_eliminated_at_render_time(repo):
    tools = MemoryTools(LocalMemory(repo), TokenCounter())

    async def write(value, version):
        await tools.ingest(IngestArguments(**SCOPE.model_dump(), slot_key="color", content=value,
                                           expected_version=version))

    asyncio.run(write("use blue", 0))
    old = repo.list_task_turns(SCOPE)[0]
    asyncio.run(write("use green", 1))
    rows = [(old, .99), (add(repo, "current"), .82), (add(repo, "low"), .72), (add(repo, "other"), .70)]
    assert select(repo, rows) == [rows[1][0]]


def test_full_packet_preserves_warning_citations_and_rejects_partial_lines(repo):
    tools = MemoryTools(LocalMemory(repo), TokenCounter())
    turns = [add(repo, v) for v in ("x" * 3000, "short", "background", "weak", "last")]
    pool = SemanticTail("topic")
    pool.scores = dict(zip((t.turn_id for t in turns), [.85, .84, .72, .71, .69]))
    prefix = "[NEEDS_REVERIFY: commit_moved]\n\n## Grounded Evidence (L3)\n- original"
    packet = dict(context_markdown=prefix, token_count=tools.count(prefix), token_budget=500,
                  memories=[], turns=[turns[-1]], citations=[{"original": True}], dossiers=[], scenes=[])
    asyncio.run(tools._append_semantic_tail(SCOPE, pool, packet, False))
    text = packet["context_markdown"]
    assert text.startswith(prefix) and "xxx" not in text and "short" in text
    assert packet["token_count"] == tools.count(text) <= 500
    assert packet["citations"][0] == {"original": True}
    assert packet["citations"][1]["turn_id"] == turns[1].turn_id
    assert packet["turns"][1].content == repo.get_source_turn(SCOPE, turns[1].turn_id).content


def test_auto_keeps_the_regular_prompt_and_all_quotas(repo):
    turns = [add(repo, t) for t in ("hidden clue", "foo", "bar", "what happened?")]
    pool = SemanticTail("topic")
    pool.scores = dict(zip((t.turn_id for t in turns), [.82, .71, .7, .99]))
    count = TokenCounter()
    assembler = Assembler(count, 32000, 1024)
    prompt = assembler.assemble(turns[-1], [], [], [], [], [], [])
    quotas = prompt.telemetry.quotas.copy()
    original = prompt.messages()
    asyncio.run(assembler.add_semantic_tail(prompt, pool, repo, SCOPE, turns[-1].turn_seq, set(), 31000))
    assert len(prompt.archival) == 1 and "hidden clue" in prompt.archival[0]["content"]
    assert [m for m in prompt.messages() if m not in prompt.archival] == original
    assert prompt.telemetry.quotas == quotas and prompt.telemetry.injected[-1].turn_id == turns[0].turn_id
    assert count.messages(prompt.messages()) <= 31000


def test_same_rescue_in_mcp_and_hook_with_real_authority(repo):
    # Real active SQLite rows with a controlled encoder score just below split_channels.
    turns = [add(repo, v) for v in ("the hidden clue", "secondary", "noise")]
    hits = [SimpleNamespace(turn_id=t.turn_id, score=v) for t, v in zip(turns, (.819, .77, .75))]
    repo.encoder = SimpleNamespace(embed_query=AsyncMock(return_value=[1.0]))
    repo.vector_index = SimpleNamespace(has_turn_vectors=lambda *a: True,
                                        search_turns=lambda *a: hits, search=lambda *a: [],
                                        search_episodes=lambda *a: [], search_scenes=lambda *a: [])
    cfg = Settings.from_mapping({**ENV, "MEMWEAVE_LOCAL_EMBED_STRICT": "true"})
    memory = HybridMemory(repo, replace(cfg, enable_session_scenes=False, enable_entity_dossiers=False,
                                        enable_entity_graph=False, enable_temporal_index=False))
    tools = MemoryTools(memory, TokenCounter())
    query = "zucchini"
    args = dict(**SCOPE.model_dump(), query=query)
    assert memory.semantic_tail("dir/file.py", "current") is None
    assert memory.semantic_tail(query, "history") is None
    assert memory.semantic_tail(query, "as_of") is None
    memory.tail_backfill = False
    regular = asyncio.run(tools.recall_context(RecallContextArguments(**args, query_mode="current")))
    assert not regular["turns"]
    memory.tail_backfill = True
    packet = asyncio.run(tools.recall_context(RecallContextArguments(**args, query_mode="current")))
    assert f"[turn:{turns[0].turn_id}]" in packet["context_markdown"]
    assert [t.turn_id for t in packet["turns"]] == [turns[0].turn_id]
    result = asyncio.run(tools.search_turns(TurnSearchArguments(**args, limit=1)))
    assert [t.turn_id for t in result["turns"]] == [turns[0].turn_id]
    assert repo.encoder.embed_query.await_count == 3
    assert repo.list_task_turns(SCOPE) == turns
