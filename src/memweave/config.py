"""Provider routes and local runtime settings."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from .auth import TokenRegistry


_HYBRID = dict.fromkeys((
    "LOCAL_EMBED", "LOCAL_CALIBRATED", "LOCAL_FUSION_V2", "EVIDENCE_DATES", "QUERY_HEAD_TAIL",
    "EVIDENCE_WINDOW", "MCP_PAIRED_RENDER", "MCP_PAIR_PROTECT", "SESSION_DIVERSITY", "CHRONO_ORDER",
), "true")
_WIDE = dict(_HYBRID, CONTEXT_BUDGET="4800", HOOK_TOKEN_BUDGET="2400",
             ELASTIC_L3="true", SESSION_NEIGHBORS="true")
_QUERY = dict(_WIDE, LOCAL_LISTWISE="true", QUERY_PLANNER="true")
_COGNITIVE = dict(OBSERVER_V2="true", REFLECTOR_CONSOLIDATE="true", DUAL_GRANULARITY="true",
                  DERIVED_BACKSEED="true")
_LOCAL_PRESETS = {
    "local-fast": dict(LOCAL_EMBED="false", CONTEXT_BUDGET="1800", HOOK_TOKEN_BUDGET="1250"),
    "local-hybrid": dict(_HYBRID, LOCAL_HYBRID_TAIL_BACKFILL="true"),
    "query-pro": _QUERY,
    "query-pro-bge": dict(_QUERY, LOCAL_EMBED_MODEL="BAAI/bge-m3"),
    "cognitive-offline": {**_WIDE, **_COGNITIVE},
    "cognitive-full": {**_QUERY, **_COGNITIVE},
    "cognitive-compact": {**_QUERY, **_COGNITIVE, "OBSERVER_COMPACT": "true"},
}
_OFFLINE_PRESETS = {"local-fast", "local-hybrid"}


def expand_local_preset(env):
    """Fill absent keys once, before provider filtering and typed parsing."""
    name = env.get("MEMWEAVE_LOCAL_PRESET") or ""
    if not name:
        return env
    if env.get("MEMWEAVE_MODE") != "local" or name not in _LOCAL_PRESETS:
        raise ValueError("MEMWEAVE_LOCAL_PRESET requires local mode and a known preset name")
    expanded = {"MEMWEAVE_" + key: value for key, value in _LOCAL_PRESETS[name].items()}
    # An implicit selector cannot survive an explicit opt-out of its prerequisites.
    model = env.get("MEMWEAVE_LOCAL_EMBED_MODEL", expanded.get("MEMWEAVE_LOCAL_EMBED_MODEL"))
    prereq = ("MEMWEAVE_LOCAL_CALIBRATED" if model == "BAAI/bge-m3"
              else "MEMWEAVE_LOCAL_FUSION_V2")
    if any(str(env.get(key, "")).lower().strip() in {"0", "false"} for key in ("MEMWEAVE_LOCAL_EMBED", prereq)):
        expanded.pop("MEMWEAVE_LOCAL_LISTWISE", None)
    return {**expanded, **env}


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
    enable_event_retrieval: bool = True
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
    local_embed: bool = False
    local_embed_model: str = "intfloat/multilingual-e5-small"
    local_embed_cache_dir: Path = Path("~/.cache/memweave")
    local_embed_offline: bool = True
    local_embed_threads: int = 2
    local_embed_strict: bool = False
    local_calibrated: bool = False
    mcp_paired_render: bool = False
    adaptive_hop: bool = False
    local_rerank: bool = False
    local_rerank_model: str = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
    local_rerank_cache_dir: Path = Path("~/.cache/memweave")
    local_rerank_offline: bool = True
    local_fusion_v2: bool = False
    evidence_dates: bool = False
    query_head_tail: bool = False
    evidence_window: bool = False
    mcp_pair_protect: bool = False
    session_diversity: bool = False
    local_listwise: bool = False
    chrono_order: bool = False
    context_budget: int = 1800
    hook_token_budget: int = 1250
    observer_v2: bool = False
    reflector_consolidate: bool = False
    query_planner: bool = False
    dual_granularity: bool = False
    observer_consolidate: bool = False
    listwise_pool: int = 30
    listwise_timeout_sec: float = 8.0
    observer_compact: bool = False
    local_preset: str = ""
    elastic_l3: bool = False
    session_neighbors: bool = False
    derived_backseed: bool = False
    local_hybrid_tail_backfill: bool = False
    api_tokens: str | None = field(default=None, repr=False)
    api_tokens_file: Path | str | None = field(default=None, repr=False)
    metrics_public: bool = False
    pg_pool_min: int = 1
    pg_pool_max: int = 8
    pg_pool_timeout: float = 10.0
    pgvector_dim: int = 0
    max_body_bytes: int = 2_097_152
    rate_limit_rpm: int = 0
    max_concurrent_requests: int = 0
    cors_origins: tuple[str, ...] = ()
    token_registry: TokenRegistry = field(init=False, compare=False, repr=False)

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
        if self.mode == "local":
            for name in ("pg_pool_min", "pg_pool_max", "pg_pool_timeout", "pgvector_dim"):
                object.__setattr__(self, name, getattr(type(self), name))
        for key, value, low, high in (
            ("PG_POOL_MIN", self.pg_pool_min, 0, 64),
            ("PG_POOL_MAX", self.pg_pool_max, 1, 128),
            ("MAX_BODY_BYTES", self.max_body_bytes, 65_536, 67_108_864),
            ("RATE_LIMIT_RPM", self.rate_limit_rpm, 0, 100_000),
            ("MAX_CONCURRENT_REQUESTS", self.max_concurrent_requests, 0, 1_000),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"MEMWEAVE_{key} must be an integer in {low}..{high}")
        if self.pg_pool_max < self.pg_pool_min:
            raise ValueError("MEMWEAVE_PG_POOL_MAX must be at least MEMWEAVE_PG_POOL_MIN")
        if type(self.pg_pool_timeout) not in (int, float) or not 0 < self.pg_pool_timeout <= 120:
            raise ValueError("MEMWEAVE_PG_POOL_TIMEOUT must be in (0, 120]")
        if type(self.pgvector_dim) is not int or not 0 <= self.pgvector_dim <= 2000:
            raise ValueError("MEMWEAVE_PGVECTOR_DIM must be 0 or 1..2000 (pgvector vector HNSW limit is 2000)")
        if type(self.cors_origins) is not tuple:
            raise ValueError("MEMWEAVE_CORS_ORIGINS requires exact http(s)://host[:port] origins")
        if self.cors_origins:
            from .api.http_security import valid_origin

            if not all(map(valid_origin, self.cors_origins)):
                raise ValueError("MEMWEAVE_CORS_ORIGINS requires exact http(s)://host[:port] origins")
        if type(self.metrics_public) is not bool:
            raise ValueError("MEMWEAVE_METRICS_PUBLIC must be true or false")
        object.__setattr__(self, "token_registry", TokenRegistry(self.api_key, self.api_tokens, self.api_tokens_file))
        for key, value in (("CONTEXT_BUDGET", self.context_budget), ("HOOK_TOKEN_BUDGET", self.hook_token_budget)):
            if type(value) is not int or not 200 <= value <= 8000:
                raise ValueError(f"MEMWEAVE_{key} must be an integer in 200..8000")
        if self.mode not in {"fake", "openai", "local"}:
            raise ValueError("MEMWEAVE_MODE must be fake, openai or local")
        if not 0 < self.output_tokens < self.max_tokens or not 1 <= self.recent_turns <= 200:
            raise ValueError("Invalid output, context window or recent-turn budget")
        if self.local_preset and (self.mode != "local" or self.local_preset not in _LOCAL_PRESETS):
            raise ValueError("MEMWEAVE_LOCAL_PRESET requires local mode and a known preset name")
        if self.local_preset in _OFFLINE_PRESETS:
            object.__setattr__(self, "chat", Provider())
        if self.local_hybrid_tail_backfill and not (
            self.local_preset == "local-hybrid" and self.local_embed and self.local_embed_offline
            and self.local_embed_model == "intfloat/multilingual-e5-small"
            and self.local_calibrated and self.local_fusion_v2 and not self.local_rerank
            and not (self.dual_granularity or self.local_listwise or self.adaptive_hop or self.query_planner)
        ):
            object.__setattr__(self, "local_hybrid_tail_backfill", False)
        if self.mode == "local":
            # Also applies to direct construction and dataclasses.replace().
            object.__setattr__(self, "auto_consolidate", False)
            object.__setattr__(self, "enable_semantic_conflict_check", False)
            object.__setattr__(self, "postgres_dsn", "")
            if self.local_embed or self.vector_backend == "sqlite_vec":
                object.__setattr__(self, "local_embed", True)
                object.__setattr__(self, "vector_backend", "sqlite_vec")
                if (self.local_rerank or self.local_fusion_v2) and not self.local_preset:
                    object.__setattr__(self, "local_calibrated", True)
                if self.local_calibrated and self.local_embed_model not in {"intfloat/multilingual-e5-small", "BAAI/bge-m3"}:
                    raise ValueError("Local calibration requires intfloat/multilingual-e5-small or BAAI/bge-m3")
            else:
                object.__setattr__(self, "vector_backend", "none")
            object.__setattr__(self, "qdrant_url", "")
            object.__setattr__(self, "qdrant_api_key", "")
            if self.local_listwise:
                e5 = self.local_embed_model == "intfloat/multilingual-e5-small" and self.local_fusion_v2
                bge = self.local_embed_model == "BAAI/bge-m3" and self.local_calibrated
                if not self.local_embed or not (e5 or bge) or self.adaptive_hop or self.local_rerank:
                    raise ValueError("Local Listwise needs E5 fusion v2 or calibrated BGE-M3 without reranking or adaptive hop")
                if not 1 <= self.listwise_pool <= 30 or not 0 < self.listwise_timeout_sec <= 60:
                    raise ValueError("Invalid Listwise pool size or timeout")
        elif self.vector_backend == "sqlite_vec":
            if self.postgres_dsn:
                raise ValueError("sqlite_vec requires SQLite storage. Remove MEMWEAVE_POSTGRES_DSN.")
        elif self.vector_backend not in {"qdrant", "pgvector", "memory"} or (self.vector_backend == "pgvector" and not self.postgres_dsn):
            raise ValueError("MEMWEAVE_VECTOR_BACKEND must be qdrant, memory, sqlite_vec or pgvector. pgvector requires MEMWEAVE_POSTGRES_DSN")
        if (self.vector_backend == "qdrant" and not self.postgres_dsn and not self.qdrant_url
                and self.sqlite_path.resolve().is_relative_to(self.qdrant_path.resolve())):
            raise ValueError("SQLite must be outside the rebuildable Qdrant directory")
        if not 1 <= self.batch_max_turns <= 50 or not 0 < self.batch_idle_seconds <= 3600:
            raise ValueError("Invalid consolidation batch size or idle interval")
        if not 1 <= self.retrieval_limit <= 30:
            raise ValueError("MEMWEAVE_RETRIEVAL_LIMIT must be between 1 and 30")
        if not 1 <= self.readonly_max_tool_rounds <= 7:
            raise ValueError("MEMWEAVE_READONLY_MAX_TOOL_ROUNDS must be between 1 and 7")
        if self.mode != "local" and any((self.rerank.base_url, self.rerank.api_key, self.rerank.model)):
            self.rerank.require("RERANK")

    @classmethod
    def from_env(cls, path: Path = Path(".env")) -> "Settings":
        return cls.from_mapping({**dotenv_values(path), **os.environ})

    @classmethod
    def from_mapping(cls, values) -> "Settings":
        """Parse a single snapshot shared by the server and read-only diagnostics."""
        env = expand_local_preset(values)
        preset = env.get("MEMWEAVE_LOCAL_PRESET") or ""
        if env.get("MEMWEAVE_MODE") == "local":
            # Leftover provider settings must neither be validated nor activate services.
            allow_chat = any(str(env.get(key, "")).strip().lower() in {"true", "1"}
                             for key in ("MEMWEAVE_ADAPTIVE_HOP", "MEMWEAVE_LOCAL_LISTWISE", "MEMWEAVE_OBSERVER_CONSOLIDATE",
                                         "MEMWEAVE_REFLECTOR_CONSOLIDATE", "MEMWEAVE_QUERY_PLANNER", "MEMWEAVE_OBSERVER_V2",
                                         "MEMWEAVE_OBSERVER_COMPACT"))
            unused = ("CONSOLIDATION_", "EMBEDDING_", "RERANK_", "QDRANT_",
                      "MEMWEAVE_POSTGRES_", "MEMWEAVE_PG_", "MEMWEAVE_PGVECTOR_",
                      "MEMWEAVE_QDRANT_", "MEMWEAVE_BATCH_")
            if preset:
                allow_chat = preset not in _OFFLINE_PRESETS
            if not allow_chat:
                unused += ("CHAT_",)
            env = {k: v for k, v in env.items() if not k.startswith(unused) and k not in {
                "MEMWEAVE_AUTO_CONSOLIDATE", "MEMWEAVE_WEAK_RERANK_QE_THRESHOLD",
                "MEMWEAVE_ENABLE_QUERY_EXPANSION", "MEMWEAVE_ENABLE_WEAK_RERANK_QE",
                "MEMWEAVE_ENABLE_SUFFICIENCY_VERIFIER", "MEMWEAVE_ENABLE_SEMANTIC_CONFLICT_CHECK",
            }}

        def lookup(key: str, default: str = "") -> str:
            return env.get(key) or default

        def route(prefix: str) -> Provider:
            return Provider(*(lookup(f"{prefix}_{key}") for key in ("BASE_URL", "API_KEY", "MODEL", "THINKING")))

        def flag(key: str, default: str) -> bool:
            value = lookup(key, default).strip().lower()
            if value not in {"true", "false", "1", "0"}:
                raise ValueError(f"{key} must be true or false")
            return value in {"true", "1"}

        def integer(key, default):
            raw = env.get("MEMWEAVE_" + key, str(default))
            if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
                hint = " (pgvector vector HNSW limit is 2000)" if key == "PGVECTOR_DIM" else ""
                raise ValueError(f"MEMWEAVE_{key} requires a decimal integer{hint}")
            return int(raw)

        try:
            pool_timeout = float(env.get("MEMWEAVE_PG_POOL_TIMEOUT", "10.0"))
        except (TypeError, ValueError):
            raise ValueError("MEMWEAVE_PG_POOL_TIMEOUT must be in (0, 120]") from None
        origins = lookup("MEMWEAVE_CORS_ORIGINS")
        local = env.get("MEMWEAVE_MODE") == "local"
        hybrid = local and (flag("MEMWEAVE_LOCAL_EMBED", "false") or lookup("MEMWEAVE_VECTOR_BACKEND") == "sqlite_vec")
        rerank_local = hybrid and flag("MEMWEAVE_LOCAL_RERANK", "false")
        listwise = local and flag("MEMWEAVE_LOCAL_LISTWISE", "false")
        return cls(
            local_preset=preset,
            local_hybrid_tail_backfill=(preset == "local-hybrid"
                                        and flag("MEMWEAVE_LOCAL_HYBRID_TAIL_BACKFILL", "false")),
            evidence_window=local and flag("MEMWEAVE_EVIDENCE_WINDOW", "false"),
            mcp_pair_protect=local and flag("MEMWEAVE_MCP_PAIR_PROTECT", "false"),
            session_diversity=local and flag("MEMWEAVE_SESSION_DIVERSITY", "false"),
            local_listwise=listwise,
            elastic_l3=local and flag("MEMWEAVE_ELASTIC_L3", "false"),
            session_neighbors=local and flag("MEMWEAVE_SESSION_NEIGHBORS", "false"),
            derived_backseed=local and flag("MEMWEAVE_DERIVED_BACKSEED", "false"),
            context_budget=int(lookup("MEMWEAVE_CONTEXT_BUDGET", "1800")),
            hook_token_budget=int(lookup("MEMWEAVE_HOOK_TOKEN_BUDGET", "1250")),
            observer_compact=flag("MEMWEAVE_OBSERVER_COMPACT", "false"),
            observer_v2=flag("MEMWEAVE_OBSERVER_V2", "false"),
            reflector_consolidate=flag("MEMWEAVE_REFLECTOR_CONSOLIDATE", "false"),
            query_planner=flag("MEMWEAVE_QUERY_PLANNER", "false"),
            observer_consolidate=flag("MEMWEAVE_OBSERVER_CONSOLIDATE", "false"),
            dual_granularity=flag("MEMWEAVE_DUAL_GRANULARITY", "false"),
            chrono_order=local and flag("MEMWEAVE_CHRONO_ORDER", "false"),
            listwise_pool=int(lookup("MEMWEAVE_LISTWISE_POOL", "30")) if listwise else 30,
            listwise_timeout_sec=float(lookup("MEMWEAVE_LISTWISE_TIMEOUT_SEC", "8")) if listwise else 8.0,
            mode=lookup("MEMWEAVE_MODE", "fake"),
            mcp_paired_render=local and flag("MEMWEAVE_MCP_PAIRED_RENDER", "false"),
            adaptive_hop=local and flag("MEMWEAVE_ADAPTIVE_HOP", "false"),
            local_fusion_v2=local and flag("MEMWEAVE_LOCAL_FUSION_V2", "false"),
            evidence_dates=local and flag("MEMWEAVE_EVIDENCE_DATES", "false"),
            query_head_tail=local and flag("MEMWEAVE_QUERY_HEAD_TAIL", "false"),
            local_embed=hybrid,
            local_embed_model=lookup("MEMWEAVE_LOCAL_EMBED_MODEL", "intfloat/multilingual-e5-small"),
            local_embed_cache_dir=Path(lookup("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", "~/.cache/memweave")),
            local_embed_offline=flag("MEMWEAVE_LOCAL_EMBED_OFFLINE", "true") if hybrid else True,
            local_embed_threads=int(lookup("MEMWEAVE_LOCAL_EMBED_THREADS", "2")) if hybrid else 2,
            local_embed_strict=hybrid and flag("MEMWEAVE_LOCAL_EMBED_STRICT", "false"),
            local_calibrated=hybrid and flag("MEMWEAVE_LOCAL_CALIBRATED", "false"),
            local_rerank=rerank_local,
            local_rerank_model=lookup("MEMWEAVE_LOCAL_RERANK_MODEL", cls.local_rerank_model),
            local_rerank_cache_dir=Path(lookup("MEMWEAVE_LOCAL_RERANK_CACHE_DIR", "~/.cache/memweave")),
            local_rerank_offline=flag("MEMWEAVE_LOCAL_RERANK_OFFLINE", "true") if rerank_local else True,
            profile=lookup("MEMWEAVE_PROFILE", "general"),
            profile_path=Path(profile_path) if (profile_path := lookup("MEMWEAVE_PROFILE_PATH")) else None,
            sqlite_path=Path(lookup("MEMWEAVE_SQLITE_PATH", "data/memweave.db")),
            qdrant_path=Path(lookup("QDRANT_PATH", lookup("MEMWEAVE_QDRANT_PATH", "data/qdrant"))),
            qdrant_url=lookup("QDRANT_URL"),
            qdrant_api_key=lookup("QDRANT_API_KEY"),
            qdrant_collection=lookup("QDRANT_COLLECTION", "memweave_memories"),
            postgres_dsn=lookup("MEMWEAVE_POSTGRES_DSN"),
            postgres_schema=lookup("MEMWEAVE_POSTGRES_SCHEMA", "public"),
            pg_pool_min=integer("PG_POOL_MIN", 1),
            pg_pool_max=integer("PG_POOL_MAX", 8),
            pg_pool_timeout=pool_timeout,
            pgvector_dim=integer("PGVECTOR_DIM", 0),
            max_body_bytes=integer("MAX_BODY_BYTES", 2_097_152),
            rate_limit_rpm=integer("RATE_LIMIT_RPM", 0),
            max_concurrent_requests=integer("MAX_CONCURRENT_REQUESTS", 0),
            cors_origins=tuple(item.strip(" ") for item in origins.split(",")) if origins else (),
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
            enable_event_retrieval=flag("MEMWEAVE_ENABLE_EVENT_RETRIEVAL", "true"),
            enable_sufficiency_verifier=flag("MEMWEAVE_ENABLE_SUFFICIENCY_VERIFIER", "false"),
            enable_semantic_conflict_check=flag("MEMWEAVE_ENABLE_SEMANTIC_CONFLICT_CHECK", "false"),
            enable_confident_direct_answer=flag("MEMWEAVE_CONFIDENT_DIRECT_ANSWER", "true"),
            readonly_max_tool_rounds=int(lookup("MEMWEAVE_READONLY_MAX_TOOL_ROUNDS", "1")),
            api_key=lookup("MEMWEAVE_API_KEY"),
            api_tokens=lookup("MEMWEAVE_API_TOKENS") if "MEMWEAVE_API_TOKENS" in env else None,
            api_tokens_file=lookup("MEMWEAVE_API_TOKENS_FILE") if "MEMWEAVE_API_TOKENS_FILE" in env else None,
            metrics_public=flag("MEMWEAVE_METRICS_PUBLIC", "false"),
            allowed_tenants=tuple(tenant for part in lookup("MEMWEAVE_ALLOWED_TENANTS").split(",") if (tenant := part.strip())),
            default_tenant_id=lookup("MEMWEAVE_DEFAULT_TENANT_ID").strip(),
            default_user_id=lookup("MEMWEAVE_DEFAULT_USER_ID").strip(),
            default_project_id=lookup("MEMWEAVE_DEFAULT_PROJECT_ID").strip(),
            default_task_id=lookup("MEMWEAVE_DEFAULT_TASK_ID").strip(),
            default_session_id=lookup("MEMWEAVE_DEFAULT_SESSION_ID").strip(),
            default_agent_id=lookup("MEMWEAVE_DEFAULT_AGENT_ID").strip(),
        )
