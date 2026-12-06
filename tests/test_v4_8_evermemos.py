import asyncio
import json
from datetime import UTC, datetime, timedelta

from memweave.config import Provider
from memweave.core.budget import Assembler, TokenCounter
from memweave.core.memory import MemoryService
from memweave.core.scenes import MAX_SCENE_TOKENS, SessionSceneSynthesizer, scene_message_tokens
from memweave.core.sufficiency import SufficiencyVerifier, needs_sufficiency_check, parse_sufficiency_reply
from memweave.llm import FakeEmbedding, ModelReply, OpenAIConsolidation
from memweave.schemas import (
    MemoryWrite,
    QueryExpansionTelemetry,
    ScenePoint,
    Scope,
    SessionSceneSummary,
    TokenUsage,
    TurnVectorHit,
)
from memweave.storage.sqlite_store import SQLiteRepository, _timestamp

SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="s1")
NOW = datetime(2024, 6, 1, tzinfo=UTC)


def _record(repo: SQLiteRepository, content: str, minutes: int, *, session_id: str = "s1", role: str = "user"):
    sc = SCOPE.model_copy(update={"session_id": session_id})
    with repo._connection(write=True) as connection:
        return repo._insert_turn(connection, sc, role, content, 20, _timestamp(NOW + timedelta(minutes=minutes)))


def _write(repo: SQLiteRepository, turn, slot: str, version: int, *, memory_type: str = "task_state", content: str | None = None):
    sc = SCOPE.model_copy(update={"session_id": turn.session_id})
    text = content or turn.content
    res = repo.write_memory(
        sc,
        MemoryWrite(
            source_turn_id=turn.turn_id,
            source_turn_seq=turn.turn_seq,
            content=text,
            value=text,
            slot_key=slot,
            memory_type=memory_type,
            visibility="task",
            expected_version=version,
        ),
        task_state=(memory_type == "task_state"),
    )
    assert res.memory is not None, res.audit.reason
    return res.memory


class _ScriptedModel:
    def __init__(self, reply_text: str):
        self.reply_text = reply_text
        self.calls: list[tuple[str, str]] = []

    async def complete(self, messages, *, operation: str):
        self.calls.append((operation, messages[-1]["content"]))
        return ModelReply(
            text=self.reply_text,
            usage=TokenUsage(prompt_tokens=60, completion_tokens=25, total_tokens=85),
            usage_reported=True,
        )


def test_session_scenes_crud_fts_auto_dirty_and_synthesizer_grounding(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    t1 = _record(repo, "[Recorded 15 July 2023 | Melanie] We went camping in the mountains and roasted marshmallows.", 1, session_id="sess1")
    t2 = _record(repo, "[Recorded 15 July 2023 | Caroline] That sounds wonderful, I love stories by the fire.", 2, session_id="sess1")
    obsolete = _record(repo, "[Recorded 15 July 2023 | Melanie] Our tent budget is 200.", 3, session_id="sess1")
    _write(repo, obsolete, "tent_budget", 0)
    fresh = _record(repo, "[Recorded 16 July 2023 | Melanie] Our tent budget is 500.", 10, session_id="sess2")
    _write(repo, fresh, "tent_budget", 1)

    dirty = repo.list_dirty_sessions(SCOPE, min_turns=2)
    assert [d.session_id for d in dirty] == ["sess1"]

    # Synthesizer excludes `obsolete` (in inactive_source_turn_ids), drops hallucinated turn refs, grounds valid ones.
    reply = json.dumps({
        "title": "Mountain Camping & Stories",
        "points": [
            {"text": "Melanie camped in the mountains and roasted marshmallows with family.", "turn_refs": ["T1"]},
            {"text": "Caroline enjoyed hearing about campfire stories.", "turn_refs": ["T2"]},
            {"text": "Hallucinated claim with bad ref.", "turn_refs": ["T99"]},
        ],
    })
    model = _ScriptedModel(reply)
    counter = TokenCounter(calibrated=True)
    synth = SessionSceneSynthesizer(repo, model, counter)
    report = asyncio.run(synth.refresh_dirty(SCOPE, min_turns=2))

    assert len(report.refreshed) == 1
    assert model.calls[0][0] == "synthesize_scene"
    assert "tent budget is 200" not in model.calls[0][1]  # obsolete turn filtered BEFORE LLM!
    scene = report.refreshed[0]
    assert scene.session_id == "sess1"
    assert scene.version == 1 and not scene.dirty
    assert len(scene.summary_json.points) == 2  # T99 dropped!
    assert scene.source_turn_ids == [t1.turn_id, t2.turn_id]
    assert scene_message_tokens(scene.title, scene.session_date, scene.summary_json.points, counter) <= MAX_SCENE_TOKENS

    # FTS finds the grounded scene cleanly.
    hits = repo.search_session_scenes_fts(SCOPE, "marshmallows mountains")
    assert [h.scene_id for h in hits] == [scene.scene_id]
    assert repo.list_dirty_sessions(SCOPE, min_turns=2) == []

    # Superseding t1 automatically marks sess1 scene dirty (0% obsolete contamination!).
    _write(repo, t1, "camping_note", 0, memory_type="fact")
    t3 = _record(repo, "Actually we never roasted marshmallows.", 20, session_id="sess2")
    _write(repo, t3, "camping_note", 1, memory_type="fact")
    assert repo.get_session_scenes(SCOPE, ["sess1"], include_dirty=False) == []
    dirty_scene = repo.get_session_scenes(SCOPE, ["sess1"], include_dirty=True)[0]
    assert dirty_scene.dirty is True


class _StaticVectors:
    def __init__(self, primary, expanded=None):
        self.primary = primary
        self.expanded = expanded or []

    def has_turn_vectors(self, scope):
        return True

    def search_turns(self, scope, vector, limit):
        return (self.expanded if vector[0] > 0.5 else self.primary)[:limit]

    def search(self, scope, vector, limit):
        return []


class _SubstrEmbedding:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0 if ("ocean" in t.lower() or "marshmallow" in t.lower()) else 0.0] for t in texts]


