import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

from memweave.core.memory import MemoryService
from memweave.core.consolidator import DECISION_RULES
from memweave.llm import FakeEmbedding, ModelReply
from memweave.schemas import EntityMention, MemoryWrite, TemporalMention, TokenUsage
from memweave.storage.pg_store import PgVectorStore, PostgresRepository
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.worker.consolidation import ConsolidationWorker


def test_decision_prompt_keeps_merge_for_compatible_non_temporal_facts_only():
    assert "非时间性" in DECISION_RULES
    assert "日期或时间范围变化" in DECISION_RULES
    assert "不同人物、不同关系、不同事件" in DECISION_RULES
    assert "task_state 单值" in DECISION_RULES

from test_storage_contract import authority, pg_authority, task_scope


def write_preference(repo, scope, turn, value, expected, *, merge=False):
    return repo.write_memory(scope, MemoryWrite(
        expected_version=expected, slot_key="hobbies", content=turn.content, value=value,
        visibility="user", memory_type="preference", source_turn_id=turn.turn_id,
        source_turn_seq=turn.turn_seq,
    ), merge=merge)


def test_merge_preserves_legacy_and_multiversion_provenance(authority, task_scope):
    repo, scope = authority, task_scope
    other = scope.model_copy(update={"session_id": "other"})
    first = repo.append_user_turn(scope, "I enjoy pottery.", 4)
    initial = write_preference(repo, scope, first, "pottery", 0).memory
    # A pre-v4.6 row has only memories.source_turn_id.
    with repo._connection(write=True) as conn:
        conn.execute("DELETE FROM memory_sources")
    repo.upsert_entity_links(scope, "memory", initial.memory_id, first.turn_seq,
                             [EntityMention(canonical_name="Pottery", norm_key="pottery")])
    repo.upsert_temporal_spans(scope, "memory", initial.memory_id, first.turn_seq,
                               [TemporalMention("event", "day", 100, 110, "original event")])

    second = repo.append_user_turn(other, "I also enjoy hiking.", 5)
    repo.upsert_entity_links(other, "turn", second.turn_id, second.turn_seq,
                             [EntityMention(canonical_name="Hiking", norm_key="hiking")])
    repo.upsert_temporal_spans(other, "turn", second.turn_id, second.turn_seq,
                               [TemporalMention("event", "day", 200, 210, "new event")])
    combined = write_preference(repo, other, second, "hiking", 1, merge=True)
    assert combined.audit.action == "MERGE"
    assert combined.old_memory.status == "superseded"
    assert combined.old_memory.valid_to == combined.memory.valid_from
    assert combined.memory.value == combined.core_block.content_json["hobbies"] == ["pottery", "hiking"]
    assert {first.content, second.content} <= set(combined.memory.content.splitlines())
    assert {edge.norm_key for edge in repo.get_task_entity_edges(scope) if edge.target_id == combined.memory.memory_id} == {"pottery", "hiking"}
    assert {span.anchor_text for span in repo.search_temporal_spans(scope, 100, 210)
            if span.target_id == combined.memory.memory_id} == {"original event", "new event"}

    third = repo.append_user_turn(scope, "I also enjoy painting.", 5)
    merged = write_preference(repo, scope, third, "painting", 2, merge=True)
    assert merged.memory.value == ["pottery", "hiking", "painting"]
    ids = {first.turn_id, second.turn_id, third.turn_id}
    assert not repo.inactive_source_turn_ids(other, list(ids))
    assert repo.list_memories(scope, "as_of", combined.memory.valid_from, "hobbies")[0].value == ["pottery", "hiking"]
    latest = repo.append_user_turn(other, "Cycling is my only hobby now.", 6)
    replacement = write_preference(repo, other, latest, "cycling", 3)
    assert replacement.audit.action == "UPDATE"
    assert repo.inactive_source_turn_ids(scope, [*ids, latest.turn_id]) == ids


