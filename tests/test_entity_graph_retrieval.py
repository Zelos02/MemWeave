import asyncio
from collections import defaultdict
from dataclasses import replace
from math import log

import pytest

from memweave.config import Settings
from memweave.core.graph import personalize_entity_graph
from memweave.core.memory import CHANNEL_LIMIT, GRAPH_EXTRA_RERANK_SLOTS, RERANK_LIMIT, MemoryService
from memweave.schemas import EntityEdge, EntityMention, MemoryWrite
from memweave.storage.sqlite_store import SQLiteRepository

from test_joint_retrieval import RankedTurns, SCOPE, SpyEmbedding


def _edge(entity: str, target: str) -> EntityEdge:
    return EntityEdge(entity_id=entity, canonical_name=entity, norm_key=entity, target_kind="turn",
                      target_id=target, source_turn_seq=1)


def test_ppr_bridges_two_hops_without_a_shared_speaker_dominating():
    edges = [_edge("operator", "seed"), _edge("ceramic valve", "seed"), _edge("ceramic valve", "answer")]
    edges += [_edge("operator", f"filler-{index}") for index in range(70)]

    hits = personalize_entity_graph(edges, {"operator"}, [("turn", "seed")])

    assert hits[0].target == ("turn", "answer")
    assert hits[0].path == ["turn:seed", "entity:ceramic valve", "turn:answer"]
    assert all(hit.target != ("turn", "seed") for hit in hits)
    assert len(hits) == 10


def test_ppr_handles_direct_query_seeds_without_any_initial_retrieval():
    edges = [_edge("ceramic valve", "answer"), _edge("gazette", "unrelated")]

    hits, = personalize_entity_graph(edges, {"ceramic valve"}, [])

    assert hits.target == ("turn", "answer")
    assert hits.path == ["entity:ceramic valve", "turn:answer"]
    assert personalize_entity_graph(edges, {"missing"}, []) == []


def test_projected_ppr_matches_eight_full_bipartite_iterations():
    edges = [_edge(entity, target) for entity, target in (
        ("first", "bridge"), ("first", "transit"), ("query", "transit"), ("query", "leaf"),
        ("other", "leaf"), ("other", "far"),
    )]
    edges[1] = replace(edges[1], weight=1.5)
    entity_degree = {edge.entity_id: sum(row.entity_id == edge.entity_id for row in edges) for edge in edges}
    neighbors = defaultdict(list)
    for edge in edges:
        entity, source = ("entity", edge.entity_id), ("turn", edge.target_id)
        neighbors[entity].append((source, edge.weight))
        neighbors[source].append((entity, edge.weight / log(2 + entity_degree[edge.entity_id])))
    seed = {("entity", "query"): 0.65, ("turn", "bridge"): 0.35}
    mass = seed
    for _ in range(8):
        updated = defaultdict(float, {node: 0.5 * value for node, value in seed.items()})
        for node, outbound in neighbors.items():
            for destination, weight in outbound:
                updated[destination] += 0.5 * mass.get(node, 0.0) * weight / sum(w for _, w in outbound)
        mass = updated

    actual = {hit.target: hit.score for hit in personalize_entity_graph(edges, {"query"}, [("turn", "bridge")])}

    assert actual == pytest.approx({k: mass[k] for k in [("turn", "transit"), ("turn", "leaf"), ("turn", "far")]})


def _link(repo, turn, name):
    scope = SCOPE.model_copy(update={"task_id": turn.task_id, "session_id": turn.session_id})
    repo.upsert_entity_links(scope, "turn", turn.turn_id, turn.turn_seq,
                             [EntityMention(canonical_name=name, norm_key=name)])


