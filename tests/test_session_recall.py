"""Session evidence is assembled from eligible original quotes at a fixed retrieval budget."""
import asyncio
from datetime import timedelta

import pytest

from memweave.core.budget import turn_evidence
from memweave.core.candidate_recall import RECALL_CANDIDATES, recall_sources
from memweave.core.event_retrieval import EventHit, session_hits
from memweave.core.session_recall import SESSION_LIMIT, SESSION_RADIUS, session_anchors, session_sources
from memweave.core.session_selection import select_session_evidence
from memweave.storage.sqlite_store import SQLiteRepository

from test_joint_retrieval import SCOPE
from test_storage_contract import authority, pg_authority  # noqa: F401


@pytest.fixture
def repo(tmp_path):
    store = SQLiteRepository(tmp_path / "sessions.db")
    store.initialize()
    yield store
    store.close()


def note(store, sid, text, name="Rin"):
    content = f"[Recorded session date: Monday; original speaker: {name}]\n{text}"
    return store.append_user_turn(SCOPE.model_copy(update={"session_id": sid}), content, 18)


def ev(turn, score=0.01):
    return turn_evidence(turn, "L3").model_copy(update={"rerank_score": score})


def test_session_votes_are_distinct_and_bounded(repo):
    ranked, extra, raw = [], [], {}
    for i in range(SESSION_LIMIT + 2):
        a, b, c = [note(repo, str(i), text) for text in ("start", "detail", "reply")]
        raw.update({t.turn_id: t for t in [a, b, c]})
        ranked.extend([ev(a), ev(b)])
        extra.append(c)
    assert len(session_anchors("Who?", ranked, raw, extra)) <= SESSION_LIMIT
    assert not session_anchors("Who?", [ranked[0]] * 3, raw, extra)
    assert not session_anchors("Who?", ranked[:2], raw, extra[1:])


def test_real_window_respects_scope_and_cutoff_and_uses_no_extra_model_pairs(authority):
    a = note(authority, "s", "What happened at the festival?", "Sam")
    b = note(authority, "s", "We organized it together.")
    fact = note(authority, "s", "The proceeds went to the food bank.")
    excluded = note(authority, "s", "Not for the archive.")
    end = note(authority, "s", "Thanks for helping.", "Sam")
    future = note(authority, "s", "After the cutoff.")
    other = note(authority, "elsewhere", "Another session.")
    foreign = authority.append_user_turn(SCOPE.model_copy(update={"task_id": "other"}), "private", 2)
    tail = [end, *(note(authority, f"noise-{i}", f"filler {i}") for i in range(10))]
    raw = {t.turn_id: t for t in [a, b, *tail]}
    ranked = [ev(a), ev(b)]
    original = ranked.copy()
    head, trace, batches = ranked.copy(), [], []

    class Scores:
        async def rerank(self, query, documents):
            batches.append(documents)
            return [0.02] * len(documents)

    async def windows(anchors):
        return session_hits(authority, SCOPE, [ev(t) for t in anchors], raw, "Who did Rin help?", "as_of",
                            future.created_at - timedelta(microseconds=1), future.turn_seq, {excluded.turn_id},
                            lambda _: 0.0, radius=SESSION_RADIUS)

    links = asyncio.run(recall_sources(
        Scores(), "Who did Rin help?", ranked, head, raw, [ev(t) for t in tail], [], limit=8, trace=trace,
        session_windows=windows,
    ))
    assert batches == [[t.content for t in tail]]
    assert head == original == ranked[:2]
    assert len(ranked) == 2 + RECALL_CANDIDATES
    assert links == {fact.turn_id: end.turn_id}
    assert [(e.turn_id, e.paired_turn_id) for e in trace if e.stage == "session_recall"] == list(links.items())
    assert not {t.turn_id for t in (excluded, future, other, foreign)}.intersection(e.turn_id for e in ranked)
    assert next(e for e in ranked if e.turn_id == fact.turn_id).rerank_score is None


def test_session_failure_preserves_reranked_pool(repo):
    a, b, c = [note(repo, "s", str(i)) for i in range(3)]
    tail = [c, *(note(repo, str(i), "other") for i in range(9))]
    raw = {t.turn_id: t for t in [a, b, *tail]}
    ranked = [ev(a), ev(b)]
    trace = []

    async def unavailable(anchors):
        raise RuntimeError("transient error")

    class Scores:
        async def rerank(self, query, documents):
            return [0.03] * len(documents)

    links = asyncio.run(recall_sources(Scores(), "Who?", ranked, ranked.copy(), raw, [ev(t) for t in tail], [],
                                       limit=8, trace=trace, session_windows=unavailable))
    assert not links and [e.turn_id for e in ranked[2:]] == [t.turn_id for t in tail]
    assert any(e.drop_reason == "session_recall_unavailable" for e in trace)


