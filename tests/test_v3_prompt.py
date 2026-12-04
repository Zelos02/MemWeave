import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.core.budget import (
    L0_LARGE_BASE_SLOTS, L0_LARGE_MAX_SLOTS, L3_CORE_EXTENSION_RESERVE, L3_SOFT_PERCENT,
    L3_TOP_EVIDENCE_SOFT_PERCENT, Assembler, TokenCounter,
)
from memweave.core.language import prose_language, question_language
from memweave.schemas import CoreBlock, Evidence, Memory, Scope, SessionSummary, SummaryData, SummaryEntry, ToolResult, Turn

from test_phase1 import SCOPE, chat, patch_state
from test_retrieval_routing import CaptureLLM, archive_rows
from test_stream import settings_for


NOW = datetime(2026, 8, 1, tzinfo=UTC)


def turn(turn_id, seq, content, *, role="user", task="task"):
    return Turn(
        turn_id=turn_id, turn_seq=seq, role=role, created_at=NOW, content=content, token_count=len(content),
        tenant_id="tenant", user_id="user", project_id="project", task_id=task, session_id="chat",
    )


def block(slots, *, kind="task_state"):
    return CoreBlock(
        block_id=kind, scope_key=kind, block_type=kind, content_json=slots,
        version=1, last_source_turn_seq=10, updated_at=NOW,
    )


def memory(slot, value, source, *, kind="task_state"):
    return Memory(
        memory_id=f"memory-{slot}", slot_key=slot, value=value, content=value, source_turn_id=source.turn_id,
        source_turn_seq=source.turn_seq, valid_from=NOW, valid_to=None, superseded_by=None, version=1, status="active",
        created_by="sleep_worker", visibility="user" if kind == "preference" else "task", memory_type=kind,
        tenant_id=source.tenant_id, user_id=source.user_id, project_id=source.project_id, task_id=source.task_id,
        session_id=source.session_id,
    )


def injected(prompt, layer):
    return [entry for entry in prompt.telemetry.injected if entry.layer == layer]


@pytest.mark.parametrize(("query", "language"), [
    ("What does “发布窗口” mean?", "en"),
    ("What happens if I run `查询所有记录` today?", "en"),
    ("How do I set 接口版本 for staging?", "en"),
    ("CI 发布环节会触发 GitHub Actions 吗？", "zh"),
    ("如何读取 `readiness_version`？", "zh"),
])
def test_question_language_uses_prose_instead_of_quoted_text_or_code(query, language):
    assert question_language(query) == language


def test_prose_language_ignores_quoted_sources_and_supplied_proper_names():
    assert prose_language('The release window starts at noon. Source: “项目发布窗口定于中午，其他团队下午再处理”。') == "en"
    assert prose_language("Go to 中央机房总部大厅.", proper_nouns=["中央机房总部大厅"]) == "en"
    assert prose_language("在周五发布，功能交由 `release_manager` 启用。") == "zh"
    assert prose_language('“发布窗口”') is None


@pytest.mark.parametrize(("query", "headings"), [
    ("When is the “发布窗口” open?", ("Core memory", "Archived memory", "Archived source turn", "Session summary", "Historical tool output")),
    ("这个发布窗口什么时候开放？", ("核心记忆", "归档记忆", "归档原话", "会话摘要", "历史工具输出")),
])
def test_assembly_localizes_all_headings_using_the_question(query, headings):
    assembler = Assembler(TokenCounter(), 8192, 640)
    current = turn("current", 50, query + "\nAnswer using the data above.")
    recent = turn("recent", 10, "This turn has tool results.")
    old = turn("previous", 2, "「发布窗口」周五开放。")
    quote = turn("archive", 3, "「发布窗口」是专有名词。")
    phase = memory("release", "周五", old)
    summary = SessionSummary(
        **Scope.model_validate(current.model_dump()).model_dump(),
        summary_json=SummaryData(confirmed_facts=[SummaryEntry(text="准备发布。", source_turn_id=old.turn_id, source_turn_seq=2)]),
        version=1, covered_until_turn_seq=2, updated_at=NOW,
    )
    tool_result = ToolResult(result_id="result", source_turn_id=recent.turn_id, source_turn_seq=10,
                             content="原文工具输出。", tool_name="search_turns", token_count=20, created_at=NOW)
    prompt = assembler.assemble(
        current, [block({"phase": "准备"})], [recent], [], [], [], [],
        query=query, summary=summary, tool_results=[tool_result],
    )
    assembler.add_archival(prompt, current, [phase, quote], {old.turn_id: old})

    core, archived_memory, source, summary_title, tool = headings
    assert prompt.core[0]["content"].startswith(core + "\n")
    assert prompt.archival[0]["content"].startswith(archived_memory + "\n")
    assert prompt.archival[1]["content"].startswith(source + "\n")
    assert json.loads(prompt.archival[1]["content"].split("\n", 1)[1])["content"] == quote.content
    assert prompt.summary[0]["content"].startswith(summary_title + "\n")
    assert any(message["content"].startswith(tool + " ") for message in prompt.working)
    assert "search_turns" in prompt.instructions
    if prompt.language == "en":
        assert "search_turns once by keyword" in prompt.instructions
        assert "State any gap that remains" in prompt.instructions
    else:
        assert "定向查一次" in prompt.instructions


