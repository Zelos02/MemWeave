"""Derived Qdrant index in an embedded directory or on a standalone server."""

from __future__ import annotations

import logging
import math
import re
import shutil
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path
from pickle import UnpicklingError
from threading import RLock
from typing import TYPE_CHECKING
from uuid import uuid4

import portalocker

from memweave.schemas import (
    Episode, EpisodeVectorHit, Memory, SceneVectorHit, Scope, SessionScene, Turn, TurnVectorHit, VectorHit,
)


MISSING_DRIVER = "Install memweave-ai[qdrant] to use Qdrant vector storage"


def _driver():
    try:
        import qdrant_client.models
    except ImportError as exc:
        raise RuntimeError(MISSING_DRIVER) from exc
    return qdrant_client


if TYPE_CHECKING:
    from qdrant_client import QdrantClient, models
else:
    def QdrantClient(**options):
        """Lazy factory shared by the embedded and server adapters."""
        return _driver().QdrantClient(**options)


_COLLECTION = "memories"
_TURNS_COLLECTION = "turns"
_EPISODES_COLLECTION = "episodes"
_SCENES_COLLECTION = "scenes"
_TASK_SCOPE_FIELDS = ("tenant_id", "user_id", "project_id", "task_id")
_BATCH_SIZE = 256
_GENERATION = re.compile(r"index-(?:initial|[0-9a-f]{32})")
_LOG = logging.getLogger(__name__)


def _match(key: str, value: str) -> models.FieldCondition:
    return _driver().models.FieldCondition(key=key, match=_driver().models.MatchValue(value=value))


def _scope_filter(scope: Scope) -> models.Filter:
    task = [_match("project_id", scope.project_id), _match("task_id", scope.task_id)]
    return _driver().models.Filter(
        must=[_match("tenant_id", scope.tenant_id), _match("user_id", scope.user_id)],
        should=[
            _match("visibility", "user"),
            _driver().models.Filter(must=[*task, _match("visibility", "task")]),
            _driver().models.Filter(
                must=[*task, _match("visibility", "session"), _match("session_id", scope.session_id)]
            ),
        ],
    )


def _turn_scope_filter(scope: Scope) -> models.Filter:
    return _driver().models.Filter(must=[_match(field, getattr(scope, field)) for field in _TASK_SCOPE_FIELDS])


def _validate_vector(vector: list[float]) -> None:
    if not vector or any(not math.isfinite(value) for value in vector):
        raise ValueError("The embedding must be a nonempty, finite vector")


def _point(memory: Memory, vector: list[float]) -> models.PointStruct:
    _validate_vector(vector)
    return _driver().models.PointStruct(
        id=memory.memory_id,
        vector=vector,
        payload={
            "tenant_id": memory.tenant_id,
            "user_id": memory.user_id,
            "project_id": memory.project_id,
            "task_id": memory.task_id,
            "session_id": memory.session_id,
            "visibility": memory.visibility,
            "version": memory.version,
        },
    )


def _turn_point(turn: Turn, vector: list[float]) -> models.PointStruct:
    _validate_vector(vector)
    return _driver().models.PointStruct(
        id=turn.turn_id, vector=vector,
        payload={field: getattr(turn, field) for field in (*_TASK_SCOPE_FIELDS, "session_id", "turn_seq")},
    )


def _episode_point(episode: Episode, vector: list[float]) -> models.PointStruct:
    _validate_vector(vector)
    return _driver().models.PointStruct(
        id=episode.episode_id,
        vector=vector,
        payload={field: getattr(episode, field) for field in (*_TASK_SCOPE_FIELDS, "session_id")},
    )


def _scene_point(scene: SessionScene, vector: list[float]) -> models.PointStruct:
    _validate_vector(vector)
    return _driver().models.PointStruct(
        id=scene.scene_id,
        vector=vector,
        payload={field: getattr(scene, field) for field in (*_TASK_SCOPE_FIELDS, "session_id")},
    )


