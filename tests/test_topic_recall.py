"""Speaker and topic recovery uses authorized source text and retains the original candidate budget."""
from datetime import timedelta

import pytest

from memweave.core.budget import Assembler, L3_COMPACT_CAP, L3_PRIMARY_UNTRUNCATE_SLACK, TokenCounter, turn_evidence
from memweave.core.event_retrieval import EventHit, session_hits
from memweave.core.topic_recall import (
    TOPIC_ANCHORS, TOPIC_RADIUS, TOPIC_SLOTS, TopicMatch, TopicRanker, replace_topics, topic_plan,
)
from memweave.core.topic_selection import _diverse, choose_quotes
from memweave.storage.sqlite_store import SQLiteRepository

from test_joint_retrieval import SCOPE
from test_storage_contract import authority, pg_authority  # noqa: F401
from test_v3_prompt import turn


@pytest.fixture
def repo(tmp_path):
    store = SQLiteRepository(tmp_path / "topics.db")
    store.initialize()
    yield store
    store.close()


def say(store, sid, text, name="Rin"):
    return store.append_user_turn(
        SCOPE.model_copy(update={"session_id": sid}),
        f"[Recorded session date: Tuesday; original speaker: {name}]\n{text}", 25,
    )


def evidence(t, score=.001):
    return turn_evidence(t, "L3").model_copy(update={"rerank_score": score})


def test_anchors_bound_sessions_and_do_not_count_name_or_header_as_topic(repo):
    pool = [say(repo, str(i), "Hello Rin.") for i in range(TOPIC_ANCHORS + 6)]
    ranker = TopicRanker("What causes does Rin support?", pool)
    assert len(ranker.anchors()) == TOPIC_ANCHORS
    assert len({t.session_id for t in ranker.anchors()}) == TOPIC_ANCHORS
    empty = say(repo, "0", "Hello Rin.")
    assert not ranker.matches([EventHit(empty, pool[0].turn_id, 0)])


def test_topic_windows_respect_scope_eligibility_and_speaker(authority):
    seed = say(authority, "intro", "I care about education and infrastructure.")
    anchor = say(authority, "visit", "Rin, what else happened?", "Kim")
    eligible = say(authority, "visit", "I spoke about education reform and public infrastructure.")
    blocker = say(authority, "visit", "Education and infrastructure.")
    wrong = say(authority, "visit", "My education and infrastructure projects.", "Kim")
    elsewhere = say(authority, "another", "Education and infrastructure.")
    later = say(authority, "visit", "Education and infrastructure are important.")
    pool = [seed, anchor]
    ranker = TopicRanker("What causes does Rin support?", pool)
    raw = {t.turn_id: t for t in pool}
    hits = session_hits(
        authority, SCOPE, [evidence(t) for t in ranker.anchors()], raw, ranker.query, "as_of",
        later.created_at - timedelta(microseconds=1), later.turn_seq, {blocker.turn_id}, lambda _: 0,
        radius=TOPIC_RADIUS, max_anchors=TOPIC_ANCHORS,
    )
    assert {hit.turn.turn_id for hit in hits} == {eligible.turn_id, wrong.turn_id}
    matches = ranker.matches([*hits, *hits, EventHit(elsewhere, anchor.turn_id, 0)])
    assert [item.turn for item in matches] == [eligible]
    assert matches[0].support_id == seed.turn_id


def test_weak_tail_replacement_respects_direct_hits_and_fixed_budget(repo):
    seed = say(repo, "main", "I build solar panels for schools.")
    anchor = say(repo, "project", "Where did you install them?", "Kim")
    pool = [seed, anchor, *(say(repo, str(i), "Small talk") for i in range(22))]
    direct = say(repo, "side", "I support these projects.")
    pool.append(direct)
    target = say(repo, "project", "We installed solar panels on the roof.")
    raw = {t.turn_id: t for t in pool}
    ranked = list(map(evidence, pool))
    ranked[-2] = evidence(pool[-2], .9)
    head = [*ranked[:3], ranked[-3]]
    keep = {ranked[-4].turn_id}
    query = "What causes does Rin support?"
    assert not topic_plan(query.replace("Rin", "Rina"), ranked, head, raw, keep)
    assert not topic_plan(query, ranked, head, raw, set(raw))
    ranker, slots = topic_plan(query, ranked, head, raw, keep)
    assert len(slots) <= TOPIC_SLOTS
    assert all(16 <= i < len(pool) - 4 for i in slots)
    trace = []
    matches = ranker.matches([EventHit(target, anchor.turn_id, .8)])
    replace_topics(ranked, raw, slots, matches, trace)
    assert len(ranked) == len(pool) == len({v.turn_id for v in ranked})
    assert set(v.turn_id for v in head).issubset(v.turn_id for v in ranked)
    assert ranked[slots[0]].turn_id == target.turn_id
    assert ranked[slots[0]].rerank_score is None
    assert trace[0].drop_reason == "topic_replaced" and trace[1].paired_turn_id == anchor.turn_id


