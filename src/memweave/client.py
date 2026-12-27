"""Synchronous and asynchronous clients for the MemWeave HTTP API."""

import asyncio
import json
import ssl
from asyncio import sleep as async_sleep
from collections.abc import AsyncGenerator, Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from time import sleep
from typing import Any, NotRequired, TypedDict
from urllib.parse import quote

import httpx

from .schemas import ChatStrategy, EventDetails, MemoryWrite, QueryMode, RepoState, Scope, SourceType


DEFAULT_BASE_URL = "http://127.0.0.1:8000"
JSON = dict[str, Any]
ScopeInput = Scope | Mapping[str, Any]
MemoryChange = MemoryWrite | Mapping[str, Any]
ChatEvent = tuple[str, JSON]
API = "/api/v1"


class HealthStatus(TypedDict):
    status: str


class ReadinessStatus(HealthStatus):
    backend: str
    checks: JSON
    latency_ms: float


class RecallContextResult(TypedDict):
    context_markdown: str
    citations: NotRequired[list[JSON]]
    turns: NotRequired[list[JSON]]
    memories: NotRequired[list[JSON]]
    task_state: NotRequired[JSON | None]


class IngestEventResult(TypedDict):
    memory: JSON
    source_turn: JSON
    audit: NotRequired[JSON]


class TurnList(TypedDict):
    turns: list[JSON]


class SessionSummaryResult(TypedDict):
    summary: JSON | None


class StrategyComparison(TypedDict):
    query: str
    profile_id: str
    memweave: JSON
    recent_truncate: JSON


class IndexResult(TypedDict):
    indexed: int


class TaskStateResult(TypedDict):
    task_id: str
    task_state: JSON | None
    core_blocks: list[JSON]


class MCPResourceList(TypedDict):
    resources: list[JSON]
    nextCursor: NotRequired[str]


class MCPResourceTemplateList(TypedDict):
    resourceTemplates: list[JSON]
    nextCursor: NotRequired[str]


class MCPResourceResult(TypedDict):
    contents: list[JSON]


class MCPPromptList(TypedDict):
    prompts: list[JSON]
    nextCursor: NotRequired[str]


class MCPPromptResult(TypedDict):
    messages: list[JSON]
    description: NotRequired[str]


class MemWeaveAPIError(Exception):
    """An HTTP or application failure with the original response body."""

    def __init__(self, status_code: int, detail: Any, body: Any):
        self.status_code = status_code
        self.detail = detail
        self.body = body
        super().__init__(f"MemWeave request failed ({status_code}): {detail}")


@dataclass(slots=True)
class ChatReply:
    """Final answer and the events emitted while producing it."""

    text: str = ""
    user_turn: JSON | None = None
    assistant_turn: JSON | None = None
    telemetry: JSON | None = None
    events: list[ChatEvent] = field(default_factory=list)


def _scope(scope: ScopeInput) -> JSON:
    return Scope.model_validate(scope).model_dump(mode="json")


def _change(scope: ScopeInput, change: MemoryChange) -> JSON:
    values = MemoryWrite.model_validate(change).model_dump(mode="json")
    return {**values, **_scope(scope)}


def _state_args(current_commit, changed_paths, file_hashes):
    return RepoState(current_commit=current_commit, changed_paths=changed_paths,
                     file_hashes=file_hashes).model_dump(mode="json", exclude_none=True)


def _search(scope, query, query_mode, as_of, slot_key, limit):
    timestamp = as_of.isoformat() if isinstance(as_of, datetime) else as_of
    return {**_scope(scope), "query": query, "query_mode": query_mode, "as_of": timestamp,
            "slot_key": slot_key, "limit": limit}


def _profile(profile_id: str | None) -> JSON:
    return {} if profile_id is None else {"profile_id": profile_id}


def _chat(scope, message, strategy, profile_id):
    return {**_scope(scope), "message": message, "strategy": strategy, **_profile(profile_id)}


def _task_path(scope: JSON, tail: str) -> str:
    return f"{API}/tasks/{quote(scope['task_id'], safe='')}/{tail}"


def _state(scope, slot_key, value, expected_version, source_turn_id, source_turn_seq, profile_id):
    body = _scope(scope)
    path = _task_path(body, "state")
    body.update(slot_key=slot_key, value=value, expected_version=expected_version,
                source_turn_id=source_turn_id, source_turn_seq=source_turn_seq, **_profile(profile_id))
    return path, body


def _history(scope, slot_key):
    params = _scope(scope)
    if slot_key is not None:
        params["slot_key"] = slot_key
    return _task_path(params, "history"), params


def _mcp_request(tool_name, arguments, request_id):
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": tool_name, "arguments": dict(arguments)}}


def _mcp_tool_error(result: JSON) -> Any:
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and "error" in structured:
        return structured["error"]
    for entry in result.get("content") or ():
        if isinstance(entry, dict) and isinstance(text := entry.get("text"), str):
            try:
                parsed = json.loads(text)
            except ValueError:
                return text
            if isinstance(parsed, dict) and "error" in parsed:
                return parsed["error"]
            return text
    return result


