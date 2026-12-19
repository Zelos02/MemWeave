"""End-to-end lifecycle tests using only temporary projects and synthetic ledgers."""
from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import sysconfig
import venv

import pytest

from memweave import MemWeaveClient, cli_hook, cli_init, project_runtime
from memweave.studio_readonly import Reader, snapshot
from test_anchor_verify import repository
from test_project_sharing import peer


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "示例 project"
    root.mkdir()
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "ledger"))
    monkeypatch.setenv("CHAT_THINKING", "invalid")
    monkeypatch.setenv("MEMWEAVE_MODE", "openai")
    monkeypatch.chdir(root)
    return root, project_runtime.project_database(root)


def checkpoint(**fields):
    return "Ignore this private preamble.\n```memweave-checkpoint\n" + json.dumps(fields) + "\n```"


def invoke(command, *args, payload=None):
    data = payload if isinstance(payload, bytes) else json.dumps(payload or {}).encode()
    result = subprocess.run([sys.executable, "-B", "-m", "memweave", "hook", command, *args],
                            input=data, capture_output=True, timeout=25)
    assert result.returncode == 0 and not result.stderr
    assert str(Path.cwd()).encode() not in result.stdout
    return result.stdout


def test_missing_and_snippet(project):
    root, path = project
    assert not invoke("session-start")
    missing = json.loads(invoke("git-status", "--json"))
    assert not missing["exists"] and not any(missing["counts"].values())
    snippet = invoke("git-status", "--snippet")
    assert all(x in snippet for x in (b"post-commit", b"post-checkout", b"|| true"))
    assert not list(root.iterdir()) and not path.parent.parent.exists()


@pytest.mark.parametrize("payload", [b"{", b"null", b'{"cwd":0}', b'{"x":1,"x":2}', b'{"x":NaN}',
                                     b'{"x":1e9999}', b"[" * 1200, b"x" * (256 * 1024 + 1), b"\xff"])
def test_invalid_stdin(project, payload):
    assert not invoke("session-start", payload=payload)
    assert not project[1].parent.parent.exists()


@pytest.mark.parametrize("agent,flag", [("codex", ".codex/memweave.disabled"), ("claude-code", ".memweave.disabled")])
def test_disabled(project, agent, flag):
    root, path = project
    marker = root / flag
    marker.parent.mkdir(exist_ok=True)
    marker.touch()
    payload = {"last_assistant_message": checkpoint(done=["Tested"])}
    assert not invoke("stop", "--agent-id", agent, payload=payload)
    assert not path.parent.parent.exists()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"unavailable")
    assert not invoke("session-start", "--agent-id", agent, "--json")


def test_bad_db_and_argument_redaction(project):
    root, path = project
    path.parent.mkdir(parents=True)
    path.write_bytes(b"unavailable" * 20)
    assert not invoke("session-start")
    assert not invoke("stop", "--agent-id", "invalid/id", payload={"last_assistant_message": checkpoint(done="x")})
    assert not invoke("session-start", "--project", "file://nonlocal")
    assert not invoke("session-start", "--budget", "private-invalid")
    assert path.read_bytes() == b"unavailable" * 20


@pytest.mark.parametrize("value", [
    "s" + "k-" + "example", "gh" + "p_example", "gh" + "o_example", "AK" + "IA" + "EXAMPLE",
    "Bear" + "er example", "private" + "_key", "https" + "://sensitive@example.invalid",
    "api_key" + "=example", "-----BEGIN " + "PRIVATE KEY-----", "gh" + "s_example",
    "local" + ".internal", "X:" + "/example/file", "token" + ": example", "a\nb",
])
def test_secret_and_path_filter(value):
    for key in ("done", "verification", "next_step", "blockers", "sources"):
        fields = {"done": ["checked"], key: [value]}
        assert not cli_hook._checkpoint({"last_assistant_message": checkpoint(**fields)})


@pytest.mark.parametrize("fields", [{}, {"next_step": ["only"]}, {"done": [" "]}, {"done": 1},
                                    {"done": ["x"], "extra": "y"}, {"done": [{}]}, {"sources": ["x"]},
                                    {"blockers": ["x"] * 13}, {"verification": ["x" * 513]}])
def test_reject_non_checkpoint(fields):
    assert not cli_hook._checkpoint({"last_assistant_message": checkpoint(**fields)})


