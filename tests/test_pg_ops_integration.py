"""End-to-end operations against disposable, isolated PostgreSQL schemas."""

import json
import os
import tarfile
from time import sleep
from uuid import uuid4

import pytest

from memweave import cli_pg, lifecycle_ops, pg_backup_ops, pg_lifecycle_ops
from memweave.pg_backup_ops import COLUMNS, IDENTITY, pg_backup_verify
from memweave.pg_ops import PgOpsError, PgTarget, maintenance_guard, pg_status, transaction
from memweave.schemas import (
    EntityDossierSummary, EntityMention, Episode, EventDetails, MemoryDraft, Scope, SessionSceneSummary,
)
from memweave.storage.pg_store import PgVectorStore, PostgresRepository, _VECTOR_TABLES

TASK = Scope(tenant_id="a", user_id="reader", project_id="p", task_id="ops", session_id="sample")
OTHER = TASK.model_copy(update={"tenant_id": "b", "task_id": "elsewhere", "session_id": "other"})
CUTOFF = "2099-01-01T00:00:00Z"
VECTOR = [1.0] + [0.0] * 7
DIM = ("--pgvector-dim", "8")


@pytest.fixture
def database(monkeypatch, tmp_path):
    dsn = os.environ.get("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_POSTGRES_DSN", dsn)
    monkeypatch.setenv("MEMWEAVE_PGVECTOR_DIM", "8")
    monkeypatch.delenv("MEMWEAVE_BACKUP_MAX_BYTES", raising=False)
    repos = []

    def create(*, initialize=True):
        target = PgTarget(dsn, "mw_ops_" + uuid4().hex, 8)
        repo = PostgresRepository(dsn, schema=target.schema, pgvector_dim=8)
        repos.append(repo)
        if initialize:
            repo.initialize()
        return target, repo

    yield create
    for repo in repos:
        repo.close()
    with psycopg.connect(dsn) as conn:
        for repo in repos:
            name = repo.schema
            if conn.execute("SELECT to_regnamespace(%s)", (name,)).fetchone()[0] is None:
                continue
            known = sql.SQL(", ").join(sql.Identifier(name, t) for t in (*COLUMNS, "custom_app_keep"))
            conn.execute(sql.SQL("DROP TABLE IF EXISTS {} RESTRICT").format(known))
            conn.execute(sql.SQL("DROP FUNCTION IF EXISTS {}()").format(
                sql.Identifier(name, "memweave_forbid_mutation")))
            conn.execute(sql.SQL("DROP SCHEMA {} RESTRICT").format(sql.Identifier(name)))


@pytest.fixture
def cli(capsys):
    def call(target, *args, error=False, hidden=()):
        argv = [*map(str, args), "--json"]
        if target:
            argv.extend(("--schema", target.schema))
        status = cli_pg.main(argv)
        out, err = capsys.readouterr()
        assert not err
        assert all(s not in out for s in ("Traceback", os.environ["MEMWEAVE_TEST_PG_DSN"], *hidden))
        value = json.loads(out)
        assert status == (2 if error else 0), value
        assert ("error" in value) == error
        return value

    return call


def absent(target):
    with transaction(target) as db:
        assert db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        assert db.execute("SELECT to_regnamespace(%s) AS ns", (target.schema,)).fetchone()["ns"] is None


def snapshot(repo):
    with repo._connection() as db:
        return {t: [r["v"] for r in db.execute(f"SELECT to_jsonb(t)::text AS v FROM {t} t ORDER BY 1")]
                for t in COLUMNS}


def release(target, repo):
    repo.release_worker_lease()
    for _ in range(20):
        if not pg_status(target)["worker_lease_active"]:
            return
        sleep(0.05)
    pytest.fail("Worker lease did not expire")


