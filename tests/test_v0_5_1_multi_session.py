"""Unit tests for v0.5.1 multi-session aggregation budget and multi-scene complementary gating."""

from __future__ import annotations

from datetime import UTC, datetime

from memweave.core.budget import (
    Assembler,
    L3_COMPACT_CAP,
    L3_MULTI_SESSION_COMPACT_CAP,
    L3_MULTI_SCENE_CAP,
    TokenCounter,
)
from memweave.core.memory import MULTI_SESSION_MAX_SCENES, MULTI_SESSION_RETRIEVAL_LIMIT
from memweave.core.query_expansion import (
    needs_cross_session_profile_aggregation,
    needs_deep_multi_session,
    needs_multi_evidence_tools,
    needs_multi_session_aggregation,
)
from memweave.schemas import Memory, ScenePoint, SessionScene, SessionSceneSummary, Turn


def _turn(turn_id: str, session_id: str, seq: int, content: str = "sample") -> Turn:
    return Turn(
        turn_id=turn_id,
        turn_seq=seq,
        tenant_id="default",
        user_id="u1",
        project_id="p1",
        task_id="t1",
        session_id=session_id,
        role="user",
        content=content,
        token_count=10,
        created_at=datetime(2025, 1, 1, tzinfo=UTC),
    )


def _memory(memory_id: str, turn_id: str, slot_key: str, content: str, seq: int) -> Memory:
    now = datetime(2025, 1, 1, tzinfo=UTC)
    return Memory(
        memory_id=memory_id,
        tenant_id="default",
        user_id="u1",
        project_id="p1",
        task_id="t1",
        session_id="s7",
        memory_type="fact",
        slot_key=slot_key,
        content=content,
        status="active",
        visibility="task",
        version=1,
        source_turn_id=turn_id,
        source_turn_seq=seq,
        valid_from=now,
        valid_to=None,
        superseded_by=None,
        created_by="sleep_worker",
        created_at=now,
        updated_at=now,
    )


def _scene(scene_id: str, session_id: str, title: str, point: str) -> SessionScene:
    now = datetime(2025, 1, 1, tzinfo=UTC)
    return SessionScene(
        scene_id=scene_id,
        tenant_id="default",
        user_id="u1",
        project_id="p1",
        task_id="t1",
        session_id=session_id,
        title=title,
        session_date="2023/03/03",
        content=f"{title}: {point}",
        summary_json=SessionSceneSummary(title=title, points=[ScenePoint(text=point, turn_refs=["t1"])]),
        source_turn_ids=["t1"],
        start_turn_seq=1,
        end_turn_seq=2,
        dirty=False,
        version=1,
        created_at=now,
        updated_at=now,
    )


def test_needs_multi_session_aggregation_patterns():
    assert needs_multi_session_aggregation("How many different art-related events did I attend in the past month?") is True
    assert needs_multi_session_aggregation("For my daily commute, how much more expensive was the taxi ride compared to the train fare?") is True
    assert needs_multi_session_aggregation("What is the total cost of my trips altogether?") is True
    assert needs_multi_session_aggregation("过去一个月我一共去了几次展览？") is True
    assert needs_multi_session_aggregation("打车相比坐地铁贵多少？") is True
    # Date & simple fact queries stay False to preserve LoCoMo latency & budget redline
    assert needs_multi_session_aggregation("When did Caroline go to the LGBTQ support group?") is False
    assert needs_multi_session_aggregation("What is Caroline's favorite color?") is False
    assert needs_multi_evidence_tools("How many different art-related events did I attend in the past month?") is True
    assert needs_multi_evidence_tools("For my daily commute, how much more expensive was the taxi ride compared to the train fare?") is True


