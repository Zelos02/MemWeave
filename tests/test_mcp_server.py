import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import AsyncMock

from memweave import __version__
from memweave.core.episodes import EpisodeMatch
from memweave.schemas import Scope

from test_mcp_http import call as http_tool
from test_phase1 import ROOT, call, chat, live_server

MCP_META = "io.modelcontextprotocol/"
MODERN_VERSION = "2026-07-28"
PAPER_SCOPE = {
    "tenant_id": "research-lab", "user_id": "researcher", "project_id": "paper",
    "task_id": "table-review", "session_id": "risk-report", "agent_id": "paper_risk_agent",
}
MAIN_SCOPE = {**PAPER_SCOPE, "session_id": "handoff", "agent_id": "context_manager"}
RISK = "风险发现：表 2 含未匿名化的参与者邮箱。"
TOOLS = {
    "memweave_search_memory", "memweave_search_turns", "memweave_get_task_state", "memweave_update_task_state",
    "memweave_get_task_history", "memweave_get_source_turn", "memweave_ingest_agent_event",
    "memweave_recall_context", "memweave_get_entity_dossiers", "memweave_search_scenes",
    "memweave_analyze_context_relations",
}


@contextmanager
def mcp_process(directory):
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("MEMWEAVE_", "CHAT_", "CONSOLIDATION_", "EMBEDDING_", "QDRANT_", "POSTGRES_"))
    }
    env.update(
        MEMWEAVE_MODE="fake", MEMWEAVE_SQLITE_PATH=str(directory / "memweave.db"),
        MEMWEAVE_QDRANT_PATH=str(directory / "qdrant"), MEMWEAVE_AUTO_CONSOLIDATE="false",
        PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT / "src"), os.environ.get("PYTHONPATH")))),
    )
    path = directory / "mcp.log"
    with path.open("wb") as stderr, ThreadPoolExecutor(max_workers=1) as reader:
        process = subprocess.Popen(
            [sys.executable, "-m", "memweave.api.mcp_server"],
            cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
        )
        next_id = 0

        def request(method, params=None, *, notify=False):
            nonlocal next_id
            next_id += 1
            body = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                body["params"] = params
            if not notify:
                body["id"] = next_id
            process.stdin.write(json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n")
            process.stdin.flush()
            if notify:
                return None
            frame = reader.submit(process.stdout.readline).result(timeout=15)
            assert frame, path.read_text(encoding="utf-8")
            response = json.loads(frame)
            assert response["jsonrpc"] == "2.0" and response["id"] == next_id
            return response

        try:
            yield request
        finally:
            process.stdin.close()
            try:
                result = process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise
            finally:
                process.stdout.close()
            assert result == 0, path.read_text(encoding="utf-8")


def mcp_tool(request, name, arguments, *, is_error=False):
    reply = request("tools/call", {"name": f"memweave_{name}", "arguments": arguments})
    assert "error" not in reply, reply
    result = reply["result"]
    assert result["isError"] is is_error, reply
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def test_phase4_mcp_agent_handoff_with_verbatim_source(tmp_path, monkeypatch):
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    other = {**MAIN_SCOPE, "task_id": "unrelated"}
    with mcp_process(tmp_path) as request:
        hello = request("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "MemWeave integration test", "version": "1"},
        })["result"]
        assert hello["protocolVersion"] == "2025-11-25"
        assert hello["capabilities"] == {"tools": {}, "resources": {}, "prompts": {}}
        assert hello["serverInfo"] == {"name": "memweave", "version": __version__}
        request("notifications/initialized", notify=True)
        tools = request("tools/list")["result"]["tools"]
        assert {tool["name"] for tool in tools} == TOOLS
        ingest = next(tool for tool in tools if tool["name"] == "memweave_ingest_agent_event")
        assert {"agent_id", "expected_version", "content"} <= set(ingest["inputSchema"]["required"])

        handoff = mcp_tool(request, "ingest_agent_event", {
            **PAPER_SCOPE, "content": RISK, "slot_key": "risk_finding", "expected_version": 0,
        })
        event, memory = handoff["source_turn"], handoff["memory"]
        assert event["content"] == RISK and event["session_id"] == "risk-report"
        assert memory["agent_id"] == "paper_risk_agent" and memory["visibility"] == "task"
        assert memory["source_turn_id"] == event["turn_id"] and memory["source_turn_seq"] == event["turn_seq"]
        assert mcp_tool(request, "search_memory", {**MAIN_SCOPE, "query": "风险发现"})["memories"] == [memory]
        assert mcp_tool(request, "search_memory", {**other, "query": "风险发现"})["memories"] == []
        assert mcp_tool(request, "get_source_turn", {**MAIN_SCOPE, "turn_id": event["turn_id"]}) == event
        hidden_source = mcp_tool(request, "get_source_turn", {**other, "turn_id": event["turn_id"]}, is_error=True)
        assert hidden_source == {"error": "Source turn is not visible in this task."}

        first = mcp_tool(request, "update_task_state", {
            **MAIN_SCOPE, "slot_key": "paper_review_stage", "value": "已核对",
            "source_turn_id": event["turn_id"], "source_turn_seq": event["turn_seq"], "expected_version": 0,
        })
        second = mcp_tool(request, "ingest_agent_event", {
            **PAPER_SCOPE, "memory_type": "task_state", "slot_key": "paper_review_stage",
            "content": "收到复核结果，当前待修订。", "value": "待修订", "expected_version": 1,
        })
        state = mcp_tool(request, "get_task_state", MAIN_SCOPE)["task_state"]
        assert state["content_json"]["paper_review_stage"] == "待修订" and state["version"] == 2
        assert second["memory"]["source_turn_id"] != event["turn_id"]
        old_at_time = mcp_tool(request, "search_memory", {
            **MAIN_SCOPE, "query_mode": "as_of", "as_of": first["memory"]["valid_from"], "slot_key": "paper_review_stage",
        })
        assert old_at_time["memories"] == [first["memory"]]
        historical = {**MAIN_SCOPE, "query_mode": "as_of", "as_of": first["memory"]["valid_from"], "query": "风险发现"}
        packet = mcp_tool(request, "recall_context", historical)
        assert packet["task_state"] is None and "Task State (L0)" not in packet["context_markdown"]
        assert not packet["scenes"] and not packet["dossiers"] and packet["citations"]
        assert second["source_turn"]["turn_id"] not in json.dumps(packet)
        assert mcp_tool(request, "search_turns", historical)["turns"] == [event]
        for tool in ("recall_context", "search_memory", "search_turns"):
            invalid = mcp_tool(request, tool, {**historical, "as_of": "2026-12-01T12:00:00"}, is_error=True)
            assert "timezone" in invalid["fields"][0]["message"]
        stale = mcp_tool(request, "update_task_state", {
            **MAIN_SCOPE, "slot_key": "paper_review_stage", "value": "已核对",
            "source_turn_id": event["turn_id"], "source_turn_seq": event["turn_seq"], "expected_version": 2,
        }, is_error=True)
        assert stale["audit"]["action"] == "REJECTED_STALE"
        logs = mcp_tool(request, "get_task_history", {
            **MAIN_SCOPE, "slot_key": "paper_review_stage",
        })["audit_logs"]
        assert {log["action"] for log in logs} == {"ADD", "UPDATE", "REJECTED_STALE"}

    # The embedded index is reopened by a separate process using the same durable storage.
    question = "这项任务的风险发现是什么？请引用原话和 turn_id。"
    with live_server(tmp_path, "mcp-handoff-api") as (client, _):
        assert call(client, "GET", "/turns", params=MAIN_SCOPE)["turns"] == []
        answer = chat(client, question, MAIN_SCOPE)
        assert RISK in answer["assistant_turn"]["content"]
        assert event["turn_id"] in answer["assistant_turn"]["content"]
        injected = answer["telemetry"]["injected"]
        assert any(entry["memory_id"] == memory["memory_id"] for entry in injected)
        assert any(entry["layer"] == "tool" and entry["turn_id"] == event["turn_id"] for entry in injected)
        other_answer = chat(client, question, other)["assistant_turn"]["content"]
        assert "邮箱" not in other_answer and event["turn_id"] not in other_answer


