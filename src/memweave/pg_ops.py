"""Bounded PostgreSQL diagnostics and exclusive maintenance sessions."""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import wraps
import json
import os
from pathlib import Path
import re

from dotenv import dotenv_values

from . import lifecycle_ops
from .storage.lexical import english_words
from .storage.pg_store import PostgresRepository, _SCHEMA_TABLES, _VECTOR_TABLES, _indexed_terms

TABLES = tuple(sorted(_SCHEMA_TABLES | {"schema_migrations"}))
TRIGGERS = {"turns": "turns_append_only", "tool_results": "tool_results_append_only"}
VERSIONS = (1, 2)


class PgOpsError(ValueError):
    """Only fixed diagnostics may cross the CLI boundary."""


def require(ok, message="Invalid PostgreSQL operation"):
    if not ok:
        raise PgOpsError(message)


def safe(function):
    @wraps(function)
    def protect(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except PgOpsError:
            raise
        except Exception:
            raise PgOpsError("PostgreSQL operation failed. Check configuration, permissions and inputs") from None
    return protect


@dataclass(frozen=True)
class PgTarget:
    dsn: str = field(repr=False)
    schema: str = "public"
    pgvector_dim: int = 0

    def __post_init__(self):
        require(isinstance(self.dsn, str) and self.dsn.strip(), "MEMWEAVE_POSTGRES_DSN is required")
        require(isinstance(self.schema, str) and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", self.schema)
                and not self.schema.startswith("pg_") and self.schema != "information_schema",
                "Invalid PostgreSQL schema")
        require(type(self.pgvector_dim) is int and 0 <= self.pgvector_dim <= 2000,
                "Expected a pgvector dimension from 0 to 2000")


@safe
def local(value, *, directory=False, existing=False):
    path = lifecycle_ops._local(value, directory=directory)
    require(not existing or path.exists(), "Missing local path")
    return path


@safe
def resolve_pg_target(*, env_file=None, schema=None, pgvector_dim=None):
    values = {}
    if env_file is not None:
        values = dotenv_values(local(env_file, existing=True), interpolate=False)
    env = {**values, **os.environ}
    if schema is None:
        schema = env.get("MEMWEAVE_POSTGRES_SCHEMA", "public")
    if pgvector_dim is None:
        raw = env.get("MEMWEAVE_PGVECTOR_DIM", "0")
        require(isinstance(raw, str) and re.fullmatch("[0-9]{1,10}", raw), "Invalid pgvector dimension")
        pgvector_dim = int(raw)
    return PgTarget(env.get("MEMWEAVE_POSTGRES_DSN"), schema, pgvector_dim)


def _connect(target):
    try:
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(target.dsn, row_factory=dict_row, connect_timeout=3, autocommit=True)
    except Exception:
        raise PgOpsError("PostgreSQL connection unavailable. Check connection settings and driver") from None


def _advisory(db, schema, kind, key, *, release=False):
    # The spaces from json.dumps are part of the repository's lock identity.
    identity = json.dumps(["memweave", schema, kind, key], ensure_ascii=False)
    function = "pg_advisory_unlock" if release else "pg_try_advisory_lock"
    return db.execute(f"SELECT pg_catalog.{function}(pg_catalog.hashtextextended(%s, 0)) AS ok",
                      (identity,)).fetchone()["ok"]


@contextmanager
def maintenance_guard(target):
    # Closing this dedicated session is also the fallback unlock on SQL failure.
    db = _connect(target)
    try:
        try:
            require(_advisory(db, target.schema, "maintenance", "exclusive"),
                    "Another PostgreSQL maintenance operation is in progress")
            require(_advisory(db, target.schema, "worker", "leader"),
                    "Active ConsolidationWorker lease detected. Stop MemWeave services before maintenance")
        except PgOpsError:
            raise
        except Exception:
            raise PgOpsError("Cannot obtain PostgreSQL maintenance locks") from None
        yield db
    finally:
        try:
            if not db.closed:
                db.execute("SELECT pg_catalog.pg_advisory_unlock_all()")
        except Exception:
            pass
        finally:
            db.close()


def extension(db):
    return db.execute("""SELECT e.extversion, n.nspname FROM pg_catalog.pg_extension e
                         JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
                         WHERE e.extname = 'vector'""").fetchone()


def schema_access(db, target, *, allow_missing=False):
    # Looking up the namespace by OID distinguishes a missing schema from an
    # existing one PostgreSQL silently omitted from the effective path.
    row = db.execute(
        """SELECT pg_catalog.has_schema_privilege(n.oid, 'USAGE') AS allowed,
                  (pg_catalog.current_schemas(false))[1] = n.nspname AS first
           FROM pg_catalog.pg_namespace n WHERE n.nspname = %s""", (target.schema,)).fetchone()
    if row is None and allow_missing:
        return False
    require(row and row["allowed"] and row["first"], "PostgreSQL target schema is inaccessible")
    return True


def search_path(db, target, *, allow_missing=False):
    from psycopg import sql

    ext = extension(db)
    names = dict.fromkeys((target.schema, ext["nspname"] if ext else "public"))
    path = sql.SQL(", ").join(sql.Identifier(n) for n in names)
    db.execute(sql.SQL("SET LOCAL search_path TO {}").format(path))
    schema_access(db, target, allow_missing=allow_missing)
    return ext


@contextmanager
def transaction(target, writer=None, *, probe=False):
    with (nullcontext(writer) if writer is not None else _connect(target)) as db, db.transaction():
        if writer is None:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        else:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            db.execute("SET LOCAL lock_timeout = '3s'")
        if probe:
            db.execute("SET LOCAL statement_timeout = '5s'")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        db.execute("SET LOCAL row_security = off")
        search_path(db, target, allow_missing=True)
        yield db


def relation(target, name):
    from psycopg import sql
    require(name in TABLES)
    return sql.Identifier(target.schema, name)


def relations(db, target):
    """Only pre-quoted, allowlisted identifiers may be composed into SQL."""
    return {name: relation(target, name).as_string(db) for name in TABLES}


def migrations(db, target):
    ledger = relation(target, "schema_migrations").as_string(db)
    return [r["version"] for r in db.execute(f"SELECT version FROM {ledger} ORDER BY version")]


def present(db, target):
    return {row["relname"] for row in db.execute(
        """SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname=%s AND c.relkind IN ('r','p') AND c.relname=ANY(%s::name[])""",
        (target.schema, list(TABLES)))}


def lock_tables(db, target, names=TABLES):
    from psycopg import sql
    if names:
        relations = sql.SQL(", ").join(relation(target, n) for n in sorted(names))
        db.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE NOWAIT").format(relations))


def table_counts(db, target, names=TABLES):
    from psycopg import sql
    return {name: db.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(
        relation(target, name))).fetchone()["n"] for name in sorted(names)}


