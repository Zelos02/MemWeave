"""REST request models, benchmark snapshots and request helpers."""

from datetime import datetime

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, JsonValue, model_validator

from memweave.core.memory import MemoryService
from memweave.profiles import Profile, ProfileId
from memweave.schemas import ChatStrategy, Identifier, MemoryWrite, QueryMode, RepoState, Scope
from memweave.storage.base import validate_snapshot

from .demo import DemoScenario
from .provenance import describe


class ChatRequest(Scope):
    message: str = Field(min_length=1, max_length=100000)
    strategy: ChatStrategy = "memweave"
    profile_id: ProfileId | None = None
    enable_semantic_check: bool | None = None


class ConsolidationRequest(BaseModel):
    profile_id: ProfileId | None = None


class TaskPathScope(BaseModel):
    tenant_id: Identifier = "default"
    user_id: Identifier
    project_id: Identifier
    task_id: Identifier | None = None
    session_id: Identifier
    agent_id: Identifier = "context_manager"


class StateRequest(TaskPathScope):
    expected_version: int = Field(ge=0)
    source_turn_id: Identifier
    source_turn_seq: int = Field(gt=0)
    slot_key: Identifier
    value: JsonValue
    profile_id: ProfileId | None = None


class MemoryRequest(Scope, MemoryWrite):
    pass


class SearchRequest(Scope, RepoState):
    query: str = Field(default="", max_length=100000)
    query_mode: QueryMode = "current"
    as_of: datetime | None = None
    slot_key: Identifier | None = None
    limit: int = Field(default=5, ge=1, le=100)

    @model_validator(mode="after")
    def validate_time(self):
        validate_snapshot(self.query_mode, self.as_of)
        return self


class HistoryQuery(TaskPathScope):
    slot_key: Identifier | None = None


class TurnsQuery(Scope):
    limit: int = Field(default=100, ge=1, le=1000)


class ContextRelationsRequest(Scope):
    query: str = Field(default="", max_length=100000)
    profile_id: ProfileId | None = None
    enable_semantic_check: bool | None = None
    include_dossiers: bool = True
    include_scenes: bool = True
    limit: int = Field(default=6, ge=1, le=20)


class DemoRequest(Scope):
    scenario: DemoScenario | None = None
    profile_id: ProfileId | None = None


class CompareRequest(Scope):
    message: str = Field(min_length=1, max_length=100000)
    profile_id: ProfileId | None = None
    enable_semantic_check: bool | None = None


_VERIFIED_BENCHMARKS: dict[str, dict] = {
    "track1_zh": {
        "phase": "track1_zh",
        "title": "金山杯赛题 2 中文四维实测（v0.6.0）",
        "generated_at": "2026-12-08T10:52:00+08:00",
        "query_count": 18,
        "token_unit": "4,096 tok 严格受限窗口 · 0 旧值泄漏 · 0 误报",
        "default_metric": "answer_accuracy",
        "variants": ["Recent-Truncate", "MemWeave (L1)", "MemWeave (L1+L2)"],
        "summary": {
            "Recent-Truncate": {
                "answer_accuracy": 4 / 18,
                "coreference_accuracy": 0.0,
                "condition_sync_accuracy": 3 / 5,
                "conflict_l1_recall": 0.0,
                "conflict_l2_recall": 0.0,
                "obsolete_leak_rate": 0.0,
                "foreground_tokens": 1662.2,
            },
            "MemWeave (L1)": {
                "answer_accuracy": 16 / 18,
                "coreference_accuracy": 1.0,
                "condition_sync_accuracy": 1.0,
                "conflict_l1_recall": 1.0,
                "conflict_l2_recall": 0.0,
                "obsolete_leak_rate": 0.0,
                "foreground_tokens": 2242.2,
            },
            "MemWeave (L1+L2)": {
                "answer_accuracy": 1.0,
                "coreference_accuracy": 1.0,
                "condition_sync_accuracy": 1.0,
                "conflict_l1_recall": 1.0,
                "conflict_l2_recall": 1.0,
                "obsolete_leak_rate": 0.0,
                "foreground_tokens": 2272.4,
            },
        },
    },
    "longmemeval40": {
        "phase": "longmemeval40",
        "title": "LongMemEval-S 40-Q 七分层实测（v0.5.5 · 冻结 Judge 3.2）",
        "generated_at": "2026-12-07T20:00:00+08:00",
        "query_count": 40,
        "token_unit": "deepseek-flash · 配对 11-0 (p=0.0010) · 10-Q 盲测 100%",
        "default_metric": "answer_accuracy",
        "variants": ["Naive-RAG", "MemWeave"],
        "summary": {
            "Naive-RAG": {
                "answer_accuracy": 0.65,
                "current_mode_recall_at_5": 0.725,
                "injection_hit_rate": 0.70,
                "ttft_p95_ms": 2890.0,
                "obsolete_leak_rate": 0.05,
            },
            "MemWeave": {
                "answer_accuracy": 0.925,
                "current_mode_recall_at_5": 0.946,
                "injection_hit_rate": 0.958,
                "ttft_p95_ms": 3151.7,
                "obsolete_leak_rate": 0.0,
            },
        },
    },
    "locomo100": {
        "phase": "locomo100",
        "title": "LoCoMo-100 干净库增量实测（v0.5.5 · 冻结 Judge 3.2）",
        "generated_at": "2026-12-07T22:00:00+08:00",
        "query_count": 100,
        "token_unit": "均题 Chat Tokens · deepseek-flash · MemWeave 11/11 门禁全过",
        "default_metric": "answer_accuracy",
        "variants": ["Full-Context", "MemWeave"],
        "summary": {
            "Full-Context": {
                "answer_accuracy": 0.81,
                "foreground_tokens": 3347.9,
                "ttft_p95_ms": 10729.2,
            },
            "MemWeave": {
                "answer_accuracy": 0.90,
                "foreground_tokens": 1687.6,
                "ttft_p95_ms": 2380.7,
                "obsolete_leak_rate": 0.0,
            },
        },
    },
}


def task_scope(scope: TaskPathScope, task_id: str) -> Scope:
    if scope.task_id is not None and scope.task_id != task_id:
        raise HTTPException(422, "task_id in request differs from the path")
    try:
        return Scope.model_validate({**scope.model_dump(), "task_id": task_id})
    except ValueError as exc:
        raise HTTPException(422, "Invalid task_id") from exc


def request_profile(request: Request, profile_id: str | None) -> Profile:
    try:
        return request.app.state.profiles.resolve(profile_id)
    except KeyError as exc:
        raise HTTPException(422, "Unknown profile_id") from exc


async def explicit_write(memory: MemoryService, scope: Scope, change: MemoryWrite, *, task_state=False):
    try:
        result = await memory.write(scope, change, task_state=task_state)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if result.audit.action == "REJECTED_STALE":
        raise HTTPException(409, jsonable_encoder(result))
    if result.memory is not None:
        # Match search metadata without changing the stored Memory or the audit record.
        packet = await describe(memory.repo, scope, {"memories": [result.memory]}, mode="history")
        return {**result.model_dump(mode="json"), "memory": packet["memories"][0]}
    return result
