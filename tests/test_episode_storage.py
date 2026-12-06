"""Exercise Episode authority and vector contracts on both supported backend pairs."""

import pytest

from memweave.core.episodes import build_episodes
from memweave.storage.base import InvalidSourceTurn
from memweave.storage.pg_store import PgVectorStore
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository

from test_storage_contract import add_turn, authority, budget_write, pg_authority, task_scope


def test_episode_storage_syncs_windows_fts_and_source_map(authority, task_scope):
    repo, scope = authority, task_scope
    second_session = scope.model_copy(update={"session_id": "archived"})
    foreign = scope.model_copy(update={"tenant_id": "other-tenant"})
    first = add_turn(repo, scope, "[Recorded session date: 2026-01-01; original speaker: Rae] Blue atlas")
    add_turn(repo, scope, "\t\u3000")
    add_turn(repo, second_session, "Separate-session content")
    turns = [first, *(add_turn(repo, scope, f"Window item {index}") for index in range(1, 5))]
    first_window, former_tail = build_episodes(scope, turns)
    foreign_turn = add_turn(repo, foreign, "Private blue atlas")
    private, = build_episodes(foreign, [foreign_turn])

    assert repo.replace_session_episodes(foreign, [private]) == []
    assert repo.replace_session_episodes(scope, [first_window, former_tail]) == []
    assert repo.replace_session_episodes(scope, [first_window, former_tail]) == []
    assert repo.list_session_episodes(scope) == [first_window, former_tail]
    assert repo.list_session_episodes(second_session) == []
    assert repo.get_episodes(second_session, [private.episode_id, former_tail.episode_id, first_window.episode_id]) == [
        former_tail, first_window,
    ]
    assert repo.get_episodes_for_turn(second_session, turns[1].turn_id) == [first_window, former_tail]
    assert repo.get_episodes_for_turn(second_session, foreign_turn.turn_id) == []
    assert repo.search_episodes_fts(second_session, "atlas") == [first_window]
    assert repo.search_episodes_fts(foreign, "atlas") == [private]
    assert repo.search_episodes_fts(scope, " \n\t") == []

    last = add_turn(repo, scope, "New conclusion")
    stable, latest = build_episodes(scope, [*turns, last])
    assert stable == first_window
    assert repo.replace_session_episodes(scope, [stable, latest]) == [former_tail.episode_id]
    assert repo.replace_session_episodes(scope, [first_window, former_tail]) == []
    assert repo.get_episodes(scope, [former_tail.episode_id]) == []
    assert repo.search_episodes_fts(scope, "conclusion") == [latest]
    assert repo.get_episodes_for_turn(scope, turns[1].turn_id) == [stable]

    mixed = latest.model_copy(update={"turn_ids": [*latest.turn_ids[:-1], foreign_turn.turn_id]})
    with pytest.raises(InvalidSourceTurn):
        repo.replace_session_episodes(scope, [mixed])
    rewritten = latest.model_copy(update={"content": "Rewritten text"})
    with pytest.raises(InvalidSourceTurn):
        repo.replace_session_episodes(scope, [rewritten])
    assert repo.list_session_episodes(scope) == [stable, latest]


