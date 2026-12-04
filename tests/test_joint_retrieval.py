import asyncio
from threading import Event

import pytest

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.memory import MemoryService
from memweave.llm import LLMDelta
from memweave.schemas import MemoryWrite, Scope, TurnVectorHit, VectorHit
from memweave.storage.sqlite_store import SQLiteRepository


SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="sources")


class SpyEmbedding:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def embed(self, texts):
        self.calls.append(texts)
        if self.fail:
            raise RuntimeError("simulated embedding failure")
        return [[1.0, 0.0] for _ in texts]


def test_joint_retrieval_reranks_memories_and_semantic_turns_once(tmp_path):
    repo = SQLiteRepository(tmp_path / "joint.db")
    repo.initialize()

    def write(turn, slot, content, *, expected_version=0, visibility="task", kind="fact"):
        scope = Scope.model_validate(turn.model_dump())
        return repo.write_memory(scope, MemoryWrite(
            source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, slot_key=slot,
            content=content, value=content, visibility=visibility, memory_type=kind, expected_version=expected_version,
        ), task_state=kind == "task_state").memory

    obsolete = repo.append_user_turn(SCOPE, "video editing budget was 900 dollars", 10)
    write(obsolete, "budget", "video editing budget was 900 dollars", kind="task_state")
    revised = repo.append_user_turn(SCOPE, "video editing budget is now 12 dollars", 10)
    write(revised, "budget", "video editing budget is now 12 dollars", expected_version=1, kind="task_state")
    inherited = repo.append_user_turn(SCOPE.model_copy(update={"task_id": "private"}),
                                      "[Recorded session date: Monday; original speaker: PRIVATE] video editing", 10)
    inherited_memory = write(inherited, "language", "video editing notes in English", visibility="user", kind="preference")
    parent = repo.append_user_turn(SCOPE,
                                   "[Recorded session date: 1:14 pm on 25 May, 2023; original speaker: Melanie]\n"
                                   "I enjoy video editing and photography.", 20)
    memory = write(parent, "hobby", "enjoys video editing and photography")
    raw = repo.append_user_turn(SCOPE, "Her choice of application is Adobe Premiere Pro.", 10)
    l1 = repo.append_user_turn(SCOPE, "already visible to this chat", 10)
    current = repo.append_user_turn(SCOPE, "video editing", 10)
    future = repo.append_user_turn(SCOPE, "created after the current request", 10)
    foreign = repo.append_user_turn(SCOPE.model_copy(update={"user_id": "other"}), "Inaccessible", 10)

    class VectorReturns:
        def __init__(self):
            self.memory_searches = 0

        def search(self, scope, vector, limit):
            self.memory_searches += 1
            return [VectorHit(memory_id=memory.memory_id, version=memory.version, score=0.9)]

        def search_turns(self, scope, vector, limit):
            return [TurnVectorHit(turn_id=turn.turn_id, score=0.9)
                    for turn in (raw, parent, obsolete, l1, current, future, foreign)]

    class JointReranker:
        def __init__(self):
            self.calls = []

        async def rerank(self, query, documents):
            self.calls.append((query, documents))
            return [0.99 if "Premiere Pro" in doc else 0.75 if "enjoys video editing" in doc else 0.1 for doc in documents]

    embedding, reranker, vectors = SpyEmbedding(), JointReranker(), VectorReturns()
    service = MemoryService(repo, vectors, embedding, reranker)

    async def run():
        trace = []
        candidates, selected, sources, pairs = await service.search_joint(
            SCOPE, "video editing", mode="current", as_of=None, before_seq=current.turn_seq,
            exclude_turn_ids={l1.turn_id}, limit=8, has_memories=True, has_history=True,
            trace=trace,
        )
        assert embedding.calls == [["video editing"]]
        [(query, documents)] = reranker.calls
        assert query == "video editing"
        assert any("Melanie" in text and "25 May, 2023" in text and memory.content in text for text in documents)
        assert all("PRIVATE" not in text and "900 dollars" not in text for text in documents)
        assert selected[0] == raw
        assert candidates[0].turn_id == raw.turn_id and candidates[0].dense_rank == 1 and candidates[0].fts_rank is None
        accepted = {item.turn_id for item in candidates}
        assert not accepted.intersection({obsolete.turn_id, l1.turn_id, current.turn_id, future.turn_id, foreign.turn_id})
        assert [item.kind for item in candidates if item.turn_id == parent.turn_id] == ["memory"]
        assert sources[parent.turn_id] == parent and inherited.turn_id not in sources
        assert pairs == {}
        inherited_evidence = next(item for item in candidates if item.memory_id == inherited_memory.memory_id)
        assert inherited_evidence.turn_id is None and inherited_evidence.source_turn_seq is None
        omitted = {(item.drop_reason, item.turn_id) for item in trace if item.disposition == "omitted"}
        assert ("inactive_superseded_guard", obsolete.turn_id) in omitted
        assert ("deduped_source", parent.turn_id) in omitted
        assert ("source_ineligible", None) in omitted
        assert all(item.turn_id not in {foreign.turn_id, future.turn_id, inherited.turn_id} for item in trace)
        for item in candidates:
            assert item.rrf_score == (1 / (60 + item.fts_rank) if item.fts_rank else 0) + (
                1 / (60 + item.dense_rank) if item.dense_rank else 0)

        historic, _, _, _ = await service.search_joint(
            SCOPE, "video editing", mode="as_of", as_of=obsolete.created_at, before_seq=current.turn_seq,
            exclude_turn_ids=set(), limit=8, has_memories=False, has_history=True,
        )
        assert vectors.memory_searches == 2
        assert embedding.calls == [["video editing"], ["video editing"]]
        assert {item.turn_id for item in historic} == {obsolete.turn_id}

    asyncio.run(run())


