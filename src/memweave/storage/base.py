"""Domain-facing interfaces for authoritative storage and its derived index."""

import json
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from heapq import nsmallest
from operator import itemgetter
from typing import Any, Generic, Protocol, TypeVar
from uuid import uuid4

from memweave.schemas import (
    AuditLog,
    ConsolidationDecision,
    ConsolidationJob,
    CoreBlock,
    DirtyEntity,
    DirtySession,
    EntityDossier,
    EntityDossierSummary,
    EntityEdge,
    EntityMention,
    Episode,
    EpisodeVectorHit,
    GraphEdgeProjection,
    Memory,
    EventDetails,
    MemoryDraft,
    MemoryGuard,
    MemoryWrite,
    MemoryWriteResult,
    Scope,
    SceneVectorHit,
    SessionScene,
    SessionSceneSummary,
    SessionSummary,
    SummaryData,
    TargetKind,
    TemporalMention,
    TemporalSpan,
    TokenUsage,
    ToolResult,
    Turn,
    TurnVectorHit,
    VectorHit,
)


class InvalidSourceTurn(ValueError):
    """The supplied turn and sequence do not belong to the write scope."""


def validate_snapshot(query_mode: str | None, as_of: datetime | None) -> None:
    """Validate even when a search has no terms, IDs or candidates."""
    if (query_mode == "as_of" and as_of is None) or (as_of is not None and as_of.utcoffset() is None):
        raise ValueError("as_of requires a timestamp with a timezone")


def memory_columns(query_mode: str) -> str:
    """Both stores first exclude tombstones and apply [valid_from, valid_to).

    A non-null end on a surviving row is necessarily in the future. Project
    before materialization so deferred graph and temporal rows agree with FTS.
    """
    if query_mode != "as_of":
        return "m.*"
    return """m.memory_id, m.scope_key, m.scope_tenant_id, m.scope_user_id,
              m.scope_project_id, m.scope_task_id, m.scope_session_id, m.scope_agent_id,
              m.visibility, m.memory_type, m.slot_key, m.content, m.value_json, m.version,
              CASE WHEN m.valid_to IS NOT NULL THEN 'active' ELSE m.status END AS status,
              m.valid_from, NULL AS valid_to, NULL AS superseded_by,
              m.source_turn_id, m.source_turn_seq, m.created_by"""


# A rejected audit points at the winning memory. Only provenance on the
# *source* (including a subsequent successful retry) constitutes a binding.
REJECTED_EVENT = """EXISTS (
    SELECT 1 FROM memory_audit_logs a WHERE a.source_turn_id = t.turn_id
    AND a.created_by = 'explicit_tool' AND a.action = 'REJECTED_STALE'
) AND NOT EXISTS (
    SELECT 1 FROM memories bound WHERE bound.source_turn_id = t.turn_id
) AND NOT EXISTS (
    SELECT 1 FROM memory_sources provenance WHERE provenance.source_turn_id = t.turn_id
)"""


# Keep database trimming equivalent to str.strip() regardless of server collation.
TURN_WHITESPACE = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


_Target = TypeVar("_Target", Memory, Turn)


def _row_field(key: str):
    return property(lambda target: target._row[key])


def _timestamp_field(key: str):
    def read(target):
        value = target._row[key]
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    return property(read)


@dataclass(frozen=True, slots=True)
class _TargetProjection(Generic[_Target]):
    """Retain a detached authoritative row for deferred model validation."""

    _row: Any = field(repr=False)
    _loader: Callable[[Any], _Target] = field(repr=False, compare=False)

    def materialize(self) -> _Target:
        return self._loader(self._row)


class MemoryProjection(_TargetProjection[Memory]):
    __slots__ = ()

    memory_id = _row_field("memory_id")
    tenant_id = _row_field("scope_tenant_id")
    user_id = _row_field("scope_user_id")
    project_id = _row_field("scope_project_id")
    task_id = _row_field("scope_task_id")
    session_id = _row_field("scope_session_id")
    visibility = _row_field("visibility")
    content = _row_field("content")
    source_turn_id = _row_field("source_turn_id")
    source_turn_seq = _row_field("source_turn_seq")
    version = _row_field("version")
    status = _row_field("status")
    valid_from = _timestamp_field("valid_from")
    valid_to = _timestamp_field("valid_to")
    superseded_by = _row_field("superseded_by")