def test_recall_rechecks_paired_and_episode_sources_on_output(api, monkeypatch):
    memory = api.app.state.memory
    repo = memory.repo
    scope = Scope.model_validate(MAIN_SCOPE)
    old = repo.append_user_turn(scope, "old explanation", 2)
    reply = repo.finish_turn(scope, old, "retained answer", 2, enqueue=False)
    late = repo.append_user_turn(scope, "later explanation", 2)
    foreign = repo.append_user_turn(scope.model_copy(update={"task_id": "other"}), "unrelated", 1)
    query = {**MAIN_SCOPE, "query": "retained"}

    def recall(pair, **kwargs):
        # Deliberately return an unsafe pair even though search_joint normally filters it.
        match = EpisodeMatch("window", reply.session_id, (reply, pair))
        monkeypatch.setattr(memory, "search_joint", AsyncMock(return_value=(
            [], [reply, match], {}, {reply.turn_id: pair},
        )))
        return http_tool(api, "recall_context", {**query, **kwargs})

    assert {t["turn_id"] for t in recall(old)["turns"]} == {reply.turn_id, old.turn_id}
    monkeypatch.setattr(repo, "inactive_source_turn_ids", lambda scope, ids: {old.turn_id}.intersection(ids))
    for pair, kwargs in (
        (old, {}), (foreign, {}), (late, {"query_mode": "as_of", "as_of": reply.created_at.isoformat()}),
    ):
        result = recall(pair, **kwargs)
        assert [c["turn_id"] for c in result["citations"]] == [reply.turn_id]
        assert pair.turn_id not in json.dumps(result)
        assert pair.content not in result["context_markdown"]
        assert "[episode] retained answer" in result["context_markdown"]


