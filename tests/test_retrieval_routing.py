import asyncio
import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.core.budget import Assembler, TokenCounter
from memweave.core.router import route_query
from memweave.core.source import memory_rerank_text
from memweave.llm import LLMDelta, ToolCall
from memweave.schemas import Memory, Scope, SummaryData, SummaryEntry, TokenUsage, Turn
from memweave.storage import sqlite_store

from test_phase1 import SCOPE, call, chat, patch_state, record_memory
from test_stream import settings_for


@pytest.mark.parametrize("question, mode, boundary", [
    ("As of 2025-06-24, what was the budget?", "as_of", "2025-06-24T23:59:59.999999+00:00"),
    ("What was decided before 2025/06/24?", "as_of", "2025-06-23T23:59:59.999999+00:00"),
    ("What was decided by Jun. 24th, 2025?", "as_of", "2025-06-24T23:59:59.999999+00:00"),
    ("What was decided on 24 June 2025?", "as_of", "2025-06-24T23:59:59.999999+00:00"),
    ("截至 2025 年 6 月 24 日的预算是多少？", "as_of", "2025-06-24T23:59:59.999999+00:00"),
    ("在2025年6月24日时预算是多少？", "as_of", "2025-06-24T23:59:59.999999+00:00"),
    ("2025年6月24日之前预算是多少？", "as_of", "2025-06-23T23:59:59.999999+00:00"),
    ("What changed after the first trip?", "history", None),
    ("How many days between joining and leaving?", "history", None),
    ("When did Melanie go camping?", "history", None),
    ("What day did Melanie call?", "history", None),
    ("How many days passed before Melanie called?", "history", None),
    ("她是在哪一天去露营的？", "history", None),
    ("他们见面后过了几天？", "history", None),
    ("最初的预算和现在相差多少？", "history", None),
    ("什么时候去成都？", "current", None),
    ("What day is the meeting?", "current", None),
    ("When will Melanie go camping?", "current", None),
    ("下一趟航班是哪天出发？", "current", None),
    ("2025-06-24 去成都吗？", "current", None),
    ("What's the budget?\nQuestion date: 2025-06-24", "current", None),
    ("What was the budget as of 2025-02-30?", "current", None),
])
def test_route_query_requires_a_snapshot_cue_and_valid_date(question, mode, boundary):
    route = route_query(question)
    assert route.mode == mode
    assert route.as_of == (datetime.fromisoformat(boundary) if boundary else None)


class CaptureLLM:
    def __init__(self):
        self.requests = []

    async def stream(self, messages, *, tools, max_tokens):
        self.requests.append((messages, tools))
        if messages[-1]["content"] == "Find the meridian original." and messages[-1]["role"] == "user":
            yield LLMDelta(tool_call=ToolCall("search", "search_turns", {"query": "meridian", "limit": 2}))
        else:
            yield LLMDelta(text="Received.")


def archive_rows(messages, label):
    english = {
        "核心记忆": "Core memory", "归档记忆": "Archived memory", "归档原话": "Archived source turn",
        "会话摘要": "Session summary",
    }
    rows = []
    for message in messages:
        if message["role"] == "system":
            heading, separator, payload = message["content"].partition("\n")
            if separator and heading in (label, english.get(label)):
                rows.append(json.loads(payload))
    return rows


def test_raw_search_tool_is_task_scoped_and_returns_citable_source(tmp_path):
    llm = CaptureLLM()
    configured = settings_for(tmp_path)
    with TestClient(create_app(configured, llm=llm)) as client:
        seed = chat(client, "The meridian code is 572.")["user_turn"]
        forbidden = chat(client, "The meridian code is 963.", {**SCOPE, "task_id": "foreign"})["user_turn"]
        done = chat(client, "Find the meridian original.", {**SCOPE, "session_id": "resumed"})

    messages, tools = llm.requests[-1]
    assert "search_turns" in {tool["function"]["name"] for tool in llm.requests[-2][1]}
    assert tools == []
    sources = json.loads(messages[-1]["content"])["sources"]
    assert sources == [{key: seed[key] for key in ("turn_id", "turn_seq", "role", "content", "created_at")}]
    info = done["telemetry"]
    assert info["archived_tool_results"][0]["tool_name"] == "search_turns"
    assert any(row["turn_id"] == seed["turn_id"] and row["layer"] == "tool" for row in info["injected"])
    assert forbidden["turn_id"] not in {row["turn_id"] for row in info["injected"]}
    assert done["user_turn"]["turn_id"] not in {row["turn_id"] for row in info["injected"]}


