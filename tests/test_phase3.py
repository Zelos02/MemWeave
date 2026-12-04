import json

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.llm import ModelReply
from memweave.schemas import ConsolidationDecision, Scope, TokenUsage
from memweave.storage.sqlite_store import SQLiteRepository

from test_phase1 import SCOPE, call, chat, get_turn, live_server, search
from test_phase2 import drain, status
from test_stream import TRAVEL_PROFILE, settings_for


def test_micro_batch_preserves_scope_and_validates_source_quotes(tmp_path):
    calls = []

    class ScriptedBatch:
        async def complete(self, messages, *, operation):
            payload = json.loads(messages[-1]["content"])
            turns = payload["turns"] if operation == "extract_batch" else [payload]
            assert operation in {"extract", "extract_batch"}
            calls.append((operation, [turn["user_text"] for turn in turns]))
            candidates = []
            for turn in turns:
                user_text = turn["user_text"]
                if user_text == "成都预算 5000":
                    genuine = {
                        "memory_type": "fact", "visibility": "task", "slot_key": "initial_budget",
                        "content": "预算：5000 元", "value": 5000, "confidence": 0.98,
                        "source_turn_id": turn["source_turn_id"], "source_turn_seq": turn["source_turn_seq"],
                        "source_quote": "预算 5000", "intent": "assert",
                    }
                    candidates.extend((genuine, {**genuine, "content": "预算：9999 元", "value": 9999, "confidence": 1}))
                if user_text == "这些都是天气备注":
                    # One citation has a mismatched ID/sequence, one borrows exact text from another turn.
                    for source_id in (turns[0]["source_turn_id"], turn["source_turn_id"]):
                        candidates.append({
                            "memory_type": "task_state", "visibility": "task", "slot_key": "plan",
                            "content": "错误的计划", "value": "错误", "confidence": 1,
                            "source_turn_id": source_id, "source_turn_seq": turn["source_turn_seq"],
                            "source_quote": "预算 5000", "intent": "assert",
                        })
            return ModelReply(json.dumps({"candidates": candidates}), TokenUsage(prompt_tokens=30, output_tokens=10))

    config = settings_for(tmp_path, profile="qa_travel", profile_path=TRAVEL_PROFILE)
    app = create_app(config, consolidation=ScriptedBatch())
    with TestClient(app) as client:
        first = chat(client, "成都预算 5000")["user_turn"]
        chat(client, "这些都是天气备注")
        repeated_text = "请核对天气记录。" * 5
        repeated_turn = chat(client, repeated_text)["user_turn"]
        change_and_revert = "先用红色。换成蓝色。先用红色。"
        chat(client, change_and_revert)
        for number in range(2, 5):
            chat(client, f"同任务的备忘 {number}")
        other = {**SCOPE, "task_id": "t2"}
        chat(client, "另一任务的私有信息", other)
        after = drain(client, 8)
        assert calls[0][0] == "extract_batch"
        assert len(calls[0][1]) == 6
        assert len(calls) == 3
        assert ["另一任务的私有信息"] in [messages for _, messages in calls]
        assert all(len(texts) <= 6 for _, texts in calls)
        assert calls[0][1][2].count("请核对天气记录。") == 1
        assert calls[0][1][3] == change_and_revert
        assert get_turn(client, repeated_turn["turn_id"])["content"] == repeated_text
        assert after["usage"]["total_tokens"] == 40 * len(calls)
        current, = search(client)["memories"]
        assert (current["slot_key"], current["value"], current["source_turn_id"]) == (
            "budget", 5000, first["turn_id"]
        )
        assert search(client, other)["memories"] == []
        assert drain(client, 0)["usage"] == after["usage"]


def test_unfinished_attempt_cannot_mutate_or_charge_twice_after_reclaim(tmp_path):
    repo = SQLiteRepository(tmp_path / "memweave.db")
    repo.initialize()
    scope = Scope(**SCOPE)
    source = repo.append_user_turn(scope, "预算 5000", 12)
    repo.finish_turn(scope, source, "已收到。", 12)
    assert repo.claim_batch(6, min_size=2) == []
    old, = repo.claim_batch(6)
    usage = TokenUsage(prompt_tokens=20, output_tokens=10)
    assert repo.record_job_usage(old.job_id, old.attempts, usage)
    assert not repo.record_job_usage(old.job_id, old.attempts, usage)
    assert repo.recover_jobs() == 1
    current, = repo.claim_batch(6)
    assert current.job_id == old.job_id and current.attempts == old.attempts + 1
    choice = ConsolidationDecision(
        action="ADD", expected_version=0, slot_key="budget", content="预算：5000 元",
        value=5000, visibility="task", memory_type="task_state", confidence=0.98, reason="来源核对",
    )
    assert not repo.record_job_usage(old.job_id, old.attempts, usage)
    assert repo.apply_job(old.job_id, old.attempts, [choice], usage) == []
    assert repo.job_usage().total_tokens == 30
    assert repo.list_memories(scope) == []
    written, = repo.apply_job(current.job_id, current.attempts, [choice], usage)
    assert repo.apply_job(current.job_id, current.attempts, [choice], usage) == []
    assert repo.job_usage().total_tokens == 60
    assert [memory.memory_id for memory in repo.list_memories(scope)] == [written.memory.memory_id]
    assert [log.action for log in repo.task_history(scope)] == ["ADD"]