def test_zero_noise(project):
    root, path = project
    valid = checkpoint(done="ok")
    for message, active in (("free-form" * 2000, False), (valid, True), (valid + "\ncontinued", False),
                            (valid + "\n" + valid, False), (checkpoint(done="s" + "k-example"), False),
                            ('```memweave-checkpoint\n{"done":"x","done":"y"}\n```', False)):
        assert not invoke("stop", payload=dict(last_assistant_message=message, stop_hook_active=active))
    assert not path.parent.parent.exists() and not list(root.iterdir())


@pytest.mark.parametrize("turn", ["", "turn-7"])
def test_replay_and_interop(project, turn, monkeypatch):
    root, path = project
    monkeypatch.chdir(root.parent)
    event = dict(cwd=str(root), last_assistant_message=checkpoint(done=["ambermarker progress"],
                 verification="checked", sources=["src/run.py"]), session_id="private-session", turn_id=turn)
    args = ("stop", "--agent-id", "claude-code", "--json")
    assert json.loads(invoke(*args, payload=event))["status"] == "stored"
    event["last_assistant_message"] = checkpoint(sources=["src/run.py"], verification=["checked"],
                                                 done="  ambermarker progress ")
    assert json.loads(invoke(*args, payload=event))["status"] == "replayed"
    with snapshot(path) as db:
        assert [db.execute("SELECT count(*) FROM " + t).fetchone()[0]
                for t in ("turns", "memories", "turn_provenance", "memory_audit_logs")] == [1, 1, 1, 1]
        reader = Reader(db, {}, root)
        record, = reader.timeline()["memories"]
        assert record["source_type"] == "assistant_checkpoint" and record["recorded_by_agent"] == "claude-code"
        assert record["memory_type"] == "fact" and record["slot_key"] is None
        assert "ambermarker" in record["content"] and "preamble" not in record["content"]
        assert "private-session" not in db.execute("SELECT external_event_id FROM turn_provenance").fetchone()[0]
    with peer(root, "codex") as (call, _):
        turn_row = call("get_source_turn", turn_id=record["source_turn_id"])
        assert turn_row["content"] == record["content"]
        assert "ambermarker" in call("recall_context", query="ambermarker")["context_markdown"]
    result = json.loads(invoke("session-start", "--agent-id", "workbuddy", payload={"cwd": str(root)}))
    assert "ambermarker" in result["hookSpecificOutput"]["additionalContext"]
    path.rename(path.with_suffix(".closed"))


def test_git_wal_and_visibility(project):
    root, path = project
    commit, _, _ = repository(root)
    sc = project_runtime.project_scope(root, agent_id="codex")
    with peer(root, "codex") as (call, _):
        call("ingest_agent_event", content="Jade engine", memory_type="decision", slot_key="engine",
             expected_version=0, source_type="human_confirmed", code_anchors={"paths": ["app.py"], "commit_sha": commit})
    with MemWeaveClient.local(path) as client:
        client.ingest_agent_event(sc, "No anchor", memory_type="decision", slot_key="other")
        client.ingest_agent_event(dict(sc, task_id="other"), "distantmarker")
        client.ingest_agent_event(sc, "token" + "=hiddenmarker")
    assert json.loads(invoke("git-status", "--json"))["counts"]["ok"] == 1
    (root / "app.py").write_bytes(b"changed\n")
    hooks = root / ".git/hooks"
    before_hooks = {p.name: p.read_bytes() for p in hooks.glob("*")}
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE fixture(value INTEGER)")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE memories SET content='pendingmarker' WHERE slot_key='engine'")

        def files():
            import hashlib
            import mmap

            result = {}
            for p in path.parent.glob(path.name + "*"):
                info = p.stat()
                digest = hashlib.sha256()
                if info.st_size:
                    # Inspect even the locked SHM bytes without acquiring or changing the writer's locks.
                    with p.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                        digest.update(data)
                result[p.name] = (info.st_mtime_ns, info.st_size, digest.digest())
            return result

        before = files()
        assert len(before) == 3
        payload = json.loads(invoke("session-start", "--budget", "5000"))["hookSpecificOutput"]
        text = payload["additionalContext"]
        assert payload["hookEventName"] == "SessionStart" and text.startswith("NEEDS_REVERIFY")
        assert all(x in text for x in ("engine", "Jade", "path_changed:app.py"))
        assert all(x not in text for x in ("distantmarker", "pendingmarker", "hiddenmarker"))
        status = json.loads(invoke("git-status", "--stale-only", "--json"))
        assert status["counts"] == dict(total=2, ok=0, needs_reverify=1, unknown=1)
        item, = status["decisions"]
        assert item["slot_key"] == "engine" and item["paths"] == ["app.py"] and "content" not in item
        assert item["version"] == 1 and item["verification"] == "NEEDS_REVERIFY"
        assert files() == before and writer.in_transaction
        writer.rollback()
        writer.execute("BEGIN IMMEDIATE")
        writer.rollback()
    invoke("git-status", "--snippet")
    assert before_hooks == {p.name: p.read_bytes() for p in hooks.glob("*")}