def test_explicit_archive_replacement_uses_the_same_language_and_whole_source():
    assembler = Assembler(TokenCounter(), 8192, 640)
    user = turn("current", 50, "Please quote the earlier “发布窗口” agreement.")
    detail = turn("detail", 1, "发布安排要点。" * 120)
    prompt = assembler.assemble(user, [], [], [], [], [], [])
    assembler.add_archival(prompt, user, [detail], {})
    assert "[Truncated; full source:" in prompt.archival[0]["content"]
    assembler.add_archival(prompt, user, [detail], {}, allow_full_budget=True)
    assert len(prompt.archival) == 1
    heading, body = prompt.archival[0]["content"].split("\n", 1)
    assert heading == "Archived source turn" and json.loads(body)["content"] == detail.content


def test_archive_trace_reports_truncation_budget_and_dedup_without_changing_prompt():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "What happened?")
    recent = turn("recent", 1, "Available in the working context.")
    lengthy = turn("lengthy", 2, "Archive detail " * 100)
    foreign = turn("foreign", 3, "Private in another task.", task="foreign")
    oversized = memory("oversized", "M" * 2100, turn("oversized-source", 4, "Details"))
    spare = turn("spare", 5, "This fits after the rejected memory.")
    trace = []
    traced = assembler.assemble(user, [], [recent], [], [], [], [], trace=trace)
    untraced = assembler.assemble(user, [], [recent], [], [], [], [])
    for prompt in (traced, untraced):
        assembler.add_archival(prompt, user, [recent, lengthy, foreign, oversized, spare], {})

    assert traced.messages() == untraced.messages()
    assert traced.telemetry.evidence_trace is trace
    assert untraced.telemetry.evidence_trace is None
    assert traced.telemetry.model_dump(exclude={"evidence_trace"}) == untraced.telemetry.model_dump(exclude={"evidence_trace"})
    assert [(event.turn_id, event.drop_reason, event.disposition) for event in trace] == [
        ("recent", "deduped_source", "omitted"),
        ("lengthy", "single_turn_cap", "truncated"),
        (None, "scope_guard", "omitted"),
        ("oversized-source", "l3_budget_cap", "omitted"),
        ("spare", None, "selected"),
    ]
    assert trace[3].memory_id == oversized.memory_id


def test_large_core_trace_separates_relevance_budget_and_slot_limit():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "Where did I go running?")
    slots = {f"route_{i}": "running" for i in range(L0_LARGE_MAX_SLOTS + 1)}
    slots["itinerary"] = "running " + "X" * 2000
    slots["music"] = "jazz"
    source = turn("itinerary-source", 8, "running details")
    itinerary = memory("itinerary", slots["itinerary"], source)
    candidates = [Evidence(kind="memory", layer="L3", memory_id=itinerary.memory_id, content=itinerary.content,
                           fts_rank=1, rrf_score=1 / 61)]
    trace = []
    assembler.assemble(user, [block(slots)], [], [], candidates, [], [itinerary], trace=trace)

    reasons = {event.slot_key: event.drop_reason for event in trace if event.layer == "L0"}
    assert reasons["music"] == "l0_relevance"
    assert reasons["itinerary"] == "l0_budget_cap"
    assert reasons[f"route_{L0_LARGE_BASE_SLOTS}"] == "l0_slot_cap"
    assert sum(event.disposition == "selected" for event in trace) == L0_LARGE_BASE_SLOTS
    assert next(event for event in trace if event.slot_key == "itinerary").turn_id == source.turn_id


