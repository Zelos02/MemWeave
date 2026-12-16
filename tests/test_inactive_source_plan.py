"""Query-plan regressions for the ID-bounded source validity check."""

import sqlite3
from contextlib import closing
from pathlib import Path

from memweave.schemas import MemoryDraft, Scope
from memweave.storage import sqlite_store
from memweave.storage.sqlite_store import SQLiteRepository


def test_audit_index_in_ddl_and_repaired_for_current_version(tmp_path):
    schema = Path(sqlite_store.__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(schema)
        assert [r[2] for r in db.execute("PRAGMA index_info(memory_audits_source_turn)")] == ["source_turn_id"]

    repo = SQLiteRepository(tmp_path / "current.db")
    repo.initialize()
    with repo._connection(write=True) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        db.execute("DROP INDEX memory_audits_source_turn")
    repo.initialize()
    repo.initialize()
    with repo._connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert [r[2] for r in db.execute("PRAGMA index_info(memory_audits_source_turn)")] == ["source_turn_id"]
    repo.close()


def test_bounded_source_plan_on_ten_thousand_turns(tmp_path):
    repo = SQLiteRepository(tmp_path / "plan.db")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="task", session_id="main")

    def ingest(text, version):
        change = MemoryDraft(content=text, slot_key="city", expected_version=version, visibility="task",
                             memory_type="fact")
        return repo.ingest_agent_event(scope, change, 1)[0].turn_id

    first, current, rejected = ingest("Leeds", 0), ingest("Perth", 1), ingest("Bath", 0)
    with repo._connection(write=True) as db:
        db.executemany(
            """INSERT INTO turns(turn_id, tenant_id, user_id, project_id, task_id, session_id,
                                 role, content, token_count, created_at)
               VALUES (?, ?, 'u', 'p', 'task', 'main', 'user', 'text', 1, '2026-01-01T00:00:00+00:00')""",
            ((str(i), scope.tenant_id) for i in range(9997)),
        )
        assert db.execute("SELECT count(*) FROM turns").fetchone()[0] == 10_000
        ids = [first, rejected, current, first, "9996", "missing"]
        statements = []
        db.set_trace_callback(statements.append)
        assert repo._inactive_source_ids(db, scope, ids) == {first, rejected}
        db.set_trace_callback(None)
        statement, = statements
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + statement)]
        assert any("SEARCH t USING" in op and "(turn_id=?)" in op for op in plan), plan
        assert any("memory_audits_source_turn (source_turn_id=?)" in op for op in plan), plan
        assert not any("turns_session" in op or op in {"SCAN t", "SCAN turns", "SCAN a"} for op in plan), plan
        for field in ("tenant_id", "user_id", "project_id", "task_id"):
            other = scope.model_copy(update={field: "elsewhere"})
            assert not repo._inactive_source_ids(db, other, ids)
    repo.close()