def test_status_migrate_and_locks(database, cli, record_property):
    target, repo = database(initialize=False)
    state = cli(target, "status")
    assert state["status"] == "schema_missing" and state["schema_exists"] is False
    assert set(state["missing_tables"]) == set(COLUMNS)
    absent(target)
    plan = cli(target, "migrate", "--dry-run", *DIM)
    assert plan["status"] == "dry_run" and plan["pending_migrations"] == [1, 2]
    assert plan["create_schema"] and len(plan["missing_hnsw_indexes"]) == 4
    absent(target)
    for outcome in ("applied", "noop"):
        assert cli(target, "migrate", "--apply", *DIM)["status"] == outcome
    state = cli(target, "status")
    assert state["status"] == "ready" and state["applied_migrations"] == [1, 2]
    assert set(state["table_counts"]) == set(COLUMNS) and state["table_counts"]["schema_migrations"] == 2
    assert not state["worker_lease_active"] and not state["warnings"]
    assert len(state["triggers"]) == 2 and all(v["enabled"] for v in state["triggers"].values())
    assert state["hnsw"]["aligned"] and state["hnsw"]["configured_dim"] == 8
    for t in _VECTOR_TABLES:
        assert state["hnsw"]["tables"][t] == dict(
            indexes=[dict(name=t + "_hnsw_d8", dimension=8, valid=True)], aligned=True)
    repo.initialize()
    for enqueue in (True, False):
        user = repo.append_user_turn(TASK, "example", 1)
        repo.finish_turn(TASK, user, "reply", 1, enqueue=enqueue)
    assert cli(target, "status")["consolidation_jobs"] == dict(pending=1, done=1, running=0, failed=0)
    assert repo.try_acquire_worker_lease()
    assert cli(target, "status")["worker_lease_active"] is True
    assert "Active ConsolidationWorker" in cli(target, "migrate", "--apply", error=True)["error"]
    release(target, repo)
    with maintenance_guard(target) as db:
        assert db.autocommit and not repo.try_acquire_worker_lease()
        with pytest.raises(PgOpsError, match="Another PostgreSQL maintenance"):
            with maintenance_guard(target):
                pytest.fail("Duplicate maintenance lease")
    assert db.closed and not pg_status(target)["worker_lease_active"]
    record_property("pg_ops", "read_only=1 absent=2 migrate=applied,noop tables=27 triggers=2 hnsw=4 lease=0,1,0")


def ledger(project, content):
    path = project / ".memweave" / "decisions.lock.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(json.dumps({"decisions": [{"slot_key": "build", "content": content}]}).encode())
    return path


def episode(scope, *turns):
    return Episode(**scope.model_dump(), episode_id=uuid4().hex, turn_ids=[t.turn_id for t in turns],
                   start_turn_seq=turns[0].turn_seq, end_turn_seq=turns[-1].turn_seq,
                   created_at=turns[-1].created_at, content="\n\n".join(t.content for t in turns), token_count=3)


def derived(repo, scope, turn):
    item = episode(scope, turn)
    repo.replace_session_episodes(scope, [item])
    scene = repo.upsert_session_scene(
        scope, scope.session_id, session_date="", title=turn.content, summary_json=SessionSceneSummary(title=turn.content),
        source_turn_ids=[turn.turn_id], content=turn.content, start_turn_seq=turn.turn_seq, end_turn_seq=turn.turn_seq)
    vectors = PgVectorStore(repo)
    vectors.upsert_episodes([(item, VECTOR)])
    vectors.upsert_turn(turn, VECTOR)
    vectors.upsert_scenes([(scene, VECTOR)])


def seed(repo, marker):
    draft = MemoryDraft(memory_type="task_state", visibility="task", slot_key="build", expected_version=0,
                        content=marker, value={"nested": [marker]})
    turn, result = repo.ingest_agent_event(
        TASK, draft, 3, details=EventDetails(source_type="human_confirmed", external_event_id="first"))
    memory = result.memory
    with repo._connection(write=True) as db:
        db.execute("UPDATE memory_audit_logs SET reason=%s WHERE audit_id=%s", (marker, result.audit.audit_id))
        db.execute("UPDATE turn_provenance SET meta_json=meta_json || %s::jsonb WHERE turn_id=%s",
                   (json.dumps({"private": marker}), turn.turn_id))
        db.execute("""INSERT INTO memory_code_anchors(anchor_id,memory_id,scope_key,rel_path,test_summary)
                      VALUES ('anchor',%s,'[]','src/demo.py',%s)""", (memory.memory_id, marker))
    repo.upsert_entity_dossier(TASK, "neutral", marker, EntityDossierSummary(), [memory.memory_id], [turn.turn_id])
    repo.archive_tool_result(TASK, turn, "fixture", marker, 3)
    derived(repo, TASK, turn)
    PgVectorStore(repo).upsert(memory, VECTOR)
    return turn, result


def graph(repo, scope, turn):
    repo.upsert_entity_links(scope, "turn", turn.turn_id, turn.turn_seq,
                             [EntityMention(canonical_name="Blue", norm_key="blue")])
    with repo._connection(write=True) as db:
        db.execute("""INSERT INTO temporal_spans VALUES
                      (%s,'[]',%s,%s,%s,%s,'turn',%s,%s,'recorded','day',1,2,'today')""",
                   (uuid4().hex, scope.tenant_id, scope.user_id, scope.project_id, scope.task_id,
                    turn.turn_id, turn.turn_seq))