def _detail(body: Any, fallback: str) -> Any:
    if isinstance(body, dict):
        if "detail" in body:
            return body["detail"]
        if isinstance(error := body.get("error"), dict):
            return error.get("message", error)
        if isinstance(result := body.get("result"), dict) and result.get("isError"):
            return _mcp_tool_error(result)
    return body or fallback


def _raise_http_error(response: httpx.Response) -> None:
    if not response.is_success:
        try:
            body = response.json()
        except ValueError:
            body = response.text
        raise MemWeaveAPIError(response.status_code, _detail(body, response.reason_phrase), body)


def _json_response(response: httpx.Response) -> JSON:
    _raise_http_error(response)
    try:
        body = response.json()
    except ValueError as exc:
        raise MemWeaveAPIError(response.status_code, "Expected a JSON response", response.text) from exc
    if not isinstance(body, dict):
        raise MemWeaveAPIError(response.status_code, "Expected a JSON object", body)
    return body


def _mcp_structured(result: JSON) -> JSON:
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for entry in result.get("content") or ():
        if isinstance(entry, dict) and isinstance(text := entry.get("text"), str):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    return result


def _recall_args(
    scope: ScopeInput, query: str, *, query_mode: QueryMode | None, as_of: datetime | str | None,
    token_budget: int | None, limit: int | None, include_task_state: bool, include_dossiers: bool, include_scenes: bool,
) -> JSON:
    args: JSON = {
        **_scope(scope),
        "query": query,
        "include_task_state": include_task_state,
        "include_dossiers": include_dossiers,
        "include_scenes": include_scenes,
    }
    # The server distinguishes omitted fields from explicit caller limits.
    if token_budget is not None:
        args["token_budget"] = token_budget
    if limit is not None:
        args["limit"] = limit
    if query_mode is not None:
        args["query_mode"] = query_mode
    if as_of is not None:
        args["as_of"] = as_of.isoformat() if isinstance(as_of, datetime) else as_of
    return args


def _dossier_args(scope: ScopeInput, *, entity_keys: list[str] | None, query: str, limit: int) -> JSON:
    args: JSON = {**_scope(scope), "query": query, "limit": limit}
    if entity_keys is not None:
        args["entity_keys"] = list(entity_keys)
    return args


def _scene_args(scope: ScopeInput, query: str, *, limit: int) -> JSON:
    return {**_scope(scope), "query": query, "limit": limit}


def _event_args(source_type, external_event_id, event_time, code_anchors):
    values = dict(source_type=source_type, external_event_id=external_event_id,
                  event_time=event_time, code_anchors=code_anchors)
    return EventDetails(**{k: v for k, v in values.items() if v is not None}).model_dump(
        mode="json", exclude_unset=True,
    )


def _ingest_args(
    scope: ScopeInput, content: str, *, agent_id: str | None, memory_type: str,
    slot_key: str | None, value: Any, expected_version: int, profile_id: str | None,
) -> JSON:
    scoped = _scope(scope)
    args: JSON = {
        **scoped,
        "agent_id": agent_id or scoped["agent_id"],
        "content": content,
        "memory_type": memory_type,
        "expected_version": expected_version,
        **_profile(profile_id),
    }
    if slot_key is not None:
        args["slot_key"] = slot_key
    if value is not None:
        args["value"] = value
    return args


def _mcp_response(response: httpx.Response, request_id: str | int) -> JSON:
    body = _json_response(response)
    if body.get("jsonrpc") != "2.0" or type(body.get("id")) is not type(request_id) or body["id"] != request_id:
        raise MemWeaveAPIError(response.status_code, "Unexpected MCP response envelope", body)
    if "error" in body:
        raise MemWeaveAPIError(response.status_code, _detail(body, "MCP request failed"), body)
    result = body.get("result")
    if not isinstance(result, dict):
        raise MemWeaveAPIError(response.status_code, "Missing MCP tool result", body)
    if result.get("isError"):
        raise MemWeaveAPIError(response.status_code, _mcp_tool_error(result), body)
    return result


class _SSEDecoder:
    def __init__(self, status_code: int):
        self.status_code = status_code
        self.event = "message"
        self.data: list[str] = []

    def feed(self, line: str) -> ChatEvent | None:
        if not line:
            event, data = self.event, self.data
            self.event, self.data = "message", []
            if data:
                raw = "\n".join(data)
                try:
                    body = json.loads(raw)
                except ValueError as exc:
                    raise MemWeaveAPIError(self.status_code, "Invalid JSON in chat event", raw) from exc
                if not isinstance(body, dict):
                    raise MemWeaveAPIError(self.status_code, "Expected a chat event data object", body)
                return event, body
        else:
            field_name, _, value = line.partition(":")
            if field_name == "event":
                self.event = value.removeprefix(" ")
            elif field_name == "data":
                self.data.append(value.removeprefix(" "))
        return None


