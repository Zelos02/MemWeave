import asyncio

import pytest

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import Assembler, TokenCounter, turn_evidence
from memweave.core.local_followup import apply_local_followup
from memweave.core.router import RetrievalRoute
from memweave.llm import LLMDelta
from memweave.schemas import MemoryWrite, Scope
from memweave.storage.sqlite_store import SQLiteRepository


SOURCE = Scope(user_id="reader", project_id="project", task_id="task", session_id="history")
QUESTION = SOURCE.model_copy(update={"session_id": "question"})
HOMETOWN = "What is the name of my hometown?"
UNNAMED = "I visited my hometown for the spring festival."
TANGENT = "The spring festival orchestra played in the main hall after the afternoon rehearsal."
TAIL = "A binder on the stage contains unindexed rehearsal notes from the school orchestra. " * 2


class ObservedRepository(SQLiteRepository):
    def __init__(self, path):
        super().__init__(path)
        self.searches = []
        self.visibility_checks = []

    def search_turns_fts(self, scope, query, limit=10, *, exclude_turn_seq=None):
        self.searches.append((scope, query, exclude_turn_seq))
        return super().search_turns_fts(scope, query, limit, exclude_turn_seq=exclude_turn_seq)

    def get_visible_turns(self, scope, turn_ids, *, before_seq=None, as_of=None):
        self.visibility_checks.append((scope, before_seq, as_of))
        return super().get_visible_turns(scope, turn_ids, before_seq=before_seq, as_of=as_of)


@pytest.fixture
def history(tmp_path):
    repo = ObservedRepository(tmp_path / "followup.db")
    repo.initialize()
    try:
        yield repo
    finally:
        repo.close()


def recorded(history, text, *, scope=SOURCE, speaker=None):
    if speaker:
        text = f"[Recorded session date: April 18; original speaker: {speaker}]\n{text}"
    return history.append_user_turn(scope, text, len(text))


def initial_prompt(user, ranked, *, pair=None):
    assembler = Assembler(TokenCounter(), max_tokens=4096, output_tokens=640)
    candidates = [turn_evidence(turn, "L3").model_copy(update={"rrf_score": (0.03, 0.02, 0.001)[rank]})
                  for rank, turn in enumerate(ranked)]
    pairs = {}
    if pair:
        primary, preceding = pair
        candidates[0] = candidates[0].model_copy(update={
            "paired_turn_id": preceding.turn_id, "paired_candidate": turn_evidence(preceding, "L3"),
        })
        pairs[primary.turn_id] = preceding
    prompt = assembler.assemble(user, [], [], [], candidates, [], [], trace=[])
    assembler.add_archival(prompt, user, ranked, {}, pairs=pairs)
    return assembler, prompt


def archived_ids(prompt):
    return [item.turn_id for item in prompt.telemetry.injected if item.layer == "L3"]


def follow_up(history, user, ranked, *, pair=None, route=RetrievalRoute()):
    assembler, prompt = initial_prompt(user, ranked, pair=pair)
    before = archived_ids(prompt), prompt.telemetry.layers["L3"]
    asyncio.run(apply_local_followup(history, assembler, prompt, user, user.content, route, before_seq=user.turn_seq))
    return prompt, before


def assert_untouched(prompt, before):
    assert (archived_ids(prompt), prompt.telemetry.layers["L3"]) == before


def test_sufficient_named_evidence_does_not_search(history):
    clue = recorded(history, UNNAMED)
    answer = recorded(history, "My hometown is Cedar Harbor.")
    tail = recorded(history, TAIL)
    user = recorded(history, HOMETOWN, scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, answer, tail])

    assert history.searches == []
    assert_untouched(prompt, before)


def test_missing_entities_without_new_evidence_leave_archive_unchanged(history):
    clue = recorded(history, UNNAMED)
    tangent = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    user = recorded(history, HOMETOWN, scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, tangent, tail])

    assert 1 <= len(history.searches) <= 2
    assert all(scope == QUESTION and excluded == user.turn_seq for scope, _, excluded in history.searches)
    assert_untouched(prompt, before)


