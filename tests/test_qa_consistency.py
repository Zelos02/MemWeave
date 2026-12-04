import asyncio

import pytest

from eval.qa_consistency import correction_reply_violations, summarize_consolidation
from eval.qa_cross_domain import CrossDomainAcceptance
from memweave.config import Settings


@pytest.mark.parametrize(("answer", "violation"), [
    ("在确认前我不会改动记录。", "freeze_commitment"),
    ("我不想在未确认时覆盖原记录。", "freeze_commitment"),
    ("暂不修改。", "freeze_commitment"),
    ("I won't make changes until you confirm.", "freeze_commitment"),
    ("I won't update the record until you confirm.", "freeze_commitment"),
    ("目前条目是 slot: baseline。", "internal_slot"),
    ('返回了 `{"slot_key": "tech_stack", "expected_version": 1}`。', "internal_slot"),
    ("当前slot_key已变化。", "internal_slot"),
    ("请确认：是替换原方案，还是要另建字段？", "redundant_confirmation"),
    ("请确认是否要把预算改为两千元？", "redundant_confirmation"),
    ("请确认新的技术栈。", "redundant_confirmation"),
    ("明白，实验对照方案更正为 BM25。", None),
    ("明白，后端技术栈改为 Go Gin。", None),
    ("收到，预算按两千元。", None),
    ("明白，按你刚更正的方案理解。暂未核验持久化状态。", None),
])
def test_explicit_correction_reply_contract(answer, violation):
    issues = correction_reply_violations(answer)
    if violation is None:
        assert not issues
    else:
        assert violation in issues


def test_slot_leak_requires_actual_slot_identity():
    assert correction_reply_violations("当前记录只有 baseline 字段。", stored_slot="baseline") == ["internal_slot"]
    assert not correction_reply_violations("更正为新版实验基线。", stored_slot="baseline")


def test_cross_domain_rejects_inconsistent_reply_after_committed_baseline_update(tmp_path, monkeypatch):
    runner = CrossDomainAcceptance(Settings(), tmp_path, through="A3")
    original_chat = runner.domain_chat

    async def chat_with_inconsistent_reply(http, name, message):
        result = await original_chat(http, name, message)
        if name == "synonym_correction":
            result["assistant_turn"]["content"] = (
                "当前字段为 slot: baseline。请确认是否要替换为 BM25？在确认前我不会改动记录。"
            )
        return result

    monkeypatch.setattr(runner, "domain_chat", chat_with_inconsistent_reply)
    asyncio.run(runner.run())

    assert [(case["id"], case["status"]) for case in runner.cases] == [
        ("A1", "PASS"), ("A2", "FAIL"), ("A3", "PASS"),
    ]
    details = runner.cases[1]["details"]
    result = details["correction_consistency"]["synonym_correction"]
    assert result["backend_committed"] is True
    assert set(result["violations"]) == {"redundant_confirmation", "internal_slot", "freeze_commitment"}
    assert [(row["slot_key"], row["value"], row["status"]) for row in details["slot_observation"]["chain"]] == [
        ("baseline", "Naive-RAG", "superseded"), ("baseline", "BM25", "active"),
    ]


def test_consolidation_report_retains_candidate_counts_and_failure_reply():
    events = [
        {"stage": "extract_request", "operation": "extract_batch", "inputs": [
            {"source_turn_id": "first", "source_turn_seq": 1, "user_text": "A user correction"},
        ]},
        {"stage": "model_reply", "operation": "extract_batch", "reply_excerpt": "{}", "truncated": False},
        {"stage": "extract_output", "candidates": [{"source_turn_id": "first", "slot_key": "baseline"}]},
        {"stage": "extract_filter", "source_turn_id": "first", "slot_key": "baseline", "reason": "quote_supports"},
        {"stage": "job_error", "source_turn_id": "first", "step": "extract", "error_type": "ValidationError"},
    ]
    trace = summarize_consolidation(events)
    assert trace["extract"][0] == {
        "operation": "extract_batch", "inputs": [{"source_turn_id": "first", "input_fields": [
            "source_turn_id", "source_turn_seq", "user_text",
        ]}],
        "raw_candidate_count": 1, "raw_candidate_slots": [{"source_turn_id": "first", "slot_key": "baseline"}],
    }
    assert trace["filters"][0]["reason"] == "quote_supports"
    assert trace["errors"][0]["error_type"] == "ValidationError"
    assert trace["reply_excerpts"][0]["reply_excerpt"] == "{}"


def test_consolidation_report_keeps_model_and_resolved_actions():
    trace = summarize_consolidation([{
        "stage": "decide", "source_turn_id": "first", "slot_key": "alias", "path": "single",
        "request": {"current": None, "similar": [{"memory_id": "old", "slot_key": "baseline"}]},
        "choice": {"action": "UPDATE", "target_memory_id": "old", "reason": "same field"},
        "decision": {"action": "UPDATE", "target_memory_id": "old", "slot_key": "baseline", "reason": "same field"},
    }])
    assert trace["decide"][0]["chosen_target_memory_id"] == "old"
    assert trace["decide"][0]["target_slot"] == "baseline"
    assert trace["decide"][0]["action"] == "UPDATE"
    assert trace["decide"][0]["reason"] == "same field"