def summary(repo, covered, by_id, by_seq):
    nested = {"entries": [{"nested": [{"source_turn_id": by_id.turn_id}, {"source_turn_seq": by_seq.turn_seq}]}]}
    with repo._connection(write=True) as db:
        db.execute("INSERT INTO session_summaries VALUES ('[]','fixture',1,%s,%s::jsonb,now(),0,0)",
                   (covered.turn_seq, json.dumps(nested)))


def continued_writes(repo, before):
    turn = repo.append_user_turn(TASK, "new turn", 2)
    draft = MemoryDraft(expected_version=0, memory_type="decision", visibility="task",
                        slot_key="next", content="new choice")
    assert repo.write_memory(TASK, draft.bind(turn)).audit.action == "ADD"
    repo.archive_tool_result(TASK, turn, "check", "ok", 1)
    with repo._connection() as db:
        for table, key in IDENTITY.items():
            prev = max((json.loads(r)[key] for r in before[table]), default=0)
            assert db.execute(f"SELECT max({key}) AS last FROM {table}").fetchone()["last"] == prev + 1


def blocked_mutations(repo):
    import psycopg

    for table in ("turns", "tool_results"):
        for query in (f"UPDATE {table} SET content='altered'", f"DELETE FROM {table}"):
            with pytest.raises(psycopg.Error) as err:
                with repo._connection(write=True) as db:
                    db.execute(query)
            assert err.value.sqlstate == "55000"


def test_logical_roundtrip(database, cli, tmp_path, record_property):
    src, repo = database()
    turn, first = seed(repo, "running streams")
    # Replacing the old memory invalidates its scene, even with an intact embedding.
    source_vectors = PgVectorStore(repo, dimension=8)
    stale, = source_vectors.search_scenes(TASK, VECTOR, 2)
    graph(repo, TASK, turn)
    later = repo.append_user_turn(TASK, "Jade", 1)
    update = MemoryDraft(memory_type="task_state", visibility="task", slot_key="build",
                         expected_version=1, content="Jade").bind(later)
    second = repo.write_memory(TASK, update)
    assert second.audit.action == "UPDATE"
    source_vectors.upsert(second.memory, VECTOR)
    assert not source_vectors.search_scenes(TASK, VECTOR, 2)
    current = TASK.model_copy(update={"session_id": "current"})
    derived(repo, current, repo.append_user_turn(current, "active scene", 2))
    repo.finish_turn(TASK, later, "reply", 1, enqueue=False)
    other = repo.append_user_turn(OTHER, "another tenant", 1)
    PgVectorStore(repo).upsert_turn(other, [1.0, 0.0, 0.0])
    summary(repo, later, turn, later)
    with repo._connection(write=True) as db:
        db.execute("INSERT INTO compaction_usage VALUES (1,1,1)")
        db.execute("""UPDATE memories SET value_json='{"decimal": 0.1234567891234567890}'::jsonb
                      WHERE memory_id=%s""", (first.memory.memory_id,))
        assert db.execute("SELECT superseded_by FROM memories WHERE memory_id=%s",
                          (first.memory.memory_id,)).fetchone()["superseded_by"] == second.memory.memory_id
    before = snapshot(repo)
    assert len(before) == 27 and all(before.values())
    states = {s["scene_id"]: s["dirty"] for s in map(json.loads, before["session_scenes"])}
    live, = source_vectors.search_scenes(TASK, VECTOR, 2)
    assert live.scene_id != stale.scene_id
    assert states == {stale.scene_id: True, live.scene_id: False}
    assert {json.loads(row)["scene_id"] for row in before["session_scene_vectors"]} == set(states)
    lock = ledger(tmp_path, "Jade")
    archive = tmp_path / "full.tar.gz"
    result = cli(src, "backup", "--output", archive, "--include-lock", "--project", tmp_path)
    assert result["status"] == "backed_up" and result["manifest"]["has_decisions_lock"]
    assert cli(None, "backup", "verify", archive)["manifest"] == result["manifest"]
    assert {k: v["rows"] for k, v in result["manifest"]["tables"].items()} == {k: len(v) for k, v in before.items()}
    assert snapshot(repo) == before
    dest, restored = database(initialize=False)
    project = tmp_path / "restored"
    project.mkdir()
    flags = ("restore", archive, *DIM, "--restore-lock", "--project", project)
    preview = cli(dest, *flags, "--dry-run")
    assert preview["action"] == "create" and preview["restore_lock"] and not list(project.iterdir())
    absent(dest)
    applied = cli(dest, *flags, "--apply")
    assert applied["status"] == "restored" and applied["restored_lock"] and applied["triggers_ok"]
    assert not applied["replaced_schema"] and (project / ".memweave" / lock.name).read_bytes() == lock.read_bytes()
    assert pg_status(dest)["hnsw"]["aligned"] and snapshot(restored) == before
    restored.initialize()
    assert restored.search_turns_fts(TASK, "streams")[0].turn_id == turn.turn_id
    assert restored.search_turns_fts(TASK, "run")[0].turn_id == turn.turn_id
    assert restored.search_fts(TASK, "Jade")[0].memory_id == second.memory.memory_id
    vectors = PgVectorStore(restored, dimension=8)
    for search in (vectors.search, vectors.search_turns, vectors.search_episodes, vectors.search_scenes):
        assert search(TASK, VECTOR, 2)
    assert [hit.scene_id for hit in vectors.search_scenes(TASK, VECTOR, 2)] == [live.scene_id]
    blocked_mutations(restored)
    continued_writes(restored, before)
    with restored._connection(write=True) as db:
        db.execute("CREATE TABLE custom_app_keep(id int)")
        db.execute("INSERT INTO custom_app_keep VALUES (42)")
    changed = snapshot(restored)
    assert cli(dest, "restore", archive)["requires_replace_schema"]
    assert "--replace-schema" in cli(dest, "restore", archive, "--apply", error=True)["error"]
    assert snapshot(restored) == changed
    assert cli(dest, "restore", archive, "--apply", "--replace-schema", *DIM)["replaced_schema"]
    assert snapshot(restored) == before
    with restored._connection() as db:
        assert db.execute("SELECT * FROM custom_app_keep").fetchall() == [{"id": 42}]
    reduced = tmp_path / "plain.tar.gz"
    meta = cli(src, "backup", "--output", reduced, "--exclude-vectors")["manifest"]
    assert len(meta["tables"]) == 23 and not meta["includes_vectors"]
    assert pg_backup_verify(reduced)["manifest"] == meta
    assert cli(dest, "restore", reduced, "--apply", "--replace-schema")["triggers_ok"]
    assert snapshot(restored) == {t: [] if t in _VECTOR_TABLES else rows for t, rows in before.items()}
    record_property("pg_ops", "roundtrip=27,23 lock=1 stem=1 vector_hits=4 identity=3 triggers=2 custom_kept=1")