class TurnProjection(_TargetProjection[Turn]):
    __slots__ = ()

    turn_id = _row_field("turn_id")
    tenant_id = _row_field("tenant_id")
    user_id = _row_field("user_id")
    project_id = _row_field("project_id")
    task_id = _row_field("task_id")
    session_id = _row_field("session_id")
    content = _row_field("content")
    turn_seq = _row_field("turn_seq")
    created_at = _timestamp_field("created_at")


ProjectedTargets = tuple[list[MemoryProjection], list[TurnProjection], set[str]]
VisibleTargets = tuple[list[Memory], list[Turn], set[str]]


# Bound materialization for common entities in a seeded graph. Bridge edges do not use this quota.
SEEDED_ENTITY_NEIGHBOR_LIMIT = 48


def unique_entity_mentions(entities: list[EntityMention]) -> list[EntityMention]:
    """Keep the first spelling and acquire conflicting node keys in a stable order."""
    by_key: dict[str, EntityMention] = {}
    for entity in entities:
        by_key.setdefault(entity.norm_key, entity)
    return [by_key[key] for key in sorted(by_key)]


def temporal_span_rows(
    scope_key: str, task: tuple[str, ...], target_kind: TargetKind, target_id: str,
    source_turn_seq: int, spans: list[TemporalMention],
) -> list[tuple]:
    rows = []
    for span in spans:
        identity = json.dumps((scope_key, target_kind, target_id, span.span_kind, span.start_ms, span.end_ms),
                              separators=(",", ":"))
        span_id = sha256(identity.encode("utf-8")).hexdigest()
        rows.append((span_id, scope_key, *task, target_kind, target_id, source_turn_seq,
                     span.span_kind, span.granularity, span.start_ms, span.end_ms, span.anchor_text))
    # Acquire overlapping unique keys in the same order when writers retry concurrently.
    return sorted(rows, key=itemgetter(0))


def rank_temporal_rows(rows: Iterable[tuple], start_ms: int, end_ms: int, limit: int) -> list[tuple]:
    query_center_twice = start_ms + end_ms

    def rank(row: tuple) -> tuple:
        target_kind, target_id, source_seq, span_kind, _, start, end, _ = row
        return (span_kind != "event", end - start, abs(start + end - query_center_twice),
                -source_seq, target_kind, target_id, start, end)

    # Center distance depends on the query. Use a bounded heap after the index scan.
    return nsmallest(limit, rows, key=rank)


def inherited_temporal_rows(spans: Iterable[Any], memory_id: str) -> list[tuple]:
    """Keep each indexed span's original source, task and temporal anchor."""
    rows = []
    for row in spans:
        task = tuple(row[key] for key in ("tenant_id", "user_id", "project_id", "task_id"))
        mention = TemporalMention(*(row[key] for key in ("span_kind", "granularity", "start_ms", "end_ms", "anchor_text")))
        rows.extend(temporal_span_rows(row["scope_key"], task, "memory", memory_id, row["source_turn_seq"], [mention]))
    return rows


def new_job_id(profile_id: str | None) -> str:
    identifier = str(uuid4())
    return f"profile:{profile_id}:{identifier}" if profile_id else identifier


def job_profile_id(job_id: str) -> str | None:
    parts = job_id.split(":", 2)
    if len(parts) == 3 and parts[0] == "profile" and parts[1] and parts[2]:
        return parts[1]
    return None