class _SubstrReranker:
    def __init__(self, scores: dict[str, float], default: float = 0.4):
        self.scores = scores
        self.default = default

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        return [next((v for k, v in self.scores.items() if k in doc), self.default) for doc in documents]


def test_online_scene_purification_date_guard_and_sufficiency_followup(tmp_path):
    repo = SQLiteRepository(tmp_path / "memory.sqlite")
    repo.initialize()
    t1 = _record(repo, "Melanie: We hiked in the mountains.", 1, session_id="s1")
    t2 = _record(repo, "Caroline: What did you do at camp?", 2, session_id="s1")
    t3 = _record(repo, "Melanie: We roasted marshmallows around the fire.", 3, session_id="s1")
    obsolete = _record(repo, "Old ocean hotel booking 2018.", 4, session_id="s2")
    _write(repo, obsolete, "hotel", 0)
    fresh = _record(repo, "New mountain lodge booking.", 5, session_id="s2")
    _write(repo, fresh, "hotel", 1)
    ocean = _record(repo, "Caption: standing beside the ocean waves.", 6, session_id="s3")

    repo.upsert_session_scene(
        SCOPE, "s1", session_date="15 July 2023", title="Mountain Hike & Camp",
        summary_json=SessionSceneSummary(
            title="Mountain Hike & Camp",
            points=[ScenePoint(text="Melanie roasted marshmallows on the mountain hike.", source_turn_ids=[t1.turn_id, t3.turn_id])],
        ),
        source_turn_ids=[t1.turn_id, t3.turn_id],
        content="Mountain Hike & Camp: Melanie roasted marshmallows on the mountain hike.",
        start_turn_seq=t1.turn_seq, end_turn_seq=t3.turn_seq, dirty=False,
    )
    # Manually store a scene referencing obsolete turn to prove runtime stale purge!
    repo.upsert_session_scene(
        SCOPE, "s2", session_date="16 July 2023", title="Stale Ocean Hotel",
        summary_json=SessionSceneSummary(
            title="Stale Ocean Hotel",
            points=[ScenePoint(text="Old ocean hotel booking.", source_turn_ids=[obsolete.turn_id])],
        ),
        source_turn_ids=[obsolete.turn_id],
        content="Stale Ocean Hotel: Old ocean hotel booking.",
        start_turn_seq=obsolete.turn_seq, end_turn_seq=fresh.turn_seq, dirty=False,
    )

    user_date = _record(repo, "When did Melanie hike in the mountains?", 20, session_id="s4")
    user_beach = _record(repo, "Has Maria ever been to a beach?", 21, session_id="s4")

    vectors = _StaticVectors(
        [TurnVectorHit(turn_id=t1.turn_id, score=0.80)],
        [TurnVectorHit(turn_id=ocean.turn_id, score=0.92), TurnVectorHit(turn_id=obsolete.turn_id, score=0.95)],
    )
    reranker = _SubstrReranker({"hiked in the mountains": 0.90, "marshmallows": 0.85, "ocean waves": 0.91})
    service = MemoryService(repo, vectors, _SubstrEmbedding(), reranker, enable_session_scenes=True)

    async def run():
        # 1. Date question MUST NOT trigger +2 followup or session scenes or sufficiency check!
        adj_date, pri_date = {}, set()
        await service.search_joint(
            SCOPE, user_date.content, mode="current", as_of=None, before_seq=user_date.turn_seq,
            exclude_turn_ids=set(), limit=8, has_memories=False, has_history=True,
            adjacent_turns=adj_date, backreference_turn_ids=pri_date,
        )
        assert t3.turn_id not in pri_date
        assert await service.retrieve_session_scenes(SCOPE, user_date.content) == []
        assert not needs_sufficiency_check(user_date.content, "current", None, 0.50)

        # 2. Stale scene referencing obsolete turn is purged & marked dirty; clean scene packs into L3!
        scene_trace = []
        scenes = await service.retrieve_session_scenes(
            SCOPE, "What activities did Melanie do on hikes and ocean trips?",
            before_seq=user_date.turn_seq, top1_score=0.80, trace=scene_trace,
        )
        assert [s.session_id for s in scenes] == ["s1"]
        assert any(e.stage == "session_scene" and e.drop_reason == "stale_scene_purged" and e.session_id == "s2" for e in scene_trace)

        assembler = Assembler(TokenCounter(), 4096, 640)
        prompt = assembler.assemble(user_beach, [], [], [], [], [], [], trace=[])
        assembler.add_session_scenes(prompt, user_beach, scenes, max_scenes=1, query="marshmallows")
        assert any(ev.kind == "scene" and ev.session_id == "s1" for ev in prompt.telemetry.injected)

        # 3. SufficiencyVerifier triggers on non-date query, returns targeted sub-queries, rescues ocean & blocks obsolete!
        verifier = SufficiencyVerifier(_ScriptedModel(json.dumps({
            "sufficient": False,
            "missing": "No beach or ocean photo evidence found.",
            "queries": ["Maria ocean waves", "coastal photo"],
        })))
        tel = QueryExpansionTelemetry()
        sub_qs = await verifier.verify(user_beach.content, ["Melanie hiked in the mountains."],
                                       mode="current", as_of=None, top_rerank_score=0.55, telemetry=tel)
        assert tel.triggered and tel.trigger_reason == "sufficiency" and tel.status == "expanded"
        assert sub_qs == ["Maria ocean waves", "coastal photo"]

        follow_trace = []
        _, entries, _, _ = await service.search_sufficiency_followup(
            SCOPE, user_beach.content, sub_qs, mode="current", as_of=None, before_seq=user_beach.turn_seq,
            exclude_turn_ids=set(), limit=8, has_memories=True, has_history=True,
            primary_candidates=[], primary_selected=[], top1_score=0.55, trace=follow_trace,
        )
        assert ocean in entries
        assert obsolete not in entries
        assert any(e.turn_id == obsolete.turn_id and e.drop_reason == "inactive_superseded_guard" for e in follow_trace)

    asyncio.run(run())


def test_consolidation_operations_lock_temperature_zero():
    captured: list[dict] = []

    class _DummyClient:
        async def post(self, url, headers=None, json=None):
            captured.append(json)

            class _Resp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"choices": [{"message": {"content": '{"sufficient":true,"missing":"","queries":[]}'}}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}

            return _Resp()

    route = Provider(base_url="https://api.example.com/v1", api_key="k", model="deepseek-flash", thinking="disabled")
    client = OpenAIConsolidation(_DummyClient(), route, TokenCounter())

    async def run():
        for op in ("extract", "extract_batch", "decide", "decide_batch", "synthesize_scene", "sufficiency_check"):
            await client.complete([{"role": "user", "content": "hi"}], operation=op)

    asyncio.run(run())
    assert len(captured) == 6
    assert all(payload.get("temperature") == 0.0 for payload in captured)
    assert parse_sufficiency_reply('{"sufficient": true, "missing": "", "queries": []}', "test") == (True, "", [])
