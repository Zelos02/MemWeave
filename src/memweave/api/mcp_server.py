"""Expose MemWeave tools through shared MCP dispatch for stdio and HTTP."""

import asyncio
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, Literal

from fastapi.encoders import jsonable_encoder
from pydantic import ConfigDict, Field, JsonValue, ValidationError, field_validator, model_validator

from memweave.agent.chat import state_change
from memweave.core.budget import TokenCounter, can_cite_source, memory_evidence
from memweave.core.episodes import EpisodeMatch
from memweave.core.extractor import profile_fields
from memweave.core.memory import MemoryService
from memweave.core.router import route_query
from memweave.llm import json_text
from memweave.profiles import Profile, ProfileCatalog, ProfileId
from memweave.schemas import Evidence, Identifier, Memory, MemoryWrite, MemoryWriteResult, QueryMode, Scope, Turn

logger = logging.getLogger(__name__)
MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_VERSIONS = (MODERN_VERSION, *LEGACY_VERSIONS)
MCP_META = "io.modelcontextprotocol/"
MAX_FRAME = 4 * 1024 * 1024
MAX_PENDING = 16


class ScopedArguments(Scope):
    model_config = ConfigDict(extra="forbid")

    def scope(self) -> Scope:
        return Scope.model_validate(self.model_dump(include=set(Scope.model_fields)))


class SearchArguments(ScopedArguments):
    query: str = Field(default="", max_length=100000)
    query_mode: QueryMode = "current"
    as_of: datetime | None = None
    slot_key: Identifier | None = None
    limit: int = Field(default=5, ge=1, le=100, strict=True)
    joint: bool = False

    @model_validator(mode="after")
    def require_timestamp(self):
        if self.query_mode == "as_of" and (self.as_of is None or self.as_of.utcoffset() is None):
            raise ValueError("as_of requires a timestamp with a timezone")
        return self


class TurnSearchArguments(ScopedArguments):
    query: str = Field(min_length=1, max_length=100000)
    limit: int = Field(default=5, ge=1, le=20, strict=True)
    query_mode: Literal["current", "history"] = "current"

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


class IngestArguments(ScopedArguments):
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


