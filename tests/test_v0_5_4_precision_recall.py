"""Unit tests for v0.5.4 prompt slimming, conditional hints, and question-anchor reply ordering."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from memweave.agent.chat import (
    DIRECT_INSTRUCTIONS,
    _COMPARISON_HINT,
    _RECOMMENDATION_HINT,
    _is_simple_date_history,
    _query_instruction_hints,
)
from memweave.core.budget import Assembler, TokenCounter
from memweave.core.router import route_query
from memweave.schemas import Scope, Turn


def test_query_instruction_hints_scoped_to_comparison_and_recommendation():
    # Regular factual / inference questions get zero extra prompt bloat.
    assert _query_instruction_hints("What job might Maria pursue in the future?", "en") == ""
    assert _query_instruction_hints("What might John's degree be in?", "en") == ""
    assert _query_instruction_hints("What states has Maria vacationed at?", "en") == ""
    assert _query_instruction_hints("玛丽亚做过哪些甜点？", "zh") == ""

    # Comparison / ordering questions trigger the unrecorded-item comparison guard.
    comp_en = _query_instruction_hints("Which project did I start first, Ferrari or Porsche?", "en")
    assert _COMPARISON_HINT["en"] in comp_en
    assert _RECOMMENDATION_HINT["en"] not in comp_en
    assert _COMPARISON_HINT["en"] in _query_instruction_hints("Who became a parent first, Tom or Alex?", "en")
    assert _COMPARISON_HINT["en"] in _query_instruction_hints("How much more expensive was taxi compared to train?", "en")
    assert _COMPARISON_HINT["zh"] in _query_instruction_hints("法拉利和保时捷哪个先开始的？", "zh")

    # Open-ended recommendation questions trigger the preference-tailoring hint.
    rec_en = _query_instruction_hints("I am planning another theme park weekend; do you have any suggestions?", "en")
    assert _RECOMMENDATION_HINT["en"] in rec_en
    assert _COMPARISON_HINT["en"] not in rec_en
    assert _RECOMMENDATION_HINT["en"] in _query_instruction_hints("My kitchen is messy. Any tips?", "en")
    assert _RECOMMENDATION_HINT["zh"] in _query_instruction_hints("周末去游乐园有什么推荐吗？", "zh")


def test_direct_instructions_preserve_scoped_recency_without_write_bloat():
    assert "same fact" in DIRECT_INSTRUCTIONS["en"]
    assert "latest date" in DIRECT_INSTRUCTIONS["en"]
    assert "Acknowledge clear updates" not in DIRECT_INSTRUCTIONS["en"]
    assert "同一事实" in DIRECT_INSTRUCTIONS["zh"]
    assert "最新日期" in DIRECT_INSTRUCTIONS["zh"]


def test_question_anchor_packs_following_reply_before_preceding_turn():
    scope = Scope(tenant_id="t", user_id="u", project_id="p", task_id="task", session_id="s1")
    base = datetime(2023, 5, 25, 13, 14, tzinfo=UTC)
    before_turn = Turn(
        **scope.model_dump(),
        turn_id="t-before",
        turn_seq=1,
        role="user",
        content="We finished painting the hallway yesterday evening and cleaned up all the brushes " * 6,
        token_count=110,
        created_at=base,
    )
    q_turn = Turn(
        **scope.model_dump(),
        turn_id="t-question",
        turn_seq=2,
        role="user",
        content="[Recorded session date: 25 May, 2023; original speaker: Melanie]\nAny fun plans for the summer?",
        token_count=25,
        created_at=base + timedelta(minutes=1),
    )
    after_turn = Turn(
        **scope.model_dump(),
        turn_id="t-after",
        turn_seq=3,
        role="user",
        content="[Recorded session date: 25 May, 2023; original speaker: Caroline]\nResearching adoption agencies! " + ("Excited for summer plans. " * 14),
        token_count=110,
        created_at=base + timedelta(minutes=2),
    )
    user = Turn(
        **scope.model_dump(),
        turn_id="u-now",
        turn_seq=99,
        role="user",
        content="What are Caroline's plans for the summer?",
        token_count=10,
        created_at=base + timedelta(days=10),
    )

    counter = TokenCounter(calibrated=True)
    assembler = Assembler(counter, max_tokens=4096, output_tokens=640)
    prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[], query=user.content)
    # Fill L3 close to L3_COMPACT_CAP (900) so only ONE neighbor turn (~110 tok) fits.
    fillers = [
        Turn(
            **scope.model_dump(),
            turn_id=f"fill-{idx}",
            turn_seq=idx + 10,
            role="user",
            content=f"Background planning note {idx} " * 45,
            token_count=220,
            created_at=base - timedelta(days=idx + 1),
        )
        for idx in range(3)
    ]
    assembler.add_archival(
        prompt,
        user,
        [q_turn, *fillers],
        {},
        adjacent_turns={q_turn.turn_id: [before_turn, after_turn]},
        compact=True,
    )
    injected_ids = {item.turn_id for item in prompt.telemetry.injected if item.layer == "L3"}
    # Because q_turn ends with '?', its reply (after_turn) must be packed before before_turn!
    assert after_turn.turn_id in injected_ids
    assert before_turn.turn_id not in injected_ids


def test_simple_date_history_allows_confident_direct_without_breaking_version_history():
    # Single-event "When did X?" queries can answer directly when top rerank is confident.
    assert _is_simple_date_history(route_query("When did Melanie go camping in July?"), "When did Melanie go camping in July?") is True
    assert _is_simple_date_history(route_query("When did Maria adopt Shadow?"), "When did Maria adopt Shadow?") is True

    # Version-change and multi-event ordering queries keep full history tool access.
    assert _is_simple_date_history(route_query("When did this change?"), "When did this change?") is False
    assert _is_simple_date_history(route_query("When did Melanie go on a hike after the roadtrip?"), "When did Melanie go on a hike after the roadtrip?") is False
    assert _is_simple_date_history(route_query("How many days passed between A and B?"), "How many days passed between A and B?") is False
