import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.core.budget import Assembler, TokenCounter
from memweave.core.calculation import _date_from_literal
from memweave.llm import LLMDelta, ToolCall

from test_stream import settings_for
from test_v3_prompt import turn
from test_verified_calculations import SCOPE, ask, operand, seed_turn


@pytest.mark.parametrize(("query", "fact"), [
    ("Which company employs over 40,000 people in the rug-manufacturing industry?",
     "Jaipur Rugs is a private company that employs over 40,000 people in the rug-manufacturing industry."),
    ("When did the parcel arrive?", "The parcel arrived on January 18, 2024."),
    ("What was the revised venue fee?", "The venue fee changed from 120 USD to 98 USD on June 3."),
    ("Where did Erin go after the meeting?", "Erin went to the North Harbor cafe after the meeting."),
    ("出差住宿预算是多少？", "成都出差住宿预算从每晚500元调整到每晚650元。"),
    ("我喜欢什么饮料？", "我喜欢不加糖的热咖啡，只在上午喝。"),
])
def test_clipped_fact_keeps_subject_value_and_provenance(query, fact):
    count = TokenCounter(calibrated=True)
    assembler = Assembler(count, 8192, 512)
    header = "[Recorded session date: 2024/01/20 (Sat) 08:00; original speaker: Riley]\n"
    padding = "Background details and other topics. " * 30
    source = turn(str(uuid4()), 1, header + padding + fact + "\n" + padding)
    message, ev, cost, truncated = assembler._archival_turn(source, 140, language="en", query=query)
    data = json.loads(message["content"].split("\n", 1)[1])
    assert truncated and cost == count.message(message) <= 140
    assert data["content"] == ev.content and fact in ev.content
    assert data["source_speaker"] == "Riley" and data["source_recorded_date"].startswith("2024/01/20")
    assert "created_at" not in data and message["content"].count(source.turn_id) == 1
    assert ev.turn_id == source.turn_id and ev.source_turn_seq == 1


@pytest.mark.parametrize(("literal", "expected"), [
    ("1/15", "2024-01-15"), ("20/1", "2024-01-20"), ("12/31", "2023-12-31"),
    ("2/29", "2024-02-29"), ("1/5", None), ("30/2", None), ("0/30", None), ("14/25", None),
])
def test_slash_dates_need_an_unambiguous_order_and_recorded_year(literal, expected):
    source = turn("d", 1, "[Recorded session date: 2024/01/20 (Sat) 08:00; original speaker: user]\nDate")
    actual = _date_from_literal(literal, source)
    assert (actual.isoformat() if actual else None) == expected
    assert _date_from_literal(literal, turn("other", 2, "No date header")) is None


class MissingOperandProbe:
    def __init__(self, failure):
        self.requests = []
        self.failure = failure

    async def stream(self, messages, *, tools, max_tokens):
        assert [t["function"]["name"] for t in tools] == ["submit_calculation"]
        self.requests.append(json.dumps(messages))
        assert len(self.requests) <= 2
        args = [operand(self.first, "1/15", "start")]
        if len(self.requests) == 2 and not self.failure:
            assert self.last.turn_id in self.requests[-1]
            args.append(operand(self.last, "1/20", "end"))
        yield LLMDelta(text="An unverified guess.")
        yield LLMDelta(tool_call=ToolCall("calc", "submit_calculation", {"operation": "elapsed", "operands": args}))


@pytest.mark.parametrize("failure", [True, False])
def test_missing_operand_requeries_once_and_only_uses_visible_user_turns(tmp_path, monkeypatch, failure):
    llm = MissingOperandProbe(failure)
    settings = settings_for(tmp_path, max_tokens=8192)
    with TestClient(create_app(settings, llm=llm, start_worker=False)) as client:
        archive = SCOPE.model_copy(update={"session_id": "archive"})
        header = "[Recorded session date: 2024/01/22 (Mon) 14:00; original speaker: user]\n"
        llm.first = seed_turn(client, header + "I ordered the parcel on 1/15.")
        llm.last = seed_turn(client, header + "The parcel arrived on 1/20.", scope=archive)
        seed_turn(client, "Parcel foreign marker.", scope=archive.model_copy(update={"task_id": "other"}))
        seed_turn(client, header.replace("speaker: user", "speaker: assistant") + "Parcel assistant marker.", scope=archive)
        memory = client.app.state.memory

        async def missing_archive(*args, **kwargs):
            return [], [], {}, {}

        monkeypatch.setattr(memory, "search_joint", missing_archive)
        reply, events = ask(client, "How many days passed between ordering the parcel and its arrival?")
    assert len(llm.requests) == 2 and llm.last.turn_id not in llm.requests[0]
    assert "marker" not in llm.requests[1]
    assert "unverified guess" not in str(events)
    info = reply["telemetry"]
    assert info["multihop_tool_calls"] == 1 and info["new_evidence_turn_ids"] == [llm.last.turn_id]
    assert info["added_tool_tokens"] > 0 and info["usage"]["provider_calls"] == 2
    assert info["calculation"]["status"] == ("insufficient" if failure else "verified")
    if not failure:
        assert "5 days" in reply["assistant_turn"]["content"]
        assert set(info["source_turn_ids"]) == {llm.first.turn_id, llm.last.turn_id}


@pytest.mark.parametrize("first_submission", ["empty", "one"])
@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_amount_followup_checks_units_and_binds_both_quotes(tmp_path, monkeypatch, first_submission, currency):
    class AmountProbe:
        requests = 0

        async def stream(self, messages, *, tools, max_tokens):
            self.requests += 1
            assert self.requests <= 2
            values = []
            if first_submission == "one" or self.requests == 2:
                values.append(operand(venue, "12.45 USD", "entry"))
            if self.requests == 2:
                assert printing.turn_id in json.dumps(messages)
                values.append(operand(printing, f"7.56 {currency}", "entry"))
            yield LLMDelta(tool_call=ToolCall("calc", "submit_calculation", {"operation": "sum", "operands": values}))

    async def missing_archive(*args, **kwargs):
        return [], [], {}, {}

    llm = AmountProbe()
    with TestClient(create_app(settings_for(tmp_path, max_tokens=8192), llm=llm, start_worker=False)) as client:
        monkeypatch.setattr(client.app.state.memory, "search_joint", missing_archive)
        venue = seed_turn(client, "The venue fee was 12.45 USD.")
        printing = seed_turn(client, f"The printing fee was 7.56 {currency}.",
                             scope=SCOPE.model_copy(update={"session_id": "archive"}))
        reply, _ = ask(client, "Calculate the total of the venue fee and the printing fee.")
    info = reply["telemetry"]
    assert llm.requests == 2
    assert info["new_evidence_turn_ids"] == [printing.turn_id]
    assert set(info["source_turn_ids"]) == {venue.turn_id, printing.turn_id}
    assert info["calculation"]["status"] == ("verified" if currency == "USD" else "unit_mismatch")
    assert ("20.01" in reply["assistant_turn"]["content"]) == (currency == "USD")
