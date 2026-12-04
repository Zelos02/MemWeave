import asyncio
import json

import pytest

from memweave.core.budget import memory_evidence
from memweave.core.consolidator import decide, decide_batch
from memweave.core.extractor import UsageLedger
from memweave.llm import FakeConsolidator, ModelReply
from memweave.schemas import Candidate, MemoryWrite, Scope, TokenUsage
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker


@pytest.fixture
def authority(tmp_path):
    repo = SQLiteRepository(tmp_path / "state.db")
    repo.initialize()
    return repo, Scope(user_id="u", project_id="p", task_id="t", session_id="s")


def seed_slots(repo, scope, slots):
    turn = repo.append_user_turn(scope, "Initial slot values.", 20)
    return [repo.write_memory(scope, MemoryWrite(
        source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, expected_version=index,
        slot_key=slot, content=f"{slot}: 1", value=1, memory_type="task_state", visibility="task",
    )).memory for index, slot in enumerate(slots)]


def candidate(turn, slot, value=2):
    return Candidate(
        source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, slot_key=slot,
        value=value, content=f"{slot}: {value}", memory_type="task_state", visibility="task", confidence=1,
    )


class SearchProbe:
    def __init__(self, repo, hits=None):
        self.repo = repo
        self.hits = hits or {}

    async def search(self, scope, query, *, limit):
        return self.hits.get(query.split()[0], ([], []))

    async def sync_results(self, results):
        pass


class DecisionProbe:
    def __init__(self, batch_response="valid"):
        self.calls = []
        self.batch_response = batch_response

    @staticmethod
    def choose(payload):
        current = payload["current"]
        return {"action": "UPDATE" if current else "ADD", "target_memory_id": (
            current["memory_id"] if current else None
        ), "reason": "Test choice"}

    async def complete(self, messages, *, operation):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((operation, payload))
        if operation == "decide_batch":
            if self.batch_response == "unsupported":
                raise NotImplementedError(operation)
            if self.batch_response == "malformed":
                return ModelReply('{"decisions":[]}', TokenUsage(prompt_tokens=11, output_tokens=2))
            data = {"decisions": [{"index": item["index"], **self.choose(item)} for item in reversed(payload["requests"])]}
        else:
            assert operation == "decide"
            data = self.choose(payload)
        return ModelReply(json.dumps(data), TokenUsage(prompt_tokens=11, output_tokens=2))


def test_large_alias_pool_requires_real_relevance_but_small_scope_checks_aliases(authority):
    repo, scope = authority
    slots = ["citations", "evidence", "review_window", "participant", "locale", "deliverable"]
    memories = seed_slots(repo, scope, slots)
    dense = memory_evidence(memories[0]).model_copy(update={"dense_score": 0.45})
    lexical = memory_evidence(memories[1]).model_copy(update={"fts_rank": 1})
    weak = memory_evidence(memories[4]).model_copy(update={"dense_score": 0.44})
    service = SearchProbe(repo, {
        "unrelated": ([weak], [memories[4]]),
        "sources": ([dense], [memories[0]]),
        "support": ([lexical], [memories[1]]),
    })
    turn = repo.append_user_turn(scope, "New values.", 11)
    probe = DecisionProbe()
    ledger = UsageLedger(probe)
    for key in ("unrelated", "sources", "support", "review-period"):
        assert asyncio.run(decide(service, scope, candidate(turn, key), ledger)).action == "ADD"
    assert [payload["candidate"]["slot_key"] for _, payload in probe.calls] == ["sources", "support", "review-period"]
    assert [[item["slot_key"] for item in payload["similar"]] for _, payload in probe.calls] == [
        ["citations"], ["evidence"], ["review_window"],
    ]

    small = scope.model_copy(update={"task_id": "small"})
    seed_slots(repo, small, slots[:5])
    small_turn = repo.append_user_turn(small, "One more value.", 15)
    asyncio.run(decide(SearchProbe(repo), small, candidate(small_turn, "alternate"), ledger))
    operation, payload = probe.calls[-1]
    assert operation == "decide"
    assert {item["slot_key"] for item in payload["similar"]} == set(slots[:5])


