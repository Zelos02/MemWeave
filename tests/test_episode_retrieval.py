import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from memweave.config import Settings
from memweave.core.budget import Assembler, L3_COMPACT_CAP, L3_EPISODE_CAP, TokenCounter
from memweave.core.episodes import EpisodeMatch, build_episodes
from memweave.core.memory import EPISODE_EXTRA_RERANK_SLOTS, MemoryService
from memweave.schemas import EpisodeVectorHit, MemoryWrite, Scope, Turn, TurnVectorHit
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository, _timestamp

SCOPE = Scope(user_id="person", project_id="project", task_id="task", session_id="session")
NOW = datetime(2024, 1, 1, tzinfo=UTC)


def _turn(seq, content=None, *, scope=SCOPE):
    return Turn(**scope.model_dump(exclude={"agent_id"}), turn_id=f"turn-{seq}", turn_seq=seq, role="user",
                content=content if content is not None else f"Original material at turn {seq}.",
                token_count=seq, created_at=NOW + timedelta(days=seq))


class SpyEmbedding:
    def __init__(self):
        self.calls = []

    async def embed(self, texts):
        self.calls.append(texts)
        return [[1.0, 0.0] for _ in texts]


class SpyReranker:
    def __init__(self):
        self.calls = []

    async def rerank(self, query, documents):
        self.calls.append((query, documents))
        return [0.95 if "\n\n" in text else 0.8 for text in documents]


def _record(repo, content, days, *, scope=SCOPE):
    with repo._connection(write=True) as connection:
        return repo._insert_turn(connection, scope, "user", content, 10, _timestamp(NOW + timedelta(days=days)))


@pytest.mark.parametrize(("size", "starts"), [
    (0, []), (1, [1]), (3, [1]), (4, [1]), (5, [1, 2]), (6, [1, 3]), (7, [1, 3, 4]), (8, [1, 3, 5]),
])
def test_sliding_windows_preserve_source_text_and_cover_tail(size, starts):
    header = "[Recorded session date: May 2023; original speaker: Jo]\nPhoto: a red dye sample.  "
    real = [_turn(seq, header if seq == 1 else None) for seq in range(1, size + 1)]
    noise = [_turn(98, " \t\n"), _turn(99, scope=SCOPE.model_copy(update={"session_id": "other"}))]

    episodes = build_episodes(SCOPE, [*noise, *reversed(real)])

    assert [episode.start_turn_seq for episode in episodes] == starts
    assert [episode.episode_id for episode in episodes] == [
        item.episode_id for item in build_episodes(SCOPE.model_copy(update={"agent_id": "another"}), real)
    ]
    assert len({item.episode_id for item in episodes}) == len(episodes)
    for start, item in zip(starts, episodes, strict=True):
        sources = real[start - 1:start + 3]
        assert item.turn_ids == [turn.turn_id for turn in sources]
        assert item.created_at == sources[-1].created_at and item.end_turn_seq == sources[-1].turn_seq
        assert item.content == "\n\n".join(turn.content for turn in sources)
        assert item.token_count == sum(turn.token_count for turn in sources)
    if episodes:
        assert episodes[-1].end_turn_seq == size


def test_episode_switch_reads_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("MEMWEAVE_ENABLE_EPISODE_INDEX", raising=False)
    assert not Settings().enable_episode_index
    assert not Settings.from_env(tmp_path / "missing.env").enable_episode_index
    monkeypatch.setenv("MEMWEAVE_ENABLE_EPISODE_INDEX", "true")
    assert Settings.from_env(tmp_path / "missing.env").enable_episode_index


def test_episode_backfill_is_idempotent_and_incremental_replaces_only_the_tail(tmp_path):
    repo = SQLiteRepository(tmp_path / "db.sqlite")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "vectors")
    embedding = SpyEmbedding()
    service = MemoryService(repo, vectors, embedding, enable_episode_index=True)
    other = SCOPE.model_copy(update={"session_id": "earlier"})
    for seq in range(1, 6):
        _record(repo, f"Main session source {seq}", seq)
    _record(repo, "Second session source", 6, scope=other)

    async def run():
        assert await service.backfill_episode_index(SCOPE, embed=False) == 3
        assert embedding.calls == [] and not vectors.has_episode_vectors(SCOPE)
        first, former_tail = repo.list_session_episodes(SCOPE)
        earlier, = repo.list_session_episodes(other)
        assert await service.backfill_episode_index(SCOPE) == 3
        assert {text for call in embedding.calls for text in call} == {first.content, former_tail.content, earlier.content}
        calls = list(embedding.calls)
        assert await service.backfill_episode_index(SCOPE) == 3
        assert embedding.calls == calls

        latest = _record(repo, "A newly written source", 7)
        assert await service.refresh_episode_index(SCOPE) == 2
        stable, tail = repo.list_session_episodes(SCOPE)
        assert stable == first and tail.turn_ids[-1] == latest.turn_id
        assert embedding.calls == [*calls, [tail.content]]
        assert set(vectors.get_episode_vectors(SCOPE, [item.episode_id for item in (first, former_tail, tail, earlier)])) == {
            first.episode_id, tail.episode_id, earlier.episode_id,
        }
        assert await service.refresh_episode_index(SCOPE) == 2
        assert embedding.calls == [*calls, [tail.content]]

    try:
        asyncio.run(run())
    finally:
        vectors.close()


