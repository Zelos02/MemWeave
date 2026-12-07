"""Unit tests for v0.5.3 zero-bloat online precision fixes."""

from datetime import datetime, timezone
import json

from memweave.agent.chat import DIRECT_INSTRUCTIONS
from memweave.core.budget import Assembler, TokenCounter
from memweave.schemas import DossierPoint, EntityDossier, EntityDossierSummary, ScenePoint, SessionScene, SessionSceneSummary

from test_v3_prompt import memory, turn


def test_query_centered_l3_truncation_preserves_middle_answer_en_and_zh():
    counter = TokenCounter(calibrated=True)
    assembler = Assembler(counter, 4096, 640)

    # Mirrors LongMemEval 577d4d32 (user turn ~530 chars, gold "7 pm" in exact middle)
    long_user = turn(
        "t-email",
        10,
        "I have been trying to get more organized with my mornings, meal prepping on Sundays, "
        "stretching before breakfast, and journaling every few days to clear my head before work. "
        "Lately I also started an evening routine, stopping work emails and messages by 7 pm to "
        "separate my work and personal life. It has really helped me relax and unwind before bed. "
        "On weekends I still go hiking or catch up with friends at local coffee shops and try new "
        "recipes whenever I have extra time in the afternoon.",
    )
    user_q = turn("q1", 50, "What time do I stop checking work emails and messages?")
    prompt = assembler.assemble(user_q, [], [], [], [], [], [])
    packed = assembler._archival_turn(long_user, 95, allow_truncate=True, language="en", query=user_q.content)
    assert packed is not None
    msg, ev, cost, truncated = packed
    assert truncated is True
    assert cost <= 95
    assert "7 pm" in ev.content
    assert "[Truncated; full source: turn_id=t-email]" in ev.content

    # Mirrors exact LongMemEval 8464fc84 shape with 36-char UUID turn_id at tight cap=120
    long_asst = turn(
        "912e8ede-ed3d-4b3e-9881-a46286b20e58",
        12,
        "[Recorded session date: 2023/05/26 (Fri) 15:26; original speaker: assistant]\n"
        "There are many great food options near the Vatican. One popular option is Pizzarium, "
        "which has been rated as one of the best pizza places in Rome. Another option is La Locanda "
        "dei Girasoli, which serves authentic Italian dishes in a cozy atmosphere. There's also "
        "Roscioli, a famous deli that serves the best cured meats, cheeses, and traditional Roman "
        "cuisine. Finally, Caffè Vaticano is a historic coffee shop where you can enjoy your coffee "
        "and pastry while enjoying the view of St. Peter's Basilica. Don't hesitate to ask the locals "
        "for their recommendations as well!",
        role="assistant",
    )
    deli_q = turn(
        "q2", 60,
        "I'm planning to visit the Vatican again and I was wondering if you could remind me of the name "
        "of that famous deli near the Vatican that serves the best cured meats and cheeses?",
    )
    packed_deli = assembler._archival_turn(long_asst, 120, allow_truncate=True, language="en", query=deli_q.content)
    assert packed_deli is not None
    assert packed_deli[3] is True
    assert packed_deli[2] <= 120
    assert "Roscioli" in packed_deli[1].content

    # Chinese query-centered truncation
    long_zh = turn(
        "t-zh",
        15,
        "今天上午先整理了项目文档并同步了本周接口变更，接着和产品同学确认了测试环境的部署节奏与验收节点。"
        "另外确认一下我们去成都出差的最终住宿预算已经调整到每晚650元，机票仍然按经济舱标准执行。"
        "下午主要排查了监控面板上的缓存命中率波动，并把几个冗余告警阈值重新梳理了一遍，预计明天上线。",
    )
    zh_q = turn("q3", 70, "成都出差的住宿预算是多少？")
    packed_zh = assembler._archival_turn(long_zh, 105, allow_truncate=True, language="zh", query=zh_q.content)
    assert packed_zh is not None
    assert packed_zh[3] is True
    assert "650元" in packed_zh[1].content
    assert "[已截断，完整原文见 turn_id=t-zh]" in packed_zh[1].content

    # Fallback when query has no overlap: preserves head & tail
    unmatched = assembler._archival_turn(long_user, 95, allow_truncate=True, language="en", query="quantum entanglement")
    assert unmatched is not None
    assert unmatched[3] is True
    assert unmatched[1].content.startswith("I have been")
    assert "afternoon." in unmatched[1].content


def test_sort_archival_chronologically_orders_turns_and_keeps_dossiers_scenes_trailing():
    assembler = Assembler(TokenCounter(calibrated=True), 4096, 640)
    user = turn("q", 100, "How many women are on Rachel's team?")
    newer = turn("t-new", 40, "[Recorded session date: 2023/07/20]\nRachel's team now has 6 women out of 10.")
    older = turn("t-old", 10, "[Recorded session date: 2023/01/18]\nRachel's team had 5 women out of 10.")
    mid_src = turn("t-mid", 25, "Rachel took over the analytics team in March.")
    mid_mem = memory("rachel_role", "Rachel leads the analytics team.", mid_src, kind="fact")

    prompt = assembler.assemble(user, [], [], [], [], [], [])
    # Inserted in rerank order (newer first, older second, mid third)
    assembler.add_archival(prompt, user, [newer, older, mid_mem], {mid_src.turn_id: mid_src}, compact=True)
    now = datetime(2023, 7, 20, tzinfo=timezone.utc)
    dossier = EntityDossier(
        dossier_id="d1", tenant_id="default", user_id="u", project_id="p", task_id="t",
        entity_key="rachel", entity_name="Rachel",
        summary_json=EntityDossierSummary(profile_points=[
            DossierPoint(text="Rachel leads a 10-person team.", memory_ids=[], source_turn_ids=[older.turn_id]),
        ]),
        source_memory_ids=[], source_turn_ids=[older.turn_id], version=1, dirty=False, updated_at=now,
    )
    scene = SessionScene(
        scene_id="sc1", tenant_id="default", user_id="u", project_id="p", task_id="t",
        session_id="s-old", session_date="2023-01-18", title="Team discussion",
        summary_json=SessionSceneSummary(
            title="Team discussion",
            points=[ScenePoint(text="Team headcount discussion.", source_turn_ids=[older.turn_id])],
        ),
        source_turn_ids=[older.turn_id], content="Team headcount discussion.",
        start_turn_seq=10, end_turn_seq=12, version=1, dirty=False, updated_at=now,
    )
    assembler.add_entity_dossiers(prompt, user, [dossier], query=user.content)
    assembler.add_session_scenes(prompt, user, [scene], max_scenes=1, query=user.content)

    assembler.sort_archival_chronologically(prompt)

    l3 = [ev for ev in prompt.telemetry.injected if ev.layer == "L3"]
    assert [ev.kind for ev in l3] == ["turn", "memory", "turn", "dossier", "scene"]
    assert [ev.source_turn_seq for ev in l3[:3]] == [10, 25, 40]
    first_payload = json.loads(prompt.archival[0]["content"].split("\n", 1)[1])
    third_payload = json.loads(prompt.archival[2]["content"].split("\n", 1)[1])
    assert first_payload["turn_id"] == "t-old"
    assert third_payload["turn_id"] == "t-new"
    assert "Entity dossier" in prompt.archival[3]["content"]
    assert "Session scene" in prompt.archival[4]["content"]


def test_conflict_recency_rule_present_in_bilingual_prompts():
    assert "最新日期" in DIRECT_INSTRUCTIONS["zh"]
    assert "latest date" in DIRECT_INSTRUCTIONS["en"]