def test_unindexed_task_uses_raw_fts_without_paying_for_a_query_vector(tmp_path):
    repo = SQLiteRepository(tmp_path / "unindexed.db")
    repo.initialize()
    source = repo.append_user_turn(SCOPE, "Premiere Pro export settings", 5)

    class EmptyIndex:
        def has_turn_vectors(self, scope):
            return False

    embedding = SpyEmbedding()
    service = MemoryService(repo, EmptyIndex(), embedding)
    candidates, selected, _, _ = asyncio.run(service.search_joint(
        SCOPE, "Premiere", mode="current", as_of=None, before_seq=source.turn_seq + 1,
        exclude_turn_ids=set(), limit=8, has_memories=False, has_history=True,
    ))
    assert embedding.calls == []
    assert selected == [source]
    assert candidates[0].fts_rank == 1 and candidates[0].dense_rank is None


class RankedTurns:
    def __init__(self, turns):
        self.turns = turns

    def has_turn_vectors(self, scope):
        return bool(self.turns)

    def search(self, scope, vector, limit):
        return []

    def search_turns(self, scope, vector, limit):
        return [TurnVectorHit(turn_id=turn.turn_id, score=0.5) for turn in self.turns]


def test_joint_retrieval_overlaps_both_lexical_searches_with_a_single_query_embedding(tmp_path):
    memory_fts, turn_fts, provider = Event(), Event(), Event()

    class Repository(SQLiteRepository):
        def search_fts(self, *args, **kwargs):
            memory_fts.set()
            assert provider.wait(3)
            return super().search_fts(*args, **kwargs)

        def search_turns_fts(self, *args, **kwargs):
            turn_fts.set()
            assert provider.wait(3)
            return super().search_turns_fts(*args, **kwargs)

    class ParallelEmbedding(SpyEmbedding):
        async def embed(self, texts):
            provider.set()
            assert all(await asyncio.gather(asyncio.to_thread(memory_fts.wait, 3), asyncio.to_thread(turn_fts.wait, 3)))
            return await super().embed(texts)

    repo = Repository(tmp_path / "parallel.db")
    repo.initialize()
    turn = repo.append_user_turn(SCOPE, "Independent fact", 5)
    embedding = ParallelEmbedding()
    service = MemoryService(repo, RankedTurns([turn]), embedding)
    candidates, _, _, _ = asyncio.run(service.search_joint(
        SCOPE, "request", mode="current", as_of=None, before_seq=None, exclude_turn_ids=set(),
        limit=5, has_memories=True, has_history=True,
    ))
    assert candidates[0].dense_rank == 1
    assert embedding.calls == [["request"]]


