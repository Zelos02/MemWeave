"""Entity edges, dossiers and session scenes."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime
from time import perf_counter
from typing import TYPE_CHECKING

from memweave.core.entities import extract_local_entities
from memweave.schemas import (
    DirtyEntity,
    DirtySession,
    EntityDossier,
    EntityDossierSummary,
    EntityEdge,
    EntityMention,
    GraphEdgeProjection,
    Memory,
    MemoryWrite,
    Scope,
    SessionScene,
    SessionSceneSummary,
    TargetKind,
    Turn,
)
from memweave.storage.base import (
    InvalidSourceTurn,
    REJECTED_EVENT,
    SEEDED_ENTITY_NEIGHBOR_LIMIT,
    TURN_WHITESPACE,
    unique_entity_mentions,
)
from .pg_helpers import (
    Row,
    _TURN_SCOPE_MATCH,
    _TASK_MEMORY_SOURCE,
    _scope_values,
    _scope_key,
    _load_dossier,
    _load_scene,
    _indexed_terms,
    _search_terms,
)

if TYPE_CHECKING:
    from psycopg import Connection


class PostgresEntitiesMixin:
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
                ((str(self._uuid4()), scope_key, *task, m.canonical_name, m.norm_key, m.entity_type) for m in mentions),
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
        stamp = self._now()
        dossier_id = str(self._uuid4())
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
        stamp = self._now()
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
        stamp = self._now()
        scene_id = str(self._uuid4())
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
        return [self._load_turn_row(row) for row in rows]

    def mark_session_scenes_dirty(self, scope: Scope, session_ids: Sequence[str]) -> int:
        ordered = list(dict.fromkeys(sid.strip() for sid in session_ids if sid and sid.strip()))
        if not ordered:
            return 0
        task = _scope_values(scope)[:4]
        stamp = self._now()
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
        return [self._load_memory_row(row) for row in rows]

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
