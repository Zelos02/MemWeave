"""Run every public example in a fresh process with no credentials or network."""
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ["01_embedded_chatbot.py", "02_langgraph_workflow.py",
           "03_openai_agents_memory.py", "04_selfhosted_rbac_client.py"]

# Windows asyncio uses socketpair internally. Only that implementation may use loopback.
GUARD = r"""
import os, runpy, socket, sys, threading
internal = threading.local()
pair = socket.socketpair
def socketpair(*args, **kwargs):
    internal.pair = True
    try:
        return pair(*args, **kwargs)
    finally:
        internal.pair = False
socket.socketpair = socketpair

def guard(event, args):
    if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.getaddrinfo",
                 "socket.gethostbyname", "socket.gethostbyaddr", "subprocess.Popen"):
        if not getattr(internal, "pair", False):
            os._exit(91)
    if event == "open" and isinstance(args[0], (str, bytes)):
        if os.path.basename(os.fsdecode(args[0])).lower().startswith(".env"):
            os._exit(92)
sys.addaudithook(guard)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def check(name, data):
    if name == SCRIPTS[0]:
        assert data["versions"] == [1, 2] and data["stale_write"] == "REJECTED_STALE"
        assert "NEEDS_REVERIFY: path_changed:src/build.py" in data["current"]
        assert "Jade" in data["current"] and "Coral" not in data["current"]
        assert data["source"] == "Pearlmarker uses Jade."
        assert "Coral" in data["as_of"] and "Jade" not in data["as_of"]
    elif name == SCRIPTS[1]:
        assert (data["planned_in"], data["session"]) == ("plan", "execute")
        assert data["version"] == 2 and data["region"] == "Lisbon"
        assert "snapshot" in data["context"] and "Lisbon" in data["context"] and "Dublin" not in data["context"]
    elif name == SCRIPTS[2]:
        assert len(data["tools"]) == 6
        assert all(t["type"] == "function" and t["function"]["parameters"]["type"] == "object" for t in data["tools"])
        assert {t["function"]["name"] for t in data["tools"]} >= {
            "memweave_recall_context", "memweave_get_source_turn", "memweave_ingest_agent_event"}
        assert data["version"] == 2 and data["source"] == "Orchid archives use Parquet."
        assert "Parquet" in data["context"] and "CSV" not in data["context"]
    else:
        assert data["ready"] == "ready" and data["ready_http"] == data["read"] == data["write"] == 200
        assert data["cross_tenant"] == data["read_write"] == 403
        assert data["metrics"] == {"anonymous": 401, "read": 403, "admin": 200}
        assert "memweave_ready_status 1" in data["samples"]
        assert any(s.startswith("memweave_info{") for s in data["samples"])


@pytest.mark.parametrize("name", SCRIPTS)
@pytest.mark.parametrize("mode", ["default", "json", "persistent"])
def test_offline_example(tmp_path, name, mode):
    cwd, home, scratch = (tmp_path / n for n in ("work", "home", "scratch"))
    for directory in (cwd, home, scratch):
        directory.mkdir()
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR") if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home), APPDATA=str(home),
               TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch), MEMWEAVE_PROJECT_HOME=str(home / "runtime"),
               PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PATH="", HF_HUB_OFFLINE="1")
    db = tmp_path / "retained.sqlite3"
    args = [sys.executable, "-X", "utf8", "-B", "-c", GUARD, str(ROOT / "examples" / name)]
    if mode != "default":
        args.append("--json")
    if mode == "persistent":
        args.extend(["--db-path", str(db)])
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() and not list(cwd.iterdir()) and not list(scratch.iterdir())
    assert not (home / "runtime").exists()
    output = (result.stdout + result.stderr).replace("\\\\", "\\")
    assert str(tmp_path) not in output and str(Path.home()) not in output
    if mode == "default":
        marker = dict(zip(SCRIPTS, ["REJECTED_STALE", "Lisbon", "Parquet", "memweave_ready_status 1"]))
        assert marker[name] in output
    else:
        check(name, json.loads(result.stdout))
    assert db.is_file() == (mode == "persistent")
    if mode == "persistent":
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            assert connection.execute("SELECT count(*) FROM memories").fetchone()[0] > 0
            assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