def test_shared_caption_has_to_be_supported_by_a_statement(repo):
    query = "What subjects have Rin and Kim both painted?"
    other = say(repo, "intro", "I like drawing.")
    seed = say(repo, "first", "I painted this. [Shared image caption: a lighthouse]", "Kim")
    anchor = say(repo, "next", "Your lighthouse is amazing!", "Kim")
    plain = say(repo, "next", "Take a look. [Shared image caption: a lighthouse]")
    valid = say(repo, "next", "I painted this yesterday. [Shared image caption: a lighthouse]")
    ranker = TopicRanker(query, [seed, anchor, other])
    matches = ranker.matches([EventHit(t, anchor.turn_id, 0) for t in (valid, plain)])
    assert [m.turn for m in matches] == [valid]


@pytest.mark.parametrize("first,second", [("Dana", "Iris"), ("Iris", "Dana"), ("Alix", "Sol")])
@pytest.mark.parametrize("subject", ["ceramic tiles", "lunar eclipses", "wetland habitats"])
def test_recall_and_selection_transfer_across_people_and_topics(repo, first, second, subject):
    query = f"What research interests does {first} have?"
    lead = say(repo, "main", f"I research {subject} outside of work.", first)
    anchor = say(repo, "library", "Did you finish the course?", second)
    unrelated = say(repo, "other", "Lunch was excellent.", second)
    filler = say(repo, "unrelated", "We travelled by train.", second)
    wrong = say(repo, "library", f"I research {subject} every day.", second)
    correct = say(repo, "library", f"My survey of {subject} was published last month.", first)
    pool = [lead, anchor, unrelated, filler, *(say(repo, str(i), "We met yesterday.", second) for i in range(20))]
    raw = {t.turn_id: t for t in pool}
    ranked = [evidence(t) for t in pool]
    head = ranked[:4]
    ranker, slots = topic_plan(query, ranked, head, raw, set())
    matches = ranker.matches([EventHit(t, anchor.turn_id, 0) for t in (wrong, correct)])
    assert [m.turn for m in matches] == [correct]
    selected = replace_topics(ranked, raw, slots, matches, None)
    frozen = [e.model_dump() for e in ranked]
    chosen = choose_quotes(query, ranked, head, raw, {}, ranker, selected, set())
    assert [e.turn_id for e in chosen] == [lead.turn_id, anchor.turn_id, unrelated.turn_id, correct.turn_id]
    assert frozen == [e.model_dump() for e in ranked]
    assert choose_quotes(query, ranked, head, raw, {}, ranker, selected, {filler.turn_id}) == head


def test_marginal_relevance_favors_a_different_account_over_an_echo(repo):
    seed = say(repo, "start", "I work with ceramic tiles.")
    a = say(repo, "a", "Installing ceramic tiles requires careful planning.")
    echo = say(repo, "b", "Installing ceramic tiles requires careful planning.")
    new = say(repo, "c", "Ceramic tiles are popular in historic houses.")
    ranker = TopicRanker("What activities does Rin enjoy?", [seed])
    matches = [TopicMatch(t, seed.turn_id, score, seed.turn_id, 2, True)
               for t, score in ((a, 1.), (echo, .99), (new, .9))]
    assert _diverse(matches, [seed], ranker) == [a, new]
    assert _diverse(matches[:2], [seed], ranker) == [a]


def test_shared_topic_requires_independent_accounts_and_keeps_paired_context(repo):
    query = "What activities have Rin and Kim both tried?"
    seed = say(repo, "s", "I tried glass bead making.", "Kim")
    anchor = say(repo, "t", "What was it like?", "Rin")
    filler = [say(repo, "chat", text, "Kim") for text in ("Where?", "Near the lake.")]
    fact = say(repo, "t", "I enjoyed glass bead making last month.", "Rin")
    pool = [seed, anchor, *filler]
    ranker = TopicRanker(query, pool)
    hits = ranker.matches([EventHit(fact, anchor.turn_id, 0)])
    assert hits
    raw = {t.turn_id: t for t in [*pool, fact]}
    ranked = list(map(evidence, raw.values()))
    head = ranked[:4]
    assert choose_quotes(query, ranked, head, raw, {}, ranker, hits, set()) == head


