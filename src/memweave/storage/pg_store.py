"""PostgreSQL authority and an optional pgvector index."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import takewhile
from pathlib import Path
from threading import Lock, local
from time import perf_counter
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pydantic import JsonValue

from memweave.storage.observer import ObserverStorage
from memweave.storage.pg_pool import PGConnectionPool
from memweave.storage.provenance import ProvenanceStorage
from memweave.core.entities import extract_local_entities
from memweave.core.merge import MERGE_MEMORY_TYPES, ConflictingValues, MergeTooLarge, combine_memory
from memweave.schemas import (
    AuditLog,
    ConsolidationDecision,
    ConsolidationJob,
    CoreBlock,
    DirtyEntity,
    DirtySession,
    EntityDossier,
    EntityDossierSummary,
    EntityEdge,
    EntityMention,
    Episode,
    EpisodeVectorHit,
    GraphEdgeProjection,
    Memory,
    EventDetails,
    MemoryDraft,
    MemoryGuard,
    MemoryWrite,
    Scope,
    SceneVectorHit,
    SessionScene,
    SessionSceneSummary,
    SessionSummary,
    SummaryData,
    TargetKind,
    TemporalMention,
    TemporalSpan,
    TokenUsage,
    ToolResult,
    Turn,
    TurnVectorHit,
    VectorHit,
)
from memweave.storage.base import (
    REJECTED_EVENT,
    SEEDED_ENTITY_NEIGHBOR_LIMIT, TURN_WHITESPACE, InvalidSourceTurn, MemoryProjection, MemoryWriteResult, ProjectedTargets,
    TurnProjection, VisibleTargets, inherited_temporal_rows, job_profile_id, new_job_id, rank_temporal_rows, temporal_span_rows,
    memory_columns, unique_entity_mentions, validate_episode_sources, validate_snapshot,
)
from memweave.storage.lexical import _terms, english_words, index_terms, merge_lexical_hits

if TYPE_CHECKING:
    from psycopg import Connection

Row = dict[str, Any]


_SCOPE_COLUMNS = ("tenant_id", "user_id", "project_id", "task_id", "session_id")
_MEMORY_SCOPE_COLUMNS = (*_SCOPE_COLUMNS, "agent_id")
_SCOPE_MATCH = "tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s AND session_id = %s"
_TURN_SCOPE_MATCH = "t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s AND t.task_id = %s"
_EPISODE_SCOPE_MATCH = "e.tenant_id = %s AND e.user_id = %s AND e.project_id = %s AND e.task_id = %s"
_SCENE_SCOPE_MATCH = "s.tenant_id = %s AND s.user_id = %s AND s.project_id = %s AND s.task_id = %s"
_EPISODE_COLUMNS = """e.*, ARRAY(
    SELECT turn_id FROM episode_turns WHERE episode_id = e.episode_id ORDER BY turn_seq
) AS turn_ids"""
_TASK_MEMORY_SOURCE = """memories m JOIN turns t
    ON t.turn_id = m.source_turn_id AND t.turn_seq = m.source_turn_seq
    AND t.tenant_id = m.scope_tenant_id AND t.user_id = m.scope_user_id
    AND t.project_id = m.scope_project_id AND t.task_id = m.scope_task_id
"""
_VISIBILITY = """
    m.scope_tenant_id = %s AND m.scope_user_id = %s AND (
        m.visibility = 'user' OR (
            m.scope_project_id = %s AND m.scope_task_id = %s AND (
                m.visibility = 'task' OR (m.visibility = 'session' AND m.scope_session_id = %s)
            )
        )
    )
