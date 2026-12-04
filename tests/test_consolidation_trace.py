import asyncio
import json

import pytest

from memweave.core.extractor import UsageLedger
from memweave.llm import ModelReply
from memweave.schemas import MemoryWrite, Scope, TokenUsage
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker


class LocalWorkerMemory:
    def __init__(self, repo):
        self.repo = repo

    async def search(self, scope, query, *, limit):
        return [], []

    async def sync_results(self, results):
        pass

    async def index_turns(self, scope, turns):
        pass


class ScriptedModel:
    def __init__(self):
        self.operations = []
        self.payloads = []

    async def complete(self, messages, *, operation):
        self.operations.append(operation)
        payload = json.loads(messages[-1]["content"])
        self.payloads.append(payload)
        if operation == "extract":
            item = {
                "memory_type": "task_state", "visibility": "task", "slot_key": "evaluation_baseline",
                "value": "BM25", "content": "The evaluation baseline is BM25.", "confidence": 0.9,
                "source_turn_id": payload["source_turn_id"], "source_turn_seq": payload["source_turn_seq"],
                "source_quote": "Change the baseline to BM25",
            }
            result = {"candidates": [
                dict(item, slot_key="unsupported", source_quote="This quote is absent"),
                dict(item, slot_key="tentative", value="RRF", source_quote="Is RRF allowed?"),
                dict(item, slot_key="wrong_visibility", visibility="user"),
                item,
            ]}
        else:
            assert operation == "decide"
            result = {"action": "UPDATE", "target_memory_id": payload["similar"][0]["memory_id"], "reason": "Alias"}
        return ModelReply(json.dumps(result), TokenUsage(prompt_tokens=12, output_tokens=3))


@pytest.mark.parametrize("enable_trace", [False, True])
def test_optional_consolidation_trace_observes_existing_decision_path(tmp_path, enable_trace):
    repo = SQLiteRepository(tmp_path / "trace.db")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    baseline = repo.append_user_turn(scope, "The baseline is TF-IDF.", 15)
    old = repo.write_memory(scope, MemoryWrite(
        source_turn_id=baseline.turn_id, source_turn_seq=baseline.turn_seq, expected_version=0,
        slot_key="baseline", content=baseline.content, value="TF-IDF", memory_type="task_state", visibility="task",
    )).memory
    turn = repo.append_user_turn(scope, "Change the baseline to BM25; Is RRF allowed?", 21)
    repo.finish_turn(scope, turn, "I will wait for confirmation.", 16, profile_id="academic")
    model = ScriptedModel()
    worker = ConsolidationWorker(
        LocalWorkerMemory(repo), model, None, automatic=False, batch_size=4, idle_seconds=1,
    )
    trace = []
    options = {"trace": trace} if enable_trace else {}

    status = asyncio.run(worker.drain(compact=False, **options))
    assert status["processed"] == 1
    assert status["total_usage"].total_tokens == 30
    assert model.operations == ["extract", "decide"]
    assert [(x.value, x.version) for x in repo.list_memories(scope, "history", slot_key="baseline")] == [
        ("TF-IDF", 1), ("BM25", 2),
    ]
    if not enable_trace:
        assert not trace
        return

    assert json.loads(json.dumps(trace)) == trace
    events = {}
    for event in trace:
        events.setdefault(event["stage"], []).append(event)
    source = {"source_turn_id": turn.turn_id, "source_turn_seq": turn.turn_seq, "user_text": turn.content}
    assert events["extract_request"][0]["inputs"] == [source]
    assert model.payloads[0] == {**source, **events["extract_request"][0]["hints"]}
    assert "I will wait for confirmation." not in json.dumps(events["extract_request"])
    assert len(events["extract_output"][0]["candidates"]) == 4
    assert [event["reason"] for event in events["extract_filter"]] == ["quote_supports", "quote_stance", "profile_fields"]
    assert events["profile_fields"][-1]["fields"]["slot_key"] == "evaluation_baseline"
    decide, = events["decide"]
    assert decide["request"]["similar"][0]["memory_id"] == old.memory_id
    assert decide["choice"]["reason"] == "Alias"
    assert decide["decision"]["slot_key"] == "baseline"
    apply, = events["apply_job"]
    assert apply["source_turn_id"] == turn.turn_id
    assert apply["results"][0]["action"] == "UPDATE"
    assert apply["results"][0]["version"] == 2


def test_batch_extract_request_and_trace_use_only_user_turns(tmp_path):
    repo = SQLiteRepository(tmp_path / "batch-trace.db")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    user_turns = [repo.append_user_turn(scope, message, 12) for message in (
        "Change the baseline to BM25.", "The deadline is September 1.",
    )]
    for turn in user_turns:
        repo.finish_turn(scope, turn, "I refuse to apply that change until you confirm.", 19)

    class EmptyModel:
        payload = None

        async def complete(self, messages, *, operation):
            assert operation == "extract_batch"
            self.payload = json.loads(messages[-1]["content"])
            return ModelReply('{"candidates":[]}', TokenUsage())

    model = EmptyModel()
    worker = ConsolidationWorker(LocalWorkerMemory(repo), model, None, automatic=False, batch_size=4, idle_seconds=1)
    trace = []
    status = asyncio.run(worker.drain(compact=False, trace=trace))
    assert status["processed"] == 2 and status["failed"] == 0
    request, = [event for event in trace if event["stage"] == "extract_request"]
    assert request["operation"] == "extract_batch"
    assert request["inputs"] == [{
        "source_turn_id": turn.turn_id, "source_turn_seq": turn.turn_seq, "user_text": turn.content,
    } for turn in user_turns]
    assert model.payload == {"turns": request["inputs"], **request["hints"]}


def test_traced_malformed_model_reply_includes_original_excerpt():
    raw = " \ninvalid response" + "x" * 800

    class MalformedModel:
        async def complete(self, messages, *, operation):
            return ModelReply(raw, TokenUsage(prompt_tokens=4, output_tokens=2))

    trace = []
    ledger = UsageLedger(MalformedModel(), trace=trace)
    with pytest.raises(json.JSONDecodeError):
        asyncio.run(ledger.request("test", {}, "decide"))
    assert ledger.usage.total_tokens == 6
    assert trace == [{"stage": "model_reply", "operation": "decide", "reply_excerpt": raw[:600], "truncated": True}]
