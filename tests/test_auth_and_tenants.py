import tomllib
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from memweave import __version__
from memweave.api.app import create_app
from memweave.config import Settings


API_KEY = "test-api-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}
SCOPE = {"tenant_id": "alpha", "user_id": "user", "project_id": "project", "task_id": "task", "session_id": "session"}
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def build_app(path, **options):
    return create_app(
        Settings(sqlite_path=path / "memory.db", qdrant_path=path / "vectors", auto_consolidate=False, **options),
        start_worker=False,
    )


@pytest.fixture(scope="module")
def secured(tmp_path_factory):
    app = build_app(tmp_path_factory.mktemp("api-access"), api_key=API_KEY, allowed_tenants=("alpha", "beta"))
    with TestClient(app) as client:
        yield client


def test_access_configuration_defaults_and_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("MEMWEAVE_API_KEY", raising=False)
    monkeypatch.delenv("MEMWEAVE_ALLOWED_TENANTS", raising=False)
    path = tmp_path / "settings.env"
    defaults = Settings.from_env(path)
    assert defaults.api_key == "" and defaults.allowed_tenants == ()
    assert defaults.enable_entity_graph is defaults.enable_temporal_index is True
    path.write_text(f"MEMWEAVE_API_KEY={API_KEY}\nMEMWEAVE_ALLOWED_TENANTS=' alpha, , beta, gamma  , '\n")
    settings = Settings.from_env(path)
    assert settings.api_key == API_KEY and settings.allowed_tenants == ("alpha", "beta", "gamma")
    assert API_KEY not in repr(settings)
    monkeypatch.setenv("MEMWEAVE_ALLOWED_TENANTS", "")
    assert Settings.from_env(path).allowed_tenants == ()


def test_unconfigured_app_keeps_local_access(tmp_path):
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    build_version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert build_version == __version__
    with TestClient(build_app(tmp_path)) as client:
        assert client.get("/api/v1/profiles").status_code == 200
        assert client.get("/api/v1/turns", params=SCOPE).json() == {"turns": []}
        assert client.post("/mcp", json=PING).json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
        assert client.get("/openapi.json").json()["info"]["version"] == __version__


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/api/v1/profiles", None),
    ("POST", "/api/v1/chat/stream", {**SCOPE, "message": "Hello"}),
    ("POST", "/mcp", PING),
])
@pytest.mark.parametrize("authorization", [None, "Basic test-api-key", "Bearer wrong", "Bearer"])
def test_protected_requests_require_bearer(secured, method, path, body, authorization):
    headers = {"Authorization": authorization} if authorization else {}
    reply = secured.request(method, path, json=body, headers=headers)
    assert reply.status_code == 401
    assert reply.headers["WWW-Authenticate"] == "Bearer"
    assert API_KEY not in reply.text


def test_bearer_and_public_entries(secured):
    assert secured.get("/healthz").json() == {"status": "ok"}
    assert secured.get("/").status_code == 200
    assert secured.get("/api/v1/profiles", headers=AUTH).status_code == 200
    assert secured.post("/mcp", json=PING, headers={"Authorization": f"bearer {API_KEY}"}).status_code == 200
    duplicates = [("Authorization", f"Bearer {API_KEY}"), ("Authorization", "Bearer wrong")]
    assert secured.get("/api/v1/profiles", headers=duplicates).status_code == 401
    assert secured.post("/mcp/", json=PING, follow_redirects=False).status_code == 401


WRITE = {"expected_version": 0, "source_turn_id": "source", "source_turn_seq": 1}


@pytest.mark.parametrize(("method", "path", "args"), [
    ("POST", "/api/v1/chat/stream", {"message": "Attempt"}),
    ("POST", "/api/v1/memories", {**WRITE, "content": "Attempt", "visibility": "task", "memory_type": "fact"}),
    ("POST", "/api/v1/memories/search", {"query": "Attempt"}),
    ("PATCH", "/api/v1/tasks/task/state", {**WRITE, "slot_key": "budget", "value": 5000}),
    ("GET", "/api/v1/tasks/task/history", {}),
    ("GET", "/api/v1/turns", {}),
    ("GET", "/api/v1/turns/source", {}),
    ("GET", "/api/v1/sessions/summary", {}),
    ("GET", "/api/v1/tool-results/source", {}),
    ("POST", "/api/v1/admin/compact", {}),
    ("POST", "/api/v1/admin/demo", {}),
])
def test_all_scoped_routes_deny_a_tenant_outside_allowlist(secured, method, path, args):
    payload = {**SCOPE, **args, "tenant_id": "excluded"}
    kwargs = {"params" if method == "GET" else "json": payload}
    reply = secured.request(method, path, headers=AUTH, **kwargs)
    assert reply.status_code == 403
    assert reply.json() == {"detail": "Tenant is not authorized."}


