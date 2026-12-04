from memweave.core.memory import GRAPH_EXTRA_RERANK_SLOTS, RERANK_LIMIT, _merge_graph_rank
from memweave.schemas import Evidence


def _turn(name, *, rank=None, graph_score=None):
    fts_rrf = 1 / (60 + rank) if rank else None
    return Evidence(kind="turn", layer="L3", turn_id=name, content=name,
                    fts_rank=rank, fts_rrf=fts_rrf, rrf_score=fts_rrf or 0.0,
                    graph_score=graph_score)


def _ids(items):
    return [item.turn_id for item in items]


def test_fusion_keeps_baseline_head_even_when_graph_outscores_weak_baseline_rows():
    baseline = [_turn(f"base-{i}", rank=i + 1) for i in range(RERANK_LIMIT + 4)]
    normalized = {("turn", item.turn_id): 0.2 - i / 1000 for i, item in enumerate(baseline)}
    graph = [_turn(f"graph-{i}", graph_score=1 - i / 10) for i in range(10)]

    overlaps = [item.model_copy(update={"graph_score": 2.0}) for item in baseline[14:20]]
    fused, pool = _merge_graph_rank(baseline, [*reversed(graph), *overlaps], normalized)

    assert _ids(pool[:RERANK_LIMIT]) == _ids(baseline[:RERANK_LIMIT])
    assert pool[RERANK_LIMIT:] == graph[:GRAPH_EXTRA_RERANK_SLOTS]
    assert len(_ids(pool)) == len(set(_ids(pool)))
    assert all(item.rrf_score == (item.fts_rrf or 0.0) for item in fused)


def test_fusion_adds_overlap_boost_without_replacing_top_five_members():
    baseline = [_turn(f"base-{i}", rank=i + 1) for i in range(15)]
    normalized = {("turn", item.turn_id): 0.94 - 0.07 * min(i, 2) - 0.03 * max(i - 2, 0)
                  for i, item in enumerate(baseline)}
    overlap = baseline[2].model_copy(update={"graph_score": 0.60, "graph_rank": 2})
    graph = [_turn("graph", graph_score=1.0), overlap]

    fused, pool = _merge_graph_rank(baseline, graph, normalized)

    assert fused[0] == overlap
    assert set(_ids(fused[:5])) == set(_ids(baseline[:5]))
    assert fused[0].rrf_score == baseline[2].rrf_score
    assert fused[14] == baseline[14]
    assert fused[15] == graph[0]
    assert _ids(pool) == [*_ids(baseline), graph[0].turn_id]


def test_clipped_graph_nomination_keeps_its_original_base_at_the_reranker_tail():
    baseline = [_turn(f"base-{i}", rank=i + 1) for i in range(14)]
    clipped = _turn("clipped", rank=24, graph_score=0.4)
    pure = _turn("pure", graph_score=1.0)
    normalized = {("turn", item.turn_id): 1 - 0.02 * i for i, item in enumerate(baseline)}
    normalized[("turn", clipped.turn_id)] = 0.38

    fused, pool = _merge_graph_rank(baseline, [pure, clipped], normalized)

    assert fused == [*baseline, clipped, pure]
    assert fused[-2].fts_rank == 24 and fused[-2].rrf_score == 1 / (60 + 24)
    assert pool == [*baseline, pure, clipped]


def test_short_head_reserves_at_most_six_and_preserves_ties():
    baseline = [_turn(f"base-{i}", rank=i + 1) for i in range(3)]
    graph = [_turn(f"graph-{i}", graph_score=0.7) for i in range(10)]

    fused, pool = _merge_graph_rank(baseline, graph, {})
    assert fused == pool == [*baseline, *graph[:GRAPH_EXTRA_RERANK_SLOTS]]
    fused, pool = _merge_graph_rank(baseline, [], {})
    assert fused is baseline and pool == baseline
