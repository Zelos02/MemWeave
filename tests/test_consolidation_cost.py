import asyncio
import json
from dataclasses import dataclass
from math import sqrt
from types import SimpleNamespace

import pytest

from memweave.core.budget import memory_evidence
from memweave.core.extractor import estimate_extract_input_tokens
from memweave.llm import FakeEmbedding, ModelReply
from memweave.profiles import Profile, ProfileCatalog
from memweave.schemas import ConsolidationDecision, MemoryWrite, Scope, TokenUsage
from memweave.worker import consolidation
from memweave.worker.consolidation import ConsolidationWorker

from test_storage_contract import authority, pg_authority


SCOPE = Scope(user_id="consolidation-cost", project_id="project", task_id="task", session_id="session")
USAGE = TokenUsage(prompt_tokens=13, output_tokens=2)


@dataclass(frozen=True)
class Assertion:
    slot: str
    value: str | None
    kind: str = "task_state"
    visibility: str = "task"
    intent: str = "assert"


class OfflineModel:
    def __init__(self, assertions, aliases=None):
        self.assertions = assertions
        self.aliases = aliases or {}
        self.calls = []
        self.choices = []

    def choose(self, request):
        candidate = request["candidate"]
        current = request["current"]
        if current is None and (key := self.aliases.get(candidate["slot_key"])):
            current = next((item for item in request["similar"] if item["slot_key"] == key), None)
        if candidate["intent"] == "retract":
            action = "DELETE" if current else "NOOP"
        else:
            action = "UPDATE" if current else "ADD"
        return {"action": action, "target_memory_id": current["memory_id"] if current else None, "reason": "Fixture choice"}

    async def complete(self, messages, *, operation):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((operation, payload))
        if operation in {"extract", "extract_batch"}:
            candidates = []
            for turn in payload.get("turns", [payload]):
                if assertion := self.assertions.get(turn["user_text"]):
                    candidates.append({
                        "source_turn_id": turn["source_turn_id"], "source_turn_seq": turn["source_turn_seq"],
                        "source_quote": turn["user_text"], "content": turn["user_text"], "confidence": 1.0,
                        "slot_key": assertion.slot, "value": assertion.value, "memory_type": assertion.kind,
                        "visibility": assertion.visibility, "intent": assertion.intent,
                    })
            reply = {"candidates": candidates}
        else:
            assert operation in {"decide", "decide_batch"}
            requests = payload["requests"] if operation == "decide_batch" else [payload]
            choices = [self.choose(request) for request in requests]
            self.choices.append((operation, choices))
            reply = ({"decisions": [{"index": request["index"], **choice}
                                    for request, choice in reversed(list(zip(requests, choices, strict=True)))]}
                     if operation == "decide_batch" else choices[0])
        return ModelReply(json.dumps(reply), USAGE)


class OfflineMemory:
    def __init__(self, repo, *, fake_embedding=None, semantic_matches=None):
        self.repo = repo
        self.fake_embedding = fake_embedding
        self.semantic_matches = semantic_matches or {}
        self.search_results = {}

    async def search(self, scope, query, *, limit):
        slot = query.split()[0]
        lexical = await asyncio.to_thread(self.repo.search_fts, scope, query, limit=limit)
        lexical_ranks = {memory.memory_id: rank for rank, memory in enumerate(lexical, 1)}
        important = self.semantic_matches.get(slot)
        memories = lexical if important is None else [important, *[item for item in lexical if item != important]][:limit]
        dense = [None] * len(memories)
        if self.fake_embedding and memories:
            query_vector, *vectors = await self.fake_embedding.embed([query, *[memory.content for memory in memories]])
            query_norm = sqrt(sum(value * value for value in query_vector))
            dense = [sum(left * right for left, right in zip(query_vector, vector, strict=True))
                     / (query_norm * sqrt(sum(value * value for value in vector))) for vector in vectors]
        if important is not None:
            dense[0] = 0.75
        evidence = [
            memory_evidence(memory).model_copy(update={"fts_rank": lexical_ranks.get(memory.memory_id), "dense_score": score})
            for memory, score in zip(memories, dense, strict=True)
        ]
        self.search_results[slot] = evidence
        return evidence, memories

    async def sync_results(self, results):
        pass

    async def index_turns(self, scope, turns):
        pass


def add_source(repo, text):
    return repo.append_user_turn(SCOPE, text, len(text))


def enqueue(repo, text, *, profile="general"):
    turn = add_source(repo, text)
    repo.finish_turn(SCOPE, turn, "Assistant reply stays outside extraction.", 10, profile_id=profile)
    return turn