def triggers(db, target):
    rows = db.execute(
        """SELECT c.relname,t.tgname,t.tgenabled FROM pg_catalog.pg_trigger t
           JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
           JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname=%s AND NOT t.tgisinternal AND t.tgname=ANY(%s::name[])""",
        (target.schema, list(TRIGGERS.values())))
    states = {(r["relname"], r["tgname"]): r["tgenabled"] for r in rows}
    return {name: dict(exists=(table, name) in states, enabled=states.get((table, name)) == "O")
            for table, name in TRIGGERS.items()}


def check_tables(db, target):
    schema_access(db, target)
    require(present(db, target) == set(TABLES), "Incomplete PostgreSQL schema")
    require(all(t["enabled"] for t in triggers(db, target).values()), "Invalid append-only triggers")


@contextmanager
def suspended(db, target, *, tools=False):
    check_tables(db, target)
    tables = TRIGGERS if tools else ("turns",)
    for table in tables:
        db.execute(f"ALTER TABLE {relation(target, table).as_string(db)} DISABLE TRIGGER {TRIGGERS[table]}")
    # On exception let the enclosing transaction roll back the DDL as well.
    yield
    db.execute("SET CONSTRAINTS ALL IMMEDIATE")
    for table in tables:
        db.execute(f"ALTER TABLE {relation(target, table).as_string(db)} ENABLE TRIGGER {TRIGGERS[table]}")
    check_tables(db, target)


