import pytest

from memweave.core.budget import Assembler, L3_COMPACT_CAP, L3_COMPACT_TAIL_CAP, TokenCounter

from test_v3_prompt import injected, memory, turn


def _stage():
    user = turn("u", 50, "What is the requested release evidence?")
    assembler = Assembler(TokenCounter(), 4096, 640)
    return user, assembler, assembler.assemble(user, [], [], [], [], [], [], trace=[])


def _sized_turn(assembler, prompt, turn_id, seq, cost, *, suffix="."):
    short = turn(turn_id, seq, suffix)
    frame_cost = assembler._archival_turn(short, 4096, allow_truncate=False, language=prompt.language)[2]
    assert frame_cost <= cost
    return turn(turn_id, seq, "x" * (cost - frame_cost) + suffix)


def _packed(prompt):
    return {item.turn_id: item.content for item in injected(prompt, "L3")}


@pytest.mark.parametrize("extra", [80, 81])
def test_compact_borrow_is_bounded_at_eighty_exact_tokens(extra):
    user, assembler, prompt = _stage()
    head = [_sized_turn(assembler, prompt, f"p{index}", index, cost)
            for index, cost in enumerate((150, 140, 140, 135, 130), 1)]
    sixth = _sized_turn(assembler, prompt, "f", 10, 50 + extra)
    adjacent = _sized_turn(assembler, prompt, "n", 9, 140)

    assembler.add_archival(prompt, user, [*head, sixth], {}, compact=True, adjacent_turns={"f": [adjacent]})

    assert (L3_COMPACT_CAP, L3_COMPACT_TAIL_CAP) == (900, 740)
    expected = [*head, adjacent, sixth] if extra == 80 else head
    assert list(_packed(prompt).items()) == [(item.turn_id, item.content) for item in expected]
    if extra == 80:
        assert prompt.telemetry.layers["L3"] == 965
    assert sum(prompt.telemetry.layers.values()) <= prompt.telemetry.history_budget
    assert not prompt.telemetry.truncated_turn_ids


def test_compact_borrow_does_not_relax_the_single_turn_cap():
    user, assembler, prompt = _stage()
    head = [_sized_turn(assembler, prompt, f"p{index}", index, cost)
            for index, cost in enumerate((140, 145, 130), 1)]
    oversized = _sized_turn(assembler, prompt, "f", 10, 365, suffix="This long tail cannot borrow.")
    adjacent = _sized_turn(assembler, prompt, "n", 9, 140)

    assembler.add_archival(prompt, user, [*head, oversized], {}, compact=True, adjacent_turns={"f": [adjacent]})

    assert "f" in prompt.telemetry.truncated_turn_ids
    assert _packed(prompt)["f"] != oversized.content
    assert next(event for event in prompt.telemetry.evidence_trace if event.turn_id == "f").drop_reason == "l3_budget_cap"


@pytest.mark.parametrize(("head_cost", "keep_tail"), [(135, True), (150, False)])
def test_compact_sixth_turn_borrows_only_when_tail_has_positive_room(head_cost, keep_tail):
    user, assembler, prompt = _stage()
    head = [_sized_turn(assembler, prompt, f"p{index}", index, head_cost) for index in range(1, 6)]
    tail = _sized_turn(assembler, prompt, "t", 7, 140)
    adjacent = _sized_turn(assembler, prompt, "n", 9, 140)

    assembler.add_archival(prompt, user, [*head, head[0], tail], {}, compact=True,
                           adjacent_turns={"p1": [adjacent]})

    assert _packed(prompt).get("t") == (tail.content if keep_tail else None)
    assert "t" not in prompt.telemetry.truncated_turn_ids
    assert next(event for event in prompt.telemetry.evidence_trace if event.turn_id == "t").drop_reason == (
        None if keep_tail else "l3_budget_cap"
    )


