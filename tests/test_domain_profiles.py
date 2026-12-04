import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.core.budget import Assembler, TokenCounter
from memweave.core.extractor import profile_fields
from memweave.llm import LLMDelta, ModelReply, ToolCall
from memweave.profiles import ProfileCatalog
from memweave.schemas import Memory, TokenUsage, Turn

from test_phase1 import SCOPE, call, chat, get_turn, record_memory, search
from test_phase2 import drain
from test_stream import settings_for


def test_coding_profile_keeps_backend_corrections_in_the_existing_tech_stack_slot():
    coding = ProfileCatalog().resolve("coding")
    active = {"task_state": ["tech_stack"]}
    for slot in ("backend_stack", "后端技术栈"):
        fields = profile_fields(slot, "Go Gin", "task_state", "task", coding, active)
        assert fields["slot_key"] == "tech_stack"
        assert (fields["value"], fields["memory_type"], fields["visibility"]) == ("Go Gin", "task_state", "task")
    assert profile_fields("frontend_stack", "Vue", "task_state", "task", coding, active)["slot_key"] == "frontend_stack"


def test_academic_profile_keeps_confirmed_baseline_and_dataset_in_distinct_slots():
    academic = ProfileCatalog().resolve("academic")
    active = {"task_state": ["baseline", "dataset"]}
    baseline = profile_fields("baseline", "BM25", "task_state", "task", academic, active)
    dataset = profile_fields("dataset", "LongMemEval-S", "task_state", "task", academic, active)
    assert (baseline["slot_key"], baseline["value"]) == ("baseline", "BM25")
    assert (dataset["slot_key"], dataset["value"]) == ("dataset", "LongMemEval-S")


def test_profile_api_defaults_and_optional_custom_profile(tmp_path):
    with TestClient(create_app(settings_for(tmp_path / "default"))) as client:
        listed = call(client, "GET", "/profiles")
        assert listed["default_profile_id"] == "general"
        assert {"general", "academic", "coding"} <= {item["id"] for item in listed["profiles"]}
        call(client, "POST", "/chat/stream", expected=422, json={
            **SCOPE, "message": "这个回合使用不存在的配置。", "profile_id": "does-not-exist",
        })
        assert call(client, "GET", "/turns", params=SCOPE)["turns"] == []

    profile_path = tmp_path / "custom.json"
    profile_path.write_text(json.dumps({
        "id": "support",
        "label": "Support",
        "instructions": "Use the support request lifecycle.",
        "recommended_slots": {"ticket_queue": "Owning support queue"},
        "slot_aliases": {"ticket_queue": ["queue_owner"]},
    }), encoding="utf-8")

    class CustomSlotProbe:
        async def complete(self, messages, *, operation):
            assert operation == "extract"
            payload = json.loads(messages[-1]["content"])
            assert payload["profile"]["slot_aliases"] == {"ticket_queue": ["queue_owner"]}
            return ModelReply(json.dumps({"candidates": [{
                "memory_type": "task_state", "visibility": "task", "slot_key": "queue_owner",
                "content": "归属队列是 build-ops", "value": "build-ops", "confidence": 1,
                "source_turn_id": payload["source_turn_id"], "source_turn_seq": payload["source_turn_seq"],
                "source_quote": payload["user_text"], "intent": "assert",
            }]}), TokenUsage())

    custom_settings = settings_for(tmp_path / "custom", profile="support", profile_path=profile_path)
    with TestClient(create_app(custom_settings)) as client:
        listed = call(client, "GET", "/profiles")
        assert listed["default_profile_id"] == "support"
        selected = next(item for item in listed["profiles"] if item["id"] == "support")
        assert selected["recommended_slots"] == {"ticket_queue": "Owning support queue"}
        source = chat(client, "本周归属队列是 build-ops。", profile_id="support")["user_turn"]

    restarted_settings = replace(custom_settings, profile="general")
    with TestClient(create_app(restarted_settings, consolidation=CustomSlotProbe())) as client:
        assert call(client, "GET", "/profiles")["default_profile_id"] == "general"
        drain(client, 1)
        saved, = search(client, query_mode="current")["memories"]
        assert (saved["slot_key"], saved["value"], saved["source_turn_id"]) == (
            "ticket_queue", "build-ops", source["turn_id"],
        )


