"""Run the public examples verbatim through local ASGI with real SQLite and MCP."""

import json
from pathlib import Path
import re
import socket
import threading

import pytest


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "integrations/antigravity-plugin"


def _isolate_network(monkeypatch):
    # Windows asyncio uses a short-lived loopback socketpair to wake its own event loop.
    internal = threading.local()
    pair = socket.socketpair

    def socketpair(*args, **kwargs):
        internal.pair = True
        try:
            return pair(*args, **kwargs)
        finally:
            internal.pair = False

    def guard(method):
        def wrapped(*args, **kwargs):
            if not getattr(internal, "pair", False):
                pytest.fail(f"Unexpected network call: {method.__name__}")
            return method(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(socket, "socketpair", socketpair)
    for name in ("connect", "connect_ex", "bind", "listen", "sendto"):
        monkeypatch.setattr(socket.socket, name, guard(getattr(socket.socket, name)))
    for name in ("getaddrinfo", "create_connection", "create_server"):
        monkeypatch.setattr(socket, name, guard(getattr(socket, name)))


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md"])
def test_readme_local_sdk(filename, tmp_path, monkeypatch):
    md = (ROOT / filename).read_text(encoding="utf-8")
    for stale in ("formatted_context", "MCP v2", "Near-SOTA", "准一线", "[!WARNING]"):
        assert stale not in md
    for required in ("Apache-2.0", "memweave doctor", "smoke_local.py --summary", "3.80×",
                     "98.87%", "¥0.885", "¥0.233", "¥1.398", "¥2.358", "503 local_mode_unsupported",
                     "41/43", "docs/BENCHMARKS_V09.md", "MCP · 11 Tools · HTTP & stdio",
                     "memweave init . --apply", "Codex ↔ Antigravity", "Start MemWeave.cmd",
                     "memweave-mcp --project . --agent-id antigravity", "memweave decisions --project . --verify",
                     "MemWeave Studio", "http://127.0.0.1:8000/"):
        assert required in md
    config, = re.findall(r"```json\n(.*?)\n```", md, re.S)
    assert len(config.splitlines()) == 5
    assert json.loads(config) == json.loads((PLUGIN / "mcp.json").read_text(encoding="utf-8"))
    assert json.loads(config)["mcpServers"]["memweave"] == {
        "command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]
    }
    snippet, = re.findall(r"```python\n(.*?)\n```", md, re.S)
    assert snippet.splitlines()[1] == 'with MemWeaveClient.local("pearl-demo.sqlite3") as client:'
    monkeypatch.chdir(tmp_path)
    _isolate_network(monkeypatch)
    exec(compile("\n".join(snippet.splitlines()[:3]), filename, "exec"), {})
    db = tmp_path / "pearl-demo.sqlite3"
    assert db.is_file()
    for replay in (False, True):
        result = {}
        exec(compile(snippet, filename, "exec"), result)
        packet = result["packet"]
        current = packet["context_markdown"]
        then = result["past"]["context_markdown"]
        assert "Jade" in current and "Coral" not in current
        assert "Coral" in then and "Jade" not in then
        assert result["first"]["source_turn"]["source_type"] == "human_confirmed"
        assert result["source"] == result["corrected"]["source_turn"]
        assert result["source"]["turn_id"] == packet["citations"][0]["turn_id"]
        assert result["source"]["source_type"] == "assistant_checkpoint"
        assert result["source"]["code_anchors"][0]["rel_path"] == "src/build.py"
        assert packet["needs_reverify"] and "[NEEDS_REVERIFY: path_changed:src/build.py" in current
        assert result["corrected"].get("idempotent_replay", False) is replay
    db.rename(tmp_path / "released.db")


def test_antigravity_project_instructions():
    for relative in ("README.md", "mcp.json", "skills/memweave-memory/SKILL.md"):
        text = (PLUGIN / relative).read_text(encoding="utf-8")
        for stale in ("MCP v2", "token_budget: 1800", "127.0.0.1:8000"):
            assert stale not in text
        if relative.endswith(".md"):
            assert all(field in text for field in ("source_type", "code_anchors", "needs_reverify"))