class _ChatAssembly:
    def __init__(self):
        self.reply = ChatReply()
        self.parts: list[str] = []
        self.done = False

    def add(self, event: ChatEvent) -> None:
        name, data = event
        self.reply.events.append(event)
        if name == "delta":
            text = data.get("text")
            if not isinstance(text, str):
                raise MemWeaveAPIError(200, "Missing text in chat delta", data)
            self.parts.append(text)
        elif name == "status" and data.get("reset_draft"):
            self.parts.clear()
        elif name == "user_turn":
            self.reply.user_turn = data
        elif name == "telemetry":
            self.reply.telemetry = data
        elif name == "done":
            self.done = True
            self.reply.user_turn = data.get("user_turn", self.reply.user_turn)
            self.reply.assistant_turn = data.get("assistant_turn")
            self.reply.telemetry = data.get("telemetry", self.reply.telemetry)
        elif name == "error":
            raise MemWeaveAPIError(200, _detail(data, "Chat stream failed"), data)

    def result(self) -> ChatReply:
        if not self.done:
            raise MemWeaveAPIError(200, "Chat stream ended before the done event", {"events": self.reply.events})
        self.reply.text = "".join(self.parts)
        if not self.parts and self.reply.assistant_turn is not None:
            self.reply.text = self.reply.assistant_turn.get("content", "")
        return self.reply


_READ_PATHS = {f"{API}/memories/search", f"{API}/context/relations", f"{API}/context/compare"}
_READ_RPC = {"resources/list", "resources/templates/list", "resources/read", "prompts/list", "prompts/get"}
_READ_TOOLS = {
    "memweave_recall_context", "memweave_get_entity_dossiers", "memweave_search_scenes",
    "memweave_search_turns", "memweave_get_task_state", "memweave_search_memory",
    "memweave_get_task_history", "memweave_get_source_turn", "memweave_analyze_context_relations",
}
_TRANSIENT = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


def _read_only(method: str, path: str, payload: JSON | None) -> bool:
    if method == "GET":
        return True
    if method != "POST":
        return False
    if path in _READ_PATHS:
        return True
    if path != "/mcp" or not payload:
        return False
    rpc = payload["method"]
    return rpc in _READ_RPC or (rpc == "tools/call" and payload["params"]["name"] in _READ_TOOLS)


@dataclass(frozen=True)
class _RetryPolicy:
    retries: int
    backoff: float

    def __post_init__(self):
        if type(self.retries) is not int or not 0 <= self.retries <= 5:
            raise ValueError("max_retries must be an integer from 0 to 5")
        if type(self.backoff) not in (int, float) or not 0 < self.backoff <= 10:
            raise ValueError("retry_backoff must be positive and at most 10 seconds")

    def delay(self, attempt: int, response: httpx.Response | None) -> float | None:
        """Use bounded server guidance or exponential delay, starting at attempt zero."""
        if response is not None:
            if response.status_code not in (429, 502, 503, 504):
                return None
            value = response.headers.get("Retry-After", "").strip()
            if response.status_code == 429 and value:
                if value.isascii() and value.replace(".", "", 1).isdecimal():
                    return min(5.0, float(value))
                try:
                    when = parsedate_to_datetime(value)
                    return min(5.0, max(0.0, (when - datetime.now(UTC)).total_seconds()))
                except (TypeError, ValueError, OverflowError, IndexError):
                    pass
        return min(5.0, self.backoff * 2 ** attempt)


def _turn_search(scope, query, limit, query_mode, as_of, current_commit, changed_paths, file_hashes):
    args = {**_scope(scope), "query": query, "limit": limit, "query_mode": query_mode}
    if as_of is not None:
        args["as_of"] = as_of.isoformat() if isinstance(as_of, datetime) else as_of
    return args | _state_args(current_commit, changed_paths, file_hashes)


def _context(scope, profile_id, enable_semantic_check, **fields):
    body = {**_scope(scope), **_profile(profile_id), **fields}
    if enable_semantic_check is not None:
        body["enable_semantic_check"] = enable_semantic_check
    return body


def _local_app(sqlite_path, local_preset, local_hybrid_tail_backfill, default_scope):
    from .api.app import create_app
    from .config import Settings
    from .project_runtime import local_path

    sqlite_path = local_path(sqlite_path)
    if sqlite_path.name.lower().startswith(".env"):
        raise ValueError("Choose a dedicated SQLite database")
    if local_preset not in {"", "local-fast", "local-hybrid"}:
        raise ValueError("Embedded memory requires an offline preset")
    overrides = {}
    if local_hybrid_tail_backfill is not None:
        if local_preset != "local-hybrid" or type(local_hybrid_tail_backfill) is not bool:
            raise ValueError("Tail backfill requires local-hybrid and a boolean")
        overrides["MEMWEAVE_LOCAL_HYBRID_TAIL_BACKFILL"] = str(local_hybrid_tail_backfill)
    scope = _scope(default_scope if default_scope is not None else
                   dict(user_id="local-user", project_id="local", task_id="main",
                        session_id="python", agent_id="python"))
    config = Settings.from_mapping({
        "MEMWEAVE_MODE": "local", "MEMWEAVE_SQLITE_PATH": str(sqlite_path),
        "MEMWEAVE_LOCAL_PRESET": local_preset,
        **overrides,
        **{"MEMWEAVE_DEFAULT_" + k.upper(): v for k, v in scope.items()},
    })
    return create_app(config, start_worker=False), scope


