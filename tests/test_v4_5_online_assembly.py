import asyncio

import pytest

from memweave.agent.chat import COMPACT_READ_TOOL_NAMES, COMPACT_UNKEYED_HISTORY_CAP, READ_TOOL_NAMES, TOOLS
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import Assembler, TokenCounter, turn_evidence
from memweave.llm import LLMDelta, ToolCall, json_text
from memweave.schemas import Evidence, Scope

from test_v3_prompt import block, injected, memory, turn


def settings_for(tmp_path, **kwargs):
    return Settings(sqlite_path=tmp_path / "test.db", qdrant_path=tmp_path / "vectors",
                    auto_consolidate=False, max_tokens=4096, output_tokens=640, **kwargs)


@pytest.mark.parametrize(("query", "score", "enabled", "has_reranker", "allow_writes", "long", "expected", "names"), [
    ("Which record is ready?", .82, True, True, False, False, "confident", set()),
    ("What is her current address?", .95, True, True, False, False, "confident", set()),
    ("Where has the researcher made friends?", .95, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("What did the artist make recently?", .95, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("What favorite activities does she mention?", .95, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("What are the team's priorities?", .95, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("Which countries did the team visit?", .95, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("她最近读了哪些书？", .95, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("Which record is ready?", .819, True, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("Which record is ready?", .49, True, True, False, False, "low_evidence", set()),
    ("Which record is ready?", .95, False, True, False, False, None, COMPACT_READ_TOOL_NAMES),
    ("Which record is ready?", .95, True, False, False, False, None, READ_TOOL_NAMES),
    ("Which record is ready?", .95, True, True, True, False, None, {tool["function"]["name"] for tool in TOOLS}),
    ("When did this change?", .95, True, True, False, False, None, READ_TOOL_NAMES),
    ("Which record was ready as of 2026-08-02?", .95, True, True, False, False, None, READ_TOOL_NAMES),
    ("Quote the record.", .95, True, True, False, False, None, READ_TOOL_NAMES),
    ("What's the exact wording?", .95, True, True, False, False, None, READ_TOOL_NAMES),
    ("Which record is ready?", .95, True, True, False, True, None, COMPACT_READ_TOOL_NAMES),
])
def test_first_request_only_drops_tools_with_eligible_provider_evidence(
    tmp_path, monkeypatch, query, score, enabled, has_reranker, allow_writes, long, expected, names,
):
    sent = []

    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            sent.append((list(messages), tools, max_tokens))
            yield LLMDelta(text="The release is ready.")

    source = turn("probe", 1, "The release is ready." * (240 if long else 1))
    scope = Scope.model_validate(source.model_dump())
    settings = settings_for(tmp_path, enable_confident_direct_answer=enabled)
    app = create_app(settings, llm=Reader(), start_worker=False, allow_explicit_writes=allow_writes)

    async def joint(*args, **kwargs):
        candidate = turn_evidence(source, "L3").model_copy(update={"rerank_score": score})
        return [candidate], [source], {}, {}

    async def run():
        async with app.router.lifespan_context(app):
            agent = app.state.chat
            monkeypatch.setattr(agent.memory, "search_joint", joint)
            if has_reranker:
                monkeypatch.setattr(agent.memory, "reranker", object())
            events = dict([entry async for entry in agent.events(
                scope, query, read_only=not allow_writes, persist_turn=allow_writes,
            )])
            return events["done"]["telemetry"], agent.count

    telemetry, count = asyncio.run(run())
    ((messages, tools, output_cap),) = sent
    assert telemetry.direct_answer_reason == expected
    assert {tool["function"]["name"] for tool in tools} == names
    assert telemetry.compact_read_tools == (names == COMPACT_READ_TOOL_NAMES)
    if telemetry.compact_read_tools:
        assert "get_source_turn" not in messages[0]["content"]
    schemas_cost = count(json_text(tools)) if tools else 0
    assert telemetry.reserved["tools"] == schemas_cost
    assert telemetry.usage["prompt_tokens"] == count.messages(messages) + schemas_cost
    assert count.messages(messages) <= settings.max_tokens - output_cap - schemas_cost


@pytest.mark.parametrize("final", ["answer", "tool_markup", "structured_tool"])
def test_default_readonly_tool_round_keeps_results_and_removes_followup_schemas(tmp_path, monkeypatch, final):
    requests = []
    executed = []
    scope = Scope(tenant_id="tenant", user_id="user", project_id="project", task_id="task", session_id="chat")

    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            requests.append((list(messages), tools))
            if len(requests) == 1:
                yield LLMDelta(tool_call=ToolCall("read-1", "search_turns", {"query": "release"}))
            elif final == "answer":
                yield LLMDelta(text="The release is ready.")
            elif final == "tool_markup":
                yield LLMDelta(text="\n<｜D")
                yield LLMDelta(text='SML｜ invoke name="search_turns">')
            else:
                yield LLMDelta(tool_call=ToolCall("forbidden-extra-round", "search_turns", {"query": "another"}))

    app = create_app(settings_for(tmp_path), llm=Reader(), start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            async def run_tool(_scope, _user, call, *_):
                executed.append(call.name)
                return {"sources": []}, []

            agent = app.state.chat
            monkeypatch.setattr(agent, "_tool", run_tool)
            events = dict([item async for item in agent.events(scope, "Is the release ready?", read_only=True)])
            return events["done"], agent.count

    done, count = asyncio.run(run())
    info = done["telemetry"]
    first, followup = requests
    assert executed == ["search_turns"]
    assert first[1] and followup[1] == []
    assert "Tool lookup is complete" in followup[0][0]["content"]
    assert followup[0][-1]["tool_call_id"] == "read-1"
    assert info.tool_rounds == 1 and info.usage["provider_calls"] == 2
    assert info.reserved["tools"] == count(json_text(first[1]))
    assert info.usage["prompt_tokens"] == sum(count.messages(messages) for messages, _ in requests) + info.reserved["tools"]
    expected = "The release is ready." if final == "answer" else "The available evidence is insufficient to confirm the answer."
    assert done["assistant_turn"].content.strip() == expected


def test_redundant_l0_slot_is_replaced_and_strong_overflow_can_fit_after_primaries():
    user = turn("current", 50, "What are the sapphire release route details?")
    assembler = Assembler(TokenCounter(calibrated=True), 4096, 640)
    slots = {f"release_route_{index}": f"Sapphire release route {index}." for index in range(12)}
    blocks = [block(slots).model_copy(update={"last_source_turn_seq": len(slots)})]
    memories = [memory(slot, value, turn(f"source-{index}", index + 1, value))
                for index, (slot, value) in enumerate(slots.items())]
    memories[10] = memories[10].model_copy(update={"source_turn_id": memories[9].source_turn_id})
    prompt = assembler.assemble(user, blocks, [], [], [], [], memories, defer_ranked_core=True, trace=[])
    prompt.telemetry.candidates = [
        Evidence(kind="memory", layer="L3", memory_id=item.memory_id, content=item.content, rerank_score=.9)
        for item in memories
    ]
    assembler.add_ranked_core(prompt, user, blocks, memories, user.content, allow_writes=False)
    assembler.add_archival(prompt, user, [memories[0]], {})
    assembler.remove_redundant_core(prompt, memories, allow_writes=False)
    assert len(injected(prompt, "L0")) == 5
    assembler.extend_ranked_core(prompt, user, blocks, memories, user.content, allow_writes=False)
    assert len(injected(prompt, "L0")) == 8
    assert memories[6].memory_id in {item.memory_id for item in injected(prompt, "L0")}
    assembler.add_core_overflow(prompt, user, memories, {}, compact=True)
    archive = injected(prompt, "L3")
    assert [item.memory_id for item in archive] == [memories[index].memory_id for index in (0, 9, 11)]
    assert [item.stage for item in prompt.telemetry.evidence_trace].count("core_overflow") == 2


def test_supplemental_antecedent_does_not_reserve_space_from_primaries():
    assembler = Assembler(TokenCounter(calibrated=True), 4096, 640)
    user = turn("current", 50, "What explains the release?")
    head = [turn(f"primary-{index}", index, "Archive detail for the release. " * 14) for index in range(3, 8)]
    prior = turn("backreference", 1, "The release was originally planned for Tuesday.")
    baseline = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    assembler.add_archival(baseline, user, head, {}, compact=True)
    assert 625 < baseline.telemetry.layers["L3"] <= 780

    candidate = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    assembler.add_archival(candidate, user, head, {}, compact=True, adjacent_turns={head[0].turn_id: [prior]},
                           backreference_turn_ids={prior.turn_id})
    assert [row for row in candidate.telemetry.injected if row.turn_id != prior.turn_id] == baseline.telemetry.injected
    assert candidate.telemetry.layers["L3"] <= 780
    assert any(event.stage == "backreference_assembly" for event in candidate.telemetry.evidence_trace)


@pytest.mark.parametrize("arguments", [{}, {"include_sources": True}, {"slot_key": "release", "include_sources": True}])
def test_readonly_history_cap_prioritizes_search_and_preserves_keyed_lookup(tmp_path, monkeypatch, arguments):
    received = []
    source = turn("prior", 2, "The release is ready.")
    scope = Scope.model_validate(source.model_dump())
    settings = settings_for(tmp_path)

    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            if tools:
                yield LLMDelta(tool_call=ToolCall("history", "get_task_history", arguments))
                yield LLMDelta(tool_call=ToolCall("search", "search_turns", {"query": "release"}))
            else:
                received.extend(message for message in messages if message["role"] == "tool")
                yield LLMDelta(text="The release is ready.")

    app = create_app(settings, llm=Reader(), start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            agent = app.state.chat
            agent.count = agent.assembler.count = TokenCounter(calibrated=True)

            async def joint(*args, **kwargs):
                candidate = turn_evidence(source, "L3").model_copy(update={"rerank_score": .7})
                return [candidate], [source], {}, {}

            async def run_tool(_scope, _user, call, *_):
                if call.name == "get_task_history":
                    return {"memories": [
                        {"memory_id": f"memory-{index}", "content": "Prior state. " * 96} for index in range(12)
                    ]}, []
                return {"sources": [agent._source_payload(source)]}, [turn_evidence(source, "tool")]

            monkeypatch.setattr(agent.memory, "search_joint", joint)
            monkeypatch.setattr(agent.memory, "reranker", object())
            monkeypatch.setattr(agent, "_tool", run_tool)
            events = dict([item async for item in agent.events(
                scope, "Is the release ready?", read_only=True, persist_turn=False,
            )])
            return events["done"]["telemetry"], agent.count

    info, count = asyncio.run(run())
    history, search = received
    assert (count.message(history) <= COMPACT_UNKEYED_HISTORY_CAP) == ("slot_key" not in arguments)
    assert any(item.layer == "tool" and item.turn_id == source.turn_id for item in info.injected)
    assert "The release is ready." in search["content"]


def test_adjacent_archive_is_chronological_deduped_and_traced_when_truncated():
    user = turn("current", 50, "What explains the sapphire release?")
    assembler = Assembler(TokenCounter(calibrated=True), 4096, 640)
    before = turn("before", 5, "Prior question.")
    anchor = turn("anchor", 6, "The sapphire release.")
    after = turn("after", 7, "I can explain it. " * 65)
    other = turn("other", 9, "A second main result.")
    wrong_session = turn("wrong-session", 8, "An unrelated conversation.").model_copy(
        update={"session_id": "elsewhere"},
    )
    prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    assembler.add_archival(prompt, user, [anchor, other], {}, compact=True,
                           adjacent_turns={"anchor": [after, before, wrong_session], "other": [after]})
    assert [item.turn_id for item in injected(prompt, "L3")] == ["before", "anchor", "after", "other"]
    assert prompt.telemetry.truncated_turn_ids == ["after"]
    assert [(event.turn_id, event.disposition, event.drop_reason, event.paired_turn_id)
            for event in prompt.telemetry.evidence_trace if event.stage == "adjacent_assembly"] == [
                ("before", "selected", None, "anchor"),
                ("after", "truncated", "single_turn_cap", "anchor"),
                ("wrong-session", "omitted", "scope_guard", "anchor"),
                ("after", "omitted", "deduped_source", "other"),
            ]