def test_empty_sequences_and_restore_rollback(database, cli, tmp_path, monkeypatch, record_property):
    src, repo = database()
    empty = snapshot(repo)
    path = tmp_path / "empty.tar.gz"
    cli(src, "backup", "--output", path)
    dest, restored = database()
    assert cli(dest, "restore", path)["action"] == "populate"
    cli(dest, "restore", path, "--apply")
    continued_writes(restored, empty)
    state = snapshot(restored)

    def interrupted(*args):
        raise ValueError("interrupted while loading")

    monkeypatch.setattr(pg_backup_ops, "_insert", interrupted)
    cli(dest, "restore", path, "--apply", "--replace-schema", error=True)
    assert snapshot(restored) == state
    blocked_mutations(restored)
    record_property("pg_ops", "identity_empty=3 restore_rollback=1")


def protected_history(repo):
    def add(value):
        return repo.append_user_turn(TASK, value, 1)

    by_memory = add("memory")
    draft = MemoryDraft(memory_type="task_state", visibility="task", slot_key="phase", expected_version=0,
                        content="linked")
    mid = repo.write_memory(TASK, draft.bind(by_memory)).memory.memory_id
    source, audit, core, human = map(add, ("source", "audit", "core", "human"))
    with repo._connection(write=True) as db:
        db.execute("UPDATE memory_sources SET source_turn_id=%s,source_turn_seq=%s WHERE memory_id=%s",
                   (source.turn_id, source.turn_seq, mid))
        db.execute("UPDATE memory_audit_logs SET source_turn_id=%s,source_turn_seq=%s WHERE target_memory_id=%s",
                   (audit.turn_id, audit.turn_seq, mid))
        db.execute("UPDATE core_blocks SET last_source_turn_seq=%s", (core.turn_seq,))
        db.execute("""INSERT INTO turn_provenance(turn_id,scope_key,source_type,recorded_by_agent)
                      VALUES (%s,'[]','human_confirmed','fixture')""", (human.turn_id,))
    repo.archive_tool_result(TASK, add("tool"), "check", "message", 1)
    summary(repo, add("covered"), add("nested id"), add("nested sequence"))
    repo.upsert_entity_dossier(TASK, "group", "Group", EntityDossierSummary(), [], [add("dossier").turn_id])
    old, bridge, new = map(add, ("older episode", "bridge", "newer episode"))
    left, right = episode(TASK, old, bridge), episode(TASK, bridge, new)
    repo.replace_session_episodes(TASK, [left, right])
    with repo._connection(write=True) as db:
        db.execute("UPDATE episodes SET created_at='2100-01-01T00:00:00Z' WHERE episode_id=%s", (right.episode_id,))
    earlier = add("cited via assistant")
    cited = repo.finish_turn(TASK, add("parent"), "transitive", 1, enqueue=False, source_turn_ids=[earlier.turn_id])
    pending = repo.finish_turn(TASK, add("pending"), "answer", 1, source_turn_ids=[cited.turn_id])
    assert earlier.turn_id in cited.source_turn_ids and cited.turn_id in pending.source_turn_ids
    # A completed job can be discarded. Protect its user separately.
    with repo._connection(write=True) as db:
        db.execute("""INSERT INTO turn_provenance(turn_id,scope_key,source_type,recorded_by_agent)
                      SELECT t.turn_id,'[]','human_confirmed','fixture' FROM turns t
                      JOIN consolidation_jobs j ON j.source_turn_seq=t.turn_seq WHERE j.status='done'""")