class _LocalTransport(httpx.ASGITransport):
    """Own the local app on the caller's event loop, including lazy first use."""

    def __init__(self, app):
        super().__init__(app=app)
        self._lock = asyncio.Lock()
        self._lifespan = None
        self._closed = False

    async def start(self) -> None:
        async with self._lock:
            if self._closed:
                raise RuntimeError("Local client is closed")
            if self._lifespan is None:
                context = self.app.router.lifespan_context(self.app)
                await context.__aenter__()
                self._lifespan = context

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await self.start()
        return await super().handle_async_request(request)

    async def aclose(self) -> None:
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            context, self._lifespan = self._lifespan, None
            try:
                if context is not None:
                    await context.__aexit__(None, None, None)
            finally:
                await super().aclose()


class _SyncASGITransport(httpx.BaseTransport):
    """Run HTTPX's buffered in-process ASGI transport on a dedicated event loop."""

    def __init__(self, transport: httpx.ASGITransport):
        self.transport = transport
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.runner = asyncio.Runner()
        self.lifespan = None
        self.closed = False

    def start(self, app):
        context = app.router.lifespan_context(app)
        try:
            self.executor.submit(self.runner.run, context.__aenter__()).result()
            self.lifespan = context
        except BaseException:
            self.close()
            raise

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async_request = httpx.Request(request.method, request.url, headers=request.headers,
                                      content=request.read(), extensions=request.extensions)

        async def send():
            response = await self.transport.handle_async_request(async_request)
            try:
                body = b"".join([chunk async for chunk in response.aiter_raw()])
                return httpx.Response(response.status_code, headers=response.headers,
                                      content=body, extensions=response.extensions)
            finally:
                await response.aclose()

        return self.executor.submit(self.runner.run, send()).result()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True

        def close_transport():
            try:
                try:
                    if self.lifespan is not None:
                        self.runner.run(self.lifespan.__aexit__(None, None, None))
                finally:
                    self.runner.run(self.transport.aclose())
            finally:
                self.runner.close()

        try:
            self.executor.submit(close_transport).result()
        finally:
            self.executor.shutdown()


class _Endpoint:
    def __init__(self, base_url, api_key, client_base_url):
        resolved = client_base_url if client_base_url and base_url == DEFAULT_BASE_URL else base_url
        self.base_url = str(httpx.URL(resolved)).rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def url(self, path: str) -> str:
        return self.base_url + path

    def request_headers(self, accept: str) -> dict[str, str]:
        return {**self.headers, "Accept": accept}