def test_graph_recovers_beyond_the_ordinary_channel_and_reranks_once(tmp_path):
    repo = SQLiteRepository(tmp_path / "graph-head.db")
    repo.initialize()
    ordinary = [repo.append_user_turn(SCOPE, f"Archive passage {n}", 5) for n in range(CHANNEL_LIMIT)]
    for n in range(10):
        source = repo.append_user_turn(SCOPE, f"Stored detail {n}", 5)
        repo.write_memory(SCOPE, MemoryWrite(
            source_turn_id=source.turn_id, source_turn_seq=source.turn_seq, expected_version=0,
            slot_key=f"detail_{n}", content=f"Inquiry record {n}", value=str(n),
            visibility="task", memory_type="fact",
        ))
    rescued = repo.append_user_turn(SCOPE, "Independent pump specifications", 5)
    extra = [repo.append_user_turn(SCOPE, f"Valve manual {n}", 5) for n in range(12)]
    for turn in [ordinary[0], rescued, *extra]:
        _link(repo, turn, "ceramic valve")
    for turn in [ordinary[0], rescued]:
        _link(repo, turn, "hydraulic pump")

    class Reranker:
        def __init__(self):
            self.calls = []

        async def rerank(self, query, documents):
            self.calls.append(documents)
            return [0.99 if document == rescued.content else 0.6 for document in documents]

    async def run(graph):
        reranker = Reranker()
        embedding = SpyEmbedding()
        service = MemoryService(repo, RankedTurns([*ordinary, rescued]), embedding, reranker,
                                enable_entity_graph=graph)
        trace = []
        ranked, selected, _, _ = await service.search_joint(
            SCOPE, "inquiry", mode="current", as_of=None, before_seq=None, exclude_turn_ids=set(),
            limit=8, has_memories=True, has_history=True, trace=trace,
        )
        [pool] = reranker.calls
        assert len(embedding.calls) == 1
        before_rerank = [row for row in trace if row.stage == "pre_rerank"]
        assert [row.rank for row in before_rerank] == list(range(1, len(pool) + 1))
        assert any(row.drop_reason == "channel_limit" and row.turn_id == rescued.turn_id for row in trace)
        if graph:
            assert rescued.content in pool
            assert selected[0] == rescued
            hit = next(item for item in ranked if item.turn_id == rescued.turn_id)
            assert hit.graph_rank is not None and hit.graph_score > 0
            assert hit.rrf_score == 1 / (60 + CHANNEL_LIMIT + 1)
            assert any(row.graph_path == [f"turn:{ordinary[0].turn_id}", "entity:hydraulic pump", f"turn:{rescued.turn_id}"]
                       for row in before_rerank)
            summary, = [row for row in trace if row.stage == "graph_summary"]
            assert summary.graph_elapsed_ms >= summary.ppr_ms > 0
        else:
            assert rescued.content not in pool
            assert all(item.graph_rank is None for item in ranked)
            assert len(pool) == RERANK_LIMIT
        return pool, [(row.memory_id, row.turn_id) for row in before_rerank]

    off_pool, off_ids = asyncio.run(run(False))
    on_pool, on_ids = asyncio.run(run(True))
    assert on_pool[:RERANK_LIMIT] == off_pool
    assert on_ids[:RERANK_LIMIT] == off_ids
    assert len(on_pool) == RERANK_LIMIT + GRAPH_EXTRA_RERANK_SLOTS
    assert len(on_ids) == len(set(on_ids))


def test_graph_checks_scope_l1_time_and_superseded_sources(tmp_path):
    repo = SQLiteRepository(tmp_path / "graph-authority.db")
    repo.initialize()
    seed = repo.append_user_turn(SCOPE, "Calibration notes", 4)
    vanished = repo.append_user_turn(SCOPE, "Former boiler pressure 12", 5)
    current = repo.append_user_turn(SCOPE, "Revised boiler pressure 9", 5)
    working = repo.append_user_turn(SCOPE, "Already in the current context", 5)
    other_scope = SCOPE.model_copy(update={"task_id": "private"})
    private = repo.append_user_turn(other_scope, "Separate task pressure", 5)
    future = repo.append_user_turn(SCOPE, "Future procedure", 5)

    for turn, version in [(vanished, 0), (current, 1)]:
        result = repo.write_memory(SCOPE, MemoryWrite(
            source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, slot_key="pressure",
            content=turn.content, value=turn.content, visibility="task", memory_type="task_state",
            expected_version=version,
        ), task_state=True)
        repo.upsert_entity_links(SCOPE, "memory", result.memory.memory_id, turn.turn_seq,
                                 [EntityMention(canonical_name="gauge", norm_key="gauge")])
    for turn in (seed, vanished, current, working, private, future):
        _link(repo, turn, "gauge")

    async def run():
        service = MemoryService(repo, RankedTurns([seed]), SpyEmbedding(), enable_entity_graph=True)
        trace = []
        candidates, _, _, _ = await service.search_joint(
            SCOPE, "inquiry", mode="current", as_of=None, before_seq=future.turn_seq,
            exclude_turn_ids={working.turn_id}, limit=8, has_memories=True, has_history=True, trace=trace,
        )
        invalid = {vanished.turn_id, working.turn_id, private.turn_id, future.turn_id}
        assert not invalid.intersection(item.turn_id for item in candidates)
        assert not invalid.intersection(row.turn_id for row in trace if row.stage == "pre_rerank")
        assert any(row.turn_id == vanished.turn_id and row.drop_reason == "inactive_superseded_guard" for row in trace)
        assert any(item.turn_id == current.turn_id and item.graph_score is not None for item in candidates)

    asyncio.run(run())


def test_entity_graph_setting_defaults_on_and_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.delenv("MEMWEAVE_ENABLE_ENTITY_GRAPH", raising=False)
    path = tmp_path / "settings.env"
    assert Settings().enable_entity_graph is True
    assert Settings.from_env(path).enable_entity_graph is True
    monkeypatch.setenv("MEMWEAVE_ENABLE_ENTITY_GRAPH", "false")
    assert Settings.from_env(path).enable_entity_graph is False
