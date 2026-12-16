"""Domain models shared by the agent, API and storage adapters."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal, NamedTuple

from pydantic import (
    AfterValidator, AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, JsonValue,
    StringConstraints, computed_field, model_serializer, model_validator,
)

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
QueryMode = Literal["current", "as_of", "history"]
Visibility = Literal["user", "task", "session"]
MemoryType = Literal["preference", "task_state", "fact", "decision"]
Action = Literal["ADD", "UPDATE", "MERGE", "DELETE", "NOOP", "REJECTED_STALE"]
DecisionAction = Literal["ADD", "UPDATE", "MERGE", "DELETE", "NOOP"]
ChatStrategy = Literal["memweave", "recent_truncate"]
TargetKind = Literal["memory", "turn"]
SpanKind = Literal["recorded", "event"]
TemporalGranularity = Literal["instant", "day", "week", "month", "season", "year", "range"]


SourceType = Literal["user_input", "assistant_checkpoint", "tool_output", "human_confirmed", "unknown"]
Commit = Annotated[str, StringConstraints(to_lower=True, pattern=r"^(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.:+-]{1,160}$")]


def relative_code_path(value: str) -> str:
    path = value.replace("\\", "/")
    parts = path.split("/")
    if (not 1 <= len(path) <= 512 or ":" in path or re.search(r"[\x00-\x1f\x7f]", path)
            or any(not part or part in {".", ".."} or part.endswith((" ", "."))
                   or part.lower() == ".git" or part.lower().startswith(".env") for part in parts)):
        raise ValueError("Expected a safe repository-relative file path")
    return path


CodePath = Annotated[str, AfterValidator(relative_code_path)]


class CodeAnchor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: Identifier | None = None
    branch: Identifier | None = None
    commit_sha: Commit | None = None
    paths: list[CodePath] = Field(default_factory=list, max_length=64)
    snippet_hash: Digest | None = None
    test_summary: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def validate_target(self):
        if not self.paths and (not self.commit_sha or self.snippet_hash):
            raise ValueError("Provide paths or a commit. A digest requires a path")
        for label in (self.repo, self.branch, self.test_summary):
            if label and re.search(r"(?i)[\x00-\x1f\x7f]|://|(?:^|\s)(?:/|\\|[a-z]:)|@|bearer\s|sk-|(?:token|password|api[_-]?key)\s*[:=]", label):
                raise ValueError("Use plain labels without credentials or absolute paths")
        return self


class EventDetails(BaseModel):
    source_type: SourceType = "unknown"
    external_event_id: Identifier | None = None
    event_time: AwareDatetime | None = None
    code_anchors: CodeAnchor | list[CodeAnchor] | None = None

    @model_validator(mode="after")
    def validate_details(self):
        if self.external_event_id and re.search(r"[\x00-\x1f\x7f]", self.external_event_id):
            raise ValueError("Invalid event ID")
        if sum(max(1, len(a.paths)) for a in self.anchors()) > 64:
            raise ValueError("At most 64 anchors per event")
        return self

    def anchors(self):
        return [self.code_anchors] if isinstance(self.code_anchors, CodeAnchor) else self.code_anchors or []


class RepoState(BaseModel):
    current_commit: Commit | None = None
    changed_paths: list[CodePath] | None = Field(default=None, max_length=4096)
    file_hashes: dict[CodePath, Digest | None] | None = Field(default=None, max_length=4096)
    working_changes: list[CodePath] | None = Field(default=None, max_length=4096)
    # Clients with several baselines can supply separate complete path sets.
    changes_by_commit: dict[Commit, list[CodePath]] | None = Field(default=None, max_length=64)


class Scope(BaseModel):
    tenant_id: Identifier = "default"
    user_id: Identifier
    project_id: Identifier
    task_id: Identifier
    session_id: Identifier
    agent_id: Identifier = "context_manager"


class Turn(BaseModel):
    turn_id: str
    turn_seq: int
    tenant_id: str
    user_id: str
    project_id: str
    task_id: str
    session_id: str
    role: Literal["user", "assistant"]
    content: str
    token_count: int
    created_at: datetime
    source_turn_ids: list[str] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        result = handler(self)
        if not result.get("source_turn_ids"):
            result.pop("source_turn_ids", None)
        return result


class Episode(Scope):
    episode_id: str
    turn_ids: list[str]
    start_turn_seq: int
    end_turn_seq: int
    created_at: datetime
    content: str
    token_count: int


class CoreBlock(BaseModel):
    block_id: str
    scope_key: str
    block_type: str
    content_json: dict[str, JsonValue]
    version: int
    last_source_turn_seq: int
    updated_at: datetime


class Memory(Scope):
    memory_id: str
    visibility: Visibility
    memory_type: MemoryType
    slot_key: str | None
    content: str
    value: JsonValue = None
    version: int
    status: Literal["active", "superseded", "archived"]
    valid_from: datetime
    valid_to: datetime | None
    superseded_by: str | None
    source_turn_id: str
    source_turn_seq: int
    created_by: Literal["explicit_api", "explicit_tool", "sleep_worker"]


class MemoryDraft(BaseModel):
    """Memory fields known before an agent event receives a source ID."""

    expected_version: int = Field(ge=0)
    slot_key: Identifier | None = None
    content: str = Field(min_length=1, max_length=50000)
    value: JsonValue = None
    visibility: Visibility
    memory_type: MemoryType

    def bind(self, turn: Turn) -> "MemoryWrite":
        # An omitted value uses the source text for core slots. Explicit null does not.
        return MemoryWrite(**self.model_dump(exclude_unset=True),
                           source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq)


class MemoryWrite(MemoryDraft):
    source_turn_id: Identifier
    source_turn_seq: int = Field(gt=0)


class AuditLog(BaseModel):
    audit_id: str
    action: Action
    target_memory_id: str | None
    old_memory_id: str | None
    source_turn_id: str
    source_turn_seq: int
    reason: str
    created_at: datetime
    memory: Memory | None = None
    old_memory: Memory | None = None
    confidence: float | None = None
    created_by: str | None = None
    slot_key: str | None = None
    memory_type: MemoryType | None = None
    visibility: Visibility | None = None


class MemoryWriteResult(BaseModel):
    idempotent_replay: bool = Field(default=False, exclude=True)
    memory: Memory | None
    old_memory: Memory | None = None
    core_block: CoreBlock | None = None
    audit: AuditLog


class VectorHit(BaseModel):
    memory_id: str
    version: int
    score: float


class TurnVectorHit(BaseModel):
    turn_id: str
    score: float


class EpisodeVectorHit(BaseModel):
    episode_id: str
    score: float


class SceneVectorHit(BaseModel):
    scene_id: str
    score: float


class EntityMention(BaseModel):
    canonical_name: Identifier
    norm_key: Identifier
    entity_type: Identifier = "concept"
    relation: Identifier = "mentions"
    weight: float = Field(default=1.0, gt=0, allow_inf_nan=False)


@dataclass(frozen=True, slots=True)
class EntityEdge:
    entity_id: str
    canonical_name: Identifier
    norm_key: Identifier
    target_kind: TargetKind
    target_id: str
    source_turn_seq: int
    entity_type: Identifier = "concept"
    relation: Identifier = "mentions"
    weight: float = 1.0
    entity_degree: int | None = None


class GraphEdgeProjection(NamedTuple):
    entity_id: str
    norm_key: str
    target_kind: TargetKind
    target_id: str
    source_turn_seq: int
    weight: float
    entity_degree: int


class DossierPoint(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    memory_ids: list[str] = Field(default_factory=list)
    source_turn_ids: list[str] = Field(default_factory=list)


class EntityDossierSummary(BaseModel):
    profile_points: list[DossierPoint] = Field(default_factory=list)


class EntityDossier(BaseModel):
    dossier_id: str
    tenant_id: str
    user_id: str
    project_id: str
    task_id: str
    entity_key: str
    entity_name: str
    summary_json: EntityDossierSummary
    source_memory_ids: list[str] = Field(default_factory=list)
    source_turn_ids: list[str] = Field(default_factory=list)
    version: int
    dirty: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class DirtyEntity:
    entity_key: str
    entity_name: str
    entity_type: str
    memory_count: int
    existing_version: int = 0


class ScenePoint(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    source_turn_ids: list[str] = Field(default_factory=list)


class SessionSceneSummary(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    points: list[ScenePoint] = Field(default_factory=list)


class SessionScene(BaseModel):
    scene_id: str
    tenant_id: str
    user_id: str
    project_id: str
    task_id: str
    session_id: str
    session_date: str = ""
    title: str
    summary_json: SessionSceneSummary
    source_turn_ids: list[str] = Field(default_factory=list)
    content: str
    start_turn_seq: int
    end_turn_seq: int
    version: int
    dirty: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class DirtySession:
    session_id: str
    turn_count: int
    start_turn_seq: int
    end_turn_seq: int
    existing_version: int = 0


@dataclass(frozen=True, slots=True)
class TemporalSpan:
    target_kind: TargetKind
    target_id: str
    source_turn_seq: int
    span_kind: SpanKind
    granularity: TemporalGranularity
    start_ms: int
    end_ms: int
    anchor_text: str = ""


@dataclass(frozen=True, slots=True)
class TemporalMention:
    span_kind: SpanKind
    granularity: TemporalGranularity
    start_ms: int
    end_ms: int
    anchor_text: str = ""


@dataclass(frozen=True, slots=True)
class TemporalQuery:
    start_ms: int | None
    end_ms: int | None
    granularity: TemporalGranularity
    kind: str
    anchor_text: str = ""
    relative_spec: tuple[str, int, int] | None = None


class TokenUsage(BaseModel):
    prompt_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reported_total_tokens: int | None = Field(
        default=None, ge=0, exclude=True, repr=False,
        validation_alias=AliasChoices("reported_total_tokens", "total_tokens"),
    )

    @computed_field
    @property
    def total_tokens(self) -> int:
        if self.reported_total_tokens is not None:
            return self.reported_total_tokens
        return self.prompt_tokens + self.output_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            reported_total_tokens=(
                self.total_tokens + other.total_tokens
                if self.reported_total_tokens is not None or other.reported_total_tokens is not None else None
            ),
        )


class ConsolidationJob(BaseModel):
    job_id: str
    turn_id: str
    source_turn_seq: int
    status: Literal["pending", "running", "done", "failed"]
    attempts: int
    created_at: datetime
    source_turn: Turn
    assistant_turn: Turn
    agent_id: str = "context_manager"
    profile_id: str | None = None


class MemoryGuard(BaseModel):
    expected_version: int
    last_source_turn_seq: int
    memory: Memory | None = None


class Candidate(BaseModel):
    memory_type: MemoryType
    visibility: Visibility
    slot_key: Identifier
    content: str = Field(min_length=1, max_length=4000)
    value: JsonValue = None
    confidence: float = Field(ge=0, le=1)
    source_turn_id: Identifier
    source_turn_seq: int = Field(gt=0)
    intent: Literal["assert", "retract"] = "assert"
    source_quote: str | None = Field(default=None, max_length=4000)
    entities: list[str] = Field(default_factory=list, max_length=12)
    occurred_at: str | None = None
    occurred_end: str | None = None


class ConsolidationDecision(BaseModel):
    action: DecisionAction
    expected_version: int = Field(ge=0)
    slot_key: Identifier | None = None
    content: str | None = Field(default=None, max_length=50000)
    value: JsonValue = None
    visibility: Visibility
    memory_type: MemoryType
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=500)
    target_memory_id: str | None = None


class SummaryEntry(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    source_turn_id: Identifier
    source_turn_seq: int = Field(gt=0)
    key: Identifier | None = None


class SummaryData(BaseModel):
    goal_and_constraints: list[SummaryEntry] = Field(default_factory=list)
    confirmed_facts: list[SummaryEntry] = Field(default_factory=list)
    completed_and_open_items: list[SummaryEntry] = Field(default_factory=list)
    recent_changes: list[SummaryEntry] = Field(default_factory=list)


class SessionSummary(Scope):
    summary_json: SummaryData
    covered_until_turn_seq: int
    version: int
    updated_at: datetime


class ToolResultRef(BaseModel):
    result_id: str
    source_turn_id: str
    source_turn_seq: int
    tool_name: str
    token_count: int


class ToolResult(ToolResultRef):
    content: str
    created_at: datetime

    def reference(self) -> ToolResultRef:
        return ToolResultRef.model_validate(self.model_dump(exclude={"content", "created_at"}))


class _TemporalTelemetry(BaseModel):
    temporal_rank: int | None = None
    temporal_score: float | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        result = handler(self)
        # Existing evidence streams omit the new keys when the channel did not run.
        return {key: value for key, value in result.items()
                if value is not None or (
                    not key.startswith(("temporal_", "episode_", "dossier_", "scene_"))
                    and key not in {"expanded_queries", "entity_key", "session_id"}
                )}


class Evidence(_TemporalTelemetry):
    kind: Literal["memory", "turn", "core", "episode", "dossier", "scene"]
    layer: str
    memory_id: str | None = None
    turn_id: str | None = None
    episode_id: str | None = None
    episode_turn_ids: list[str] | None = None
    dossier_id: str | None = None
    entity_key: str | None = None
    scene_id: str | None = None
    session_id: str | None = None
    paired_turn_id: str | None = None
    paired_candidate: "Evidence | None" = None
    source_turn_seq: int | None = None
    slot_key: str | None = None
    version: int | None = None
    content: str
    dense_rank: int | None = None
    dense_score: float | None = None
    fts_rank: int | None = None
    rrf_score: float | None = None
    dense_rrf: float | None = None
    fts_rrf: float | None = None
    rerank_score: float | None = None
    graph_rank: int | None = None
    graph_score: float | None = None
    injected: bool = False


class EvidenceTrace(_TemporalTelemetry):
    stage: str = "assembly"
    layer: str = "L3"
    disposition: Literal["omitted", "truncated", "selected", "observed"] = "omitted"
    drop_reason: str | None = None
    turn_id: str | None = None
    episode_id: str | None = None
    episode_turn_ids: list[str] | None = None
    dossier_id: str | None = None
    entity_key: str | None = None
    dossier_tokens: int | None = None
    scene_id: str | None = None
    session_id: str | None = None
    scene_tokens: int | None = None
    expanded_queries: list[str] | None = None
    memory_id: str | None = None
    slot_key: str | None = None
    rank: int | None = None
    rerank_score: float | None = None
    paired_turn_id: str | None = None
    graph_rank: int | None = None
    graph_score: float | None = None
    graph_path: list[str] | None = None
    ppr_ms: float | None = None
    graph_read_ms: float | None = None
    graph_connection_ms: float | None = None
    graph_sql_ms: float | None = None
    graph_construct_ms: float | None = None
    graph_cold_ms: float | None = None
    graph_elapsed_ms: float | None = None
    graph_edge_count: int | None = None
    temporal_span_kind: SpanKind | None = None
    temporal_read_ms: float | None = None
    temporal_elapsed_ms: float | None = None
    temporal_hit_count: int | None = None
    temporal_anchor_ms: int | None = None
    temporal_query_start_ms: int | None = None
    temporal_query_end_ms: int | None = None
    temporal_connection_ms: float | None = None
    temporal_sql_ms: float | None = None
    temporal_construct_ms: float | None = None
    temporal_anchor_read_ms: float | None = None
    temporal_visibility_ms: float | None = None
    temporal_scoring_ms: float | None = None
    temporal_joint_elapsed_ms: float | None = None


class LocalFollowupTelemetry(BaseModel):
    triggered: bool = False
    trigger_rule: Literal["T1", "T2"] | None = None
    derived_queries: list[str] = Field(default_factory=list)
    fetched_turn_ids: list[str] = Field(default_factory=list)
    replaced_turn_ids: list[str] = Field(default_factory=list)
    injected_turn_ids: list[str] = Field(default_factory=list)
    l3_token_delta: int = 0
    error: str | None = None


class QueryExpansionTelemetry(BaseModel):
    triggered: bool = False
    trigger_reason: Literal["structure", "weak_dense", "weak_rerank", "sufficiency"] | None = None
    status: Literal["skipped", "expanded", "sufficient", "fallback"] = "skipped"
    expanded_queries: list[str] = Field(default_factory=list)
    missing_aspects: str | None = None
    usage: TokenUsage | None = None
    latency_ms: float | None = None


class ClarificationItem(BaseModel):
    kind: Literal["slot_conflict", "value_conflict", "version_ambiguity", "missing_prerequisite", "semantic_conflict"]
    severity: Literal["high", "medium", "low"] = "high"
    detector: Literal["l1_rules", "l2_semantic"] = "l1_rules"
    title: str = Field(min_length=1, max_length=160)
    detail: str = Field(default="", max_length=600)
    question: str = Field(min_length=1, max_length=400)
    slot_keys: list[str] = Field(default_factory=list)
    source_turn_ids: list[str] = Field(default_factory=list)


class ClarificationReport(BaseModel):
    triggered: bool = False
    detector_tiers: list[Literal["l1_rules", "l2_semantic"]] = Field(default_factory=list)
    items: list[ClarificationItem] = Field(default_factory=list)
    semantic_checked: bool = False
    semantic_latency_ms: float | None = None
    semantic_usage: TokenUsage | None = None


class CalculationTelemetry(BaseModel):
    operation: Literal["elapsed", "count", "sum", "difference", "compare"]
    status: Literal["verified", "bounded_count", "insufficient", "conflict", "unit_mismatch"]


class AssemblyTelemetry(BaseModel):
    query_mode: QueryMode = "current"
    max_tokens: int
    history_budget: int
    reserved: dict[str, int]
    quotas: dict[str, int]
    layers: dict[str, int]
    candidates: list[Evidence] = Field(default_factory=list)
    injected: list[Evidence] = Field(default_factory=list)
    evidence_trace: list[EvidenceTrace] | None = None
    local_followup: LocalFollowupTelemetry | None = None
    query_expansion: QueryExpansionTelemetry | None = None
    clarification: ClarificationReport | None = None
    calculation: CalculationTelemetry | None = None
    source_turn_ids: list[str] = Field(default_factory=list)
    direct_answer_reason: Literal["confident", "low_evidence"] | None = None
    compact_read_tools: bool = False
    tool_rounds: int = 0
    multihop_tool_calls: int = 0
    new_evidence_turn_ids: list[str] = Field(default_factory=list)
    added_tool_tokens: int = 0
    added_tool_token_source: Literal["provider", "estimate", "mixed"] | None = None
    truncated_turn_ids: list[str] = Field(default_factory=list)
    budget_warnings: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    provider_usage: TokenUsage | None = None
    timings_ms: dict[str, float] = Field(default_factory=dict)
    strategy: ChatStrategy = "memweave"
    covered_until_turn_seq: int | None = None
    summary_version: int | None = None
    cleared_tool_results: list[ToolResultRef] = Field(default_factory=list)
    archived_tool_results: list[ToolResultRef] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        result = handler(self)
        if result.get("query_expansion") is None:
            result.pop("query_expansion", None)
        if result.get("clarification") is None:
            result.pop("clarification", None)
        if result.get("calculation") is None:
            result.pop("calculation", None)
        if not result.get("source_turn_ids"):
            result.pop("source_turn_ids", None)
        return result
