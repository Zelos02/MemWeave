"""Restore historical format-1 archives inside disposable, role-isolated PG16 databases."""
from contextlib import closing
import json

import pytest

from memweave import pg_ops, sync_ledger
from memweave.pg_backup_ops import COLUMNS, IDENTITY
from memweave.schemas import EventDetails, MemoryDraft
from memweave.storage.pg_store import PgVectorStore, PostgresRepository
from memweave.sync_files import LOCK
from test_pg_ops_integration import (
    DIM, OTHER, TASK, VECTOR, absent, cli, continued_writes, derived, graph, schema_lab,
    schema_state, seed, snapshot, summary,
)
from test_v1_upgrade_compat_offline import HISTORY, command, historical


def _populate(repo):
    source, _ = seed(repo, "running streams")
    graph(repo, TASK, source)
    vectors = PgVectorStore(repo, dimension=8)
    old, = vectors.search_scenes(TASK, VECTOR, 2)
    change = repo.append_user_turn(TASK, "Jade", 1)
    revision = MemoryDraft(memory_type="task_state", visibility="task", slot_key="build",
                           expected_version=1, content="Jade").bind(change)
    updated = repo.write_memory(TASK, revision)
    assert updated.audit.action == "UPDATE"
    vectors.upsert(updated.memory, VECTOR)
    assert not vectors.search_scenes(TASK, VECTOR, 2)
    for i, content in enumerate(("Use Coral", "Use Jade")):
        draft = MemoryDraft(memory_type="decision", visibility="task", slot_key="release",
                            expected_version=i, content=content)
        _, result = repo.ingest_agent_event(
            TASK, draft, 2, details=EventDetails(source_type="human_confirmed", external_event_id=f"release-{i}"))
        assert result.memory.version == i + 1
    live = TASK.model_copy(update={"session_id": "current"})
    derived(repo, live, repo.append_user_turn(live, "active scene", 2))
    repo.finish_turn(TASK, change, "reply", 1, enqueue=False)
    another = repo.append_user_turn(OTHER, "separate tenant", 2)
    vectors.upsert_turn(another, VECTOR)
    summary(repo, change, source, change)
    with repo._connection(write=True) as db:
        db.execute("INSERT INTO compaction_usage VALUES (1,1,1)")
    clean, = vectors.search_scenes(TASK, VECTOR, 2)
    assert old.scene_id != clean.scene_id
    return old.scene_id, clean.scene_id


