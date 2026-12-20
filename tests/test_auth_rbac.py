"""Role and tenant checks use synthetic tokens and independent authorities."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from memweave.api.app import create_app
from memweave.auth import TokenRegistry
from memweave.config import Settings
from memweave import project_modes, project_runtime
from test_storage_contract import pg_authority  # noqa: F401


SCOPE = dict(user_id="tester", project_id="shared", task_id="audit", agent_id="agent", session_id="room")
TOKENS = [
    dict(id="reader", token="fixture-reader", role="read", tenants=["red"]),
    dict(id="other", token="fixture-other", role="read", tenants=["blue"]),
    dict(id="writer", token="fixture-writer", role="write", tenants=["red", "blue"]),
    dict(id="operator", token="fixture-operator", role="admin", tenants=["*"]),
    dict(id="limited", token="fixture-limited", role="admin", tenants=["red"]),
]
TABLE = json.dumps(TOKENS)
BACKENDS = (os.environ["MEMWEAVE_TEST_OPS_BACKEND"],) if "MEMWEAVE_TEST_OPS_BACKEND" in os.environ else (
    "sqlite", "postgres")


def auth(name):
    return {"Authorization": "Bearer fixture-" + name}


def frame(name, tenant="red", **kwargs):
    return dict(jsonrpc="2.0", id=1, method="tools/call",
                params=dict(name=name, arguments=dict(SCOPE, tenant_id=tenant, **kwargs)))


@pytest.fixture(params=BACKENDS)
def ops_app(request, tmp_path):
    options = {}
    if request.param == "postgres":
        authority = request.getfixturevalue("pg_authority")
        options.update(postgres_dsn=authority.dsn, postgres_schema=authority.schema, vector_backend="pgvector")
    else:
        assert request.param == "sqlite"
    config = Settings(sqlite_path=tmp_path / "authority.db", qdrant_path=tmp_path / "vectors",
                      auto_consolidate=False, api_tokens=TABLE, api_key="fixture-legacy",
                      allowed_tenants=("red", "blue"), **options)
    with TestClient(create_app(config, start_worker=False)) as client:
        assert client.app.state.metrics.backend == request.param
        yield client


@pytest.mark.parametrize("raw", ["", " ", "[]", "null", "{}", "{", "[true]", "[NaN]",
                                 '[{"id":"one","id":"two","token":"x","role":"read","tenants":["t"]}]'])
def test_bad_inline_data_is_fatal(raw):
    with pytest.raises(ValueError):
        Settings.from_mapping({"MEMWEAVE_API_TOKENS": raw})


@pytest.mark.parametrize("fields", [
    {"id": ""}, {"id": "x" * 129}, {"id": "a b"}, {"id": "legacy_api_key"}, {"id": "a\u200eb"},
    {"id": 1}, {"token": "  "}, {"token": "ok\n"}, {"token": "a b"}, {"token": None},
    {"token": "fixture-legacy"}, {"role": "READ"}, {"role": {}}, {"role": "owner"}, {"tenants": []},
    {"tenants": [""]}, {"tenants": "red"}, {"tenants": [None]}, {"tenants": ["abc\n"]}, {"extra": "invalid"},
])
def test_bad_record_never_opens_service(fields):
    with pytest.raises(ValueError) as exc:
        Settings(api_tokens=json.dumps([{**TOKENS[0], **fields}]), api_key="fixture-legacy")
    assert "fixture-" not in str(exc.value)


@pytest.mark.parametrize("name", ["//remote.invalid/secret", r"\\remote.invalid\secret", "file:///secret",
                                  "https://example.invalid/table", "not-found.json"])
def test_token_file_cannot_fall_back_to_anonymous(tmp_path, name, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        Settings.from_mapping({"MEMWEAVE_API_TOKENS_FILE": name})


def test_secret_file_validated_once_and_legacy_coexists(tmp_path, monkeypatch):
    path = tmp_path / "secret.json"
    path.write_text(TABLE, "utf8")
    config = Settings.from_mapping({"MEMWEAVE_API_KEY": "fixture-legacy", "MEMWEAVE_API_TOKENS_FILE": str(path)})
    assert "fixture-" not in repr(config) and str(path) not in repr(config)
    registry = config.token_registry
    legacy = registry.authenticate("fixture-legacy")
    assert legacy.id == "legacy_api_key" and legacy.allows_role("admin") and legacy.allows_tenant("green")
    with pytest.raises(ValueError):
        Settings(api_tokens=TABLE, api_tokens_file=path)
    path.write_bytes(b"\xff")
    with pytest.raises(ValueError):
        Settings(api_tokens_file=path)
    assert registry.authenticate("fixture-reader").tenants == ("red",)
    for field in ("id", "token"):
        with pytest.raises(ValueError):
            TokenRegistry(api_tokens=json.dumps([TOKENS[0], {**TOKENS[1], field: TOKENS[0][field]}]))
    comparisons = []
    compare = hmac.compare_digest

    def measured(a, b):
        comparisons.append((len(a), len(b)))
        return compare(a, b)

    monkeypatch.setattr(hmac, "compare_digest", measured)
    for token in ("fixture-legacy", "fixture-limited", "wrong"):
        comparisons.clear()
        registry.authenticate(token)
        assert comparisons == [(32, 32)] * (len(TOKENS) + 1)


@pytest.mark.parametrize("source", ["inline", "file", "invalid"])
def test_first_import_doctor_has_no_side_effects(tmp_path, source):
    guard = (Path(__file__).resolve().parents[1] / "scripts/smoke_distribution.py").read_text("utf8")
    guard = guard.split('READ_ONLY = """', 1)[1].split('"""', 1)[0]
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMWEAVE_")}
    if source == "inline":
        env["MEMWEAVE_API_TOKENS"] = TABLE
    else:
        path = tmp_path / "tokens.json"
        path.write_text(TABLE if source == "file" else "fixture-reader", "utf8")
        env["MEMWEAVE_API_TOKENS_FILE"] = str(path)
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", guard, "doctor", "--json"],
                          capture_output=True, cwd=tmp_path, timeout=45, env=env)
    assert proc.returncode == (2 if source == "invalid" else 0)
    assert b"fixture-" not in proc.stdout + proc.stderr and b"tokens.json" not in proc.stdout + proc.stderr
    assert ("error" in json.loads(proc.stdout)) == (source == "invalid")
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}


def test_rest_matrix_and_intersection(ops_app):
    client = ops_app
    assert client.get("/api/v1/profiles").status_code == 401
    headers = [("Authorization", "Bearer fixture-reader"), ("Authorization", "Bearer fixture-operator")]
    assert client.get("/api/v1/profiles", headers=headers).status_code == 401
    for role in ("reader", "writer", "legacy", "operator"):
        assert client.get("/api/v1/profiles", headers=auth(role)).status_code == 200
        status = client.get("/api/v1/admin/consolidation-status", headers=auth(role)).status_code
        assert status == (200 if role in ("legacy", "operator") else 403)
        assert client.get("/api/v1/turns", params=dict(SCOPE, tenant_id="green"), headers=auth(role)).status_code == 403
    for verb in ("POST", "PUT", "DELETE", "PATCH"):
        for route in ("unknown", "admin/future", "sync/decisions", "studio/decision"):
            assert client.request(verb, "/api/v1/" + route, headers=auth("reader")).status_code == 403
            if route != "unknown":
                assert client.request(verb, "/api/v1/" + route, headers=auth("writer")).status_code == 403
    for verb, route in (("POST", "chat/stream"), ("POST", "memories"), ("PATCH", "tasks/audit/state")):
        url = "/api/v1/" + route
        assert client.request(verb, url, json={}, headers=auth("reader")).status_code == 403
        assert client.request(verb, url, json={}, headers=auth("writer")).status_code == 422
    for route in ("memories/search", "context/relations", "context/compare"):
        url = "/api/v1/" + route
        payload = {"message": "offline"} if route == "context/compare" else {}
        assert client.post(url, json=dict(SCOPE, tenant_id="red", **payload), headers=auth("reader")).status_code == 200
        r = client.post(url, json=dict(SCOPE, tenant_id="blue", **payload), headers=auth("reader"))
        assert r.status_code == 403 and r.json() == {"detail": "Tenant is not authorized."}


def test_mcp_denial_precedes_handlers(ops_app, monkeypatch):
    client = ops_app
    tools = client.app.state.mcp.tools
    assert len(tools) == 11 and sum(v.read_only for v in tools.values()) == 9
    for name, tool in tools.items():
        trap = AsyncMock(side_effect=AssertionError("handler reached"))
        monkeypatch.setitem(tools, name, replace(tool, handler=trap))
        extra = {
            "memweave_get_source_turn": dict(turn_id="a"),
            "memweave_search_turns": dict(query="q"),
            "memweave_recall_context": dict(query="q"),
            "memweave_ingest_agent_event": dict(content="item", expected_version=0),
            "memweave_update_task_state": dict(slot_key="build", value="v", expected_version=0,
                                                source_turn_id="turn", source_turn_seq=1),
        }.get(name, {})
        if not tool.read_only:
            denied = client.post("/mcp", json=frame(name, **extra), headers=auth("reader"))
            assert denied.status_code == 403 and denied.json()["error"]["code"] == -32003
        reply = client.post("/mcp", json=frame(name, "green", **extra), headers=auth("operator"))
        assert reply.status_code == 403 and "Tenant is not authorized" in reply.text
        reply = client.post("/mcp", json=frame(name, "blue", **extra), headers=auth("limited"))
        assert reply.status_code == 403
        trap.assert_not_awaited()
    assert not client.app.state.repo.iter_turns()


def test_concurrent_request_identity(ops_app, record_property):
    client = ops_app
    for tenant in ("red", "blue"):
        event = frame("memweave_ingest_agent_event", tenant, content="sharedlexeme " + tenant + "-specific",
                      expected_version=0)
        reply = client.post("/mcp", json=event, headers=auth("writer"))
        assert reply.status_code == 200 and not reply.json()["result"]["isError"]

    def read(i):
        role, tenant = ("reader", "red") if i & 1 else ("other", "blue")
        foreign = "red" if tenant == "blue" else "blue"
        requested = foreign if i & 2 else tenant
        if i & 4:
            wire = frame("memweave_search_turns", requested, query="sharedlexeme")
            result = client.post("/mcp", json=wire, headers=auth(role))
        else:
            result = client.get("/api/v1/turns", params=dict(SCOPE, tenant_id=requested), headers=auth(role))
        assert result.status_code == (403 if i & 2 else 200)
        assert foreign + "-specific" not in result.text
        if not i & 2:
            assert tenant + "-specific" in result.text
        return result.status_code

    with ThreadPoolExecutor(8) as pool:
        outcomes = list(pool.map(read, range(64)))
    assert outcomes.count(200) == outcomes.count(403) == 32
    record_property("isolated_requests", len(outcomes))
    assert not hasattr(client.app.state, "auth_principal")
    assert not hasattr(client.app.state.mcp.memory_tools, "auth_principal")


def test_token_only_origin_default_tenant_and_stdio(tmp_path):
    config = Settings(mode="local", sqlite_path=tmp_path / "isolated.db", api_tokens=TABLE, default_tenant_id="blue")
    with TestClient(create_app(config, start_worker=False)) as client:
        frame_data = frame("memweave_get_task_state")
        del frame_data["params"]["arguments"]["tenant_id"]
        assert client.post("/mcp", json=frame_data).status_code == 401
        assert client.post("/mcp", json=frame_data, headers=auth("reader")).status_code == 403
        assert client.post("/mcp", json=frame_data, headers=auth("other")).status_code == 200
        headers = dict(auth("other"), Origin="https://untrusted.invalid")
        assert client.post("/mcp", json=frame_data, headers=headers).status_code == 403
        assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           headers=auth("reader")).status_code == 200
        handler = client.app.state.mcp
        value, denied = asyncio.run(handler.dispatch("ping", {}, legacy_version=None))
        assert value == {} and not denied


def test_internal_routes_remain_bound_to_project(tmp_path):
    scope = project_runtime.project_scope(tmp_path)
    config = Settings(mode="local", sqlite_path=tmp_path / "daemon.db", api_key="fixture-legacy",
                      api_tokens=TABLE, allowed_tenants=("codex",),
                      **{"default_" + k: v for k, v in scope.items()})
    assert project_modes.offline_profile(config) == "bm25"
    with TestClient(create_app(config, start_worker=False)) as client:
        for path in ("/api/v1/sync/decisions", "/api/v1/studio/decision"):
            for name in ("reader", "writer", "limited"):
                assert client.post(path, headers=auth(name), json={}).status_code == 403