def seed(repo, slot, value, *, kind="task_state", visibility="task", text=None):
    turn = add_source(repo, text or f"The previously confirmed {slot} is {value}.")
    guard = repo.get_write_guard(SCOPE, visibility, kind, slot)
    written = repo.write_memory(SCOPE, MemoryWrite(
        source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, expected_version=guard.expected_version,
        slot_key=slot, value=value, content=turn.content, memory_type=kind, visibility=visibility,
    ), task_state=kind == "task_state")
    assert written.audit.action == "ADD"
    return written.memory


def seed_facts(repo, records, *, kind="fact"):
    source = enqueue(repo, "This is the acknowledged archive input.")
    job, = repo.claim_batch(1)
    assert job.source_turn_seq == source.turn_seq
    rows = repo.apply_job(job.job_id, job.attempts, [
        ConsolidationDecision(action="ADD", expected_version=0, slot_key=key, value=content, content=content,
                              memory_type=kind, visibility="task", confidence=1, reason="Seeded archive")
        for key, content in records
    ], TokenUsage())
    assert len(rows) == len(records) and {item.audit.action for item in rows} == {"ADD"}


def run_worker(repo, model, *, memory=None, profiles=None, batch_size=12):
    worker = ConsolidationWorker(memory or OfflineMemory(repo), model, None, automatic=False, batch_size=batch_size,
                                 idle_seconds=1, profiles=profiles)
    trace = []
    status = asyncio.run(worker.drain(compact=False, trace=trace))
    assert status["total_usage"].total_tokens == USAGE.total_tokens * len(model.calls)
    return status, trace


def committed(trace):
    return [event for event in trace if event["stage"] == "apply_job"]


@pytest.mark.parametrize("count", [6, 12])
def test_cross_job_decision_batches_keep_source_order_and_versions(authority, count):
    originals = [seed(authority, f"setting_{index}", f"Old{index}") for index in range(count)]
    assertions = {f"Confirmed setting {index} changed to New{index}.": Assertion(f"setting_{index}", f"New{index}")
                  for index in range(count)}
    turns = [enqueue(authority, message) for message in assertions]
    model = OfflineModel(assertions)
    status, trace = run_worker(authority, model)

    assert status["processed"] == status["done"] == count
    assert status["failed"] == status["pending"] == 0
    assert model.calls[0][0] == "extract_batch"
    decision_calls = model.calls[1:]
    assert 1 <= len(decision_calls) <= 2
    assert all(operation == "decide_batch" for operation, _ in decision_calls)
    submitted = [item["candidate"]["source_turn_id"] for _, payload in decision_calls for item in payload["requests"]]
    assert submitted == [turn.turn_id for turn in turns]
    assert [event["source_turn_id"] for event in committed(trace)] == submitted
    assert [event["decisions"][0]["expected_version"] for event in committed(trace)] == list(range(count, count * 2))
    assert [event["results"][0]["action"] for event in committed(trace)] == ["UPDATE"] * count
    for index, original in enumerate(originals):
        old, current = authority.list_memories(SCOPE, "history", slot_key=f"setting_{index}")
        assert (old.memory_id, old.superseded_by, current.source_turn_id) == (original.memory_id, current.memory_id, turns[index].turn_id)
        assert (old.version, old.status, current.version, current.status) == (1, "superseded", 2, "active")
    core, = authority.get_core_blocks(SCOPE)
    assert core.version == count * 2


def test_fresh_cross_slot_task_state_uses_the_committed_block_version(authority):
    assertions = {"The delivery venue is Cedar Hall.": Assertion("venue", "Cedar Hall"),
                  "The display format is Markdown.": Assertion("format", "Markdown")}
    for message in assertions:
        enqueue(authority, message)
    status, trace = run_worker(authority, OfflineModel(assertions))
    assert status["done"] == 2
    assert [(event["decisions"][0]["expected_version"], event["results"][0]["action"])
            for event in committed(trace)] == [(0, "ADD"), (1, "ADD")]
    block, = authority.get_core_blocks(SCOPE)
    assert block.version == 2 and block.content_json == {"venue": "Cedar Hall", "format": "Markdown"}