@pytest.mark.parametrize("version", HISTORY)
def test_history_and_schema_binding(schema_lab, cli, version, tmp_path, monkeypatch, record_property):
    import psycopg
    from psycopg import sql

    # schema_lab creates an entire private database, including its public schema.
    owner, limited, role = schema_lab
    monkeypatch.setenv("MEMWEAVE_POSTGRES_DSN", owner)
    src = pg_ops.PgTarget(owner, "mw_source", 8)
    dst = pg_ops.PgTarget(owner, "mw_restored", 8)
    lock = tmp_path / LOCK
    lock.parent.mkdir()
    lock.write_bytes(sync_ledger.encode({"release": sync_ledger.entry("release", "Use Jade")}))
    source = tmp_path / "current.tar.gz"
    with closing(PostgresRepository(owner, schema=src.schema, pgvector_dim=8)) as repo:
        repo.initialize()
        dirty, clean = _populate(repo)
        original = snapshot(repo)
        assert len(original) == len(COLUMNS) == 27 and all(original.values())
        assert {row["scene_id"]: row["dirty"] for row in map(json.loads, original["session_scenes"])} == {
            dirty: True, clean: False}
        revisions = [row for row in map(json.loads, original["memories"]) if row["memory_type"] == "decision"]
        assert sorted((row["version"], row["status"]) for row in revisions) == [(1, "superseded"), (2, "active")]
        exported = cli(src, "backup", "--include-lock", "--project", tmp_path, "--output", source)["manifest"]
        assert exported["includes_vectors"] and snapshot(repo) == original

    archive = tmp_path / "historical.tar.gz"
    meta = historical(source, archive, version)
    assert meta["format_version"] == 1 and meta["backend"] == "postgres"
    assert {k: v["rows"] for k, v in meta["tables"].items()} == {k: len(v) for k, v in original.items()}
    assert command(tmp_path, "pg", "backup", "verify", archive, offline=True)["manifest"] == meta
    target = tmp_path / "target"
    target.mkdir()
    args = ("restore", archive, *DIM, "--project", target, "--restore-lock")
    assert cli(dst, *args, "--dry-run")["action"] == "create"
    absent(dst)
    result = cli(dst, *args, "--apply")
    assert result["status"] == "restored" and result["triggers_ok"] and result["restored_lock"]
    assert (target / LOCK).read_bytes() == lock.read_bytes()

    with psycopg.connect(owner, autocommit=True) as db:
        baseline = schema_state(db, dst.schema)
        for _ in range(2):
            assert cli(dst, "status")["status"] == "ready"
            assert schema_state(db, dst.schema) == baseline
            assert cli(dst, "migrate", "--apply", *DIM)["status"] == "noop"
            assert schema_state(db, dst.schema) == baseline
        for field, value in (("format_version", 2), ("schema_version", max(pg_ops.VERSIONS) + 1)):
            invalid = tmp_path / f"future-{field}.tar.gz"
            historical(source, invalid, version, **{field: value})
            command(tmp_path, "pg", "backup", "verify", invalid, status=2, offline=True)
            cli(dst, "restore", invalid, "--replace-schema", "--apply", *DIM, error=True)
            assert schema_state(db, dst.schema) == baseline

    with closing(PostgresRepository(owner, schema=dst.schema, pgvector_dim=8)) as restored:
        assert snapshot(restored) == original
        restored.initialize()
        vectors = PgVectorStore(restored, dimension=8)
        assert [r.scene_id for r in vectors.search_scenes(TASK, VECTOR, 2)] == [clean]
        assert all(search(TASK, VECTOR, 2) for search in (vectors.search, vectors.search_turns, vectors.search_episodes))
        continued_writes(restored, original)
        assert len(IDENTITY) == 3

    # Provide a readable same-named table in public. Table privileges in the
    # restored namespace must not compensate for the missing USAGE grant.
    with closing(PostgresRepository(owner, schema="public", pgvector_dim=8)) as fallback:
        fallback.initialize()
        fallback.append_user_turn(TASK, "public sentinel", 2)
    with psycopg.connect(owner, autocommit=True) as db:
        name, grantee = sql.Identifier(dst.schema), sql.Identifier(role)
        db.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(name))
        for namespace in (name, sql.Identifier("public")):
            db.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(namespace, grantee))
        with psycopg.connect(limited) as restricted:
            assert restricted.execute("SELECT current_user").fetchone()[0] == role
            assert not restricted.execute("SELECT has_schema_privilege(%s, 'USAGE')", (dst.schema,)).fetchone()[0]
            assert restricted.execute("SELECT count(*) FROM public.turns").fetchone() == (1,)
        before = {n: schema_state(db, n) for n in (dst.schema, "public")}
        monkeypatch.setenv("MEMWEAVE_POSTGRES_DSN", limited)
        denied = tmp_path / "denied.tar.gz"
        error = cli(dst, "backup", "--output", denied, error=True, hidden=(role, limited, owner))
        assert error == {"error": "PostgreSQL target schema is inaccessible"} and not denied.exists()
        assert before == {n: schema_state(db, n) for n in before}
    record_property("v1_pg", f"producer={version} format=1 tables=27 rows={meta['total_rows']} "
                    "offline=1 scenes=dirty+clean vectors=4 identity=3 noop=2 status_readonly=2 "
                    "future_rejections=4 restricted_backup=2 published=0")
