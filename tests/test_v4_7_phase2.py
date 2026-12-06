import asyncio
import json
from datetime import UTC, datetime, timedelta

from memweave.core.budget import Assembler, TokenCounter
from memweave.core.consolidator import Choice, DecisionInput, _disambiguate_fact_slot, decide
from memweave.core.dossiers import is_core_entity
from memweave.core.extractor import UsageLedger
from memweave.core.memory import MemoryService
from memweave.core.query_expansion import QueryExpander, weak_rerank_expansion_reason
from memweave.llm import FakeEmbedding, ModelReply
from memweave.schemas import (
    Candidate,
    DirtyEntity,
    MemoryWrite,
    QueryExpansionTelemetry,
    Scope,
    TokenUsage,
    TurnVectorHit,
    VectorHit,
)
from memweave.storage.sqlite_store import SQLiteRepository, _timestamp

SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="s1")
NOW = datetime(2024, 5, 1, tzinfo=UTC)


def _record(repo: SQLiteRepository, content: str, minutes: int, *, role: str = "user"):
    with repo._connection(write=True) as connection:
        return repo._insert_turn(connection, SCOPE, role, content, 20, _timestamp(NOW + timedelta(minutes=minutes)))


def _write(repo: SQLiteRepository, turn, slot: str, version: int, *, memory_type: str = "fact",
           visibility: str = "task", content: str | None = None):
    text = content or turn.content
    result = repo.write_memory(
        SCOPE,
        MemoryWrite(
            source_turn_id=turn.turn_id,
            source_turn_seq=turn.turn_seq,
            content=text,
            value=text,
            slot_key=slot,
            memory_type=memory_type,
            visibility=visibility,
            expected_version=version,
        ),
        task_state=(memory_type == "task_state"),
    )
    assert result.memory is not None, result.audit.reason
    return result.memory


class _StaticConsolidationModel:
    def __init__(self, reply_text: str):
        self.reply_text = reply_text
        self.calls: list[str] = []

    async def complete(self, messages, *, operation: str = "decide"):
        self.calls.append(operation)
        return ModelReply(
            text=self.reply_text,
            usage=TokenUsage(prompt_tokens=40, completion_tokens=15, total_tokens=55),
            usage_reported=True,
        )