def test_general_resolves_an_unregistered_slot_by_scoped_memory_identity(tmp_path):
    original = "交接位置已经确认为 LS-77-A。"
    correction = "同一个交接位置更正为 LS-77-B。"
    distinct = "交接回执存放位置确定为 LS-77-B。"
    values = {
        original: ("handoff_station", "LS-77-A", "交接位置"),
        correction: ("transfer_terminal", "LS-77-B", "交接位置"),
        distinct: ("handoff_receipt_station", "LS-77-B", "交接回执存放位置"),
    }

    class PromptProbe:
        def __init__(self):
            self.system_prompts = []

        async def stream(self, messages, *, tools, max_tokens):
            self.system_prompts.append(messages[0]["content"])
            yield LLMDelta(text="收到。")

    class SlotProbe:
        def __init__(self):
            self.linked = False
            self.extraction_prompts = []
            self.known_slots = []

        async def complete(self, messages, *, operation):
            payload = json.loads(messages[-1]["content"])
            if operation == "decide":
                proposal = payload["candidate"]
                if proposal["slot_key"] == "transfer_terminal":
                    incumbent = next(item for item in payload["similar"] if item["slot_key"] == "handoff_station")
                    self.linked = True
                    output = {"action": "UPDATE", "target_memory_id": incumbent["memory_id"], "reason": "原交接位置更正"}
                else:
                    output = {"action": "ADD", "target_memory_id": None, "reason": "新属性"}
            else:
                assert operation == "extract"
                self.extraction_prompts.append(messages[0]["content"])
                self.known_slots.append(payload.get("active_slots"))
                raw = payload["user_text"]
                slot, value, label = values[raw]
                output = {"candidates": [{
                    "memory_type": "task_state", "visibility": "task", "slot_key": slot,
                    "content": f"{label}：{value}", "value": value, "confidence": 1,
                    "source_turn_id": payload["source_turn_id"], "source_turn_seq": payload["source_turn_seq"],
                    "source_quote": raw, "intent": "assert",
                }]}
            return ModelReply(json.dumps(output, ensure_ascii=False), TokenUsage())

    chat_probe, slot_probe = PromptProbe(), SlotProbe()
    settings = settings_for(tmp_path)
    with TestClient(create_app(settings, llm=chat_probe, consolidation=slot_probe)) as client:
        for message in values:
            chat(client, message)
            drain(client, 1)
        rows = search(client, query_mode="history")["memories"]
        assert [(row["slot_key"], row["status"], row["value"]) for row in rows] == [
            ("handoff_station", "superseded", "LS-77-A"),
            ("handoff_station", "active", "LS-77-B"),
            ("handoff_receipt_station", "active", "LS-77-B"),
        ]
        assert rows[0]["superseded_by"] == rows[1]["memory_id"]
        assert slot_probe.linked
        assert "handoff_station" in slot_probe.known_slots[1]["task_state"]
        prompts = chat_probe.system_prompts + slot_probe.extraction_prompts
        assert all("旅行目的地" not in prompt and "预算 budget" not in prompt for prompt in prompts)


def scripted_candidate(payload, slot, value, *, visibility, memory_type, intent="assert"):
    return {
        "candidates": [{
            "memory_type": memory_type, "visibility": visibility, "slot_key": slot,
            "content": payload["user_text"], "value": value, "confidence": 1,
            "source_turn_id": payload["source_turn_id"], "source_turn_seq": payload["source_turn_seq"],
            "source_quote": payload["user_text"], "intent": intent,
        }],
    }


