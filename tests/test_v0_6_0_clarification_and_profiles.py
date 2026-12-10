"""Tests for v0.6.0 campus/project profiles and two-tier conflict clarification engine."""

import asyncio
import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.clarification import (
    ClarificationEngine,
    SemanticConflictCritic,
    detect_l1_clarifications,
)
from memweave.llm import FakeConsolidator, ModelReply, json_text
from memweave.profiles import GENERAL, ProfileCatalog
from memweave.schemas import Memory, Scope, TokenUsage

SCOPE_DICT = {
    "tenant_id": "upc-campus",
    "user_id": "stu-01",
    "project_id": "jinshan-cup",
    "task_id": "reimburse-1",
    "session_id": "s1",
    "agent_id": "context_manager",
}


def _mem(
    slot_key: str,
    value,
    content: str,
    turn_id: str,
    seq: int,
    *,
    version: int = 1,
    status: str = "active",
) -> Memory:
    now = datetime.now(UTC)
    return Memory(
        **SCOPE_DICT,
        memory_id=f"m-{slot_key}-{version}",
        visibility="task",
        memory_type="task_state",
        slot_key=slot_key,
        content=content,
        value=value,
        version=version,
        status=status,
        valid_from=now,
        valid_to=None if status == "active" else now,
        superseded_by=None if status == "active" else f"m-{slot_key}-{version + 1}",
        source_turn_id=turn_id,
        source_turn_seq=seq,
        created_by="sleep_worker",
    )


def _stream_chat(client: TestClient, message: str, *, profile_id: str = "campus_service", session_id: str = "s1") -> dict:
    payload = {**SCOPE_DICT, "session_id": session_id, "message": message, "profile_id": profile_id}
    done = None
    with client.stream("POST", "/api/v1/chat/stream", json=payload) as resp:
        assert resp.status_code == 200
        event = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and event == "done":
                done = json.loads(line.split(":", 1)[1].strip())
    assert done is not None
    return done


def test_builtin_campus_and_project_profiles():
    catalog = ProfileCatalog()
    assert {"general", "academic", "coding", "campus_service", "project_collab"} <= set(catalog.profiles)
    assert catalog.resolve("general").proactive_clarification is False
    campus = catalog.resolve("campus_service")
    collab = catalog.resolve("project_collab")
    assert campus.proactive_clarification is True
    assert collab.proactive_clarification is True
    assert campus.canonical_slot("经费预算") == "budget_limit"
    assert collab.canonical_slot("预计开销") == "planned_cost"


def test_l1_numeric_and_incompatible_and_missing_prerequisites():
    catalog = ProfileCatalog()
    campus = catalog.resolve("campus_service")

    # 1. Missing prerequisites on consultation query
    missing = detect_l1_clarifications(
        "请问差旅报销需要什么材料、怎么办理？",
        campus,
        [],
        [],
    )
    missing_slots = {slot for item in missing if item.kind == "missing_prerequisite" for slot in item.slot_keys}
    # service_type ("报销") is supplied in query; applicant_identity and campus are missing
    assert "service_type" not in missing_slots
    assert {"applicant_identity", "campus"} <= missing_slots

    # 2. Pure state assertion does NOT trigger missing prerequisite nag
    assert detect_l1_clarifications("申请人身份是研究生，所在校区是古镇口校区。", campus, [], []) == []

    # 3. Declarative numeric_exceeds + incompatible_values with verbatim source_turn_ids
    memories = [
        _mem("budget_limit", 1500, "经费预算上限：1500 元", "turn-budget", 2),
        _mem("submission_channel", "纯线上办理", "办理方式：纯线上办理", "turn-channel", 4),
        _mem("special_constraint", "必须线下盖章并交纸质原件", "材料要求：必须线下盖章并交纸质原件", "turn-paper", 6),
    ]
    items = detect_l1_clarifications(
        "拟报销金额是 2200 元，请告诉我现在能提交吗？",
        campus,
        memories,
        [],
        include_missing_prerequisites=False,
    )
    kinds = {(item.kind, tuple(item.slot_keys)) for item in items}
    assert ("slot_conflict", ("expense_amount", "budget_limit")) in kinds
    assert ("slot_conflict", ("submission_channel", "special_constraint")) in kinds
    all_tids = {tid for item in items for tid in item.source_turn_ids}
    assert {"turn-budget", "turn-channel", "turn-paper"} <= all_tids

    # 4. Inline budget conflict without explicit slot label
    inline_items = detect_l1_clarifications(
        "我们打算采购一台 2800 元的实验传感器走这个经费行吗？",
        campus,
        [_mem("budget_limit", 1500, "经费预算上限：1500 元", "turn-budget", 2)],
        [],
        include_missing_prerequisites=False,
    )
    assert any(item.kind == "value_conflict" and "turn-budget" in item.source_turn_ids for item in inline_items)

    # 5. Version ambiguity on ambiguous backward reference
    history = [
        _mem("budget_limit", 2000, "经费预算上限：2000 元", "turn-v1", 1, version=1, status="superseded"),
        _mem("budget_limit", 1500, "经费预算上限：1500 元", "turn-v2", 3, version=2, status="active"),
    ]
    amb_items = detect_l1_clarifications(
        "那就按之前的预算提交吧。",
        campus,
        [history[-1]],
        [],
        history_memories=history,
        include_missing_prerequisites=False,
    )
    assert any(
        item.kind == "version_ambiguity" and set(item.source_turn_ids) == {"turn-v1", "turn-v2"}
        for item in amb_items
    )