def hnsw(db, target):
    dim = target.pgvector_dim
    indexes = {table: [] for table in _VECTOR_TABLES}
    rows = db.execute(
        """SELECT t.relname AS tbl, i.relname AS idx, a.amname, x.indisvalid, x.indisready,
                  pg_catalog.pg_get_expr(x.indexprs,x.indrelid) AS expr,
                  pg_catalog.pg_get_expr(x.indpred,x.indrelid) AS predicate, op.opcname
           FROM pg_catalog.pg_index x
           JOIN pg_catalog.pg_class t ON t.oid=x.indrelid
           JOIN pg_catalog.pg_class i ON i.oid=x.indexrelid
           JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace
           JOIN pg_catalog.pg_am a ON a.oid=i.relam
           JOIN pg_catalog.pg_opclass op ON op.oid=x.indclass[0]
           WHERE n.nspname=%s AND t.relname=ANY(%s::name[]) ORDER BY i.relname""",
        (target.schema, list(_VECTOR_TABLES)))
    for row in rows:
        table = row["tbl"]
        match = re.fullmatch(table + r"_hnsw_d([0-9]{1,4})", row["idx"])
        if match:
            size = int(match[1])
            expr = re.sub(r"[()\s]", "", row["expr"] or "")
            predicate = re.sub(r"[()\s]", "", row["predicate"] or "")
            valid = (row["indisvalid"] and row["indisready"] and row["amname"] == "hnsw"
                     and row["opcname"] == "vector_cosine_ops" and expr == f"embedding::vector{size}"
                     and predicate == f"vector_dimsembedding={size}")
            indexes[table].append(dict(name=row["idx"], dimension=size, valid=valid))
    tables = {}
    for name, entries in indexes.items():
        aligned = not dim or any(i["valid"] and i["name"] == f"{name}_hnsw_d{dim}" for i in entries)
        tables[name] = dict(indexes=entries, aligned=aligned)
    return dict(configured_dim=dim, tables=tables, aligned=all(t["aligned"] for t in tables.values()))


@safe
def pg_status(target):
    with transaction(target, probe=True) as db:
        ext = extension(db)
        exists = schema_access(db, target, allow_missing=True)
        active = not _advisory(db, target.schema, "worker", "leader")
        if not active:
            require(_advisory(db, target.schema, "worker", "leader", release=True))
        names = present(db, target)
        missing = sorted(set(TABLES) - names)
        applied = []
        if "schema_migrations" in names:
            applied = migrations(db, target)
        pending = sorted(set(VERSIONS) - set(applied))
        jobs = dict.fromkeys(("pending", "running", "done", "failed"), 0)
        if "consolidation_jobs" in names:
            queue = relation(target, "consolidation_jobs").as_string(db)
            for row in db.execute(f"SELECT status,count(*) AS n FROM {queue} GROUP BY status"):
                require(row["status"] in jobs)
                jobs[row["status"]] = row["n"]
        ann = hnsw(db, target)
        if ext:
            db.execute("SELECT vector_dims('[1]'::vector)")
        ann["iterative_scan_supported"] = bool(ext and db.execute(
            "SELECT 1 FROM pg_catalog.pg_settings WHERE name='hnsw.iterative_scan'").fetchone())
        guard = triggers(db, target)
        warnings = []
        if not ext:
            warnings.append("Missing vector extension")
        if not all(t["enabled"] for t in guard.values()):
            warnings.append("Missing or disabled append-only triggers")
        if not ann["aligned"]:
            warnings.append("Missing or invalid HNSW indexes")
        if set(applied) - set(VERSIONS):
            warnings.append("Unsupported schema version")
        if not exists:
            status = "schema_missing"
        elif pending or missing or not ext:
            status = "needs_migration"
        elif warnings:
            status = "degraded"
        else:
            status = "ready"
        return dict(status=status, schema=target.schema, reachable=True, schema_exists=exists,
                    pgvector_version=ext["extversion"] if ext else None,
                    schema_version=max(applied, default=0), applied_migrations=applied,
                    pending_migrations=pending, missing_tables=missing,
                    table_counts=table_counts(db, target, names), triggers=guard, hnsw=ann,
                    consolidation_jobs=jobs, worker_lease_active=active, warnings=warnings)