class _QdrantIndex:
    def __init__(
        self, path: Path | str, collection: str, remote_client: QdrantClient | None,
    ):
        self._mutex = RLock()
        self._remote = remote_client is not None
        self._collection = collection
        self._lease = None
        if remote_client is not None:
            self._client = remote_client
            return
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lease = self.path.with_name(f"{self.path.name}.memweave.lock").open("a+b")
        try:
            # The SDK reads local metadata before acquiring its own directory lock.
            portalocker.lock(self._lease, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except portalocker.exceptions.LockException as error:
            self._lease.close()
            raise RuntimeError(
                f"Qdrant directory {self.path} already belongs to another MemWeave instance. "
                "Run the server with one worker for each local index directory."
            ) from error
        try:
            self.path.mkdir(exist_ok=True)
            self._marker = self.path / "active-index"
            self._active_path = self._read_active_path()
            self._client = self._open_client(self._active_path) if self._active_path else None
        except BaseException:
            self._lease.close()
            raise

    def _read_active_path(self) -> Path | None:
        try:
            name = self._marker.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            name = "index-initial"
        except UnicodeDecodeError:
            name = ""
        if not _GENERATION.fullmatch(name) or (self.path / name).resolve().parent != self.path:
            _LOG.error("The local vector index pointer is unreadable at %s", self._marker)
            return None
        return self.path / name

    @staticmethod
    def _open_client(path: Path) -> QdrantClient | None:
        try:
            return QdrantClient(path=str(path), force_disable_check_same_thread=True)
        except (ValueError, AttributeError, KeyError, TypeError, EOFError, UnpicklingError):
            _LOG.exception("The local vector index is unreadable at %s", path)
        except sqlite3.DatabaseError as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            _LOG.exception("The local vector index is corrupt at %s", path)
        return None

    def _require_client(self) -> QdrantClient:
        if self._client is None:
            raise RuntimeError("The Qdrant index is closed or must be rebuilt from authoritative storage")
        return self._client

    @staticmethod
    def _create_collection(client: QdrantClient, dimension: int, name: str) -> None:
        client.create_collection(
            collection_name=name,
            vectors_config=_driver().models.VectorParams(size=dimension, distance=_driver().models.Distance.COSINE),
        )

    def upsert(self, points: list[models.PointStruct], dimension: int) -> None:
        with self._mutex:
            client = self._require_client()
            if self._remote:
                if self._remote_target(client) is None:
                    self._rebuild_remote([], dimension, initialize=True)
            elif not client.collection_exists(self._collection):
                self._create_collection(client, dimension, self._collection)
            for start in range(0, len(points), _BATCH_SIZE):
                client.upsert(self._collection, points=points[start:start + _BATCH_SIZE], wait=True)

    def _exists(self, client: QdrantClient) -> bool:
        return self._remote_target(client) is not None if self._remote else client.collection_exists(self._collection)

    def search(
        self, query_filter: models.Filter, vector: list[float], limit: int, *, with_payload: list[str] | bool,
    ) -> list[models.ScoredPoint]:
        with self._mutex:
            client = self._client
            if client is None or not self._exists(client):
                return []
            return client.query_points(
                self._collection, query=vector, query_filter=query_filter, limit=limit, with_payload=with_payload,
            ).points

    def has_points(self, scope_filter: models.Filter | None) -> bool:
        with self._mutex:
            client = self._client
            return bool(client is not None and self._exists(client) and client.count(
                self._collection, count_filter=scope_filter, exact=True,
            ).count)

    def vectors(self, scope_filter: models.Filter, point_ids: Sequence[str]) -> dict[str, list[float]]:
        ids = list(dict.fromkeys(point_ids))
        with self._mutex:
            client = self._client
            if client is None or not ids or not self._exists(client):
                return {}
            vectors = {}
            for start in range(0, len(ids), _BATCH_SIZE):
                chunk = ids[start:start + _BATCH_SIZE]
                points, _ = client.scroll(
                    self._collection, limit=len(chunk), with_payload=False, with_vectors=True,
                    scroll_filter=_driver().models.Filter(must=[*scope_filter.must, _driver().models.HasIdCondition(has_id=chunk)]),
                )
                vectors.update((str(point.id), point.vector) for point in points if isinstance(point.vector, list))
            return vectors

    def delete(self, scope_filter: models.Filter, point_ids: Sequence[str]) -> None:
        ids = list(dict.fromkeys(point_ids))
        with self._mutex:
            client = self._client
            if client is None or not ids or not self._exists(client):
                return
            for start in range(0, len(ids), _BATCH_SIZE):
                condition = _driver().models.HasIdCondition(has_id=ids[start:start + _BATCH_SIZE])
                selector = _driver().models.FilterSelector(filter=_driver().models.Filter(must=[*scope_filter.must, condition]))
                client.delete(self._collection, points_selector=selector, wait=True)

    def rebuild(self, points: list[models.PointStruct], dimension: int | None) -> None:
        with self._mutex:
            if self._remote:
                self._rebuild_remote(points, dimension)
                return
            if self._lease.closed:
                raise RuntimeError("The local vector index is closed")
            previous_path = self._active_path
            had_client = self._client is not None
            if self._client is not None:
                self._client.close()
                self._client = None
            # A fresh directory supports dimension changes and avoids reusing a
            # deleted collection's SQLite file while Windows still holds it open.
            path = self.path / f"index-{uuid4().hex}"
            client = None
            try:
                client = self._open_client(path)
                if client is None:
                    raise RuntimeError("Unable to open the fresh local vector index")
                if dimension is not None:
                    self._create_collection(client, dimension, self._collection)
                    for start in range(0, len(points), _BATCH_SIZE):
                        client.upsert(self._collection, points=points[start:start + _BATCH_SIZE], wait=True)
                staged = self._marker.with_suffix(".tmp")
                staged.write_text(path.name, encoding="ascii")
                staged.replace(self._marker)
            except BaseException:
                if client is not None:
                    client.close()
                self._remove_generation(path)
                if had_client and previous_path is not None:
                    self._client = self._open_client(previous_path)
                raise
            self._active_path, self._client = path, client
            if had_client and previous_path is not None:
                self._remove_generation(previous_path)

    def _remote_target(self, client: QdrantClient) -> str | None:
        return next(
            (item.collection_name for item in client.get_aliases().aliases if item.alias_name == self._collection),
            None,
        )

    def _rebuild_remote(
        self, points: list[models.PointStruct], dimension: int | None, *, initialize: bool = False,
    ) -> None:
        client = self._require_client()
        previous = self._remote_target(client)
        if initialize and previous:
            return
        if previous is None and client.collection_exists(self._collection):
            raise ValueError("QDRANT_COLLECTION is already used by a physical collection; select an unused alias")
        staged = None
        try:
            if dimension is not None:
                staged = f"{self._collection}__{uuid4().hex}"
                self._create_collection(client, dimension, staged)
                for start in range(0, len(points), _BATCH_SIZE):
                    client.upsert(staged, points=points[start:start + _BATCH_SIZE], wait=True)
                if initialize and self._remote_target(client):
                    self._remove_remote_generation(client, staged)
                    return
            actions = []
            if previous:
                actions.append(_driver().models.DeleteAliasOperation(delete_alias=_driver().models.DeleteAlias(alias_name=self._collection)))
            if staged:
                actions.append(_driver().models.CreateAliasOperation(create_alias=_driver().models.CreateAlias(
                    collection_name=staged, alias_name=self._collection,
                )))
            if actions:
                client.update_collection_aliases(change_aliases_operations=actions)
        except Exception:
            if staged:
                self._remove_remote_generation(client, staged)
            raise
        if previous:
            self._remove_remote_generation(client, previous)

    def _remove_remote_generation(self, client: QdrantClient, name: str) -> None:
        if not re.fullmatch(re.escape(self._collection) + r"__[0-9a-f]{32}", name):
            return
        try:
            if all(alias.collection_name != name for alias in client.get_aliases().aliases):
                client.delete_collection(name)
        except Exception:
            _LOG.warning("Could not remove unused remote Qdrant generation %s", name, exc_info=True)

    def _remove_generation(self, path: Path) -> None:
        resolved = path.resolve()
        if resolved != path or resolved.parent != self.path or not _GENERATION.fullmatch(resolved.name):
            return
        try:
            shutil.rmtree(resolved)
        except FileNotFoundError:
            pass
        except OSError:
            _LOG.warning("Could not remove unused vector index generation %s", path, exc_info=True)

    def close(self, *, close_client: bool = True) -> None:
        with self._mutex:
            try:
                if close_client and self._client is not None:
                    self._client.close()
            finally:
                self._client = None
                if self._lease is not None and not self._lease.closed:
                    self._lease.close()


def _points(entries, make_point, dimension: int | None) -> tuple[list[models.PointStruct], int | None]:
    points = []
    for source, vector in entries:
        if dimension is None:
            dimension = len(vector)
        if len(vector) != dimension:
            raise ValueError("Embeddings have inconsistent dimensions")
        points.append(make_point(source, vector))
    if dimension is not None and dimension < 1:
        raise ValueError("The embedding dimension must be positive")
    return points, dimension


class QdrantVectorStore:
    def __init__(
        self, path: Path | str = Path("data/qdrant"), *, url: str = "",
        api_key: str = "", collection: str = "memweave_memories",
    ):
        _driver()  # Fail before creating directories or acquiring a lease.
        self._remote = bool(url)
        if url and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", collection):
            raise ValueError("QDRANT_COLLECTION must be a collection alias of letters, digits, dashes or underscores")
        client = QdrantClient(url=url, api_key=api_key or None, timeout=10, check_compatibility=False) if url else None
        self._memories = _QdrantIndex(path, collection if url else _COLLECTION, client)
        if not url:
            self.path = self._memories.path
        try:
            # Independent local generations let each derived collection be rebuilt without rewriting the other.
            turns_path = self.path / "turns" if not url else path
            self._turns = _QdrantIndex(turns_path, f"{collection}_turns" if url else _TURNS_COLLECTION, client)
            try:
                episodes_path = self.path / "episodes" if not url else path
                self._episodes = _QdrantIndex(episodes_path, f"{collection}_episodes" if url else _EPISODES_COLLECTION, client)
                try:
                    scenes_path = self.path / "scenes" if not url else path
                    self._scenes = _QdrantIndex(scenes_path, f"{collection}_scenes" if url else _SCENES_COLLECTION, client)
                except BaseException:
                    self._episodes.close(close_client=not self._remote)
                    raise
            except BaseException:
                self._turns.close(close_client=not self._remote)
                raise
        except BaseException:
            self._memories.close()
            raise

    def upsert(self, memory: Memory, vector: list[float]) -> None:
        self._memories.upsert([_point(memory, vector)], len(vector))

    def search(self, scope: Scope, vector: list[float], limit: int) -> list[VectorHit]:
        return [
            VectorHit(memory_id=str(point.id), version=point.payload["version"], score=point.score)
            for point in self._memories.search(_scope_filter(scope), vector, limit, with_payload=["version"])
            if point.payload and type(point.payload.get("version")) is int
        ]

    def rebuild(self, entries: Iterable[tuple[Memory, list[float]]], dimension: int | None) -> int:
        points, dimension = _points(entries, _point, dimension)
        self._memories.rebuild(points, dimension)
        return len(points)

    def upsert_turn(self, turn: Turn, vector: list[float]) -> None:
        self._turns.upsert([_turn_point(turn, vector)], len(vector))

    def upsert_turns(self, entries: Iterable[tuple[Turn, list[float]]]) -> int:
        points, dimension = _points(entries, _turn_point, None)
        if points and dimension is not None:
            self._turns.upsert(points, dimension)
        return len(points)

    def search_turns(self, scope: Scope, vector: list[float], limit: int) -> list[TurnVectorHit]:
        if limit < 1 or not any(vector):
            return []
        _validate_vector(vector)
        return [
            TurnVectorHit(turn_id=str(point.id), score=point.score)
            for point in self._turns.search(_turn_scope_filter(scope), vector, limit, with_payload=False)
        ]

    def rebuild_turns(self, entries: Iterable[tuple[Turn, list[float]]], dimension: int | None) -> int:
        points, dimension = _points(entries, _turn_point, dimension)
        self._turns.rebuild(points, dimension)
        return len(points)

    def has_turn_vectors(self, scope: Scope | None = None) -> bool:
        return self._turns.has_points(_turn_scope_filter(scope) if scope is not None else None)

    def get_turn_vectors(self, scope: Scope, turn_ids: Sequence[str]) -> dict[str, list[float]]:
        return self._turns.vectors(_turn_scope_filter(scope), turn_ids)

    def upsert_episodes(self, entries: Iterable[tuple[Episode, list[float]]]) -> int:
        points, dimension = _points(entries, _episode_point, None)
        if points and dimension is not None:
            self._episodes.upsert(points, dimension)
        return len(points)

    def search_episodes(self, scope: Scope, vector: list[float], limit: int) -> list[EpisodeVectorHit]:
        if limit < 1 or not any(vector):
            return []
        _validate_vector(vector)
        return [
            EpisodeVectorHit(episode_id=str(point.id), score=point.score)
            for point in self._episodes.search(_turn_scope_filter(scope), vector, limit, with_payload=False)
        ]

    def rebuild_episodes(self, entries: Iterable[tuple[Episode, list[float]]], dimension: int | None) -> int:
        points, dimension = _points(entries, _episode_point, dimension)
        self._episodes.rebuild(points, dimension)
        return len(points)

    def has_episode_vectors(self, scope: Scope | None = None) -> bool:
        return self._episodes.has_points(_turn_scope_filter(scope) if scope is not None else None)

    def get_episode_vectors(self, scope: Scope, episode_ids: Sequence[str]) -> dict[str, list[float]]:
        return self._episodes.vectors(_turn_scope_filter(scope), episode_ids)

    def delete_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> None:
        self._episodes.delete(_turn_scope_filter(scope), episode_ids)

    def upsert_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]]) -> int:
        points, dimension = _points(entries, _scene_point, None)
        if points and dimension is not None:
            self._scenes.upsert(points, dimension)
        return len(points)

    def search_scenes(self, scope: Scope, vector: list[float], limit: int) -> list[SceneVectorHit]:
        if limit < 1 or not any(vector):
            return []
        _validate_vector(vector)
        return [
            SceneVectorHit(scene_id=str(point.id), score=point.score)
            for point in self._scenes.search(_turn_scope_filter(scope), vector, limit, with_payload=False)
        ]

    def rebuild_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]], dimension: int | None) -> int:
        points, dimension = _points(entries, _scene_point, dimension)
        self._scenes.rebuild(points, dimension)
        return len(points)

    def has_scene_vectors(self, scope: Scope | None = None) -> bool:
        return self._scenes.has_points(_turn_scope_filter(scope) if scope is not None else None)

    def get_scene_vectors(self, scope: Scope, scene_ids: Sequence[str]) -> dict[str, list[float]]:
        return self._scenes.vectors(_turn_scope_filter(scope), scene_ids)

    def delete_scenes(self, scope: Scope, scene_ids: Sequence[str]) -> None:
        self._scenes.delete(_turn_scope_filter(scope), scene_ids)

    def close(self) -> None:
        try:
            self._scenes.close(close_client=not self._remote)
        finally:
            try:
                self._episodes.close(close_client=not self._remote)
            finally:
                try:
                    self._turns.close(close_client=not self._remote)
                finally:
                    self._memories.close()
