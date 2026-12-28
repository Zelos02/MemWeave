"""Real pre-1.0 SQLite data and format-compatible archives, without historical executables."""
from contextlib import closing
from hashlib import sha256
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile

import pytest

from memweave import MemWeaveClient, backup_ops, project_runtime, sync_ledger
from memweave.schemas import ScenePoint, Scope, SessionSceneSummary
from memweave.sync_files import LOCK
from scripts.check_release import check_ref
from sync_cases import add, files, store

HISTORY = ("0.18.0", "0.19.0")
OFFLINE = """
import os, runpy, sys
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"):
        os._exit(91)
    if event == "import" and args[0].partition(".")[0] in {"psycopg", "psycopg_pool"}:
        os._exit(92)
sys.addaudithook(offline)
runpy.run_module("memweave", run_name="__main__")
"""


def command(root, *args, status=0, offline=False, home=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEMWEAVE_", "PG", "PYTHONPATH", "CHAT_"))}
    env.update(MEMWEAVE_PROJECT_HOME=str(home or root.parent / "runtime"),
               MEMWEAVE_WORKSPACE_HOME=str(root.parent / "registry"), MEMWEAVE_MODE="local",
               HOME=str(root.parent), USERPROFILE=str(root.parent), LOCALAPPDATA=str(root.parent))
    entry = ["-c", OFFLINE] if offline else ["-m", "memweave"]
    result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", *entry, *map(str, args), "--json"],
                            env=env, cwd=root, capture_output=True, stdin=subprocess.DEVNULL, timeout=90)
    assert result.returncode == status and not result.stderr, (result.stdout, result.stderr)
    reply = json.loads(result.stdout)
    assert ("error" in reply) == (status == 2)
    return reply


