"""Authoritative writes and retrieval over the storage interfaces."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import logging
import re
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache, partial
from math import isfinite
from time import perf_counter
from typing import TYPE_CHECKING

from memweave.llm import Embedding, Reranker
from memweave.schemas import (
    EntityDossier, Episode, EpisodeVectorHit, Evidence, EvidenceTrace, Memory, MemoryDraft, MemoryWrite, MemoryWriteResult,
    QueryExpansionTelemetry, QueryMode, SceneVectorHit, Scope, SessionScene, TemporalQuery, TemporalSpan, Turn,
)
from memweave.storage.base import StorageRepository, VectorStore, validate_snapshot
from memweave.storage.lexical import _HAN, index_terms

from .budget import can_cite_source, memory_evidence, turn_evidence
from .candidate_recall import RECALL_DEPTH, RECALL_SHORTLIST, recall_sources
from .entities import _singular, extract_local_entities
from .episodes import EpisodeMatch, build_episodes
from .event_retrieval import EVENT_SHORTLIST, broad_query, complete_shortlist, expand_pool, needs_events, session_hits
from .evidence_selection import prioritize_user_sources, question_focus
from .graph import GRAPH_CHANNEL_LIMIT, Target, personalize_entity_graph
from .query_expansion import (
    _DATE_QUESTION,
    needs_cross_session_profile_aggregation,
    needs_entity_dossier,
    needs_multi_evidence_tools,
    needs_multi_session_aggregation,
)
from .router import route_query
from .scenes import is_topic_scene
from .session_recall import SESSION_RADIUS
from .session_selection import select_session_evidence
from .topic_recall import TOPIC_ANCHORS, TOPIC_RADIUS, replace_topics, topic_plan
from .topic_selection import choose_quotes
from .source import _RECORDED_HEADER, is_assistant_turn, memory_rerank_text
from .temporal import (
    datetime_to_ms, extract_temporal_mentions, recorded_datetime, resolve_temporal_query,
    temporal_query_terms,
)

if TYPE_CHECKING:
    from .query_expansion import QueryExpander

logger = logging.getLogger(__name__)
MAX_FRESHNESS_BONUS = 0.002
RERANK_LIMIT = 36
MEMORY_RERANK_LIMIT = 20
GRAPH_BOOST_WEIGHT = 0.25
GRAPH_EXTRA_RERANK_SLOTS = 6
TEMPORAL_CHANNEL_LIMIT = 15
TEMPORAL_BOOST_WEIGHT = 0.25
TEMPORAL_EXTRA_RERANK_SLOTS = 6
EPISODE_EXTRA_RERANK_SLOTS = 6
EPISODE_CHANNEL_LIMIT = 18
EPISODE_ASSEMBLY_LIMIT = 2
EPISODE_RERANK_MIN_SCORE = 0.62
EPISODE_RERANK_TOP1_RATIO = 0.68
SCENE_CHANNEL_LIMIT = 8
SCENE_RERANK_LIMIT = 4
MULTI_SESSION_RETRIEVAL_LIMIT = 14
MULTI_SESSION_SCENE_RERANK_LIMIT = 8
MULTI_SESSION_MAX_SCENES = 5
SCENE_RERANK_MIN_SCORE = 0.48
SCENE_RERANK_TOP1_RATIO = 0.58
TOPIC_SCENE_RERANK_MIN_SCORE = 0.38
TOPIC_SCENE_RERANK_TOP1_RATIO = 0.45
PROFILE_TOPIC_RERANK_MIN_SCORE = 0.50
PROFILE_TOPIC_RERANK_TOP1_RATIO = 0.62
TOPIC_SCENE_RESERVED_SLOTS = 4
EXPANSION_EXTRA_RERANK_SLOTS = 6
EXPANSION_ASSEMBLY_LIMIT = 2
EXPANSION_PROTECTED_PRIMARIES = 2
_HAN_LETTER = re.compile(rf"[{_HAN}]").fullmatch
MIN_ARCHIVAL_KEEP = 3
CHANNEL_LIMIT = 28
DENSE_TURN_RESERVE = 8
DENSE_MEMORY_RESERVE = 5
RAW_TURN_PREFER_MARGIN = 0.15
ADJACENT_ANCHOR_LIMIT = 4
ADJACENT_MIN_RERANK_SCORE = 0.48
ADJACENT_QUESTION_MIN_SCORE = 0.60
ADJACENT_QUESTION_CHANNEL_RANK = 2
ADJACENT_QUESTION_SCAN_LIMIT = 8
_ADJACENT_BACKREFERENCE = re.compile(
    r"\b(?:yesterday|last\s+night|the\s+day\s+before|earlier)\b|昨天|前一天|"
    r"^(?:it|that|this|they)\s",
    re.IGNORECASE,
)
_ADJACENT_FOLLOWUP_QUESTION = re.compile(
    r"(?:\b(?:what|which|who|where|when|why|how|did|do|does|are|were|is|was|have|has|can|could|would)\b[^?!.\n]{0,120}\?"
    r"|(?:什么|哪|怎么|如何|为什么|是否|吗|呢)[^？！。\n]{0,60}[?？])",
    re.IGNORECASE,
)
EMBEDDING_BATCH_SIZE = 10
SESSION_FIRST_PASS_LIMIT = 2
SESSION_RERANK_KEEP = 4
SESSION_RERANK_MIN_SCORE = 0.48


def _rrf(evidence: dict[str, Evidence], lexical: list[str], dense: list[str], dense_scores: dict[str, float]):
    lexical_ranks = {key: rank for rank, key in enumerate(lexical, start=1)}
    dense_ranks = {key: rank for rank, key in enumerate(dense, start=1)}
    scored = []
    for key in dict.fromkeys([*lexical, *dense]):
        fts_rank, dense_rank = lexical_ranks.get(key), dense_ranks.get(key)
        fts_rrf = 1 / (60 + fts_rank) if fts_rank else None
        dense_rrf = 1 / (60 + dense_rank) if dense_rank else None
        scored.append(evidence[key].model_copy(update={
            "fts_rank": fts_rank, "dense_rank": dense_rank, "fts_rrf": fts_rrf, "dense_rrf": dense_rrf,
            "rrf_score": (fts_rrf or 0) + (dense_rrf or 0), "dense_score": dense_scores.get(key) if dense_rank else None,
        }))
    return scored


def _memory_scores(evidence: list[Evidence], mode: QueryMode) -> dict[str, float]:
    sequences = [item.source_turn_seq for item in evidence]
    oldest = min(sequences, default=0)
    span = max(1, max(sequences, default=0) - oldest)
    return {item.memory_id: (item.rrf_score or 0) + (
        MAX_FRESHNESS_BONUS * (item.source_turn_seq - oldest) / span if mode == "current" else 0
    ) for item in evidence}


def _merge_turn_pairs(ranked: list[Evidence], pairs: dict[str, Turn]) -> list[Evidence]:
    if not pairs:
        return ranked
    by_source = {item.turn_id: item for item in ranked if item.turn_id is not None}
    assistant_by_user = {user.turn_id: assistant_id for assistant_id, user in pairs.items()}
    merged, seen = [], set()
    for item in ranked:
        assistant_id = assistant_by_user.get(item.turn_id, item.turn_id)
        if assistant_id in pairs:
            if assistant_id in seen:
                continue
            seen.add(assistant_id)
            user_id = pairs[assistant_id].turn_id
            item = by_source[assistant_id].model_copy(update={
                "paired_turn_id": user_id, "paired_candidate": by_source.get(user_id),
            })
        merged.append(item)
    return merged


def _is_strong_question_anchor(item: Evidence, sources: dict[str, Turn]) -> bool:
    source = sources.get(item.turn_id) if item.kind == "turn" else None
    score = item.rerank_score
    return (
        source is not None and source.content.rstrip().endswith(("?", "？"))
        and score is not None and isfinite(score) and score >= ADJACENT_QUESTION_MIN_SCORE
        and item.fts_rank is not None and item.fts_rank <= ADJACENT_QUESTION_CHANNEL_RANK
        and item.dense_rank is not None and item.dense_rank <= ADJACENT_QUESTION_CHANNEL_RANK
    )


def _diversify_sessions(ranked: list[Evidence], sources: dict[str, Turn]) -> list[Evidence]:
    if len({sources[item.turn_id].session_id for item in ranked if item.turn_id in sources}) < 2:
        return ranked
    preferred, deferred, session_counts = [], [], {}
    for rank, item in enumerate(ranked, start=1):
        source = sources.get(item.turn_id)
        if source is not None:
            count = session_counts.get(source.session_id, 0)
            score = item.rerank_score
            keep = (
                (rank <= SESSION_RERANK_KEEP and score is not None and isfinite(score)
                 and score >= SESSION_RERANK_MIN_SCORE)
                or _is_strong_question_anchor(item, sources)
            )
            if count >= SESSION_FIRST_PASS_LIMIT and not keep:
                deferred.append(item)
                continue
            session_counts[source.session_id] = count + 1
        preferred.append(item)
    return [*preferred, *deferred]


def _promote_question_anchor(
    ranked: list[Evidence], raw: dict[str, Turn], trace: list[EvidenceTrace] | None,
) -> list[Evidence]:
    """Keep one strongly matched original question close enough to expand its reply."""
    for index in range(ADJACENT_ANCHOR_LIMIT, min(len(ranked), ADJACENT_QUESTION_SCAN_LIMIT)):
        item = ranked[index]
        if _is_strong_question_anchor(item, raw):
            slot = ADJACENT_ANCHOR_LIMIT - 1
            if trace is not None:
                trace.append(EvidenceTrace(stage="adjacent_question_anchor", disposition="observed", rank=slot + 1,
                                           turn_id=item.turn_id, rerank_score=item.rerank_score))
            return [*ranked[:slot], item, *ranked[slot:index], *ranked[index + 1:]]
    return ranked


def _target(item: Evidence) -> Target | tuple[str, str]:
    if item.kind == "episode":
        return ("episode", item.episode_id)
    return ("memory", item.memory_id) if item.kind == "memory" else ("turn", item.turn_id)


def _protected_dense_turn(item: Evidence) -> bool:
    return (item.kind == "turn" and item.fts_rank is None
            and item.dense_rank is not None and item.dense_rank <= DENSE_TURN_RESERVE)


def _protected_dense_candidate(item: Evidence) -> bool:
    if _protected_dense_turn(item):
        return True
    return (item.kind == "memory" and item.fts_rank is None
            and item.dense_rank is not None and item.dense_rank <= DENSE_MEMORY_RESERVE)


def _head_with_dense_reserve(ranked: list[Evidence], limit: int) -> list[Evidence]:
    """Keep the strongest eligible Dense-only candidates inside the existing limit."""
    reserved = sum(_protected_dense_candidate(item) for item in ranked)
    room = limit - reserved
    head = []
    for item in ranked:
        if _protected_dense_candidate(item):
            head.append(item)
        elif room > 0:
            head.append(item)
            room -= 1
    return head


def _interleave_scores(ranked: list[Evidence], supplemental: list[Evidence]) -> list[Evidence]:
    """Insert supplemental results without disturbing the other arms' order."""
    pending = list(supplemental)
    result = []
    for item in ranked:
        while (pending and pending[0].rerank_score is not None and isfinite(pending[0].rerank_score)
               and (item.rerank_score is None or pending[0].rerank_score > item.rerank_score)):
            result.append(pending.pop(0))
        result.append(item)
    return [*result, *pending]


def _merge_graph_rank(
    ranked: list[Evidence], graph_hits: list[Evidence], normalized: dict[Target, float],
) -> tuple[list[Evidence], list[Evidence]]:
    """Return the local fusion order and the non-displacing provider pool."""
    provider_pool = _head_with_dense_reserve(ranked, RERANK_LIMIT)
    if not graph_hits:
        return ranked, provider_pool
    graph = {_target(hit): hit for hit in graph_hits}
    combined = {_target(item): item for item in ranked}
    baseline = list(combined)
    combined.update(graph)
    graph_scores = {key: item.graph_score or 0.0 for key, item in graph.items()}
    graph_max = max(graph_scores.values())
    if graph_max <= 0:
        return ranked, provider_pool

    def fusion(target: Target) -> float:
        return normalized.get(target, 0.0) + GRAPH_BOOST_WEIGHT * graph_scores.get(target, 0.0) / graph_max

    nominations = sorted((key for key in graph if graph_scores[key] > 0),
                         key=graph_scores.__getitem__, reverse=True)
    provider_head = [_target(item) for item in provider_pool]
    provider_targets = set(provider_head)
    extra = [key for key in nominations if key not in provider_targets][:GRAPH_EXTRA_RERANK_SLOTS]

    # Keep the established additive local ordering when provider scores are unavailable.
    baseline_limit = RERANK_LIMIT - GRAPH_EXTRA_RERANK_SLOTS
    preserved = set(baseline[:baseline_limit])
    prefix = sorted(baseline[:5], key=fusion, reverse=True)
    prefix += sorted(baseline[5:baseline_limit], key=fusion, reverse=True)
    local_nominations = [key for key in nominations if key not in preserved][:GRAPH_EXTRA_RERANK_SLOTS]
    admitted = set(local_nominations)
    overflow = sorted((key for key in baseline[baseline_limit:] if key not in admitted), key=fusion, reverse=True)
    available = RERANK_LIMIT - len(prefix) - len(local_nominations)
    tail = sorted([*local_nominations, *overflow[:available]], key=fusion, reverse=True)
    return ([combined[key] for key in (*prefix, *tail, *overflow[available:])],
            [combined[key] for key in (*provider_head, *extra)])


def _merge_auxiliary_ranks(
    baseline: list[Evidence], graph_hits: list[Evidence], temporal_hits: list[Evidence],
    normalized: dict[Target, float],
) -> tuple[list[Evidence], list[Evidence]]:
    graph_ranked, graph_pool = _merge_graph_rank(baseline, graph_hits, normalized)
    if not temporal_hits:
        return graph_ranked, graph_pool

    graph = {_target(hit): hit for hit in graph_hits}
    temporal = {_target(hit): hit for hit in temporal_hits}
    pool_keys = [_target(item) for item in graph_pool]
    admitted = set(pool_keys)
    extras = [key for key in temporal if key not in admitted][:TEMPORAL_EXTRA_RERANK_SLOTS]
    combined = {_target(item): item for item in [*graph_ranked, *graph_pool]}
    for key in extras:
        combined.setdefault(key, graph.get(key, temporal[key]))
    for key, hit in temporal.items():
        if key in combined:
            combined[key] = combined[key].model_copy(update={"temporal_rank": hit.temporal_rank,
                                                            "temporal_score": hit.temporal_score})

    graph_max = max((item.graph_score or 0 for item in graph_hits), default=0) or 1
    temporal_max = max(item.temporal_score for item in temporal_hits)

    def fusion(key: Target) -> float:
        item = combined[key]
        return (normalized.get(key, 0.0) + GRAPH_BOOST_WEIGHT * (item.graph_score or 0) / graph_max
                + TEMPORAL_BOOST_WEIGHT * (item.temporal_score or 0) / temporal_max)

    # Protect the same leading baseline groups used by the graph's local fusion.
    baseline_head = [_target(item) for item in baseline[:RERANK_LIMIT - GRAPH_EXTRA_RERANK_SLOTS]]
    protected = set(baseline_head)
    local_keys = [*sorted(baseline_head[:5], key=fusion, reverse=True),
                  *sorted(baseline_head[5:], key=fusion, reverse=True),
                  *sorted((key for key in combined if key not in protected), key=fusion, reverse=True)]
    return [combined[key] for key in local_keys], [combined[key] for key in (*pool_keys, *extras)]