def test_gc_transitive_retention(database, cli, tmp_path, record_property):
    target, repo = database()
    protected_history(repo)
    keep = snapshot(repo)
    protected = len(keep["turns"])
    for outside in (OTHER, TASK.model_copy(update={"task_id": "different"}),
                    TASK.model_copy(update={"tenant_id": "different"})):
        turn = repo.append_user_turn(outside, "same age", 1)
        graph(repo, outside, turn)
        derived(repo, outside, turn)
    keep = snapshot(repo)
    scoped = TASK.model_copy(update={"session_id": "expired"})
    expired = repo.append_user_turn(scoped, "expired", 1)
    repo.finish_turn(scoped, expired, "finished", 1, enqueue=False)
    graph(repo, scoped, expired)
    derived(repo, scoped, expired)
    with repo._connection(write=True) as db:
        db.execute("""INSERT INTO turn_provenance(turn_id,scope_key,source_type,recorded_by_agent)
                      VALUES (%s,'[]','unknown','fixture')""", (expired.turn_id,))
    before = snapshot(repo)
    flags = ("gc", "--before", CUTOFF, "--tenant", TASK.tenant_id, "--task", TASK.task_id)
    preview = cli(target, *flags, "--dry-run")
    assert preview["status"] == "dry_run" and preview["protected_referenced_turns"] == protected
    assert preview["deleted"] == {
        "episodes": 1, "episode_turns": 1, "consolidation_jobs": 2, "turn_provenance": 1,
        "entity_edges": 1, "temporal_spans": 1, "turns_fts": 2, "turns_stem_fts": 2, "turns": 2,
        "entity_nodes": 1, "session_scenes": 1, "episodes_fts": 1, "session_scenes_fts": 1,
    }
    assert preview["deleted_vectors"] == dict(memory_vectors=0, turn_vectors=1, episode_vectors=1,
                                               session_scene_vectors=1)
    assert snapshot(repo) == before
    assert repo.try_acquire_worker_lease()
    refusal = cli(target, *flags, "--apply", "--no-backup", error=True)
    assert "Active ConsolidationWorker" in refusal["error"] and snapshot(repo) == before
    release(target, repo)
    archive = tmp_path / "pre-gc.tar.gz"
    applied = cli(target, *flags, "--apply", "--backup-out", archive, "--vacuum")
    assert applied["status"] == "applied" and applied["vacuumed"] and applied["append_only_triggers_ok"]
    assert applied["backup_path"] == "[explicit backup]" and applied["deleted"] == preview["deleted"]
    tables = pg_backup_verify(archive)["manifest"]["tables"]
    assert {k: v["rows"] for k, v in tables.items()} == {k: len(v) for k, v in before.items()}
    keep["consolidation_jobs"] = [v for v in keep["consolidation_jobs"] if json.loads(v)["status"] != "done"]
    assert snapshot(repo) == keep
    blocked_mutations(repo)
    assert cli(target, *flags, "--apply", "--no-backup")["status"] == "noop"
    record_property("pg_ops", f"gc_protected={protected} expired=2 other_scopes=3 lease_blocked=1 backup=1 noop=1")


