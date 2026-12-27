"""Portable logical PostgreSQL archives. The offline reader never imports a driver."""

from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import tarfile
import tempfile

from . import __version__, backup_ops as files
from . import pg_ops as pg
from .pg_ops import PgOpsError, local, require, safe
from .storage.pg_store import _VECTOR_TABLES

# Trusted projection, in FK order. The four stored tsvectors are computed by PostgreSQL.
_FIELDS = {
    "turns": (
        "turn_seq turn_id tenant_id user_id project_id task_id session_id role content "
        "token_count created_at source_turn_ids"),
    "turns_fts": "turn_seq indexed_content",
    "turns_stem_fts": "turn_seq words",
    "core_blocks": "block_id scope_key block_type content_json version last_source_turn_seq updated_at",
    "memories": (
        "memory_id scope_key scope_tenant_id scope_user_id scope_project_id scope_task_id "
        "scope_session_id scope_agent_id visibility memory_type slot_key content value_json "
        "version status valid_from valid_to superseded_by source_turn_id source_turn_seq "
        "created_by is_tombstone indexed_content"),
    "memory_sources": "memory_id source_turn_id source_turn_seq",
    "entity_nodes": (
        "entity_id scope_key tenant_id user_id project_id task_id canonical_name norm_key "
        "entity_type"),
    "entity_edges": "entity_id target_kind target_id relation source_turn_seq weight",
    "entity_dossiers": (
        "dossier_id tenant_id user_id project_id task_id entity_key entity_name summary_json "
        "source_memory_ids source_turn_ids version dirty updated_at"),
    "session_scenes": (
        "scene_id tenant_id user_id project_id task_id session_id session_date title "
        "summary_json source_turn_ids content start_turn_seq end_turn_seq version dirty "
        "updated_at"),
    "session_scenes_fts": "scene_id indexed_content",
    "temporal_spans": (
        "span_id scope_key tenant_id user_id project_id task_id target_kind target_id "
        "source_turn_seq span_kind granularity start_ms end_ms anchor_text"),
    "memory_audit_logs": (
        "event_seq audit_id action target_memory_id old_memory_id source_turn_id "
        "source_turn_seq reason created_at scope_key slot_key memory_type visibility "
        "created_by confidence"),
    "consolidation_jobs": (
        "job_id turn_id source_turn_seq status attempts created_at agent_id last_error "
        "prompt_tokens output_tokens extraction_usage_attempt"),
    "session_summaries": (
        "scope_key agent_id version covered_until_turn_seq summary_json updated_at "
        "prompt_tokens output_tokens"),
    "compaction_usage": "id prompt_tokens output_tokens",
    "tool_results": "result_seq result_id source_turn_id tool_name content token_count created_at",
    "memory_vectors": "memory_id version embedding",
    "turn_vectors": "turn_id embedding",
    "episodes": (
        "episode_id tenant_id user_id project_id task_id session_id agent_id start_turn_seq "
        "end_turn_seq created_at content token_count"),
    "episode_turns": "episode_id turn_id turn_seq",
    "episodes_fts": "episode_id indexed_content",
    "episode_vectors": "episode_id embedding",
    "session_scene_vectors": "scene_id embedding",
    "turn_provenance": (
        "turn_id scope_key source_type external_event_id event_time recorded_by_agent "
        "meta_json"),
    "memory_code_anchors": (
        "anchor_id memory_id scope_key repo branch commit_sha rel_path snippet_hash "
        "test_summary"),
    "schema_migrations": "version name applied_at",
}
COLUMNS = {table: names.split() for table, names in _FIELDS.items()}
IDENTITY = {"turns": "turn_seq", "memory_audit_logs": "event_seq", "tool_results": "result_seq"}
ORDER = {"memory_sources": "memory_id, source_turn_id", "entity_edges": "entity_id, target_kind, target_id",
         "episode_turns": "episode_id, turn_id"}
JSON_COLUMNS = {"source_turn_ids", "content_json", "value_json", "summary_json", "source_memory_ids", "meta_json"}
TIMES = {"created_at", "updated_at", "valid_from", "valid_to", "event_time", "applied_at"}
CASTS = {**dict.fromkeys(JSON_COLUMNS, "jsonb"), "embedding": "vector", "words": "tsvector"}
STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
INVALID = "Invalid or damaged PostgreSQL backup"


def _check(ok):
    require(ok, INVALID)


def _timestamp(value):
    _check(isinstance(value, str) and re.fullmatch(STAMP, value))
    return datetime.fromisoformat(value)


def _nonfinite(_):
    raise PgOpsError(INVALID)


