"""Offline tests of evidence guidance on the shared, Profile-aware chat path."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from memweave.agent.chat import READ_TOOLS_EN
from memweave.api.app import create_app
from memweave.core.budget import READ_SYSTEM_EN
from memweave.llm import LLMDelta, ToolCall, json_text
from memweave.schemas import Scope
from memweave.storage import sqlite_store

from test_stream import settings_for


SCOPE = Scope(user_id="analyst", project_id="review", task_id="workshop", session_id="chat")
CUSTOM = "workshop_support"
CUSTOM_INSTRUCTIONS = "Keep workshop follow-ups brief."
ADVICE_EN = "Grounded recommendation"
ADVICE_ZH = "基于记录的建议"
EVENTS_EN = "Comparable recorded events"
EVENTS_ZH = "可比较的事件记录"
PROFILES = ("general", "campus_service", "project_collab", CUSTOM)


class PromptProbe:
    def __init__(self):
        self.requests = []
        self.search_once = False

    async def stream(self, messages, *, tools, max_tokens):
        self.requests.append((deepcopy(messages), deepcopy(tools), max_tokens))
        if self.search_once:
            self.search_once = False
            assert "search_turns" in {item["function"]["name"] for item in tools}
            yield LLMDelta(tool_call=ToolCall("lookup", "search_turns", {"query": "workshop", "limit": 2}))
            return
        yield LLMDelta(text="Understood.")


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "workshop.json"
    path.write_text(json.dumps({
        "id": CUSTOM,
        "label": "Workshop Support",
        "instructions": CUSTOM_INSTRUCTIONS,
    }), encoding="utf-8")
    config = settings_for(tmp_path, max_tokens=8192, output_tokens=256, profile_path=path)
    probe = PromptProbe()
    with TestClient(create_app(config, llm=probe, start_worker=False)) as client:
        yield client, probe


def record(client, content, *, scope=SCOPE):
    repo = client.app.state.memory.repo
    turn = repo.append_user_turn(scope, content, client.app.state.chat.count(content))
    repo.finish_turn(scope, turn, "Logged.", 2, enqueue=False)
    return turn


def transcript(client, speaker, date, text, *, scope=SCOPE):
    return record(client, f"[Recorded session date: {date}; original speaker: {speaker}]\n{text}", scope=scope)


def ask(client, profile, question):
    response = client.post("/api/v1/chat/stream", json={
        **SCOPE.model_dump(), "profile_id": profile, "message": question,
    })
    response.raise_for_status()
    done = [frame for frame in response.text.split("\n\n") if frame.startswith("event: done\n")]
    assert len(done) == 1, response.text
    return json.loads(done[0].split("\ndata: ", 1)[1])


def assert_budget(client, request):
    messages, tools, output = request
    counter = client.app.state.chat.count
    schema_tokens = counter(json_text(tools)) if tools else 0
    assert counter.messages(messages) + schema_tokens + output <= client.app.state.config.max_tokens


@pytest.mark.parametrize("profile", PROFILES)
def test_advice_uses_available_evidence_but_a_request_to_recall_old_advice_is_factual(session, profile):
    client, probe = session
    if profile == "project_collab":
        preference = "我偏好上午开短会，团队每周五有空。"
        advice = "你对安排小组的复盘会有什么建议？"
        history = "我之前对小组的复盘会提了什么建议？"
        marker = ADVICE_ZH
    else:
        preference = "We prefer short morning meetings and the workshop team is available on Friday."
        advice = "What advice would you give me for organizing a workshop follow-up?"
        history = "What advice did I give the team after our earlier workshop?"
        marker = ADVICE_EN
    record(client, preference)
    result = ask(client, profile, advice)
    [request] = probe.requests
    messages, _, _ = request
    assert marker in messages[0]["content"]
    assert any(preference in message.get("content", "") for message in messages[1:])
    assert result["telemetry"]["usage"]["provider_calls"] == 1
    assert_budget(client, request)
    if profile == CUSTOM:
        assert CUSTOM_INSTRUCTIONS in messages[0]["content"]

    ask(client, profile, history)
    assert marker not in probe.requests[-1][0][0]["content"]


@pytest.mark.parametrize("profile", PROFILES)
def test_factual_query_preserves_original_system_prompt_and_tools(session, profile):
    client, probe = session
    question = "What is the workshop reference code?"
    result = ask(client, profile, question)
    [(messages, tools, _)] = probe.requests
    instructions = client.app.state.profiles.resolve(profile).instructions
    expected = READ_SYSTEM_EN + ("\n" + instructions if instructions else "")
    assert messages == [
        {"role": "system", "content": expected},
        {"role": "user", "content": question, "name": result["user_turn"]["turn_id"]},
    ]
    assert tools == READ_TOOLS_EN


@pytest.mark.parametrize("profile", PROFILES)
def test_event_order_is_based_on_visible_occurrences_across_profiles(session, profile):
    client, probe = session
    other_task = SCOPE.model_copy(update={"task_id": "another-task"})
    if profile in {"campus_service", "project_collab"}:
        speaker, question, heading = "林然", "林然最近提交了什么？", EVENTS_ZH
        newest = "我上周提交了阶段总结。"
        old = "我在2025年8月20日提交了任务清单。"
        exclusions = [
            ("林然", "我没有在2025年10月11日提交报销材料。"),
            ("林然", "我计划在2025年10月12日提交统计表。"),
            ("林然", "周平在2025年10月12日提交了值班表。"),
            ("周平", "我在2025年10月12日提交了教务申请。"),
        ]
        foreign = "我在2025年10月13日提交了外部项目的保密资料。"
    else:
        speaker, question, heading = "Mia", "What did Mia publish most recently?", EVENTS_EN
        newest = "I published the incident review last week."
        old = "I published the workshop notes on August 20, 2025."
        exclusions = [
            ("Mia", "I did not publish the staffing document on October 11, 2025."),
            ("Mia", "I plan to publish the audit checklist on October 12, 2025."),
            ("Mia", "Tariq published the safety plan on October 12, 2025."),
            ("Tariq", "I published the maintenance schedule on October 12, 2025."),
        ]
        foreign = "I published the confidential client report on October 13, 2025."

    # Put the chronologically old event in the most recent database row in half the Profiles.
    if profile in {"general", "campus_service"}:
        latest_turn = transcript(client, speaker, "2025-10-08", newest)
        old_turn = transcript(client, speaker, "2025-08-20", old)
    else:
        old_turn = transcript(client, speaker, "2025-08-20", old)
        latest_turn = transcript(client, speaker, "2025-10-08", newest)
    excluded = [transcript(client, narrator, "2025-10-13", statement) for narrator, statement in exclusions]
    forbidden = transcript(client, speaker, "2025-10-13", foreign, scope=other_task)

    result = ask(client, profile, question)
    [request] = probe.requests
    messages, _, _ = request
    guide = messages[0]["content"].split(heading, 1)[1]
    assert guide.index(latest_turn.turn_id) < guide.index(old_turn.turn_id)
    assert "2025-09-29" in guide and "2025-10-05" in guide
    assert "2025-08-20" in guide
    assert all(turn.turn_id not in guide for turn in excluded)
    assert forbidden.turn_id not in json_text(messages)
    assert result["telemetry"]["usage"]["provider_calls"] == 1
    assert_budget(client, request)


def test_advice_preserves_profile_prerequisite_questions(session):
    client, probe = session
    result = ask(client, "campus_service", "请给我建议，差旅报销怎么办理，需要什么材料？")
    [(messages, _, _)] = probe.requests
    system_prompt = messages[0]["content"]
    assert "前置条件缺口" in system_prompt
    assert "建议主动追问" in system_prompt
    assert result["telemetry"]["clarification"]["triggered"]
    missing = {slot for item in result["telemetry"]["clarification"]["items"]
               if item["kind"] == "missing_prerequisite" for slot in item["slot_keys"]}
    assert {"applicant_identity", "campus"} <= missing


def test_event_dates_that_overlap_keep_both_candidates_uncertain(session):
    client, probe = session
    month = transcript(client, "Mia", "2025-10-31", "I published the workshop handbook in October 2025.")
    day = transcript(client, "Mia", "2025-10-06", "I published the safety checklist on October 3, 2025.")
    ask(client, CUSTOM, "What did Mia publish most recently?")
    [request] = probe.requests
    guide = request[0][0]["content"].split(EVENTS_EN, 1)[1]
    assert month.turn_id in guide and day.turn_id in guide
    assert '"date_uncertain":true' in guide
    assert_budget(client, request)


def test_as_of_event_order_uses_only_then_visible_sources(session, monkeypatch):
    client, probe = session
    timestamp = sqlite_store._timestamp
    clock = [datetime(2025, 10, 1, tzinfo=UTC)]
    monkeypatch.setattr(sqlite_store, "_timestamp", lambda value=None: timestamp(value or clock[0]))
    first = transcript(client, "Mia", "2025-10-01", "I published the workshop notes on September 26, 2025.")
    clock[0] = datetime(2025, 10, 8, tzinfo=UTC)
    latest = transcript(client, "Mia", "2025-10-08", "I published the operating guide on October 7, 2025.")
    clock[0] = datetime(2025, 10, 20, tzinfo=UTC)
    future = transcript(client, "Mia", "2025-10-20", "I published the staffing review on October 17, 2025.")
    result = ask(client, "general", "As of 2025-10-10, what did Mia publish most recently?")
    [request] = probe.requests
    guide = request[0][0]["content"].split(EVENTS_EN, 1)[1]
    assert guide.index(latest.turn_id) < guide.index(first.turn_id)
    assert "2025-10-07" in guide and "2025-09-26" in guide
    assert future.turn_id not in json_text(request[0])
    assert result["telemetry"]["query_mode"] == "as_of"


def test_first_in_object_description_does_not_compare_purchase_dates(session):
    client, probe = session
    transcript(client, "user", "2025-06-02", "I bought a running belt for my first marathon on June 2, 2025.")
    transcript(client, "user", "2025-06-08", "I bought trail shoes on June 8, 2025.")
    ask(client, "general", "What did I buy for my first marathon?")
    [(messages, _, _)] = probe.requests
    assert messages[0]["content"] == READ_SYSTEM_EN
    assert any("running belt" in message.get("content", "") for message in messages[1:])


@pytest.mark.parametrize(("speaker", "question", "heading", "older", "latest", "challengers", "exclude_undated"), [
    (
        "Mia", "What did Mia publish most recently?", EVENTS_EN,
        "I published the venue notices on October 3, 2025.",
        "I published the review agenda on October 10, 2025.",
        [
            "I published a new handbook without a date, and my team published the old checklist on October 17, 2025.",
            "I published the faculty guide, and my team published a draft schedule on October 16, 2025.",
        ],
        False,
    ),
    (
        "林然", "林然最近提交了什么？", EVENTS_ZH,
        "2025年10月3日，我提交了报名材料。",
        "我在2025年10月10日提交了阶段总结。",
        ["我提交的表格要到2025年10月18日才发布。"],
        False,
    ),
    (
        "Mia", "What did Mia paint most recently?", EVENTS_EN,
        "I painted the garden fence on October 3, 2025.",
        "I painted the workshop mural on October 10, 2025.",
        [
            "I painted nothing on October 17, 2025.",
            "This is not a painting I did on October 18, 2025.",
        ],
        True,
    ),
], ids=["clause_actor", "different_event_date", "negation"])
def test_event_dates_must_describe_the_claimed_occurrence(
    session, speaker, question, heading, older, latest, challengers, exclude_undated,
):
    client, probe = session
    first_turn = transcript(client, speaker, "2025-10-03", older)
    latest_turn = transcript(client, speaker, "2025-10-10", latest)
    challenging_ids = {
        transcript(client, speaker, "2025-10-20", statement).turn_id for statement in challengers
    }
    ask(client, CUSTOM, question)
    [request] = probe.requests
    guide = request[0][0]["content"].split(heading, 1)[1]
    evidence = json.loads(guide.strip().splitlines()[-1])
    assert {row["turn_id"]: row["event_date"] for row in evidence["records"]} == {
        first_turn.turn_id: "2025-10-03",
        latest_turn.turn_id: "2025-10-10",
    }
    assert [row["turn_id"] for row in evidence["records"] if row["preferred"]] == [latest_turn.turn_id]
    if exclude_undated:
        assert challenging_ids.isdisjoint(evidence["undated_source_turn_ids"])


def test_tool_final_read_keeps_grounded_advice_guidance_and_budget(session):
    client, probe = session
    record(client, "The workshop room is available during the morning.")
    probe.search_once = True
    result = ask(client, CUSTOM, "Can you recommend an agenda for my workshop?")
    first, second = probe.requests
    assert ADVICE_EN in first[0][0]["content"]
    assert ADVICE_EN in second[0][0]["content"]
    assert "Tool lookup is complete." in second[0][0]["content"]
    assert second[1] == []
    assert result["telemetry"]["usage"]["provider_calls"] == 2
    for request in (first, second):
        assert_budget(client, request)
