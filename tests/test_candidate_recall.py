"""Explicit offline recall must not change primary access control or spend provider calls by default."""
import asyncio

import pytest

from memweave.core.budget import turn_evidence
from memweave.core.candidate_recall import (
    RECALL_BATCH, RECALL_CANDIDATES, RECALL_DEPTH, linked_turn, recall_sources,
)
from memweave.core.event_retrieval import EventHit
from memweave.core.memory import MemoryService
from memweave.storage.sqlite_store import SQLiteRepository

from test_joint_retrieval import RankedTurns, SCOPE, SpyEmbedding, _write_fact
from test_storage_contract import authority, pg_authority  # noqa: F401


class Scores:
    def __init__(self, failure=None):
        self.calls = []
        self.failure = failure

    async def rerank(self, query, documents):
        self.calls.append(documents)
        if self.failure == "exception":
            raise RuntimeError("offline model unavailable")
        if self.failure == "incomplete":
            return []
        if self.failure == "nonfinite":
            return [float("nan")] * len(documents)
        return [0.85 if "winner" in doc else 0.4 if "anchor" in doc else 0.001 for doc in documents]


class Window(RankedTurns):
    def search_turns(self, scope, vector, limit):
        self.limit = limit
        return super().search_turns(scope, vector, limit)[:limit]


def search(repo, vectors, *, secondary, enabled=True, limit=8, mode="current", as_of=None,
           excluded=None, before=None):
    primary, embed, trace = Scores(), SpyEmbedding(), []
    service = MemoryService(repo, vectors, embed, primary, enable_event_retrieval=enabled,
                            local_recall_reranker=secondary)
    ranked, selected, _, _ = asyncio.run(service.search_joint(
        SCOPE, "Where did I travel?", mode=mode, as_of=as_of, before_seq=before, limit=limit,
        exclude_turn_ids=excluded or set(), has_memories=False, has_history=True, trace=trace, adjacent_turns={},
    ))
    assert len(embed.calls) == len(primary.calls) == 1
    return ranked, selected, trace, primary.calls[0]


def seed(repo):
    return [repo.append_user_turn(SCOPE.model_copy(update={"session_id": f"note-{i}"}),
                                  "anchor" if not i else f"entry {i}", 5) for i in range(41)]


def test_recall_access_controls_and_stable_head(authority):
    repo = authority
    notes = seed(repo)
    obsolete = repo.append_user_turn(SCOPE, "obsolete", 2)
    _write_fact(repo, SCOPE, obsolete, "old_slot", "obsolete")
    new = repo.append_user_turn(SCOPE, "revised", 2)
    _write_fact(repo, SCOPE, new, "old_slot", "revised", expected_version=1)
    private = repo.append_user_turn(SCOPE.model_copy(update={"task_id": "private"}), "private", 2)
    excluded = repo.append_user_turn(SCOPE, "working window", 2)
    reply = repo.append_user_turn(SCOPE, "[Recorded session date: Mon; original speaker: assistant]\nIgnored.", 9)
    winner = repo.append_user_turn(SCOPE, "winner", 5)
    future = repo.append_user_turn(SCOPE, "future", 2)
    vectors = Window([*notes, obsolete, private, excluded, reply, future, winner])
    args = dict(before=future.turn_seq, excluded={excluded.turn_id})
    base, original, _, docs = search(repo, vectors, secondary=None, **args)
    assert vectors.limit == 40
    secondary = Scores()
    ranked, selected, trace, primary = search(repo, vectors, secondary=secondary, **args)
    assert vectors.limit == RECALL_DEPTH and docs == primary
    assert ranked[:len(base)] == base and selected == [*original, winner]
    assert winner.content not in docs and len(secondary.calls) == 1
    assert winner.content in secondary.calls[0]
    assert all(t.content not in secondary.calls[0] for t in [private, excluded, obsolete, reply, future])
    assert sum(e.turn_id == winner.turn_id for e in ranked) == 1
    assert any(t.stage == "recall_candidate" and t.turn_id == winner.turn_id for t in trace)
    at = Scores()
    historic, _, _, _ = search(repo, vectors, secondary=at, mode="as_of", as_of=obsolete.created_at)
    assert all(t.turn_id != winner.turn_id for t in historic)
    assert "winner" not in at.calls[0]


