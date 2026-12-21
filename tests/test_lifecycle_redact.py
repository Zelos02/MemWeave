"""Compliance tests with synthetic secrets only. No user configuration is accessed."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

from memweave import lifecycle_ops as ops, studio_readonly
from memweave.cli_backup import main as backup_cli
from memweave.storage.lexical import match_expression
from test_lifecycle_gc import (
    SCOPE, STAMP, assert_no_sidecars, bytes_of, check_db, command, database, decision, insert_episode, insert_scene, state,
    vector_fixture, verify_vectors,
)


def marker():
    return "River" + uuid4().hex


def invoke(*argv, stdin="", error=False, hidden=()):
    proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "memweave", *map(str, argv)],
                          input=stdin, capture_output=True, encoding="utf8", timeout=45)
    assert proc.returncode == (2 if error else 0)
    assert all(x not in proc.stdout + proc.stderr for x in hidden)
    return proc


def audit_text(db, secret):
    db.execute("UPDATE memory_audit_logs SET reason=?", (secret,))


def fixture(repo, secret):
    nested = {"items": [secret, {"text": "before " + secret}, False, None, 42]}
    turn, memory = decision(repo, secret, value=nested)
    payload = json.dumps(nested)
    with closing(sqlite3.connect(repo.path)) as db:
        insert_episode(db, "episode", [turn], secret)
        insert_scene(db, [turn], secret)
        db.execute("INSERT INTO entity_dossiers VALUES('dossier','default','user','demo','task','entity',"
                   "?,?,'[]',?,1,0,?)", (secret, payload, json.dumps([turn.turn_id]), STAMP))
        db.execute("INSERT INTO core_blocks VALUES('block',?,'task_state',?,1,?,?)",
                   (json.dumps(["default", "user", "demo", "task"]), payload, turn.turn_seq, STAMP))
        audit_text(db, secret)
        db.execute("INSERT INTO turn_provenance VALUES(?,'[]','user_input',NULL,NULL,'fixture',?)",
                   (turn.turn_id, payload))
        db.execute("INSERT INTO memory_code_anchors(anchor_id,memory_id,scope_key,rel_path,test_summary) "
                   "VALUES('anchor',?,'[]','src/demo.py',?)", (memory.memory_id, secret))
        db.commit()
    return dict(turn=turn.turn_id, memory=memory.memory_id, episode="episode", scene="scene")


def test_all_tables_fts_and_no_unmasked_copy(tmp_path, capsys, record_property):
    repo = database(tmp_path)
    word = marker()
    secret = "SecretToken running " + word
    fixture(repo, secret)
    tables = ("turns_fts", "memories_fts", "episodes_fts", "session_scenes_fts")

    def hits(db):
        return [db.execute(f"SELECT count(*) FROM {table} WHERE {table} MATCH ?",
                           (match_expression("SecretToken"),)).fetchone()[0] for table in tables] + [
            db.execute("SELECT count(*) FROM turns_stem_fts WHERE turns_stem_fts MATCH 'run'").fetchone()[0]]

    with closing(sqlite3.connect(repo.path)) as db:
        assert hits(db) == [1] * 5
        original = ops._ddl(db)
    assert word.encode() in repo.path.read_bytes()
    before = state(tmp_path)
    preview = command(capsys, "redact", "--db-path", repo.path, "--match", secret, hidden=[word])
    assert before == state(tmp_path) and preview["status"] == "dry_run"
    assert len(preview["affected_rows"]) == 9 and set(preview["affected_rows"].values()) == {1}
    result = command(capsys, "redact", "--db-path", repo.path, "--match", secret, "--apply", hidden=[word])
    assert result["affected_rows"] == preview["affected_rows"] and result["affected_slots"] == ["build"]
    assert result["status"] == "applied" and result["backup_path"] is None
    assert not list(tmp_path.glob("*.tar.gz")) and not list(tmp_path.glob("*.pre-redact*"))
    for path in tmp_path.iterdir():
        assert word.encode() not in bytes_of(path)
    with closing(sqlite3.connect(repo.path)) as db:
        assert ops._ddl(db) == original
        assert hits(db) == [0] * 5
        for table, col in (("memories", "value_json"), ("core_blocks", "content_json"),
                           ("entity_dossiers", "summary_json"), ("turn_provenance", "meta_json")):
            value, valid = db.execute(f"SELECT {col},json_valid({col}) FROM {table}").fetchone()
            assert valid and json.loads(value)["items"] == ["[REDACTED]", {"text": "before [REDACTED]"}, False, None, 42]
        for table, col in (("turns", "content"), ("episodes", "content"), ("session_scenes", "title"),
                           ("session_scenes", "content"), ("entity_dossiers", "entity_name"), ("memories", "content"),
                           ("memory_audit_logs", "reason"), ("memory_code_anchors", "test_summary")):
            assert db.execute(f"SELECT {col} FROM {table}").fetchone() == ("[REDACTED]",)
        assert json.loads(db.execute("SELECT summary_json FROM session_scenes").fetchone()[0])["nested"][0] == "[REDACTED]"
    check_db(repo.path)
    record_property("redacted_tables", 9)
    record_property("fts_old_hits", ",".join(["0"] * 5))


def test_redact_apply_twice_then_gc_preview_and_snapshot(tmp_path):
    repo = database(tmp_path)
    secrets = (marker(), marker())
    repo.append_user_turn(SCOPE, " ".join(secrets), 2)
    repo.close()
    source = ("--db-path", repo.path, "--json")
    for word in secrets:
        result = invoke("redact", *source, "--match", word, "--apply", hidden=secrets)
        assert_no_sidecars(repo.path)
        report = json.loads(result.stdout)
        assert report["status"] == "applied" and report["affected_rows"]["turns"] == 1
    plan = json.loads(invoke("gc", *source, "--older-than", "0d", "--dry-run", hidden=secrets).stdout)
    assert plan["status"] == "dry_run" and plan["deleted"]["turns"] == 1
    with studio_readonly.snapshot(repo.path) as reader:
        assert reader.execute("SELECT content FROM turns").fetchone()[0] == "[REDACTED] [REDACTED]"


def test_published_wal_raw_bytes_and_cli(tmp_path, record_property):
    repo = database(tmp_path)
    secret = marker()
    repo.append_user_turn(SCOPE, secret, 4)
    # Leave a committed WAL on disk, without an open writer or an implicit last-close checkpoint.
    code = """
