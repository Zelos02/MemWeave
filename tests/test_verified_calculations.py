import json
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.llm import LLMDelta, ToolCall
from memweave.schemas import Scope
from memweave.storage import sqlite_store

from test_stream import settings_for


SCOPE = Scope(user_id="reader", project_id="project", task_id="task", session_id="chat")
TOOL_NAME = "submit_calculation"


class CalculationLLM:
    def __init__(self):
        self.requests = []
        self.plan = None
        self.draft = "I estimate the answer is 999."

    async def stream(self, messages, *, tools, max_tokens):
        self.requests.append((messages, tools, max_tokens))
        assert len(self.requests) == 1, "A calculation must not request another model completion"
        yield LLMDelta(text=self.draft)
        if self.plan is not None:
            yield LLMDelta(tool_call=ToolCall("calculation", TOOL_NAME, self.plan))


@pytest.fixture
def api_and_llm(tmp_path):
    llm = CalculationLLM()
    settings = settings_for(tmp_path, max_tokens=8192, readonly_max_tool_rounds=1)
    with TestClient(create_app(settings, llm=llm, start_worker=False)) as client:
        yield client, llm


def seed_turn(client, content, *, scope=SCOPE):
    repo = client.app.state.memory.repo
    turn = repo.append_user_turn(scope, content, client.app.state.chat.count(content))
    repo.finish_turn(scope, turn, "Recorded.", 2, enqueue=False)
    return turn


def operand(turn, literal, role, *, event_key=None):
    row = {"turn_id": turn.turn_id, "quote": turn.content, "literal": literal, "role": role}
    if event_key is not None:
        row["event_key"] = event_key
    return row


def ask(client, message, *, profile="general"):
    with client.stream("POST", "/api/v1/chat/stream", json={
        **SCOPE.model_dump(), "message": message, "profile_id": profile,
    }) as response:
        assert response.status_code == 200
        frames = response.read().decode().strip().split("\n\n")
    events = []
    for frame in frames:
        event, data = frame.split("\n", 1)
        events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert events[-1][0] == "done", events
    return events[-1][1], events


def assert_terminal(reply, events, llm):
    assert len(llm.requests) == 1
    assert [schema["function"]["name"] for schema in llm.requests[0][1]] == [TOOL_NAME]
    assert reply["telemetry"]["usage"]["provider_calls"] == 1
    streamed = "".join(event["text"] for kind, event in events if kind == "delta")
    assert streamed == reply["assistant_turn"]["content"]
    assert llm.draft not in streamed


@pytest.mark.parametrize("profile", ["general", "academic"])
def test_window_count_verifies_deduplicates_and_filters_events(api_and_llm, monkeypatch, profile):
    client, llm = api_and_llm
    timestamp = sqlite_store._timestamp
    anchor = datetime(2025, 3, 8, tzinfo=UTC)
    monkeypatch.setattr(sqlite_store, "_timestamp", lambda value=None: timestamp(value or anchor))
    boundary = seed_turn(client, "I attended the Hill Summit hike on 2025-02-08.")
    recent = seed_turn(client, 'I attended the "Blue Trail" hike on 2025-03-03.')
    duplicate = seed_turn(client, "My hiking log records a hike at Blue Trail on 2025-03-03.")
    older = seed_turn(client, "I attended the Lake Loop hike on 2025-02-07.")
    llm.plan = {"operation": "count", "operands": [
        operand(boundary, "2025-02-08", "entry", event_key="Hill Summit hike"),
        operand(recent, "2025-03-03", "entry", event_key="Blue Trail hike"),
        operand(duplicate, "2025-03-03", "entry", event_key="hike at Blue Trail"),
        operand(older, "2025-02-07", "entry", event_key="Lake Loop hike"),
    ]}

    reply, events = ask(client, "How many distinct hikes did I attend in the past month?", profile=profile)
    assert_terminal(reply, events, llm)
    assistant = reply["assistant_turn"]
    assert "2 distinct records" in assistant["content"]
    assert "may be incomplete" in assistant["content"]
    assert set(assistant["source_turn_ids"]) == {boundary.turn_id, recent.turn_id}
    assert assistant["source_turn_ids"] == reply["telemetry"]["source_turn_ids"]
    assert reply["telemetry"]["calculation"] == {"operation": "count", "status": "bounded_count"}