@pytest.mark.parametrize("variant", ["same-slot", "earlier-add", "preplanned-alias", "retract-alias"])
def test_group_conflicts_resolve_against_real_committed_targets(authority, variant):
    baseline = seed(authority, "baseline", "TF-IDF") if variant in {"preplanned-alias", "retract-alias"} else None
    first_key = "evaluation_baseline" if variant in {"preplanned-alias", "retract-alias"} else "baseline"
    second_key = "baseline" if variant == "same-slot" else "retrieval_baseline"
    retract = variant == "retract-alias"
    assertions = {
        "The experiment baseline is Naive-RAG.": Assertion(first_key, "Naive-RAG"),
        ("I retract the earlier retrieval baseline." if retract else "The retrieval baseline is now BM25."):
            Assertion(second_key, None if retract else "BM25", intent="retract" if retract else "assert"),
    }
    turns = [enqueue(authority, message) for message in assertions]
    model = OfflineModel(assertions, {"evaluation_baseline": "baseline", "retrieval_baseline": "baseline"})
    status, trace = run_worker(authority, model)
    first, second = committed(trace)
    first_write, second_write = first["results"][0], second["results"][0]
    expected = ["UPDATE" if baseline else "ADD", "DELETE" if retract else "UPDATE"]
    assert status["done"] == 2 and [first_write["action"], second_write["action"]] == expected
    assert second["decisions"][0]["target_memory_id"] == first_write["memory_id"]
    assert not first_write["memory_id"].startswith("planned-")
    if baseline:
        operation, planned = model.choices[0]
        assert operation == "decide_batch"
        assert [choice["target_memory_id"] for choice in planned] == [baseline.memory_id] * 2
        assert model.choices[-1][1][0]["target_memory_id"] == first_write["memory_id"]
    chain = authority.list_memories(SCOPE, "history", slot_key="baseline")
    if retract:
        assert authority.list_memories(SCOPE, slot_key="baseline") == []
        assert [(memory.value, memory.status) for memory in chain] == [("TF-IDF", "superseded"), ("Naive-RAG", "superseded")]
        assert chain[-1].valid_to is not None and chain[-1].superseded_by is not None
    else:
        assert chain[-2].superseded_by == chain[-1].memory_id
        assert chain[-1].source_turn_id == turns[-1].turn_id and chain[-1].status == "active"
    assert {memory.slot_key for memory in authority.list_memories(SCOPE, "history")} == {"baseline"}


@pytest.mark.parametrize("kind", ["fact", "decision"])
def test_large_store_common_name_with_fake_vectors_can_add_without_decide(authority, kind):
    seed_facts(authority, [(f"archive_recipe_{index}", f"Maria bakes rye bread during her pottery class {index}.")
                           for index in range(60)], kind=kind)
    text = "Maria paints watercolor murals."
    enqueue(authority, text)
    model = OfflineModel({text: Assertion("watercolor_hobby", "watercolor murals", kind)})
    memory = OfflineMemory(authority, fake_embedding=FakeEmbedding())
    status, trace = run_worker(authority, model, memory=memory)
    evidence = memory.search_results["watercolor_hobby"]
    assert len(evidence) >= 3 and all(hit.fts_rank is not None and hit.dense_score < 0.68 for hit in evidence)
    assert [operation for operation, _ in model.calls] == ["extract"]
    assert status["processed"] == 1 and committed(trace)[0]["results"][0]["action"] == "ADD"


def test_large_store_keeps_fact_semantic_and_core_alias_updates(authority):
    seed_facts(authority, [(f"archive_recipe_{index}", f"Maria bakes rye bread at location {index}.")
                           for index in range(60)])
    fact = seed(authority, "deployment_region", "Dublin", kind="fact")
    task = seed(authority, "baseline", "Naive-RAG", text="Maria confirmed the experiment baseline is Naive-RAG.")
    preference = seed(authority, "coffee_style", "pourover", kind="preference", visibility="user",
                      text="I prefer pourover coffee.")
    for index in range(5):
        seed(authority, f"task_extra_{index}", f"Task{index}")
        seed(authority, f"profile_extra_{index}", f"Preference{index}", kind="preference", visibility="user")

    assertions = {
        "Her chosen direction is now Zurich.": Assertion("hosting_location", "Zurich", "fact"),
        "Maria changed the experiment baseline to BM25.": Assertion("evaluation_baseline", "BM25"),
        "I prefer espresso coffee now.": Assertion("coffee_preparation", "espresso", "preference", "user"),
    }
    for message in assertions:
        enqueue(authority, message)
    model = OfflineModel(assertions, {
        "hosting_location": "deployment_region", "evaluation_baseline": "baseline", "coffee_preparation": "coffee_style",
    })
    memory = OfflineMemory(authority, fake_embedding=FakeEmbedding(), semantic_matches={"hosting_location": fact})
    status, trace = run_worker(authority, model, memory=memory)
    assert status["processed"] == 3
    decisions = [event["decisions"][0] for event in committed(trace)]
    assert [row["action"] for row in decisions] == ["UPDATE"] * 3
    assert [row["target_memory_id"] for row in decisions] == [fact.memory_id, task.memory_id, preference.memory_id]
    fact_request = next(item for operation, payload in model.calls if operation == "decide_batch"
                        for item in payload["requests"] if item["candidate"]["slot_key"] == "hosting_location")
    assert 1 <= len(fact_request["similar"]) <= 3