def test_identically_worded_claim_by_other_speaker_is_not_admitted(history):
    clue = recorded(history, UNNAMED, speaker="Rowan")
    tangent = recorded(history, TANGENT, speaker="Rowan")
    tail = recorded(history, TAIL, speaker="Rowan")
    decoy = recorded(history, "My hometown is Cedar Harbor, so I walked there on Saturday.", speaker="Avery")
    user = recorded(history, "What is the name of Rowan's hometown?", scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, tangent, tail])

    assert history.searches
    assert decoy.turn_id not in archived_ids(prompt)
    assert_untouched(prompt, before)


def test_speaker_describing_a_different_person_does_not_fill_the_gap(history):
    clue = recorded(history, UNNAMED, speaker="Rowan")
    tangent = recorded(history, TANGENT, speaker="Rowan")
    tail = recorded(history, TAIL, speaker="Rowan")
    decoy = recorded(history, "Avery's hometown is Cedar Harbor.", speaker="Rowan")
    user = recorded(history, "What is the name of Rowan's hometown?", scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, tangent, tail])

    assert decoy.turn_id not in archived_ids(prompt)
    assert_untouched(prompt, before)


def test_named_chinese_question_does_not_adopt_an_unrelated_speaker(history):
    clue = recorded(history, "我去了家乡探望亲人。", speaker="小魏")
    tangent = recorded(history, TANGENT, speaker="小魏")
    tail = recorded(history, TAIL, speaker="小魏")
    decoy = recorded(history, "我的家乡是阳春市。", speaker="小魏")
    user = recorded(history, "小雨的家乡是哪个城市？", scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, tangent, tail])

    assert decoy.turn_id not in archived_ids(prompt)
    assert_untouched(prompt, before)


def test_missing_count_never_fills_the_list_with_an_unneeded_item(history):
    clue = recorded(history, "I need to collect a badge for the opening session.")
    tangent = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    decoy = recorded(history, "I do not need to collect any badge for the closing session.")
    user = recorded(history, "How many badges do I need to collect?", scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, tangent, tail])

    assert history.searches
    assert decoy.turn_id not in archived_ids(prompt)
    assert_untouched(prompt, before)


def test_count_can_recover_another_required_item(history):
    clue = recorded(history, "I need to collect a badge for the opening session.")
    tangent = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    later_session = SOURCE.model_copy(update={"session_id": "closing"})
    answer = recorded(history, "I need to collect a badge for the closing session.", scope=later_session)
    user = recorded(history, "How many badges do I need to collect?", scope=QUESTION)

    prompt, (_, before_tokens) = follow_up(history, user, [clue, tangent, tail])

    assert history.searches
    assert archived_ids(prompt) == [clue.turn_id, tangent.turn_id, answer.turn_id]
    assert prompt.telemetry.layers["L3"] <= before_tokens
    assert prompt.telemetry.local_followup.trigger_rule == "T2"


def test_verbatim_history_bypasses_followup(history):
    clue = recorded(history, UNNAMED)
    tangent = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    recorded(history, "My hometown is Cedar Harbor.")
    user = recorded(history, f"{HOMETOWN} Quote my original words verbatim.", scope=QUESTION)

    prompt, before = follow_up(history, user, [clue, tangent, tail], route=RetrievalRoute("history"))

    assert history.searches == []
    assert_untouched(prompt, before)


def test_empty_archive_bypasses_followup(history):
    user = recorded(history, HOMETOWN, scope=QUESTION)

    prompt, before = follow_up(history, user, [])

    assert history.searches == []
    assert_untouched(prompt, before)


def test_replacement_keeps_first_two_groups_pair_and_budget(history):
    preceding = recorded(history, UNNAMED)
    primary = history.finish_turn(SOURCE, preceding, "Your hometown visit sounds relaxing.", 35, enqueue=False)
    second = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    other_session = SOURCE.model_copy(update={"session_id": "another-history"})
    answer = recorded(history, "My hometown is Cedar Harbor.", scope=other_session)
    user = recorded(history, HOMETOWN, scope=QUESTION)

    prompt, (before_ids, before_tokens) = follow_up(history, user, [primary, second, tail], pair=(primary, preceding))

    assert before_ids == [preceding.turn_id, primary.turn_id, second.turn_id, tail.turn_id]
    assert archived_ids(prompt) == [preceding.turn_id, primary.turn_id, second.turn_id, answer.turn_id]
    assert prompt.telemetry.layers["L3"] <= before_tokens
    assert sum(TokenCounter().message(message) for message in prompt.archival) == prompt.telemetry.layers["L3"]
    assert [candidate.turn_id for candidate in prompt.telemetry.candidates] == [primary.turn_id, second.turn_id, tail.turn_id]
    diagnostic = prompt.telemetry.local_followup
    assert diagnostic.trigger_rule == "T1"
    assert answer.turn_id in diagnostic.fetched_turn_ids
    assert diagnostic.injected_turn_ids == [answer.turn_id]
    assert diagnostic.replaced_turn_ids == [tail.turn_id]
    assert diagnostic.l3_token_delta == prompt.telemetry.layers["L3"] - before_tokens