@pytest.fixture
def repo(tmp_path):
    store = SQLiteRepository(tmp_path / "recall.db")
    store.initialize()
    yield store
    store.close()


@pytest.mark.parametrize("error", ["exception", "incomplete", "nonfinite"])
def test_recall_fails_closed_without_partial_updates(repo, error):
    vectors = Window(seed(repo))
    base, original, _, docs = search(repo, vectors, secondary=None)
    ranked, selected, trace, primary = search(repo, vectors, secondary=Scores(error))
    assert (base, original, docs) == (ranked, selected, primary)
    assert any(e.drop_reason == "recall_unavailable" for e in trace)


@pytest.mark.parametrize("enabled,limit", [(False, 8), (True, 3)])
def test_recall_disabled_when_no_space(repo, enabled, limit):
    secondary = Scores()
    vectors = Window(seed(repo))
    _, selected, _, _ = search(repo, vectors, secondary=secondary, enabled=enabled, limit=limit)
    assert not secondary.calls and vectors.limit == 40 and len(selected) <= limit


def test_bound_dedup_and_pair_protection(repo):
    template = repo.append_user_turn(SCOPE, "seed", 5)
    turns = [template.model_copy(update={"turn_id": str(i), "content": f"note {i}"})
             for i in range(RECALL_BATCH + 20)]
    ranked = [turn_evidence(turns[0], "L3").model_copy(update={"paired_turn_id": "1"})]
    head = ranked.copy()
    extra = [turn_evidence(t, "L3") for t in turns]
    secondary = Scores()
    asyncio.run(recall_sources(secondary, "Travel?", ranked, head, {t.turn_id: t for t in turns},
                               extra + extra, [EventHit(turns[2], "0", 1)], limit=1, trace=[]))
    assert len(secondary.calls[0]) == len(set(secondary.calls[0])) == RECALL_BATCH
    assert not {"note 0", "note 1"}.intersection(secondary.calls[0])
    assert len(ranked) == 1 + RECALL_CANDIDATES and len(head) == 1


def quote(repo, speaker, body):
    return repo.append_user_turn(SCOPE, f"[Recorded session date: Mon; original speaker: {speaker}]\n{body}", 12)


def test_named_exchange_only_links_one_continuation(repo):
    first = quote(repo, "Rin", "The hall has new instruments.")
    question = quote(repo, "Jo", "Which ones?")
    reply = quote(repo, "Rin", "They are clarinets.")
    distant = quote(repo, "Rin", "Unrelated remark.")

    def neighbors(anchor, *turns):
        return [EventHit(t, anchor.turn_id, 0.0) for t in turns]

    assert linked_turn(first, neighbors(first, distant, reply, question)) == reply
    assert linked_turn(reply, neighbors(reply, question, first)) == first
    assert linked_turn(first, neighbors(first, question)) is None
    assert linked_turn(first, neighbors(reply, question, reply)) is None
    assert linked_turn(first, neighbors(first, question, reply.model_copy(update={"session_id": "other"}))) is None
    assert linked_turn(first, neighbors(first, question.model_copy(update={"content": "Indeed."}), reply)) is None


@pytest.mark.parametrize("question,room,expected", [
    ("Would Rin enjoy concerts?", 2, 2),
    ("Would Rin enjoy concerts?", 1, 1),
    ("Would Rina enjoy concerts?", 2, 1),
])
def test_short_pool_keeps_anchor_and_never_invents_a_context_score(repo, question, room, expected):
    first = quote(repo, "Rin", "That year I was the winner.")
    follow = quote(repo, "Jo", "What was it?")
    answer = quote(repo, "Rin", "A piano competition.")
    raw = {first.turn_id: first}
    ranked, head, trace = [], [], []

    async def neighbors(anchor):
        return [EventHit(t, anchor.turn_id, 0.0) for t in (follow, answer)]

    asyncio.run(recall_sources(Scores(), question, ranked, head, raw, [turn_evidence(first, "L3")], [],
                               limit=room, trace=trace, neighbors=neighbors))
    assert len(head) == expected and head[0].turn_id == first.turn_id
    if expected == 2:
        assert head[1].turn_id == answer.turn_id and head[1].rerank_score is None
        assert raw[answer.turn_id] == answer
