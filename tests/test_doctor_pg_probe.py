"""Explicit PostgreSQL diagnostics must be read-only and must never echo DSNs."""
import json
import os
import socket
import subprocess
import sys
from uuid import uuid4

import pytest

from memweave.schemas import Scope
from memweave.storage.pg_store import PostgresRepository


AUDIT = """
import os, runpy, sys
def audit(event, args):
    if event in ('socket.connect', 'socket.sendto', 'socket.getaddrinfo', 'socket.gethostbyname'):
        os._exit(91)
    if event == 'import' and args[0] == 'psycopg':
        os._exit(92)
sys.addaudithook(audit)
runpy.run_module('memweave', run_name='__main__')
"""


def doctor(folder, dsn, *args, schema="public", guard=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEMWEAVE_", "PG", "QDRANT_"))}
    env.update(MEMWEAVE_POSTGRES_DSN=dsn, MEMWEAVE_POSTGRES_SCHEMA=schema, MEMWEAVE_MODE="fake")
    prefix = ["-c", AUDIT] if guard else ["-m", "memweave"]
    result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", *prefix, "doctor", "--json", *args],
                            cwd=folder, env=env, capture_output=True, timeout=20)
    assert result.returncode == 0
    assert not any(k in result.stdout + result.stderr for k in (
        dsn.encode(), b"127.0.0.1", b"example.invalid", b"probe-private", b"Traceback", b"OperationalError",
    ))
    return json.loads(result.stdout)


def test_doctor_default_and_sqlite_override_never_connect(tmp_path, record_property):
    dsn = "host=example.invalid user=probe-private"
    report = doctor(tmp_path, dsn, guard=True)
    assert report["storage"] == {"backend": "postgres", "dsn_configured": True}
    overridden = doctor(tmp_path, dsn, "--probe-db", "--db-path", "missing.db", guard=True)
    assert overridden["storage"]["backend"] == "sqlite" and "probe" not in overridden["storage"]
    assert not list(tmp_path.iterdir())
    record_property("doctor_offline", "no network or driver import")


def test_unreachable_database_does_not_disclose_target(tmp_path):
    # Holding a bound, non-listening loopback socket prevents a port allocation race.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dsn = "host=127.0.0.1 port=%d password=probe-private" % sock.getsockname()[1]
        report = doctor(tmp_path, dsn, "--probe-db")
    result = report["storage"]["probe"]
    assert result["reachable"] is False and result["error"] in {"driver_missing", "unreachable"}
    if report["dependencies"]["psycopg"]:
        assert result["error"] == "unreachable"
    assert all(result[k] is None for k in ("pgvector_version", "schema_version", "turns", "memories", "session_scenes"))
    assert any(result["error"] in warning for warning in report["warnings"])


def test_real_pg_doctor_existing_and_absent_schema(tmp_path, record_property):
    dsn = os.getenv("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql

    schema = "mw_diagnostics_" + uuid4().hex
    absent = doctor(tmp_path, dsn, "--probe-db", schema=schema)["storage"]["probe"]
    assert absent["reachable"] and absent["error"] == "schema_missing" and absent["turns"] is None
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0] is None
    repo = PostgresRepository(dsn, schema=schema)
    try:
        repo.initialize()
        scope = Scope(user_id="reader", project_id="probe", task_id="main", session_id="sample")
        repo.append_user_turn(scope, "Synthetic row", 2)

        def snapshot():
            with repo._connection() as db:
                return (db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall(),
                        db.execute("SELECT * FROM turns ORDER BY turn_seq").fetchall(),
                        db.execute("SELECT tablename FROM pg_tables WHERE schemaname=%s ORDER BY tablename",
                                   (schema,)).fetchall())

        before = snapshot()
        info = doctor(tmp_path, dsn, "--probe-db", schema=schema)["storage"]["probe"]
        with repo._connection() as db:
            version = db.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()["extversion"]
        assert info == dict(reachable=True, pgvector_version=version, schema_version=2, turns=1, memories=0,
                            session_scenes=0, error=None)
        assert snapshot() == before
        with repo._connection(write=True) as db:
            db.execute("DROP TABLE schema_migrations")
        legacy = doctor(tmp_path, dsn, "--probe-db", schema=schema)["storage"]["probe"]
        assert legacy["schema_version"] is None and legacy["turns"] == 1 and legacy["error"] == "schema_missing"
        with repo._connection() as db:
            assert db.execute("SELECT to_regclass(%s) AS name", (schema + ".schema_migrations",)).fetchone()["name"] is None
        record_property("pg_probe", json.dumps(info, sort_keys=True))
    finally:
        repo.close()
        with psycopg.connect(dsn) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
