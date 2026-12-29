"""Contracts for the PostgreSQL facade, module boundaries and late-bound row loaders."""

import ast
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock, Mock, call, sentinel
from uuid import UUID, uuid4

import pytest

from memweave import pg_backup_ops, pg_lifecycle_ops, pg_ops
from memweave.observability import RepositoryLifecycle
from memweave.schemas import EntityMention, MemoryWrite, Scope, Turn
from memweave.storage import pg_entities, pg_helpers, pg_memories, pg_store, pg_temporal_jobs, pg_turns, pg_vector
from memweave.storage.observer import ObserverStorage
from memweave.storage.provenance import ProvenanceStorage


ROOT = Path(__file__).resolve().parents[1]
STORAGE = ROOT / "src/memweave/storage"
MIXINS = (
    pg_turns.PostgresTurnsMixin,
    pg_memories.PostgresMemoriesMixin,
    pg_entities.PostgresEntitiesMixin,
    pg_temporal_jobs.PostgresTemporalJobsMixin,
)
LAYER_ONE = {"pg_turns", "pg_memories", "pg_entities", "pg_temporal_jobs", "pg_vector"}
MODULES = sorted(LAYER_ONE | {"pg_helpers", "pg_store"})
HELPERS = """
        Row _SCOPE_COLUMNS _MEMORY_SCOPE_COLUMNS _SCOPE_MATCH _TURN_SCOPE_MATCH _EPISODE_SCOPE_MATCH
        _SCENE_SCOPE_MATCH _EPISODE_COLUMNS _TASK_MEMORY_SOURCE _VISIBILITY _CORE_TYPES _JOB_STATUSES
        _SCHEMA_NAME _INDEX_TURN _INDEX_STEMS _WriteState _scope_values _scope_key _timestamp _turn_filter
        _temporal_filter _load_turn _load_memory _load_core _load_audit _load_dossier _load_scene
        _memory_filter _indexed_terms _search_terms _VECTOR_TABLES _SCHEMA_TABLES _index_dimension
""".split()
# Freeze method ownership independently of what the classes currently inherit.
METHODS = {
    pg_store.PostgresRepository: """
        _lock_observer __init__ initialize _migrate _upgrade_merge_audit _upgrade_temporal_anchor_index
        _backfill_turns_fts close try_acquire_worker_lease release_worker_lease _set_search_path
        _connection _lock _json_value
    """.split(),
    pg_turns.PostgresTurnsMixin: """
        _insert_turn append_user_turn ingest_agent_event finish_turn _verify_session_user_turn recent_turns
        search_turns_fts list_session_turns replace_session_episodes list_session_episodes
        get_episodes_for_turn get_episodes search_episodes_fts get_source_turns iter_turns list_task_turns
        get_visible_turns _visible_turn_rows get_preceding_turns get_adjacent_turns has_prior_turns
        get_source_turn inactive_source_turn_ids multi_source_memory_ids _inactive_source_ids
    """.split(),
    pg_memories.PostgresMemoriesMixin: """
        get_core_blocks _audit write_memory _validate_write _write_state get_write_guard _persist_change
        _inherit_memory_provenance _verify_write_source _insert_memory _upsert_core list_memories
        get_visible_memories _visible_memory_rows search_fts task_history iter_memories list_task_memories
    """.split(),
    pg_entities.PostgresEntitiesMixin: """
        _mark_written_entities_dirty upsert_entity_links get_task_entity_edges get_seeded_entity_edges
        upsert_entity_dossier get_entity_dossiers list_dirty_entities mark_entity_dossiers_dirty
        upsert_session_scene get_session_scenes search_session_scenes_fts list_dirty_sessions
        list_turns_for_session mark_session_scenes_dirty list_entity_active_memories
        get_memory_source_turn_ids
    """.split(),
    pg_temporal_jobs.PostgresTemporalJobsMixin: """
        _load_summary get_session_summary write_session_summary _verify_summary_sources summary_usage
        record_compaction_usage list_summary_scopes archive_tool_result get_tool_result recent_tool_results
        upsert_temporal_spans get_latest_recorded_ms read_snapshot temporal_read_snapshot
        _snapshot_connection _temporal_connection search_temporal_spans get_temporal_targets
        get_visible_targets _target_rows recover_jobs _load_job claim_job claim_batch job_counts job_usage
        record_job_usage fail_job apply_job
    """.split(),
    pg_vector.PgVectorStore: """
        __init__ close ensure_hnsw_indexes _prepare_rebuild _indexed _nearest _embedding _upsert
        write_observation upsert search rebuild upsert_turn upsert_turns search_turns rebuild_turns
        has_turn_vectors get_turn_vectors _turn_embeddings _write_turn_embeddings upsert_episodes
        search_episodes rebuild_episodes has_episode_vectors get_episode_vectors delete_episodes
        _episode_embeddings _write_episode_embeddings upsert_scenes search_scenes rebuild_scenes
        has_scene_vectors get_scene_vectors delete_scenes _scene_embeddings _write_scene_embeddings
    """.split(),
}
SCOPE = Scope(user_id="reader", project_id="project", task_id="task", session_id="session")
STAMP = datetime(2026, 2, 1, tzinfo=UTC)
CUTOFF = datetime(2026, 2, 2, tzinfo=UTC)
KEY = UUID(int=23)