def mcp_turns(scope):
    return {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "memweave_search_turns", "arguments": {**scope, "query": "notes"}}}


def test_mcp_and_rest_reject_default_when_it_is_not_allowed(secured):
    without_tenant = {key: value for key, value in SCOPE.items() if key != "tenant_id"}
    assert secured.get("/api/v1/turns", params=without_tenant, headers=AUTH).status_code == 403
    reply = secured.post("/mcp", json=mcp_turns(without_tenant), headers=AUTH)
    assert reply.status_code == 403
    assert "Tenant is not authorized." in reply.text
    denied = {**SCOPE, "tenant_id": "excluded"}
    assert secured.post("/mcp", json=mcp_turns(denied)).status_code == 401
    assert secured.post("/mcp", json=mcp_turns(denied), headers=AUTH).status_code == 403
    assert secured.post("/mcp", json=mcp_turns(SCOPE), headers=AUTH).status_code == 200


def test_scope_separates_two_allowed_tenants(secured):
    beta = {**SCOPE, "tenant_id": "beta"}
    response = secured.post("/api/v1/chat/stream", json={**beta, "message": "Private blue-ink notes."}, headers=AUTH)
    assert "event: done" in response.text
    beta_turns = secured.get("/api/v1/turns", params=beta, headers=AUTH).json()["turns"]
    source = next(turn["turn_id"] for turn in beta_turns if turn["role"] == "user")
    assert secured.get(f"/api/v1/turns/{source}", params=beta, headers=AUTH).status_code == 200
    assert secured.get(f"/api/v1/turns/{source}", params=SCOPE, headers=AUTH).status_code == 404
    assert "blue-ink" not in secured.post("/mcp", json=mcp_turns(SCOPE), headers=AUTH).text


def test_allowlist_operates_without_a_bearer_key(tmp_path):
    with TestClient(build_app(tmp_path, allowed_tenants=("alpha",))) as client:
        assert client.get("/api/v1/turns", params=SCOPE).status_code == 200
        assert client.get("/api/v1/turns", params={**SCOPE, "tenant_id": "beta"}).status_code == 403
        assert client.post("/mcp", json=mcp_turns(SCOPE)).status_code == 200
        assert client.post("/mcp", json=mcp_turns({**SCOPE, "tenant_id": "beta"})).status_code == 403


def test_mcp_validates_browser_origin_on_an_unkeyed_service(tmp_path):
    with TestClient(build_app(tmp_path), base_url="http://localhost:8000") as client:
        assert client.post("/mcp", json=PING, headers={"Origin": "http://localhost:8000"}).status_code == 200
        assert client.post("/mcp", json=PING, headers={"Origin": "http://untrusted.invalid:8000"}).status_code == 403
        assert client.post("/mcp", json=PING, headers={"Origin": "null"}).status_code == 403
        headers = {"Origin": "http://untrusted.invalid:8000", "Host": "untrusted.invalid:8000"}
        assert client.post("/mcp", json=PING, headers=headers).status_code == 403


def test_mcp_same_origin_on_a_keyed_service(secured):
    assert secured.post("/mcp", json=PING, headers={**AUTH, "Origin": "http://testserver"}).status_code == 200
    assert secured.post("/mcp", json=PING, headers={**AUTH, "Origin": "http://testserver:81"}).status_code == 403
    assert secured.get("/mcp", headers=AUTH).status_code == 405


def test_access_policy_applies_when_app_is_mounted_under_prefix(tmp_path):
    inner = build_app(tmp_path, api_key=API_KEY)

    @asynccontextmanager
    async def lifespan(_outer):
        async with inner.router.lifespan_context(inner):
            yield

    outer = FastAPI(lifespan=lifespan)
    outer.mount("/workspace", inner)
    with TestClient(outer) as client:
        assert client.get("/workspace/api/v1/profiles").status_code == 401
        assert client.post("/workspace/mcp", json=PING).status_code == 401
        assert client.post("/workspace/mcp", json=PING, headers=AUTH).status_code == 200
        assert client.get("/workspace/healthz").status_code == 200