def _time_affinity(span: TemporalSpan, start_ms: int, end_ms: int) -> float:
    span_width = span.end_ms - span.start_ms + 1
    query_width = end_ms - start_ms + 1
    overlap = min(span.end_ms, end_ms) - max(span.start_ms, start_ms) + 1
    center_distance = abs((span.start_ms + span.end_ms) - (start_ms + end_ms))
    scale = max(query_width, span_width)
    weight = 1.0 if span.span_kind == "event" else 0.7
    return weight * (0.65 * overlap / min(query_width, span_width) + 0.35 * scale / (scale + center_distance))


def _temporal_overlap_matcher(terms: set[str]):
    """Score the query's lexical keys without building a full FTS document."""
    identifiers = {_singular(bytes.fromhex(key[2:]).decode()) for key in terms
                   if key.startswith("id") and not key.startswith("idh")}
    hashes = {key for key in terms if key.startswith("idh")}
    han = terms - {key for key in terms if key.startswith("id")}
    total = len(identifiers) + len(hashes) + len(han)
    aliases = []
    for word in identifiers:
        inflections = [word, word + "s", word + "es"]
        if word.endswith("y"):
            inflections.append(word[:-1] + "ies")
        aliases.append(tuple(form for form in inflections if _singular(form) == word))
    han_single = {key for key in han if len(key) == 1}
    han_bigrams = han - han_single

    def attached(char: str) -> bool:
        # The tokenizer separates Han runs from adjacent identifiers.
        return char.isalnum() and (char.isascii() or _HAN_LETTER(char) is None)

    def word_present(text: str, forms: tuple[str, ...]) -> bool:
        for form in forms:
            start = text.find(form)
            while start != -1:
                end = start + len(form)
                if not (start and attached(text[start - 1]) or end < len(text) and attached(text[end])):
                    return True
                start = text.find(form, start + 1)
        return False

    def overlap(content: str) -> float:
        if not total:
            return 0.0
        if header := _RECORDED_HEADER.match(content):
            content = f"{header['speaker']} {content[header.end():]}"
        normalized = unicodedata.normalize("NFKC", content).casefold()
        matches = sum(word_present(normalized, forms) for forms in aliases)
        matches += sum(key in normalized for key in han_bigrams)
        if hashes or han_single:
            lexemes, indexed_ids = index_terms(normalized)
            matches += len(hashes.intersection(indexed_ids.split())) + len(han_single.intersection(lexemes.split()))
        return matches / total

    return overlap


def _record_candidate(
    trace: list[EvidenceTrace], item: Evidence, stage: str, drop_reason: str | None,
    *, rank: int, source_visible: bool = True, graph_path: list[str] | None = None,
) -> None:
    trace.append(EvidenceTrace(
        stage=stage, drop_reason=drop_reason,
        disposition="observed" if stage == "pre_rerank" else "selected" if drop_reason is None else "omitted",
        turn_id=item.turn_id if source_visible else None, paired_turn_id=item.paired_turn_id if source_visible else None,
        memory_id=item.memory_id, slot_key=item.slot_key, rank=rank, rerank_score=item.rerank_score,
        episode_id=item.episode_id, episode_turn_ids=item.episode_turn_ids,
        graph_rank=item.graph_rank, graph_score=item.graph_score, graph_path=graph_path,
        temporal_rank=item.temporal_rank, temporal_score=item.temporal_score,
    ))


@dataclass(slots=True)
class _AuxiliaryHits:
    items: list[Evidence] = field(default_factory=list)
    memories: dict[str, Memory] = field(default_factory=dict)
    turns: dict[str, Turn] = field(default_factory=dict)
    paths: dict[Target, list[str]] = field(default_factory=dict)


def _materialize_visible_memory(row, cached: Memory | None) -> Memory:
    if cached is not None and (
        cached.version, cached.status, cached.valid_from, cached.valid_to, cached.superseded_by,
    ) == (row.version, row.status, row.valid_from, row.valid_to, row.superseded_by):
        return cached
    return row.materialize()


