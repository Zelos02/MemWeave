"""Contract, synthesis, sanitization, and online injection tests for Grounded Entity Dossiers."""

from __future__ import annotations

import asyncio
import json
import os
from uuid import uuid4

import pytest

from memweave.agent.chat import ChatAgent
from memweave.config import Settings
from memweave.core.budget import (
    L3_DOSSIER_CAP,
    L3_DUAL_DOSSIER_CAP,
    Assembler,
    TokenCounter,
)
from memweave.core.compactor import Compactor, FakeCompactor
from memweave.core.dossiers import (
    MAX_DOSSIER_TOKENS,
    EntityDossierSynthesizer,
    dossier_message_tokens,
    is_core_entity,
    validate_dossier_summary,
)
from memweave.core.entities import extract_local_entities
from memweave.core.memory import MemoryService
from memweave.core.query_expansion import needs_entity_dossier
from memweave.llm import FakeConsolidator, FakeEmbedding, FakeLLM, ModelReply, json_text
from memweave.schemas import (
    DirtyEntity,
    DossierPoint,
    EntityDossierSummary,
    EntityMention,
    MemoryWrite,
    Scope,
    TokenUsage,
)
from memweave.storage.base import StorageRepository
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker


@pytest.fixture(params=["sqlite", "postgres"])
def authority(request, tmp_path):
    if request.param == "sqlite":
        repo = SQLiteRepository(tmp_path / "dossiers.sqlite")
        repo.initialize()
        yield repo
        repo.close()
        return
    dsn = os.getenv("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql

    from memweave.storage.pg_store import PostgresRepository

    schema = f"memweave_dossier_test_{uuid4().hex}"
    repo = PostgresRepository(dsn, schema=schema)
    try:
        repo.initialize()
        yield repo
    finally:
        repo.close()
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def task_scope():
    return Scope(user_id="dossier-user", project_id="proj", task_id="task-1", session_id="sess-1")


def _add_fact(repo: StorageRepository, scope: Scope, text: str, slot_key: str, *, visibility: str = "task",
              expected_version: int = 0, merge: bool = False, extra_entities: list[EntityMention] | None = None):
    turn = repo.append_user_turn(scope, text, len(text))
    res = repo.write_memory(
        scope,
        MemoryWrite(
            expected_version=expected_version,
            source_turn_id=turn.turn_id,
            source_turn_seq=turn.turn_seq,
            slot_key=slot_key,
            content=text,
            value=text,
            visibility=visibility,
            memory_type="fact",
        ),
        merge=merge,
    )
    if res.memory is not None:
        mentions = extract_local_entities(text)
        if extra_entities:
            mentions = [*mentions, *extra_entities]
        if mentions:
            repo.upsert_entity_links(scope, "memory", res.memory.memory_id, turn.turn_seq, mentions)
    return turn, res


def test_contract_entity_dossiers_crud_dirty_and_auto_invalidation(authority: StorageRepository, task_scope: Scope):
    repo, scope = authority, task_scope
    other_task = scope.model_copy(update={"task_id": "task-2"})
    t1, r1 = _add_fact(repo, scope, "Alice runs marathons every autumn.", "alice_run")
    t2, r2 = _add_fact(repo, scope, "Alice paints watercolor sunsets.", "alice_art")
    # Below threshold (2 < 3)
    assert repo.list_dirty_entities(scope, min_memories=3) == []
    t3, r3 = _add_fact(repo, scope, "Alice volunteers at the local shelter.", "alice_vol")
    # Session-private memory must not count toward task-level dossier
    _add_fact(repo, scope, "Bob joined a private session.", "bob_sess", visibility="session")

    dirty = repo.list_dirty_entities(scope, min_memories=3)
    alice_entry = next((item for item in dirty if item.entity_key == "alice"), None)
    assert alice_entry is not None
    assert alice_entry.memory_count == 3
    assert alice_entry.existing_version == 0
    assert all(item.entity_key != "bob" for item in dirty)

    summary = EntityDossierSummary(profile_points=[
        DossierPoint(
            text="Activities: marathon running, watercolor sunsets, shelter volunteering.",
            memory_ids=[r1.memory.memory_id, r2.memory.memory_id, r3.memory.memory_id],
            source_turn_ids=[t1.turn_id, t2.turn_id, t3.turn_id],
        )
    ])
    v1 = repo.upsert_entity_dossier(
        scope, "alice", "Alice", summary,
        [r1.memory.memory_id, r2.memory.memory_id, r3.memory.memory_id],
        [t1.turn_id, t2.turn_id, t3.turn_id],
        dirty=False,
    )
    assert v1.version == 1
    assert v1.dirty is False
    assert repo.get_entity_dossiers(scope, ["alice"]) == [v1]
    assert repo.get_entity_dossiers(scope, []) == []
    assert repo.get_entity_dossiers(other_task, ["alice"]) == []
    assert all(item.entity_key != "alice" for item in repo.list_dirty_entities(scope, min_memories=3))

    # Upsert increments version and keeps unique row
    v2 = repo.upsert_entity_dossier(
        scope, "alice", "Alice", summary,
        [r1.memory.memory_id, r2.memory.memory_id, r3.memory.memory_id],
        [t1.turn_id, t2.turn_id, t3.turn_id],
        dirty=False,
    )
    assert v2.version == 2
    assert v2.dossier_id == v1.dossier_id

    # Auto-dirty on ADD mentioning Alice
    t4, r4 = _add_fact(repo, scope, "Alice adopted a rescue cat named Luna.", "alice_pet")
    assert repo.get_entity_dossiers(scope, ["alice"], include_dirty=False) == []
    dirty_after_add = repo.get_entity_dossiers(scope, ["alice"], include_dirty=True)
    assert len(dirty_after_add) == 1 and dirty_after_add[0].dirty is True
    assert any(item.entity_key == "alice" and item.existing_version == 2 for item in repo.list_dirty_entities(scope, min_memories=3))

    # Clean again, then verify UPDATE auto-dirties even if new content omits the entity name
    repo.upsert_entity_dossier(
        scope, "alice", "Alice", summary,
        [r1.memory.memory_id, r2.memory.memory_id, r3.memory.memory_id],
        [t1.turn_id, t2.turn_id, t3.turn_id],
        dirty=False,
    )
    t5, r5 = _add_fact(repo, scope, "She now paints oil portraits instead.", "alice_art", expected_version=r2.memory.version)
    assert repo.get_entity_dossiers(scope, ["alice"], include_dirty=False) == []

    # Clean again with updated memory, then verify MERGE auto-dirties & preserves multi-source turns
    repo.upsert_entity_dossier(
        scope, "alice", "Alice", summary,
        [r1.memory.memory_id, r5.memory.memory_id, r3.memory.memory_id],
        [t1.turn_id, t5.turn_id, t3.turn_id],
        dirty=False,
    )
    t6, r6 = _add_fact(
        repo, scope, "Alice also cycles on weekends.", "alice_run",
        expected_version=r1.memory.version, merge=True,
    )
    assert r6.audit.action == "MERGE"
    assert repo.get_entity_dossiers(scope, ["alice"], include_dirty=False) == []
    lineage = repo.get_memory_source_turn_ids(scope, [r6.memory.memory_id])
    assert lineage[r6.memory.memory_id] == [t1.turn_id, t6.turn_id]

    # Clean again, then verify DELETE (via apply_job) auto-dirties
    repo.upsert_entity_dossier(
        scope, "alice", "Alice", summary,
        [r6.memory.memory_id, r5.memory.memory_id, r3.memory.memory_id],
        [t1.turn_id, t6.turn_id, t5.turn_id, t3.turn_id],
        dirty=False,
    )
    t7 = repo.append_user_turn(scope, "Forget the volunteering item.", 28)
    repo.finish_turn(scope, t7, "Ok", 2, enqueue=True)
    job = repo.claim_job()
    assert job is not None
    from memweave.schemas import ConsolidationDecision

    repo.apply_job(
        job.job_id,
        job.attempts,
        [ConsolidationDecision(
            action="DELETE", expected_version=r3.memory.version, slot_key="alice_vol",
            content="Retract volunteering", visibility="task", memory_type="fact",
            confidence=0.95, reason="Retracted", target_memory_id=r3.memory.memory_id,
        )],
        TokenUsage(prompt_tokens=10, output_tokens=5),
    )
    assert repo.get_entity_dossiers(scope, ["alice"], include_dirty=False) == []


def test_core_entity_filter_rejects_stopwords_months_and_sentence_starters(tmp_path):
    repo = SQLiteRepository(tmp_path / "filter.sqlite")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    mems = []
    for i, text in enumerate((
        "Caroline joined the support group in July while seeing new friends.",
        "In July, Caroline painted a flower bouquet after seeing the sunset.",
        "Caroline talked about July plans and seeing her family.",
    )):
        _, res = _add_fact(repo, scope, text, f"slot_{i}")
        mems.append(res.memory)

    assert is_core_entity(DirtyEntity("caroline", "Caroline", "name", 3), mems) is True
    assert is_core_entity(DirtyEntity("july", "July", "name", 3), mems) is False
    assert is_core_entity(DirtyEntity("seeing", "Seeing", "name", 3), mems) is False
    assert is_core_entity(DirtyEntity("the", "the", "concept", 3), mems) is False
    repo.close()


def test_validate_dossier_summary_grounding_and_strict_token_cap(tmp_path):
    repo = SQLiteRepository(tmp_path / "validate.sqlite")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    t1, r1 = _add_fact(repo, scope, "John does weight training and kickboxing.", "john_ex1")
    t2, r2 = _add_fact(repo, scope, "John practices yoga daily.", "john_ex2")
    t3, r3 = _add_fact(repo, scope, "John joined a veterans march.", "john_vet")
    active = [r1.memory, r2.memory, r3.memory]
    alias_map = {"M1": r1.memory.memory_id, "M2": r2.memory.memory_id, "M3": r3.memory.memory_id}
    source_turns = repo.get_memory_source_turn_ids(scope, [m.memory_id for m in active])
    counter = TokenCounter(calibrated=True)

    # Mix valid, hallucinated memory_ids, and very long points exceeding 180 tokens
    long_filler = " ".join(f"activity{i}" for i in range(120))
    raw = json.dumps({
        "profile_points": [
            {"text": "Hallucinated trait with nonexistent ID.", "memory_ids": ["M999", "fake-uuid"]},
            {"text": "Exercises: weight training, kickboxing, daily yoga.", "memory_ids": ["M1", "M2", "M999"]},
            {"text": "Community: participated in a veterans march.", "memory_ids": ["M3"]},
            {"text": f"Verbose overflow point: {long_filler}", "memory_ids": ["M1"]},
        ]
    })
    summary, src_mids, src_tids, tokens = validate_dossier_summary(
        raw, entity_name="John", active_memories=active, memory_source_turns=source_turns,
        alias_map=alias_map, counter=counter, max_tokens=MAX_DOSSIER_TOKENS, language="en",
    )
    assert len(summary.profile_points) >= 2
    assert all("Hallucinated" not in pt.text for pt in summary.profile_points)
    assert summary.profile_points[0].memory_ids == [r1.memory.memory_id, r2.memory.memory_id]
    assert summary.profile_points[0].source_turn_ids == [t1.turn_id, t2.turn_id]
    assert set(src_mids) <= {m.memory_id for m in active}
    assert set(src_tids) == {t1.turn_id, t2.turn_id, t3.turn_id}
    assert tokens <= MAX_DOSSIER_TOKENS
    assert dossier_message_tokens("John", summary.profile_points, counter, language="en") <= MAX_DOSSIER_TOKENS
    repo.close()


class _StubDossierModel:
    def __init__(self, responses: dict[str, dict]):
        self.responses = responses
        self.calls: list[dict] = []

    async def complete(self, messages, *, operation: str) -> ModelReply:
        assert operation == "synthesize_dossier"
        payload = json.loads(messages[-1]["content"])
        self.calls.append(payload)
        entity_key = payload["entity_key"]
        body = json_text(self.responses[entity_key])
        return ModelReply(body, TokenUsage(prompt_tokens=120, output_tokens=40))


def test_online_conditional_injection_stale_purge_and_budget_guard(tmp_path):
    asyncio.run(_run_online_conditional_injection_test(tmp_path))


async def _run_online_conditional_injection_test(tmp_path):
    repo = SQLiteRepository(tmp_path / "online.sqlite")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant")
    scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

    t1, r1 = _add_fact(repo, scope, "Caroline painted sunsets and abstract art.", "caroline_art")
    t2, r2 = _add_fact(repo, scope, "Caroline is thoughtful, authentic, and driven.", "caroline_traits")
    t3, r3 = _add_fact(repo, scope, "Caroline leads an LGBTQ support group.", "caroline_group")
    t4, r4 = _add_fact(repo, scope, "Melanie painted sunsets and makes pottery.", "melanie_art")
    t5, r5 = _add_fact(repo, scope, "Melanie runs to destress and hikes with family.", "melanie_act")
    t6, r6 = _add_fact(repo, scope, "Melanie attended a Matt Patterson concert.", "melanie_music")

    stub = _StubDossierModel({
        "caroline": {"profile_points": [
            {"text": "Art & works: painted sunsets and abstract art.", "memory_ids": ["M1"]},
            {"text": "Traits & community: thoughtful, authentic, driven; leads LGBTQ support group.", "memory_ids": ["M2", "M3"]},
        ]},
        "melanie": {"profile_points": [
            {"text": "Art & hobbies: painted sunsets, pottery, running to destress, family hikes.", "memory_ids": ["M1", "M2"]},
            {"text": "Events: attended Matt Patterson concert.", "memory_ids": ["M3"]},
        ]},
    })
    counter = TokenCounter(calibrated=True)
    synthesizer = EntityDossierSynthesizer(repo, stub, counter)
    report = await synthesizer.refresh_scope(scope, min_memories=3)
    assert {item.entity_key for item in report.refreshed} == {"caroline", "melanie"}
    assert all(tok <= MAX_DOSSIER_TOKENS for tok in report.tokens_by_entity.values())
    assert report.usage.total_tokens == 320

    # Re-running refresh without mutations is a zero-LLM no-op
    report2 = await synthesizer.refresh_scope(scope, min_memories=3)
    assert report2.refreshed == []
    assert report2.usage.total_tokens == 0

    memory = MemoryService(repo, vectors, FakeEmbedding(), enable_entity_dossiers=True)

    # 1. Single-hop & date & as_of & history queries -> ZERO dossier injection
    assert await memory.retrieve_entity_dossiers(scope, "When did Caroline join the group?") == []
    assert await memory.retrieve_entity_dossiers(scope, "What is Caroline's favorite color?") == []
    assert await memory.retrieve_entity_dossiers(scope, "What personality traits does Caroline have?", mode="history") == []
    assert await memory.retrieve_entity_dossiers(
        scope, "What personality traits does Caroline have?", mode="current", as_of=t3.created_at,
    ) == []

    # 2. Single-entity profile/aggregation query -> injects 1 clean dossier within L3_DOSSIER_CAP
    trace = []
    matched = await memory.retrieve_entity_dossiers(
        scope, "What personality traits does Caroline have?", mode="current", trace=trace,
    )
    assert [item.entity_key for item in matched] == ["caroline"]
    assembler = Assembler(counter, max_tokens=4096, output_tokens=512)
    q_turn = repo.append_user_turn(scope, "What personality traits does Caroline have?", 10)
    prompt = assembler.assemble(q_turn, [], [], [], [], [], [], trace=trace)
    l3_before = prompt.telemetry.layers["L3"]
    assembler.add_entity_dossiers(prompt, q_turn, matched)
    l3_added = prompt.telemetry.layers["L3"] - l3_before
    assert 0 < l3_added <= L3_DOSSIER_CAP
    assert any(ev.stage == "entity_dossier" and ev.disposition == "selected" and ev.entity_key == "caroline"
               for ev in prompt.telemetry.evidence_trace)

    # 3. Dual-entity comparison query -> injects up to 2 dossiers strictly <= L3_DUAL_DOSSIER_CAP
    dual_trace = []
    dual_q = "What subject have Caroline and Melanie both painted?"
    dual = await memory.retrieve_entity_dossiers(
        scope, dual_q, mode="current", trace=dual_trace,
    )
    assert [item.entity_key for item in dual] == ["caroline", "melanie"]
    prompt_dual = assembler.assemble(q_turn, [], [], [], [], [], [], trace=dual_trace)
    assembler.add_entity_dossiers(prompt_dual, q_turn, dual, query=dual_q)
    assert 0 < prompt_dual.telemetry.layers["L3"] <= L3_DUAL_DOSSIER_CAP
    assert sum(1 for item in prompt_dual.telemetry.injected if item.kind == "dossier") == 2
    assert all("sunsets" in item.content for item in prompt_dual.telemetry.injected if item.kind == "dossier")

    # 4. Stale-value secondary sanitization (0% obsolete contamination):
    # Supersede r1 (which auto-dirties), then forcibly reset dirty=0 in SQLite to simulate race/corruption
    _add_fact(repo, scope, "Caroline switched to sculpture only.", "caroline_art", expected_version=r1.memory.version)
    with repo._connection(write=True) as conn:
        conn.execute("UPDATE entity_dossiers SET dirty = 0 WHERE entity_key = 'caroline'")
    stale_trace = []
    purged = await memory.retrieve_entity_dossiers(
        scope, "What kind of art does Caroline make?", mode="current", trace=stale_trace,
    )
    assert purged == []
    assert any(ev.stage == "entity_dossier" and ev.drop_reason == "stale_dossier_purged" for ev in stale_trace)
    # Dossier was automatically marked dirty=1 again
    assert repo.get_entity_dossiers(scope, ["caroline"], include_dirty=False) == []

    vectors.close()
    repo.close()


def test_needs_entity_dossier_trigger_rules():
    assert needs_entity_dossier("What personality traits might Melanie say Caroline has?") is True
    assert needs_entity_dossier("What exercises has John done?") is True
    assert needs_entity_dossier("What subject have Caroline and Melanie both painted?") is True
    assert needs_entity_dossier("Would John be open to moving to another country?") is True
    assert needs_entity_dossier("What might John's degree be in?") is True
    assert needs_entity_dossier("What job might Maria pursue in the future?") is True
    assert needs_entity_dossier("请列举张三参加过的所有活动") is True
    assert needs_entity_dossier("如何评价李四的性格特点？") is True
    # Must NOT trigger on pure date/time or narrow single-hop questions
    assert needs_entity_dossier("When did Caroline pass the adoption interview?") is False
    assert needs_entity_dossier("What date did Maria adopt Shadow?") is False
    assert needs_entity_dossier("What is the name of John's one-year-old child?") is False
    assert needs_entity_dossier("How did the extra funding help the school?") is False
    assert needs_entity_dossier("Why did John join a nearby church recently?") is False
    assert needs_entity_dossier("What did Maria recently get promoted to?") is False


def test_config_flag_enable_entity_dossiers_defaults_true(monkeypatch, tmp_path):
    monkeypatch.delenv("MEMWEAVE_ENABLE_ENTITY_DOSSIERS", raising=False)
    empty_env = tmp_path / ".env"
    empty_env.write_text("", encoding="utf-8")
    assert Settings.from_env(empty_env).enable_entity_dossiers is True
    monkeypatch.setenv("MEMWEAVE_ENABLE_ENTITY_DOSSIERS", "false")
    assert Settings.from_env(empty_env).enable_entity_dossiers is False


def test_worker_drain_tail_hook_and_chat_end_to_end(tmp_path):
    asyncio.run(_run_worker_drain_test(tmp_path))


async def _run_worker_drain_test(tmp_path):
    repo = SQLiteRepository(tmp_path / "worker.sqlite")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant")
    settings = Settings(
        mode="fake", sqlite_path=tmp_path / "worker.sqlite", qdrant_path=tmp_path / "qdrant",
        enable_entity_graph=True, enable_entity_dossiers=True,
    )
    counter = TokenCounter()
    memory = MemoryService(
        repo, vectors, FakeEmbedding(), enable_entity_graph=True, enable_entity_dossiers=True,
    )
    consolidator = FakeConsolidator(counter)
    compactor = Compactor(repo, FakeCompactor(counter), counter, settings, 0)
    worker = ConsolidationWorker(
        memory, consolidator, compactor, automatic=False, batch_size=6, idle_seconds=1.0,
    )
    scope = Scope(user_id="u-w", project_id="p-w", task_id="t-w", session_id="s-w")

    for text in (
        "请记住：Alice loves hiking in the Alps.",
        "请记住：Alice writes Python compilers.",
        "请记住：Alice plays cello on weekends.",
    ):
        u = repo.append_user_turn(scope, text, len(text))
        repo.finish_turn(scope, u, "Noted.", 6, enqueue=True)

    await worker.drain(compact=False)
    dossiers = repo.get_entity_dossiers(scope, ["alice"], include_dirty=False)
    assert len(dossiers) == 1
    assert dossiers[0].version == 1
    assert dossiers[0].dirty is False
    assert len(dossiers[0].source_memory_ids) >= 1

    # End-to-end ChatAgent injects dossier on profile query when flag enabled
    agent = ChatAgent(memory, FakeLLM(), settings, counter)
    telemetry = None
    async for event, payload in agent.events(
        scope, "What hobbies and activities does Alice have?", read_only=True,
        persist_turn=False, collect_evidence_trace=True,
    ):
        if event == "telemetry":
            telemetry = payload
    assert telemetry is not None
    assert any(item.kind == "dossier" and item.entity_key == "alice" for item in telemetry.injected)
    assert any(ev.stage == "entity_dossier" and ev.disposition == "selected" for ev in telemetry.evidence_trace)

    vectors.close()
    repo.close()
