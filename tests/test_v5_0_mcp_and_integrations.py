import asyncio
import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.api.mcp_server import MCPHttpProxy
from memweave.client import AsyncMemWeaveClient, MemWeaveClient
from memweave.config import Settings
from memweave.integrations import MemWeaveLangGraphMemory, MemWeaveOpenAIAgentsToolkit
from memweave.schemas import (
    DossierPoint,
    EntityDossierSummary,
    ScenePoint,
    Scope,
    SessionSceneSummary,
)

ROOT = Path(__file__).resolve().parent.parent
SCOPE = {
    "tenant_id": "acme",
    "user_id": "alice",
    "project_id": "payments",
    "task_id": "checkout-v2",
    "session_id": "s1",
    "agent_id": "planner",
}


def _app(tmp_path: Path, **overrides):
    return create_app(
        Settings(
            mode="fake",
            sqlite_path=tmp_path / "memory.db",
            qdrant_path=tmp_path / "qdrant",
            auto_consolidate=False,
            enable_entity_dossiers=True,
            enable_session_scenes=True,
            **overrides,
        ),
        start_worker=False,
    )


def _rpc(client: TestClient, method: str, params: dict | None = None, *, request_id: int = 1):
    frame: dict = {"jsonrpc": "2.0", "method": method, "id": request_id}
    if params is not None:
        frame["params"] = params
    return client.post("/mcp", json=frame)


def _call(client: TestClient, name: str, arguments: dict, *, expect_error: bool = False, status: int = 200) -> dict:
    resp = _rpc(client, "tools/call", {"name": f"memweave_{name}", "arguments": arguments})
    assert resp.status_code == status, resp.text
    result = resp.json()["result"]
    assert result["isError"] is expect_error, result
    return result["structuredContent"]


def _seed_dossier_and_scene(app, scope_dict: dict, *, entity_key: str, entity_name: str, memory_id: str, turn_id: str, turn_seq: int, text: str):
    scope = Scope.model_validate(scope_dict)
    repo = app.state.memory.repo
    repo.upsert_entity_dossier(
        scope,
        entity_key=entity_key,
        entity_name=entity_name,
        summary_json=EntityDossierSummary(
            profile_points=[DossierPoint(text=text, memory_ids=[memory_id], source_turn_ids=[turn_id])]
        ),
        source_memory_ids=[memory_id],
        source_turn_ids=[turn_id],
        dirty=False,
    )
    repo.upsert_session_scene(
        scope,
        scope.session_id,
        session_date="2026-05-01",
        title=f"{entity_name} Architecture Review",
        summary_json=SessionSceneSummary(
            title=f"{entity_name} Architecture Review",
            points=[ScenePoint(text=text, source_turn_ids=[turn_id])],
        ),
        source_turn_ids=[turn_id],
        content=f"{entity_name} Architecture Review\n- {text}",
        start_turn_seq=turn_seq,
        end_turn_seq=turn_seq,
        dirty=False,
    )


