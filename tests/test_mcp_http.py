import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from memweave import __version__
from memweave.api.app import create_app
from memweave.api.mcp_server import MAX_FRAME, MCP_META, MODERN_VERSION
from memweave.config import Settings
from memweave.core.budget import memory_evidence
from memweave.schemas import EntityMention, MemoryWrite, Scope

from test_storage_contract import pg_authority


SCOPE = {
    "tenant_id": "research", "user_id": "scientist", "project_id": "calibration",
    "task_id": "instrument", "session_id": "archive", "agent_id": "recorder",
}


def local_app(path, **settings):
    return create_app(Settings(
        mode="fake", sqlite_path=path / "memory.db", qdrant_path=path / "qdrant",
        auto_consolidate=False, **settings,
    ), start_worker=False)


@pytest.fixture(params=["sqlite", "pgvector"])
def storage_app(tmp_path, request):
    if request.param == "sqlite":
        return local_app(tmp_path)
    authority = request.getfixturevalue("pg_authority")
    return local_app(tmp_path, postgres_dsn=authority.dsn, postgres_schema=authority.schema, vector_backend="pgvector")


def rpc(client, method, params=None, *, request_id=1, headers=None):
    frame = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        frame["id"] = request_id
    if params is not None:
        frame["params"] = params
    return client.post("/mcp", json=frame, headers=headers)


def call(client, name, arguments, *, error=False, status=200):
    reply = rpc(client, "tools/call", {"name": f"memweave_{name}", "arguments": arguments})
    assert reply.status_code == status, reply.text
    body = reply.json()
    assert body["jsonrpc"] == "2.0" and body["id"] == 1
    result = body["result"]
    assert result["isError"] is error
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def test_http_handshake_discovery_and_rest_share_one_memory(tmp_path):
    with TestClient(local_app(tmp_path)) as client:
        hello = rpc(client, "initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
        }).json()["result"]
        assert hello == {
            "protocolVersion": "2025-11-25", "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": "memweave", "version": __version__},
        }
        headers = {"MCP-Protocol-Version": "2025-11-25", "Mcp-Session-Id": "legacy-client-ignorable"}
        accepted = rpc(client, "notifications/initialized", request_id=None, headers=headers)
        assert accepted.status_code == 202 and not accepted.content
        assert "Mcp-Session-Id" not in accepted.headers
        listed = rpc(client, "tools/list", headers=headers)
        assert listed.headers["content-type"] == "application/json"
        tools = {row["name"]: row for row in listed.json()["result"]["tools"]}
        assert len(tools) == 11
        raw = tools["memweave_search_turns"]
        assert raw["annotations"] == {"readOnlyHint": True}
        assert raw["inputSchema"]["properties"]["limit"]["maximum"] == 20
        assert tools["memweave_search_memory"]["inputSchema"]["properties"]["joint"]["default"] is False
        assert rpc(client, "ping", headers=headers).json()["result"] == {}
        modern = rpc(client, "server/discover", {"_meta": {
            f"{MCP_META}protocolVersion": MODERN_VERSION, f"{MCP_META}clientCapabilities": {},
        }}, headers={"MCP-Protocol-Version": MODERN_VERSION}).json()["result"]
        assert modern["resultType"] == "complete" and MODERN_VERSION in modern["supportedVersions"]
        assert modern["_meta"][f"{MCP_META}serverInfo"] == {"name": "memweave", "version": __version__}

        event = call(client, "ingest_agent_event", {
            **SCOPE, "content": "Use the ceramic coating.", "expected_version": 0,
        })
        source = event["source_turn"]
        assert source == client.get(f"/api/v1/turns/{source['turn_id']}", params=SCOPE).json()
        legacy = call(client, "search_memory", {**SCOPE, "query": "ceramic"})
        assert set(legacy) == {"candidates", "memories"} and legacy["memories"] == [event["memory"]]
        assert client.get("/mcp").status_code == 405


@pytest.mark.parametrize(("content", "code"), [
    (b"{", -32700),
    (b"\xff", -32700),
    (b'{"id":1,"jsonrpc":"2.0","method":"ping","params":{"n":NaN}}', -32700),
    (b"[]", -32600),
    (b'{"id":true,"jsonrpc":"2.0","method":"ping"}', -32600),
    (b'{"id":1,"jsonrpc":"2.0","method":"ping","params":[]}', -32602),
])
def test_http_invalid_rpc_frames(tmp_path, content, code):
    with TestClient(local_app(tmp_path)) as client:
        response = client.post("/mcp", content=content, headers={"Content-Type": "application/json"})
        error = response.json()["error"]
        assert error["code"] == code
        assert response.headers["content-type"] == "application/json"


