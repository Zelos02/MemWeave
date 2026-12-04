import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from uuid import UUID

import pytest

from eval.phase4_diagnose import LexicalMemoryService
from eval.v4_1_synthetic import measure
from memweave.config import Settings
from memweave.core.extractor import _extraction_input
from memweave.core.memory import GRAPH_EXTRA_RERANK_SLOTS, RERANK_LIMIT, TEMPORAL_EXTRA_RERANK_SLOTS, _merge_auxiliary_ranks
from memweave.core.temporal import parse_explicit_occurred
from memweave.llm import ModelReply
from memweave.schemas import Evidence, EvidenceTrace, MemoryWrite, Scope, TemporalMention, TokenUsage
from memweave.storage import pg_store, sqlite_store
from memweave.storage.base import InvalidSourceTurn
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker

from test_storage_contract import authority, pg_authority


SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="s")


@pytest.fixture
def database_clock(monkeypatch):
    clock = [datetime(2026, 1, 1, tzinfo=UTC)]
    for module in (sqlite_store, pg_store):
        timestamp = module._timestamp
        monkeypatch.setattr(module, "_timestamp", lambda value=None, original=timestamp: original(value or clock[0]))

    def set_day(day):
        clock[0] = datetime(2026, 1, day, tzinfo=UTC)
        return clock[0]

    return set_day


def write_state(repo, source, *, version=0, slot="equipment"):
    return repo.write_memory(SCOPE, MemoryWrite(
        source_turn_id=source.turn_id, source_turn_seq=source.turn_seq, expected_version=version,
        content=source.content.split("\n")[-1], value=version, slot_key=slot,
        memory_type="task_state", visibility="task",
    ), task_state=True).memory


def recorded(day, content):
    return f"[Recorded session date: {day}; original speaker: A]\n{content}"


def only_temporal(repo):
    return LexicalMemoryService(repo, None, None, enable_temporal_index=True)


async def retrieve(service, query, *, mode="current", as_of=None, before_seq=None, excluded=(), has_memories=False):
    trace = []
    result = await service.search_joint(SCOPE, query, mode=mode, as_of=as_of, before_seq=before_seq,
                                        exclude_turn_ids=set(excluded), limit=10, has_memories=has_memories,
                                        has_history=True, trace=trace)
    return result, trace


def test_backfilled_temporal_spans_enforce_both_transaction_bounds(authority, database_clock):
    older = authority.append_user_turn(SCOPE, recorded("2022/04/15", "A bicycle workshop opened."), 6)
    cutoff = database_clock(2)
    database_clock(3)
    late_memory = write_state(authority, older)
    late = authority.append_user_turn(SCOPE, recorded("2022/04/15", "A model railway opened."), 6)
    foreign_scope = SCOPE.model_copy(update={"task_id": "other"})
    foreign = authority.append_user_turn(foreign_scope, recorded("2022/04/15", "Private rehearsal."), 4)
    service = only_temporal(authority)
    original = authority.list_task_turns(SCOPE)

    async def run():
        assert (await service.backfill_temporal_index(SCOPE))["inserted_spans"] > 0
        assert (await service.backfill_temporal_index(SCOPE))["inserted_spans"] == 0
        await service.backfill_temporal_index(foreign_scope)
        assert authority.list_task_turns(SCOPE) == original

        first, last, _ = parse_explicit_occurred("2022-04")
        assert authority.get_latest_recorded_ms(SCOPE, as_of=cutoff) == parse_explicit_occurred("2022-04-15")[0]
        assert [(span.target_kind, span.target_id) for span in
                authority.search_temporal_spans(SCOPE, first, last, as_of=cutoff, limit=1)] == [("turn", older.turn_id)]

        query = "What happened in April 2022?"
        (_, selected, _, _), history = await retrieve(service, query, mode="as_of", as_of=cutoff, has_memories=True)
        assert selected == [older]
        assert {event.turn_id for event in history if event.stage == "temporal_channel"} == {older.turn_id}
        assert late_memory.memory_id not in {event.memory_id for event in history}

        _, sequenced = await retrieve(service, query, before_seq=late.turn_seq, has_memories=True)
        assert late.turn_id not in {event.turn_id for event in sequenced}
        _, working = await retrieve(service, query, excluded=(older.turn_id,), has_memories=True)
        assert {event.turn_id for event in working if event.stage == "temporal_channel"} == {late.turn_id}
        assert not {foreign.turn_id, late_memory.memory_id} & {
            key for event in working for key in (event.turn_id, event.memory_id)
        }

    asyncio.run(run())


