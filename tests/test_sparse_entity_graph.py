from collections import defaultdict
from math import log

import pytest

from memweave.core.graph import personalize_entity_graph
from memweave.schemas import EntityEdge


def edge(entity, target, sequence, *, weight=1.0, degree=None):
    return EntityEdge(entity_id=entity, canonical_name=entity, norm_key=entity, target_kind="turn",
                      target_id=target, source_turn_seq=sequence, weight=weight, entity_degree=degree)


def full_iteration_scores(edges, query_keys, bridge_targets):
    """Independent synchronous reference with all intermediate mass visible."""
    outbound = defaultdict(list)
    degree = {e.entity_id: e.entity_degree or sum(row.entity_id == e.entity_id for row in edges) for e in edges}
    for e in edges:
        entity = ("entity", e.entity_id)
        target = (e.target_kind, e.target_id)
        outbound[entity].append((target, e.weight))
        outbound[target].append((entity, e.weight / log(2 + degree[e.entity_id])))
    total_specificity = sum(1 / log(2 + degree[key]) for key in query_keys)
    query_share = 0.65 if bridge_targets else 1.0
    seed = {("entity", key): query_share / (log(2 + degree[key]) * total_specificity) for key in query_keys}
    seed.update({key: (1.0 - query_share) / len(bridge_targets) for key in bridge_targets})
    mass = seed
    for _ in range(8):
        updated = defaultdict(float, {key: 0.5 * value for key, value in seed.items()})
        for key, destinations in outbound.items():
            total = sum(weight for _, weight in destinations)
            for destination, weight in destinations:
                updated[destination] += 0.5 * mass.get(key, 0.0) * weight / total
        mass = updated
    return {key: value for key, value in mass.items() if key[0] == "turn" and value and key not in bridge_targets}


def test_sparse_projection_preserves_sub_epsilon_two_hop_mass():
    edges = [
        edge("query", "regular", 1), edge("query", "transit", 2, weight=1e-8),
        edge("relay", "transit", 2), edge("relay", "tiny", 3),
        edge("disconnected", "outside", 4),
    ]

    scores = {hit.target: hit.score for hit in personalize_entity_graph(edges, {"query"}, [])}

    assert 0 < scores[("turn", "tiny")] < 1e-6
    assert ("turn", "outside") not in scores
    assert scores == pytest.approx(full_iteration_scores(edges, {"query"}, []), rel=1e-12, abs=1e-21)


def test_capped_graph_idf_uses_task_degree_and_matches_full_iteration():
    edges = [
        edge("hub", "bridge", 1, degree=4000), edge("valve", "bridge", 1),
        edge("hub", "hub neighbor", 2, degree=4000), edge("valve", "valve neighbor", 3),
    ]
    keys = {"hub", "valve"}
    bridge = ("turn", "bridge")

    hits = personalize_entity_graph(edges, keys, [bridge])

    assert [hit.target for hit in hits] == [("turn", "valve neighbor"), ("turn", "hub neighbor")]
    assert hits[0].path == ["turn:bridge", "entity:valve", "turn:valve neighbor"]
    assert {hit.target: hit.score for hit in hits} == pytest.approx(full_iteration_scores(edges, keys, [bridge]))