def test_joint_retrieval_defers_excess_session_hits_until_other_sessions_get_slots(tmp_path):
    repo = SQLiteRepository(tmp_path / "diversity.db")
    repo.initialize()
    dominant = [repo.append_user_turn(SCOPE, f"Dominant fact {number}", 5) for number in range(5)]
    other = [repo.append_user_turn(SCOPE.model_copy(update={"session_id": session}), "Independent fact", 5)
             for session in ("second", "third")]
    vectors = RankedTurns([*dominant, *other])
    service = MemoryService(repo, vectors, SpyEmbedding())

    async def run():
        options = dict(mode="current", as_of=None, before_seq=None, exclude_turn_ids=set(),
                       limit=5, has_memories=False, has_history=True)
        trace = []
        observed = await service.search_joint(SCOPE, "request", **options, trace=trace)
        assert observed == await service.search_joint(SCOPE, "request", **options)
        candidates, selected, _, _ = observed
        assert selected == [*dominant[:2], *other, dominant[2]]
        assert [item.turn_id for item in candidates] == [turn.turn_id for turn in [*selected, *dominant[3:]]]
        assert [item.dense_rank for item in candidates] == [1, 2, 6, 7, 3, 4, 5]
        assert [(row.turn_id, row.rank) for row in trace if row.drop_reason == "retrieval_limit"] == [
            (dominant[3].turn_id, 6), (dominant[4].turn_id, 7),
        ]
        vectors.turns = dominant
        _, selected, _, _ = await service.search_joint(SCOPE, "request", **options)
        assert selected == dominant

    asyncio.run(run())


@pytest.mark.parametrize(("scores", "expected"), [
    ([0.90, 0.80, 0.25, 0.22, 0.10, 0.09], [0, 1, 4, 2]),
    ([0.40, 0.30, 0.15, 0.14, 0.13, 0.12], [0, 1, 4, 2]),
    ([0.0] * 6, [0, 1, 4, 5, 2, 3]),
    (None, [0, 1, 4, 5, 2, 3]),
], ids=["relative-floor", "absolute-floor", "all-zero", "provider-error"])
def test_joint_retrieval_prunes_only_injection_and_retains_first_three(tmp_path, scores, expected):
    repo = SQLiteRepository(tmp_path / "tail.db")
    repo.initialize()
    other = SCOPE.model_copy(update={"session_id": "other"})
    paired = SCOPE.model_copy(update={"session_id": "paired"})
    prior = repo.append_user_turn(paired, "The original question", 4)
    turns = [repo.append_user_turn(SCOPE, f"Candidate {index}", 3) for index in range(4)]
    turns.extend([repo.append_user_turn(other, "Candidate 4", 3), repo.finish_turn(paired, prior, "Candidate 5", 3)])

    class ScoredReranker:
        async def rerank(self, query, documents):
            if scores is None:
                raise RuntimeError("provider unavailable")
            by_content = {turn.content: score for turn, score in zip(turns, scores, strict=True)}
            return [by_content[document] for document in documents]

    service = MemoryService(repo, RankedTurns(turns), SpyEmbedding(), ScoredReranker())
    trace = []
    candidates, selected, _, pairs = asyncio.run(service.search_joint(
        SCOPE, "request", mode="current", as_of=None, before_seq=None, exclude_turn_ids=set(),
        limit=6, has_memories=False, has_history=True, trace=trace,
    ))

    ranking = [0, 1, 4, 5, 2, 3]
    assert [entry.turn_id for entry in candidates] == [turns[index].turn_id for index in ranking]
    assert [entry.rrf_score for entry in candidates] == [1 / (61 + index) for index in ranking]
    assert candidates[3].paired_turn_id == prior.turn_id
    assert selected == [turns[index] for index in expected]
    assert pairs == ({turns[5].turn_id: prior} if 5 in expected else {})
    assert [entry.turn_id for entry in trace if entry.disposition == "selected"] == [turn.turn_id for turn in selected]
    skipped = [entry for entry in trace if entry.drop_reason == "rerank_tail_pruned"]
    assert [(entry.rank, entry.turn_id, entry.rerank_score) for entry in skipped] == [
        (rank, turns[index].turn_id, scores[index]) for rank, index in enumerate(ranking, 1) if index not in expected
    ]
    if 5 not in expected:
        assert next(entry for entry in skipped if entry.turn_id == turns[5].turn_id).paired_turn_id == prior.turn_id