class RPCError(Exception):
    def __init__(self, code: int, message: str, data: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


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

    def descriptor(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.arguments.model_json_schema(),
            "annotations": {"readOnlyHint": self.read_only},
        }


class MemoryTools:
    def __init__(
        self, memory: MemoryService, counter: TokenCounter,
        profiles: ProfileCatalog | None = None, allowed_tenants: tuple[str, ...] = (),
    ):
        self.memory, self.repo, self.count = memory, memory.repo, counter
        self.profiles = profiles if profiles is not None else ProfileCatalog()
        self.allowed_tenants = frozenset(allowed_tenants)
        self.tools = {tool.name: tool for tool in (
            Tool("memweave_search_memory", "Search visible memories in current, as_of, or history mode.",
                 SearchArguments, self.search),
            Tool("memweave_search_turns", "Search verbatim source turns in the same task across sessions.",
                 TurnSearchArguments, self.search_turns),
            Tool("memweave_get_task_state", "Read the current task state and its optimistic-lock version.",
                 ScopedArguments, self.get_state),
            Tool("memweave_update_task_state", "Update one task slot using its version and an existing source turn.",
                 UpdateArguments, self.update_state, False),
            Tool("memweave_get_task_history", "Read the task audit trail, optionally filtered to a slot.",
                 HistoryArguments, self.history),
            Tool("memweave_get_source_turn", "Read the verbatim source in the same task, including from another session.",
                 SourceArguments, self.source),
            Tool("memweave_ingest_agent_event", "Record another agent's event verbatim and store its task-scoped fact, decision, or state.",
                 IngestArguments, self.ingest, False),
        )}

    def _scope(self, args: ScopedArguments) -> Scope:
        if self.allowed_tenants and args.tenant_id not in self.allowed_tenants:
            raise TenantDenied()
        return args.scope()

    def _profile(self, profile_id: str | None) -> Profile:
        try:
            return self.profiles.resolve(profile_id)
        except KeyError as exc:
            raise ToolError("Unknown profile_id") from exc

    async def search(self, args: SearchArguments) -> dict:
        scope = self._scope(args)
        if args.joint:
            return await self._joint_search(scope, args)
        candidates, memories = await self.memory.search(
            scope, args.query, args.query_mode, args.as_of, args.slot_key, args.limit,
        )
        return {"candidates": candidates, "memories": memories}

    async def _joint_search(self, scope: Scope, args: SearchArguments) -> dict:
        if not args.query.strip():
            _, selected = await self.memory.search(
                scope, args.query, args.query_mode, args.as_of, args.slot_key, args.limit,
            )
            ids = list(dict.fromkeys(item.source_turn_id for item in selected if can_cite_source(item, scope)))
            cutoff = args.as_of if args.query_mode == "as_of" else None
            sources = await asyncio.to_thread(self.repo.get_visible_turns, scope, ids, as_of=cutoff) if ids else []
            candidates = [memory_evidence(item, scope=scope) for item in selected]
            return self._joint_result(scope, candidates, selected, {turn.turn_id: turn for turn in sources}, {})

        route = route_query(args.query, enable_temporal=self.memory.enable_temporal_index)
        if "query_mode" in args.model_fields_set:
            mode, as_of = args.query_mode, args.as_of if args.query_mode == "as_of" else None
        else:
            mode, as_of = route.mode, route.as_of
        visible, has_history = await asyncio.gather(
            asyncio.to_thread(self.repo.list_memories, scope, mode, as_of, args.slot_key),
            asyncio.to_thread(self.repo.has_prior_turns, scope, as_of=as_of),
        )
        candidates, selected, source_turns, pairs = await self.memory.search_joint(
            scope, args.query, mode=mode, as_of=as_of, before_seq=None, exclude_turn_ids=set(),
            limit=args.limit, has_memories=bool(visible), has_history=has_history,
            temporal_query=route.temporal_query,
        )
        if args.slot_key is not None:
            candidates = [item for item in candidates if item.kind != "memory" or item.slot_key == args.slot_key]
            eligible = {item.memory_id: item for item in visible}
            matching = [eligible[item.memory_id] for item in candidates if item.memory_id in eligible]
            remaining = args.limit - min(len(matching), args.limit)
            selected = [*matching[:args.limit], *[item for item in selected if isinstance(item, (Turn, EpisodeMatch))][:remaining]]
        return self._joint_result(scope, candidates, selected, source_turns, pairs)

    @staticmethod
    def _joint_result(
        scope: Scope, candidates: list[Evidence], selected: list[Memory | Turn | EpisodeMatch],
        source_turns: dict[str, Turn], pairs: dict[str, Turn],
    ) -> dict:
        memories = []
        turns = {}
        for item in selected:
            if isinstance(item, Memory):
                citable = can_cite_source(item, scope)
                memories.append(item if citable else item.model_dump(exclude={"source_turn_id", "source_turn_seq"}))
                sources = (source_turns.get(item.source_turn_id),) if citable else ()
            elif isinstance(item, EpisodeMatch):
                sources = item.turns
            else:
                sources = (item, pairs.get(item.turn_id))
            for turn in sources:
                if turn is not None and can_cite_source(turn, scope):
                    turns[turn.turn_id] = turn
        return {"candidates": candidates, "memories": memories, "turns": list(turns.values())}

    async def search_turns(self, args: TurnSearchArguments) -> dict:
        scope = self._scope(args)

        def scoped_turns():
            with self.repo.read_snapshot():
                rows = self.repo.search_turns_fts(scope, args.query, max(40, args.limit * 4))
                visible = [turn for turn in rows if can_cite_source(turn, scope)]
                if args.query_mode == "current":
                    inactive = self.repo.inactive_source_turn_ids(scope, [turn.turn_id for turn in visible])
                    visible = [turn for turn in visible if turn.turn_id not in inactive]
                return visible[:args.limit]

        return {"turns": await asyncio.to_thread(scoped_turns)}

    async def get_state(self, args: ScopedArguments) -> dict:
        blocks = await asyncio.to_thread(self.repo.get_core_blocks, self._scope(args))
        state = next((block for block in blocks if block.block_type == "task_state"), None)
        return {"task_id": args.task_id, "task_state": state, "core_blocks": blocks}

    async def update_state(self, args: UpdateArguments) -> dict:
        scope = self._scope(args)
        change = state_change(
            args.slot_key, args.value, expected_version=args.expected_version,
            source_turn_id=args.source_turn_id, source_turn_seq=args.source_turn_seq,
            profile=self._profile(args.profile_id),
        )
        result = await self.memory.write(scope, change, task_state=True, created_by="explicit_tool")
        return self._verified_result(result)

    async def history(self, args: HistoryArguments) -> dict:
        logs = await asyncio.to_thread(self.repo.task_history, self._scope(args), args.slot_key)
        return {"task_id": args.task_id, "audit_logs": logs}

    async def source(self, args: SourceArguments) -> dict:
        scope = self._scope(args)
        turn = await asyncio.to_thread(self.repo.get_source_turn, scope, args.turn_id)
        if turn is None or not can_cite_source(turn, scope):
            raise ToolError("Source turn is not visible in this task.")
        return turn.model_dump(mode="json")

    async def ingest(self, args: IngestArguments) -> dict:
        scope = self._scope(args)
        profile = self._profile(args.profile_id)
        fields = {
            "memory_type": args.memory_type, "slot_key": args.slot_key, "visibility": "task",
            **args.model_dump(include={"value"}, exclude_unset=True),
        }
        if args.slot_key is not None:
            fields.update(profile_fields(args.slot_key, args.value, args.memory_type, "task", profile, {}))
            if "value" not in args.model_fields_set:
                fields.pop("value")
        event = await asyncio.to_thread(self.repo.append_user_turn, scope, args.content, self.count(args.content))
        change = MemoryWrite(
            content=args.content, expected_version=args.expected_version,
            source_turn_id=event.turn_id, source_turn_seq=event.turn_seq,
            **fields,
        )
        result = await self.memory.write(
            scope, change, task_state=change.memory_type == "task_state", created_by="explicit_tool",
        )
        return self._verified_result(result, source_turn=event)

    @staticmethod
    def _verified_result(result: MemoryWriteResult, **fields) -> dict:
        body = {**result.model_dump(mode="json"), **fields}
        if result.audit.action == "REJECTED_STALE":
            raise ToolError(result.audit.reason, body)
        return body


def reject_constant(value: str):
    raise ValueError(f"Invalid JSON constant: {value}")


def write_frame(output: BinaryIO, data: dict) -> None:
    output.write(json_text(data).encode("utf-8") + b"\n")
    output.flush()


def error_frame(request_id, code: int, message: str, data: dict | None = None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def tool_content(data: dict, is_error: bool, *, structured: bool) -> dict:
    body = jsonable_encoder(data)
    result = {"content": [{"type": "text", "text": json_text(body)}], "isError": is_error}
    if structured:
        result["structuredContent"] = body
    return result


def decode_frame(raw: bytes) -> tuple[str | int | None, str, object]:
    try:
        request = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RPCError(-32700, "Parse error.") from exc
    if not isinstance(request, dict):
        raise RPCError(-32600, "Invalid request.")
    request_id, method = request.get("id"), request.get("method")
    if request.get("jsonrpc") != "2.0" or not isinstance(method, str) or (
        "id" in request and type(request_id) not in {str, int}
    ):
        raise RPCError(-32600, "Invalid request.")
    return request_id, method, request.get("params", {})


def unsupported_protocol(version: str) -> RPCError:
    return RPCError(-32022, "Unsupported protocol version.", {
        "supported": list(SUPPORTED_VERSIONS), "requested": version,
    })


class MCPHandler:
    def __init__(self, tools: MemoryTools, version: str):
        self.tools = tools.tools
        self.server_info = {"name": "memweave", "version": version}

    async def _tool_call(self, params: dict, version: str) -> dict:
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise RPCError(-32602, "Tool calls require a name and an arguments object.")
        tool = self.tools.get(name)
        if tool is None:
            raise RPCError(-32602, "Unknown tool.")
        structured = version >= "2025-06-18"
        try:
            checked = tool.arguments.model_validate(arguments)
        except ValidationError as exc:
            errors = [
                {"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
                for item in exc.errors(include_url=False, include_context=False, include_input=False)
            ]
            return tool_content({"error": "Invalid tool arguments.", "fields": errors}, True, structured=structured)
        try:
            return tool_content(await tool.handler(checked), False, structured=structured)
        except TenantDenied:
            raise
        except ToolError as exc:
            return tool_content({"error": str(exc), **exc.details}, True, structured=structured)
        except ValueError as exc:
            return tool_content({"error": str(exc)}, True, structured=structured)

    async def dispatch(
        self, method: str, params: dict, *, legacy_version: str | None, already_initialized: bool = False,
    ) -> tuple[dict, bool]:
        if method == "initialize":
            requested = params.get("protocolVersion")
            if not isinstance(requested, str) or not isinstance(params.get("capabilities"), dict):
                raise RPCError(-32602, "Initialization requires protocolVersion and capabilities.")
            info = params.get("clientInfo")
            if not isinstance(info, dict) or not all(isinstance(info.get(key), str) for key in ("name", "version")):
                raise RPCError(-32602, "Initialization requires clientInfo.name and clientInfo.version.")
            if already_initialized:
                raise RPCError(-32600, "This connection already initialized.")
            negotiated = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
            return {"protocolVersion": negotiated, "serverInfo": self.server_info, "capabilities": {"tools": {}}}, False

        meta = params.get("_meta", {})
        if not isinstance(meta, dict):
            raise RPCError(-32602, "_meta must be an object.")
        protocol = meta.get(f"{MCP_META}protocolVersion")
        modern = method == "server/discover" or any(
            f"{MCP_META}{key}" in meta for key in ("protocolVersion", "clientCapabilities", "clientInfo")
        )
        if modern:
            if not isinstance(protocol, str) or not isinstance(meta.get(f"{MCP_META}clientCapabilities"), dict):
                raise RPCError(-32602, "Modern MCP requires protocolVersion and clientCapabilities in _meta.")
            if protocol != MODERN_VERSION:
                raise unsupported_protocol(protocol)
        elif legacy_version is None and method != "ping":
            raise RPCError(-32600, "Initialize the MCP connection before calling tools.")

        tenant_denied = False
        if method == "ping":
            result = {}
        elif method == "server/discover":
            result = {"supportedVersions": list(SUPPORTED_VERSIONS), "capabilities": {"tools": {}}}
        elif method == "tools/list":
            if params.get("cursor") is not None:
                raise RPCError(-32602, "This static tool list has no additional pages.")
            result = {"tools": [tool.descriptor() for tool in self.tools.values()]}
        elif method == "tools/call":
            version = MODERN_VERSION if modern else legacy_version
            try:
                result = await self._tool_call(params, version)
            except TenantDenied as exc:
                tenant_denied = True
                result = tool_content({"error": str(exc)}, True, structured=version >= "2025-06-18")
        else:
            raise RPCError(-32601, "Method not found.")
        if modern:
            result = {"resultType": "complete", "_meta": {f"{MCP_META}serverInfo": self.server_info}, **result}
        return result, tenant_denied

    async def handle_http(self, raw: bytes, *, protocol_version: str | None = None) -> tuple[int, dict | None]:
        if len(raw) > MAX_FRAME:
            return 413, error_frame(None, -32600, "Request exceeds the HTTP frame limit.")
        try:
            request_id, method, params = decode_frame(raw)
        except RPCError as exc:
            return 200, error_frame(None, exc.code, exc.message, exc.data)
        if protocol_version is not None and protocol_version not in SUPPORTED_VERSIONS:
            exc = unsupported_protocol(protocol_version)
            return 400, error_frame(request_id, exc.code, exc.message, exc.data)
        if not isinstance(params, dict):
            return (400 if request_id is None else 200), error_frame(request_id, -32602, "Params must be an object.")
        meta = params.get("_meta")
        if protocol_version is not None and isinstance(meta, dict) and (
            f"{MCP_META}protocolVersion" in meta and meta[f"{MCP_META}protocolVersion"] != protocol_version
        ):
            return 400, error_frame(request_id, -32020, "The protocol version header differs from _meta.")
        if request_id is None:
            return 202, None
        try:
            result, tenant_denied = await self.dispatch(method, params, legacy_version=protocol_version or LEGACY_VERSIONS[0])
        except RPCError as exc:
            return 400 if exc.code == -32022 else 200, error_frame(request_id, exc.code, exc.message, exc.data)
        except Exception:
            logger.exception("MCP request failed")
            return 200, error_frame(request_id, -32603, "Internal server error.")
        return (403 if tenant_denied else 200), {"jsonrpc": "2.0", "id": request_id, "result": result}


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
                elif method == "tools/call":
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


async def run_stdio() -> None:
    from .app import create_app

    app = create_app(start_worker=False)
    async with app.router.lifespan_context(app):
        server = MCPStdio(MemoryTools(
            app.state.memory, app.state.chat.count, app.state.profiles, app.state.config.allowed_tenants,
        ), app.version)
        await server.serve(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    asyncio.run(run_stdio())