def test_gc_nowait_drift_and_atomicity(database, cli, tmp_path, monkeypatch, record_property):
    target, repo = database()
    repo.append_user_turn(TASK, "eligible", 1)
    before = snapshot(repo)
    flags = ("gc", "--before", CUTOFF, "--apply")
    with repo._connection() as reader:
        reader.execute("SELECT * FROM turns").fetchall()
        cli(target, *flags, "--no-backup", error=True)

    def intervene(*args):
        pg_backup_ops.pg_backup(*args)
        with repo._connection(write=True) as db:
            db.execute("UPDATE turns_fts SET indexed_content=indexed_content")

    monkeypatch.setattr(pg_lifecycle_ops, "pg_backup", intervene)
    archive = tmp_path / "unmodified.tar.gz"
    err = cli(target, *flags, "--backup-out", archive, error=True)
    assert "Database changed" in err["error"] and pg_backup_verify(archive)["status"] == "verified"
    delete = pg_lifecycle_ops._delete

    def interrupted(db, names, plan):
        delete(db, names, plan)
        raise RuntimeError("simulated interrupt")

    monkeypatch.setattr(pg_lifecycle_ops, "_delete", interrupted)
    cli(target, *flags, "--no-backup", error=True)
    assert snapshot(repo) == before and pg_status(target)["triggers"]["turns_append_only"]["enabled"]
    record_property("pg_ops", "nowait=1 same_count_drift=1 interrupted_gc_rollback=1")


def test_redact_scoped_and_derived(database, cli, tmp_path, record_property):
    target, repo = database()
    word = "river" + uuid4().hex
    marker = "running " + word
    turn, first = seed(repo, marker)
    other = repo.append_user_turn(OTHER, marker, 1)
    lock = ledger(tmp_path, marker)
    original = lock.read_bytes()
    hidden = (word, marker)
    queries = [(repo.search_turns_fts, word), (repo.search_turns_fts, "run"), (repo.search_fts, word),
               (repo.search_episodes_fts, word), (repo.search_session_scenes_fts, word)]
    assert all(search(TASK, q) for search, q in queries)
    before = snapshot(repo)
    rejected = cli(target, "redact", "--match", marker, "--apply", error=True, hidden=hidden)
    assert rejected["error"] == "Match outside editable fields"
    flags = ("redact", "--tenant", "a", "--user", "reader", "--project-id", "p", "--task", "ops",
             "--turn-id", turn.turn_id, "--match", marker, "--project", tmp_path)
    preview = cli(target, *flags, "--dry-run", hidden=hidden)
    assert preview["decisions_lock_warning"] and preview["status"] == "dry_run"
    assert preview["affected_rows"] == dict.fromkeys(lifecycle_ops._FIELDS, 1) and len(preview["affected_rows"]) == 9
    assert preview["related_derived_rows"] == dict(memories=1, episodes=1, session_scenes=1)
    assert preview["deleted_vectors"] == dict.fromkeys(_VECTOR_TABLES, 1)
    assert preview["turn_ids"] == [turn.turn_id] and preview["memory_ids"] == [first.memory.memory_id]
    assert snapshot(repo) == before
    result = cli(target, *flags, "--apply", "--vacuum", hidden=hidden)
    assert result["status"] == "applied" and result["vacuumed"] and result["backup_path"] is None
    assert result["append_only_triggers_ok"] and result["affected_rows"] == preview["affected_rows"]
    assert lock.read_bytes() == original
    after = snapshot(repo)
    for name in lifecycle_ops._FIELDS:
        rows = [json.loads(r) for r in after[name] if json.loads(r).get("turn_id") != other.turn_id]
        row, = rows
        assert marker not in json.dumps(row)
        if name == "turn_provenance":
            assert row["meta_json"] == {"audit_id": first.audit.audit_id}
        else:
            assert "[REDACTED]" in json.dumps(row)
        if name in ("turns", "episodes"):
            assert row["content"] == "[REDACTED]" and row["token_count"] == len(b"[REDACTED]")
    assert all(not after[t] for t in _VECTOR_TABLES)
    assert not any(search(TASK, q) for search, q in queries)
    assert repo.search_turns_fts(OTHER, word)[0].turn_id == other.turn_id
    assert before["tool_results"] == after["tool_results"]
    blocked_mutations(repo)
    assert cli(target, *flags, "--apply", hidden=hidden)["status"] == "noop"
    record_property("pg_ops", "redact=9 immutable_rejected=1 old_fts_hits=0 fts_sources=5 vectors=4 echoed=0 audit=1")