def validate_episode_sources(scope: Scope, episodes: Sequence[Episode], turns: Iterable[Turn]) -> dict[str, int]:
    """Check that each episode is an exact, ordered transcription of its session sources."""
    by_id = {turn.turn_id: turn for turn in turns if turn.session_id == scope.session_id and turn.content.strip()}
    fields = ("tenant_id", "user_id", "project_id", "task_id", "session_id")
    if len({episode.episode_id for episode in episodes}) != len(episodes):
        raise ValueError("Episode IDs must be unique within a session replacement")
    for episode in episodes:
        if any(getattr(episode, field) != getattr(scope, field) for field in fields):
            raise InvalidSourceTurn("Episode belongs to a different session or scope")
        ordered = [by_id[turn_id] for turn_id in episode.turn_ids if turn_id in by_id]
        if not ordered or len(ordered) != len(episode.turn_ids):
            raise InvalidSourceTurn("Episode sources must be nonempty turns in the indexed session")
        sequences = [turn.turn_seq for turn in ordered]
        if (sequences != sorted(set(sequences)) or episode.start_turn_seq != sequences[0]
                or episode.end_turn_seq != sequences[-1] or episode.created_at != ordered[-1].created_at
                or episode.content != "\n\n".join(turn.content for turn in ordered)):
            raise InvalidSourceTurn("Episode content, sequence or timestamp differs from its original turns")
    return {turn_id: turn.turn_seq for turn_id, turn in by_id.items()}