def test_add_archival_multi_session_admits_rank7_evidence_while_default_stays_capped():
    counter = TokenCounter("cl100k_base")
    assembler = Assembler(counter, max_tokens=4096, output_tokens=512)
    user = _turn("u_q", "s_now", 99, "How many art events did I attend in the past month?")
    # Six moderately long turns (~130 tok each -> ~780 tok > L3_COMPACT_TAIL_CAP=740)
    # followed by a 7th compact fact memory (the 4th event).
    filler = " ".join(["art exhibition gallery museum event attendance notes"] * 14)
    entries = [_turn(f"t{i}", f"s{i}", i, f"Event {i}: {filler}") for i in range(1, 7)]
    rank7_turn = _turn("t7", "s7", 7, "Guided tour at the History Museum on February 24th.")
    rank7_mem = _memory("m7", "t7", "history_museum_guided_tour", "Guided tour at History Museum on Feb 24.", 7)
    entries.append(rank7_mem)
    sources = {"t7": rank7_turn}

    prompt_default = assembler.assemble(user, [], [], [], [], [], [], strategy="memweave", allow_writes=False, query=user.content)
    assembler.add_archival(prompt_default, user, entries, sources, compact=True, multi_session=False)
    default_mem_ids = {e.memory_id for e in prompt_default.telemetry.injected if e.memory_id}
    assert "m7" not in default_mem_ids
    assert prompt_default.telemetry.layers["L3"] <= L3_COMPACT_CAP + 80

    prompt_multi = assembler.assemble(user, [], [], [], [], [], [], strategy="memweave", allow_writes=False, query=user.content)
    assembler.add_archival(prompt_multi, user, entries, sources, compact=True, multi_session=True)
    multi_mem_ids = {e.memory_id for e in prompt_multi.telemetry.injected if e.memory_id}
    assert "m7" in multi_mem_ids
    assert prompt_multi.telemetry.layers["L3"] <= L3_MULTI_SESSION_COMPACT_CAP + 80


def test_add_session_scenes_prioritizes_uncovered_sessions_within_multi_cap():
    counter = TokenCounter("cl100k_base")
    assembler = Assembler(counter, max_tokens=4096, output_tokens=512)
    user = _turn("u_q", "s_now", 99, "How many art events did I attend in the past month?")
    prompt = assembler.assemble(user, [], [], [], [], [], [], strategy="memweave", allow_writes=False, query=user.content)
    scenes = [
        _scene("sc1", "s1", "Gallery Visit", "Attended Women in Art exhibition on Feb 10."),
        _scene("sc2", "s2", "Museum Volunteering", "Volunteered at Children's Museum Art Afternoon on Feb 17."),
        _scene("sc3", "s3", "Pottery Workshop", "Attended Community Center Pottery Workshop on Feb 24."),
        _scene("sc4", "s4", "Street Art Lecture", "Attended Evolution of Street Art lecture on Mar 3."),
    ]
    before_l3 = prompt.telemetry.layers["L3"]
    assembler.add_session_scenes(
        prompt,
        user,
        scenes,
        max_scenes=3,
        query=user.content,
        covered_session_ids={"s1", "s2"},
    )
    injected_sids = [e.session_id for e in prompt.telemetry.injected if e.kind == "scene"]
    assert injected_sids[:2] == ["s3", "s4"]
    assert len(injected_sids) == 3
    assert prompt.telemetry.layers["L3"] - before_l3 <= L3_MULTI_SCENE_CAP


def test_paired_compact_tight_room_prioritizes_user_turn_over_assistant_slack():
    counter = TokenCounter("cl100k_base")
    assembler = Assembler(counter, max_tokens=2048, output_tokens=256)
    user_q = _turn("u_q", "s_now", 99, "How much more was the taxi ride compared to the train fare?")
    # Fill L3 close to the soft cap so the 4th paired entry arrives with tight remaining room (~50 tok).
    filler = " ".join(["commute budget tracking expenses monthly summary"] * 22)
    entries = [_turn(f"t{i}", f"s{i}", i, filler) for i in range(1, 5)]
    paired_user = _turn("u_train", "s5", 10, "That is a good estimate. My daily train fare is actually $6.")
    paired_asst = Turn(
        turn_id="a_train",
        turn_seq=11,
        tenant_id="default",
        user_id="u1",
        project_id="p1",
        task_id="t1",
        session_id="s5",
        role="assistant",
        content="Thanks for sharing! Cycling could save you $6 per day.",
        token_count=15,
        created_at=datetime(2025, 1, 1, tzinfo=UTC),
    )
    entries.append(paired_asst)
    prompt = assembler.assemble(user_q, [], [], [], [], [], [], strategy="memweave", allow_writes=False, query=user_q.content)
    assembler.add_archival(
        prompt, user_q, entries, {}, pairs={"a_train": paired_user}, compact=True, multi_session=True,
    )
    injected_ids = {e.turn_id for e in prompt.telemetry.injected if e.turn_id}
    assert "u_train" in injected_ids