def test_general_preference_alias_merge_rejects_out_of_scope_and_wrong_type_targets(tmp_path):
    initial = "我偏好日志时间戳格式使用 ISO-8601。"
    correction = "我把日志时间戳显示格式更正为 RFC-3339。"
    invalid_update = "把我的日志时间格式改为 UTC。"
    invalid_delete = "撤销我的日志时间显示格式偏好。"

    class PreferenceProbe:
        targets = {}

        async def complete(self, messages, *, operation):
            payload = json.loads(messages[-1]["content"])
            if operation == "extract":
                features = {
                    initial: ("timestamp_format", "ISO-8601", "assert"),
                    correction: ("timestamp_display_format", "RFC-3339", "assert"),
                    invalid_update: ("log_clock_encoding", "UTC", "assert"),
                    invalid_delete: ("log_clock_preference", None, "retract"),
                }.get(payload["user_text"])
                output = scripted_candidate(
                    payload, features[0], features[1], visibility="user", memory_type="preference", intent=features[2],
                ) if features else {"candidates": []}
            else:
                assert operation == "decide"
                slot = payload["candidate"]["slot_key"]
                action, target = self.targets[slot]
                candidates = {row["memory_id"] for row in payload["similar"]}
                assert (target in candidates) == (slot == "timestamp_display_format")
                output = {"action": action, "target_memory_id": target, "reason": "验证模型返回的归并目标"}
            return ModelReply(json.dumps(output, ensure_ascii=False), TokenUsage())

    probe = PreferenceProbe()
    sibling = {**SCOPE, "task_id": "sibling"}
    foreign = {**sibling, "user_id": "someone-else"}
    with TestClient(create_app(settings_for(tmp_path), consolidation=probe)) as client:
        start = chat(client, initial)["user_turn"]
        same_task_source = chat(client, "这个任务确有自己的日志时间戳状态。", sibling)["user_turn"]
        foreign_source = chat(client, "另一位用户的时间戳格式是 UTC。", foreign)["user_turn"]
        drain(client, 3)
        original, = search(client, slot_key="timestamp_format")["memories"]
        wrong_type = record_memory(
            client, same_task_source, "任务时间戳格式为 YYYY-MM-DD", sibling,
            memory_type="task_state", slot_key="timestamp_format", value="YYYY-MM-DD",
        )
        different_user = record_memory(
            client, foreign_source, "时钟偏好为 UTC", foreign,
            visibility="user", memory_type="preference", slot_key="timestamp_format", value="UTC",
        )
        probe.targets.update({
            "timestamp_display_format": ("UPDATE", original["memory_id"]),
            "log_clock_encoding": ("UPDATE", different_user["memory_id"]),
            "log_clock_preference": ("DELETE", wrong_type["memory_id"]),
        })
        sources = []
        for message in (correction, invalid_update, invalid_delete):
            sources.append(chat(client, message, sibling)["user_turn"])
            drain(client, 1)
        own_rows = search(client, sibling, query_mode="history")["memories"]
        old, active = [row for row in own_rows if row["memory_type"] == "preference"]
        assert (old["value"], old["status"], old["source_turn_id"]) == (
            "ISO-8601", "superseded", start["turn_id"],
        )
        assert (active["slot_key"], active["value"], active["status"], active["version"], active["source_turn_id"]) == (
            "timestamp_format", "RFC-3339", "active", 2, sources[0]["turn_id"],
        )
        assert old["superseded_by"] == active["memory_id"]
        assert [row for row in own_rows if row["memory_type"] == "task_state"] == [wrong_type]
        assert search(client, foreign, query_mode="history")["memories"] == [different_user]
        get_turn(client, start["turn_id"], sibling, expected=404)
        audits = call(client, "GET", "/tasks/sibling/history", params=sibling)["audit_logs"]
        actions = {row["source_turn_id"]: row["action"] for row in audits}
        assert [actions[turn["turn_id"]] for turn in sources] == ["UPDATE", "NOOP", "NOOP"]


