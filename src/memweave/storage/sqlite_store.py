"""Authoritative SQLite storage and the synchronous FTS5 mirror."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import takewhile
from operator import itemgetter
from pathlib import Path
from threading import Condition, local
from time import perf_counter, sleep
from uuid import uuid4
from weakref import finalize

from pydantic import JsonValue

from memweave.storage.observer import ObserverStorage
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
    GraphEdgeProjection,
    Memory,
    EventDetails,
    MemoryDraft,
    MemoryGuard,
    MemoryWrite,
    Scope,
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
)
from memweave.storage.base import (
    REJECTED_EVENT,
    SEEDED_ENTITY_NEIGHBOR_LIMIT, TURN_WHITESPACE, InvalidSourceTurn, MemoryProjection, MemoryWriteResult, ProjectedTargets,
    TurnProjection, VisibleTargets, inherited_temporal_rows, job_profile_id, new_job_id, rank_temporal_rows, temporal_span_rows,
    memory_columns, unique_entity_mentions, validate_episode_sources, validate_snapshot,
)
from memweave.storage.lexical import english_words, index_terms, match_expression, merge_lexical_hits, stem_expression


_SCOPE_COLUMNS = ("tenant_id", "user_id", "project_id", "task_id", "session_id")
_MEMORY_SCOPE_COLUMNS = (*_SCOPE_COLUMNS, "agent_id")
_SCOPE_MATCH = "tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ? AND session_id = ?"
_TURN_SCOPE_MATCH = "t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? AND t.task_id = ?"
_EPISODE_SCOPE_MATCH = "e.tenant_id = ? AND e.user_id = ? AND e.project_id = ? AND e.task_id = ?"
_EPISODE_COLUMNS = """e.*, (SELECT json_group_array(turn_id) FROM (
    SELECT turn_id FROM episode_turns WHERE episode_id = e.episode_id ORDER BY turn_seq
)) AS turn_ids"""
_TASK_MEMORY_SOURCE = """memories m JOIN turns t
    ON t.turn_id = m.source_turn_id AND t.turn_seq = m.source_turn_seq
    AND t.tenant_id = m.scope_tenant_id AND t.user_id = m.scope_user_id
    AND t.project_id = m.scope_project_id AND t.task_id = m.scope_task_id
"""
_VISIBILITY = """
    m.scope_tenant_id = ? AND m.scope_user_id = ? AND (
        m.visibility = 'user' OR (
            m.scope_project_id = ? AND m.scope_task_id = ? AND (
                m.visibility = 'task' OR (m.visibility = 'session' AND m.scope_session_id = ?)
            )
        )
    )