def test_l1_sources_follow_the_amounts_actually_compared():
    campus = ProfileCatalog().resolve("campus_service")
    memories = [
        _mem("expense_amount", "待核对金额", "准备核对最终报销金额。", "turn-stale-expense", 1),
        _mem("budget_limit", 1500, "经费预算上限：1500 元", "turn-budget", 2),
    ]
    query = "拟报销金额是 2200 元，请告诉我现在能提交吗？"
    report = asyncio.run(ClarificationEngine().analyze(
        query, campus, memories, [], include_missing_prerequisites=False, current_turn_id="turn-current",
    ))
    [conflict] = report.items
    assert "2200 > 上限：1500" in conflict.detail
    assert conflict.source_turn_ids == ["turn-current", "turn-budget"]

    [preview] = detect_l1_clarifications(query, campus, memories, [], include_missing_prerequisites=False)
    assert preview.source_turn_ids == ["turn-budget"]

    [inline] = detect_l1_clarifications(
        "打算采购一台 2800 元的实验传感器，走这个经费行吗？",
        campus, memories, [], include_missing_prerequisites=False, current_turn_id="turn-proposal",
    )
    assert inline.kind == "value_conflict"
    assert inline.source_turn_ids == ["turn-proposal", "turn-budget"]


def test_l1_keyword_fallback_cites_the_query_instead_of_the_previous_value():
    collab = ProfileCatalog().resolve("project_collab")
    memories = [
        _mem("tech_stack", "本地服务", "技术方案暂用本地服务。", "turn-local", 1),
        _mem("constraint", "纯离线", "核心约束是纯离线。", "turn-offline", 2),
    ]
    query = "能让工具接公网 API 做演示吗？"
    [conflict] = detect_l1_clarifications(
        query, collab, memories, [], include_missing_prerequisites=False, current_turn_id="turn-current",
    )
    assert conflict.slot_keys == ["tech_stack", "constraint"]
    assert conflict.source_turn_ids == ["turn-current", "turn-offline"]


def test_l2_semantic_critic_grounding_and_cascade():
    catalog = ProfileCatalog()
    collab = catalog.resolve("project_collab")
    memories = [
        _mem("member_availability", "周三全天在北京出差", "成员行程：周三全天在北京出差", "turn-bj", 2),
    ]

    # 1. Offline FakeConsolidator catches implicit location tension via L2 when L1 doesn't trigger
    engine = ClarificationEngine(SemanticConflictCritic(FakeConsolidator()))
    report_l1 = asyncio.run(engine.analyze(
        "我们周三下午在古镇口校区实验室见个面聊一下原型吧。",
        collab, memories, [], enable_semantic=False, include_missing_prerequisites=False,
    ))
    assert report_l1.triggered is False
    assert report_l1.semantic_checked is False

    report_l2 = asyncio.run(engine.analyze(
        "我们周三下午在古镇口校区实验室见个面聊一下原型吧。",
        collab, memories, [], enable_semantic=True, include_missing_prerequisites=False,
    ))
    assert report_l2.triggered is True
    assert report_l2.semantic_checked is True
    assert "l2_semantic" in report_l2.detector_tiers
    assert any(item.kind == "semantic_conflict" and "turn-bj" in item.source_turn_ids for item in report_l2.items)

    # 2. Strict provenance gate: hallucinated turn_id from L2 is discarded
    class HallucinatingModel:
        async def complete(self, messages, *, operation: str):
            text = json_text({
                "conflicts": [{
                    "title": "编造的冲突",
                    "detail": "引用了不存在的 turn_id",
                    "question": "请确认？",
                    "slot_keys": ["member_availability"],
                    "source_turn_ids": ["nonexistent-turn-999"],
                }]
            })
            return ModelReply(text, TokenUsage(prompt_tokens=20, output_tokens=20))

    guarded = ClarificationEngine(SemanticConflictCritic(HallucinatingModel()))
    report_guarded = asyncio.run(guarded.analyze(
        "周三下午古镇口实验室开会。",
        collab, memories, [], enable_semantic=True, include_missing_prerequisites=False,
    ))
    assert report_guarded.semantic_checked is True
    assert report_guarded.triggered is False
    assert report_guarded.items == []

    # 3. Cascade skip: when L1 already flags a hard conflict, L2 is NOT called
    calls = 0

    class CountingModel:
        async def complete(self, messages, *, operation: str):
            nonlocal calls
            calls += 1
            return ModelReply('{"conflicts":[]}', TokenUsage(prompt_tokens=10, output_tokens=5))

    cascade = ClarificationEngine(SemanticConflictCritic(CountingModel()))
    hard_memories = [
        _mem("budget_limit", 1500, "项目预算上限：1500 元", "turn-b", 2),
    ]
    report_cascade = asyncio.run(cascade.analyze(
        "预计开销是 2400 元，帮我确认能不能买？",
        collab, hard_memories, [], enable_semantic=True, include_missing_prerequisites=False,
    ))
    assert report_cascade.triggered is True
    assert report_cascade.semantic_checked is False
    assert calls == 0


