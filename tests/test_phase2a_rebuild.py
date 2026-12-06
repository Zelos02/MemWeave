import sqlite3
from pathlib import Path

from eval.phase2a_rebuild import copy_raw_authority, verify_raw_turn_vectors_unchanged
from memweave.storage.sqlite_store import SQLiteRepository


def test_phase2a_copy_preserves_raw_turn_identity_and_vectors(tmp_path):
    source = tmp_path / "source.db"
    source_vectors = tmp_path / "source-qdrant" / "turns"
    repo = SQLiteRepository(source)
    repo.initialize()
    scope = dict(tenant_id="benchmark", user_id="corpus", project_id="locomo", task_id="conversation",
                 session_id="source-session")
    from memweave.schemas import Scope

    owner = Scope(**scope)
    rows = []
    for index in range(2):
        user = repo.append_user_turn(owner, f"Raw user {index}", 3)
        assistant = repo.finish_turn(owner, user, "", 0)
        rows.extend((user, assistant))
    repo.close()
    # Realistic local Qdrant generation layout with one point per user turn.
    generation = source_vectors / "index-initial" / "collection" / "turns"
    generation.mkdir(parents=True)
    with sqlite3.connect(generation / "storage.sqlite") as vector_db:
        vector_db.execute("CREATE TABLE points (id TEXT PRIMARY KEY, point BLOB)")
        vector_db.executemany(
            "INSERT INTO points (id, point) VALUES (?, ?)",
            [(rows[0].turn_id, b"v0"), (rows[2].turn_id, b"v1")],
        )

    destination = tmp_path / "fresh.db"
    destination_qdrant = tmp_path / "fresh-qdrant"
    report = copy_raw_authority(source, source_vectors, destination, destination_qdrant,
                                expected_turn_count=4, expected_user_count=2, expected_session_count=1)
    assert report.source_turns == report.copied_turns == 4
    assert report.source_users == report.pending_jobs == 2
    assert report.source_sessions == report.copied_sessions == 1
    assert report.source_memory_rows == report.copied_memory_rows == 0
    assert report.source_vector_files_sha256 == report.copied_vector_files_sha256
    assert report.source_vector_point_count == report.copied_vector_point_count == 2
    unchanged = verify_raw_turn_vectors_unchanged(
        destination_qdrant / "turns", report.copied_vector_files_sha256, report.copied_vector_point_count,
    )
    assert unchanged["sha256_match"] and unchanged["point_count_match"]
    with sqlite3.connect(destination) as db:
        assert db.execute("SELECT turn_id, turn_seq, session_id, role, content, created_at FROM turns ORDER BY turn_seq").fetchall() == [
            (turn.turn_id, turn.turn_seq, turn.session_id, turn.role, turn.content, turn.created_at.isoformat())
            for turn in rows
        ]
        assert db.execute("SELECT status, COUNT(*) FROM consolidation_jobs GROUP BY status").fetchall() == [("pending", 2)]
        assert db.execute("SELECT COUNT(*) FROM memory_sources").fetchone() == (0,)


def test_phase2a_copy_rejects_existing_destination(tmp_path):
    source = tmp_path / "source.db"
    source_vectors = tmp_path / "source-qdrant"
    repository = SQLiteRepository(source)
    repository.initialize()
    from memweave.schemas import Scope

    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    user = repository.append_user_turn(scope, "raw", 1)
    repository.finish_turn(scope, user, "", 0)
    repository.close()
    source_vectors.mkdir()
    with sqlite3.connect(source_vectors / "storage.sqlite") as vector_db:
        vector_db.execute("CREATE TABLE points (id TEXT PRIMARY KEY, point BLOB)")
        vector_db.execute("INSERT INTO points (id, point) VALUES (?, ?)", (user.turn_id, b"v0"))
    existing = tmp_path / "fresh.db"
    existing.write_bytes(b"must not be overwritten")
    try:
        copy_raw_authority(source, source_vectors, existing, tmp_path / "fresh-qdrant",
                           expected_turn_count=2, expected_user_count=1, expected_session_count=1)
    except FileExistsError:
        pass
    else:
        raise AssertionError("An existing Phase 2a destination was overwritten")
    assert existing.read_bytes() == b"must not be overwritten"