def test_archive_trace_marks_budget_omissions_for_remaining_sources_and_pair():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "What happened?")
    precursor = turn("precursor", 1, "Paired detail.")
    paired = turn("paired", 2, "Paired answer.", role="assistant")
    later = turn("later", 3, "Another old turn.")
    trace = []
    prompt = assembler.assemble(user, [], [], [], [], [], [], trace=trace)
    info = prompt.telemetry
    info.layers["L3"] = max(info.quotas["L3"], info.history_budget * L3_TOP_EVIDENCE_SOFT_PERCENT // 100)

    assembler.add_archival(prompt, user, [paired, later], {}, pairs={paired.turn_id: precursor})

    assert prompt.archival == []
    assert [(event.turn_id, event.drop_reason) for event in trace] == [
        ("paired", "l3_budget_cap"), ("precursor", "l3_budget_cap"), ("later", "l3_budget_cap"),
    ]


def test_large_core_extension_spends_only_archive_slack_and_keeps_existing_evidence():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "What was our running route?")
    memories = [memory(f"route_{i}", f"running {i}", turn(f"route-turn-{i}", i + 1, f"running route {i}"))
                for i in range(10)]
    blocks = [block({item.slot_key: item.value for item in memories})]
    candidates = [Evidence(kind="memory", layer="L3", memory_id=item.memory_id, content=item.content)
                  for item in memories]
    trace = []
    prompt = assembler.assemble(user, blocks, [], [], candidates, [], memories, defer_ranked_core=True, trace=trace)
    assembler.add_ranked_core(prompt, user, blocks, memories, user.content, allow_writes=False)
    duplicate = memories[L0_LARGE_BASE_SLOTS]
    explicit = turn("explicit-old", 11, "Earlier verbatim quote from another turn. " * 4)
    assembler.add_archival(prompt, user, [explicit], {}, allow_full_budget=True)
    assembler.add_archival(prompt, user, [duplicate], {})
    before = prompt.telemetry.layers["L0"]
    original = injected(prompt, "L0")
    archival = list(prompt.archival)
    slack = (prompt.telemetry.history_budget * L3_SOFT_PERCENT // 100 -
             prompt.telemetry.layers["L3"] - L3_CORE_EXTENSION_RESERVE)
    assert len(original) == L0_LARGE_BASE_SLOTS

    assembler.extend_ranked_core(prompt, user, blocks, memories, user.content, allow_writes=False)

    expanded = injected(prompt, "L0")
    assert len(expanded) == L0_LARGE_MAX_SLOTS and all(item in expanded for item in original)
    assert duplicate.memory_id not in {item.memory_id for item in expanded}
    assert prompt.archival == archival
    assert 0 < prompt.telemetry.layers["L0"] - before <= slack
    assert sum(event.stage == "core_extension" for event in trace) == L0_LARGE_MAX_SLOTS - L0_LARGE_BASE_SLOTS


@pytest.mark.parametrize("limiting_budget", ["archive", "total", "core"])
def test_large_core_extension_keeps_six_slots_when_an_existing_budget_is_exhausted(limiting_budget):
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "What was our running route?")
    blocks = [block({f"route_{i}": "running" for i in range(10)})]
    prompt = assembler.assemble(user, blocks, [], [], [], [], [], defer_ranked_core=True)
    assembler.add_ranked_core(prompt, user, blocks, [], user.content, allow_writes=False)
    info = prompt.telemetry
    if limiting_budget == "archive":
        info.layers["L3"] = info.history_budget * L3_SOFT_PERCENT // 100 - L3_CORE_EXTENSION_RESERVE
    elif limiting_budget == "total":
        info.layers["L1"] = info.history_budget - sum(info.layers.values())
    else:
        info.quotas["L0"] = info.layers["L0"]
    original = injected(prompt, "L0")
    packed = list(prompt.core)

    assembler.extend_ranked_core(prompt, user, blocks, [], user.content, allow_writes=False)

    assert len(original) == L0_LARGE_BASE_SLOTS
    assert injected(prompt, "L0") == original
    assert prompt.core == packed