@pytest.mark.parametrize("names", [("Rin", "Kim"), ("Kim", "Rin")])
def test_counterparty_precedes_same_speaker_repetition_in_a_tight_prefix(repo, names):
    first, other = names
    query = f"What activities have {first} and {other} both tried?"
    lead = say(repo, "original", "I tried glass bead making last week.", other)
    anchor = say(repo, "second", "What happened?", first)
    control = say(repo, "planning", "I have more plans.", first)
    echo = say(repo, "same", "I mentioned glass bead making to you.", first)
    witness = say(repo, "witness", "I tried glass bead making during my holiday.", other)
    weak = say(repo, "weak", "Thanks for the update.", first)
    fact = say(repo, "second", "I tried glass bead making last week, too.", first)
    pool = [lead, anchor, control, echo, witness, weak]
    ranker = TopicRanker(query, pool)
    matches = ranker.matches([EventHit(fact, anchor.turn_id, 0)])
    raw = {t.turn_id: t for t in [*pool, fact]}
    ranked = list(map(evidence, raw.values()))
    head = ranked[:-1]
    result = choose_quotes(query, ranked, head, raw, {}, ranker, matches, set())
    ids = [v.turn_id for v in result]
    assert len(ids) == len(head) == len(set(ids))
    assert ids.index(witness.turn_id) < ids.index(echo.turn_id)
    assert fact.turn_id in ids[:4]


def test_compact_repair_preserves_an_earlier_quote_and_accounts_for_all_tokens(monkeypatch):
    from memweave.core import budget

    counter = TokenCounter()
    assembler = Assembler(counter, 8192, 512, compact_events=True, compact_replies=True)
    current = turn("now", 20, "What did we discuss?")
    a, b = [turn(str(i), i, "A useful line. " * n) for i, n in [(1, 18), (2, 16)]]
    # Use measured message costs so this exercises the boundary even when serialization changes.
    full = [assembler._archival_turn(t, 2000, language="en")[2] for t in (a, b)]
    monkeypatch.setattr(budget, "L3_RAW_TURN_CAP", full[1] - 10)
    monkeypatch.setattr(budget, "L3_COMPACT_CAP", 2 * (full[1] - 10) + 12)
    prompt = assembler.assemble(current, [], [], [], [], [], [], trace=[])
    assembler.add_archival(prompt, current, [a, b], {}, compact=True)
    info = prompt.telemetry
    assert "1" in info.truncated_turn_ids and "2" not in info.truncated_turn_ids
    assert {v.turn_id for v in info.injected} == {"1", "2"}
    assert info.layers["L3"] == sum(counter.message(v) for v in prompt.archival)
    assert info.layers["L3"] <= budget.L3_COMPACT_CAP


@pytest.mark.parametrize("repetitions, fits", [(24, True), (90, False)])
def test_specific_reply_only_reclaims_budget_for_a_clear_winner(repetitions, fits):
    query = "Can you remind me what you recommended for my pottery workshop?"
    original = turn("q", 1, "I want to make a bowl.")
    response = turn("a", 2, "Workshop notes. " * repetitions, role="assistant")
    second = turn("q2", 3, "What else?")
    backup = turn("a2", 4, "Possibly woodwork.", role="assistant")
    current = turn("now", 5, query)
    raw = {t.turn_id: t for t in [original, response, second, backup]}
    pairs = {"a": original, "a2": second}
    tied = [evidence(response, .95), evidence(backup, .94)]
    assert choose_quotes(query, tied, tied, raw, pairs, None, [], set()) == tied
    clear = [tied[0], evidence(backup, .02)]
    chosen = choose_quotes(query, clear, clear, raw, pairs, None, [], set())
    assert chosen == clear[:1]
    for enabled in (False, True):
        counter = TokenCounter()
        assembler = Assembler(counter, 8192, 512, compact_events=True, compact_replies=enabled)
        prompt = assembler.assemble(current, [], [], [], clear, [], [], trace=[])
        assembler.add_archival(prompt, current, [response], {}, pairs=pairs, compact=True)
        info = prompt.telemetry
        assert ("a" not in info.truncated_turn_ids) == (enabled and fits)
        assert info.layers["L3"] <= L3_COMPACT_CAP + L3_PRIMARY_UNTRUNCATE_SLACK
        assert info.layers["L3"] == sum(counter.message(v) for v in prompt.archival)