def test_general_custom_slot_retraction_requires_affirmative_user_evidence(tmp_path):
    initial = "入库校验码确定为 YC-93。"
    valid = "撤销入库校验码的要求，之后无需提供。"
    blocked = (
        "入库校验码依然有效。",
        "可以撤销入库校验码吗？",
        "也许以后撤销入库校验码，尚未确定。",
        "请不要撤销入库校验码。",
    )

    class RetractionProbe:
        async def complete(self, messages, *, operation):
            payload = json.loads(messages[-1]["content"])
            if operation == "extract":
                original = payload["user_text"] == initial
                output = scripted_candidate(
                    payload, "intake_checkpoint" if original else "receiving_validation", "YC-93" if original else None,
                    visibility="task", memory_type="task_state", intent="assert" if original else "retract",
                )
            else:
                assert operation == "decide"
                incumbent, = payload["similar"]
                assert incumbent["slot_key"] == "intake_checkpoint"
                output = {"action": "DELETE", "target_memory_id": incumbent["memory_id"], "reason": "用户要求撤销"}
            return ModelReply(json.dumps(output, ensure_ascii=False), TokenUsage())

    with TestClient(create_app(settings_for(tmp_path), consolidation=RetractionProbe())) as client:
        original = chat(client, initial)["user_turn"]
        drain(client, 1)
        seeded, = search(client, slot_key="intake_checkpoint")["memories"]
        for message in blocked:
            chat(client, message)
            drain(client, 1)
            assert search(client, query_mode="history")["memories"] == [seeded]
        removal = chat(client, valid)["user_turn"]
        drain(client, 1)
        assert search(client)["memories"] == []
        history = search(client, query_mode="history", slot_key="intake_checkpoint")["memories"]
        retired = next(row for row in history if row["source_turn_id"] == original["turn_id"])
        assert retired["status"] == "superseded" and retired["valid_to"] and retired["superseded_by"]
        assert search(client, query_mode="as_of", slot_key="intake_checkpoint", as_of=seeded["valid_from"])["memories"][0]["value"] == "YC-93"
        audits = call(client, "GET", "/tasks/t1/history", params=SCOPE)["audit_logs"]
        assert [(row["action"], row["source_turn_id"]) for row in audits] == [
            ("ADD", original["turn_id"]), ("DELETE", removal["turn_id"]),
        ]


def test_chat_tool_can_reuse_preference_without_its_other_task_source(tmp_path):
    seed = "内部发布代号为 PRIVATE-74；我偏好的日志时间戳是 ISO-8601。"
    same_question = "请回查本任务中日志时间戳偏好的原话。"
    other_question = "共享的日志时间戳偏好是什么，请回查原话。"

    class HistoryProbe:
        def __init__(self):
            self.exposed = {}

        async def stream(self, messages, *, tools, max_tokens):
            query = next(row["content"] for row in reversed(messages) if row["role"] == "user")
            if query not in (same_question, other_question):
                yield LLMDelta(text="收到。")
            elif messages[-1]["role"] != "tool":
                yield LLMDelta(tool_call=ToolCall("history", "get_task_history", {
                    "include_preferences": True, "include_sources": True,
                }))
            else:
                self.exposed[query] = messages
                yield LLMDelta(text="已核对共享偏好。")

    probe = HistoryProbe()
    with TestClient(create_app(settings_for(tmp_path), llm=probe)) as client:
        source = chat(client, seed)["user_turn"]
        preference = record_memory(
            client, source, "日志时间戳格式：ISO-8601", visibility="user",
            memory_type="preference", slot_key="timestamp_format", value="ISO-8601",
        )
        blank = {**SCOPE, "session_id": "blank-session"}
        foreign = {**blank, "task_id": "different-task"}
        chat(client, same_question, blank)
        chat(client, other_question, foreign)
        get_turn(client, source["turn_id"], foreign, expected=404)

        same = json.loads(probe.exposed[same_question][-1]["content"])
        assert same["preferences"][0]["source_turn_id"] == source["turn_id"]
        assert same["sources"][0]["content"] == seed
        other = probe.exposed[other_question]
        payload = json.loads(other[-1]["content"])
        row, = payload["preferences"]
        assert (row["memory_id"], row["value"]) == (preference["memory_id"], "ISO-8601")
        assert not payload.get("sources")
        model_messages = json.dumps(other, ensure_ascii=False)
        assert source["turn_id"] not in model_messages and "PRIVATE-74" not in model_messages
        inherited, = search(client, foreign, slot_key="timestamp_format")["memories"]
        assert inherited["source_turn_id"] == source["turn_id"]


