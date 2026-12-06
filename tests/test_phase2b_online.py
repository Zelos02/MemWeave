"""Unit tests for v4.6 Phase 2b online retrieval, compact L3 memory, and multi-evidence gate."""

import asyncio
import json

from memweave.core.budget import Assembler, TokenCounter
from memweave.core.memory import DENSE_MEMORY_RESERVE, MemoryService, _head_with_dense_reserve
from memweave.core.query_expansion import needs_multi_evidence_tools
from memweave.schemas import Evidence, MemoryWrite, Scope, TurnVectorHit, VectorHit
from memweave.storage.sqlite_store import SQLiteRepository

from test_v3_prompt import memory, turn

SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="s1")


def test_compact_l3_memory_omits_redundant_metadata_for_active_facts():
    user = turn("u", 20, "What happened?")
    source = turn("s1", 5, "[Recorded session date: 20 October, 2023; original speaker: Melanie]\nWe hiked yesterday.")
    fact_mem = memory("hike_note", "Melanie hiked yesterday.", source, kind="fact")
    state_mem = memory("budget", "Budget is 500.", source, kind="task_state")

    assembler = Assembler(TokenCounter(), 4096, 640)
    compact_prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    assembler.add_archival(compact_prompt, user, [fact_mem, state_mem], {source.turn_id: source}, compact=True)

    fact_payload = json.loads(compact_prompt.archival[0]["content"].split("\n", 1)[1])
    state_payload = json.loads(compact_prompt.archival[1]["content"].split("\n", 1)[1])
    assert fact_payload["content"] == "Melanie hiked yesterday."
    assert fact_payload["source_turn_id"] == source.turn_id
    assert "memory_id" not in fact_payload and "slot_key" not in fact_payload and "valid_from" not in fact_payload
    assert state_payload["slot_key"] == "budget" and "memory_id" not in state_payload

    full_prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    assembler.add_archival(full_prompt, user, [fact_mem], {source.turn_id: source}, compact=False)
    full_payload = json.loads(full_prompt.archival[0]["content"].split("\n", 1)[1])
    assert full_payload["memory_id"] == fact_mem.memory_id and full_payload["slot_key"] == "hike_note"


def test_single_source_fact_prefers_verbatim_raw_turn_within_margin_but_keeps_merged(tmp_path):
    repo = SQLiteRepository(tmp_path / "prefer_raw.db")
    repo.initialize()
    t1 = repo.append_user_turn(SCOPE, "Yup, we just did it yesterday after the road trip.", 10)
    t2 = repo.append_user_turn(SCOPE, "We painted a sunset with a palm tree.", 10)
    t3 = repo.append_user_turn(SCOPE, "We finished another painting like the last one.", 10)

    single = repo.write_memory(SCOPE, MemoryWrite(
        source_turn_id=t1.turn_id, source_turn_seq=t1.turn_seq, slot_key="roadtrip_note",
        content="Melanie went camping after the road trip.", value="after the road trip",
        visibility="task", memory_type="fact", expected_version=0,
    )).memory
    first_paint = repo.write_memory(SCOPE, MemoryWrite(
        source_turn_id=t2.turn_id, source_turn_seq=t2.turn_seq, slot_key="family_painting",
        content="Melanie painted a sunset with a palm tree.", value="sunset",
        visibility="task", memory_type="fact", expected_version=0,
    )).memory
    merged = repo.write_memory(SCOPE, MemoryWrite(
        source_turn_id=t3.turn_id, source_turn_seq=t3.turn_seq, slot_key="family_painting",
        content="Melanie painted a sunset with a palm tree.\nFinished another painting.", value=["sunset", "another"],
        visibility="task", memory_type="fact", expected_version=first_paint.version,
    ), merge=True).memory

    class Vectors:
        def has_turn_vectors(self, scope): return True
        def search(self, scope, vec, limit):
            return [VectorHit(memory_id=single.memory_id, score=0.9), VectorHit(memory_id=merged.memory_id, score=0.85)]
        def search_turns(self, scope, vec, limit):
            return [TurnVectorHit(turn_id=t1.turn_id, score=0.88), TurnVectorHit(turn_id=t3.turn_id, score=0.84)]

    class Emb:
        async def embed(self, texts): return [[1.0, 0.0] for _ in texts]

    class Reranker:
        async def rerank(self, query, docs):
            out = []
            for d in docs:
                if "camping" in d: out.append(0.88)
                elif "did it yesterday" in d: out.append(0.78)  # within 0.15 -> raw turn wins!
                elif "sunset" in d: out.append(0.86)
                elif "another painting" in d: out.append(0.80)  # merged memory must stay!
                else: out.append(0.10)
            return out

    service = MemoryService(repo, Vectors(), Emb(), Reranker())
    cands, selected, _, _ = asyncio.run(service.search_joint(
        SCOPE, "road trip and painting", mode="current", as_of=None, before_seq=None,
        exclude_turn_ids=set(), limit=8, has_memories=True, has_history=True,
    ))
    by_turn = {c.turn_id: c for c in cands}
    assert by_turn[t1.turn_id].kind == "turn"
    assert by_turn[t1.turn_id].rerank_score == 0.88
    assert by_turn[t3.turn_id].kind == "memory" and by_turn[t3.turn_id].memory_id == merged.memory_id


def test_dense_memory_reserve_protects_top_semantic_memories():
    items = [
        Evidence(kind="memory", layer="L3", memory_id=f"h{i}", content=f"hybrid {i}", fts_rank=i, dense_rank=10 + i, rrf_score=0.03 - i * 1e-4)
        for i in range(1, 26)
    ]
    semantic = [
        Evidence(kind="memory", layer="L3", memory_id=f"d{i}", content=f"dense {i}", fts_rank=None, dense_rank=i, rrf_score=0.015)
        for i in range(1, DENSE_MEMORY_RESERVE + 2)
    ]
    head = _head_with_dense_reserve([*items, *semantic], 25)
    head_ids = {item.memory_id for item in head}
    assert len(head) == 25
    assert {f"d{i}" for i in range(1, DENSE_MEMORY_RESERVE + 1)} <= head_ids
    assert f"d{DENSE_MEMORY_RESERVE + 1}" not in head_ids


def test_needs_multi_evidence_tools_covers_kinds_slashes_and_habitual_actions():
    assert needs_multi_evidence_tools("What kind of art does Caroline make?") is True
    assert needs_multi_evidence_tools("What musical artists/bands has Melanie seen?") is True
    assert needs_multi_evidence_tools("What does Melanie do to destress?") is True
    assert needs_multi_evidence_tools("What does Melanie do with her family on hikes?") is True
    assert needs_multi_evidence_tools("When did Caroline go to the LGBTQ support group?") is False
    assert needs_multi_evidence_tools("What is Caroline's favorite color?") is False
