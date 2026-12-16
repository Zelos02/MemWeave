"""The session pass may supplement a weak shortlist without a second provider call."""

import asyncio
from datetime import timedelta

import pytest

from memweave.config import Settings
from memweave.core.budget import Assembler, TokenCounter, turn_evidence
from memweave.core.event_retrieval import (
    EVENT_ANCHORS, EVENT_CANDIDATES, EVENT_RADIUS, EventHit, broad_query,
    complete_shortlist, expand_pool, needs_events, relevance, session_hits,
)
from memweave.core.memory import MemoryService
from memweave.storage.sqlite_store import SQLiteRepository
from test_joint_retrieval import RankedTurns, SCOPE, SpyEmbedding, _write_fact


@pytest.fixture
def repo(tmp_path):
    storage = SQLiteRepository(tmp_path / "events.db")
    storage.initialize()
    return storage


@pytest.mark.parametrize("enabled,broken", [(True, False), (False, False), (True, True)])
def test_joint_search_supplements_only_when_available(repo, monkeypatch, enabled, broken):
    anchor = repo.append_user_turn(SCOPE, "Which exhibits did you visit?", 9)
    answer = repo.append_user_turn(SCOPE, "The bronze collection.", 6)
    other = repo.append_user_turn(SCOPE.model_copy(update={"task_id": "elsewhere"}), "Private fact.", 4)
    noise = [repo.append_user_turn(SCOPE.model_copy(update={"session_id": f"s-{i}"}), f"Travel note {i}", 4)
             for i in range(8)]
    boundary = repo.append_user_turn(SCOPE, "Unseen until next time.", 6)
    windows = []
    original = repo.get_adjacent_turns

    def track(*args, **kwargs):
        if kwargs.get("window") == EVENT_RADIUS:
            windows.append(args[1])
            if broken:
                raise RuntimeError("window temporarily unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "get_adjacent_turns", track)
    calls = []

    class Scores:
        async def rerank(self, query, documents):
            calls.append(documents)
            return [0.4 if "exhibits" in text else 0.001 for text in documents]

    embed = SpyEmbedding()
    service = MemoryService(repo, RankedTurns([anchor, *noise]), embed, Scores(), enable_event_retrieval=enabled)
    trace = []
    ranked, selected, _, _ = asyncio.run(service.search_joint(
        SCOPE, "Which exhibits did I visit?", mode="current", as_of=None, before_seq=boundary.turn_seq,
        exclude_turn_ids=set(), limit=8, has_memories=False, has_history=True, trace=trace, adjacent_turns={},
    ))
    assert len(calls) == len(embed.calls) == 1
    assert all("bronze" not in doc for doc in calls[0])
    assert len(windows) == int(enabled)
    assert selected[0] == anchor
    assert (answer in selected) == (enabled and not broken)
    assert not {other.turn_id, boundary.turn_id}.intersection(e.turn_id for e in ranked)
    assert any(e.drop_reason == "event_window_unavailable" for e in trace) == broken
    if enabled and not broken:
        [event] = [e for e in trace if e.stage == "event_candidate"]
        assert (event.turn_id, event.paired_turn_id) == (answer.turn_id, anchor.turn_id)
        assert ranked[-1].turn_id == answer.turn_id and ranked[-1].rerank_score is None


def test_window_guards_and_history(repo):
    old = repo.append_user_turn(SCOPE, "Previous count was six.", 6)
    _write_fact(repo, SCOPE, old, "count", "Six")
    anchor = repo.append_user_turn(SCOPE, "How many now?", 4)
    current = repo.append_user_turn(SCOPE, "Now nine.", 4)
    _write_fact(repo, SCOPE, current, "count", "Nine", expected_version=1)
    working = repo.append_user_turn(SCOPE, "Recent.", 2)
    future = repo.append_user_turn(SCOPE, "Future.", 2)

    def ids(mode, t=anchor, as_of=None):
        hits = session_hits(repo, SCOPE, [turn_evidence(t, "L3")], {t.turn_id: t}, "How many?", mode,
                            as_of, future.turn_seq, {working.turn_id}, lambda _: 0)
        return {h.turn.turn_id for h in hits}

    assert ids("current") == {current.turn_id}
    assert not ids("current", old)
    assert ids("history") == {old.turn_id, current.turn_id}
    assert ids("as_of", as_of=old.created_at - timedelta(seconds=1)) == set()


def test_bad_window_rows_cannot_cross_scope_session_or_time(repo, monkeypatch):
    t = repo.append_user_turn(SCOPE, "Where is it?", 5)
    row = repo.append_user_turn(SCOPE, "On the left.", 4)
    future = t.created_at + timedelta(days=1)
    invalid = [row.model_copy(update={attr: "private"}) for attr in (
        "tenant_id", "user_id", "project_id", "task_id", "session_id",
    )]
    invalid.extend([row.model_copy(update={"created_at": future}), row.model_copy(update={"turn_seq": 99}),
                    row.model_copy(update={"role": "assistant"})])
    for turn in invalid:
        monkeypatch.setattr(repo, "get_adjacent_turns", lambda *a, **kw: {t.turn_id: [turn], "unknown": [row]})
        assert not session_hits(repo, SCOPE, [turn_evidence(t, "L3")], {t.turn_id: t}, "Where?", "as_of",
                                future - timedelta(seconds=1), 99, set(), lambda _: 1)


def test_bounded_pool_preserves_model_scores_and_pairs(repo, monkeypatch):
    turns = [repo.append_user_turn(SCOPE, f"Line {i}", 3) for i in range(EVENT_ANCHORS + EVENT_CANDIDATES + 10)]
    raw = {t.turn_id: t for t in turns}
    ranked = [turn_evidence(t, "L3") for t in turns[:EVENT_ANCHORS + 1]]
    reads = []

    def batched(scope, ids, **kwargs):
        reads.append((ids, kwargs["window"]))
        return {}

    monkeypatch.setattr(repo, "get_adjacent_turns", batched)
    assert not session_hits(repo, SCOPE, ranked, raw, "Which?", "history", None, None, set(), lambda _: 0)
    assert reads == [([t.turn_id for t in turns[:EVENT_ANCHORS]], EVENT_RADIUS)]
    prefix = turn_evidence(turns[-1], "L3").model_copy(update={"rerank_score": 0.7})
    ranked[0] = ranked[0].model_copy(update={"paired_candidate": prefix, "paired_turn_id": prefix.turn_id})
    assert relevance(ranked[0]) == 0.7
    before = ranked.copy()
    hits = [EventHit(t, turns[0].turn_id, 0.9) for t in reversed(turns)]
    weights = expand_pool(ranked, hits, raw, None)
    assert len(ranked) == len(before) + EVENT_CANDIDATES
    assert ranked[:len(before)] == before and prefix.turn_id in weights
    assert all(e.turn_id != prefix.turn_id for e in ranked)
    head = before[:3]
    extra = complete_shortlist(ranked, head, weights, raw, limit=4, top=0.7, broad=True)
    assert extra[:3] == head and len(extra) == 4
    assert complete_shortlist(ranked, head, weights, raw, limit=3, top=0.7, broad=True) == head


def test_event_trigger_and_recorded_provenance(repo):
    assert broad_query("How many cities did I visit?")
    assert broad_query("按时间顺序列出我去过的城市")
    assert not needs_events("Status update", 0.2, False)
    assert not needs_events("Where did I go?", 0.99, False)
    assert needs_events("我去了哪里？", 0.2, False)
    source = repo.append_user_turn(SCOPE, "[Recorded session date: Monday; original speaker: Sam]\nAt home.", 20)
    for compact in (False, True):
        assembler = Assembler(TokenCounter(), 8192, 1024, compact_events=compact)
        message, evidence, _, truncated = assembler._archival_turn(source, 512, allow_truncate=False, language="en")
        assert not truncated and evidence.source_turn_seq == source.turn_seq
        assert source.turn_id in message["content"] and "Monday" in message["content"] and "Sam" in message["content"]
        assert ('"turn_seq"' in message["content"]) != compact


@pytest.mark.parametrize("question,score,drop", [
    ("How many trains did I take?", 0.03, True),
    ("How many trains did you recommend to me?", 0.03, False),
    ("How many trains did I take?", 0.86, False),
    ("我一共坐了几次火车？", 0.01, True),
])
def test_personal_aggregation_preserves_user_statement_and_strong_replies(repo, question, score, drop):
    user = repo.append_user_turn(SCOPE, "I took the night train twice.", 8)
    reply = repo.append_user_turn(SCOPE, "That sounds nice!", 5).model_copy(update={"role": "assistant"})
    incoming = repo.append_user_turn(SCOPE, question, 8)
    paired = turn_evidence(user, "L3").model_copy(update={"rerank_score": 0.9})
    evidence = turn_evidence(reply, "L3").model_copy(update={
        "rerank_score": score, "paired_candidate": paired, "paired_turn_id": user.turn_id,
    })
    archive = Assembler(TokenCounter(), 8192, 1024, compact_events=True)
    prompt = archive.assemble(incoming, [], [], [], [evidence], [], [], trace=[])
    archive.add_archival(prompt, incoming, [reply], {}, pairs={reply.turn_id: user}, compact=True, multi_session=True)
    ids = {e.turn_id for e in prompt.telemetry.injected}
    assert user.turn_id in ids and (reply.turn_id not in ids) == drop
    assert any(e.drop_reason == "weak_assistant_reply" for e in prompt.telemetry.evidence_trace) == drop


def test_event_pass_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.delenv("MEMWEAVE_ENABLE_EVENT_RETRIEVAL", raising=False)
    env = tmp_path / "test.env"
    assert Settings.from_env(env).enable_event_retrieval
    env.write_text("MEMWEAVE_ENABLE_EVENT_RETRIEVAL=false\n", encoding="utf8")
    assert not Settings.from_env(env).enable_event_retrieval