def test_assembler_masks_other_task_source_in_l3_prompt_and_telemetry():
    timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    preference = Memory(
        **SCOPE, memory_id="recalled-preference", visibility="user", memory_type="preference",
        slot_key="timestamp_format", value="ISO-8601", content="日志时间戳格式：ISO-8601",
        version=1, status="active", valid_from=timestamp, valid_to=None, superseded_by=None,
        source_turn_id="restricted-source", source_turn_seq=1, created_by="sleep_worker",
    )
    turn = Turn(
        **{**SCOPE, "session_id": "blank-session"}, tenant_id="default", turn_id="current-turn", turn_seq=2,
        role="user", content="日志时间戳格式是什么？", token_count=20, created_at=timestamp,
    )
    assembler = Assembler(TokenCounter(), max_tokens=4096, output_tokens=256)
    scopes = [({}, preference.source_turn_id)] + [
        ({field: "different"}, None) for field in ("tenant_id", "user_id", "project_id", "task_id")
    ]
    for change, source_id in scopes:
        prompt = assembler.assemble(
            turn.model_copy(update=change), blocks=[], recent=[], memories=[preference],
            candidates=[], tools=[], core_memories=[],
        )
        message, = prompt.archival
        payload = json.loads(message["content"].partition("\n")[2])
        assert payload["content"] == preference.content
        assert payload.get("source_turn_id") == source_id
        evidence, = prompt.telemetry.injected
        assert evidence.layer == "L3" and evidence.turn_id == source_id
        assert evidence.source_turn_seq == (preference.source_turn_seq if source_id else None)


@pytest.mark.parametrize(
    ("profile", "seed", "correction", "tentative", "retraction", "question", "slot", "old", "new"),
    [
        (
            "coding", "本项目技术栈是 FastAPI，写代码都附类型注解；旧约束是不得使用 Redis。",
            "把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。",
            "如果以后换成 Rust Axum 呢？这还没确定。",
            "撤销「不得使用 Redis」这条旧约束，这条约束不再有效。",
            "本项目目前的技术栈是什么，最初是什么？请逐字引用两条用户原话并标出各自 turn_id。",
            "tech_stack", "FastAPI", "Go Gin",
        ),
        (
            "academic", "论文题目定为《跨会话的证据回溯》，实验基线是 Naive-RAG；写作约束是全文不使用脚注。",
            "把「实验对照方案」（也叫 evaluation_baseline）更正为 BM25。",
            "也许把实验数据集换成 LoCoMo，还没定。", "撤销「全文不使用脚注」这条写作约束，这条约束不再有效。",
            "本论文的实验基线目前是什么，最初是什么？请逐字引用两条用户原话并标出各自 turn_id。",
            "baseline", "Naive-RAG", "BM25",
        ),
    ],
)
def test_offline_domain_correction_survives_restart_with_provenance(
    tmp_path, profile, seed, correction, tentative, retraction, question, slot, old, new,
):
    settings = settings_for(tmp_path, profile=profile)
    with TestClient(create_app(settings)) as client:
        origin, revision, pending, removed = [
            chat(client, message, profile_id=profile)["user_turn"]
            for message in (seed, correction, tentative, retraction)
        ]
        drain(client, 4)
        rows = search(client, query_mode="history")["memories"]
        matching = [row for row in rows if row["slot_key"] == slot]
        assert [(row["value"], row["status"]) for row in matching] == [(old, "superseded"), (new, "active")]
        assert matching[0]["superseded_by"] == matching[1]["memory_id"]
        assert all(row["source_turn_id"] != pending["turn_id"] for row in rows)
        assert all(row["slot_key"] not in {"backend_stack", "evaluation_baseline"} for row in rows)
        if profile == "coding":
            assert any(row["memory_type"] == "preference" and "类型注解" in row["content"] for row in rows)
        if profile == "academic":
            assert any(row["slot_key"] == "paper_topic" and "跨会话的证据回溯" in row["content"] for row in rows)
        audits = call(client, "GET", "/tasks/t1/history", params=SCOPE)["audit_logs"]
        assert any(row["action"] == "DELETE" and row["source_turn_id"] == removed["turn_id"] for row in audits)

    with TestClient(create_app(settings)) as client:
        fresh_scope = {**SCOPE, "session_id": "blank-followup"}
        assert call(client, "GET", "/turns", params=fresh_scope)["turns"] == []
        answer = chat(client, question, fresh_scope, profile_id=profile)["assistant_turn"]["content"]
        for marker in (old, new, seed, correction, origin["turn_id"], revision["turn_id"]):
            assert marker in answer
        foreign = {**fresh_scope, "task_id": "t2"}
        other_answer = chat(client, question, foreign, profile_id=profile)["assistant_turn"]["content"]
        assert old not in other_answer and new not in other_answer
        assert "没有可核验" in other_answer