def test_prompt_hints_are_bounded_without_losing_a_literal_local_slot(authority):
    profile = Profile(id="slot-cost", label="Slot cost", recommended_slots={"preferred_output": "Document output"},
                      slot_aliases={"canonical_legacy": ["zz_local_alias"]})
    catalog = ProfileCatalog()
    catalog.profiles[profile.id] = profile
    old = seed(authority, "zz_local_alias", "violet", kind="fact")
    seed_facts(authority, [(f"catalog_{index:03}", f"Catalog record {index}.") for index in range(157)]
               + [("preferred_output", "Document output"), ("sapphire_inventory", "A previous sapphire inventory.")])
    text = "The blue sapphire is confirmed."
    enqueue(authority, text, profile=profile.id)
    model = OfflineModel({text: Assertion("zz_local_alias", "blue", "fact")})
    status, trace = run_worker(authority, model, profiles=catalog)
    payload = model.calls[0][1]
    chosen = payload["active_slots"]["fact"]
    assert sum(map(len, payload["active_slots"].values())) <= 32
    assert {"preferred_output", "sapphire_inventory"}.issubset(chosen)
    assert "zz_local_alias" not in chosen
    decision, = committed(trace)[0]["decisions"]
    assert status["processed"] == 1 and decision["slot_key"] == "zz_local_alias"
    assert decision["target_memory_id"] == old.memory_id
    assert authority.list_memories(SCOPE, slot_key="canonical_legacy") == []


def test_job_apply_failure_isolated_with_exact_provider_usage(authority, monkeypatch):
    slots = ["venue", "layout", "format"]
    for slot in slots:
        seed(authority, slot, "old")
    assertions = {f"The confirmed {slot} changes to New{index}.": Assertion(slot, f"New{index}") for index, slot in enumerate(slots)}
    for message in assertions:
        enqueue(authority, message)
    apply = authority.apply_job
    fail = authority.fail_job
    failures = []

    def fail_one(job_id, attempt, decisions, usage):
        if decisions and decisions[0].slot_key == "layout":
            assert authority.list_memories(SCOPE, slot_key="venue")[0].value == "New0"
            raise OSError("Fixture failure of only the layout job")
        return apply(job_id, attempt, decisions, usage)

    def observe_failure(job_id, attempt, reason, max_attempts, usage):
        next_status = fail(job_id, attempt, reason, max_attempts, usage)
        failures.append((job_id, attempt, next_status))
        return next_status

    monkeypatch.setattr(authority, "apply_job", fail_one)
    monkeypatch.setattr(authority, "fail_job", observe_failure)
    model = OfflineModel(assertions)
    status, trace = run_worker(authority, model)
    assert status["processed"] == 3 and status["done"] == 2 and status["failed"] == 1
    assert [(attempt, state) for _, attempt, state in failures] == [(1, "pending"), (2, "pending"), (3, "failed")]
    assert len({job_id for job_id, _, _ in failures}) == 1
    assert [event["decisions"][0]["slot_key"] for event in committed(trace)] == ["venue", "format"]
    assert [authority.list_memories(SCOPE, slot_key=slot)[0].value for slot in slots] == ["New0", "old", "New2"]
    assert [operation for operation, _ in model.calls] == ["extract_batch", "decide_batch", "extract", "decide", "extract", "decide"]


def test_extraction_chunks_follow_token_budget_without_truncating_oversized_turn(authority, monkeypatch):
    texts = ["The workshop is at Cedar Hall.", "The confirmed topic is ceramics.",
             "The original record includes " + " ".join(f"clause{index}" for index in range(1300)) + " and the final seal."]
    turns = [enqueue(authority, text) for text in texts]
    model = OfflineModel({})
    worker = ConsolidationWorker(OfflineMemory(authority), model, None, automatic=False, batch_size=12, idle_seconds=1)
    active = {"task_state": [], "preference": []}
    jobs = [SimpleNamespace(source_turn=turn) for turn in turns]
    cap = estimate_extract_input_tokens(jobs[:2], worker.extract_count, active_slots=active)
    assert estimate_extract_input_tokens(jobs[2:], worker.extract_count, active_slots=active) > cap
    monkeypatch.setattr(consolidation, "EXTRACT_INPUT_SOFT_LIMIT", cap)
    status = asyncio.run(worker.drain(compact=False))
    assert status["done"] == 3 and status["total_usage"].total_tokens == 2 * USAGE.total_tokens
    assert [operation for operation, _ in model.calls] == ["extract_batch", "extract"]
    assert [turn["user_text"] for turn in model.calls[0][1]["turns"]] == texts[:2]
    assert model.calls[1][1]["user_text"] == texts[2]