@pytest.mark.parametrize("batch_response", ["valid", "malformed", "unsupported"])
def test_batch_falls_back_to_single_choices_and_tracks_charged_tokens(authority, batch_response):
    repo, scope = authority
    seed_slots(repo, scope, ["budget", "deadline", "venue"])
    turn = repo.append_user_turn(scope, "Change the existing values.", 27)
    items = [candidate(turn, "budget"), candidate(turn, "deadline"), candidate(turn, "venue", 1)]
    probe = DecisionProbe(batch_response)
    ledger = UsageLedger(probe)
    choices = asyncio.run(decide_batch(SearchProbe(repo), scope, items, ledger))
    assert [(item.slot_key, item.action) for item in choices] == [
        ("budget", "UPDATE"), ("deadline", "UPDATE"), ("venue", "NOOP"),
    ]
    operations = [name for name, _ in probe.calls]
    assert operations == (["decide_batch"] if batch_response == "valid" else ["decide_batch", "decide", "decide"])
    billed = {"valid": 1, "malformed": 3, "unsupported": 2}[batch_response]
    assert ledger.usage.total_tokens == 13 * billed


def test_decision_batch_limits_requests_to_eight_distinct_slots(authority):
    repo, scope = authority
    slots = [f"setting_{index}" for index in range(10)]
    seed_slots(repo, scope, slots)
    turn = repo.append_user_turn(scope, "New values for all settings.", 28)
    probe = DecisionProbe()
    choices = asyncio.run(decide_batch(
        SearchProbe(repo), scope, [candidate(turn, slot) for slot in slots], UsageLedger(probe),
    ))
    assert [(name, len(payload["requests"])) for name, payload in probe.calls] == [
        ("decide_batch", 8), ("decide_batch", 2),
    ]
    assert [choice.slot_key for choice in choices] == slots


def test_repeated_slot_is_planned_and_applied_in_version_order(authority):
    repo, scope = authority
    seed_slots(repo, scope, ["budget"])
    turn = repo.append_user_turn(scope, "New values.", 11)
    repo.finish_turn(scope, turn, "", 0)
    job = repo.claim_job()
    candidates = [candidate(turn, "budget", 2), candidate(turn, "venue", 8),
                  candidate(turn, "budget", 3), candidate(turn, "budget", 3)]
    probe = DecisionProbe()
    ledger = UsageLedger(probe)
    decisions = asyncio.run(decide_batch(SearchProbe(repo), scope, candidates, ledger))
    assert [payload["current"]["value"] for operation, payload in probe.calls
            if operation == "decide" and payload["candidate"]["slot_key"] == "budget"] == [1, 2]
    assert [(item.slot_key, item.expected_version) for item in decisions] == [
        ("budget", 1), ("venue", 1), ("budget", 3), ("budget", 4),
    ]
    applied = repo.apply_job(job.job_id, job.attempts, decisions, ledger.usage)
    assert [item.audit.action for item in applied] == ["UPDATE", "ADD", "UPDATE", "NOOP"]
    assert [(item.version, item.value) for item in repo.list_memories(scope, "history", slot_key="budget")] == [
        (1, 1), (2, 2), (3, 3),
    ]


def test_worker_drain_can_skip_session_compaction(authority):
    repo, scope = authority

    class CompactionProbe:
        def __init__(self):
            self.calls = []

        async def compact(self, target):
            self.calls.append(target)

    async def process():
        compactor = CompactionProbe()
        worker = ConsolidationWorker(
            SearchProbe(repo), FakeConsolidator(), compactor, automatic=False, batch_size=16, idle_seconds=1,
        )
        job = repo.append_user_turn(scope, "好的。", 9)
        repo.finish_turn(scope, job, "", 0)
        assert (await worker.drain(compact=False))["processed"] == 1
        assert compactor.calls == []
        job = repo.append_user_turn(scope, "好的。", 9)
        repo.finish_turn(scope, job, "", 0)
        assert (await worker.drain())["processed"] == 1
        assert compactor.calls == [scope]

    asyncio.run(process())