def test_fact_same_slot_add_disambiguates_and_preserves_both_active(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    vectors = _ForwardVectors([])
    service = MemoryService(repo, vectors, FakeEmbedding(), None)

    t1 = _record(repo, "Melanie went camping in the mountains and roasted marshmallows.", 1)
    m1 = _write(repo, t1, "melanie_camping_trip", 0, memory_type="fact")

    t2 = _record(repo, "Melanie went camping by the beach last weekend.", 10)
    cand = Candidate(
        memory_type="fact",
        visibility="task",
        slot_key="melanie_camping_trip",
        content="Melanie went camping by the beach.",
        value="camping by the beach",
        confidence=0.9,
        intent="assert",
        source_turn_id=t2.turn_id,
        source_turn_seq=t2.turn_seq,
        source_quote="Melanie went camping by the beach last weekend.",
    )
    model = _StaticConsolidationModel(json.dumps({
        "action": "ADD",
        "target_memory_id": None,
        "reason": "Different camping trip episode; should not supersede mountain trip.",
    }))
    ledger = UsageLedger(model)
    decision = asyncio.run(decide(service, SCOPE, cand, ledger))

    assert decision.action == "ADD"
    assert decision.expected_version == 0
    assert decision.target_memory_id is None
    assert decision.slot_key == _disambiguate_fact_slot(cand)
    assert decision.slot_key != m1.slot_key

    # Persisting the decision keeps BOTH facts active with 0 false supersession.
    write_result = repo.write_memory(
        SCOPE,
        MemoryWrite(
            source_turn_id=t2.turn_id,
            source_turn_seq=t2.turn_seq,
            content=decision.content,
            value=decision.value,
            slot_key=decision.slot_key,
            memory_type=decision.memory_type,
            visibility=decision.visibility,
            expected_version=decision.expected_version,
        ),
    )
    assert write_result.memory is not None and write_result.audit.action == "ADD"
    active = repo.list_memories(SCOPE, memory_type="fact")
    assert {m.memory_id for m in active} == {m1.memory_id, write_result.memory.memory_id}
    assert repo.inactive_source_turn_ids(SCOPE, [t1.turn_id, t2.turn_id]) == set()


def test_replacement_fact_and_single_value_types_still_upgrade_add_to_update(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    t1 = _record(repo, "Budget is 5000.", 1)
    m_task = _write(repo, t1, "budget", 0, memory_type="task_state")
    t2 = _record(repo, "Budget is 8000.", 2)
    guard_task = repo.get_write_guard(SCOPE, "task", "task_state", "budget")
    cand_task = Candidate(
        memory_type="task_state",
        visibility="task",
        slot_key="budget",
        content="Budget is 8000.",
        value="8000",
        confidence=0.9,
        intent="assert",
        source_turn_id=t2.turn_id,
        source_turn_seq=t2.turn_seq,
        source_quote="Budget is 8000.",
    )
    dec_task = DecisionInput(cand_task, guard_task, []).resolve(Choice(action="ADD", reason="new budget"))
    assert dec_task.action == "UPDATE"
    assert dec_task.slot_key == "budget"
    assert dec_task.target_memory_id == m_task.memory_id

    t3 = _record(repo, "John lives in Seattle.", 3)
    m_fact = _write(repo, t3, "john_city", 0, memory_type="fact")
    t4 = _record(repo, "John no longer lives in Seattle; he moved to Boston.", 4)
    guard_fact = repo.get_write_guard(SCOPE, "task", "fact", "john_city")
    cand_replace = Candidate(
        memory_type="fact",
        visibility="task",
        slot_key="john_city",
        content="John moved to Boston.",
        value="Boston",
        confidence=0.9,
        intent="assert",
        source_turn_id=t4.turn_id,
        source_turn_seq=t4.turn_seq,
        source_quote="John no longer lives in Seattle; he moved to Boston.",
    )
    dec_replace = DecisionInput(cand_replace, guard_fact, []).resolve(Choice(action="ADD", reason="moved"))
    assert dec_replace.action == "UPDATE"
    assert dec_replace.target_memory_id == m_fact.memory_id


class _ForwardVectors:
    def __init__(self, hits):
        self.hits = hits

    def has_turn_vectors(self, scope):
        return True

    def search_turns(self, scope, vector, limit):
        return self.hits[:limit]

    def search(self, scope, vector, limit):
        return []


class _ScoreReranker:
    def __init__(self, scores_by_substring: dict[str, float], default: float = 0.40):
        self.scores = scores_by_substring
        self.default = default
        self.calls: list[tuple[str, list[str]]] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls.append((query, list(documents)))
        out = []
        for doc in documents:
            matched = next((score for key, score in self.scores.items() if key in doc), self.default)
            out.append(matched)
        return out


def test_forward_followup_plus2_packs_qa_chain_and_enforces_inactive_guard(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    anchor = _record(repo, "John: I have been researching and writing political blog posts lately.", 1)
    q_turn = _record(repo, "Maria: What policies have you been focusing on?", 2)
    a_turn = _record(repo, "John: Recently, education reform and infrastructure development.", 3)
    other = _record(repo, "Maria: The weather is nice today.", 4)
    user = _record(repo, "What was the focus of John's recent research and writing on his blog?", 10)

    vectors = _ForwardVectors([TurnVectorHit(turn_id=anchor.turn_id, score=0.88),
                               TurnVectorHit(turn_id=other.turn_id, score=0.50)])
    reranker = _ScoreReranker({"researching and writing political blog": 0.92, "weather": 0.40})
    service = MemoryService(repo, vectors, FakeEmbedding(), reranker)

    async def run():
        adjacent_turns = {}
        priority_ids = set()
        trace = []
        _, selected, sources, pairs = await service.search_joint(
            SCOPE,
            user.content,
            mode="current",
            as_of=None,
            before_seq=user.turn_seq,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=False,
            has_history=True,
            trace=trace,
            adjacent_turns=adjacent_turns,
            backreference_turn_ids=priority_ids,
        )
        assert a_turn.turn_id in priority_ids
        assert [t.turn_id for t in adjacent_turns[anchor.turn_id]] == [q_turn.turn_id, a_turn.turn_id]
        assert any(item.stage == "adjacent_followup" and item.turn_id == a_turn.turn_id for item in trace)

        assembler = Assembler(TokenCounter(), 4096, 640)
        prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
        assembler.add_archival(
            prompt, user, selected, sources, pairs=pairs, adjacent_turns=adjacent_turns,
            compact=True, backreference_turn_ids=priority_ids,
        )
        injected_ids = [item.turn_id for item in prompt.telemetry.injected if item.layer == "L3"]
        assert anchor.turn_id in injected_ids
        assert q_turn.turn_id in injected_ids
        assert a_turn.turn_id in injected_ids
        assert injected_ids.index(anchor.turn_id) < injected_ids.index(q_turn.turn_id) < injected_ids.index(a_turn.turn_id)

        # Now supersede a_turn with a newer memory and confirm 0% obsolete-value contamination!
        _write(repo, a_turn, "john_focus", 0, memory_type="task_state")
        fresh = _record(repo, "John: Actually my focus is now healthcare only.", 5)
        _write(repo, fresh, "john_focus", 1, memory_type="task_state")
        adjacent_after = {}
        priority_after = set()
        trace_after = []
        await service.search_joint(
            SCOPE,
            user.content,
            mode="current",
            as_of=None,
            before_seq=user.turn_seq,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=True,
            has_history=True,
            trace=trace_after,
            adjacent_turns=adjacent_after,
            backreference_turn_ids=priority_after,
        )
        assert a_turn.turn_id not in priority_after
        assert all(t.turn_id != a_turn.turn_id for turns in adjacent_after.values() for t in turns)
        assert any(
            item.stage == "adjacent_followup"
            and item.turn_id == a_turn.turn_id
            and item.drop_reason == "inactive_superseded_guard"
            for item in trace_after
        )

    asyncio.run(run())


class _MultiQueryEmbedding:
    def __init__(self):
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[1.0 if "ocean" in text.lower() or "coastal" in text.lower() else 0.0] for text in texts]


class _SplitVectors:
    def __init__(self, primary_turns, expanded_turns):
        self.primary_turns = primary_turns
        self.expanded_turns = expanded_turns

    def has_turn_vectors(self, scope):
        return True

    def search_turns(self, scope, vector, limit):
        return (self.expanded_turns if vector[0] > 0.5 else self.primary_turns)[:limit]

    def search(self, scope, vector, limit):
        return []


def test_weak_rerank_qe_triggers_only_below_threshold_and_respects_inactive_guard(tmp_path):
    assert weak_rerank_expansion_reason("When did Maria go to the beach?", "current", None, 0.40) is None
    assert weak_rerank_expansion_reason("Has Maria ever been to a beach?", "current", None, 0.70) is None
    assert weak_rerank_expansion_reason("Has Maria ever been to a beach?", "current", None, 0.62) == "weak_rerank"
    assert not is_core_entity(DirtyEntity(entity_key="i'm", entity_name="I'm", entity_type="person", memory_count=5), [None] * 5)
    assert not is_core_entity(DirtyEntity(entity_key="don't", entity_name="Don't", entity_type="name", memory_count=5), [None] * 5)

    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    weak1 = _record(repo, "Maria likes summer picnics in the park.", 1)
    weak2 = _record(repo, "John mentioned hiking in the hills.", 2)
    ocean = _record(repo, "Photo caption: standing beside the ocean waves at sunset.", 3)
    obsolete_ocean = _record(repo, "Old booking: stayed at an ocean hotel in 2018.", 4)
    _write(repo, obsolete_ocean, "hotel_stay", 0, memory_type="task_state")
    fresh_hotel = _record(repo, "Maria stayed at a mountain lodge instead.", 5)
    _write(repo, fresh_hotel, "hotel_stay", 1, memory_type="task_state")
    user = _record(repo, "Has Maria ever been to a beach?", 10)

    vectors = _SplitVectors(
        [TurnVectorHit(turn_id=weak1.turn_id, score=0.72), TurnVectorHit(turn_id=weak2.turn_id, score=0.68)],
        [TurnVectorHit(turn_id=ocean.turn_id, score=0.91), TurnVectorHit(turn_id=obsolete_ocean.turn_id, score=0.95)],
    )
    embedding = _MultiQueryEmbedding()
    model = _StaticConsolidationModel(json.dumps({"queries": ["Maria ocean waves", "Maria coastal trip"]}))
    expander = QueryExpander(model, weak_rerank_threshold=0.65)

    async def run():
        # 1. Confident rerank (>= 0.65): 0 QE calls!
        strong_reranker = _ScoreReranker({"summer picnics": 0.85, "hiking": 0.60, "ocean waves": 0.94})
        strong_service = MemoryService(repo, vectors, embedding, strong_reranker)
        tel_strong = QueryExpansionTelemetry()
        await strong_service.search_joint(
            SCOPE,
            user.content,
            mode="current",
            as_of=None,
            before_seq=user.turn_seq,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=True,
            has_history=True,
            query_expander=expander,
            expansion=tel_strong,
        )
        assert not tel_strong.triggered
        assert model.calls == []
        assert len(strong_reranker.calls) == 1

        # 2. Weak rerank (< 0.65): triggers weak_rerank QE, rescues ocean turn, blocks obsolete_ocean!
        weak_reranker = _ScoreReranker({"summer picnics": 0.58, "hiking": 0.52, "ocean waves": 0.91})
        weak_service = MemoryService(repo, vectors, embedding, weak_reranker)
        tel_weak = QueryExpansionTelemetry()
        trace = []
        _, selected, _, _ = await weak_service.search_joint(
            SCOPE,
            user.content,
            mode="current",
            as_of=None,
            before_seq=user.turn_seq,
            exclude_turn_ids=set(),
            limit=8,
            has_memories=True,
            has_history=True,
            trace=trace,
            query_expander=expander,
            expansion=tel_weak,
        )
        assert tel_weak.triggered and tel_weak.trigger_reason == "weak_rerank" and tel_weak.status == "expanded"
        assert model.calls == ["query_expansion"]
        assert ocean in selected
        assert obsolete_ocean not in selected
        assert any(
            item.turn_id == obsolete_ocean.turn_id and item.drop_reason == "inactive_superseded_guard"
            for item in trace
        )

    asyncio.run(run())