def test_mcp_v2_recall_dossiers_scenes_and_budget_cap(tmp_path):
    app = _app(tmp_path)
    with TestClient(app) as client:
        ingested = _call(client, "ingest_agent_event", {
            **SCOPE,
            "content": "Caroline chose Stripe for checkout payments and requires idempotency keys.",
            "memory_type": "fact",
            "slot_key": "payment_provider",
            "value": "Stripe",
            "expected_version": 0,
        })
        turn = ingested["source_turn"]
        memory = ingested["memory"]
        _call(client, "update_task_state", {
            **SCOPE,
            "slot_key": "release_gate",
            "value": "idempotency_required",
            "source_turn_id": turn["turn_id"],
            "source_turn_seq": turn["turn_seq"],
            "expected_version": 0,
        })
        _seed_dossier_and_scene(
            app, SCOPE, entity_key="caroline", entity_name="Caroline",
            memory_id=memory["memory_id"], turn_id=turn["turn_id"], turn_seq=turn["turn_seq"],
            text="Caroline owns checkout payments and mandates Stripe idempotency keys.",
        )

        # 1. Dedicated dossier tool
        dossiers_out = _call(client, "get_entity_dossiers", {**SCOPE, "entity_keys": ["Caroline"]})
        assert dossiers_out["stale_filtered_count"] == 0
        assert len(dossiers_out["dossiers"]) == 1
        assert dossiers_out["dossiers"][0]["entity_key"] == "caroline"
        assert dossiers_out["dossiers"][0]["source_turn_ids"] == [turn["turn_id"]]

        # 2. Dedicated scenes tool
        scenes_out = _call(client, "search_scenes", {**SCOPE, "query": "Stripe idempotency"})
        assert scenes_out["stale_filtered_count"] == 0
        assert len(scenes_out["scenes"]) == 1
        assert scenes_out["scenes"][0]["title"] == "Caroline Architecture Review"

        # 3. One-call recall_context packet (L0 + L3 + dossier + scene + citations)
        packet = _call(client, "recall_context", {
            **SCOPE,
            "query": "Describe all of Caroline's checkout payment decisions and constraints",
            "token_budget": 1800,
        })
        assert packet["query_mode"] == "current"
        assert 0 < packet["token_count"] <= 1800
        assert packet["obsolete_filtered_count"] == 0
        assert "idempotency_required" in packet["context_markdown"]
        assert "Stripe" in packet["context_markdown"]
        assert len(packet["dossiers"]) == 1
        assert len(packet["scenes"]) == 1
        assert any(c["turn_id"] == turn["turn_id"] for c in packet["citations"])

        # 4. Tight token_budget is strictly respected
        tight = _call(client, "recall_context", {
            **SCOPE,
            "query": "Describe all of Caroline's checkout payment decisions and constraints",
            "token_budget": 200,
        })
        assert tight["token_count"] <= 200


def test_mcp_v2_zero_obsolete_value_contamination(tmp_path):
    app = _app(tmp_path)
    with TestClient(app) as client:
        first = _call(client, "ingest_agent_event", {
            **SCOPE,
            "content": "Caroline deployed checkout to us-east-1.",
            "memory_type": "task_state",
            "slot_key": "deploy_region",
            "value": "us-east-1",
            "expected_version": 0,
        })
        old_turn = first["source_turn"]
        old_mem = first["memory"]
        _seed_dossier_and_scene(
            app, SCOPE, entity_key="caroline", entity_name="Caroline",
            memory_id=old_mem["memory_id"], turn_id=old_turn["turn_id"], turn_seq=old_turn["turn_seq"],
            text="Caroline deployed checkout to us-east-1.",
        )

        # Supersede deploy_region -> old_turn becomes inactive in current mode
        _call(client, "ingest_agent_event", {
            **SCOPE,
            "content": "Caroline migrated checkout to eu-central-1.",
            "memory_type": "task_state",
            "slot_key": "deploy_region",
            "value": "eu-central-1",
            "expected_version": 1,
        })

        # Force dirty=0 on dossier & scene to simulate stale cache before online purification
        _seed_dossier_and_scene(
            app, SCOPE, entity_key="caroline", entity_name="Caroline",
            memory_id=old_mem["memory_id"], turn_id=old_turn["turn_id"], turn_seq=old_turn["turn_seq"],
            text="Caroline deployed checkout to us-east-1.",
        )

        packet = _call(client, "recall_context", {
            **SCOPE,
            "query": "Describe all of Caroline's deployment region decisions",
            "token_budget": 1800,
        })
        assert "us-east-1" not in packet["context_markdown"]
        assert "eu-central-1" in packet["context_markdown"]
        assert packet["dossiers"] == []
        assert packet["scenes"] == []
        assert packet["obsolete_filtered_count"] >= 1

        # Re-seed stale cache and verify dedicated tools also purge & mark dirty
        _seed_dossier_and_scene(
            app, SCOPE, entity_key="caroline", entity_name="Caroline",
            memory_id=old_mem["memory_id"], turn_id=old_turn["turn_id"], turn_seq=old_turn["turn_seq"],
            text="Caroline deployed checkout to us-east-1.",
        )
        dossiers_out = _call(client, "get_entity_dossiers", {**SCOPE, "entity_keys": ["caroline"]})
        assert dossiers_out["dossiers"] == []
        assert dossiers_out["stale_filtered_count"] == 1

        scenes_out = _call(client, "search_scenes", {**SCOPE, "query": "us-east-1"})
        assert scenes_out["scenes"] == []
        assert scenes_out["stale_filtered_count"] >= 1


