"""Tests for MemWeave v4.9: MemScene dense vectors, batched rerank, dual-entity graph, and multi-hop recall."""

from __future__ import annotations

import asyncio
from pathlib import Path

from qdrant_client import QdrantClient

from memweave.core.budget import Assembler, TokenCounter
from memweave.core.graph import personalize_entity_graph
from memweave.core.memory import GRAPH_EXTRA_RERANK_SLOTS, MemoryService
from memweave.schemas import (
    EntityEdge,
    MemoryWrite,
    ScenePoint,
    Scope,
    SessionSceneSummary,
)
from memweave.storage import qdrant_store
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository

SCOPE = Scope(user_id="u-v49", project_id="p-v49", task_id="t-v49", session_id="s-live")
OTHER_SCOPE = Scope(user_id="u-v49", project_id="p-v49", task_id="t-other", session_id="s-live")


class _FixedEmbedding:
    """Deterministic keyword embedding with call counter."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        out = []
        for text in texts:
            low = text.casefold()
            v0 = 1.0 if any(k in low for k in ("coastal", "beach", "ocean", "shore")) else 0.05
            v1 = 1.0 if any(k in low for k in ("mountain", "hike", "trail", "campfire")) else 0.05
            v2 = 1.0 if any(k in low for k in ("paint", "sunset", "canvas", "art")) else 0.05
            out.append([v0, v1, v2, 0.1])
        return out


class _SpyReranker:
    """Reranker that records call count and scores documents by keyword map."""

    def __init__(self, score_fn) -> None:
        self.score_fn = score_fn
        self.calls: list[list[str]] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls.append(list(documents))
        return [float(self.score_fn(query, doc)) for doc in documents]


def _make_scene(repo: SQLiteRepository, scope: Scope, session_id: str, title: str, text: str, turn_ids: list[str], start_seq: int, end_seq: int):
    summary = SessionSceneSummary(title=title, points=[ScenePoint(text=text, source_turn_ids=turn_ids)])
    content = f"{title}: {text}"
    return repo.upsert_session_scene(
        scope,
        session_id=session_id,
        title=title,
        session_date="2023/05/08",
        summary_json=summary,
        source_turn_ids=turn_ids,
        content=content,
        start_turn_seq=start_seq,
        end_turn_seq=end_seq,
    )


def test_scene_vectors_qdrant_crud_scope_isolation_and_remote_alias(tmp_path: Path, monkeypatch):
    repo = SQLiteRepository(tmp_path / "scene-vec.db")
    repo.initialize()
    t1 = repo.append_user_turn(SCOPE.model_copy(update={"session_id": "s1"}), "John walked near the ocean shore.", 8)
    t2 = repo.append_user_turn(OTHER_SCOPE.model_copy(update={"session_id": "s1"}), "Private foreign turn.", 6)
    scene = _make_scene(repo, SCOPE, "s1", "Coastal life", "John enjoys the ocean shore.", [t1.turn_id], t1.turn_seq, t1.turn_seq)
    foreign = _make_scene(repo, OTHER_SCOPE, "s1", "Foreign", "Foreign secret scene.", [t2.turn_id], t2.turn_seq, t2.turn_seq)

    vectors = QdrantVectorStore(tmp_path / "qdrant")
    try:
        assert not vectors.has_scene_vectors()
        assert vectors.search_scenes(SCOPE, [1.0, 0.0, 0.0, 0.1], 5) == []
        assert vectors.upsert_scenes([(scene, [1.0, 0.0, 0.0, 0.1]), (foreign, [0.0, 1.0, 0.0, 0.1])]) == 2
        assert vectors.has_scene_vectors() and vectors.has_scene_vectors(SCOPE)
        hits = vectors.search_scenes(SCOPE, [1.0, 0.0, 0.0, 0.1], 5)
        assert [h.scene_id for h in hits] == [scene.scene_id]
        got = vectors.get_scene_vectors(SCOPE, [scene.scene_id, foreign.scene_id])
        assert set(got) == {scene.scene_id}
        vectors.delete_scenes(SCOPE, [scene.scene_id])
        assert not vectors.has_scene_vectors(SCOPE)
        assert vectors.has_scene_vectors(OTHER_SCOPE)
        assert vectors.rebuild_scenes([(scene, [1.0, 0.0, 0.0, 0.1])], 4) == 1
        assert vectors.has_scene_vectors(SCOPE) and not vectors.has_scene_vectors(OTHER_SCOPE)
    finally:
        vectors.close()

    client = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store, "QdrantClient", lambda **_: client)
    remote = QdrantVectorStore(tmp_path / "unused", url="https://qdrant.test", collection="contract")
    try:
        remote.upsert_turn(t1, [1.0, 0.0])
        remote.upsert_scenes([(scene, [0.0, 1.0])])
        assert {a.alias_name for a in client.get_aliases().aliases} == {"contract_turns", "contract_scenes"}
        assert remote.rebuild_scenes([], None) == 0
        assert not remote.has_scene_vectors()
        assert remote.has_turn_vectors()
    finally:
        remote.close()
        repo.close()


def test_search_joint_batches_scene_dense_and_rerank_with_zero_extra_calls_and_stale_purge(tmp_path: Path):
    repo = SQLiteRepository(tmp_path / "scene-batch.db")
    repo.initialize()
    s1 = SCOPE.model_copy(update={"session_id": "s1"})
    s2 = SCOPE.model_copy(update={"session_id": "s2"})
    t_coast = repo.append_user_turn(s1, "John visits the shore every weekend.", 8)
    t_stale = repo.append_user_turn(s2, "John lives in Denver near the ocean.", 8)
    t_update = repo.append_user_turn(s2, "Actually John moved to Seattle.", 6)

    # Create a superseded memory on t_stale so t_stale enters inactive_source_turn_ids.
    m_old = repo.write_memory(s2, MemoryWrite(
        slot_key="city", content="John lives in Denver", value="Denver",
        visibility="task", memory_type="fact", expected_version=0,
        source_turn_id=t_stale.turn_id, source_turn_seq=t_stale.turn_seq,
    ))
    repo.write_memory(s2, MemoryWrite(
        slot_key="city", content="John lives in Seattle", value="Seattle",
        visibility="task", memory_type="fact", expected_version=m_old.memory.version,
        source_turn_id=t_update.turn_id, source_turn_seq=t_update.turn_seq,
    ))

    # Build clean scene (no literal "beach" word — only "shore"/"ocean" so dense vector finds it!)
    clean_scene = _make_scene(repo, SCOPE, "s1", "Weekend coast", "John enjoys the ocean shore regularly.", [t_coast.turn_id], t_coast.turn_seq, t_coast.turn_seq)
    # Build stale scene referencing superseded t_stale (force clean flag=0 to test online purge!)
    stale_scene = _make_scene(repo, SCOPE, "s2", "Old city", "John lived near Denver ocean.", [t_stale.turn_id], t_stale.turn_seq, t_stale.turn_seq)

    embedding = _FixedEmbedding()
    reranker = _SpyReranker(lambda q, doc: 0.85 if "ocean shore" in doc else 0.62 if "Seattle" in doc else 0.30)
    vectors = QdrantVectorStore(tmp_path / "qdrant")
    service = MemoryService(repo, vectors, embedding, reranker, enable_session_scenes=True)
    try:
        async def _run():
            await service.index_turns(SCOPE, [t_coast, t_update])
            indexed = await service.index_session_scenes(SCOPE, [clean_scene, stale_scene], force=True)
            assert indexed == 2
            embedding.calls.clear()
            reranker.calls.clear()
            scenes_out = []
            trace = []
            # Query uses "beach" (zero FTS overlap with "ocean shore", hit strictly via dense scene vector!)
            await service.search_joint(
                SCOPE, "Does John like the beach?", mode="current", as_of=None, before_seq=None,
                exclude_turn_ids=set(), limit=6, has_memories=True, has_history=True,
                trace=trace, scenes_out=scenes_out,
            )
            return scenes_out, trace

        scenes_out, trace = asyncio.run(_run())
        # Zero extra embedding calls and zero extra reranker calls!
        assert len(embedding.calls) == 1
        assert len(reranker.calls) == 1
        # Only the clean scene survived; the stale scene was purged and marked dirty!
        assert [s.scene_id for s in scenes_out] == [clean_scene.scene_id]
        assert any(t.stage == "session_scene" and t.drop_reason == "stale_scene_purged" and t.scene_id == stale_scene.scene_id for t in trace)
        reloaded = repo.get_session_scenes(SCOPE, ["s2"], include_dirty=True)
        assert reloaded and reloaded[0].dirty is True
    finally:
        vectors.close()
        repo.close()


def test_dual_entity_graph_boosts_intersection_and_balances_speakers():
    edges: list[EntityEdge] = []
    # Caroline has 8 painting/general turns; Melanie has 2 painting turns; one turn links BOTH!
    for i in range(1, 9):
        edges.append(EntityEdge(
            entity_id="e-caroline", canonical_name="Caroline", norm_key="caroline",
            target_kind="turn", target_id=f"c-{i}", source_turn_seq=i, weight=1.0, entity_degree=10,
        ))
    for i in range(1, 3):
        edges.append(EntityEdge(
            entity_id="e-melanie", canonical_name="Melanie", norm_key="melanie",
            target_kind="turn", target_id=f"m-{i}", source_turn_seq=20 + i, weight=1.0, entity_degree=40,
        ))
    # Shared intersection target linked to BOTH Caroline and Melanie
    edges.append(EntityEdge(
        entity_id="e-caroline", canonical_name="Caroline", norm_key="caroline",
        target_kind="turn", target_id="shared-1", source_turn_seq=30, weight=0.6, entity_degree=10,
    ))
    edges.append(EntityEdge(
        entity_id="e-melanie", canonical_name="Melanie", norm_key="melanie",
        target_kind="turn", target_id="shared-1", source_turn_seq=30, weight=0.6, entity_degree=40,
    ))

    balanced = personalize_entity_graph(
        edges, {"caroline", "melanie"}, [], limit=GRAPH_EXTRA_RERANK_SLOTS, balance_multi_entity=True,
    )
    top_ids = [hit.target[1] for hit in balanced]
    # Intersection hit rises to #1, and BOTH speakers are represented inside top-6!
    assert top_ids[0] == "shared-1"
    assert any(tid.startswith("c-") for tid in top_ids)
    assert any(tid.startswith("m-") for tid in top_ids)


def test_multihop_query_softens_shortlist_tail_pruning(tmp_path: Path):
    repo = SQLiteRepository(tmp_path / "multihop-tail.db")
    repo.initialize()
    turns = [
        repo.append_user_turn(SCOPE, f"Melanie hiking activity item {i}", 6)
        for i in range(5)
    ]
    scores_by_idx = [0.96, 0.90, 0.85, 0.28, 0.10]

    def _score(_q: str, doc: str) -> float:
        for i, t in enumerate(turns):
            if doc == t.content:
                return scores_by_idx[i]
        return 0.05

    class _AllTurnsStore:
        def search(self, scope, vector, limit):
            return []

        def search_turns(self, scope, vector, limit):
            from memweave.schemas import TurnVectorHit
            return [TurnVectorHit(turn_id=t.turn_id, score=0.9 - i * 0.05) for i, t in enumerate(turns)]

        def has_turn_vectors(self, scope=None):
            return True

    service = MemoryService(repo, _AllTurnsStore(), _FixedEmbedding(), _SpyReranker(_score))
    # Single-hop query with adjacent_turns: cutoff = max(0.20, 0.96*0.35) = 0.336 -> 0.28 is pruned!
    _, single_selected, _, _ = asyncio.run(service.search_joint(
        SCOPE, "hiking activity", mode="current", as_of=None, before_seq=None,
        exclude_turn_ids=set(), limit=5, has_memories=False, has_history=True, adjacent_turns={},
    ))
    assert turns[3] not in single_selected

    # Multi-hop query ("What activities has Melanie done?"): cutoff = max(0.15, 0.96*0.25) = 0.24 -> 0.28 survives!
    _, multi_selected, _, _ = asyncio.run(service.search_joint(
        SCOPE, "What activities has Melanie done on hiking trips?", mode="current", as_of=None, before_seq=None,
        exclude_turn_ids=set(), limit=5, has_memories=False, has_history=True, adjacent_turns={},
    ))
    assert turns[3] in multi_selected
    assert turns[4] not in multi_selected
    repo.close()


def test_pg_schema_declares_session_scene_vectors():
    schema_pg = Path("src/memweave/storage/schema_pg.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS session_scene_vectors" in schema_pg
    assert "REFERENCES session_scenes (scene_id) ON DELETE CASCADE" in schema_pg