def _duplicate_core_prompt(*, value="morning run", large=True, allow_writes=False):
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "What is our running route?")
    source = turn("route-source", 1, "Running route is morning run.")
    memo = memory("running_route", str(value), source).model_copy(
        update={"value": value, "content": f"Running route: {value}."},
    )
    slots = {memo.slot_key: value, **{f"route_{i}": "running" for i in range(9 if large else 2)}}
    candidate = Evidence(kind="memory", layer="L3", memory_id=memo.memory_id, content=memo.content)
    prompt = assembler.assemble(user, [block(slots)], [], [], [candidate], [], [memo], allow_writes=allow_writes, trace=[])
    return assembler, user, source, memo, prompt


def test_readonly_large_core_compacts_verbatim_memory_duplicate_without_changing_archive_or_quota():
    assembler, user, source, memo, prompt = _duplicate_core_prompt()
    assembler.add_archival(prompt, user, [memo, source], {source.turn_id: source}, allow_full_budget=True)
    packed_archive = list(prompt.archival)
    original_history = prompt.telemetry.history_budget
    original_quotas = dict(prompt.telemetry.quotas)
    original_cost = prompt.telemetry.layers["L0"]
    expected = [item for item in prompt.telemetry.injected if item.layer != "L0" or item.memory_id != memo.memory_id]

    assembler.remove_redundant_core(prompt, [memo], allow_writes=False)

    assert prompt.archival == packed_archive
    assert prompt.telemetry.injected == expected
    assert prompt.telemetry.history_budget == original_history and prompt.telemetry.quotas == original_quotas
    assert 0 < prompt.telemetry.layers["L0"] < original_cost
    assert all(memo.slot_key not in row["task_state"] for row in archive_rows(prompt.core, "核心记忆"))
    assert any(event.stage == "core_compaction" for event in prompt.telemetry.evidence_trace)


@pytest.mark.parametrize("unsafe", ["different_text", "different_source", "non_string", "small_core", "write_enabled"])
def test_core_compaction_retains_slots_without_matching_verbatim_readonly_archive(unsafe):
    allow_writes = unsafe == "write_enabled"
    assembler, user, source, memo, prompt = _duplicate_core_prompt(
        value=12 if unsafe == "non_string" else "morning run", large=unsafe != "small_core", allow_writes=allow_writes,
    )
    archived = memo
    if unsafe == "different_text":
        archived = memo.model_copy(update={"content": "The route changed to the evening run."})
    elif unsafe == "different_source":
        archived = memo.model_copy(update={"source_turn_id": "another-turn"})
    assembler.add_archival(prompt, user, [archived], {source.turn_id: source})
    before = (list(prompt.core), list(prompt.telemetry.injected), dict(prompt.telemetry.layers))

    assembler.remove_redundant_core(prompt, [memo], allow_writes=allow_writes)

    assert (prompt.core, prompt.telemetry.injected, prompt.telemetry.layers) == before


def test_small_core_retains_all_slots_across_blocks_without_relevance():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "Where did the race happen?")
    task_slots = {f"alphanumeric_{index}": str(index) for index in range(6)}
    preferences = {"untitled_pref": "blue", "coffee": "black"}
    prompt = assembler.assemble(
        user, [block(task_slots), block(preferences, kind="user_profile")], [], [], [], [], [],
        defer_ranked_core=True,
    )

    assert {entry.slot_key for entry in injected(prompt, "L0")} == {*task_slots, *preferences}
    assert len(prompt.core) == 2


