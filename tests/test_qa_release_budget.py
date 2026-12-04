import asyncio
import json
from pathlib import Path

import httpx
import pytest

from eval.benchmark_runtime import BenchmarkTransport
from eval.qa_v3_3_1 import BudgetedTransport, DeepSeekBudget
from eval import qa_cross_domain, qa_live, qa_v3_4
from memweave.config import Provider, Settings


DEEPSEEK = "https://api.deepseek.com/v1/chat/completions"
PAYLOAD = {"messages": [{"role": "user", "content": "Check the state."}], "max_tokens": 32}


def test_deepseek_budget_shared_by_independent_clients():
    sent = []

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(200, json={"usage": {"total_tokens": 15}})

    async def run():
        budget = DeepSeekBudget(BenchmarkTransport.reservation(PAYLOAD) + 14)
        async with httpx.AsyncClient(transport=BudgetedTransport(budget, httpx.MockTransport(handler))) as client:
            await client.post("https://dashscope.aliyuncs.com/v1/embeddings", json={})
            await client.post(DEEPSEEK, json=PAYLOAD)
        async with httpx.AsyncClient(transport=BudgetedTransport(budget, httpx.MockTransport(handler))) as client:
            with pytest.raises(RuntimeError, match="cannot reserve"):
                await client.post(DEEPSEEK, json=PAYLOAD)
        assert budget.snapshot()["reported_tokens"] == 15
        assert budget.snapshot()["attempts"] == 1
        assert sent == ["dashscope.aliyuncs.com", "api.deepseek.com"]

    asyncio.run(run())


def test_deepseek_reserves_failed_transmission_separately_from_clear_rejection():
    responses = iter([429, 503, 0])

    def handler(request):
        status = next(responses)
        if not status:
            raise httpx.RemoteProtocolError("disconnected", request=request)
        return httpx.Response(status, json={"error": "Unavailable"})

    async def run():
        reserve = BenchmarkTransport.reservation(PAYLOAD)
        budget = DeepSeekBudget(3 * reserve)
        async with httpx.AsyncClient(transport=BudgetedTransport(budget, httpx.MockTransport(handler))) as client:
            assert (await client.post(DEEPSEEK, json=PAYLOAD)).status_code == 429
            assert budget.unreported == 0
            assert (await client.post(DEEPSEEK, json=PAYLOAD)).status_code == 503
            with pytest.raises(httpx.RemoteProtocolError):
                await client.post(DEEPSEEK, json=PAYLOAD)
        assert budget.unreported == 2 * reserve
        assert budget.reserved == 0
        assert budget.attempt_errors == {429: 1, 503: 1}

    asyncio.run(run())


def test_deepseek_stream_settles_from_usage_or_keeps_its_reservation():
    class Frames(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"usage":{"total_tokens":23}}\n\n'
            yield b'data: [DONE]\n\n'

    def handler(request):
        return httpx.Response(200, stream=Frames())

    async def run():
        budget = DeepSeekBudget(10_000)
        async with httpx.AsyncClient(transport=BudgetedTransport(budget, httpx.MockTransport(handler))) as client:
            async with client.stream("POST", DEEPSEEK, json={**PAYLOAD, "stream": True}) as response:
                assert budget.reserved > 0
                await response.aread()
            async with client.stream("POST", DEEPSEEK, json={**PAYLOAD, "stream": True}):
                pass
        assert budget.reported == 23
        assert budget.unreported == BenchmarkTransport.reservation(PAYLOAD)
        assert budget.reserved == 0

    asyncio.run(run())


def test_v34_named_reports_share_the_approved_limit(tmp_path, monkeypatch):
    deepseek = Provider("https://api.deepseek.com", "test", "test")
    embedding = Provider("https://embedding.invalid", "test", "test")
    settings = Settings(mode="openai", chat=deepseek, consolidation=deepseek, embedding=embedding)
    monkeypatch.setattr(Settings, "from_env", lambda path: settings)
    runs = []

    def fake_suite(argv, *, provider_transport):
        budget = provider_transport.__self__
        assert budget.limit == 240_000
        assert not runs or budget is runs[-1][1]
        path = Path(argv[argv.index("--output") + 1])
        runs.append((path, budget))
        budget.reported += 47_000
        qa_live.write_report(path, {"passed": 12, "failed": 0, "complete": True})
        return 0

    monkeypatch.setattr(qa_cross_domain, "main", fake_suite)
    monkeypatch.setattr(qa_live, "main", fake_suite)
    assert qa_v3_4.main(["--output-dir", str(tmp_path)]) == 0
    assert [path.name for path, _ in runs] == [
        "qa_cross_domain_results_v3_4_run1.json",
        "qa_cross_domain_results_v3_4_run2.json",
        "qa_cross_domain_results_v3_4_run3.json",
        "qa_live_results_v3_4.json",
    ]
    assert json.loads(runs[-1][0].read_text(encoding="utf-8"))["deepseek_budget"]["end"]["reported_tokens"] == 188_000
    with pytest.raises(SystemExit):
        qa_v3_4.main(["--output-dir", str(tmp_path)])
    assert len(runs) == 4