def test_compact_memory_entry_shares_primary_untruncate_slack_parity_with_turns():
    counter = TokenCounter("cl100k_base")
    assembler = Assembler(counter, max_tokens=2048, output_tokens=256)
    user_q = _turn("u_q", "s_now", 99, "How many art events did I attend in the past month?")
    # Push L3 just ~40 tokens below top_soft so a ~60-token compact memory at rank 7 needs primary slack
    # (without letting a lower-ranked rank-8 turn steal that slack first).
    filler = " ".join(["art exhibition gallery museum event notes"] * 22)
    entries: list = [_turn(f"t{i}", f"s{i}", i, filler) for i in range(1, 7)]
    rank7_turn = _turn("t7", "s7", 7, "Guided tour at the History Museum on February 24th.")
    rank7_mem = _memory("m7", "t7", "history_museum_guided_tour", "Guided tour at History Museum on Feb 24.", 7)
    rank8_turn = _turn("t8", "s8", 8, "Another lower-ranked turn.")
    entries.extend([rank7_mem, rank8_turn])
    prompt = assembler.assemble(user_q, [], [], [], [], [], [], strategy="memweave", allow_writes=False, query=user_q.content)
    assembler.add_archival(prompt, user_q, entries, {"t7": rank7_turn}, compact=True, multi_session=True)
    injected_mems = {e.memory_id for e in prompt.telemetry.injected if e.memory_id}
    assert "m7" in injected_mems


def test_stage2a_deep_multi_session_dual_trigger_and_depth_constants():
    # Dual trigger: counting/enumeration + explicit cross-session trait/career synthesis
    assert needs_deep_multi_session("How many properties did I view before making an offer?") is True
    assert needs_cross_session_profile_aggregation("What personality traits might Melanie say Caroline has?") is True
    assert needs_cross_session_profile_aggregation("What attributes describe John?") is True
    assert needs_cross_session_profile_aggregation("What job might Maria pursue in the future?") is True
    assert needs_deep_multi_session("What attributes describe John?") is True
    # Single-hop / date / simple fact questions MUST stay False (zero budget inflation)
    assert needs_deep_multi_session("When did Caroline go to the LGBTQ support group?") is False
    assert needs_deep_multi_session("What is Caroline's favorite color?") is False
    assert needs_deep_multi_session("Where did Maria move from?") is False
    assert MULTI_SESSION_RETRIEVAL_LIMIT == 14
    assert MULTI_SESSION_MAX_SCENES == 5


def test_stage2a_add_session_scenes_packs_five_uncovered_sessions():
    counter = TokenCounter("cl100k_base")
    assembler = Assembler(counter, max_tokens=4096, output_tokens=512)
    user = _turn("u_q", "s_now", 99, "How many properties did I view before making an offer?")
    prompt = assembler.assemble(user, [], [], [], [], [], [], strategy="memweave", allow_writes=False, query=user.content)
    scenes = [
        _scene(f"sc{i}", f"s{i}", f"Property Viewing {i}", f"Viewed property #{i} on Jan {i} and declined.")
        for i in range(1, 7)
    ]
    before_l3 = prompt.telemetry.layers["L3"]
    assembler.add_session_scenes(
        prompt, user, scenes, max_scenes=MULTI_SESSION_MAX_SCENES, query=user.content, covered_session_ids={"s1"},
    )
    injected_sids = [e.session_id for e in prompt.telemetry.injected if e.kind == "scene"]
    assert injected_sids == ["s2", "s3", "s4", "s5", "s6"]
    assert prompt.telemetry.layers["L3"] - before_l3 <= L3_MULTI_SCENE_CAP


