"""Register project daemon writes and the public HTTP surface."""

import asyncio
import json
import logging
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from memweave.agent.chat import state_change
from memweave.config import Settings
from memweave.llm import json_text
from memweave.observability import probe_database
from memweave.schemas import ChatStrategy, Scope
from memweave.storage.base import StorageRepository

from .app_access import require_tenant
from .app_schemas import (
    _VERIFIED_BENCHMARKS, ChatRequest, CompareRequest, ConsolidationRequest, ContextRelationsRequest,
    DemoRequest, HistoryQuery, MemoryRequest, SearchRequest, StateRequest, TurnsQuery, explicit_write,
    request_profile, task_scope,
)
from .demo import DemoScenario, run_demo
from .mcp_protocol import error_frame
from .mcp_schemas import MAX_FRAME, ContextRelationsArguments
from .provenance import describe

logger = logging.getLogger("memweave.api.app")


def register_daemon_routes(app: FastAPI, settings: Settings | None, self_bounded_routes: set[str]) -> None:
    """Record each mounted endpoint that enforces its own request body limit."""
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


def register_public_routes(app: FastAPI, web_dir: Path) -> None:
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
        return FileResponse(web_dir / "index.html")

    app.mount("/studio", StaticFiles(directory=web_dir, html=True), name="studio")