def test_compact_summary_preserves_early_raw_source_and_rolls_forward(tmp_path):
    settings = settings_for(tmp_path, recent_turns=4)
    with TestClient(create_app(settings)) as client:
        assert call(client, "GET", "/sessions/summary", params=SCOPE)["summary"] is None
        for message in ("准备项目", "继续确认范围"):
            chat(client, message)
        early = chat(client, "项目代号是 MW-R5-031。")["user_turn"]
        for number in range(1, 7):
            chat(client, f"准备报告草稿，进度批次 {number}。")
        drain(client, 9)
        first = call(client, "POST", "/admin/compact", json=SCOPE)["summary"]
        assert first is not None and first["covered_until_turn_seq"] >= early["turn_seq"]
        entries = [item for group in first["summary_json"].values() if isinstance(group, list) for item in group]
        assert any(
            entry["source_turn_id"] == early["turn_id"] and "MW-R5-031" in entry["text"]
            for entry in entries
        )
        assert call(client, "GET", "/sessions/summary", params=SCOPE)["summary"] == first
        assert call(client, "POST", "/admin/compact", json=SCOPE)["summary"] == first
        assert call(client, "GET", "/sessions/summary", params={**SCOPE, "user_id": "other"})["summary"] is None
        for number in range(3):
            chat(client, f"已完成准备清单 {number}。")
        later = call(client, "POST", "/admin/compact", json=SCOPE)["summary"]
        assert later["version"] > first["version"]
        assert later["covered_until_turn_seq"] > first["covered_until_turn_seq"]
        assert get_turn(client, early["turn_id"])["content"] == "项目代号是 MW-R5-031。"
        question = "第 3 轮确认的项目代号是什么？引用原话和 turn_id。"
        local = chat(client, question)
        assert local["telemetry"]["layers"]["L2"] > 0
        assert any(
            ref["layer"] == "L2" and ref["turn_id"] == early["turn_id"]
            for ref in local["telemetry"]["injected"]
        )
        fresh = {**SCOPE, "session_id": "session-long-b"}
        reply = chat(client, question, fresh)
        answer = reply["assistant_turn"]["content"]
        assert "MW-R5-031" in answer and early["turn_id"] in answer
        assert status(client)["summary_usage"]["total_tokens"] > 0


def test_long_tool_result_is_cleared_after_two_recent_rounds_and_retrievable(tmp_path):
    settings = settings_for(tmp_path, recent_turns=18)
    with TestClient(create_app(settings)) as client:
        raw = "第三方库房核查报告。" + "站点温度与登记状态等长字段已被核实并登记。" * 55 + "报告末尾。"
        source = chat(client, raw)["user_turn"]
        probe = chat(client, f"读取原话 turn_id={source['turn_id']}")
        archived, = probe["telemetry"]["archived_tool_results"]
        assert archived["source_turn_id"] == probe["user_turn"]["turn_id"]
        path = f"/tool-results/{archived['result_id']}"
        record = call(client, "GET", path, params=SCOPE)
        assert raw in record["content"]
        assert archived["result_id"] not in {row["result_id"] for row in probe["telemetry"]["cleared_tool_results"]}
        for count in range(2):
            next_turn = chat(client, f"继续整理计划，第 {count + 1} 次。")
            assert archived["result_id"] not in {row["result_id"] for row in next_turn["telemetry"]["cleared_tool_results"]}
        later = chat(client, "请接着安排。")
        assert archived["result_id"] in {row["result_id"] for row in later["telemetry"]["cleared_tool_results"]}
        assert call(client, "GET", path, params=SCOPE)["content"] == record["content"]
        call(client, "GET", path, expected=404, params={**SCOPE, "user_id": "other"})
        call(client, "GET", path, expected=404, params={**SCOPE, "task_id": "t2"})
        assert call(client, "GET", path, params={**SCOPE, "session_id": "session-b"})["content"] == record["content"]


def test_recent_truncate_strategy_and_report_endpoint(tmp_path):
    report_path = tmp_path / "eval.json"
    # The running service reads this snapshot by path.
    saved = {"summary": {"MemWeave": {"weighted_cost": 72.5}}, "setup_round_count": 56}
    with live_server(tmp_path, "eval-report", MEMWEAVE_EVAL_REPORT=str(report_path)) as (client, _):
        call(client, "GET", "/eval/latest", expected=404)
        report_path.write_text(json.dumps(saved), encoding="utf-8")
        assert call(client, "GET", "/eval/latest") == saved
        chat(client, "去成都预算 5000")
        drain(client, 1)
        fresh = {**SCOPE, "session_id": "recent-only"}
        short = chat(client, "目前预算多少？", fresh, strategy="recent_truncate")
        assert short["telemetry"]["layers"]["L0"] == 0
        assert short["telemetry"]["layers"]["L2"] == short["telemetry"]["layers"]["L3"] == 0
        assert "5000" not in short["assistant_turn"]["content"]