def test_phase4_modern_mcp_discovery_and_invalid_arguments(tmp_path):
    modern = {"_meta": {
        f"{MCP_META}protocolVersion": MODERN_VERSION,
        f"{MCP_META}clientCapabilities": {},
    }}
    with mcp_process(tmp_path) as request:
        result = request("server/discover", modern)["result"]
        assert result["resultType"] == "complete" and MODERN_VERSION in result["supportedVersions"]
        assert result["capabilities"] == {"tools": {}, "resources": {}, "prompts": {}}
        assert result["_meta"][f"{MCP_META}serverInfo"] == {"name": "memweave", "version": __version__}
        assert request("ping", modern)["result"]["resultType"] == "complete"
        unsupported = request("tools/list", {"_meta": {
            **modern["_meta"], f"{MCP_META}protocolVersion": "1900-01-01",
        }})["error"]
        assert unsupported["code"] == -32022 and MODERN_VERSION in unsupported["data"]["supported"]
        assert request("tools/list", {"_meta": {f"{MCP_META}protocolVersion": MODERN_VERSION}})["error"]["code"] == -32602
        assert {tool["name"] for tool in request("tools/list", modern)["result"]["tools"]} == TOOLS
        malformed = request("tools/call", {
            **modern, "name": "memweave_search_memory", "arguments": {**MAIN_SCOPE, "query_mode": "as_of"},
        })["result"]
        assert malformed["isError"] and "as_of requires a timestamp" in malformed["content"][0]["text"]
        invalid = request("tools/call", {**modern, "name": "missing", "arguments": {}})
        assert invalid["error"]["code"] == -32602
