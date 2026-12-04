from contextlib import contextmanager

from memweave.schemas import EntityMention, MemoryWrite, Scope
from memweave.storage.base import SEEDED_ENTITY_NEIGHBOR_LIMIT
from memweave.storage.sqlite_store import SQLiteRepository


def test_seeded_graph_indexes_preserve_bridge_order_degree_and_cutoff(tmp_path, monkeypatch):
    repo = SQLiteRepository(tmp_path / "seeded-graph.sqlite")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    hub = EntityMention(canonical_name="Hub", norm_key="hub", relation="uses", weight=0.5)
    atlas = EntityMention(canonical_name="Atlas", norm_key="atlas")
    limit = SEEDED_ENTITY_NEIGHBOR_LIMIT
    turns = [repo.append_user_turn(scope, "Hub", 1) for _ in range(limit + 5)]
    for turn in turns:
        repo.upsert_entity_links(scope, "turn", turn.turn_id, turn.turn_seq, [hub])
    repo.upsert_entity_links(scope, "turn", turns[0].turn_id, turns[0].turn_seq, [atlas])
    tied = turns[limit - 1]
    memory_ids = []
    for index in range(2):
        memory = repo.write_memory(scope, MemoryWrite(
            source_turn_id=tied.turn_id, source_turn_seq=tied.turn_seq, expected_version=0,
            slot_key=f"slot_{index}", content="Hub", value="Hub", visibility="task", memory_type="decision",
        )).memory
        repo.upsert_entity_links(scope, "memory", memory.memory_id, tied.turn_seq, [hub])
        memory_ids.append(memory.memory_id)

    # A v5 cache upgrades its existing indexes without changing its edges.
    with repo._connection(write=True) as connection:
        connection.execute("DROP INDEX entity_edges_ordered_horizon")
        connection.execute("CREATE INDEX entity_edges_ordered_horizon ON entity_edges "
                           "(entity_id, source_turn_seq, target_kind, target_id)")
        connection.execute("DROP INDEX entity_edges_target")
        connection.execute("CREATE INDEX entity_edges_target ON entity_edges (target_kind, target_id)")
        connection.execute("PRAGMA user_version = 5")
    repo.initialize()

    original = repo._connection
    statements = []

    @contextmanager
    def capture_connection(*, write=False):
        with original(write=write) as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(repo, "_connection", capture_connection)
    early, late, future = turns[0], turns[-2], turns[-1]
    bridges = [("turn", turn.turn_id) for turn in (early, late, future, early)]
    timings = {}
    result = repo.get_seeded_entity_edges(scope, ["atlas", "hub"], bridges,
                                          before_seq=future.turn_seq, timings=timings)

    assert [edge.target_id for edge in result if edge.norm_key == "hub"] == [
        early.turn_id, *(turn.turn_id for turn in turns[1:limit - 1]), *sorted(memory_ids), late.turn_id,
    ]
    assert result[0].norm_key == "atlas"
    assert result[0].entity_degree == 1
    assert {edge.entity_degree for edge in result[1:]} == {len(turns) - 1 + len(memory_ids)}
    assert {(edge.relation, edge.weight) for edge in result[1:]} == {("uses", 0.5)}
    assert set(timings) == {"connection_ms", "sql_ms", "construct_ms"}
    assert all(value >= 0 for value in timings.values())
    assert sum("COUNT(*)" in statement for statement in statements) == 1
    assert all("NOT IN" not in statement for statement in statements)

    with original() as connection:
        plan = [row[3] for statement in statements if statement.lstrip().startswith("SELECT")
                for row in connection.execute(f"EXPLAIN QUERY PLAN {statement}")]
    assert not any("TEMP B-TREE" in step for step in plan)
    for index in ("entity_edges_target", "entity_edges_horizon", "entity_edges_ordered_horizon"):
        assert any(f"COVERING INDEX {index}" in step for step in plan), (index, plan)
    repo.close()
