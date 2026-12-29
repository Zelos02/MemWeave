"""Rebuildable pgvector indexes for the PostgreSQL authority."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from memweave.schemas import (
    Episode,
    EpisodeVectorHit,
    Memory,
    SceneVectorHit,
    Scope,
    SessionScene,
    Turn,
    TurnVectorHit,
    VectorHit,
)
from .pg_helpers import (
    Row,
    _TURN_SCOPE_MATCH,
    _EPISODE_SCOPE_MATCH,
    _SCENE_SCOPE_MATCH,
    _VISIBILITY,
    _scope_values,
    _VECTOR_TABLES,
    _index_dimension,
)

if TYPE_CHECKING:
    from psycopg import Connection
    from .pg_store import PostgresRepository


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