def test_current_mode_rejects_superseded_and_future_turns(history):
    clue = recorded(history, UNNAMED)
    tangent = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    obsolete = recorded(history, "My hometown is Flint Ridge.")
    active = recorded(history, "The record has been corrected.")

    for version, source, value in [(0, obsolete, "Flint Ridge"), (1, active, "Cedar Harbor")]:
        history.write_memory(SOURCE, MemoryWrite(
            visibility="task", memory_type="task_state", slot_key="hometown", value=value, content=value,
            source_turn_id=source.turn_id, source_turn_seq=source.turn_seq, expected_version=version,
        ), task_state=True)
    assert history.inactive_source_turn_ids(SOURCE, [obsolete.turn_id]) == {obsolete.turn_id}
    foreign_task = SOURCE.model_copy(update={"task_id": "other-task"})
    foreign = recorded(history, "My hometown is Juniper Point.", scope=foreign_task)
    user = recorded(history, HOMETOWN, scope=QUESTION)
    future = recorded(history, "My hometown is Elm Falls.")

    prompt, before = follow_up(history, user, [clue, tangent, tail])

    assert history.visibility_checks == [(QUESTION, user.turn_seq, None)]
    assert not {obsolete.turn_id, future.turn_id, foreign.turn_id}.intersection(archived_ids(prompt))
    assert_untouched(prompt, before)


def test_as_of_mode_rejects_late_evidence_before_question_sequence(history):
    clue = recorded(history, UNNAMED)
    tangent = recorded(history, TANGENT)
    tail = recorded(history, TAIL)
    late = recorded(history, "My hometown is Cedar Harbor.")
    user = recorded(history, HOMETOWN, scope=QUESTION)

    assert user.turn_seq > late.turn_seq and late.created_at > tail.created_at
    prompt, before = follow_up(history, user, [clue, tangent, tail], route=RetrievalRoute("as_of", tail.created_at))

    assert history.visibility_checks == [(QUESTION, user.turn_seq, tail.created_at)]
    assert late.turn_id not in archived_ids(prompt)
    assert_untouched(prompt, before)


@pytest.mark.parametrize("enabled", [False, True])
def test_chat_feature_flag_controls_followup_and_evidence(tmp_path, monkeypatch, enabled):
    class Reader:
        async def stream(self, messages, *, tools, max_tokens):
            found = any("Cedar Harbor" in message["content"] for message in messages)
            yield LLMDelta(text="Cedar Harbor." if found else "The record does not name it.")

    config = Settings(sqlite_path=tmp_path / "chat.db", qdrant_path=tmp_path / "vectors", local_followup=enabled)
    app = create_app(config, llm=Reader(), start_worker=False)

    async def chat():
        async with app.router.lifespan_context(app):
            memory = app.state.memory
            ranked = [recorded(memory.repo, line) for line in (UNNAMED, TANGENT, TAIL)]
            answer = recorded(memory.repo, "My hometown is Cedar Harbor.")

            async def search_joint(scope, query, **kwargs):
                candidates = [turn_evidence(turn, "L3").model_copy(update={"rrf_score": 0.03 / (index + 1)})
                              for index, turn in enumerate(ranked)]
                return candidates, ranked, {}, {}

            monkeypatch.setattr(memory, "search_joint", search_joint)
            events = dict([event async for event in app.state.chat.events(QUESTION, HOMETOWN, read_only=True)])
            return events["done"], answer.turn_id

    result, answer_id = asyncio.run(chat())
    telemetry = result["telemetry"]
    assert result["assistant_turn"].content == ("Cedar Harbor." if enabled else "The record does not name it.")
    assert (telemetry.local_followup is not None) == enabled
    if enabled:
        assert telemetry.local_followup.triggered
    assert any(item.turn_id == answer_id and item.layer == "L3" for item in telemetry.injected) == enabled