def test_compact_archived_memory_does_not_borrow_raw_turn_allowance():
    user, assembler, prompt = _stage()
    archived = memory("selection", "A recorded choice.", turn("s", 7, "Original record."), kind="fact")
    _, _, control = _stage()
    assembler.add_archival(control, user, [archived], {}, compact=True)
    primary_usage = 745 - control.telemetry.layers["L3"] + 50
    head = [_sized_turn(assembler, prompt, "p1", 1, primary_usage // 2),
            _sized_turn(assembler, prompt, "p2", 2, primary_usage - primary_usage // 2)]
    neighbor = _sized_turn(assembler, prompt, "n", 3, 130)

    assembler.add_archival(prompt, user, [*head, archived], {}, compact=True, adjacent_turns={"p2": [neighbor]})

    assert archived.memory_id not in {item.memory_id for item in injected(prompt, "L3")}
    assert next(event for event in prompt.telemetry.evidence_trace if event.memory_id == archived.memory_id).drop_reason == (
        "l3_budget_cap"
    )


@pytest.mark.parametrize(("borrowed", "neighbor_cost"), [(21, 140), (1, 125)])
def test_ordinary_neighbor_room_increases_by_actual_borrow_only(borrowed, neighbor_cost):
    user, assembler, prompt = _stage()
    head = [_sized_turn(assembler, prompt, f"p{index}", index, 155) for index in range(1, 5)]
    fifth = _sized_turn(assembler, prompt, "f", 8, 125 + borrowed)
    older = _sized_turn(assembler, prompt, "o", 7, neighbor_cost)
    later = _sized_turn(assembler, prompt, "l", 9, 125)

    assembler.add_archival(prompt, user, [*head, fifth], {}, compact=True,
                           adjacent_turns={"f": [later, older]})

    assert list(_packed(prompt).items()) == [(item.turn_id, item.content) for item in [*head, older, fifth]]
    assert prompt.telemetry.layers["L3"] == 745 + borrowed + neighbor_cost
    assert not prompt.telemetry.truncated_turn_ids


def test_ordinary_compact_neighbors_use_supplied_anchor_order():
    user, assembler, prompt = _stage()
    anchor = _sized_turn(assembler, prompt, "a", 10, 175)
    head = [_sized_turn(assembler, prompt, f"p{index}", index, 175) for index in range(1, 4)]
    older = _sized_turn(assembler, prompt, "o", 9, 130)
    lower = _sized_turn(assembler, prompt, "l", 4, 130)

    assembler.add_archival(prompt, user, [anchor, *head], {}, compact=True,
                           adjacent_turns={"p3": [lower], "a": [older]})

    assert _packed(prompt)["l"] == lower.content
    assert "o" not in _packed(prompt)
    assert prompt.telemetry.layers["L3"] == 830


@pytest.mark.parametrize("fits", [True, False])
def test_backreference_and_bridge_get_atomic_priority_over_ordinary_neighbors(fits):
    user, assembler, prompt = _stage()
    older = _sized_turn(assembler, prompt, "o", 1, 130, suffix="Photo.")
    bridge = _sized_turn(assembler, prompt, "b", 2, 138, suffix="Recent photo?")
    anchor = _sized_turn(assembler, prompt, "a", 3, 150, suffix="It was yesterday.")
    ordinary = _sized_turn(assembler, prompt, "n", 4, 140)
    other = _sized_turn(assembler, prompt, "s", 5, 150)
    fillers = [_sized_turn(assembler, prompt, "c", 6, 210),
               _sized_turn(assembler, prompt, "d", 7, 210 if fits else 230)]

    assembler.add_archival(prompt, user, [anchor, other, *fillers], {}, compact=True,
                           adjacent_turns={other.turn_id: [ordinary], anchor.turn_id: [bridge, older]},
                           backreference_turn_ids={older.turn_id})

    entries = _packed(prompt)
    if fits:
        assert list(entries) == ["o", "b", "a", "s", "c", "d"]
        assert entries["o"] == older.content and entries["b"] == bridge.content
        assert prompt.telemetry.layers["L3"] == 988
    else:
        assert "o" not in entries
        assert any(event.turn_id == "o" and event.drop_reason == "l3_budget_cap"
                   for event in prompt.telemetry.evidence_trace)
        assert prompt.telemetry.layers["L3"] <= L3_COMPACT_CAP


def test_bridge_allowance_is_not_available_to_ordinary_neighbors():
    user, assembler, prompt = _stage()
    older = _sized_turn(assembler, prompt, "o", 1, 130, suffix="Photo.")
    bridge = _sized_turn(assembler, prompt, "b", 2, 138, suffix="Recent photo?")
    anchor = _sized_turn(assembler, prompt, "a", 3, 150, suffix="It was yesterday.")
    ordinary = _sized_turn(assembler, prompt, "n", 4, 140)
    head = [_sized_turn(assembler, prompt, f"p{index}", index, 150) for index in range(5, 8)]

    assembler.add_archival(prompt, user, [anchor, *head], {}, compact=True,
                           adjacent_turns={"a": [ordinary, bridge, older]}, backreference_turn_ids={"o"})

    assert list(_packed(prompt)) == ["o", "b", "a", "p5", "p6", "p7"]
    assert prompt.telemetry.layers["L3"] == 868


def test_existing_bridge_does_not_grant_extra_room_for_antecedent_alone():
    user, assembler, prompt = _stage()
    older = _sized_turn(assembler, prompt, "o", 1, 130, suffix="Photo.")
    bridge = _sized_turn(assembler, prompt, "b", 2, 130, suffix="Recent?")
    anchor = _sized_turn(assembler, prompt, "a", 3, 150, suffix="It was yesterday.")
    head = [_sized_turn(assembler, prompt, f"p{index}", index, 260) for index in range(4, 6)]

    assembler.add_archival(prompt, user, [anchor, bridge, *head], {}, compact=True,
                           adjacent_turns={"a": [bridge, older]}, backreference_turn_ids={"o"})

    assert list(_packed(prompt)) == ["a", "b", "p4", "p5"]
    assert "o" not in _packed(prompt)
    assert any(event.turn_id == "o" and event.drop_reason == "l3_budget_cap" for event in prompt.telemetry.evidence_trace)


def test_backreference_does_not_bypass_scope_for_a_bridge():
    user, assembler, prompt = _stage()
    older = turn("o", 1, "A photo of a quiet street.")
    wrong_bridge = turn("b", 2, "Was this photo taken today?", task="foreign-task")
    anchor = turn("a", 3, "It was yesterday.")

    assembler.add_archival(prompt, user, [anchor], {}, compact=True,
                           adjacent_turns={anchor.turn_id: [older, wrong_bridge]},
                           backreference_turn_ids={older.turn_id})

    assert list(_packed(prompt)) == ["a"]
    assert {(event.turn_id, event.drop_reason) for event in prompt.telemetry.evidence_trace} >= {
        ("o", "bridge_not_available"), (None, "scope_guard"),
    }