@pytest.mark.parametrize("legacy_header", [False, True])
def test_joint_retrieval_merges_assistant_pair_and_checks_visibility_and_current_state(tmp_path, legacy_header):
    repo = SQLiteRepository(tmp_path / "paired.db")
    repo.initialize()
    user = repo.append_user_turn(SCOPE, "My former time was 27:12.", 8)
    if legacy_header:
        assistant = repo.append_user_turn(SCOPE, "[Recorded session date: 2023/05/25; original speaker: assistant]\n"
                                         "What an effort!", 13)
    else:
        assistant = repo.finish_turn(SCOPE, user, "What an effort!", 4)
    foreign_session = SCOPE.model_copy(update={"session_id": "other"})
    result = repo.append_user_turn(foreign_session, "My new time was 25:50.", 8)
    vectors = RankedTurns([user, assistant, result])
    service = MemoryService(repo, vectors, SpyEmbedding())

    async def run():
        options = dict(mode="current", as_of=None, before_seq=None, exclude_turn_ids=set(),
                       limit=2, has_memories=False, has_history=True)
        candidates, selected, _, pairs = await service.search_joint(SCOPE, "personal best", **options)
        assert selected == [assistant, result]
        assert pairs == {assistant.turn_id: user}
        assert [(item.turn_id, item.paired_turn_id) for item in candidates] == [
            (assistant.turn_id, user.turn_id), (result.turn_id, None),
        ]
        assert candidates[0].rrf_score == 1 / (60 + 2)
        assert candidates[0].paired_candidate.turn_id == user.turn_id
        assert candidates[0].paired_candidate.dense_rank == 1
        assert candidates[0].paired_candidate.rrf_score == 1 / (60 + 1)

        excluded = options | {"exclude_turn_ids": {user.turn_id}}
        candidates, _, _, pairs = await service.search_joint(SCOPE, "personal best", **excluded)
        assert pairs == {} and all(not item.paired_turn_id for item in candidates)

        for source, expected in [(user, 0), (result, 1)]:
            repo.write_memory(Scope.model_validate(source.model_dump()), MemoryWrite(
                source_turn_id=source.turn_id, source_turn_seq=source.turn_seq, slot_key="recorded-best",
                content=source.content, value=source.content, visibility="task", memory_type="task_state",
                expected_version=expected,
            ), task_state=True)
        current_options = options | {"has_memories": True}
        candidates, selected, _, pairs = await service.search_joint(SCOPE, "personal best", **current_options)
        assert pairs == {} and all(user.turn_id not in {item.turn_id, item.paired_turn_id} for item in candidates)
        assert user not in selected

        history_options = current_options | {"mode": "history"}
        _, _, _, pairs = await service.search_joint(SCOPE, "personal best", **history_options)
        assert pairs == {assistant.turn_id: user}

    asyncio.run(run())


def test_worker_indexes_committed_turn_pairs_and_reuses_vectors_after_failure(tmp_path, caplog):
    embedding = SpyEmbedding()

    class Reply:
        async def stream(self, messages, **options):
            yield LLMDelta(text="助手原话")

    app = create_app(Settings(sqlite_path=tmp_path / "worker.db", qdrant_path=tmp_path / "vectors"),
                     llm=Reply(), embedding=embedding, start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            events = [event async for event in app.state.chat.events(SCOPE, "用户闲聊")]
            done = dict(events)["done"]
            pair = [done["user_turn"], done["assistant_turn"]]
            assert embedding.calls == []
            assert not app.state.memory.vectors.has_turn_vectors(SCOPE)

            embedding.fail = True
            status = await app.state.consolidation.drain(compact=False)
            assert (status["done"], status["failed"]) == (1, 0)
            assert [app.state.memory.repo.get_source_turn(SCOPE, turn.turn_id) for turn in pair] == pair
            assert embedding.calls == [["用户闲聊", "助手原话"]]
            assert "Derived turn index update failed" in caplog.text

            embedding.fail = False
            vectors = await app.state.memory.index_turns(SCOPE, pair, concurrency=2)
            assert vectors == {turn.turn_id: [1.0, 0.0] for turn in pair}
            assert await app.state.memory.index_turns(SCOPE, list(reversed(pair))) == vectors
            assert embedding.calls == [["用户闲聊", "助手原话"], ["用户闲聊", "助手原话"]]

    asyncio.run(run())