def _decode(raw):
    return json.loads(raw.decode("utf8"), parse_constant=_nonfinite, parse_float=Decimal,
                      object_pairs_hook=files._unique)


def _dump(value):
    # Preserve arbitrary-precision JSONB numerics, including nested decimals.
    if isinstance(value, Decimal):
        _check(value.is_finite())
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(_dump(k) + ":" + _dump(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(_dump, value)) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _validate_row(table, row):
    _check(isinstance(row, dict))
    expected = set(COLUMNS[table])
    # Omitted nullable JSON columns represent SQL NULL. JSON null is present.
    _check(row.keys() <= expected and expected - row.keys() <= {"value_json", "meta_json"})
    for key in TIMES.intersection(row):
        if row[key] is not None:
            _timestamp(row[key])
    if table in IDENTITY:
        seq = row[IDENTITY[table]]
        _check(type(seq) is int and 0 < seq < 2**63)
    if table in _VECTOR_TABLES:
        value = row["embedding"]
        _check(isinstance(value, str))
        vector = files._json(value.encode())
        _check(isinstance(vector, list) and vector and all(type(v) in (float, int) and math.isfinite(v)
                                                         and abs(v) <= 3.4028235e38 for v in vector))
    if table == "schema_migrations":
        _check(type(row["version"]) is int and row["version"] in pg.VERSIONS)


def _tables(include):
    return [table for table in COLUMNS if include or table not in _VECTOR_TABLES]


def _member(table):
    return "tables/" + table + ".jsonl"


def _manifest(version, stamp, schema, vector, include, tables, lock):
    _check(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version))
    _check(isinstance(vector, str) and re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", vector))
    _timestamp(stamp)
    _check(type(schema) is int and schema in pg.VERSIONS and type(include) is bool)
    _check(set(tables) == set(_tables(include)))
    data = dict(format_version=1, backend="postgres", memweave_version=version, created_at=stamp,
                schema_version=schema, pgvector_version=vector, includes_vectors=include, tables=tables,
                total_rows=sum(t["rows"] for t in tables.values()), has_decisions_lock=lock is not None)
    if lock is not None:
        data.update(decisions_lock_bytes=len(lock), decisions_lock_sha256=hashlib.sha256(lock).hexdigest())
    return data


def _rows(table, path):
    with path.open("rb") as data:
        for line in data:
            _check(line.endswith(b"\n"))
            row = _decode(line)
            _validate_row(table, row)
            yield row


def _unpack(archive, folder):
    """Check physical records before tarfile could interpret any extended member."""
    limit = files._limit()
    names = {_member(t): t for t in COLUMNS}
    caps = {files.MANIFEST: files.MIB, files.LEDGER: files.LOCK_LIMIT, **dict.fromkeys(names, limit)}
    seen, tables = set(), {}
    zero = bytes(512)
    with gzip.open(archive, "rb") as stream:
        while True:
            header = stream.read(512)
            _check(len(header) == 512)
            if header == zero:
                _check(stream.read(512) == zero)
                tail = stream.read(tarfile.RECORDSIZE + 1)
                _check(len(tail) <= tarfile.RECORDSIZE and not len(tail) % 512 and not any(tail))
                break
            entry = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
            name = entry.name
            _check(name in caps and name not in seen and entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                   and header[257:265] == tarfile.POSIX_MAGIC and not any(header[157:257])
                   and header[:100] == name.encode().ljust(100, b"\0") and not any(header[345:])
                   and re.fullmatch(b"[0-7]{11}[\x00 ]", header[124:136])
                   and 0 <= entry.size <= min(limit, caps[name]))
            limit -= entry.size
            seen.add(name)
            # Only our fixed local filenames are used, never a path from the tar header.
            target = folder / names.get(name, name)
            remaining = entry.size
            digest = hashlib.sha256()
            with target.open("xb") as out:
                while remaining:
                    chunk = stream.read(min(remaining, files.MIB))
                    _check(chunk)
                    out.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            padding = -entry.size % 512
            _check(stream.read(padding) == bytes(padding))
            if name in names:
                key = names[name]
                count = sum(1 for _ in _rows(key, target))
                tables[key] = dict(rows=count, bytes=entry.size, sha256=digest.hexdigest())
    _check(files.MANIFEST in seen)
    lock = files._read_lock(folder / files.LEDGER) if files.LEDGER in seen else None
    meta = files._json((folder / files.MANIFEST).read_bytes())
    _check(isinstance(meta, dict))
    expected = _manifest(meta["memweave_version"], meta["created_at"], meta["schema_version"],
                         meta["pgvector_version"], meta["includes_vectors"], tables, lock)
    _check(json.dumps(meta, sort_keys=True) == json.dumps(expected, sort_keys=True))
    return expected


@contextmanager
def _verified(archive_path):
    path = local(archive_path, existing=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        try:
            meta = _unpack(path, folder)
        except Exception:
            raise PgOpsError(INVALID) from None
        yield meta, folder


@safe
def pg_backup_verify(archive_path):
    with _verified(archive_path) as (meta, _):
        return dict(status="verified", manifest=meta)


@safe
def new_output(value):
    output = local(value)
    reserved = {"server.json", files.LEDGER}
    require(not output.exists() and all(p.name.casefold() not in reserved for p in (output, *output.parents)),
            "Backup destination already exists or is reserved")
    return output


def _ledger_path(value):
    path = local(value)
    require(path.name == files.LEDGER and path.parent.name == ".memweave"
            and path.parent.parent.is_dir(), "Invalid project ledger path")
    return path


def _export(db, target, table, path, limit):
    columns = [f"{c}::text AS {c}" if c in CASTS else c for c in COLUMNS[table]]
    order = ORDER.get(table, COLUMNS[table][0])
    source = pg.relation(target, table).as_string(db)
    count = size = 0
    digest = hashlib.sha256()
    with db.cursor(name="mw_logical_export") as cursor, path.open("xb") as out:
        cursor.execute(f"SELECT {', '.join(columns)} FROM {source} ORDER BY {order}")
        for row in cursor:
            for k in JSON_COLUMNS.intersection(row):
                if row[k] is None:
                    del row[k]
                else:
                    row[k] = _decode(row[k].encode())
            for k in TIMES.intersection(row):
                if row[k] is not None:
                    row[k] = row[k].astimezone(UTC).isoformat()
            _validate_row(table, row)
            line = (_dump(row) + "\n").encode()
            size += len(line)
            require(size <= limit, "Backup size limit exceeded")
            out.write(line)
            count += 1
            digest.update(line)
    return dict(rows=count, bytes=size, sha256=digest.hexdigest())


@safe
def pg_backup(target, output_path, *, exclude_vectors=False, lock_path=None):
    require(type(exclude_vectors) is bool)
    output = new_output(output_path)
    lock = files._read_lock(_ledger_path(lock_path)) if lock_path is not None else None
    limit = files._limit() - len(lock or b"")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local(output.parent, directory=True)) as tmp:
        folder = Path(tmp)
        tables = {}
        with pg.transaction(target) as db:
            pg.check_tables(db, target)
            vector = pg.extension(db)
            require(vector, "Missing vector extension")
            versions = pg.migrations(db, target)
            require(tuple(versions) == pg.VERSIONS, "Unsupported schema version")
            stamp = datetime.now(UTC).isoformat()
            for table in _tables(not exclude_vectors):
                tables[table] = _export(db, target, table, folder / table, limit)
                limit -= tables[table]["bytes"]
        data = _manifest(__version__, stamp, max(versions), vector["extversion"], not exclude_vectors, tables, lock)
        raw = json.dumps(data, allow_nan=False, sort_keys=True).encode()
        require(len(raw) <= limit, "Backup size limit exceeded")
        staged = folder / "archive"
        with staged.open("xb") as f, gzip.GzipFile(filename="", fileobj=f, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
                files._member(archive, files.MANIFEST, io.BytesIO(raw), len(raw))
                for table, info in tables.items():
                    with (folder / table).open("rb") as stream:
                        files._member(archive, _member(table), stream, info["bytes"])
                if lock is not None:
                    files._member(archive, files.LEDGER, io.BytesIO(lock), len(lock))
        staged.chmod(0o600)
        files._publish_new(staged, output)
    return dict(status="backed_up", manifest=data)


def _values(table, folder):
    for row in _rows(table, folder / table):
        args = []
        for col in COLUMNS[table]:
            val = row.get(col)
            if col in JSON_COLUMNS and col in row:
                val = _dump(val)
            elif col in TIMES and val is not None:
                val = _timestamp(val)
            elif isinstance(val, Decimal):
                val = float(val)
                _check(math.isfinite(val))
            args.append(val)
        yield args


def _insert(db, target, table, folder):
    columns = COLUMNS[table]
    args = ", ".join("%s::" + CASTS[c] if c in CASTS else "%s" for c in columns)
    override = " OVERRIDING SYSTEM VALUE" if table in IDENTITY else ""
    dest = pg.relation(target, table).as_string(db)
    sql = f"INSERT INTO {dest} ({', '.join(columns)}){override} VALUES ({args})"
    with db.cursor() as cursor:
        cursor.executemany(sql, _values(table, folder))
        return cursor.rowcount


def _has_data(counts):
    return any(n for table, n in counts.items() if table != "schema_migrations")


def _preview(target, data, lock):
    with pg.transaction(target, probe=True) as db:
        exists = pg.schema_access(db, target, allow_missing=True)
        counts = pg.table_counts(db, target, pg.present(db, target))
    used = _has_data(counts)
    return dict(status="dry_run", action="replace" if used else "populate" if exists else "create",
                target_schema_exists=exists, target_has_data=used, requires_replace_schema=used,
                target_table_counts=counts, archive_table_counts={t: r["rows"] for t, r in data["tables"].items()},
                manifest=data, restore_lock=bool(lock))


def _prepare(db, target, repo, replace):
    from psycopg import sql

    repo._lock(db, "extension", "vector", global_=True)
    if pg.extension(db) is None:
        db.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    if not pg.schema_access(db, target, allow_missing=True):
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(target.schema)))
    repo._vector_schema = pg.search_path(db, target)["nspname"]
    repo._lock(db, "schema", "migrate")
    present = pg.present(db, target)
    pg.lock_tables(db, target, present)
    counts = pg.table_counts(db, target, present)
    used = _has_data(counts)
    require(not used or replace, "Target contains data. Use --replace-schema to replace MemWeave tables")
    repo._migrate(db)
    pg.lock_tables(db, target)
    pg.check_tables(db, target)
    return used