def test_redact_safe_labels_and_explicit_backup(database, cli, tmp_path, record_property):
    target, repo = database()
    token = "slot" + uuid4().hex
    draft = MemoryDraft(memory_type="decision", visibility="task", expected_version=0,
                        slot_key=token, content=token, value={"values": [token]})
    turn, _ = repo.ingest_agent_event(TASK, draft, 1)
    path = tmp_path / "private.tar.gz"
    result = cli(target, "redact", "--session", TASK.session_id, "--match", token, "--match", turn.turn_id,
                 "--apply", "--backup-out", path, hidden=(token, turn.turn_id))
    assert result["affected_slots"] == ["[hidden]"] and result["turn_ids"] == ["[hidden]"]
    assert pg_backup_verify(path)["status"] == "verified"
    record_property("pg_ops", "hidden_labels=2 pre_redact_backup=1")


@pytest.fixture
def schema_lab(monkeypatch, tmp_path):
    """Keep both public and the target inside a fresh disposable test database."""
    admin = os.environ.get("MEMWEAVE_TEST_PG_DSN")
    if not admin:
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_PGVECTOR_DIM", "8")
    monkeypatch.delenv("MEMWEAVE_BACKUP_MAX_BYTES", raising=False)
    dbname = "mw_db_" + uuid4().hex
    role = "mw_role_" + uuid4().hex
    db_id, role_id = sql.Identifier(dbname), sql.Identifier(role)
    with psycopg.connect(admin, autocommit=True) as control:
        control.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOINHERIT").format(role_id))
        try:
            control.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(db_id))
            try:
                owner = make_conninfo(admin, dbname=dbname)
                limited = make_conninfo(owner, options="-c role=" + role)
                with psycopg.connect(owner) as db:
                    assert db.execute("SELECT current_database()").fetchone()[0] == dbname
                    db.execute("CREATE EXTENSION vector WITH SCHEMA public")
                    db.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role_id))
                yield owner, limited, role
            finally:
                control.execute(sql.SQL("DROP DATABASE {}").format(db_id))
        finally:
            control.execute(sql.SQL("DROP ROLE {}").format(role_id))


def schema_state(db, schema):
    from psycopg import sql

    names = db.execute("""SELECT c.relname,c.relkind FROM pg_catalog.pg_class c
                  JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                  WHERE n.nspname=%s AND c.relkind IN ('r','p','S') ORDER BY 1""", (schema,)).fetchall()
    state = {}
    for name, kind in names:
        # Compare sequence semantics, excluding the server's internal WAL allocation counter.
        pattern = ("SELECT json_build_array(last_value, is_called)::text FROM {} ORDER BY 1" if kind == "S"
                   else "SELECT to_jsonb(t)::text FROM {} t ORDER BY 1")
        query = sql.SQL(pattern).format(sql.Identifier(schema, name))
        state[name] = [r[0] for r in db.execute(query)]
    state["triggers"] = db.execute("""SELECT t.tgname,t.tgenabled FROM pg_catalog.pg_trigger t
                      JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
                      JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                      WHERE n.nspname=%s AND NOT t.tgisinternal ORDER BY 1""", (schema,)).fetchall()
    return state