def test_end_to_end_chat_api_mcp_and_zero_regression_on_general(tmp_path):
    settings = Settings(
        mode="fake",
        sqlite_path=tmp_path / "memweave.db",
        qdrant_path=tmp_path / "qdrant",
        auto_consolidate=False,
    )
    app = create_app(settings=settings, start_worker=False)
    with TestClient(app) as client:
        # Zero regression on general profile: clarification is omitted from telemetry
        gen_done = _stream_chat(client, "计划方案是先交一页草稿。", profile_id="general", session_id="s-gen")
        assert "clarification" not in gen_done["telemetry"]

        # Campus service flow: state -> update -> conflict -> API & MCP context relations
        _stream_chat(
            client,
            "办理事项是差旅报销，申请人身份是研究生，所在校区是古镇口校区，经费预算上限是 2000 元。",
            profile_id="campus_service",
            session_id="s-campus",
        )
        assert client.post("/api/v1/admin/consolidate", json={"profile_id": "campus_service"}).status_code == 200

        _stream_chat(
            client,
            "经费预算上限改为 1500 元，办理方式是纯线上办理，材料要求是必须线下盖章并交纸质原件。",
            profile_id="campus_service",
            session_id="s-campus",
        )
        assert client.post("/api/v1/admin/consolidate", json={"profile_id": "campus_service"}).status_code == 200

        conflict_done = _stream_chat(
            client,
            "拟报销金额是 2200 元，请问现在可以按原流程提交吗？",
            profile_id="campus_service",
            session_id="s-campus",
        )
        clar = conflict_done["telemetry"].get("clarification")
        assert clar is not None and clar["triggered"] is True
        assert any(item["kind"] == "slot_conflict" for item in clar["items"])
        assert "冲突" in conflict_done["assistant_turn"]["content"]

        # HTTP POST /api/v1/context/relations
        rel_resp = client.post(
            "/api/v1/context/relations",
            json={
                **SCOPE_DICT,
                "session_id": "s-campus",
                "profile_id": "campus_service",
                "query": "拟报销金额是 2200 元，请问能提交吗？",
            },
        )
        assert rel_resp.status_code == 200
        rel_data = rel_resp.json()
        assert rel_data["profile_id"] == "campus_service"
        assert rel_data["summary"]["evolving_slots"] >= 1
        assert rel_data["summary"]["conflict_count"] >= 2
        assert any(chain["slot_key"] == "budget_limit" and chain["version_count"] == 2 for chain in rel_data["version_chains"])

        # MCP tool memweave_analyze_context_relations over HTTP /mcp
        mcp_resp = client.post(
            "/mcp",
            headers={"mcp-protocol-version": "2026-07-28"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "memweave_analyze_context_relations",
                    "arguments": {
                        **SCOPE_DICT,
                        "session_id": "s-campus",
                        "profile_id": "campus_service",
                        "query": "拟报销金额是 2200 元",
                    },
                },
            },
        )
        assert mcp_resp.status_code == 200
        tool_body = mcp_resp.json()["result"]["structuredContent"]
        assert tool_body["summary"]["conflict_count"] >= 2
        assert tool_body["clarification"]["triggered"] is True