class StorageRepository(Protocol):
    def initialize(self) -> None: ...

    def close(self) -> None: ...

    def append_user_turn(self, scope: Scope, content: str, token_count: int) -> Turn: ...

    def ingest_agent_event(
        self, scope: Scope, draft: MemoryDraft, token_count: int, *, details: EventDetails | None = None,
    ) -> tuple[Turn, MemoryWriteResult]:
        """Commit the source, optimistic decision, memory and audit atomically."""
        ...

    def evidence_details(self, scope: Scope, turn_ids: Sequence[str], *, as_of=None, history=False): ...

    def finish_turn(
        self, scope: Scope, source_turn: Turn, content: str, token_count: int, *, enqueue: bool = True,
        profile_id: str | None = None, source_turn_ids: Sequence[str] = (),
    ) -> Turn: ...

    def recent_turns(
        self, scope: Scope, limit: int, before_seq: int | None = None
    ) -> list[Turn]: ...

    def list_session_turns(
        self, scope: Scope, *, after_seq: int = 0, through_seq: int | None = None, limit: int = 100,
    ) -> list[Turn]: ...

    def replace_session_episodes(self, scope: Scope, episodes: Sequence[Episode]) -> list[str]:
        """Synchronize a session's derived windows and return the removed episode IDs."""
        ...

    def list_session_episodes(self, scope: Scope) -> list[Episode]: ...

    def get_episodes_for_turn(self, scope: Scope, turn_id: str) -> list[Episode]: ...

    def get_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> list[Episode]:
        """Return task-local episodes across sessions in ID request order."""
        ...

    def search_episodes_fts(self, scope: Scope, query: str, limit: int = 10) -> list[Episode]: ...

    def get_session_summary(self, scope: Scope) -> SessionSummary | None: ...

    def write_session_summary(
        self, scope: Scope, *, before_version: int, through_turn_seq: int, content: SummaryData,
        usage: TokenUsage,
    ) -> SessionSummary | None: ...

    def summary_usage(self) -> TokenUsage: ...

    def record_compaction_usage(self, usage: TokenUsage) -> None: ...

    def list_summary_scopes(self) -> list[Scope]: ...

    def archive_tool_result(
        self, scope: Scope, source_turn: Turn, tool_name: str, content: str, token_count: int,
    ) -> ToolResult: ...

    def get_tool_result(self, scope: Scope, result_id: str) -> ToolResult | None: ...

    def recent_tool_results(
        self, scope: Scope, limit: int, before_seq: int | None = None,
    ) -> list[ToolResult]: ...

    def get_source_turn(self, scope: Scope, turn_id: str) -> Turn | None: ...

    def get_source_turns(self, scope: Scope, turn_ids: Sequence[str]) -> list[Turn]:
        """Return requested turns in the same tenant, user, project, and task, in input order."""
        ...

    def iter_turns(self) -> list[Turn]: ...

    def list_task_turns(self, scope: Scope) -> list[Turn]:
        """Return nonempty original turns from this exact task across all sessions."""
        ...

    def get_visible_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> list[Turn]:
        """Return task-local IDs in input order, before the sequence and through the timestamp."""
        ...

    def get_preceding_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, as_of: datetime | None = None,
    ) -> dict[str, Turn]:
        """Map visible target IDs to their preceding nonempty turn in the same session."""
        ...

    def get_adjacent_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, window: int = 1,
        window_before: int | None = None, window_after: int | None = None,
        before_seq: int | None = None, as_of: datetime | None = None,
    ) -> dict[str, list[Turn]]:
        """Map visible targets to neighboring nonempty turns in their session.

        Each side uses window unless its own limit is set. Nonpositive limits omit that side.
        The sequence and timestamp bounds apply to targets and neighbors. Each visible
        target has a list in turn sequence order, including an empty list if it is isolated.
        An empty window on both sides yields an empty mapping.
        """
        ...

    def has_prior_turns(
        self, scope: Scope, *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> bool: ...

    def search_turns_fts(
        self, scope: Scope, query: str, limit: int = 10, *, exclude_turn_seq: int | None = None,
        query_mode: str = "current", as_of: datetime | None = None,
    ) -> list[Turn]:
        """Rank matching turns within the same tenant, user, project, and task across sessions."""
        ...

    def scenes_by_id(self, scope: Scope, ids: Sequence[str]) -> list[SessionScene]:
        """Fetch current clean scenes for reauthorization."""
        ...

    def commit_aliases(self, scope, replacements) -> list[tuple[str, str]]:
        """Close validated active aliases, retaining their historical versions."""
        ...

    def commit_reflection(self, scope, scene, vectors=None, embeddings=None) -> SessionScene:
        """Persist one verified topic and its local index together."""
        ...

    def observed_fragments(self, scope: Scope) -> set[tuple[int, int]]:
        """Successfully committed (turn_seq, offset) pairs in this task."""
        ...

    def commit_observation(self, scope, fragments, scene, facts, vectors=None, embeddings=None) -> list[str]:
        """Apply checked window facts, scene, audit cursor and local indexes atomically."""
        ...

    def inactive_source_turn_ids(self, scope: Scope, turn_ids: Sequence[str], *, as_of=None) -> set[str]:
        """Find task-local sources with only inactive bindings or an unbound stale tool write."""
        ...

    def multi_source_memory_ids(self, scope: Scope, memory_ids: Sequence[str]) -> set[str]:
        """Return memory IDs backed by more than one distinct source turn (MERGE lineage)."""
        ...

    def get_core_blocks(self, scope: Scope) -> list[CoreBlock]: ...

    def write_memory(
        self,
        scope: Scope,
        change: MemoryWrite,
        *,
        task_state: bool = False,
        created_by: str = "explicit_api",
        merge: bool = False,
    ) -> MemoryWriteResult: ...

    def list_memories(
        self,
        scope: Scope,
        query_mode: str = "current",
        as_of: datetime | None = None,
        slot_key: str | None = None,
        *,
        memory_type: str | None = None,
    ) -> list[Memory]: ...

    def get_visible_memories(
        self,
        scope: Scope,
        memory_ids: Sequence[str],
        query_mode: str = "current",
        as_of: datetime | None = None,
        slot_key: str | None = None,
    ) -> list[Memory]: ...

    def search_fts(
        self,
        scope: Scope,
        query: str,
        query_mode: str = "current",
        as_of: datetime | None = None,
        slot_key: str | None = None,
        limit: int = 10,
    ) -> list[Memory]: ...

    def task_history(
        self, scope: Scope, slot_key: str | None = None
    ) -> list[AuditLog]: ...

    def iter_memories(self) -> list[Memory]: ...

    def list_task_memories(self, scope: Scope) -> list[Memory]:
        """Return memory versions with provenance in this exact task across all sessions."""
        ...

    def upsert_entity_links(
        self, scope: Scope, target_kind: TargetKind, target_id: str, source_turn_seq: int,
        entities: list[EntityMention],
    ) -> int:
        """Add links for an authoritative task-local target. Return the number of new links."""
        ...

    def get_task_entity_edges(self, scope: Scope, *, before_seq: int | None = None) -> list[EntityEdge]:
        """Return exact-task links with source sequences strictly below a supplied bound."""
        ...

    def get_seeded_entity_edges(
        self, scope: Scope, seed_norm_keys: Sequence[str], seed_targets: Sequence[tuple[TargetKind, str]],
        *, before_seq: int | None = None, timings: dict[str, float] | None = None, projected: bool = False,
    ) -> list[EntityEdge] | list[GraphEdgeProjection]:
        """Load bounded task-local links and optionally record connection, SQL, and construction milliseconds."""
        ...

    def upsert_entity_dossier(
        self, scope: Scope, entity_key: str, entity_name: str, summary_json: EntityDossierSummary,
        source_memory_ids: Sequence[str], source_turn_ids: Sequence[str], *, dirty: bool = False,
    ) -> EntityDossier:
        """Insert or update a task-local entity dossier, incrementing version on conflict."""
        ...

    def get_entity_dossiers(
        self, scope: Scope, entity_keys: Sequence[str] | None = None, *, include_dirty: bool = False,
    ) -> list[EntityDossier]:
        """Return task-local entity dossiers; when entity_keys is provided, preserve request order."""
        ...

    def list_dirty_entities(self, scope: Scope, *, min_memories: int = 3) -> list[DirtyEntity]:
        """List task-local entities with >= min_memories active memories that lack a clean dossier."""
        ...

    def mark_entity_dossiers_dirty(self, scope: Scope, entity_keys: Sequence[str]) -> int:
        """Mark existing clean dossiers dirty for the supplied entity keys in this task."""
        ...

    def list_entity_active_memories(self, scope: Scope, entity_key: str) -> list[Memory]:
        """Return task-visible active non-tombstone memories linked to an entity key, ordered chronologically."""
        ...

    def get_memory_source_turn_ids(self, scope: Scope, memory_ids: Sequence[str]) -> dict[str, list[str]]:
        """Map task-local memory IDs to all distinct task-local source turn IDs (including MERGE lineage)."""
        ...

    def upsert_session_scene(
        self, scope: Scope, session_id: str, *, session_date: str, title: str,
        summary_json: SessionSceneSummary, source_turn_ids: Sequence[str], content: str,
        start_turn_seq: int, end_turn_seq: int, dirty: bool = False,
    ) -> SessionScene:
        """Insert or update a task-local grounded session scene and its FTS mirror."""
        ...

    def get_session_scenes(
        self, scope: Scope, session_ids: Sequence[str] | None = None, *, include_dirty: bool = False,
    ) -> list[SessionScene]:
        """Return task-local session scenes ordered chronologically or by requested session_ids."""
        ...

    def search_session_scenes_fts(self, scope: Scope, query: str, *, limit: int = 8) -> list[SessionScene]:
        """Search clean task-local session scenes via full-text index."""
        ...

    def list_dirty_sessions(self, scope: Scope, *, min_turns: int = 2) -> list[DirtySession]:
        """List task-local sessions with >= min_turns nonempty turns needing scene synthesis."""
        ...

    def list_turns_for_session(self, scope: Scope, session_id: str) -> list[Turn]:
        """Return nonempty task-local turns for one session ordered by turn_seq."""
        ...

    def mark_session_scenes_dirty(self, scope: Scope, session_ids: Sequence[str]) -> int:
        """Mark clean session scenes dirty for the supplied session IDs in this task."""
        ...

    def upsert_temporal_spans(
        self, scope: Scope, target_kind: TargetKind, target_id: str, source_turn_seq: int,
        spans: list[TemporalMention],
    ) -> int:
        """Index new intervals for an authoritative task-local target and its source turn."""
        ...

    def get_latest_recorded_ms(
        self, scope: Scope, *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> int | None:
        """Return the most recent visible task-local source's recorded anchor."""
        ...

    def temporal_read_snapshot(self) -> AbstractContextManager[None]:
        """Let synchronous temporal reads share an authoritative connection and snapshot."""
        ...

    def read_snapshot(self) -> AbstractContextManager[None]:
        """Let synchronous related reads share an authoritative transaction."""
        ...

    def search_temporal_spans(
        self, scope: Scope, start_ms: int, end_ms: int, *, before_seq: int | None = None,
        as_of: datetime | None = None, limit: int = 120, timings: dict[str, float] | None = None,
    ) -> list[TemporalSpan]:
        """Rank overlapping task-local intervals after applying transaction-time bounds."""
        ...

    def get_temporal_targets(
        self, scope: Scope, memory_ids: Sequence[str], turn_ids: Sequence[str], *, query_mode: str = "current",
        before_seq: int | None = None, as_of: datetime | None = None, projected: bool = False,
    ) -> ProjectedTargets | VisibleTargets:
        """Fetch visible targets and current-mode inactive turn IDs in one read snapshot."""
        ...

    def get_visible_targets(
        self, scope: Scope, memory_ids: Sequence[str], turn_ids: Sequence[str], *, query_mode: str = "current",
        before_seq: int | None = None, as_of: datetime | None = None, projected: bool = True,
    ) -> ProjectedTargets | VisibleTargets:
        """Fetch targets for auxiliary retrieval without eagerly materializing them."""
        ...

    def get_write_guard(
        self, scope: Scope, visibility: str, memory_type: str,
        slot_key: str | None, target_memory_id: str | None = None,
    ) -> MemoryGuard: ...

    def recover_jobs(self) -> int: ...

    def claim_job(self) -> ConsolidationJob | None: ...

    def claim_batch(
        self, limit: int, *, min_size: int = 1, scope: Scope | None = None, cross_session: bool = False,
    ) -> list[ConsolidationJob]: ...

    def job_counts(self) -> dict[str, int]: ...

    def job_usage(self) -> TokenUsage: ...

    def record_job_usage(self, job_id: str, attempt: int, usage: TokenUsage) -> bool: ...

    def fail_job(
        self, job_id: str, attempt: int, reason: str, max_attempts: int, usage: TokenUsage,
    ) -> str | None: ...

    def apply_job(
        self, job_id: str, attempt: int, decisions: Sequence[ConsolidationDecision], usage: TokenUsage,
    ) -> list[MemoryWriteResult]: ...


class VectorStore(Protocol):
    def upsert(self, memory: Memory, vector: list[float]) -> None: ...

    def search(self, scope: Scope, vector: list[float], limit: int) -> list[VectorHit]: ...

    def rebuild(
        self, entries: Iterable[tuple[Memory, list[float]]], dimension: int | None
    ) -> int: ...

    def upsert_turn(self, turn: Turn, vector: list[float]) -> None: ...

    def upsert_turns(self, entries: Iterable[tuple[Turn, list[float]]]) -> int: ...

    def search_turns(self, scope: Scope, vector: list[float], limit: int) -> list[TurnVectorHit]: ...

    def rebuild_turns(self, entries: Iterable[tuple[Turn, list[float]]], dimension: int | None) -> int: ...

    def has_turn_vectors(self, scope: Scope | None = None) -> bool: ...

    def get_turn_vectors(self, scope: Scope, turn_ids: Sequence[str]) -> dict[str, list[float]]: ...

    def upsert_episodes(self, entries: Iterable[tuple[Episode, list[float]]]) -> int: ...

    def search_episodes(self, scope: Scope, vector: list[float], limit: int) -> list[EpisodeVectorHit]: ...

    def rebuild_episodes(self, entries: Iterable[tuple[Episode, list[float]]], dimension: int | None) -> int: ...

    def has_episode_vectors(self, scope: Scope | None = None) -> bool: ...

    def get_episode_vectors(self, scope: Scope, episode_ids: Sequence[str]) -> dict[str, list[float]]: ...

    def delete_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> None: ...

    def upsert_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]]) -> int: ...

    def search_scenes(self, scope: Scope, vector: list[float], limit: int) -> list[SceneVectorHit]: ...

    def rebuild_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]], dimension: int | None) -> int: ...

    def has_scene_vectors(self, scope: Scope | None = None) -> bool: ...

    def get_scene_vectors(self, scope: Scope, scene_ids: Sequence[str]) -> dict[str, list[float]]: ...

    def delete_scenes(self, scope: Scope, scene_ids: Sequence[str]) -> None: ...

    def close(self) -> None: ...