class MemWeaveClient:
    """Blocking HTTP/SSE client. Injected clients remain owned by the caller.

    HTTP requests stream normally. An injected ``ASGITransport`` retains HTTPX's
    buffered in-process behavior and requires the caller to start the ASGI app.
    """

    def __init__(
        self, base_url: str = DEFAULT_BASE_URL, *, api_key: str = "", timeout: float | httpx.Timeout = 60.0,
        transport: httpx.BaseTransport | httpx.ASGITransport | None = None, client: httpx.Client | None = None,
        trust_env: bool = True, max_retries: int = 0, retry_backoff: float = 0.2,
    ):
        if transport is not None and client is not None:
            raise ValueError("Provide transport or client, not both")
        self._retry = _RetryPolicy(max_retries, retry_backoff)
        self._endpoint = _Endpoint(base_url, api_key, str(client.base_url) if client is not None else "")
        self._owns_client = client is None
        adapter = _SyncASGITransport(transport) if isinstance(transport, httpx.ASGITransport) else transport
        if client is not None:
            self._client = client
            return
        url = httpx.URL(self._endpoint.base_url)
        verify: bool | ssl.SSLContext = True
        if (adapter is None and url.scheme == "http" and not url.userinfo
                and url.host in {"127.0.0.1", "localhost", "::1"}):
            # HTTPX otherwise loads the CA bundle even for plain HTTP. This
            # context has no roots, still requires verification and cannot
            # authenticate a TLS peer. Redirects are off. HTTPS uses HTTPX's
            # normal trust store, including for the same loopback hosts.
            verify = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            trust_env = False
        self._client = httpx.Client(timeout=timeout, transport=adapter, trust_env=trust_env, verify=verify)

    @classmethod
    def local(cls, sqlite_path: str | Path, *, local_preset: str = "",
              local_hybrid_tail_backfill: bool | None = None,
              default_scope: ScopeInput | None = None) -> "MemWeaveClient":
        """Own a local ASGI lifespan. Use as a context manager or explicitly close."""
        app, scope = _local_app(sqlite_path, local_preset, local_hybrid_tail_backfill, default_scope)
        adapter = _SyncASGITransport(httpx.ASGITransport(app=app))
        adapter.start(app)
        try:
            client = cls("http://embedded", transport=adapter, trust_env=False)
            client.default_scope = scope
            return client
        except BaseException:
            adapter.close()
            raise

    def __enter__(self) -> "MemWeaveClient":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(self, method, path, *, accept="application/json", **kwargs) -> httpx.Response:
        retries = self._retry.retries if _read_only(method, path, kwargs.get("json")) else 0
        url = self._endpoint.url(path)
        headers = self._endpoint.request_headers(accept)
        attempt = 0
        while True:
            try:
                response = self._client.request(method, url, headers=headers, **kwargs)
            except _TRANSIENT:
                if attempt >= retries:
                    raise
                delay = self._retry.delay(attempt, None)
            else:
                if attempt >= retries:
                    return response
                delay = self._retry.delay(attempt, response)
                if delay is None:
                    return response
                response.close()
            sleep(delay)
            attempt += 1

    def _json(self, method, path, **kwargs) -> JSON:
        return _json_response(self._request(method, path, **kwargs))

    def ready(self) -> ReadinessStatus:
        return self._json("GET", "/readyz")

    def list_turns(self, scope: ScopeInput, *, limit: int = 100) -> TurnList:
        return self._json("GET", f"{API}/turns", params={**_scope(scope), "limit": limit})

    def get_session_summary(self, scope: ScopeInput) -> SessionSummaryResult:
        return self._json("GET", f"{API}/sessions/summary", params=_scope(scope))

    def get_tool_result(self, scope: ScopeInput, result_id: str) -> JSON:
        return self._json("GET", f"{API}/tool-results/{quote(result_id, safe='')}", params=_scope(scope))

    def analyze_context_relations(
        self, scope: ScopeInput, query: str = "", *, profile_id: str | None = None,
        enable_semantic_check: bool | None = None, include_dossiers: bool = True,
        include_scenes: bool = True, limit: int = 6,
    ) -> JSON:
        body = _context(scope, profile_id, enable_semantic_check, query=query, limit=limit,
                        include_dossiers=include_dossiers, include_scenes=include_scenes)
        return self._json("POST", f"{API}/context/relations", json=body)

    def compare_strategies(
        self, scope: ScopeInput, message: str, *, profile_id: str | None = None,
        enable_semantic_check: bool | None = None,
    ) -> StrategyComparison:
        body = _context(scope, profile_id, enable_semantic_check, message=message)
        return self._json("POST", f"{API}/context/compare", json=body)

    def compact(self, scope: ScopeInput) -> SessionSummaryResult:
        return self._json("POST", f"{API}/admin/compact", json=_scope(scope))

    def rebuild_vector_index(self) -> IndexResult:
        return self._json("POST", f"{API}/admin/rebuild-vector-index")

    def health(self) -> HealthStatus:
        return self._json("GET", "/healthz")

    def profiles(self) -> JSON:
        return self._json("GET", f"{API}/profiles")

    def chat_stream(self, scope: ScopeInput, message: str, *, strategy: ChatStrategy = "memweave",
                    profile_id: str | None = None) -> Generator[ChatEvent, None, None]:
        with self._client.stream("POST", self._endpoint.url(f"{API}/chat/stream"),
                                 headers=self._endpoint.request_headers("text/event-stream"),
                                 json=_chat(scope, message, strategy, profile_id)) as response:
            if not response.is_success:
                response.read()
            _raise_http_error(response)
            parser = _SSEDecoder(response.status_code)
            for line in response.iter_lines():
                if (event := parser.feed(line)) is not None:
                    yield event

    def chat(self, scope: ScopeInput, message: str, *, strategy: ChatStrategy = "memweave",
             profile_id: str | None = None) -> ChatReply:
        assembly = _ChatAssembly()
        with closing(self.chat_stream(scope, message, strategy=strategy, profile_id=profile_id)) as stream:
            for event in stream:
                assembly.add(event)
        return assembly.result()

    def search_memories(self, scope: ScopeInput, query: str, *, query_mode: QueryMode = "current",
                        as_of: datetime | str | None = None, slot_key: str | None = None, limit: int = 5,
                        current_commit: str | None = None, changed_paths: list[str] | None = None,
                        file_hashes: dict[str, str | None] | None = None) -> JSON:
        return self._json("POST", f"{API}/memories/search", json={
            **_search(scope, query, query_mode, as_of, slot_key, limit),
            **_state_args(current_commit, changed_paths, file_hashes),
        })

    def write_memory(self, scope: ScopeInput, change: MemoryChange) -> JSON:
        return self._json("POST", f"{API}/memories", json=_change(scope, change))

    def update_task_state(self, scope: ScopeInput, slot_key: str, value: Any, *, expected_version: int,
                          source_turn_id: str, source_turn_seq: int, profile_id: str | None = None) -> JSON:
        path, body = _state(scope, slot_key, value, expected_version, source_turn_id, source_turn_seq, profile_id)
        return self._json("PATCH", path, json=body)

    def get_task_history(self, scope: ScopeInput, *, slot_key: str | None = None) -> JSON:
        path, params = _history(scope, slot_key)
        return self._json("GET", path, params=params)

    def get_source_turn(self, scope: ScopeInput, turn_id: str) -> JSON:
        return self._json("GET", f"{API}/turns/{quote(turn_id, safe='')}", params=_scope(scope))

    def consolidate(self, *, profile_id: str | None = None) -> JSON:
        return self._json("POST", f"{API}/admin/consolidate", json=_profile(profile_id) or None)

    def consolidation_status(self) -> JSON:
        return self._json("GET", f"{API}/admin/consolidation-status")

    def _rpc(self, envelope: JSON) -> JSON:
        response = self._request(
            "POST", "/mcp", accept="application/json, text/event-stream", json=envelope,
        )
        return _mcp_response(response, envelope["id"])

    def mcp_call(self, tool_name: str, arguments: Mapping[str, Any], *, request_id: str | int = 1) -> JSON:
        return self._rpc(_mcp_request(tool_name, arguments, request_id))

    def search_turns(
        self, scope: ScopeInput, query: str, *, limit: int = 5, query_mode: QueryMode = "current",
        as_of: datetime | str | None = None, current_commit: str | None = None,
        changed_paths: list[str] | None = None, file_hashes: dict[str, str | None] | None = None,
    ) -> TurnList:
        args = _turn_search(scope, query, limit, query_mode, as_of, current_commit, changed_paths, file_hashes)
        return _mcp_structured(self.mcp_call("memweave_search_turns", args))

    def get_task_state(self, scope: ScopeInput) -> TaskStateResult:
        return _mcp_structured(self.mcp_call("memweave_get_task_state", _scope(scope)))

    def list_resources(self) -> MCPResourceList:
        return self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/list", "params": {}})

    def list_resource_templates(self) -> MCPResourceTemplateList:
        return self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/templates/list", "params": {}})

    def read_resource(self, uri: str) -> MCPResourceResult:
        return self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}})

    def list_prompts(self) -> MCPPromptList:
        return self._rpc({"jsonrpc": "2.0", "id": 1, "method": "prompts/list", "params": {}})

    def get_prompt(self, name: str, arguments: Mapping[str, Any] | None = None) -> MCPPromptResult:
        params: JSON = {"name": name}
        if arguments is not None:
            params["arguments"] = dict(arguments)
        return self._rpc({"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": params})

    def recall_context(
        self, scope: ScopeInput, query: str, *, query_mode: QueryMode | None = None,
        as_of: datetime | str | None = None, token_budget: int | None = None, limit: int | None = None,
        include_task_state: bool = True, include_dossiers: bool = True, include_scenes: bool = True,
        current_commit: str | None = None, changed_paths: list[str] | None = None,
        file_hashes: dict[str, str | None] | None = None,
    ) -> RecallContextResult:
        return _mcp_structured(self.mcp_call(
            "memweave_recall_context",
            _recall_args(
                scope, query, query_mode=query_mode, as_of=as_of, token_budget=token_budget,
                limit=limit, include_task_state=include_task_state,
                include_dossiers=include_dossiers, include_scenes=include_scenes,
            ) | _state_args(current_commit, changed_paths, file_hashes),
        ))

    def get_entity_dossiers(
        self, scope: ScopeInput, *, entity_keys: list[str] | None = None, query: str = "", limit: int = 5,
    ) -> JSON:
        return _mcp_structured(self.mcp_call(
            "memweave_get_entity_dossiers",
            _dossier_args(scope, entity_keys=entity_keys, query=query, limit=limit),
        ))

    def search_scenes(self, scope: ScopeInput, query: str = "", *, limit: int = 3) -> JSON:
        return _mcp_structured(self.mcp_call("memweave_search_scenes", _scene_args(scope, query, limit=limit)))

    def ingest_agent_event(
        self, scope: ScopeInput, content: str, *, agent_id: str | None = None,
        memory_type: str = "fact", slot_key: str | None = None, value: Any = None,
        expected_version: int = 0, profile_id: str | None = None,
        source_type: SourceType | None = None, external_event_id: str | None = None,
        event_time: str | datetime | None = None, code_anchors: JSON | list[JSON] | None = None,
    ) -> IngestEventResult:
        return _mcp_structured(self.mcp_call(
            "memweave_ingest_agent_event",
            _ingest_args(
                scope, content, agent_id=agent_id, memory_type=memory_type,
                slot_key=slot_key, value=value, expected_version=expected_version, profile_id=profile_id,
            ) | _event_args(source_type, external_event_id, event_time, code_anchors),
        ))


