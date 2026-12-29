"""PostgreSQL authority, connection lifecycle and compatibility exports."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Lock, local
from typing import Any, TYPE_CHECKING
from uuid import UUID, uuid4 as uuid4

from memweave.storage.observer import ObserverStorage
from memweave.storage.pg_pool import PGConnectionPool
from memweave.storage.provenance import ProvenanceStorage
from memweave.schemas import Memory, Turn
from memweave.storage.lexical import _terms as _terms, english_words
from .pg_helpers import (
    Row as Row,
    _SCOPE_COLUMNS as _SCOPE_COLUMNS,
    _MEMORY_SCOPE_COLUMNS as _MEMORY_SCOPE_COLUMNS,
    _SCOPE_MATCH as _SCOPE_MATCH,
    _TURN_SCOPE_MATCH as _TURN_SCOPE_MATCH,
    _EPISODE_SCOPE_MATCH as _EPISODE_SCOPE_MATCH,
    _SCENE_SCOPE_MATCH as _SCENE_SCOPE_MATCH,
    _EPISODE_COLUMNS as _EPISODE_COLUMNS,
    _TASK_MEMORY_SOURCE as _TASK_MEMORY_SOURCE,
    _VISIBILITY as _VISIBILITY,
    _CORE_TYPES as _CORE_TYPES,
    _JOB_STATUSES as _JOB_STATUSES,
    _SCHEMA_NAME as _SCHEMA_NAME,
    _INDEX_TURN as _INDEX_TURN,
    _INDEX_STEMS as _INDEX_STEMS,
    _WriteState as _WriteState,
    _scope_values as _scope_values,
    _scope_key as _scope_key,
    _timestamp as _timestamp,
    _turn_filter as _turn_filter,
    _temporal_filter as _temporal_filter,
    _load_turn as _load_turn,
    _load_memory as _load_memory,
    _load_core as _load_core,
    _load_audit as _load_audit,
    _load_dossier as _load_dossier,
    _load_scene as _load_scene,
    _memory_filter as _memory_filter,
    _indexed_terms as _indexed_terms,
    _search_terms as _search_terms,
    _VECTOR_TABLES as _VECTOR_TABLES,
    _SCHEMA_TABLES as _SCHEMA_TABLES,
    _index_dimension as _index_dimension,
)
from .pg_turns import PostgresTurnsMixin
from .pg_memories import PostgresMemoriesMixin
from .pg_entities import PostgresEntitiesMixin
from .pg_temporal_jobs import PostgresTemporalJobsMixin
from .pg_vector import PgVectorStore as PgVectorStore

if TYPE_CHECKING:
    from psycopg import Connection


class PostgresRepository(
    ObserverStorage,
    ProvenanceStorage,
    PostgresTurnsMixin,
    PostgresMemoriesMixin,
    PostgresEntitiesMixin,
    PostgresTemporalJobsMixin,
):
    _parameter = "%s"

    # Resolve the facade bindings on each call, including deferred projection loads.
    def _now(self, value: datetime | None = None) -> datetime:
        return _timestamp() if value is None else _timestamp(value)

    def _uuid4(self) -> UUID:
        return uuid4()

    def _load_memory_row(self, row: Row) -> Memory:
        return _load_memory(row)

    def _load_turn_row(self, row: Row) -> Turn:
        return _load_turn(row)

    _observer_key = staticmethod(_scope_key)
    _observer_memory = _load_memory_row
    _observer_turn = _load_turn_row
    _observer_scene = staticmethod(_load_scene)
    _observer_stamp = _now

    def _lock_observer(self, db, scope):
        for key in sorted({_scope_key(scope, "user"), _scope_key(scope, "task")}):
            self._lock(db, "memory", key)

    def __init__(self, dsn: str, *, schema: str = "public", pool_min: int = 1, pool_max: int = 8,
                 pool_timeout: float = 10.0, pgvector_dim: int = 0):
        if not _SCHEMA_NAME.fullmatch(schema) or schema.startswith("pg_") or schema == "information_schema":
            raise ValueError("PostgreSQL schema must be a non-system lowercase SQL identifier")
        try:
            import psycopg
            from psycopg import sql
            from psycopg.rows import dict_row, tuple_row
            from psycopg.types.json import Jsonb
        except ImportError as exc:
            raise RuntimeError("Install memweave-ai[postgres] to use PostgreSQL storage") from exc
        self.dsn, self.schema = dsn, schema
        self._psycopg, self._sql, self._dict_row = psycopg, sql, dict_row
        self._tuple_row = tuple_row
        self._json = Jsonb
        self._vector_schema = "public"
        self._temporal_read = local()
        self.pgvector_dim = _index_dimension(pgvector_dim, optional=True)
        self._has_hnsw_iterative_scan: bool | None = None
        self._pool_options = dict(min_size=pool_min, max_size=pool_max, timeout=pool_timeout)
        self._pool = PGConnectionPool(dsn, dict_row, **self._pool_options)
        self._pool_dsn = dsn
        self._lease_lock = Lock()
        self._worker_lease = None
        self.worker_lease_generation = 0

    def initialize(self) -> None:
        if self._pool.closed or self._pool_dsn != self.dsn:
            self.close()
            self._pool = PGConnectionPool(self.dsn, self._dict_row, **self._pool_options)
            self._pool_dsn = self.dsn
            self._has_hnsw_iterative_scan = None
        with self._pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            self._lock(connection, "extension", "vector", global_=True)
            extension = connection.execute(
                """SELECT n.nspname
                   FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
                   WHERE e.extname = 'vector'"""
            ).fetchone()
            if extension is None:
                connection.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
            else:
                self._vector_schema = extension["nspname"]
            if self.schema != "public" and not connection.execute(
                "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s", (self.schema,)
            ).fetchone():
                connection.execute(
                    self._sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(self._sql.Identifier(self.schema))
                )
            self._set_search_path(connection)
            self._lock(connection, "schema", "migrate")
            self._migrate(connection)
            if self._has_hnsw_iterative_scan is None:
                # pgvector registers its GUCs when its library is loaded in this session.
                connection.execute("SELECT vector_dims('[1]'::vector)")
                self._has_hnsw_iterative_scan = bool(connection.execute(
                    "SELECT 1 FROM pg_catalog.pg_settings WHERE name = 'hnsw.iterative_scan'"
                ).fetchone())
            if self.pgvector_dim:
                PgVectorStore(self).ensure_hnsw_indexes(connection, self.pgvector_dim)

    def _migrate(self, connection: Connection[Row]) -> None:
        # A bounded catalog check also detects partial restores even with a current ledger.
        tables = {r["relname"] for r in connection.execute(
            """SELECT c.relname FROM pg_catalog.pg_class c
               JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = %s AND c.relkind IN ('r','p') AND c.relname = ANY(%s::name[])""",
            (self.schema, [*_SCHEMA_TABLES, "schema_migrations"]),
        )}
        versions = set()
        if "schema_migrations" in tables:
            versions = {r["version"] for r in connection.execute(
                "SELECT version FROM schema_migrations WHERE version IN (1, 2)"
            )}
        complete = _SCHEMA_TABLES <= tables and connection.execute(
            """SELECT 1 FROM pg_catalog.pg_attribute
               WHERE attrelid = pg_catalog.to_regclass(%s) AND attname = 'source_turn_ids' AND NOT attisdropped""",
            (f'"{self.schema}".turns',),
        ).fetchone()
        if 1 not in versions or not complete:
            ddl = Path(__file__).with_name("schema_pg.sql").read_text(encoding="utf-8")
            connection.execute(ddl, prepare=False)
        if 1 not in versions:
            self._upgrade_merge_audit(connection)
            self._upgrade_temporal_anchor_index(connection)
            connection.execute("INSERT INTO schema_migrations(version, name) VALUES (1, 'baseline_ddl_and_constraints')")
        if 2 not in versions or not {"turns_fts", "turns_stem_fts"} <= tables:
            self._backfill_turns_fts(connection)
        if 2 not in versions:
            connection.execute("INSERT INTO schema_migrations(version, name) VALUES (2, 'turns_fts_backfill')")

    @staticmethod
    def _upgrade_merge_audit(connection: Connection[Row]) -> None:
        row = connection.execute("""SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint
            WHERE conrelid = 'memory_audit_logs'::regclass AND conname = 'memory_audit_logs_action_check'""").fetchone()
        if row is not None and "'MERGE'" in row["definition"]:
            return
        connection.execute("ALTER TABLE memory_audit_logs DROP CONSTRAINT IF EXISTS memory_audit_logs_action_check")
        connection.execute("""ALTER TABLE memory_audit_logs ADD CONSTRAINT memory_audit_logs_action_check
            CHECK (action IN ('ADD', 'UPDATE', 'MERGE', 'DELETE', 'NOOP', 'REJECTED_STALE'))""")

    @staticmethod
    def _upgrade_temporal_anchor_index(connection: Connection[Row]) -> None:
        index = connection.execute("""SELECT indnatts FROM pg_catalog.pg_index
            WHERE indexrelid = pg_catalog.to_regclass('temporal_spans_recorded_anchor')""").fetchone()
        if index["indnatts"] == 7:
            connection.execute("DROP INDEX temporal_spans_recorded_anchor")
            connection.execute("""CREATE INDEX temporal_spans_recorded_anchor
                ON temporal_spans (tenant_id, user_id, project_id, task_id, span_kind, source_turn_seq DESC, start_ms DESC)
                INCLUDE (target_kind, target_id)""")

    @staticmethod
    def _backfill_turns_fts(connection: Connection[Row]) -> None:
        with connection.cursor(name="memweave_turns_fts_backfill") as turns, connection.cursor() as index:
            turns.execute(
                """SELECT t.turn_seq, t.content FROM turns t
                   WHERE NOT EXISTS (SELECT 1 FROM turns_fts f WHERE f.turn_seq = t.turn_seq)
                      OR NOT EXISTS (SELECT 1 FROM turns_stem_fts s WHERE s.turn_seq = t.turn_seq)
                   ORDER BY t.turn_seq"""
            )
            while rows := turns.fetchmany(512):
                index.executemany(_INDEX_TURN + " ON CONFLICT DO NOTHING", (
                    (row["turn_seq"], _indexed_terms(row["content"])) for row in rows
                ))
                index.executemany(_INDEX_STEMS + " ON CONFLICT DO NOTHING", (
                    (row["turn_seq"], " ".join(english_words(row["content"]))) for row in rows
                ))

    def close(self) -> None:
        try:
            self._pool.close()
        finally:
            self.release_worker_lease()

    def try_acquire_worker_lease(self) -> bool:
        # Never put this session back in the transaction pool. A second acquisition
        # on the same session would increment PostgreSQL's advisory lock count.
        with self._lease_lock:
            if self._pool.closed or self.dsn != self._pool_dsn:
                return False
            if self._worker_lease is not None:
                try:
                    self._worker_lease.execute("SELECT 1")
                    return True
                except self._psycopg.Error:
                    self._worker_lease.close()
                    self._worker_lease = None
            conn = self._psycopg.connect(self.dsn, autocommit=True, connect_timeout=3)
            try:
                identity = json.dumps(["memweave", self.schema, "worker", "leader"], ensure_ascii=False)
                acquired = conn.execute(
                    "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended(%s, 0))", (identity,),
                ).fetchone()[0]
                if acquired:
                    self._worker_lease = conn
                    self.worker_lease_generation += 1
                return acquired
            finally:
                if self._worker_lease is not conn:
                    conn.close()

    def release_worker_lease(self) -> None:
        with self._lease_lock:
            conn, self._worker_lease = self._worker_lease, None
            if conn is not None:
                conn.close()  # session end releases the lock even if the server disconnected

    def _set_search_path(self, connection: Connection[Row]) -> None:
        namespaces = dict.fromkeys((self.schema, self._vector_schema))
        path = self._sql.SQL(", ").join(self._sql.Identifier(name) for name in namespaces)
        connection.execute("SELECT pg_catalog.set_config('search_path', %s, true)", (path.as_string(connection),))

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[Connection[Row]]:
        if self.dsn != self._pool_dsn:
            raise RuntimeError("PostgreSQL target changed. Reinitialize the repository.")
        snapshot = getattr(self._temporal_read, "connection", None)
        if snapshot is not None and not write:
            yield snapshot
            return
        with self._pool.connection() as connection, connection.transaction():
            if write:
                connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            else:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self._set_search_path(connection)
            yield connection

    def _lock(self, connection: Connection[Row], kind: str, key: str, *, global_: bool = False) -> None:
        namespace = "" if global_ else self.schema
        identity = json.dumps(["memweave", namespace, kind, key], ensure_ascii=False)
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0))", (identity,))

    def _json_value(self, value: Any):
        return self._json(value, dumps=lambda item: json.dumps(item, ensure_ascii=False, allow_nan=False))
