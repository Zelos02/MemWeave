"""Ephemeral cosine indexes for small offline workloads."""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from threading import RLock

from memweave.schemas import (
    Episode, EpisodeVectorHit, Memory, SceneVectorHit, Scope, SessionScene,
    Turn, TurnVectorHit, VectorHit,
)

_Task = tuple[str, str, str, str]
_Values = tuple[float, ...]


def _task(item) -> _Task:
    return item.tenant_id, item.user_id, item.project_id, item.task_id


def _vector(values: Sequence[float]) -> tuple[_Values, _Values]:
    if not values or any(isinstance(x, bool) or not isinstance(x, (float, int)) for x in values):
        raise ValueError("Expected a non-empty numeric embedding")
    try:
        raw = tuple(map(float, values))
    except OverflowError as exc:
        raise ValueError("Expected finite embedding values") from exc
    if not all(map(math.isfinite, raw)):
        raise ValueError("Expected finite embedding values")
    # Scaling first avoids overflow with finite components close to float.max.
    scale = max(map(abs, raw))
    if scale == 0:
        return raw, ()
    scaled = tuple(x / scale for x in raw)
    norm = math.hypot(*scaled)
    return raw, tuple(x / norm for x in scaled)


@dataclass(frozen=True, slots=True)
class _Point:
    raw: _Values
    unit: _Values
    session: str
    visibility: str
    version: int

    def visible(self, task: _Task, target: _Task, session: str) -> bool:
        if task[:2] != target[:2]:
            return False
        return self.visibility == "user" or (
            task == target and (
                self.visibility == "task" or self.visibility == "session" and self.session == session
            )
        )


class InMemoryVectorStore:
    """Copy on ingestion and retrieval. A rebuild publishes a single validated batch."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._indexes: dict[str, dict[tuple[_Task, str], _Point]] = {
            kind: {} for kind in ("memory", "turn", "episode", "scene")
        }

    def _write(self, kind, entries, dimension=None, *, replace=False) -> int:
        if dimension is not None and (type(dimension) is not int or dimension < 1):
            raise ValueError("The embedding dimension must be positive")
        batch = {}
        count = 0
        for item, values in entries:
            raw, unit = _vector(values)
            if dimension is None:
                dimension = len(raw)
            if len(raw) != dimension:
                raise ValueError("Embeddings have inconsistent dimensions")
            # Turns, episodes and scenes are task-wide, including other sessions.
            is_memory = kind == "memory"
            batch[_task(item), getattr(item, kind + "_id")] = _Point(
                raw, unit, item.session_id, item.visibility if is_memory else "task",
                item.version if is_memory else 0,
            )
            count += 1
        with self._lock:
            if replace:
                self._indexes[kind] = batch
            else:
                self._indexes[kind].update(batch)
        return count

    def _search(self, kind, scope, vector, limit):
        _, query = _vector(vector)
        if not query or limit <= 0:
            return []
        target = _task(scope)
        with self._lock:
            candidates = [
                (key, point) for (task, key), point in self._indexes[kind].items()
                if len(point.unit) == len(query) and point.visible(task, target, scope.session_id)
            ]
        scores = []
        for key, point in candidates:
            score = math.fsum(x * y for x, y in zip(query, point.unit, strict=True))
            scores.append((key, min(1.0, max(-1.0, score)), point.version))
        scores.sort(key=lambda row: (-row[1], row[0]))
        return scores[:limit]

    def _has(self, kind, scope):
        with self._lock:
            index = self._indexes[kind]
            if scope is None:
                return bool(index)
            target = _task(scope)
            return any(task == target for task, _ in index)

    def _get(self, kind, scope, ids):
        task = _task(scope)
        with self._lock:
            index = self._indexes[kind]
            return {key: list(index[task, key].raw) for key in ids if (task, key) in index}

    def _delete(self, kind, scope, ids):
        task = _task(scope)
        with self._lock:
            for key in ids:
                self._indexes[kind].pop((task, key), None)

    def upsert(self, memory: Memory, vector: list[float]) -> None:
        self._write("memory", [(memory, vector)])

    def search(self, scope: Scope, vector: list[float], limit: int) -> list[VectorHit]:
        return [VectorHit(memory_id=key, version=version, score=score)
                for key, score, version in self._search("memory", scope, vector, limit)]

    def rebuild(self, entries: Iterable[tuple[Memory, list[float]]], dimension: int | None) -> int:
        return self._write("memory", entries, dimension, replace=True)

    def upsert_turn(self, turn: Turn, vector: list[float]) -> None:
        self.upsert_turns([(turn, vector)])

    def upsert_turns(self, entries: Iterable[tuple[Turn, list[float]]]) -> int:
        return self._write("turn", entries)

    def search_turns(self, scope: Scope, vector: list[float], limit: int) -> list[TurnVectorHit]:
        return [TurnVectorHit(turn_id=key, score=score)
                for key, score, _ in self._search("turn", scope, vector, limit)]

    def rebuild_turns(self, entries: Iterable[tuple[Turn, list[float]]], dimension: int | None) -> int:
        return self._write("turn", entries, dimension, replace=True)

    def has_turn_vectors(self, scope: Scope | None = None) -> bool:
        return self._has("turn", scope)

    def get_turn_vectors(self, scope: Scope, turn_ids: Sequence[str]) -> dict[str, list[float]]:
        return self._get("turn", scope, turn_ids)

    def upsert_episodes(self, entries: Iterable[tuple[Episode, list[float]]]) -> int:
        return self._write("episode", entries)

    def search_episodes(self, scope: Scope, vector: list[float], limit: int) -> list[EpisodeVectorHit]:
        return [EpisodeVectorHit(episode_id=key, score=score)
                for key, score, _ in self._search("episode", scope, vector, limit)]

    def rebuild_episodes(self, entries: Iterable[tuple[Episode, list[float]]], dimension: int | None) -> int:
        return self._write("episode", entries, dimension, replace=True)

    def has_episode_vectors(self, scope: Scope | None = None) -> bool:
        return self._has("episode", scope)

    def get_episode_vectors(self, scope: Scope, episode_ids: Sequence[str]) -> dict[str, list[float]]:
        return self._get("episode", scope, episode_ids)

    def delete_episodes(self, scope: Scope, episode_ids: Sequence[str]) -> None:
        self._delete("episode", scope, episode_ids)

    def upsert_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]]) -> int:
        return self._write("scene", entries)

    def search_scenes(self, scope: Scope, vector: list[float], limit: int) -> list[SceneVectorHit]:
        return [SceneVectorHit(scene_id=key, score=score)
                for key, score, _ in self._search("scene", scope, vector, limit)]

    def rebuild_scenes(self, entries: Iterable[tuple[SessionScene, list[float]]], dimension: int | None) -> int:
        return self._write("scene", entries, dimension, replace=True)

    def has_scene_vectors(self, scope: Scope | None = None) -> bool:
        return self._has("scene", scope)

    def get_scene_vectors(self, scope: Scope, scene_ids: Sequence[str]) -> dict[str, list[float]]:
        return self._get("scene", scope, scene_ids)

    def delete_scenes(self, scope: Scope, scene_ids: Sequence[str]) -> None:
        self._delete("scene", scope, scene_ids)

    def close(self) -> None:
        with self._lock:
            for index in self._indexes.values():
                index.clear()