def test_facade_and_method_ownership(record_property):
    repo = pg_store.PostgresRepository
    assert repo.__module__ == pg_store.__name__
    assert repo.__bases__ == (ObserverStorage, ProvenanceStorage, *MIXINS)
    assert pg_store.PgVectorStore is pg_vector.PgVectorStore
    assert pg_store.uuid4 is pg_helpers.uuid4 is uuid4
    for name in HELPERS:
        assert getattr(pg_store, name) is getattr(pg_helpers, name)
    assert pg_ops.PostgresRepository is repo
    assert pg_ops._SCHEMA_TABLES is pg_store._SCHEMA_TABLES
    assert pg_ops._VECTOR_TABLES is pg_backup_ops._VECTOR_TABLES is pg_store._VECTOR_TABLES
    assert pg_lifecycle_ops._SCOPE_COLUMNS is pg_store._SCOPE_COLUMNS
    assert pg_ops._indexed_terms is pg_lifecycle_ops._indexed_terms is pg_store._indexed_terms
    for owner, names in METHODS.items():
        target = pg_vector.PgVectorStore if owner is pg_vector.PgVectorStore else repo
        for name in names:
            assert name in vars(owner)
            assert callable(getattr(target, name))
            assert getattr(target, name) is getattr(owner, name)
    record_property("pg_modular", f"helpers={len(HELPERS)} repository=102 vector=36 mixins={len(MIXINS)}")


def test_subclass_precedence(monkeypatch):
    class ServingPostgres(RepositoryLifecycle, pg_store.PostgresRepository):
        pass

    maintenance = pg_ops.MaintenanceRepository
    assert maintenance.__bases__ == (pg_store.PostgresRepository,)
    assert maintenance._migrate is not pg_store.PostgresRepository._migrate
    assert maintenance._set_search_path is not pg_store.PostgresRepository._set_search_path
    assert maintenance.list_memories is ServingPostgres.list_memories is pg_memories.PostgresMemoriesMixin.list_memories
    closed = []
    monkeypatch.setattr(pg_store.PostgresRepository, "close", lambda self: closed.append(self))
    instance = object.__new__(ServingPostgres)
    instance.close()
    assert instance.closed and closed == [instance]


def _runtime_imports(node):
    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
        for child in node.orelse:
            yield from _runtime_imports(child)
        return
    if isinstance(node, ast.ImportFrom) and node.module:
        yield node.module.split(".")[-1]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield from (alias.name.split(".")[-1] for alias in node.names)
    for child in ast.iter_child_nodes(node):
        yield from _runtime_imports(child)


def test_dependency_layers_and_line_budget(record_property):
    for name in MODULES:
        text = (STORAGE / f"{name}.py").read_text(encoding="utf-8")
        length = len(text.splitlines())
        assert 0 < length <= 600
        tree = ast.parse(text)
        imports = {item for item in _runtime_imports(tree) if item.startswith("pg_")}
        if name == "pg_store":
            assert imports == LAYER_ONE | {"pg_pool", "pg_helpers"}
        elif name == "pg_helpers":
            assert not imports
        else:
            assert imports <= {"pg_helpers"}
            direct = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
            assert direct.isdisjoint({"_timestamp", "uuid4", "_load_turn", "_load_memory"})
        record_property("pg_modular", f"{name} lines={length} imports={','.join(sorted(imports))}")


