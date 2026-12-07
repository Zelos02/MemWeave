"""Tests for MemWeave v5.0 Track 1A: fast-path fact ADD cost reduction and question-only batch skip."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from memweave.core.memory import MemoryService
from memweave.core.write_policy import is_question_only_turn
from memweave.llm import FakeEmbedding, ModelReply
from memweave.schemas import Scope, TokenUsage, VectorHit
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker

SCOPE = Scope(user_id="u-v50", project_id="p-v50", task_id="t-v50", session_id="s-v50")


class _ScriptedBatchModel:
    def __init__(self, extract_map: dict[str, dict], decide_action: str = "UPDATE") -> None:
        self.extract_map = extract_map
        self.decide_action = decide_action
        self.calls: list[tuple[str, dict]] = []

    async def complete(self, messages, *, operation: str) -> ModelReply:
        payload = json.loads(messages[-1]["content"])
        self.calls.append((operation, payload))
        if operation == "extract":
            cand = self._cand(payload)
            return ModelReply(json.dumps({"candidates": [cand] if cand else []}), TokenUsage(prompt_tokens=20, output_tokens=10))
        if operation == "extract_batch":
            cands = [c for turn in payload["turns"] if (c := self._cand(turn)) is not None]
            return ModelReply(json.dumps({"candidates": cands}), TokenUsage(prompt_tokens=40, output_tokens=20))
        if operation == "decide":
            target = (payload.get("current") or (payload.get("similar") or [None])[0])
            return ModelReply(
                json.dumps({"action": self.decide_action, "target_memory_id": target["memory_id"] if target else None, "reason": "scripted"}),
                TokenUsage(prompt_tokens=30, output_tokens=8),
            )
        if operation == "decide_batch":
            decs = []
            for req in payload["requests"]:
                target = req.get("current") or (req.get("similar") or [None])[0]
                decs.append({
                    "index": req["index"],
                    "action": self.decide_action,
                    "target_memory_id": target["memory_id"] if target else None,
                    "reason": "scripted",
                })
            return ModelReply(json.dumps({"decisions": decs}), TokenUsage(prompt_tokens=50, output_tokens=12))
        raise AssertionError(f"Unexpected op: {operation}")

    def _cand(self, turn: dict) -> dict | None:
        spec = self.extract_map.get(turn["user_text"])
        if spec is None:
            return None
        return {
            "memory_type": spec.get("memory_type", "fact"),
            "visibility": spec.get("visibility", "task"),
            "slot_key": spec["slot_key"],
            "content": spec.get("content", turn["user_text"]),
            "value": spec.get("value"),
            "confidence": 0.95,
            "intent": spec.get("intent", "assert"),
            "source_turn_id": turn["source_turn_id"],
            "source_turn_seq": turn["source_turn_seq"],
            "source_quote": turn["user_text"],
        }


def test_is_question_only_turn_filters_pure_questions_and_keeps_mixed_assertions():
    assert is_question_only_turn("What did you do last weekend? Did you go hiking?")
    assert is_question_only_turn("[Recorded session date: 5 May, 2023; original speaker: user]\nCan you explain how B-trees work?")
    assert is_question_only_turn("你今天去哪儿玩了？")
    # Mixed assertion + question MUST NOT be skipped!
    assert not is_question_only_turn("I am moving to Austin next month. What neighborhoods do you recommend?")
    assert not is_question_only_turn("Forget my old phone number?")
    assert not is_question_only_turn("Caroline painted a sunset yesterday.")


def test_non_replacement_facts_skip_decide_while_duplicates_and_replacements_still_decide(tmp_path: Path):
    repo = SQLiteRepository(tmp_path / "fast-add.db")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant")
    try:
        # 4 distinct non-replacement facts + 1 pure-question turn in a batch:
        # Expect: 1 extract_batch (skipping pure question) and 0 decide calls!
        t1_txt = "Caroline painted a sunset over the lake."
        t2_txt = "Melanie went hiking in the redwoods with her family."
        t3_txt = "Caroline plays acoustic guitar on Sunday afternoons."
        t4_txt = "Melanie started a pottery workshop at the community studio."
        q_txt = "What movies have you watched recently? Any favorites?"

        for txt in (t1_txt, t2_txt, q_txt, t3_txt, t4_txt):
            u = repo.append_user_turn(SCOPE, txt, 10)
            repo.finish_turn(SCOPE, u, "Got it.", 3)

        extract_map = {
            t1_txt: {"slot_key": "caroline_sunset_painting", "value": "sunset"},
            t2_txt: {"slot_key": "melanie_redwoods_hike", "value": "redwoods"},
            t3_txt: {"slot_key": "caroline_guitar_hobby", "value": "guitar"},
            t4_txt: {"slot_key": "melanie_pottery_workshop", "value": "pottery"},
        }
        model = _ScriptedBatchModel(extract_map)
        service = MemoryService(repo, vectors, FakeEmbedding())
        worker = ConsolidationWorker(service, model, None, automatic=False, batch_size=16, idle_seconds=0)
        trace: list[dict] = []
        status = asyncio.run(worker.drain(compact=False, trace=trace))

        assert status["done"] == 5 and status["failed"] == 0
        ops = [op for op, _ in model.calls]
        # Zero decide / decide_batch calls! Only 1 extract_batch!
        assert ops == ["extract_batch"]
        # Pure question skipped before extract_batch, yet raw turn is still searchable!
        assert len(model.calls[0][1]["turns"]) == 4
        assert any(e.get("stage") == "extract_skipped" and e.get("reason") == "question_only" for e in trace)
        assert len(repo.search_turns_fts(SCOPE, "movies")) == 1
        assert len(repo.list_memories(SCOPE, "current", memory_type="fact")) == 4

        # Now send an explicit replacement cue fact ("moved to Seattle"): MUST still invoke decide -> UPDATE!
        u_old = repo.append_user_turn(SCOPE, "John lives in Denver.", 6)
        repo.finish_turn(SCOPE, u_old, "OK.", 2)
        u_rep = repo.append_user_turn(SCOPE, "Actually John moved to Seattle now.", 8)
        repo.finish_turn(SCOPE, u_rep, "OK.", 2)

        model2 = _ScriptedBatchModel({
            "John lives in Denver.": {"slot_key": "john_city", "value": "Denver"},
            "Actually John moved to Seattle now.": {"slot_key": "john_residence", "value": "Seattle"},
        }, decide_action="UPDATE")
        # Force semantic hit score 0.75 (between 0.68 and 0.85) so ONLY replacement facts trigger decide!
        orig_search = vectors.search

        def _boosted_search(scope, vec, limit):
            hits = orig_search(scope, vec, limit)
            mems = repo.list_memories(scope, "current", slot_key="john_city")
            if mems and not any(h.memory_id == mems[0].memory_id for h in hits):
                return [VectorHit(memory_id=mems[0].memory_id, version=mems[0].version, score=0.75), *hits]
            return [
                VectorHit(memory_id=h.memory_id, version=h.version, score=0.75)
                if mems and h.memory_id == mems[0].memory_id else h
                for h in hits
            ]

        vectors.search = _boosted_search  # type: ignore[assignment]
        worker2 = ConsolidationWorker(service, model2, None, automatic=False, batch_size=16, idle_seconds=0)
        status2 = asyncio.run(worker2.drain(compact=False))
        assert status2["failed"] == 0
        assert any(op.startswith("decide") for op, _ in model2.calls)
        active_city = repo.list_memories(SCOPE, "current", slot_key="john_city")
        assert len(active_city) == 1 and active_city[0].value == "Seattle"
        assert u_old.turn_id in repo.inactive_source_turn_ids(SCOPE, [u_old.turn_id, u_rep.turn_id])
    finally:
        vectors.close()
        repo.close()


def test_cross_session_drain_and_batched_scene_synthesis_with_fallback(tmp_path: Path):
    from memweave.core.budget import TokenCounter
    from memweave.core.scenes import SessionSceneSynthesizer

    repo = SQLiteRepository(tmp_path / "cross-sess.db")
    repo.initialize()
    vectors = QdrantVectorStore(tmp_path / "qdrant")
    try:
        # 3 distinct sessions in the SAME task + 1 turn in a DIFFERENT task
        s1 = SCOPE.model_copy(update={"session_id": "s1"})
        s2 = SCOPE.model_copy(update={"session_id": "s2"})
        s3 = SCOPE.model_copy(update={"session_id": "s3"})
        other_task = SCOPE.model_copy(update={"task_id": "t-other", "session_id": "s1"})

        t1 = repo.append_user_turn(s1, "Alice adopted a golden retriever named Max.", 10)
        repo.finish_turn(s1, t1, "Max sounds adorable.", 5)
        t2 = repo.append_user_turn(s2, "Alice booked flights to Kyoto for November.", 10)
        repo.finish_turn(s2, t2, "November is great for autumn leaves.", 7)
        t3 = repo.append_user_turn(s3, "Alice started learning Rust for systems programming.", 10)
        repo.finish_turn(s3, t3, "Rust ownership takes practice.", 6)
        t_other = repo.append_user_turn(other_task, "Bob bought a red bicycle.", 8)
        repo.finish_turn(other_task, t_other, "Nice bike.", 3)

        # Default claim_batch stays strictly single-session
        assert len(repo.claim_batch(10, min_size=2)) == 0

        extract_map = {
            "Alice adopted a golden retriever named Max.": {"slot_key": "alice_pet", "value": "Max"},
            "Alice booked flights to Kyoto for November.": {"slot_key": "alice_trip", "value": "Kyoto"},
            "Alice started learning Rust for systems programming.": {"slot_key": "alice_lang", "value": "Rust"},
            "Bob bought a red bicycle.": {"slot_key": "bob_bike", "value": "red bicycle"},
        }
        model = _ScriptedBatchModel(extract_map)
        service = MemoryService(repo, vectors, FakeEmbedding())
        worker = ConsolidationWorker(service, model, None, automatic=False, batch_size=16, idle_seconds=0)
        status = asyncio.run(worker.drain(compact=False, cross_session=True))
        assert status["done"] == 4 and status["failed"] == 0
        # 3 sessions in SCOPE packed into 1 extract_batch, other_task stays isolated in its own extract!
        extract_calls = [payload for op, payload in model.calls if op.startswith("extract")]
        assert len(extract_calls) == 2
        assert len(extract_calls[0]["turns"]) == 3
        # Memories keep their original per-session session_id
        mems = {m.slot_key: m for m in repo.list_memories(s1, "current")}
        assert mems["alice_pet"].session_id == "s1"
        assert mems["alice_trip"].session_id == "s2"
        assert mems["alice_lang"].session_id == "s3"

        # Batched MemScene synthesis: intentionally omit s3 from batch reply to verify automatic _one() fallback
        class _BatchSceneModel:
            def __init__(self):
                self.calls = 0

            async def complete(self, messages, *, operation="synthesize_scene", temperature=0):
                self.calls += 1
                payload = json.loads(messages[1]["content"])
                if "sessions" in payload:
                    scenes_out = []
                    for idx, sess in enumerate(payload["sessions"], start=1):
                        if sess["session_id"] == "s3":
                            continue  # trigger single-session fallback for s3
                        first_ref = sess["turns"][0]["ref"]
                        scenes_out.append({
                            "session_id": sess["session_id"],
                            "title": f"Scene {sess['session_id']}",
                            "points": [{"text": f"Alice discussed {sess['session_id']} topic.", "turn_refs": [first_ref]}],
                        })
                    return ModelReply(json.dumps({"scenes": scenes_out}), TokenUsage(prompt_tokens=120, output_tokens=60))
                # Single-session fallback
                first_ref = payload["turns"][0]["ref"]
                return ModelReply(json.dumps({
                    "title": f"Fallback {payload['session_id']}",
                    "points": [{"text": "Alice started learning Rust.", "turn_refs": [first_ref]}],
                }), TokenUsage(prompt_tokens=80, output_tokens=40))

        scene_model = _BatchSceneModel()
        synth = SessionSceneSynthesizer(repo, scene_model, TokenCounter())
        report = asyncio.run(synth.refresh_dirty(s1, min_turns=2, concurrency=2, batch_sessions=5))
        assert len(report.refreshed) == 3
        assert scene_model.calls == 2  # 1 batch call + 1 fallback call for omitted s3
        by_sid = {s.session_id: s for s in report.refreshed}
        assert by_sid["s1"].source_turn_ids == [t1.turn_id]
        assert by_sid["s2"].source_turn_ids == [t2.turn_id]
        assert by_sid["s3"].title == "Fallback s3" and by_sid["s3"].source_turn_ids == [t3.turn_id]
    finally:
        vectors.close()
        repo.close()