def _migration(target, state):
    missing = [f"{table}_hnsw_d{target.pgvector_dim}" for table, info in state["hnsw"]["tables"].items()
               if not info["aligned"]]
    return dict(status="dry_run", action="noop" if state["status"] == "ready" else "migrate",
                schema_exists=state["schema_exists"], create_schema=not state["schema_exists"],
                create_extension=state["pgvector_version"] is None,
                current_version=state["schema_version"], target_version=max(VERSIONS),
                pending_migrations=state["pending_migrations"], missing_tables=state["missing_tables"],
                target_pgvector_dim=target.pgvector_dim, missing_hnsw_indexes=missing)


def _schema_ddl(db, target, names):
    """Bind the bundled PostgreSQL DDL to a namespace before executing it."""
    from psycopg import sql

    script = (Path(__file__).parent / "storage" / "schema_pg.sql").read_text(encoding="utf8")
    # PostgreSQL places each index and trigger in its owning table's schema.
    # This grammar is only for the shipped DDL. Reject unknown object names.
    declared = set()
    function = "memweave_forbid_mutation"

    def qualify(match):
        prefix, name = match.groups()
        if prefix == "FUNCTION":
            require(name == function, "Unexpected trigger function")
            bound = sql.Identifier(target.schema, name).as_string(db)
        else:
            require(name in names, "Unexpected migration table")
            if prefix == "CREATE TABLE IF NOT EXISTS":
                declared.add(name)
            bound = names[name]
        return f"{prefix} {bound}"

    ddl = re.sub(r"\b(CREATE TABLE IF NOT EXISTS|ALTER TABLE|REFERENCES|ON|FUNCTION) ([a-z_]+)\b",
                 qualify, script)
    require(declared == set(TABLES), "Incomplete migration DDL")
    return ddl


def _upgrade_indexes(db, target, names):
    from psycopg import sql

    audit = names["memory_audit_logs"]
    rule = db.execute("""SELECT pg_catalog.pg_get_constraintdef(oid) AS definition
                         FROM pg_catalog.pg_constraint WHERE conrelid=pg_catalog.to_regclass(%s)
                         AND conname='memory_audit_logs_action_check'""", (audit,)).fetchone()
    if not rule or "'MERGE'" not in rule["definition"]:
        db.execute(f"ALTER TABLE {audit} DROP CONSTRAINT IF EXISTS memory_audit_logs_action_check")
        db.execute(f"""ALTER TABLE {audit} ADD CONSTRAINT memory_audit_logs_action_check
                       CHECK (action IN ('ADD','UPDATE','MERGE','DELETE','NOOP','REJECTED_STALE'))""")
    index = sql.Identifier(target.schema, "temporal_spans_recorded_anchor").as_string(db)
    row = db.execute("""SELECT indnatts FROM pg_catalog.pg_index
                        WHERE indexrelid=pg_catalog.to_regclass(%s) AND indrelid=pg_catalog.to_regclass(%s)""",
                     (index, names["temporal_spans"])).fetchone()
    require(row, "Missing temporal index")
    if row["indnatts"] == 7:
        db.execute(f"DROP INDEX {index}")
        db.execute(f"""CREATE INDEX temporal_spans_recorded_anchor ON {names['temporal_spans']}
                       (tenant_id,user_id,project_id,task_id,span_kind,source_turn_seq DESC,start_ms DESC)
                       INCLUDE (target_kind,target_id)""")


