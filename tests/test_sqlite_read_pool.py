from gc import collect
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from weakref import ref

import pytest

from memweave.schemas import Scope
from memweave.storage.sqlite_store import SQLiteRepository


SCOPE = Scope(user_id="reader", project_id="project", task_id="pool", session_id="record")


def test_reused_read_handle_resets_transaction_and_row_factory(tmp_path):
    repo = SQLiteRepository(tmp_path / "state.sqlite")
    repo.initialize()
    try:
        initial = repo.append_user_turn(SCOPE, "Original turn", 2)
        with repo._connection() as pooled:
            assert pooled.execute("PRAGMA query_only").fetchone()[0] == 1
            assert pooled.execute("PRAGMA temp_store").fetchone()[0] == 2
            pooled.execute("BEGIN")
            assert pooled.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
            pooled.row_factory = None
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                pooled.execute("CREATE TABLE blocked (value TEXT)")
            later = repo.append_user_turn(SCOPE, "Concurrent write", 2)
            with repo._connection() as nested:
                assert nested is not pooled
                assert nested.execute("PRAGMA query_only").fetchone()[0] == 1
                assert nested.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 2
            assert pooled.in_transaction and pooled.row_factory is None
            assert pooled.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
        assert not pooled.in_transaction
        with repo._connection() as reused:
            assert reused is pooled and reused.row_factory is sqlite3.Row
            assert repo.get_source_turns(SCOPE, [initial.turn_id, later.turn_id]) == [initial, later]
    finally:
        repo.close()


def test_finalizer_releases_temporary_sqlite_handle(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        repo = SQLiteRepository(Path(directory) / "state.sqlite")
        repo.initialize()
        with repo._connection() as handle:
            handle.execute("SELECT COUNT(*) FROM turns").fetchone()
        reference = ref(repo)
        del repo
        collect()
        assert reference() is None
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            handle.execute("SELECT 1")
    assert not Path(directory).exists()