def test_campus_and_collab_demos_and_studio_ui_panels(tmp_path):
    settings = Settings(
        mode="fake",
        sqlite_path=tmp_path / "memweave.db",
        qdrant_path=tmp_path / "qdrant",
        auto_consolidate=False,
    )
    app = create_app(settings=settings, start_worker=False)
    with TestClient(app) as client:
        # Studio serves new conflict clarification and context relations panels
        html = client.get("/").text
        assert "clarification-panel" in html
        assert "context-relations-panel" in html

        # Campus service one-click demo
        campus_demo = client.post(
            "/api/v1/admin/demo",
            json={**SCOPE_DICT, "scenario": "campus_service", "profile_id": "campus_service"},
        )
        assert campus_demo.status_code == 200
        cdata = campus_demo.json()
        assert cdata["scenario"] == "campus_service"
        assert cdata["profile_id"] == "campus_service"
        assert "2200" in cdata["suggested_question"]
        rel = client.post(
            "/api/v1/context/relations",
            json={**cdata["scope"], "profile_id": "campus_service", "query": cdata["suggested_question"]},
        ).json()
        assert rel["summary"]["evolving_slots"] >= 1
        assert rel["summary"]["conflict_count"] >= 2

        # Project collab one-click demo
        collab_demo = client.post(
            "/api/v1/admin/demo",
            json={**SCOPE_DICT, "scenario": "project_collab", "profile_id": "project_collab"},
        )
        assert collab_demo.status_code == 200
        pdata = collab_demo.json()
        assert pdata["scenario"] == "project_collab"
        prel = client.post(
            "/api/v1/context/relations",
            json={**pdata["scope"], "profile_id": "project_collab", "query": pdata["suggested_question"]},
        ).json()
        assert prel["summary"]["evolving_slots"] >= 1
        assert prel["summary"]["conflict_count"] >= 2


def test_wps_comate_package_assets_valid():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "integrations" / "wps-comate"
    skill_md = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "memweave_recall_context" in skill_md
    assert "memweave_analyze_context_relations" in skill_md
    mcp_http = json.loads((root / "mcp.json").read_text(encoding="utf-8"))
    assert "memweave" in mcp_http["mcpServers"]
    mcp_stdio = json.loads((root / "mcp.stdio.json").read_text(encoding="utf-8"))
    assert mcp_stdio["mcpServers"]["memweave"]["command"] == "memweave-mcp"
    sample = json.loads((root / "sample_campus_data.json").read_text(encoding="utf-8"))
    assert len(sample["scenarios"]) >= 3
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "WPS Comate" in readme


def test_natural_clarification_reply_live_compare_and_verified_benchmarks(tmp_path):
    settings = Settings(
        mode="fake",
        sqlite_path=tmp_path / "memweave.db",
        qdrant_path=tmp_path / "qdrant",
        auto_consolidate=False,
    )
    app = create_app(settings=settings, start_worker=False)
    with TestClient(app) as client:
        # 1. Verified benchmark endpoints
        for name in ("track1_zh", "longmemeval40"):
            resp = client.get(f"/api/v1/eval/latest?report={name}")
            assert resp.status_code == 200
            body = resp.json()
            assert body["phase"] == name and body["summary"]

        resp = client.get("/api/v1/eval/latest?report=locomo100")
        assert resp.status_code == 200
        locomo = resp.json()
        assert locomo["phase"] == "locomo100"
        assert locomo["query_count"] == 100
        assert locomo["summary"] == {
            "Full-Context": {
                "answer_accuracy": 0.81,
                "foreground_tokens": 3347.9,
                "ttft_p95_ms": 10729.2,
            },
            "MemWeave": {
                "answer_accuracy": 0.90,
                "foreground_tokens": 1687.6,
                "ttft_p95_ms": 2380.7,
                "obsolete_leak_rate": 0.0,
            },
        }

        # 2. Clean natural Chinese reply without internal tags or truncation on 3 simultaneous conflicts
        demo = client.post(
            "/api/v1/admin/demo",
            json={**SCOPE_DICT, "scenario": "project_collab", "profile_id": "project_collab"},
        ).json()
        before_turns = len(client.get("/api/v1/turns", params=demo["scope"]).json()["turns"])

        # Read-only live compare must NOT persist any turns
        cmp = client.post(
            "/api/v1/context/compare",
            json={
                **demo["scope"],
                "profile_id": "project_collab",
                "message": demo["suggested_question"],
                "enable_semantic_check": True,
            },
        )
        assert cmp.status_code == 200
        cdata = cmp.json()
        after_turns = len(client.get("/api/v1/turns", params=demo["scope"]).json()["turns"])
        assert after_turns == before_turns
        mw_reply = cdata["memweave"]["reply"]
        assert cdata["memweave"]["conflict_count"] >= 3
        assert cdata["recent_truncate"]["conflict_count"] == 0
        assert "[slot_conflict" not in mw_reply
        assert "建议主动追问：" not in mw_reply
        assert "1." in mw_reply and "2." in mw_reply and "3." in mw_reply
