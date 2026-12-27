"""REST, SSE and Studio composition root."""

import asyncio
import importlib.util
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, JsonValue, model_validator
from starlette.types import ASGIApp, Receive, Scope as ASGIScope, Send

from memweave import __version__
from memweave.agent.chat import TOOLS, ChatAgent, state_change
from memweave.core.clarification import ClarificationEngine, SemanticConflictCritic
from memweave.core.query_expansion import QueryExpander
from memweave.core.sufficiency import SufficiencyVerifier
from memweave.auth import required_role
from memweave.config import Settings
from memweave.observability import Metrics, RepositoryLifecycle, probe_database
from memweave.core.budget import TokenCounter
from memweave.core.compactor import Compactor, FakeCompactor
from memweave.core.local_memory import LocalMemory
from memweave.core.memory import MemoryService
from memweave.llm import (
    ConsolidationModel, Embedding, FakeConsolidator, FakeEmbedding, FakeLLM, LLM,
    OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics, Reranker, json_text,
)
from memweave.profiles import Profile, ProfileCatalog, ProfileId
from memweave.schemas import ChatStrategy, Identifier, MemoryWrite, QueryMode, RepoState, Scope
from memweave.storage.base import StorageRepository, VectorStore, validate_snapshot
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker

from .demo import DemoScenario, run_demo
from .http_security import SecurityMiddleware, valid_origin
from .provenance import describe
from .mcp_server import ContextRelationsArguments, MAX_FRAME, MCPHandler, MemoryTools, error_frame

logger = logging.getLogger(__name__)
WEB = Path(__file__).resolve().parents[1] / "web"


def valid_mcp_origin(request: Request, api_key_required: bool, cors_origins=()) -> bool:
    origins = request.headers.getlist("origin")
    if not origins:
        return True
    if len(origins) != 1 or not valid_origin(origins[0]):
        return False
    if api_key_required and origins[0] in cors_origins:
        return True
    try:
        site = urlsplit(origins[0])
        target = urlsplit(str(request.url))
        if (site.scheme not in {"http", "https"} or not site.hostname or site.username is not None
                or site.path or site.query or site.fragment or site.scheme != target.scheme
                or site.hostname != target.hostname):
            return False
        default_port = 443 if site.scheme == "https" else 80
        if (site.port or default_port) != (target.port or default_port):
            return False
        return api_key_required or site.hostname == "localhost" or ip_address(site.hostname).is_loopback
    except ValueError:
        return False


_LOCAL_UNAVAILABLE = {
    "/v1/chat", "/api/v1/chat", "/api/v1/chat/stream", "/api/v1/context/compare",
    "/api/v1/admin/compact", "/api/v1/admin/consolidate", "/api/v1/admin/consolidation-status",
    "/api/v1/admin/rebuild-vector-index", "/api/v1/admin/demo",
}


