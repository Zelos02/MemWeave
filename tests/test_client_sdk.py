import asyncio
import json
import shutil
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from memweave import AsyncMemWeaveClient, ChatReply, MemWeaveAPIError, MemWeaveClient, Scope
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.schemas import MemoryWrite


SCOPE = Scope(tenant_id="sdk", user_id="reader", project_id="demo", task_id="first task", session_id="session")
TOKEN = "sdk-test-token"
SOURCE = "项目预算定为5000元。"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_loopback_http_skips_ca_loading_but_fails_closed(host, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:8080")
    monkeypatch.setattr(ssl, "create_default_context", lambda **kw: pytest.fail("unneeded CA loading"))
    original = httpx.Client.__init__
    options = []

    def record(self, **kwargs):
        options.append(kwargs)
        original(self, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", record)
    with MemWeaveClient(f"http://{host}:9876", timeout=4.0) as client:
        assert client._client.timeout == httpx.Timeout(4.0)
        assert not client._client.follow_redirects and not client._client.trust_env
    (kwargs,) = options
    assert kwargs["verify"].verify_mode == ssl.CERT_REQUIRED
    assert kwargs["verify"].check_hostname and not kwargs["verify"].get_ca_certs()


@pytest.mark.parametrize("url", [
    "https://127.0.0.1", "https://localhost", "https://[::1]", "https://service.invalid",
    "http://localhost.invalid", "http://127.0.0.1@service.invalid", "http://127.0.0.2",
    "http://[::ffff:127.0.0.1]", "http://service.invalid/path/localhost",
])
def test_normal_httpx_verification_outside_plain_loopback(url, monkeypatch):
    original = ssl.create_default_context
    contexts = []

    def observe(*args, **kwargs):
        ctx = original(*args, **kwargs)
        contexts.append(ctx)
        return ctx

    monkeypatch.setattr(ssl, "create_default_context", observe)
    with MemWeaveClient(url, trust_env=False) as client:
        assert not client._client.trust_env
    ctx, = contexts
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname and ctx.get_ca_certs()


@pytest.mark.skipif(not shutil.which("openssl"), reason="requires openssl CLI for a temporary self-signed certificate")
def test_https_loopback_rejects_untrusted_certificate(tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    config = tmp_path / "test.cnf"
    config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\n[dn]\n[ext]\nsubjectAltName=IP:127.0.0.1\n")
    subprocess.run(
        ["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert), "-config", str(config)],
        check=True, capture_output=True,
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as pool:
        listener.settimeout(8)

        def handshake():
            with listener.accept()[0] as sock:
                sock.settimeout(5)
                with pytest.raises(ssl.SSLError):
                    server.wrap_socket(sock, server_side=True)

        peer = pool.submit(handshake)
        with MemWeaveClient(f"https://127.0.0.1:{listener.getsockname()[1]}", trust_env=False, timeout=4) as client:
            with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                client.health()
        peer.result(timeout=8)


def _app(tmp_path):
    settings = Settings(mode="fake", sqlite_path=tmp_path / "store.db", qdrant_path=tmp_path / "vectors",
                        auto_consolidate=False, api_key=TOKEN, allowed_tenants=("sdk",))
    return create_app(settings, start_worker=False)


async def _exercise(client, invoke, stream):
    assert await invoke(client.health) == {"status": "ok"}
    assert (await invoke(client.profiles))["default_profile_id"] == "general"

    reply = await invoke(client.chat, SCOPE, SOURCE, profile_id="general")
    assert isinstance(reply, ChatReply)
    assert reply.text and reply.text == reply.assistant_turn["content"]
    assert reply.user_turn["content"] == SOURCE and reply.telemetry
    assert {"delta", "telemetry", "user_turn", "done"} <= {event for event, _ in reply.events}
    turn = {"source_turn_id": reply.user_turn["turn_id"], "source_turn_seq": reply.user_turn["turn_seq"]}

    saved = await invoke(client.update_task_state, SCOPE, "budget", 5000, expected_version=0,
                         profile_id="general", **turn)
    memory = saved["memory"]
    assert memory["value"] == 5000 and memory["version"] == 1
    with pytest.raises(MemWeaveAPIError) as rejected:
        await invoke(client.update_task_state, SCOPE, "budget", 4000, expected_version=0, **turn)
    error = rejected.value
    assert error.status_code == 409
    assert error.detail is error.body["detail"]
    assert error.detail["audit"]["action"] == "REJECTED_STALE"
    assert error.detail["audit"]["source_turn_id"] == turn["source_turn_id"]

    as_of = datetime.fromisoformat(memory["valid_from"])
    results = await invoke(client.search_memories, SCOPE.model_dump(), "预算", query_mode="as_of",
                           as_of=as_of, slot_key="budget", limit=1)
    assert [item["value"] for item in results["memories"]] == [5000]
    history = await invoke(client.get_task_history, SCOPE, slot_key="budget")
    assert {item["action"] for item in history["audit_logs"]} == {"ADD", "REJECTED_STALE"}
    turn_data = await invoke(client.get_source_turn, SCOPE, turn["source_turn_id"])
    assert turn_data["content"] == SOURCE
    with pytest.raises(MemWeaveAPIError) as hidden:
        await invoke(client.get_source_turn, SCOPE.model_copy(update={"task_id": "isolated"}), turn["source_turn_id"])
    assert hidden.value.status_code == 404

    followup = await stream(client, "这个项目现在的预算是多少？")
    assert followup[-1][0] == "done"
    assert any(name == "delta" and "5000" in data["text"] for name, data in followup)
    change = MemoryWrite(expected_version=0, **turn, content="项目代号是苍穹。",
                         slot_key="project_codename", visibility="task", memory_type="fact")
    written = await invoke(client.write_memory, SCOPE, change)
    assert written["memory"]["content"] == change.content
    state = await invoke(client.mcp_call, "memweave_get_task_state", SCOPE.model_dump(), request_id="state")
    assert not state.get("isError")
    assert state["structuredContent"]

    with pytest.raises(MemWeaveAPIError) as disallowed:
        await invoke(client.mcp_call, "memweave_get_task_state", {**SCOPE.model_dump(), "tenant_id": "other"})
    assert disallowed.value.status_code == 403
    assert disallowed.value.detail == "Tenant is not authorized."

    assert (await invoke(client.consolidation_status))["pending"] >= 1
    drained = await invoke(client.consolidate, profile_id="general")
    assert drained["processed"] >= 1 and (await invoke(client.consolidation_status))["pending"] == 0


def test_sync_sdk_with_asgi_transport(tmp_path):
    app = _app(tmp_path)

    async def invoke(function, *args, **kwargs):
        return function(*args, **kwargs)

    async def stream(client, message):
        return list(client.chat_stream(SCOPE, message))

    # As with httpx.ASGITransport itself, the ASGI application's lifespan is caller-owned.
    with TestClient(app), MemWeaveClient(transport=httpx.ASGITransport(app), api_key=TOKEN) as client:
        asyncio.run(_exercise(client, invoke, stream))
    with TestClient(app), MemWeaveClient(transport=httpx.ASGITransport(app)) as unauthenticated:
        assert unauthenticated.health() == {"status": "ok"}
        with pytest.raises(MemWeaveAPIError) as rejected:
            unauthenticated.profiles()
        assert rejected.value.status_code == 401


def test_async_sdk_with_asgi_transport(tmp_path):
    async def run():
        async def invoke(function, *args, **kwargs):
            return await function(*args, **kwargs)

        async def stream(client, message):
            return [frame async for frame in client.chat_stream(SCOPE, message)]

        app = _app(tmp_path)
        async with app.router.lifespan_context(app):
            async with AsyncMemWeaveClient(transport=httpx.ASGITransport(app), api_key=TOKEN) as client:
                await _exercise(client, invoke, stream)
            async with AsyncMemWeaveClient(transport=httpx.ASGITransport(app), api_key="wrong") as rejected:
                with pytest.raises(MemWeaveAPIError) as unauthorized:
                    await rejected.chat(SCOPE, "Wrong bearer")
                assert unauthorized.value.status_code == 401

    asyncio.run(run())


def _frame(name, body):
    return f"event: {name}\r\ndata: {json.dumps(body)}\r\n\r\n"


def test_chat_parses_sse_multiline_data_and_discards_reset_draft():
    sse = ": keepalive\r\n\r\n" + "".join([
        _frame("user_turn", {"id": 1}),
        _frame("delta", {"text": "draft"}),
        _frame("status", {"phase": "tool_call", "reset_draft": True}),
        _frame("delta", {"text": "answer"}),
        _frame("delta", {"text": "!"}),
        'event: telemetry\r\ndata: {"usage":\r\ndata: {"tokens": 7}}\r\n\r\n',
        _frame("done", {"assistant_turn": {"content": "answer!"}}),
    ])

    def respond(request):
        assert request.url.path == "/api/v1/chat/stream"
        assert request.headers["accept"] == "text/event-stream"
        return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})

    def check(reply):
        assert reply.text == "answer!"
        assert reply.user_turn == {"id": 1}
        assert reply.telemetry == {"usage": {"tokens": 7}}
        assert reply.assistant_turn == {"content": "answer!"}
        assert reply.events[1] == ("delta", {"text": "draft"})

    with MemWeaveClient(transport=httpx.MockTransport(respond)) as sync:
        check(sync.chat(SCOPE, "Test", strategy="recent_truncate"))

    async def run():
        async with AsyncMemWeaveClient(transport=httpx.MockTransport(respond)) as client:
            check(await client.chat(SCOPE, "Test"))

    asyncio.run(run())


@pytest.mark.parametrize("case", ("failure", "invalid", "cutoff"))
def test_chat_surfaces_sse_errors_and_missing_completion(case):
    frames = {
        "failure": _frame("error", {"detail": "Chat failed"}),
        "invalid": "event: delta\ndata: broken\n\n",
        "cutoff": _frame("delta", {"text": "incomplete"}),
    }

    def respond(request):
        return httpx.Response(200, text=frames[case], headers={"Content-Type": "text/event-stream"})

    with MemWeaveClient(transport=httpx.MockTransport(respond)) as client:
        if case == "failure":
            assert list(client.chat_stream(SCOPE, "Test")) == [("error", {"detail": "Chat failed"})]
        with pytest.raises(MemWeaveAPIError) as captured:
            client.chat(SCOPE, "Test")
        assert captured.value.status_code == 200
        if case == "failure":
            assert captured.value.detail == "Chat failed"
            assert captured.value.body == {"detail": "Chat failed"}


@pytest.mark.parametrize("failure", ("http", "rpc", "tool"))
def test_mcp_preserves_http_rpc_and_tool_errors(failure):
    def respond(request):
        assert request.url.path == "/mcp"
        assert request.headers["accept"] == "application/json, text/event-stream"
        rpc = json.loads(request.content)
        assert rpc == {"jsonrpc": "2.0", "id": 42, "method": "tools/call",
                       "params": {"name": "sample", "arguments": {"name": "example"}}}
        if failure == "http":
            return httpx.Response(503, text="Temporarily unavailable")
        if failure == "rpc":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 42,
                                             "error": {"code": -32602, "message": "Unknown tool."}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 42,
                                         "result": {"isError": True, "structuredContent": {
                                             "error": "Stale write", "audit": {"action": "REJECTED_STALE"},
                                         }}})

    with MemWeaveClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(MemWeaveAPIError) as caught:
            client.mcp_call("sample", {"name": "example"}, request_id=42)
        error = caught.value
        if failure == "http":
            assert (error.status_code, error.detail, error.body) == (503, "Temporarily unavailable", "Temporarily unavailable")
        elif failure == "rpc":
            assert (error.status_code, error.detail, error.body["error"]["code"]) == (200, "Unknown tool.", -32602)
        else:
            assert error.detail == "Stale write"
            assert error.body["result"]["structuredContent"]["audit"]["action"] == "REJECTED_STALE"


def test_sdk_respects_injected_clients_and_serializes_search_timezone():
    seen = []

    def respond(request):
        seen.append(request)
        assert request.url.host == "memweave.test"
        return httpx.Response(200, json={})

    base = "https://memweave.test/gateway"
    when = datetime(2026, 1, 2, tzinfo=UTC)
    with httpx.Client(base_url=base, transport=httpx.MockTransport(respond), headers={"X-Caller": "sync"}) as http:
        with MemWeaveClient(api_key=TOKEN, client=http) as sync:
            sync.search_memories(SCOPE, "budget", query_mode="as_of", as_of=when)
        assert not http.is_closed and "Authorization" not in http.headers

    async def run():
        async with httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(respond),
                                     headers={"X-Caller": "async"}) as http:
            async with AsyncMemWeaveClient(api_key=TOKEN, client=http) as client:
                await client.search_memories(SCOPE, "budget", query_mode="as_of", as_of=when)
            assert not http.is_closed and "Authorization" not in http.headers

    asyncio.run(run())
    assert [request.headers["x-caller"] for request in seen] == ["sync", "async"]
    for request in seen:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert request.url.path == "/gateway/api/v1/memories/search"
        assert json.loads(request.content)["as_of"] == "2026-01-02T00:00:00+00:00"


def test_owned_clients_close_with_context():
    def respond(request):
        return httpx.Response(200, json={"status": "ok"})

    with MemWeaveClient(transport=httpx.MockTransport(respond)) as sync:
        assert sync.health() == {"status": "ok"}
    with pytest.raises(RuntimeError, match="closed"):
        sync.health()

    async def run():
        async with AsyncMemWeaveClient(transport=httpx.MockTransport(respond)) as client:
            assert await client.health() == {"status": "ok"}
        with pytest.raises(RuntimeError, match="closed"):
            await client.health()

    asyncio.run(run())
