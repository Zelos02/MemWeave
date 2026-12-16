import importlib
import json
import ssl
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest


@pytest.fixture
def hooks(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations" / "codex"))
    monkeypatch.setattr(importlib.import_module("launcher"), "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("MEMWEAVE_CODEX_TASK_ID", raising=False)
    monkeypatch.setenv("MEMWEAVE_MODE", "fake")
    return importlib.import_module("memory_hooks")


def test_disabled_hooks_do_not_touch_runtime(hooks, tmp_path, monkeypatch):
    importlib.import_module("install_config").disable_config(tmp_path)
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(hooks, "runtime_directory", lambda: runtime)
    payload = {
        "session_id": "session",
        "turn_id": "turn",
        "prompt": "status",
        "last_assistant_message": '```memweave-checkpoint\n{"done":["Verified result"]}\n```',
    }
    for action in ("recall", "prompt", "checkpoint"):
        assert hooks.run(action, payload) == {}
    assert not runtime.exists()


def test_checkpoint_requires_explicit_progress(hooks):
    response = (
        'Example\n```memweave-checkpoint\n{"done":["example"]}\n```\n\n'
        'Actual\n```memweave-checkpoint\n{"verification":["运行验证成功"]}\n```'
    )
    assert hooks._checkpoint({"last_assistant_message": response})["verification"] == ["运行验证成功"]
    assert hooks._checkpoint({"last_assistant_message": response + "\nMore text"}) is None
    assert hooks._checkpoint({"last_assistant_message": response, "stop_hook_active": True}) is None
    assert hooks._checkpoint({
        "last_assistant_message": '```memweave-checkpoint\n{"next_step":["Plan only"]}\n```',
    }) is None


@pytest.mark.parametrize("base_url", ["http://127.0.0.1:7654", "https://localhost:7654", "http://service.invalid"])
def test_prompt_uses_one_direct_client_and_preserves_output(hooks, tmp_path, monkeypatch, base_url):
    service = SimpleNamespace(base_url=base_url, api_key="test-token")
    ensure = Mock(return_value=service)
    monkeypatch.setattr(hooks, "runtime_directory", lambda: tmp_path)
    monkeypatch.setattr(hooks, "ensure_server", ensure)
    create_context = Mock(wraps=ssl.create_default_context)
    monkeypatch.setattr(ssl, "create_default_context", create_context)
    calls = []

    def send(client, request, **kwargs):
        calls.append(client)
        assert str(request.url) == base_url + "/mcp"
        assert request.headers["authorization"] == "Bearer test-token"
        frame = json.loads(request.content)
        assert frame["params"]["name"] == "memweave_search_turns"
        assert frame["params"]["arguments"]["query"] == "check"
        return httpx.Response(200, request=request, json={
            "jsonrpc": "2.0", "id": frame["id"],
            "result": {"structuredContent": {"turns": [{"turn_id": "ref", "content": "证据"}]}},
        })

    monkeypatch.setattr(httpx.Client, "send", send)
    output = hooks.run("prompt", {"session_id": "test", "prompt": " check "})
    ensure.assert_called_once_with(timeout=4.0)
    client, = calls
    assert client.is_closed and not client.trust_env and client.timeout == httpx.Timeout(4.0)
    assert create_context.call_count == int(not base_url.startswith("http://127.0.0.1:"))
    assert output == hooks._context("UserPromptSubmit", "MemWeave 召回证据", {
        "evidence": [{"source_turn_id": "ref", "excerpt": "证据"}],
    })


def test_prompt_timeout_does_not_disclose_credentials(hooks, tmp_path, monkeypatch):
    service = SimpleNamespace(base_url="http://127.0.0.1:7654", api_key="private-token")
    monkeypatch.setattr(hooks, "runtime_directory", lambda: tmp_path)
    monkeypatch.setattr(hooks, "ensure_server", Mock(return_value=service))
    monkeypatch.setattr(httpx.Client, "send", Mock(side_effect=httpx.ReadTimeout(service.api_key)))
    assert hooks.run("prompt", {"prompt": "check"}) == {"systemMessage": "MemWeave 暂时无法连接。"}


def test_failed_checkpoint_sync_is_recoverable_without_duplicate_source(hooks, tmp_path):
    scope = hooks._scope({"session_id": "same-session"})
    journal = hooks.CheckpointJournal(tmp_path / "progress.sqlite3")
    progress = {"done": ["Verified result"]}
    checkpoint_id, added = journal.enqueue(scope, "same-turn", progress)
    assert added
    assert journal.enqueue(scope, "same-turn", progress) == (checkpoint_id, False)

    client = Mock()
    client.search_memories.return_value = {"memories": []}
    client.ingest_agent_event.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        hooks._flush_one(client, journal, scope)
    assert journal.latest(scope)["source_turn_id"] is None

    stored_content = client.ingest_agent_event.call_args.args[1]
    client.mcp_call.return_value = {"structuredContent": {"turns": [{
        "content": stored_content, "session_id": "same-session", "turn_id": "original", "turn_seq": 1,
    }]}}
    client.write_memory.return_value = {"memory": {"slot_key": checkpoint_id, "source_turn_id": "original"}}
    next_session = {**scope, "session_id": "new-session"}
    assert hooks._flush_one(client, journal, next_session) == checkpoint_id
    client.ingest_agent_event.assert_called_once()
    client.write_memory.assert_called_once()
    assert journal.latest(next_session)["source_turn_id"] == "original"
    assert journal.latest({**scope, "task_id": "different-task"}) is None


def test_stop_leaves_checkpoint_for_recall_when_service_is_down(hooks, monkeypatch, tmp_path):
    monkeypatch.setattr(hooks, "runtime_directory", lambda: tmp_path)
    monkeypatch.setattr(hooks, "ensure_server", Mock(side_effect=OSError))
    stop = hooks.run("checkpoint", {
        "session_id": "first", "turn_id": "one",
        "last_assistant_message": '```memweave-checkpoint\n{"done":["保存了进度"]}\n```',
    })
    assert "待同步" in stop["systemMessage"]
    output = hooks.run("recall", {"session_id": "second"})["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    recalled = json.loads(output["additionalContext"].splitlines()[-1])
    assert recalled["pending_sync"] is True
    assert recalled["progress"]["done"] == ["保存了进度"]