def test_elapsed_dates_use_original_turns_across_sessions(api_and_llm):
    client, llm = api_and_llm
    archive = SCOPE.model_copy(update={"session_id": "repair-planning"})
    start = seed_turn(client, "维修在 2025-06-03 开始。", scope=archive)
    end = seed_turn(client, "维修在 2025-06-07 完成。")
    llm.plan = {"operation": "elapsed", "operands": [
        operand(start, "2025-06-03", "start"), operand(end, "2025-06-07", "end"),
    ]}

    reply, events = ask(client, "维修从开始到完成一共过了几天？", profile="project_collab")
    assert_terminal(reply, events, llm)
    assistant = reply["assistant_turn"]
    assert re.search(r"4\s*天", assistant["content"])
    assert set(assistant["source_turn_ids"]) == {start.turn_id, end.turn_id}
    assert assistant["source_turn_ids"] == reply["telemetry"]["source_turn_ids"]
    assert reply["telemetry"]["calculation"] == {"operation": "elapsed", "status": "verified"}
    saved = client.get("/api/v1/turns", params=SCOPE.model_dump()).json()["turns"][-1]
    assert saved["source_turn_ids"] == assistant["source_turn_ids"]


def test_elapsed_dates_resolve_ordinal_days_with_the_recorded_year(api_and_llm):
    client, llm = api_and_llm
    start = seed_turn(client, "[Recorded session date: 2025/04/18 (Fri) 14:00; original speaker: user]\n"
                             "I sent the application on the 8th of April.")
    end = seed_turn(client, "[Recorded session date: 2025/04/18 (Fri) 15:00; original speaker: user]\n"
                           "I received the decision on the 15th of April.")
    llm.plan = {"operation": "elapsed", "operands": [
        operand(start, "8th of April", "start"), operand(end, "15th of April", "end"),
    ]}

    reply, events = ask(client, "How many days passed between sending the application and receiving the decision?")
    assert_terminal(reply, events, llm)
    assert "7 days" in reply["assistant_turn"]["content"]
    assert reply["telemetry"]["calculation"]["status"] == "verified"


@pytest.mark.parametrize(("statement", "event_key", "verified"), [
    ("I received the decision today.", "received the decision", True),
    ("I received the decision last weekend.", "received the decision", False),
    ("I received the decision last weekend. I took a walk today.", None, False),
    ("I received the decision last weekend and went for a walk today.", "received the decision", False),
    ("I did not receive the decision today.", "receive the decision", False),
    ("I will receive the decision today.", "receive the decision", False),
])
def test_recorded_date_is_an_event_operand_only_with_a_same_day_assertion(api_and_llm, statement, event_key, verified):
    client, llm = api_and_llm
    start = seed_turn(client, "[Recorded session date: 2025/04/08 (Tue) 14:00; original speaker: user]\n"
                             "I sent the application today.")
    end = seed_turn(client, "[Recorded session date: 2025/04/15 (Tue) 15:00; original speaker: user]\n" + statement)
    llm.plan = {"operation": "elapsed", "operands": [
        {**operand(start, "2025/04/08", "start"), "event_key": "sent the application"},
        {**operand(end, "2025/04/15", "end"), "event_key": event_key},
    ]}

    reply, events = ask(client, "How many days passed between sending the application and receiving the decision?")
    assert_terminal(reply, events, llm)
    if verified:
        assert "7 days" in reply["assistant_turn"]["content"]
        assert reply["telemetry"]["calculation"]["status"] == "verified"
    else:
        assert "7 days" not in reply["assistant_turn"]["content"]
        assert reply["telemetry"]["calculation"]["status"] == "insufficient"


@pytest.mark.parametrize("time_suffix", [" 14:00", ""])
def test_body_quote_can_anchor_to_the_exact_recorded_datetime(api_and_llm, time_suffix):
    client, llm = api_and_llm
    start = seed_turn(client, "[Recorded session date: 2025/04/08 (Tue) 14:00; original speaker: user]\n"
                             "I signed the lease today.")
    end = seed_turn(client, "[Recorded session date: 2025/04/15 (Tue) 15:00; original speaker: user]\n"
                           "I picked up the keys today.")
    llm.plan = {"operation": "elapsed", "operands": [
        {**operand(start, "2025/04/08 (Tue)" + time_suffix, "start"), "quote": "I signed the lease today."},
        {**operand(end, "2025/04/15 (Tue) 15:00", "end"), "quote": "I picked up the keys today."},
    ]}

    reply, events = ask(client, "How many days passed between signing the lease and picking up the keys?")
    assert_terminal(reply, events, llm)
    assert "7 days" in reply["assistant_turn"]["content"]
    assert reply["telemetry"]["calculation"]["status"] == "verified"


