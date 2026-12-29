"""Stdio and HTTP proxy transports, including project-bound MCP sessions."""

import asyncio
import json
import logging
import os
import sys
from typing import BinaryIO

import httpx

from memweave.llm import json_text
from memweave.schemas import RepoState, Scope

from . import mcp_resources as resources
from .mcp_protocol import MCPHandler, decode_frame, error_frame, write_frame
from .mcp_schemas import MAX_FRAME, MAX_PENDING, MCP_META, MODERN_VERSION, RPCError, _READ_METHODS
from .mcp_tools import MemoryTools

logger = logging.getLogger("memweave.api.mcp_server")


class MCPStdio:
    def __init__(self, tools: MemoryTools, version: str):
        self.handler = MCPHandler(tools, version)
        self.legacy_version: str | None = None
        self.legacy_initialized = False

    async def dispatch(self, method: str, params: dict) -> dict:
        result, _ = await self.handler.dispatch(
            method, params, legacy_version=self.legacy_version if self.legacy_initialized else None,
            already_initialized=self.legacy_version is not None,
        )
        if method == "initialize":
            self.legacy_version = result["protocolVersion"]
        return result

    async def serve(self, source: BinaryIO, output: BinaryIO) -> None:
        pending: dict[str | int, asyncio.Task[None]] = {}

        async def respond(request_id, method, params):
            try:
                result = await self.dispatch(method, params)
                frame = {"jsonrpc": "2.0", "id": request_id, "result": result}
            except RPCError as exc:
                frame = error_frame(request_id, exc.code, exc.message, exc.data)
            except Exception:
                logger.exception("MCP request failed")
                frame = error_frame(request_id, -32603, "Internal server error.")
            write_frame(output, frame)

        try:
            while line := await asyncio.to_thread(source.readline, MAX_FRAME + 1):
                if len(line) > MAX_FRAME:
                    write_frame(output, error_frame(None, -32700, "Request exceeds the stdio frame limit."))
                    break
                try:
                    request_id, method, params = decode_frame(line)
                except RPCError as exc:
                    write_frame(output, error_frame(None, exc.code, exc.message, exc.data))
                    continue
                if not isinstance(params, dict):
                    if request_id is not None:
                        write_frame(output, error_frame(request_id, -32602, "Params must be an object."))
                    continue
                if request_id is None:
                    if method == "notifications/initialized" and self.legacy_version:
                        self.legacy_initialized = True
                    elif method == "notifications/cancelled":
                        cancelled_id = params.get("requestId")
                        if type(cancelled_id) in {str, int} and cancelled_id in pending:
                            pending[cancelled_id].cancel()
                    continue
                if request_id in pending:
                    write_frame(output, error_frame(request_id, -32600, "Duplicate in-flight request ID."))
                elif method in {"tools/call", "resources/read"}:
                    if len(pending) >= MAX_PENDING:
                        write_frame(output, error_frame(request_id, -32603, "Too many in-flight tool calls."))
                        continue
                    task = asyncio.create_task(respond(request_id, method, params))
                    pending[request_id] = task
                    task.add_done_callback(lambda finished, key=request_id: pending.pop(key, None))
                else:
                    await respond(request_id, method, params)
        finally:
            tasks = list(pending.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class MCPHttpProxy:
    """Lightweight lock-free stdio-to-HTTP bridge for a persistent MemWeave server."""

    def __init__(
        self, server_url: str, *, api_key: str = "", timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ):
        base = server_url.rstrip("/")
        self.endpoint = base if base.endswith("/mcp") else f"{base}/mcp"
        self.api_key = api_key.strip()
        self.timeout = timeout
        self._injected_client = client
        self.protocol_version: str | None = None

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    async def forward(self, raw: bytes, client: httpx.AsyncClient) -> dict | None:
        request_id, method, params = decode_frame(raw)
        headers = self._headers()
        meta = params.get("_meta") if isinstance(params, dict) else None
        if isinstance(meta, dict) and meta.get(f"{MCP_META}protocolVersion") == MODERN_VERSION:
            headers["MCP-Protocol-Version"] = MODERN_VERSION
        try:
            response = await client.post(self.endpoint, content=raw, headers=headers)
        except httpx.HTTPError as exc:
            if request_id is None:
                return None
            return error_frame(
                request_id, -32000,
                f"MemWeave server unreachable at {self.endpoint}. Start it with 'memweave' or 'docker compose up -d'.",
                {"detail": str(exc)},
            )
        if request_id is None or response.status_code == 202 or not response.content.strip():
            return None
        try:
            payload = response.json()
        except ValueError:
            return error_frame(
                request_id, -32000,
                f"Unexpected non-JSON response ({response.status_code}) from {self.endpoint}.",
            )
        if method == "initialize" and isinstance(payload, dict):
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(version := result.get("protocolVersion"), str):
                self.protocol_version = version
        return payload

    async def serve(self, source: BinaryIO, output: BinaryIO) -> None:
        owns_client = self._injected_client is None
        client = self._injected_client or httpx.AsyncClient(timeout=self.timeout)
        try:
            while line := await asyncio.to_thread(source.readline, MAX_FRAME + 1):
                if len(line) > MAX_FRAME:
                    write_frame(output, error_frame(None, -32700, "Request exceeds the stdio frame limit."))
                    break
                if not line.strip():
                    continue
                try:
                    frame = await self.forward(line, client)
                except RPCError as exc:
                    write_frame(output, error_frame(None, exc.code, exc.message, exc.data))
                    continue
                if frame is not None:
                    write_frame(output, frame)
        finally:
            if owns_client:
                await client.aclose()


async def run_stdio() -> None:
    server_url = os.environ.get("MEMWEAVE_SERVER_URL", "").strip()
    if server_url:
        from dotenv import dotenv_values

        mode = os.environ.get("MEMWEAVE_MODE") or dotenv_values(".env").get("MEMWEAVE_MODE")
        api_key = os.environ.get("MEMWEAVE_API_KEY", "")
        if mode == "local":
            url = httpx.URL(server_url)
            if url.scheme not in {"http", "https"} or url.host not in {"127.0.0.1", "::1"}:
                raise ValueError("Local mode requires a numeric loopback MEMWEAVE_SERVER_URL")
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                await MCPHttpProxy(server_url, api_key=api_key, client=client).serve(sys.stdin.buffer, sys.stdout.buffer)
        else:
            await MCPHttpProxy(server_url, api_key=api_key).serve(sys.stdin.buffer, sys.stdout.buffer)
        return

    from .app import create_app

    app = create_app(start_worker=False)
    async with app.router.lifespan_context(app):
        server = MCPStdio(MemoryTools(
            app.state.memory, app.state.mcp.memory_tools.count, app.state.profiles, app.state.config.allowed_tenants,
            default_scope=app.state.config.default_scope_values,
            clarification_engine=app.state.clarification_engine,
            enable_semantic_conflict_check=app.state.config.enable_semantic_conflict_check,
        ), app.version)
        await server.serve(sys.stdin.buffer, sys.stdout.buffer)


async def run_project(args):
    """Bind both stdio transports to the same project and client identity."""
    from memweave.cli_decisions import project_state
    from memweave import project_modes
    from memweave.project_runtime import (
        discover_running_service, local_path, project_database, project_scope, runtime_directory,
    )
    from .app import create_app

    values = project_modes.environment(args.mode, args.preset)
    root = local_path(args.project or ".")
    if not root.is_dir():
        raise ValueError("Project missing")
    mode = args.mode
    path = local_path(args.db_path) if args.db_path else project_database(root, mode)
    if path.name.lower().startswith(".env"):
        raise ValueError("Invalid database")
    scope = Scope.model_validate(project_scope(root, agent_id=args.agent_id)).model_dump()
    config = project_modes.settings({
        **values, "MEMWEAVE_SQLITE_PATH": str(path),
        "QDRANT_PATH": str(runtime_directory(root) / mode / "vectors"),
        "MEMWEAVE_ALLOWED_TENANTS": scope["tenant_id"],
    })
    service = None if args.db_path else await asyncio.to_thread(discover_running_service, root, None)

    async def prepare(method, params, legacy_version):
        if not isinstance(params, dict):
            return params, None
        if method in _READ_METHODS:
            MCPHandler._modern(method, params, legacy_version)
        if method == "resources/read":
            resource = resources.parse_resource_uri(params.get("uri"), scope, project_bound=True)
            meta = params.get("_meta", {})
            if resource.route in {"decisions/stale", "project/overview"} and resources.REPO_KEY not in meta:
                state = await asyncio.to_thread(project_state, root, path, scope)
                if state:
                    meta = {**meta, resources.REPO_KEY: state}
            resources.repo_state(meta)
            return {**params, "uri": resource.uri, "_meta": meta}, resource
        if method != "tools/call":
            return params, None
        supplied = params.get("arguments", {})
        if not isinstance(supplied, dict):
            raise RPCError(-32602, "Tool arguments must be an object.")
        if any(k != "session_id" and k in supplied and supplied[k] != v for k, v in scope.items()):
            raise RPCError(-32602, "Project scope or client identity mismatch.")
        arguments = {**scope, **supplied}
        if (params.get("name") in ("memweave_recall_context", "memweave_search_memory", "memweave_search_turns")
                and not RepoState.model_fields.keys() & arguments.keys()):
            arguments.update(await asyncio.to_thread(project_state, root, path, arguments))
        return {**params, "arguments": arguments}, None

    def decorate(method, result):
        if method == "server/discover":
            result.update(ttlMs=0, cacheScope="private")
        if method == "tools/list":
            for tool in result.get("tools", []):
                properties = tool["inputSchema"]["properties"]
                for field, value in scope.items():
                    if field in properties:
                        properties[field]["default"] = value
        return result

    if service:
        if not await asyncio.to_thread(project_modes.compatible, service, config):
            raise ValueError("Incompatible project daemon")

        class ProjectProxy(MCPHttpProxy):
            initialized = False

            async def forward(self, raw, client):
                request_id, method, params = decode_frame(raw)
                if method == "notifications/initialized" and request_id is None and self.protocol_version:
                    self.initialized = True
                if method in _READ_METHODS and request_id is None:
                    return None
                try:
                    scoped, resource = await prepare(method, params, self.protocol_version if self.initialized else None)
                    if resource:
                        scoped["uri"] = resource.scoped_uri()
                except RPCError as exc:
                    return error_frame(request_id, exc.code, exc.message, exc.data)
                if scoped is not params:
                    raw = json_text({**json.loads(raw), "params": scoped}).encode()
                response = await super().forward(raw, client)
                if response and isinstance(response.get("result"), dict):
                    if resource:
                        response["result"]["contents"][0]["uri"] = resource.uri
                    decorate(method, response["result"])
                return response

        async with httpx.AsyncClient(timeout=30, trust_env=False, follow_redirects=False) as client:
            proxy = ProjectProxy(service.base_url, api_key=service.api_key, client=client)
            await proxy.serve(sys.stdin.buffer, sys.stdout.buffer)
        return

    class ProjectStdio(MCPStdio):
        async def dispatch(self, method, params):
            scoped, _ = await prepare(method, params, self.legacy_version if self.legacy_initialized else None)
            result = await super().dispatch(method, scoped)
            return decorate(method, result)

    app = create_app(config, start_worker=False)
    async with app.router.lifespan_context(app):
        tools = MemoryTools(app.state.memory, app.state.mcp.memory_tools.count, app.state.profiles,
                            config.allowed_tenants, default_scope=scope,
                            clarification_engine=app.state.clarification_engine)
        await ProjectStdio(tools, app.version).serve(sys.stdin.buffer, sys.stdout.buffer)
