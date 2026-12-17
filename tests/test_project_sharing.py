"""Gate 3. Real project stdio processes with and without a Codex loopback daemon."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from memweave.project_runtime import discover_running_service, project_id, project_scope, runtime_directory
from test_anchor_verify import repository

ROOT = Path(__file__).resolve().parents[1]


def cli(*args, check=True):
    return subprocess.run([sys.executable, "-B", "-m", "memweave", *map(str, args)],
                          capture_output=True, timeout=30, check=check)


@contextmanager
def peer(root, agent):
    command = [sys.executable, "-B", "-m", "memweave.api.mcp_server", "--project", str(root), "--agent-id", agent]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pool = ThreadPoolExecutor(1)

    def request(method, params, notify=False):
        frame = dict(jsonrpc="2.0", method=method, params=params)
        if not notify:
            frame["id"] = 1
        proc.stdin.write(json.dumps(frame).encode() + b"\n")
        proc.stdin.flush()
        if not notify:
            raw = pool.submit(proc.stdout.readline).result(30)
            assert raw, "stdio peer exited"
            return json.loads(raw)

    def invoke(name, **args):
        result = request("tools/call", {"name": "memweave_" + name, "arguments": args})["result"]
        assert not result["isError"], result
        return result["structuredContent"]

    try:
        hello = request("initialize", dict(protocolVersion="2025-11-25", capabilities={},
                                           clientInfo={"name": agent, "version": "1"}))
        assert hello["result"]["protocolVersion"] == "2025-11-25"
        request("notifications/initialized", {}, True)
        yield invoke, request
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            pool.shutdown()
            proc.stdout.close()
            proc.stderr.close()


@pytest.mark.parametrize("daemon", [False, True], ids=["wal", "proxy"])
def test_two_project_agents(tmp_path, monkeypatch, daemon):
    root = tmp_path / "project"
    base, _, _ = repository(root)
    home = tmp_path / "runtime"
    monkeypatch.delenv("MEMWEAVE_PROJECT_HOME", raising=False)
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(home))
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    launcher = root / "integrations/codex/launcher.py"

    def control(action):
        subprocess.run([sys.executable, "-B", str(launcher), action], cwd=root, check=True,
                       timeout=40, capture_output=True)

    if daemon:
        shutil.copytree(ROOT / "integrations/codex", launcher.parent, ignore=shutil.ignore_patterns("__pycache__"))
    try:
        if daemon:
            control("ensure")
            service = discover_running_service(root)
            assert service and service.api_key not in repr(service)
            assert discover_running_service(root, "fake") is None
        with peer(root, "antigravity") as (anti, wire), peer(root, "codex") as (codex, _):
            assert ("server.json" in {p.name for p in home.iterdir()}) is daemon
            assert (home / "local/memweave.sqlite3").is_file()
            assert "error" in wire("tools/call", {"name": "memweave_search_memory", "arguments": {"project_id": "other"}})
            props = wire("tools/list", {})["result"]["tools"][0]["inputSchema"]["properties"]
            assert props["agent_id"]["default"] == "antigravity"
            decision = dict(slot_key="engine", memory_type="decision",
                            code_anchors={"paths": ["app.py"], "commit_sha": base})
            first = anti("ingest_agent_event", **decision, expected_version=0, content="saffronmarker Coral",
                         source_type="human_confirmed", external_event_id="initial")
            source = codex("get_source_turn", turn_id=first["source_turn"]["turn_id"])
            assert source["recorded_by_agent"] == "antigravity" and source["source_type"] == "human_confirmed"
            assert source["code_anchors"][0]["rel_path"] == "app.py"
            packet = codex("recall_context", query="saffronmarker")
            assert "Coral" in packet["context_markdown"] and packet["turns"][0]["source_type"] == "human_confirmed"
            second = codex("ingest_agent_event", **decision, expected_version=1, content="saffronmarker Jade",
                           source_type="assistant_checkpoint")
            assert second["memory"]["version"] == 2
            assert second["memory"]["recorded_by_agent"] == "codex"
            (root / "app.py").write_bytes(b"updated but not committed\n")
            current = anti("search_memory", slot_key="engine")["memories"]
            assert len(current) == 1 and current[0]["source_type"] == "assistant_checkpoint"
            assert current[0]["needs_reverify"] and "path_changed:app.py" in current[0]["reasons"]
            packet = anti("recall_context", query="saffronmarker")
            assert "NEEDS_REVERIFY" in packet["context_markdown"] and "Coral" not in packet["context_markdown"]
            if daemon:
                control("stop")
                # An existing proxy loses its endpoint. A direct WAL reader would still answer.
                assert "error" in wire("ping", {})
    finally:
        if daemon and (home / "server.json").exists():
            control("stop")


def test_paths_and_untrusted_descriptor(tmp_path, monkeypatch):
    root = tmp_path / "nested"
    root.mkdir()
    expected = "project-" + hashlib.sha256(os.fsencode(os.path.normcase(root.resolve()))).hexdigest()[:16]
    assert expected == project_id(root / ".") == project_scope(root)["project_id"]
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(tmp_path / "fallback"))
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path))
    assert runtime_directory(root) == tmp_path
    monkeypatch.setattr("memweave.project_runtime.control", lambda *_: pytest.fail("Unsafe discovery"))
    for patch in (dict(project_id="other"), dict(port=True), dict(port=65536), dict(key="short"), dict(mode="fake")):
        meta = dict(project_id=expected, port=1, mode="local", key="a"*64, instance="b"*32)
        (tmp_path / "server.json").write_text(json.dumps({**meta, **patch}))
        assert discover_running_service(root) is None


@pytest.mark.parametrize("failure", ["path", "flush", "link", "replace", "changed"])
def test_init_failure_leaves_no_staging_file(tmp_path, monkeypatch, failure):
    from memweave import cli_init

    target = tmp_path / "mcp.json"
    if failure == "replace":
        target.write_bytes(b'{"other": true}')
    plan = cli_init._plan(tmp_path, "generic")
    if failure == "changed":
        target.write_bytes(b'{"edited": true}')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}

    def fail(*args, **kwargs):
        raise OSError("injected staging failure")

    with monkeypatch.context() as mp:
        if failure == "path":
            mp.setattr(cli_init, "Path", fail)
        elif failure == "flush":
            mp.setattr(os, "fsync", fail)
        elif failure == "replace":
            mp.setattr(Path, "replace", fail)
        elif failure == "link":
            mp.setattr(os, "link", fail)
        with pytest.raises(ValueError if failure == "changed" else OSError):
            cli_init._write(tmp_path, "generic", plan)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_init_preview_apply_conflict(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "runtime"))
    args = ["init", root, "--clients", "codex,antigravity,generic", "--json"]
    preview = cli(*args)
    assert json.loads(preview.stdout)["project_id"] == project_id(root)
    assert not list(root.iterdir()) and str(tmp_path).encode() not in preview.stdout
    cfg = root / ".codex/config.toml"
    cfg.parent.mkdir()
    cfg.write_bytes(b'# keep\n[ui]\ncolor="blue"\n')
    generic = root / "mcp.json"
    generic.write_text(json.dumps({"mcpServers": {"other": {"command": "keep"}}}))
    cli(*args, "--apply")
    assert tomllib.loads(cfg.read_text("utf8"))["ui"]["color"] == "blue"
    assert json.loads(generic.read_bytes())["mcpServers"]["other"]["command"] == "keep"
    anti = json.loads((root / ".antigravity/mcp.json").read_bytes())["mcpServers"]["memweave"]
    assert Path(anti["command"]).is_absolute()
    assert anti["args"][:-4] in ([], ["-m", "memweave.api.mcp_server"])
    assert anti["args"][-4:] == ["--project", str(root), "--agent-id", "antigravity"]
    snapshot = cfg.read_bytes()
    cli(*args, "--apply")
    assert snapshot == cfg.read_bytes()
    generic.write_bytes(b'{"mcpServers":{"memweave":{"command":"keep-private"}}}')
    blocked = cli(*args, "--apply", check=False)
    assert blocked.returncode and b"keep-private" not in blocked.stdout and b"keep-private" in generic.read_bytes()
    assert not (tmp_path / "runtime").exists()
