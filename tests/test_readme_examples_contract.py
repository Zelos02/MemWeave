"""Run the public examples verbatim through local ASGI with real SQLite and MCP."""

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sysconfig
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


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md"])
def test_onboarding_and_portable_stdio(filename, tmp_path):
    md = (ROOT / filename).read_text(encoding="utf-8")
    zh = filename == "README.md"
    sections = md.split("### 方式 " if zh else "### Option ")
    assert len(sections) == 4
    prompt, install, demo = sections[1:]
    assert prompt.startswith("0") and install.startswith("1") and demo.startswith("2")
    assert all(key in prompt for key in (
        "Python 3.11+", ".env", "--clients", "memweave doctor --json", "data_egress.offline_only", "true",
        "独立" if zh else "isolated", "不改当前项目依赖" if zh else "dependencies unchanged",
        "不读写" if zh else "do not read or write"))
    assert prompt.index("memweave init .") < prompt.index("等我确认" if zh else "my approval") < prompt.index("--apply")
    assert all(key in install for key in ("powershell -ExecutionPolicy Bypass -File scripts/install.ps1",
                                          "bash scripts/install.sh", "memweave setup", "Cursor", "PATH"))
    prompts = re.findall(r"^\d\. “([^”]+)”", demo.split("### ")[0], re.M)
    assert len(prompts) == 3
    assert all(word in item for word, item in zip(("Coral", "Jade", "as_of"), prompts))
    assert all(x in md for x in ("--portable", "version-0.11.1-", "`v0.11.1` ·", "`v0.9`",
                                  "`v0.10.0`", "19.934 s", "`v0.11.0` M1", "1,234/1,234"))
    cursor = (ROOT / "integrations/cursor/README.md").read_text("utf8")
    assert "memweave init . --clients cursor --apply" in cursor
    for stale in ("MCP v2", "All 10 MemWeave tools", "[!WARNING]"):
        assert stale not in md and stale not in cursor

    block, = re.findall(r"```json\n(.*?)\n```", md, re.S)
    config = json.loads(block)["mcpServers"]["memweave"]
    scripts = sysconfig.get_path("scripts")
    command = shutil.which(config["command"], path=scripts)
    assert command
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
    env.update(PATH=scripts, MEMWEAVE_PROJECT_HOME=str(tmp_path / "home"), TEMP=str(tmp_path),
               TMP=str(tmp_path), HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONNOUSERSITE="1")
    hello = dict(jsonrpc="2.0", method="initialize", id=1, params={
        "capabilities": {}, "clientInfo": {"name": "readme", "version": "1"}, "protocolVersion": "2025-11-25"})
    process = subprocess.run([command, *config["args"]], cwd=tmp_path, env=env, check=True,
                             input=(json.dumps(hello) + "\n").encode(), capture_output=True, timeout=45)
    result = json.loads(process.stdout)["result"]
    assert result["serverInfo"]["name"] == "memweave" and result["protocolVersion"] == "2025-11-25"
