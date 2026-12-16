"""The same behavioral assertions run against both authoritative repositories."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from importlib import import_module
from threading import Barrier, Event
from uuid import uuid4

import pytest

from memweave.schemas import (
    ConsolidationDecision, EntityMention, MemoryDraft, MemoryWrite, Scope, SummaryData, SummaryEntry, TokenUsage,
)
from memweave.storage.base import SEEDED_ENTITY_NEIGHBOR_LIMIT, InvalidSourceTurn, StorageRepository
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository


@pytest.fixture(params=["sqlite", "postgres"])
def authority(request, tmp_path):
    if request.param == "sqlite":
        repository = SQLiteRepository(tmp_path / "contract.sqlite")
        repository.initialize()
        yield repository
        repository.close()
        return
    yield request.getfixturevalue("pg_authority")


@pytest.fixture
def pg_authority():
    dsn = os.getenv("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql

    from memweave.storage.pg_store import PostgresRepository

    schema = f"memweave_test_{uuid4().hex}"
    repository = PostgresRepository(dsn, schema=schema)
    try:
        repository.initialize()
        yield repository
    finally:
        repository.close()
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def task_scope():
    return Scope(user_id="contract-user", project_id="project", task_id="task-a", session_id="session-a")


def add_turn(repo, scope, content):
    return repo.append_user_turn(scope, content, len(content))


def budget_write(turn, value, expected_version):
    return MemoryWrite(
        source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq,
        expected_version=expected_version, slot_key="budget", content=f"预算：{value}",
        value=value, visibility="task", memory_type="task_state",
    )


def test_contract_turns_and_outbox_batches(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    second_scope = scope.model_copy(update={"session_id": "session-b"})
    first = add_turn(repo, scope, "第一轮预算 5000")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(repo.finish_turn, scope, first, f"答复 {i}", 2) for i in range(2)]
        saved = [future.result(timeout=15) for future in futures]
    assert saved[0] == saved[1]
    assert repo.job_counts()["pending"] == 1

    second = add_turn(repo, scope, "第二轮改成 2000")
    second_reply = repo.finish_turn(scope, second, "收到", 2)
    other = add_turn(repo, second_scope, "独立会话")
    repo.finish_turn(second_scope, other, "收到", 2)
    assert [turn.turn_id for turn in repo.recent_turns(scope, 5)] == [
        first.turn_id, saved[0].turn_id, second.turn_id, second_reply.turn_id,
    ]
    assert repo.list_session_turns(scope, after_seq=first.turn_seq, through_seq=second.turn_seq) == [saved[0], second]
    assert repo.get_source_turn(second_scope, first.turn_id) == first
    assert repo.get_source_turns(second_scope, [second.turn_id, first.turn_id]) == [second, first]
    assert repo.get_source_turn(scope.model_copy(update={"user_id": "foreign"}), first.turn_id) is None
    other_task = scope.model_copy(update={"task_id": "task-b"})
    foreign_task_turn = add_turn(repo, other_task, "同一会话 ID 的独立任务")
    assert repo.get_source_turn(other_task, first.turn_id) is None
    assert repo.get_source_turns(other_task, [first.turn_id, foreign_task_turn.turn_id, second.turn_id]) == [
        foreign_task_turn,
    ]

    assert repo.claim_batch(6, min_size=3) == []
    original_batch = repo.claim_batch(6)
    assert [job.source_turn_seq for job in original_batch] == [first.turn_seq, second.turn_seq]
    assert repo.job_counts() == {"pending": 1, "running": 2, "done": 0, "failed": 0}
    usage = TokenUsage(prompt_tokens=21, output_tokens=9)
    first_job = original_batch[0]
    assert repo.record_job_usage(first_job.job_id, first_job.attempts, usage)
    assert not repo.record_job_usage(first_job.job_id, first_job.attempts, usage)
    repo.close()
    repo.initialize()
    assert repo.recover_jobs() == 2
    replayed = repo.claim_batch(6, scope=scope)
    assert [job.job_id for job in replayed] == [job.job_id for job in original_batch]
    for original, replay in zip(original_batch, replayed, strict=True):
        assert replay.attempts == original.attempts + 1
        assert not repo.record_job_usage(original.job_id, original.attempts, usage)
        assert repo.apply_job(original.job_id, original.attempts, [], usage) == []
        assert repo.apply_job(replay.job_id, replay.attempts, [], usage) == []
        assert repo.apply_job(replay.job_id, replay.attempts, [], usage) == []
    assert repo.job_counts() == {"pending": 1, "running": 0, "done": 2, "failed": 0}
    assert repo.job_usage().total_tokens == 90
    assert repo.list_summary_scopes() == [scope]


def test_contract_reply_sources_survive_reload_and_obey_task_and_turn_scope(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    earlier = add_turn(repo, scope.model_copy(update={"session_id": "earlier"}), "已核准的原话")
    unrelated = add_turn(repo, scope.model_copy(update={"task_id": "other"}), "其他任务的原话")
    query = add_turn(repo, scope, "引用核准的原话")
    later = add_turn(repo, scope, "提问之后新增的原话")
    saved = repo.finish_turn(
        scope, query, "已引用 CITATION-FIRST", 3,
        source_turn_ids=[earlier.turn_id, unrelated.turn_id, earlier.turn_id, later.turn_id, query.turn_id],
    )
    assert saved.source_turn_ids == [earlier.turn_id, query.turn_id]
    assert "source_turn_ids" not in query.model_dump()
    assert repo.finish_turn(scope, query, "重试答复", 3, source_turn_ids=[later.turn_id]) == saved

    repo.close()
    repo.initialize()
    assert repo.get_source_turn(scope, saved.turn_id) == saved
    assert repo.recent_turns(scope, 5)[-1].model_dump()["source_turn_ids"] == [earlier.turn_id, query.turn_id]
    assert repo.list_turns_for_session(scope, scope.session_id)[-1] == saved
    assert repo.search_turns_fts(scope, "CITATION-FIRST", 5) == [saved]


def test_contract_reply_sources_migrate_without_changing_existing_turns(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    earlier = add_turn(repo, scope, "迁移前的原话")
    old_reply = repo.finish_turn(scope, earlier, "迁移前的答复", 3)
    with repo._connection(write=True) as connection:
        connection.execute("ALTER TABLE turns DROP COLUMN source_turn_ids")
        if isinstance(repo, SQLiteRepository):
            connection.execute("PRAGMA user_version = 7")

    repo.close()
    repo.initialize()
    assert repo.recent_turns(scope, 5) == [earlier, old_reply]
    assert "source_turn_ids" not in old_reply.model_dump()
    query = add_turn(repo, scope, "引用迁移前的原话")
    saved = repo.finish_turn(scope, query, "已引用", 3, source_turn_ids=[earlier.turn_id])
    assert repo.get_source_turn(scope, saved.turn_id).source_turn_ids == [earlier.turn_id]


def test_contract_version_history_and_lexical_scope(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    first = add_turn(repo, scope, "预算设为 5000")
    created = repo.write_memory(scope, budget_write(first, 5000, 0), task_state=True)
    assert created.memory.value == 5000
    assert created.core_block.version == 1
    second = add_turn(repo, scope, "预算改为 2000")
    third = add_turn(repo, scope, "备选预算 2500")
    assert repo.get_write_guard(scope, "task", "task_state", "budget").last_source_turn_seq == first.turn_seq
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(repo.write_memory, scope, budget_write(turn, amount, 1), task_state=True)
            for turn, amount in ((second, 2000), (third, 2500))
        ]
        results = [future.result(timeout=15) for future in futures]
    assert sorted(result.audit.action for result in results) == ["REJECTED_STALE", "UPDATE"]
    updated = next(result for result in results if result.audit.action == "UPDATE")
    current, = repo.list_memories(scope, slot_key="budget")
    assert current == updated.memory
    assert updated.core_block.version == 2
    assert repo.write_memory(scope, budget_write(first, 5000, 2), task_state=True).audit.action == "REJECTED_STALE"
    old, new = repo.list_memories(scope, "history", slot_key="budget")
    assert (old.value, old.status, old.superseded_by) == (5000, "superseded", new.memory_id)
    assert repo.list_memories(scope, "as_of", old.valid_from, "budget") == [created.memory]
    assert repo.list_memories(scope, "as_of", new.valid_from, "budget") == [new]
    assert repo.get_visible_memories(scope, [new.memory_id, old.memory_id]) == [new]

    same_task = scope.model_copy(update={"agent_id": "other-agent", "session_id": "followup"})
    other_task = scope.model_copy(update={"task_id": "task-b"})
    assert repo.list_memories(same_task) == [new]
    assert repo.list_memories(other_task) == []
    assert repo.task_history(other_task) == []
    assert sum(audit.action == "REJECTED_STALE" for audit in repo.task_history(scope)) == 2

    source = add_turn(repo, scope, "采用冲突消解机制并提高R@5。")
    operation = MemoryWrite(
        expected_version=0, source_turn_id=source.turn_id, source_turn_seq=source.turn_seq,
        content=source.content, memory_type="fact", visibility="task",
    )
    memory = repo.write_memory(scope, operation).memory
    for term in ("冲突消解", "R@5"):
        assert repo.search_fts(scope, term)[0] == memory
        assert repo.search_fts(other_task, term) == []
    with pytest.raises(InvalidSourceTurn):
        repo.write_memory(other_task, operation)


def test_contract_snapshot_projects_every_read_without_closing_other_subjects(authority, task_scope):
    repo, scope = authority, task_scope
    other = scope.model_copy(update={"user_id": "another-owner"})
    unrelated = repo.write_memory(other, budget_write(add_turn(repo, other, "other"), 42, 0)).memory
    original = repo.write_memory(scope, budget_write(add_turn(repo, scope, "old"), 8100, 0)).memory
    new = repo.write_memory(scope, budget_write(add_turn(repo, scope, "new"), 9200, 1)).memory
    past = new.valid_from - timedelta(microseconds=1)
    ids = [unrelated.memory_id, new.memory_id, original.memory_id]
    for cutoff, expected in (
        (original.valid_from, original), (past, original),
        (past.astimezone(timezone(timedelta(hours=8))), original), (new.valid_from, new),
    ):
        assert repo.list_memories(scope, "as_of", cutoff, "budget") == [expected]
        assert repo.search_fts(scope, "budget", "as_of", cutoff) == [expected]
        assert repo.get_visible_memories(scope, ids, "as_of", cutoff) == [expected]
        for read in (repo.get_visible_targets, repo.get_temporal_targets):
            for projected in (False, True):
                rows, _, _ = read(scope, ids, [], query_mode="as_of", as_of=cutoff, projected=projected)
                row, = rows
                assert (row.status, row.valid_to, row.superseded_by) == ("active", None, None)
                assert (row.materialize() if projected else row) == expected
    assert repo.list_memories(other, "as_of", new.valid_from) == [unrelated]
    assert repo.list_memories(scope) == [new]
    old, current = repo.list_memories(scope, "history")
    assert (old.status, old.valid_to, old.superseded_by) == ("superseded", new.valid_from, new.memory_id)
    assert current == new
    planned = add_turn(repo, scope, "Future visit on 2099-12-31")
    plan = repo.write_memory(scope, MemoryWrite(
        source_turn_id=planned.turn_id, source_turn_seq=planned.turn_seq, expected_version=0,
        visibility="task", content=planned.content, memory_type="fact", slot_key="visit",
    )).memory
    assert repo.list_memories(scope, slot_key="visit") == [plan]
    assert repo.search_turns_fts(scope, "visit") == [planned]
    assert not repo.search_turns_fts(scope, "visit", query_mode="as_of", as_of=past)


def test_contract_snapshot_rejects_naive_time_even_for_empty_reads(authority, task_scope):
    repo, scope = authority, task_scope
    naive = datetime(2026, 1, 1)
    for read, args in (
        (repo.list_memories, ()), (repo.search_fts, ("",)), (repo.search_turns_fts, ("",)),
        (repo.get_visible_memories, ([],)), (repo.get_visible_targets, ([], [])),
        (repo.get_temporal_targets, ([], ["turn"])),
    ):
        with pytest.raises(ValueError, match="timezone"):
            read(scope, *args, query_mode="as_of", as_of=naive)


def event_draft(content, expected_version=0):
    return MemoryDraft(content=content, expected_version=expected_version, memory_type="task_state",
                       slot_key="stage", visibility="task")


def test_contract_ingest_is_invisible_until_decided_and_rolls_back(authority, task_scope, monkeypatch):
    repo, scope = authority, task_scope
    inserted, release = Event(), Event()
    persist = repo._persist_change

    def pause(*args, **kwargs):
        inserted.set()
        assert release.wait(15)
        return persist(*args, **kwargs)

    monkeypatch.setattr(repo, "_persist_change", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(repo.ingest_agent_event, scope, event_draft("pendinglilac", 7), 1)
        try:
            assert inserted.wait(15)
            assert repo.list_task_turns(scope) == repo.task_history(scope) == []
            assert not repo.search_turns_fts(scope, "pendinglilac", query_mode="history")
        finally:
            release.set()
        rejected, outcome = future.result(timeout=15)
    assert outcome.audit.action == "REJECTED_STALE" and outcome.memory is None
    assert repo.search_turns_fts(scope, "pendinglilac", query_mode="history") == [rejected]
    assert repo.search_turns_fts(scope, "pendinglilac") == []
    assert repo.inactive_source_turn_ids(scope, [rejected.turn_id]) == {rejected.turn_id}
    assert repo.get_source_turn(scope, rejected.turn_id) == rejected
    assert repo.task_history(scope) == [outcome.audit]

    def abort(*args, **kwargs):
        persist(*args, **kwargs)
        raise RuntimeError("rollback after audit")

    monkeypatch.setattr(repo, "_persist_change", abort)
    with pytest.raises(RuntimeError, match="rollback after audit"):
        repo.ingest_agent_event(scope, event_draft("rollbacklilac"), 1)
    assert repo.list_task_turns(scope) == [rejected]
    assert not repo.search_turns_fts(scope, "rollbacklilac", query_mode="history")
    assert repo.task_history(scope) == [outcome.audit]
    assert not repo.list_memories(scope) and not repo.get_core_blocks(scope)


def test_contract_ingest_one_winner_rejections_survive_reopen(authority, task_scope):
    repo, scope = authority, task_scope
    first, created = repo.ingest_agent_event(scope, event_draft("original"), 1)
    assert created.core_block.content_json == {"stage": "original"}
    race = Barrier(5)

    def submit(index):
        race.wait(timeout=15)
        return repo.ingest_agent_event(scope, event_draft(f"sapphire contender {index}", 1), 3)

    with ThreadPoolExecutor(max_workers=race.parties) as pool:
        attempts = list(pool.map(submit, range(race.parties)))
    (winner, accepted), = [(t, r) for t, r in attempts if r.audit.action == "UPDATE"]
    losers = {t.turn_id for t, r in attempts if r.audit.action == "REJECTED_STALE"}
    assert len(losers) == race.parties - 1
    assert accepted.memory.source_turn_id == winner.turn_id
    assert accepted.memory.version == accepted.core_block.version == 2

    def verify(store):
        assert store.list_memories(scope) == [accepted.memory]
        assert store.search_turns_fts(scope, "sapphire", 1) == [winner]
        assert store.recent_turns(scope, 10) == [first, winner]
        assert store.list_session_turns(scope) == [first, winner]
        assert store.list_turns_for_session(scope, scope.session_id) == [first, winner]
        all_ids = [t.turn_id for t, _ in attempts]
        assert store.inactive_source_turn_ids(scope, all_ids) == losers
        assert store.inactive_source_turn_ids(scope.model_copy(update={"task_id": "other"}), all_ids) == set()
        assert store.get_visible_targets(scope, [], all_ids)[2] == losers
        assert store.get_temporal_targets(scope, [], all_ids, query_mode="history")[2] == set()
        assert {t.turn_id for t in store.search_turns_fts(scope, "sapphire", query_mode="history")} == set(all_ids)
        logs = store.task_history(scope, "stage")
        assert len(logs) == race.parties + 1
        assert {log.source_turn_id for log in logs if log.action == "REJECTED_STALE"} == losers
        assert store.get_source_turns(scope, all_ids) == [t for t, _ in attempts]

    verify(repo)
    repo.close()
    reopened = (SQLiteRepository(repo.path) if isinstance(repo, SQLiteRepository)
                else type(repo)(repo.dsn, schema=repo.schema))
    try:
        reopened.initialize()
        verify(reopened)
    finally:
        reopened.close()


def test_contract_stale_tool_audit_does_not_hide_a_successfully_bound_source(authority, task_scope):
    repo, scope = authority, task_scope
    draft = event_draft("reusablejade", 7)
    turn, rejected = repo.ingest_agent_event(scope, draft, 1)
    assert rejected.audit.action == "REJECTED_STALE"
    assert repo.write_memory(scope, event_draft(turn.content).bind(turn)).audit.action == "ADD"
    assert not repo.inactive_source_turn_ids(scope, [turn.turn_id])
    assert repo.search_turns_fts(scope, "reusablejade") == [turn]
    other = add_turn(repo, scope, "ordinaryjade")
    assert repo.write_memory(scope, draft.bind(other)).audit.action == "REJECTED_STALE"
    assert not repo.inactive_source_turn_ids(scope, [other.turn_id])
    assert repo.search_turns_fts(scope, "ordinaryjade") == [other]


def test_contract_turn_fts_matches_only_the_task_across_sessions(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    past_session = scope.model_copy(update={"session_id": "prior"})
    text = "采用冲突消解机制并提高 R@5。"
    past = add_turn(repo, past_session, text)
    current = add_turn(repo, scope, text)
    assistant = repo.finish_turn(scope, current, "Technical fallback uses semantic recovery.", 7)
    add_turn(repo, scope, " \t\n")

    for axis in ("tenant_id", "user_id", "project_id", "task_id"):
        foreign_scope = scope.model_copy(update={axis: "foreign"})
        foreign = add_turn(repo, foreign_scope, text)
        assert repo.search_turns_fts(foreign_scope, "冲突消解") == [foreign]

    for query in ("冲突消解", "r@5"):
        assert repo.search_turns_fts(scope, query) == [current, past]
        assert repo.search_turns_fts(scope, query, 1) == [current]
        assert repo.search_turns_fts(scope, query, exclude_turn_seq=current.turn_seq) == [past]
    assert repo.search_turns_fts(scope, "technical fallback") == [assistant]
    assert repo.search_turns_fts(scope, " \t\n") == []
    assert repo.search_turns_fts(scope, "R@5", 0) == []


def test_contract_english_auxiliary_hits_respect_scope_and_exact_identifiers(authority, task_scope):
    repo, scope = authority, task_scope
    add_turn(repo, scope.model_copy(update={"task_id": "other"}), "Cooking in another task")
    add_turn(repo, scope, "src/cooking.py app_cooking API42 R@5 2025-06-08")
    old = add_turn(repo, scope.model_copy(update={"session_id": "prior"}), "Cooking near a Ferrari and a tank.")
    exact = add_turn(repo, scope, "I cooked.")
    assert repo.search_turns_fts(scope, "cooked", 1) == [exact]
    assert repo.search_turns_fts(scope, "cooked") == [exact, old]
    assert repo.search_turns_fts(scope, "cooked", exclude_turn_seq=old.turn_seq) == [exact]
    assert repo.search_turns_fts(scope, "Ferraris") == [old]
    assert repo.search_turns_fts(scope, "tanks") == [old]
    for query in ("src/cooked.py", "app_cooked", "API43", "R@6", "2025-06-09"):
        assert not repo.search_turns_fts(scope, query)


def test_sqlite_stem_index_backfills_v8_and_keeps_exact_head(tmp_path, task_scope):
    repo = SQLiteRepository(tmp_path / "upgrade.db")
    repo.initialize()
    alt = add_turn(repo, task_scope, "I was cooking dinner.")
    originals = [add_turn(repo, task_scope, "I cooked.") for _ in range(12)]
    with repo._connection(write=True) as connection:
        connection.execute("DROP TABLE turns_stem_fts")
        connection.execute("PRAGMA user_version = 8")
    repo.close()
    repo.initialize()
    repo.initialize()
    assert repo.search_turns_fts(task_scope, "cooked")[:5] == originals[::-1][:5]
    assert set(t.turn_id for t in repo.search_turns_fts(task_scope, "cooked", 20)) == {
        t.turn_id for t in [*originals, alt]
    }
    repo.close()


def test_contract_graph_edges_resolve_task_local_turns_and_memories(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    second_session = scope.model_copy(update={"session_id": "session-b"})
    first = add_turn(repo, scope, "The atlas budget is 5000.")
    local_memory = repo.write_memory(scope, budget_write(first, 5000, 0), task_state=True).memory
    assert local_memory is not None
    later = add_turn(repo, second_session, "I found a new atlas.")
    add_turn(repo, second_session, "\u3000\t\u00a0")
    mention = EntityMention(canonical_name="Atlas", norm_key="atlas", weight=1.5)
    other_spelling = EntityMention(canonical_name="ATLAS", norm_key="atlas")
    unbound = EntityMention(canonical_name="Unbound", norm_key="unbound")

    assert repo.upsert_entity_links(scope, "turn", first.turn_id, first.turn_seq, [mention, other_spelling]) == 1
    assert repo.upsert_entity_links(scope, "turn", first.turn_id, first.turn_seq, [other_spelling]) == 0
    assert repo.upsert_entity_links(second_session, "memory", local_memory.memory_id, first.turn_seq, [mention]) == 1
    assert repo.upsert_entity_links(scope, "turn", later.turn_id, later.turn_seq, [other_spelling]) == 1
    with pytest.raises(InvalidSourceTurn):
        repo.upsert_entity_links(scope, "turn", first.turn_id, later.turn_seq, [unbound])
    with pytest.raises(InvalidSourceTurn):
        repo.upsert_entity_links(scope, "memory", local_memory.memory_id, later.turn_seq, [unbound])

    # Even a memory with cross-task user visibility and an identical spelling never forms a graph bridge.
    foreign_task = scope.model_copy(update={"task_id": "another-task"})
    origin = add_turn(repo, foreign_task, "I prefer the blue atlas.")
    foreign_memory = repo.write_memory(foreign_task, MemoryWrite(
        expected_version=0, source_turn_id=origin.turn_id, source_turn_seq=origin.turn_seq,
        slot_key="atlas_color", content=origin.content, value="blue", visibility="user", memory_type="preference",
    )).memory
    assert foreign_memory is not None
    assert [memory.memory_id for memory in repo.get_visible_memories(scope, [foreign_memory.memory_id])] == [
        foreign_memory.memory_id,
    ]
    with pytest.raises(InvalidSourceTurn):
        repo.upsert_entity_links(scope, "memory", foreign_memory.memory_id, origin.turn_seq, [unbound])
    repo.upsert_entity_links(foreign_task, "memory", foreign_memory.memory_id, origin.turn_seq, [mention])

    for field in ("tenant_id", "user_id", "project_id", "task_id"):
        foreign = scope.model_copy(update={field: "outside"})
        outside = add_turn(repo, foreign, "An atlas from another scope.")
        with pytest.raises(InvalidSourceTurn):
            repo.upsert_entity_links(scope, "turn", outside.turn_id, outside.turn_seq, [unbound])
        assert repo.upsert_entity_links(foreign, "turn", outside.turn_id, outside.turn_seq, [mention]) == 1
        outsider, = repo.get_task_entity_edges(foreign)
        assert outsider.target_id == outside.turn_id
        local_edges = repo.get_task_entity_edges(scope)
        assert all(edge.entity_id != outsider.entity_id for edge in local_edges)

    edges = repo.get_task_entity_edges(second_session)
    assert len(edges) == 3 and len({edge.entity_id for edge in edges}) == 1
    assert all(edge.canonical_name == "Atlas" and edge.norm_key == "atlas" for edge in edges)
    assert {(e.target_kind, e.target_id, e.source_turn_seq, e.weight) for e in edges} == {
        ("turn", first.turn_id, first.turn_seq, 1.5),
        ("memory", local_memory.memory_id, first.turn_seq, 1.5),
        ("turn", later.turn_id, later.turn_seq, 1.0),
    }
    assert repo.get_task_entity_edges(scope, before_seq=first.turn_seq) == []
    assert repo.get_task_entity_edges(scope, before_seq=later.turn_seq) == [
        edge for edge in edges if edge.source_turn_seq == first.turn_seq
    ]
    assert repo.list_task_turns(second_session) == [first, later]
    assert repo.list_task_memories(second_session) == [local_memory]
    foreign_edge, = repo.get_task_entity_edges(foreign_task)
    assert foreign_edge.entity_id != edges[0].entity_id


def test_contract_entity_tables_migrate_and_links_are_idempotent(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    turn = add_turn(repo, scope, "The ledger links to the atlas.")
    # Simulate a pre-graph authority while preserving original rows and indexes.
    with repo._connection(write=True) as connection:
        connection.execute("DROP TABLE entity_edges")
        connection.execute("DROP TABLE entity_nodes")

    repo.initialize()
    assert repo.list_task_turns(scope) == [turn]
    assert repo.get_task_entity_edges(scope) == []
    mentions = [EntityMention(canonical_name=name, norm_key=name.lower()) for name in ("Ledger", "Atlas")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = [pool.submit(repo.upsert_entity_links, scope, "turn", turn.turn_id, turn.turn_seq, mentions)
                  for _ in range(2)]
        assert sorted(write.result(timeout=15) for write in writes) == [0, 2]
    edges = repo.get_task_entity_edges(scope)
    assert [edge.norm_key for edge in edges] == ["atlas", "ledger"]
    repo.initialize()
    assert repo.get_task_entity_edges(scope) == edges
    assert repo.list_task_turns(scope) == [turn]


def test_contract_seeded_entity_graph_limits_expansion_to_visible_seed_neighborhood(authority, task_scope):
    repo, scope = authority, task_scope
    other_session = scope.model_copy(update={"session_id": "other-session"})

    def linked_turn(owner, *terms):
        turn = add_turn(repo, owner, " ".join(terms))
        repo.upsert_entity_links(owner, "turn", turn.turn_id, turn.turn_seq,
                                 [EntityMention(canonical_name=term, norm_key=term) for term in terms])
        return turn

    original = linked_turn(scope, "query", "unseeded")
    nearby = linked_turn(other_session, "bridge", "unseeded")
    unrelated = linked_turn(other_session, "unseeded", "past-only")
    budget = repo.write_memory(scope, budget_write(original, 5000, 0), task_state=True).memory
    repo.upsert_entity_links(scope, "memory", budget.memory_id, budget.source_turn_seq,
                             [EntityMention(canonical_name="bridge", norm_key="bridge")])
    horizon = linked_turn(scope, "bridge", "past-only")
    foreign = [linked_turn(scope.model_copy(update={field: "private"}), "query", "bridge", "past-only")
               for field in ("tenant_id", "user_id", "project_id", "task_id")]

    anchors = [("memory", budget.memory_id), ("turn", horizon.turn_id),
               *(("turn", turn.turn_id) for turn in foreign)]
    result = repo.get_seeded_entity_edges(scope, ["query", "query"], [*anchors, anchors[0]], before_seq=horizon.turn_seq)
    assert [(edge.norm_key, edge.target_kind, edge.target_id, edge.entity_degree) for edge in result] == [
        ("bridge", "memory", budget.memory_id, 2), ("bridge", "turn", nearby.turn_id, 2),
        ("query", "turn", original.turn_id, 1),
    ]
    projected = repo.get_seeded_entity_edges(scope, ["query", "query"], [*anchors, anchors[0]],
                                             before_seq=horizon.turn_seq, projected=True)
    assert projected == [(edge.entity_id, edge.norm_key, edge.target_kind, edge.target_id,
                          edge.source_turn_seq, edge.weight, edge.entity_degree) for edge in result]
    assert unrelated.turn_id not in {edge.target_id for edge in result}
    assert repo.get_seeded_entity_edges(scope, [], [("turn", horizon.turn_id)], before_seq=horizon.turn_seq) == []
    assert repo.get_seeded_entity_edges(scope, [], []) == []


def test_contract_seeded_entity_graph_caps_hubs_without_dropping_bridges(authority, task_scope):
    repo, scope = authority, task_scope
    hub = EntityMention(canonical_name="Hub", norm_key="hub")
    turns = [add_turn(repo, scope, "Hit hub") for _ in range(SEEDED_ENTITY_NEIGHBOR_LIMIT + 5)]
    for turn in turns:
        repo.upsert_entity_links(scope, "turn", turn.turn_id, turn.turn_seq, [hub])

    bridge = turns[-1]
    result = repo.get_seeded_entity_edges(scope, [], [("turn", bridge.turn_id)])
    assert [edge.target_id for edge in result] == [
        *(turn.turn_id for turn in turns[:SEEDED_ENTITY_NEIGHBOR_LIMIT]), bridge.turn_id,
    ]
    assert {edge.entity_degree for edge in result} == {len(turns)}

    tied_turn = turns[SEEDED_ENTITY_NEIGHBOR_LIMIT - 1]
    tied_memory = repo.write_memory(scope, budget_write(tied_turn, 5000, 0), task_state=True).memory
    assert tied_memory is not None
    repo.upsert_entity_links(scope, "memory", tied_memory.memory_id, tied_turn.turn_seq, [hub])
    degree = len(turns) + 1
    full = [replace(edge, entity_degree=degree) for edge in repo.get_task_entity_edges(scope)]
    assert full[SEEDED_ENTITY_NEIGHBOR_LIMIT - 1].target_id == tied_memory.memory_id
    assert full[SEEDED_ENTITY_NEIGHBOR_LIMIT].target_id == tied_turn.turn_id

    targets = [("turn", bridge.turn_id), ("turn", turns[0].turn_id), ("turn", bridge.turn_id)]
    timings = {}
    result = repo.get_seeded_entity_edges(scope, ["hub"], targets, timings=timings)
    expected = full[:SEEDED_ENTITY_NEIGHBOR_LIMIT + 1] + [full[-1]]
    assert result == expected
    assert set(timings) == {"connection_ms", "sql_ms", "construct_ms"}
    assert all(value >= 0 for value in timings.values())

    cutoff = turns[4].turn_seq
    result = repo.get_seeded_entity_edges(scope, ["hub"], [("turn", bridge.turn_id)], before_seq=cutoff)
    assert [edge.target_id for edge in result] == [turn.turn_id for turn in turns[:4]]
    assert {edge.entity_degree for edge in result} == {4}


def test_contract_authoritative_turn_visibility_checks_scope_and_horizon(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    alternate_session = scope.model_copy(update={"session_id": "prior"})
    foreign = [add_turn(repo, scope.model_copy(update={field: "foreign"}), "Unavailable")
               for field in ("tenant_id", "user_id", "project_id", "task_id")]
    blank = add_turn(repo, alternate_session, " \t\n")
    assert not repo.has_prior_turns(scope)
    first = add_turn(repo, alternate_session, "First turn")
    assistant = repo.finish_turn(alternate_session, first, "First reply", 7)
    later = add_turn(repo, scope, "Later turn")
    ids = [later.turn_id, first.turn_id, *(turn.turn_id for turn in foreign), assistant.turn_id]
    assert repo.get_visible_turns(scope, ids) == [later, first, assistant]
    assert repo.get_visible_turns(scope, ids, before_seq=later.turn_seq) == [first, assistant]
    assert repo.get_visible_turns(scope, ids, as_of=first.created_at) == [first]
    assert repo.get_visible_turns(scope, ids, before_seq=first.turn_seq, as_of=later.created_at) == []
    assert repo.get_visible_turns(scope, []) == []
    assert not repo.has_prior_turns(scope, before_seq=first.turn_seq)
    assert not repo.has_prior_turns(scope, as_of=blank.created_at)
    assert repo.has_prior_turns(scope, as_of=first.created_at)
    assert repo.has_prior_turns(scope, before_seq=later.turn_seq)
    assert repo.iter_turns() == [*foreign, blank, first, assistant, later]


def test_contract_preceding_turns_skip_empty_and_never_cross_sessions_or_tasks(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    past = scope.model_copy(update={"session_id": "other-session"})
    first = add_turn(repo, past, "User's first statement")
    first_reply = repo.finish_turn(past, first, "Assistant's first reply", 4)
    add_turn(repo, past, " \t\n")
    independent = add_turn(repo, scope, "Independent session")
    next_user = add_turn(repo, past, "User's next statement")
    foreign_ids = []
    for field in ("tenant_id", "user_id", "project_id", "task_id"):
        foreign = past.model_copy(update={field: "foreign"})
        add_turn(repo, foreign, "Private statement")
        foreign_ids.append(add_turn(repo, foreign, "Private follow-up").turn_id)
    second_reply = repo.finish_turn(past, next_user, "Assistant's second reply", 5)
    requested = [first.turn_id, first_reply.turn_id, independent.turn_id, next_user.turn_id,
                 second_reply.turn_id, *foreign_ids, "missing", second_reply.turn_id]

    assert repo.get_preceding_turns(scope, requested) == {
        first_reply.turn_id: first, next_user.turn_id: first_reply, second_reply.turn_id: next_user,
    }
    assert repo.get_preceding_turns(scope, requested, as_of=first_reply.created_at) == {first_reply.turn_id: first}
    assert repo.get_preceding_turns(scope, []) == {}


def test_contract_adjacent_turns_respect_session_scope_and_horizons(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    past = scope.model_copy(update={"session_id": "prior-session"})
    first = add_turn(repo, past, "First statement")
    reply = repo.finish_turn(past, first, "Reply to the first statement", 5, enqueue=False)
    add_turn(repo, past, "\t\n\u00a0\u202f\u3000")
    independent = add_turn(repo, scope, "Independent session")
    middle = add_turn(repo, past, "Middle statement")
    foreign_turns = [
        add_turn(repo, past.model_copy(update={field: "foreign"}), "Private statement")
        for field in ("tenant_id", "user_id", "project_id", "task_id")
    ]
    following = repo.finish_turn(past, middle, "Reply to the middle statement", 5, enqueue=False)
    last = add_turn(repo, past, "Last statement")
    requested = [last.turn_id, first.turn_id, middle.turn_id, independent.turn_id, middle.turn_id,
                 *(turn.turn_id for turn in foreign_turns), "missing"]

    assert repo.get_adjacent_turns(scope, requested) == {
        first.turn_id: [reply], middle.turn_id: [reply, following],
        independent.turn_id: [], last.turn_id: [following],
    }
    assert repo.get_adjacent_turns(scope, [middle.turn_id], window=2) == {
        middle.turn_id: [first, reply, following, last],
    }
    assert repo.get_adjacent_turns(scope, [middle.turn_id], window_before=2) == {
        middle.turn_id: [first, reply, following],
    }
    assert repo.get_adjacent_turns(scope, [middle.turn_id], window_before=0, window_after=2) == {
        middle.turn_id: [following, last],
    }
    assert repo.get_adjacent_turns(scope, requested, window_before=2, window_after=0,
                                   before_seq=following.turn_seq, as_of=middle.created_at) == {
        first.turn_id: [], middle.turn_id: [first, reply], independent.turn_id: [],
    }
    assert repo.get_adjacent_turns(scope, requested, before_seq=following.turn_seq) == {
        first.turn_id: [reply], middle.turn_id: [reply], independent.turn_id: [],
    }
    assert repo.get_adjacent_turns(scope, requested, as_of=middle.created_at) == {
        first.turn_id: [reply], middle.turn_id: [reply], independent.turn_id: [],
    }
    assert repo.get_adjacent_turns(scope, requested, before_seq=middle.turn_seq, as_of=first.created_at) == {
        first.turn_id: [],
    }
    assert repo.get_adjacent_turns(scope, [], window=2) == {}
    assert repo.get_adjacent_turns(scope, requested, window=0) == {}
    assert repo.get_adjacent_turns(scope, requested, window_before=0, window_after=0) == {}


def test_contract_adjacent_turns_filter_time_on_each_side(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    timestamp = import_module(type(repo).__module__)._timestamp
    horizon = datetime(2026, 1, 1, tzinfo=UTC)
    future = horizon + timedelta(days=1)
    with repo._connection(write=True) as connection:
        older, _, target, _, newer = [
            repo._insert_turn(connection, scope, "user", content, 1, timestamp(created_at))
            for content, created_at in (
                ("Visible predecessor", horizon), ("Future predecessor", future),
                ("Anchor", horizon), ("Future successor", future), ("Visible successor", horizon),
            )
        ]

    assert repo.get_adjacent_turns(scope, [target.turn_id], as_of=horizon) == {target.turn_id: [older, newer]}
    assert repo.get_adjacent_turns(scope, [target.turn_id], window_before=2,
                                   as_of=horizon, before_seq=newer.turn_seq) == {
        target.turn_id: [older],
    }


def test_turn_vectors_can_be_rebuilt_without_touching_memory_index(authority, task_scope, tmp_path):
    repo, scope = authority, task_scope
    if isinstance(repo, SQLiteRepository):
        vectors = QdrantVectorStore(tmp_path / "vector")
    else:
        from memweave.storage.pg_store import PgVectorStore

        vectors = PgVectorStore(repo)
    try:
        prior = scope.model_copy(update={"session_id": "prior"})
        user = add_turn(repo, scope, "预算 5000")
        assistant = repo.finish_turn(prior, add_turn(repo, prior, "先前的讨论"), "Prior reply", 7)
        foreign_pairs = [
            (owner, add_turn(repo, owner, "Unrelated task"))
            for field in ("tenant_id", "user_id", "project_id", "task_id")
            for owner in [scope.model_copy(update={field: "foreign"})]
        ]
        foreign_ids = [turn.turn_id for _, turn in foreign_pairs]
        assert not vectors.has_turn_vectors()
        assert vectors.search_turns(scope, [1, 0], 5) == []
        memory = repo.write_memory(scope, budget_write(user, 5000, 0), task_state=True).memory
        vectors.upsert(memory, [1, 0])
        vectors.upsert_turn(user, [1, 0])
        assert vectors.upsert_turns([(assistant, [0, 1]), *[(turn, [1, 0]) for _, turn in foreign_pairs]]) == 5
        assert vectors.has_turn_vectors() and vectors.has_turn_vectors(scope)
        assert not vectors.has_turn_vectors(scope.model_copy(update={"task_id": "unseen"}))
        hits = vectors.search_turns(prior, [1, 0], 10)
        assert [hit.turn_id for hit in hits] == [user.turn_id, assistant.turn_id]
        assert hits[0].score == pytest.approx(1)
        for owner, turn in foreign_pairs:
            assert [hit.turn_id for hit in vectors.search_turns(owner, [1, 0], 10)] == [turn.turn_id]
        assert vectors.get_turn_vectors(scope, [user.turn_id, assistant.turn_id, *foreign_ids]) == {
            user.turn_id: [1, 0], assistant.turn_id: [0, 1],
        }
        assert vectors.get_turn_vectors(scope, []) == {}
        with pytest.raises(ValueError):
            vectors.rebuild_turns([(user, [1, 0]), (assistant, [0, 1, 0])], 2)
        assert vectors.search_turns(prior, [1, 0], 10) == hits
        assert vectors.rebuild_turns([(assistant, [0, 0, 1])], 3) == 1
        assert [hit.turn_id for hit in vectors.search_turns(scope, [0, 0, 1], 5)] == [assistant.turn_id]
        assert [hit.memory_id for hit in vectors.search(scope, [1, 0], 5)] == [memory.memory_id]
        assert vectors.rebuild([], None) == 0
        assert vectors.has_turn_vectors(scope)
        assert vectors.rebuild_turns([], None) == 0 and not vectors.has_turn_vectors(scope)
    finally:
        vectors.close()


def test_turn_vectors_use_their_own_remote_qdrant_alias(tmp_path, monkeypatch):
    from qdrant_client import QdrantClient

    from memweave.storage import qdrant_store

    client = QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_store, "QdrantClient", lambda **_: client)
    repo = SQLiteRepository(tmp_path / "authority.db")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    turn = add_turn(repo, scope, "budget data")
    memory = repo.write_memory(scope, budget_write(turn, 5000, 0), task_state=True).memory
    vectors = QdrantVectorStore(tmp_path / "unused", url="https://qdrant.test", collection="index")
    try:
        vectors.upsert(memory, [1, 0])
        vectors.upsert_turn(turn, [1, 0])
        aliases = {item.alias_name: item.collection_name for item in client.get_aliases().aliases}
        assert set(aliases) == {"index", "index_turns"}
        vectors.rebuild_turns([(turn, [0, 1, 0])], 3)
        replaced = {item.alias_name: item.collection_name for item in client.get_aliases().aliases}
        assert replaced["index"] == aliases["index"] and replaced["index_turns"] != aliases["index_turns"]
        assert [hit.turn_id for hit in vectors.search_turns(scope, [0, 1, 0], 1)] == [turn.turn_id]
        assert [hit.memory_id for hit in vectors.search(scope, [1, 0], 1)] == [memory.memory_id]
    finally:
        vectors.close()


def test_contract_turn_fts_backfills_preexisting_turns_on_initialize(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    earlier = add_turn(repo, scope, "迁移前的原话包含 MIRROR-21。")
    with repo._connection(write=True) as connection:
        connection.execute("DROP TABLE turns_fts")
        if isinstance(repo, SQLiteRepository):
            connection.execute("PRAGMA user_version = 3")

    repo.close()
    repo.initialize()
    assert repo.search_turns_fts(scope, "迁移前") == [earlier]
    assert repo.search_turns_fts(scope, "MIRROR-21") == [earlier]
    later = add_turn(repo, scope, "迁移后的原话也包含 MIRROR-21。")
    repo.close()
    repo.initialize()
    assert {turn.turn_id for turn in repo.search_turns_fts(scope, "MIRROR-21")} == {
        earlier.turn_id, later.turn_id,
    }
    assert len(repo.search_turns_fts(scope, "MIRROR-21")) == 2


def test_contract_inactive_source_ids_include_prior_session_memory(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    prior = scope.model_copy(update={"session_id": "prior"})
    other_task = prior.model_copy(update={"task_id": "foreign"})
    stale = add_turn(repo, prior, "旧原话")
    mixed = add_turn(repo, prior, "同时有有效与失效记录的原话")
    updated = add_turn(repo, prior, "更正后的原话")
    raw = add_turn(repo, prior, "未经整理的原话")
    foreign = add_turn(repo, other_task, "其他任务旧原话")
    foreign_updated = add_turn(repo, other_task, "其他任务更正后的原话")

    def write(owner, source, slot, version):
        return repo.write_memory(owner, MemoryWrite(
            expected_version=version, source_turn_id=source.turn_id, source_turn_seq=source.turn_seq,
            content=source.content, slot_key=slot, memory_type="fact", visibility="session",
        ))

    for owner, source, revision, slot in (
        (prior, stale, updated, "old_fact"), (prior, mixed, updated, "old_part"),
        (other_task, foreign, foreign_updated, "old_fact"),
    ):
        assert write(owner, source, slot, 0).audit.action == "ADD"
        assert write(owner, revision, slot, 1).audit.action == "UPDATE"
    assert write(prior, mixed, "active_part", 0).audit.action == "ADD"
    assert repo.list_memories(scope, "history") == []
    assert repo.inactive_source_turn_ids(scope, []) == set()
    assert repo.inactive_source_turn_ids(scope, [mixed.turn_id, updated.turn_id, foreign.turn_id, raw.turn_id]) == set()
    assert repo.inactive_source_turn_ids(scope, [stale.turn_id, mixed.turn_id, foreign.turn_id]) == {stale.turn_id}


def test_contract_summary_cas_and_tool_result_archive(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    first = add_turn(repo, scope, "第 3 轮伏笔 MWEAVE-031")
    newer = add_turn(repo, scope, "确认上一轮结论")
    other = scope.model_copy(update={"session_id": "another-session"})
    foreign_turn = add_turn(repo, other, "串源拦截")
    summary = SummaryData(confirmed_facts=[
        SummaryEntry(text=first.content, source_turn_id=first.turn_id, source_turn_seq=first.turn_seq),
    ])
    usage = TokenUsage(prompt_tokens=20, output_tokens=5)
    created = repo.write_session_summary(
        scope, before_version=0, through_turn_seq=first.turn_seq, content=summary, usage=usage,
    )
    assert created.version == 1 and created.summary_json == summary
    assert repo.write_session_summary(
        scope, before_version=0, through_turn_seq=newer.turn_seq, content=summary, usage=usage,
    ) is None
    assert repo.write_session_summary(
        scope, before_version=1, through_turn_seq=first.turn_seq, content=summary, usage=usage,
    ) is None
    with pytest.raises(InvalidSourceTurn):
        repo.write_session_summary(
            scope, before_version=1, through_turn_seq=foreign_turn.turn_seq, content=summary, usage=usage,
        )
    forged = SummaryData(confirmed_facts=[
        SummaryEntry(text=first.content, source_turn_id=first.turn_id, source_turn_seq=newer.turn_seq),
    ])
    with pytest.raises(InvalidSourceTurn):
        repo.write_session_summary(
            scope, before_version=1, through_turn_seq=newer.turn_seq, content=forged, usage=usage,
        )
    advanced = repo.write_session_summary(
        scope, before_version=1, through_turn_seq=newer.turn_seq, content=summary, usage=usage,
    )
    repo.record_compaction_usage(usage)
    assert repo.summary_usage().total_tokens == 75
    assert repo.get_session_summary(scope) == advanced
    assert repo.get_session_summary(other) is None

    raw = '{"raw":"工具证据"}'
    result = repo.archive_tool_result(scope, first, "reference", raw, 21)
    assert result.content == raw
    assert repo.get_tool_result(other, result.result_id) == result
    assert repo.get_tool_result(scope.model_copy(update={"task_id": "isolated"}), result.result_id) is None
    assert repo.recent_tool_results(scope, 5, before_seq=newer.turn_seq) == [result]
    assert repo.recent_tool_results(other, 5) == []
    with pytest.raises(InvalidSourceTurn):
        repo.archive_tool_result(scope, foreign_turn, "reference", raw, 21)


def test_contract_delete_is_scoped_and_temporal(authority: StorageRepository, task_scope):
    repo, scope = authority, task_scope
    original = add_turn(repo, scope, "预算 5000")
    created = repo.write_memory(scope, budget_write(original, 5000, 0)).memory
    removal = add_turn(repo, scope, "撤销预算")
    repo.finish_turn(scope, removal, "收到", 2)
    job = repo.claim_job()
    decision = ConsolidationDecision(
        action="DELETE", expected_version=1, slot_key="budget", visibility="task", memory_type="task_state",
        reason="用户撤销预算", confidence=1, target_memory_id=created.memory_id,
    )
    deleted, = repo.apply_job(job.job_id, job.attempts, [decision], TokenUsage())
    assert deleted.audit.action == "DELETE"
    assert not repo.list_memories(scope)
    cutoff = deleted.audit.created_at
    assert repo.list_memories(scope, "as_of", cutoff - timedelta(microseconds=1)) == [created]
    assert not repo.list_memories(scope, "as_of", cutoff)
    assert not repo.search_fts(scope, "budget", "as_of", cutoff)
    ids = [created.memory_id, deleted.audit.target_memory_id]
    assert not repo.get_visible_memories(scope, ids, "as_of", cutoff)
    assert repo.list_memories(scope, "history")[0].status == "superseded"
    assert repo.write_memory(scope, budget_write(original, 5000, 2)).audit.action == "REJECTED_STALE"
    restored = repo.write_memory(scope, budget_write(add_turn(repo, scope, "预算 7000"), 7000, 2)).memory
    assert restored.version == 3
    assert not repo.list_memories(scope, "as_of", cutoff)
    assert repo.list_memories(scope, "as_of", restored.valid_from) == [restored]
    assert [row.version for row in repo.list_memories(scope, "history")] == [1, 3]


def test_pgvector_rebuild_search_and_rollback(pg_authority, task_scope):
    from memweave.storage.pg_store import PgVectorStore

    scope = task_scope
    other_scope = scope.model_copy(update={"task_id": "isolated"})
    entries = []
    for owner, vector in ((scope, [1.0, 0]), (other_scope, [1.0, 0.1])):
        source = add_turn(pg_authority, owner, "预算 5000")
        memory = pg_authority.write_memory(owner, budget_write(source, 5000, 0)).memory
        entries.append((memory, vector))

    vectors = PgVectorStore(pg_authority)
    assert vectors.rebuild(entries, 2) == 2
    hit, = vectors.search(scope, [1.0, 0], 5)
    assert hit.memory_id == entries[0][0].memory_id
    assert hit.score == pytest.approx(1)
    with pytest.raises(ValueError):
        vectors.rebuild([(entries[0][0], [1.0, 0, 0])], 2)
    assert vectors.search(scope, [1.0, 0], 5) == [hit]
