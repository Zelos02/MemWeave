"""Exercise the service, including raw ASGI chunks and unfinished SSE responses."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

from fastapi import Response
from fastapi.testclient import TestClient
import httpx
import pytest

from memweave import import_parse, import_write, project_runtime, studio_write, sync_write
from memweave.api.app import create_app
from memweave.api.http_security import TokenBucketLimiter
from memweave.api.mcp_server import MAX_FRAME
from memweave.auth import AuthPrincipal
from memweave.config import Settings
from memweave.sync_ledger import Invalid


ORIGIN = "https://client.example.org:8443"
ACCOUNTS = json.dumps([dict(id=name, token="synthetic-" + name, tenants=[tenant], role=role)
                       for name, tenant, role in (("first", "single", "read"), ("second", "*", "read"),
                                                  ("operator", "*", "admin"))])


def auth(name):
    return {"Authorization": "Bearer synthetic-" + name}


def service(tmp_path, **options):
    return create_app(Settings(sqlite_path=tmp_path / "http.db", qdrant_path=tmp_path / "vectors", **options),
                      start_worker=False)


def test_security_headers_on_success_error_and_stream(tmp_path, record_property):
    app = service(tmp_path, mode="local", api_tokens=ACCOUNTS)

    @app.get("/explicit")
    async def explicit():
        return Response(headers={"X-Frame-Options": "SAMEORIGIN"})

    @app.get("/error")
    async def error():
        raise RuntimeError("synthetic")

    with TestClient(app, raise_server_exceptions=False) as client:
        for path, code in (("/", 200), ("/studio/studio.js", 200), ("/healthz", 200),
                           ("/api/v1/profiles", 401), ("/missing", 404), ("/error", 500)):
            result = client.get(path)
            assert result.status_code == code
            assert result.headers["x-content-type-options"] == "nosniff"
            assert result.headers["x-frame-options"] == "DENY"
            assert result.headers["referrer-policy"] == "no-referrer"
            if path in ("/", "/studio/studio.js"):
                assert result.headers["content-security-policy"] == (
                    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            else:
                assert "content-security-policy" not in result.headers
        assert client.get("/explicit").headers["X-Frame-Options"] == "SAMEORIGIN"
        record_property("http_controls", "nosniff DENY no-referrer CSP 200,401,404,500")


def test_body_length_and_mcp_own_frame_limit(tmp_path):
    with TestClient(service(tmp_path, mode="local", max_body_bytes=65536)) as client:
        path = "/api/v1/memories/search"
        denied = client.post(path, content=b"x" * 65537)
        assert denied.status_code == 413 and denied.headers["cache-control"] == "no-store"
        assert denied.headers["x-frame-options"] == "DENY"
        assert client.post(path, content=b"{}", headers={"Content-Length": "65537"}).status_code == 413
        assert client.post(path, content=b"{}" + b" " * 65534,
                           headers={"Content-Type": "application/json"}).status_code == 422
        frame = client.post("/mcp", content=b"x" * (MAX_FRAME + 1))
        assert frame.status_code == 413 and frame.json()["error"]["code"] == -32600
        assert 'memweave_auth_rejections_total{reason="body_too_large"} 2\n' in client.get("/metrics").text


@pytest.mark.parametrize("length", [None, b"2"])
def test_untrusted_chunk_stream_stops_early(tmp_path, length, record_property):
    async def send_chunks():
        app = service(tmp_path, mode="local", max_body_bytes=65536)
        headers = [(b"content-type", b"application/json")]
        if length is not None:
            headers.append((b"content-length", length))
        scope = dict(type="http", method="POST", scheme="http", path="/api/v1/memories/search",
                     headers=headers, query_string=b"", client=("127.0.0.1", 4321), http_version="1.1")
        chunks = [b" " * 65536, b"x"]
        replies = []

        async def receive():
            assert chunks, "read beyond first excess byte"
            return dict(type="http.request", body=chunks.pop(0), more_body=True)

        async def send(message):
            replies.append(message)

        async with app.router.lifespan_context(app):
            await app(scope, receive, send)
            assert not chunks and len(replies) == 2 and replies[0]["status"] == 413
            assert dict(replies[0]["headers"])[b"cache-control"] == b"no-store"
            assert 'reason="body_too_large"} 1\n' in app.state.metrics.render()
            record_property("chunked", "413 after 65537 bytes")
    asyncio.run(send_chunks())


def test_lru_bounded_and_atomic(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("memweave.api.http_security.monotonic", lambda: now[0])
    limiter = TokenBucketLimiter(2, max_keys=2)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(limiter.allow, ["a"] * 20))
    assert results.count((True, 0)) == 2 and results.count((False, 30)) == 18
    now[0] += 30
    assert limiter.allow("a") == (True, 0)
    for key in ("b", "a", "c"):
        limiter.allow(key)
    assert list(limiter._buckets) == ["a", "c"]


def test_principal_buckets_and_probe_exemptions(tmp_path, record_property):
    with TestClient(service(tmp_path, mode="local", api_tokens=ACCOUNTS, rate_limit_rpm=1)) as client:
        for who in ("first", "second"):
            assert client.get("/api/v1/profiles", headers=auth(who)).status_code == 200
            denied = client.get("/api/v1/profiles", headers=auth(who))
            assert denied.status_code == 429 and int(denied.headers["retry-after"]) > 0
            assert denied.headers["cache-control"] == "no-store"
        for _ in range(3):
            assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200
        metrics = client.get("/metrics", headers=auth("operator"))
        assert 'memweave_auth_rejections_total{reason="rate_limited"} 2\n' in metrics.text
        record_property("rate", "principal=200,429 x2 probes=200 rate_limited=2")


def test_client_address_buckets_ignore_forwarded_header(tmp_path):
    async def exercise():
        app = service(tmp_path, mode="local", rate_limit_rpm=1)
        async with app.router.lifespan_context(app):
            for host in ("127.0.0.1", "127.0.0.2"):
                transport = httpx.ASGITransport(app=app, client=(host, 1234))
                async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                    assert (await client.get("/api/v1/profiles")).status_code == 200
                    denied = await client.get("/api/v1/profiles", headers={"X-Forwarded-For": "127.0.0.3"})
                    assert denied.status_code == 429 and int(denied.headers["retry-after"]) > 0
    asyncio.run(exercise())


def test_concurrency_held_through_stream_and_released(tmp_path, record_property):
    async def exercise():
        app = service(tmp_path, max_concurrent_requests=1)
        path = "/api/v1/chat/stream"
        payload = dict(user_id="user", project_id="pr", task_id="t", session_id="s", message="Hello")
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(*args, **kwargs):
            yield "start", {}
            entered.set()
            await release.wait()
            yield "end", {}

        async with app.router.lifespan_context(app):
            app.state.chat.events = slow
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
                active = asyncio.create_task(client.post(path, json=payload))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    for route in (path, "/api/v1/context/compare"):
                        denied = await client.post(route, json=payload)
                        assert denied.status_code == 429 and denied.headers["retry-after"] == "1"
                        assert denied.headers["cache-control"] == "no-store"
                    assert (await client.get("/healthz")).status_code == 200
                finally:
                    release.set()
                result = await active
                assert result.status_code == 200 and "event: end" in result.text
                assert (await client.post(path, json=payload)).status_code == 200
                assert 'reason="concurrency_limited"} 2\n' in app.state.metrics.render()
                record_property("concurrency", "SSE=200 busy=429,429 released=200")
    asyncio.run(exercise())


@pytest.mark.parametrize("origin", [
    "*", "https://*", "https://*.example.org", "http://example.org/", "https://example.org/path",
    "http://example.org?", "http://example.org#fragment", "https://user@example.org",
    "http://localhost:65536", "http://localhost:0", "https://localhost:", "file://localhost",
    "https://example.org\\test", "http://bad host", "http://example.org\n", "https://[::1]junk",
    "https://example.org,", "null",
])
def test_reject_unsafe_origin(origin):
    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        Settings.from_mapping({"MEMWEAVE_CORS_ORIGINS": origin})


def test_cors_and_mcp_policy(tmp_path, record_property):
    request = {"Origin": ORIGIN}
    path = "/api/v1/profiles"
    hello = dict(jsonrpc="2.0", id=1, method="initialize",
                 params=dict(protocolVersion="2025-11-25", capabilities={}, clientInfo=dict(name="test", version="1")))
    with TestClient(service(tmp_path, mode="local")) as client:
        assert "access-control-allow-origin" not in client.get(path, headers=request).headers
    settings = Settings.from_mapping({"MEMWEAVE_CORS_ORIGINS": ORIGIN + ", http://[::1]:8080"})
    assert settings.cors_origins == (ORIGIN, "http://[::1]:8080")
    with TestClient(service(tmp_path, mode="local", cors_origins=settings.cors_origins)) as client:
        assert client.post("/mcp", headers=request, json=hello).status_code == 403
    app = service(tmp_path, mode="local", api_tokens=ACCOUNTS, cors_origins=settings.cors_origins)
    with TestClient(app) as client:
        preflight = client.options(path, headers={**request, "Access-Control-Request-Method": "GET"})
        assert preflight.status_code == 204
        assert preflight.headers["Access-Control-Allow-Headers"] == "Authorization, Content-Type, MCP-Protocol-Version"
        assert preflight.headers["Access-Control-Allow-Methods"] == "GET, POST, PATCH, OPTIONS"
        headers = {**request, **auth("first")}
        for resp in (preflight, client.get(path, headers=headers), client.post("/mcp", json=hello, headers=headers)):
            assert resp.status_code in (200, 204)
            assert resp.headers["Access-Control-Allow-Origin"] == ORIGIN and "Origin" in resp.headers["Vary"]
        for origins in ([("Origin", ORIGIN + ".invalid")], [("Origin", ORIGIN)] * 2):
            denied = client.post("/mcp", json=hello, headers=[*auth("first").items(), *origins])
            assert denied.status_code == 403 and "access-control-allow-origin" not in denied.headers
        record_property("cors", "OPTIONS=204 bearer=200 anonymous=403 unmatched=403 duplicate=403")


def test_eval_requires_all_tenants(tmp_path, record_property):
    report = tmp_path / "report.json"
    report.write_text('{"summary":{"ok":true}}', encoding="utf8")
    app = service(tmp_path, mode="local", api_tokens=ACCOUNTS, eval_report=report, phase4_eval_report=report)
    with TestClient(app) as client:
        assert client.get("/api/v1/eval/latest", headers=auth("first")).status_code == 403
        read = client.get("/api/v1/eval/latest", headers=auth("second"))
        assert read.status_code == 200 and read.json()["summary"]["ok"]
        assert 'reason="tenant_denied"} 1\n' in client.get("/metrics", headers=auth("operator")).text
        record_property("eval_policy", "tenant=403 wildcard=200 tenant_denied=1")


@pytest.mark.parametrize("principal", [None, AuthPrincipal("named", "admin", ("*",))])
def test_sync_rejects_non_service_before_read(principal, record_property):
    config = Settings(mode="local", api_key="synthetic", default_project_id="local")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config=config)),
                              state=SimpleNamespace(auth_principal=principal), client=SimpleNamespace(host="127.0.0.1"))
    with pytest.raises(Invalid, match="invalid_service"):
        asyncio.run(sync_write.receive(request))
    record_property("sync_guard", "denied before body")


def test_daemon_import_keeps_auth_rate_and_headers(tmp_path, record_property):
    scope = project_runtime.project_scope(tmp_path, agent_id="import")
    app = service(tmp_path, mode="local", api_key="synthetic-daemon", api_tokens=ACCOUNTS,
                  allowed_tenants=(scope["tenant_id"],), cors_origins=(ORIGIN,), rate_limit_rpm=2,
                  **{"default_" + k: v for k, v in scope.items()})
    item = import_parse.canonical(dict(slot_key="valid", content="Jade"))
    payload = dict({k: scope[k] for k in import_write.SCOPE_FIELDS}, profile="bm25",
                   items=[item], strategy="fail", guards={"decision:valid": None})
    body = json.dumps(payload).encode().ljust(import_write.WIRE_LIMIT)
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert app.state.config.max_body_bytes == 2_097_152 < len(body)

        def post(headers, data, expected):
            result = client.post(import_write.ROUTE, headers={"Origin": ORIGIN, **headers}, content=data)
            assert result.status_code == expected
            assert result.headers["x-content-type-options"] == "nosniff"
            assert result.headers["x-frame-options"] == "DENY"
            assert result.headers["referrer-policy"] == "no-referrer"
            assert result.headers["access-control-allow-origin"] == ORIGIN
            assert "Origin" in result.headers["vary"]
            return result

        post({}, body, 401)
        post(auth("second"), body, 403)
        assert post(auth("daemon"), body + b" ", 409).json() == {"error": "import_unavailable"}
        assert not app.state.repo.iter_turns()
        assert post(auth("daemon"), body, 200).json() == {"written": 1}
        limited = post(auth("daemon"), body, 429)
        assert int(limited.headers["retry-after"]) > 0 and limited.headers["cache-control"] == "no-store"
        assert 'reason="rate_limited"} 1' in app.state.metrics.render()
        assert 'reason="body_too_large"} 0' in app.state.metrics.render()
        record_property("self_bounded", f"wire={len(body)} written=1 overflow=409 auth=401 role=403 rate=429 CORS")


def test_streaming_daemon_limits_are_route_specific(tmp_path, record_property):
    app = service(tmp_path, mode="local", api_key="synthetic-daemon", default_project_id="local",
                  max_body_bytes=65_536, max_concurrent_requests=1)

    async def exercise():
        async def overflow(limit):
            yield b"x" * 65_537
            yield b"x" * (limit - 65_537)
            yield b"x"
            raise AssertionError("read past route limit")

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
            headers = {**auth("daemon"), "Content-Type": "application/json"}
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost", headers=headers) as client:
                for route, size, code in ((import_write.ROUTE, import_write.WIRE_LIMIT, 409),
                                          (sync_write.ROUTE, sync_write.LIMIT * 4, 409),
                                          (studio_write.ROUTE, studio_write.MAX_BODY * 2, 413)):
                    result = await client.post(route, content=overflow(size))
                    assert "content-length" not in result.request.headers
                    assert result.status_code == code and result.headers["x-frame-options"] == "DENY"
                    if route == studio_write.ROUTE:
                        assert result.json()["error"] == "size_limit"
                assert 'reason="body_too_large"} 0' in app.state.metrics.render()
                for method, suffix in (("POST", "/"), ("POST", "/other"), ("PATCH", "")):
                    result = await client.request(method, import_write.ROUTE + suffix, content=b"x" * 65_537)
                    assert result.status_code == 413 and result.json() == {"detail": "body_too_large"}
                record_property("daemon_stream", "chunked import=409 sync=409 studio=413 exact_post_only")

    asyncio.run(exercise())


@pytest.mark.parametrize("mode,project,budget", [
    ("local", "", 1800), ("local", "local", 2000), ("fake", "local", 1800), ("openai", "local", 1800),
])
def test_unmounted_import_uses_global_limit(tmp_path, mode, project, budget, record_property):
    from memweave.core.budget import TokenCounter
    from memweave.core.compactor import FakeCompactor
    from memweave.llm import FakeConsolidator, FakeEmbedding, FakeLLM

    config = Settings(mode=mode, api_key="synthetic-daemon", default_project_id=project,
                      sqlite_path=tmp_path / "http.db", qdrant_path=tmp_path / "vectors", context_budget=budget)
    counter = TokenCounter(offline_only=True)
    app = create_app(config, start_worker=False, llm=FakeLLM(), embedding=FakeEmbedding(),
                     consolidation=FakeConsolidator(counter), compaction=FakeCompactor(counter))
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        routes = {r.path for r in app.routes}
        assert import_write.ROUTE not in routes
        assert (sync_write.ROUTE in routes) == (studio_write.ROUTE in routes) == bool(mode == "local" and project)
        result = client.post(import_write.ROUTE, content=b"x" * (config.max_body_bytes + 1))
        assert result.status_code == 413 and result.json() == {"detail": "body_too_large"}
        assert result.headers["cache-control"] == "no-store" and result.headers["x-frame-options"] == "DENY"
        assert 'reason="body_too_large"} 1' in app.state.metrics.render()
        record_property("unmounted", f"{mode} project={bool(project)} limit={config.max_body_bytes} status=413")