def test_large_core_uses_candidate_memory_and_pair_sources_plus_lexical_overlap():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "Irrelevant appended instructions about pets.")
    departure = memory("approved_itinerary", "08:45", turn("departure", 2, "08:45"))
    planned = memory("approved_accessory", "carry-on", turn("paired-user", 7, "carry-on"))
    other_task_pref = memory(
        "foreign_alias", "blue", turn("foreign", 6, "blue", task="other"), kind="preference",
    )
    relevant = {f"note_{index}": "booking" for index in range(6)}
    slots = {
        **relevant, "approved_itinerary": departure.value, "approved_accessory": planned.value,
        "airport_terminal": "T2", "personal_pets": "cats",
    }
    candidates = [
        Evidence(kind="turn", layer="L3", turn_id="assistant-answer", paired_turn_id=planned.source_turn_id,
                 content="answer", fts_rank=1, rrf_score=1 / 61),
        Evidence(kind="memory", layer="L3", memory_id=departure.memory_id, content=departure.content,
                 fts_rank=2, rrf_score=1 / 62),
        Evidence(kind="turn", layer="L3", turn_id=other_task_pref.source_turn_id, content="other task",
                 fts_rank=3, rrf_score=1 / 63),
    ]
    query = "Where is the airport booking?"
    blocks = [block(slots), block({"foreign_alias": other_task_pref.value}, kind="user_profile")]
    memories = [departure, planned, other_task_pref]
    prompt = assembler.assemble(user, blocks, [], [], [], [], memories, query=query, defer_ranked_core=True)
    assert not injected(prompt, "L0")
    prompt.telemetry.candidates = candidates
    assembler.add_ranked_core(prompt, user, blocks, memories, query, allow_writes=False)

    core_slots = [entry.slot_key for entry in injected(prompt, "L0")]
    assert len(core_slots) == L0_LARGE_BASE_SLOTS
    assert core_slots[:2] == [planned.slot_key, departure.slot_key]
    assert "airport_terminal" in core_slots
    assert "personal_pets" not in core_slots
    assert other_task_pref.slot_key not in core_slots
    assert set(slots) == set(blocks[0].content_json)


@pytest.mark.parametrize(("candidate_link", "scores", "graph_slot_selected"), [
    ("memory_id", {}, False),
    ("turn_id", {"rrf_score": 0.0}, False),
    ("paired_turn_id", {"rrf_score": 0.0}, False),
    ("turn_id", {"fts_rank": 8, "rrf_score": 1 / 68}, True),
    ("memory_id", {"rrf_score": 0.0, "rerank_score": 0.0}, True),
])
def test_large_core_extension_requires_channel_or_rerank_support(candidate_link, scores, graph_slot_selected):
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "Which airport terminal should I use?")
    memories = [memory(f"trip_note_{i}", f"note {i}", turn(f"note-turn-{i}", i + 1, f"note {i}"))
                for i in range(L0_LARGE_MAX_SLOTS - 1)]
    candidates = [Evidence(kind="memory", layer="L3", memory_id=item.memory_id, content=item.content,
                           fts_rank=i, rrf_score=1 / (60 + i)) for i, item in enumerate(memories, 1)]
    graph_slot = memory("trip_vendor", "Railway", turn("graph-source", 8, "Railway"))
    linked_id = graph_slot.memory_id if candidate_link == "memory_id" else graph_slot.source_turn_id
    candidates.append(Evidence(
        kind="memory" if candidate_link == "memory_id" else "turn", layer="L3", content=graph_slot.content,
        graph_rank=1, graph_score=0.5, **{candidate_link: linked_id}, **scores,
    ))
    memories.append(graph_slot)
    blocks = [block({**{item.slot_key: item.value for item in memories}, "airport_terminal": "T2"})]
    prompt = assembler.assemble(user, blocks, [], [], candidates, [], memories, defer_ranked_core=True)
    assembler.add_ranked_core(prompt, user, blocks, memories, user.content, allow_writes=False)

    assembler.extend_ranked_core(prompt, user, blocks, memories, user.content, allow_writes=False)

    core_slots = [entry.slot_key for entry in injected(prompt, "L0")]
    assert core_slots == [*(item.slot_key for item in memories[:-1]),
                          graph_slot.slot_key if graph_slot_selected else "airport_terminal"]
    assert prompt.telemetry.candidates == candidates


