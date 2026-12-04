import asyncio
import json
from types import SimpleNamespace

import pytest
import tiktoken
from fastapi.testclient import TestClient

from memweave.agent.chat import READ_TOOLS, TOOLS
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import READ_SYSTEM, READ_SYSTEM_EN, TokenCounter, system
from memweave.core.compactor import FakeCompactor
from memweave.llm import FakeConsolidator, FakeEmbedding, FakeLLM, LLMDelta, json_text

from test_phase1 import chat, patch_state
from test_stream import settings_for


@pytest.mark.parametrize(("prompt", "contract", "previous_fake", "previous_calibrated"), [
    (READ_SYSTEM, ("同义表述或新名称", "无需追问替换还是新建", "勿透露内部字段名或槽位键", "待定假设",
                   "勿承诺暂不改动记录", "勿声称已完成未经核实的保存"), 1282, 419),
    (READ_SYSTEM_EN, ("even with a synonym or new name", "Don't expose internal field names",
                      "ask whether to replace or create fields", "or promise to freeze writes",
                      "Treat tentative plans as undecided", "Claim a save only if verified"), 929, 239),
])
def test_readonly_prompt_acknowledges_updates_without_adding_to_v33_prompt_budget(
    monkeypatch, prompt, contract, previous_fake, previous_calibrated,
):
    assert all(rule in prompt for rule in contract)
    monkeypatch.setattr("memweave.core.budget._local_cl100k_encoding", lambda: None)
    messages = [system(prompt)]
    assert TokenCounter().messages(messages) <= previous_fake
    assert TokenCounter(calibrated=True).messages(messages) <= previous_calibrated


@pytest.mark.parametrize(("headings", "frame", "question", "evidence"), [
    (("核心记忆", "Core memory"), {"task_state": {"budget": 4300}}, "What is the budget?", "4300"),
    (("归档记忆", "Archived memory"), {"content": "RIVET is approved."}, "What is the RIVET status?", "RIVET is approved."),
    (("归档原话", "Archived source turn"), {"turn_id": "permit-1", "content": "Permit number is 89053."},
     "What is the permit number?", "Permit number is 89053."),
    (("会话摘要", "Session summary"), {"confirmed_facts": [
        {"key": "project_code", "source_turn_id": "origin-1", "text": "项目代号是 MW-V32。"},
    ]}, "What is the 项目代号?", "MW-V32"),
])
def test_fake_llm_reads_the_same_evidence_with_chinese_and_english_headings(headings, frame, question, evidence):
    async def answer(heading):
        messages = [
            {"role": "system", "content": f"{heading}\n{json_text(frame)}"},
            {"role": "user", "content": question},
        ]
        return "".join([part.text async for part in FakeLLM().stream(messages, tools=[], max_tokens=200)])

    chinese = asyncio.run(answer(headings[0]))
    english = asyncio.run(answer(headings[1]))
    assert evidence in chinese == english