import os,sqlite3,sys
db=sqlite3.connect(sys.argv[1])
db.execute('PRAGMA wal_autocheckpoint=0')
db.execute("INSERT INTO turns(turn_id, tenant_id,user_id,project_id,task_id,session_id,role,content,token_count,created_at) "
           "SELECT 'wal',tenant_id,user_id,project_id,task_id,session_id,role,content,token_count,created_at FROM turns")
db.commit()
os._exit(0)
"""
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code, str(repo.path)], check=True, timeout=30)
    files = [Path(str(repo.path) + suffix) for suffix in ("", "-wal", "-shm")]
    assert all(f.is_file() for f in files)
    assert all(secret.encode() in bytes_of(f) for f in files[:2])
    before = state(tmp_path)
    args = ["redact", "--db-path", repo.path, "--match-file", "-", "--json"]
    preview = invoke(*args, stdin=secret + "\n", hidden=[secret])
    assert json.loads(preview.stdout)["affected_rows"]["turns"] == 2 and before == state(tmp_path)
    result = invoke(*args, "--apply", stdin=secret + "\n", hidden=[secret])
    assert_no_sidecars(repo.path)
    assert json.loads(result.stdout)["status"] == "applied"
    residual = [bytes_of(f).count(secret.encode()) if f.exists() else 0 for f in files]
    assert residual == [0, 0, 0] and not list(tmp_path.glob("*.tar.gz"))
    check_db(repo.path)
    record_property("wal_main_shm_residual", ",".join(map(str, residual)))


@pytest.mark.parametrize("args", [
    [], ["--match", ""], ["--regex", ".*"], ["--regex", "^"], ["--regex", "a*"], ["--regex", "["],
    ["--regex", "(?=x)"], ["--regex", "(a+)+$"], ["--regex", "(a|aa)+"], ["--regex", r"(a)\1"],
    ["--match", "x", "--replacement", ""], ["--match", "x", "--replacement", "bad\nvalue"],
    ["--match", "x", "--replacement", "z" * 129], ["--match", "x", "--replacement", "xx"],
    ["--match", "x", "--dry-run"], ["--turn-id", ""], ["--mat", "test"],
])
def test_invalid_patterns_fail_without_changes(tmp_path, capsys, args):
    repo = database(tmp_path)
    repo.append_user_turn(SCOPE, "untouched", 1)
    before = state(tmp_path)
    command(capsys, "redact", "--db-path", repo.path, *args, "--apply", error=True)
    assert before == state(tmp_path)


def test_match_file_regex_text_and_failures(tmp_path):
    repo = database(tmp_path)
    secret = marker()
    other = marker()
    source = tmp_path / "patterns.txt"
    source.write_text(secret + "\n" + other + "\n", encoding="utf8")
    value = "ticket-7654321"
    regex = r"ticket-[0-9]{7}"
    repo.append_user_turn(SCOPE, f"{secret} {other} {value}", 1)
    args = ["redact", "--db-path", repo.path]
    for bad in (["--regex", secret + "["], ["--unknown", secret], ["--match", secret, "--port", "12"]):
        invoke(*args, *bad, error=True, hidden=[secret])
    invoke("--host", "localhost", *args, "--match", secret, "--json", error=True, hidden=[secret])
    source.write_text(secret + "\n\n", encoding="utf8")
    invoke(*args, "--match-file", source, error=True, hidden=[secret])
    source.write_text(secret + "\n" + other + "\n", encoding="utf8")
    printed = invoke(*args, "--match-file", source, "--regex", regex, "--replacement", r"mask\1", "--apply",
                     hidden=[secret, other, value, regex])
    assert "applied" in printed.stdout
    assert repo.iter_turns()[0].content == r"mask\1 mask\1 mask\1"
    repo.close()


def test_turn_id_only_and_related_rows(tmp_path):
    repo = database(tmp_path)
    secret = marker()
    ids = fixture(repo, secret)
    report = ops.redact(repo.path, turn_ids=[ids["turn"]], apply=True)
    assert report["related_derived_rows"] == dict(memories=1, episodes=1, session_scenes=1)
    assert report["turn_ids"] == [ids["turn"]] and not report["memory_ids"]
    assert secret not in json.dumps(report)
    with closing(sqlite3.connect(repo.path)) as db:
        assert db.execute("SELECT content,token_count FROM turns").fetchone() == ("[REDACTED]", 10)
        assert db.execute("SELECT meta_json FROM turn_provenance").fetchone() == ("{}",)
        assert db.execute("SELECT content FROM memories").fetchone() == (secret,)
    check_db(repo.path)


def test_explicit_backup_and_snapshot_versions(tmp_path, capsys):
    repo = database(tmp_path)
    word = marker()
    _, old = decision(repo, "old " + word)
    decision(repo, "new " + word, version=1)
    out = tmp_path / "explicit.tar.gz"
    command(capsys, "redact", "--db-path", repo.path, "--match", word, "--backup-out", out,
            "--apply", hidden=[word])
    assert out.is_file() and backup_cli(["backup", "verify", str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["manifest"]["table_counts"]["memories"] == 2
    assert repo.list_memories(SCOPE, "as_of", old.valid_from)[0].content == "old [REDACTED]"
    versions = repo.list_memories(SCOPE, "history")
    assert [v.version for v in versions] == [1, 2]
    assert versions[0].superseded_by == versions[1].memory_id
    assert repo.list_memories(SCOPE)[0].content == "new [REDACTED]"
    repo.close()
    check_db(repo.path)


@pytest.mark.parametrize("use_content,slot", [(True, "other"), (False, "build"), (True, "build")])
def test_project_ledger_warning_read_only(tmp_path, monkeypatch, capsys, use_content, slot):
    home = tmp_path / "home"
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(home))
    repo = database(home / "local", "memweave.sqlite3")
    secret = marker()
    decision(repo, secret)
    path = tmp_path / ".memweave" / "decisions.lock.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"schema_version": 1, "decisions": [
        {"slot_key": slot, "content": secret if use_content else "prior"}]}), encoding="utf8")
    before = state(path.parent)
    argv = ["redact", "--project", str(tmp_path), "--match", secret]
    text = invoke(*argv, hidden=[secret])
    assert "decisions_lock_warning" in text.stdout and "memweave sync export" in text.stdout
    report = command(capsys, *argv, "--apply", hidden=[secret])
    assert report["decisions_lock_warning"] and report["decisions_lock_match_count"] == int(use_content)
    assert report["decisions_lock_affected_slots"] == (["build"] if slot == "build" else [])
    assert "Git history" in report["decisions_lock_action"] and state(path.parent) == before


def test_task_and_session_filter(tmp_path):
    repo = database(tmp_path)
    word = marker()
    for task, session in (("task", "session"), ("task", "another"), ("other", "session")):
        repo.append_user_turn(SCOPE.model_copy(update={"task_id": task, "session_id": session}), word, 3)
    report = ops.redact(repo.path, task_id="task", session_id="session", literals=[word], apply=True)
    assert report["affected_rows"]["turns"] == 1
    assert [t.content for t in repo.iter_turns()] == ["[REDACTED]", word, word]
    repo.close()


def test_malformed_json_rejected_before_write(tmp_path):
    repo = database(tmp_path)
    secret = marker()
    decision(repo, secret)
    with closing(sqlite3.connect(repo.path)) as db:
        db.execute("UPDATE memories SET value_json=?", ('{"bad":"' + secret,))
        db.commit()
    before = state(tmp_path)
    with pytest.raises(ops.LifecycleError) as error:
        ops.redact(repo.path, literals=[secret], apply=True)
    assert secret not in str(error.value) and before == state(tmp_path)


def test_redact_vectors(tmp_path, monkeypatch, record_property):
    repo = database(tmp_path)
    word = marker()
    ids = fixture(repo, word)
    installed = vector_fixture(repo.path, ids)
    before = state(tmp_path)
    if not installed:
        with pytest.raises(ops.LifecycleError):
            ops.redact(repo.path, literals=[word], apply=True)
        assert state(tmp_path) == before
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "sqlite_vec", None)
        with pytest.raises(ops.LifecycleError):
            ops.redact(repo.path, literals=[word], apply=True)
    assert state(tmp_path) == before
    record_property("redact_vector_rejected", 1)
    if installed:
        report = ops.redact(repo.path, literals=[word], apply=True)
        assert report["deleted_vectors"] == {name: 1 for name in ids}
        verify_vectors(repo.path, ids)
        assert word.encode() not in repo.path.read_bytes()
        record_property("redact_vector_deleted", 4)


def test_turn_mask_keeps_idempotent_replay(tmp_path):
    from memweave.schemas import EventDetails, MemoryDraft

    repo = database(tmp_path)
    details = EventDetails(source_type="human_confirmed", external_event_id="first")
    draft = MemoryDraft(memory_type="decision", visibility="task", slot_key="build", expected_version=0, content=marker())
    turn, first = repo.ingest_agent_event(SCOPE, draft, 4, details=details)
    ops.redact(repo.path, turn_ids=[turn.turn_id], apply=True)
    masked, replay = repo.ingest_agent_event(SCOPE, draft, 4, details=details)
    assert masked.content == "[REDACTED]" and replay.idempotent_replay
    assert replay.audit.audit_id == first.audit.audit_id