@pytest.mark.parametrize("mode", ["authorized", "denied_public", "denied_empty"])
def test_schema_isolation(schema_lab, cli, tmp_path, monkeypatch, record_property, mode):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    owner, limited, role = schema_lab
    allowed = mode == "authorized"
    populated = mode != "denied_empty"
    schema = "mw_requested"
    target = PgTarget(limited, schema, 8)
    marker = "match" + uuid4().hex
    monkeypatch.setenv("MEMWEAVE_POSTGRES_DSN", owner)
    source = tmp_path / "known.tar.gz"
    requested = PostgresRepository(owner, schema=schema, pgvector_dim=8)
    public = PostgresRepository(owner, schema="public", pgvector_dim=8)
    try:
        requested.initialize()
        ids = {requested.append_user_turn(TASK, marker, 1).turn_id for _ in range(2)}
        if populated:
            public.initialize()
            assert public.append_user_turn(TASK, marker, 1).turn_id not in ids
        reference = cli(target, "backup", "--output", source)["manifest"]
    finally:
        requested.close()
        public.close()

    role_id = sql.Identifier(role)
    with psycopg.connect(owner, autocommit=True) as db:
        db.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(schema)))
        if populated:
            db.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}")
                       .format(role_id))
        if allowed:
            # Make the non-superuser operator the owner of this schema's objects.
            db.execute(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(sql.Identifier(schema), role_id))
            for name in COLUMNS:
                db.execute(sql.SQL("ALTER TABLE {} OWNER TO {}").format(sql.Identifier(schema, name), role_id))
        else:
            # Table grants alone do not imply namespace USAGE.
            db.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}")
                       .format(sql.Identifier(schema), role_id))
        with psycopg.connect(limited) as limited_db:
            assert limited_db.execute("SELECT current_user").fetchone()[0] == role
            assert limited_db.execute("SELECT has_schema_privilege(%s,'USAGE')", (schema,)).fetchone()[0] is allowed
            if populated:
                assert limited_db.execute("SELECT count(*) FROM public.turns").fetchone()[0] == 1
                assert limited_db.execute("SELECT has_table_privilege('public.turns','UPDATE')").fetchone()[0]
            else:
                assert limited_db.execute("SELECT to_regclass('public.turns')").fetchone()[0] is None
            if not allowed:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    limited_db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, "turns")))
                limited_db.rollback()

        before = schema_state(db, schema)
        control = schema_state(db, "public")
        monkeypatch.setenv("MEMWEAVE_POSTGRES_DSN", limited)
        missing = PgTarget(limited, "mw_absent", 8)
        assert cli(missing, "status")["status"] == "schema_missing"
        assert cli(missing, "migrate", "--dry-run")["create_schema"]
        assert cli(missing, "restore", source, "--dry-run")["action"] == "create"
        absent(missing)
        archive = tmp_path / "requested.tar.gz"
        pre_gc, pre_redact = tmp_path / "pre-gc.tar.gz", tmp_path / "pre-redact.tar.gz"
        gc = ("gc", "--before", CUTOFF)
        redact = ("redact", "--match", marker)
        if not allowed:
            args = [
                ("status",), ("migrate", "--dry-run"), ("migrate", "--apply"),
                ("backup", "--output", archive), ("restore", source, "--dry-run"),
                ("restore", source, "--apply", "--replace-schema"),
                (*gc, "--dry-run"), (*gc, "--apply", "--backup-out", pre_gc),
                (*redact, "--dry-run"), (*redact, "--apply", "--backup-out", pre_redact),
            ]
            settings = conninfo_to_dict(limited)
            hidden = [role, limited, owner, marker, "psycopg", "permission denied", "42501"]
            hidden.extend(settings[k] for k in ("password", "host") if settings.get(k))
            for cmd in args:
                result = cli(target, *cmd, error=True, hidden=hidden)
                assert result == {"error": "PostgreSQL target schema is inaccessible"}
                assert not any(path.exists() for path in (archive, pre_gc, pre_redact))
                assert schema_state(db, schema) == before and schema_state(db, "public") == control
            record_property("pg_ops", f"{mode} missing=3 denied={len(args)} exit=2 outputs=0 changes=0 echo=0")
            return

        state = cli(target, "status")
        assert state["status"] == "ready" and state["table_counts"]["turns"] == 2
        assert cli(target, "migrate", "--dry-run")["action"] == "noop"
        assert cli(target, "migrate", "--apply")["status"] == "noop"
        exported = cli(target, "backup", "--output", archive)["manifest"]
        assert exported["tables"] == reference["tables"]
        with tarfile.open(archive, "r:gz") as tar:
            assert {json.loads(row)["turn_id"] for row in tar.extractfile("tables/turns.jsonl")} == ids
        assert cli(target, "restore", archive, "--dry-run")["target_table_counts"]["turns"] == 2
        assert cli(target, *redact, "--dry-run")["affected_rows"]["turns"] == 2
        assert cli(target, *gc, "--dry-run")["deleted"]["turns"] == 2
        assert schema_state(db, schema) == before and schema_state(db, "public") == control
        assert cli(target, *redact, "--apply", "--backup-out", pre_redact)["affected_rows"]["turns"] == 2
        assert pg_backup_verify(pre_redact)["manifest"]["tables"] == reference["tables"]
        masked = schema_state(db, schema)
        assert {json.loads(r)["content"] for r in masked["turns"]} == {"[REDACTED]"}
        assert schema_state(db, "public") == control
        assert cli(target, *gc, "--apply", "--backup-out", pre_gc)["deleted"]["turns"] == 2
        assert pg_backup_verify(pre_gc)["manifest"]["tables"]["turns"]["rows"] == 2
        assert not schema_state(db, schema)["turns"] and schema_state(db, "public") == control
        assert cli(target, "restore", archive, "--apply", "--replace-schema")["status"] == "restored"
        assert schema_state(db, schema) == before and schema_state(db, "public") == control
        record_property("pg_ops", "authorized missing=3 target=2 public=1 commands=10 archive_identity=1 changes_public=0")
