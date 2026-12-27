"""PostgreSQL CLI boundaries and logical archives, with the driver and network forbidden."""

import io
import json
import os
import subprocess
import sys
import tarfile
from hashlib import sha256
from uuid import uuid4

import pytest

from memweave import __version__, cli_pg
from memweave.pg_backup_ops import COLUMNS, pg_backup_verify
from memweave.pg_ops import PgOpsError, pg_status, resolve_pg_target
from memweave.storage.pg_store import _SCHEMA_TABLES, _VECTOR_TABLES

AUDIT = """
import os, runpy, sys
def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.gethostbyname'):
        os._exit(83)
    if event == 'import' and args[0].split('.')[0] in ('psycopg', 'psycopg_pool'):
        os._exit(84)
sys.addaudithook(guard)
runpy.run_module('memweave', run_name='__main__')
"""
STAMP = "2026-12-01T01:02:03.456789+00:00"


def invoke(root, *args, error=False, hidden=(), limit=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEMWEAVE_", "PG"))}
    if limit:
        env["MEMWEAVE_BACKUP_MAX_BYTES"] = str(limit)
    proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", AUDIT, *map(str, args)],
                          cwd=root, env=env, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
    assert proc.returncode == (2 if error else 0) and not proc.stderr
    assert all(v.encode() not in proc.stdout for v in ("Traceback", "OperationalError", *hidden))
    if "--json" in args:
        result = json.loads(proc.stdout)
        assert ("error" in result) is error
        return result
    return proc.stdout


@pytest.mark.parametrize("args", ["", "status", "migrate", "backup", "backup verify", "restore", "gc", "redact"])
def test_help(tmp_path, args):
    raw = invoke(tmp_path, "pg", *args.split(), "--help")
    assert b"memweave pg" in raw and b"--dsn" not in raw
    if not args:
        assert all(name in raw for name in (b"status", b"migrate", b"backup", b"restore", b"gc", b"redact"))


def test_early_errors(tmp_path):
    marker = uuid4().hex
    for args in (["--host", "127.0.0.1", "pg", "redact", "--match", marker],
                 ["--port=7000", "pg", "redact", "--regex", marker],
                 ["--dsn", marker, "pg", "status"], ["--ho=localhost", "pg", "redact", "--match", marker],
                 ["pg", "redact", "--match", marker, "--host", "127.0.0.1"],
                 ["pg", "status", "--dsn", marker], ["pg", "status"]):
        report = invoke(tmp_path, *args, "--json", error=True, hidden=[marker, "127.0.0.1"])
        assert set(report) == {"error"}
    assert "MEMWEAVE_POSTGRES_DSN is required" == report["error"]


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    token = uuid4().hex
    for name in ("MEMWEAVE_POSTGRES_SCHEMA", "MEMWEAVE_PGVECTOR_DIM", "MEMWEAVE_BACKUP_MAX_BYTES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MEMWEAVE_POSTGRES_DSN", token)
    attempts = []
    monkeypatch.setattr("memweave.pg_ops._connect", lambda *a: attempts.append(True))
    yield token
    assert not attempts


def rejected(capsys, token, *args):
    assert cli_pg.main([*args, "--json"]) == 2
    output = capsys.readouterr()
    assert not output.err and token not in output.out and "Traceback" not in output.out
    assert set(json.loads(output.out)) == {"error"}


@pytest.mark.parametrize("schema", ["pg_catalog", "pg_custom", "information_schema", "a;select", " Mixed",
                                    "quoted\"", "", "a" * 64, "end\n"])
def test_schema_before_connection(isolated, schema, capsys):
    rejected(capsys, isolated, "status", "--schema", schema)


def test_config(isolated, tmp_path, monkeypatch):
    path = tmp_path / "options.conf"
    path.write_text("MEMWEAVE_POSTGRES_DSN=unused\nMEMWEAVE_POSTGRES_SCHEMA=blue\nMEMWEAVE_PGVECTOR_DIM=7\n", "utf8")
    target = resolve_pg_target(env_file=path)
    assert target.dsn == isolated and target.schema == "blue" and target.pgvector_dim == 7
    assert isolated not in repr(target)
    monkeypatch.setenv("MEMWEAVE_POSTGRES_SCHEMA", "green")
    assert resolve_pg_target(env_file=path).schema == "green"
    assert resolve_pg_target(env_file=path, schema="fresh", pgvector_dim=2000).schema == "fresh"
    for bad in (True, 1.0, -1, 2001, "8"):
        with pytest.raises(PgOpsError):
            resolve_pg_target(pgvector_dim=bad)
    for bad in ("//invalid/share", "file:config", "NUL", "folder/../config", "missing"):
        with pytest.raises(PgOpsError):
            resolve_pg_target(env_file=bad)
    monkeypatch.delenv("MEMWEAVE_POSTGRES_DSN")
    assert resolve_pg_target(env_file=path).dsn == "unused"


@pytest.mark.parametrize("args", [
    ["gc", "--older-than", "0d", "--apply"],
    ["gc", "--before", STAMP, "--apply", "--backup-out", "file", "--no-backup"],
    ["gc", "--older-than", "0d", "--backup-out", "server.json"],
    ["gc", "--older-than", "0d", "--no-backup", "--apply", "--backup-out", "output"],
    ["gc", "--before", "2020-01-01"], ["gc", "--older-than", "-1d"],
    ["gc", "--older-than", "0d", "--tenant", " "], ["migrate", "--pgvector-dim", "2001"],
    ["redact", "--regex", "(a+)+$"], ["redact", "--regex", ".*"], ["redact", "--regex", "["],
    ["redact", "--match", "needle", "--replacement", ""],
    ["redact", "--match", "needle", "--replacement", "line\nbreak"],
    ["redact", "--match", "needle", "--replacement", "x" * 129],
    ["redact", "--mat", "needle"], ["redact", "--match-file", "NUL"],
    ["backup", "--output", "decisions.lock.json"], ["backup", "--include-lock", "--output", "out"],
])
def test_rejections(isolated, capsys, args):
    rejected(capsys, isolated, *args)


def test_match_stdin_and_safe_errors(isolated, capsys, monkeypatch):
    seen = []
    def capture(target, **kwargs):
        seen.append(kwargs["literals"])
        raise RuntimeError(isolated)
    monkeypatch.setattr(cli_pg, "pg_redact", capture)
    monkeypatch.setattr(sys, "stdin", io.StringIO(isolated + "\n"))
    rejected(capsys, isolated, "redact", "--match-file", "-")
    assert seen == [[isolated]]
    def fail(*args):
        raise RuntimeError(isolated)
    monkeypatch.setattr("memweave.pg_ops._connect", fail)
    with pytest.raises(PgOpsError) as err:
        pg_status(resolve_pg_target())
    assert isolated not in str(err.value)
    rejected(capsys, isolated, "status")


def archive(path, *, vectors=True, lock=False, damage=None):
    assert set(COLUMNS) == _SCHEMA_TABLES | {"schema_migrations"} and len(COLUMNS) == 27
    tables = {k: b"" for k in COLUMNS if vectors or k not in _VECTOR_TABLES}
    tables["schema_migrations"] = b"".join(
        json.dumps(dict(version=i, name="fixture", applied_at=STAMP)).encode() + b"\n" for i in (1, 2))
    if damage in ("nan", "duplicate_key", "infinity", "array"):
        tables["compaction_usage"] = {
            "nan": b'{"id":1,"prompt_tokens":NaN,"output_tokens":0}\n',
            "infinity": b'{"id":1,"prompt_tokens":Infinity,"output_tokens":0}\n',
            "duplicate_key": b'{"id":1,"id":1,"prompt_tokens":0,"output_tokens":0}\n',
            "array": b"[]\n",
        }[damage]
    if damage == "vector":
        tables["turn_vectors"] = b'{"turn_id":"test","embedding":"[1,NaN]"}\n'
    stats = {k: dict(rows=v.count(b"\n"), bytes=len(v), sha256=sha256(v).hexdigest()) for k, v in tables.items()}
    data = dict(format_version=1, backend="postgres", memweave_version=__version__, created_at=STAMP,
                schema_version=2, pgvector_version="0.8.0", includes_vectors=vectors, tables=stats,
                total_rows=sum(s["rows"] for s in stats.values()), has_decisions_lock=lock)
    members = {f"tables/{k}.jsonl": v for k, v in tables.items()}
    if lock:
        raw = b'{"decisions":[]}'
        members["decisions.lock.json"] = raw if damage != "ledger" else b'{"decisions":{}}'
        data.update(decisions_lock_bytes=len(raw), decisions_lock_sha256=sha256(raw).hexdigest())
    if damage == "digest":
        stats["turns"]["sha256"] = "0" * 64
    elif damage in ("rows", "bytes"):
        stats["turns"][damage] += 1
    elif damage == "flag":
        data["format_version"] = True
    elif damage == "missing":
        del members["tables/turns.jsonl"]
    elif damage == "unknown":
        members["tables/other.jsonl"] = b""
    elif damage == "escape":
        members["../escape"] = b"x"
    members["manifest.json"] = json.dumps(data).encode()
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT if damage == "pax" else tarfile.USTAR_FORMAT) as tar:
        for name, raw in members.items():
            header = tarfile.TarInfo(name)
            header.size, header.mode = len(raw), 0o600
            if name == "manifest.json":
                if damage == "pax":
                    header.pax_headers = {"comment": "hidden"}
                if damage in ("symlink", "hardlink", "gnu"):
                    header.type = {"symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE,
                                   "gnu": tarfile.GNUTYPE_LONGNAME}[damage]
            tar.addfile(header, io.BytesIO(raw))
        if damage == "duplicate":
            tar.addfile(tarfile.TarInfo("tables/turns.jsonl"), io.BytesIO())
    return data


