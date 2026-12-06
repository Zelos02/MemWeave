import asyncio
from datetime import UTC, datetime, timedelta

from memweave.core.budget import Assembler, TokenCounter
from memweave.core.memory import EXPANSION_EXTRA_RERANK_SLOTS, RERANK_LIMIT, MemoryService
from memweave.schemas import MemoryWrite, QueryExpansionTelemetry, Scope, TurnVectorHit, VectorHit
from memweave.storage import pg_store
from memweave.storage.sqlite_store import SQLiteRepository, _timestamp

from test_storage_contract import authority, pg_authority

SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="current")
NOW = datetime(2024, 1, 1, tzinfo=UTC)
QUERY = "primer"
SUB_QUERIES = ["variant", "alternative"]


def _record(repo, content, days, *, scope=SCOPE):
    stamp = _timestamp if isinstance(repo, SQLiteRepository) else pg_store._timestamp
    with repo._connection(write=True) as connection:
        return repo._insert_turn(connection, scope, "user", content, 10, stamp(NOW + timedelta(days=days)))


def _write(repo, turn, slot, version):
    result = repo.write_memory(SCOPE, MemoryWrite(
        source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, content=turn.content,
        value=turn.content, slot_key=slot, memory_type="task_state", visibility="task", expected_version=version,
    ), task_state=True)
    assert result.memory is not None, result.audit.reason
    return result.memory


class Expander:
    def __init__(self, queries=SUB_QUERIES):
        self.queries = queries
        self.calls = []

    async def expand(self, query, *, mode, as_of, top_dense_score, telemetry):
        self.calls.append((query, mode, as_of, top_dense_score))
        if self.queries:
            telemetry.triggered = True
            telemetry.status = "expanded"
            telemetry.expanded_queries = self.queries
        return self.queries


class Embedding:
    def __init__(self):
        self.calls = []
        self.fail_sub_queries = False

    async def embed(self, queries):
        self.calls.append(queries)
        if self.fail_sub_queries and queries == SUB_QUERIES:
            raise RuntimeError("simulated query expansion embedding failure")
        return [[float([QUERY, *SUB_QUERIES].index(query))] for query in queries]


class Vectors:
    def __init__(self, turns, memories=None):
        self.turns = turns
        self.memories = memories or {}

    def has_turn_vectors(self, scope):
        return True

    def search_turns(self, scope, vector, limit):
        return [TurnVectorHit(turn_id=turn.turn_id, score=score) for turn, score in self.turns.get(vector[0], [])][:limit]

    def search(self, scope, vector, limit):
        return [VectorHit(memory_id=memory.memory_id, version=memory.version, score=score)
                for memory, score in self.memories.get(vector[0], [])][:limit]


class Reranker:
    def __init__(self):
        self.calls = []

    async def rerank(self, query, documents):
        self.calls.append((query, documents))
        return [0.96 if "complete clue" in text else 0.88 if "original lead" in text else 0.55 for text in documents]


def _options(user, **updates):
    return {"mode": "current", "as_of": None, "before_seq": user.turn_seq, "exclude_turn_ids": set(),
            "limit": 8, "has_memories": False, "has_history": True, **updates}