class AsyncMemWeaveClient:
    """Async client. Injected clients remain owned by the caller."""

    def __init__(
        self, base_url: str = DEFAULT_BASE_URL, *, api_key: str = "", timeout: float | httpx.Timeout = 60.0,
        transport: httpx.AsyncBaseTransport | None = None, client: httpx.AsyncClient | None = None,
        max_retries: int = 0, retry_backoff: float = 0.2,
    ):
        if transport is not None and client is not None:
            raise ValueError("Provide transport or client, not both")
        self._retry = _RetryPolicy(max_retries, retry_backoff)
        self._endpoint = _Endpoint(base_url, api_key, str(client.base_url) if client is not None else "")
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(timeout=timeout, transport=transport)

        self._local = transport if isinstance(transport, _LocalTransport) else None

    @classmethod
    def local(cls, sqlite_path: str | Path, *, local_preset: str = "",
              local_hybrid_tail_backfill: bool | None = None,
              default_scope: ScopeInput | None = None) -> "AsyncMemWeaveClient":
        """Start at context entry or first use. Close on the same event loop."""
        app, scope = _local_app(sqlite_path, local_preset, local_hybrid_tail_backfill, default_scope)
        client = cls("http://embedded", transport=_LocalTransport(app))
        client.default_scope = scope
        return client

    async def __aenter__(self) -> "AsyncMemWeaveClient":
        if self._local is not None:
            try:
                await self._local.start()
            except BaseException:
                await self.aclose()
                raise
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method, path, *, accept="application/json", **kwargs) -> httpx.Response:
        retries = self._retry.retries if _read_only(method, path, kwargs.get("json")) else 0
        url = self._endpoint.url(path)
        headers = self._endpoint.request_headers(accept)
        attempt = 0
        while True:
            try:
                response = await self._client.request(method, url, headers=headers, **kwargs)
            except _TRANSIENT:
                if attempt >= retries:
                    raise
                delay = self._retry.delay(attempt, None)
            else:
                if attempt >= retries:
                    return response
                delay = self._retry.delay(attempt, response)
                if delay is None:
                    return response
                await response.aclose()
            await async_sleep(delay)
            attempt += 1

    async def _json(self, method, path, **kwargs) -> JSON:
        return _json_response(await self._request(method, path, **kwargs))

    async def ready(self) -> ReadinessStatus:
        return await self._json("GET", "/readyz")

    async def list_turns(self, scope: ScopeInput, *, limit: int = 100) -> TurnList:
        return await self._json("GET", f"{API}/turns", params={**_scope(scope), "limit": limit})

    async def get_session_summary(self, scope: ScopeInput) -> SessionSummaryResult:
        return await self._json("GET", f"{API}/sessions/summary", params=_scope(scope))

    async def get_tool_result(self, scope: ScopeInput, result_id: str) -> JSON:
        return await self._json("GET", f"{API}/tool-results/{quote(result_id, safe='')}", params=_scope(scope))

    async def analyze_context_relations(
        self, scope: ScopeInput, query: str = "", *, profile_id: str | None = None,
        enable_semantic_check: bool | None = None, include_dossiers: bool = True,
        include_scenes: bool = True, limit: int = 6,
    ) -> JSON:
        body = _context(scope, profile_id, enable_semantic_check, query=query, limit=limit,
                        include_dossiers=include_dossiers, include_scenes=include_scenes)
        return await self._json("POST", f"{API}/context/relations", json=body)

    async def compare_strategies(
        self, scope: ScopeInput, message: str, *, profile_id: str | None = None,
        enable_semantic_check: bool | None = None,
    ) -> StrategyComparison:
        body = _context(scope, profile_id, enable_semantic_check, message=message)
        return await self._json("POST", f"{API}/context/compare", json=body)

    async def compact(self, scope: ScopeInput) -> SessionSummaryResult:
        return await self._json("POST", f"{API}/admin/compact", json=_scope(scope))

    async def rebuild_vector_index(self) -> IndexResult:
        return await self._json("POST", f"{API}/admin/rebuild-vector-index")

    async def chat_stream(self, scope: ScopeInput, message: str, *, strategy: ChatStrategy = "memweave",
                          profile_id: str | None = None) -> AsyncGenerator[ChatEvent, None]:
        async with self._client.stream("POST", self._endpoint.url(f"{API}/chat/stream"),
                                       headers=self._endpoint.request_headers("text/event-stream"),
                                       json=_chat(scope, message, strategy, profile_id)) as response:
            if not response.is_success:
                await response.aread()
            _raise_http_error(response)
            parser = _SSEDecoder(response.status_code)
            async for line in response.aiter_lines():
                if (event := parser.feed(line)) is not None:
                    yield event

    async def chat(self, scope: ScopeInput, message: str, *, strategy: ChatStrategy = "memweave",
                   profile_id: str | None = None) -> ChatReply:
        assembly = _ChatAssembly()
        async with aclosing(self.chat_stream(scope, message, strategy=strategy, profile_id=profile_id)) as stream:
            async for event in stream:
                assembly.add(event)
        return assembly.result()

    async def health(self) -> HealthStatus:
        return await self._json("GET", "/healthz")

    async def profiles(self) -> JSON:
        return await self._json("GET", f"{API}/profiles")

    async def search_memories(self, scope: ScopeInput, query: str, *, query_mode: QueryMode = "current",
                              as_of: datetime | str | None = None, slot_key: str | None = None, limit: int = 5,
                        current_commit: str | None = None, changed_paths: list[str] | None = None,
                        file_hashes: dict[str, str | None] | None = None) -> JSON:
        return await self._json("POST", f"{API}/memories/search", json={
            **_search(scope, query, query_mode, as_of, slot_key, limit),
            **_state_args(current_commit, changed_paths, file_hashes),
        })

    async def write_memory(self, scope: ScopeInput, change: MemoryChange) -> JSON:
        return await self._json("POST", f"{API}/memories", json=_change(scope, change))

    async def update_task_state(self, scope: ScopeInput, slot_key: str, value: Any, *, expected_version: int,
                                source_turn_id: str, source_turn_seq: int, profile_id: str | None = None) -> JSON:
        path, body = _state(scope, slot_key, value, expected_version, source_turn_id, source_turn_seq, profile_id)
        return await self._json("PATCH", path, json=body)

    async def get_task_history(self, scope: ScopeInput, *, slot_key: str | None = None) -> JSON:
        path, params = _history(scope, slot_key)
        return await self._json("GET", path, params=params)

    async def get_source_turn(self, scope: ScopeInput, turn_id: str) -> JSON:
        return await self._json("GET", f"{API}/turns/{quote(turn_id, safe='')}", params=_scope(scope))

    async def consolidate(self, *, profile_id: str | None = None) -> JSON:
        return await self._json("POST", f"{API}/admin/consolidate", json=_profile(profile_id) or None)

    async def consolidation_status(self) -> JSON:
        return await self._json("GET", f"{API}/admin/consolidation-status")

    async def _rpc(self, envelope: JSON) -> JSON:
        response = await self._request(
            "POST", "/mcp", accept="application/json, text/event-stream", json=envelope,
        )
        return _mcp_response(response, envelope["id"])

    async def mcp_call(self, tool_name: str, arguments: Mapping[str, Any], *, request_id: str | int = 1) -> JSON:
        return await self._rpc(_mcp_request(tool_name, arguments, request_id))

    async def search_turns(
        self, scope: ScopeInput, query: str, *, limit: int = 5, query_mode: QueryMode = "current",
        as_of: datetime | str | None = None, current_commit: str | None = None,
        changed_paths: list[str] | None = None, file_hashes: dict[str, str | None] | None = None,
    ) -> TurnList:
        args = _turn_search(scope, query, limit, query_mode, as_of, current_commit, changed_paths, file_hashes)
        return _mcp_structured(await self.mcp_call("memweave_search_turns", args))

    async def get_task_state(self, scope: ScopeInput) -> TaskStateResult:
        return _mcp_structured(await self.mcp_call("memweave_get_task_state", _scope(scope)))

    async def list_resources(self) -> MCPResourceList:
        return await self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/list", "params": {}})

    async def list_resource_templates(self) -> MCPResourceTemplateList:
        return await self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/templates/list", "params": {}})

    async def read_resource(self, uri: str) -> MCPResourceResult:
        return await self._rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}})

    async def list_prompts(self) -> MCPPromptList:
        return await self._rpc({"jsonrpc": "2.0", "id": 1, "method": "prompts/list", "params": {}})

    async def get_prompt(self, name: str, arguments: Mapping[str, Any] | None = None) -> MCPPromptResult:
        params: JSON = {"name": name}
        if arguments is not None:
            params["arguments"] = dict(arguments)
        return await self._rpc({"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": params})

    async def recall_context(
        self, scope: ScopeInput, query: str, *, query_mode: QueryMode | None = None,
        as_of: datetime | str | None = None, token_budget: int | None = None, limit: int | None = None,
        include_task_state: bool = True, include_dossiers: bool = True, include_scenes: bool = True,
        current_commit: str | None = None, changed_paths: list[str] | None = None,
        file_hashes: dict[str, str | None] | None = None,
    ) -> RecallContextResult:
        return _mcp_structured(await self.mcp_call(
            "memweave_recall_context",
            _recall_args(
                scope, query, query_mode=query_mode, as_of=as_of, token_budget=token_budget,
                limit=limit, include_task_state=include_task_state,
                include_dossiers=include_dossiers, include_scenes=include_scenes,
            ) | _state_args(current_commit, changed_paths, file_hashes),
        ))

    async def get_entity_dossiers(
        self, scope: ScopeInput, *, entity_keys: list[str] | None = None, query: str = "", limit: int = 5,
    ) -> JSON:
        return _mcp_structured(await self.mcp_call(
            "memweave_get_entity_dossiers",
            _dossier_args(scope, entity_keys=entity_keys, query=query, limit=limit),
        ))

    async def search_scenes(self, scope: ScopeInput, query: str = "", *, limit: int = 3) -> JSON:
        return _mcp_structured(await self.mcp_call("memweave_search_scenes", _scene_args(scope, query, limit=limit)))

    async def ingest_agent_event(
        self, scope: ScopeInput, content: str, *, agent_id: str | None = None,
        memory_type: str = "fact", slot_key: str | None = None, value: Any = None,
        expected_version: int = 0, profile_id: str | None = None,
        source_type: SourceType | None = None, external_event_id: str | None = None,
        event_time: str | datetime | None = None, code_anchors: JSON | list[JSON] | None = None,
    ) -> IngestEventResult:
        return _mcp_structured(await self.mcp_call(
            "memweave_ingest_agent_event",
            _ingest_args(
                scope, content, agent_id=agent_id, memory_type=memory_type,
                slot_key=slot_key, value=value, expected_version=expected_version, profile_id=profile_id,
            ) | _event_args(source_type, external_event_id, event_time, code_anchors),
        ))