class APIAccess:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        state = request.app.state
        started = monotonic()
        status = 500

        async def observe(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            path = scope["path"]
            mount = scope.get("root_path", "").rstrip("/")
            if mount and path.startswith(mount + "/"):
                path = path[len(mount):]
            await state.security(self.app, request, path.rstrip("/"), receive, observe, self._check)
        finally:
            route = getattr(scope.get("route"), "path", None)
            state.metrics.request(scope["method"], route, status, monotonic() - started)

    @staticmethod
    def _check(request, path, config):
        is_mcp = path == "/mcp"
        local_unavailable = path in _LOCAL_UNAVAILABLE and config.mode == "local"
        if path == "/api/v1/admin/rebuild-vector-index" and config.local_embed:
            local_unavailable = False
        protected = (is_mcp or (path + "/").startswith("/api/v1/") or local_unavailable
                     or (path == "/metrics" and not config.metrics_public))
        request.state.auth_principal = None
        if not protected:
            return None

        def deny(reason, detail, status=403):
            request.app.state.metrics.reject(reason)
            headers = {"Cache-Control": "no-store"}
            if status == 401:
                headers["WWW-Authenticate"] = "Bearer"
            return JSONResponse({"detail": detail}, status_code=status, headers=headers)

        registry = config.token_registry
        if registry.enabled:
            headers = request.headers.getlist("authorization")
            parts = headers[0].split() if len(headers) == 1 else []
            if len(parts) != 2 or parts[0].lower() != "bearer":
                return deny("missing_or_invalid_token", "Authentication required.", 401)
            principal = registry.authenticate(parts[1])
            if principal is None:
                return deny("missing_or_invalid_token", "Authentication required.", 401)
            request.state.auth_principal = principal
            if not principal.allows_role(required_role(request.method, path)):
                return deny("insufficient_role", "Insufficient role.")
            if (path + "/").startswith(("/api/v1/sync/", "/api/v1/studio/", "/api/v1/import/")):
                tenant = config.default_tenant_id.strip() or "codex"
                if not _allows_tenant(request, tenant):
                    return deny("tenant_denied", "Tenant is not authorized.")
            # These operations act on the entire authority, without a scoped body.
            if path in {"/api/v1/admin/consolidate", "/api/v1/admin/consolidation-status",
                        "/api/v1/admin/rebuild-vector-index", "/api/v1/eval/latest"} and "*" not in principal.tenants:
                return deny("tenant_denied", "Tenant is not authorized.")
        if is_mcp and not valid_mcp_origin(request, registry.enabled, config.cors_origins):
            return deny("invalid_origin", "Origin is not authorized.")
        if local_unavailable:
            return JSONResponse({"detail": {
                "code": "local_mode_unsupported", "mode": "local",
                "message": "Local mode provides offline SQLite memory only. Use MCP recall_context "
                           "or memweave_get_source_turn. Switch to openai mode for model features.",
            }}, status_code=503)
        return None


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


def _allows_tenant(request, tenant):
    tenants = request.app.state.config.allowed_tenants
    principal = request.state.auth_principal
    return (not tenants or tenant in tenants) and (principal is None or principal.allows_tenant(tenant))


def require_tenant(request: Request, scope: Scope | TaskPathScope) -> None:
    if not _allows_tenant(request, scope.tenant_id):
        request.app.state.metrics.reject("tenant_denied")
        raise HTTPException(403, "Tenant is not authorized.")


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


class _ServingSQLite(RepositoryLifecycle, SQLiteRepository):
    pass


def _monitor(app, repo, self_bounded_routes):
    app.state.repo = repo
    app.state.security = SecurityMiddleware(app.state.config, self_bounded_routes=self_bounded_routes)
    routes = (r.path for r in app.routes if hasattr(r, "path"))
    app.state.metrics = Metrics(app.state.config, routes, app.state.mcp.tools)


def create_app(
    settings: Settings | None = None, *, llm: LLM | None = None,
    embedding: Embedding | None = None, consolidation: ConsolidationModel | None = None,
    compaction: ConsolidationModel | None = None,
    start_worker: bool = True, provider_metrics: ProviderMetrics | None = None,
    allow_explicit_writes: bool | None = None,
    reranker: Reranker | None = None,
    provider_transport: httpx.AsyncBaseTransport | None = None,
    query_expansion_model: ConsolidationModel | None = None,
):
    self_bounded_routes: set[str] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = settings or Settings.from_env()
        profiles = ProfileCatalog(config.profile, config.profile_path)
        if config.mode == "local":
            if config.local_embed:
                from memweave.core.local_hybrid import HybridMemory, HybridRepository

                class ServingHybrid(RepositoryLifecycle, HybridRepository):
                    pass

                repo = ServingHybrid(config)
            else:
                repo = _ServingSQLite(config.sqlite_path)
            try:
                await asyncio.to_thread(repo.initialize)
                memory = HybridMemory(repo, config) if config.local_embed else LocalMemory(repo, config)
                counter = TokenCounter(config.token_encoding, offline_only=True)
                app.state.config = config
                app.state.profiles = profiles
                app.state.memory = memory
                app.state.clarification_engine = ClarificationEngine()
                app.state.mcp = MCPHandler(
                    MemoryTools(
                        memory, counter, profiles, config.allowed_tenants,
                        default_scope=config.default_scope_values,
                        clarification_engine=app.state.clarification_engine,
                    ),
                    app.version,
                )
                _monitor(app, repo, self_bounded_routes)
                app.state.chat = app.state.compactor = app.state.consolidation = None
                yield
            finally:
                await asyncio.to_thread(repo.close)
            return
        missing_qdrant = (
            config.vector_backend == "qdrant" and importlib.util.find_spec("qdrant_client") is None
        )
        if config.mode == "openai":
            if missing_qdrant:
                from memweave.storage.qdrant_store import MISSING_DRIVER

                raise RuntimeError(MISSING_DRIVER)
            if llm is None:
                config.chat.require("CHAT")
            if embedding is None:
                config.embedding.require("EMBEDDING")
            if consolidation is None or compaction is None:
                config.consolidation.require("CONSOLIDATION")
        async with httpx.AsyncClient(timeout=60, transport=provider_transport) as client:
            chat_model = llm or (FakeLLM() if config.mode == "fake" else OpenAIChat(client, config.chat, provider_metrics))
            vector_model = embedding or (FakeEmbedding() if config.mode == "fake" else OpenAIEmbedding(client, config.embedding, provider_metrics))
            repo: StorageRepository
            if config.postgres_dsn:
                from memweave.storage.pg_store import PostgresRepository

                class ServingPostgres(RepositoryLifecycle, PostgresRepository):
                    pass

                repo = ServingPostgres(
                    config.postgres_dsn, schema=config.postgres_schema,
                    pool_min=config.pg_pool_min, pool_max=config.pg_pool_max,
                    pool_timeout=config.pg_pool_timeout, pgvector_dim=config.pgvector_dim,
                )
            else:
                repo = _ServingSQLite(config.sqlite_path)
            try:
                await asyncio.to_thread(repo.initialize)
                vectors: VectorStore
                service_class = MemoryService
                if config.vector_backend == "pgvector":
                    from memweave.storage.pg_store import PgVectorStore

                    vectors = PgVectorStore(repo, dimension=config.pgvector_dim)
                elif config.vector_backend == "sqlite_vec":
                    from memweave.core.sqlite_vec_memory import SQLiteVecMemory, provider_index

                    vectors = await asyncio.to_thread(provider_index, config, vector_model)
                    service_class = SQLiteVecMemory
                elif config.vector_backend == "memory" or (config.mode == "fake" and missing_qdrant):
                    from memweave.storage.memory_vector_store import InMemoryVectorStore

                    vectors = InMemoryVectorStore()
                else:
                    from memweave.storage.qdrant_store import QdrantVectorStore

                    vectors = QdrantVectorStore(
                        config.qdrant_path, url=config.qdrant_url,
                        api_key=config.qdrant_api_key, collection=config.qdrant_collection,
                    )
                try:
                    ranking_model = reranker
                    if ranking_model is None and config.mode == "openai" and config.rerank.base_url:
                        ranking_model = OpenAIReranker(client, config.rerank, provider_metrics)
                    memory = service_class(repo, vectors, vector_model, ranking_model,
                                           enable_entity_graph=config.enable_entity_graph,
                                           enable_temporal_index=config.enable_temporal_index,
                                           enable_episode_index=config.enable_episode_index,
                                           enable_entity_dossiers=config.enable_entity_dossiers,
                                           enable_session_scenes=config.enable_session_scenes,
                                           enable_event_retrieval=config.enable_event_retrieval)
                    counter = (
                        TokenCounter(config.token_encoding, calibrated=True) if config.mode == "openai" else TokenCounter()
                    )
                    consolidation_model = consolidation or (
                        FakeConsolidator(counter) if config.mode == "fake"
                        else OpenAIConsolidation(client, config.consolidation, counter, provider_metrics)
                    )
                    compaction_model = compaction or (
                        FakeCompactor(counter) if config.mode == "fake"
                        else OpenAIConsolidation(client, config.consolidation, counter, provider_metrics)
                    )
                    query_expander = None
                    sufficiency_verifier = None
                    if config.mode == "openai" and (
                        config.enable_query_expansion or config.enable_weak_rerank_qe or config.enable_sufficiency_verifier
                    ):
                        expansion_model = query_expansion_model
                        if expansion_model is None and llm is None and all((config.consolidation.base_url,
                                                                           config.consolidation.api_key,
                                                                           config.consolidation.model)):
                            expansion_model = OpenAIConsolidation(client, config.consolidation, counter, provider_metrics)
                        if expansion_model is not None:
                            if config.enable_sufficiency_verifier:
                                sufficiency_verifier = SufficiencyVerifier(expansion_model)
                            if config.enable_query_expansion or config.enable_weak_rerank_qe:
                                threshold = None if config.enable_query_expansion else config.weak_rerank_qe_threshold
                                query_expander = QueryExpander(expansion_model, weak_rerank_threshold=threshold)
                    memory.context_budget, memory.hook_token_budget = config.context_budget, config.hook_token_budget
                    if config.query_planner:
                        from memweave.core.local_planner import LocalPlanner

                        memory.planner = LocalPlanner(config.chat)
                    if config.reflector_consolidate:
                        from memweave.core.local_reflector import LocalReflector

                        memory.reflector = LocalReflector(repo, config, vectors=memory.vectors, encoder=memory.embedding)
                    if config.dual_granularity:
                        memory.dual_granularity = memory.chrono_order = True
                        memory.paired_render = memory.pair_protect = True
                        memory.evidence_dates = config.evidence_dates
                    if config.observer_consolidate or config.observer_v2 or config.observer_compact:
                        from memweave.core.local_observer import LocalObserver

                        memory.observer = LocalObserver(repo, config, vectors=memory.vectors, encoder=memory.embedding)
                    compactor = Compactor(repo, compaction_model, counter, config, counter(json_text(TOOLS)))
                    clarification_engine = ClarificationEngine(SemanticConflictCritic(consolidation_model))
                    worker = ConsolidationWorker(
                        memory, consolidation_model, compactor, automatic=config.auto_consolidate,
                        batch_size=config.batch_max_turns, idle_seconds=config.batch_idle_seconds, profiles=profiles,
                    )
                    app.state.config = config
                    app.state.profiles = profiles
                    app.state.memory = memory
                    app.state.clarification_engine = clarification_engine
                    app.state.mcp = MCPHandler(
                        MemoryTools(
                            memory, counter, profiles, config.allowed_tenants,
                            default_scope=config.default_scope_values,
                            clarification_engine=clarification_engine,
                            enable_semantic_conflict_check=config.enable_semantic_conflict_check,
                        ),
                        app.version,
                    )
                    _monitor(app, repo, self_bounded_routes)
                    app.state.compactor = compactor
                    app.state.consolidation = worker
                    app.state.chat = ChatAgent(
                        memory, chat_model, config, counter, worker.notify if start_worker else None,
                        allow_explicit_writes=(
                            config.allow_explicit_writes if allow_explicit_writes is None else allow_explicit_writes
                        ),
                        default_profile=profiles.default,
                        query_expander=query_expander,
                        sufficiency_verifier=sufficiency_verifier,
                        clarification_engine=clarification_engine,
                    )
                    if start_worker:
                        await worker.start()
                    try:
                        yield
                    finally:
                        if start_worker:
                            await worker.stop()
                finally:
                    await asyncio.to_thread(vectors.close)
            finally:
                await asyncio.to_thread(repo.close)

    app = FastAPI(title="MemWeave", version=__version__, lifespan=lifespan)
    app.add_middleware(APIAccess)

    if settings and settings.mode == "local" and settings.api_key and settings.default_project_id:
        from dataclasses import replace
        from types import SimpleNamespace

        from memweave import project_modes, studio_write, sync_write

        # The daemon verifies the same offline preset as stdio, including in
        # each receive(). HTTP-only policy belongs to the enclosing service.
        transport = ("max_body_bytes", "rate_limit_rpm", "max_concurrent_requests", "cors_origins")
        defaults = {k: getattr(Settings, k) for k in transport if getattr(settings, k) != getattr(Settings, k)}
        project = replace(settings, **defaults) if defaults else settings

        def daemon_request(request: Request) -> Request:
            if project is settings:
                return request
            # Keep the original ASGI stream and authenticated scope. Never
            # swap the shared app configuration while other requests run.
            state = request.app.state
            local = SimpleNamespace(config=project, memory=state.memory, mcp=state.mcp)
            return Request(dict(request.scope, app=SimpleNamespace(state=local)), receive=request.receive)

        def bounded_post(path: str):
            def register(endpoint):
                mounted = app.post(path, include_in_schema=False)(endpoint)
                self_bounded_routes.add(path)
                return mounted
            return register

        if project_modes.offline_profile(project):
            from memweave import import_write

            @bounded_post(import_write.ROUTE)
            async def import_memories(request: Request):
                try:
                    return await import_write.receive(daemon_request(request))
                except import_write.TenantDenied:
                    request.app.state.metrics.reject("tenant_denied")
                    return JSONResponse({"detail": "Tenant is not authorized."}, status_code=403)
                except Exception as exc:
                    error = "import_unavailable"
                    if isinstance(exc, import_write.Invalid) and exc.category in ("stale_version", "index_sync_failed"):
                        error = exc.category
                    return JSONResponse({"error": error}, status_code=409)

        @bounded_post(studio_write.ROUTE)
        async def studio_decision(request: Request):
            try:
                return await studio_write.receive(daemon_request(request))
            except studio_write.Rejected as exc:
                return JSONResponse(exc.data, status_code=exc.status)
            except Exception:
                return JSONResponse({"error": "decision_unavailable"}, status_code=503)

        @bounded_post(sync_write.ROUTE)
        async def sync_decisions(request: Request):
            try:
                return await sync_write.receive(daemon_request(request))
            except Exception:
                return JSONResponse({"detail": "Decision batch unavailable"}, status_code=409)

    @app.get("/healthz")
    async def health():
        if hasattr(app.state.memory, "hybrid_status"):
            return {"status": "ok", "local_hybrid": app.state.memory.hybrid_status}
        return {"status": "ok"}

    @app.get("/readyz")
    async def readiness():
        started = monotonic()
        ok = await asyncio.to_thread(probe_database, app.state.repo)
        metrics = app.state.metrics
        metrics.ready(ok)
        body = dict(status="ready" if ok else "not_ready", backend=metrics.backend,
                    checks={"database": "ok" if ok else "error"},
                    latency_ms=round((monotonic() - started) * 1000, 2))
        hybrid = getattr(app.state.memory, "hybrid_status", None)
        if hybrid in ("ready", "lexical_until_indexed", "lexical_on_vector_error"):
            body["local_hybrid"] = hybrid
        return JSONResponse(body, status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})

    @app.get("/metrics")
    async def metrics():
        return Response(app.state.metrics.render(), headers={
            "Content-Type": "text/plain; version=0.0.4; charset=utf-8", "Cache-Control": "no-store",
        })

    @app.post("/mcp")
    async def mcp(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_FRAME:
                return JSONResponse(error_frame(None, -32600, "Request exceeds the frame limit."), status_code=413)
            body.extend(chunk)
        status, result = await request.app.state.mcp.handle_http(
            bytes(body), protocol_version=request.headers.get("mcp-protocol-version"),
            principal=request.state.auth_principal, metrics=request.app.state.metrics,
        )
        return Response(status_code=status) if result is None else JSONResponse(result, status_code=status)

    @app.get("/api/v1/profiles")
    async def available_profiles(request: Request):
        return {
            **request.app.state.profiles.public_view(),
            "semantic_conflict_default": request.app.state.config.enable_semantic_conflict_check,
        }

    @app.post("/api/v1/chat/stream")
    async def chat(body: ChatRequest, request: Request):
        require_tenant(request, body)
        if not body.message.strip():
            raise HTTPException(422, "Message is empty")
        profile = request_profile(request, body.profile_id)

        async def frames():
            scope = Scope.model_validate(body.model_dump())
            async for name, payload in request.app.state.chat.events(
                scope, body.message, body.strategy, profile=profile,
                enable_semantic_conflict_check=body.enable_semantic_check,
            ):
                yield f"event: {name}\ndata: {json_text(jsonable_encoder(payload))}\n\n"

        return StreamingResponse(
            frames(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.patch("/api/v1/tasks/{task_id}/state")
    async def write_state(task_id: str, body: StateRequest, request: Request):
        require_tenant(request, body)
        scope = task_scope(body, task_id)
        profile = request_profile(request, body.profile_id)
        try:
            change = state_change(
                body.slot_key, body.value, expected_version=body.expected_version,
                source_turn_id=body.source_turn_id, source_turn_seq=body.source_turn_seq,
                profile=profile,
            )
        except ValueError as exc:
            raise HTTPException(422, "Invalid task state value") from exc
        return await explicit_write(request.app.state.memory, scope, change, task_state=True)

    @app.post("/api/v1/memories")
    async def write_memory(body: MemoryRequest, request: Request):
        require_tenant(request, body)
        return await explicit_write(request.app.state.memory, body, body)

    @app.post("/api/v1/memories/search")
    async def search(body: SearchRequest, request: Request):
        require_tenant(request, body)
        candidates, memories = await request.app.state.memory.search(
            body, body.query, body.query_mode, body.as_of, body.slot_key, body.limit, use_rerank=True,
        )
        return await describe(request.app.state.memory.repo, body,
                              {"candidates": candidates, "memories": memories}, body, mode=body.query_mode,
                              as_of=body.as_of if body.query_mode == "as_of" else None)

    @app.post("/api/v1/context/relations")
    async def context_relations(body: ContextRelationsRequest, request: Request):
        require_tenant(request, body)
        request_profile(request, body.profile_id)
        args = ContextRelationsArguments.model_validate(body.model_dump())
        return await request.app.state.mcp.memory_tools.analyze_context_relations(args)

    @app.post("/api/v1/context/compare")
    async def compare_strategies(body: CompareRequest, request: Request):
        require_tenant(request, body)
        if not body.message.strip():
            raise HTTPException(422, "Message is empty")
        profile = request_profile(request, body.profile_id)
        scope = Scope.model_validate(body.model_dump(include=set(Scope.model_fields)))

        async def run_one(strategy: ChatStrategy) -> dict:
            done = None
            async for name, payload in request.app.state.chat.events(
                scope, body.message, strategy,
                read_only=True, persist_turn=False, profile=profile,
                enable_semantic_conflict_check=body.enable_semantic_check,
            ):
                if name == "error":
                    raise HTTPException(503, payload.get("detail", "Comparison failed"))
                if name == "done":
                    done = payload
            if done is None:
                raise HTTPException(503, "Comparison did not complete")
            tel = done["telemetry"]
            clar = tel.clarification
            items = clar.items if clar else []
            conflict_count = sum(1 for item in items if item.kind != "missing_prerequisite")
            missing_count = sum(1 for item in items if item.kind == "missing_prerequisite")
            return {
                "strategy": strategy,
                "reply": done["assistant_turn"].content,
                "prompt_tokens": tel.usage.get("prompt_tokens", 0),
                "output_tokens": tel.usage.get("output_tokens", 0),
                "total_tokens": tel.usage.get("total_tokens", 0),
                "layered_tokens": sum((tel.layers or {}).values()),
                "injected_count": len(tel.injected or []),
                "conflict_count": conflict_count,
                "missing_count": missing_count,
                "detector_tiers": list(clar.detector_tiers) if clar else [],
                "assembly_ms": round(tel.timings_ms.get("assembly", 0.0), 2),
                "ttft_ms": round(tel.timings_ms.get("ttft", 0.0), 2),
            }

        mw, rt = await asyncio.gather(run_one("memweave"), run_one("recent_truncate"))
        return {"query": body.message, "profile_id": profile.id, "memweave": mw, "recent_truncate": rt}

    @app.get("/api/v1/tasks/{task_id}/history")
    async def history(task_id: str, query: Annotated[HistoryQuery, Query()], request: Request):
        require_tenant(request, query)
        scope = task_scope(query, task_id)
        repo: StorageRepository = request.app.state.memory.repo
        audit, blocks = await asyncio.gather(
            asyncio.to_thread(repo.task_history, scope, query.slot_key),
            asyncio.to_thread(repo.get_core_blocks, scope),
        )
        return {"audit_logs": audit, "core_blocks": blocks}

    @app.get("/api/v1/turns")
    async def turns(query: Annotated[TurnsQuery, Query()], request: Request):
        require_tenant(request, query)
        repo: StorageRepository = request.app.state.memory.repo
        return {"turns": await asyncio.to_thread(repo.recent_turns, query, query.limit)}

    @app.get("/api/v1/turns/{turn_id}")
    async def source(turn_id: str, scope: Annotated[Scope, Query()], request: Request):
        require_tenant(request, scope)
        repo: StorageRepository = request.app.state.memory.repo
        turn = await asyncio.to_thread(repo.get_source_turn, scope, turn_id)
        if turn is None:
            raise HTTPException(404, "Source turn not found")
        packet = await describe(repo, scope, {"turns": [turn]}, mode="history")
        return packet["turns"][0]

    @app.get("/api/v1/sessions/summary")
    async def session_summary(scope: Annotated[Scope, Query()], request: Request):
        require_tenant(request, scope)
        repo: StorageRepository = request.app.state.memory.repo
        return {"summary": await asyncio.to_thread(repo.get_session_summary, scope)}

    @app.get("/api/v1/tool-results/{result_id}")
    async def tool_result(result_id: str, scope: Annotated[Scope, Query()], request: Request):
        require_tenant(request, scope)
        repo: StorageRepository = request.app.state.memory.repo
        result = await asyncio.to_thread(repo.get_tool_result, scope, result_id)
        if result is None:
            raise HTTPException(404, "Tool result not found")
        return result

    @app.post("/api/v1/admin/rebuild-vector-index")
    async def rebuild(request: Request):
        try:
            indexed = await request.app.state.memory.rebuild_vector_index()
        except Exception as exc:
            logger.exception("Derived index rebuild did not complete")
            raise HTTPException(503, "Vector rebuild failed") from exc
        return {"indexed": indexed}

    @app.get("/api/v1/admin/consolidation-status")
    async def consolidation_status(request: Request):
        return await request.app.state.consolidation.status()

    @app.post("/api/v1/admin/consolidate")
    async def consolidate(request: Request, body: ConsolidationRequest | None = None):
        profile = request_profile(request, body.profile_id) if body else None
        return await request.app.state.consolidation.drain(profile=profile)

    @app.post("/api/v1/admin/compact")
    async def compact(scope: Scope, request: Request):
        require_tenant(request, scope)
        try:
            return {"summary": await request.app.state.compactor.compact(scope)}
        except Exception as exc:
            logger.exception("Session compaction did not complete")
            raise HTTPException(503, "Session compaction failed") from exc

    @app.get("/api/v1/eval/latest")
    async def latest_evaluation(
        request: Request,
        report: Literal["latest", "phase3", "phase4", "track1_zh", "longmemeval40", "locomo100"] = "latest",
    ):
        if report in _VERIFIED_BENCHMARKS:
            return _VERIFIED_BENCHMARKS[report]
        config = request.app.state.config
        paths = {"phase3": config.eval_report, "phase4": config.phase4_eval_report}
        try:
            def read_report():
                if report != "latest":
                    return paths[report].read_text(encoding="utf-8")
                available = [path for path in paths.values() if path.is_file()]
                if not available:
                    raise FileNotFoundError
                return max(available, key=lambda path: path.stat().st_mtime_ns).read_text(encoding="utf-8")

            data = json.loads(await asyncio.to_thread(read_report))
            if not isinstance(data, dict) or not isinstance(data.get("summary"), dict):
                raise ValueError("Report has no metrics summary")
        except FileNotFoundError as exc:
            raise HTTPException(404, "No evaluation report for this selection") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(503, "Evaluation report is unreadable") from exc
        return data

    @app.post("/api/v1/admin/demo")
    async def demo(body: DemoRequest, request: Request):
        require_tenant(request, body)
        if request.app.state.config.mode != "fake":
            raise HTTPException(409, "The seeded demo is available in offline mode")
        scenario: DemoScenario = body.scenario or (
            body.profile_id if body.profile_id in {"campus_service", "project_collab"} else "general"
        )
        profile_id = body.profile_id or (scenario if scenario in {"campus_service", "project_collab"} else None)
        profile = request_profile(request, profile_id)
        scope = Scope.model_validate(body.model_dump(include=set(Scope.model_fields)))
        try:
            return await run_demo(
                scope, request.app.state.chat, request.app.state.consolidation,
                scenario=scenario, profile=profile,
            )
        except RuntimeError as exc:
            raise HTTPException(503, "The offline demo did not finish") from exc

    @app.get("/", include_in_schema=False)
    async def studio():
        return FileResponse(WEB / "index.html")

    app.mount("/studio", StaticFiles(directory=WEB, html=True), name="studio")
    return app


app = create_app()