def test_current_raw_fallback_filters_stale_sources_and_deduplicates_selected_layers(tmp_path):
    llm = CaptureLLM()
    resumed = {**SCOPE, "session_id": "resumed"}
    with TestClient(create_app(settings_for(tmp_path), llm=llm)) as client:
        stale = chat(client, "constellation budget 110")["user_turn"]
        patch_state(client, stale, 110, 0)
        latest = chat(client, "constellation budget 220")["user_turn"]
        patch_state(client, latest, 220, 1)
        raw = chat(client, "constellation contact Poppy")["user_turn"]
        nearby = chat(client, "constellation venue Spruce", resumed)["user_turn"]
        cross = chat(client, "constellation contact Willow", {**SCOPE, "user_id": "other"})["user_turn"]
        current = chat(client, "What's the constellation budget, contact and venue?", resumed)
        current_raw = archive_rows(llm.requests[-1][0], "归档原话")
        history = chat(client, "What was the original constellation budget?", resumed)
        historical_memory = archive_rows(llm.requests[-1][0], "归档记忆")

    assert [row["turn_id"] for row in current_raw] == [raw["turn_id"]]
    current_info = current["telemetry"]
    assert current_info["query_mode"] == "current"
    assert {row["turn_id"] for row in current_info["injected"] if row["layer"] == "L0"} == {latest["turn_id"]}
    assert {row["turn_id"] for row in current_info["injected"] if row["layer"] == "L1"} >= {nearby["turn_id"]}
    candidates = [row for row in current_info["candidates"] if row["kind"] == "turn"]
    assert [row["turn_id"] for row in candidates] == [raw["turn_id"]]
    assert candidates[0]["fts_rank"] and candidates[0]["injected"] is True
    assert {stale["turn_id"], cross["turn_id"]}.isdisjoint(row["turn_id"] for row in current_info["injected"])
    assert history["telemetry"]["query_mode"] == "history"
    old, = [row for row in historical_memory if row.get("source_turn_id") == stale["turn_id"]]
    assert old["status"] == "superseded" and old["valid_from"] < old["valid_to"]