class MemoryService:
    def __init__(self, repo: StorageRepository, vectors: VectorStore | None, embedding: Embedding | None,
                 reranker: Reranker | None = None, *, enable_entity_graph: bool = False,
                 enable_temporal_index: bool = False, enable_episode_index: bool = False,
                 enable_entity_dossiers: bool = False, enable_session_scenes: bool = False,
                 enable_event_retrieval: bool = True, local_recall_reranker: Reranker | None = None):
        self.repo, self.vectors, self.embedding = repo, vectors, embedding
        self.reranker = reranker
        self.enable_entity_graph = enable_entity_graph
        self.enable_temporal_index = enable_temporal_index
        self.enable_episode_index = enable_episode_index
        self.enable_entity_dossiers = enable_entity_dossiers
        self.enable_session_scenes = enable_session_scenes
        self.enable_event_retrieval = enable_event_retrieval
        self.local_recall_reranker = local_recall_reranker
        self.index_write = asyncio.Lock()
        self.turn_index_write = asyncio.Lock()
        self.episode_index_write = asyncio.Lock()
        self.scene_index_write = asyncio.Lock()

    async def retrieve_entity_dossiers(
        self,
        scope: Scope,
        query: str,
        *,
        mode: QueryMode = "current",
        as_of: datetime | None = None,
        before_seq: int | None = None,
        trace: list[EvidenceTrace] | None = None,
    ) -> list[EntityDossier]:
        """Conditionally load clean, active-verified entity dossiers for aggregation/profile queries."""
        if not self.enable_entity_dossiers or mode != "current" or as_of is not None:
            return []
        if not needs_entity_dossier(query):
            return []
        mentions = extract_local_entities(query)
        if not mentions:
            return []
        ordered_keys = list(dict.fromkeys(
            [m.norm_key for m in mentions if m.entity_type in {"person", "name"}]
            + [m.norm_key for m in mentions if m.entity_type not in {"person", "name"}]
        ))
        try:
            dossiers = await asyncio.to_thread(self.repo.get_entity_dossiers, scope, ordered_keys, include_dirty=False)
        except Exception:
            logger.warning("Entity dossier read unavailable; proceeding without dossiers", exc_info=True)
            return []
        if not dossiers:
            return []

        max_dossiers = 2 if len(dossiers) >= 2 else 1
        verified: list[EntityDossier] = []
        for dossier in dossiers:
            if len(verified) >= max_dossiers:
                break
            if not dossier.summary_json.profile_points or not dossier.source_memory_ids or not dossier.source_turn_ids:
                await asyncio.to_thread(self.repo.mark_entity_dossiers_dirty, scope, [dossier.entity_key])
                if trace is not None:
                    trace.append(EvidenceTrace(
                        stage="entity_dossier", layer="L3", disposition="omitted",
                        drop_reason="empty_dossier_purged", dossier_id=dossier.dossier_id,
                        entity_key=dossier.entity_key,
                    ))
                continue
            stale = await asyncio.to_thread(self._is_dossier_stale, scope, dossier, before_seq=before_seq)
            if stale:
                await asyncio.to_thread(self.repo.mark_entity_dossiers_dirty, scope, [dossier.entity_key])
                if trace is not None:
                    trace.append(EvidenceTrace(
                        stage="entity_dossier", layer="L3", disposition="omitted",
                        drop_reason="stale_dossier_purged", dossier_id=dossier.dossier_id,
                        entity_key=dossier.entity_key,
                    ))
                continue
            verified.append(dossier)
        return verified

    def _is_dossier_stale(self, scope: Scope, dossier: EntityDossier, *, before_seq: int | None = None) -> bool:
        inactive_turns = self.repo.inactive_source_turn_ids(scope, dossier.source_turn_ids)
        if inactive_turns:
            return True
        expected_ids = set(dossier.source_memory_ids)
        active_memories = self.repo.get_visible_memories(scope, list(expected_ids), query_mode="current")
        if len(active_memories) != len(expected_ids):
            return True
        for memory in active_memories:
            if memory.status != "active":
                return True
            if before_seq is not None and memory.source_turn_seq >= before_seq:
                return True
        return False

    async def _scene_lexical(self, scope: Scope, query: str, limit: int = SCENE_CHANNEL_LIMIT) -> list[SessionScene]:
        try:
            return await asyncio.to_thread(self.repo.search_session_scenes_fts, scope, query, limit=limit)
        except Exception:
            logger.warning("Session scene lexical search unavailable; continuing without lexical scenes", exc_info=True)
            return []

    async def _scene_vector_hits(
        self, scope: Scope, vector: list[float], limit: int, trace: list[EvidenceTrace] | None = None,
    ) -> list[SceneVectorHit]:
        if not limit or not hasattr(self.vectors, "search_scenes"):
            return []
        try:
            return await asyncio.to_thread(self.vectors.search_scenes, scope, vector, limit)
        except Exception:
            logger.warning("Session scene vector retrieval unavailable; using lexical retrieval", exc_info=True)
            if trace is not None:
                trace.append(EvidenceTrace(stage="session_scene", drop_reason="scene_index_unavailable"))
            return []

    async def _prepare_scene_candidates(
        self,
        scope: Scope,
        query: str,
        *,
        before_seq: int | None,
        lexical_scenes: Sequence[SessionScene],
        dense_hits: Sequence[SceneVectorHit],
        trace: list[EvidenceTrace] | None = None,
        limit: int = SCENE_RERANK_LIMIT,
        include_topics: bool = False,
    ) -> list[SessionScene]:
        """Fuse lexical + dense scene hits, verify active turn provenance (0% obsolete leaks), return top candidates."""
        try:
            by_id: dict[str, SessionScene] = {}
            fts_ranks: dict[str, int] = {}
            for rank, scene in enumerate(lexical_scenes, start=1):
                if not include_topics and is_topic_scene(scene):
                    continue
                if before_seq is not None and scene.end_turn_seq >= before_seq:
                    continue
                if scene.scene_id not in fts_ranks:
                    fts_ranks[scene.scene_id] = rank
                by_id.setdefault(scene.scene_id, scene)

            dense_ranks: dict[str, int] = {}
            for rank, hit in enumerate(dense_hits, start=1):
                if hit.scene_id not in dense_ranks:
                    dense_ranks[hit.scene_id] = rank

            missing_dense = [sid for sid in dense_ranks if sid not in by_id]
            all_clean: list[SessionScene] | None = None
            if include_topics or missing_dense or len(by_id) < limit:
                raw_clean = await asyncio.to_thread(self.repo.get_session_scenes, scope, None, include_dirty=False)
                all_clean = [
                    s for s in raw_clean
                    if (include_topics or not is_topic_scene(s))
                    and (before_seq is None or s.end_turn_seq < before_seq)
                ]
                clean_by_id = {s.scene_id: s for s in all_clean}
                for sid in missing_dense:
                    if sid in clean_by_id:
                        by_id[sid] = clean_by_id[sid]

            rrf_scores: dict[str, float] = {}
            for sid in by_id:
                score = 0.0
                if sid in fts_ranks:
                    score += 1.0 / (60 + fts_ranks[sid])
                if sid in dense_ranks:
                    score += 1.0 / (60 + dense_ranks[sid])
                rrf_scores[sid] = score

            ordered = sorted(by_id.values(), key=lambda s: (-rrf_scores.get(s.scene_id, 0.0), -s.end_turn_seq))

            if all_clean is not None:
                mentions = [m.norm_key for m in extract_local_entities(query) if len(m.norm_key) >= 2]
                seen_ids = {s.scene_id for s in ordered}
                if include_topics:
                    topic_extras = [s for s in all_clean if is_topic_scene(s) and s.scene_id not in seen_ids]
                    if topic_extras:
                        query_terms = set(index_terms(query))
                        topic_extras.sort(
                            key=lambda s: (
                                -sum(1 for key in mentions if key in s.content.casefold()),
                                -len(query_terms & set(index_terms(s.content))),
                                -s.end_turn_seq,
                            ),
                        )
                        for scene in topic_extras:
                            ordered.append(scene)
                            seen_ids.add(scene.scene_id)
                if len(ordered) < limit:
                    for scene in all_clean:
                        if scene.scene_id in seen_ids:
                            continue
                        lowered = scene.content.casefold()
                        if not mentions or any(key in lowered for key in mentions):
                            ordered.append(scene)
                            seen_ids.add(scene.scene_id)
                        if len(ordered) >= max(limit * 2, 8):
                            break
        except Exception:
            logger.warning("Session scene read unavailable; proceeding without scenes", exc_info=True)
            return []

        if not ordered:
            return []

        all_turn_ids = list(dict.fromkeys(tid for scene in ordered for tid in scene.source_turn_ids))
        inactive = (
            await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, all_turn_ids)
            if all_turn_ids else set()
        )
        valid_regular: list[SessionScene] = []
        valid_topics: list[SessionScene] = []
        stale_sids: list[str] = []
        for scene in ordered:
            if not scene.summary_json.points or not scene.source_turn_ids:
                stale_sids.append(scene.session_id)
                continue
            if any(tid in inactive for tid in scene.source_turn_ids):
                stale_sids.append(scene.session_id)
                if trace is not None:
                    trace.append(EvidenceTrace(
                        stage="session_scene", layer="L3", disposition="omitted",
                        drop_reason="stale_scene_purged", scene_id=scene.scene_id,
                        session_id=scene.session_id,
                    ))
                continue
            if is_topic_scene(scene):
                valid_topics.append(scene)
            else:
                valid_regular.append(scene)
        if stale_sids:
            await asyncio.to_thread(self.repo.mark_session_scenes_dirty, scope, stale_sids)
        if not include_topics or not valid_topics:
            return valid_regular[:limit]
        reserved_topics = valid_topics[:min(TOPIC_SCENE_RESERVED_SLOTS, limit)]
        remaining = max(0, limit - len(reserved_topics))
        clean = [*reserved_topics, *valid_regular[:remaining]]
        if len(clean) < limit:
            clean.extend(valid_topics[len(reserved_topics):len(reserved_topics) + (limit - len(clean))])
        return clean

    @staticmethod
    def _select_reranked_scenes(
        scored: Sequence[tuple[SessionScene, float]],
        *,
        top1_score: float,
        max_scenes: int,
        trace: list[EvidenceTrace] | None = None,
        allow_topic_boost: bool = False,
        strict_topic_cutoff: bool = False,
    ) -> list[SessionScene]:
        base_cutoff = max(SCENE_RERANK_MIN_SCORE, top1_score * SCENE_RERANK_TOP1_RATIO)
        if strict_topic_cutoff:
            topic_cutoff = max(PROFILE_TOPIC_RERANK_MIN_SCORE, top1_score * PROFILE_TOPIC_RERANK_TOP1_RATIO)
        else:
            topic_cutoff = max(TOPIC_SCENE_RERANK_MIN_SCORE, top1_score * TOPIC_SCENE_RERANK_TOP1_RATIO)
        passing: list[tuple[int, SessionScene, float]] = []
        for rank, (scene, score) in enumerate(scored, start=1):
            cutoff = topic_cutoff if (allow_topic_boost and is_topic_scene(scene)) else base_cutoff
            if not isfinite(score) or score < cutoff:
                if trace is not None:
                    trace.append(EvidenceTrace(
                        stage="session_scene", layer="L3", disposition="omitted",
                        drop_reason="rerank_tail_pruned", scene_id=scene.scene_id,
                        session_id=scene.session_id, rank=rank, rerank_score=score,
                    ))
                continue
            passing.append((rank, scene, score))

        if not passing or max_scenes <= 0:
            return []

        if allow_topic_boost:
            topic_reserve = min(2 if max_scenes >= 3 else 1, max_scenes)
            passing_topics = [item for item in passing if is_topic_scene(item[1])]
            chosen_ids = {item[1].scene_id for item in passing_topics[:topic_reserve]}
            chosen = list(passing_topics[:topic_reserve])
            for item in passing:
                if len(chosen) >= max_scenes:
                    break
                if item[1].scene_id not in chosen_ids:
                    chosen.append(item)
                    chosen_ids.add(item[1].scene_id)
            chosen.sort(key=lambda item: item[0])
        else:
            chosen = passing[:max_scenes]
            chosen_ids = {item[1].scene_id for item in chosen}

        selected: list[SessionScene] = []
        for rank, scene, score in passing:
            if scene.scene_id in chosen_ids:
                selected.append(scene)
                if trace is not None:
                    trace.append(EvidenceTrace(
                        stage="session_scene", layer="L3", disposition="observed",
                        scene_id=scene.scene_id, session_id=scene.session_id, rank=rank, rerank_score=score,
                    ))
            elif trace is not None:
                trace.append(EvidenceTrace(
                    stage="session_scene", layer="L3", disposition="omitted",
                    drop_reason="scene_limit", scene_id=scene.scene_id,
                    session_id=scene.session_id, rank=rank, rerank_score=score,
                ))
        return selected

    async def index_session_scenes(
        self, scope: Scope, scenes: Sequence[SessionScene] | None = None, *, force: bool = False,
    ) -> int:
        """Index clean session scenes into the dense vector store (re-embedding refreshed scenes when force=True)."""
        if not hasattr(self.vectors, "upsert_scenes"):
            return 0
        async with self.scene_index_write:
            targets = list(scenes) if scenes is not None else await asyncio.to_thread(
                self.repo.get_session_scenes, scope, None, include_dirty=False,
            )
            targets = [s for s in targets if not s.dirty and s.content.strip()]
            if not targets:
                return 0
            if not force and hasattr(self.vectors, "get_scene_vectors"):
                indexed = await asyncio.to_thread(
                    self.vectors.get_scene_vectors, scope, [s.scene_id for s in targets],
                )
                targets = [s for s in targets if s.scene_id not in indexed]
            if not targets:
                return 0
            entries = await self._embed_rows(targets)
            if not entries:
                return 0
            return await asyncio.to_thread(self.vectors.upsert_scenes, entries)

    async def retrieve_session_scenes(
        self,
        scope: Scope,
        query: str,
        *,
        mode: QueryMode = "current",
        as_of: datetime | None = None,
        before_seq: int | None = None,
        extra_queries: Sequence[str] = (),
        top1_score: float = 0.0,
        max_scenes: int = 2,
        trace: list[EvidenceTrace] | None = None,
    ) -> list[SessionScene]:
        """Retrieve clean, active-verified grounded session scenes (MemScenes) via FTS + dense + rerank."""
        if not self.enable_session_scenes or mode != "current" or as_of is not None or max_scenes <= 0:
            return []
        if _DATE_QUESTION.search(query):
            return []
        queries = [q for q in [query, *extra_queries] if q and q.strip()]
        if not queries:
            return []
        fts_coro = asyncio.gather(*(self._scene_lexical(scope, q, limit=SCENE_CHANNEL_LIMIT) for q in queries))
        dense_hits: list[SceneVectorHit] = []
        if hasattr(self.vectors, "search_scenes"):
            async def _dense() -> list[SceneVectorHit]:
                try:
                    vectors = await self._scene_query_vectors(queries)
                    batches = await asyncio.gather(*(
                        self._scene_vector_hits(scope, vec, SCENE_CHANNEL_LIMIT, trace) for vec in vectors
                    ))
                    merged: dict[str, SceneVectorHit] = {}
                    for batch in batches:
                        for hit in batch:
                            if hit.scene_id not in merged or hit.score > merged[hit.scene_id].score:
                                merged[hit.scene_id] = hit
                    return sorted(merged.values(), key=lambda h: h.score, reverse=True)
                except Exception:
                    logger.warning("Session scene embedding unavailable; using lexical retrieval", exc_info=True)
                    return []

            fts_batches, dense_hits = await asyncio.gather(fts_coro, _dense())
        else:
            fts_batches = await fts_coro

        lexical_merged: list[SessionScene] = []
        seen_lex: set[str] = set()
        for batch in fts_batches:
            for scene in batch:
                if scene.scene_id not in seen_lex:
                    seen_lex.add(scene.scene_id)
                    lexical_merged.append(scene)

        want_topic_scenes = (
            mode == "current" and as_of is None
            and (needs_multi_session_aggregation(query) or needs_cross_session_profile_aggregation(query))
        )
        clean = await self._prepare_scene_candidates(
            scope, query, before_seq=before_seq, lexical_scenes=lexical_merged, dense_hits=dense_hits,
            trace=trace, limit=max(SCENE_RERANK_LIMIT, max_scenes * 2), include_topics=want_topic_scenes,
        )
        if not clean:
            return []
        if self.reranker is not None:
            try:
                scores = await self.reranker.rerank(query, [scene.content for scene in clean])
                scored = sorted(zip(clean, scores, strict=True), key=lambda pair: pair[1], reverse=True)
            except Exception:
                logger.warning("Session scene rerank failed; using fused order", exc_info=True)
                return clean[:1]
            return self._select_reranked_scenes(
                scored, top1_score=top1_score, max_scenes=max_scenes, trace=trace,
                allow_topic_boost=want_topic_scenes,
            )
        return clean[:1]

    async def search_sufficiency_followup(
        self,
        scope: Scope,
        query: str,
        sub_queries: list[str],
        *,
        mode: QueryMode,
        as_of: datetime | None,
        before_seq: int | None,
        exclude_turn_ids: set[str],
        limit: int,
        has_memories: bool,
        has_history: bool,
        primary_candidates: list[Evidence],
        primary_selected: list[Memory | Turn | EpisodeMatch],
        top1_score: float,
        trace: list[EvidenceTrace] | None = None,
    ) -> tuple[list[Evidence], list[Memory | Turn], dict[str, Turn], dict[str, Turn]]:
        """Run a targeted 2nd-hop retrieval pass driven by the sufficiency verifier."""
        if not sub_queries or mode != "current" or as_of is not None or self.reranker is None:
            return primary_candidates, [], {}, {}
        memory_pool = max(limit * 3, 60 if has_history and mode == "current" and as_of is None else 25)
        turn_pool = max(limit * 5, 40) if has_history else 0
        primary_memories = {item.memory_id: item for item in primary_selected if isinstance(item, Memory)}
        missing_mem_ids = list(dict.fromkeys(
            item.memory_id for item in primary_candidates
            if item.kind == "memory" and item.memory_id and item.memory_id not in primary_memories
        ))
        if missing_mem_ids:
            fetched = await asyncio.to_thread(self.repo.get_visible_memories, scope, missing_mem_ids, query_mode=mode, as_of=as_of)
            primary_memories.update({m.memory_id: m for m in fetched})
        known_primary = [
            item for item in primary_candidates
            if item.kind != "memory" or item.memory_id in primary_memories
        ]
        expansion_pool, expansion_memories, expansion_turns = await self._expanded_candidates(
            scope, sub_queries, mode, as_of, before_seq, exclude_turn_ids,
            memory_pool, turn_pool, has_memories, known_primary, primary_memories, trace,
        )
        if not expansion_pool:
            return primary_candidates, [], {}, {}
        exp_source_ids = list(dict.fromkeys(
            item.turn_id for item in expansion_pool
            if item.kind == "memory" and can_cite_source(expansion_memories[item.memory_id], scope)
        ))
        exp_assistant_turns = {
            item.turn_id: expansion_turns[item.turn_id] for item in expansion_pool
            if item.kind == "turn" and is_assistant_turn(expansion_turns[item.turn_id])
        }
        extra_sources_list, extra_pairs = await asyncio.gather(
            asyncio.to_thread(
                self.repo.get_visible_turns, scope, exp_source_ids, before_seq=before_seq, as_of=as_of,
            ) if exp_source_ids else asyncio.sleep(0, result=[]),
            self._preceding_users(
                scope, mode, as_of, exclude_turn_ids, exp_assistant_turns, trace=trace,
            ) if exp_assistant_turns else asyncio.sleep(0, result={}),
        )
        extra_sources = {turn.turn_id: turn for turn in extra_sources_list}
        reranked_exp = await self._rerank(query, expansion_pool, [
            memory_rerank_text(expansion_memories[item.memory_id], extra_sources.get(item.turn_id))
            if item.kind == "memory" else item.content for item in expansion_pool
        ], pool=expansion_pool)
        ranked_expansions = [
            item for item in reranked_exp if item.rerank_score is not None and isfinite(item.rerank_score)
        ]
        if not ranked_expansions:
            return primary_candidates, [], {}, {}
        head = primary_candidates[:limit]
        merged_candidates, entries = self._select_expansions(
            primary_candidates, ranked_expansions, head, expansion_memories, expansion_turns, scope, top1_score, trace,
        )
        selected_pairs = {
            item.turn_id: extra_pairs[item.turn_id]
            for item in entries if isinstance(item, Turn) and item.turn_id in extra_pairs
        }
        return merged_candidates, entries, extra_sources, selected_pairs

    async def write(
        self, scope: Scope, change: MemoryWrite, *, task_state=False, created_by="explicit_api", merge=False,
    ) -> MemoryWriteResult:
        result = await asyncio.to_thread(
            self.repo.write_memory, scope, change, task_state=task_state, created_by=created_by,
            **({"merge": True} if merge else {}),
        )
        await self._index_write(scope, result, change.content)
        return result

    async def ingest_agent_event(
        self, scope: Scope, draft: MemoryDraft, token_count: int, *, details=None,
    ) -> tuple[Turn, MemoryWriteResult]:
        turn, result = await asyncio.to_thread(self.repo.ingest_agent_event, scope, draft, token_count, details=details)
        if not result.idempotent_replay:
            await self._index_write(scope, result, draft.content, source=turn)
        return turn, result

    async def _scene_query_vectors(self, queries):
        return await self.embedding.embed(queries)

    async def _index_write(
        self, scope: Scope, result: MemoryWriteResult, content: str, *, source: Turn | None = None,
        vectors_committed: bool = False,
    ) -> None:
        """Update derived indexes only after the authority transaction commits."""
        if not vectors_committed:
            await self.sync_results([result])
        if self.enable_temporal_index and result.memory is not None and result.audit.action in {"ADD", "UPDATE", "MERGE"}:
            try:
                if source is None:
                    source = await asyncio.to_thread(self.repo.get_source_turn, scope, result.audit.source_turn_id)
                await asyncio.to_thread(self.index_temporal_target, scope, result.memory, source=source,
                                        content=content if result.audit.action == "MERGE" else None)
            except Exception:
                logger.warning("Derived temporal index update failed for memory; authoritative data was committed",
                               exc_info=True)

    async def sync_results(self, results: list[MemoryWriteResult]) -> None:
        memories = [entry.memory for entry in results if entry.memory and entry.audit.action in {"ADD", "UPDATE", "MERGE"}]
        if not memories:
            return
        try:
            async with self.index_write:
                vectors = await self.embedding.embed([memory.content for memory in memories])
                for memory, vector in zip(memories, vectors, strict=True):
                    await asyncio.to_thread(self.vectors.upsert, memory, vector)
        except Exception:
            logger.warning("Derived index update failed; SQLite committed %d changes", len(memories), exc_info=True)

    async def search(
        self, scope: Scope, query: str, mode: QueryMode = "current",
        as_of: datetime | None = None, slot_key: str | None = None, limit: int = 5,
        *, allow_dense: bool = True, use_rerank: bool = False,
    ) -> tuple[list[Evidence], list[Memory]]:
        validate_snapshot(mode, as_of)
        if (mode in {"history", "as_of"} and slot_key) or not query.strip():
            matches = await asyncio.to_thread(self.repo.list_memories, scope, mode, as_of, slot_key)
            if mode != "history":
                matches = matches[:limit]
            return [memory_evidence(item) for item in matches], matches

        pool = max(25, limit * 4)
        lexical_search = asyncio.to_thread(self.repo.search_fts, scope, query, mode, as_of, slot_key, pool)
        if allow_dense:
            lexical, (dense, _) = await asyncio.gather(lexical_search, self._dense_routes(scope, query, pool, 0))
        else:
            lexical, dense = await lexical_search, []
        scored, authorized = await self._score_memories(scope, mode, as_of, slot_key, lexical, dense)
        ranks = _memory_scores(scored, mode)
        scored.sort(key=lambda item: ranks[item.memory_id], reverse=True)
        if use_rerank and self.reranker is not None and len(scored) > 1:
            scored = await self._rerank(query, scored)
        return scored, [authorized[item.memory_id] for item in scored[:limit]]

    async def search_joint(
        self, scope: Scope, query: str, *, mode: QueryMode, as_of: datetime | None, before_seq: int | None,
        exclude_turn_ids: set[str], limit: int, has_memories: bool, has_history: bool,
        trace: list[EvidenceTrace] | None = None,
        temporal_query: TemporalQuery | None = None,
        adjacent_turns: dict[str, list[Turn]] | None = None,
        backreference_turn_ids: set[str] | None = None,
        query_expander: QueryExpander | None = None,
        expansion: QueryExpansionTelemetry | None = None,
        scenes_out: list[SessionScene] | None = None,
        selector_trace: dict | None = None, turns_only: bool = False, context_queue=None,
        semantic_tail=None,
    ) -> tuple[list[Evidence], list[Memory | Turn | EpisodeMatch], dict[str, Turn], dict[str, Turn]]:
        """Retrieve the joint ranking and L3 shortlist, optionally collecting neighbor turns and batched scenes."""
        validate_snapshot(mode, as_of)
        if self.enable_temporal_index:
            if temporal_query is None:
                temporal_query = route_query(query).temporal_query
        else:
            temporal_query = None
        if not query.strip() or (not has_memories and not has_history and mode == "current" and temporal_query is None):
            return [], [], {}, {}

        # Keep the calibrated primary search depth independent of the optional fill quota.
        assembly_limit = limit
        if context_queue is not None and context_queue.elastic:
            limit = min(12, limit)
        memory_pool = max(60, limit * 4)
        turn_pool = max(40, min(200, limit * 4 + len(exclude_turn_ids))) if has_history else 0
        memory_fts = (asyncio.sleep(0, result=[]) if turns_only else
                      asyncio.to_thread(self.repo.search_fts, scope, query, mode, as_of, None, memory_pool))
        memory_dense = not turns_only and (has_memories or (has_history and mode != "current"))
        use_episodes = self.enable_episode_index and has_history and not turns_only
        use_scenes = (
            scenes_out is not None and self.enable_session_scenes and mode == "current"
            and as_of is None and not _DATE_QUESTION.search(query)
        )
        local_recall = (self.local_recall_reranker is not None and self.reranker is not None
                        and self.enable_event_retrieval and adjacent_turns is not None and has_history
                        and len(query) <= 480 and limit > MIN_ARCHIVAL_KEEP)
        dense_depth = max(turn_pool, RECALL_DEPTH) if local_recall else turn_pool
        dense_args = (scope, query, memory_pool if memory_dense else 0, dense_depth)
        extra_dense = []
        if use_episodes or use_scenes:
            dense = self._dense_routes_with_episodes(
                *dense_args,
                episode_limit=EPISODE_CHANNEL_LIMIT if use_episodes else 0,
                scene_limit=SCENE_CHANNEL_LIMIT if use_scenes else 0,
                trace=trace,
            )
        else:
            dense = self._dense_routes(*dense_args)
        episode_lexical, episode_hits = [], []
        scene_lexical: list[SessionScene] = []
        scene_dense_hits: list[SceneVectorHit] = []
        if has_history:
            turns_fts = asyncio.to_thread(
                self.repo.search_turns_fts, scope, query, turn_pool, exclude_turn_seq=before_seq,
                query_mode=mode, as_of=as_of,
            )
            requests = [memory_fts, dense, turns_fts]
            if use_episodes:
                requests.append(self._episode_lexical(scope, query, trace))
            if use_scenes:
                requests.append(self._scene_lexical(scope, query, SCENE_CHANNEL_LIMIT))
            lexical, dense_hits, raw_lexical, *extra_lists = await asyncio.gather(*requests)
            if use_episodes or use_scenes:
                memory_hits, turn_hits, episode_hits, scene_dense_hits = dense_hits
            else:
                memory_hits, turn_hits = dense_hits
            cursor = 0
            if use_episodes:
                episode_lexical = extra_lists[cursor]
                cursor += 1
            if use_scenes:
                scene_lexical = extra_lists[cursor]
            if local_recall:
                turn_hits, extra_dense = turn_hits[:turn_pool], turn_hits[turn_pool:]
            (memories, authorized), (turns, raw) = await asyncio.gather(
                self._score_memories(scope, mode, as_of, None, lexical, memory_hits, before_seq=before_seq, trace=trace),
                self._score_turns(scope, mode, as_of, before_seq, exclude_turn_ids, raw_lexical, turn_hits, trace=trace),
            )
        else:
            requests = [memory_fts, dense]
            if use_scenes:
                requests.append(self._scene_lexical(scope, query, SCENE_CHANNEL_LIMIT))
            lexical, dense_hits, *extra_lists = await asyncio.gather(*requests)
            if use_episodes or use_scenes:
                memory_hits, _, _, scene_dense_hits = dense_hits
            else:
                memory_hits, _ = dense_hits
            if use_scenes:
                scene_lexical = extra_lists[0]
            memories, authorized = await self._score_memories(
                scope, mode, as_of, None, lexical, memory_hits, before_seq=before_seq, trace=trace,
            )
            turns, raw = [], {}

        selector_active = selector_trace is not None and getattr(self, "listwise", None) is not None
        diverse = getattr(self, "session_diversity", False)
        uncalibrated = list(turns) if selector_active or context_queue is not None else []
        fusion = self.local_fusion(query) if hasattr(self, "local_fusion") else None
        if fusion:
            from .local_fusion import split_channels

            if (semantic_tail is not None and getattr(self, "tail_backfill", False)
                    and mode == "current" and as_of is None):
                semantic_tail.collect(turns)
            strong_ids = set()
            memories, extra_memories = split_channels(memories, bge=fusion.bge, v2=fusion.v2, strong_ids=strong_ids)
            turns, extra_turns = split_channels(turns, bge=fusion.bge, v2=fusion.v2, strong_ids=strong_ids)
            extra_memories = [
                item if can_cite_source(authorized[item.memory_id], scope)
                else item.model_copy(update={"turn_id": None, "source_turn_seq": None})
                for item in extra_memories
            ]
        expand_current = query_expander is not None and mode == "current" and as_of is None and (has_memories or has_history)
        post_rerank_expand = (
            expand_current
            and getattr(query_expander, "weak_rerank_threshold", None) is not None
            and self.reranker is not None
        )
        top_dense_score = None
        if expand_current and not post_rerank_expand:
            top_dense_score = max((item.dense_score for item in [*memories, *turns]
                                   if item.dense_score is not None and isfinite(item.dense_score)), default=None)
        memory_scores = _memory_scores(memories, mode)
        memories.sort(key=lambda item: memory_scores[item.memory_id], reverse=True)
        turns.sort(key=lambda item: item.rrf_score, reverse=True)
        memory_head = _head_with_dense_reserve(memories, CHANNEL_LIMIT)
        turn_head = _head_with_dense_reserve(turns, CHANNEL_LIMIT)
        eligible_turns = turns
        if trace is not None:
            admitted_memory_ids = {item.memory_id for item in memory_head}
            for rank, item in enumerate(memories, start=1):
                if item.memory_id not in admitted_memory_ids:
                    _record_candidate(trace, item, "memory_channel", "channel_limit", rank=rank,
                                      source_visible=can_cite_source(authorized[item.memory_id], scope))
            admitted_turn_ids = {item.turn_id for item in turn_head}
            for rank, item in enumerate(turns, start=1):
                if item.turn_id not in admitted_turn_ids:
                    _record_candidate(trace, item, "turn_channel", "channel_limit", rank=rank)
        use_auxiliary = self.enable_entity_graph or temporal_query is not None
        known = {_target(item): item for item in [*memories, *turns]} if use_auxiliary else {}
        memories, turns = memory_head, turn_head
        local_memory = memory_scores[memories[0].memory_id] if memories else 1.0
        local_turn = turns[0].rrf_score if turns else 1.0
        # Normalize within a channel so a semantic-only hit can compete with the other channel's hybrid scores.
        def normalized(item: Evidence) -> float:
            return memory_scores[item.memory_id] / local_memory if item.kind == "memory" else item.rrf_score / local_turn

        ranked = sorted([*memories, *turns], key=normalized, reverse=True)
        rerank_pool = _head_with_dense_reserve(ranked, RERANK_LIMIT)
        graph_result = temporal_result = None
        joint_auxiliary = self.enable_entity_graph and temporal_query is not None
        graph_trace = [] if joint_auxiliary and trace is not None else trace
        temporal_trace = [] if joint_auxiliary and trace is not None else trace
        graph_request = temporal_request = None
        if self.enable_entity_graph:
            graph_request = partial(
                self._graph_hits,
                scope, query, mode, as_of, before_seq, exclude_turn_ids, ranked[:3],
                known, authorized, raw, graph_trace,
            )
        if temporal_query is not None:
            temporal_request = partial(
                self._temporal_hits,
                scope, query, temporal_query, mode, as_of, before_seq, exclude_turn_ids, ranked[:5],
                known, authorized, raw, temporal_trace,
            )
        if graph_request is not None and temporal_request is not None:
            auxiliary_started = perf_counter()
            if self._parallel_joint_reads():
                graph_result, temporal_result = await asyncio.gather(
                    asyncio.to_thread(graph_request, started=auxiliary_started),
                    asyncio.to_thread(temporal_request, started=auxiliary_started),
                )
            else:
                graph_result, temporal_result = await asyncio.to_thread(
                    self._read_joint_snapshot, graph_request, temporal_request, auxiliary_started,
                )
            joint_ms = (perf_counter() - auxiliary_started) * 1000
            if trace is not None:
                trace.extend(graph_trace)
                trace.extend(temporal_trace)
                trace.append(EvidenceTrace(stage="auxiliary_summary", disposition="observed",
                                           temporal_joint_elapsed_ms=joint_ms))
        elif graph_request is not None:
            graph_result = await asyncio.to_thread(graph_request, started=perf_counter())
        elif temporal_request is not None:
            temporal_result = await asyncio.to_thread(temporal_request, started=perf_counter())
        for channel in (graph_result, temporal_result):
            if channel is not None:
                authorized.update(channel.memories)
                raw.update(channel.turns)
        if use_auxiliary:
            ranked, rerank_pool = _merge_auxiliary_ranks(
                ranked, graph_result.items if graph_result is not None else [],
                temporal_result.items if temporal_result is not None else [],
                {key: normalized(row) for key, row in known.items()},
            )
        episode_matches = {}
        episode_pool = []
        if episode_lexical or episode_hits:
            episode_pool, episode_matches = await asyncio.to_thread(
                self._score_episodes, scope, mode, as_of, before_seq, exclude_turn_ids,
                episode_lexical, episode_hits, trace,
            )
            rerank_pool = [*rerank_pool, *episode_pool]
        expansion_pool = []
        if expand_current and not post_rerank_expand:
            expansion_info = expansion if expansion is not None else QueryExpansionTelemetry()
            try:
                sub_queries = await query_expander.expand(query, mode=mode, as_of=as_of,
                                                         top_dense_score=top_dense_score, telemetry=expansion_info)
                if sub_queries:
                    expansion_pool, expansion_memories, expansion_turns = await self._expanded_candidates(
                        scope, sub_queries, mode, as_of, before_seq, exclude_turn_ids,
                        memory_pool, turn_pool, memory_dense, [*ranked, *rerank_pool], authorized, trace,
                    )
                    authorized.update(expansion_memories)
                    raw.update(expansion_turns)
                    rerank_pool = [*rerank_pool, *expansion_pool]
            except Exception:
                logger.warning("Query expansion retrieval unavailable; using the original query", exc_info=True)
                if expansion_info.triggered:
                    expansion_info.status = "fallback"
                if trace is not None:
                    trace.append(EvidenceTrace(stage="expansion_channel", drop_reason="expansion_retrieval_unavailable"))
        graph_paths = graph_result.paths if graph_result is not None else {}
        if trace is not None:
            for rank, item in enumerate(rerank_pool, start=1):
                _record_candidate(trace, item, "pre_rerank", None, rank=rank,
                                  source_visible=item.kind != "memory" or can_cite_source(authorized[item.memory_id], scope),
                                  graph_path=graph_paths.get(_target(item)))
                if _protected_dense_turn(item):
                    trace.append(EvidenceTrace(stage="dense_reservation", disposition="observed",
                                               turn_id=item.turn_id, rank=item.dense_rank))
        source_candidates = ([*ranked, *rerank_pool]
                             if (use_auxiliary or expansion_pool) and self.reranker is not None else ranked)
        if fusion:
            source_candidates = [*source_candidates, *extra_memories]
        source_ids = list(dict.fromkeys(
            item.turn_id for item in source_candidates
            if item.kind == "memory" and can_cite_source(authorized[item.memory_id], scope)
        ))
        assistant_turns = {item.turn_id: raw[item.turn_id] for item in source_candidates
                           if item.kind == "turn" and is_assistant_turn(raw[item.turn_id])}
        if selector_active:
            assistant_turns.update({t.turn_id: t for t in raw.values() if is_assistant_turn(t)})
        multi_session_agg = mode == "current" and as_of is None and needs_multi_session_aggregation(query)
        profile_agg = mode == "current" and as_of is None and needs_cross_session_profile_aggregation(query)
        want_topic_scenes = multi_session_agg or profile_agg
        strict_topic_cutoff = profile_agg and not multi_session_agg
        scene_rerank_limit = (
            MULTI_SESSION_SCENE_RERANK_LIMIT + 2 if multi_session_agg
            else (SCENE_RERANK_LIMIT + TOPIC_SCENE_RESERVED_SLOTS if profile_agg else SCENE_RERANK_LIMIT)
        )
        scene_max_select = MULTI_SESSION_MAX_SCENES if multi_session_agg else 2
        scene_candidates: list[SessionScene] = []
        if use_scenes:
            sources, pairs, scene_candidates = await asyncio.gather(
                asyncio.to_thread(self.repo.get_visible_turns, scope, source_ids, before_seq=before_seq, as_of=as_of),
                self._preceding_users(scope, mode, as_of, exclude_turn_ids, assistant_turns, trace=trace),
                self._prepare_scene_candidates(
                    scope, query, before_seq=before_seq, lexical_scenes=scene_lexical,
                    dense_hits=scene_dense_hits, trace=trace, limit=scene_rerank_limit,
                    include_topics=want_topic_scenes,
                ),
            )
        else:
            sources, pairs = await asyncio.gather(
                asyncio.to_thread(self.repo.get_visible_turns, scope, source_ids, before_seq=before_seq, as_of=as_of),
                self._preceding_users(scope, mode, as_of, exclude_turn_ids, assistant_turns, trace=trace),
            )
        sources_by_id = {turn.turn_id: turn for turn in sources}
        top1_score = 0.0
        ranked_expansions = []
        expansion_targets = {_target(item) for item in expansion_pool}
        if self.reranker is not None and len(rerank_pool) > 1:
            primary_docs = [
                memory_rerank_text(authorized[item.memory_id], sources_by_id.get(item.turn_id))
                if item.kind == "memory" else item.content for item in rerank_pool
            ]
            scene_scores: list[float] | None = None
            if scene_candidates:
                scene_docs = [scene.content for scene in scene_candidates]
                try:
                    combined_scores = await self.reranker.rerank(query, [*primary_docs, *scene_docs])
                    primary_scores = combined_scores[:len(primary_docs)]
                    scene_scores = combined_scores[len(primary_docs):]
                    reranked_head = [
                        item.model_copy(update={"rerank_score": score})
                        for item, score in zip(rerank_pool, primary_scores, strict=True)
                    ]
                    reranked_head.sort(key=lambda item: item.rerank_score, reverse=True)
                    reranked_targets = {_target(item) for item in rerank_pool}
                    ranked = [*reranked_head, *(item for item in ranked if _target(item) not in reranked_targets)]
                except Exception as exc:
                    logger.warning("Reranking failed; using local scores (%s)", type(exc).__name__)
                    scene_scores = None
            else:
                ranked = await self._rerank(query, ranked, primary_docs, pool=rerank_pool)
            if episode_pool:
                reranked_episodes = [item for item in ranked if item.kind == "episode"]
                episode_pool = reranked_episodes or episode_pool
                ranked = [item for item in ranked if item.kind != "episode"]
            if expansion_targets:
                ranked_expansions = [item for item in ranked if _target(item) in expansion_targets
                                     and item.rerank_score is not None and isfinite(item.rerank_score)]
                ranked = [item for item in ranked if _target(item) not in expansion_targets]
            top1_score = max(
                (item.rerank_score for item in ranked
                 if item.rerank_score is not None and isfinite(item.rerank_score)),
                default=0.0,
            )
            if scenes_out is not None and scene_candidates:
                if scene_scores is not None and len(scene_scores) == len(scene_candidates):
                    scored_scenes = sorted(
                        zip(scene_candidates, scene_scores, strict=True), key=lambda pair: pair[1], reverse=True,
                    )
                    scenes_out.extend(self._select_reranked_scenes(
                        scored_scenes, top1_score=top1_score, max_scenes=scene_max_select, trace=trace,
                        allow_topic_boost=want_topic_scenes, strict_topic_cutoff=strict_topic_cutoff,
                    ))
                else:
                    scenes_out.extend(scene_candidates[:1])
        elif scenes_out is not None and scene_candidates:
            if self.reranker is not None:
                try:
                    scene_scores = await self.reranker.rerank(query, [s.content for s in scene_candidates])
                    scored_scenes = sorted(
                        zip(scene_candidates, scene_scores, strict=True), key=lambda pair: pair[1], reverse=True,
                    )
                    scenes_out.extend(self._select_reranked_scenes(
                        scored_scenes, top1_score=top1_score, max_scenes=scene_max_select, trace=trace,
                        allow_topic_boost=want_topic_scenes, strict_topic_cutoff=strict_topic_cutoff,
                    ))
                except Exception:
                    logger.warning("Session scene rerank failed; using fused order", exc_info=True)
                    scenes_out.extend(scene_candidates[:1])
            else:
                scenes_out.extend(scene_candidates[:1])
        if post_rerank_expand and (len(rerank_pool) > 1 or len(rerank_pool) == 0):
            expansion_info = expansion if expansion is not None else QueryExpansionTelemetry()
            try:
                sub_queries = await query_expander.expand_weak_rerank(
                    query, mode=mode, as_of=as_of, top_rerank_score=top1_score, telemetry=expansion_info,
                )
                if sub_queries:
                    expansion_pool, expansion_memories, expansion_turns = await self._expanded_candidates(
                        scope, sub_queries, mode, as_of, before_seq, exclude_turn_ids,
                        memory_pool, turn_pool, memory_dense, [*ranked, *rerank_pool], authorized, trace,
                    )
                    if expansion_pool:
                        authorized.update(expansion_memories)
                        raw.update(expansion_turns)
                        exp_source_ids = list(dict.fromkeys(
                            item.turn_id for item in expansion_pool
                            if item.kind == "memory" and item.turn_id not in sources_by_id
                            and can_cite_source(authorized[item.memory_id], scope)
                        ))
                        exp_assistant_turns = {
                            item.turn_id: raw[item.turn_id] for item in expansion_pool
                            if item.kind == "turn" and item.turn_id not in pairs and is_assistant_turn(raw[item.turn_id])
                        }
                        if exp_source_ids or exp_assistant_turns:
                            extra_sources, extra_pairs = await asyncio.gather(
                                asyncio.to_thread(
                                    self.repo.get_visible_turns, scope, exp_source_ids, before_seq=before_seq, as_of=as_of,
                                ) if exp_source_ids else asyncio.sleep(0, result=[]),
                                self._preceding_users(
                                    scope, mode, as_of, exclude_turn_ids, exp_assistant_turns, trace=trace,
                                ) if exp_assistant_turns else asyncio.sleep(0, result={}),
                            )
                            sources_by_id.update({turn.turn_id: turn for turn in extra_sources})
                            pairs.update(extra_pairs)
                        reranked_exp = await self._rerank(query, expansion_pool, [
                            memory_rerank_text(authorized[item.memory_id], sources_by_id.get(item.turn_id))
                            if item.kind == "memory" else item.content for item in expansion_pool
                        ], pool=expansion_pool)
                        ranked_expansions = [
                            item for item in reranked_exp
                            if item.rerank_score is not None and isfinite(item.rerank_score)
                        ]
            except Exception:
                logger.warning("Weak-rerank query expansion unavailable; using the original query", exc_info=True)
                if expansion_info.triggered:
                    expansion_info.status = "fallback"
                if trace is not None:
                    trace.append(EvidenceTrace(stage="expansion_channel", drop_reason="expansion_retrieval_unavailable"))

        raw_by_source: dict[str, Evidence] = {}
        for item in ranked:
            if (item.kind == "turn" and item.turn_id is not None and item.turn_id not in raw_by_source
                    and item.rerank_score is not None and isfinite(item.rerank_score)):
                raw_by_source[item.turn_id] = item
        fact_overlap_ids = [
            item.memory_id for item in ranked
            if item.kind == "memory" and item.memory_id is not None and item.turn_id in raw_by_source
            and authorized[item.memory_id].memory_type == "fact"
            and authorized[item.memory_id].status == "active"
            and can_cite_source(authorized[item.memory_id], scope)
        ]
        multi_source_ids = (
            await asyncio.to_thread(self.repo.multi_source_memory_ids, scope, fact_overlap_ids)
            if fact_overlap_ids and hasattr(self.repo, "multi_source_memory_ids") else set()
        )
        active_lines_by_slot: dict[tuple[str, str, str], set[str]] = {}
        if mode == "history":
            for item in ranked:
                if item.kind == "memory" and item.memory_id in authorized:
                    mem = authorized[item.memory_id]
                    if mem.status == "active" and mem.slot_key:
                        skey = (mem.visibility, mem.memory_type, mem.slot_key)
                        active_lines_by_slot.setdefault(skey, set()).update(
                            line.strip() for line in mem.content.splitlines() if line.strip()
                        )
        seen_sources = set()
        promoted_turns = set()
        distinct = []
        for rank, item in enumerate(ranked, start=1):
            memory = authorized[item.memory_id] if item.kind == "memory" else None
            if (mode == "history" and memory is not None and memory.status == "superseded" and memory.slot_key):
                skey = (memory.visibility, memory.memory_type, memory.slot_key)
                active_lines = active_lines_by_slot.get(skey)
                if active_lines:
                    mem_lines = {line.strip() for line in memory.content.splitlines() if line.strip()}
                    if mem_lines and mem_lines <= active_lines:
                        if trace is not None:
                            _record_candidate(trace, item, "reranked_pool", "merge_ancestor_subsumed", rank=rank)
                        continue
            if memory is not None and not can_cite_source(memory, scope):
                item = item.model_copy(update={"turn_id": None, "source_turn_seq": None})
            if item.turn_id is not None:
                if item.turn_id in seen_sources:
                    if not (item.kind == "turn" and item.turn_id in promoted_turns) and trace is not None:
                        _record_candidate(trace, item, "reranked_pool", "deduped_source", rank=rank)
                    continue
                if (memory is not None and memory.memory_type == "fact" and memory.status == "active"
                        and item.memory_id not in multi_source_ids and item.turn_id in raw_by_source
                        and item.rerank_score is not None and isfinite(item.rerank_score)):
                    raw_item = raw_by_source[item.turn_id]
                    if raw_item.rerank_score >= item.rerank_score - RAW_TURN_PREFER_MARGIN:
                        if trace is not None:
                            _record_candidate(trace, item, "reranked_pool", "deduped_source", rank=rank)
                        seen_sources.add(item.turn_id)
                        promoted_turns.add(item.turn_id)
                        distinct.append(raw_item.model_copy(
                            update={"rerank_score": max(item.rerank_score, raw_item.rerank_score)}
                        ))
                        continue
                seen_sources.add(item.turn_id)
            distinct.append(item)
        # A memory can outrank its identical raw source. Only raw representatives expand into a pair.
        expansion_pairs = {item.turn_id: pairs[item.turn_id] for item in ranked_expansions if item.turn_id in pairs}
        all_pairs = pairs
        pairs = {item.turn_id: pairs[item.turn_id] for item in distinct if item.kind == "turn" and item.turn_id in pairs}
        if diverse:
            from .local_fusion import _conflicts, diverse_anchors, protect_first

            conflicts = _conflicts(query, [*distinct, *pairs.values()])
            distinct = [x for x in distinct if id(x) not in conflicts]
            surviving = {x.turn_id for x in distinct}
            pairs = {u: t for u, t in pairs.items() if u in surviving and id(t) not in conflicts}
            ranked = _merge_turn_pairs(distinct, pairs)
            for item in ranked:
                src = raw.get(item.turn_id) or sources_by_id.get(item.turn_id)
                if src:
                    item.session_id = src.session_id
            protect_first(ranked)
            ranked = diverse_anchors(query, ranked, 2)
        else:
            ranked = _diversify_sessions(_merge_turn_pairs(distinct, pairs), sources_by_id | raw)
        if fusion:
            ranked = await fusion.select(query, ranked, [*extra_memories, *extra_turns], capacity=limit, pool=12,
                                         strong_ids=strong_ids, per_session=2 if diverse else None)
        if adjacent_turns is not None and limit >= ADJACENT_ANCHOR_LIMIT:
            ranked = _promote_question_anchor(ranked, raw, trace)
        head = ranked[:limit]
        if top1_score > 0:
            if adjacent_turns is not None and not needs_multi_evidence_tools(query):
                cutoff = max(0.20, top1_score * 0.35)
            else:
                cutoff = max(0.15, top1_score * 0.25)
            head = [item for rank, item in enumerate(head, 1)
                    if rank <= MIN_ARCHIVAL_KEEP or item.rerank_score is None or item.rerank_score >= cutoff]
            kept = len(head)
            eligible = (self.enable_event_retrieval and adjacent_turns is not None and has_history
                        and len(ranked) >= 8 and len(query) <= 480)
            hits = []
            if eligible and len(head) < min(limit, EVENT_SHORTLIST):
                broad = broad_query(query)
                if needs_events(query, top1_score, broad):
                    try:
                        hits = await asyncio.to_thread(
                            session_hits, self.repo, scope, ranked, raw, query, mode, as_of, before_seq, exclude_turn_ids,
                            _temporal_overlap_matcher(temporal_query_terms(query)),
                        )
                    except Exception:
                        logger.warning("Session window retrieval unavailable", exc_info=True)
                        if trace is not None:
                            trace.append(EvidenceTrace(stage="event_window", drop_reason="event_window_unavailable"))
                    else:
                        weights = expand_pool(ranked, hits, raw, trace)
                        head = complete_shortlist(ranked, head, weights, raw, limit=limit, top=top1_score, broad=broad)
            user_ids = set()
            if eligible and pairs and (focus := question_focus(query)):
                head, user_ids = prioritize_user_sources(
                    ranked, head, raw, pairs, focus, protected=kept, limit=limit, top=top1_score,
                )
            if trace is not None:
                for rank, item in enumerate(head[kept:], kept + 1):
                    stage = "user_supplement" if item.turn_id in user_ids else "event_supplement"
                    _record_candidate(trace, item, stage, None, rank=rank)
            original_size = len(ranked)
            if (eligible and local_recall and len(head) < min(limit, RECALL_SHORTLIST)
                    and needs_events(query, top1_score, broad_query(query))):
                try:
                    tail, extra = await self._score_turns(
                        scope, mode, as_of, before_seq, exclude_turn_ids, [], extra_dense, trace=trace,
                    )
                    raw.update(extra)

                    async def neighbors(anchor: Turn):
                        return await asyncio.to_thread(
                            session_hits, self.repo, scope, [turn_evidence(anchor, "L3")],
                            {anchor.turn_id: anchor}, query, mode, as_of,
                            before_seq, exclude_turn_ids, lambda _: 0.0,
                        )

                    async def session_windows(anchors: list[Turn]):
                        return await asyncio.to_thread(
                            session_hits, self.repo, scope, [turn_evidence(t, "L3") for t in anchors],
                            {t.turn_id: t for t in anchors}, query, mode, as_of,
                            before_seq, exclude_turn_ids, lambda _: 0.0, radius=SESSION_RADIUS,
                        )

                    links = await recall_sources(
                        self.local_recall_reranker, query, ranked, head, raw, [*eligible_turns, *tail], hits,
                        limit=limit, trace=trace, neighbors=neighbors, session_windows=session_windows,
                    )
                    prior = head
                    head = select_session_evidence(query, ranked, head, raw, pairs, links,
                                                   limit=limit, extra=ranked[original_size:])
                    if trace is not None and head != prior:
                        for rank, item in enumerate(head, 1):
                            if item not in prior:
                                _record_candidate(trace, item, "session_selection", None, rank=rank)
                        for rank, item in enumerate(prior, 1):
                            if item not in head:
                                _record_candidate(trace, item, "session_selection", "session_replaced", rank=rank)
                except Exception:
                    logger.warning("Supplemental recall unavailable", exc_info=True)
                    if trace is not None:
                        trace.append(EvidenceTrace(stage="recall", drop_reason="recall_unavailable"))
            if eligible and local_recall:
                ranker, matches = None, []
                supplements = {e.turn_id for e in ranked[original_size:]}
                try:
                    plan = None if pairs else topic_plan(query, ranked, head, raw, supplements)
                    if plan:
                        ranker, slots = plan
                        seeds = ranker.anchors()
                        windows = await asyncio.to_thread(
                            session_hits, self.repo, scope, [turn_evidence(t, "L3") for t in seeds],
                            {t.turn_id: t for t in seeds}, query, mode, as_of,
                            before_seq, exclude_turn_ids, lambda _: 0.0,
                            radius=TOPIC_RADIUS, max_anchors=TOPIC_ANCHORS,
                        )
                        matches = replace_topics(ranked, raw, slots, ranker.matches(windows), trace)
                except Exception:
                    logger.warning("Topic recall unavailable", exc_info=True)
                    if trace is not None:
                        trace.append(EvidenceTrace(stage="topic_recall", drop_reason="topic_recall_unavailable"))
                previous = head
                head = choose_quotes(query, ranked, head, raw, pairs, ranker, matches, supplements)
                if trace is not None and head != previous:
                    for rank, item in enumerate(head, 1):
                        if item not in previous:
                            _record_candidate(trace, item, "quote_selection", None, rank=rank)
                    for rank, item in enumerate(previous, 1):
                        if item not in head:
                            _record_candidate(trace, item, "quote_selection", "quote_replaced", rank=rank)
        if trace is not None:
            retained = {_target(item) for item in head}
            for rank, item in enumerate(ranked, 1):
                if _target(item) not in retained:
                    reason = "retrieval_limit" if rank > limit else "rerank_tail_pruned"
                    _record_candidate(trace, item, "shortlist", reason, rank=rank)
        if context_queue is not None:
            anchors = [x for x in head if x.kind == "turn"]
            retained = [x for x in head if x.kind != "turn"]
            pool, options = await context_queue.select(
                self, scope, query, mode, as_of, uncalibrated, raw, anchors,
                assembly_limit - len(retained), selector_trace,
            )
            raw.update({row.turn.turn_id: row.turn for row in options})
            position = iter(row.evidence for row in options[:context_queue.priority])
            prefix = [next(position, None) if x.kind == "turn" else x for x in head]
            main = [x for x in prefix if x is not None] + list(position)
            head = main + [row.evidence for row in options[context_queue.priority:]]
            context_queue.priority = len(main)
            pairs = {row.turn.turn_id: row.neighbor for row in options if row.neighbor}
            in_pool = {row.turn_id for row in pool}
            ranked = pool + [x for x in ranked if x.kind != "turn" or x.turn_id not in in_pool]
        elif selector_active:
            selection = await self.select_turns(scope, query, uncalibrated, raw, head,
                                                min(12 if getattr(self, "context_budget", 1800) >= 3200 else 8, limit),
                                                selector_trace, as_of=as_of, pairs=all_pairs)
            if selection:
                head = [row.evidence for row in selection]
                pairs = {row.turn.turn_id: row.neighbor for row in selection if row.neighbor}
                ranked = head + [x for x in ranked if x.turn_id not in {z.turn_id for z in head}]
        selected = [authorized[item.memory_id] if item.kind == "memory" else raw[item.turn_id] for item in head]
        if trace is not None:
            for rank, item in enumerate(head, start=1):
                _record_candidate(trace, item, "selected_for_assembly", None, rank=rank)
        if adjacent_turns is not None:
            anchors = self._adjacent_anchors(head, sources_by_id | raw)
            if anchors:
                top = anchors.get(head[0].turn_id)
                backreference = (top.turn_id if top is not None and _ADJACENT_BACKREFERENCE.search(
                    _RECORDED_HEADER.sub("", top.content, count=1).lstrip()
                ) else None)
                followup = (
                    top.turn_id
                    if (top is not None and temporal_query is None
                        and not _DATE_QUESTION.search(query)
                        and not needs_multi_evidence_tools(query))
                    else None
                )
                neighbors, extras = await asyncio.to_thread(
                    self._read_adjacent_turns, scope, mode, as_of, before_seq, exclude_turn_ids, anchors, trace,
                    backreference=backreference, followup=followup,
                )
                adjacent_turns.update(neighbors)
                if backreference_turn_ids is not None:
                    backreference_turn_ids.update(extras)
        if episode_pool:
            ranked = _interleave_scores(ranked, episode_pool)
            episode_ranks = {item.episode_id: rank for rank, item in enumerate(ranked, 1) if item.kind == "episode"}
            supplements = []
            used_sessions = set()
            for item in episode_pool:
                match = episode_matches[item.episode_id]
                if (item.rerank_score is not None and
                        (not isfinite(item.rerank_score)
                         or item.rerank_score < max(EPISODE_RERANK_MIN_SCORE, top1_score * EPISODE_RERANK_TOP1_RATIO))):
                    if trace is not None:
                        _record_candidate(trace, item, "episode_shortlist", "rerank_tail_pruned", rank=episode_ranks[item.episode_id])
                    continue
                if match.session_id in used_sessions or len(supplements) >= EPISODE_ASSEMBLY_LIMIT:
                    if trace is not None:
                        _record_candidate(trace, item, "episode_shortlist", "episode_diversity_limit", rank=episode_ranks[item.episode_id])
                    continue
                used_sessions.add(match.session_id)
                supplements.append(match)
                if trace is not None:
                    _record_candidate(trace, item, "selected_for_assembly", None, rank=episode_ranks[item.episode_id])
            pack_after = min(5, limit)
            selected[pack_after:pack_after] = supplements
        selected_pairs = {item.turn_id: pairs[item.turn_id] for item in head if item.turn_id in pairs}
        if ranked_expansions:
            ranked, entries = self._select_expansions(
                ranked, ranked_expansions, head, authorized, raw, scope, top1_score, trace,
            )
            pack_after = min(EXPANSION_PROTECTED_PRIMARIES, limit)
            selected[pack_after:pack_after] = entries
            selected_pairs.update({item.turn_id: expansion_pairs[item.turn_id] for item in entries
                                   if isinstance(item, Turn) and item.turn_id in expansion_pairs})
        return ranked, selected, sources_by_id, selected_pairs

    async def _expanded_dense(
        self, scope: Scope, queries: list[str], memory_limit: int, turn_limit: int,
    ):
        vectors = await self.embedding.embed(queries)
        if len(vectors) != len(queries):
            raise ValueError("Unexpected number of query expansion vectors")
        return await asyncio.gather(*(
            asyncio.gather(self._vector_hits(scope, vector, memory_limit, turns=False),
                           self._vector_hits(scope, vector, turn_limit, turns=True))
            for vector in vectors
        ))

    async def _expanded_candidates(
        self, scope: Scope, queries: list[str], mode: QueryMode, as_of: datetime | None, before_seq: int | None,
        excluded: set[str], memory_limit: int, turn_limit: int, memory_dense: bool,
        primary: list[Evidence], primary_memories: dict[str, Memory], trace: list[EvidenceTrace] | None,
    ) -> tuple[list[Evidence], dict[str, Memory], dict[str, Turn]]:
        async def lexical(query):
            memories = asyncio.to_thread(self.repo.search_fts, scope, query, mode, as_of, None, memory_limit)
            if not turn_limit:
                return await memories, []
            turns = asyncio.to_thread(self.repo.search_turns_fts, scope, query, turn_limit, exclude_turn_seq=before_seq)
            return await asyncio.gather(memories, turns)

        lexical_results, dense_results = await asyncio.gather(
            asyncio.gather(*(lexical(query) for query in queries)),
            self._expanded_dense(scope, queries, memory_limit if memory_dense else 0, turn_limit),
        )

        async def score(lexical_hits, dense_hits):
            memories, turns = lexical_hits
            dense_memories, dense_turns = dense_hits
            guard_trace = [] if trace is not None else None
            memory_result, turn_result = await asyncio.gather(
                self._score_memories(scope, mode, as_of, None, memories, dense_memories,
                                     before_seq=before_seq, trace=guard_trace),
                self._score_turns(scope, mode, as_of, before_seq, excluded, turns, dense_turns, trace=guard_trace),
            )
            return memory_result, turn_result, guard_trace

        scored = await asyncio.gather(*(score(lexical_hits, dense_hits)
                                        for lexical_hits, dense_hits in zip(lexical_results, dense_results, strict=True)))
        primary_targets = {_target(item) for item in primary}
        used_sources = {item.turn_id for item in primary if item.kind == "turn" or
                        (item.kind == "memory" and can_cite_source(primary_memories[item.memory_id], scope))}
        best, scores, authorized, raw = {}, {}, {}, {}
        for (memories, memory_rows), (turns, raw_rows), guard_trace in scored:
            authorized.update(memory_rows)
            raw.update(raw_rows)
            if trace is not None:
                trace.extend(item.model_copy(update={"stage": "expansion_eligibility"}) for item in guard_trace)
            for item in [*memories, *turns]:
                key = _target(item)
                if item.kind == "memory" and item.turn_id in excluded:
                    if trace is not None:
                        _record_candidate(trace, item, "expansion_eligibility", "working_window_source", rank=0,
                                          source_visible=can_cite_source(authorized[item.memory_id], scope))
                    continue
                if key in primary_targets:
                    continue
                scores.setdefault(key, []).append(item.rrf_score)
                if key not in best or item.rrf_score > best[key].rrf_score:
                    best[key] = item

        # Prefer a strong rank within one subquery, using agreement as a tie-breaker.
        candidates = sorted(best.values(), key=lambda item: (item.rrf_score, sum(scores[_target(item)])), reverse=True)
        pool = []
        for rank, item in enumerate(candidates, 1):
            citable = item.kind == "turn" or can_cite_source(authorized[item.memory_id], scope)
            source_id = item.turn_id if citable else None
            if source_id in used_sources:
                reason = "deduped_source"
            elif len(pool) >= EXPANSION_EXTRA_RERANK_SLOTS:
                reason = "channel_limit"
            else:
                reason = None
                pool.append(item)
                if source_id is not None:
                    used_sources.add(source_id)
            if trace is not None:
                _record_candidate(trace, item, "expansion_channel", reason, rank=rank, source_visible=citable)
        return (pool, {item.memory_id: authorized[item.memory_id] for item in pool if item.kind == "memory"},
                {item.turn_id: raw[item.turn_id] for item in pool if item.kind == "turn"})

    @staticmethod
    def _select_expansions(ranked, supplemental, head, authorized, raw, scope, top1_score, trace):
        supplemental = [item.model_copy(update={"turn_id": None, "source_turn_seq": None})
                        if item.kind == "memory" and not can_cite_source(authorized[item.memory_id], scope) else item
                        for item in supplemental]
        ranked = _interleave_scores(ranked, supplemental)
        protected_sources = {source for item in head for source in (item.turn_id, item.paired_turn_id) if source}
        supplemental_targets = {_target(item) for item in supplemental}
        selected = []
        for rank, item in enumerate(ranked, 1):
            if _target(item) not in supplemental_targets:
                continue
            if item.turn_id in protected_sources:
                reason = "deduped_source"
            elif item.rerank_score < max(0.20, top1_score * 0.40):
                reason = "rerank_tail_pruned"
            elif len(selected) >= EXPANSION_ASSEMBLY_LIMIT:
                reason = "expansion_assembly_limit"
            else:
                reason = None
                selected.append(authorized[item.memory_id] if item.kind == "memory" else raw[item.turn_id])
            if trace is not None:
                _record_candidate(trace, item, "expansion_shortlist" if reason else "selected_for_assembly", reason,
                                  rank=rank)
        return ranked, selected

    @staticmethod
    def _adjacent_anchors(head: list[Evidence], visible: dict[str, Turn]) -> dict[str, Turn]:
        anchors = {}
        for item in head:
            if item.turn_id not in visible:
                continue
            scored = (item, item.paired_candidate) if item.paired_candidate is not None else (item,)
            if any(candidate.rerank_score is not None and isfinite(candidate.rerank_score)
                   and candidate.rerank_score >= ADJACENT_MIN_RERANK_SCORE for candidate in scored):
                anchors[item.turn_id] = visible[item.turn_id]
                if len(anchors) == ADJACENT_ANCHOR_LIMIT:
                    break
        return anchors

    def _read_adjacent_turns(
        self, scope: Scope, mode: QueryMode, as_of: datetime | None, before_seq: int | None,
        excluded: set[str], anchors: dict[str, Turn], trace: list[EvidenceTrace] | None, *,
        backreference: str | None = None, followup: str | None = None,
    ) -> tuple[dict[str, list[Turn]], list[str]]:
        adjacent = self.repo.get_adjacent_turns(scope, list(anchors), before_seq=before_seq, as_of=as_of)
        extra_before = None
        if backreference in adjacent:
            previous = self.repo.get_adjacent_turns(scope, [backreference], window_before=2, window_after=0,
                                                   before_seq=before_seq, as_of=as_of).get(backreference, [])
            if len(previous) == 2 and not any(previous[0].turn_id == turn.turn_id
                                               for turns in adjacent.values() for turn in turns):
                extra_before = previous[0].turn_id
                adjacent[backreference] = [previous[0], *adjacent[backreference]]
        extra_after = None
        if followup in adjacent:
            next_turn = next((turn for turn in adjacent[followup] if turn.turn_seq > anchors[followup].turn_seq), None)
            if next_turn is not None and _ADJACENT_FOLLOWUP_QUESTION.search(
                _RECORDED_HEADER.sub("", next_turn.content, count=1)
            ):
                following = self.repo.get_adjacent_turns(scope, [followup], window_before=0, window_after=2,
                                                         before_seq=before_seq, as_of=as_of).get(followup, [])
                if len(following) == 2 and not any(following[1].turn_id == turn.turn_id
                                                   for turns in adjacent.values() for turn in turns):
                    extra_after = following[1].turn_id
                    adjacent[followup] = [*adjacent[followup], following[1]]
        visible = {
            anchor_id: [turn for turn in turns
                        if can_cite_source(turn, scope) and turn.session_id == anchors[anchor_id].session_id
                        and turn.turn_id != anchor_id and turn.content.strip()
                        and (before_seq is None or turn.turn_seq < before_seq)
                        and (as_of is None or turn.created_at <= as_of)]
            for anchor_id, turns in adjacent.items() if anchor_id in anchors
        }
        inactive = set()
        if mode == "current" and visible:
            turn_ids = dict.fromkeys([*visible, *(turn.turn_id for turns in visible.values() for turn in turns)])
            inactive = self.repo.inactive_source_turn_ids(scope, list(turn_ids))
        result = {}
        for anchor_id, turns in visible.items():
            for turn in turns:
                if turn.turn_id in inactive or anchor_id in inactive:
                    reason = "inactive_superseded_guard"
                elif turn.turn_id in excluded:
                    reason = "working_window_source"
                else:
                    reason = None
                    result.setdefault(anchor_id, []).append(turn)
                if trace is not None:
                    if anchor_id == backreference and turn.turn_id == extra_before:
                        stage = "adjacent_backreference"
                    elif anchor_id == followup and turn.turn_id == extra_after:
                        stage = "adjacent_followup"
                    else:
                        stage = "adjacent_turn"
                    trace.append(EvidenceTrace(stage=stage, paired_turn_id=anchor_id, turn_id=turn.turn_id,
                                               drop_reason=reason, disposition="omitted" if reason else "observed"))
        included_extras = []
        if extra_before and any(turn.turn_id == extra_before for turn in result.get(backreference, [])):
            included_extras.append(extra_before)
        if extra_after and any(turn.turn_id == extra_after for turn in result.get(followup, [])):
            included_extras.append(extra_after)
        return result, included_extras

    def _parallel_joint_reads(self) -> bool:
        return True

    def _read_joint_snapshot(self, graph_request, temporal_request, started):
        with self.repo.read_snapshot():
            graph = graph_request(started=started)
            temporal = temporal_request(started=perf_counter())
        return graph, temporal

    def _graph_hits(self, scope, query, mode, as_of, before_seq, excluded, bridges, known,
                    authorized, raw, trace, *, started) -> _AuxiliaryHits:
        read_ms = ppr_ms = cold_ms = None
        storage_timing = {}
        result = _AuxiliaryHits()
        try:
            keys = {entity.norm_key for entity in extract_local_entities(query)}
            bridge_targets = [_target(item) for item in bridges if item.kind != "memory"
                              or can_cite_source(authorized[item.memory_id], scope)]
            read_started = perf_counter()
            read_options = {"timings": storage_timing} if trace is not None else {}
            with self.repo.read_snapshot() if keys or bridge_targets else nullcontext():
                opened = perf_counter()
                edges = self.repo.get_seeded_entity_edges(scope, sorted(keys), bridge_targets,
                                                          before_seq=before_seq, projected=True, **read_options)
                ppr_started = perf_counter()
                read_ms = (ppr_started - read_started) * 1000
                nominations = personalize_entity_graph(
                    edges, keys, bridge_targets, limit=GRAPH_CHANNEL_LIMIT * 4, balance_multi_entity=True,
                )
                ppr_finished = perf_counter()
                ppr_ms = (ppr_finished - ppr_started) * 1000
                cold_ms = (ppr_finished - started) * 1000
                memory_ids = [key for item in nominations for kind, key in (item.target,) if kind == "memory"]
                turn_ids = [key for item in nominations for kind, key in (item.target,)
                            if kind == "turn" and key not in excluded]
                memories, turns, inactive = self.repo.get_visible_targets(
                    scope, memory_ids, turn_ids, query_mode=mode, as_of=as_of, before_seq=before_seq,
                ) if memory_ids or turn_ids else ([], [], set())
                visible_memories = {item.memory_id: item for item in memories
                                    if can_cite_source(item, scope) and item.source_turn_id not in excluded
                                    and (before_seq is None or item.source_turn_seq < before_seq)
                                    and (mode != "current" or item.status == "active")}
                visible_turns = {item.turn_id: item for item in turns if item.turn_id not in excluded
                                 and item.content.strip() and can_cite_source(item, scope)
                                 and (before_seq is None or item.turn_seq < before_seq)
                                 and (as_of is None or item.created_at <= as_of)}
                inactive.intersection_update(visible_turns)
                for nomination in nominations:
                    kind, key = nomination.target
                    if kind == "memory" and key in visible_memories:
                        memory = _materialize_visible_memory(visible_memories[key], authorized.get(key))
                        result.memories[key] = memory
                        candidate = known.get(nomination.target) or memory_evidence(memory)
                    elif kind == "turn" and key in visible_turns and key not in inactive:
                        turn = raw.get(key) or visible_turns[key].materialize()
                        result.turns[key] = turn
                        candidate = known.get(nomination.target) or turn_evidence(turn, "L3")
                    else:
                        if trace is not None and key in inactive:
                            trace.append(EvidenceTrace(stage="graph_eligibility", drop_reason="inactive_superseded_guard",
                                                       turn_id=key))
                        continue
                    result.items.append(candidate.model_copy(update={
                        "graph_rank": len(result.items) + 1, "graph_score": nomination.score,
                        "rrf_score": candidate.rrf_score or 0.0,
                    }))
                    result.paths[nomination.target] = nomination.path
                    if len(result.items) == GRAPH_CHANNEL_LIMIT:
                        break
        except Exception:
            logger.warning("Entity graph retrieval failed; using dense and lexical results", exc_info=True)
            if trace is not None:
                trace.append(EvidenceTrace(stage="graph_summary", drop_reason="entity_graph_unavailable", ppr_ms=ppr_ms,
                                           graph_read_ms=read_ms, graph_cold_ms=cold_ms,
                                           graph_elapsed_ms=(perf_counter() - started) * 1000))
            return _AuxiliaryHits()
        if trace is not None:
            trace.append(EvidenceTrace(stage="graph_summary", disposition="observed", ppr_ms=ppr_ms,
                                       graph_read_ms=read_ms, graph_cold_ms=cold_ms, graph_edge_count=len(edges),
                                       graph_connection_ms=(opened - read_started) * 1000
                                       + storage_timing.get("connection_ms", 0.0),
                                       graph_sql_ms=storage_timing.get("sql_ms"),
                                       graph_construct_ms=storage_timing.get("construct_ms"),
                                       graph_elapsed_ms=(perf_counter() - started) * 1000))
        return result

    def _temporal_hits(
        self, scope, query, temporal_query, mode, as_of, before_seq, excluded, seeds, known, authorized, raw, trace,
        *, started,
    ) -> _AuxiliaryHits:
        anchor_ms = None
        resolved = temporal_query
        storage_timing = {}
        read_ms = anchor_read_ms = visibility_ms = scoring_ms = snapshot_connection_ms = 0.0
        result = _AuxiliaryHits()
        failure = None

        def read_authorized():
            nonlocal anchor_ms, resolved, read_ms, anchor_read_ms, visibility_ms
            if temporal_query.relative_spec is not None:
                anchor_started = perf_counter()
                anchor_ms = (datetime_to_ms(as_of) if as_of is not None
                             else self.repo.get_latest_recorded_ms(scope, before_seq=before_seq))
                if anchor_ms is None:
                    anchor_ms = datetime_to_ms(datetime.now(UTC))
                resolved = resolve_temporal_query(temporal_query, anchor_ms)
                anchor_read_ms = (perf_counter() - anchor_started) * 1000
            if resolved is None or resolved.start_ms is None or resolved.end_ms is None:
                return [], {}, {}, set()

            read_started = perf_counter()
            spans = self.repo.search_temporal_spans(
                scope, resolved.start_ms, resolved.end_ms, before_seq=before_seq,
                as_of=as_of, timings=storage_timing if trace is not None else None,
            )
            read_ms = (perf_counter() - read_started) * 1000
            memory_ids = list(dict.fromkeys(span.target_id for span in spans if span.target_kind == "memory"))
            turn_ids = list(dict.fromkeys(span.target_id for span in spans
                                         if span.target_kind == "turn" and span.target_id not in excluded))
            memories, turns, inactive = self.repo.get_temporal_targets(
                scope, memory_ids, turn_ids, query_mode=mode, before_seq=before_seq, as_of=as_of, projected=True,
            ) if memory_ids or turn_ids else ([], [], set())
            visible_memories = {item.memory_id: item for item in memories
                                if can_cite_source(item, scope) and item.source_turn_id not in excluded
                                and (before_seq is None or item.source_turn_seq < before_seq)
                                and (as_of is None or item.valid_from <= as_of)
                                and (mode != "current" or item.status == "active")}
            visible_turns = {item.turn_id: item for item in turns
                             if can_cite_source(item, scope) and item.turn_id not in excluded and item.content.strip()
                             and (before_seq is None or item.turn_seq < before_seq)
                             and (as_of is None or item.created_at <= as_of)}
            visibility_ms = (perf_counter() - read_started) * 1000 - read_ms
            return spans, visible_memories, visible_turns, inactive

        def score_targets(spans, visible_memories, visible_turns, inactive):
            nonlocal scoring_ms
            if not spans:
                return
            scoring_started = perf_counter()
            best = {}
            for span in spans:
                kind, key = span.target_kind, span.target_id
                visible = visible_memories.get(key) if kind == "memory" else visible_turns.get(key)
                if visible is None or (kind == "turn" and key in inactive):
                    continue
                affinity = _time_affinity(span, resolved.start_ms, resolved.end_ms)
                target = (kind, key)
                if target not in best or affinity > best[target][0]:
                    best[target] = (affinity, span.span_kind, visible)

            overlap = cache(_temporal_overlap_matcher(temporal_query_terms(query) if best else set()))
            seeds_by_session = {}
            for seed in seeds:
                row = authorized.get(seed.memory_id) if seed.kind == "memory" else raw.get(seed.turn_id)
                if row is not None and can_cite_source(row, scope):
                    seq = row.turn_seq if isinstance(row, Turn) else row.source_turn_seq
                    seeds_by_session.setdefault(row.session_id, []).append(seq)
            scored = []
            for target, (affinity, span_kind, visible) in best.items():
                score = affinity * (0.35 + 0.65 * overlap(visible.content))
                seq = visible.source_turn_seq if target[0] == "memory" else visible.turn_seq
                distance = min((abs(seq - seed) for seed in seeds_by_session.get(visible.session_id, ())),
                               default=float("inf"))
                scored.append((score, distance, target, span_kind, visible))
            # Date and lexical score win. Ties favor nearby context in the same conversation.
            scored.sort(key=lambda item: (-item[0], item[1]))

            if trace is not None:
                trace.extend(EvidenceTrace(stage="temporal_eligibility", turn_id=key,
                                           drop_reason="inactive_superseded_guard")
                             for key in visible_turns if key in inactive)
            for rank, (score, _, target, span_kind, projection) in enumerate(scored[:TEMPORAL_CHANNEL_LIMIT], start=1):
                kind, key = target
                if kind == "memory":
                    memory = _materialize_visible_memory(projection, authorized.get(key))
                    result.memories[key] = memory
                    candidate = known.get(target) or memory_evidence(memory)
                else:
                    turn = raw.get(key) or projection.materialize()
                    result.turns[key] = turn
                    candidate = known.get(target) or turn_evidence(turn, "L3")
                hit = candidate.model_copy(update={"temporal_rank": rank, "temporal_score": score,
                                                   "rrf_score": candidate.rrf_score or 0.0})
                result.items.append(hit)
                if trace is not None:
                    trace.append(EvidenceTrace(stage="temporal_channel", disposition="observed", rank=rank,
                                               turn_id=hit.turn_id, memory_id=hit.memory_id, temporal_rank=rank,
                                               temporal_score=score, temporal_span_kind=span_kind))
            scoring_ms = (perf_counter() - scoring_started) * 1000

        try:
            opening = perf_counter()
            with self.repo.temporal_read_snapshot():
                opened = perf_counter()
                score_targets(*read_authorized())
                closing = perf_counter()
            snapshot_connection_ms = (opened - opening + perf_counter() - closing) * 1000
        except Exception:
            logger.warning("Temporal retrieval failed; using available retrieval channels", exc_info=True)
            result = _AuxiliaryHits()
            failure = "temporal_index_unavailable"
        if trace is not None:
            trace.append(EvidenceTrace(
                stage="temporal_summary", disposition="omitted" if failure else "observed", drop_reason=failure,
                temporal_read_ms=read_ms, temporal_elapsed_ms=(perf_counter() - started) * 1000,
                temporal_hit_count=len(result.items), temporal_anchor_ms=anchor_ms,
                temporal_query_start_ms=resolved.start_ms if resolved else None,
                temporal_query_end_ms=resolved.end_ms if resolved else None,
                temporal_connection_ms=snapshot_connection_ms + storage_timing.get("connection_ms", 0.0),
                temporal_sql_ms=storage_timing.get("sql_ms"),
                temporal_construct_ms=storage_timing.get("construct_ms"),
                temporal_anchor_read_ms=anchor_read_ms, temporal_visibility_ms=visibility_ms,
                temporal_scoring_ms=scoring_ms,
            ))
        return result

    def index_temporal_target(
        self, scope: Scope, target: Turn | Memory, *, source: Turn | None = None,
        explicit_occurred: tuple[str | None, str | None] = (None, None),
        content: str | None = None,
    ) -> int:
        content = target.content if content is None else content
        if not content.strip():
            return 0
        if isinstance(target, Turn):
            kind, key, seq, created_at = "turn", target.turn_id, target.turn_seq, target.created_at
        else:
            kind, key, seq, created_at = "memory", target.memory_id, target.source_turn_seq, target.valid_from
        anchor = (recorded_datetime(source.content) or source.created_at) if source is not None else None
        spans = extract_temporal_mentions(content, fallback_created_at=created_at, recorded_anchor=anchor,
                                          explicit_occurred=explicit_occurred)
        return self.repo.upsert_temporal_spans(scope, kind, key, seq, spans)

    async def backfill_temporal_index(self, scope: Scope) -> dict[str, int]:
        """Build occurrence spans from existing records without invoking any model."""
        def build():
            turns = {turn.turn_id: turn for turn in self.repo.list_task_turns(scope)}
            memories = self.repo.list_task_memories(scope)
            turn_spans = sum(self.index_temporal_target(scope, turn) for turn in turns.values())
            memory_spans = sum(self.index_temporal_target(scope, memory, source=turns.get(memory.source_turn_id))
                               for memory in memories)
            return {"turn_spans": turn_spans, "memory_spans": memory_spans,
                    "inserted_spans": turn_spans + memory_spans}

        return await asyncio.to_thread(build)

    async def backfill_entity_graph(self, scope: Scope) -> dict[str, int]:
        """Build graph links from authoritative task text without model or embedding calls."""
        def build():
            turns = self.repo.list_task_turns(scope)
            memories = self.repo.list_task_memories(scope)
            inserted = 0
            for turn in turns:
                entities = extract_local_entities(turn.content)
                if entities:
                    inserted += self.repo.upsert_entity_links(scope, "turn", turn.turn_id, turn.turn_seq, entities)
            for memory in memories:
                entities = extract_local_entities(memory.content)
                if entities:
                    inserted += self.repo.upsert_entity_links(scope, "memory", memory.memory_id,
                                                              memory.source_turn_seq, entities)
            edges = self.repo.get_task_entity_edges(scope)
            nodes = {edge.entity_id for edge in edges}
            targets = {(edge.target_kind, edge.target_id) for edge in edges}
            return {"entity_nodes": len(nodes), "target_nodes": len(targets), "edges": len(edges),
                    "inserted_edges": inserted}

        return await asyncio.to_thread(build)

    async def _preceding_users(self, scope, mode, as_of, excluded, assistants, *, trace=None):
        if not assistants:
            return {}
        preceding = await asyncio.to_thread(self.repo.get_preceding_turns, scope, list(assistants), as_of=as_of)
        pairs = {
            assistant_id: user for assistant_id, user in preceding.items()
            if user.turn_id not in excluded and user.role == "user" and not is_assistant_turn(user)
            and can_cite_source(user, scope) and user.session_id == assistants[assistant_id].session_id
            and user.turn_seq < assistants[assistant_id].turn_seq and (as_of is None or user.created_at <= as_of)
        }
        if mode == "current" and pairs:
            inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope,
                                               [user.turn_id for user in pairs.values()])
            if trace is not None:
                trace.extend(EvidenceTrace(stage="preceding_user", drop_reason="inactive_superseded_guard",
                                           turn_id=user.turn_id, paired_turn_id=assistant_id)
                             for assistant_id, user in pairs.items() if user.turn_id in inactive)
            pairs = {assistant_id: user for assistant_id, user in pairs.items() if user.turn_id not in inactive}
        return pairs

    async def _score_memories(self, scope, mode, as_of, slot_key, lexical, dense, *, before_seq=None, trace=None):
        versions = {hit.memory_id: hit.version for hit in dense}
        dense_scores = {hit.memory_id: hit.score for hit in dense}
        # A stale derived version cannot alter the authoritative result.
        ids = list(dict.fromkeys([*versions, *(item.memory_id for item in lexical)]))
        rows = await asyncio.to_thread(self.repo.get_visible_memories, scope, ids, mode, as_of, slot_key) if ids else []
        if before_seq is not None:
            rows = [item for item in rows if item.source_turn_seq < before_seq]
        authorized = {item.memory_id: item for item in rows}
        if trace is not None:
            # A filtered vector hit is not authoritative enough to expose its ID.
            trace.extend(EvidenceTrace(stage="memory_eligibility", drop_reason="source_ineligible")
                         for key in ids if key not in authorized)
        lexical_ids = [item.memory_id for item in lexical if item.memory_id in authorized]
        dense_ids = [key for key, version in versions.items() if key in authorized and authorized[key].version == version]
        evidence = {key: memory_evidence(item) for key, item in authorized.items()}
        return _rrf(evidence, lexical_ids, dense_ids, dense_scores), authorized

    async def _episode_lexical(self, scope: Scope, query: str, trace: list[EvidenceTrace] | None) -> list[Episode]:
        try:
            return await asyncio.to_thread(self.repo.search_episodes_fts, scope, query, EPISODE_CHANNEL_LIMIT)
        except Exception:
            logger.warning("Episode lexical retrieval unavailable", exc_info=True)
            if trace is not None:
                trace.append(EvidenceTrace(stage="episode_channel", drop_reason="episode_index_unavailable"))
            return []

    def _score_episodes(
        self, scope: Scope, mode: QueryMode, as_of: datetime | None, before_seq: int | None,
        excluded: set[str], lexical: list[Episode], dense: list[EpisodeVectorHit], trace: list[EvidenceTrace] | None,
    ) -> tuple[list[Evidence], dict[str, EpisodeMatch]]:
        dense_scores = {hit.episode_id: hit.score for hit in dense}
        ids = list(dict.fromkeys([*(item.episode_id for item in lexical), *dense_scores]))
        try:
            with self.repo.read_snapshot():
                episodes = [item for item in self.repo.get_episodes(scope, ids) if can_cite_source(item, scope)]
                source_ids = list(dict.fromkeys(turn_id for item in episodes for turn_id in item.turn_ids))
                visible = self.repo.get_visible_turns(scope, source_ids, before_seq=before_seq, as_of=as_of) if source_ids else []
                turns = {turn.turn_id: turn for turn in visible if can_cite_source(turn, scope)
                         and (before_seq is None or turn.turn_seq < before_seq)
                         and (as_of is None or turn.created_at <= as_of)}
                inactive = self.repo.inactive_source_turn_ids(scope, list(turns)) if mode == "current" and turns else set()
        except Exception:
            logger.warning("Episode authority read unavailable", exc_info=True)
            if trace is not None:
                trace.append(EvidenceTrace(stage="episode_eligibility", drop_reason="episode_index_unavailable"))
            return [], {}

        matches = {}
        evidence = {}
        for item in episodes:
            members = {}
            for key in item.turn_ids:
                source = turns.get(key)
                if source is None or source.session_id != item.session_id:
                    reason = "source_ineligible"
                    source = None
                elif key in excluded:
                    reason = "working_window_source"
                elif key in inactive:
                    reason = "inactive_superseded_guard"
                elif not source.content.strip():
                    reason = "empty_source"
                else:
                    members[key] = source
                    continue
                if trace is not None:
                    trace.append(EvidenceTrace(stage="episode_eligibility", episode_id=item.episode_id,
                                               turn_id=source.turn_id if source is not None else None, drop_reason=reason))
            if not members:
                if trace is not None:
                    trace.append(EvidenceTrace(stage="episode_eligibility", episode_id=item.episode_id,
                                               drop_reason="no_eligible_members"))
                continue
            eligible = tuple(sorted(members.values(), key=lambda turn: turn.turn_seq))
            matches[item.episode_id] = EpisodeMatch(item.episode_id, item.session_id, eligible)
            evidence[item.episode_id] = Evidence(
                kind="episode", layer="L3", episode_id=item.episode_id,
                episode_turn_ids=[turn.turn_id for turn in eligible], content="\n\n".join(turn.content for turn in eligible),
            )
        ranked = _rrf(evidence, [item.episode_id for item in lexical if item.episode_id in matches],
                      [key for key in dense_scores if key in matches], dense_scores)
        ranked.sort(key=lambda item: item.rrf_score, reverse=True)
        if trace is not None:
            for rank, item in enumerate(ranked, 1):
                _record_candidate(trace, item, "episode_channel",
                                  "channel_limit" if rank > EPISODE_EXTRA_RERANK_SLOTS else None, rank=rank)
        return ranked[:EPISODE_EXTRA_RERANK_SLOTS], matches

    async def _score_turns(self, scope, mode, as_of, before_seq, excluded, lexical, dense, *, trace=None):
        dense_scores = {hit.turn_id: hit.score for hit in dense}
        ids = [key for key in dict.fromkeys([*dense_scores, *(turn.turn_id for turn in lexical)]) if key not in excluded]
        if trace is not None:
            trace.extend(EvidenceTrace(stage="turn_eligibility", drop_reason="working_window_source", turn_id=turn.turn_id)
                         for turn in lexical if turn.turn_id in excluded and can_cite_source(turn, scope))
        if not ids:
            return [], {}
        rows = await asyncio.to_thread(self.repo.get_visible_turns, scope, ids, before_seq=before_seq, as_of=as_of)
        inactive = (await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, [turn.turn_id for turn in rows])
                    if mode == "current" and rows else set())
        authorized = {turn.turn_id: turn for turn in rows if turn.content.strip() and turn.turn_id not in inactive}
        if trace is not None:
            visible_ids = {turn.turn_id for turn in rows}
            trace.extend(EvidenceTrace(stage="turn_eligibility", drop_reason="source_ineligible")
                         for key in ids if key not in visible_ids)
            trace.extend(EvidenceTrace(stage="turn_eligibility", turn_id=turn.turn_id,
                                       drop_reason="inactive_superseded_guard" if turn.turn_id in inactive else "empty_source")
                         for turn in rows if turn.turn_id not in authorized)
        lexical_ids = [turn.turn_id for turn in lexical if turn.turn_id in authorized]
        dense_ids = [key for key in dense_scores if key in authorized]
        evidence = {key: turn_evidence(turn, "L3") for key, turn in authorized.items()}
        if getattr(getattr(self, "fusion", None), "v2", False):
            for key, item in evidence.items():
                item.session_id = authorized[key].session_id
        return _rrf(evidence, lexical_ids, dense_ids, dense_scores), authorized

    async def _rerank(
        self, query: str, scored: list[Evidence], documents: list[str] | None = None,
        *, pool: list[Evidence] | None = None,
    ) -> list[Evidence]:
        head = scored[:MEMORY_RERANK_LIMIT] if pool is None else pool
        try:
            scores = await self.reranker.rerank(query, documents if documents is not None else [item.content for item in head])
            ranked = [item.model_copy(update={"rerank_score": score}) for item, score in zip(head, scores, strict=True)]
            ranked.sort(key=lambda item: item.rerank_score, reverse=True)
            if pool is None:
                return [*ranked, *scored[MEMORY_RERANK_LIMIT:]]
            reranked_targets = {_target(item) for item in head}
            return [*ranked, *(item for item in scored if _target(item) not in reranked_targets)]
        except Exception as exc:
            logger.warning("Reranking failed; using local scores (%s)", type(exc).__name__)
            return scored

    async def _dense_routes(self, scope: Scope, query: str, memory_limit: int, turn_limit: int):
        memory_hits, turn_hits, _, _ = await self._dense_routes_with_episodes(scope, query, memory_limit, turn_limit)
        return memory_hits, turn_hits

    async def _dense_routes_with_episodes(
        self, scope: Scope, query: str, memory_limit: int, turn_limit: int, *, episode_limit: int = 0,
        scene_limit: int = 0, trace: list[EvidenceTrace] | None = None,
    ):
        if turn_limit and not memory_limit:
            try:
                has_indexed_turns = await asyncio.to_thread(self.vectors.has_turn_vectors, scope)
            except Exception:
                logger.warning("Turn index availability check failed; using lexical retrieval", exc_info=True)
                has_indexed_turns = False
            if not has_indexed_turns:
                turn_limit = 0
        if not (memory_limit or turn_limit or episode_limit or scene_limit):
            return [], [], [], []
        try:
            vector, = await self.embedding.embed([query])
        except Exception:
            logger.warning("Query embedding unavailable; using lexical retrieval", exc_info=True)
            return [], [], [], []
        requests = [self._vector_hits(scope, vector, memory_limit, turns=False),
                    self._vector_hits(scope, vector, turn_limit, turns=True)]
        if episode_limit:
            requests.append(self._episode_vector_hits(scope, vector, episode_limit, trace))
        if scene_limit:
            requests.append(self._scene_vector_hits(scope, vector, scene_limit, trace))
        memory_hits, turn_hits, *extra_lists = await asyncio.gather(*requests)
        cursor = 0
        episode_hits = extra_lists[cursor] if episode_limit else []
        if episode_limit:
            cursor += 1
        scene_hits = extra_lists[cursor] if scene_limit else []
        return memory_hits, turn_hits, episode_hits, scene_hits

    async def _episode_vector_hits(
        self, scope: Scope, vector: list[float], limit: int, trace: list[EvidenceTrace] | None,
    ) -> list[EpisodeVectorHit]:
        try:
            return await asyncio.to_thread(self.vectors.search_episodes, scope, vector, limit)
        except Exception:
            logger.warning("Episode vector retrieval unavailable; using lexical retrieval", exc_info=True)
            if trace is not None:
                trace.append(EvidenceTrace(stage="episode_channel", drop_reason="episode_index_unavailable"))
            return []

    async def _vector_hits(self, scope, vector, limit, *, turns):
        if not limit:
            return []
        try:
            search = self.vectors.search_turns if turns else self.vectors.search
            return await asyncio.to_thread(search, scope, vector, limit)
        except Exception:
            logger.warning("Derived %s index unavailable; using lexical retrieval", "turn" if turns else "memory", exc_info=True)
            return []

    async def backfill_episode_index(self, scope: Scope, *, embed: bool = True) -> int:
        """Synchronize deterministic authority rows and optionally fill their missing vectors."""
        if not self.enable_episode_index:
            return 0
        async with self.episode_index_write:
            by_session: dict[str, list[Turn]] = {}
            for turn in await asyncio.to_thread(self.repo.list_task_turns, scope):
                by_session.setdefault(turn.session_id, []).append(turn)
            count = 0
            for session_id, turns in by_session.items():
                session = scope.model_copy(update={"session_id": session_id})
                count += await self._sync_episode_session(session, turns, embed=embed)
            return count

    async def refresh_episode_index(self, scope: Scope, *, embed: bool = True) -> int:
        """Refresh a single session when its original turns have grown."""
        if not self.enable_episode_index:
            return 0
        async with self.episode_index_write:
            turns = await asyncio.to_thread(self._episode_session_turns, scope)
            return await self._sync_episode_session(scope, turns, embed=embed)

    def _episode_session_turns(self, scope: Scope) -> list[Turn]:
        turns = []
        after_seq = 0
        page_size = 256
        with self.repo.read_snapshot():
            while True:
                page = self.repo.list_session_turns(scope, after_seq=after_seq, limit=page_size)
                turns.extend(page)
                if len(page) < page_size:
                    return turns
                after_seq = page[-1].turn_seq

    async def _sync_episode_session(self, scope: Scope, turns: list[Turn], *, embed: bool) -> int:
        episodes = build_episodes(scope, turns)
        stale = await asyncio.to_thread(self.repo.replace_session_episodes, scope, episodes)
        # Re-read the committed windows if another worker already indexed a longer session.
        current = await asyncio.to_thread(self.repo.list_session_episodes, scope)
        if embed:
            if stale:
                await asyncio.to_thread(self.vectors.delete_episodes, scope, stale)
            if current:
                indexed = await asyncio.to_thread(self.vectors.get_episode_vectors, scope,
                                                  [item.episode_id for item in current])
                entries = await self._embed_rows([item for item in current if item.episode_id not in indexed])
                if entries:
                    await asyncio.to_thread(self.vectors.upsert_episodes, entries)
        return len(current)

    async def index_turns(self, scope: Scope, turns: list[Turn], *, concurrency: int = 1) -> dict[str, list[float]]:
        """Index missing scoped turns and return the vectors already stored or newly created."""
        if concurrency < 1:
            raise ValueError("Embedding concurrency must be positive")
        scoped = {turn.turn_id: turn for turn in turns if turn.content.strip() and can_cite_source(turn, scope)}
        if not scoped:
            return {}
        async with self.turn_index_write:
            indexed = await asyncio.to_thread(self.vectors.get_turn_vectors, scope, list(scoped))
            known = {scoped[key].content: vector for key, vector in indexed.items()}
            missing = {}
            reused = []
            for key, turn in scoped.items():
                if key in indexed:
                    continue
                if turn.content in known:
                    reused.append((turn, known[turn.content]))
                else:
                    missing.setdefault(turn.content, []).append(turn)
            if reused:
                await asyncio.to_thread(self.vectors.upsert_turns, reused)
                indexed.update((turn.turn_id, vector) for turn, vector in reused)

            texts = list(missing)
            batches = [texts[start:start + EMBEDDING_BATCH_SIZE] for start in range(0, len(texts), EMBEDDING_BATCH_SIZE)]
            for start in range(0, len(batches), concurrency):
                group = batches[start:start + concurrency]
                replies = await asyncio.gather(*(self.embedding.embed(batch) for batch in group))
                entries = [(turn, vector) for batch, vectors in zip(group, replies, strict=True)
                           for text, vector in zip(batch, vectors, strict=True) for turn in missing[text]]
                await asyncio.to_thread(self.vectors.upsert_turns, entries)
                indexed.update((turn.turn_id, vector) for turn, vector in entries)
        return {key: indexed[key] for key in scoped}

    async def rebuild_vector_index(self) -> int:
        async with self.index_write, self.turn_index_write:
            memories, turns = await asyncio.gather(
                asyncio.to_thread(self.repo.iter_memories), asyncio.to_thread(self.repo.iter_turns),
            )
            entries = await self._embed_rows(memories)
            turn_entries = await self._embed_rows([turn for turn in turns if turn.content.strip()])
            indexed = await asyncio.to_thread(self.vectors.rebuild, entries, len(entries[0][1]) if entries else None)
            await asyncio.to_thread(self.vectors.rebuild_turns, turn_entries, len(turn_entries[0][1]) if turn_entries else None)
            return indexed

    async def _embed_rows(self, rows):
        unique = list(dict.fromkeys(row.content for row in rows))
        vectors = {}
        for start in range(0, len(unique), EMBEDDING_BATCH_SIZE):
            batch = unique[start:start + EMBEDDING_BATCH_SIZE]
            vectors.update(zip(batch, await self.embedding.embed(batch), strict=True))
        return [(row, vectors[row.content]) for row in rows]
