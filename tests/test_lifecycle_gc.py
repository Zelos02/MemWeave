"""Offline retention, immutable previews and all-or-nothing SQLite maintenance."""
from contextlib import closing
import hashlib
import importlib.util
import json
import mmap
import os
import subprocess
import sqlite3
import struct
import sys

import pytest

from memweave import lifecycle_ops as ops, project_runtime, studio_readonly
from memweave.cli_backup import main as backup_cli
from memweave.cli_lifecycle import main
from memweave.schemas import MemoryDraft, Scope
from memweave.storage.lexical import match_expression
from memweave.storage.sqlite_store import SQLiteRepository

SCOPE = Scope(user_id="user", project_id="demo", task_id="task", session_id="session")
STAMP = "2020-01-01T00:00:00.000000+00:00"
FUTURE = "2099-01-01T00:00:00Z"


def database(folder, name="sample.sqlite3"):
    repo = SQLiteRepository(folder / name)
    repo.initialize()
    return repo


def bytes_of(path):
    if not path.stat().st_size:
        return b""
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as view:
        return view[:]


def state(folder):
    return {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, hashlib.sha256(bytes_of(p)).hexdigest())
            for p in folder.iterdir() if p.is_file()}


def command(capsys, *argv, error=False, hidden=()):
    rc = main([*map(str, argv), "--json"])
    captured = capsys.readouterr()
    assert rc == (2 if error else 0)
    assert not captured.err
    assert all(x not in captured.out for x in hidden)
    result = json.loads(captured.out)
    assert ("error" in result) == error
    return result


def assert_no_sidecars(path):
    # Opening a normal SQLite connection first can hide an orphaned SHM.
    for suffix in ("-wal", "-shm"):
        assert not path.with_name(path.name + suffix).exists()


def check_db(path):
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA user_version").fetchone() == (9,)
        for stmt in ("UPDATE turns SET content='forbidden'", "DELETE FROM turns"):
            with pytest.raises(sqlite3.IntegrityError, match="Turns are append-only"):
                db.execute(stmt)
            db.rollback()


def decision(repo, content, version=0, slot="build", **kwargs):
    draft = MemoryDraft(memory_type="decision", visibility="task", slot_key=slot, content=content,
                        expected_version=version, **kwargs)
    turn, change = repo.ingest_agent_event(SCOPE, draft, 3)
    return turn, change.memory