def test_personal_session_opener_requires_independent_support(repo):
    start, a, b = [note(repo, "s", x, "user") for x in ("I made two hats.", "Colors", "Patterns")]
    raw = {t.turn_id: t for t in (start, a, b)}
    ranked = [ev(a), ev(b)]
    query = "How many hats did I make?"
    anchors = session_anchors(query, ranked, raw, [])
    hits = [EventHit(start, a.turn_id, 0)]
    assert session_sources(query, anchors, hits, [], {a.turn_id, b.turn_id}) == [(start, a.turn_id)]
    assert not session_sources(query, anchors, hits, [], set(raw))
    assert not session_anchors(query, ranked[:1], raw, [])


def test_open_ended_neighbors_do_not_bridge_unrelated_topics(repo):
    a, b, c, d = [note(repo, "s", str(i)) for i in range(4)]
    raw = {t.turn_id: t for t in (a, b, c, d)}
    anchors = session_anchors("Who?", [ev(a), ev(b)], raw, [d])
    assert not session_sources("Who?", anchors, [EventHit(c, d.turn_id, 0)], [d], {a.turn_id, b.turn_id})


def selected(query, turns, primary, extra, *, links=None, limit=8, pairs=None):
    raw = {t.turn_id: t for t in turns}
    pool = [*primary, *extra]
    before = [e.model_dump() for e in pool]
    result = select_session_evidence(query, pool, primary, raw, pairs or {}, links or {}, limit=limit, extra=extra)
    assert before == [e.model_dump() for e in pool]
    assert len(result) <= limit and len(result) == len({e.turn_id for e in result})
    assert all(item in pool for item in result)
    return [e.turn_id for e in result]


def test_selection_prioritizes_the_full_exchange_without_reordering_candidates(repo):
    filler = [note(repo, "old", f"filler {i}") for i in range(5)]
    answers = [note(repo, "s", text) for text in ("Our first guest was Ana.", "The next was Kai.")]
    witness = note(repo, "s", "Thanks for the details.", "Sam")
    links = {t.turn_id: witness.turn_id for t in answers}
    turns = [*filler, *answers, witness]
    head, extra = list(map(ev, filler)), list(map(ev, [witness, *answers]))
    result = selected("Who did Rin host?", turns, head, extra, links=links)
    assert result[:3] == [t.turn_id for t in filler[:3]]
    assert result[3:5] == [t.turn_id for t in answers]
    assert len(selected("Who did Rina host?", turns, head, extra, links=links)) == len(head)
    assert len(selected("Who did Rin host?", turns, head, extra, links=links, limit=6)) == len(head)


def test_interval_keeps_explicit_dates_and_strong_evidence(repo):
    rows = [note(repo, "s", text, "user") for text in
            ("one", "two", "three", "four", "plain repetition", "I left on July 4.", "high relevance")]
    head = [ev(t) for t in rows[:-1]] + [ev(rows[-1], 0.8)]
    answer = selected("How many days did I stay?", rows, head, [], pairs={rows[0].turn_id: rows[0]})
    assert answer == [t.turn_id for t in rows if t != rows[4]]


def test_event_order_prefers_reports_from_separate_sessions(repo):
    turns = [note(repo, "s", "I visited a temple yesterday.", "user") for _ in range(6)]
    reports = [note(repo, sid, f"I visited a temple in {sid} today.", "user") for sid in ("Vienna", "Rome")]
    result = selected("What is the order of the temples I visited?", [*turns, *reports], list(map(ev, turns)),
                      list(map(ev, reports)), pairs={turns[0].turn_id: turns[0]}, limit=6)
    assert {t.turn_id for t in reports}.issubset(result)


def test_corroboration_uses_another_session_and_the_same_speaker(repo):
    a = note(repo, "s", "I enjoy glassblowing. Glassblowing makes me happy.")
    b = note(repo, "s", "Glassblowing is fun.")
    c = note(repo, "t", "I have a glassblowing studio.", "Sam")
    d = note(repo, "u", "My glassblowing course began yesterday.")
    first = note(repo, "old", "I have hobbies.")
    query = "What activities does Rin enjoy?"
    result = selected(query, [a, b, c, d, first], [ev(first)], [ev(a, 0.1), ev(b), ev(c), ev(d)])
    assert result == [first.turn_id, d.turn_id]


def test_photo_comparison_needs_a_caption_match_and_two_distinct_sessions(repo):
    first = note(repo, "old", "We talked about a trip.")
    a = note(repo, "s", "View. [Shared image caption: a quiet beach]")
    b = note(repo, "s", "Another view. [Shared image caption: the same beach]")
    c = note(repo, "t", "More. [Shared image caption: hills]", "Sam")
    d = note(repo, "u", "Favorite. [Shared image caption: green mountains]")
    turns = [first, a, b, c, d]
    head, extra = [ev(first)], list(map(ev, turns[1:]))
    query = "Does Rin prefer mountains or beaches?"
    assert selected(query, turns, head, extra[:3]) == [first.turn_id]
    assert selected("Does Rin prefer lakes or rivers?", turns, head, extra) == [first.turn_id]
    assert selected(query, turns, head, extra) == [first.turn_id, d.turn_id, a.turn_id]
    assert selected(query, turns, [], extra) == []