@pytest.mark.parametrize("vectors,lock", [(True, False), (False, False), (True, True)])
def test_audited_verify(tmp_path, vectors, lock, record_property):
    path = tmp_path / "fixture.tar.gz"
    meta = archive(path, vectors=vectors, lock=lock)
    assert len(meta["tables"]) == (27 if vectors else 23)
    result = invoke(tmp_path, "pg", "backup", "verify", path, "--json")
    assert result == pg_backup_verify(path) == dict(status="verified", manifest=meta)
    record_property("offline_pg", f"tables={len(meta['tables'])} lock={lock} driver=0 network=0")


@pytest.mark.parametrize("damage", ["digest", "rows", "bytes", "flag", "duplicate", "unknown", "escape", "missing",
                                    "symlink", "hardlink", "pax", "gnu", "duplicate_key", "nan", "infinity",
                                    "array", "limit", "vector", "ledger", "truncated", "tail"])
def test_offline_tampering(tmp_path, isolated, damage, capsys, monkeypatch):
    path = tmp_path / "broken.tar.gz"
    archive(path, lock=True, damage=damage)
    if damage == "limit":
        monkeypatch.setenv("MEMWEAVE_BACKUP_MAX_BYTES", "256")
    elif damage == "truncated":
        path.write_bytes(path.read_bytes()[:-8])
    elif damage == "tail":
        path.write_bytes(path.read_bytes() + b"bad")
    for args in (["backup", "verify"], ["restore"], ["restore", "--apply"]):
        rejected(capsys, isolated, *args, str(path))
    assert not (tmp_path.parent / "escape").exists()
