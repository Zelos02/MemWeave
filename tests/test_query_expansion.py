import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from memweave.api.app import create_app
from memweave.config import Provider, Settings
from memweave.core import query_expansion
from memweave.core.budget import TokenCounter
from memweave.core.query_expansion import QueryExpander, expansion_reason, parse_expanded_queries
from memweave.llm import FakeConsolidator, FakeEmbedding, LLMDelta, ModelReply, OpenAIConsolidation, ProviderMetrics
from memweave.schemas import QueryExpansionTelemetry, Scope, TokenUsage


@pytest.mark.parametrize(("question", "score", "expected"), [
    ("When was the latest move?", 0.90, None),
    ("What date has the team specified?", 0.81, None),
    ("What is the budget?", 0.62, None),
    ("What is the budget?", 0.619, "weak_dense"),
    ("What is the budget?", float("nan"), None),
    ("What is the budget?", None, None),
    ("What does Dana do to unwind?", None, "structure"),
    ("How would they describe Dana?", 0.90, "structure"),
    ("What artists/bands did Dana discover?", 0.90, "structure"),
    ("她通常做什么来放松？", 0.90, "structure"),
])
def test_expansion_gate_distinguishes_weak_or_open_from_strong_fact(question, score, expected):
    assert expansion_reason(question, "current", None, score) == expected
    assert expansion_reason(question, "history", None, score) is None
    assert expansion_reason(question, "current", datetime(2025, 1, 1, tzinfo=UTC), score) is None


@pytest.mark.parametrize("text", [
    "not JSON", '{"queries":["a","b"], "extra":true}', '{"queries":["a",12]}',
    '{"queries":["a","A"]}', '{"queries":["a"]}', '{"queries":["a","b","c","d"]}',
    json.dumps({"queries": ["", "ok"]}), json.dumps({"queries": ["x" * 121, "ok"]}),
])
def test_expansion_rejects_unsafe_or_out_of_contract_payloads(text):
    assert parse_expanded_queries(text, "question") == []


def test_parser_keeps_order_and_ignores_duplicate_original():
    assert parse_expanded_queries('{"queries":["  QUESTION  ","skiing\\n trails","winter travel"]}', "question") == [
        "skiing trails", "winter travel",
    ]


@pytest.mark.parametrize("failure", ["timeout", "budget", "malformed"])
def test_expansion_falls_back_without_retry_and_accounts_for_malformed_usage(monkeypatch, failure):
    calls = []
    usage = TokenUsage(prompt_tokens=57, output_tokens=14)

    class Expansion:
        async def complete(self, messages, *, operation):
            calls.append((messages, operation))
            if failure == "timeout":
                await asyncio.sleep(1)
            elif failure == "budget":
                raise RuntimeError("budget exhausted")
            return ModelReply("not json", usage)

    monkeypatch.setattr(query_expansion, "EXPANSION_TIMEOUT_SECONDS", 0.005)
    telemetry = QueryExpansionTelemetry()
    assert asyncio.run(QueryExpander(Expansion()).expand(
        "What does Dana do to unwind?", mode="current", as_of=None, top_dense_score=0.8, telemetry=telemetry,
    )) == []
    assert telemetry.triggered and telemetry.status == "fallback" and telemetry.latency_ms >= 0
    assert len(calls) == 1 and calls[0][1] == "query_expansion"
    assert telemetry.usage == (usage if failure == "malformed" else None)


def test_http_expansion_has_fixed_json_contract_and_no_retries():
    payloads = []

    def handle(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 2:
            return httpx.Response(429)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"queries":["x","y"]}'}}],
                                        "usage": {"prompt_tokens": 48, "completion_tokens": 9, "total_tokens": 61}})

    async def verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            metrics = ProviderMetrics()
            model = OpenAIConsolidation(client, Provider("https://local.test/v1", "test", "test", "enabled"),
                                        TokenCounter(), metrics)
            first = await model.complete([], operation="query_expansion")
            assert first.usage_reported and first.usage.total_tokens == 61
            with pytest.raises(httpx.HTTPStatusError):
                await model.complete([], operation="query_expansion")
            assert metrics.snapshot()["expansion"]["requests"] == 2
            assert metrics.snapshot()["expansion"]["usage"]["total_tokens"] == 61
    asyncio.run(verify())
    assert len(payloads) == 2
    assert payloads[0] == {"model": "test", "messages": [], "max_tokens": 96, "stream": False,
                           "thinking": {"type": "disabled"}, "temperature": 0.0,
                           "response_format": {"type": "json_object"}}


@pytest.mark.parametrize(("mode", "provided", "expected"), [
    ("fake", True, False), ("openai", False, False), ("openai", True, True),
])
def test_chat_gates_injected_expansion_and_preserves_foreground_usage(tmp_path, mode, provided, expected):
    calls = []
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")

    class Expansion:
        async def complete(self, messages, *, operation):
            calls.append((messages, operation))
            return ModelReply('{"queries":["relaxation leisure","stress relief hobbies"]}',
                              TokenUsage(prompt_tokens=60, output_tokens=17))

    class Chat:
        async def stream(self, messages, *, tools, max_tokens):
            yield LLMDelta(text="Answer.", usage=TokenUsage(prompt_tokens=100, output_tokens=5))

    config = Settings(mode=mode, enable_query_expansion=provided,
                      sqlite_path=tmp_path / "state.db", qdrant_path=tmp_path / "qdrant")
    background = FakeConsolidator(TokenCounter())
    app = create_app(config, llm=Chat(), embedding=FakeEmbedding(), consolidation=background,
                     compaction=background, query_expansion_model=Expansion() if provided else None, start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            app.state.memory.repo.append_user_turn(scope, "Dana likes gardening.", 4)
            events = [event async for event in app.state.chat.events(
                scope, "What does Dana do to unwind?", read_only=True, persist_turn=False, collect_evidence_trace=True,
            )]
            return dict(events)["done"]["telemetry"]

    telemetry = asyncio.run(run())
    assert bool(calls) is expected
    assert telemetry.provider_usage.total_tokens == (182 if expected else 105)
    if expected:
        assert json.loads(calls[0][0][-1]["content"]) == {"query": "What does Dana do to unwind?"}
        assert telemetry.query_expansion.expanded_queries == ["relaxation leisure", "stress relief hobbies"]
        assert telemetry.usage["expansion_tokens"] == 77
        assert any(item.expanded_queries for item in telemetry.evidence_trace)
    else:
        assert "query_expansion" not in telemetry.model_dump()


def test_query_expansion_is_opt_in_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("MEMWEAVE_ENABLE_QUERY_EXPANSION", raising=False)
    assert Settings(mode="fake", sqlite_path=tmp_path / "state.db", qdrant_path=tmp_path / "qdrant").enable_query_expansion is False
    monkeypatch.setenv("MEMWEAVE_ENABLE_QUERY_EXPANSION", "true")
    assert Settings.from_env(tmp_path / "missing.env").enable_query_expansion is True
