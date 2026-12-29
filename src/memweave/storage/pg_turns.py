"""Turn ingestion, episode storage and scoped turn retrieval."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from memweave.schemas import Episode, EventDetails, MemoryDraft, Scope, Turn
from memweave.storage.base import (
    InvalidSourceTurn,
    MemoryWriteResult,
    REJECTED_EVENT,
    TURN_WHITESPACE,
    new_job_id,
    validate_episode_sources,
    validate_snapshot,
)
from memweave.storage.lexical import english_words, merge_lexical_hits
from .pg_helpers import (
    Row,
    _SCOPE_MATCH,
    _TURN_SCOPE_MATCH,
    _EPISODE_SCOPE_MATCH,
    _EPISODE_COLUMNS,
    _INDEX_TURN,
    _INDEX_STEMS,
    _scope_values,
    _scope_key,
    _turn_filter,
    _indexed_terms,
    _search_terms,
)

if TYPE_CHECKING:
    from psycopg import Connection


class PostgresTurnsMixin:
    def _insert_turn(
        self,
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
            (str(self._uuid4()), *_scope_values(scope), role, content, token_count, timestamp,
             json.dumps(list(source_turn_ids))),
        ).fetchone()
        connection.execute(_INDEX_TURN, (row["turn_seq"], _indexed_terms(content)))
        connection.execute(_INDEX_STEMS, (row["turn_seq"], " ".join(english_words(content))))
        return self._load_turn_row(row)

    def append_user_turn(self, scope: Scope, content: str, token_count: int) -> Turn:
        with self._connection(write=True) as connection:
            return self._insert_turn(connection, scope, "user", content, token_count, self._now())

    def ingest_agent_event(
        self, scope: Scope, draft: MemoryDraft, token_count: int, *, details: EventDetails | None = None,
    ) -> tuple[Turn, MemoryWriteResult]:
        with self._connection(write=True) as connection:
            self._lock(connection, "memory", _scope_key(scope, draft.visibility))
            if replay := self._replay_event(connection, scope, details):
                return replay
            turn = self._insert_turn(connection, scope, "user", draft.content, token_count, self._now())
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
                return self._load_turn_row(existing)
            visible_sources = []
            if source_turn_ids:
                rows = self._visible_turn_rows(connection, scope, list(dict.fromkeys(source_turn_ids)),
                                               source_turn.turn_seq + 1, None)
                visible_sources = [row["turn_id"] for row in rows]
            timestamp = self._now()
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
        return [self._load_turn_row(row) for row in reversed(rows)]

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
            parameters += (self._now(as_of),)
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
        return [self._load_turn_row(row) for row in rows]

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
        return [self._load_turn_row(row) for row in rows]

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
            sequences = validate_episode_sources(scope, episodes, map(self._load_turn_row, turns))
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
                          episode.end_turn_seq, self._now(episode.created_at), episode.content, episode.token_count)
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

    def get_source_turns(self, scope: Scope, turn_ids: Sequence[str]) -> list[Turn]:
        return self.get_visible_turns(scope, turn_ids)

    def iter_turns(self) -> list[Turn]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM turns ORDER BY turn_seq").fetchall()
        return [self._load_turn_row(row) for row in rows]

    def list_task_turns(self, scope: Scope) -> list[Turn]:
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT t.* FROM turns t WHERE {_TURN_SCOPE_MATCH} ORDER BY t.turn_seq",
                _scope_values(scope)[:4],
            ).fetchall()
        return [self._load_turn_row(row) for row in rows if row["content"].strip()]

    def get_visible_turns(
        self, scope: Scope, turn_ids: Sequence[str], *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> list[Turn]:
        validate_snapshot(None, as_of)
        if not turn_ids:
            return []
        with self._connection() as connection:
            rows = self._visible_turn_rows(connection, scope, turn_ids, before_seq, as_of)
        return [self._load_turn_row(row) for row in rows]

    def _visible_turn_rows(
        self,
        connection: Connection[Row], scope: Scope, turn_ids: Sequence[str], before_seq: int | None,
        as_of: datetime | None,
    ) -> list[Row]:
        where, parameters = _turn_filter(scope, before_seq, as_of, now=self._now)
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
        where, parameters = _turn_filter(scope, None, as_of, now=self._now)
        time_limit = "AND prior.created_at <= %s" if as_of is not None else ""
        cutoff = [self._now(as_of)] if as_of is not None else []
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
        return {row["target_id"]: self._load_turn_row(row) for row in rows}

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
        where, parameters = _turn_filter(scope, before_seq, as_of, now=self._now)
        neighbor_where = """n.tenant_id = t.tenant_id AND n.user_id = t.user_id
            AND n.project_id = t.project_id AND n.task_id = t.task_id
            AND n.session_id = t.session_id AND btrim(n.content, %s) <> ''"""
        neighbor_parameters: list[str | int | datetime] = [TURN_WHITESPACE]
        if before_seq is not None:
            neighbor_where += " AND n.turn_seq < %s"
            neighbor_parameters.append(before_seq)
        if as_of is not None:
            neighbor_where += " AND n.created_at <= %s"
            neighbor_parameters.append(self._now(as_of))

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
                neighbors.append(self._load_turn_row(row))
        return dict(adjacent)

    def has_prior_turns(
        self, scope: Scope, *, before_seq: int | None = None, as_of: datetime | None = None,
    ) -> bool:
        where, parameters = _turn_filter(scope, before_seq, as_of, now=self._now)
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

    def _inactive_source_ids(self, connection: Connection[Row], scope: Scope, turn_ids: Sequence[str], *, as_of=None) -> set[str]:
        current = "m.status = 'active'"
        cutoff = ()
        if as_of is not None:
            current = "m.valid_from <= %s AND (m.valid_to IS NULL OR m.valid_to > %s)"
            cutoff = (self._now(as_of), self._now(as_of))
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
