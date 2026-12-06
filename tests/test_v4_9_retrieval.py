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


def test_non_contradictory_fact_update_disambiguates_atomically_and_preserves_sources(tmp_path: Path):
    from memweave.core.consolidator import Choice, DecisionInput, FACT_MERGE_MAX_CHARS
    from memweave.schemas import Candidate

    repo = SQLiteRepository(tmp_path / "fact-update-atomic.db")
    repo.initialize()
    try:
        t1 = repo.append_user_turn(SCOPE, "My pets are Luna and Oliver!", 7)
        w1 = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="melanie_pets", content="Melanie's pets are named Luna and Oliver.",
            value="Luna and Oliver", visibility="task", memory_type="fact", expected_version=0,
            source_turn_id=t1.turn_id, source_turn_seq=t1.turn_seq,
        ))
        t2 = repo.append_user_turn(SCOPE, "Here is my cat Bailey too!", 7)
        guard = repo.get_write_guard(SCOPE, "task", "fact", "melanie_pets")
        cand = Candidate(
            slot_key="melanie_pets", content="Melanie has a cat named Bailey.",
            value="Bailey", visibility="task", memory_type="fact", confidence=0.95,
            source_turn_id=t2.turn_id, source_turn_seq=t2.turn_seq,
            source_quote="Here is my cat Bailey too!",
        )
        decision = DecisionInput(cand, guard, []).resolve(
            Choice(action="UPDATE", target_memory_id=w1.memory.memory_id, reason="update pets")
        )
        # Short compatible facts (<= FACT_MERGE_MAX_CHARS) merge cleanly and keep both source turns active.
        assert decision.action == "MERGE"
        assert decision.slot_key == "melanie_pets"
        assert "Luna and Oliver" in decision.content and "Bailey" in decision.content
        assert decision.value == ["Luna and Oliver", "Bailey"]

        w2 = repo.write_memory(SCOPE, MemoryWrite(
            slot_key=decision.slot_key, content=decision.content, value=decision.value,
            visibility="task", memory_type="fact", expected_version=decision.expected_version,
            source_turn_id=t2.turn_id, source_turn_seq=t2.turn_seq,
        ), merge=True)
        assert w2.audit.action == "MERGE"
        assert repo.inactive_source_turn_ids(SCOPE, [t1.turn_id, t2.turn_id]) == set()

        # Longer compatible prose facts (> FACT_MERGE_MAX_CHARS) split into independent atomic ADD slots
        # on BOTH UPDATE and explicit MERGE, preventing 500-800 char mega-facts!
        long_a = "A" * (FACT_MERGE_MAX_CHARS - 20)
        long_b = "B" * 80
        t_la = repo.append_user_turn(SCOPE, long_a, 20)
        w_la = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="long_topic", content=long_a, value=None, visibility="task", memory_type="fact",
            expected_version=0, source_turn_id=t_la.turn_id, source_turn_seq=t_la.turn_seq,
        ))
        t_lb = repo.append_user_turn(SCOPE, long_b, 20)
        for proposed in ("UPDATE", "MERGE"):
            dec_long = DecisionInput(
                Candidate(
                    slot_key="long_topic", content=long_b, value=None, visibility="task", memory_type="fact",
                    confidence=0.9, source_turn_id=t_lb.turn_id, source_turn_seq=t_lb.turn_seq, source_quote=long_b,
                ),
                repo.get_write_guard(SCOPE, "task", "fact", "long_topic"),
                [],
            ).resolve(Choice(action=proposed, target_memory_id=w_la.memory.memory_id, reason="elaborate"))
            assert dec_long.action == "ADD"
            assert dec_long.slot_key.startswith("long_topic__")
            assert dec_long.expected_version == 0

        # Genuine replacement cue ("is now" / "moved to") STILL strictly UPDATEs and supersedes old turns!
        t3 = repo.append_user_turn(SCOPE, "Actually I moved to Seattle now.", 7)
        t_city = repo.append_user_turn(SCOPE, "I live in Denver.", 5)
        w_city = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="residence", content="Lives in Denver.", value="Denver",
            visibility="task", memory_type="fact", expected_version=0,
            source_turn_id=t_city.turn_id, source_turn_seq=t_city.turn_seq,
        ))
        guard_city = repo.get_write_guard(SCOPE, "task", "fact", "residence")
        cand_move = Candidate(
            slot_key="residence", content="Moved to Seattle.", value="Seattle",
            visibility="task", memory_type="fact", confidence=0.95,
            source_turn_id=t3.turn_id, source_turn_seq=t3.turn_seq,
            source_quote="Actually I moved to Seattle now.",
        )
        dec_move = DecisionInput(cand_move, guard_city, []).resolve(
            Choice(action="UPDATE", target_memory_id=w_city.memory.memory_id, reason="relocated")
        )
        assert dec_move.action == "UPDATE"

        # Scalar incompatibility (int 2 -> 3) STILL strictly UPDATEs (ConflictingValues)!
        t_num1 = repo.append_user_turn(SCOPE, "Team size is 2.", 5)
        w_num = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="team_count", content="Team size is 2.", value=2,
            visibility="task", memory_type="fact", expected_version=0,
            source_turn_id=t_num1.turn_id, source_turn_seq=t_num1.turn_seq,
        ))
        t_num2 = repo.append_user_turn(SCOPE, "Team size is 3.", 5)
        dec_num = DecisionInput(
            Candidate(
                slot_key="team_count", content="Team size is 3.", value=3,
                visibility="task", memory_type="fact", confidence=0.95,
                source_turn_id=t_num2.turn_id, source_turn_seq=t_num2.turn_seq,
                source_quote="Team size is 3.",
            ),
            repo.get_write_guard(SCOPE, "task", "fact", "team_count"),
            [],
        ).resolve(Choice(action="UPDATE", target_memory_id=w_num.memory.memory_id, reason="count"))
        assert dec_num.action == "UPDATE"
    finally:
        repo.close()


