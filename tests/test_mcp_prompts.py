"""Pure prompt rendering on both MCP generations and authenticated HTTP."""

from fastapi.testclient import TestClient
import pytest

from memweave.api.mcp_server import LEGACY_VERSIONS, MODERN_VERSION
from test_auth_rbac import TABLE, auth
from test_mcp_http import SCOPE, local_app, rpc
from test_mcp_resources import META, PATHS, PREFIX, ROOT, TEMPLATE
from test_mcp_server import mcp_process

PROMPTS = {
    "reverify-stale": ({"slot_key": "engine"}, [PATHS[1], "turns/{turn_id}"], "memweave_get_source_turn"),
    "decision-review": ({"topic": "checkout", "slot_key": "engine"}, [PATHS[0]], "memweave_analyze_context_relations"),
    "session-handoff": ({"focus": "delivery"}, [PATHS[3], PATHS[2], PATHS[0]], "next actions"),
}
DIMS = {key: SCOPE[key] for key in ("tenant_id", "user_id", "project_id", "task_id")}


def rendered(result):
    assert result["description"]
    msg, = result["messages"]
    assert msg["role"] == "user" and msg["content"]["type"] == "text"
    text = msg["content"]["text"]
    assert "human confirmation" in text and "secrets" in text and "host paths" in text
    return text


@pytest.mark.parametrize("version", [*LEGACY_VERSIONS, MODERN_VERSION])
def test_list_and_get_both_generations(tmp_path, version):
    with mcp_process(tmp_path) as request:
        extra = {"_meta": META} if version == MODERN_VERSION else {}
        if not extra:
            request("initialize", {"protocolVersion": version, "capabilities": {},
                                   "clientInfo": {"name": "review", "version": "1"}})
            request("notifications/initialized", notify=True)
        prompts = request("prompts/list", extra)["result"]["prompts"]
        assert [p["name"] for p in prompts] == list(PROMPTS)
        assert request("prompts/list", {**extra, "cursor": "page"})["error"]["code"] == -32602
        for row in prompts:
            name = row["name"]
            fields, paths, action = PROMPTS[name]
            assert {p["name"] for p in row["arguments"]} == fields.keys() | DIMS.keys()
            assert all(not p["required"] for p in row["arguments"])
            query = {**extra, "name": name, "arguments": {**fields, **DIMS}}
            result = request("prompts/get", query)["result"]
            assert result == request("prompts/get", {**query, "arguments": {**DIMS, **fields}})["result"]
            assert ("resultType" in result) == bool(extra)
            if extra:
                assert result["resultType"] == "complete" and "_meta" in result
            text = rendered(result)
            assert all(PREFIX + path in text for path in paths)
            assert all(v in text for v in fields.values()) and action in text
            unbound = rendered(request("prompts/get", {**extra, "name": name})["result"])
            assert all(TEMPLATE + path in unbound for path in paths) and "Ask for" in unbound


@pytest.mark.parametrize("bad", [
    {}, {"name": None}, {"name": []}, {"name": "missing"},
    *({"name": "session-handoff", "arguments": args} for args in (
        [], None, "focus", {"slot_key": "extra"}, {"topic": "extra"}, {"tenant_id": "single"},
        {"focus": 7}, {"focus": {}}, {"focus": "x\n"}, {"focus": "\u202e"}, {"focus": "\x7f"},
        {"focus": "x" * 257}, {**DIMS, "project_id": "../bad"}, {**DIMS, "task_id": "a%2fb"},
    )),
])
def test_validation_without_fallback(tmp_path, bad):
    with TestClient(local_app(tmp_path)) as client:
        response = rpc(client, "prompts/get", bad)
        assert response.status_code == 200 and response.json()["error"]["code"] == -32602


def test_read_principal_and_zero_repository_access(tmp_path, monkeypatch):
    config = {"default_" + key: value for key, value in SCOPE.items()}
    with TestClient(local_app(tmp_path, api_tokens=TABLE, **config)) as client:
        repo = client.app.state.repo
        before = repo.iter_turns()
        with monkeypatch.context() as patch:
            patch.setattr(repo, "_connection", lambda **kw: pytest.fail("prompt accessed database"))
            for method in ("prompts/list", "prompts/get"):
                params = {} if method == "prompts/list" else {"name": "decision-review"}
                assert rpc(client, method, params).status_code == 401
                response = rpc(client, method, params, headers=auth("reader"))
                assert response.status_code == 200 and "result" in response.json()
            for name, (fields, paths, _) in PROMPTS.items():
                params = dict(name=name, arguments=fields)
                bound = rendered(rpc(client, "prompts/get", params, headers=auth("reader")).json()["result"])
                assert all(ROOT + path in bound for path in paths)
                params["arguments"] = dict(fields, tenant_id="red")
                scoped = rendered(rpc(client, "prompts/get", params, headers=auth("reader")).json()["result"])
                assert all(PREFIX.replace("/research/", "/red/") + path in scoped for path in paths)
        assert repo.iter_turns() == before == []
