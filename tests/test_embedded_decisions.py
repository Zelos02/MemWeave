"""Gate 4. The client's dedicated Runner owns startup, storage and shutdown."""
import json
import socket
import sqlite3
from contextlib import closing

import pytest

from memweave import MemWeaveClient
from memweave.client import MemWeaveAPIError
from memweave.project_runtime import project_database, project_scope
from memweave.storage.sqlite_store import SQLiteRepository
from test_anchor_verify import repository
from test_project_sharing import cli


def test_in_process_lifespan_and_port_guard(tmp_path, monkeypatch):
    db = tmp_path / "embedded.db"
    seen = []
    original = SQLiteRepository.close

    def closed(repo):
        original(repo)
        assert not repo._tracked_read_connections
        seen.append(repo.path)

    monkeypatch.setattr(SQLiteRepository, "close", closed)
    monkeypatch.setattr(socket, "create_connection", lambda *_a, **_kw: pytest.fail("network"))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: pytest.fail("DNS"))
    monkeypatch.setattr(socket, "create_server", lambda *_a, **_kw: pytest.fail("listener"))
    monkeypatch.setenv("MEMWEAVE_MODE", "openai")
    scope = project_scope(tmp_path, agent_id="sdk")
    with MemWeaveClient.local(db, default_scope=scope) as client:
        assert client.default_scope == scope
        opts = dict(memory_type="decision", slot_key="color", code_anchors={"paths": ["app.py"]})
        first = client.ingest_agent_event(scope, "citrine Coral", **opts, source_type="human_confirmed")
        corrected = client.ingest_agent_event(scope, "citrine Jade", **opts, expected_version=1,
                                               source_type="assistant_checkpoint", external_event_id="sdk-2")
        packet = client.recall_context(scope, "citrine", changed_paths=["app.py"])
        assert "Coral" not in packet["context_markdown"] and packet["needs_reverify"]
        assert client.get_source_turn(scope, packet["citations"][0]["turn_id"]) == corrected["source_turn"]
        old = client.recall_context(scope, "citrine", query_mode="as_of", as_of=first["memory"]["valid_from"])
        assert "Coral" in old["context_markdown"] and "Jade" not in old["context_markdown"]
        assert client.search_memories(scope, "", file_hashes={"app.py": None})["memories"][0]["needs_reverify"]
        with pytest.raises(MemWeaveAPIError) as err:
            client.consolidate()
        assert err.value.status_code == 503
    client.close()
    assert seen == [db]
    with pytest.raises(RuntimeError, match="unwind"):
        with MemWeaveClient.local(db) as reopened:
            assert reopened.search_memories(scope, "")["memories"][0]["version"] == 2
            raise RuntimeError("unwind")
    assert seen == [db, db]
    db.rename(tmp_path / "released.db")


def test_failure_closes_repository(tmp_path, monkeypatch):
    seen = []
    original = SQLiteRepository.close

    def close(repo):
        original(repo)
        seen.append(repo.path)

    def fail(repo):
        raise RuntimeError("startup failure")

    monkeypatch.setattr(SQLiteRepository, "initialize", fail)
    monkeypatch.setattr(SQLiteRepository, "close", close)
    db = tmp_path / "no.db"
    with pytest.raises(RuntimeError, match="startup failure"):
        MemWeaveClient.local(db)
    assert seen == [db] and not db.exists()


def test_cli_no_create_or_secret(tmp_path):
    missing = tmp_path / "absent.sqlite3"
    assert cli("decisions", "--db-path", missing, "--json", check=False).returncode
    assert not list(tmp_path.iterdir())
    with MemWeaveClient.local(missing) as client:
        client.ingest_agent_event(client.default_scope, "private-text", memory_type="decision",
                                  slot_key="password=hidden", source_type="tool_output")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    output = cli("decisions", "--db-path", missing, "--json").stdout
    assert b"private-text" not in output and b"hidden" not in output
    assert json.loads(output)["decisions"][0]["source_type"] == "tool_output"
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_cli_active_wal_project_scope(tmp_path, monkeypatch):
    root = tmp_path / "project"
    base, _, _ = repository(root)
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "home"))
    db = project_database(root)
    scope = project_scope(root, agent_id="codex")
    opts = dict(memory_type="decision", slot_key="build", source_type="human_confirmed",
                code_anchors={"paths": ["app.py"], "commit_sha": base})
    args = ["decisions", "--project", root, "--verify", "--json"]
    with MemWeaveClient.local(db) as client, closing(sqlite3.connect(db)) as keep:
        keep.execute("SELECT count(*) FROM turns").fetchone()
        client.ingest_agent_event(scope, "first", **opts)
        keep.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        client.ingest_agent_event(scope, "second", **opts, expected_version=1)
        client.ingest_agent_event(dict(scope, task_id="private"), "elsewhere", **opts)
        assert db.with_name(db.name + "-wal").stat().st_size
        before = db.read_bytes()
        row, = json.loads(cli(*args).stdout)["decisions"]
        assert row["verification"] == "OK" and row["version"] == 2 and row["recorded_by_agent"] == "codex"
        (root / "app.py").unlink()
        changed, = json.loads(cli(*args, "--slot", "build").stdout)["decisions"]
        assert changed["verification"] == "NEEDS_REVERIFY" and "file_missing:app.py" in changed["reasons"]
        assert db.read_bytes() == before
