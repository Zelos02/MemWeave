"""MCP protocol limits, validated tool arguments and shared exceptions."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import (
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from memweave.profiles import ProfileId
from memweave.schemas import (
    EventDetails,
    Identifier,
    QueryMode,
    RepoState,
)
from memweave.storage.base import validate_snapshot

from .mcp_resources import RPCError as RPCError, ScopedArguments as ScopedArguments

MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_VERSIONS = (MODERN_VERSION, *LEGACY_VERSIONS)
MCP_META = "io.modelcontextprotocol/"
MAX_FRAME = 4 * 1024 * 1024
MAX_PENDING = 16
_READ_METHODS = {"resources/list", "resources/templates/list", "resources/read", "prompts/list", "prompts/get"}


class TimedArguments(ScopedArguments):
    query_mode: QueryMode = "current"
    as_of: datetime | None = None

    @model_validator(mode="after")
    def require_timestamp(self):
        validate_snapshot(self.query_mode, self.as_of)
        return self


class SearchArguments(TimedArguments, RepoState):
    query: str = Field(default="", max_length=100000)
    slot_key: Identifier | None = None
    limit: int = Field(default=5, ge=1, le=100, strict=True)
    joint: bool = False


class TurnSearchArguments(TimedArguments, RepoState):
    query: str = Field(min_length=1, max_length=100000)
    limit: int = Field(default=5, ge=1, le=20, strict=True)

    @field_validator("query")
    @classmethod
    def nonblank_query(cls, query: str) -> str:
        if not query.strip():
            raise ValueError("Search query must not be blank")
        return query.strip()


class UpdateArguments(ScopedArguments):
    slot_key: Identifier
    value: JsonValue
    expected_version: int = Field(ge=0, strict=True)
    source_turn_id: Identifier
    source_turn_seq: int = Field(gt=0, strict=True)
    profile_id: ProfileId | None = None


class HistoryArguments(ScopedArguments):
    slot_key: Identifier | None = None


class SourceArguments(ScopedArguments):
    turn_id: Identifier


class IngestArguments(ScopedArguments, EventDetails):
    agent_id: Identifier
    content: str = Field(min_length=1, max_length=50000)
    memory_type: Literal["fact", "decision", "task_state"] = "fact"
    slot_key: Identifier | None = None
    value: JsonValue = None
    expected_version: int = Field(ge=0, strict=True)
    profile_id: ProfileId | None = None

    @model_validator(mode="after")
    def validate_event(self):
        if not self.content.strip():
            raise ValueError("The event must contain source text")
        if self.memory_type == "task_state" and self.slot_key is None:
            raise ValueError("A task state event requires a slot_key")
        return self


class RecallContextArguments(ScopedArguments, RepoState):
    query: str = Field(min_length=1, max_length=100000)
    query_mode: QueryMode | None = None
    as_of: datetime | None = None
    token_budget: int = Field(default=1800, ge=200, le=8000, strict=True)
    limit: int = Field(default=8, ge=1, le=30, strict=True)
    include_task_state: bool = True
    include_dossiers: bool = True
    include_scenes: bool = True

    @field_validator("query")
    @classmethod
    def nonblank_query(cls, query: str) -> str:
        if not query.strip():
            raise ValueError("Recall query must not be blank")
        return query.strip()

    @model_validator(mode="after")
    def require_timestamp(self):
        validate_snapshot(self.query_mode, self.as_of)
        return self


class DossierArguments(ScopedArguments):
    entity_keys: list[Identifier] | None = None
    query: str = Field(default="", max_length=100000)
    limit: int = Field(default=5, ge=1, le=20, strict=True)


class SceneSearchArguments(ScopedArguments):
    query: str = Field(default="", max_length=100000)
    limit: int = Field(default=3, ge=1, le=10, strict=True)


class ContextRelationsArguments(ScopedArguments):
    query: str = Field(default="", max_length=100000)
    profile_id: ProfileId | None = None
    enable_semantic_check: bool | None = None
    include_dossiers: bool = True
    include_scenes: bool = True
    limit: int = Field(default=6, ge=1, le=20, strict=True)


class ToolError(ValueError):
    """A tool failed after the protocol request was validated."""

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.details = details or {}


class TenantDenied(ToolError):
    def __init__(self):
        super().__init__("Tenant is not authorized.")


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[ScopedArguments]
    handler: Callable[[ScopedArguments], Awaitable[dict]]
    read_only: bool = True

    def descriptor(self, default_scope: Mapping[str, str] | None = None) -> dict:
        schema = self.arguments.model_json_schema()
        if default_scope:
            required = list(schema.get("required", ()))
            props = schema.get("properties", {})
            for key, value in default_scope.items():
                if key in props and value:
                    props[key] = {**props[key], "default": value}
                    if key in required:
                        required.remove(key)
            if required:
                schema["required"] = required
            else:
                schema.pop("required", None)
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": schema,
            "annotations": {"readOnlyHint": self.read_only},
        }
