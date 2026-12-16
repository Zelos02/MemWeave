"""CLI checks run from an empty project with synthetic configuration and no network."""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from unittest.mock import Mock

import pytest

from memweave import __main__ as cli, __version__

ROOT = Path(__file__).resolve().parents[1]
GUARD = """
import os, runpy, sys
def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'os.mkdir',
                 'os.remove', 'os.rename', 'subprocess.Popen') or (
            event == 'open' and args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        os._exit(97)
    if event == 'sqlite3.connect' and '?mode=ro&immutable=1' not in args[0]:
        os._exit(98)
sys.addaudithook(audit)
runpy.run_module('memweave', run_name='__main__')
"""


def snapshot(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in root.rglob("*")}


def diagnose(root, *args, expected=0, **options):
    before = snapshot(root)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("MEMWEAVE_", "CHAT_", "QDRANT_", "EMBEDDING_", "RERANK_", "CONSOLIDATION_"))}
    sentinel = "dummy-private-value"
    env.update(CHAT_API_KEY="sk-" + sentinel, CHAT_BASE_URL="https://user:" + sentinel + "@example.invalid/",
               MEMWEAVE_API_KEY="Bearer " + sentinel, **options)
    result = subprocess.run([sys.executable, "-B", "-c", GUARD, "doctor", *args],
                            cwd=root, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == expected, result.stderr
    assert before == snapshot(root)
    for marker in (sentinel, "example.invalid", "API_KEY", "supersecret", "private-record", "Bearer "):
        assert marker not in result.stdout + result.stderr
    return json.loads(result.stdout) if "--json" in args else result.stdout


@pytest.mark.parametrize("args", [(), ("--json",)])
def test_fake_and_pg_redaction(tmp_path, args):
    default = diagnose(tmp_path, *args)
    assert "MEMWEAVE_MODE=local" in str(default)
    pg = diagnose(tmp_path, *args, MEMWEAVE_POSTGRES_DSN="postgresql://u:" + "supersecret" + "@example.invalid/db")
    if args:
        assert default["mode"] == "fake" and default["mode_source"] == "default"
        assert default["license"] == "Apache-2.0" and default["version"] == __version__
        assert pg["storage"] == {"backend": "postgres", "dsn_configured": True}
    else:
        assert "postgres" in pg and "dsn_configured" in pg


def test_real_file_and_setting_sources(tmp_path):
    db = tmp_path / "isolated #1.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE turns(content TEXT);
        INSERT INTO turns VALUES ('private-record');
        CREATE TABLE session_scenes(id INT);
        CREATE TABLE memories(id INT);
        CREATE TABLE memory_audit_logs(action,created_by,reason);
        INSERT INTO memory_audit_logs VALUES ('NOOP','sleep_worker','observer/v1 []'),
                                             ('NOOP','sleep_worker','observer/v2 []'),('ADD','human','');
    """)
    conn.close()
    config = tmp_path / "demo.conf"
    config.write_text("MEMWEAVE_MODE=local\nMEMWEAVE_LOCAL_PRESET=cognitive-full\n"
                      "MEMWEAVE_LOCAL_EMBED_CACHE_DIR=absent\n", encoding="utf-8")
    args = ("--env-file", str(config), "--db-path", str(db))
    assert "observer_cursors" in diagnose(tmp_path, *args)
    info = diagnose(tmp_path, *args, "--json", MEMWEAVE_CONTEXT_BUDGET="3000")
    assert info["mode_source"] == "env_file" and info["local_preset"] == "cognitive-full"
    settings = info["settings_sources"]
    assert settings["context_budget"] == {"source": "env", "value": 3000}
    assert settings["observer_v2"] == {"source": "preset:cognitive-full", "value": True}
    assert settings["observer_compact"] == {"source": "default", "value": False}
    assert info["budgets"] == {"context_budget": 3000, "hook_token_budget": 2400, "elastic_l3_reachable": False}
    assert info["dependencies"]["model_cache_ready"] is False
    assert any("scenes" in warning for warning in info["warnings"])
    assert not info["data_egress"]["offline_only"]
    assert set(info["data_egress"]["modules"]) == {"planner", "listwise", "observer", "reflector"}
    assert [info["storage"][k] for k in ("turns", "memories", "session_scenes", "observer_cursors")] == [1, 0, 0, 2]


def test_absent_db_and_config_errors(tmp_path):
    info = diagnose(tmp_path, "--json", "--db-path", "missing/empty.db", MEMWEAVE_MODE="local")
    assert info["data_egress"]["offline_only"] and not info["storage"]["exists"]
    assert info["local_preset"] == ""
    for options in (dict(MEMWEAVE_LOCAL_PRESET="dummy-private-value"),
                    dict(MEMWEAVE_LOCAL_PRESET="local-fast", MEMWEAVE_LOCAL_LISTWISE="true")):
        err = diagnose(tmp_path, "--json", expected=2, MEMWEAVE_MODE="local", **options)
        assert "Invalid configuration" in err["error"]


def test_doctor_checks_server_providers_without_contacting_them(tmp_path):
    options = dict(MEMWEAVE_MODE="openai", CHAT_MODEL="demo")
    for group in ("embedding", "consolidation"):
        error = diagnose(tmp_path, "--json", expected=2, **options)
        assert group in error["error"]
        prefix = group.upper() + "_"
        options.update({prefix + "BASE_URL": "https://example.invalid", prefix + "MODEL": "demo",
                        prefix + "API_KEY": "dummy-private-value"})
    info = diagnose(tmp_path, "--json", **options)
    assert set(info["data_egress"]["modules"]) == {"chat", "embedding", "consolidation"}
    assert not info["data_egress"]["offline_only"]


@pytest.mark.parametrize("args,host,port", [([], "127.0.0.1", 8000),
                                            (["--host", "localhost", "--port", "8033"], "localhost", 8033)])
def test_launch_unchanged(monkeypatch, args, host, port):
    start = Mock()
    monkeypatch.setattr(cli.uvicorn, "run", start)
    monkeypatch.setattr(sys, "argv", ["memweave", *args])
    cli.main()
    start.assert_called_once_with("memweave.api.app:app", host=host, port=port, workers=1)


def test_summary(tmp_path):
    output = subprocess.check_output([sys.executable, "-B", str(ROOT / "scripts" / "smoke_local.py"), "--summary"],
                                     text=True, cwd=tmp_path, timeout=120)
    assert re.findall(r"Step (\d)", output) == list("123456")
    assert re.search(r"\[turn:[0-9a-f-]{36}\]", output)
    for word in ("Coral", "Jade", "pearl_build", "expected_version=1", "REJECTED_STALE", "race_winners=1",
                 "stale_rejections=4", "cold_restart=true", "source_errors=0", "as_of=true", "external_requests=0",
                 "guard_violations=0", "forbidden_constructors=0", "lock_files=0", "qdrant_files=0"):
        assert word in output
    assert not list(tmp_path.iterdir())
