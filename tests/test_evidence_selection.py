"""Coverage of intent, selection and packing, without benchmark examples."""

import pytest

from memweave.core.budget import Assembler, TokenCounter, turn_evidence
from memweave.core.event_retrieval import expand_pool, session_hits
from memweave.core.evidence_selection import prioritize_user_sources, question_focus, user_supplements
from memweave.storage.sqlite_store import SQLiteRepository
from test_joint_retrieval import SCOPE


@pytest.fixture
def repo(tmp_path):
    db = SQLiteRepository(tmp_path / "focus.db")
    db.initialize()
    try:
        yield db
    finally:
        db.close()


@pytest.mark.parametrize("question,expected", [
    ("How many projects did I finish?", "personal"),
    ("我一共去过几个公园？", "personal"),
    ("Can you suggest a trail for my summer trip?", "preference"),
    ("给我推荐一个周末去处。", "preference"),
    ("Which route did you recommend to me?", "reply"),
    ("你之前建议过哪些路线？", "reply"),
    ("What was the order of the errands I ran?", "personal"),
    ("How many towns did the courier visit?", None),
    ("Status update", None),
    ("我一共去过几个公园？" * 80, None),
])
def test_focus_is_question_specific(question, expected):
    assert question_focus(question) == expected


def pair(repo, source, score=0.01, dense=2):
    user = repo.append_user_turn(SCOPE, source, 10)
    reply = repo.append_user_turn(SCOPE, "Here are some options. " * 24, 135).model_copy(update={"role": "assistant"})
    match = turn_evidence(user, "L3").model_copy(update={"dense_rank": dense, "rerank_score": 0.015})
    item = turn_evidence(reply, "L3").model_copy(update={
        "paired_candidate": match, "paired_turn_id": user.turn_id, "rerank_score": score,
    })
    return item, user, reply


def test_supplements_recover_user_channel_without_mutating_ranked_pool(repo):
    item, person, answer = pair(repo, "I joined another committee in February.")
    raw = {answer.turn_id: answer}
    initial = []
    for index in range(4):
        t = repo.append_user_turn(SCOPE, f"Earlier discussion {index}", 6)
        raw[t.turn_id] = t
        initial.append(turn_evidence(t, "L3"))
    ranked = [*initial, item]
    original = [e.model_dump() for e in ranked]
    pairs = {answer.turn_id: person}

    def select(focus="personal", limit=6, top=0.12):
        return user_supplements(ranked, initial, raw, pairs, focus, limit=limit, top=top)

    assert select() == [item]
    assert not select(limit=4) and not select("reply") and not select(top=0.99)
    assert [e.model_dump() for e in ranked] == original
    assert not user_supplements(ranked, initial, raw, {}, "personal", limit=6, top=0.12)
    assert not user_supplements(ranked, ranked, raw, pairs, "personal", limit=6, top=0.12)
    assert not user_supplements(ranked, initial, raw, {answer.turn_id: person.model_copy(update={"turn_id": "invalid"})},
                                "personal", limit=6, top=0.12)


def test_explicit_preferences_receive_space_when_only_one_slot_remains(repo):
    first, plain, a = pair(repo, "We visited the coast.", dense=4)
    second, preference, b = pair(repo, "I prefer small towns outside the city.", dense=7)
    raw = {a.turn_id: a, b.turn_id: b}
    result = user_supplements([first, second], [], raw, {a.turn_id: plain, b.turn_id: preference},
                              "preference", limit=1, top=0.3)
    assert result == [second]


def test_user_match_can_displace_only_a_weak_supplement(repo):
    matched, user, reply = pair(repo, "I renewed twice.", dense=2)
    raw = {reply.turn_id: reply}
    ranked = []
    for i in range(8):
        turn = repo.append_user_turn(SCOPE, f"General discussion {i}.", 6)
        raw[turn.turn_id] = turn
        ranked.append(turn_evidence(turn, "L3"))
    ranked.append(matched)
    original = [*ranked[:3], ranked[7]]

    def select(protected):
        return prioritize_user_sources(ranked, original, raw, {reply.turn_id: user}, "personal",
                                       protected=protected, limit=4, top=0.3)

    assert select(4) == (original, set())
    new, added = select(3)
    assert new[:3] == original[:3] and new[3:] == [matched]
    assert added == {reply.turn_id}
    assert original[-1] is ranked[7]


def test_dates_in_unrelated_sessions_do_not_override_relevant_user_matches(repo):
    item, user, reply = pair(repo, "I paid in cash.", dense=5)
    raw = {reply.turn_id: reply}
    for i in range(7):
        t = repo.append_user_turn(SCOPE, f"Discussion {i}.", 5)
        raw[t.turn_id] = t
    unrelated = repo.append_user_turn(SCOPE.model_copy(update={"session_id": "other"}), "On January 1 I left.", 8)
    ranked = [turn_evidence(t, "L3") for t in list(raw.values())[1:]]
    raw[unrelated.turn_id] = unrelated
    ranked.extend([turn_evidence(unrelated, "L3"), item])
    extra = user_supplements(ranked, ranked[:3], raw, {reply.turn_id: user}, "personal", limit=6, top=0.2)
    assert extra == [item]


def test_packing_preserves_speaker_and_past_answer_when_requested(repo):
    row, user, reply = pair(repo, "I prefer smaller groups.", score=0.02)
    others = [repo.append_user_turn(SCOPE, f"More context {i}", 4) for i in range(2)]
    entries = [reply, *others]
    pairs = {reply.turn_id: user}

    def pack(question, enabled):
        current = repo.append_user_turn(SCOPE, question, 10)
        assembler = Assembler(TokenCounter(calibrated=True), 8192, 1024, compact_events=enabled)
        prompt = assembler.assemble(current, [], [], [], [row], [], [], trace=[])
        assembler.add_archival(prompt, current, entries, {}, pairs=pairs, compact=True)
        assert sum(prompt.telemetry.layers.values()) <= prompt.telemetry.history_budget
        return {e.turn_id: e.content for e in prompt.telemetry.injected}

    focused = pack("Can you suggest a tour?", True)
    assert user.turn_id in focused and reply.turn_id not in focused
    assert reply.turn_id in pack("Can you suggest a tour?", False)
    recalled = pack("What did you suggest on our previous chat?", True)
    assert recalled[reply.turn_id] == reply.content and user.turn_id in recalled
    assert entries == [reply, *others]


def test_dialogue_answer_bonus_keeps_candidate_order_and_disappears_when_excluded(repo):
    def utterance(speaker, body):
        return repo.append_user_turn(SCOPE, f"[Recorded session date: Friday; original speaker: {speaker}]\n{body}", 15)

    question = utterance("Uma", "Where will you go?\n[Shared image caption: an island]")
    reply = utterance("Ren", "The old bridge.")
    raw = {question.turn_id: question}
    ranked = [turn_evidence(question, "L3")]

    def hits(query, exclude=None):
        return session_hits(repo, SCOPE, ranked, raw, query, "current", None, None, exclude or set(), lambda _: 0)

    [named] = hits("Where will Ren go?")
    [other] = hits("Where will Uma go?")
    assert named.named_reply and not other.named_reply
    [different_name] = hits("Where will Renee go?")
    assert not different_name.named_reply
    assert not hits("Where will Ren go?", {reply.turn_id})
    weights = expand_pool(ranked, [named], raw, None)
    assert weights[reply.turn_id] > named.weight
    assert [e.turn_id for e in ranked] == [question.turn_id, reply.turn_id]
    assert ranked[-1].rerank_score is None