def _restore_data(db, target, folder, data):
    # One RESTRICT statement can truncate internally linked tables. An external
    # referencing table causes refusal. RESTART makes sequence resets transactional.
    tables = data["tables"]
    names = pg.relations(db, target)
    with pg.suspended(db, target, tools=True):
        db.execute("TRUNCATE TABLE " + ", ".join("ONLY " + names[name] for name in reversed(COLUMNS))
                   + " RESTART IDENTITY RESTRICT")
        db.execute("SET CONSTRAINTS ALL DEFERRED")
        for table in _tables(data["includes_vectors"]):
            if tables[table]["rows"]:
                _check(_insert(db, target, table, folder) == tables[table]["rows"])
    versions = tuple(pg.migrations(db, target))
    _check(versions == pg.VERSIONS and max(versions) == data["schema_version"])
    if target.pgvector_dim:
        require(pg.hnsw(db, target)["aligned"], "HNSW verification failed")
    expected = {t: tables[t]["rows"] if t in tables else 0 for t in COLUMNS}
    require(pg.table_counts(db, target) == expected, "Restored row counts differ")
    for table, col in IDENTITY.items():
        sql = (f"SELECT pg_catalog.setval(pg_catalog.pg_get_serial_sequence(%s,%s),coalesce(max({col}),1),"
               f"max({col}) IS NOT NULL) AS value FROM {names[table]}")
        require(db.execute(sql, (names[table], col)).fetchone()["value"] is not None,
                "Identity reset failed")