def test_mcp_default_scope_and_tenant_enforcement(tmp_path):
    app = _app(
        tmp_path,
        allowed_tenants=("acme",),
        default_tenant_id="acme",
        default_user_id="alice",
        default_project_id="payments",
        default_task_id="checkout-v2",
        default_session_id="ide",
        default_agent_id="claude_code",
    )
    with TestClient(app) as client:
        tools = {t["name"]: t for t in _rpc(client, "tools/list").json()["result"]["tools"]}
        recall_schema = tools["memweave_recall_context"]["inputSchema"]
        assert recall_schema["required"] == ["query"]
        assert recall_schema["properties"]["project_id"]["default"] == "payments"

        # Call ingest & recall using only minimal non-scope arguments
        ingested = _call(client, "ingest_agent_event", {
            "content": "Use PostgreSQL 16 with pgvector for production.",
            "expected_version": 0,
        })
        assert ingested["memory"]["tenant_id"] == "acme"
        assert ingested["memory"]["project_id"] == "payments"

        recalled = _call(client, "recall_context", {"query": "PostgreSQL production"})
        assert "PostgreSQL 16" in recalled["context_markdown"]

        # Explicit unauthorized tenant override is still strictly rejected with 403
        denied = _call(client, "recall_context", {"query": "PostgreSQL", "tenant_id": "rogue"}, expect_error=True, status=403)
        assert "not authorized" in denied["error"].lower()


def test_mcp_http_proxy_bridge_and_unreachable_fallback(tmp_path):
    app = _app(tmp_path)

    async def run_proxy_session():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://memweave.local") as http_client:
                proxy = MCPHttpProxy("http://memweave.local", client=http_client)
                frames = [
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                        "protocolVersion": "2025-11-25", "capabilities": {},
                        "clientInfo": {"name": "proxy-test", "version": "1"},
                    }},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                        "name": "memweave_ingest_agent_event",
                        "arguments": {**SCOPE, "content": "Proxy bridge works lock-free.", "expected_version": 0},
                    }},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                        "name": "memweave_recall_context",
                        "arguments": {**SCOPE, "query": "Proxy bridge"},
                    }},
                ]
                stdin_buf = io.BytesIO(b"".join((json.dumps(f) + "\n").encode("utf-8") for f in frames))
                stdout_buf = io.BytesIO()
                await proxy.serve(stdin_buf, stdout_buf)
                return [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]

    responses = asyncio.run(run_proxy_session())
    # Notification produces no stdout frame -> 4 responses for IDs 1..4
    assert [r["id"] for r in responses] == [1, 2, 3, 4]
    assert len(responses[1]["result"]["tools"]) == 10
    assert "Proxy bridge works lock-free." in responses[3]["result"]["structuredContent"]["context_markdown"]

    # Unreachable server returns clean JSON-RPC error instead of crashing
    async def run_unreachable():
        def fail_handler(_request):
            raise httpx.ConnectError("connection refused")

        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as http_client:
            proxy = MCPHttpProxy("http://127.0.0.1:19999", client=http_client)
            stdin_buf = io.BytesIO(b'{"jsonrpc":"2.0","id":7,"method":"ping","params":{}}\n')
            stdout_buf = io.BytesIO()
            await proxy.serve(stdin_buf, stdout_buf)
            return json.loads(stdout_buf.getvalue().decode("utf-8"))

    err_frame = asyncio.run(run_unreachable())
    assert err_frame["id"] == 7
    assert err_frame["error"]["code"] == -32000
    assert "unreachable" in err_frame["error"]["message"].lower()


