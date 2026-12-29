"""Memory writes, version history and visibility checks."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import JsonValue

from memweave.core.merge import ConflictingValues, MERGE_MEMORY_TYPES, MergeTooLarge, combine_memory
from memweave.schemas import (
    AuditLog,
    ConsolidationDecision,
    CoreBlock,
    Memory,
    MemoryGuard,
    MemoryWrite,
    Scope,
)
from memweave.storage.base import (
    InvalidSourceTurn,
    MemoryWriteResult,
    inherited_temporal_rows,
    memory_columns,
    validate_snapshot,
)
from .pg_helpers import (
    Row,
    _TURN_SCOPE_MATCH,
    _TASK_MEMORY_SOURCE,
    _CORE_TYPES,
    _WriteState,
    _scope_values,
    _scope_key,
    _load_core,
    _load_audit,
    _memory_filter,
    _indexed_terms,
    _search_terms,
)

if TYPE_CHECKING:
    from psycopg import Connection


class PostgresMemoriesMixin:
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

    def _audit(
        self,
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
            "audit_id": str(self._uuid4()),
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
            memory=self._load_memory_row(state.active) if state.active else None,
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

        stamp = observed_at if observed_at is not None else self._now()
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
                memory=self._load_memory_row(active) if active else None,
                audit=audit,
                core_block=_load_core(state.block) if state.block else None,
            )

        value = change.value
        if block_type is not None and "value" not in change.model_fields_set:
            value = change.content
        latest = state.latest
        if observed_at is None and latest and stamp <= latest["valid_from"]:
            stamp = self._now(latest["valid_from"] + timedelta(microseconds=1))
        new_id = str(self._uuid4())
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
        old_memory = self._load_memory_row(connection.execute(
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
        return None if deleting else self._load_memory_row(row)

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
            (previous["block_id"] if previous else str(self._uuid4()), scope_key, block_type, self._json_value(content),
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
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key, now=self._now)
        if memory_type is not None:
            where += " AND m.memory_type = %s"
            parameters.append(memory_type)
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT {memory_columns(query_mode)} FROM memories m WHERE {where}
                    ORDER BY m.valid_from, m.source_turn_seq, m.memory_id""",
                parameters,
            ).fetchall()
        return [self._load_memory_row(row) for row in rows]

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
        return [self._load_memory_row(row) for row in rows]

    def _visible_memory_rows(
        self,
        connection: Connection[Row], scope: Scope, memory_ids: Sequence[str], query_mode: str,
        as_of: datetime | None, slot_key: str | None,
    ) -> list[Row]:
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key, now=self._now)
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
        where, parameters = _memory_filter(scope, query_mode, as_of, slot_key, now=self._now)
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
        return [self._load_memory_row(row) for row in rows]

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
                row["memory_id"]: self._load_memory_row(row)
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
        return [self._load_memory_row(row) for row in rows]

    def list_task_memories(self, scope: Scope) -> list[Memory]:
        with self._connection() as connection:
            rows = connection.execute(
                f"""SELECT m.* FROM {_TASK_MEMORY_SOURCE}
                    WHERE {_TURN_SCOPE_MATCH} AND NOT m.is_tombstone
                    ORDER BY m.source_turn_seq, m.memory_id""",
                _scope_values(scope)[:4],
            ).fetchall()
        return [self._load_memory_row(row) for row in rows]
