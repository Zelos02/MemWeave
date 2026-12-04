from collections import Counter

from memweave.storage import pg_store, sqlite_store
from memweave.storage.base import MemoryProjection, TurnProjection

from test_storage_contract import authority, pg_authority
from test_temporal import SCOPE, database_clock, write_state


def test_visible_target_rows_materialize_only_on_request(authority, database_clock, monkeypatch):
    old = authority.append_user_turn(SCOPE, "An old zinc plate.", 5)
    old_memory = write_state(authority, old)
    historical_cutoff = database_clock(1)
    database_clock(2)
    latest = authority.append_user_turn(SCOPE, "The current carbon plate.", 5)
    current = write_state(authority, latest, version=1)
    other_task = SCOPE.model_copy(update={"task_id": "other"})
    private = authority.append_user_turn(other_task, "An unrelated plate.", 5)
    memory_ids = [current.memory_id, old_memory.memory_id, current.memory_id]
    turn_ids = [latest.turn_id, private.turn_id, old.turn_id, latest.turn_id]
    expected_memories, expected_turns, expected_inactive = authority.get_temporal_targets(SCOPE, memory_ids, turn_ids)
    expected_history = authority.get_temporal_targets(SCOPE, memory_ids, turn_ids, query_mode="history")
    assert expected_inactive == {old.turn_id}

    module = sqlite_store if isinstance(authority, sqlite_store.SQLiteRepository) else pg_store
    materialized = Counter()
    for name in ("_load_memory", "_load_turn"):
        original = getattr(module, name)

        def counted(row, *, name=name, original=original):
            materialized[name] += 1
            return original(row)

        monkeypatch.setattr(module, name, counted)

    with authority.read_snapshot():
        memories, turns, inactive = authority.get_visible_targets(SCOPE, memory_ids, turn_ids)
        history, past_turns, past_inactive = authority.get_temporal_targets(
            SCOPE, memory_ids, turn_ids, query_mode="history", projected=True,
        )
        historical, visible_before, inactive_before = authority.get_temporal_targets(
            SCOPE, memory_ids, turn_ids, query_mode="as_of", before_seq=latest.turn_seq,
            as_of=historical_cutoff, projected=True,
        )
    assert materialized == {}
    assert inactive == expected_inactive
    assert past_inactive == inactive_before == set()
    assert all(isinstance(row, MemoryProjection) for row in memories + history + historical)
    assert all(isinstance(row, TurnProjection) for row in turns + past_turns + visible_before)
    assert [row.memory_id for row in memories] == [row.memory_id for row in expected_memories]
    assert [row.turn_id for row in turns] == [row.turn_id for row in expected_turns]
    assert [row.memory_id for row in historical] == [old_memory.memory_id]
    assert [row.turn_id for row in visible_before] == [old.turn_id]
    for row, model in zip(history, expected_history[0], strict=True):
        assert (row.version, row.status, row.valid_from, row.valid_to, row.superseded_by) == (
            model.version, model.status, model.valid_from, model.valid_to, model.superseded_by,
        )
    assert memories[0].materialize() == expected_memories[0]
    assert turns[0].materialize() == expected_turns[0]
    assert materialized == {"_load_memory": 1, "_load_turn": 1}