def test_episode_filters_every_member_and_keeps_existing_rerank_prefix(tmp_path, monkeypatch):
    repo = SQLiteRepository(tmp_path / "db.sqlite")
    repo.initialize()
    other = SCOPE.model_copy(update={"session_id": "other-session"})
    foreign = SCOPE.model_copy(update={"task_id": "private"})
    old = _record(repo, "Project obsolete amount 900", 1)
    valid = _record(repo, "Project verified amount 12", 3)
    working = _record(repo, "Project working-only content", 2)
    late = _record(repo, "Project after timestamp", 4)
    future = _record(repo, "Project beyond sequence", 2)
    wrong_session = _record(repo, "Other-session secret", 2, scope=other)
    out_of_scope = _record(repo, "Out-of-task secret", 2, scope=foreign)
    for version, turn in enumerate((old, valid)):
        repo.write_memory(SCOPE, MemoryWrite(
            source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, content=turn.content, value=turn.content,
            slot_key="budget", memory_type="task_state", visibility="task", expected_version=version,
        ), task_state=True)
    episode, _ = build_episodes(SCOPE, [old, valid, working, late, future])
    corrupted = episode.model_copy(update={
        "turn_ids": [old.turn_id, valid.turn_id, working.turn_id, late.turn_id, future.turn_id,
                     wrong_session.turn_id, out_of_scope.turn_id],
        "content": "Stored text must not be used",
    })
    monkeypatch.setattr(repo, "get_episodes", lambda scope, ids: [corrupted])
    monkeypatch.setattr(repo, "search_episodes_fts", lambda scope, query, limit: [corrupted])

    class Vectors:
        def has_turn_vectors(self, scope):
            return True

        def search_turns(self, scope, vector, limit):
            return [TurnVectorHit(turn_id=turn.turn_id, score=0.9) for turn in (old, valid, working, late, future)]

        def search(self, scope, vector, limit):
            return []

        def search_episodes(self, scope, vector, limit):
            assert vector == [1.0, 0.0]
            return [EpisodeVectorHit(episode_id=episode.episode_id, score=0.9)]

    reranker = SpyReranker()
    embedding = SpyEmbedding()
    service = MemoryService(repo, Vectors(), embedding, reranker)

    async def run():
        options = dict(before_seq=future.turn_seq, as_of=valid.created_at, exclude_turn_ids={working.turn_id},
                       limit=8, has_memories=True, has_history=True)
        off_trace, on_trace = [], []
        baseline = await service.search_joint(SCOPE, "project", mode="current", trace=off_trace, **options)
        service.enable_episode_index = True
        candidates, selected, _, _ = await service.search_joint(SCOPE, "project", mode="current", trace=on_trace, **options)
        assert embedding.calls == [["project"], ["project"]]
        assert [item for item in candidates if item.kind != "episode"] == baseline[0]
        assert [item for item in selected if not isinstance(item, EpisodeMatch)] == baseline[1]
        assert len(reranker.calls) == 2
        assert reranker.calls[1][1] == [*reranker.calls[0][1], valid.content]
        blocks = [item for item in candidates if item.kind == "episode"]
        assert [(item.episode_turn_ids, item.content, item.fts_rank, item.dense_rank) for item in blocks] == [
            ([valid.turn_id], valid.content, 1, 1),
        ]
        assert [item.model_dump() for item in on_trace if item.stage == "pre_rerank" and item.episode_id is None] == [
            item.model_dump() for item in off_trace if item.stage == "pre_rerank"
        ]
        assert any(item.stage == "episode_eligibility" and item.turn_id == old.turn_id
                   and item.drop_reason == "inactive_superseded_guard" for item in on_trace)
        assert not any(item.turn_id in {late.turn_id, future.turn_id, wrong_session.turn_id, out_of_scope.turn_id}
                       for item in on_trace if item.stage.startswith("episode_"))
        historic, _, _, _ = await service.search_joint(SCOPE, "project", mode="as_of", **options)
        assert next(item.episode_turn_ids for item in historic if item.kind == "episode") == [old.turn_id, valid.turn_id]

    asyncio.run(run())