def test_large_core_leaves_unused_tokens_for_soft_archive():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "Q?")
    background = [block({f"unrelated_{index}": "neutral" for index in range(9)})]
    recent = [turn(f"recent-{index}", index, "W" * 628) for index in range(1, 4)]
    archive = [turn(f"old-{index}", index, "A" * 60) for index in range(5, 10)]
    prompt = assembler.assemble(user, background, recent, [], [], [], [], defer_ranked_core=True)
    assembler.add_ranked_core(prompt, user, background, [], user.content, allow_writes=False)
    assembler.add_archival(prompt, user, archive, {})

    info = prompt.telemetry
    assert not info.layers["L0"]
    assert info.layers["L1"] <= info.quotas["L1"] + info.quotas["L2"]
    assert info.layers["L3"] > info.quotas["L3"]
    assert sum(info.layers.values()) <= info.history_budget
    assert not info.truncated_turn_ids
    assert [entry.turn_id for entry in injected(prompt, "L3")] == [entry.turn_id for entry in archive]


def test_automatic_archive_soft_cap_applies_across_calls():
    counter = TokenCounter()
    assembler = Assembler(counter, 4096, 640)
    user = turn("current", 50, "What did I say earlier?")
    archive = [turn(f"old-{index}", index, "Details " * 90) for index in range(1, 9)]
    prompt = assembler.assemble(user, [], [], [], [], [], [])

    assembler.add_archival(prompt, user, archive[:2], {})
    first_archive = prompt.archival.copy()
    assembler.add_archival(prompt, user, archive[2:], {})

    info = prompt.telemetry
    soft_cap = max(info.quotas["L3"], info.history_budget * L3_TOP_EVIDENCE_SOFT_PERCENT // 100)
    assert prompt.archival[:len(first_archive)] == first_archive
    assert info.layers["L3"] == sum(map(counter.message, prompt.archival)) <= soft_cap
    assert info.layers["L3"] > assembler._soft_archive_budget(info)
    assert 2 < len(injected(prompt, "L3")) < len(archive)
    assert all(counter.message(message) <= 360 for message in prompt.archival)


def test_automatic_pair_caps_assistant_and_keeps_user_first_when_budget_is_tight():
    counter = TokenCounter()
    assembler = Assembler(counter, 4096, 640)
    user = turn("current", 50, "What was my latest time?")
    preceding = turn("old-user", 1, "My time was 25:50. " + "Source details " * 28)
    assistant = turn("old-assistant", 2, "Reply details " * 60, role="assistant")
    pair = {assistant.turn_id: preceding}
    prompt = assembler.assemble(user, [], [], [], [], [], [])

    assembler.add_archival(prompt, user, [assistant], {}, pairs=pair)

    assert [entry.turn_id for entry in injected(prompt, "L3")] == [preceding.turn_id, assistant.turn_id]
    assert prompt.telemetry.truncated_turn_ids == [preceding.turn_id, assistant.turn_id]
    prefix_size, assistant_size = map(counter.message, prompt.archival)
    assert 240 < prefix_size <= 360
    assert assistant_size <= 240

    tight = assembler.assemble(user, [], [], [], [], [], [])
    tight.telemetry.layers["L1"] = tight.telemetry.history_budget - 400
    assembler.add_archival(tight, user, [assistant], {}, pairs=pair)
    assert [entry.turn_id for entry in injected(tight, "L3")] == [preceding.turn_id]


def test_explicit_archive_replaces_short_copy_and_can_exceed_soft_cap():
    counter = TokenCounter()
    assembler = Assembler(counter, 4096, 640)
    user = turn("current", 50, "Quote the exact wording.")
    source = turn("exact", 1, "Original wording " * 85)
    prompt = assembler.assemble(user, [], [], [], [], [], [])
    assembler.add_archival(prompt, user, [source], {})
    assert prompt.telemetry.truncated_turn_ids == [source.turn_id]

    assembler.add_archival(prompt, user, [source], {}, allow_full_budget=True)

    [raw] = archive_rows(prompt.archival, "归档原话")
    assert raw["content"] == source.content
    [evidence] = injected(prompt, "L3")
    assert evidence.content == source.content
    assert not prompt.telemetry.truncated_turn_ids
    assert prompt.telemetry.history_budget * 45 // 100 < prompt.telemetry.layers["L3"] <= prompt.telemetry.history_budget


def test_explicit_archive_skips_source_that_cannot_fit_whole():
    assembler = Assembler(TokenCounter(), 4096, 640)
    user = turn("current", 50, "Quote the exact wording.")
    source = turn("too-long", 1, "Original wording " * 900)
    prompt = assembler.assemble(user, [], [], [], [], [], [])

    assembler.add_archival(prompt, user, [source], {}, allow_full_budget=True)

    assert not prompt.archival
    assert not prompt.telemetry.truncated_turn_ids


def test_chat_preserves_long_explicit_history_quotes_before_regular_archive(tmp_path):
    llm = CaptureLLM()
    settings = settings_for(tmp_path, max_tokens=5900, output_tokens=400)
    with TestClient(create_app(settings, llm=llm)) as client:
        initial = chat(client, "预算最初是 5000 元。" + "Old project notes. " * 29)["user_turn"]
        patch_state(client, initial, 5000, 0)
        latest = chat(client, "把预算改为 2000 元。" + "New project notes. " * 29)["user_turn"]
        patch_state(client, latest, 2000, 1)

        scope = {**SCOPE, "session_id": "resumed"}
        done = chat(client, "请逐字引用当前和最初预算的原话。", scope)

    info = done["telemetry"]
    assert info["query_mode"] == "history"
    frames = archive_rows(llm.requests[-1][0], "归档原话")
    assert [(frame["turn_id"], frame["content"]) for frame in frames[:2]] == [
        (source["turn_id"], source["content"]) for source in (initial, latest)
    ]
    assert not {initial["turn_id"], latest["turn_id"]}.intersection(info["truncated_turn_ids"])


@pytest.mark.parametrize(("role", "content"), [
    ("assistant", "I have updated that time."),
    ("user", "[Recorded session date: 2023/5/20; original speaker: assistant]\nI have updated that time."),
])
def test_archive_places_paired_user_before_assistant_and_skips_working_duplicates(role, content):
    assembler = Assembler(TokenCounter(), 4096, 640)
    current = turn("current", 50, "When was the new personal best?")
    preceding = turn("old-user", 1, "My new personal best is 25:50.")
    assistant = turn("old-assistant", 2, content, role=role)
    later = turn("later", 3, "Several other runs followed.")
    prompt = assembler.assemble(current, [], [], [], [], [], [])
    assistant_pair = {assistant.turn_id: preceding}
    assembler.add_archival(prompt, current, [assistant, later], {}, pairs=assistant_pair)

    frames = [json.loads(message["content"].split("\n", 1)[1]) for message in prompt.archival]
    assert [frame["role"] for frame in frames] == ["user", "assistant", "user"]
    assert [frame["turn_id"] for frame in frames] == [preceding.turn_id, assistant.turn_id, later.turn_id]
    assert [entry.turn_id for entry in injected(prompt, "L3")] == [preceding.turn_id, assistant.turn_id, later.turn_id]
    assert not prompt.telemetry.truncated_turn_ids

    already_in_l1 = assembler.assemble(current, [], [preceding], [], [], [], [])
    assembler.add_archival(already_in_l1, current, [assistant], {}, pairs=assistant_pair)
    assert [entry.turn_id for entry in injected(already_in_l1, "L3")] == [assistant.turn_id]


def test_chat_emits_paired_l3_rows_and_one_ranked_slot(tmp_path):
    llm = CaptureLLM()
    with TestClient(create_app(settings_for(tmp_path), llm=llm)) as client:
        repo = client.app.state.memory.repo
        scope = Scope.model_validate(SCOPE)
        record = "My new best is 25:50."
        source = repo.append_user_turn(scope, record, len(record))
        response = "Your charity milestone is official."
        assistant = repo.finish_turn(scope, source, response, len(response), enqueue=False)
        done = chat(client, "What charity milestone is official?", {**SCOPE, "session_id": "follow-up"})

    [candidate] = done["telemetry"]["candidates"]
    assert candidate["turn_id"] == assistant.turn_id
    assert candidate["paired_turn_id"] == source.turn_id
    assert candidate["injected"]
    frames = archive_rows(llm.requests[-1][0], "归档原话")
    assert [frame["content"] for frame in frames] == [record, response]
    assert [row["turn_id"] for row in done["telemetry"]["injected"] if row["layer"] == "L3"] == [
        source.turn_id, assistant.turn_id,
    ]
