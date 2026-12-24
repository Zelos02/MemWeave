"""MCP resource contracts across direct stdio, loopback projects and HTTP authorities."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from memweave import __version__
from memweave.api import mcp_resources as resources
from memweave.api.mcp_server import LEGACY_VERSIONS, MAX_FRAME, MCP_META, MODERN_VERSION, RPCError
from memweave.project_runtime import discover_running_service, project_scope
from memweave.schemas import EventDetails, MemoryDraft, Scope

from test_anchor_verify import repository
from test_auth_rbac import auth, ops_app  # noqa: F401
from test_mcp_http import SCOPE, call, local_app, rpc, storage_app  # noqa: F401
from test_mcp_server import mcp_process
from test_observability import check_prometheus
from test_project_sharing import peer
from test_storage_contract import pg_authority  # noqa: F401
from test_v5_0_mcp_and_integrations import _seed_dossier_and_scene

CAPS = {"tools": {}, "resources": {}, "prompts": {}}
META = {MCP_META + "protocolVersion": MODERN_VERSION, MCP_META + "clientCapabilities": {}}
ROOT = "memweave://"
PREFIX = ROOT + "scopes/research/scientist/calibration/instrument/"
PATHS = ["decisions/current", "decisions/stale", "task/state", "project/overview"]
TEMPLATE = ROOT + "scopes/{tenant_id}/{user_id}/{project_id}/{task_id}/"
MISSING = {"code": -32002, "message": "Resource not found."}


def body(reply, uri):
    item, = reply["result"]["contents"]
    assert set(item) == {"uri", "text", "mimeType"}
    assert item["uri"] == uri and item["mimeType"] == "application/json"
    return json.loads(item["text"])


def read(client, path, meta=None):
    uri = PREFIX + path
    response = rpc(client, "resources/read", {"uri": uri, "_meta": meta or {}})
    assert response.status_code == 200 and len(response.content) < MAX_FRAME
    return body(response.json(), uri)


@pytest.mark.parametrize("version", [*LEGACY_VERSIONS, MODERN_VERSION])
def test_stdio_protocol_and_discovery(tmp_path, version):
    modern = version == MODERN_VERSION
    with mcp_process(tmp_path) as request:
        for method in ("resources/list", "resources/templates/list", "resources/read", "prompts/list", "prompts/get"):
            assert request(method, {})["error"]["code"] == -32600
        if modern:
            hello = request("server/discover", {"_meta": META})["result"]
            assert hello["supportedVersions"] == [MODERN_VERSION, *LEGACY_VERSIONS]
        else:
            hello = request("initialize", dict(protocolVersion=version, capabilities={},
                                               clientInfo={"name": "test", "version": "1"}))["result"]
            assert hello["protocolVersion"] == version
            assert request("resources/list", {})["error"]["code"] == -32600
            request("notifications/initialized", notify=True)
        assert hello["capabilities"] == CAPS

        def invoke(method, **params):
            if modern:
                params["_meta"] = META
            reply = request(method, params)
            if "result" in reply:
                result = reply["result"]
                if modern:
                    assert result["resultType"] == "complete"
                    assert result["_meta"][MCP_META + "serverInfo"] == {"name": "memweave", "version": __version__}
                else:
                    assert "resultType" not in result
            return reply

        assert invoke("resources/list")["result"]["resources"] == []
        templates = invoke("resources/templates/list")["result"]["resourceTemplates"]
        assert [t["uriTemplate"] for t in templates] == [
            *(TEMPLATE + path for path in [*PATHS, "turns/{turn_id}"]), ROOT + "turns/{turn_id}",
        ]
        assert all(t["mimeType"] == "application/json" and t["name"] and t["description"] for t in templates)
        for method in ("resources/list", "resources/templates/list", "prompts/list"):
            assert invoke(method, cursor="next")["error"]["code"] == -32602
        assert invoke("resources/read", uri=ROOT + PATHS[0])["error"]["code"] == -32602
        assert invoke("resources/read", uri=ROOT + "workspace/overview")["error"] == MISSING
        uri = PREFIX + PATHS[0]
        result = body(invoke("resources/read", uri=uri), uri)
        assert result["decisions"] == [] and result["total_count"] == 0 and not result["truncated"]


@pytest.mark.parametrize("uri", [
    None, False, {}, [], "http://task/state", "MEMWEAVE://task/state", ROOT, ROOT + "/task/state",
    ROOT + "task/state#", ROOT + "task/state?session_id=z", PREFIX + "task/state/", PREFIX + "task//state",
    PREFIX + "task/state?extra=y", PREFIX + "task/state?", PREFIX + "task/state?session_id=",
    PREFIX + "task/state?session_id=a&session_id=b", PREFIX + "task/state?session_id=a%2fb",
    PREFIX + "task/state?session_id=x%26y", ROOT + "scopes/a/b/c/task/state", ROOT + "scopes/a//b/c/task/state",
    *(ROOT + "turns/" + suffix for suffix in (
        ".", "..", "%2e.", "%2E%2e", "x%2Fy", "x%5cy", "x\\y", "%00", "%1f", "%7F", "%C2%80",
        "%E2%80%AE", "%e2%81%a6", "\u200f", "\x7f", "\r", "%", "%xz", "%ff", "%c0%af", "%252F",
        "%252e%252e", "%23x", "%3f", "%20x", "\uff0f", "ab" * 65, "界" * 700,
    )),
], ids=lambda x: "long" if isinstance(x, str) and len(x) > 128 else None)
def test_hostile_uri(uri):
    with pytest.raises(RPCError) as error:
        resources.parse_resource_uri(uri, SCOPE)
    assert error.value.code == -32602


def test_uri_canonicalization_and_static_binding(tmp_path):
    assert resources.list_resources({"user_id": "a", "task_id": "b", "project_id": "c"}) == []
    assert resources.parse_resource_uri(PREFIX + "task/state", SCOPE).scope.session_id == SCOPE["session_id"]
    with TestClient(local_app(tmp_path, **{"default_" + k: v for k, v in SCOPE.items()})) as client:
        descriptors = rpc(client, "resources/list").json()["result"]["resources"]
        assert [d["uri"] for d in descriptors] == [ROOT + name for name in PATHS]
        assert all(d["name"] and d["description"] and d["mimeType"] == "application/json" for d in descriptors)
        raw = PREFIX.replace("research", "%72esearch") + "task/%73tate?session_id=新+%20s"
        uri = PREFIX + "task/state?session_id=%E6%96%B0%2B%20s"
        assert body(rpc(client, "resources/read", {"uri": raw}).json(), uri)["scope"]["session_id"] == "新+ s"
        for uri in (ROOT + "task/state%2F", PREFIX + "turns/%00", ROOT + "turns/%zz", ROOT + "turns/%252e"):
            assert rpc(client, "resources/read", {"uri": uri}).json()["error"]["code"] == -32602


def test_resource_provenance_counts_and_remote_staleness(storage_app, monkeypatch, record_property):
    with TestClient(storage_app) as client:
        repo = storage_app.state.repo
        scope = Scope.model_validate(SCOPE)

        def add(text, version):
            return call(client, "ingest_agent_event", dict(
                SCOPE, memory_type="decision", slot_key="engine", content=text, expected_version=version,
                source_type="human_confirmed", code_anchors={"paths": ["src/main.py"]},
                event_time="2025-11-01T04:00:00+00:00",
            ))

        old = add("replaced-value", 0)["source_turn"]
        new = add("Use jade.", 1)
        tid = new["source_turn"]["turn_id"]
        call(client, "ingest_agent_event", dict(SCOPE, memory_type="task_state", slot_key="phase",
                                                content="review now", value="review", expected_version=0))
        _seed_dossier_and_scene(storage_app, SCOPE, entity_key="jade", entity_name="Jade",
                                memory_id=new["memory"]["memory_id"], turn_id=tid,
                                turn_seq=new["source_turn"]["turn_seq"], text="Long private session summary.")
        other = repo.append_user_turn(scope.model_copy(update={"task_id": "foreign"}), "foreign content", 2)
        foreign = repo.append_user_turn(scope.model_copy(update={"tenant_id": "external"}), "foreign content", 2)
        before = repo.iter_turns()
        for hidden in (other.turn_id, foreign.turn_id, old["turn_id"], "absent"):
            uri = PREFIX + "turns/" + hidden
            assert rpc(client, "resources/read", {"uri": uri}).json()["error"] == MISSING
        decision, = read(client, PATHS[0])["decisions"]
        turn = read(client, "turns/" + tid)
        for obj in (decision, turn):
            assert obj["content"] == "Use jade." and obj["source_type"] == "human_confirmed"
            assert obj["recorded_by_agent"] == "recorder" and obj["event_time"].startswith("2025-11-01T04:00:00")
            assert obj["code_anchors"][0]["rel_path"] == "src/main.py"
            assert obj["verification"] == "UNKNOWN" and obj["needs_reverify"] is False
        assert decision["source_turn_id"] == turn["turn_id"] == tid
        assert decision["source_turn_seq"] == turn["turn_seq"] and decision["version"] == 2
        task = read(client, PATHS[2])
        assert task["state"] == {"phase": "review"} and task["version"] == 1
        assert task["scope"] == {**{k: SCOPE[k] for k in resources.DIMENSIONS}, "session_id": "mcp"}
        overview = read(client, PATHS[3])
        assert overview["active_decision_count"] == overview["task_state_version"] == 1
        assert overview["active_memory_count"] == 2 and overview["active_slot_keys"] == ["engine", "phase"]
        assert overview["scene_count"] == overview["dossier_count"] == overview["unverified_decision_count"] == 1
        assert not overview["repo_verified"] and not overview["stale_decision_count"]
        assert all(s not in json.dumps(overview) for s in ("jade", "private session", "replaced-value", tid))
        for meta in ({}, {resources.REPO_KEY: {}}):
            stale = read(client, PATHS[1], meta)
            assert stale["repo_verified"] is False and stale["stale_decisions"] == []
            assert stale["stale_count"] == stale["verified_count"] == 0
            assert stale["total_decisions"] == stale["unverified_count"] == 1
        record_property("remote_unverified", stale["unverified_count"])
        clean = read(client, PATHS[1], {resources.REPO_KEY: {"changed_paths": []}})
        assert clean["verified_count"] == 1 and clean["repo_verified"] and not clean["stale_decisions"]
        dirty = read(client, PATHS[1], {**META, resources.REPO_KEY: {"changed_paths": ["src/main.py"]}})
        assert dirty["stale_decisions"][0]["verification"] == "NEEDS_REVERIFY"
        assert dirty["stale_count"] == 1 and not dirty["verified_count"] and not dirty["unverified_count"]
        assert repo.iter_turns() == before

        # Model an authorized shared record with an uncitable task-local source.
        get = repo.get_visible_memories

        def shared(*args):
            return [m.model_copy(update={"task_id": "hidden", "visibility": "user"}) for m in get(*args)]

        monkeypatch.setattr(repo, "get_visible_memories", shared)
        monkeypatch.setattr(repo, "evidence_details", lambda *a, **kw: pytest.fail("uncitable ID hydrated"))
        shared_row, = read(client, PATHS[0])["decisions"]
        assert shared_row["content"] == "Use jade."
        assert {"source_turn_id", "source_turn_seq", "code_anchors"}.isdisjoint(shared_row)
        assert tid not in json.dumps(shared_row)


def test_redaction_future_and_withdrawal(tmp_path, monkeypatch):
    scope = Scope.model_validate(SCOPE)
    with TestClient(local_app(tmp_path)) as client:
        repo = client.app.state.repo
        monkeypatch.setenv("USERNAME", "synthetic-user")
        private = {"api_key": "opaque-value", "targets": [str(tmp_path), "synthetic-user", "/var/fixture/file"],
                   "nested": {"password": "hidden-value", "item": "Bearer opaque-value"}}
        for kind in ("task_state", "decision"):
            event = call(client, "ingest_agent_event", dict(
                SCOPE, slot_key=kind, memory_type=kind, content="Output " + str(tmp_path), value=private,
                expected_version=0, external_event_id="ignored-" + kind,
            ))
        for path in [*PATHS, "turns/" + event["source_turn"]["turn_id"]]:
            data = json.dumps(read(client, path), ensure_ascii=False)
            assert all(marker not in data for marker in (
                str(tmp_path.name), "synthetic-user", "opaque-value", "hidden-value", "/var/fixture", "ignored-",
            ))
        assert read(client, PATHS[2])["state"]["task_state"]["targets"] == ["[redacted]"] * 3
        for slot in ("tomb", "later"):
            draft = MemoryDraft(content="unseen-" + slot, expected_version=0, memory_type="decision",
                                visibility="task", slot_key=slot)
            source, result = repo.ingest_agent_event(scope, draft, 1)
            with repo._connection(write=True) as db:
                change = "is_tombstone=1" if slot == "tomb" else "valid_from='2999-01-01T00:00:00+00:00'"
                db.execute("UPDATE memories SET " + change + " WHERE memory_id=?", (result.memory.memory_id,))
            uri = PREFIX + "turns/" + source.turn_id
            assert rpc(client, "resources/read", {"uri": uri}).json()["error"] == MISSING
        assert read(client, PATHS[0])["total_count"] == 1
        assert read(client, PATHS[3])["active_memory_count"] == 2


def test_repo_metadata_is_strict_and_does_not_probe(tmp_path, monkeypatch):
    with TestClient(local_app(tmp_path)) as client:
        monkeypatch.setattr("memweave.cli_decisions.project_state", lambda *a: pytest.fail("remote probe"))
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("git on server"))
        for invalid in [None, [], "value", {"unknown": True}, {"current_commit": "bad"},
                        {"changed_paths": ["../private"]}, {"working_changes": ["/private"]},
                        {"file_hashes": {".env.example": None}}, {"changed_paths": ["a\u202eb"]},
                        {"changed_paths": ["file"] * 4097}, {"changes_by_commit": {"a" * 40: ["a"] * 4097}},
                        {"changes_by_commit": {"a" * 40: [], "A" * 40: ["main.py"]}}]:
            reply = rpc(client, "resources/read", {"uri": PREFIX + PATHS[1], "_meta": {resources.REPO_KEY: invalid}})
            assert reply.status_code == 200 and reply.json()["error"]["code"] == -32602
            assert "private" not in reply.text
        assert not read(client, PATHS[1])["repo_verified"]


def test_http_tenant_audit(ops_app, monkeypatch, record_property):
    client = ops_app
    uri = ROOT + "scopes/red/tester/shared/audit/" + PATHS[0]
    assert rpc(client, "resources/read", {"uri": uri}).status_code == 401
    for method in ("resources/list", "resources/templates/list"):
        assert "result" in rpc(client, method, headers=auth("reader")).json()
    allowed = rpc(client, "resources/read", {"uri": uri}, headers=auth("reader"))
    assert allowed.status_code == 200 and body(allowed.json(), uri)["total_count"] == 0
    repo = client.app.state.repo
    monkeypatch.setattr(repo, "_connection", lambda **kw: pytest.fail("read before tenant authorization"))
    for index, (role, tenant) in enumerate([("reader", "blue"), ("operator", "green")], 1):
        target = uri.replace("/red/", "/" + tenant + "/")
        denied = rpc(client, "resources/read", {"uri": target, "_meta": META}, headers=auth(role))
        assert denied.status_code == 403
        assert denied.json() == {"jsonrpc": "2.0", "id": 1, "error": {
            "code": -32003, "message": "Tenant is not authorized.",
        }}
        metrics = client.get("/metrics", headers=auth("operator")).text
        assert f'memweave_auth_rejections_total{{reason="tenant_denied"}} {index}\n' in metrics
        assert metrics.count("# TYPE ") == 7 and "memweave://" not in metrics
        check_prometheus(metrics)
    record_property("read_tenant", "200,403,403;tenant_denied=2;families=7")


def test_project_direct_and_proxy_same_modified_anchor(tmp_path, monkeypatch, record_property):
    root = tmp_path / "project"
    base, _, _ = repository(root)
    home = tmp_path / "runtime"
    monkeypatch.delenv("MEMWEAVE_PROJECT_HOME", raising=False)
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(home))
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    launcher = root / "integrations/codex/launcher.py"
    shutil.copytree(Path(__file__).resolve().parents[1] / "integrations/codex", launcher.parent,
                    ignore=shutil.ignore_patterns("__pycache__"))
    scope = project_scope(root, agent_id="reviewer")

    def control(action):
        subprocess.run([sys.executable, "-B", str(launcher), action], cwd=root, check=True,
                       capture_output=True, timeout=45)

    def inspect(wire):
        assert [d["uri"] for d in wire("resources/list", {})["result"]["resources"]] == [ROOT + p for p in PATHS]
        text = wire("prompts/get", {"name": "reverify-stale"})["result"]["messages"][0]["content"]["text"]
        assert ROOT + PATHS[1] in text
        for field in resources.DIMENSIONS:
            bad = TEMPLATE.format(**{**scope, field: "fore%69gn"}) + PATHS[1]
            assert wire("resources/read", {"uri": bad})["error"] == {
                "code": -32602, "message": "Project scope or client identity mismatch.",
            }
        uri = ROOT + PATHS[1]
        error = wire("resources/read", {"uri": uri, "_meta": {resources.REPO_KEY: {"extra": 1}}})
        assert error["error"]["code"] == -32602
        explicit = wire("resources/read", {"uri": uri, "_meta": {resources.REPO_KEY: {"changed_paths": []}}})
        assert body(explicit, uri)["verified_count"] == 1
        reply = wire("resources/read", {"uri": uri, "_meta": META})
        assert reply["result"]["resultType"] == "complete" and MCP_META + "serverInfo" in reply["result"]["_meta"]
        stale = body(reply, uri)
        assert stale["repo_verified"] and stale["scope"]["session_id"] == "reviewer"
        assert stale["total_decisions"] == stale["stale_count"] == 1
        item, = stale["stale_decisions"]
        assert item["verification"] == "NEEDS_REVERIFY" and item["reasons"] == ["path_changed:app.py"]
        assert item["recorded_by_agent"] == "reviewer"
        scoped = TEMPLATE.format(**scope) + PATHS[1]
        assert body(wire("resources/read", {"uri": scoped}), scoped) == stale
        overview = ROOT + PATHS[3]
        assert body(wire("resources/read", {"uri": overview}), overview)["stale_decision_count"] == 1
        return stale

    with peer(root, "reviewer") as (invoke, wire):
        assert discover_running_service(root) is None
        invoke("ingest_agent_event", content="Use jade.", memory_type="decision", slot_key="engine",
               code_anchors={"paths": ["app.py"], "commit_sha": base}, expected_version=0,
               source_type="human_confirmed")
        (root / "app.py").write_bytes(b"changed locally\n")
        direct = inspect(wire)
    try:
        control("ensure")
        assert discover_running_service(root)
        with peer(root, "reviewer") as (_, wire):
            assert inspect(wire) == direct
            control("stop")
            assert "error" in wire("ping", {})
    finally:
        if (home / "server.json").exists():
            control("stop")
    record_property("project_git", "direct=proxy;NEEDS_REVERIFY;path_changed:app.py;scope_denials=8")


def test_limits_count_whole_set(tmp_path):
    with TestClient(local_app(tmp_path)) as client:
        scope = Scope.model_validate(SCOPE)
        repo = client.app.state.repo
        for n in reversed(range(201)):
            draft = MemoryDraft(content="A choice", memory_type="decision", slot_key=f"choice_{n:03}",
                                visibility="task", expected_version=0)
            details = EventDetails(code_anchors={"paths": ["last.py"]}) if n == 200 else None
            repo.ingest_agent_event(scope, draft, 1, details=details)
        current = read(client, PATHS[0])
        assert current["truncated"] and current["total_count"] == 201
        assert [d["slot_key"] for d in current["decisions"]] == [f"choice_{n:03}" for n in range(200)]
        overview = read(client, PATHS[3])
        assert overview["truncated"] and len(overview["active_slot_keys"]) == 200
        assert overview["active_decision_count"] == 201 and overview["unverified_decision_count"] == 1
        stale = read(client, PATHS[1], {resources.REPO_KEY: {"changed_paths": ["last.py"]}})
        assert stale["total_decisions"] == 201 and stale["stale_decisions"][0]["slot_key"] == "choice_200"


def test_stdio_cancel_and_backpressure(monkeypatch):
    from io import BytesIO
    from queue import Queue
    from types import SimpleNamespace
    from memweave.api.mcp_server import MAX_PENDING, MCPStdio

    async def check():
        started, cancelled = asyncio.Event(), asyncio.Event()
        source, replies = Queue(), Queue()
        server = MCPStdio(SimpleNamespace(tools={}, default_scope={}), "test")

        async def wait(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        class Stream(BytesIO):
            def flush(self):
                replies.put(json.loads(self.getvalue()))
                self.seek(0)
                self.truncate()

        def send(i, method="resources/read", **params):
            frame = dict(method=method, jsonrpc="2.0", params=dict(params, _meta=META))
            if i is not None:
                frame["id"] = i
            source.put(json.dumps(frame).encode() + b"\n")

        monkeypatch.setattr(resources, "read_resource", wait)
        task = asyncio.create_task(server.serve(SimpleNamespace(readline=lambda size: source.get(timeout=10)), Stream()))
        try:
            send(0)
            await asyncio.wait_for(started.wait(), timeout=5)
            for n in range(1, MAX_PENDING):
                send(n)
            send(0)
            send(MAX_PENDING)
            send(101, "ping")
            frames = [await asyncio.to_thread(replies.get, True, 5) for _ in range(3)]
            assert [r["error"]["code"] for r in frames[:2]] == [-32600, -32603]
            assert frames[2]["id"] == 101 and frames[2]["result"]["resultType"] == "complete"
            send(None, "notifications/cancelled", requestId=0)
            await asyncio.wait_for(cancelled.wait(), timeout=5)
        finally:
            source.put(b"")
            await task

    asyncio.run(check())