def test_episode_pool_has_six_supplemental_slots_without_replacing_legacy_candidates(tmp_path):
    repo = SQLiteRepository(tmp_path / "db.sqlite")
    repo.initialize()
    for session in range(8):
        scope = SCOPE.model_copy(update={"session_id": str(session)})
        for turn in range(2):
            _record(repo, f"Project entry {session}/{turn}", session * 2 + turn, scope=scope)
    reranker = SpyReranker()
    class EmptyVectors:
        def has_turn_vectors(self, scope):
            return False

    service = MemoryService(repo, EmptyVectors(), SpyEmbedding(), reranker, enable_episode_index=True)

    async def run():
        await service.backfill_episode_index(SCOPE, embed=False)
        trace = []
        await service.search_joint(SCOPE, "project", mode="current", as_of=None, before_seq=None,
                                   exclude_turn_ids=set(), limit=8, has_memories=False, has_history=True, trace=trace)
        prepool = [item for item in trace if item.stage == "pre_rerank"]
        assert len([item for item in prepool if item.episode_id is None]) == 16
        assert len([item for item in prepool if item.episode_id is not None]) == EPISODE_EXTRA_RERANK_SLOTS == 6
        assert len(reranker.calls) == 1 and len(reranker.calls[0][1]) == 22

    asyncio.run(run())


def test_episode_assembly_dedupes_raw_working_and_adjacent_sources_within_budget():
    user = _turn(20, "What is in the project records?")
    anchor = _turn(5)
    working = _turn(2)
    covered = _turn(6, "[Recorded session date: 2024-01-07; original speaker: Jo]\nPhoto: red dye.")
    other = SCOPE.model_copy(update={"session_id": "older"})
    next_session = _turn(8, scope=other)
    wrong_session = _turn(7, "Do not render an out-of-block session.", scope=other)
    oversized = _turn(9, "a" * (L3_EPISODE_CAP + 1))
    assembler = Assembler(TokenCounter(), 4096, 640)
    prompt = assembler.assemble(user, [], [working], [], [], [], [], trace=[])
    episode = EpisodeMatch("episode-a", SCOPE.session_id, (working, anchor, covered, wrong_session, oversized))
    overlap = EpisodeMatch("episode-b", SCOPE.session_id, (covered,))

    assembler.add_archival(prompt, user, [anchor, episode, overlap, covered, next_session], {},
                           adjacent_turns={anchor.turn_id: [covered]}, compact=True)

    injected = [item for item in prompt.telemetry.injected if item.kind == "turn"]
    assert [item.turn_id for item in injected] == [working.turn_id, anchor.turn_id, covered.turn_id, next_session.turn_id]
    assert injected[2].episode_id == "episode-a" and injected[2].content == covered.content
    assert any(covered.created_at.isoformat()[:10] in message["content"] for message in prompt.archival)
    assert prompt.telemetry.layers["L3"] <= L3_COMPACT_CAP
    trace = prompt.telemetry.evidence_trace
    assert any(item.stage == "adjacent_assembly" and item.drop_reason == "deduped_source" for item in trace)
    assert any(item.stage == "episode_assembly" and item.drop_reason == "episode_budget_cap" for item in trace)
    assert not prompt.telemetry.truncated_turn_ids


def test_episode_assembly_prioritizes_matched_question_and_reply_under_budget():
    user = _turn(20, "What is Caroline excited about in the adoption process?")
    setup_1 = _turn(1, "Melanie shared a long update about morning routines and errands. " * 6)
    setup_2 = _turn(2, "Caroline replied with general small talk about weekend weather and errands. " * 6)
    question = _turn(3, "Melanie: Anything you're excited for in the adoption process?")
    reply = _turn(4, "Caroline: I'm thrilled to make a family for kids who need one.")
    assembler = Assembler(TokenCounter(calibrated=True), 4096, 2048)
    prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    episode = EpisodeMatch("episode-qa", SCOPE.session_id, (setup_1, setup_2, question, reply))

    assembler.add_archival(prompt, user, [episode], {}, compact=True)

    injected = [item.turn_id for item in prompt.telemetry.injected if item.kind == "turn"]
    assert injected == [question.turn_id, reply.turn_id]
    assert prompt.telemetry.layers["L3"] <= L3_EPISODE_CAP
