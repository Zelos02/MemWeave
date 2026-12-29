"""Session summaries, tool results, temporal snapshots and consolidation jobs."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from itertools import takewhile
from time import perf_counter
from typing import TYPE_CHECKING

from memweave.schemas import (
    ConsolidationDecision,
    ConsolidationJob,
    MemoryWrite,
    Scope,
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
    InvalidSourceTurn,
    MemoryProjection,
    MemoryWriteResult,
    ProjectedTargets,
    TurnProjection,
    VisibleTargets,
    job_profile_id,
    rank_temporal_rows,
    temporal_span_rows,
    validate_snapshot,
)
from .pg_helpers import (
    Row,
    _SCOPE_COLUMNS,
    _SCOPE_MATCH,
    _TURN_SCOPE_MATCH,
    _TASK_MEMORY_SOURCE,
    _JOB_STATUSES,
    _scope_values,
    _scope_key,
    _temporal_filter,
)

if TYPE_CHECKING:
    from psycopg import Connection


class PostgresTemporalJobsMixin:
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
                 self._now(), usage.prompt_tokens, usage.output_tokens),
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
            result_id=str(self._uuid4()), source_turn_id=source_turn.turn_id, source_turn_seq=source_turn.turn_seq,
            tool_name=tool_name, content=content, token_count=token_count, created_at=self._now(),
        )
        with self._connection(write=True) as connection:
            self._verify_session_user_turn(connection, scope, source_turn)
            connection.execute(
                """INSERT INTO tool_results (result_id, source_turn_id, tool_name, content, token_count, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (result.result_id, result.source_turn_id, result.tool_name, result.content,
                 result.token_count, self._now(result.created_at)),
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
        where, params = _temporal_filter(scope, before_seq, as_of, anchor=True, now=self._now)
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
        where, params = _temporal_filter(scope, before_seq, as_of, now=self._now)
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
            return ([MemoryProjection(row, self._load_memory_row) for row in memories],
                    [TurnProjection(row, self._load_turn_row) for row in turns], inactive)
        return [self._load_memory_row(row) for row in memories], [self._load_turn_row(row) for row in turns], inactive

    def recover_jobs(self) -> int:
        with self._connection(write=True) as connection:
            self._lock(connection, "outbox", "claim")
            return connection.execute(
                "UPDATE consolidation_jobs SET status = 'pending' WHERE status = 'running'"
            ).rowcount

    def _load_job(self, connection: Connection[Row], row: Row) -> ConsolidationJob:
        source = self._load_turn_row(connection.execute(
            "SELECT * FROM turns WHERE turn_seq = %s", (row["source_turn_seq"],),
        ).fetchone())
        assistant = self._load_turn_row(connection.execute(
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