@pytest.mark.parametrize("name", MODULES)
def test_independent_cold_import(name, tmp_path, record_property):
    code = """
import importlib
import sys

def guard(event, args):
    if event == 'import' and args[0].split('.')[0] in {'psycopg', 'psycopg_pool'}:
        raise AssertionError('PostgreSQL drivers must load lazily')

sys.addaudithook(guard)
importlib.import_module('memweave.storage.' + sys.argv[1])
assert 'psycopg' not in sys.modules and 'psycopg_pool' not in sys.modules
"""
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", code, name],
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
    )
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    record_property("pg_modular", f"{name} cold=0 stdout=0 stderr=0 driver=0")


def test_manifest_and_schema_location():
    schema = Path(pg_store.__file__).with_name("schema_pg.sql")
    assert schema.is_file() and schema.read_bytes() == (STORAGE / "schema_pg.sql").read_bytes()
    files = sorted(p.name for p in STORAGE.iterdir() if p.is_file() and p.suffix in {".py", ".sql"})
    assert len(files) == 19 and sum(name.endswith(".py") for name in files) == 17
    assert {name for name in files if name.endswith(".sql")} == {"schema.sql", "schema_pg.sql"}
    lines = (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
    prefix = "include src/memweave/storage/"
    assert [line for line in lines if line.startswith(prefix)] == [prefix + name for name in files]
    assert len(lines) == 150 and not any("tests/" in line for line in lines)


@pytest.fixture
def patched(monkeypatch):
    repo = object.__new__(pg_store.PostgresRepository)
    connection = MagicMock()
    repo._connection = Mock(side_effect=lambda **options: nullcontext(connection))
    repo._snapshot_connection = repo._temporal_connection = repo._connection
    hooks = Mock()
    hooks.stamp.return_value = STAMP
    hooks.identifier.return_value = KEY
    hooks.memory.return_value = sentinel.memory
    hooks.turn.return_value = sentinel.turn
    monkeypatch.setattr(pg_store, "_timestamp", hooks.stamp)
    monkeypatch.setattr(pg_store, "uuid4", hooks.identifier)
    monkeypatch.setattr(pg_store, "_load_memory", hooks.memory)
    monkeypatch.setattr(pg_store, "_load_turn", hooks.turn)
    return repo, connection, hooks


def test_turn_insert_and_cutoff(patched, record_property):
    repo, db, hooks = patched
    row = {"turn_seq": 1}
    db.execute.return_value.fetchone.return_value = row
    assert repo.append_user_turn(SCOPE, "orbit", 1) is sentinel.turn
    hooks.identifier.assert_called_once_with()
    hooks.stamp.assert_called_once_with()
    hooks.turn.assert_called_once_with(row)
    params = db.execute.call_args_list[0].args[1]
    assert params[0] == str(KEY) and params[-2] == STAMP
    db.execute.return_value.fetchall.return_value = [row]
    assert repo.get_visible_turns(SCOPE, ["one"], as_of=CUTOFF) == [sentinel.turn]
    assert hooks.stamp.call_args_list == [call(), call(CUTOFF)]
    assert db.execute.call_args.args[1][-1] == STAMP
    record_property("pg_modular", "object.__new__ turns insert=uuid4,clock,loader cutoff=clock")


def test_memory_audit_and_snapshot(patched, record_property):
    repo, db, hooks = patched
    change = MemoryWrite(source_turn_id="source", source_turn_seq=1, expected_version=0,
                         visibility="task", memory_type="fact", slot_key="topic", content="orbit")
    audit = repo._audit(db, change, "scope", "ADD", "new", None, "added", STAMP, "explicit_tool", None)
    hooks.identifier.assert_called_once_with()
    assert audit.audit_id == db.execute.call_args.args[1]["audit_id"] == str(KEY)
    row = {"memory_id": "new"}
    db.execute.return_value.fetchall.return_value = [row]
    assert repo.list_memories(SCOPE, "as_of", CUTOFF) == [sentinel.memory]
    hooks.stamp.assert_called_once_with(CUTOFF)
    hooks.memory.assert_called_once_with(row)
    assert list(db.execute.call_args.args[1][-2:]) == [STAMP, STAMP]
    record_property("pg_modular", "object.__new__ memories audit=uuid4 snapshot=clock,loader")


def test_entity_batch_and_loaders(patched, record_property):
    repo, db, hooks = patched
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.rowcount = 1
    rows = []
    cursor.executemany.side_effect = lambda sql, values: rows.append(list(values))
    node = EntityMention(canonical_name="Orbit", norm_key="orbit")
    assert repo.upsert_entity_links(SCOPE, "turn", "one", 1, [node]) == 1
    assert rows[0][0][0] == str(KEY)
    hooks.identifier.assert_called_once_with()
    repo.mark_entity_dossiers_dirty(SCOPE, ["orbit"])
    hooks.stamp.assert_called_once_with()
    assert db.execute.call_args.args[1][0] == STAMP
    db.execute.return_value.fetchall.side_effect = [[{"turn_id": "one"}], [{"memory_id": "two"}]]
    assert repo.list_turns_for_session(SCOPE, SCOPE.session_id) == [sentinel.turn]
    assert repo.list_entity_active_memories(SCOPE, "orbit") == [sentinel.memory]
    hooks.turn.assert_called_once_with({"turn_id": "one"})
    hooks.memory.assert_called_once_with({"memory_id": "two"})
    record_property("pg_modular", "object.__new__ entities batch=uuid4 dirty=clock reads=both loaders")


def test_archive_and_temporal_clock(patched, record_property):
    repo, db, hooks = patched
    turn = Turn(**SCOPE.model_dump(), turn_id="one", turn_seq=1, role="user",
                content="orbit", token_count=1, created_at=STAMP)
    db.execute.return_value.fetchone.return_value = {"turn_seq": 1}
    result = repo.archive_tool_result(SCOPE, turn, "lookup", "result", 1)
    assert result.result_id == str(KEY) and result.created_at == STAMP
    hooks.identifier.assert_called_once_with()
    assert db.execute.call_args.args[1][-1] == STAMP
    repo._tuple_row = sentinel.row_factory
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.execute.return_value.fetchone.return_value = (123,)
    assert repo.get_latest_recorded_ms(SCOPE, as_of=CUTOFF) == 123
    hooks.stamp.assert_called_with(CUTOFF)
    assert STAMP in cursor.execute.call_args.args[1]
    record_property("pg_modular", "object.__new__ temporal archive=uuid4,clock filter=clock")


@pytest.mark.parametrize("method", ["get_visible_targets", "get_temporal_targets"])
def test_projections_resolve_loaders_at_materialization(patched, method, monkeypatch, record_property):
    repo, db, hooks = patched
    memory, turn = {"memory_id": "m"}, {"turn_id": "t"}
    db.execute.return_value.fetchall.side_effect = [[memory], [turn], [memory], [turn]]
    read = getattr(repo, method)
    memories, turns, inactive = read(SCOPE, ["m"], ["t"], query_mode="history", projected=True)
    assert memories[0].memory_id == "m" and turns[0].turn_id == "t" and not inactive
    hooks.memory.assert_not_called()
    hooks.turn.assert_not_called()
    assert read(SCOPE, ["m"], ["t"], query_mode="history", projected=False) == (
        [sentinel.memory], [sentinel.turn], set(),
    )
    hooks.memory.assert_called_once_with(memory)
    hooks.turn.assert_called_once_with(turn)
    monkeypatch.setattr(pg_store, "_load_memory", lambda row: ("late", row))
    monkeypatch.setattr(pg_store, "_load_turn", lambda row: ("late", row))
    assert memories[0].materialize() == ("late", memory)
    assert turns[0].materialize() == ("late", turn)
    assert repo._observer_memory(memory) == ("late", memory)
    assert repo._observer_turn(turn) == ("late", turn)
    assert repo._observer_stamp() == STAMP
    record_property("pg_modular", f"{method} eager=1+1 projected=0+0 late=1+1")
