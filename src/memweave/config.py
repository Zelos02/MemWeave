"""Provider routes and local runtime settings."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values


@dataclass(frozen=True)
class Provider:
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    model: str = ""
    thinking: str = ""

    def __post_init__(self) -> None:
        if self.thinking not in {"", "enabled", "disabled"}:
            raise ValueError("Thinking mode must be enabled, disabled, or empty")

    def require(self, prefix: str) -> None:
        if not all((self.base_url, self.api_key, self.model)):
            raise ValueError(f"{prefix}_BASE_URL, {prefix}_API_KEY and {prefix}_MODEL are required")


@dataclass(frozen=True)
class Settings:
    mode: str = "fake"
    profile: str = "general"
    profile_path: Path | None = None
    sqlite_path: Path = Path("data/memweave.db")
    qdrant_path: Path = Path("data/qdrant")
    qdrant_url: str = ""
    qdrant_api_key: str = field(default="", repr=False)
    qdrant_collection: str = "memweave_memories"
    postgres_dsn: str = field(default="", repr=False)
    postgres_schema: str = "public"
    vector_backend: str = "qdrant"
    max_tokens: int = 16384
    output_tokens: int = 1024
    recent_turns: int = 16
    token_encoding: str = ""
    auto_consolidate: bool = True
    batch_max_turns: int = 6
    batch_idle_seconds: float = 2.0
    eval_report: Path = Path("eval/phase3_results.json")
    phase4_eval_report: Path = Path("eval/phase4_results.json")
    chat: Provider = field(default_factory=Provider)
    consolidation: Provider = field(default_factory=Provider)
    embedding: Provider = field(default_factory=Provider)
    allow_explicit_writes: bool = False
    retrieval_limit: int = 8
    rerank: Provider = field(default_factory=Provider)
    local_followup: bool = False
    enable_entity_graph: bool = True
    enable_temporal_index: bool = True
    enable_episode_index: bool = False
    enable_query_expansion: bool = False
    enable_weak_rerank_qe: bool = False
    weak_rerank_qe_threshold: float = 0.65
    enable_entity_dossiers: bool = True
    enable_session_scenes: bool = True
    enable_sufficiency_verifier: bool = False
    enable_semantic_conflict_check: bool = False
    enable_confident_direct_answer: bool = True
    readonly_max_tool_rounds: int = 1
    api_key: str = field(default="", repr=False)
    allowed_tenants: tuple[str, ...] = ()
    default_tenant_id: str = ""
    default_user_id: str = ""
    default_project_id: str = ""
    default_task_id: str = ""
    default_session_id: str = ""
    default_agent_id: str = ""

    @property
    def default_scope_values(self) -> dict[str, str]:
        values = {
            "tenant_id": self.default_tenant_id.strip(),
            "user_id": self.default_user_id.strip(),
            "project_id": self.default_project_id.strip(),
            "task_id": self.default_task_id.strip(),
            "session_id": self.default_session_id.strip(),
            "agent_id": self.default_agent_id.strip(),
        }
        return {key: value for key, value in values.items() if value}

    def __post_init__(self) -> None:
        if self.mode not in {"fake", "openai"}:
            raise ValueError("MEMWEAVE_MODE must be fake or openai")
        if not 0 < self.output_tokens < self.max_tokens or not 1 <= self.recent_turns <= 200:
            raise ValueError("Invalid output, context window or recent-turn budget")
        if self.vector_backend not in {"qdrant", "pgvector"} or (self.vector_backend == "pgvector" and not self.postgres_dsn):
            raise ValueError("MEMWEAVE_VECTOR_BACKEND must be qdrant or pgvector; pgvector requires MEMWEAVE_POSTGRES_DSN")
        if (not self.postgres_dsn and not self.qdrant_url
                and self.sqlite_path.resolve().is_relative_to(self.qdrant_path.resolve())):
            raise ValueError("SQLite must be outside the rebuildable Qdrant directory")
        if not 1 <= self.batch_max_turns <= 50 or not 0 < self.batch_idle_seconds <= 3600:
            raise ValueError("Invalid consolidation batch size or idle interval")
        if not 1 <= self.retrieval_limit <= 30:
            raise ValueError("MEMWEAVE_RETRIEVAL_LIMIT must be between 1 and 30")
        if not 1 <= self.readonly_max_tool_rounds <= 7:
            raise ValueError("MEMWEAVE_READONLY_MAX_TOOL_ROUNDS must be between 1 and 7")
        if any((self.rerank.base_url, self.rerank.api_key, self.rerank.model)):
            self.rerank.require("RERANK")

    @classmethod
    def from_env(cls, path: Path = Path(".env")) -> "Settings":
        env = {**dotenv_values(path), **os.environ}

        def lookup(key: str, default: str = "") -> str:
            return env.get(key) or default

        def route(prefix: str) -> Provider:
            return Provider(*(lookup(f"{prefix}_{key}") for key in ("BASE_URL", "API_KEY", "MODEL", "THINKING")))

        def flag(key: str, default: str) -> bool:
            value = lookup(key, default).strip().lower()
            if value not in {"true", "false", "1", "0"}:
                raise ValueError(f"{key} must be true or false")
            return value in {"true", "1"}

        return cls(
            mode=lookup("MEMWEAVE_MODE", "fake"),
            profile=lookup("MEMWEAVE_PROFILE", "general"),
            profile_path=Path(profile_path) if (profile_path := lookup("MEMWEAVE_PROFILE_PATH")) else None,
            sqlite_path=Path(lookup("MEMWEAVE_SQLITE_PATH", "data/memweave.db")),
            qdrant_path=Path(lookup("QDRANT_PATH", lookup("MEMWEAVE_QDRANT_PATH", "data/qdrant"))),
            qdrant_url=lookup("QDRANT_URL"),
            qdrant_api_key=lookup("QDRANT_API_KEY"),
            qdrant_collection=lookup("QDRANT_COLLECTION", "memweave_memories"),
            postgres_dsn=lookup("MEMWEAVE_POSTGRES_DSN"),
            postgres_schema=lookup("MEMWEAVE_POSTGRES_SCHEMA", "public"),
            vector_backend=lookup("MEMWEAVE_VECTOR_BACKEND", "qdrant"),
            max_tokens=int(lookup("MEMWEAVE_MAX_TOKENS", "16384")),
            output_tokens=int(lookup("MEMWEAVE_OUTPUT_TOKENS", "1024")),
            recent_turns=int(lookup("MEMWEAVE_RECENT_TURNS", "16")),
            token_encoding=lookup("MEMWEAVE_TOKEN_ENCODING"),
            auto_consolidate=flag("MEMWEAVE_AUTO_CONSOLIDATE", "true"),
            allow_explicit_writes=flag("MEMWEAVE_ALLOW_EXPLICIT_WRITES", "false"),
            batch_max_turns=int(lookup("MEMWEAVE_BATCH_MAX_TURNS", "6")),
            batch_idle_seconds=float(lookup("MEMWEAVE_BATCH_IDLE_SECONDS", "2")),
            eval_report=Path(lookup("MEMWEAVE_EVAL_REPORT", "eval/phase3_results.json")),
            phase4_eval_report=Path(lookup("MEMWEAVE_PHASE4_EVAL_REPORT", "eval/phase4_results.json")),
            chat=route("CHAT"),
            consolidation=route("CONSOLIDATION"),
            embedding=route("EMBEDDING"),
            retrieval_limit=int(lookup("MEMWEAVE_RETRIEVAL_LIMIT", "8")),
            rerank=Provider(*(lookup(f"RERANK_{key}").strip() for key in ("BASE_URL", "API_KEY", "MODEL"))),
            local_followup=flag("MEMWEAVE_LOCAL_FOLLOWUP", "false"),
            enable_entity_graph=flag("MEMWEAVE_ENABLE_ENTITY_GRAPH", "true"),
            enable_temporal_index=flag("MEMWEAVE_ENABLE_TEMPORAL_INDEX", "true"),
            enable_episode_index=flag("MEMWEAVE_ENABLE_EPISODE_INDEX", "false"),
            enable_query_expansion=flag("MEMWEAVE_ENABLE_QUERY_EXPANSION", "false"),
            enable_weak_rerank_qe=flag("MEMWEAVE_ENABLE_WEAK_RERANK_QE", "false"),
            weak_rerank_qe_threshold=float(lookup("MEMWEAVE_WEAK_RERANK_QE_THRESHOLD", "0.65")),
            enable_entity_dossiers=flag("MEMWEAVE_ENABLE_ENTITY_DOSSIERS", "true"),
            enable_session_scenes=flag("MEMWEAVE_ENABLE_SESSION_SCENES", "true"),
            enable_sufficiency_verifier=flag("MEMWEAVE_ENABLE_SUFFICIENCY_VERIFIER", "false"),
            enable_semantic_conflict_check=flag("MEMWEAVE_ENABLE_SEMANTIC_CONFLICT_CHECK", "false"),
            enable_confident_direct_answer=flag("MEMWEAVE_CONFIDENT_DIRECT_ANSWER", "true"),
            readonly_max_tool_rounds=int(lookup("MEMWEAVE_READONLY_MAX_TOOL_ROUNDS", "1")),
            api_key=lookup("MEMWEAVE_API_KEY"),
            allowed_tenants=tuple(tenant for part in lookup("MEMWEAVE_ALLOWED_TENANTS").split(",") if (tenant := part.strip())),
            default_tenant_id=lookup("MEMWEAVE_DEFAULT_TENANT_ID").strip(),
            default_user_id=lookup("MEMWEAVE_DEFAULT_USER_ID").strip(),
            default_project_id=lookup("MEMWEAVE_DEFAULT_PROJECT_ID").strip(),
            default_task_id=lookup("MEMWEAVE_DEFAULT_TASK_ID").strip(),
            default_session_id=lookup("MEMWEAVE_DEFAULT_SESSION_ID").strip(),
            default_agent_id=lookup("MEMWEAVE_DEFAULT_AGENT_ID").strip(),
        )