def test_snapshot_hides_future_sources_and_core_values(tmp_path, monkeypatch):
    llm = CaptureLLM()
    clock = datetime(2025, 6, 24, 10, tzinfo=UTC)
    timestamp = sqlite_store._timestamp
    monkeypatch.setattr(sqlite_store, "_timestamp", lambda value=None: timestamp(value or clock))
    with TestClient(create_app(settings_for(tmp_path), llm=llm)) as client:
        first = chat(client, "meridian budget 150")["user_turn"]
        patch_state(client, first, 150, 0)
        clock = datetime(2025, 6, 25, 10, tzinfo=UTC)
        latest = chat(client, "meridian budget 250")["user_turn"]
        patch_state(client, latest, 250, 1)
        newer_raw = chat(client, "meridian changed to high alert")["user_turn"]
        scope = Scope.model_validate(SCOPE)
        client.app.state.memory.repo.write_session_summary(
            scope, before_version=0, through_turn_seq=newer_raw["turn_seq"], usage=TokenUsage(),
            content=SummaryData(confirmed_facts=[SummaryEntry(
                text="post-cutoff summary", source_turn_id=newer_raw["turn_id"], source_turn_seq=newer_raw["turn_seq"],
            )]),
        )
        snapshot = chat(client, "What was the meridian budget as of June 24, 2025?")
        agent = client.app.state.chat
        route = route_query("as of June 24, 2025")
        for name, args in (
            ("search_turns", {"query": "meridian"}),
            ("get_source_turns", {"turn_ids": [first["turn_id"], latest["turn_id"]]}),
            ("get_source_turn", {"turn_id": latest["turn_id"]}),
            ("get_task_history", {"include_sources": True, "include_preferences": True}),
        ):
            result, evidence = asyncio.run(agent._tool(
                scope, Turn.model_validate(snapshot["user_turn"]), ToolCall("check", name, args),
                agent.default_profile, {}, route,
            ))
            assert latest["turn_id"] not in json.dumps(result)
            assert all(item.turn_id not in {latest["turn_id"], newer_raw["turn_id"]} for item in evidence)
            if name == "get_source_turn":
                assert "error" in result
            else:
                assert [row["turn_id"] for row in result["sources"]] == [first["turn_id"]]
            if name == "get_task_history":
                assert [row["status"] for row in result["memories"]] == ["active"]

    messages, _ = llm.requests[-1]
    assert snapshot["telemetry"]["query_mode"] == "as_of"
    memory, = archive_rows(messages, "归档记忆")
    assert memory["source_turn_id"] == first["turn_id"]
    assert memory["status"] == "active" and memory.get("valid_to") is None
    assert not archive_rows(messages, "会话摘要") and "post-cutoff summary" not in json.dumps(messages)
    assert "150" in memory["content"] and not archive_rows(messages, "核心记忆")
    assert latest["content"] not in {message["content"] for message in messages}
    assert {latest["turn_id"], newer_raw["turn_id"]}.isdisjoint(
        row["turn_id"] for row in snapshot["telemetry"]["injected"]
    )


def test_current_raw_fallback_checks_old_session_memory_associations(tmp_path):
    llm = CaptureLLM()
    with TestClient(create_app(settings_for(tmp_path), llm=llm)) as client:
        stale = chat(client, "cadence code old")["user_turn"]
        record_memory(client, stale, stale["content"], visibility="session", slot_key="cadence_code", value="old")
        latest = chat(client, "cadence code new")["user_turn"]
        record_memory(client, latest, latest["content"], visibility="session", slot_key="cadence_code", value="new",
                      expected_version=1)
        done = chat(client, "What's the cadence code?", {**SCOPE, "session_id": "resumed"})

    raw = archive_rows(llm.requests[-1][0], "归档原话")
    assert [row["turn_id"] for row in raw] == [latest["turn_id"]]
    assert stale["turn_id"] not in {row["turn_id"] for row in done["telemetry"]["candidates"]}


def test_history_verbatim_request_includes_current_source_even_when_value_is_in_core(tmp_path):
    llm = CaptureLLM()
    utterances = ("最初预算是五千元。", "把预算改成三千五百元。", "最后改成两千元。")
    with TestClient(create_app(settings_for(tmp_path), llm=llm)) as client:
        turns = []
        for version, (utterance, value) in enumerate(zip(utterances, (5000, 3500, 2000), strict=True)):
            turn = chat(client, utterance)["user_turn"]
            patch_state(client, turn, value, version)
            turns.append(turn)
        done = chat(client, "目前预算和最初预算各是多少？请逐字引用这两次预算的用户原话，并标注各自的 turn_id。",
                    {**SCOPE, "session_id": "resumed"})

    first, _, latest = turns
    info = done["telemetry"]
    raw = archive_rows(llm.requests[-1][0], "归档原话")
    raw_by_id = {row["turn_id"]: row["content"] for row in raw}
    assert raw_by_id[first["turn_id"]] == first["content"]
    assert raw_by_id[latest["turn_id"]] == latest["content"]
    assert any(row["layer"] == "L0" and row["turn_id"] == latest["turn_id"] for row in info["injected"])
    assert {first["turn_id"], latest["turn_id"]} <= {
        row["turn_id"] for row in info["injected"] if row["kind"] == "turn" and row["layer"] == "L3"
    }