def insert_episode(db, name, turns, text, created=STAMP):
    db.execute("INSERT INTO episodes(episode_id,tenant_id,user_id,project_id,task_id,session_id,agent_id,"
               "start_turn_seq,end_turn_seq,created_at,content,token_count) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (name, *SCOPE.model_dump().values(), turns[0].turn_seq, turns[-1].turn_seq, created, text, 3))
    db.executemany("INSERT INTO episode_turns VALUES (?,?,?)", [(name, t.turn_id, t.turn_seq) for t in turns])
    from memweave.storage.lexical import index_terms
    db.execute("INSERT INTO episodes_fts(rowid,lexemes,identifiers) SELECT episode_seq,?,? FROM episodes "
               "WHERE episode_id=?", (*index_terms(text), name))


def insert_scene(db, turns, text):
    from memweave.storage.lexical import index_terms
    db.execute("INSERT INTO session_scenes VALUES(1,'scene','default','user','demo','task','session','',"
               "?,?,?,?,?,?,1,0,?)", (text, json.dumps({"nested": [text, 3]}), json.dumps([t.turn_id for t in turns]),
                                      text, turns[0].turn_seq, turns[-1].turn_seq, STAMP))
    db.execute("INSERT INTO session_scenes_fts(rowid,lexemes,identifiers) VALUES(1,?,?)", index_terms(text))


def test_gc_apply_then_redact_preview_and_snapshot(tmp_path, capsys):
    repo = database(tmp_path)
    repo.append_user_turn(SCOPE, "gcmarker", 1)
    repo.close()
    source = ("--db-path", repo.path)
    assert command(capsys, "gc", *source, "--vacuum-only", "--apply")["status"] == "applied"
    assert_no_sidecars(repo.path)
    masked = command(capsys, "redact", *source, "--match", "gcmarker", "--apply")
    assert_no_sidecars(repo.path)
    assert masked["status"] == "applied" and masked["affected_rows"]["turns"] == 1
    plan = command(capsys, "gc", *source, "--older-than", "0d", "--dry-run")
    assert plan["status"] == "dry_run" and plan["deleted"]["turns"] == 1
    with studio_readonly.snapshot(repo.path) as reader:
        assert reader.execute("SELECT content FROM turns").fetchone()[0] == "[REDACTED]"


def test_preview_live_wal(tmp_path, capsys):
    repo = database(tmp_path)
    with closing(sqlite3.connect(repo.path, isolation_level=None)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("SELECT * FROM turns").fetchall()
        repo.append_user_turn(SCOPE, "published", 1)
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO turns(turn_id,tenant_id,user_id,project_id,task_id,session_id,role,content,"
                       "token_count,created_at) VALUES('pending','a','b','c','d','e','user','pending',1,?)", (STAMP,))
        before = state(tmp_path)
        assert len(before) == 3
        plan = command(capsys, "gc", "--db-path", repo.path, "--older-than", "0d")
        assert plan["deleted"]["turns"] == 1 and plan["status"] == "dry_run"
        assert state(tmp_path) == before
        writer.rollback()


@pytest.mark.parametrize("args", [
    [], ["--older-than", "-1d"], ["--older-than", "9"], ["--older-than", "0d", "--before", FUTURE],
    ["--before", "2020-01-01"], ["--before", "2020-01-01T00:00:00+02:00"],
    ["--vacuum-only", "--task", "x"], ["--vacuum-only", "--session", "y"],
    ["--vacuum-only", "--older-than", "7d"], ["--older", "2d"],
    ["--vacuum-only", "--no-backup", "--backup-out", "unused"], ["--vacuum-only", "--dry-run"],
])
def test_filter_rejections(tmp_path, capsys, args):
    repo = database(tmp_path)
    before = state(tmp_path)
    command(capsys, "gc", "--db-path", repo.path, *args, "--apply", error=True)
    assert before == state(tmp_path)


def test_scopes_noop_and_vacuum(tmp_path, capsys):
    repo = database(tmp_path)
    for task, session in (("task", "session"), ("task", "new"), ("other", "session")):
        repo.append_user_turn(SCOPE.model_copy(update=dict(task_id=task, session_id=session)), "spare", 1)
    initial = state(tmp_path)
    result = ops.gc(repo.path, apply=True, before=STAMP)
    assert result["status"] == "noop" and state(tmp_path) == initial
    plan = command(capsys, "gc", "--db-path", repo.path, "--before", FUTURE, "--task", "task",
                   "--session", "session", "--no-backup", "--apply")
    assert plan["deleted"]["turns"] == 1 and plan["backup_path"] is None
    only = ops.gc(repo.path, vacuum_only=True, apply=True, no_backup=True)
    assert only["status"] == "applied" and not any(only["deleted"].values())
    assert not list(tmp_path.glob("*.tar.gz"))
    assert {(t.task_id, t.session_id) for t in repo.iter_turns()} == {("task", "new"), ("other", "session")}
    repo.close()
    check_db(repo.path)


def test_version_history_and_independent_sources(tmp_path):
    repo = database(tmp_path)
    first, old = decision(repo, "Coral")
    second, current = decision(repo, "Jade", 1)
    extra, audit, human, other, keep, spare = [
        repo.append_user_turn(SCOPE, value, 1) for value in ("source", "audit", "person", "young", "bridge", "remove")]
    with closing(sqlite3.connect(repo.path)) as db:
        db.execute("INSERT INTO memory_sources VALUES (?,?,?)", (current.memory_id, extra.turn_id, extra.turn_seq))
        db.execute("UPDATE memory_audit_logs SET source_turn_id=?,source_turn_seq=? WHERE target_memory_id=?",
                   (audit.turn_id, audit.turn_seq, old.memory_id))
        db.execute("INSERT INTO turn_provenance(turn_id,scope_key,source_type,recorded_by_agent) "
                   "VALUES(?,'[]','human_confirmed','fixture')", (human.turn_id,))
        insert_episode(db, "young", [other], "active episode", FUTURE)
        insert_episode(db, "overlap", [other, keep], "held by overlap")
        db.commit()
        saved = {n: db.execute("SELECT * FROM " + n + " ORDER BY rowid").fetchall() for n in
                 ("memories", "memory_sources", "memory_audit_logs", "memory_code_anchors", "core_blocks")}
    result = ops.gc(repo.path, older_than_days=0, apply=True, no_backup=True)
    assert result["protected_referenced_turns"] == 7 and result["deleted"]["turns"] == 1
    assert {t.turn_id for t in repo.iter_turns()} == {
        t.turn_id for t in (first, second, extra, audit, human, other, keep)}
    assert repo.list_memories(SCOPE, "as_of", old.valid_from)[0].content == "Coral"
    assert repo.list_memories(SCOPE)[0].content == "Jade"
    assert [m.version for m in repo.list_memories(SCOPE, "history")] == [1, 2]
    repo.close()
    with closing(sqlite3.connect(repo.path)) as db:
        for table, records in saved.items():
            assert db.execute("SELECT * FROM " + table + " ORDER BY rowid").fetchall() == records
    check_db(repo.path)


def test_gc_cascade_space_backup(tmp_path, capsys, record_property):
    repo = database(tmp_path)
    turn = repo.append_user_turn(SCOPE, "running " + "rivermarker " * 9000, 100)
    assistant = repo.finish_turn(SCOPE, turn, "discard", 5, enqueue=False)
    with closing(sqlite3.connect(repo.path)) as db:
        insert_episode(db, "episode", [turn, assistant], "rivermarker")
        insert_scene(db, [turn, assistant], "rivermarker")
        db.execute("INSERT INTO turn_provenance VALUES(?,'[]','unknown',NULL,NULL,'fixture','{}')", (turn.turn_id,))
        db.execute("INSERT INTO entity_nodes VALUES('node','[]','default','user','demo','task','A','a','tag')")
        db.execute("INSERT INTO entity_edges VALUES('node','turn',?,'mentions',?,1)", (turn.turn_id, turn.turn_seq))
        db.execute("INSERT INTO temporal_spans VALUES('span','[]','default','user','demo','task','turn',?,?,"
                   "'recorded','day',1,2,'today')", (turn.turn_id, turn.turn_seq))
        db.commit()
        assert db.execute("SELECT rowid FROM turns_stem_fts WHERE turns_stem_fts MATCH 'run'").fetchall()
        for name in ("turns_fts", "episodes_fts", "session_scenes_fts"):
            assert db.execute(f"SELECT rowid FROM {name} WHERE {name} MATCH ?", (match_expression("rivermarker"),)).fetchall()
    saved = state(tmp_path)
    plan = ops.gc(repo.path, older_than_days=0)
    assert plan["status"] == "dry_run" and state(tmp_path) == saved
    result = command(capsys, "gc", "--db-path", repo.path, "--older-than", "0d", "--apply")
    assert_no_sidecars(repo.path)
    assert result["deleted"] == plan["deleted"] and result["deleted"]["turns"] == 2
    assert all(result["deleted"].values()) and result["bytes_after"] < result["bytes_before"]
    record_property("gc_reclaimed", result["bytes_reclaimed"])
    archive = tmp_path / result["backup_path"]
    assert archive.name.startswith("sample.sqlite3.pre-gc.") and archive.is_file()
    assert backup_cli(["backup", "verify", str(archive), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["manifest"]["table_counts"]["turns"] == 2
    with closing(sqlite3.connect(repo.path)) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        for name in result["deleted"]:
            assert db.execute("SELECT count(*) FROM " + name).fetchone()[0] == 0
        assert not db.execute("SELECT rowid FROM turns_stem_fts WHERE turns_stem_fts MATCH 'run'").fetchall()
    assert result["integrity_check"] == "ok" and result["append_only_triggers_ok"]


def test_extra_foreign_keys_and_unfinished_work(tmp_path):
    repo = database(tmp_path)
    keep = repo.append_user_turn(SCOPE, "tool", 3)
    repo.archive_tool_result(SCOPE, keep, "fixture", "result", 3)
    user = repo.append_user_turn(SCOPE, "pending", 2)
    repo.finish_turn(SCOPE, user, "unfinished", 2)
    summary = repo.append_user_turn(SCOPE, "summary", 2)
    with closing(sqlite3.connect(repo.path)) as db:
        db.execute("INSERT INTO session_summaries VALUES('[]','fixture',1,?,'{}',?,0,0)", (summary.turn_seq, STAMP))
        db.commit()
    result = ops.gc(repo.path, older_than_days=0, apply=True)
    assert result["status"] == "noop" and result["protected_referenced_turns"] == 4
    check_db(repo.path)


@pytest.mark.parametrize("operation", ["gc", "redact"])
def test_rollback_preserves_ddl_and_payload(tmp_path, monkeypatch, operation):
    repo = database(tmp_path)
    repo.append_user_turn(SCOPE, "durable", 1)
    with closing(sqlite3.connect(repo.path)) as db:
        before = ops._ddl(db)

    def break_index(db, **kwargs):
        assert len(ops._ddl(db)) == len(before) - 1
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(ops, "_indexes", break_index)
    with pytest.raises(ops.LifecycleError):
        if operation == "gc":
            ops.gc(repo.path, older_than_days=0, apply=True, no_backup=True)
        else:
            ops.redact(repo.path, literals=["durable"], apply=True)
    assert_no_sidecars(repo.path)
    with studio_readonly.snapshot(repo.path) as reader:
        assert reader.execute("SELECT content FROM turns").fetchone()[0] == "durable"
    with closing(sqlite3.connect(repo.path)) as db:
        assert ops._ddl(db) == before and db.execute("SELECT content FROM turns").fetchall() == [("durable",)]
    check_db(repo.path)


@pytest.mark.parametrize("descriptor", [b"", b"unreadable", b"{}", b'{"port":1,"instance":"expired"}', None])
def test_service_guard(tmp_path, monkeypatch, descriptor):
    home = tmp_path / "runtime"
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(home))
    repo = database(home / "local", "memweave.sqlite3")
    repo.append_user_turn(SCOPE, "protected", 1)
    if descriptor is not None:
        (home / "server.json").write_bytes(descriptor)
    else:
        monkeypatch.setattr(project_runtime, "discover_running_service", lambda *a: object())
    before = state(repo.path.parent)
    with pytest.raises(ops.LifecycleError):
        ops.gc(project=tmp_path, older_than_days=0, apply=True)
    with pytest.raises(ops.LifecycleError):
        ops.redact(project=tmp_path, literals=["protected"], apply=True)
    assert state(repo.path.parent) == before


@pytest.mark.parametrize("name", ["../escape", ".env", ".env.staging", "CON", "bad.", "bad ", "C:relative",
                                  r"\\invalid\share\file", "file:demo", "server.json", "decisions.lock.json",
                                  "sample.sqlite3", "sample.sqlite3-shm", "sample.sqlite3-wal", "sample.sqlite3-journal"])
def test_forbidden_destinations(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    repo = database(tmp_path)
    repo.append_user_turn(SCOPE, "protected", 1)
    before = state(tmp_path)
    with pytest.raises(ops.LifecycleError):
        ops.gc(repo.path, older_than_days=0, apply=True, backup_out=name)
    with pytest.raises(ops.LifecycleError):
        ops.redact(repo.path, literals=["protected"], backup_out=name, apply=True)
    assert before == state(tmp_path)


def test_link_escape_and_conflicting_output(tmp_path):
    repo = database(tmp_path)
    repo.append_user_turn(SCOPE, "data", 1)
    alias = tmp_path / "alias"
    os.link(repo.path, alias)
    with pytest.raises(ops.LifecycleError):
        ops.gc(alias, vacuum_only=True, apply=True)
    alias.unlink()
    destination = tmp_path / "existing.tar.gz"
    destination.write_bytes(b"keep")
    with pytest.raises(ops.LifecycleError):
        ops.gc(repo.path, vacuum_only=True, apply=True, backup_out=destination)
    assert destination.read_bytes() == b"keep"
    real = tmp_path / "outside"
    real.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(real), str(alias))
    else:
        alias.symlink_to(real, target_is_directory=True)
    try:
        with pytest.raises(ops.LifecycleError):
            ops.gc(repo.path, vacuum_only=True, apply=True, backup_out=alias / "archive")
        assert not list(real.iterdir())
    finally:
        if os.name == "nt":
            alias.rmdir()
        else:
            alias.unlink()


def vector_fixture(path, ids):
    if importlib.util.find_spec("sqlite_vec") is None:
        extension = os.environ.get("MEMWEAVE_TEST_VEC_FIXTURE")
        if extension:
            # A separate producer creates a real vec0 database. The maintenance
            # process remains the unextended interpreter and must refuse it.
            code = """
import json,sys
from pathlib import Path
sys.path[:0]=[str(Path('src').resolve()),str(Path('tests').resolve()),sys.argv[1]]
from test_lifecycle_gc import vector_fixture
assert vector_fixture(Path(sys.argv[2]),json.loads(sys.argv[3]))
"""
            subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", code, extension, str(path),
                            json.dumps(ids)], check=True, timeout=60)
            assert importlib.util.find_spec("sqlite_vec") is None
            return False
        # A reserved collection with an unexpected module must never be treated as a plain DB.
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE VIRTUAL TABLE mw_vec_turn USING fts5(id)")
        return False
    from memweave.storage.sqlite_vec_store import SQLiteVecStore, _load
    store = SQLiteVecStore(path, 3)
    store.close()
    with closing(sqlite3.connect(path)) as db:
        _load(db)
        for kind, key in ids.items():
            for identity in (key, "unrelated"):
                db.execute(f"INSERT INTO mw_vec_{kind} VALUES (?,?,?,?,?,?,?,?)",
                           (identity, "owner", "p", "t", "s", "task", 1, struct.pack("<3f", 1, 2, 3)))
        db.commit()
    return True


def verify_vectors(path, kinds):
    from memweave.storage.sqlite_vec_store import _load
    with closing(sqlite3.connect(path)) as db:
        _load(db)
        for kind in kinds:
            assert db.execute(f"SELECT id FROM mw_vec_{kind}").fetchall() == [("unrelated",)]
            assert db.execute(f"SELECT id FROM mw_vec_{kind} WHERE embedding MATCH ? AND k=4 ORDER BY distance",
                              (struct.pack("<3f", 1, 2, 3),)).fetchall() == [("unrelated",)]


def test_gc_vectors(tmp_path, monkeypatch, record_property):
    repo = database(tmp_path)
    turn = repo.append_user_turn(SCOPE, "expired", 1)
    with closing(sqlite3.connect(repo.path)) as db:
        insert_episode(db, "episode", [turn], "expired")
        insert_scene(db, [turn], "expired")
        db.commit()
    ids = dict(turn=turn.turn_id, episode="episode", scene="scene")
    installed = vector_fixture(repo.path, ids)
    before = state(tmp_path)
    if not installed:
        with pytest.raises(ops.LifecycleError):
            ops.gc(repo.path, older_than_days=0, apply=True)
        assert state(tmp_path) == before
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "sqlite_vec", None)
        with pytest.raises(ops.LifecycleError):
            ops.gc(repo.path, older_than_days=0, apply=True)
    assert state(tmp_path) == before
    record_property("gc_vector_rejected", 1)
    if installed:
        result = ops.gc(repo.path, older_than_days=0, apply=True, no_backup=True)
        assert result["deleted_vectors"] == dict(turn=1, scene=1, episode=1, memory=0)
        verify_vectors(repo.path, ids)
        record_property("gc_vector_deleted", 3)