"""
_CORE_TYPES = {"task_state": "task_state", "preference": "user_profile"}
_JOB_STATUSES = ("pending", "running", "done", "failed")
_SCHEMA_VERSION = 9
_INDEX_TURN = "INSERT INTO turns_fts (rowid, turn_id, lexemes, identifiers) VALUES (?, ?, ?, ?)"
_INDEX_STEMS = "INSERT INTO turns_stem_fts (rowid, words) VALUES (?, ?)"


@dataclass(frozen=True)
class _WriteState:
    latest: sqlite3.Row | None
    block: sqlite3.Row | None
    expected_version: int
    watermark: int

    @property
    def active(self) -> sqlite3.Row | None:
        if self.latest is not None and self.latest["status"] == "active":
            return self.latest
        return None


def _scope_values(scope: Scope) -> tuple[str, ...]:
    return tuple(getattr(scope, column) for column in _SCOPE_COLUMNS)


def _scope_key(scope: Scope, visibility: str) -> str:
    parts = _scope_values(scope)
    size = {"user": 2, "task": 4, "session": 5}[visibility]
    return json.dumps(parts[:size], ensure_ascii=False, separators=(",", ":"))


def _timestamp(value: datetime | None = None) -> str:
    if value is None:
        value = datetime.now(UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("as_of must include a timezone")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _turn_filter(scope: Scope, before_seq: int | None, as_of: datetime | None) -> tuple[str, list]:
    conditions = [_TURN_SCOPE_MATCH]
    parameters = list(_scope_values(scope)[:4])
    if before_seq is not None:
        conditions.append("t.turn_seq < ?")
        parameters.append(before_seq)
    if as_of is not None:
        conditions.append("t.created_at <= ?")
        parameters.append(_timestamp(as_of))
    return " AND ".join(conditions), parameters


def _temporal_filter(
    scope: Scope, before_seq: int | None, as_of: datetime | None, *, anchor: bool = False,
) -> tuple[str, list]:
    conditions = ["s.tenant_id = ? AND s.user_id = ? AND s.project_id = ? AND s.task_id = ?"]
    parameters = list(_scope_values(scope)[:4])
    if before_seq is not None:
        conditions.append("s.source_turn_seq < ?")
        parameters.append(before_seq)
    memory_cutoff = ""
    if as_of is not None:
        stamp = _timestamp(as_of)
        conditions.append("""EXISTS (SELECT 1 FROM turns t
                                      WHERE t.turn_seq = s.source_turn_seq AND t.created_at <= ?)""")
        parameters.append(stamp)
        memory_cutoff = " AND m.valid_from <= ?"
    memory_visible = f"""EXISTS (
        SELECT 1 FROM memories m WHERE m.memory_id = s.target_id AND m.is_tombstone = 0
          AND (m.visibility != 'session' OR m.scope_session_id = ?){memory_cutoff}
    )"""
    conditions.append(f"CASE s.target_kind WHEN 'turn' THEN TRUE ELSE {memory_visible} END" if anchor else
                      f"(s.target_kind = 'turn' OR {memory_visible})")
    parameters.append(scope.session_id)
    if as_of is not None:
        parameters.append(stamp)
    return " AND ".join(conditions), parameters


def _rows_in_request_order(rows: list[sqlite3.Row], ids: Sequence[str], column: str) -> list[sqlite3.Row]:
    by_id = {row[column]: row for row in rows}
    return [by_id[key] for key in ids if key in by_id]


def _load_turn(row: sqlite3.Row) -> Turn:
    data = dict(row)
    if "source_turn_ids" in data:
        data["source_turn_ids"] = json.loads(data["source_turn_ids"])
    return Turn.model_validate(data)


def _load_episode(row: sqlite3.Row) -> Episode:
    return Episode.model_validate({**dict(row), "turn_ids": json.loads(row["turn_ids"])})


def _load_memory(row: sqlite3.Row) -> Memory:
    data = dict(row)
    del data["scope_key"]
    data.pop("is_tombstone", None)
    for column in _MEMORY_SCOPE_COLUMNS:
        data[column] = data.pop(f"scope_{column}")
    value_json = data.pop("value_json")
    data["value"] = json.loads(value_json) if value_json is not None else None
    return Memory.model_validate(data)


def _load_core(row: sqlite3.Row) -> CoreBlock:
    data = dict(row)
    data["content_json"] = json.loads(data["content_json"])
    return CoreBlock.model_validate(data)


def _load_audit(row: sqlite3.Row | dict) -> AuditLog:
    data = dict(row)
    data.pop("scope_key", None)
    return AuditLog.model_validate(data)


def _load_dossier(row: sqlite3.Row) -> EntityDossier:
    data = dict(row)
    data["summary_json"] = EntityDossierSummary.model_validate(json.loads(data["summary_json"]))
    data["source_memory_ids"] = json.loads(data["source_memory_ids"])
    data["source_turn_ids"] = json.loads(data["source_turn_ids"])
    data["dirty"] = bool(data["dirty"])
    return EntityDossier.model_validate(data)


def _load_scene(row: sqlite3.Row) -> SessionScene:
    data = dict(row)
    data.pop("scene_seq", None)
    data["summary_json"] = SessionSceneSummary.model_validate(json.loads(data["summary_json"]))
    data["source_turn_ids"] = json.loads(data["source_turn_ids"])
    data["dirty"] = bool(data["dirty"])
    return SessionScene.model_validate(data)


def _memory_filter(
    scope: Scope,
    query_mode: str,
    as_of: datetime | None,
    slot_key: str | None,
) -> tuple[str, list]:
    validate_snapshot(query_mode, as_of)
    conditions = [_VISIBILITY, "m.is_tombstone = 0"]
    parameters = list(_scope_values(scope))
    if query_mode == "current":
        conditions.append("m.status = 'active'")
    elif query_mode == "as_of":
        timestamp = _timestamp(as_of)
        conditions.extend(("m.valid_from <= ?", "(m.valid_to IS NULL OR ? < m.valid_to)"))
        parameters.extend((timestamp, timestamp))
    elif query_mode != "history":
        raise ValueError(f"Invalid query mode: {query_mode}")
    if slot_key is not None:
        conditions.append("m.slot_key = ?")
        parameters.append(slot_key)
    return " AND ".join(conditions), parameters


def _close_read_connections(lock: Condition, connections: dict[sqlite3.Connection, bool]) -> None:
    with lock:
        for connection in connections:
            connection.close()
        connections.clear()


class SQLiteRepository(ObserverStorage, ProvenanceStorage):
    _parameter = "?"
    _observer_ids_first = False
    _observer_key = staticmethod(_scope_key)
    _observer_memory = staticmethod(_load_memory)
    _observer_turn = staticmethod(_load_turn)
    _observer_scene = staticmethod(_load_scene)
    _observer_stamp = staticmethod(_timestamp)

    def _lock_observer(self, db, scope):
        # BEGIN IMMEDIATE already holds the write lock.
        pass

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._temporal_read = local()
        self._read_local = local()
        self._read_pool_lock = Condition()
        self._tracked_read_connections: dict[sqlite3.Connection, bool] = {}
        self._closing_read_pool = False
        finalize(self, _close_read_connections, self._read_pool_lock, self._tracked_read_connections)

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._dedicated_connection() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > _SCHEMA_VERSION:
                raise RuntimeError(f"Unsupported MemWeave database schema version: {version}")
            # Two cold starters can both hold a read lock while upgrading to WAL.
            deadline = perf_counter() + 10
            while True:
                try:
                    journal_mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                    break
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or perf_counter() >= deadline:
                        raise
                    sleep(0.02)
            if journal_mode.lower() != "wal":
                raise RuntimeError("MemWeave requires SQLite WAL mode")
            schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            connection.executescript(f"BEGIN IMMEDIATE;\n{schema}\nCOMMIT;")
        with self._connection(write=True) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version < 2:
                self._migrate_phase2(connection)
            if version < 3:
                self._migrate_phase3(connection)
            if version < 4:
                self._backfill_turns_fts(connection)
            if version < 5:
                self._upgrade_temporal_anchor_index(connection)
            if version < 6:
                self._upgrade_entity_edge_indexes(connection)
            if version < 7:
                self._upgrade_merge_audit(connection)
            if version < 8:
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(turns)")}
                if "source_turn_ids" not in columns:
                    connection.execute("ALTER TABLE turns ADD COLUMN source_turn_ids TEXT NOT NULL DEFAULT '[]'")
                connection.execute("PRAGMA user_version = 8")
            if version < 9:
                connection.execute("INSERT INTO turns_stem_fts(turns_stem_fts) VALUES ('delete-all')")
                rows = connection.execute("SELECT turn_seq, content FROM turns ORDER BY turn_seq")
                connection.executemany(_INDEX_STEMS, (
                    (row["turn_seq"], " ".join(english_words(row["content"]))) for row in rows
                ))
                connection.execute("PRAGMA user_version = 9")

    @staticmethod
    def _upgrade_merge_audit(connection: sqlite3.Connection) -> None:
        connection.execute("ALTER TABLE memory_audit_logs RENAME TO legacy_memory_audit_logs")
        connection.execute("""CREATE TABLE memory_audit_logs (
            audit_id TEXT PRIMARY KEY,
            action TEXT NOT NULL CHECK (action IN ('ADD', 'UPDATE', 'MERGE', 'DELETE', 'NOOP', 'REJECTED_STALE')),
            target_memory_id TEXT REFERENCES memories (memory_id),
            old_memory_id TEXT REFERENCES memories (memory_id),
            source_turn_id TEXT NOT NULL REFERENCES turns (turn_id),
            source_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
            reason TEXT NOT NULL, created_at TEXT NOT NULL, scope_key TEXT NOT NULL,
            slot_key TEXT, memory_type TEXT NOT NULL, visibility TEXT, created_by TEXT, confidence REAL
        )""")
        columns = ("rowid, audit_id, action, target_memory_id, old_memory_id, source_turn_id, source_turn_seq, "
                   "reason, created_at, scope_key, slot_key, memory_type, visibility, created_by, confidence")
        connection.execute(f"INSERT INTO memory_audit_logs ({columns}) SELECT {columns} FROM legacy_memory_audit_logs")
        connection.execute("DROP TABLE legacy_memory_audit_logs")
        connection.execute("CREATE INDEX memory_audits_scope ON memory_audit_logs (scope_key, memory_type, slot_key, created_at)")
        connection.execute("CREATE INDEX memory_audits_source_turn ON memory_audit_logs (source_turn_id)")
        connection.execute("PRAGMA user_version = 7")

    @staticmethod
    def _migrate_phase2(connection: sqlite3.Connection) -> None:
        connection.execute(
            "ALTER TABLE memories ADD COLUMN is_tombstone INTEGER NOT NULL DEFAULT 0 "
            "CHECK (is_tombstone IN (0, 1))"
        )
        connection.execute("ALTER TABLE memory_audit_logs ADD COLUMN visibility TEXT")
        connection.execute("ALTER TABLE memory_audit_logs ADD COLUMN created_by TEXT")
        connection.execute("ALTER TABLE memory_audit_logs ADD COLUMN confidence REAL")
        connection.execute(
            """UPDATE memory_audit_logs AS a
               SET visibility = CASE json_array_length(a.scope_key)
                   WHEN 2 THEN 'user' WHEN 4 THEN 'task' WHEN 5 THEN 'session' END,
                   created_by = (
                       SELECT m.created_by FROM memories m
                       WHERE m.memory_id = a.target_memory_id AND a.action IN ('ADD', 'UPDATE')
                   )
               WHERE a.visibility IS NULL"""
        )
        connection.execute(
            "ALTER TABLE consolidation_jobs ADD COLUMN agent_id TEXT NOT NULL DEFAULT 'context_manager'"
        )
        connection.execute("ALTER TABLE consolidation_jobs ADD COLUMN last_error TEXT")
        for column in ("prompt_tokens", "output_tokens"):
            connection.execute(f"ALTER TABLE consolidation_jobs ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS consolidation_jobs_status_seq "
            "ON consolidation_jobs (status, source_turn_seq)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS memory_audits_source_turn ON memory_audit_logs (source_turn_id)"
        )
        connection.execute("PRAGMA user_version = 2")

    @staticmethod
    def _migrate_phase3(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS session_summaries (
                scope_key TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                version INTEGER NOT NULL CHECK (version > 0),
                covered_until_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
                summary_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL CHECK (prompt_tokens >= 0),
                output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS compaction_usage (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                prompt_tokens INTEGER NOT NULL CHECK (prompt_tokens >= 0),
                output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS tool_results (
                result_id TEXT PRIMARY KEY,
                source_turn_id TEXT NOT NULL REFERENCES turns (turn_id),
                tool_name TEXT NOT NULL,
                content TEXT NOT NULL,
                token_count INTEGER NOT NULL CHECK (token_count >= 0),
                created_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS tool_results_source_turn ON tool_results (source_turn_id)"
        )
        for operation in ("UPDATE", "DELETE"):
            connection.execute(
                f"""CREATE TRIGGER IF NOT EXISTS tool_results_no_{operation.lower()}
                    BEFORE {operation} ON tool_results
                    BEGIN SELECT RAISE(ABORT, 'Archived tool results are append-only'); END"""
            )
        connection.execute(
            "ALTER TABLE consolidation_jobs ADD COLUMN extraction_usage_attempt INTEGER NOT NULL DEFAULT 0"
        )
        connection.execute("PRAGMA user_version = 3")

    @staticmethod
    def _backfill_turns_fts(connection: sqlite3.Connection) -> None:
        rows = connection.execute("SELECT turn_seq, turn_id, content FROM turns ORDER BY turn_seq")
        connection.execute("DELETE FROM turns_fts")
        connection.executemany(_INDEX_TURN, (
            (row["turn_seq"], row["turn_id"], *index_terms(row["content"])) for row in rows
        ))
        connection.execute("PRAGMA user_version = 4")

    @staticmethod
    def _upgrade_temporal_anchor_index(connection: sqlite3.Connection) -> None:
        columns = [row["name"] for row in connection.execute("PRAGMA index_info(temporal_spans_recorded_anchor)")]
        if columns[-2:] != ["target_kind", "target_id"]:
            connection.execute("DROP INDEX IF EXISTS temporal_spans_recorded_anchor")
            connection.execute("""CREATE INDEX temporal_spans_recorded_anchor
                ON temporal_spans (tenant_id, user_id, project_id, task_id, span_kind, source_turn_seq DESC,
                                   start_ms DESC, target_kind, target_id)""")
        connection.execute("PRAGMA user_version = 5")

    @staticmethod
    def _upgrade_entity_edge_indexes(connection: sqlite3.Connection) -> None:
        for name, columns in (
            ("entity_edges_ordered_horizon", "entity_id, source_turn_seq, target_kind, target_id, relation, weight"),
            ("entity_edges_target", "target_kind, target_id, entity_id, source_turn_seq, relation, weight"),
        ):
            indexed = [row["name"] for row in connection.execute(f"PRAGMA index_info({name})")]
            if indexed != columns.split(", "):
                connection.execute(f"DROP INDEX IF EXISTS {name}")
                connection.execute(f"CREATE INDEX {name} ON entity_edges ({columns})")
        connection.execute("PRAGMA user_version = 6")

    def close(self) -> None:
        """Drain outstanding readers and release every cached SQLite handle."""
        with self._read_pool_lock:
            if getattr(self._read_local, "borrowed", False):
                raise RuntimeError("Cannot close SQLite storage from inside one of its reads")
            self._read_pool_lock.wait_for(lambda: not self._closing_read_pool)
            self._closing_read_pool = True
            try:
                self._read_pool_lock.wait_for(lambda: not any(self._tracked_read_connections.values()))
                _close_read_connections(self._read_pool_lock, self._tracked_read_connections)
                self._read_local = local()
            finally:
                self._closing_read_pool = False
                self._read_pool_lock.notify_all()

    @contextmanager
    def _dedicated_connection(self, *, write: bool = False, query_only: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            if query_only:
                self._configure_read_connection(connection)
            if write:
                connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _configure_read_connection(connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA temp_store = MEMORY")

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write or self.path == Path(":memory:"):
            with self._dedicated_connection(write=write) as connection:
                yield connection
            return
        if getattr(self._read_local, "borrowed", False):
            # An independent nested read must leave the outer transaction and row factory intact.
            with self._dedicated_connection(query_only=True) as connection:
                yield connection
            return
        with self._read_pool_lock:
            self._read_pool_lock.wait_for(lambda: not self._closing_read_pool)
            connection = getattr(self._read_local, "connection", None)
            if connection is None:
                # Reads use this handle only in their owning thread. Shutdown may run on another thread.
                connection = sqlite3.connect(self.path, isolation_level=None, timeout=10, check_same_thread=False)
                try:
                    connection.row_factory = sqlite3.Row
                    connection.execute("PRAGMA foreign_keys = ON")
                    self._configure_read_connection(connection)
                except BaseException:
                    connection.close()
                    raise
                self._read_local.connection = connection
            self._tracked_read_connections[connection] = True
            self._read_local.borrowed = True
        try:
            yield connection
        finally:
            try:
                if connection.in_transaction:
                    connection.rollback()
                connection.row_factory = sqlite3.Row
                connection.set_trace_callback(None)
            finally:
                with self._read_pool_lock:
                    self._tracked_read_connections[connection] = False
                    self._read_local.borrowed = False
                    if self._closing_read_pool:
                        self._read_pool_lock.notify_all()

    @staticmethod
    def _insert_turn(
        connection: sqlite3.Connection,
        scope: Scope,
        role: str,
        content: str,
        token_count: int,
        timestamp: str,
        source_turn_ids: Sequence[str] = (),
    ) -> Turn:
        turn_id = str(uuid4())
        cursor = connection.execute(
            """INSERT INTO turns (
                turn_id, tenant_id, user_id, project_id, task_id, session_id,
                role, content, token_count, created_at, source_turn_ids
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (turn_id, *_scope_values(scope), role, content, token_count, timestamp, json.dumps(list(source_turn_ids))),
        )
        connection.execute(_INDEX_TURN, (cursor.lastrowid, turn_id, *index_terms(content)))
        connection.execute(_INDEX_STEMS, (cursor.lastrowid, " ".join(english_words(content))))
        return Turn(
            turn_id=turn_id,
            turn_seq=cursor.lastrowid,
            **{column: getattr(scope, column) for column in _SCOPE_COLUMNS},
            role=role,
            content=content,
            token_count=token_count,
            created_at=timestamp,
            source_turn_ids=list(source_turn_ids),
        )

    def append_user_turn(self, scope: Scope, content: str, token_count: int) -> Turn:
        with self._connection(write=True) as connection:
            return self._insert_turn(connection, scope, "user", content, token_count, _timestamp())

    def ingest_agent_event(
        self, scope: Scope, draft: MemoryDraft, token_count: int,
        *, details: EventDetails | None = None, index_source: Callable[[sqlite3.Connection, Turn, Memory], None] | None = None,
    ) -> tuple[Turn, MemoryWriteResult]:
        with self._connection(write=True) as connection:
            if replay := self._replay_event(connection, scope, details):
                return replay
            turn = self._insert_turn(connection, scope, "user", draft.content, token_count, _timestamp())
            change = draft.bind(turn)
            self._validate_write(change)
            result = self._persist_change(connection, scope, change, "explicit_tool")
            self._record_event(connection, scope, details, turn, result)
            if index_source and result.memory and result.audit.action in {"ADD", "UPDATE"}:
                index_source(connection, turn, result.memory)
            return turn, result

    def finish_turn(
        self, scope: Scope, source_turn: Turn, content: str, token_count: int, *, enqueue: bool = True,
        profile_id: str | None = None, source_turn_ids: Sequence[str] = (),
    ) -> Turn:
        with self._connection(write=True) as connection:
            self._verify_session_user_turn(connection, scope, source_turn)
            existing = connection.execute(
                """SELECT t.* FROM consolidation_jobs j JOIN turns t ON t.turn_id = j.turn_id
                   WHERE j.source_turn_seq = ?""",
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
                ) VALUES (?, ?, ?, ?, 0, ?, ?)""",
                (new_job_id(profile_id if enqueue else None), assistant.turn_id, source_turn.turn_seq,
                 "pending" if enqueue else "done", timestamp, scope.agent_id),
            )
            return assistant

    @staticmethod
    def _verify_session_user_turn(connection: sqlite3.Connection, scope: Scope, source: Turn) -> None:
        row = connection.execute(
            f"""SELECT turn_seq FROM turns WHERE turn_id = ? AND role = 'user' AND {_SCOPE_MATCH}""",
            (source.turn_id, *_scope_values(scope)),
        ).fetchone()
        if row is None or row["turn_seq"] != source.turn_seq:
            raise InvalidSourceTurn("The source user turn and sequence do not match this session")

    def recent_turns(self, scope: Scope, limit: int, before_seq: int | None = None) -> list[Turn]:
        before = " AND turn_seq < ?" if before_seq is not None else ""
        parameters = (*_scope_values(scope), before_seq, limit) if before else (*_scope_values(scope), limit)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.* FROM turns t WHERE {_SCOPE_MATCH}{before}
                    AND NOT ({REJECTED_EVENT}) ORDER BY turn_seq DESC LIMIT ?""",
                parameters,
            ).fetchall()
        return [_load_turn(row) for row in reversed(rows)]

    def search_turns_fts(
        self, scope: Scope, query: str, limit: int = 10, *, exclude_turn_seq: int | None = None,
        query_mode: str = "current", as_of: datetime | None = None,
    ) -> list[Turn]:
        validate_snapshot(query_mode, as_of)
        expression = match_expression(query)
        if not expression or limit <= 0:
            return []
        exclusion = " AND t.turn_seq != ?" if exclude_turn_seq is not None else ""
        parameters = (exclude_turn_seq,) if exclusion else ()
        if query_mode == "current":
            # Filter before LIMIT so rejected attempts cannot crowd out a winner.
            exclusion += f" AND NOT ({REJECTED_EVENT})"
        if as_of is not None:
            exclusion += " AND t.created_at <= ?"
            parameters += (_timestamp(as_of),)

        def search(table, terms):
            return connection.execute(
                f"""SELECT t.* FROM {table} JOIN turns t ON t.turn_seq = {table}.rowid
                    WHERE {table} MATCH ? AND {_TURN_SCOPE_MATCH}{exclusion}
                    ORDER BY bm25({table}), t.turn_seq DESC LIMIT ?""",
                (terms, *_scope_values(scope)[:4], *parameters, limit),
            ).fetchall()

        with self._connection() as connection:
            rows = search("turns_fts", expression)
            if stems := stem_expression(query):
                rows = merge_lexical_hits(rows, search("turns_stem_fts", stems), limit)
        return [_load_turn(row) for row in rows]

    def list_session_turns(
        self, scope: Scope, *, after_seq: int = 0, through_seq: int | None = None, limit: int = 100,
    ) -> list[Turn]:
        through = " AND turn_seq <= ?" if through_seq is not None else ""
        bounds = (after_seq, through_seq) if through else (after_seq,)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.* FROM turns t WHERE {_SCOPE_MATCH} AND turn_seq > ?{through}
                    AND NOT ({REJECTED_EVENT})
                    ORDER BY turn_seq LIMIT ?""",
                (*_scope_values(scope), *bounds, limit),
            ).fetchall()
        return [_load_turn(row) for row in rows]

    def replace_session_episodes(self, scope: Scope, episodes: Sequence[Episode]) -> list[str]:
        with self._connection(write=True) as connection:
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
                connection.executemany("DELETE FROM episodes WHERE episode_id = ?", ((key,) for key in removed))
            for episode in episodes:
                if episode.episode_id in existing:
                    continue
                cursor = connection.execute(
                    """INSERT INTO episodes (episode_id, tenant_id, user_id, project_id, task_id, session_id,
                                             agent_id, start_turn_seq, end_turn_seq, created_at, content, token_count)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (episode.episode_id, *_scope_values(scope), episode.agent_id, episode.start_turn_seq,
                     episode.end_turn_seq, _timestamp(episode.created_at), episode.content, episode.token_count),
                )
                connection.executemany(
                    "INSERT INTO episode_turns (episode_id, turn_id, turn_seq) VALUES (?, ?, ?)",
                    ((episode.episode_id, turn_id, sequences[turn_id]) for turn_id in episode.turn_ids),
                )
                connection.execute("INSERT INTO episodes_fts (rowid, lexemes, identifiers) VALUES (?, ?, ?)",
                                   (cursor.lastrowid, *index_terms(episode.content)))
        return removed

    def list_session_episodes(self, scope: Scope) -> list[Episode]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM episodes e WHERE {_EPISODE_SCOPE_MATCH} AND e.session_id = ?
                    ORDER BY e.start_turn_seq, e.end_turn_seq, e.episode_id""", _scope_values(scope),
            ).fetchall()
        return [_load_episode(row) for row in rows]

    def get_episodes_for_turn(self, scope: Scope, turn_id: str) -> list[Episode]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM episode_turns et JOIN episodes e ON e.episode_id = et.episode_id
                    WHERE et.turn_id = ? AND {_EPISODE_SCOPE_MATCH}
                    ORDER BY e.start_turn_seq, e.end_turn_seq, e.episode_id""",
                (turn_id, *_scope_values(scope)[:4]),
            ).fetchall()
        return [_load_episode(row) for row in rows]

    def get_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> list[Episode]:
        if not episode_ids:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM json_each(?) ids JOIN episodes e ON e.episode_id = ids.value
                    WHERE {_EPISODE_SCOPE_MATCH} ORDER BY CAST(ids.key AS INTEGER)""",
                (json.dumps(list(episode_ids)), *_scope_values(scope)[:4]),
            ).fetchall()
        return [_load_episode(row) for row in rows]

    def search_episodes_fts(self, scope: Scope, query: str, limit: int = 10) -> list[Episode]:
        expression = match_expression(query)
        if not expression or limit <= 0:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {_EPISODE_COLUMNS} FROM episodes_fts JOIN episodes e ON e.episode_seq = episodes_fts.rowid
                    WHERE episodes_fts MATCH ? AND {_EPISODE_SCOPE_MATCH}
                    ORDER BY bm25(episodes_fts), e.end_turn_seq DESC, e.episode_id LIMIT ?""",
                (expression, *_scope_values(scope)[:4], limit),
            ).fetchall()
        return [_load_episode(row) for row in rows]

    @staticmethod
    def _load_summary(row: sqlite3.Row, scope: Scope) -> SessionSummary:
        return SessionSummary(
            **dict(zip(_SCOPE_COLUMNS, _scope_values(scope), strict=True)),
            agent_id=row["agent_id"],
            version=row["version"],
            covered_until_turn_seq=row["covered_until_turn_seq"],
            summary_json=SummaryData.model_validate_json(row["summary_json"]),
            updated_at=row["updated_at"],
        )

    def get_session_summary(self, scope: Scope) -> SessionSummary | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM session_summaries WHERE scope_key = ?", (_scope_key(scope, "session"),),
            ).fetchone()
        return self._load_summary(row, scope) if row is not None else None

    def write_session_summary(
        self, scope: Scope, *, before_version: int, through_turn_seq: int, content: SummaryData, usage: TokenUsage,
    ) -> SessionSummary | None:
        key = _scope_key(scope, "session")
        with self._connection(write=True) as connection:
            before = connection.execute(
                "SELECT version, covered_until_turn_seq FROM session_summaries WHERE scope_key = ?",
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
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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
                 json.dumps(content.model_dump(mode="json"), ensure_ascii=False, allow_nan=False),
                 _timestamp(), usage.prompt_tokens, usage.output_tokens),
            ).fetchone()
            return self._load_summary(row, scope)

    @staticmethod
    def _verify_summary_sources(
        connection: sqlite3.Connection, scope: Scope, through_turn_seq: int, content: SummaryData,
    ) -> None:
        expected = {(entry.source_turn_id, entry.source_turn_seq) for _, entries in content for entry in entries}
        rows = connection.execute(
            f"""SELECT turn_id, turn_seq FROM turns
                WHERE {_SCOPE_MATCH} AND turn_seq <= ?
                    AND (turn_seq = ? OR turn_id IN (SELECT value FROM json_each(?)))""",
            (*_scope_values(scope), through_turn_seq, through_turn_seq, json.dumps([item[0] for item in expected])),
        ).fetchall()
        actual = {(row["turn_id"], row["turn_seq"]) for row in rows}
        if not expected.issubset(actual) or not any(seq == through_turn_seq for _, seq in actual):
            raise InvalidSourceTurn("Summary sources and coverage must belong to this session and sequence range")

    def summary_usage(self) -> TokenUsage:
        with self._connection() as connection:
            prompt, output = connection.execute(
                """SELECT COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(output_tokens), 0)
                   FROM (
                       SELECT prompt_tokens, output_tokens FROM session_summaries
                       UNION ALL
                       SELECT prompt_tokens, output_tokens FROM compaction_usage
                   )"""
            ).fetchone()
        return TokenUsage(prompt_tokens=prompt, output_tokens=output)

    def record_compaction_usage(self, usage: TokenUsage) -> None:
        if not usage.total_tokens:
            return
        with self._connection(write=True) as connection:
            connection.execute(
                """INSERT INTO compaction_usage (id, prompt_tokens, output_tokens) VALUES (1, ?, ?)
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
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (result.result_id, result.source_turn_id, result.tool_name, result.content,
                 result.token_count, _timestamp(result.created_at)),
            )
        return result

    def get_tool_result(self, scope: Scope, result_id: str) -> ToolResult | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT r.*, t.turn_seq AS source_turn_seq FROM tool_results r
                   JOIN turns t ON r.source_turn_id = t.turn_id
                   WHERE r.result_id = ? AND t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? AND t.task_id = ?""",
                (result_id, *_scope_values(scope)[:4]),
            ).fetchone()
        return ToolResult.model_validate(dict(row)) if row else None

    def recent_tool_results(
        self, scope: Scope, limit: int, before_seq: int | None = None,
    ) -> list[ToolResult]:
        before = " AND t.turn_seq < ?" if before_seq is not None else ""
        bounds = (before_seq, limit) if before else (limit,)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT r.*, t.turn_seq AS source_turn_seq FROM tool_results r
                    JOIN turns t ON r.source_turn_id = t.turn_id
                    WHERE {_SCOPE_MATCH}{before} ORDER BY t.turn_seq DESC, r.rowid DESC LIMIT ?""",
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
            rows = self._visible_turn_rows(connection, scope, turn_ids, before_seq, as_of,
                                           ids_first=self._observer_ids_first)
        return [_load_turn(row) for row in rows]

    @staticmethod
    def _visible_turn_rows(
        connection: sqlite3.Connection, scope: Scope, turn_ids: Sequence[str], before_seq: int | None,
        as_of: datetime | None, *, ids_first: bool = False,
    ) -> list[sqlite3.Row]:
        where, parameters = _turn_filter(scope, before_seq, as_of)
        join = "CROSS JOIN" if ids_first else "JOIN"
        order = "" if ids_first else "ORDER BY CAST(ids.key AS INTEGER)"
        rows = connection.execute(
            f"""SELECT t.* FROM json_each(?) ids {join} turns t ON t.turn_id = ids.value
                WHERE {where} {order}""",
            (json.dumps(list(turn_ids)), *parameters),
        ).fetchall()
        return _rows_in_request_order(rows, turn_ids, "turn_id") if ids_first else rows

    def get_preceding_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, as_of: datetime | None = None,
    ) -> dict[str, Turn]:
        validate_snapshot(None, as_of)
        if not turn_ids:
            return {}
        where, parameters = _turn_filter(scope, None, as_of)
        time_limit = "AND prior.created_at <= ?" if as_of is not None else ""
        cutoff = [_timestamp(as_of)] if as_of is not None else []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.turn_id AS target_id, p.* FROM json_each(?) ids
                    {"CROSS JOIN" if self._observer_ids_first else "JOIN"} turns t ON t.turn_id = ids.value
                    JOIN turns p ON p.turn_seq = (
                        SELECT prior.turn_seq FROM turns prior
                        WHERE prior.tenant_id = t.tenant_id AND prior.user_id = t.user_id
                          AND prior.project_id = t.project_id AND prior.task_id = t.task_id
                          AND prior.session_id = t.session_id AND prior.turn_seq < t.turn_seq
                          AND trim(prior.content, char(9, 10, 11, 12, 13, 32, 160, 12288)) <> '' {time_limit}
                        ORDER BY prior.turn_seq DESC LIMIT 1
                    ) WHERE {where}""",
                (json.dumps(list(turn_ids)), *cutoff, *parameters),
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
            AND n.session_id = t.session_id AND trim(n.content, ?) <> ''"""
        neighbor_parameters: list[str | int] = [TURN_WHITESPACE]
        if before_seq is not None:
            neighbor_where += " AND n.turn_seq < ?"
            neighbor_parameters.append(before_seq)
        if as_of is not None:
            neighbor_where += " AND n.created_at <= ?"
            neighbor_parameters.append(_timestamp(as_of))

        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT t.turn_id AS target_id, p.* FROM json_each(?) ids
                    {"CROSS JOIN" if self._observer_ids_first else "JOIN"} turns t ON t.turn_id = ids.value
                    LEFT JOIN turns p ON p.turn_seq IN (
                        SELECT turn_seq FROM (
                            SELECT n.turn_seq FROM turns n
                            WHERE {neighbor_where} AND n.turn_seq < t.turn_seq
                            ORDER BY n.turn_seq DESC LIMIT ?
                        )
                        UNION ALL
                        SELECT turn_seq FROM (
                            SELECT n.turn_seq FROM turns n
                            WHERE {neighbor_where} AND n.turn_seq > t.turn_seq
                            ORDER BY n.turn_seq ASC LIMIT ?
                        )
                    ) WHERE {where}
                    ORDER BY t.turn_seq, p.turn_seq""",
                (json.dumps(list(dict.fromkeys(turn_ids))), *neighbor_parameters, preceding_limit,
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
            return bool(connection.execute(
                f"""SELECT EXISTS (SELECT 1 FROM turns t WHERE {where}
                    AND trim(t.content, char(9, 10, 11, 12, 13, 32, 160, 12288)) <> '')""",
                parameters,
            ).fetchone()[0])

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
                   WHERE memory_id IN (SELECT value FROM json_each(?))
                   GROUP BY memory_id HAVING COUNT(DISTINCT source_turn_id) > 1""",
                (json.dumps(list(memory_ids)),),
            )}

    @staticmethod
    def _inactive_source_ids(connection: sqlite3.Connection, scope: Scope, turn_ids: Sequence[str], *, as_of=None) -> set[str]:
        # Keep the small ID list outermost. A scope-first plan walks every session in the task.
        current = "m.status = 'active'"
        cutoff = ()
        if as_of is not None:
            current = "m.valid_from <= ? AND (m.valid_to IS NULL OR m.valid_to > ?)"
            cutoff = (_timestamp(as_of), _timestamp(as_of))
        return {row["turn_id"] for row in connection.execute(
            f"""WITH requested AS MATERIALIZED (
                   SELECT t.turn_id, t.tenant_id, t.user_id, t.project_id, t.task_id, t.session_id
                   FROM json_each(?) ids CROSS JOIN turns t ON t.turn_id = ids.value
                   WHERE {_TURN_SCOPE_MATCH}
               ), cited AS (
                   SELECT req.*, m.memory_id FROM requested req CROSS JOIN memories m ON m.source_turn_id = req.turn_id
                   UNION ALL
                   SELECT req.*, ms.memory_id FROM requested req CROSS JOIN memory_sources ms ON ms.source_turn_id = req.turn_id
               )
               SELECT c.turn_id FROM cited c
               CROSS JOIN memories m ON m.memory_id = c.memory_id
               WHERE m.scope_tenant_id = c.tenant_id AND m.scope_user_id = c.user_id AND m.is_tombstone = 0
                 AND (m.visibility = 'user' OR (m.scope_project_id = c.project_id AND m.scope_task_id = c.task_id
                      AND (m.visibility <> 'session' OR m.scope_session_id = c.session_id)))
               GROUP BY c.turn_id
               HAVING COUNT(*) FILTER (WHERE {current}) = 0
               UNION ALL
               SELECT req.turn_id FROM requested req
               WHERE {REJECTED_EVENT.replace('t.turn_id', 'req.turn_id')}""",
            (json.dumps(list(dict.fromkeys(turn_ids))), *_scope_values(scope)[:4], *cutoff),
        )}

    def get_core_blocks(self, scope: Scope) -> list[CoreBlock]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM core_blocks
                   WHERE (scope_key = ? AND block_type = 'task_state')
                      OR (scope_key = ? AND block_type = 'user_profile')
                   ORDER BY block_type""",
                (_scope_key(scope, "task"), _scope_key(scope, "user")),
            ).fetchall()
        return [_load_core(row) for row in rows]

    @staticmethod
    def _audit(
        connection: sqlite3.Connection,
        change: MemoryWrite,
        scope_key: str,
        action: str,
        target: str | None,
        old: str | None,
        reason: str,
        timestamp: str,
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
                :audit_id, :action, :target_memory_id, :old_memory_id, :source_turn_id,
                :source_turn_seq, :reason, :created_at, :scope_key, :slot_key, :memory_type,
                :visibility, :created_by, :confidence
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
        connection: sqlite3.Connection,
        scope_key: str,
        memory_type: str,
        slot_key: str | None,
        target_memory_id: str | None,
    ) -> _WriteState:
        latest = None
        if slot_key is not None:
            latest = connection.execute(
                """SELECT * FROM memories WHERE scope_key = ? AND memory_type = ? AND slot_key = ?
                   ORDER BY version DESC LIMIT 1""",
                (scope_key, memory_type, slot_key),
            ).fetchone()
        elif target_memory_id is not None:
            latest = connection.execute(
                """WITH RECURSIVE lineage(id) AS (
                       SELECT memory_id FROM memories WHERE memory_id = ? AND scope_key = ?
                         AND memory_type = ? AND slot_key IS NULL
                       UNION
                       SELECT m.superseded_by FROM memories m JOIN lineage ON m.memory_id = lineage.id
                       WHERE m.superseded_by IS NOT NULL
                   )
                   SELECT m.* FROM memories m JOIN lineage ON m.memory_id = lineage.id
                   WHERE m.scope_key = ? AND m.memory_type = ? AND m.slot_key IS NULL
                   ORDER BY m.version DESC LIMIT 1""",
                (target_memory_id, scope_key, memory_type, scope_key, memory_type),
            ).fetchone()

        block = None
        block_type = _CORE_TYPES.get(memory_type)
        if block_type is not None and slot_key is not None:
            block = connection.execute(
                "SELECT * FROM core_blocks WHERE scope_key = ? AND block_type = ?",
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
            connection.execute("BEGIN")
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
        connection: sqlite3.Connection,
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
                    content, value = combine_memory(active["content"], _load_memory(active).value, change.content, change.value)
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
            stamp = _timestamp(datetime.fromisoformat(latest["valid_from"]) + timedelta(microseconds=1))
        new_id = str(uuid4())
        if active:
            connection.execute(
                """UPDATE memories SET status = 'superseded', valid_to = ?, superseded_by = ?
                   WHERE memory_id = ?""",
                (stamp, new_id, active_id),
            )
        elif latest:
            connection.execute(
                "UPDATE memories SET superseded_by = ? WHERE memory_id = ?",
                (new_id, latest["memory_id"]),
            )

        deleting = action == "DELETE"
        version = latest["version"] + 1 if latest else 1
        memory = self._insert_memory(
            connection, scope, scope_key, change, value, created_by, new_id, version, stamp, deleting=deleting,
        )
        if not deleting:
            connection.execute("INSERT INTO memory_sources VALUES (?, ?, ?)",
                               (new_id, change.source_turn_id, change.source_turn_seq))
        if action == "MERGE":
            self._inherit_memory_provenance(connection, new_id, active_id, change.source_turn_id)
        old_memory = _load_memory(connection.execute(
            "SELECT * FROM memories WHERE memory_id = ?", (active_id,)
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

    @staticmethod
    def _mark_written_entities_dirty(
        connection: sqlite3.Connection,
        scope: Scope,
        change: MemoryWrite,
        active: sqlite3.Row | None,
        new_id: str,
        stamp: str,
    ) -> None:
        task = _scope_values(scope)[:4]
        task_scope_key = _scope_key(scope, "task")
        active_id = active["memory_id"] if active is not None else None
        keys = {mention.norm_key for mention in extract_local_entities(change.content)}
        if active is not None and active["content"]:
            keys.update(mention.norm_key for mention in extract_local_entities(active["content"]))
        memory_ids = [mid for mid in (active_id, new_id) if mid]
        placeholders = ", ".join("?" for _ in memory_ids)
        edge_rows = connection.execute(
            f"""SELECT DISTINCT n.norm_key FROM entity_nodes n
                JOIN entity_edges e ON e.entity_id = n.entity_id
                WHERE n.scope_key = ? AND n.tenant_id = ? AND n.user_id = ? AND n.project_id = ? AND n.task_id = ?
                  AND ((e.target_kind = 'turn' AND e.target_id = ?)
                       OR (e.target_kind = 'memory' AND e.target_id IN ({placeholders})))""",
            (task_scope_key, *task, change.source_turn_id, *memory_ids),
        ).fetchall()
        keys.update(row["norm_key"] for row in edge_rows)
        if keys:
            ordered = sorted(keys)
            key_placeholders = ", ".join("?" for _ in ordered)
            connection.execute(
                f"""UPDATE entity_dossiers SET dirty = 1, updated_at = ?
                    WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?
                      AND dirty = 0 AND entity_key IN ({key_placeholders})""",
                (stamp, *task, *ordered),
            )
        if active_id is not None:
            connection.execute(
                """UPDATE entity_dossiers SET dirty = 1, updated_at = ?
                   WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?
                     AND dirty = 0
                     AND EXISTS (SELECT 1 FROM json_each(entity_dossiers.source_memory_ids) WHERE value = ?)""",
                (stamp, *task, active_id),
            )
            superseded_turns = [
                r[0] for r in connection.execute(
                    """SELECT source_turn_id FROM memories WHERE memory_id = ?
                       UNION SELECT source_turn_id FROM memory_sources WHERE memory_id = ?""",
                    (active_id, active_id),
                ).fetchall() if r[0]
            ]
            if superseded_turns:
                t_ph = ", ".join("?" for _ in superseded_turns)
                connection.execute(
                    f"""UPDATE session_scenes SET dirty = 1, updated_at = ?
                        WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?
                          AND dirty = 0
                          AND EXISTS (
                              SELECT 1 FROM json_each(session_scenes.source_turn_ids)
                              WHERE value IN ({t_ph})
                          )""",
                    (stamp, *task, *superseded_turns),
                )

    @staticmethod
    def _inherit_memory_provenance(
        connection: sqlite3.Connection, memory_id: str, prior_id: str, source_turn_id: str,
    ) -> None:
        connection.execute("""INSERT INTO memory_sources (memory_id, source_turn_id, source_turn_seq)
            SELECT ?, source_turn_id, source_turn_seq FROM memory_sources WHERE memory_id = ?
            UNION SELECT ?, source_turn_id, source_turn_seq FROM memories WHERE memory_id = ?
            ON CONFLICT (memory_id, source_turn_id) DO NOTHING""", (memory_id, prior_id, memory_id, prior_id))
        connection.execute("""INSERT INTO entity_edges (entity_id, target_kind, target_id, relation, source_turn_seq, weight)
            SELECT entity_id, 'memory', ?, relation, source_turn_seq, weight FROM entity_edges
            WHERE (target_kind = 'memory' AND target_id = ?) OR (target_kind = 'turn' AND target_id = ?)
            ORDER BY target_kind ON CONFLICT (entity_id, target_kind, target_id) DO NOTHING""",
                           (memory_id, prior_id, source_turn_id))
        spans = connection.execute("""SELECT * FROM temporal_spans
            WHERE (target_kind = 'memory' AND target_id = ?) OR (target_kind = 'turn' AND target_id = ?)
            ORDER BY source_turn_seq, span_id""", (prior_id, source_turn_id))
        connection.executemany("""INSERT INTO temporal_spans (span_id, scope_key, tenant_id, user_id, project_id, task_id,
            target_kind, target_id, source_turn_seq, span_kind, granularity, start_ms, end_ms, anchor_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (span_id) DO NOTHING""",
                               inherited_temporal_rows(spans, memory_id))

    @staticmethod
    def _verify_write_source(connection: sqlite3.Connection, scope: Scope, change: MemoryWrite) -> None:
        row = connection.execute(
            """SELECT turn_seq, session_id FROM turns
               WHERE turn_id = ? AND tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?""",
            (change.source_turn_id, *_scope_values(scope)[:4]),
        ).fetchone()
        if row is None or row["turn_seq"] != change.source_turn_seq:
            raise InvalidSourceTurn("The source turn and sequence do not match this task")
        if change.visibility == "session" and row["session_id"] != scope.session_id:
            raise InvalidSourceTurn("The source turn belongs to a different session")

    @staticmethod
    def _insert_memory(
        connection: sqlite3.Connection,
        scope: Scope,
        scope_key: str,
        change: MemoryWrite,
        value: JsonValue,
        created_by: str,
        memory_id: str,
        version: int,
        timestamp: str,
        *,
        deleting: bool = False,
    ) -> Memory | None:
        connection.execute(
            """INSERT INTO memories (
                memory_id, scope_key, scope_tenant_id, scope_user_id, scope_project_id,
                scope_task_id, scope_session_id, scope_agent_id, visibility, memory_type, slot_key, content, value_json,
                version, status, valid_from, valid_to, source_turn_id, source_turn_seq, created_by, is_tombstone
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (memory_id, scope_key, *_scope_values(scope), scope.agent_id, change.visibility,
             change.memory_type, change.slot_key, "" if deleting else change.content,
             json.dumps(None if deleting else value, ensure_ascii=False, allow_nan=False),
             version, "archived" if deleting else "active", timestamp, timestamp if deleting else None,
             change.source_turn_id, change.source_turn_seq, created_by, int(deleting)),
        )
        if deleting:
            return None
        lexemes, identifiers = index_terms(f"{change.content} {change.slot_key or ''}")
        connection.execute(
            "INSERT INTO memories_fts (memory_id, lexemes, identifiers) VALUES (?, ?, ?)",
            (memory_id, lexemes, identifiers),
        )
        return _load_memory(connection.execute(
            "SELECT * FROM memories WHERE memory_id = ?", (memory_id,)
        ).fetchone())

    @staticmethod
    def _upsert_core(
        connection: sqlite3.Connection,
        scope_key: str,
        block_type: str,
        previous: sqlite3.Row | None,
        change: MemoryWrite,
        value: JsonValue,
        timestamp: str,
        *,
        deleting: bool = False,
    ) -> CoreBlock:
        content = json.loads(previous["content_json"]) if previous else {}
        if deleting:
            content.pop(change.slot_key, None)
        else:
            content[change.slot_key] = value
        block_id = previous["block_id"] if previous else str(uuid4())
        version = previous["version"] + 1 if previous else 1
        connection.execute(
            """INSERT INTO core_blocks (
                block_id, scope_key, block_type, content_json, version, last_source_turn_seq, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope_key, block_type) DO UPDATE SET
                content_json = excluded.content_json, version = excluded.version,
                last_source_turn_seq = excluded.last_source_turn_seq, updated_at = excluded.updated_at""",
            (block_id, scope_key, block_type, json.dumps(content, ensure_ascii=False),
             version, change.source_turn_seq, timestamp),
        )
        return CoreBlock(
            block_id=block_id,
            scope_key=scope_key,
            block_type=block_type,
            content_json=content,
            version=version,
            last_source_turn_seq=change.source_turn_seq,
            updated_at=timestamp,
        )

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
            where += " AND m.memory_type = ?"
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
        connection: sqlite3.Connection, scope: Scope, memory_ids: Sequence[str], query_mode: str,
        as_of: datetime | None, slot_key: str | None, *, ids_first: bool = False,
    ) -> list[sqlite3.Row]:
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key)
        join = "CROSS JOIN" if ids_first else "JOIN"
        order = "" if ids_first else "ORDER BY CAST(ids.key AS INTEGER)"
        rows = connection.execute(
            f"""SELECT {memory_columns(query_mode)} FROM json_each(?) ids {join} memories m ON m.memory_id = ids.value
                WHERE {where} {order}""",
            (json.dumps(list(memory_ids)), *parameters),
        ).fetchall()
        return _rows_in_request_order(rows, memory_ids, "memory_id") if ids_first else rows

    def observer_lexical_ids(self, scope: Scope, query: str, limit: int) -> list[str]:
        """Keep the same FTS ordering as search_fts without sorting full memory payloads."""
        expression = match_expression(query)
        if not expression:
            return []
        where, params = _memory_filter(scope, "current", None, None)
        with self._connection() as db:
            return [row["memory_id"] for row in db.execute(
                f"""SELECT m.memory_id FROM memories_fts
                    CROSS JOIN memories m ON m.memory_id = memories_fts.memory_id
                    WHERE memories_fts MATCH ? AND {where}
                    ORDER BY bm25(memories_fts), m.source_turn_seq DESC, m.memory_id LIMIT ?""",
                (expression, *params, limit),
            )]

    def observer_visibilities(self, scope: Scope) -> set[str]:
        """Identify the visibility partitions that can supply candidates in this scope."""
        where, params = _memory_filter(scope, "history", None, None)
        with self._connection() as db:
            return {row["visibility"] for row in db.execute(
                f"SELECT DISTINCT m.visibility FROM memories m WHERE {where}", params,
            )}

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
        expression = match_expression(query)
        if expression is None:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {memory_columns(query_mode)} FROM memories_fts
                    JOIN memories m ON m.memory_id = memories_fts.memory_id
                    WHERE memories_fts MATCH ? AND {where}
                    ORDER BY bm25(memories_fts), m.source_turn_seq DESC, m.memory_id LIMIT ?""",
                (expression, *parameters, limit),
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def task_history(self, scope: Scope, slot_key: str | None = None) -> list[AuditLog]:
        slot = " AND a.slot_key = ?" if slot_key is not None else ""
        parameters = _scope_values(scope)
        with self._connection() as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                f"""SELECT a.* FROM memory_audit_logs a JOIN turns t ON a.source_turn_id = t.turn_id
                    WHERE t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? AND t.task_id = ?
                        AND (a.visibility != 'session' OR t.session_id = ?){slot}
                    ORDER BY a.created_at, a.rowid""",
                (*parameters, slot_key) if slot else parameters,
            ).fetchall()
            memory_ids = {
                row[column] for row in rows for column in ("target_memory_id", "old_memory_id") if row[column]
            }
            memories = {
                row["memory_id"]: _load_memory(row)
                for row in connection.execute(
                    """SELECT * FROM memories WHERE is_tombstone = 0
                       AND memory_id IN (SELECT value FROM json_each(?))""",
                    (json.dumps(list(memory_ids)),),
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
                "SELECT * FROM memories WHERE is_tombstone = 0 ORDER BY valid_from, memory_id"
            ).fetchall()
        return [_load_memory(row) for row in rows]

    def list_task_memories(self, scope: Scope) -> list[Memory]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT m.* FROM {_TASK_MEMORY_SOURCE}
                    WHERE {_TURN_SCOPE_MATCH} AND m.is_tombstone = 0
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
            target = f"SELECT 1 FROM turns t WHERE t.turn_id = ? AND t.turn_seq = ? AND {_TURN_SCOPE_MATCH}"
        elif target_kind == "memory":
            target = f"""SELECT 1 FROM {_TASK_MEMORY_SOURCE}
                         WHERE m.memory_id = ? AND t.turn_seq = ? AND {_TURN_SCOPE_MATCH}
                           AND m.is_tombstone = 0"""
        else:
            raise ValueError("Unknown entity target kind")
        scope_key = _scope_key(scope, "task")
        task = _scope_values(scope)[:4]
        mentions = unique_entity_mentions(entities)
        with self._connection(write=True) as connection:
            if connection.execute(target, (target_id, source_turn_seq, *task)).fetchone() is None:
                raise InvalidSourceTurn("The graph target and source sequence do not match this task")
            connection.executemany(
                """INSERT INTO entity_nodes (entity_id, scope_key, tenant_id, user_id, project_id,
                                                task_id, canonical_name, norm_key, entity_type)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (scope_key, norm_key) DO NOTHING""",
                ((str(uuid4()), scope_key, *task, m.canonical_name, m.norm_key, m.entity_type) for m in mentions),
            )
            return connection.executemany(
                """INSERT INTO entity_edges (entity_id, target_kind, target_id, relation, source_turn_seq, weight)
                   SELECT entity_id, ?, ?, ?, ?, ? FROM entity_nodes WHERE scope_key = ? AND norm_key = ?
                   ON CONFLICT (entity_id, target_kind, target_id) DO NOTHING""",
                ((target_kind, target_id, m.relation, source_turn_seq, m.weight, scope_key, m.norm_key)
                 for m in mentions),
            ).rowcount

    def get_task_entity_edges(self, scope: Scope, *, before_seq: int | None = None) -> list[EntityEdge]:
        horizon = " AND e.source_turn_seq < ?" if before_seq is not None else ""
        scope_parameters = (_scope_key(scope, "task"), *_scope_values(scope)[:4])
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT n.entity_id, n.canonical_name, n.norm_key, n.entity_type,
                           e.target_kind, e.target_id, e.relation, e.source_turn_seq, e.weight
                    FROM entity_nodes n JOIN entity_edges e ON e.entity_id = n.entity_id
                    WHERE n.scope_key = ? AND n.tenant_id = ? AND n.user_id = ?
                      AND n.project_id = ? AND n.task_id = ?{horizon}
                    ORDER BY n.norm_key, e.source_turn_seq, e.target_kind, e.target_id""",
                scope_parameters if before_seq is None else (*scope_parameters, before_seq),
            ).fetchall()
        return [EntityEdge(**dict(row)) for row in rows]

    def get_seeded_entity_edges(
        self, scope: Scope, seed_norm_keys: Sequence[str], seed_targets: Sequence[tuple[TargetKind, str]],
        *, before_seq: int | None = None, timings: dict[str, float] | None = None, projected: bool = False,
    ) -> list[EntityEdge] | list[GraphEdgeProjection]:
        if not seed_norm_keys and not seed_targets:
            if timings is not None:
                timings.update(connection_ms=0.0, sql_ms=0.0, construct_ms=0.0)
            return []
        horizon = " AND e.source_turn_seq < ?" if before_seq is not None else ""
        cutoff = (before_seq,) if before_seq is not None else ()
        task = (_scope_key(scope, "task"), *_scope_values(scope)[:4])
        task_filter = "n.scope_key = ? AND n.tenant_id = ? AND n.user_id = ? AND n.project_id = ? AND n.task_id = ?"
        relation = "NULL" if projected else "e.relation"
        edge_fields = f"e.target_kind, e.target_id, {relation}, e.source_turn_seq, e.weight"
        node_fields = "n.entity_id, n.canonical_name, n.norm_key, n.entity_type"
        neighbor_sql = f"""SELECT {edge_fields} FROM entity_edges e INDEXED BY entity_edges_ordered_horizon
                           WHERE e.entity_id = ?{horizon}
                           ORDER BY e.source_turn_seq, e.target_kind, e.target_id LIMIT ?"""
        neighborhoods = []
        connection_started = perf_counter()
        with self._snapshot_connection() as connection, closing(connection.cursor()) as cursor:
            connection_ms = (perf_counter() - connection_started) * 1000
            cursor.row_factory = None
            sql_seconds = 0.0

            def fetch(sql, params):
                nonlocal sql_seconds
                started = perf_counter()
                result = cursor.execute(sql, params).fetchall()
                sql_seconds += perf_counter() - started
                return result

            nodes = {}
            bridges = defaultdict(list)
            if seed_norm_keys:
                rows = fetch(f"""SELECT {node_fields} FROM json_each(?) q
                                 CROSS JOIN entity_nodes n ON n.norm_key = q.value WHERE {task_filter}""",
                             (json.dumps(list(dict.fromkeys(seed_norm_keys))), *task))
                nodes.update((row[0], row) for row in rows)
            if seed_targets:
                rows = fetch(f"""SELECT {node_fields}, {edge_fields} FROM json_each(?) r
                                 CROSS JOIN entity_edges e ON e.target_kind = json_extract(r.value, '$[0]')
                                                          AND e.target_id = json_extract(r.value, '$[1]')
                                 CROSS JOIN entity_nodes n ON n.entity_id = e.entity_id
                                 WHERE {task_filter}{horizon}""",
                             (json.dumps(list(dict.fromkeys(seed_targets))), *task, *cutoff))
                for row in rows:
                    nodes[row[0]] = row[:4]
                    bridges[row[0]].append(row[4:])

            degrees = {}
            entity_ids = tuple(nodes)
            batch_size = connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - len(cutoff)
            for start in range(0, len(entity_ids), batch_size):
                batch = entity_ids[start:start + batch_size]
                placeholders = ", ".join("?" for _ in batch)
                degrees.update(fetch(f"""SELECT e.entity_id, COUNT(*)
                    FROM entity_edges e INDEXED BY entity_edges_horizon
                    WHERE e.entity_id IN ({placeholders}){horizon} GROUP BY e.entity_id""",
                    (*batch, *cutoff)))

            for node in sorted(nodes.values(), key=itemgetter(2)):
                entity_id = node[0]
                degree = degrees.get(entity_id)
                if not degree:
                    continue
                bridge_edges = bridges.get(entity_id, [])
                # Every visible bridge can occupy at most one slot in the ordered prefix.
                neighbors = fetch(neighbor_sql, (entity_id, *cutoff, SEEDED_ENTITY_NEIGHBOR_LIMIT + len(bridge_edges)))
                if bridge_edges:
                    bridge_targets = {edge[:2] for edge in bridge_edges}
                    neighbors = [edge for edge in neighbors if edge[:2] not in bridge_targets][:SEEDED_ENTITY_NEIGHBOR_LIMIT]
                    neighbors.extend(bridge_edges)
                    neighbors.sort(key=itemgetter(3, 0, 1))
                neighborhoods.append((node, degree, neighbors))

        construct_started = perf_counter()
        if projected:
            result = [
                GraphEdgeProjection(entity_id, norm_key, target_kind, target_id, seq, weight, degree)
                for (entity_id, _, norm_key, _), degree, neighbors in neighborhoods
                for target_kind, target_id, _, seq, weight in neighbors
            ]
        else:
            result = [
                EntityEdge(entity_id, canonical_name, norm_key, target_kind, target_id, source_turn_seq,
                           entity_type, relation, weight, degree)
                for (entity_id, canonical_name, norm_key, entity_type), degree, neighbors in neighborhoods
                for target_kind, target_id, relation, source_turn_seq, weight in neighbors
            ]
        if timings is not None:
            timings.update(connection_ms=connection_ms, sql_ms=sql_seconds * 1000,
                           construct_ms=(perf_counter() - construct_started) * 1000)
        return result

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
        summary_text = json.dumps(summary_json.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
        mem_ids_text = json.dumps(list(dict.fromkeys(source_memory_ids)), ensure_ascii=False, separators=(",", ":"))
        turn_ids_text = json.dumps(list(dict.fromkeys(source_turn_ids)), ensure_ascii=False, separators=(",", ":"))
        with self._connection(write=True) as connection:
            connection.execute(
                """INSERT INTO entity_dossiers (
                       dossier_id, tenant_id, user_id, project_id, task_id, entity_key, entity_name,
                       summary_json, source_memory_ids, source_turn_ids, version, dirty, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                   ON CONFLICT (tenant_id, user_id, project_id, task_id, entity_key) DO UPDATE SET
                       entity_name = excluded.entity_name,
                       summary_json = excluded.summary_json,
                       source_memory_ids = excluded.source_memory_ids,
                       source_turn_ids = excluded.source_turn_ids,
                       version = entity_dossiers.version + 1,
                       dirty = excluded.dirty,
                       updated_at = excluded.updated_at""",
                (dossier_id, *task, cleaned_key, cleaned_name, summary_text, mem_ids_text, turn_ids_text,
                 int(dirty), stamp),
            )
            row = connection.execute(
                """SELECT * FROM entity_dossiers
                   WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ? AND entity_key = ?""",
                (*task, cleaned_key),
            ).fetchone()
        return _load_dossier(row)

    def get_entity_dossiers(
        self, scope: Scope, entity_keys: Sequence[str] | None = None, *, include_dirty: bool = False,
    ) -> list[EntityDossier]:
        task = _scope_values(scope)[:4]
        dirty_filter = "" if include_dirty else " AND dirty = 0"
        if entity_keys is None:
            with self._connection() as connection:
                rows = connection.execute(
                    f"""SELECT * FROM entity_dossiers
                        WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?{dirty_filter}
                        ORDER BY entity_key""",
                    task,
                ).fetchall()
            return [_load_dossier(row) for row in rows]
        ordered = list(dict.fromkeys(key.strip() for key in entity_keys if key and key.strip()))
        if not ordered:
            return []
        placeholders = ", ".join("?" for _ in ordered)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT * FROM entity_dossiers
                    WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?{dirty_filter}
                      AND entity_key IN ({placeholders})""",
                (*task, *ordered),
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
                   WHERE n.scope_key = ? AND n.tenant_id = ? AND n.user_id = ?
                     AND n.project_id = ? AND n.task_id = ?
                     AND m.status = 'active' AND m.is_tombstone = 0
                     AND m.scope_tenant_id = ? AND m.scope_user_id = ?
                     AND m.scope_project_id = ? AND m.scope_task_id = ?
                     AND m.visibility IN ('user', 'task')
                     AND (d.dossier_id IS NULL OR d.dirty = 1)
                   GROUP BY n.entity_id, n.norm_key, n.canonical_name, n.entity_type, d.version
                   HAVING COUNT(DISTINCT m.memory_id) >= ?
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
        placeholders = ", ".join("?" for _ in ordered)
        with self._connection(write=True) as connection:
            return connection.execute(
                f"""UPDATE entity_dossiers SET dirty = 1, updated_at = ?
                    WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?
                      AND dirty = 0 AND entity_key IN ({placeholders})""",
                (stamp, *task, *ordered),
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
        summary_text = json.dumps(summary_json.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
        turn_ids_text = json.dumps(list(dict.fromkeys(source_turn_ids)), ensure_ascii=False, separators=(",", ":"))
        with (nullcontext(_transaction) if _transaction is not None else self._connection(write=True)) as connection:
            connection.execute(
                """INSERT INTO session_scenes (
                       scene_id, tenant_id, user_id, project_id, task_id, session_id, session_date,
                       title, summary_json, source_turn_ids, content, start_turn_seq, end_turn_seq,
                       version, dirty, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                   ON CONFLICT (tenant_id, user_id, project_id, task_id, session_id) DO UPDATE SET
                       session_date = excluded.session_date,
                       title = excluded.title,
                       summary_json = excluded.summary_json,
                       source_turn_ids = excluded.source_turn_ids,
                       content = excluded.content,
                       start_turn_seq = excluded.start_turn_seq,
                       end_turn_seq = excluded.end_turn_seq,
                       version = session_scenes.version + 1,
                       dirty = excluded.dirty,
                       updated_at = excluded.updated_at""",
                (scene_id, *task, cleaned_sid, session_date.strip(), cleaned_title, summary_text,
                 turn_ids_text, content, start_turn_seq, end_turn_seq, int(dirty), stamp),
            )
            row = connection.execute(
                """SELECT * FROM session_scenes
                   WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ? AND session_id = ?""",
                (*task, cleaned_sid),
            ).fetchone()
            connection.execute("DELETE FROM session_scenes_fts WHERE rowid = ?", (row["scene_seq"],))
            connection.execute(
                "INSERT INTO session_scenes_fts (rowid, lexemes, identifiers) VALUES (?, ?, ?)",
                (row["scene_seq"], *index_terms(content)),
            )
        return _load_scene(row)

    def get_session_scenes(
        self, scope: Scope, session_ids: Sequence[str] | None = None, *, include_dirty: bool = False,
    ) -> list[SessionScene]:
        task = _scope_values(scope)[:4]
        dirty_filter = "" if include_dirty else " AND dirty = 0"
        if session_ids is None:
            with self._connection() as connection:
                rows = connection.execute(
                    f"""SELECT * FROM session_scenes
                        WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?{dirty_filter}
                        ORDER BY start_turn_seq ASC, session_id ASC""",
                    task,
                ).fetchall()
            return [_load_scene(row) for row in rows]
        ordered = list(dict.fromkeys(sid.strip() for sid in session_ids if sid and sid.strip()))
        if not ordered:
            return []
        placeholders = ", ".join("?" for _ in ordered)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT * FROM session_scenes
                    WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?{dirty_filter}
                      AND session_id IN ({placeholders})""",
                (*task, *ordered),
            ).fetchall()
        by_sid = {row["session_id"]: _load_scene(row) for row in rows}
        return [by_sid[sid] for sid in ordered if sid in by_sid]

    def search_session_scenes_fts(self, scope: Scope, query: str, *, limit: int = 8) -> list[SessionScene]:
        expression = match_expression(query)
        if not expression or limit <= 0:
            return []
        task = _scope_values(scope)[:4]
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT s.* FROM session_scenes_fts f
                   JOIN session_scenes s ON s.scene_seq = f.rowid
                   WHERE session_scenes_fts MATCH ?
                     AND s.tenant_id = ? AND s.user_id = ? AND s.project_id = ? AND s.task_id = ?
                     AND s.dirty = 0
                   ORDER BY bm25(session_scenes_fts), s.end_turn_seq DESC, s.scene_id LIMIT ?""",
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
                   WHERE t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? AND t.task_id = ?
                     AND trim(t.content, ?) <> '' AND NOT ({REJECTED_EVENT})
                   GROUP BY t.session_id, s.scene_id, s.dirty, s.end_turn_seq, s.version
                   HAVING COUNT(*) >= ?
                      AND (s.scene_id IS NULL OR s.dirty = 1 OR MAX(t.turn_seq) > s.end_turn_seq)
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
                   WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?
                     AND session_id = ? AND trim(content, ?) <> '' AND NOT ({REJECTED_EVENT})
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
        placeholders = ", ".join("?" for _ in ordered)
        with self._connection(write=True) as connection:
            return connection.execute(
                f"""UPDATE session_scenes SET dirty = 1, updated_at = ?
                    WHERE tenant_id = ? AND user_id = ? AND project_id = ? AND task_id = ?
                      AND dirty = 0 AND session_id IN ({placeholders})""",
                (stamp, *task, *ordered),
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
                   WHERE n.scope_key = ? AND n.tenant_id = ? AND n.user_id = ?
                     AND n.project_id = ? AND n.task_id = ? AND n.norm_key = ?
                     AND m.status = 'active' AND m.is_tombstone = 0
                     AND m.scope_tenant_id = ? AND m.scope_user_id = ?
                     AND m.scope_project_id = ? AND m.scope_task_id = ?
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
        placeholders = ", ".join("?" for _ in ordered)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT memory_id, source_turn_id, MIN(source_turn_seq) AS seq FROM (
                        SELECT m.memory_id, m.source_turn_id, m.source_turn_seq
                        FROM {_TASK_MEMORY_SOURCE}
                        WHERE m.memory_id IN ({placeholders}) AND {_TURN_SCOPE_MATCH}
                        UNION ALL
                        SELECT ms.memory_id, ms.source_turn_id, ms.source_turn_seq
                        FROM memory_sources ms
                        JOIN turns t ON t.turn_id = ms.source_turn_id
                        WHERE ms.memory_id IN ({placeholders}) AND {_TURN_SCOPE_MATCH}
                    )
                    GROUP BY memory_id, source_turn_id
                    ORDER BY memory_id, seq ASC, source_turn_id ASC""",
                (*ordered, *task, *ordered, *task),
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
            target = f"SELECT 1 FROM turns t WHERE t.turn_id = ? AND t.turn_seq = ? AND {_TURN_SCOPE_MATCH}"
        elif target_kind == "memory":
            target = f"""SELECT 1 FROM {_TASK_MEMORY_SOURCE}
                         WHERE m.memory_id = ? AND t.turn_seq = ? AND {_TURN_SCOPE_MATCH}
                           AND m.is_tombstone = 0"""
        else:
            raise ValueError("Unknown temporal target kind")
        task = _scope_values(scope)[:4]
        rows = temporal_span_rows(_scope_key(scope, "task"), task, target_kind, target_id, source_turn_seq, spans)
        with self._connection(write=True) as connection:
            if connection.execute(target, (target_id, source_turn_seq, *task)).fetchone() is None:
                raise InvalidSourceTurn("The temporal target and source sequence do not match this task")
            return connection.executemany(
                """INSERT INTO temporal_spans (span_id, scope_key, tenant_id, user_id, project_id, task_id,
                                               target_kind, target_id, source_turn_seq, span_kind, granularity,
                                               start_ms, end_ms, anchor_text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (span_id) DO NOTHING""",
                rows,
            ).rowcount

    def get_latest_recorded_ms(
        self, scope: Scope, *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> int | None:
        where, params = _temporal_filter(scope, before_seq, as_of, anchor=True)
        with self._temporal_connection() as connection:
            row = connection.execute(
                f"""SELECT s.start_ms FROM temporal_spans s INDEXED BY temporal_spans_recorded_anchor
                    WHERE {where} AND s.span_kind = 'recorded'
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
            connection.execute("BEGIN")
            self._temporal_read.connection = connection
            try:
                yield
            finally:
                del self._temporal_read.connection
                connection.rollback()

    def temporal_read_snapshot(self):
        return self.read_snapshot()

    @contextmanager
    def _snapshot_connection(self) -> Iterator[sqlite3.Connection]:
        with self.read_snapshot():
            yield self._temporal_read.connection

    @contextmanager
    def _temporal_connection(self) -> Iterator[sqlite3.Connection]:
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
        with self._temporal_connection() as connection, closing(connection.cursor()) as cursor:
            sql_started = perf_counter()
            cursor.row_factory = None
            rows = cursor.execute(
                f"""SELECT s.target_kind, s.target_id, s.source_turn_seq, s.span_kind, s.granularity,
                           s.start_ms, s.end_ms, s.anchor_text
                    FROM temporal_spans s INDEXED BY temporal_spans_scope_range
                    WHERE {where} AND s.start_ms <= ? AND s.end_ms >= ?""",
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
        # Use primary-key lookups and avoid a SQLite sort that copies full text rows.
        memories = (self._visible_memory_rows(connection, scope, memory_ids, query_mode, as_of, None, ids_first=True)
                    if memory_ids else [])
        turns = (self._visible_turn_rows(connection, scope, turn_ids, before_seq, as_of, ids_first=True)
                 if turn_ids else [])
        inactive = (self._inactive_source_ids(connection, scope, [row["turn_id"] for row in turns])
                    if query_mode == "current" and turns else set())
        if projected:
            return ([MemoryProjection(row, _load_memory) for row in memories],
                    [TurnProjection(row, _load_turn) for row in turns], inactive)
        return [_load_memory(row) for row in memories], [_load_turn(row) for row in turns], inactive

    def recover_jobs(self) -> int:
        with self._connection(write=True) as connection:
            return connection.execute(
                "UPDATE consolidation_jobs SET status = 'pending' WHERE status = 'running'"
            ).rowcount

    @staticmethod
    def _load_job(connection: sqlite3.Connection, row: sqlite3.Row) -> ConsolidationJob:
        source = _load_turn(connection.execute(
            "SELECT * FROM turns WHERE turn_seq = ?", (row["source_turn_seq"],),
        ).fetchone())
        assistant = _load_turn(connection.execute(
            "SELECT * FROM turns WHERE turn_id = ?", (row["turn_id"],),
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
                    "AND t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? "
                    "AND t.task_id = ? AND j.agent_id = ?"
                )
                params = (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id, scope.agent_id, limit)
            else:
                scope_sql = (
                    "AND t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? "
                    "AND t.task_id = ? AND t.session_id = ? AND j.agent_id = ?"
                )
                params = (*_scope_values(scope), scope.agent_id, limit)
        with self._connection(write=True) as connection:
            rows = connection.execute(
                f"""SELECT j.job_id, j.agent_id, t.tenant_id, t.user_id, t.project_id, t.task_id, t.session_id
                   FROM consolidation_jobs j JOIN turns t ON j.source_turn_seq = t.turn_seq
                   WHERE j.status = 'pending' {scope_sql} ORDER BY j.source_turn_seq LIMIT ?""",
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
                       WHERE job_id = ? RETURNING *""",
                    (row["job_id"],),
                ).fetchone()
                jobs.append(self._load_job(connection, claimed))
            return jobs

    def job_counts(self) -> dict[str, int]:
        counts = dict.fromkeys(_JOB_STATUSES, 0)
        with self._connection() as connection:
            counts.update(connection.execute(
                "SELECT status, COUNT(*) FROM consolidation_jobs GROUP BY status"
            ).fetchall())
        return counts

    def job_usage(self) -> TokenUsage:
        with self._connection() as connection:
            prompt, output = connection.execute(
                "SELECT COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(output_tokens), 0) FROM consolidation_jobs"
            ).fetchone()
        return TokenUsage(prompt_tokens=prompt, output_tokens=output)

    def record_job_usage(self, job_id: str, attempt: int, usage: TokenUsage) -> bool:
        with self._connection(write=True) as connection:
            count = connection.execute(
                """UPDATE consolidation_jobs
                   SET prompt_tokens = prompt_tokens + ?, output_tokens = output_tokens + ?,
                       extraction_usage_attempt = ?
                   WHERE job_id = ? AND status = 'running' AND attempts = ? AND extraction_usage_attempt < ?""",
                (usage.prompt_tokens, usage.output_tokens, attempt, job_id, attempt, attempt),
            ).rowcount
        return count == 1

    def fail_job(
        self, job_id: str, attempt: int, reason: str, max_attempts: int, usage: TokenUsage,
    ) -> str | None:
        with self._connection(write=True) as connection:
            row = connection.execute(
                """UPDATE consolidation_jobs
                   SET status = CASE WHEN attempts < ? THEN 'pending' ELSE 'failed' END,
                       last_error = ?, prompt_tokens = prompt_tokens + ?, output_tokens = output_tokens + ?
                   WHERE job_id = ? AND status = 'running' AND attempts = ? RETURNING status""",
                (max_attempts, reason[:1000], usage.prompt_tokens, usage.output_tokens, job_id, attempt),
            ).fetchone()
        return row["status"] if row else None

    def apply_job(
        self, job_id: str, attempt: int, decisions: Sequence[ConsolidationDecision], usage: TokenUsage,
    ) -> list[MemoryWriteResult]:
        with self._connection(write=True) as connection:
            row = connection.execute(
                "SELECT * FROM consolidation_jobs WHERE job_id = ? AND status = 'running' AND attempts = ?",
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
                       prompt_tokens = prompt_tokens + ?, output_tokens = output_tokens + ?
                   WHERE job_id = ? AND status = 'running' AND attempts = ?""",
                (usage.prompt_tokens, usage.output_tokens, job_id, attempt),
            )
            return results