def historical(source, output, version, **changes):
    """Preserve all payloads. Verify and rederive sizes, row counts and hashes before changing headers."""
    with tarfile.open(source, "r:gz") as tar:
        bodies = {entry.name: tar.extractfile(entry).read() for entry in tar}
        assert len(bodies) == len(tar.getmembers())
    manifest = json.loads(bodies[backup_ops.MANIFEST])
    stats = {}
    if manifest["backend"] == "sqlite":
        raw = bodies[backup_ops.DATABASE]
        stats.update(db_bytes=len(raw), db_sha256=sha256(raw).hexdigest())
    else:
        tables = {}
        for name in manifest["tables"]:
            raw = bodies[f"tables/{name}.jsonl"]
            assert not raw or raw.endswith(b"\n")
            tables[name] = dict(bytes=len(raw), rows=raw.count(b"\n"), sha256=sha256(raw).hexdigest())
        stats.update(tables=tables, total_rows=sum(item["rows"] for item in tables.values()))
    if manifest["has_decisions_lock"]:
        ledger = bodies[backup_ops.LEDGER]
        assert sync_ledger.encode(sync_ledger.parse(ledger)) == ledger
        stats.update(decisions_lock_bytes=len(ledger), decisions_lock_sha256=sha256(ledger).hexdigest())
    assert all(manifest[k] == value for k, value in stats.items())
    manifest.update(stats, memweave_version=version, **changes)
    bodies[backup_ops.MANIFEST] = json.dumps(manifest, sort_keys=True, allow_nan=False).encode()
    with tarfile.open(output, "x:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name, raw in bodies.items():
            entry = tarfile.TarInfo(name)
            entry.mode = 0o600
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
    return manifest


def rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        # All ordinary application tables, excluding FTS virtual and shadow tables.
        names = db.execute("SELECT name FROM pragma_table_list WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        return {name: sorted(db.execute('SELECT * FROM "' + name.replace('"', '""') + '"'), key=repr)
                for name, in names}


@pytest.fixture
def saved(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    path = tmp_path / "runtime/local/memweave.sqlite3"
    scope = Scope(**project_runtime.project_scope(root, agent_id="sync"))
    with store(path) as repo:
        first, older = add(repo, scope, "build", "Citrine Coral", external_event_id="initial")
        current, newer = add(repo, scope, "build", "Citrine Jade", version=1, external_event_id="updated")
        assert newer.audit.action == "UPDATE" and older.memory.version == 1
        add(repo, scope, "progress", "Review queued", kind="task_state", external_event_id="task")
        request = repo.append_user_turn(scope, "Prepare the release notes", 4)
        repo.finish_turn(scope, request, "Draft prepared", 2, enqueue=False)
        repo.upsert_session_scene(scope, scope.session_id, session_date="", title="Planning",
                                  summary_json=SessionSceneSummary(
                                      title="Planning",
                                      points=[ScenePoint(text=current.content, source_turn_ids=[current.turn_id])],
                                  ),
                                  source_turn_ids=[current.turn_id], content=current.content,
                                  start_turn_seq=current.turn_seq, end_turn_seq=current.turn_seq)
    return root, path, scope, first, current


def test_open_previous_sqlite_schema(saved, record_property):
    root, path, scope, first, current = saved
    before = rows(path)
    # Reconstruct the pre-stemming schema and exercise the actual v8 -> v9 migration.
    with closing(sqlite3.connect(path)) as db:
        db.executescript("DROP TABLE turns_stem_fts; PRAGMA user_version=8;")
    with MemWeaveClient.local(path, default_scope=scope) as client:
        assert client.ready()["status"] == "ready"
        result = client.recall_context(scope, "Citrine")
        assert "Jade" in result["context_markdown"] and result["citations"]
        for source in (first, current):
            fetched = client.get_source_turn(scope, source.turn_id)
            assert fetched["turn_id"] == source.turn_id and fetched["content"] == source.content
    assert rows(path) == before
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (9,)
        assert db.execute("SELECT count(*) FROM turns_stem_fts WHERE turns_stem_fts MATCH 'citrine'").fetchone()[0] >= 2
        assert db.execute("SELECT status,version FROM memories WHERE slot_key='build' ORDER BY version").fetchall() == [
            ("superseded", 1), ("active", 2)]
    decisions = command(root, "decisions")["decisions"]
    assert [(d["slot_key"], d["version"], d["source_type"]) for d in decisions] == [("build", 2, "human_confirmed")]
    storage = command(root, "doctor", "--db-path", path)["storage"]
    assert all(storage[k] == len(before[k]) > 0 for k in ("turns", "memories", "session_scenes"))
    with MemWeaveClient.local(path, default_scope=scope) as client:
        added = client.ingest_agent_event(scope, "Continue review", memory_type="decision", slot_key="followup",
                                          source_type="human_confirmed", external_event_id="next")
        assert added["memory"]["version"] == 1
    assert len(rows(path)["turns"]) == len(before["turns"]) + 1
    record_property("v1_sqlite", "migration=8->9 old_sources=2 updated=1 scene=1 read_write=1")


def test_ledger_and_registry(saved, tmp_path, record_property):
    root, path, *_ = saved
    assert command(root, "sync", "export", "--apply")["status"] == "exported"
    lock = root / LOCK
    raw = lock.read_bytes()
    data = json.loads(raw)
    assert data["schema_version"] == 1 and sync_ledger.parse(raw)["build"]["content"] == "Citrine Jade"
    assert command(root, "sync", "diff")["slots"]["in_sync"] == ["build"]
    other = tmp_path / "other"
    assert command(root, "sync", "diff", home=other)["slots"]["only_in_git"] == ["build"]
    assert command(root, "sync", "import", "--apply", home=other)["written"] == 1
    assert command(root, "sync", "import", "--apply", home=other)["written"] == 0
    assert command(root, "sync", "diff", home=other)["slots"]["in_sync"] == ["build"]
    lock.unlink()
    assert command(root, "sync", "export", "--apply", home=other)["status"] == "exported"
    assert lock.read_bytes() == raw
    before = files(path)
    for invalid in (dict(data, schema_version=2), dict(data, extra=True)):
        lock.write_bytes(json.dumps(invalid).encode())
        for args in (("diff",), ("import", "--apply")):
            command(root, "sync", *args, status=2)
            assert files(path) == before
    lock.write_bytes(raw)

    registered = command(root, "projects", "add", root, "--name", "Jade")
    registry = tmp_path / "registry/projects.json"
    original = registry.read_bytes()
    saved_registry = json.loads(original)
    assert saved_registry["schema_version"] == 1 and len(saved_registry["projects"]) == 1
    assert saved_registry["projects"][0]["project_id"] == registered["project_id"]
    registry.write_bytes(json.dumps(dict(saved_registry, schema_version=2)).encode())
    future = registry.read_bytes()
    command(root, "projects", "list", "--registered-only", status=2)
    command(root, "projects", "add", root, status=2)
    assert registry.read_bytes() == future
    registry.write_bytes(original)
    listed = command(root, "projects", "list", "--registered-only")["projects"]
    assert [p["project_id"] for p in listed] == [registered["project_id"]]
    assert registry.read_bytes() == original
    record_property("v1_sqlite", "ledger=1 bidirectional=exact registry=1 future_schema=2 rejected=both")


@pytest.mark.parametrize("version", HISTORY)
def test_restore_sqlite_archive(saved, version, tmp_path, record_property):
    root, path, scope, _, current = saved
    command(root, "sync", "export", "--apply")
    source = tmp_path / "export.tar.gz"
    command(root, "backup", "--output", source, "--include-lock")
    archive = tmp_path / "history.tar.gz"
    manifest = historical(source, archive, version)
    assert manifest["backend"] == "sqlite" and manifest["format_version"] == 1
    assert command(root, "backup", "verify", archive, offline=True)["manifest"] == manifest
    destination = tmp_path / "recovered"
    destination.mkdir()
    home = tmp_path / "new-runtime"
    target = home / "local/memweave.sqlite3"
    args = ("restore", archive, "--restore-lock")
    assert command(destination, *args, "--dry-run", home=home)["action"] == "create"
    assert not target.exists()
    assert command(destination, *args, home=home)["restored_lock"]
    assert (destination / LOCK).read_bytes() == (root / LOCK).read_bytes()
    assert rows(target) == rows(path)
    with MemWeaveClient.local(target, default_scope=scope) as client:
        assert client.get_source_turn(scope, current.turn_id)["content"] == current.content
        assert "Jade" in client.recall_context(scope, "Citrine")["context_markdown"]
    before = files(target)
    future = tmp_path / "future.tar.gz"
    historical(source, future, version, format_version=2)
    command(root, "backup", "verify", future, status=2, offline=True)
    command(root, "restore", future, "--db-path", target, "--force", status=2)
    assert files(target) == before
    record_property("v1_sqlite", f"producer={version} format=1 tables={len(rows(target))} lock=exact future_format=2 rejected")


@pytest.mark.parametrize("version", ["1.0.0", "1.0.1", "1.1.0", "1.0.0-rc1", "01.0.0"])
def test_release_tags(version):
    tag = "v" + version
    args = (version, "push", "refs/tags/" + tag, tag, "")
    if version in ("1.0.0-rc1", "01.0.0"):
        with pytest.raises(ValueError):
            check_ref(*args)
    else:
        check_ref(*args)
