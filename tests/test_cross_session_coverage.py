"""Offline verification of cross-session answer coverage through the shared chat endpoint."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from memweave.agent.chat import READ_TOOLS_EN
from memweave.api.app import create_app
from memweave.core.budget import READ_SYSTEM_EN
from memweave.llm import LLMDelta, ToolCall
from memweave.schemas import DossierPoint, EntityDossierSummary, MemoryWrite
from memweave.storage import sqlite_store

from test_answer_evidence import CUSTOM, SCOPE, assert_budget, transcript
from test_stream import settings_for


HEADING = "Cross-session evidence coverage"
HEADING_ZH = "跨会话作答覆盖"


class DraftProbe:
    def __init__(self):
        self.requests = []
        self.draft = "Understood."
        self.search_once = False

    async def stream(self, messages, *, tools, max_tokens):
        self.requests.append((deepcopy(messages), deepcopy(tools), max_tokens))
        if self.search_once:
            self.search_once = False
            yield LLMDelta(text="Tentative model draft.")
            yield LLMDelta(tool_call=ToolCall("lookup", "search_turns", {"query": "submitted", "limit": 2}))
            return
        yield LLMDelta(text=self.draft)


@pytest.fixture
def chat(tmp_path):
    path = tmp_path / "workshop.json"
    path.write_text(json.dumps({"id": CUSTOM, "label": "Workshop support", "instructions": "Be concise."}),
                    encoding="utf-8")
    probe = DraftProbe()
    settings = settings_for(tmp_path, max_tokens=8192, output_tokens=256, profile_path=path)
    with TestClient(create_app(settings, llm=probe, start_worker=False)) as client:
        yield client, probe


def ask(client, profile, query):
    result = client.post("/api/v1/chat/stream", json={
        **SCOPE.model_dump(), "profile_id": profile, "message": query,
    })
    result.raise_for_status()
    frames = []
    for frame in result.text.strip().split("\n\n"):
        event, data = frame.split("\n", 1)
        frames.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert frames[-1][0] == "done", frames
    done = frames[-1][1]
    emitted = "".join(data["text"] for kind, data in frames if kind == "delta")
    assert emitted == done["assistant_turn"]["content"]
    return done


def archive(client, speaker, content, session, *, when="2025-03-05", task=None):
    scope = SCOPE.model_copy(update={"session_id": session, **({"task_id": task} if task else {})})
    return transcript(client, speaker, when, content, scope=scope)


def guide(request, title=HEADING):
    system = request[0][0]["content"]
    assert title in system
    return json.loads(system.split(title, 1)[1].strip().splitlines()[-1])


@pytest.mark.parametrize(("profile", "heading", "speaker", "query", "values", "positives", "wrong", "negated"), [
    ("general", HEADING, "Nadia", "What states has Nadia vacationed in?", ("Vermont", "Maine"),
     ("I took a family road trip to Vermont.", "I have a picture from my vacation in Maine."),
     "I vacationed in California.", "I did not vacation in Colorado."),
    ("campus_service", HEADING_ZH, "林安", "林安提交了哪些材料？", ("报名表", "成绩单"),
     ("我提交了报名表。", "我提交了成绩单。"), "我提交了推荐信。", "我没有提交证书。"),
    ("project_collab", HEADING_ZH, "何雨", "何雨交付了哪些文档？", ("接口说明", "测试报告"),
     ("我交付了接口说明。", "我交付了测试报告。"), "我交付了需求说明。", "我计划交付验收报告。"),
    (CUSTOM, HEADING, "Nora", "Which documents has Nora submitted?", ("attendance form", "room checklist"),
     ("I submitted the attendance form.", "I submitted the room checklist."),
     "I submitted the coaching survey.", "I plan to submit the final schedule."),
])
def test_coverage_repairs_partial_draft_across_profiles(
    chat, profile, heading, speaker, query, values, positives, wrong, negated,
):
    client, probe = chat
    first = archive(client, speaker, positives[0], "first-work-session")
    second = archive(client, speaker, positives[1], "second-work-session")
    wrong_actor = archive(client, "周斌" if heading == HEADING_ZH else "Theo", wrong, "other-speaker")
    wrong_stance = archive(client, speaker, negated, "other-statement")
    probe.draft = json.dumps({"items": [values[0]]}, ensure_ascii=False)

    result = ask(client, profile, query)
    [request] = probe.requests
    evidence = json.dumps(guide(request, heading), ensure_ascii=False).casefold()
    for value, turn in zip(values, (first, second), strict=True):
        assert value.casefold() in evidence
        assert turn.turn_id in evidence
        assert value.casefold() in result["assistant_turn"]["content"].casefold()
    assert wrong_actor.turn_id not in evidence
    assert wrong_stance.turn_id not in evidence
    assert '"items"' not in result["assistant_turn"]["content"]
    assert result["telemetry"]["usage"]["provider_calls"] == 1
    assert_budget(client, request)


def test_incomplete_dossier_and_wrong_relation_cannot_limit_original_evidence(chat):
    client, probe = chat
    first = archive(client, "Nadia", "I went on vacation in Maine.", "spring")
    second = archive(client, "Nadia", "I took a family road trip to Vermont.", "summer")
    foreign = archive(client, "Nadia", "I vacationed in Montana.", "foreign", task="other-task")
    unrelated = archive(client, "Nadia", "I live in Oregon and vacationed in Spain.", "unrelated")
    repo = client.app.state.memory.repo
    scope = SCOPE.model_copy(update={"session_id": first.session_id})
    memory = repo.write_memory(scope, MemoryWrite(
        expected_version=0, source_turn_id=first.turn_id, source_turn_seq=first.turn_seq,
        slot_key="travel_record", content="Nadia vacationed in Maine.", value="Maine",
        visibility="task", memory_type="fact",
    )).memory
    assert memory is not None
    summary = EntityDossierSummary(profile_points=[DossierPoint(
        text="Nadia vacationed in Maine.", memory_ids=[memory.memory_id], source_turn_ids=[first.turn_id],
    )])
    repo.upsert_entity_dossier(SCOPE, "nadia", "Nadia", summary, [memory.memory_id], [first.turn_id])
    probe.draft = '{"items":["Maine","Oregon"]}'

    result = ask(client, "general", "What states has Nadia vacationed in?")
    [request] = probe.requests
    dossiers = [m["content"] for m in request[0] if m["content"].startswith("Entity dossier")]
    assert len(dossiers) == 1 and "Maine" in dossiers[0] and "Vermont" not in dossiers[0]
    evidence = json.dumps(guide(request), ensure_ascii=False)
    assert first.turn_id in evidence and second.turn_id in evidence
    assert foreign.turn_id not in json.dumps(request[0]) and unrelated.turn_id not in evidence
    response = result["assistant_turn"]["content"]
    assert "Maine" in response and "Vermont" in response
    assert "Oregon" not in response and "Spain" not in response and "Montana" not in response


def test_verified_items_are_deduplicated_and_evidence_order_does_not_change_coverage(chat, monkeypatch):
    client, probe = chat
    first = archive(client, "Nora", "I submitted the attendance form.", "attendance")
    second = archive(client, "Nora", "I submitted the room checklist.", "equipment")
    repeated = archive(client, "Nora", 'I submitted the "Attendance Form".', "review")
    probe.draft = '{"items":["room checklist","attendance form"]}'

    result = ask(client, CUSTOM, "Which documents has Nora submitted?")
    [request] = probe.requests
    heading = guide(request)
    assert len(heading["evidence"]) == 2
    evidence = json.dumps(heading)
    assert second.turn_id in evidence
    assert first.turn_id in evidence or repeated.turn_id in evidence
    response = result["assistant_turn"]["content"].casefold()
    assert response.count("attendance form") == response.count("room checklist") == 1
    assert response.index("room checklist") < response.index("attendance form")
    assert result["telemetry"]["usage"]["provider_calls"] == 1
    assert_budget(client, request)

    search = client.app.state.memory.search_joint

    async def reverse_admission(*args, **kwargs):
        candidates, ranked, sources, pairs = await search(*args, **kwargs)
        return candidates, list(reversed(ranked)), sources, pairs

    monkeypatch.setattr(client.app.state.memory, "search_joint", reverse_admission)
    probe.requests.clear()
    repeated_result = ask(client, CUSTOM, "Which documents has Nora submitted?")
    [reordered_request] = probe.requests
    assert guide(reordered_request)["evidence"] == heading["evidence"]
    assert repeated_result["assistant_turn"]["content"] == result["assistant_turn"]["content"]


def test_snapshot_covers_only_originals_visible_at_cutoff(chat, monkeypatch):
    client, probe = chat
    timestamp = sqlite_store._timestamp
    now = [datetime(2025, 9, 30, tzinfo=UTC)]
    monkeypatch.setattr(sqlite_store, "_timestamp", lambda value=None: timestamp(value or now[0]))
    first = archive(client, "Nora", "I submitted the attendance form.", "attendance", when="2025-09-30")
    now[0] = datetime(2025, 10, 7, tzinfo=UTC)
    second = archive(client, "Nora", "I submitted the room checklist.", "equipment", when="2025-10-07")
    now[0] = datetime(2025, 10, 17, tzinfo=UTC)
    late = archive(client, "Nora", "I submitted the final schedule.", "late", when="2025-10-17")
    probe.draft = '{"items":["attendance form","room checklist","final schedule"]}'

    result = ask(client, "general", "As of 2025-10-10, which documents has Nora submitted?")
    [request] = probe.requests
    evidence = json.dumps(guide(request))
    assert first.turn_id in evidence and second.turn_id in evidence
    assert late.turn_id not in json.dumps(request[0])
    assert "final schedule" not in result["assistant_turn"]["content"].casefold()
    assert result["telemetry"]["query_mode"] == "as_of"


def test_coverage_distinguishes_same_action_with_wrong_artifact_and_other_actions(chat):
    client, probe = chat
    first = archive(client, "Nora", "I submitted the activity report.", "first")
    second = archive(client, "Nora", "I drafted the meeting checklist and I submitted the incident report.", "second")
    form = archive(client, "Nora", "I submitted the travel form.", "distractor")
    probe.draft = '{"items":["activity report","meeting checklist","travel form"]}'

    result = ask(client, "general", "Which reports did Nora submit?")
    [request] = probe.requests
    evidence = json.dumps(guide(request)).casefold()
    assert first.turn_id in evidence and second.turn_id in evidence
    assert form.turn_id not in evidence and '"value": "meeting checklist"' not in evidence
    answer = result["assistant_turn"]["content"].casefold()
    assert "activity report" in answer and "incident report" in answer
    assert "meeting checklist" not in answer and "travel form" not in answer


@pytest.mark.parametrize(("confirmation_date", "include_staffing", "denied_first"), [
    ("2025-03-04", False, False),
    ("2025-03-07", True, False),
    ("2025-03-06", False, True),
], ids=["later-denial", "later-confirmation", "same-date-dispute"])
def test_explicit_denial_only_disputes_the_matching_item_at_its_source_date(
    chat, confirmation_date, include_staffing, denied_first,
):
    client, probe = chat
    archive(client, "Nora", "I submitted the activity report.", "first")
    archive(client, "Nora", "I submitted the incident report.", "second")
    statements = [
        ("staffing", "I submitted the staffing report.", confirmation_date),
        ("denial", "I did not submit the staffing report.", "2025-03-06"),
    ]
    if denied_first:
        statements.reverse()
    sources = {key: archive(client, "Nora", statement, key, when=when) for key, statement, when in statements}
    probe.draft = '{"items":["activity report","incident report","staffing report"]}'

    result = ask(client, "general", "Which reports did Nora submit?")
    [request] = probe.requests
    plan = guide(request)["evidence"]
    expected = {"activity report", "incident report"}
    if include_staffing:
        expected.add("staffing report")
    assert {row["value"].casefold() for row in plan} == expected
    plan_text = json.dumps(plan)
    assert sources["denial"].turn_id not in plan_text
    assert (sources["staffing"].turn_id in plan_text) == include_staffing
    assert ("staffing report" in result["assistant_turn"]["content"].casefold()) == include_staffing


def test_plural_query_with_only_one_source_session_follows_existing_path(chat):
    client, probe = chat
    archive(client, "Nora", "I submitted the attendance form.", "same-meeting")
    archive(client, "Nora", "I submitted the room checklist.", "same-meeting")
    result = ask(client, "general", "Which documents has Nora submitted?")
    [(messages, _, _)] = probe.requests
    assert HEADING not in messages[0]["content"]
    assert result["assistant_turn"]["content"] == probe.draft


def test_coverage_rechecks_after_one_search_round_and_keeps_draft_private(chat):
    client, probe = chat
    archive(client, "Nora", "I submitted the attendance form.", "first")
    archive(client, "Nora", "I submitted the room checklist.", "second")
    probe.search_once = True
    probe.draft = '{"items":["attendance form"]}'

    result = ask(client, CUSTOM, "Which documents has Nora submitted?")
    first, final = probe.requests
    assert guide(first)["evidence"] == guide(final)["evidence"]
    assert final[1] == [] and "Tool lookup is complete." in final[0][0]["content"]
    assert any(message["role"] == "tool" for message in final[0])
    assert "Tentative model draft." not in json.dumps(final[0])
    answer = result["assistant_turn"]["content"].casefold()
    assert "attendance form" in answer and "room checklist" in answer
    assert result["telemetry"]["usage"]["provider_calls"] == 2
    assert_budget(client, first)
    assert_budget(client, final)


def test_single_fact_query_preserves_original_model_request(chat):
    client, probe = chat
    query = "What is the workshop reference code?"
    result = ask(client, "general", query)
    [(messages, tools, _)] = probe.requests
    assert messages == [
        {"role": "system", "content": READ_SYSTEM_EN},
        {"role": "user", "content": query, "name": result["user_turn"]["turn_id"]},
    ]
    assert tools == READ_TOOLS_EN
    assert result["assistant_turn"]["content"] == probe.draft