def test_sdk_langgraph_and_openai_agents_adapters(tmp_path):
    app = _app(tmp_path)

    async def exercise():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with AsyncMemWeaveClient(base_url="http://memweave.local", transport=transport) as aclient:
                # Async SDK methods
                ingested = await aclient.ingest_agent_event(
                    SCOPE, "Caroline prefers GraphQL pagination with cursors.", slot_key="api_pagination",
                )
                assert ingested["memory"]["slot_key"] == "api_pagination"
                packet = await aclient.recall_context(SCOPE, "GraphQL pagination")
                assert "cursors" in packet["context_markdown"]
                assert await aclient.get_entity_dossiers(SCOPE) == {"dossiers": [], "stale_filtered_count": 0}
                assert await aclient.search_scenes(SCOPE, "pagination") == {"scenes": [], "stale_filtered_count": 0}

                # Async LangGraph node
                lg_async = MemWeaveLangGraphMemory(aclient, SCOPE)
                recall_node = lg_async.as_async_recall_node()
                state_out = await recall_node({
                    "messages": [SimpleNamespace(content="What pagination style does Caroline prefer?")],
                })
                assert "cursors" in state_out["memory_context"]
                assert state_out["memory_context_packet"]["token_count"] <= 1800

                # Async OpenAI Agents toolkit
                oa_async = MemWeaveOpenAIAgentsToolkit(aclient, SCOPE)
                schemas = oa_async.openai_tools()
                assert len(schemas) == 6
                assert {s["function"]["name"] for s in schemas} >= {
                    "memweave_recall_context", "memweave_get_entity_dossiers", "memweave_search_scenes",
                }
                dispatched = await oa_async.adispatch("memweave_recall_context", '{"query": "GraphQL cursors"}')
                assert "cursors" in dispatched["context_markdown"]
                inst = await oa_async.abuild_instructions("You are a coding assistant.", "GraphQL cursors")
                assert "# Grounded Memory (MemWeave)" in inst and "cursors" in inst

    asyncio.run(exercise())

    # Sync client + sync LangGraph & OpenAI Agents adapters
    with TestClient(app):
        pass  # ensure clean DB init
    async def sync_exercise():
        async with app.router.lifespan_context(app):
            with MemWeaveClient(base_url="http://memweave.local", transport=httpx.ASGITransport(app=app)) as client:
                lg = MemWeaveLangGraphMemory(client, SCOPE)
                ingest_node = lg.as_ingest_node()
                ing = ingest_node({"memory_event": "Deployments must run database migrations first."})
                assert ing["memory_ingested"]["memory"]["content"].startswith("Deployments")
                rec_node = lg.as_recall_node()
                rec = rec_node({"messages": [{"role": "user", "content": "database migrations"}]})
                assert "migrations" in rec["memory_context"]

                oa = MemWeaveOpenAIAgentsToolkit(client, SCOPE)
                funcs = oa.function_tools()
                assert len(funcs) == 6
                out = oa.dispatch("memweave_recall_context", {"query": "database migrations"})
                assert "migrations" in out["context_markdown"]

    asyncio.run(sync_exercise())


def test_integration_manifests_and_fail_open_hooks():
    json_files = [
        ROOT / "integrations/claude-code/.mcp.json",
        ROOT / "integrations/claude-code/mcp.stdio-proxy.json",
        ROOT / "integrations/claude-code/settings.hooks.json",
        ROOT / "integrations/cursor/.cursor/mcp.json",
        ROOT / "integrations/antigravity-plugin/plugin.json",
        ROOT / "integrations/antigravity-plugin/mcp.json",
    ]
    for path in json_files:
        assert path.is_file(), f"Missing integration manifest: {path}"
        parsed = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)

    # Both Claude Code hooks must fail open (exit 0) when MemWeave server is offline
    env = {"MEMWEAVE_SERVER_URL": "http://127.0.0.1:19998", "SYSTEMROOT": r"C:\Windows"}
    for hook_rel, payload in (
        ("integrations/claude-code/hooks/session_start_recall.py", {"cwd": str(ROOT), "session_id": "t1"}),
        ("integrations/claude-code/hooks/stop_ingest.py", {
            "cwd": str(ROOT), "session_id": "t1",
            "last_assistant_message": "Locked Stripe idempotency architecture decision for checkout v2.",
        }),
    ):
        proc = subprocess.run(
            [sys.executable, str(ROOT / hook_rel)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stderr

    # Verify stop_hook_active short-circuit and hook module import cleanliness
    spec = importlib.util.spec_from_file_location("stop_ingest", ROOT / "integrations/claude-code/hooks/stop_ingest.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.post_event({"stop_hook_active": True, "last_assistant_message": "x" * 100}) is False