def test_qe_uses_one_embedding_batch_adds_six_slots_and_keeps_leading_raw_evidence(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    legacy = [_record(repo, f"primer original lead {number}" if number < 3 else f"primer background {number}",
                      number, scope=SCOPE.model_copy(update={"session_id": str(number)})) for number in range(1, 31)]
    slots = ["equipment", "budget", "deadline", "location", "people", "policy", "materials", "service"]
    memories = [_write(repo, _record(repo, f"primer for {slot}", 40 + number), slot, number)
                for number, slot in enumerate(slots)]
    clue = _record(repo, "variant and alternative supply an exact complete clue", 50)
    extras = [_record(repo, f"variant note {number}", number + 50) for number in range(1, 9)]
    user = _record(repo, "Which sources explain the decision?", 70)
    embedding, reranker = Embedding(), Reranker()
    vectors = Vectors({0: [(turn, 0.60) for turn in legacy], 1: [(turn, 0.90) for turn in [clue, *extras]],
                       2: [(clue, 0.90)]}, {0: [(item, 0.57) for item in memories]})
    service = MemoryService(repo, vectors, embedding, reranker)

    async def run():
        baseline_trace, trace = [], []
        options = _options(user, has_memories=True)
        baseline = await service.search_joint(SCOPE, QUERY, trace=baseline_trace, **options)
        expander, telemetry = Expander(), QueryExpansionTelemetry()
        candidates, selected, sources, pairs = await service.search_joint(
            SCOPE, QUERY, trace=trace, query_expander=expander, expansion=telemetry, **options,
        )

        assert embedding.calls == [[QUERY], [QUERY], SUB_QUERIES]
        assert expander.calls == [(QUERY, "current", None, 0.60)]
        assert telemetry.triggered and telemetry.expanded_queries == SUB_QUERIES
        [off, on] = reranker.calls
        assert off[0] == on[0] == QUERY and on[1][:len(off[1])] == off[1]
        assert len(off[1]) == RERANK_LIMIT and len(on[1]) - len(off[1]) == EXPANSION_EXTRA_RERANK_SLOTS == 6
        old_trace = [item.model_dump() for item in baseline_trace if item.stage == "pre_rerank"]
        new_trace = [item.model_dump() for item in trace if item.stage == "pre_rerank"]
        assert new_trace[:len(old_trace)] == old_trace
        assert any(item.stage == "expansion_channel" and item.drop_reason == "channel_limit" for item in trace)
        assert candidates[0].turn_id == clue.turn_id
        assert selected[:2] == baseline[1][:2] and selected[2] == clue

        assembler = Assembler(TokenCounter(), 4096, 640)
        prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
        assembler.add_archival(prompt, user, selected, sources, pairs=pairs, compact=True)
        injected = [item.turn_id for item in prompt.telemetry.injected if item.layer == "L3"]
        assert all(turn.turn_id in injected for turn in [*baseline[1][:2], clue])
        assert clue.turn_id not in prompt.telemetry.truncated_turn_ids

    asyncio.run(run())


def test_qe_applies_scope_horizon_exclusions_and_current_inactive_guard(authority):
    repo = authority
    legacy = [_record(repo, f"primer baseline {number}", number) for number in range(2)]
    obsolete = _record(repo, "variant obsolete approval", 2)
    old_memory = _write(repo, obsolete, "approval", 0)
    fresh = _record(repo, "fresh approved value", 3)
    _write(repo, fresh, "approval", 1)
    valid = _record(repo, "variant complete clue", 4)
    excluded = _record(repo, "variant working-only text", 4)
    excluded_memory = _write(repo, excluded, "extra", 2)
    later = _record(repo, "variant past timestamp", 10)
    user = _record(repo, "User query goes here", 5)
    future = _record(repo, "variant transaction future", 4)
    foreign = _record(repo, "variant confidential", 4, scope=SCOPE.model_copy(update={"task_id": "foreign"}))
    reranker = Reranker()
    vectors = Vectors({0: [(turn, 0.40) for turn in legacy], 1: [(turn, 0.99) for turn in
                       (obsolete, valid, excluded, later, future, foreign)]},
                      {1: [(old_memory, 0.99), (excluded_memory, 0.98)]})
    service = MemoryService(repo, vectors, Embedding(), reranker)

    async def run():
        trace, expander = [], Expander()
        current = _options(user, has_memories=True, exclude_turn_ids={excluded.turn_id})
        _, selected, _, _ = await service.search_joint(SCOPE, QUERY, trace=trace, query_expander=expander, **current)
        _, documents = reranker.calls[-1]
        assert valid in selected and valid.content in documents
        assert all(turn.content not in documents for turn in (obsolete, excluded, future, foreign))
        assert any(item.drop_reason == "inactive_superseded_guard" and item.turn_id == obsolete.turn_id for item in trace)
        assert all(item.turn_id not in {future.turn_id, foreign.turn_id} for item in trace)

        historic = dict(current, mode="as_of", as_of=valid.created_at)
        await service.search_joint(SCOPE, QUERY, query_expander=expander, **historic)
        assert len(expander.calls) == 1
        # The shared eligibility path also enforces both bounds if passed historical inputs.
        historical, _, _ = await service._expanded_candidates(
            SCOPE, SUB_QUERIES, "as_of", valid.created_at, user.turn_seq, {excluded.turn_id},
            25, 40, True, [], {}, [],
        )
        ids = {item.turn_id for item in historical}
        assert valid.turn_id in ids and obsolete.turn_id in ids
        assert not ids.intersection({later.turn_id, future.turn_id, excluded.turn_id, foreign.turn_id})

    asyncio.run(run())


def test_qe_with_no_subqueries_or_failed_embedding_keeps_the_off_results(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    ordinary = [_record(repo, f"primer result {number}", number) for number in range(2)]
    user = _record(repo, "User query", 3)
    embedding, reranker = Embedding(), Reranker()
    service = MemoryService(repo, Vectors({0: [(turn, 0.40) for turn in ordinary]}), embedding, reranker)

    async def run():
        off_trace, empty_trace = [], []
        options = _options(user)
        off = await service.search_joint(SCOPE, QUERY, trace=off_trace, **options)
        empty = await service.search_joint(SCOPE, QUERY, trace=empty_trace, query_expander=Expander([]), **options)
        assert off == empty and off_trace == empty_trace
        assert embedding.calls == [[QUERY], [QUERY]]

        embedding.fail_sub_queries = True
        fallback_trace, telemetry = [], QueryExpansionTelemetry()
        fallback = await service.search_joint(SCOPE, QUERY, trace=fallback_trace,
                                              query_expander=Expander(), expansion=telemetry, **options)
        assert fallback == off
        assert telemetry.triggered and telemetry.status == "fallback"
        assert fallback_trace[0].drop_reason == "expansion_retrieval_unavailable"
        assert fallback_trace[1:] == off_trace and len(set(repr(call) for call in reranker.calls)) == 1

    asyncio.run(run())