def _install_lock(path, original, folder, data):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=local(path.parent, directory=True)) as tmp:
            staged = Path(tmp) / files.LEDGER
            staged.write_bytes(files._read_lock(folder / files.LEDGER))
            staged.chmod(0o600)
            files._sync(staged)
            _check(files._digest(staged) == data["decisions_lock_sha256"])
            _check(files._stamp(path) == original)
            if original is None:
                files._publish_new(staged, path)
            else:
                os.replace(staged, path)
            _check(files._digest(path) == data["decisions_lock_sha256"])
    except Exception:
        raise PgOpsError("Database committed. Decisions lock installation failed") from None


@safe
def pg_restore(target, archive_path, *, apply=False, replace_schema=False, lock_path=None):
    require(type(apply) is bool and type(replace_schema) is bool)
    with _verified(archive_path) as (data, folder):
        lock = _ledger_path(lock_path) if lock_path is not None else None
        require(not lock or data["has_decisions_lock"], "Archive contains no decisions lock")
        require(not lock or lock != local(archive_path), "Conflicting archive and ledger paths")
        if not apply:
            return _preview(target, data, lock)
        original = files._stamp(lock) if lock else None
        with pg.maintenance_guard(target) as writer:
            repo = pg.MaintenanceRepository(target)
            try:
                with pg.transaction(target, writer) as db:
                    used = _prepare(db, target, repo, replace_schema)
                    _restore_data(db, target, folder, data)
            finally:
                repo.close()
            if lock:
                _install_lock(lock, original, folder, data)
        return dict(status="restored", manifest=data, restored_lock=bool(lock),
                    replaced_schema=used, triggers_ok=True)
