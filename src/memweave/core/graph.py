"""Personalized diffusion across task-local entity-to-source links."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from math import log
from operator import itemgetter
from typing import Literal

from memweave.schemas import EntityEdge, GraphEdgeProjection


Target = tuple[Literal["memory", "turn"], str]
GRAPH_CHANNEL_LIMIT = 10
_QUERY_SHARE = 0.65
_DAMPING = 0.5
_ITERATIONS = 8
_LINK_WEIGHT = itemgetter(1)


@dataclass(frozen=True)
class GraphHit:
    target: Target
    score: float
    path: list[str] | None


def _transition(neighbors):
    """Convert positive link weights to damped transition probabilities."""
    total = sum(map(_LINK_WEIGHT, neighbors))
    return [(key, weight * _DAMPING / total) for key, weight in neighbors]


def _spread(masses, adjacency, transitions, output, *, specificity=None) -> None:
    """Propagate the active partition and normalize only edges it visits."""
    for source, mass in masses.items():
        if not mass:
            continue
        outgoing = transitions[source]
        if outgoing is None:
            neighbors = adjacency[source]
            if specificity is not None:
                neighbors = [(key, weight * specificity[key]) for key, weight in neighbors]
            outgoing = transitions[source] = _transition(neighbors)
        for destination, probability in outgoing:
            output[destination] += mass * probability


def personalize_entity_graph(
    edges: Sequence[EntityEdge | GraphEdgeProjection], query_keys: set[str], bridges: list[Target],
    *, limit: int = GRAPH_CHANNEL_LIMIT, balance_multi_entity: bool = False,
) -> list[GraphHit]:
    """Expand query entities and initial sources in one, bounded PPR retrieval pass."""
    by_entity: list[list[tuple[int, float]]] = []
    by_target: list[list[tuple[int, float]]] = []
    entity_positions = {}
    target_positions = {}
    entity_keys = []
    entity_degrees = []
    query_entities = []
    target_keys = []
    source_sequences = []
    for edge in edges:
        entity = entity_positions.get(edge.entity_id)
        if entity is None:
            entity = entity_positions[edge.entity_id] = len(entity_keys)
            entity_keys.append(edge.norm_key)
            entity_degrees.append(edge.entity_degree)
            if edge.norm_key in query_keys:
                query_entities.append(entity)
            by_entity.append([])
        key = (edge.target_kind, edge.target_id)
        target = target_positions.get(key)
        if target is None:
            target = target_positions[key] = len(target_keys)
            target_keys.append(key)
            source_sequences.append(edge.source_turn_seq)
            by_target.append([])
        by_entity[entity].append((target, edge.weight))
        by_target[target].append((entity, edge.weight))

    present = [target_positions[key] for key in dict.fromkeys(bridges) if key in target_positions]
    if not (query_entities or present):
        return []

    specificity = [1.0 / log(2 + (degree if degree is not None else len(neighbors)))
                   for degree, neighbors in zip(entity_degrees, by_entity, strict=True)]
    # A specific entity gets more of a passage's outgoing mass. Seed entities use the
    # same degree signal, so a ubiquitous speaker cannot overwhelm rarer query terms.
    outgoing_target = [None] * len(by_target)
    outgoing_entity = [None] * len(by_entity)
    query_share = _QUERY_SHARE if present else 1.0
    bridge_share = (1 - _QUERY_SHARE) if query_entities else 1.0
    query_weight = sum(specificity[entity] for entity in query_entities)
    entity_seed = {entity: query_share * specificity[entity] / query_weight for entity in query_entities}
    targets = {target: bridge_share / len(present) for target in present}
    target_restart = defaultdict(float, {target: (1 - _DAMPING) * mass for target, mass in targets.items()})
    _spread({entity: (1 - _DAMPING) * mass for entity, mass in entity_seed.items()},
            by_entity, outgoing_entity, target_restart)

    # After two synchronous PPR iterations, each document receives its restart mass,
    # the one-hop restart from entities, and the previous document mass via entities.
    # Project eight iterations onto four pairs. Preserve even tiny positive mass:
    # pruning it at an intermediate hop can remove a reachable source entirely.
    for _ in range(_ITERATIONS // 2):
        entities = defaultdict(float)
        _spread(targets, by_target, outgoing_target, entities, specificity=specificity)
        targets = defaultdict(float, target_restart)
        _spread(entities, by_entity, outgoing_entity, targets)

    # Only describe paths from the already authorized seeds to the returned source.
    bridge_entities = {target: set(entity for entity, _ in by_target[target]) for target in present}

    def path_to(target: int) -> list[str] | None:
        mentioned = {entity for entity, _ in by_target[target]}
        steps = {entity: seed for seed in reversed(present) for entity in mentioned & bridge_entities[seed]}
        address = ":".join(target_keys[target])
        if steps:
            entity = max(steps, key=lambda key: (specificity[key], entity_keys[key]))
            return [":".join(target_keys[steps[entity]]), f"entity:{entity_keys[entity]}", address]
        matches = mentioned & entity_seed.keys()
        if matches:
            entity = max(matches, key=lambda key: (specificity[key], entity_keys[key]))
            return [f"entity:{entity_keys[entity]}", address]
        return None

    bridge_set = set(present)
    effective_scores = dict(targets)
    query_entity_set = set(query_entities)
    matched_entities: dict[int, set[int]] = {}
    if balance_multi_entity and len(query_entity_set) >= 2:
        for target, mass in targets.items():
            if not mass or target in bridge_set:
                continue
            matched = {entity for entity, _ in by_target[target] if entity in query_entity_set}
            matched_entities[target] = matched
            if len(matched) >= 2:
                effective_scores[target] = mass * (1.0 + 0.35 * (len(matched) - 1))

    ranked = sorted((target for target, mass in effective_scores.items() if mass and target not in bridge_set),
                    key=lambda target: (-effective_scores[target], source_sequences[target], target_keys[target]))
    if balance_multi_entity and len(query_entity_set) >= 2 and len(ranked) > 1:
        # Preserve multi-entity intersection hits first, then interleave top hits per distinct
        # query entity so a single high-frequency speaker cannot monopolize graph rerank slots.
        selected: list[int] = []
        selected_set: set[int] = set()
        for target in ranked:
            if len(matched_entities.get(target, ())) >= 2:
                selected.append(target)
                selected_set.add(target)
                if len(selected) >= limit:
                    break
        if len(selected) < limit:
            ordered_entities = sorted(query_entity_set, key=lambda e: (-specificity[e], entity_keys[e]))
            per_entity_buckets: dict[int, list[int]] = {e: [] for e in ordered_entities}
            for target in ranked:
                if target in selected_set:
                    continue
                matched = matched_entities.get(target, ())
                if len(matched) == 1:
                    only = next(iter(matched))
                    per_entity_buckets[only].append(target)
            for round_idx in range(2):
                for entity in ordered_entities:
                    bucket = per_entity_buckets[entity]
                    if round_idx < len(bucket):
                        cand = bucket[round_idx]
                        if cand not in selected_set:
                            selected.append(cand)
                            selected_set.add(cand)
                            if len(selected) >= limit:
                                break
                if len(selected) >= limit:
                    break
        if len(selected) < limit:
            for target in ranked:
                if target not in selected_set:
                    selected.append(target)
                    selected_set.add(target)
                    if len(selected) >= limit:
                        break
        ranked = selected
    return [GraphHit(target_keys[target], effective_scores[target], path_to(target)) for target in ranked[:limit]]