@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_amount_sum_verifies_exact_decimals_and_rejects_mixed_currencies(api_and_llm, currency):
    client, llm = api_and_llm
    venue = seed_turn(client, "The venue fee was 12.45 USD.")
    printing = seed_turn(client, f"The printing fee was 7.56 {currency}.")
    llm.plan = {"operation": "sum", "operands": [
        operand(venue, "12.45 USD", "entry"), operand(printing, f"7.56 {currency}", "entry"),
    ]}

    reply, events = ask(client, "Calculate the total of the venue fee and the printing fee.", profile="campus_service")
    assert_terminal(reply, events, llm)
    assistant = reply["assistant_turn"]
    assert set(assistant["source_turn_ids"]) == {venue.turn_id, printing.turn_id}
    expected = "verified" if currency == "USD" else "unit_mismatch"
    assert reply["telemetry"]["calculation"] == {"operation": "sum", "status": expected}
    if currency == "USD":
        assert "20.01 USD" in assistant["content"]
    else:
        assert "different or unspecified units" in assistant["content"]
        assert "20.01" not in assistant["content"]


@pytest.mark.parametrize("failure", ["foreign_turn", "wrong_quote", "wrong_literal", "no_plan"])
def test_unverified_calculation_ends_without_using_a_model_guess(api_and_llm, failure):
    client, llm = api_and_llm
    visible = seed_turn(client, "I started the repair on 2025-06-03.")
    end = seed_turn(client, "I completed the repair on 2025-06-07.")
    foreign_scope = SCOPE.model_copy(update={"task_id": "another-task"})
    foreign = seed_turn(client, "I started the repair on 2025-06-01. Foreign marker.", scope=foreign_scope)
    first = operand(visible, "2025-06-03", "start")
    if failure == "foreign_turn":
        first = operand(foreign, "2025-06-01", "start")
    elif failure == "wrong_quote":
        first["quote"] = "I definitely started the repair on 2025-06-03."
    elif failure == "wrong_literal":
        first["literal"] = "2025-06-02"
    if failure != "no_plan":
        llm.plan = {"operation": "elapsed", "operands": [first, operand(end, "2025-06-07", "end")]}

    reply, events = ask(client, "How many days passed between starting the repair and completing the repair?")
    assert_terminal(reply, events, llm)
    assistant = reply["assistant_turn"]
    assert "insufficient" in assistant["content"].lower()
    assert "Foreign marker" not in json.dumps(events)
    assert foreign.turn_id not in json.dumps(events)
    assert set(assistant.get("source_turn_ids", [])) <= {end.turn_id}
    assert reply["telemetry"]["calculation"] == {"operation": "elapsed", "status": "insufficient"}


@pytest.mark.parametrize(("source", "question", "answer"), [
    ("My new Samsung TV is 55 inches wide.", "What size is my new Samsung TV?", "Your Samsung TV is 55 inches wide."),
    ("The venue fee was 12.45 USD.", "Save the venue fee and calculate the total of the venue and printing fees.",
     "I can help with the venue fee and printing fees."),
    ("The volunteer fair happened before the alumni lecture.",
     "Which event happened first, the volunteer fair or the alumni lecture?", "The volunteer fair happened first."),
])
def test_non_calculation_request_keeps_existing_model_request(api_and_llm, source, question, answer):
    client, llm = api_and_llm
    seed_turn(client, source)
    llm.draft = answer

    reply, events = ask(client, question)
    assert reply["assistant_turn"]["content"] == answer
    assert [value["text"] for kind, value in events if kind == "delta"] == [answer]
    assert reply["telemetry"]["usage"]["provider_calls"] == len(llm.requests) == 1
    assert "calculation" not in reply["telemetry"]
    messages, tools, _ = llm.requests[0]
    assert TOOL_NAME not in json.dumps(messages)
    assert {schema["function"]["name"] for schema in tools} == {
        "get_task_history", "get_source_turns", "get_source_turn", "search_turns",
    }
