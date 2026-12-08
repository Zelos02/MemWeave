"""Unit and SQLite/PostgreSQL parity tests for Stage 2B cross-session topic MemScenes."""

from __future__ import annotations

import asyncio
import json
import os
from uuid import uuid4

import pytest

from memweave.agent.chat import ChatAgent
from memweave.config import Settings
from memweave.core.budget import (
    L3_TOPIC_SCENE_CAP,
    Assembler,
    TokenCounter,
)
from memweave.core.compactor import Compactor, FakeCompactor
from memweave.core.memory import MemoryService
from memweave.core.scenes import (
    MAX_TOPIC_SCENE_TOKENS,
    TOPIC_SCENE_PREFIX,
    SessionSceneSynthesizer,
    is_topic_scene,
    scene_message_tokens,
    validate_and_ground_topic_scenes,
)
from memweave.llm import FakeConsolidator, FakeEmbedding, FakeLLM, ModelReply
from memweave.schemas import (
    EvidenceTrace,
    MemoryWrite,
    ScenePoint,
    Scope,
    SessionScene,
    SessionSceneSummary,
    TokenUsage,
)
from memweave.storage.base import StorageRepository
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker


@pytest.fixture(params=["sqlite", "postgres"])
def authority(request, tmp_path):
    if request.param == "sqlite":
        repo = SQLiteRepository(tmp_path / "topic_scenes.sqlite")
        repo.initialize()
        yield repo
        repo.close()
        return
    dsn = os.getenv("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("MEMWEAVE_TEST_PG_DSN not configured")
    from memweave.storage.pg_store import PostgresRepository

    repo = PostgresRepository(dsn)
    repo.initialize()
    yield repo
    repo.close()


def _scope(session_id: str = "s1") -> Scope:
    return Scope(
        tenant_id=f"t-{uuid4().hex[:8]}",
        user_id="u1",
        project_id="p1",
        task_id=f"task-{uuid4().hex[:8]}",
        session_id=session_id,
    )


class _ScriptedTopicModel:
    def __init__(self, replies: list[dict]):
        self.replies = list(replies)
        self.calls: list[tuple[str, dict]] = []

    async def complete(self, messages, *, operation: str, temperature=None) -> ModelReply:
        payload = json.loads(messages[-1]["content"])
        self.calls.append((operation, payload))
        reply = self.replies.pop(0) if self.replies else {"topics": []}
        return ModelReply(json.dumps(reply), TokenUsage(prompt_tokens=100, output_tokens=50))


class _FixedReranker:
    def __init__(self, score_fn):
        self.score_fn = score_fn

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        return [float(self.score_fn(query, doc)) for doc in documents]


def _seed_three_sessions(repo: StorageRepository, base: Scope):
    """Create 3 sessions with active turns and clean single-session scenes."""
    turns = []
    scenes = []
    data = [
        ("s1", "2024-01-10", "Property Viewing 1", "Viewed Maple Street apartment in downtown for $420k."),
        ("s2", "2024-01-18", "Property Viewing 2", "Viewed Oak Avenue townhouse with garden for $455k."),
        ("s3", "2024-01-25", "Property Viewing 3", "Viewed Pine Road loft near the subway for $410k."),
    ]
    for sid, sdate, title, text in data:
        sc = base.model_copy(update={"session_id": sid})
        t_u = repo.append_user_turn(sc, text, len(text))
        t_u2 = repo.append_user_turn(sc, f"Noted visit details for {title}.", 32)
        turns.append(t_u)
        scene = repo.upsert_session_scene(
            sc,
            sid,
            session_date=sdate,
            title=title,
            summary_json=SessionSceneSummary(
                title=title,
                points=[ScenePoint(text=text, source_turn_ids=[t_u.turn_id])],
            ),
            source_turn_ids=[t_u.turn_id],
            content=f"{title} ({sdate}): {text}",
            start_turn_seq=t_u.turn_seq,
            end_turn_seq=t_u2.turn_seq,
            dirty=False,
        )
        scenes.append(scene)
    return turns, scenes


def test_topic_scene_validation_enforces_multi_session_and_provenance(tmp_path):
    repo = SQLiteRepository(tmp_path / "val.sqlite")
    repo.initialize()
    try:
        base = _scope("s1")
        turns, scenes = _seed_three_sessions(repo, base)
        ref_map = {
            "S1": (scenes[0], [turns[0].turn_id]),
            "S1_P1": (scenes[0], [turns[0].turn_id]),
            "S2": (scenes[1], [turns[1].turn_id]),
            "S2_P1": (scenes[1], [turns[1].turn_id]),
            "S3_P1": (scenes[2], [turns[2].turn_id]),
        }
        raw = json.dumps({
            "topics": [
                {
                    "slug": "single_session_only",
                    "title": "Single session invalid",
                    "points": [{"text": "Only cites S1.", "source_refs": ["S1_P1"]}],
                },
                {
                    "slug": "Property Viewings!",
                    "title": "Property Viewings Inventory",
                    "points": [
                        {"text": "Viewed Maple Street ($420k) and Oak Avenue ($455k).", "source_refs": ["S1_P1", "S2_P1"]},
                        {"text": "Viewed Pine Road loft ($410k).", "source_refs": ["S3_P1", "BAD_REF"]},
                    ],
                },
            ],
        })
        counter = TokenCounter(calibrated=True)
        grounded = validate_and_ground_topic_scenes(raw, ref_map, counter, language="en")
        assert len(grounded) == 1
        sid, title, date_span, summary, all_tids, content, start_seq, end_seq = grounded[0]
        assert sid == f"{TOPIC_SCENE_PREFIX}property_viewings"
        assert is_topic_scene(sid) is True
        assert date_span == "2024-01-10..2024-01-25"
        assert set(all_tids) == {t.turn_id for t in turns}
        assert start_seq == scenes[0].start_turn_seq
        assert end_seq == scenes[2].end_turn_seq
        assert scene_message_tokens(title, date_span, summary.points, counter, language="en", topic=True) <= MAX_TOPIC_SCENE_TOKENS
    finally:
        repo.close()


def test_topic_scene_synthesis_idempotency_and_obsolete_purge_parity(authority, tmp_path):
    """Verify SQLite + PG16 parity: topic:* synthesis, idempotent skip, auto-dirty on supersede, 0% obsolete leaks."""
    base = _scope("s1")
    turns, _scenes = _seed_three_sessions(authority, base)

    # Record an active memory anchored to s1's turn so superseding it exercises storage auto-dirtying
    m1 = authority.write_memory(
        base,
        MemoryWrite(
            expected_version=0,
            slot_key="target_property_budget",
            value="$420k",
            content="Budget for Maple Street apartment was $420k.",
            memory_type="fact",
            visibility="task",
            source_turn_id=turns[0].turn_id,
            source_turn_seq=turns[0].turn_seq,
        ),
    )
    assert m1.memory is not None

    model = _ScriptedTopicModel([
        {
            "topics": [
                {
                    "slug": "property_viewings",
                    "title": "Property Viewings",
                    "points": [
                        {"text": "Visited Maple Street ($420k), Oak Avenue ($455k), and Pine Road ($410k).", "source_refs": ["S1_P1", "S2_P1", "S3_P1"]},
                    ],
                },
                {
                    "slug": "legacy_slug",
                    "title": "Old Slug",
                    "points": [
                        {"text": "Early viewing summary.", "source_refs": ["S1_P1", "S2_P1"]},
                    ],
                },
            ],
        },
        {
            "topics": [
                {
                    "slug": "property_viewings_v2",
                    "title": "Updated Property Viewings",
                    "points": [
                        {"text": "Visited Oak Avenue ($455k) and Pine Road ($410k).", "source_refs": ["S2_P1", "S3_P1"]},
                    ],
                },
            ],
        },
    ])
    synth = SessionSceneSynthesizer(authority, model, TokenCounter())
    rep1 = asyncio.run(synth.refresh_topic_clusters(base, min_sessions=3))
    assert len(rep1.refreshed) == 2
    assert {s.session_id for s in rep1.refreshed} == {"topic:property_viewings", "topic:legacy_slug"}
    assert len(model.calls) == 1

    # Single-session dirty list MUST ignore topic:* rows
    assert authority.list_dirty_sessions(base, min_turns=2) == []

    # Second call with no changes is strictly idempotent (0 LLM calls)
    rep_noop = asyncio.run(synth.refresh_topic_clusters(base, min_sessions=3))
    assert rep_noop.refreshed == []
    assert len(model.calls) == 1

    # Supersede the memory from s1 -> storage MUST automatically mark topic:* scenes citing turns[0] dirty!
    t_update = authority.append_user_turn(base, "Actually I canceled Maple Street; my budget is now $500k.", 56)
    m2 = authority.write_memory(
        base,
        MemoryWrite(
            expected_version=m1.memory.version,
            slot_key="target_property_budget",
            value="$500k",
            content="Budget is now $500k.",
            memory_type="fact",
            visibility="task",
            source_turn_id=t_update.turn_id,
            source_turn_seq=t_update.turn_seq,
        ),
    )
    assert m2.memory is not None

    clean_after_supersede = [
        s for s in authority.get_session_scenes(base, None, include_dirty=False)
        if is_topic_scene(s)
    ]
    assert clean_after_supersede == []

    # Also verify runtime obsolete-guard purges even if a stale topic:* scene were somehow marked clean
    authority.upsert_session_scene(
        base,
        "topic:stale_leak_check",
        session_date="2024-01-10..2024-01-18",
        title="Stale Topic",
        summary_json=SessionSceneSummary(
            title="Stale Topic",
            points=[ScenePoint(text="Stale $420k info", source_turn_ids=[turns[0].turn_id, turns[1].turn_id])],
        ),
        source_turn_ids=[turns[0].turn_id, turns[1].turn_id],
        content="Stale Topic: Stale $420k info",
        start_turn_seq=turns[0].turn_seq,
        end_turn_seq=turns[1].turn_seq,
        dirty=False,
    )
    vectors = QdrantVectorStore(tmp_path / "qdrant_parity")
    try:
        mem_svc = MemoryService(authority, vectors, FakeEmbedding())
        trace: list[EvidenceTrace] = []
        cands = asyncio.run(mem_svc._prepare_scene_candidates(
            base,
            "How many properties did I view?",
            before_seq=None,
            lexical_scenes=[],
            dense_hits=[],
            trace=trace,
            limit=6,
            include_topics=True,
        ))
        assert not any(s.session_id == "topic:stale_leak_check" for s in cands)
        assert any(ev.drop_reason == "stale_scene_purged" and ev.session_id == "topic:stale_leak_check" for ev in trace)
    finally:
        vectors.close()


def test_topic_scene_online_gating_and_budget_rendering(tmp_path):
    """Normal queries exclude topic:*; counting/profile queries admit topic:* with distinct heading & budget."""
    repo = SQLiteRepository(tmp_path / "online.sqlite")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant_online")
    try:
        base = _scope("s1")
        turns, _scenes = _seed_three_sessions(repo, base)
        topic = repo.upsert_session_scene(
            base,
            "topic:property_viewings",
            session_date="2024-01-10..2024-01-25",
            title="Property Viewings Across Sessions",
            summary_json=SessionSceneSummary(
                title="Property Viewings Across Sessions",
                points=[
                    ScenePoint(
                        text="Viewed 3 properties total: Maple Street ($420k, Jan 10), Oak Avenue ($455k, Jan 18), Pine Road ($410k, Jan 25).",
                        source_turn_ids=[t.turn_id for t in turns],
                    ),
                ],
            ),
            source_turn_ids=[t.turn_id for t in turns],
            content="Property Viewings Across Sessions (2024-01-10..2024-01-25): Viewed 3 properties total: Maple Street, Oak Avenue, Pine Road.",
            start_turn_seq=turns[0].turn_seq,
            end_turn_seq=turns[2].turn_seq,
            dirty=False,
        )

        # Fake reranker gives high score to topic scene on counting/profile queries
        reranker = _FixedReranker(lambda q, doc: 0.72 if "Property Viewings Across Sessions" in doc else 0.55)
        memory = MemoryService(repo, vectors, FakeEmbedding(), reranker=reranker, enable_session_scenes=True)
        asyncio.run(memory.index_session_scenes(base, None, force=True))

        # 1) Normal single-hop query MUST NOT include topic:* scenes
        normal_scenes: list[SessionScene] = []
        asyncio.run(memory.search_joint(
            base,
            "What is the price of Maple Street?",
            mode="current",
            as_of=None,
            before_seq=None,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=False,
            has_history=True,
            scenes_out=normal_scenes,
        ))
        assert not any(is_topic_scene(s) for s in normal_scenes)

        # 2) Counting query (multi_session_agg) MUST admit topic:* scene
        agg_scenes: list[SessionScene] = []
        asyncio.run(memory.search_joint(
            base,
            "How many properties did I view in total?",
            mode="current",
            as_of=None,
            before_seq=None,
            exclude_turn_ids=set(),
            limit=14,
            has_memories=False,
            has_history=True,
            scenes_out=agg_scenes,
        ))
        assert any(s.session_id == "topic:property_viewings" for s in agg_scenes)

        # 3) Profile-agg query MUST admit topic:* scene when it passes strict_topic_cutoff (0.52 vs top1=0.80)
        #    and reject weak off-topic cards (< 0.50)
        modest_reranker = _FixedReranker(lambda q, doc: 0.52 if "Property Viewings Across Sessions" in doc else 0.80)
        memory_modest = MemoryService(repo, vectors, FakeEmbedding(), reranker=modest_reranker, enable_session_scenes=True)
        profile_scenes: list[SessionScene] = []
        asyncio.run(memory_modest.search_joint(
            base,
            "What personality traits describe my house hunting style?",
            mode="current",
            as_of=None,
            before_seq=None,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=False,
            has_history=True,
            scenes_out=profile_scenes,
        ))
        assert any(s.session_id == "topic:property_viewings" for s in profile_scenes)

        weak_reranker = _FixedReranker(lambda q, doc: 0.42 if "Property Viewings Across Sessions" in doc else 0.80)
        memory_weak = MemoryService(repo, vectors, FakeEmbedding(), reranker=weak_reranker, enable_session_scenes=True)
        weak_profile_scenes: list[SessionScene] = []
        asyncio.run(memory_weak.search_joint(
            base,
            "What personality traits describe my house hunting style?",
            mode="current",
            as_of=None,
            before_seq=None,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=False,
            has_history=True,
            scenes_out=weak_profile_scenes,
        ))
        assert not any(s.session_id == "topic:property_viewings" for s in weak_profile_scenes)

        # 4) Assembler renders topic:* with Cross-session topic summary heading and L3_TOPIC_SCENE_CAP
        counter = TokenCounter(calibrated=True)
        assembler = Assembler(counter, max_tokens=8000, output_tokens=500)
        user_turn = repo.append_user_turn(base, "How many properties did I view in total?", 42)
        prompt = assembler.assemble(user_turn, [], [], [], [], [], [], query=user_turn.content)
        assembler.add_session_scenes(prompt, user_turn, [topic], max_scenes=1, query=user_turn.content)
        rendered = "\n".join(msg["content"] for msg in prompt.archival)
        assert "Cross-session topic summary" in rendered
        assert "Property Viewings Across Sessions" in rendered
        assert prompt.telemetry.layers.get("L3", 0) <= L3_TOPIC_SCENE_CAP
    finally:
        vectors.close()
        repo.close()


def test_consolidation_worker_refresh_topic_scenes_fake_mode(tmp_path):
    """ConsolidationWorker.refresh_topic_scenes works end-to-end with FakeConsolidator."""
    repo = SQLiteRepository(tmp_path / "worker.sqlite")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant_worker")
    try:
        base = _scope("s1")
        _seed_three_sessions(repo, base)
        memory = MemoryService(repo, vectors, FakeEmbedding(), enable_session_scenes=True)
        compactor = Compactor(repo, FakeCompactor(), TokenCounter(calibrated=True), Settings(), 0)
        worker = ConsolidationWorker(
            memory, FakeConsolidator(), compactor,
            automatic=False, batch_size=8, idle_seconds=1.0,
        )
        rep = asyncio.run(worker.refresh_topic_scenes(base, min_sessions=3, embed=True))
        assert len(rep.refreshed) >= 1
        assert all(is_topic_scene(s) for s in rep.refreshed)
        # Indexed in scene vectors
        vec_map = vectors.get_scene_vectors(base, [s.scene_id for s in rep.refreshed])
        assert set(vec_map.keys()) == {s.scene_id for s in rep.refreshed}
    finally:
        vectors.close()
        repo.close()