def test_history_mode_deduplicates_merge_subsumed_ancestors_but_keeps_true_updates(tmp_path: Path):
    repo = SQLiteRepository(tmp_path / "history-merge-dedup.db")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant")
    try:
        # 1. MERGE chain on hobbies: v1 ("pottery") -> v2 ("pottery\nhiking")
        t1 = repo.append_user_turn(SCOPE, "I enjoy pottery on weekends.", 7)
        w1 = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="hobbies", content="Enjoys pottery on weekends.", value="pottery",
            visibility="task", memory_type="fact", expected_version=0,
            source_turn_id=t1.turn_id, source_turn_seq=t1.turn_seq,
        ))
        t2 = repo.append_user_turn(SCOPE, "I also enjoy mountain hiking.", 7)
        w2 = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="hobbies", content="Enjoys pottery on weekends.\nAlso enjoys mountain hiking.",
            value=["pottery", "hiking"], visibility="task", memory_type="fact", expected_version=w1.memory.version,
            source_turn_id=t2.turn_id, source_turn_seq=t2.turn_seq,
        ), merge=True)

        # 2. True UPDATE chain on city: v1 ("Denver") -> v2 ("Seattle")
        t3 = repo.append_user_turn(SCOPE, "Used to live in Denver mountain town.", 8)
        w3 = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="city", content="Lives in Denver mountain town.", value="Denver",
            visibility="task", memory_type="fact", expected_version=0,
            source_turn_id=t3.turn_id, source_turn_seq=t3.turn_seq,
        ))
        t4 = repo.append_user_turn(SCOPE, "Moved to Seattle coastal city.", 8)
        w4 = repo.write_memory(SCOPE, MemoryWrite(
            slot_key="city", content="Lives in Seattle coastal city.", value="Seattle",
            visibility="task", memory_type="fact", expected_version=w3.memory.version,
            source_turn_id=t4.turn_id, source_turn_seq=t4.turn_seq,
        ))

        reranker = _SpyReranker(lambda _q, doc: 0.90 if "hiking" in doc else 0.85 if "pottery" in doc else 0.80)
        service = MemoryService(repo, vectors, _FixedEmbedding(), reranker)
        trace = []
        _, selected, _, _ = asyncio.run(service.search_joint(
            SCOPE, "pottery hiking Denver Seattle", mode="history", as_of=None, before_seq=None,
            exclude_turn_ids=set(), limit=10, has_memories=True, has_history=False, trace=trace,
        ))
        selected_ids = {m.memory_id for m in selected}
        # MERGE-subsumed ancestor w1 is deduplicated; active merged w2 AND both UPDATE versions w3 & w4 survive!
        assert w2.memory.memory_id in selected_ids
        assert w1.memory.memory_id not in selected_ids
        assert w3.memory.memory_id in selected_ids and w4.memory.memory_id in selected_ids
        assert any(t.drop_reason == "merge_ancestor_subsumed" and t.memory_id == w1.memory.memory_id for t in trace)
    finally:
        vectors.close()
        repo.close()


def test_config_flag_enable_session_scenes_defaults_true(monkeypatch, tmp_path: Path):
    from memweave.config import Settings

    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    monkeypatch.delenv("MEMWEAVE_ENABLE_SESSION_SCENES", raising=False)
    assert Settings().enable_session_scenes is True
    assert Settings.from_env(empty_env).enable_session_scenes is True
    monkeypatch.setenv("MEMWEAVE_ENABLE_SESSION_SCENES", "false")
    assert Settings.from_env(empty_env).enable_session_scenes is False