def test_default_app_uses_read_only_prompt_and_real_tool_budget(tmp_path, monkeypatch):
    profile_file = tmp_path / "support.json"
    instructions = "区分已确认的工单状态与待确认的计划。"
    profile_file.write_text(json.dumps({
        "id": "support", "label": "Support", "instructions": instructions,
        "recommended_slots": {"budget": "Confirmed budget"},
        "slot_aliases": {"budget": ["budget_limit"]}, "numeric_slots": ["budget"],
        "slot_types": {"budget": "task_state"},
    }), encoding="utf-8")
    config = settings_for(tmp_path, profile="support", profile_path=profile_file)
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls: config))

    class PromptProbe:
        def __init__(self):
            self.calls = []

        async def stream(self, messages, *, tools, max_tokens):
            self.calls.append((messages, tools))
            yield LLMDelta(text="收到。")

    probe = PromptProbe()
    with TestClient(create_app(llm=probe, start_worker=False)) as client:
        origin = chat(client, "本任务预算是 3000 元。")
        patch_state(client, origin["user_turn"], 3000, 0)
        memory_answer = chat(client, "当前预算是多少？")
        recent_answer = chat(client, "继续。", strategy="recent_truncate")

    first, second, baseline = probe.calls
    assert first[1] == second[1] == READ_TOOLS
    assert baseline[1] == []
    system_prompt = second[0][0]["content"]
    assert first[0][0] == second[0][0]
    assert instructions in system_prompt
    for field in ("expected_version", "已有槽位", "recommended_slots", "slot_aliases", "numeric_slots", "slot_types"):
        assert field not in system_prompt
    assert any('"budget":3000' in message["content"] for message in second[0][1:])
    assert all("task_state_version" not in message["content"] for message in second[0])
    assert memory_answer["telemetry"]["reserved"]["tools"] == TokenCounter()(json_text(READ_TOOLS))
    assert recent_answer["telemetry"]["reserved"]["tools"] == 0

    probe = PromptProbe()
    with TestClient(create_app(config, llm=probe, start_worker=False, allow_explicit_writes=True)) as client:
        chat(client, "当前预算是多少？")
    messages, tools = probe.calls[0]
    assert tools == TOOLS
    system_prompt = messages[0]["content"]
    for field in ("expected_version", "已有槽位", "recommended_slots", "slot_aliases", "numeric_slots", "slot_types"):
        assert field in system_prompt
    assert any("task_state_version" in message["content"] for message in messages[1:])


@pytest.mark.parametrize(("raw", "expected"), [(None, False), (" TrUe ", True), ("1", True), ("false", False), ("0", False)])
def test_allow_explicit_writes_environment_flag(tmp_path, monkeypatch, raw, expected):
    key = "MEMWEAVE_ALLOW_EXPLICIT_WRITES"
    env_file = tmp_path / ".env"
    if raw is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, raw)
    assert Settings.from_env(env_file).allow_explicit_writes is expected
    monkeypatch.setenv(key, "yes")
    with pytest.raises(ValueError, match=key):
        Settings.from_env(env_file)


def test_explicit_false_overrides_true_settings(tmp_path):
    settings = settings_for(tmp_path, allow_explicit_writes=True)
    inherited = create_app(settings, start_worker=False)
    with TestClient(inherited):
        assert inherited.state.chat.allow_explicit_writes is True
    overridden = create_app(settings, start_worker=False, allow_explicit_writes=False)
    with TestClient(overridden):
        assert overridden.state.chat.allow_explicit_writes is False


def test_openai_uses_calibrated_budget_without_fetching_uncached_default(tmp_path, monkeypatch):
    def missing_encoding(name):
        assert name == "explicit"
        raise OSError("offline")

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "absent"))
    monkeypatch.delitem(tiktoken.registry.ENCODINGS, "cl100k_base", raising=False)
    monkeypatch.setattr(tiktoken, "get_encoding", missing_encoding)
    sample = "本轮中文文本用于估算令牌数"
    explicit = TokenCounter("explicit", calibrated=True)
    assert explicit(sample) == len(sample)
    settings = Settings(
        mode="openai", sqlite_path=tmp_path / "state.db", qdrant_path=tmp_path / "qdrant",
    )
    app = create_app(
        settings, llm=FakeLLM(), embedding=FakeEmbedding(), consolidation=FakeConsolidator(),
        compaction=FakeCompactor(), start_worker=False,
    )
    with TestClient(app):
        assert app.state.chat.count(sample) == len(sample)
        assert app.state.chat.count("abcdefgh") == 2
    assert TokenCounter("")(sample) == len(sample.encode("utf-8")) == 3 * len(sample)


def test_token_counter_prefers_loaded_default_or_configured_encoding(monkeypatch):
    loaded = SimpleNamespace(encode_ordinary=lambda text: [1, 2])
    configured = SimpleNamespace(encode_ordinary=lambda text: [1, 2, 3])

    def get_encoding(name):
        assert name == "explicit"
        return configured

    monkeypatch.setitem(tiktoken.registry.ENCODINGS, "cl100k_base", loaded)
    monkeypatch.setattr(tiktoken, "get_encoding", get_encoding)
    assert TokenCounter(calibrated=True)("中文") == 2
    assert TokenCounter("explicit", calibrated=True)("中文") == 3