def test_concurrent_merge_preserves_compare_and_swap(authority, task_scope):
    repo, scope = authority, task_scope
    first = repo.append_user_turn(scope, "I enjoy pottery.", 4)
    write_preference(repo, scope, first, "pottery", 0)
    turns = [repo.append_user_turn(scope, f"I also enjoy {hobby}.", 5) for hobby in ("hiking", "painting")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=15) for future in (
            pool.submit(write_preference, repo, scope, turn, hobby, 1, merge=True)
            for turn, hobby in zip(turns, ("hiking", "painting"), strict=True)
        )]
    assert {result.audit.action for result in results} == {"MERGE", "REJECTED_STALE"}
    latest, = repo.list_memories(scope, slot_key="hobbies")
    assert latest.version == 2 and len(latest.value) == 2 and latest.value[0] == "pottery"
    assert not repo.inactive_source_turn_ids(scope, [first.turn_id, latest.source_turn_id])


class InMemoryConsolidator:
    def __init__(self):
        self.inputs = {}

    async def complete(self, messages, *, operation):
        data = json.loads(messages[-1]["content"])
        if operation == "extract":
            fields = self.inputs[data["source_turn_id"]]
            result = {"candidates": [{**fields, "confidence": 1, "source_turn_id": data["source_turn_id"],
                                      "source_turn_seq": data["source_turn_seq"], "source_quote": data["user_text"]}]}
        else:
            assert operation == "decide"
            current = data["current"]
            result = {"action": "MERGE" if current else "ADD", "reason": "synthetic decision",
                      "target_memory_id": current["memory_id"] if current else None}
        return ModelReply(json.dumps(result), TokenUsage())


def test_worker_merges_compatible_preferences_but_replaces_and_retracts(authority, task_scope, tmp_path):
    repo, scope = authority, task_scope
    vectors = PgVectorStore(repo) if isinstance(repo, PostgresRepository) else QdrantVectorStore(tmp_path / "memory-merge-vectors")
    service = MemoryService(repo, vectors, FakeEmbedding(), enable_entity_graph=True, enable_temporal_index=True)
    model = InMemoryConsolidator()
    worker = ConsolidationWorker(service, model, None, automatic=False, batch_size=1, idle_seconds=0)
    other = scope.model_copy(update={"session_id": "other"})

    async def write(session, raw, slot, value, *, preference=False, retract=False):
        turn = repo.append_user_turn(session, raw, 6)
        repo.finish_turn(session, turn, "Understood.", 3)
        model.inputs[turn.turn_id] = dict(content=raw, slot_key=slot, value=value,
                                         memory_type="preference" if preference else "task_state",
                                         visibility="user" if preference else "task",
                                         intent="retract" if retract else "assert")
        trace = []
        outcome = await worker.drain(compact=False, trace=trace)
        assert outcome["processed"] == 1 and outcome["failed"] == 0
        applied, = [entry for entry in trace if entry["stage"] == "apply_job"]
        return turn, applied["results"][0]["action"]

    async def run():
        pottery, action = await write(scope, "I enjoy pottery.", "hobbies", "pottery", preference=True)
        assert action == "ADD"
        hiking, action = await write(other, "I also enjoy hiking.", "hobbies", "hiking", preference=True)
        assert action == "MERGE"
        old, _ = await write(scope, "The budget is 5000.", "budget", 5000)
        new, action = await write(other, "The budget is now 2000 instead of 5000.", "budget", 2000)
        assert action == "UPDATE"
        target_ids = [t.turn_id for t in (pottery, hiking, old, new)]
        assert repo.inactive_source_turn_ids(other, target_ids) == {old.turn_id}
        _, ranked, _, _ = await service.search_joint(
            other, "budget 5000", mode="current", as_of=None, before_seq=None,
            exclude_turn_ids=set(), limit=12, has_memories=True, has_history=True,
        )
        assert all(getattr(item, "turn_id", None) != old.turn_id for item in ranked)
        memory, = repo.list_memories(other, slot_key="hobbies")
        assert memory.value == ["pottery", "hiking"]

        _, action = await write(other, "Forget my hobbies.", "hobbies", None, preference=True, retract=True)
        assert action == "DELETE"
        assert repo.inactive_source_turn_ids(other, target_ids) == {pottery.turn_id, hiking.turn_id, old.turn_id}
        assert repo.list_memories(other, slot_key="hobbies") == []

    try:
        asyncio.run(run())
    finally:
        if isinstance(vectors, QdrantVectorStore):
            vectors.close()
