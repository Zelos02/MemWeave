"""REST, SSE and Studio composition root."""

import asyncio
import importlib.util
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI

from memweave import __version__
from memweave.agent.chat import TOOLS, ChatAgent
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.clarification import ClarificationEngine, SemanticConflictCritic
from memweave.core.compactor import Compactor, FakeCompactor
from memweave.core.local_memory import LocalMemory
from memweave.core.memory import MemoryService
from memweave.core.query_expansion import QueryExpander
from memweave.core.sufficiency import SufficiencyVerifier
from memweave.llm import (
    ConsolidationModel, Embedding, FakeConsolidator, FakeEmbedding, FakeLLM, LLM,
    OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics, Reranker, json_text,
)
from memweave.observability import Metrics, RepositoryLifecycle
from memweave.profiles import ProfileCatalog
from memweave.storage.base import StorageRepository, VectorStore
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker

from .app_access import APIAccess, _LOCAL_UNAVAILABLE as _LOCAL_UNAVAILABLE, _allows_tenant as _allows_tenant
from .app_access import require_tenant as require_tenant, valid_mcp_origin as valid_mcp_origin
from .app_routes import register_daemon_routes, register_public_routes
from .app_schemas import (
    _VERIFIED_BENCHMARKS as _VERIFIED_BENCHMARKS, ChatRequest as ChatRequest, CompareRequest as CompareRequest,
    ConsolidationRequest as ConsolidationRequest, ContextRelationsRequest as ContextRelationsRequest,
    DemoRequest as DemoRequest, HistoryQuery as HistoryQuery, MemoryRequest as MemoryRequest,
    SearchRequest as SearchRequest, StateRequest as StateRequest, TaskPathScope as TaskPathScope,
    TurnsQuery as TurnsQuery, explicit_write as explicit_write, request_profile as request_profile, task_scope as task_scope,
)
from .http_security import SecurityMiddleware
from .mcp_protocol import MCPHandler, error_frame as error_frame
from .mcp_schemas import MAX_FRAME as MAX_FRAME, ContextRelationsArguments as ContextRelationsArguments
from .mcp_tools import MemoryTools

WEB = Path(__file__).resolve().parents[1] / "web"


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

    register_daemon_routes(app, settings, self_bounded_routes)
    register_public_routes(app, WEB)
    return app


app = create_app()