def test_episode_vector_scope_rebuild_and_delete_leave_other_indexes_intact(authority, task_scope, tmp_path):
    repo, scope = authority, task_scope
    vectors = QdrantVectorStore(tmp_path / "qdrant") if isinstance(repo, SQLiteRepository) else PgVectorStore(repo)
    try:
        other_session = scope.model_copy(update={"session_id": "prior"})
        foreign = scope.model_copy(update={"task_id": "private-task"})
        local_turn = add_turn(repo, other_session, "The budget is 5000")
        foreign_turn = add_turn(repo, foreign, "The private budget is 3000")
        episode, = build_episodes(other_session, [local_turn])
        private, = build_episodes(foreign, [foreign_turn])
        repo.replace_session_episodes(other_session, [episode])
        repo.replace_session_episodes(foreign, [private])

        memory = repo.write_memory(other_session, budget_write(local_turn, 5000, 0), task_state=True).memory
        vectors.upsert(memory, [1, 0])
        vectors.upsert_turn(local_turn, [0, 1])
        assert not vectors.has_episode_vectors()
        assert vectors.search_episodes(scope, [1, 0], 5) == []
        assert vectors.upsert_episodes([(episode, [1, 0]), (private, [0, 1])]) == 2
        assert vectors.has_episode_vectors() and vectors.has_episode_vectors(scope)
        assert vectors.get_episode_vectors(scope, [private.episode_id, episode.episode_id]) == {
            episode.episode_id: [1, 0],
        }
        hit, = vectors.search_episodes(scope, [1, 0], 5)
        assert hit.episode_id == episode.episode_id and hit.score == pytest.approx(1.0)
        assert [hit.episode_id for hit in vectors.search_episodes(foreign, [0, 1], 5)] == [private.episode_id]
        vectors.delete_episodes(foreign, [episode.episode_id])
        assert vectors.has_episode_vectors(scope)

        with pytest.raises(ValueError):
            vectors.rebuild_episodes([(episode, [1, 0]), (private, [0, 0, 1])], 2)
        assert vectors.has_episode_vectors(scope) and vectors.has_episode_vectors(foreign)
        assert vectors.rebuild_episodes([(episode, [1, 0, 0])], 3) == 1
        assert not vectors.has_episode_vectors(foreign)
        assert vectors.get_episode_vectors(scope, [episode.episode_id]) == {episode.episode_id: [1, 0, 0]}
        vectors.delete_episodes(scope, [episode.episode_id])
        assert not vectors.has_episode_vectors()
        assert [hit.memory_id for hit in vectors.search(scope, [1, 0], 5)] == [memory.memory_id]
        assert [hit.turn_id for hit in vectors.search_turns(scope, [0, 1], 5)] == [local_turn.turn_id]
    finally:
        vectors.close()


def test_episode_schema_adds_indexes_to_an_existing_authority(authority, task_scope):
    repo, scope = authority, task_scope
    turn = add_turn(repo, scope, "Original turn before the episode migration")
    # Simulate an existing authority that has never initialized the Episode tables.
    with repo._connection(write=True) as connection:
        if not isinstance(repo, SQLiteRepository):
            connection.execute("DROP TABLE episode_vectors")
        connection.execute("DROP TABLE episodes_fts")
        connection.execute("DROP TABLE episode_turns")
        connection.execute("DROP TABLE episodes")

    repo.initialize()
    episode, = build_episodes(scope, [turn])
    assert repo.get_source_turn(scope, turn.turn_id) == turn
    assert repo.search_episodes_fts(scope, "migration") == []
    assert repo.replace_session_episodes(scope, [episode]) == []
    assert repo.search_episodes_fts(scope, "migration") == [episode]


def test_episode_vectors_use_their_own_remote_qdrant_alias(task_scope, tmp_path, monkeypatch):
    from qdrant_client import QdrantClient

    from memweave.storage import qdrant_store

    client = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store, "QdrantClient", lambda **_: client)
    repo = SQLiteRepository(tmp_path / "remote-authority.sqlite")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "unused", url="https://qdrant.test", collection="contract")
    try:
        turn = add_turn(repo, task_scope, "Scope-local event")
        episode, = build_episodes(task_scope, [turn])
        vectors.upsert_turn(turn, [1, 0])
        vectors.upsert_episodes([(episode, [0, 1])])
        aliases = {alias.alias_name for alias in client.get_aliases().aliases}
        assert aliases == {"contract_episodes", "contract_turns"}
        assert vectors.rebuild_episodes([], None) == 0
        assert not vectors.has_episode_vectors()
        assert vectors.has_turn_vectors()
        assert {alias.alias_name for alias in client.get_aliases().aliases} == {"contract_turns"}
    finally:
        vectors.close()
        repo.close()
