"""Build a fresh Phase 2a authority from an immutable raw transcript cache.

This module deliberately copies only authoritative turns and the raw-turn Qdrant
generation. Historical memories, memory vectors, graph rows, temporal rows,
episodes, summaries and old consolidation receipts are excluded. The copied
authority keeps the original turn IDs and sequence numbers so the existing raw
vectors remain addressable without replaying the benchmark transcript.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from memweave.storage.lexical import index_terms
from memweave.storage.sqlite_store import SQLiteRepository


_TURN_COLUMNS = (
    "turn_seq", "turn_id", "tenant_id", "user_id", "project_id", "task_id", "session_id",
    "role", "content", "token_count", "created_at",
)
_JOB_COLUMNS = ("job_id", "turn_id", "source_turn_seq", "status", "attempts", "created_at", "agent_id")


@dataclass(frozen=True)
class RawCopyReport:
    source_turns: int
    copied_turns: int
    source_users: int
    source_assistants: int
    source_sessions: int
    copied_sessions: int
    pending_jobs: int
    source_vector_files_sha256: str
    copied_vector_files_sha256: str
    source_vector_point_count: int
    copied_vector_point_count: int
    source_memory_rows: int
    copied_memory_rows: int
    source_completed_jobs: int
    copied_pending_jobs: int


def _tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    if not root.is_dir():
        raise ValueError(f"Missing raw-turn vector directory: {root}")
    files = sorted(path for path in root.rglob("*") if path.is_file() and path.name not in {".lock"})
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
    return digest.hexdigest()


def _vector_point_count(root: Path) -> int:
    files = sorted(root.rglob("storage.sqlite"))
    if len(files) != 1:
        raise ValueError(f"Expected one Qdrant raw-turn storage database under {root}")
    with closing(sqlite3.connect(files[0].resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        return connection.execute("SELECT COUNT(*) FROM points").fetchone()[0]


def _immutable_source(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    return sqlite3.connect(resolved.as_uri() + "?mode=ro&immutable=1", uri=True)


def _raw_rows(source_db: Path) -> list[sqlite3.Row]:
    with closing(_immutable_source(source_db)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT * FROM turns ORDER BY turn_seq").fetchall()
    if not rows:
        raise ValueError("The source authority contains no turns")
    expected_seq = list(range(1, len(rows) + 1))
    if [row["turn_seq"] for row in rows] != expected_seq:
        raise ValueError("The source turn sequence is not contiguous")
    if len({row["turn_id"] for row in rows}) != len(rows):
        raise ValueError("The source authority contains duplicate turn IDs")
    if any(row["role"] not in {"user", "assistant"} for row in rows):
        raise ValueError("The source authority contains an unsupported turn role")
    return rows


def _validate_pairs(rows: list[sqlite3.Row]) -> tuple[list[sqlite3.Row], dict[int, sqlite3.Row]]:
    by_seq = {row["turn_seq"]: row for row in rows}
    users = [row for row in rows if row["role"] == "user"]
    assistants = [row for row in rows if row["role"] == "assistant"]
    if len(users) != len(assistants):
        raise ValueError("Every source user turn must have one paired assistant row")
    for user in users:
        assistant = by_seq.get(user["turn_seq"] + 1)
        if assistant is None or assistant["role"] != "assistant" or assistant["session_id"] != user["session_id"]:
            raise ValueError(f"Source turn {user['turn_id']} has no contiguous assistant pair")
    return users, {user["turn_seq"]: by_seq[user["turn_seq"] + 1] for user in users}


def _source_counts(source_db: Path) -> tuple[int, int]:
    with closing(_immutable_source(source_db)) as connection:
        memory_rows = connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        completed_jobs = connection.execute("SELECT COUNT(*) FROM consolidation_jobs WHERE status = 'done'").fetchone()[0]
    return memory_rows, completed_jobs


def copy_raw_authority(
    source_db: Path,
    source_raw_turn_vectors: Path,
    destination_db: Path,
    destination_qdrant_root: Path,
    *,
    expected_turn_count: int | None = 838,
    expected_user_count: int | None = 419,
    expected_session_count: int | None = 19,
) -> RawCopyReport:
    """Copy exact raw turns and raw-turn vectors into a new derived authority.

    The destination paths must not exist. The source database and vector
    directory are opened or hashed read-only. The result starts with one pending
    consolidation job per original user turn and no historical memory rows.
    """
    source_db, source_raw_turn_vectors = source_db.resolve(), source_raw_turn_vectors.resolve()
    destination_db, destination_qdrant_root = destination_db.resolve(), destination_qdrant_root.resolve()
    if destination_db.exists() or destination_qdrant_root.exists():
        raise FileExistsError("Phase 2a destinations must be fresh and empty")
    if destination_db == source_db or destination_qdrant_root == source_raw_turn_vectors:
        raise ValueError("Phase 2a destination cannot alias an immutable source")

    rows = _raw_rows(source_db)
    users, assistants = _validate_pairs(rows)
    source_sessions = len({row["session_id"] for row in rows})
    if expected_turn_count is not None and len(rows) != expected_turn_count:
        raise ValueError(f"Expected {expected_turn_count} source turns, found {len(rows)}")
    if expected_user_count is not None and len(users) != expected_user_count:
        raise ValueError(f"Expected {expected_user_count} source user turns, found {len(users)}")
    if expected_session_count is not None and source_sessions != expected_session_count:
        raise ValueError(f"Expected {expected_session_count} source sessions, found {source_sessions}")
    source_memory_rows, source_completed_jobs = _source_counts(source_db)
    source_vector_sha = _tree_sha256(source_raw_turn_vectors)
    source_vector_points = _vector_point_count(source_raw_turn_vectors)
    if source_vector_points != len(users):
        raise ValueError(f"Raw-turn vector point count {source_vector_points} does not match user turns {len(users)}")

    destination_db.parent.mkdir(parents=True, exist_ok=True)
    repository = SQLiteRepository(destination_db)
    repository.initialize()
    try:
        with repository._connection(write=True) as connection:
            connection.executemany(
                """INSERT INTO turns (turn_seq, turn_id, tenant_id, user_id, project_id, task_id, session_id,
                                      role, content, token_count, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [tuple(row[column] for column in _TURN_COLUMNS) for row in rows],
            )
            connection.executemany(
                "INSERT INTO turns_fts (rowid, turn_id, lexemes, identifiers) VALUES (?, ?, ?, ?)",
                [(row["turn_seq"], row["turn_id"], *index_terms(row["content"])) for row in rows],
            )
            jobs = []
            for user in users:
                assistant = assistants[user["turn_seq"]]
                job_id = str(uuid5(NAMESPACE_URL, f"memweave-phase2a-job/{user['turn_id']}"))
                jobs.append((job_id, assistant["turn_id"], user["turn_seq"], "pending", 0,
                             assistant["created_at"], "context_manager"))
            connection.executemany(
                """INSERT INTO consolidation_jobs
                   (job_id, turn_id, source_turn_seq, status, attempts, created_at, agent_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""", jobs,
            )
            connection.execute("PRAGMA user_version = 7")
    finally:
        repository.close()

    destination_qdrant_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_raw_turn_vectors, destination_qdrant_root / "turns", ignore=shutil.ignore_patterns(".lock"))
    copied_vector_dir = destination_qdrant_root / "turns"
    copied_vector_sha = _tree_sha256(copied_vector_dir)
    copied_vector_points = _vector_point_count(copied_vector_dir)
    with closing(sqlite3.connect(destination_db.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        copied_rows = connection.execute("SELECT * FROM turns ORDER BY turn_seq").fetchall()
        copied_turns = len(copied_rows)
        copied_users = sum(1 for row in copied_rows if row["role"] == "user")
        copied_assistants = sum(1 for row in copied_rows if row["role"] == "assistant")
        copied_sessions = len({row["session_id"] for row in copied_rows})
        pending_jobs = connection.execute("SELECT COUNT(*) FROM consolidation_jobs WHERE status = 'pending'").fetchone()[0]
        copied_memory_rows = connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        exact_match = [tuple(row[col] for col in _TURN_COLUMNS) for row in copied_rows] == [
            tuple(row[col] for col in _TURN_COLUMNS) for row in rows
        ]
    report = RawCopyReport(
        source_turns=len(rows), copied_turns=copied_turns, source_users=len(users), source_assistants=len(assistants),
        source_sessions=source_sessions, copied_sessions=copied_sessions,
        pending_jobs=pending_jobs, source_vector_files_sha256=source_vector_sha,
        copied_vector_files_sha256=copied_vector_sha, source_vector_point_count=source_vector_points,
        copied_vector_point_count=copied_vector_points, source_memory_rows=source_memory_rows,
        copied_memory_rows=copied_memory_rows, source_completed_jobs=source_completed_jobs,
        copied_pending_jobs=pending_jobs,
    )
    if (not exact_match or report.copied_turns != report.source_turns or copied_users != len(users)
            or copied_assistants != len(assistants) or copied_sessions != source_sessions
            or pending_jobs != len(users) or report.copied_memory_rows != 0
            or copied_vector_sha != source_vector_sha or copied_vector_points != source_vector_points):
        raise RuntimeError(f"Phase 2a raw authority verification failed: {report}")
    return report


def verify_raw_turn_vectors_unchanged(vector_dir: Path, expected_sha256: str, expected_points: int) -> dict:
    current_sha = _tree_sha256(vector_dir)
    current_points = _vector_point_count(vector_dir)
    return {
        "sha256_before": expected_sha256,
        "sha256_after": current_sha,
        "sha256_match": current_sha == expected_sha256,
        "point_count_before": expected_points,
        "point_count_after": current_points,
        "point_count_match": current_points == expected_points,
    }


def report_json(report: RawCopyReport) -> str:
    return json.dumps(report.__dict__, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