"""
_CORE_TYPES = {"task_state": "task_state", "preference": "user_profile"}
_JOB_STATUSES = ("pending", "running", "done", "failed")
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_INDEX_TURN = "INSERT INTO turns_fts (turn_seq, indexed_content) VALUES (%s, %s)"
_INDEX_STEMS = "INSERT INTO turns_stem_fts (turn_seq, words) VALUES (%s, to_tsvector('pg_catalog.english', %s))"


@dataclass(frozen=True)
class _WriteState:
    latest: Row | None
    block: Row | None
    expected_version: int
    watermark: int

    @property
    def active(self) -> Row | None:
        if self.latest is not None and self.latest["status"] == "active":
            return self.latest
        return None


def _scope_values(scope: Scope) -> tuple[str, ...]:
    return tuple(getattr(scope, column) for column in _SCOPE_COLUMNS)


def _scope_key(scope: Scope, visibility: str) -> str:
    parts = _scope_values(scope)
    size = {"user": 2, "task": 4, "session": 5}[visibility]
    return json.dumps(parts[:size], ensure_ascii=False, separators=(",", ":"))


def _timestamp(value: datetime | None = None) -> datetime:
    if value is None:
        value = datetime.now(UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("as_of must include a timezone")
    return value.astimezone(UTC)


def _turn_filter(scope: Scope, before_seq: int | None, as_of: datetime | None) -> tuple[str, list]:
    conditions = [_TURN_SCOPE_MATCH]
    parameters = list(_scope_values(scope)[:4])
    if before_seq is not None:
        conditions.append("t.turn_seq < %s")
        parameters.append(before_seq)
    if as_of is not None:
        conditions.append("t.created_at <= %s")
        parameters.append(_timestamp(as_of))
    return " AND ".join(conditions), parameters


def _temporal_filter(
    scope: Scope, before_seq: int | None, as_of: datetime | None, *, anchor: bool = False,
) -> tuple[str, list]:
    conditions = ["s.tenant_id = %s AND s.user_id = %s AND s.project_id = %s AND s.task_id = %s"]
    parameters = list(_scope_values(scope)[:4])
    if before_seq is not None:
        conditions.append("s.source_turn_seq < %s")
        parameters.append(before_seq)
    memory_cutoff = ""
    if as_of is not None:
        stamp = _timestamp(as_of)
        conditions.append("""EXISTS (SELECT 1 FROM turns t
                                      WHERE t.turn_seq = s.source_turn_seq AND t.created_at <= %s)""")
        parameters.append(stamp)
        memory_cutoff = " AND m.valid_from <= %s"
    memory_visible = f"""EXISTS (
        SELECT 1 FROM memories m WHERE m.memory_id = s.target_id AND NOT m.is_tombstone
          AND (m.visibility != 'session' OR m.scope_session_id = %s){memory_cutoff}
    )"""
    conditions.append(f"CASE s.target_kind WHEN 'turn' THEN TRUE ELSE {memory_visible} END" if anchor else
                      f"(s.target_kind = 'turn' OR {memory_visible})")
    parameters.append(scope.session_id)
    if as_of is not None:
        parameters.append(stamp)
    return " AND ".join(conditions), parameters


def _load_turn(row: Row) -> Turn:
    return Turn.model_validate(dict(row))


def _load_memory(row: Row) -> Memory:
    data = dict(row)
    del data["scope_key"]
    data.pop("is_tombstone", None)
    data.pop("indexed_content", None)
    data.pop("search_document", None)
    for column in _MEMORY_SCOPE_COLUMNS:
        data[column] = data.pop(f"scope_{column}")
    data["value"] = data.pop("value_json")
    return Memory.model_validate(data)


def _load_core(row: Row) -> CoreBlock:
    return CoreBlock.model_validate(row)

def _load_audit(row: Row) -> AuditLog:
    data = dict(row)
    data.pop("scope_key", None)
    return AuditLog.model_validate(data)


def _load_dossier(row: Row) -> EntityDossier:
    data = dict(row)
    data["summary_json"] = EntityDossierSummary.model_validate(data["summary_json"])
    data["source_memory_ids"] = list(data["source_memory_ids"])
    data["source_turn_ids"] = list(data["source_turn_ids"])
    data["dirty"] = bool(data["dirty"])
    return EntityDossier.model_validate(data)


def _load_scene(row: Row) -> SessionScene:
    data = dict(row)
    data["summary_json"] = SessionSceneSummary.model_validate(data["summary_json"])
    data["source_turn_ids"] = list(data["source_turn_ids"])
    data["dirty"] = bool(data["dirty"])
    return SessionScene.model_validate(data)


def _memory_filter(
    scope: Scope,
    query_mode: str,
    as_of: datetime | None,
    slot_key: str | None,
) -> tuple[str, list]:
    validate_snapshot(query_mode, as_of)
    conditions = [_VISIBILITY, "NOT m.is_tombstone"]
    parameters = list(_scope_values(scope))
    if query_mode == "current":
        conditions.append("m.status = 'active'")
    elif query_mode == "as_of":
        timestamp = _timestamp(as_of)
        conditions.extend(("m.valid_from <= %s", "(m.valid_to IS NULL OR %s < m.valid_to)"))
        parameters.extend((timestamp, timestamp))
    elif query_mode != "history":
        raise ValueError(f"Invalid query mode: {query_mode}")
    if slot_key is not None:
        conditions.append("m.slot_key = %s")
        parameters.append(slot_key)
    return " AND ".join(conditions), parameters


def _indexed_terms(text: str) -> str:
    han, identifiers = index_terms(text)
    encoded = ["zh" + token.encode("utf-8").hex() for token in han.split()]
    return " ".join([*encoded, *identifiers.split()])


def _search_terms(text: str) -> str:
    expressions = []
    for kind, tokens in _terms(text):
        if kind == "identifier":
            expressions.append(tokens[0])
        else:
            terms = ["zh" + token.encode("utf-8").hex() for token in tokens]
            if len(terms) <= 5:
                expressions.append("(" + " <-> ".join(terms) + ")")
            else:
                expressions.extend(terms)
    return " | ".join(list(dict.fromkeys(expressions))[:128])


_VECTOR_TABLES = ("memory_vectors", "turn_vectors", "episode_vectors", "session_scene_vectors")
_SCHEMA_TABLES = frozenset({
    "turns", "turns_fts", "turns_stem_fts", "core_blocks", "memories", "memory_sources",
    "entity_nodes", "entity_edges", "entity_dossiers", "session_scenes", "session_scenes_fts",
    "temporal_spans", "memory_audit_logs", "consolidation_jobs", "session_summaries", "compaction_usage",
    "tool_results", "episodes", "episode_turns", "episodes_fts", "turn_provenance", "memory_code_anchors",
    *_VECTOR_TABLES,
})


def _index_dimension(value: int, *, optional: bool = False) -> int:
    if type(value) is not int or not (0 if optional else 1) <= value <= 2000:
        raise ValueError("pgvector vector HNSW requires an integer dimension from 1 through 2000")
    return value


class PostgresRepository(ObserverStorage, ProvenanceStorage):
    _parameter = "%s"
    _observer_key = staticmethod(_scope_key)
    _observer_memory = staticmethod(_load_memory)
    _observer_turn = staticmethod(_load_turn)
    _observer_scene = staticmethod(_load_scene)
    _observer_stamp = staticmethod(_timestamp)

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

    @staticmethod
    def _insert_turn(
        connection: Connection[Row],
        scope: Scope,
        role: str,
        content: str,
        token_count: int,
        timestamp: datetime,
        source_turn_ids: Sequence[str] = (),
    ) -> Turn:
        row = connection.execute(
            """INSERT INTO turns (
                turn_id, tenant_id, user_id, project_id, task_id, session_id,
                role, content, token_count, created_at, source_turn_ids
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb) RETURNING *""",
            (str(uuid4()), *_scope_values(scope), role, content, token_count, timestamp,
             json.dumps(list(source_turn_ids))),
        ).fetchone()
        connection.execute(_INDEX_TURN, (row["turn_seq"], _indexed_terms(content)))
        connection.execute(_INDEX_STEMS, (row["turn_seq"], " ".join(english_words(content))))
        return _load_turn(row)

    def append_user_turn(self, scope: Scope, content: str, token_count: int) -> Turn:
        with self._connection(write=True) as connection:
            return self._insert_turn(connection, scope, "user", content, token_count, _timestamp())

    def ingest_agent_event(
        self, scope: Scope, draft: MemoryDraft, token_count: int, *, details: EventDetails | None = None,
    ) -> tuple[Turn, MemoryWriteResult]:
        with self._connection(write=True) as connection:
            self._lock(connection, "memory", _scope_key(scope, draft.visibility))
            if replay := self._replay_event(connection, scope, details):
                return replay
            turn = self._insert_turn(connection, scope, "user", draft.content, token_count, _timestamp())
            change = draft.bind(turn)
            self._validate_write(change)
            result = self._persist_change(connection, scope, change, "explicit_tool")
            self._record_event(connection, scope, details, turn, result)
            return turn, result

    def finish_turn(
        self, scope: Scope, source_turn: Turn, content: str, token_count: int, *, enqueue: bool = True,
        profile_id: str | None = None, source_turn_ids: Sequence[str] = (),
    ) -> Turn:
        with self._connection(write=True) as connection:
            self._verify_session_user_turn(connection, scope, source_turn)
            self._lock(connection, "finish_turn", str(source_turn.turn_seq))
            existing = connection.execute(
                """SELECT t.* FROM consolidation_jobs j JOIN turns t ON t.turn_id = j.turn_id
                   WHERE j.source_turn_seq = %s""",
                (source_turn.turn_seq,),
            ).fetchone()
            if existing is not None:
                return _load_turn(existing)
            visible_sources = []
            if source_turn_ids:
                rows = self._visible_turn_rows(connection, scope, list(dict.fromkeys(source_turn_ids)),
                                               source_turn.turn_seq + 1, None)
                visible_sources = [row["turn_id"] for row in rows]
            timestamp = _timestamp()
            assistant = self._insert_turn(connection, scope, "assistant", content, token_count, timestamp, visible_sources)
            connection.execute(
                """INSERT INTO consolidation_jobs (
                    job_id, turn_id, source_turn_seq, status, attempts, created_at, agent_id
                ) VALUES (%s, %s, %s, %s, 0, %s, %s)""",
                (new_job_id(profile_id if enqueue else None), assistant.turn_id, source_turn.turn_seq,
                 "pending" if enqueue else "done", timestamp, scope.agent_id),
            )
            return assistant

    @staticmethod
    def _verify_session_user_turn(connection: Connection[Row], scope: Scope, source: Turn) -> None:
        row = connection.execute(
            f"""SELECT turn_seq FROM turns WHERE turn_id = %s AND role = 'user' AND {_SCOPE_MATCH}""",
            (source.turn_id, *_scope_values(scope)),
        ).fetchone()
        if row is None or row["turn_seq"] != source.turn_seq:
            raise InvalidSourceTurn("The source user turn and sequence do not match this session")

    def recent_turns(self, scope: Scope, limit: int, before_seq: int | None = None) -> list[Turn]:
        before = " AND turn_seq < %s" if before_seq is not None else ""
        parameters = (*_scope_values(scope), before_seq, limit) if before else (*_scope_values(scope), limit)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.* FROM turns t WHERE {_SCOPE_MATCH}{before}
                    AND NOT ({REJECTED_EVENT}) ORDER BY turn_seq DESC LIMIT %s""",
                parameters,
            ).fetchall()
        return [_load_turn(row) for row in reversed(rows)]

    def search_turns_fts(
        self, scope: Scope, query: str, limit: int = 10, *, exclude_turn_seq: int | None = None,
        query_mode: str = "current", as_of: datetime | None = None,
    ) -> list[Turn]:
        validate_snapshot(query_mode, as_of)
        expression = _search_terms(query)
        if not expression or limit <= 0:
            return []
        exclusion = " AND t.turn_seq != %s" if exclude_turn_seq is not None else ""
        parameters = (exclude_turn_seq,) if exclusion else ()
        if query_mode == "current":
            # Filter before LIMIT so rejected attempts cannot crowd out a winner.
            exclusion += f" AND NOT ({REJECTED_EVENT})"
        if as_of is not None:
            exclusion += " AND t.created_at <= %s"
            parameters += (_timestamp(as_of),)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.* FROM turns_fts f JOIN turns t ON t.turn_seq = f.turn_seq
                    CROSS JOIN to_tsquery('pg_catalog.simple', %s) AS q(terms)
                    WHERE f.search_document @@ q.terms AND t.tenant_id = %s AND t.user_id = %s
                        AND t.project_id = %s AND t.task_id = %s{exclusion}
                    ORDER BY ts_rank(f.search_document, q.terms) DESC, t.turn_seq DESC LIMIT %s""",
                (expression, *_scope_values(scope)[:4], *parameters, limit),
            ).fetchall()
            words = list(dict.fromkeys(english_words(query)))[:128]
            if words:
                stems = connection.execute(
                    f"""SELECT t.* FROM turns_stem_fts f JOIN turns t ON t.turn_seq = f.turn_seq
                        CROSS JOIN to_tsquery('pg_catalog.english', %s) AS q(terms)
                        WHERE f.words @@ q.terms AND t.tenant_id = %s AND t.user_id = %s
                            AND t.project_id = %s AND t.task_id = %s{exclusion}
                        ORDER BY ts_rank(f.words, q.terms) DESC, t.turn_seq DESC LIMIT %s""",
                    (" | ".join(words), *_scope_values(scope)[:4], *parameters, limit),
                ).fetchall()
                rows = merge_lexical_hits(rows, stems, limit)
        return [_load_turn(row) for row in rows]

    def list_session_turns(
        self, scope: Scope, *, after_seq: int = 0, through_seq: int | None = None, limit: int = 100,
    ) -> list[Turn]:
        through = " AND turn_seq <= %s" if through_seq is not None else ""
        bounds = (after_seq, through_seq) if through else (after_seq,)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.* FROM turns t WHERE {_SCOPE_MATCH} AND turn_seq > %s{through}
                    AND NOT ({REJECTED_EVENT})
                    ORDER BY turn_seq LIMIT %s""",
                (*_scope_values(scope), *bounds, limit),
            ).fetchall()
        return [_load_turn(row) for row in rows]

    def replace_session_episodes(self, scope: Scope, episodes: Sequence[Episode]) -> list[str]:
        with self._connection(write=True) as connection:
            self._lock(connection, "episode-session", _scope_key(scope, "session"))
            current = connection.execute(
                f"SELECT episode_id, end_turn_seq FROM episodes WHERE {_SCOPE_MATCH}", _scope_values(scope),
            ).fetchall()
            indexed_through = max((row["end_turn_seq"] for row in current), default=0)
            if max((episode.end_turn_seq for episode in episodes), default=0) < indexed_through:
                return []
            ids = list(dict.fromkeys(turn_id for episode in episodes for turn_id in episode.turn_ids))
            turns = self._visible_turn_rows(connection, scope, ids, None, None) if ids else []
            sequences = validate_episode_sources(scope, episodes, map(_load_turn, turns))
            existing = {row["episode_id"] for row in current}
            removed = sorted(existing - {episode.episode_id for episode in episodes})
            if removed:
                connection.execute("DELETE FROM episodes WHERE episode_id = ANY(%s::text[])", (removed,))
            added = [episode for episode in episodes if episode.episode_id not in existing]
            if added:
                with connection.cursor() as cursor:
                    cursor.executemany(
                        """INSERT INTO episodes (episode_id, tenant_id, user_id, project_id, task_id, session_id,
                                                 agent_id, start_turn_seq, end_turn_seq, created_at, content, token_count)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        [(episode.episode_id, *_scope_values(scope), episode.agent_id, episode.start_turn_seq,
                          episode.end_turn_seq, _timestamp(episode.created_at), episode.content, episode.token_count)
                         for episode in added],
                    )
                    cursor.executemany(
                        "INSERT INTO episode_turns (episode_id, turn_id, turn_seq) VALUES (%s, %s, %s)",
                        [(episode.episode_id, turn_id, sequences[turn_id])
                         for episode in added for turn_id in episode.turn_ids],
                    )
                    cursor.executemany(
                        "INSERT INTO episodes_fts (episode_id, indexed_content) VALUES (%s, %s)",
                        [(episode.episode_id, _indexed_terms(episode.content)) for episode in added],
                    )
        return removed

    def list_session_episodes(self, scope: Scope) -> list[Episode]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM episodes e WHERE {_EPISODE_SCOPE_MATCH} AND e.session_id = %s
                    ORDER BY e.start_turn_seq, e.end_turn_seq, e.episode_id""", _scope_values(scope),
            ).fetchall()
        return [Episode.model_validate(row) for row in rows]

    def get_episodes_for_turn(self, scope: Scope, turn_id: str) -> list[Episode]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM episode_turns et JOIN episodes e ON e.episode_id = et.episode_id
                    WHERE et.turn_id = %s AND {_EPISODE_SCOPE_MATCH}
                    ORDER BY e.start_turn_seq, e.end_turn_seq, e.episode_id""",
                (turn_id, *_scope_values(scope)[:4]),
            ).fetchall()
        return [Episode.model_validate(row) for row in rows]

    def get_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> list[Episode]:
        if not episode_ids:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM unnest(%s::text[]) WITH ORDINALITY ids(episode_id, position)
                    JOIN episodes e ON e.episode_id = ids.episode_id
                    WHERE {_EPISODE_SCOPE_MATCH} ORDER BY ids.position""",
                (list(episode_ids), *_scope_values(scope)[:4]),
            ).fetchall()
        return [Episode.model_validate(row) for row in rows]

    def search_episodes_fts(self, scope: Scope, query: str, limit: int = 10) -> list[Episode]:
        expression = _search_terms(query)
        if not expression or limit <= 0:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM episodes_fts f JOIN episodes e ON e.episode_id = f.episode_id
                    CROSS JOIN to_tsquery('pg_catalog.simple', %s) AS q(terms)
                    WHERE f.search_document @@ q.terms AND {_EPISODE_SCOPE_MATCH}
                    ORDER BY ts_rank(f.search_document, q.terms) DESC, e.end_turn_seq DESC, e.episode_id LIMIT %s""",
                (expression, *_scope_values(scope)[:4], limit),
            ).fetchall()
        return [Episode.model_validate(row) for row in rows]

    @staticmethod
    def _load_summary(row: Row, scope: Scope) -> SessionSummary:
        return SessionSummary(
            **dict(zip(_SCOPE_COLUMNS, _scope_values(scope), strict=True)),
            agent_id=row["agent_id"],
            version=row["version"],
            covered_until_turn_seq=row["covered_until_turn_seq"],
            summary_json=SummaryData.model_validate(row["summary_json"]),
            updated_at=row["updated_at"],
        )

    def get_session_summary(self, scope: Scope) -> SessionSummary | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM session_summaries WHERE scope_key = %s", (_scope_key(scope, "session"),),
            ).fetchone()
        return self._load_summary(row, scope) if row is not None else None

    def write_session_summary(
        self, scope: Scope, *, before_version: int, through_turn_seq: int, content: SummaryData, usage: TokenUsage,
    ) -> SessionSummary | None:
        key = _scope_key(scope, "session")
        with self._connection(write=True) as connection:
            self._lock(connection, "summary", key)
            before = connection.execute(
                "SELECT version, covered_until_turn_seq FROM session_summaries WHERE scope_key = %s",
                (key,),
            ).fetchone()
            if before_version != (before["version"] if before else 0):
                return None
            if before and through_turn_seq <= before["covered_until_turn_seq"]:
                return None
            self._verify_summary_sources(connection, scope, through_turn_seq, content)
            row = connection.execute(
                """INSERT INTO session_summaries (
                    scope_key, agent_id, version, covered_until_turn_seq, summary_json,
                    updated_at, prompt_tokens, output_tokens
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(scope_key) DO UPDATE SET
                    agent_id = excluded.agent_id,
                    version = excluded.version,
                    covered_until_turn_seq = excluded.covered_until_turn_seq,
                    summary_json = excluded.summary_json,
                    updated_at = excluded.updated_at,
                    prompt_tokens = session_summaries.prompt_tokens + excluded.prompt_tokens,
                    output_tokens = session_summaries.output_tokens + excluded.output_tokens
                RETURNING *""",
                (key, scope.agent_id, before_version + 1, through_turn_seq,
                 self._json_value(content.model_dump(mode="json")),
                 _timestamp(), usage.prompt_tokens, usage.output_tokens),
            ).fetchone()
            return self._load_summary(row, scope)

    @staticmethod
    def _verify_summary_sources(
        connection: Connection[Row], scope: Scope, through_turn_seq: int, content: SummaryData,
    ) -> None:
        expected = {(entry.source_turn_id, entry.source_turn_seq) for _, entries in content for entry in entries}
        rows = connection.execute(
            f"""SELECT turn_id, turn_seq FROM turns
                WHERE {_SCOPE_MATCH} AND turn_seq <= %s
                    AND (turn_seq = %s OR turn_id = ANY(%s::text[]))""",
            (*_scope_values(scope), through_turn_seq, through_turn_seq, [item[0] for item in expected]),
        ).fetchall()
        actual = {(row["turn_id"], row["turn_seq"]) for row in rows}
        if not expected.issubset(actual) or not any(seq == through_turn_seq for _, seq in actual):
            raise InvalidSourceTurn("Summary sources and coverage must belong to this session and sequence range")

    def summary_usage(self) -> TokenUsage:
        with self._connection() as connection:
            totals = connection.execute(
                """SELECT COALESCE(SUM(prompt_tokens), 0) AS prompt, COALESCE(SUM(output_tokens), 0) AS output
                   FROM (
                       SELECT prompt_tokens, output_tokens FROM session_summaries
                       UNION ALL
                       SELECT prompt_tokens, output_tokens FROM compaction_usage
                   ) AS all_usage"""
            ).fetchone()
        return TokenUsage(prompt_tokens=totals["prompt"], output_tokens=totals["output"])

    def record_compaction_usage(self, usage: TokenUsage) -> None:
        if not usage.total_tokens:
            return
        with self._connection(write=True) as connection:
            connection.execute(
                """INSERT INTO compaction_usage (id, prompt_tokens, output_tokens) VALUES (1, %s, %s)
                   ON CONFLICT(id) DO UPDATE SET
                       prompt_tokens = compaction_usage.prompt_tokens + excluded.prompt_tokens,
                       output_tokens = compaction_usage.output_tokens + excluded.output_tokens""",
                (usage.prompt_tokens, usage.output_tokens),
            )

    def list_summary_scopes(self) -> list[Scope]:
        with self._connection() as connection:
            rows = connection.execute(
                """WITH completed_sessions AS (
                       SELECT t.tenant_id, t.user_id, t.project_id, t.task_id, t.session_id, j.agent_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY t.tenant_id, t.user_id, t.project_id, t.task_id, t.session_id
                               ORDER BY t.turn_seq DESC
                           ) AS position
                       FROM consolidation_jobs j JOIN turns t ON j.source_turn_seq = t.turn_seq
                       WHERE j.status = 'done' AND j.attempts > 0
                   )
                   SELECT tenant_id, user_id, project_id, task_id, session_id, agent_id
                   FROM completed_sessions WHERE position = 1
                   ORDER BY tenant_id, user_id, project_id, task_id, session_id"""
            ).fetchall()
        return [Scope.model_validate(dict(row)) for row in rows]

    def archive_tool_result(
        self, scope: Scope, source_turn: Turn, tool_name: str, content: str, token_count: int,
    ) -> ToolResult:
        result = ToolResult(
            result_id=str(uuid4()), source_turn_id=source_turn.turn_id, source_turn_seq=source_turn.turn_seq,
            tool_name=tool_name, content=content, token_count=token_count, created_at=datetime.now(UTC),
        )
        with self._connection(write=True) as connection:
            self._verify_session_user_turn(connection, scope, source_turn)
            connection.execute(
                """INSERT INTO tool_results (result_id, source_turn_id, tool_name, content, token_count, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (result.result_id, result.source_turn_id, result.tool_name, result.content,
                 result.token_count, _timestamp(result.created_at)),
            )
        return result

    def get_tool_result(self, scope: Scope, result_id: str) -> ToolResult | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT r.*, t.turn_seq AS source_turn_seq FROM tool_results r
                   JOIN turns t ON r.source_turn_id = t.turn_id
                   WHERE r.result_id = %s AND t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s AND t.task_id = %s""",
                (result_id, *_scope_values(scope)[:4]),
            ).fetchone()
        return ToolResult.model_validate(dict(row)) if row else None

    def recent_tool_results(
        self, scope: Scope, limit: int, before_seq: int | None = None,
    ) -> list[ToolResult]:
        before = " AND t.turn_seq < %s" if before_seq is not None else ""
        bounds = (before_seq, limit) if before else (limit,)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT r.*, t.turn_seq AS source_turn_seq FROM tool_results r
                    JOIN turns t ON r.source_turn_id = t.turn_id
                    WHERE {_SCOPE_MATCH}{before} ORDER BY t.turn_seq DESC, r.result_seq DESC LIMIT %s""",
                (*_scope_values(scope), *bounds),
            ).fetchall()
        return [ToolResult.model_validate(dict(row)) for row in reversed(rows)]

    def get_source_turns(self, scope: Scope, turn_ids: Sequence[str]) -> list[Turn]:
        return self.get_visible_turns(scope, turn_ids)

    def iter_turns(self) -> list[Turn]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM turns ORDER BY turn_seq").fetchall()
        return [_load_turn(row) for row in rows]

    def list_task_turns(self, scope: Scope) -> list[Turn]:
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT t.* FROM turns t WHERE {_TURN_SCOPE_MATCH} ORDER BY t.turn_seq",
                _scope_values(scope)[:4],
            ).fetchall()
        return [_load_turn(row) for row in rows if row["content"].strip()]

    def get_visible_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> list[Turn]:
        validate_snapshot(None, as_of)
        if not turn_ids:
            return []
        with self._connection() as connection:
            rows = self._visible_turn_rows(connection, scope, turn_ids, before_seq, as_of)
        return [_load_turn(row) for row in rows]

    @staticmethod
    def _visible_turn_rows(
        connection: Connection[Row], scope: Scope, turn_ids: Sequence[str], before_seq: int | None,
        as_of: datetime | None,
    ) -> list[Row]:
        where, parameters = _turn_filter(scope, before_seq, as_of)
        return connection.execute(
            f"""SELECT t.* FROM unnest(%s::text[]) WITH ORDINALITY ids(turn_id, position)
                JOIN turns t ON t.turn_id = ids.turn_id
                WHERE {where} ORDER BY ids.position""",
            (list(turn_ids), *parameters),
        ).fetchall()

    def get_preceding_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, as_of: datetime | None = None,
    ) -> dict[str, Turn]:
        validate_snapshot(None, as_of)
        if not turn_ids:
            return {}
        where, parameters = _turn_filter(scope, None, as_of)
        time_limit = "AND prior.created_at <= %s" if as_of is not None else ""
        cutoff = [_timestamp(as_of)] if as_of is not None else []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.turn_id AS target_id, p.* FROM unnest(%s::text[]) ids(turn_id)
                    JOIN turns t ON t.turn_id = ids.turn_id
                    CROSS JOIN LATERAL (
                        SELECT prior.* FROM turns prior
                        WHERE prior.tenant_id = t.tenant_id AND prior.user_id = t.user_id
                          AND prior.project_id = t.project_id AND prior.task_id = t.task_id
                          AND prior.session_id = t.session_id AND prior.turn_seq < t.turn_seq
                          AND prior.content ~ '[^[:space:]]' {time_limit}
                        ORDER BY prior.turn_seq DESC LIMIT 1
                    ) p WHERE {where}""",
                (list(turn_ids), *cutoff, *parameters),
            ).fetchall()
        return {row["target_id"]: _load_turn(row) for row in rows}

    def get_adjacent_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, window: int = 1,
        window_before: int | None = None, window_after: int | None = None,
        before_seq: int | None = None, as_of: datetime | None = None,
    ) -> dict[str, list[Turn]]:
        validate_snapshot(None, as_of)
        preceding_limit = max(0, window if window_before is None else window_before)
        following_limit = max(0, window if window_after is None else window_after)
        if not turn_ids or preceding_limit == following_limit == 0:
            return {}
        where, parameters = _turn_filter(scope, before_seq, as_of)
        neighbor_where = """n.tenant_id = t.tenant_id AND n.user_id = t.user_id
            AND n.project_id = t.project_id AND n.task_id = t.task_id
            AND n.session_id = t.session_id AND btrim(n.content, %s) <> ''"""
        neighbor_parameters: list[str | int | datetime] = [TURN_WHITESPACE]
        if before_seq is not None:
            neighbor_where += " AND n.turn_seq < %s"
            neighbor_parameters.append(before_seq)
        if as_of is not None:
            neighbor_where += " AND n.created_at <= %s"
            neighbor_parameters.append(_timestamp(as_of))

        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.turn_id AS target_id, p.* FROM unnest(%s::text[]) ids(turn_id)
                    JOIN turns t ON t.turn_id = ids.turn_id
                    LEFT JOIN LATERAL (
                        (SELECT n.* FROM turns n
                         WHERE {neighbor_where} AND n.turn_seq < t.turn_seq
                         ORDER BY n.turn_seq DESC LIMIT %s)
                        UNION ALL
                        (SELECT n.* FROM turns n
                         WHERE {neighbor_where} AND n.turn_seq > t.turn_seq
                         ORDER BY n.turn_seq ASC LIMIT %s)
                    ) p ON TRUE WHERE {where}
                    ORDER BY t.turn_seq, p.turn_seq""",
                (list(dict.fromkeys(turn_ids)), *neighbor_parameters, preceding_limit,
                 *neighbor_parameters, following_limit, *parameters),
            ).fetchall()

        adjacent: dict[str, list[Turn]] = defaultdict(list)
        for row in rows:
            neighbors = adjacent[row["target_id"]]
            if row["turn_id"] is not None:
                neighbors.append(_load_turn(row))
        return dict(adjacent)

    def has_prior_turns(
        self, scope: Scope, *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> bool:
        where, parameters = _turn_filter(scope, before_seq, as_of)
        with self._connection() as connection:
            return connection.execute(
                f"""SELECT EXISTS (SELECT 1 FROM turns t WHERE {where}
                    AND t.content ~ '[^[:space:]]') AS found""",
                parameters,
            ).fetchone()["found"]

    def get_source_turn(self, scope: Scope, turn_id: str) -> Turn | None:
        turns = self.get_source_turns(scope, (turn_id,))
        return turns[0] if turns else None

    def inactive_source_turn_ids(self, scope: Scope, turn_ids: Sequence[str], *, as_of=None) -> set[str]:
        if not turn_ids:
            return set()
        with self._connection() as connection:
            return self._inactive_source_ids(connection, scope, turn_ids, as_of=as_of)

    def multi_source_memory_ids(self, scope: Scope, memory_ids: Sequence[str]) -> set[str]:
        if not memory_ids:
            return set()
        with self._connection() as connection:
            return {row["memory_id"] for row in connection.execute(
                """SELECT memory_id FROM memory_sources
                   WHERE memory_id = ANY(%s::text[])
                   GROUP BY memory_id HAVING COUNT(DISTINCT source_turn_id) > 1""",
                (list(memory_ids),),
            )}

    @staticmethod
    def _inactive_source_ids(connection: Connection[Row], scope: Scope, turn_ids: Sequence[str], *, as_of=None) -> set[str]:
        current = "m.status = 'active'"
        cutoff = ()
        if as_of is not None:
            current = "m.valid_from <= %s AND (m.valid_to IS NULL OR m.valid_to > %s)"
            cutoff = (_timestamp(as_of), _timestamp(as_of))
        return {row["turn_id"] for row in connection.execute(
            f"""WITH requested AS MATERIALIZED (
                   SELECT t.turn_id, t.tenant_id, t.user_id, t.project_id, t.task_id, t.session_id
                   FROM unnest(%s::text[]) AS ids(value) JOIN turns t ON t.turn_id = ids.value
                   WHERE {_TURN_SCOPE_MATCH}
               ), cited AS (
                   SELECT t.*, m.memory_id FROM requested t JOIN memories m ON m.source_turn_id = t.turn_id
                   UNION ALL
                   SELECT t.*, ms.memory_id FROM requested t JOIN memory_sources ms ON ms.source_turn_id = t.turn_id
               )
               SELECT t.turn_id FROM cited t
               JOIN memories m ON m.memory_id = t.memory_id
               WHERE m.scope_tenant_id = t.tenant_id AND m.scope_user_id = t.user_id AND NOT m.is_tombstone
                 AND (m.visibility = 'user' OR (m.scope_project_id = t.project_id AND m.scope_task_id = t.task_id
                      AND (m.visibility <> 'session' OR m.scope_session_id = t.session_id)))
               GROUP BY t.turn_id
               HAVING COUNT(*) FILTER (WHERE {current}) = 0
               UNION ALL
               SELECT t.turn_id FROM requested t
               WHERE {REJECTED_EVENT}""",
            (list(dict.fromkeys(turn_ids)), *_scope_values(scope)[:4], *cutoff),
        )}

    def get_core_blocks(self, scope: Scope) -> list[CoreBlock]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM core_blocks
                   WHERE (scope_key = %s AND block_type = 'task_state')
                      OR (scope_key = %s AND block_type = 'user_profile')
                   ORDER BY block_type""",
                (_scope_key(scope, "task"), _scope_key(scope, "user")),
            ).fetchall()
        return [_load_core(row) for row in rows]

    @staticmethod
    def _audit(
        connection: Connection[Row],
        change: MemoryWrite,
        scope_key: str,
        action: str,
        target: str | None,
        old: str | None,
        reason: str,
        timestamp: datetime,
        created_by: str,
        confidence: float | None,
    ) -> AuditLog:
        data = {
            "audit_id": str(uuid4()),
            "action": action,
            "target_memory_id": target,
            "old_memory_id": old,
            "source_turn_id": change.source_turn_id,
            "source_turn_seq": change.source_turn_seq,
            "reason": reason,
            "created_at": timestamp,
            "scope_key": scope_key,
            "slot_key": change.slot_key,
            "memory_type": change.memory_type,
            "visibility": change.visibility,
            "created_by": created_by,
            "confidence": confidence,
        }
        connection.execute(
            """INSERT INTO memory_audit_logs (
                audit_id, action, target_memory_id, old_memory_id, source_turn_id,
                source_turn_seq, reason, created_at, scope_key, slot_key, memory_type,
                visibility, created_by, confidence
            ) VALUES (
                %(audit_id)s, %(action)s, %(target_memory_id)s, %(old_memory_id)s, %(source_turn_id)s,
                %(source_turn_seq)s, %(reason)s, %(created_at)s, %(scope_key)s, %(slot_key)s, %(memory_type)s,
                %(visibility)s, %(created_by)s, %(confidence)s
            )""",
            data,
        )
        return _load_audit(data)

    def write_memory(
        self,
        scope: Scope,
        change: MemoryWrite,
        *,
        task_state: bool = False,
        created_by: str = "explicit_api",
        merge: bool = False,
    ) -> MemoryWriteResult:
        if task_state and change.memory_type != "task_state":
            raise ValueError("Task-state writes require memory_type=task_state")
        self._validate_write(change)
        with self._connection(write=True) as connection:
            self._verify_write_source(connection, scope, change)
            self._lock(connection, "memory", _scope_key(scope, change.visibility))
            return self._persist_change(connection, scope, change, created_by, merge=merge)

    @staticmethod
    def _validate_write(change: MemoryWrite) -> None:
        if change.memory_type == "preference" and change.visibility != "user":
            raise ValueError("Preference memories require user visibility")
        if change.memory_type in ("task_state", "decision") and change.visibility != "task":
            raise ValueError("Task-state and decision memories require task visibility")
        if change.memory_type == "task_state" and change.slot_key is None:
            raise ValueError("Task-state writes require a slot_key")

    @staticmethod
    def _write_state(
        connection: Connection[Row],
        scope_key: str,
        memory_type: str,
        slot_key: str | None,
        target_memory_id: str | None,
    ) -> _WriteState:
        latest = None
        if slot_key is not None:
            latest = connection.execute(
                """SELECT * FROM memories WHERE scope_key = %s AND memory_type = %s AND slot_key = %s
                   ORDER BY version DESC LIMIT 1""",
                (scope_key, memory_type, slot_key),
            ).fetchone()
        elif target_memory_id is not None:
            latest = connection.execute(
                """WITH RECURSIVE lineage(id) AS (
                       SELECT memory_id FROM memories WHERE memory_id = %s AND scope_key = %s
                         AND memory_type = %s AND slot_key IS NULL
                       UNION
                       SELECT m.superseded_by FROM memories m JOIN lineage ON m.memory_id = lineage.id
                       WHERE m.superseded_by IS NOT NULL
                   )
                   SELECT m.* FROM memories m JOIN lineage ON m.memory_id = lineage.id
                   WHERE m.scope_key = %s AND m.memory_type = %s AND m.slot_key IS NULL
                   ORDER BY m.version DESC LIMIT 1""",
                (target_memory_id, scope_key, memory_type, scope_key, memory_type),
            ).fetchone()

        block = None
        block_type = _CORE_TYPES.get(memory_type)
        if block_type is not None and slot_key is not None:
            block = connection.execute(
                "SELECT * FROM core_blocks WHERE scope_key = %s AND block_type = %s",
                (scope_key, block_type),
            ).fetchone()
        expected = block if memory_type == "task_state" else latest
        watermark = max(
            latest["source_turn_seq"] if latest else 0,
            block["last_source_turn_seq"] if block else 0,
        )
        return _WriteState(latest, block, expected["version"] if expected else 0, watermark)

    def get_write_guard(
        self, scope: Scope, visibility: str, memory_type: str,
        slot_key: str | None, target_memory_id: str | None = None,
    ) -> MemoryGuard:
        with self._connection() as connection:
            state = self._write_state(
                connection, _scope_key(scope, visibility), memory_type, slot_key, target_memory_id,
            )
        return MemoryGuard(
            expected_version=state.expected_version,
            last_source_turn_seq=state.watermark,
            memory=_load_memory(state.active) if state.active else None,
        )

    def _persist_change(
        self,
        connection: Connection[Row],
        scope: Scope,
        change: MemoryWrite,
        created_by: str,
        decision: ConsolidationDecision | None = None,
        batch_blocks: dict[str, tuple[int, set[str]]] | None = None,
        *, merge: bool = False, observed_at=None,
    ) -> MemoryWriteResult:
        scope_key = _scope_key(scope, change.visibility)
        target = decision.target_memory_id if decision else None
        state = self._write_state(connection, scope_key, change.memory_type, change.slot_key, target)
        active = state.active
        active_id = active["memory_id"] if active else None
        block_type = _CORE_TYPES.get(change.memory_type) if change.slot_key is not None else None
        if observed_at is not None:
            # Observations never edit the explicit profile or task state.
            block_type = None
        expected = state.expected_version
        touched = None
        if batch_blocks is not None and block_type == "task_state":
            # Different task slots from one plan share its pre-transaction CoreBlock version.
            baseline, touched = batch_blocks.setdefault(scope_key, (expected, set()))
            if change.slot_key not in touched:
                expected = baseline

        stamp = observed_at if observed_at is not None else _timestamp()
        confidence = decision.confidence if decision else None
        background_reason = decision.reason if decision else ""
        action = decision.action if decision else ("MERGE" if merge else "UPDATE" if active else "ADD")
        reason = background_reason or ("Explicit replacement" if active else "Explicit write")
        changed_target = target is not None and target != active_id
        if change.expected_version != expected or change.source_turn_seq < state.watermark or changed_target:
            action = "REJECTED_STALE"
            reason = (
                f"expected_version={change.expected_version}, current_version={state.expected_version}, "
                f"source_turn_seq={change.source_turn_seq}, last_source_turn_seq={state.watermark}"
            )
            if changed_target:
                reason += ", target memory is no longer active in this scope"
        elif decision and action != "NOOP" and block_type and confidence < 0.6:
            action, reason = "NOOP", f"Core memory requires confidence >= 0.6 (received {confidence:g})"
        elif (decision and action == "ADD" and active) or (action in {"UPDATE", "MERGE", "DELETE"} and not active):
            action, reason = "NOOP", "The requested change does not match the current state"
        elif action == "MERGE":
            if change.memory_type not in MERGE_MEMORY_TYPES:
                action, reason = "UPDATE", "Single-valued memories must replace their prior value"
            else:
                try:
                    content, value = combine_memory(active["content"], active["value_json"], change.content, change.value)
                    change = change.model_copy(update={"content": content, "value": value})
                    reason = background_reason or "Combined compatible memory values"
                except ConflictingValues:
                    action, reason = "UPDATE", "Conflicting values require replacement"
                except MergeTooLarge:
                    action, reason = "NOOP", "The combined memory exceeds the content limit"

        if action in {"NOOP", "REJECTED_STALE"}:
            audit = self._audit(
                connection, change, scope_key, action, active_id, None, reason, stamp, created_by, confidence,
            )
            return MemoryWriteResult(
                memory=_load_memory(active) if active else None,
                audit=audit,
                core_block=_load_core(state.block) if state.block else None,
            )

        value = change.value
        if block_type is not None and "value" not in change.model_fields_set:
            value = change.content
        latest = state.latest
        if observed_at is None and latest and stamp <= latest["valid_from"]:
            stamp = _timestamp(latest["valid_from"] + timedelta(microseconds=1))
        new_id = str(uuid4())
        if active:
            connection.execute(
                """UPDATE memories SET status = 'superseded', valid_to = %s, superseded_by = %s
                   WHERE memory_id = %s""",
                (stamp, new_id, active_id),
            )
        elif latest:
            connection.execute(
                "UPDATE memories SET superseded_by = %s WHERE memory_id = %s",
                (new_id, latest["memory_id"]),
            )

        deleting = action == "DELETE"
        version = latest["version"] + 1 if latest else 1
        memory = self._insert_memory(
            connection, scope, scope_key, change, value, created_by, new_id, version, stamp, deleting=deleting,
        )
        if not deleting:
            connection.execute("INSERT INTO memory_sources VALUES (%s, %s, %s)",
                               (new_id, change.source_turn_id, change.source_turn_seq))
        if action == "MERGE":
            self._inherit_memory_provenance(connection, new_id, active_id, change.source_turn_id)
        old_memory = _load_memory(connection.execute(
            "SELECT * FROM memories WHERE memory_id = %s", (active_id,)
        ).fetchone()) if active else None
        core_block = None
        if block_type:
            core_block = self._upsert_core(
                connection, scope_key, block_type, state.block, change, value, stamp, deleting=deleting,
            )
        if touched is not None:
            touched.add(change.slot_key)
        audit = self._audit(
            connection, change, scope_key, action, new_id, active_id, reason, stamp, created_by, confidence,
        )
        self._mark_written_entities_dirty(connection, scope, change, active, new_id, stamp)
        return MemoryWriteResult(memory=memory, audit=audit, core_block=core_block, old_memory=old_memory)

    def _mark_written_entities_dirty(
        self,
        connection: Connection[Row],
        scope: Scope,
        change: MemoryWrite,
        active: Row | None,
        new_id: str,
        stamp: datetime,
    ) -> None:
        task = _scope_values(scope)[:4]
        task_scope_key = _scope_key(scope, "task")
        active_id = active["memory_id"] if active is not None else None
        keys = {mention.norm_key for mention in extract_local_entities(change.content)}
        if active is not None and active["content"]:
            keys.update(mention.norm_key for mention in extract_local_entities(active["content"]))
        memory_ids = [mid for mid in (active_id, new_id) if mid]
        edge_rows = connection.execute(
            """SELECT DISTINCT n.norm_key FROM entity_nodes n
               JOIN entity_edges e ON e.entity_id = n.entity_id
               WHERE n.scope_key = %s AND n.tenant_id = %s AND n.user_id = %s AND n.project_id = %s AND n.task_id = %s
                 AND ((e.target_kind = 'turn' AND e.target_id = %s)
                      OR (e.target_kind = 'memory' AND e.target_id = ANY(%s::text[])))""",
            (task_scope_key, *task, change.source_turn_id, memory_ids),
        ).fetchall()
        keys.update(row["norm_key"] for row in edge_rows)
        if keys:
            connection.execute(
                """UPDATE entity_dossiers SET dirty = TRUE, updated_at = %s
                   WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s
                     AND NOT dirty AND entity_key = ANY(%s::text[])""",
                (stamp, *task, sorted(keys)),
            )
        if active_id is not None:
            connection.execute(
                """UPDATE entity_dossiers SET dirty = TRUE, updated_at = %s
                   WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s
                     AND NOT dirty AND source_memory_ids @> %s""",
                (stamp, *task, self._json_value([active_id])),
            )
            superseded_turns = [
                r["source_turn_id"] for r in connection.execute(
                    """SELECT source_turn_id FROM memories WHERE memory_id = %s
                       UNION SELECT source_turn_id FROM memory_sources WHERE memory_id = %s""",
                    (active_id, active_id),
                ).fetchall() if r["source_turn_id"]
            ]
            if superseded_turns:
                connection.execute(
                    """UPDATE session_scenes SET dirty = TRUE, updated_at = %s
                       WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s
                         AND NOT dirty
                         AND EXISTS (
                             SELECT 1 FROM jsonb_array_elements_text(session_scenes.source_turn_ids) AS tid(val)
                             WHERE tid.val = ANY(%s::text[])
                         )""",
                    (stamp, *task, superseded_turns),
                )

    @staticmethod
    def _inherit_memory_provenance(
        connection: Connection[Row], memory_id: str, prior_id: str, source_turn_id: str,
    ) -> None:
        connection.execute("""INSERT INTO memory_sources (memory_id, source_turn_id, source_turn_seq)
            SELECT %s, source_turn_id, source_turn_seq FROM memory_sources WHERE memory_id = %s
            UNION SELECT %s, source_turn_id, source_turn_seq FROM memories WHERE memory_id = %s
            ON CONFLICT (memory_id, source_turn_id) DO NOTHING""", (memory_id, prior_id, memory_id, prior_id))
        connection.execute("""INSERT INTO entity_edges (entity_id, target_kind, target_id, relation, source_turn_seq, weight)
            SELECT entity_id, 'memory', %s, relation, source_turn_seq, weight FROM entity_edges
            WHERE (target_kind = 'memory' AND target_id = %s) OR (target_kind = 'turn' AND target_id = %s)
            ORDER BY target_kind ON CONFLICT (entity_id, target_kind, target_id) DO NOTHING""",
                           (memory_id, prior_id, source_turn_id))
        spans = connection.execute("""SELECT * FROM temporal_spans
            WHERE (target_kind = 'memory' AND target_id = %s) OR (target_kind = 'turn' AND target_id = %s)
            ORDER BY source_turn_seq, span_id""", (prior_id, source_turn_id))
        rows = inherited_temporal_rows(spans, memory_id)
        with connection.cursor() as cursor:
            cursor.executemany("""INSERT INTO temporal_spans (span_id, scope_key, tenant_id, user_id, project_id, task_id,
                target_kind, target_id, source_turn_seq, span_kind, granularity, start_ms, end_ms, anchor_text)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (span_id) DO NOTHING""", rows)

    @staticmethod
    def _verify_write_source(connection: Connection[Row], scope: Scope, change: MemoryWrite) -> None:
        row = connection.execute(
            """SELECT turn_seq, session_id FROM turns
               WHERE turn_id = %s AND tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s""",
            (change.source_turn_id, *_scope_values(scope)[:4]),
        ).fetchone()
        if row is None or row["turn_seq"] != change.source_turn_seq:
            raise InvalidSourceTurn("The source turn and sequence do not match this task")
        if change.visibility == "session" and row["session_id"] != scope.session_id:
            raise InvalidSourceTurn("The source turn belongs to a different session")

    def _insert_memory(
        self,
        connection: Connection[Row],
        scope: Scope,
        scope_key: str,
        change: MemoryWrite,
        value: JsonValue,
        created_by: str,
        memory_id: str,
        version: int,
        timestamp: datetime,
        *,
        deleting: bool = False,
    ) -> Memory | None:
        indexed = "" if deleting else _indexed_terms(f"{change.content} {change.slot_key or ''}")
        row = connection.execute(
            """INSERT INTO memories (
                memory_id, scope_key, scope_tenant_id, scope_user_id, scope_project_id,
                scope_task_id, scope_session_id, scope_agent_id, visibility, memory_type, slot_key, content, value_json,
                version, status, valid_from, valid_to, source_turn_id, source_turn_seq, created_by,
                is_tombstone, indexed_content
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *""",
            (memory_id, scope_key, *_scope_values(scope), scope.agent_id, change.visibility,
             change.memory_type, change.slot_key, "" if deleting else change.content,
             self._json_value(None if deleting else value),
             version, "archived" if deleting else "active", timestamp, timestamp if deleting else None,
             change.source_turn_id, change.source_turn_seq, created_by, deleting, indexed),
        ).fetchone()
        return None if deleting else _load_memory(row)

    def _upsert_core(
        self,
        connection: Connection[Row],
        scope_key: str,
        block_type: str,
        previous: Row | None,
        change: MemoryWrite,
        value: JsonValue,
        timestamp: datetime,
        *,
        deleting: bool = False,
    ) -> CoreBlock:
        content = dict(previous["content_json"]) if previous else {}
        if deleting:
            content.pop(change.slot_key, None)
        else:
            content[change.slot_key] = value
        row = connection.execute(
            """INSERT INTO core_blocks (
                block_id, scope_key, block_type, content_json, version, last_source_turn_seq, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT(scope_key, block_type) DO UPDATE SET
                content_json = excluded.content_json, version = excluded.version,
                last_source_turn_seq = excluded.last_source_turn_seq, updated_at = excluded.updated_at
            RETURNING *""",
            (previous["block_id"] if previous else str(uuid4()), scope_key, block_type, self._json_value(content),
             previous["version"] + 1 if previous else 1, change.source_turn_seq, timestamp),
        ).fetchone()
        return _load_core(row)

    def list_memories(
        self,
        scope: Scope,
        query_mode: str = "current",
        as_of: datetime | None = None,
        slot_key: str | None = None,
        *,
        memory_type: str | None = None,
    ) -> list[Memory]:
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key)
        if memory_type is not None:
            where += " AND m.memory_type = %s"
            parameters.append(memory_type)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {memory_columns(query_mode)} FROM memories m WHERE {where}
                    ORDER BY m.valid_from, m.source_turn_seq, m.memory_id""",
                parameters,
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def get_visible_memories(
        self,
        scope: Scope,
        memory_ids: Sequence[str],
        query_mode: str = "current",
        as_of: datetime | None = None,
        slot_key: str | None = None,
    ) -> list[Memory]:
        validate_snapshot(query_mode, as_of)
        if not memory_ids:
            return []
        with self._connection() as connection:
            rows = self._visible_memory_rows(connection, scope, memory_ids, query_mode, as_of, slot_key)
        return [_load_memory(row) for row in rows]

    @staticmethod
    def _visible_memory_rows(
        connection: Connection[Row], scope: Scope, memory_ids: Sequence[str], query_mode: str,
        as_of: datetime | None, slot_key: str | None,
    ) -> list[Row]:
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key)
        return connection.execute(
            f"""SELECT {memory_columns(query_mode)} FROM unnest(%s::text[]) WITH ORDINALITY ids(memory_id, position)
                JOIN memories m ON m.memory_id = ids.memory_id
                WHERE {where} ORDER BY ids.position""",
            (list(memory_ids), *parameters),
        ).fetchall()

    def search_fts(
        self,
        scope: Scope,
        query: str,
        query_mode: str = "current",
        as_of: datetime | None = None,
        slot_key: str | None = None,
        limit: int = 10,
    ) -> list[Memory]:
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key)
        expression = _search_terms(query)
        if not expression:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {memory_columns(query_mode)} FROM memories m
                    CROSS JOIN to_tsquery('pg_catalog.simple', %s) AS q(terms)
                    WHERE m.search_document @@ q.terms AND {where}
                    ORDER BY ts_rank(m.search_document, q.terms) DESC, m.source_turn_seq DESC, m.memory_id LIMIT %s""",
                (expression, *parameters, limit),
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def task_history(self, scope: Scope, slot_key: str | None = None) -> list[AuditLog]:
        slot = " AND a.slot_key = %s" if slot_key is not None else ""
        parameters = _scope_values(scope)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT a.* FROM memory_audit_logs a JOIN turns t ON a.source_turn_id = t.turn_id
                    WHERE t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s AND t.task_id = %s
                        AND (a.visibility != 'session' OR t.session_id = %s){slot}
                    ORDER BY a.created_at, a.event_seq""",
                (*parameters, slot_key) if slot else parameters,
            ).fetchall()
            memory_ids = {
                row[column] for row in rows for column in ("target_memory_id", "old_memory_id") if row[column]
            }
            memories = {
                row["memory_id"]: _load_memory(row)
                for row in connection.execute(
                    """SELECT * FROM memories WHERE NOT is_tombstone
                       AND memory_id = ANY(%s::text[])""",
                    (list(memory_ids),),
                )
            }
        return [
            _load_audit(row).model_copy(update={
                "memory": memories.get(row["target_memory_id"]),
                "old_memory": memories.get(row["old_memory_id"]),
            })
            for row in rows
        ]

    def iter_memories(self) -> list[Memory]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM memories WHERE NOT is_tombstone ORDER BY valid_from, memory_id"
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def list_task_memories(self, scope: Scope) -> list[Memory]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT m.* FROM {_TASK_MEMORY_SOURCE}
                    WHERE {_TURN_SCOPE_MATCH} AND NOT m.is_tombstone
                    ORDER BY m.source_turn_seq, m.memory_id""",
                _scope_values(scope)[:4],
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def upsert_entity_links(
        self, scope: Scope, target_kind: TargetKind, target_id: str, source_turn_seq: int,
        entities: list[EntityMention],
    ) -> int:
        if not entities:
            return 0
        if target_kind == "turn":
            target = f"SELECT 1 FROM turns t WHERE t.turn_id = %s AND t.turn_seq = %s AND {_TURN_SCOPE_MATCH}"
        elif target_kind == "memory":
            target = f"""SELECT 1 FROM {_TASK_MEMORY_SOURCE}
                         WHERE m.memory_id = %s AND t.turn_seq = %s AND {_TURN_SCOPE_MATCH}
                           AND NOT m.is_tombstone"""
        else:
            raise ValueError("Unknown entity target kind")
        scope_key = _scope_key(scope, "task")
        task = _scope_values(scope)[:4]
        mentions = unique_entity_mentions(entities)
        with self._connection(write=True) as connection, connection.cursor() as cursor:
            if connection.execute(target, (target_id, source_turn_seq, *task)).fetchone() is None:
                raise InvalidSourceTurn("The graph target and source sequence do not match this task")
            cursor.executemany(
                """INSERT INTO entity_nodes (entity_id, scope_key, tenant_id, user_id, project_id,
                                                task_id, canonical_name, norm_key, entity_type)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (scope_key, norm_key) DO NOTHING""",
                ((str(uuid4()), scope_key, *task, m.canonical_name, m.norm_key, m.entity_type) for m in mentions),
            )
            cursor.executemany(
                """INSERT INTO entity_edges (entity_id, target_kind, target_id, relation, source_turn_seq, weight)
                   SELECT entity_id, %s, %s, %s, %s, %s FROM entity_nodes WHERE scope_key = %s AND norm_key = %s
                   ON CONFLICT (entity_id, target_kind, target_id) DO NOTHING""",
                ((target_kind, target_id, m.relation, source_turn_seq, m.weight, scope_key, m.norm_key)
                 for m in mentions),
            )
            return cursor.rowcount

    def get_task_entity_edges(self, scope: Scope, *, before_seq: int | None = None) -> list[EntityEdge]:
        horizon = " AND e.source_turn_seq < %s" if before_seq is not None else ""
        scope_parameters = (_scope_key(scope, "task"), *_scope_values(scope)[:4])
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT n.entity_id, n.canonical_name, n.norm_key, n.entity_type,
                           e.target_kind, e.target_id, e.relation, e.source_turn_seq, e.weight
                    FROM entity_nodes n JOIN entity_edges e ON e.entity_id = n.entity_id
                    WHERE n.scope_key = %s AND n.tenant_id = %s AND n.user_id = %s
                      AND n.project_id = %s AND n.task_id = %s{horizon}
                    ORDER BY n.norm_key, e.source_turn_seq, e.target_kind, e.target_id""",
                scope_parameters if before_seq is None else (*scope_parameters, before_seq),
            ).fetchall()
        return [EntityEdge(**row) for row in rows]

    def get_seeded_entity_edges(
        self, scope: Scope, seed_norm_keys: Sequence[str], seed_targets: Sequence[tuple[TargetKind, str]],
        *, before_seq: int | None = None, timings: dict[str, float] | None = None, projected: bool = False,
    ) -> list[EntityEdge] | list[GraphEdgeProjection]:
        if not seed_norm_keys and not seed_targets:
            if timings is not None:
                timings.update(connection_ms=0.0, sql_ms=0.0, construct_ms=0.0)
            return []
        horizon = " AND e.source_turn_seq < %s" if before_seq is not None else ""
        cutoff = (before_seq,) if before_seq is not None else ()
        task = (_scope_key(scope, "task"), *_scope_values(scope)[:4])
        task_filter = "n.scope_key = %s AND n.tenant_id = %s AND n.user_id = %s AND n.project_id = %s AND n.task_id = %s"
        kinds, ids = map(list, zip(*seed_targets)) if seed_targets else ([], [])
        # The bridge count pads the index prefix so bridges do not consume neighbor slots.
        started = perf_counter()
        with self._snapshot_connection() as connection, connection.cursor(row_factory=self._tuple_row) as cursor:
            sql_started = perf_counter()
            rows = cursor.execute(
                f"""WITH requested_targets AS (
                        SELECT DISTINCT kind, id FROM unnest(%s::text[], %s::text[]) AS requested(kind, id)
                        WHERE kind IS NOT NULL AND id IS NOT NULL
                    ), bridge_links AS (
                        SELECT e.entity_id, e.target_kind, e.target_id, e.relation, e.source_turn_seq, e.weight
                        FROM requested_targets r
                        JOIN entity_edges e ON e.target_kind = r.kind AND e.target_id = r.id
                        JOIN entity_nodes n ON n.entity_id = e.entity_id
                        WHERE {task_filter}{horizon}
                    ), seeded_entities AS (
                        SELECT n.entity_id FROM entity_nodes n
                        WHERE {task_filter} AND n.norm_key = ANY(%s::text[])
                        UNION SELECT entity_id FROM bridge_links
                    ), seeded_degrees AS (
                        SELECT e.entity_id, COUNT(*) AS entity_degree
                        FROM seeded_entities s JOIN entity_edges e ON e.entity_id = s.entity_id{horizon}
                        GROUP BY e.entity_id
                    ), bridge_counts AS (
                        SELECT entity_id, COUNT(*) AS bridge_count FROM bridge_links GROUP BY entity_id
                    )
                    SELECT n.entity_id, n.canonical_name, n.norm_key, links.target_kind, links.target_id,
                           links.source_turn_seq, n.entity_type, links.relation, links.weight, s.entity_degree,
                           links.is_bridge
                    FROM seeded_degrees s JOIN entity_nodes n ON n.entity_id = s.entity_id
                    LEFT JOIN bridge_counts c ON c.entity_id = s.entity_id
                    CROSS JOIN LATERAL (
                        SELECT b.target_kind, b.target_id, b.relation, b.source_turn_seq, b.weight, TRUE AS is_bridge
                        FROM bridge_links b WHERE b.entity_id = s.entity_id
                        UNION ALL
                        (SELECT e.target_kind, e.target_id, e.relation, e.source_turn_seq, e.weight, FALSE
                         FROM entity_edges e WHERE e.entity_id = s.entity_id{horizon}
                         ORDER BY e.source_turn_seq, e.target_kind, e.target_id
                         LIMIT %s + COALESCE(c.bridge_count, 0))
                    ) links
                    ORDER BY n.norm_key, links.source_turn_seq, links.target_kind, links.target_id""",
                (kinds, ids, *task, *cutoff, *task, list(seed_norm_keys), *cutoff, *cutoff,
                 SEEDED_ENTITY_NEIGHBOR_LIMIT),
            ).fetchall()
            sql_finished = perf_counter()
        connection_finished = perf_counter()
        # Filter in SQL order so the result retains the database's collation.
        bridges = {(row[0], row[3], row[4]) for row in rows if row[10]}
        neighbor_counts = defaultdict(int)
        selected = []
        for row in rows:
            if not row[10]:
                entity_id, target_kind, target_id = row[0], row[3], row[4]
                if ((entity_id, target_kind, target_id) in bridges
                        or neighbor_counts[entity_id] >= SEEDED_ENTITY_NEIGHBOR_LIMIT):
                    continue
                neighbor_counts[entity_id] += 1
            selected.append(row)
        construct_started = perf_counter()
        if projected:
            edges = [GraphEdgeProjection(entity_id, norm_key, target_kind, target_id, seq, weight, degree)
                     for entity_id, _, norm_key, target_kind, target_id, seq, _, _, weight, degree, _ in selected]
        else:
            edges = [EntityEdge(*row[:-1]) for row in selected]
        if timings is not None:
            timings.update(
                connection_ms=(sql_started - started + connection_finished - sql_finished) * 1000,
                sql_ms=(sql_finished - sql_started) * 1000,
                construct_ms=(perf_counter() - construct_started) * 1000,
            )
        return edges

    def upsert_entity_dossier(
        self, scope: Scope, entity_key: str, entity_name: str, summary_json: EntityDossierSummary,
        source_memory_ids: Sequence[str], source_turn_ids: Sequence[str], *, dirty: bool = False,
    ) -> EntityDossier:
        cleaned_key = entity_key.strip()
        cleaned_name = entity_name.strip()
        if not cleaned_key or not cleaned_name:
            raise ValueError("entity_key and entity_name must be non-empty")
        task = _scope_values(scope)[:4]
        stamp = _timestamp()
        dossier_id = str(uuid4())
        mem_ids = list(dict.fromkeys(source_memory_ids))
        turn_ids = list(dict.fromkeys(source_turn_ids))
        with self._connection(write=True) as connection:
            row = connection.execute(
                """INSERT INTO entity_dossiers (
                       dossier_id, tenant_id, user_id, project_id, task_id, entity_key, entity_name,
                       summary_json, source_memory_ids, source_turn_ids, version, dirty, updated_at
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                   ON CONFLICT (tenant_id, user_id, project_id, task_id, entity_key) DO UPDATE SET
                       entity_name = EXCLUDED.entity_name,
                       summary_json = EXCLUDED.summary_json,
                       source_memory_ids = EXCLUDED.source_memory_ids,
                       source_turn_ids = EXCLUDED.source_turn_ids,
                       version = entity_dossiers.version + 1,
                       dirty = EXCLUDED.dirty,
                       updated_at = EXCLUDED.updated_at
                   RETURNING *""",
                (dossier_id, *task, cleaned_key, cleaned_name,
                 self._json_value(summary_json.model_dump(mode="json")),
                 self._json_value(mem_ids), self._json_value(turn_ids), bool(dirty), stamp),
            ).fetchone()
        return _load_dossier(row)

    def get_entity_dossiers(
        self, scope: Scope, entity_keys: Sequence[str] | None = None, *, include_dirty: bool = False,
    ) -> list[EntityDossier]:
        task = _scope_values(scope)[:4]
        dirty_filter = "" if include_dirty else " AND NOT dirty"
        if entity_keys is None:
            with self._connection() as connection:
                rows = connection.execute(
                    f"""SELECT * FROM entity_dossiers
                        WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s{dirty_filter}
                        ORDER BY entity_key""",
                    task,
                ).fetchall()
            return [_load_dossier(row) for row in rows]
        ordered = list(dict.fromkeys(key.strip() for key in entity_keys if key and key.strip()))
        if not ordered:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT * FROM entity_dossiers
                    WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s{dirty_filter}
                      AND entity_key = ANY(%s::text[])""",
                (*task, ordered),
            ).fetchall()
        by_key = {row["entity_key"]: _load_dossier(row) for row in rows}
        return [by_key[key] for key in ordered if key in by_key]

    def list_dirty_entities(self, scope: Scope, *, min_memories: int = 3) -> list[DirtyEntity]:
        if min_memories < 1:
            raise ValueError("min_memories must be at least 1")
        task = _scope_values(scope)[:4]
        task_scope_key = _scope_key(scope, "task")
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT n.norm_key, n.canonical_name, n.entity_type,
                          COUNT(DISTINCT m.memory_id) AS memory_count,
                          COALESCE(d.version, 0) AS existing_version
                   FROM entity_nodes n
                   JOIN entity_edges e ON e.entity_id = n.entity_id AND e.target_kind = 'memory'
                   JOIN memories m ON m.memory_id = e.target_id
                   LEFT JOIN entity_dossiers d
                     ON d.tenant_id = n.tenant_id AND d.user_id = n.user_id
                    AND d.project_id = n.project_id AND d.task_id = n.task_id
                    AND d.entity_key = n.norm_key
                   WHERE n.scope_key = %s AND n.tenant_id = %s AND n.user_id = %s
                     AND n.project_id = %s AND n.task_id = %s
                     AND m.status = 'active' AND NOT m.is_tombstone
                     AND m.scope_tenant_id = %s AND m.scope_user_id = %s
                     AND m.scope_project_id = %s AND m.scope_task_id = %s
                     AND m.visibility IN ('user', 'task')
                     AND (d.dossier_id IS NULL OR d.dirty)
                   GROUP BY n.entity_id, n.norm_key, n.canonical_name, n.entity_type, d.version
                   HAVING COUNT(DISTINCT m.memory_id) >= %s
                   ORDER BY memory_count DESC, n.norm_key ASC""",
                (task_scope_key, *task, *task, min_memories),
            ).fetchall()
        return [
            DirtyEntity(
                entity_key=row["norm_key"], entity_name=row["canonical_name"],
                entity_type=row["entity_type"], memory_count=row["memory_count"],
                existing_version=row["existing_version"],
            )
            for row in rows
        ]

    def mark_entity_dossiers_dirty(self, scope: Scope, entity_keys: Sequence[str]) -> int:
        ordered = list(dict.fromkeys(key.strip() for key in entity_keys if key and key.strip()))
        if not ordered:
            return 0
        task = _scope_values(scope)[:4]
        stamp = _timestamp()
        with self._connection(write=True) as connection:
            return connection.execute(
                """UPDATE entity_dossiers SET dirty = TRUE, updated_at = %s
                   WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s
                     AND NOT dirty AND entity_key = ANY(%s::text[])""",
                (stamp, *task, ordered),
            ).rowcount

    def upsert_session_scene(
        self, scope: Scope, session_id: str, *, session_date: str, title: str,
        summary_json: SessionSceneSummary, source_turn_ids: Sequence[str], content: str,
        start_turn_seq: int, end_turn_seq: int, dirty: bool = False, _transaction=None,
    ) -> SessionScene:
        cleaned_sid = session_id.strip()
        cleaned_title = title.strip()
        if not cleaned_sid or not cleaned_title:
            raise ValueError("session_id and title must be non-empty")
        task = _scope_values(scope)[:4]
        stamp = _timestamp()
        scene_id = str(uuid4())
        turn_ids = list(dict.fromkeys(source_turn_ids))
        with (nullcontext(_transaction) if _transaction is not None else self._connection(write=True)) as connection:
            row = connection.execute(
                """INSERT INTO session_scenes (
                       scene_id, tenant_id, user_id, project_id, task_id, session_id, session_date,
                       title, summary_json, source_turn_ids, content, start_turn_seq, end_turn_seq,
                       version, dirty, updated_at
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                   ON CONFLICT (tenant_id, user_id, project_id, task_id, session_id) DO UPDATE SET
                       session_date = EXCLUDED.session_date,
                       title = EXCLUDED.title,
                       summary_json = EXCLUDED.summary_json,
                       source_turn_ids = EXCLUDED.source_turn_ids,
                       content = EXCLUDED.content,
                       start_turn_seq = EXCLUDED.start_turn_seq,
                       end_turn_seq = EXCLUDED.end_turn_seq,
                       version = session_scenes.version + 1,
                       dirty = EXCLUDED.dirty,
                       updated_at = EXCLUDED.updated_at
                   RETURNING *""",
                (scene_id, *task, cleaned_sid, session_date.strip(), cleaned_title,
                 self._json_value(summary_json.model_dump(mode="json")),
                 self._json_value(turn_ids), content, start_turn_seq, end_turn_seq, bool(dirty), stamp),
            ).fetchone()
            connection.execute(
                """INSERT INTO session_scenes_fts (scene_id, indexed_content) VALUES (%s, %s)
                   ON CONFLICT (scene_id) DO UPDATE SET indexed_content = EXCLUDED.indexed_content""",
                (row["scene_id"], _indexed_terms(content)),
            )
        return _load_scene(row)

    def get_session_scenes(
        self, scope: Scope, session_ids: Sequence[str] | None = None, *, include_dirty: bool = False,
    ) -> list[SessionScene]:
        task = _scope_values(scope)[:4]
        dirty_filter = "" if include_dirty else " AND NOT dirty"
        if session_ids is None:
            with self._connection() as connection:
                rows = connection.execute(
                    f"""SELECT * FROM session_scenes
                        WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s{dirty_filter}
                        ORDER BY start_turn_seq ASC, session_id ASC""",
                    task,
                ).fetchall()
            return [_load_scene(row) for row in rows]
        ordered = list(dict.fromkeys(sid.strip() for sid in session_ids if sid and sid.strip()))
        if not ordered:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT * FROM session_scenes
                    WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s{dirty_filter}
                      AND session_id = ANY(%s::text[])""",
                (*task, ordered),
            ).fetchall()
        by_sid = {row["session_id"]: _load_scene(row) for row in rows}
        return [by_sid[sid] for sid in ordered if sid in by_sid]

    def search_session_scenes_fts(self, scope: Scope, query: str, *, limit: int = 8) -> list[SessionScene]:
        expression = _search_terms(query)
        if not expression or limit <= 0:
            return []
        task = _scope_values(scope)[:4]
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT s.* FROM session_scenes_fts f
                   JOIN session_scenes s ON s.scene_id = f.scene_id
                   CROSS JOIN to_tsquery('pg_catalog.simple', %s) AS q(terms)
                   WHERE f.search_document @@ q.terms
                     AND s.tenant_id = %s AND s.user_id = %s AND s.project_id = %s AND s.task_id = %s
                     AND NOT s.dirty
                   ORDER BY ts_rank(f.search_document, q.terms) DESC, s.end_turn_seq DESC, s.scene_id LIMIT %s""",
                (expression, *task, limit),
            ).fetchall()
        return [_load_scene(row) for row in rows]

    def list_dirty_sessions(self, scope: Scope, *, min_turns: int = 2) -> list[DirtySession]:
        if min_turns < 1:
            raise ValueError("min_turns must be at least 1")
        task = _scope_values(scope)[:4]
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.session_id,
                          COUNT(*) AS turn_count,
                          MIN(t.turn_seq) AS start_turn_seq,
                          MAX(t.turn_seq) AS end_turn_seq,
                          COALESCE(s.version, 0) AS existing_version
                   FROM turns t
                   LEFT JOIN session_scenes s
                     ON s.tenant_id = t.tenant_id AND s.user_id = t.user_id
                    AND s.project_id = t.project_id AND s.task_id = t.task_id
                    AND s.session_id = t.session_id
                   WHERE t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s AND t.task_id = %s
                     AND btrim(t.content, %s) <> '' AND NOT ({REJECTED_EVENT})
                   GROUP BY t.session_id, s.scene_id, s.dirty, s.end_turn_seq, s.version
                   HAVING COUNT(*) >= %s
                      AND (s.scene_id IS NULL OR s.dirty OR MAX(t.turn_seq) > s.end_turn_seq)
                   ORDER BY MIN(t.turn_seq) ASC""",
                (*task, TURN_WHITESPACE, min_turns),
            ).fetchall()
        return [
            DirtySession(
                session_id=row["session_id"], turn_count=row["turn_count"],
                start_turn_seq=row["start_turn_seq"], end_turn_seq=row["end_turn_seq"],
                existing_version=row["existing_version"],
            )
            for row in rows
        ]

    def list_turns_for_session(self, scope: Scope, session_id: str) -> list[Turn]:
        task = _scope_values(scope)[:4]
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.* FROM turns t
                   WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s
                     AND session_id = %s AND btrim(content, %s) <> '' AND NOT ({REJECTED_EVENT})
                   ORDER BY turn_seq ASC""",
                (*task, session_id, TURN_WHITESPACE),
            ).fetchall()
        return [_load_turn(row) for row in rows]

    def mark_session_scenes_dirty(self, scope: Scope, session_ids: Sequence[str]) -> int:
        ordered = list(dict.fromkeys(sid.strip() for sid in session_ids if sid and sid.strip()))
        if not ordered:
            return 0
        task = _scope_values(scope)[:4]
        stamp = _timestamp()
        with self._connection(write=True) as connection:
            return connection.execute(
                """UPDATE session_scenes SET dirty = TRUE, updated_at = %s
                   WHERE tenant_id = %s AND user_id = %s AND project_id = %s AND task_id = %s
                     AND NOT dirty AND session_id = ANY(%s::text[])""",
                (stamp, *task, ordered),
            ).rowcount

    def list_entity_active_memories(self, scope: Scope, entity_key: str) -> list[Memory]:
        cleaned = entity_key.strip()
        if not cleaned:
            return []
        task = _scope_values(scope)[:4]
        task_scope_key = _scope_key(scope, "task")
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT DISTINCT m.*
                   FROM entity_nodes n
                   JOIN entity_edges e ON e.entity_id = n.entity_id AND e.target_kind = 'memory'
                   JOIN memories m ON m.memory_id = e.target_id
                   WHERE n.scope_key = %s AND n.tenant_id = %s AND n.user_id = %s
                     AND n.project_id = %s AND n.task_id = %s AND n.norm_key = %s
                     AND m.status = 'active' AND NOT m.is_tombstone
                     AND m.scope_tenant_id = %s AND m.scope_user_id = %s
                     AND m.scope_project_id = %s AND m.scope_task_id = %s
                     AND m.visibility IN ('user', 'task')
                   ORDER BY m.source_turn_seq ASC, m.valid_from ASC, m.memory_id ASC""",
                (task_scope_key, *task, cleaned, *task),
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def get_memory_source_turn_ids(self, scope: Scope, memory_ids: Sequence[str]) -> dict[str, list[str]]:
        ordered = list(dict.fromkeys(memory_ids))
        if not ordered:
            return {}
        task = _scope_values(scope)[:4]
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT memory_id, source_turn_id, MIN(source_turn_seq) AS seq FROM (
                        SELECT m.memory_id, m.source_turn_id, m.source_turn_seq
                        FROM {_TASK_MEMORY_SOURCE}
                        WHERE m.memory_id = ANY(%s::text[]) AND {_TURN_SCOPE_MATCH}
                        UNION ALL
                        SELECT ms.memory_id, ms.source_turn_id, ms.source_turn_seq
                        FROM memory_sources ms
                        JOIN turns t ON t.turn_id = ms.source_turn_id
                        WHERE ms.memory_id = ANY(%s::text[]) AND {_TURN_SCOPE_MATCH}
                    ) AS lineage
                    GROUP BY memory_id, source_turn_id
                    ORDER BY memory_id, seq ASC, source_turn_id ASC""",
                (ordered, *task, ordered, *task),
            ).fetchall()
        result: dict[str, list[str]] = defaultdict(list)
        for row in rows:
            result[row["memory_id"]].append(row["source_turn_id"])
        return dict(result)

    def upsert_temporal_spans(
        self, scope: Scope, target_kind: TargetKind, target_id: str, source_turn_seq: int,
        spans: list[TemporalMention],
    ) -> int:
        if not spans:
            return 0
        if target_kind == "turn":
            target = f"SELECT 1 FROM turns t WHERE t.turn_id = %s AND t.turn_seq = %s AND {_TURN_SCOPE_MATCH}"
        elif target_kind == "memory":
            target = f"""SELECT 1 FROM {_TASK_MEMORY_SOURCE}
                         WHERE m.memory_id = %s AND t.turn_seq = %s AND {_TURN_SCOPE_MATCH}
                           AND NOT m.is_tombstone"""
        else:
            raise ValueError("Unknown temporal target kind")
        task = _scope_values(scope)[:4]
        rows = temporal_span_rows(_scope_key(scope, "task"), task, target_kind, target_id, source_turn_seq, spans)
        with self._connection(write=True) as connection, connection.cursor() as cursor:
            if cursor.execute(target, (target_id, source_turn_seq, *task)).fetchone() is None:
                raise InvalidSourceTurn("The temporal target and source sequence do not match this task")
            cursor.executemany(
                """INSERT INTO temporal_spans (span_id, scope_key, tenant_id, user_id, project_id, task_id,
                                               target_kind, target_id, source_turn_seq, span_kind, granularity,
                                               start_ms, end_ms, anchor_text)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (span_id) DO NOTHING""",
                rows,
            )
            return cursor.rowcount

    def get_latest_recorded_ms(
        self, scope: Scope, *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> int | None:
        where, params = _temporal_filter(scope, before_seq, as_of, anchor=True)
        with self._temporal_connection() as connection, connection.cursor(row_factory=self._tuple_row) as cursor:
            row = cursor.execute(
                f"""SELECT s.start_ms FROM temporal_spans s WHERE {where} AND s.span_kind = 'recorded'
                    ORDER BY s.source_turn_seq DESC, s.start_ms DESC LIMIT 1""",
                params,
            ).fetchone()
        return row[0] if row else None

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        if getattr(self._temporal_read, "connection", None) is not None:
            yield
            return
        with self._connection() as connection:
            self._temporal_read.connection = connection
            try:
                yield
            finally:
                del self._temporal_read.connection

    def temporal_read_snapshot(self):
        return self.read_snapshot()

    @contextmanager
    def _snapshot_connection(self) -> Iterator[Connection[Row]]:
        with self.read_snapshot():
            yield self._temporal_read.connection

    @contextmanager
    def _temporal_connection(self) -> Iterator[Connection[Row]]:
        with self.temporal_read_snapshot():
            yield self._temporal_read.connection

    def search_temporal_spans(
        self, scope: Scope, start_ms: int, end_ms: int, *, before_seq: int | None = None,
        as_of: datetime | None = None, limit: int = 120, timings: dict[str, float] | None = None,
    ) -> list[TemporalSpan]:
        validate_snapshot(None, as_of)
        if start_ms > end_ms:
            raise ValueError("Temporal range start must be at or before its end")
        if limit <= 0:
            if timings is not None:
                timings.update(connection_ms=0.0, sql_ms=0.0, construct_ms=0.0)
            return []
        where, params = _temporal_filter(scope, before_seq, as_of)
        connection_started = perf_counter()
        with self._temporal_connection() as connection, connection.cursor(row_factory=self._tuple_row) as cursor:
            sql_started = perf_counter()
            rows = cursor.execute(
                f"""SELECT s.target_kind, s.target_id, s.source_turn_seq, s.span_kind, s.granularity,
                           s.start_ms, s.end_ms, s.anchor_text
                    FROM temporal_spans s WHERE {where} AND s.start_ms <= %s AND s.end_ms >= %s""",
                (*params, end_ms, start_ms),
            ).fetchall()
            sql_finished = perf_counter()
        connection_finished = perf_counter()
        selected = rank_temporal_rows(rows, start_ms, end_ms, limit)
        construct_started = perf_counter()
        spans = [TemporalSpan(*row) for row in selected]
        if timings is not None:
            timings.update(
                connection_ms=(sql_started - connection_started + connection_finished - sql_finished) * 1000,
                sql_ms=(sql_finished - sql_started) * 1000,
                construct_ms=(perf_counter() - construct_started) * 1000,
            )
        return spans

    def get_temporal_targets(
        self, scope: Scope, memory_ids: Sequence[str], turn_ids: Sequence[str], *, query_mode: str = "current",
        before_seq: int | None = None, as_of: datetime | None = None, projected: bool = False,
    ) -> ProjectedTargets | VisibleTargets:
        validate_snapshot(query_mode, as_of)
        if not memory_ids and not turn_ids:
            return [], [], set()
        with self._temporal_connection() as connection:
            return self._target_rows(connection, scope, memory_ids, turn_ids, query_mode, before_seq, as_of, projected)

    def get_visible_targets(
        self, scope: Scope, memory_ids: Sequence[str], turn_ids: Sequence[str], *, query_mode: str = "current",
        before_seq: int | None = None, as_of: datetime | None = None, projected: bool = True,
    ) -> ProjectedTargets | VisibleTargets:
        validate_snapshot(query_mode, as_of)
        if not memory_ids and not turn_ids:
            return [], [], set()
        with self._snapshot_connection() as connection:
            return self._target_rows(connection, scope, memory_ids, turn_ids, query_mode, before_seq, as_of, projected)

    def _target_rows(
        self, connection, scope, memory_ids, turn_ids, query_mode, before_seq, as_of, projected,
    ) -> ProjectedTargets | VisibleTargets:
        memories = self._visible_memory_rows(connection, scope, memory_ids, query_mode, as_of, None) if memory_ids else []
        turns = self._visible_turn_rows(connection, scope, turn_ids, before_seq, as_of) if turn_ids else []
        inactive = (self._inactive_source_ids(connection, scope, [row["turn_id"] for row in turns])
                    if query_mode == "current" and turns else set())
        if projected:
            return ([MemoryProjection(row, _load_memory) for row in memories],
                    [TurnProjection(row, _load_turn) for row in turns], inactive)
        return [_load_memory(row) for row in memories], [_load_turn(row) for row in turns], inactive

    def recover_jobs(self) -> int:
        with self._connection(write=True) as connection:
            self._lock(connection, "outbox", "claim")
            return connection.execute(
                "UPDATE consolidation_jobs SET status = 'pending' WHERE status = 'running'"
            ).rowcount

    @staticmethod
    def _load_job(connection: Connection[Row], row: Row) -> ConsolidationJob:
        source = _load_turn(connection.execute(
            "SELECT * FROM turns WHERE turn_seq = %s", (row["source_turn_seq"],),
        ).fetchone())
        assistant = _load_turn(connection.execute(
            "SELECT * FROM turns WHERE turn_id = %s", (row["turn_id"],),
        ).fetchone())
        if source.role != "user" or assistant.role != "assistant" or _scope_values(source) != _scope_values(assistant):
            raise InvalidSourceTurn("Consolidation job turns do not belong to the same session")
        return ConsolidationJob.model_validate(
            {
                **dict(row), "profile_id": job_profile_id(row["job_id"]),
                "source_turn": source, "assistant_turn": assistant,
            },
        )

    def claim_job(self) -> ConsolidationJob | None:
        jobs = self.claim_batch(1)
        return jobs[0] if jobs else None

    def claim_batch(
        self, limit: int, *, min_size: int = 1, scope: Scope | None = None, cross_session: bool = False,
    ) -> list[ConsolidationJob]:
        if not 1 <= min_size <= limit:
            raise ValueError("Batch minimum must be positive and within the limit")
        scope_sql = ""
        params = (limit,)
        if scope:
            if cross_session:
                scope_sql = (
                    "AND t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s "
                    "AND t.task_id = %s AND j.agent_id = %s"
                )
                params = (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id, scope.agent_id, limit)
            else:
                scope_sql = (
                    "AND t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s "
                    "AND t.task_id = %s AND t.session_id = %s AND j.agent_id = %s"
                )
                params = (*_scope_values(scope), scope.agent_id, limit)
        with self._connection(write=True) as connection:
            self._lock(connection, "outbox", "claim")
            rows = connection.execute(
                f"""SELECT j.job_id, j.agent_id, t.tenant_id, t.user_id, t.project_id, t.task_id, t.session_id
                   FROM consolidation_jobs j JOIN turns t ON j.source_turn_seq = t.turn_seq
                   WHERE j.status = 'pending' {scope_sql} ORDER BY j.source_turn_seq LIMIT %s""",
                params,
            ).fetchall()
            if not rows:
                return []
            columns = (
                ("tenant_id", "user_id", "project_id", "task_id", "agent_id")
                if cross_session else (*_SCOPE_COLUMNS, "agent_id")
            )
            scope_key = tuple(rows[0][column] for column in columns)
            matching = list(takewhile(lambda row: tuple(row[column] for column in columns) == scope_key, rows))
            if len(matching) < min_size:
                return []
            jobs = []
            for row in matching:
                claimed = connection.execute(
                    """UPDATE consolidation_jobs SET status = 'running', attempts = attempts + 1
                       WHERE job_id = %s RETURNING *""",
                    (row["job_id"],),
                ).fetchone()
                jobs.append(self._load_job(connection, claimed))
            return jobs

    def job_counts(self) -> dict[str, int]:
        counts = dict.fromkeys(_JOB_STATUSES, 0)
        with self._connection() as connection:
            counts.update({row["status"]: row["count"] for row in connection.execute(
                "SELECT status, COUNT(*) AS count FROM consolidation_jobs GROUP BY status"
            )})
        return counts

    def job_usage(self) -> TokenUsage:
        with self._connection() as connection:
            totals = connection.execute(
                "SELECT COALESCE(SUM(prompt_tokens), 0) AS prompt, COALESCE(SUM(output_tokens), 0) AS output FROM consolidation_jobs"
            ).fetchone()
        return TokenUsage(prompt_tokens=totals["prompt"], output_tokens=totals["output"])

    def record_job_usage(self, job_id: str, attempt: int, usage: TokenUsage) -> bool:
        with self._connection(write=True) as connection:
            count = connection.execute(
                """UPDATE consolidation_jobs
                   SET prompt_tokens = prompt_tokens + %s, output_tokens = output_tokens + %s,
                       extraction_usage_attempt = %s
                   WHERE job_id = %s AND status = 'running' AND attempts = %s AND extraction_usage_attempt < %s""",
                (usage.prompt_tokens, usage.output_tokens, attempt, job_id, attempt, attempt),
            ).rowcount
        return count == 1

    def fail_job(
        self, job_id: str, attempt: int, reason: str, max_attempts: int, usage: TokenUsage,
    ) -> str | None:
        with self._connection(write=True) as connection:
            row = connection.execute(
                """UPDATE consolidation_jobs
                   SET status = CASE WHEN attempts < %s THEN 'pending' ELSE 'failed' END,
                       last_error = %s, prompt_tokens = prompt_tokens + %s, output_tokens = output_tokens + %s
                   WHERE job_id = %s AND status = 'running' AND attempts = %s RETURNING status""",
                (max_attempts, reason[:1000], usage.prompt_tokens, usage.output_tokens, job_id, attempt),
            ).fetchone()
        return row["status"] if row else None

    def apply_job(
        self, job_id: str, attempt: int, decisions: Sequence[ConsolidationDecision], usage: TokenUsage,
    ) -> list[MemoryWriteResult]:
        with self._connection(write=True) as connection:
            row = connection.execute(
                "SELECT * FROM consolidation_jobs WHERE job_id = %s AND status = 'running' AND attempts = %s FOR UPDATE",
                (job_id, attempt),
            ).fetchone()
            if row is None:
                return []
            job = self._load_job(connection, row)
            source = job.source_turn
            scope = Scope(
                **{column: getattr(source, column) for column in _SCOPE_COLUMNS},
                agent_id=job.agent_id,
            )
            for key in sorted({_scope_key(scope, decision.visibility) for decision in decisions}):
                self._lock(connection, "memory", key)
            results = []
            batch_blocks = {}
            for decision in decisions:
                if decision.action in {"ADD", "UPDATE", "MERGE"} and not decision.content:
                    raise ValueError("Memory writes require content")
                value = {"value": decision.value} if "value" in decision.model_fields_set else {}
                change = MemoryWrite(
                    expected_version=decision.expected_version,
                    source_turn_id=source.turn_id,
                    source_turn_seq=source.turn_seq,
                    slot_key=decision.slot_key,
                    content=decision.content or "(consolidation)",
                    visibility=decision.visibility,
                    memory_type=decision.memory_type,
                    **value,
                )
                self._validate_write(change)
                results.append(self._persist_change(
                    connection, scope, change, "sleep_worker", decision, batch_blocks,
                ))
            connection.execute(
                """UPDATE consolidation_jobs SET status = 'done', last_error = NULL,
                       prompt_tokens = prompt_tokens + %s, output_tokens = output_tokens + %s
                   WHERE job_id = %s AND status = 'running' AND attempts = %s""",
                (usage.prompt_tokens, usage.output_tokens, job_id, attempt),
            )
            return results


class PgVectorStore:
    """A rebuildable vector index in the authority's PostgreSQL schema."""

    def __init__(self, repository: PostgresRepository, dimension: int = 0):
        self.repository = repository
        self._hnsw_dim = _index_dimension(dimension, optional=True) or repository.pgvector_dim

    def close(self) -> None:
        """The authority owns the pool shared by all derived indexes."""

    def ensure_hnsw_indexes(self, connection: Connection[Row], dim: int) -> None:
        dim = _index_dimension(dim)
        self.repository._lock(connection, "vector", "hnsw")
        for table in _VECTOR_TABLES:
            connection.execute(
                f"""CREATE INDEX IF NOT EXISTS {table}_hnsw_d{dim} ON {table}
                    USING hnsw ((embedding::vector({dim})) vector_cosine_ops)
                    WHERE vector_dims(embedding) = {dim}"""
            )

    def _prepare_rebuild(self, connection, dimension):
        if dimension is None:
            return
        if type(dimension) is not int or dimension < 1:
            raise ValueError("The embedding dimension must be a positive integer")
        if self._hnsw_dim and dimension <= 2000:
            self.ensure_hnsw_indexes(connection, dimension)

    def _indexed(self, connection, table, dim):
        if not 1 <= dim <= 2000:
            return False
        if dim == self._hnsw_dim:
            return True
        # A different process may already have rebuilt this dimension.
        return bool(connection.execute(
            """SELECT 1 FROM pg_catalog.pg_index i
               WHERE i.indexrelid = pg_catalog.to_regclass(%s)
                 AND i.indrelid = pg_catalog.to_regclass(%s) AND i.indisvalid""",
            (f'"{self.repository.schema}".{table}_hnsw_d{dim}', f'"{self.repository.schema}".{table}'),
        ).fetchone())

    def _nearest(self, vector, limit, table, columns, join, where, params, tie_break):
        embedding = self._embedding(vector)
        dim = len(vector)
        with self.repository._connection() as connection:
            if self._indexed(connection, table, dim):
                dim = _index_dimension(dim)
                if self.repository._has_hnsw_iterative_scan:
                    connection.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
                distance = f"(v.embedding::vector({dim})) <=> %s::vector({dim})"
                return connection.execute(
                    f"""SELECT {columns}, {distance} AS distance
                        FROM {table} v JOIN {join}
                        WHERE {where} AND vector_dims(v.embedding) = {dim}
                        ORDER BY {distance} LIMIT %s""",
                    (embedding, *params, embedding, limit),
                ).fetchall()
            return connection.execute(
                f"""SELECT {columns}, CASE WHEN vector_dims(v.embedding) = %s
                        THEN v.embedding <=> %s::vector END AS distance
                    FROM {table} v JOIN {join} WHERE {where}
                    ORDER BY distance NULLS LAST, {tie_break} LIMIT %s""",
                (dim, embedding, *params, limit),
            ).fetchall()

    @staticmethod
    def _embedding(vector: Sequence[float], dimension: int | None = None) -> str:
        if not vector or (dimension is not None and len(vector) != dimension):
            raise ValueError("Expected a nonempty vector of the requested dimension")
        if any(not math.isfinite(value) for value in vector):
            raise ValueError("Vector values must be finite")
        return json.dumps(vector, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def _upsert(connection: Connection[Row], memory: Memory, embedding: str) -> None:
        connection.execute(
            """INSERT INTO memory_vectors (memory_id, version, embedding)
               VALUES (%s, %s, %s::vector)
               ON CONFLICT(memory_id) DO UPDATE SET version = excluded.version, embedding = excluded.embedding""",
            (memory.memory_id, memory.version, embedding),
        )

    def write_observation(self, db, memories, scene, embeddings):
        if memories:
            self.repository._lock(db, "vector", "rebuild")
            for memory in memories:
                self._upsert(db, memory, self._embedding(embeddings[memory.content]))
        if scene:
            self.repository._lock(db, "scene-vector", "rebuild")
            rows = self._scene_embeddings([(scene, embeddings[scene.content])], None)
            self._write_scene_embeddings(db, rows)

    def upsert(self, memory: Memory, vector: list[float]) -> None:
        embedding = self._embedding(vector)
        with self.repository._connection(write=True) as connection:
            self.repository._lock(connection, "vector", "rebuild")
            self._upsert(connection, memory, embedding)

    def search(self, scope: Scope, vector: list[float], limit: int) -> list[VectorHit]:
        if limit < 1 or not any(vector):
            return []
        rows = self._nearest(
            vector, limit, "memory_vectors", "v.memory_id, v.version",
            "memories m ON m.memory_id = v.memory_id", _VISIBILITY + " AND NOT m.is_tombstone",
            _scope_values(scope), "v.memory_id",
        )
        return [
            VectorHit(memory_id=row["memory_id"], version=row["version"], score=1 - row["distance"])
            for row in rows if row["distance"] is not None and math.isfinite(row["distance"])
        ]

    def rebuild(self, entries: Iterable[tuple[Memory, list[float]]], dimension: int | None) -> int:
        count = 0
        with self.repository._connection(write=True) as connection:
            self._prepare_rebuild(connection, dimension)
            self.repository._lock(connection, "vector", "rebuild")
            connection.execute("DELETE FROM memory_vectors")
            for memory, vector in entries:
                if dimension is None:
                    dimension = len(vector)
                self._upsert(connection, memory, self._embedding(vector, dimension))
                count += 1
        return count

    def upsert_turn(self, turn: Turn, vector: list[float]) -> None:
        self.upsert_turns([(turn, vector)])

    def upsert_turns(self, entries: Iterable[tuple[Turn, list[float]]]) -> int:
        rows = self._turn_embeddings(entries, None)
        if not rows:
            return 0
        with self.repository._connection(write=True) as connection:
            self.repository._lock(connection, "turn-vector", "rebuild")
            self._write_turn_embeddings(connection, rows)
        return len(rows)

    def search_turns(self, scope: Scope, vector: list[float], limit: int) -> list[TurnVectorHit]:
        if limit < 1 or not any(vector):
            return []
        rows = self._nearest(
            vector, limit, "turn_vectors", "t.turn_id",
            "turns t ON t.turn_id = v.turn_id", _TURN_SCOPE_MATCH,
            _scope_values(scope)[:4], "t.turn_seq DESC",
        )
        return [
            TurnVectorHit(turn_id=row["turn_id"], score=1 - row["distance"])
            for row in rows if row["distance"] is not None and math.isfinite(row["distance"])
        ]

    def rebuild_turns(self, entries: Iterable[tuple[Turn, list[float]]], dimension: int | None) -> int:
        rows = self._turn_embeddings(entries, dimension)
        with self.repository._connection(write=True) as connection:
            self._prepare_rebuild(connection, dimension)
            self.repository._lock(connection, "turn-vector", "rebuild")
            connection.execute("DELETE FROM turn_vectors")
            self._write_turn_embeddings(connection, rows)
        return len(rows)

    def has_turn_vectors(self, scope: Scope | None = None) -> bool:
        relation = "turn_vectors"
        parameters = ()
        if scope is not None:
            relation = f"turn_vectors v JOIN turns t ON t.turn_id = v.turn_id WHERE {_TURN_SCOPE_MATCH}"
            parameters = _scope_values(scope)[:4]
        with self.repository._connection() as connection:
            return connection.execute(f"SELECT EXISTS (SELECT 1 FROM {relation}) AS found", parameters).fetchone()["found"]

    def get_turn_vectors(self, scope: Scope, turn_ids: Sequence[str]) -> dict[str, list[float]]:
        if not turn_ids:
            return {}
        with self.repository._connection() as connection:
            rows = connection.execute(
                f"""SELECT v.turn_id, v.embedding::text AS embedding FROM turn_vectors v
                    JOIN turns t ON t.turn_id = v.turn_id
                    WHERE {_TURN_SCOPE_MATCH} AND v.turn_id = ANY(%s::text[])""",
                (*_scope_values(scope)[:4], list(turn_ids)),
            ).fetchall()
        return {row["turn_id"]: json.loads(row["embedding"]) for row in rows}

    def _turn_embeddings(
        self, entries: Iterable[tuple[Turn, list[float]]], dimension: int | None,
    ) -> list[tuple[str, str]]:
        if dimension is not None and dimension < 1:
            raise ValueError("The embedding dimension must be positive")
        rows = []
        for turn, vector in entries:
            if dimension is None:
                dimension = len(vector)
            rows.append((turn.turn_id, self._embedding(vector, dimension)))
        return rows

    @staticmethod
    def _write_turn_embeddings(connection: Connection[Row], rows: list[tuple[str, str]]) -> None:
        if rows:
            with connection.cursor() as cursor:
                cursor.executemany(
                    """INSERT INTO turn_vectors (turn_id, embedding) VALUES (%s, %s::vector)
                       ON CONFLICT(turn_id) DO UPDATE SET embedding = excluded.embedding""",
                    rows,
                )

    def upsert_episodes(self, entries: Iterable[tuple[Episode, list[float]]]) -> int:
        rows = self._episode_embeddings(entries, None)
        if not rows:
            return 0
        with self.repository._connection(write=True) as connection:
            self.repository._lock(connection, "episode-vector", "rebuild")
            return self._write_episode_embeddings(connection, rows)

    def search_episodes(self, scope: Scope, vector: list[float], limit: int) -> list[EpisodeVectorHit]:
        if limit < 1 or not any(vector):
            return []
        rows = self._nearest(
            vector, limit, "episode_vectors", "e.episode_id",
            "episodes e ON e.episode_id = v.episode_id", _EPISODE_SCOPE_MATCH,
            _scope_values(scope)[:4], "e.end_turn_seq DESC, e.episode_id",
        )
        return [
            EpisodeVectorHit(episode_id=row["episode_id"], score=1 - row["distance"])
            for row in rows if row["distance"] is not None and math.isfinite(row["distance"])
        ]

    def rebuild_episodes(self, entries: Iterable[tuple[Episode, list[float]]], dimension: int | None) -> int:
        rows = self._episode_embeddings(entries, dimension)
        with self.repository._connection(write=True) as connection:
            self._prepare_rebuild(connection, dimension)
            self.repository._lock(connection, "episode-vector", "rebuild")
            connection.execute("DELETE FROM episode_vectors")
            return self._write_episode_embeddings(connection, rows)

    def has_episode_vectors(self, scope: Scope | None = None) -> bool:
        relation = "episode_vectors"
        parameters = ()
        if scope is not None:
            relation = f"episode_vectors v JOIN episodes e ON e.episode_id = v.episode_id WHERE {_EPISODE_SCOPE_MATCH}"
            parameters = _scope_values(scope)[:4]
        with self.repository._connection() as connection:
            return connection.execute(f"SELECT EXISTS (SELECT 1 FROM {relation}) AS found", parameters).fetchone()["found"]

    def get_episode_vectors(self, scope: Scope, episode_ids: Sequence[str]) -> dict[str, list[float]]:
        if not episode_ids:
            return {}
        with self.repository._connection() as connection:
            rows = connection.execute(
                f"""SELECT v.episode_id, v.embedding::text AS embedding FROM episode_vectors v
                    JOIN episodes e ON e.episode_id = v.episode_id
                    WHERE {_EPISODE_SCOPE_MATCH} AND v.episode_id = ANY(%s::text[])""",
                (*_scope_values(scope)[:4], list(episode_ids)),
            ).fetchall()
        return {row["episode_id"]: json.loads(row["embedding"]) for row in rows}

    def delete_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> None:
        if not episode_ids:
            return
        with self.repository._connection(write=True) as connection:
            self.repository._lock(connection, "episode-vector", "rebuild")
            connection.execute(
                f"""DELETE FROM episode_vectors v USING episodes e WHERE e.episode_id = v.episode_id
                    AND {_EPISODE_SCOPE_MATCH} AND v.episode_id = ANY(%s::text[])""",
                (*_scope_values(scope)[:4], list(episode_ids)),
            )

    def _episode_embeddings(
        self, entries: Iterable[tuple[Episode, list[float]]], dimension: int | None,
    ) -> list[tuple]:
        if dimension is not None and dimension < 1:
            raise ValueError("The embedding dimension must be positive")
        rows = []
        for episode, vector in entries:
            if dimension is None:
                dimension = len(vector)
            rows.append((self._embedding(vector, dimension), episode.episode_id, *_scope_values(episode)))
        return rows

    @staticmethod
    def _write_episode_embeddings(connection: Connection[Row], rows: list[tuple]) -> int:
        if not rows:
            return 0
        with connection.cursor() as cursor:
            cursor.executemany(
                f"""INSERT INTO episode_vectors (episode_id, embedding)
                    SELECT e.episode_id, %s::vector FROM episodes e
                    WHERE e.episode_id = %s AND {_EPISODE_SCOPE_MATCH} AND e.session_id = %s
                    FOR KEY SHARE
                    ON CONFLICT(episode_id) DO UPDATE SET embedding = excluded.embedding""",
                rows,
            )
            return cursor.rowcount

    def upsert_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]]) -> int:
        rows = self._scene_embeddings(entries, None)
        if not rows:
            return 0
        with self.repository._connection(write=True) as connection:
            self.repository._lock(connection, "scene-vector", "rebuild")
            return self._write_scene_embeddings(connection, rows)

    def search_scenes(self, scope: Scope, vector: list[float], limit: int) -> list[SceneVectorHit]:
        if limit < 1 or not any(vector):
            return []
        rows = self._nearest(
            vector, limit, "session_scene_vectors", "s.scene_id",
            "session_scenes s ON s.scene_id = v.scene_id", _SCENE_SCOPE_MATCH + " AND NOT s.dirty",
            _scope_values(scope)[:4], "s.end_turn_seq DESC, s.scene_id",
        )
        return [
            SceneVectorHit(scene_id=row["scene_id"], score=1 - row["distance"])
            for row in rows if row["distance"] is not None and math.isfinite(row["distance"])
        ]

    def rebuild_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]], dimension: int | None) -> int:
        rows = self._scene_embeddings(entries, dimension)
        with self.repository._connection(write=True) as connection:
            self._prepare_rebuild(connection, dimension)
            self.repository._lock(connection, "scene-vector", "rebuild")
            connection.execute("DELETE FROM session_scene_vectors")
            return self._write_scene_embeddings(connection, rows)

    def has_scene_vectors(self, scope: Scope | None = None) -> bool:
        relation = "session_scene_vectors"
        parameters = ()
        if scope is not None:
            relation = f"session_scene_vectors v JOIN session_scenes s ON s.scene_id = v.scene_id WHERE {_SCENE_SCOPE_MATCH}"
            parameters = _scope_values(scope)[:4]
        with self.repository._connection() as connection:
            return connection.execute(f"SELECT EXISTS (SELECT 1 FROM {relation}) AS found", parameters).fetchone()["found"]

    def get_scene_vectors(self, scope: Scope, scene_ids: Sequence[str]) -> dict[str, list[float]]:
        if not scene_ids:
            return {}
        with self.repository._connection() as connection:
            rows = connection.execute(
                f"""SELECT v.scene_id, v.embedding::text AS embedding FROM session_scene_vectors v
                    JOIN session_scenes s ON s.scene_id = v.scene_id
                    WHERE {_SCENE_SCOPE_MATCH} AND v.scene_id = ANY(%s::text[])""",
                (*_scope_values(scope)[:4], list(scene_ids)),
            ).fetchall()
        return {row["scene_id"]: json.loads(row["embedding"]) for row in rows}

    def delete_scenes(self, scope: Scope, scene_ids: Sequence[str]) -> None:
        if not scene_ids:
            return
        with self.repository._connection(write=True) as connection:
            self.repository._lock(connection, "scene-vector", "rebuild")
            connection.execute(
                f"""DELETE FROM session_scene_vectors v USING session_scenes s WHERE s.scene_id = v.scene_id
                    AND {_SCENE_SCOPE_MATCH} AND v.scene_id = ANY(%s::text[])""",
                (*_scope_values(scope)[:4], list(scene_ids)),
            )

    def _scene_embeddings(
        self, entries: Iterable[tuple[SessionScene, list[float]]], dimension: int | None,
    ) -> list[tuple]:
        if dimension is not None and dimension < 1:
            raise ValueError("The embedding dimension must be positive")
        rows = []
        for scene, vector in entries:
            if dimension is None:
                dimension = len(vector)
            rows.append((self._embedding(vector, dimension), scene.scene_id, *_scope_values(scene)))
        return rows

    @staticmethod
    def _write_scene_embeddings(connection: Connection[Row], rows: list[tuple]) -> int:
        if not rows:
            return 0
        with connection.cursor() as cursor:
            cursor.executemany(
                f"""INSERT INTO session_scene_vectors (scene_id, embedding)
                    SELECT s.scene_id, %s::vector FROM session_scenes s
                    WHERE s.scene_id = %s AND {_SCENE_SCOPE_MATCH} AND s.session_id = %s
                    FOR KEY SHARE
                    ON CONFLICT(scene_id) DO UPDATE SET embedding = excluded.embedding""",
                rows,
            )
            return cursor.rowcount
