"""Exercise PG SQL construction without a DSN, server or psycopg installation."""

import sqlite3
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from memweave.schemas import MemoryDraft, Scope, Turn
from memweave.storage import pg_store

SCOPE = Scope(user_id="user", project_id="project", task_id="task", session_id="session")
AT = datetime(2026, 4, 12, 8, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture
def offline_pg():
    repo = object.__new__(pg_store.PostgresRepository)
    repo.schema = "offline_test"
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = []
    repo._connection = Mock(side_effect=lambda **_: nullcontext(conn))
    repo._snapshot_connection = repo._temporal_connection = repo._connection
    return repo, conn


def test_pg_all_snapshot_queries_project_before_loading(offline_pg):
    repo, conn = offline_pg
    reads = [
        lambda: repo.list_memories(SCOPE, "as_of", AT, "stage"),
        lambda: repo.get_visible_memories(SCOPE, ["old"], "as_of", AT),
        lambda: repo.search_fts(SCOPE, "indigo", "as_of", AT),
        lambda: repo.get_visible_targets(SCOPE, ["old"], [], query_mode="as_of", as_of=AT),
        lambda: repo.get_temporal_targets(SCOPE, ["old"], [], query_mode="as_of", as_of=AT, projected=True),
    ]
    projections = set()
    for read in reads:
        read()
        sql, params = conn.execute.call_args.args
        select, _, where = " ".join(sql.split()).partition(" FROM ")
        assert "m.*" not in select
        projections.add(select)
        assert "NOT m.is_tombstone" in where
        assert "m.valid_from <= %s AND (m.valid_to IS NULL OR %s < m.valid_to)" in where
        stamps = [p for p in params if isinstance(p, datetime)]
        assert stamps == [AT, AT] and all(t.tzinfo is UTC for t in stamps)
        assert sql.count("%s") == len(params)
    projection, = projections
    # Execute the generated, portable SELECT list on a closed row. The PG
    # predicates, placeholders and parameter types are checked separately above.
    with sqlite3.connect(":memory:") as db:
        row = db.execute(projection + """ FROM (
            SELECT 'old' memory_id, 'scope' scope_key, 'default' scope_tenant_id, 'user' scope_user_id,
            'project' scope_project_id, 'task' scope_task_id, 'session' scope_session_id,
            'agent' scope_agent_id, 'task' visibility, 'fact' memory_type, 'stage' slot_key,
            'initial' content, NULL value_json, 1 version, 'superseded' status,
            '2026-04-11T00:00:00Z' valid_from, '2026-04-13T00:00:00Z' valid_to, 'future' superseded_by,
            'turn' source_turn_id, 1 source_turn_seq, 'explicit_tool' created_by
        ) m""")
        projected = dict(zip([field[0] for field in row.description], row.fetchone(), strict=True))
    db.close()
    conn.execute.return_value.fetchall.return_value = [projected]
    loaded, = repo.get_visible_targets(SCOPE, ["old"], [], query_mode="as_of", as_of=AT)[0]
    assert loaded.status == "active" and loaded.valid_to is loaded.superseded_by is None
    assert loaded.materialize() == repo.list_memories(SCOPE, "as_of", AT)[0]
    for mode in ("current", "history"):
        repo.list_memories(SCOPE, mode)
        sql = conn.execute.call_args.args[0]
        assert "SELECT m.*" in sql and ("m.status = 'active'" in sql) == (mode == "current")
    with pytest.raises(ValueError, match="timezone"):
        repo.list_memories(SCOPE, "as_of", AT.replace(tzinfo=None))


def test_pg_turn_search_and_inactive_sql_keep_audit_separate(offline_pg):
    repo, conn = offline_pg
    repo.search_turns_fts(SCOPE, "indigo", query_mode="as_of", as_of=AT)
    for statement in conn.execute.call_args_list:
        sql, args = statement.args
        assert "t.created_at <= %s" in sql and args[-2] == AT
        assert sql.count("%s") == len(args)
    repo.search_turns_fts(SCOPE, "indigo", query_mode="history")
    assert "REJECTED_STALE" not in conn.execute.call_args.args[0]
    repo.search_turns_fts(SCOPE, "indigo")
    assert "REJECTED_STALE" in conn.execute.call_args.args[0]
    repo.inactive_source_turn_ids(SCOPE, ["rejected"])
    sql, args = conn.execute.call_args.args
    assert "requested t" in sql and args[0] == ["rejected"]
    assert "a.created_by = 'explicit_tool'" in sql and "a.action = 'REJECTED_STALE'" in sql
    assert "bound.source_turn_id = t.turn_id" in sql and "provenance.source_turn_id = t.turn_id" in sql
    assert "m.status = 'active'" in sql


def test_pg_inactive_source_ids_start_with_distinct_ids_and_check_scope(offline_pg):
    repo, conn = offline_pg
    assert repo.inactive_source_turn_ids(SCOPE, []) == set()
    conn.execute.assert_not_called()
    conn.execute.return_value = [{"turn_id": "former"}, {"turn_id": "former"}]
    assert repo.inactive_source_turn_ids(SCOPE, ["former", "active", "former"]) == {"former"}
    sql, args = conn.execute.call_args.args
    assert args == (["former", "active"], SCOPE.tenant_id, SCOPE.user_id, SCOPE.project_id, SCOPE.task_id)
    assert sql.count("%s") == len(args)
    assert "FROM unnest(%s::text[]) AS ids(value) JOIN turns t ON t.turn_id = ids.value" in sql
    assert "t.tenant_id = %s AND t.user_id = %s AND t.project_id = %s AND t.task_id = %s" in sql
    assert "m.scope_session_id = t.session_id" in sql and "NOT m.is_tombstone" in sql
    ddl = Path(pg_store.__file__).with_name("schema_pg.sql").read_text(encoding="utf-8")
    assert "turn_id TEXT NOT NULL UNIQUE" in ddl
    assert "CREATE INDEX IF NOT EXISTS memory_audits_source_turn ON memory_audit_logs (source_turn_id)" in ddl


def test_pg_ingest_locks_the_scope_before_inserting_and_deciding(offline_pg):
    repo, conn = offline_pg
    draft = MemoryDraft(content="indigo", visibility="task", memory_type="fact", slot_key="stage", expected_version=0)
    turn = Turn(**SCOPE.model_dump(), turn_id="source", turn_seq=5, role="user",
                content=draft.content, token_count=1, created_at=AT)

    def insert(connection, owner, *args):
        assert connection is conn and owner == SCOPE
        assert "pg_advisory_xact_lock" in conn.execute.call_args.args[0]
        return turn

    repo._insert_turn = insert
    repo._persist_change = Mock()
    repo.ingest_agent_event(SCOPE, draft, 1)
    repo._connection.assert_called_once_with(write=True)
    repo._persist_change.assert_called_once_with(conn, SCOPE, draft.bind(turn), "explicit_tool")