def test_temporal_superseded_guard_is_current_only(authority, database_clock):
    old = authority.append_user_turn(SCOPE, recorded("2022/04/15", "We use a zinc plate."), 5)
    old_memory = write_state(authority, old)
    database_clock(2)
    revised = authority.append_user_turn(SCOPE, recorded("2022/05/01", "We use a carbon plate."), 5)
    write_state(authority, revised, version=1)
    service = only_temporal(authority)

    async def run():
        await service.backfill_temporal_index(SCOPE)
        query = "What happened in April 2022?"
        (_, selected, _, _), current = await retrieve(service, query, has_memories=True)
        assert all(item not in (old, old_memory) for item in selected)
        assert any(event.stage == "temporal_eligibility" and event.turn_id == old.turn_id
                   and event.drop_reason == "inactive_superseded_guard" for event in current)
        (_, _, _, _), history = await retrieve(service, query, mode="history", has_memories=True)
        assert any(event.stage == "temporal_channel" and event.turn_id == old.turn_id for event in history)

    asyncio.run(run())


def test_temporal_storage_returns_same_order_and_fields(tmp_path, pg_authority, monkeypatch, database_clock):
    local = SQLiteRepository(tmp_path / "temporal-parity.db")
    local.initialize()
    for module in (sqlite_store, pg_store):
        values = iter(UUID(int=index) for index in range(1, 10))
        monkeypatch.setattr(module, "uuid4", lambda source=values: next(source))

    def measure_repo(repo):
        database_clock(1)
        old = repo.append_user_turn(SCOPE, "An ordered record.", 4)
        snapshot = database_clock(2)
        database_clock(3)
        newer = repo.append_user_turn(SCOPE, "A later record.", 4)
        events = [TemporalMention("event", "day", -90, -60, "early"),
                  TemporalMention("event", "day", -20, -10, "tight"),
                  TemporalMention("recorded", "day", -90, -40, "recorded")]
        assert repo.upsert_temporal_spans(SCOPE, "turn", old.turn_id, old.turn_seq, events) == 3
        assert repo.upsert_temporal_spans(SCOPE, "turn", old.turn_id, old.turn_seq, events) == 0
        assert repo.upsert_temporal_spans(SCOPE, "turn", newer.turn_id, newer.turn_seq, events) == 3
        with pytest.raises(InvalidSourceTurn):
            repo.upsert_temporal_spans(SCOPE, "turn", newer.turn_id, old.turn_seq, events)
        span = repo.search_temporal_spans(SCOPE, -90, -10)
        assert [item.anchor_text for item in span] == ["tight", "tight", "early", "early", "recorded", "recorded"]
        filtered = repo.search_temporal_spans(SCOPE, -10, -10, as_of=snapshot, limit=1)
        assert len(filtered) == 1 and filtered[0].target_id == old.turn_id
        anchor = repo.get_latest_recorded_ms(SCOPE, before_seq=newer.turn_seq, as_of=snapshot)
        assert anchor == -90
        return span, filtered, anchor

    try:
        assert measure_repo(local) == measure_repo(pg_authority)
    finally:
        local.close()


def test_temporal_read_snapshot_keeps_anchor_and_ranges_consistent(authority):
    younger_ms, older_ms = 20, 10

    def add(start):
        turn = authority.append_user_turn(SCOPE, "Original journal entry.", 4)
        authority.upsert_temporal_spans(SCOPE, "turn", turn.turn_id, turn.turn_seq,
                                        [TemporalMention("recorded", "instant", start, start)])
        return turn.turn_id

    older = add(older_ms)
    with ThreadPoolExecutor(max_workers=1) as executor, authority.temporal_read_snapshot():
        assert authority.get_latest_recorded_ms(SCOPE) == older_ms
        newer = executor.submit(add, younger_ms).result(timeout=10)
        with authority.temporal_read_snapshot():
            assert authority.get_latest_recorded_ms(SCOPE) == older_ms
            assert [span.target_id for span in authority.search_temporal_spans(SCOPE, 0, 30)] == [older]
    assert authority.get_latest_recorded_ms(SCOPE) == younger_ms
    assert {span.target_id for span in authority.search_temporal_spans(SCOPE, 0, 30)} == {older, newer}