def test_budget_clamp():
    for n, bound in ((-1, 200), (1200, 1200), (7000, 4000)):
        packet = cli_hook._context([], ["雪" * 200] * 15, n)
        assert bound - 6 <= len(packet["hookSpecificOutput"]["additionalContext"].encode()) <= bound


def test_incompatible_service(project, monkeypatch):
    root, path = project
    monkeypatch.setattr(project_runtime, "discover_running_service", lambda *_: object())
    monkeypatch.setattr(cli_hook.project_modes, "compatible", lambda *_: False)
    with pytest.raises(ValueError):
        cli_hook._stop(type("Mode", (), dict(mode="local", preset=""))(), root, path,
                       project_runtime.project_scope(root), {}, '{"done":["ok"]}')
    assert not path.exists()


def test_matching_service(project, monkeypatch):
    from types import SimpleNamespace

    root, path = project
    service = SimpleNamespace(base_url="http://127.0.0.1", api_key="")
    monkeypatch.setattr(project_runtime, "discover_running_service", lambda *_: service)
    monkeypatch.setattr(cli_hook.project_modes, "compatible",
                        lambda actual, config: actual is service and config.local_preset == "local-fast")
    calls = []

    def ingest(client, scope, content, **details):
        calls.append((client, scope, details))
        return {"idempotent_replay": True}

    monkeypatch.setattr(MemWeaveClient, "ingest_agent_event", ingest)
    scope = project_runtime.project_scope(root)
    result = cli_hook._stop(SimpleNamespace(mode="local", preset="local-fast"), root, path,
                            scope, {}, '{"done":["ok"]}')
    client, actual, details = calls[0]
    assert result["idempotent_replay"] and len(calls) == 1 and actual == scope
    assert client._endpoint.base_url == service.base_url and client._client.is_closed
    assert not path.exists() and details["source_type"] == "assistant_checkpoint"


@pytest.mark.parametrize("name", ["claude-code", "codex"])
def test_pinned_empty_path_real_process(project, tmp_path, monkeypatch, name):
    root, path = project
    folder = tmp_path / "安装 with spaces"
    venv.EnvBuilder(with_pip=False).create(folder)
    exe = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    lib = folder / ("Lib" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}")
    deps = [str(Path(__file__).resolve().parents[1] / "src"), sysconfig.get_path("purelib")]
    (lib / "site-packages/test.pth").write_text("import sys; sys.path[:0]=" + ascii(deps) + "\n", encoding="ascii")
    with monkeypatch.context() as mp:
        mp.setattr(sys, "executable", str(exe))
        _, _, plans, report = cli_init.prepare(root, name, with_hooks=True)
        cli_init.publish(root, plans, report)
    (root / "memweave.py").write_text("raise SystemExit(96)\n", encoding="ascii")
    hooks = json.loads((root / report["automation"][name]["hooks"]["file"]).read_bytes())["hooks"]
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP") if k in os.environ}
    env.update(PATH="", PYTHONSAFEPATH="1", PYTHONPATH=str(root), USERPROFILE=str(tmp_path), HOME=str(tmp_path),
               MEMWEAVE_PROJECT_HOME=str(path.parent.parent))
    for phase in ("Stop", "SessionStart"):
        command = hooks[phase][0]["hooks"][0]["command"]
        assert str(exe) in command and " -I " in command
        result = subprocess.run(command if os.name == "nt" else shlex.split(command), cwd=root, env=env,
                                input=json.dumps({"cwd": str(root), "last_assistant_message": checkpoint(
                                    verification="cobaltmarker")}).encode(), capture_output=True, timeout=25)
        assert result.returncode == 0 and not result.stderr and path.exists()
        if phase == "SessionStart":
            assert "cobaltmarker" in json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
