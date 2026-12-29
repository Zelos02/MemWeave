"""Shared SQL fragments, row decoders and PostgreSQL query filters."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4 as uuid4

from memweave.schemas import (
    AuditLog,
    CoreBlock,
    EntityDossier,
    EntityDossierSummary,
    Memory,
    Scope,
    SessionScene,
    SessionSceneSummary,
    Turn,
)
from memweave.storage.base import validate_snapshot
from memweave.storage.lexical import _terms, index_terms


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


def _turn_filter(
    scope: Scope, before_seq: int | None, as_of: datetime | None, *,
    now: Callable[[datetime | None], datetime] = _timestamp,
) -> tuple[str, list]:
    conditions = [_TURN_SCOPE_MATCH]
    parameters = list(_scope_values(scope)[:4])
    if before_seq is not None:
        conditions.append("t.turn_seq < %s")
        parameters.append(before_seq)
    if as_of is not None:
        conditions.append("t.created_at <= %s")
        parameters.append(now(as_of))
    return " AND ".join(conditions), parameters


def _temporal_filter(
    scope: Scope, before_seq: int | None, as_of: datetime | None, *, anchor: bool = False,
    now: Callable[[datetime | None], datetime] = _timestamp,
) -> tuple[str, list]:
    conditions = ["s.tenant_id = %s AND s.user_id = %s AND s.project_id = %s AND s.task_id = %s"]
    parameters = list(_scope_values(scope)[:4])
    if before_seq is not None:
        conditions.append("s.source_turn_seq < %s")
        parameters.append(before_seq)
    memory_cutoff = ""
    if as_of is not None:
        stamp = now(as_of)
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
    *,
    now: Callable[[datetime | None], datetime] = _timestamp,
) -> tuple[str, list]:
    validate_snapshot(query_mode, as_of)
    conditions = [_VISIBILITY, "NOT m.is_tombstone"]
    parameters = list(_scope_values(scope))
    if query_mode == "current":
        conditions.append("m.status = 'active'")
    elif query_mode == "as_of":
        timestamp = now(as_of)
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