@pytest.mark.parametrize("graph", [False, True])
def test_disabled_temporal_and_non_temporal_queries_keep_the_same_pool(authority, monkeypatch, graph):
    authority.append_user_turn(SCOPE, recorded("2022/04/15", "Archive has a bicycle workshop."), 7)
    graph_on = LexicalMemoryService(authority, None, None, enable_entity_graph=graph)
    temporal_on = LexicalMemoryService(authority, None, None, enable_entity_graph=graph, enable_temporal_index=True)

    def unexpected_read(*args, **kwargs):
        pytest.fail("Arm 4 touched storage for a skipped query")

    async def run():
        await temporal_on.backfill_entity_graph(SCOPE)
        await temporal_on.backfill_temporal_index(SCOPE)
        monkeypatch.setattr(authority, "search_temporal_spans", unexpected_read)
        monkeypatch.setattr(authority, "get_latest_recorded_ms", unexpected_read)
        left, before = await retrieve(graph_on, "Tell me about the bicycle workshop")
        right, after = await retrieve(temporal_on, "Tell me about the bicycle workshop")
        assert left == right
        assert [event.model_dump() for event in before if event.stage != "graph_summary"] == [
            event.model_dump() for event in after if event.stage != "graph_summary"
        ]
        await retrieve(graph_on, "What happened last year?")

    asyncio.run(run())


def test_joint_pool_preserves_base_and_deduplicates_auxiliary_nominations():
    base = [Evidence(kind="turn", layer="L3", turn_id=f"base-{n}", content=f"base-{n}",
                     fts_rrf=0.01, dense_rrf=0.02, rrf_score=0.03) for n in range(RERANK_LIMIT)]
    semantic = Evidence(kind="turn", layer="L3", turn_id="dense-only", content="dense-only",
                        dense_rank=1, dense_rrf=1 / 61, rrf_score=1 / 61)
    graph = [Evidence(kind="turn", layer="L3", turn_id=f"graph-{n}", content="graph",
                      graph_score=1.0 - n / 12, rrf_score=0.0) for n in range(10)]
    temporal = ([base[16].model_copy(update={"temporal_rank": 1, "temporal_score": 1.0}),
                 graph[0].model_copy(update={"temporal_rank": 2, "temporal_score": 0.9})]
                + [Evidence(kind="turn", layer="L3", turn_id=f"temporal-{n}", content="temporal",
                            temporal_rank=n + 3, temporal_score=0.8 - n / 12, rrf_score=0.0) for n in range(8)])
    local, pool = _merge_auxiliary_ranks([*base, semantic], graph, temporal,
                                         {("turn", item.turn_id): 1.0 for item in base})
    keys = [item.turn_id for item in pool]
    assert keys[:RERANK_LIMIT] == [item.turn_id for item in [*base[:-1], semantic]]
    assert keys[RERANK_LIMIT:] == [item.turn_id for item in graph[:GRAPH_EXTRA_RERANK_SLOTS]] + [
        item.turn_id for item in temporal[2:2 + TEMPORAL_EXTRA_RERANK_SLOTS]
    ]
    assert set(item.turn_id for item in local[:5]) == {item.turn_id for item in base[:5]}
    assert all(item.rrf_score == (item.fts_rrf or 0) + (item.dense_rrf or 0) for item in pool)
    assert pool[RERANK_LIMIT].graph_score == 1.0 and pool[RERANK_LIMIT].temporal_score == 0.9


def test_optional_occurrence_keeps_legacy_wire_fields_out():
    assert not any(key.startswith("temporal_") for key in Evidence(kind="turn", layer="L3", content="note").model_dump())
    assert not any(key.startswith("temporal_") for key in EvidenceTrace().model_dump())
    data = {"candidates": [{"occurred_at": {"unexpected": "shape"}, "occurred_end": "2023-01"},
                           {"occurred_at": "1900-01", "occurred_end": "2023-02-30"}]}
    assert _extraction_input(data) == {"candidates": [{"occurred_at": None, "occurred_end": None},
                                                    {"occurred_at": "1900-01", "occurred_end": None}]}


def test_worker_writes_explicit_occurrence_without_extra_model_request(authority):
    class LocalModel:
        def __init__(self):
            self.calls = []

        async def complete(self, messages, *, operation):
            self.calls.append(operation)
            assert "occurred_at" in messages[0]["content"]
            item = json.loads(messages[-1]["content"])
            return ModelReply(json.dumps({"candidates": [{
                "memory_type": "fact", "visibility": "task", "slot_key": "equipment",
                "confidence": 1.0, "value": "network scanners", "content": "The workshop uses network scanners.",
                "source_quote": "The workshop uses network scanners.", "source_turn_id": item["source_turn_id"],
                "source_turn_seq": item["source_turn_seq"], "occurred_at": "2021-04", "occurred_end": "2021-05",
            }]}), TokenUsage())

    class LocalIndex(LexicalMemoryService):
        async def index_turns(self, scope, turns):
            return {}

        async def sync_results(self, results):
            return None

    source = authority.append_user_turn(SCOPE, "The workshop uses network scanners.", 7)
    reply = authority.finish_turn(SCOPE, source, "Received.", 2)
    model = LocalModel()
    service = LocalIndex(authority, None, None, enable_temporal_index=True)
    worker = ConsolidationWorker(service, model, None, automatic=False, batch_size=4, idle_seconds=1)
    assert asyncio.run(worker.drain(compact=False))["done"] == 1
    assert model.calls == ["extract"]
    (memory,) = authority.list_memories(SCOPE)
    start, _, _ = parse_explicit_occurred("2021-04")
    _, end, _ = parse_explicit_occurred("2021-05")
    events = authority.search_temporal_spans(SCOPE, start, end)
    assert [(item.target_id, item.span_kind, item.start_ms, item.end_ms) for item in events] == [
        (memory.memory_id, "event", start, end)
    ]
    start, end, _ = parse_explicit_occurred(source.created_at.date().isoformat())
    spans = authority.search_temporal_spans(SCOPE, start, end)
    assert {item.target_id for item in spans if item.span_kind == "recorded"} == {
        source.turn_id, reply.turn_id, memory.memory_id,
    }