def _backfill(db, names):
    plain, stem = names["turns_fts"], names["turns_stem_fts"]
    with db.cursor(name="mw_ops_backfill") as turns, db.cursor() as index:
        turns.execute(f"""SELECT t.turn_seq,t.content FROM {names['turns']} t
                          WHERE NOT EXISTS (SELECT 1 FROM {plain} f WHERE f.turn_seq=t.turn_seq)
                             OR NOT EXISTS (SELECT 1 FROM {stem} s WHERE s.turn_seq=t.turn_seq)
                          ORDER BY t.turn_seq""")
        while rows := turns.fetchmany(512):
            index.executemany(f"""INSERT INTO {plain} (turn_seq,indexed_content)
                                  VALUES (%s,%s) ON CONFLICT DO NOTHING""",
                              [(r["turn_seq"], _indexed_terms(r["content"])) for r in rows])
            index.executemany(f"""INSERT INTO {stem} (turn_seq,words)
                                  VALUES (%s,to_tsvector('pg_catalog.english',%s)) ON CONFLICT DO NOTHING""",
                              [(r["turn_seq"], " ".join(english_words(r["content"]))) for r in rows])


class MaintenanceRepository(PostgresRepository):
    """Use the repository's initialize and lock order with schema-bound migrations."""

    def __init__(self, target):
        # Install the configured indexes in the bound migration hook instead of
        # the general storage initializer's unqualified index creation path.
        super().__init__(target.dsn, schema=target.schema, pool_min=0, pgvector_dim=0)
        self.target = target

    def _set_search_path(self, connection):
        connection.execute("SET LOCAL lock_timeout = '3s'")
        connection.execute("SET LOCAL row_security = off")
        search_path(connection, self.target)

    def _migrate(self, connection):
        target, db = self.target, connection
        schema_access(db, target)
        names = relations(db, target)
        existing = present(db, target)
        versions = migrations(db, target) if "schema_migrations" in existing else []
        require(set(versions) <= set(VERSIONS), "Unsupported schema version")
        complete = existing == set(TABLES) and db.execute(
            """SELECT 1 FROM pg_catalog.pg_attribute WHERE attrelid=pg_catalog.to_regclass(%s)
               AND attname='source_turn_ids' AND NOT attisdropped""", (names["turns"],)).fetchone()
        if not complete or 1 not in versions:
            lock_tables(db, target, existing)
            db.execute(_schema_ddl(db, target, names), prepare=False)
        ledger = names["schema_migrations"]
        if 1 not in versions:
            _upgrade_indexes(db, target, names)
            db.execute(f"INSERT INTO {ledger} (version,name) VALUES (1,'baseline_ddl_and_constraints')")
        if 2 not in versions or not {"turns_fts", "turns_stem_fts"} <= existing:
            _backfill(db, names)
        if 2 not in versions:
            db.execute(f"INSERT INTO {ledger} (version,name) VALUES (2,'turns_fts_backfill')")
        check_tables(db, target)
        dim = target.pgvector_dim
        if dim:
            self._lock(db, "vector", "hnsw")
            for table in _VECTOR_TABLES:
                db.execute(f"""CREATE INDEX IF NOT EXISTS {table}_hnsw_d{dim} ON {names[table]}
                               USING hnsw ((embedding::vector({dim})) vector_cosine_ops)
                               WHERE vector_dims(embedding) = {dim}""")
            require(hnsw(db, target)["aligned"], "HNSW verification failed")


@safe
def pg_migrate(target, *, apply=False):
    require(type(apply) is bool)
    if not apply:
        return _migration(target, pg_status(target))
    with maintenance_guard(target):
        before = _migration(target, pg_status(target))
        require(before["current_version"] <= max(VERSIONS), "Unsupported schema version")
        repo = MaintenanceRepository(target)
        try:
            repo.initialize()
        finally:
            repo.close()
        after = pg_status(target)
        require(after["status"] == "ready", "PostgreSQL migration verification failed")
        report = _migration(target, after)
        report.update(status="noop" if before["action"] == "noop" else "applied", action=before["action"],
                      schema_version=after["schema_version"], hnsw=after["hnsw"])
        return report