def test_http_size_and_version_headers(tmp_path):
    with TestClient(local_app(tmp_path)) as client:
        too_large = client.post("/mcp", content=b" " * (MAX_FRAME + 1), headers={"Content-Type": "application/json"})
        assert too_large.status_code == 413 and too_large.json()["error"]["code"] == -32600
        unsupported = rpc(client, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
        assert unsupported.status_code == 400 and unsupported.json()["error"]["code"] == -32022
        mismatch = rpc(client, "server/discover", {"_meta": {
            f"{MCP_META}protocolVersion": MODERN_VERSION, f"{MCP_META}clientCapabilities": {},
        }}, headers={"MCP-Protocol-Version": "2025-11-25"})
        assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == -32020


def test_http_auth_is_required_before_tools(tmp_path):
    with TestClient(local_app(tmp_path, api_key="private", allowed_tenants=("research",))) as client:
        for headers in (None, {"Authorization": "Bearer wrong"}):
            denied = rpc(client, "tools/list", headers=headers)
            assert denied.status_code == 401 and denied.headers["WWW-Authenticate"] == "Bearer"
        permitted = rpc(client, "tools/call", {"name": "memweave_get_task_state", "arguments": SCOPE},
                        headers={"Authorization": "Bearer private"})
        assert permitted.status_code == 200 and not permitted.json()["result"]["isError"]
        assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize(("name", "specific"), [
    ("search_memory", {"query": "ceramic", "joint": True}),
    ("search_turns", {"query": "ceramic"}),
    ("get_task_state", {}),
    ("get_task_history", {}),
    ("get_source_turn", {"turn_id": "existing"}),
    ("update_task_state", {"slot_key": "stack", "value": "new", "expected_version": 0,
                           "source_turn_id": "existing", "source_turn_seq": 1}),
    ("ingest_agent_event", {"content": "For another tenant.", "expected_version": 0}),
])
def test_http_allowlist_covers_every_scoped_tool(tmp_path, name, specific):
    app = local_app(tmp_path, allowed_tenants=("research",))
    denied = {**SCOPE, "tenant_id": "other"}
    with TestClient(app) as client:
        result = call(client, name, {**denied, **specific}, error=True, status=403)
        assert result == {"error": "Tenant is not authorized."}
        assert app.state.memory.repo.list_task_turns(Scope.model_validate(denied)) == []


def test_http_tool_profiles_apply_to_ingest_and_state_update(tmp_path):
    app = local_app(tmp_path)
    scope = Scope.model_validate(SCOPE)
    with TestClient(app) as client:
        first = call(client, "ingest_agent_event", {
            **SCOPE, "content": "The backend uses FastAPI.",
            "slot_key": "backend_stack", "value": "FastAPI", "profile_id": "coding", "expected_version": 0,
        })
        assert first["memory"]["slot_key"] == "tech_stack"
        assert first["memory"]["memory_type"] == "task_state"
        assert first["core_block"]["content_json"] == {"tech_stack": "FastAPI"}
        source = app.state.memory.repo.append_user_turn(scope, "Move the backend to Starlette.", 7)
        update = {
            **SCOPE, "slot_key": "backend_stack", "value": "Starlette", "expected_version": 1,
            "source_turn_id": source.turn_id, "source_turn_seq": source.turn_seq,
        }
        second = call(client, "update_task_state", {**update, "profile_id": "coding"})
        assert second["core_block"]["content_json"] == {"tech_stack": "Starlette"}
        assert second["memory"]["slot_key"] == "tech_stack"
        before = app.state.memory.repo.list_task_turns(scope)
        assert call(client, "ingest_agent_event", {
            **SCOPE, "content": "This must not be persisted.", "expected_version": 0, "profile_id": "unknown",
        }, error=True) == {"error": "Unknown profile_id"}
        assert call(client, "update_task_state", {**update, "profile_id": "unknown"}, error=True) == {
            "error": "Unknown profile_id",
        }
        assert app.state.memory.repo.list_task_turns(scope) == before


def test_http_snapshot_across_rest_mcp_and_recall(storage_app, monkeypatch):
    with TestClient(storage_app) as client:
        def ingest(text, version):
            return call(client, "ingest_agent_event", {
                **SCOPE, "memory_type": "task_state", "slot_key": "stage", "value": text,
                "expected_version": version, "content": f"Indigo {text}",
            })

        first = ingest("initial", 0)
        last = ingest("futuremarker", 1)
        query = {**SCOPE, "query": "Indigo"}
        current = call(client, "recall_context", query)
        assert current["task_state"]["content_json"]["stage"] == "futuremarker"
        assert "Task State (L0)" in current["context_markdown"]
        memory = storage_app.state.memory

        def forbidden(*args, **kwargs):
            pytest.fail("a snapshot must not read current-only state or summaries")

        monkeypatch.setattr(memory.repo, "get_core_blocks", forbidden)
        monkeypatch.setattr(memory, "retrieve_entity_dossiers", forbidden)
        monkeypatch.setattr(memory, "retrieve_session_scenes", forbidden)
        when = datetime.fromisoformat(first["memory"]["valid_from"]).astimezone(timezone(timedelta(hours=8)))
        past = {**query, "query_mode": "as_of", "as_of": when.isoformat()}
        path = "/api/v1/memories/search"
        assert client.post(path, json={**past, "as_of": "2026-01-01T12:30"}).status_code == 422
        for fields in ({}, {"slot_key": "stage"}, {"query": ""}):
            args = {**past, **fields}
            outputs = [
                client.post(path, json=args).json(), call(client, "search_memory", args),
                call(client, "search_memory", {**args, "joint": True}),
            ]
            for result in outputs:
                assert result["memories"] == [first["memory"]]
                assert last["memory"]["memory_id"] not in json.dumps(result)
                assert last["source_turn"]["turn_id"] not in json.dumps(result)
                assert "futuremarker" not in json.dumps(result)
        assert call(client, "search_turns", past)["turns"] == [first["source_turn"]]
        packet = call(client, "recall_context", past)
        assert packet["task_state"] is None and packet["dossiers"] == packet["scenes"] == []
        assert "Task State (L0)" not in packet["context_markdown"] and "futuremarker" not in json.dumps(packet)
        assert packet["memories"] == [first["memory"]]
        assert packet["turns"] == [first["source_turn"]]
        assert [c["turn_id"] for c in packet["citations"]] == [first["source_turn"]["turn_id"]]
        boundary = {**past, "as_of": last["memory"]["valid_from"], "slot_key": "stage"}
        assert client.post(path, json=boundary).json()["memories"] == [last["memory"]]
        assert call(client, "search_memory", boundary)["memories"] == [last["memory"]]
        history = client.post(path, json={**query, "query_mode": "history", "slot_key": "stage"}).json()
        assert history["memories"][0]["superseded_by"] == last["memory"]["memory_id"]
        assert history["memories"][1] == last["memory"]


def test_ingest_race_and_rejected_source_after_service_restart(storage_app, monkeypatch):
    query = {**SCOPE, "query": "azurite", "limit": 10}
    with TestClient(storage_app) as client:
        memory = storage_app.state.memory
        indexed = []
        original = memory.index_temporal_target

        def observe(scope, target, **kwargs):
            assert memory.repo.get_source_turn(scope, target.source_turn_id) == kwargs["source"]
            indexed.append(target.source_turn_id)
            return original(scope, target, **kwargs)

        monkeypatch.setattr(memory, "index_temporal_target", observe)
        barrier = Barrier(4)

        def submit(index):
            barrier.wait(timeout=15)
            reply = rpc(client, "tools/call", {"name": "memweave_ingest_agent_event", "arguments": {
                **SCOPE, "memory_type": "fact", "slot_key": "shade", "content": f"azurite variant{index}",
                "expected_version": 0,
            }})
            result = reply.json()["result"]
            body = result["structuredContent"]
            assert result["isError"] == (body["audit"]["action"] == "REJECTED_STALE")
            return body

        with ThreadPoolExecutor(max_workers=barrier.parties) as pool:
            results = list(pool.map(submit, range(barrier.parties)))
        winner, = [r["source_turn"] for r in results if r["audit"]["action"] == "ADD"]
        rejected = [r["source_turn"] for r in results if r["audit"]["action"] == "REJECTED_STALE"]
        assert len(rejected) == 3 and indexed == [winner["turn_id"]]

        def verify(api):
            assert call(api, "search_turns", query)["turns"] == [winner]
            historical = call(api, "search_turns", {**query, "query_mode": "history"})
            assert {t["turn_id"] for t in historical["turns"]} == {t["turn_id"] for t in [winner, *rejected]}
            logs = call(api, "get_task_history", {**SCOPE, "slot_key": "shade"})["audit_logs"]
            assert len(logs) == 4 and sum(log["action"] == "REJECTED_STALE" for log in logs) == 3
            packet = call(api, "recall_context", query)
            joint = call(api, "search_memory", {**query, "joint": True})
            for result in (packet, joint):
                assert winner["turn_id"] in json.dumps(result)
                assert all(t["turn_id"] not in json.dumps(result) and t["content"] not in json.dumps(result)
                           for t in rejected)
            assert call(api, "get_source_turn", {**SCOPE, "turn_id": rejected[0]["turn_id"]}) == rejected[0]

        verify(client)
    with TestClient(storage_app) as restarted:
        verify(restarted)


def test_raw_turn_search_preserves_task_scope_and_suppresses_inactive_sources(storage_app):
    with TestClient(storage_app) as client:
        def add(scope, voltage, version=0):
            return call(client, "ingest_agent_event", {
                **scope, "content": f"Ceramic catalyst calibration {voltage}.", "memory_type": "task_state",
                "slot_key": "voltage", "value": voltage, "expected_version": version,
            })["source_turn"]

        old = add(SCOPE, "900 V")
        current = add(SCOPE, "12 V", 1)
        foreign_task = {**SCOPE, "task_id": "private"}
        hidden = add(foreign_task, "50 V")
        hidden_tenant = add({**SCOPE, "tenant_id": "external"}, "300 V")
        query = {**SCOPE, "session_id": "different-session", "query": "ceramic catalyst"}
        assert call(client, "search_turns", {**query, "limit": 1})["turns"] == [current]
        historic = call(client, "search_turns", {**query, "query_mode": "history", "limit": 20})["turns"]
        assert {row["turn_id"] for row in historic} == {old["turn_id"], current["turn_id"]}
        assert call(client, "search_turns", {**query, **foreign_task})["turns"] == [hidden]
        assert all(row["turn_id"] != hidden_tenant["turn_id"] for row in historic)
        assert call(client, "get_source_turn", {**SCOPE, "turn_id": hidden["turn_id"]}, error=True) == {
            "error": "Source turn is not visible in this task.",
        }


@pytest.mark.parametrize("invalid", [{"query": "   "}, {"limit": "5"}, {"limit": 0}, {"limit": 21}, {"query_mode": "as_of"}])
def test_raw_turn_search_validates_limits_and_mode(tmp_path, invalid):
    with TestClient(local_app(tmp_path)) as client:
        result = call(client, "search_turns", {**SCOPE, "query": "ceramic", **invalid}, error=True)
        assert result["error"] == "Invalid tool arguments."


def test_joint_blank_search_lists_slot_without_dense_retrieval(tmp_path, monkeypatch):
    app = local_app(tmp_path)
    scope = Scope.model_validate(SCOPE)
    with TestClient(app) as client:
        entry = call(client, "ingest_agent_event", {
            **SCOPE, "content": "Calibration took place in the lab.",
            "slot_key": "venue", "value": "lab", "expected_version": 0,
        })
        foreign_scope = scope.model_copy(update={"task_id": "other"})
        repo = app.state.memory.repo
        hidden = repo.append_user_turn(foreign_scope, "Private details about instrument settings.", 6)
        shared = repo.write_memory(foreign_scope, MemoryWrite(
            expected_version=0, source_turn_id=hidden.turn_id, source_turn_seq=hidden.turn_seq,
            content="Use English labels.", slot_key="labels", value="English", visibility="user", memory_type="preference",
        )).memory
        embed = AsyncMock(side_effect=AssertionError("A blank search should not request an embedding"))
        joint_search = AsyncMock(side_effect=AssertionError("A blank search should use the list path"))
        monkeypatch.setattr(app.state.memory.embedding, "embed", embed)
        monkeypatch.setattr(app.state.memory, "search_joint", joint_search)

        found = call(client, "search_memory", {**SCOPE, "joint": True, "slot_key": "venue"})
        assert found["memories"] == [entry["memory"]] and found["turns"] == [entry["source_turn"]]
        assert found["candidates"][0]["turn_id"] == entry["source_turn"]["turn_id"]
        protected = call(client, "search_memory", {**SCOPE, "joint": True, "slot_key": "labels"})
        assert protected["memories"][0]["memory_id"] == shared.memory_id
        assert protected["candidates"][0]["turn_id"] is None and protected["turns"] == []
        assert hidden.turn_id not in json.dumps(protected)
        assert call(client, "search_memory", {**SCOPE, "slot_key": "venue"}) == {
            "candidates": found["candidates"], "memories": found["memories"],
        }
        embed.assert_not_awaited()
        joint_search.assert_not_awaited()


def test_joint_slot_filter_can_select_a_ranked_memory_below_the_mixed_shortlist(tmp_path, monkeypatch):
    app = local_app(tmp_path)
    scope = Scope.model_validate(SCOPE)
    with TestClient(app) as client:
        repo = app.state.memory.repo
        raw = repo.append_user_turn(scope, "Ceramic catalyst archive.", 5)
        source = repo.append_user_turn(scope, "Ceramic target is copper.", 5)
        named = repo.write_memory(scope, MemoryWrite(
            expected_version=0, source_turn_id=source.turn_id, source_turn_seq=source.turn_seq,
            content=source.content, slot_key="target", value="copper", visibility="task", memory_type="task_state",
        ), task_state=True).memory
        other = repo.write_memory(scope, MemoryWrite(
            expected_version=0, source_turn_id=raw.turn_id, source_turn_seq=raw.turn_seq,
            content=raw.content, slot_key="archive", value="yes", visibility="task", memory_type="fact",
        )).memory
        fake_joint = AsyncMock(return_value=(
            [memory_evidence(other), memory_evidence(named)], [other], {source.turn_id: source, raw.turn_id: raw}, {},
        ))
        monkeypatch.setattr(app.state.memory, "search_joint", fake_joint)
        found = call(client, "search_memory", {**SCOPE, "joint": True, "query": "ceramic", "slot_key": "target", "limit": 1})
        assert [row["memory_id"] for row in found["candidates"]] == [named.memory_id]
        assert [row["memory_id"] for row in found["memories"]] == [named.memory_id]
        assert [row["turn_id"] for row in found["turns"]] == [source.turn_id]
        fake_joint.assert_awaited_once()
        assert fake_joint.await_args.kwargs["limit"] == 1
        plain = call(client, "search_memory", {**SCOPE, "query": "ceramic", "slot_key": "target", "limit": 1})
        assert set(plain) == {"candidates", "memories"}
        assert [row["memory_id"] for row in plain["memories"]] == [named.memory_id]
        fake_joint.assert_awaited_once()


def test_joint_http_query_uses_lexical_dense_graph_and_temporal_channels(storage_app):
    scope = Scope.model_validate(SCOPE)
    foreign_scope = scope.model_copy(update={"task_id": "unrelated"})
    with TestClient(storage_app) as client:
        memory = storage_app.state.memory
        repo = memory.repo
        seed = repo.append_user_turn(scope, "Ceramic valve maintenance notes.", 6)
        graph = repo.append_user_turn(scope, "Use a sealed bronze manifold.", 6)
        temporal = repo.append_user_turn(
            scope, "[Recorded session date: 2022/04/15; original speaker: A]\nA unicyclist visited an observatory.", 17,
        )
        hidden = repo.append_user_turn(
            foreign_scope, "[Recorded session date: 2022/04/15; original speaker: A]\nPrivate ceramic valve data.", 17,
        )
        for turn_scope, turn in ((scope, seed), (scope, graph), (foreign_scope, hidden)):
            repo.upsert_entity_links(turn_scope, "turn", turn.turn_id, turn.turn_seq, [
                EntityMention(canonical_name="ceramic valve", norm_key="ceramic valve"),
            ])
        shared = repo.write_memory(foreign_scope, MemoryWrite(
            expected_version=0, source_turn_id=hidden.turn_id, source_turn_seq=hidden.turn_seq,
            content="Ceramic valve labels should use English.",
            slot_key="label_language", value="English", visibility="user", memory_type="preference",
        )).memory
        asyncio.run(memory.index_turns(scope, [seed]))
        asyncio.run(memory.backfill_temporal_index(scope))
        asyncio.run(memory.backfill_temporal_index(foreign_scope))
        found = call(client, "search_memory", {
            **SCOPE, "joint": True, "query": "What happened with the ceramic valve in April 2022?", "limit": 15,
        })
        candidates = {row["turn_id"]: row for row in found["candidates"]}
        assert candidates[seed.turn_id]["fts_rank"] is not None
        assert candidates[seed.turn_id]["dense_rank"] is not None
        assert candidates[graph.turn_id]["graph_rank"] is not None
        assert candidates[temporal.turn_id]["temporal_rank"] is not None
        assert {turn["turn_id"] for turn in found["turns"]} == {seed.turn_id, graph.turn_id, temporal.turn_id}
        [preference] = [row for row in found["memories"] if row["memory_id"] == shared.memory_id]
        assert {"source_turn_id", "source_turn_seq"}.isdisjoint(preference)
        assert hidden.turn_id not in json.dumps(found)