def test_bilingual_synthetic_occurrence_recall(authority):
    result = asyncio.run(measure(authority))
    assert result["strict_gain"] and result["hits"]["arm4"] == result["count"] == 12


def test_temporal_index_defaults_on_and_can_be_disabled(tmp_path, monkeypatch):
    path = tmp_path / "settings.env"
    monkeypatch.delenv("MEMWEAVE_ENABLE_TEMPORAL_INDEX", raising=False)
    assert Settings().enable_temporal_index
    assert Settings.from_env(path).enable_temporal_index
    monkeypatch.setenv("MEMWEAVE_ENABLE_TEMPORAL_INDEX", "false")
    assert not Settings.from_env(path).enable_temporal_index


def test_thread_local_snapshots_share_writes_only_after_release(tmp_path):
    repo = SQLiteRepository(tmp_path / "state.sqlite")
    repo.initialize()
    old = repo.append_user_turn(SCOPE, "Old anchor", 2)
    repo.upsert_temporal_spans(SCOPE, "turn", old.turn_id, old.turn_seq,
                               [TemporalMention("recorded", "instant", 0, 0)])
    readers_ready = Barrier(3)
    written = Event()

    def read_snapshot():
        with repo.temporal_read_snapshot():
            assert repo.get_latest_recorded_ms(SCOPE) == 0
            with repo._temporal_connection() as handle:
                readers_ready.wait(timeout=5)
                assert written.wait(5)
                assert repo.get_latest_recorded_ms(SCOPE) == 0
                assert [span.target_id for span in repo.search_temporal_spans(SCOPE, 0, 1)] == [old.turn_id]
        with repo._connection() as reused:
            assert reused is handle and not reused.in_transaction
        assert repo.get_latest_recorded_ms(SCOPE) == 1
        return handle

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(read_snapshot)
            second = workers.submit(read_snapshot)
            try:
                readers_ready.wait(timeout=5)
                new = repo.append_user_turn(SCOPE, "New anchor", 2)
                repo.upsert_temporal_spans(SCOPE, "turn", new.turn_id, new.turn_seq,
                                           [TemporalMention("recorded", "instant", 1, 1)])
            finally:
                written.set()
            assert first.result(timeout=5) is not second.result(timeout=5)
    finally:
        repo.close()


def test_close_drains_active_reader_and_releases_all_temporary_handles(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        repo = SQLiteRepository(Path(directory) / "state.sqlite")
        repo.initialize()
        borrowing = Event()
        release = Event()
        closing_began = Event()
        closed = Event()

        def borrow():
            with repo._connection() as handle:
                handle.execute("BEGIN")
                handle.execute("SELECT COUNT(*) FROM turns").fetchone()
                borrowing.set()
                assert release.wait(5)
                return handle

        def close():
            closing_began.set()
            repo.close()
            closed.set()

        with repo._connection() as main_handle:
            main_handle.execute("SELECT COUNT(*) FROM turns").fetchone()
        with ThreadPoolExecutor(max_workers=2) as workers:
            reader = workers.submit(borrow)
            try:
                assert borrowing.wait(5)
                closer = workers.submit(close)
                assert closing_began.wait(5)
                assert not closed.wait(0.05)
            finally:
                release.set()
            worker_handle = reader.result(timeout=5)
            closer.result(timeout=5)
        for handle in (main_handle, worker_handle):
            with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
                handle.execute("SELECT 1")
        with repo._connection() as reopened:
            assert reopened is not main_handle and reopened is not worker_handle
        repo.close()
        repo.close()
        assert not repo._tracked_read_connections
    assert not Path(directory).exists()