def test_archival_metadata_preserves_recorded_date_and_speaker_in_scope():
    time = datetime(2026, 12, 3, tzinfo=UTC)
    text = "[Recorded session date: 1:14 pm on 25 May, 2023; original speaker: Melanie]\nI went camping last Saturday."
    source = Turn(**SCOPE, tenant_id="default", turn_id="named", turn_seq=1, role="user", content=text,
                  token_count=len(text), created_at=time)
    plain = source.model_copy(update={"turn_id": "plain", "turn_seq": 2, "content": "Local note"})
    foreign = source.model_copy(update={"turn_id": "foreign", "turn_seq": 3, "task_id": "other"})
    user = source.model_copy(update={"turn_id": "query", "turn_seq": 4, "content": "When did Melanie go camping?"})

    def remembered(turn, content):
        return Memory(**{**SCOPE, "task_id": turn.task_id}, memory_id="memory-" + turn.turn_id,
                      visibility="user", memory_type="preference", slot_key=turn.turn_id, content=content,
                      version=1, status="active", valid_from=time, valid_to=None, superseded_by=None,
                      source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq, created_by="sleep_worker")

    memories = [remembered(source, "Melanie went camping last Saturday."),
                remembered(plain, "Another preference."), remembered(foreign, "Use short answers.")]
    assembler = Assembler(TokenCounter(), 8000, 256)
    prompt = assembler.assemble(user, [], [], [], [], [], [])
    assembler.add_archival(prompt, user, memories, {turn.turn_id: turn for turn in (source, plain, foreign)})
    recorded, local, inherited = archive_rows(prompt.messages(), "归档记忆")
    assert recorded["source_recorded_date"] == "1:14 pm on 25 May, 2023"
    assert recorded["source_speaker"] == "Melanie" and "source_created_at" not in recorded
    assert local["source_created_at"] == time.isoformat()
    assert inherited["content"] == "Use short answers."
    assert not any(key.startswith("source_") for key in inherited)
    assert prompt.telemetry.injected[-1].turn_id is None
    assert memory_rerank_text(memories[0], source) == text.splitlines()[0] + "\n" + memories[0].content


def test_transient_replay_uses_plain_query_without_persisting_qa_turns(tmp_path):
    llm = CaptureLLM()
    app = create_app(settings_for(tmp_path), llm=llm)

    async def replay(agent, scope):
        return dict([event async for event in agent.events(
            scope, "Find the meridian original.", read_only=True, persist_turn=False, retrieval_query="unmatched",
        )])

    with TestClient(app) as client:
        seed = chat(client, "The meridian code is 572.")["user_turn"]
        resumed = {**SCOPE, "session_id": "replay"}
        events = asyncio.run(replay(app.state.chat, Scope(**resumed)))
        assert call(client, "GET", "/turns", params=resumed)["turns"] == []

    done = events["done"]
    assert done["assistant_turn"].content == "Received."
    assert done["telemetry"].candidates == []
    assert not done["telemetry"].archived_tool_results
    assert [row.turn_id for row in done["telemetry"].injected if row.layer == "tool"] == [seed["turn_id"]]


def test_large_raw_l3_source_is_clipped_and_keeps_its_turn_id(tmp_path):
    llm = CaptureLLM()
    settings = settings_for(tmp_path, max_tokens=5000, output_tokens=128)
    app = create_app(settings, llm=llm)
    raw = "thermopylae start " + "x" * 6000 + " tail"
    with TestClient(app) as client:
        stored = app.state.memory.repo.append_user_turn(Scope(**SCOPE), raw, len(raw))
        done = chat(client, "Where is thermopylae?", {**SCOPE, "session_id": "resumed"})

    messages, _ = llm.requests[-1]
    result, = archive_rows(messages, "归档原话")
    assert result["turn_id"] == stored.turn_id
    assert f"turn_id={stored.turn_id}" in result["content"]
    assert result["content"].startswith("thermopylae start ") and result["content"].endswith(" tail")
    assert len(result["content"]) < len(raw)
    info = done["telemetry"]
    assert stored.turn_id in info["truncated_turn_ids"]
    assert info["layers"]["L3"] <= info["history_budget"] * 35 // 100
    assert info["usage"]["prompt_tokens"] + settings.output_tokens <= settings.max_tokens
