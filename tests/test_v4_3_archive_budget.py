import json

from memweave.core import budget
from memweave.core.budget import Assembler, TokenCounter
from memweave.schemas import Scope, SessionSummary, SummaryData, SummaryEntry

from test_v3_prompt import NOW, block, injected, turn


def assembler_with_history(user, history_budget=3450):
    counter = TokenCounter()
    scratch = Assembler(counter, 8192, 640).assemble(user, [], [], [], [], [], [])
    return Assembler(counter, history_budget + sum(scratch.telemetry.reserved.values()), 640)


def test_fifth_ranked_pair_borrows_budget_without_enlarging_the_tail(monkeypatch):
    user = turn("current", 50, "What did we record about the clothing?")
    assembler = assembler_with_history(user)
    head = [turn(f"head-{rank}", rank, "Archive details " * 40) for rank in range(1, 5)]
    companion = turn("fifth-source", 5, "The third item is a sapphire coat.")
    fifth = turn("fifth", 6, "I recorded that coat.", role="assistant")
    tail = turn("tail", 7, "Tail.")
    archive = [*head, head[0], fifth, tail]
    pairs = {fifth.turn_id: companion}

    control = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    with monkeypatch.context() as patch:
        patch.setattr(budget, "L3_TOP_EVIDENCE_SOFT_PERCENT", budget.L3_SOFT_PERCENT)
        assembler.add_archival(control, user, archive, {}, pairs=pairs)
    assert [item.turn_id for item in injected(control, "L3")] == [item.turn_id for item in head]

    trace = []
    prompt = assembler.assemble(user, [], [], [], [], [], [], trace=trace)
    assembler.add_archival(prompt, user, archive, {}, pairs=pairs)

    info = prompt.telemetry
    upper = max(info.quotas["L3"], info.history_budget * budget.L3_TOP_EVIDENCE_SOFT_PERCENT // 100)
    lower = assembler._soft_archive_budget(info)
    evidence = injected(prompt, "L3")
    assert [item.turn_id for item in evidence] == [item.turn_id for item in (*head, companion, fifth)]
    assert [(item.turn_id, item.content) for item in evidence[-2:]] == [
        (companion.turn_id, companion.content), (fifth.turn_id, fifth.content),
    ]
    assert lower < info.layers["L3"] <= upper
    # The tail would fit if it incorrectly inherited the first five slots' budget.
    tail_message, _, tail_cost, _ = assembler._archival_turn(tail, upper, language=prompt.language)
    assert tail_message and info.layers["L3"] + tail_cost <= upper
    assert [(event.turn_id, event.drop_reason, event.disposition) for event in trace[-3:]] == [
        (companion.turn_id, None, "selected"), (fifth.turn_id, None, "selected"),
        (tail.turn_id, "l3_budget_cap", "omitted"),
    ]


def test_65_percent_recovers_full_fifth_quote_after_55_percent_truncation(monkeypatch):
    user = turn("current", 50, "Which clothing item is still at the store?")
    assembler = assembler_with_history(user, history_budget=2970)
    head = [turn(f"head-{rank}", rank, "Archive details " * 40) for rank in range(1, 5)]
    quote = "I need to pick up the navy blue blazer from the dry cleaner."
    fifth = turn("fifth", 5, f"I was organizing my wardrobe today. {quote} I will be back after shopping.")
    sixth = turn("sixth", 6, "Unrelated tail.")

    baseline = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    with monkeypatch.context() as patch:
        patch.setattr(budget, "L3_TOP_EVIDENCE_SOFT_PERCENT", 55)
        assembler.add_archival(baseline, user, [*head, head[0], fifth, sixth], {})
    old_quote = next(item for item in injected(baseline, "L3") if item.turn_id == fifth.turn_id)
    assert fifth.turn_id in baseline.telemetry.truncated_turn_ids
    assert quote not in old_quote.content

    prompt = assembler.assemble(user, [], [], [], [], [], [], trace=[])
    assembler.add_archival(prompt, user, [*head, head[0], fifth, sixth], {})
    info = prompt.telemetry
    assert budget.L3_TOP_EVIDENCE_SOFT_PERCENT == 65
    assert budget.L3_SOFT_PERCENT == 45
    assert [item.turn_id for item in injected(prompt, "L3")] == [item.turn_id for item in (*head, fifth)]
    assert injected(prompt, "L3")[-1].content == fifth.content
    assert fifth.turn_id not in info.truncated_turn_ids
    assert info.layers["L3"] > info.history_budget * 55 // 100

    sixth_cost = assembler._archival_turn(sixth, budget.L3_RAW_TURN_CAP, language=prompt.language)[2]
    assert info.layers["L3"] + sixth_cost <= info.history_budget * 65 // 100
    assert info.evidence_trace[-1].turn_id == sixth.turn_id
    assert info.evidence_trace[-1].drop_reason == "l3_budget_cap"


def test_elastic_archive_respects_existing_core_working_summary_and_total_room():
    user = turn("current", 50, "What did we record about the clothing?")
    assembler = assembler_with_history(user, history_budget=2400)
    recent = [turn(f"working-{seq}", seq, f"Relevant working record {seq}. " * 20) for seq in range(10, 14)]
    summary = SessionSummary(
        **Scope.model_validate(user.model_dump()).model_dump(),
        summary_json=SummaryData(confirmed_facts=[SummaryEntry(text="Already in the summary.", source_turn_id="prior", source_turn_seq=2)]),
        covered_until_turn_seq=2, version=1, updated_at=NOW,
    )
    trace = []
    prompt = assembler.assemble(user, [block({"clothing": "The coat color is sapphire."})],
                                recent, [], [], [], [], summary=summary, trace=trace)
    info = prompt.telemetry
    original_layers = {layer: info.layers[layer] for layer in ("L0", "L1", "L2")}
    original_messages = (list(prompt.core), list(prompt.working), list(prompt.summary))
    original_sources = list(info.injected)
    free = info.history_budget - sum(info.layers.values())
    assert all(original_layers.values())
    assert 0 < free < info.history_budget * budget.L3_TOP_EVIDENCE_SOFT_PERCENT // 100

    archive = [turn(f"older-{seq}", seq, f"Clothing evidence {seq}. " * 35) for seq in range(1, 8)]
    assembler.add_archival(prompt, user, archive, {})

    assert (prompt.core, prompt.working, prompt.summary) == original_messages
    assert {layer: info.layers[layer] for layer in original_layers} == original_layers
    assert info.injected[:len(original_sources)] == original_sources
    assert 0 < info.layers["L3"] == sum(map(assembler.count.message, prompt.archival)) <= free
    assert sum(info.layers.values()) <= info.history_budget
    assert any(event.drop_reason == "l3_budget_cap" for event in trace)


def test_explicit_history_can_use_full_budget_beyond_rank_five():
    user = turn("current", 50, "Please quote the exact wording.")
    assembler = assembler_with_history(user)
    originals = [turn(f"quoted-{seq}", seq, f"Exact archive quote number {seq}. " * 12) for seq in range(1, 7)]
    prompt = assembler.assemble(user, [], [], [], [], [], [])

    assembler.add_archival(prompt, user, originals, {}, allow_full_budget=True)

    info = prompt.telemetry
    frames = [json.loads(message["content"].split("\n", 1)[1]) for message in prompt.archival]
    assert [(row["turn_id"], row["content"]) for row in frames] == [(row.turn_id, row.content) for row in originals]
    assert not info.truncated_turn_ids
    assert info.history_budget * budget.L3_TOP_EVIDENCE_SOFT_PERCENT // 100 < info.layers["L3"] <= info.history_budget
