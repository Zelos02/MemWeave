import asyncio
import json

import httpx
import pytest

from memweave.api.app import create_app
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter
from memweave.llm import (
    LLMDelta, OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics, ToolCall,
)


def test_openai_compatible_stream_and_independent_embedding_route():
    messages = [
        {"role": "system", "content": "请核对数据。", "name": "context-rules"},
        {"role": "assistant", "content": "已保存。", "name": "assistant-turn-id", "tool_calls": [
            {"id": "earlier-call", "type": "function", "function": {"name": "record_memory", "arguments": "{}"}}
        ]},
        {"role": "tool", "content": '{"status":"saved"}', "tool_call_id": "earlier-call"},
        {"role": "user", "content": "目前预算是多少？", "name": "stored-turn-id"},
    ]
    frames = [
        {"delta": {"content": "正在查询"}},
        {
            "delta": {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call-1",
                        "function": {"name": "get_task", "arguments": '{"slot_key":'},
                    }
                ]
            }
        },
        {
            "delta": {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call-1",
                        "function": {"name": "_history", "arguments": '"budget"}'},
                    }
                ]
            },
            "finish_reason": "tool_calls",
        },
    ]
    sse = "".join(f"data: {json.dumps({'choices': [frame]})}\n\n" for frame in frames)
    sse += "data: [DONE]\n\n"
    endpoints = []

    def respond(request):
        payload = json.loads(request.content)
        endpoints.append((request.url.host, request.url.path))
        if request.url.host == "conversation.invalid":
            assert request.headers["Authorization"] == "Bearer chat-only"
            assert payload["model"] == "cross-session-chat"
            assert payload["messages"] == [
                messages[0],
                {"role": "assistant", "content": "已保存。", "tool_calls": messages[1]["tool_calls"]},
                messages[2],
                {"role": "user", "content": "目前预算是多少？"},
            ]
            assert payload["stream"] is True
            assert payload["stream_options"] == {"include_usage": True}
            assert payload["max_tokens"] == 29
            assert payload["tools"][0]["function"]["name"] == "get_task_history"
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        assert request.headers["Authorization"] == "Bearer embedding-only"
        assert payload["model"] == "knowledge-embedding"
        assert payload["input"] == ["预算", "冲突消解"]
        return httpx.Response(
            200, json={"data": [{"index": 1, "embedding": [3, 4]}, {"index": 0, "embedding": [1, 2]}]}
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            chat = OpenAIChat(
                client, Provider("https://conversation.invalid/v1/", "chat-only", "cross-session-chat")
            )
            embedding = OpenAIEmbedding(
                client, Provider("https://vectors.invalid/v1", "embedding-only", "knowledge-embedding")
            )
            tools = [{"type": "function", "function": {"name": "get_task_history"}}]
            output = [event async for event in chat.stream(messages, tools=tools, max_tokens=29)]
            assert output == [
                LLMDelta(text="正在查询"),
                LLMDelta(tool_call=ToolCall("call-1", "get_task_history", '{"slot_key":"budget"}')),
            ]
            assert await embedding.embed(["预算", "冲突消解"]) == [[1, 2], [3, 4]]

    asyncio.run(run())
    assert messages[1]["name"] == "assistant-turn-id"
    assert messages[3]["name"] == "stored-turn-id"
    assert endpoints == [
        ("conversation.invalid", "/v1/chat/completions"),
        ("vectors.invalid", "/v1/embeddings"),
    ]


def test_chat_stream_yields_usage_without_metrics_and_preserves_reported_total():
    def respond(request):
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        frames = [
            {"choices": [{"delta": {"content": "答复"}, "finish_reason": "stop"}], "usage": None},
            {"choices": [], "usage": {"prompt_tokens": 123, "completion_tokens": 7, "total_tokens": 137}},
        ]
        stream = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        return httpx.Response(200, text=stream + "data: [DONE]\n\n")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = Provider("https://conversation.invalid/v1", "test", "chat")
            chat = OpenAIChat(client, route)
            events = [event async for event in chat.stream([], tools=[], max_tokens=20)]
            assert events[0] == LLMDelta(text="答复")
            assert len(events) == 2
            assert events[1].text == "" and events[1].tool_call is None
            usage = events[1].usage
            assert usage.model_dump() == {"prompt_tokens": 123, "output_tokens": 7, "total_tokens": 137}
            assert (usage + usage).model_dump() == {"prompt_tokens": 246, "output_tokens": 14, "total_tokens": 274}

    asyncio.run(run())


def test_chat_stream_aggregates_openai_usage_from_all_tool_steps(tmp_path):
    def respond(request):
        payload = json.loads(request.content)
        assert payload["stream_options"] == {"include_usage": True}
        if payload["messages"][-1]["role"] == "tool":
            choice = {"delta": {"content": "目前没有预算记载。"}, "finish_reason": "stop"}
            provider_usage = {"prompt_tokens": 202, "completion_tokens": 7, "total_tokens": 209}
        else:
            choice = {"delta": {"tool_calls": [{
                "index": 0, "id": "check-budget",
                "function": {"name": "get_task_history", "arguments": '{"slot_key":"budget"}'},
            }]}, "finish_reason": "tool_calls"}
            provider_usage = {"prompt_tokens": 100, "completion_tokens": 4, "total_tokens": 106}
        frames = [{"choices": [choice]}, {"choices": [], "usage": provider_usage}]
        stream = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        return httpx.Response(200, text=stream + "data: [DONE]\n\n")

    async def run():
        settings = Settings(sqlite_path=tmp_path / "usage.db", qdrant_path=tmp_path / "vectors")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as provider:
            route = Provider("https://conversation.invalid/v1", "test", "chat")
            app = create_app(settings, llm=OpenAIChat(provider, route), start_worker=False)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    response = await client.post("/api/v1/chat/stream", json={
                        "user_id": "u", "project_id": "p", "task_id": "t", "session_id": "s",
                        "message": "最初的预算是什么？",
                    })
        response.raise_for_status()
        events = {}
        for frame in response.text.strip().split("\n\n"):
            label, data = frame.split("\n", 1)
            events[label.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))
        expected = {"prompt_tokens": 302, "output_tokens": 11, "total_tokens": 315}
        assert events["telemetry"]["provider_usage"] == expected
        assert events["done"]["telemetry"]["provider_usage"] == expected
        assert events["done"]["telemetry"]["usage"]["provider_calls"] == 2

    asyncio.run(run())


def test_embedding_cache_deduplicates_misses_and_preserves_order():
    requests = []
    vectors = {"甲": [1, 2], "乙": [3, 4], "丙": [5, 6]}
    metrics = ProviderMetrics()

    def respond(request):
        texts = json.loads(request.content)["input"]
        requests.append(texts)
        return httpx.Response(200, json={"data": [
            {"index": index, "embedding": vectors[text]}
            for index, text in reversed(list(enumerate(texts)))
        ]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            embedding = OpenAIEmbedding(client, Provider("https://vectors.invalid/v1", "test", "embed"), metrics)
            assert await embedding.embed([]) == []
            initial = await embedding.embed(["甲", "乙", "乙"])
            assert initial == [[1, 2], [3, 4], [3, 4]]
            initial[0][0] = 100
            assert await embedding.embed(["甲"]) == [[1, 2]]
            assert await embedding.embed(["乙", "丙", "甲", "丙"]) == [[3, 4], [5, 6], [1, 2], [5, 6]]

    asyncio.run(run())
    assert requests == [["甲", "乙"], ["丙"]]
    assert metrics.snapshot()["embedding"]["requests"] == 2


def test_embedding_cache_evicts_least_recent_and_retries_failed_misses(monkeypatch):
    requests = []
    monkeypatch.setattr(OpenAIEmbedding, "_cache_size", 2)

    def respond(request):
        texts = json.loads(request.content)["input"]
        requests.append(texts)
        if texts == ["乙"] and requests.count(["乙"]) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            embedding = OpenAIEmbedding(
                client, Provider("https://vectors.invalid/v1", "test", "embed"), retry_transient=False,
            )
            for text in ("甲", "乙", "甲", "丙", "甲"):
                assert await embedding.embed([text]) == [[1, 2]]
            with pytest.raises(httpx.HTTPStatusError):
                await embedding.embed(["乙"])
            assert await embedding.embed(["乙"]) == [[1, 2]]

    asyncio.run(run())
    assert requests == [["甲"], ["乙"], ["丙"], ["乙"], ["乙"]]


def test_consolidation_route_reports_provider_usage_when_available():
    counter = TokenCounter()
    messages = [{"role": "user", "content": "待整理用户信息"}]
    content = '{"candidates":[]}'
    usage = iter(({"prompt_tokens": 42, "completion_tokens": 3}, None))

    def respond(request):
        assert str(request.url) == "https://consolidation.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer consolidation-only"
        payload = json.loads(request.content)
        assert payload["model"] == "consolidation-model"
        assert payload["messages"] == messages
        assert payload["stream"] is False
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}}],
            "usage": next(usage),
        })

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = Provider("https://consolidation.invalid/v1", "consolidation-only", "consolidation-model")
            model = OpenAIConsolidation(client, route, counter)
            reported = await model.complete(messages, operation="extract")
            measured = await model.complete(messages, operation="extract")
            assert reported.text == measured.text == content
            assert reported.usage.model_dump() == {
                "prompt_tokens": 42, "output_tokens": 3, "total_tokens": 45
            }
            assert measured.usage.prompt_tokens == counter.messages(messages)
            assert measured.usage.output_tokens == counter(content)

    asyncio.run(run())


@pytest.mark.parametrize(("statuses", "retry_transient"), [
    ([429, 200], True),
    ([503, 502, 200], True),
    ([503, 503, 503], True),
    ([402], True),
    ([401], True),
    ([400], True),
    ([429], False),
])
def test_consolidation_retries_only_transient_http_failures(statuses, retry_transient):
    responses = iter(statuses)
    metrics = ProviderMetrics()

    def respond(request):
        status = next(responses)
        return httpx.Response(status, json={"choices": [{"message": {"content": "{}"}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = Provider("https://consolidation.invalid/v1", "test", "compact")
            model = OpenAIConsolidation(client, route, TokenCounter(), metrics, retry_transient=retry_transient)
            if statuses[-1] == 200:
                assert (await model.complete([], operation="extract")).text == "{}"
            else:
                with pytest.raises(httpx.HTTPStatusError) as exc:
                    await model.complete([], operation="extract")
                assert exc.value.response.status_code == statuses[-1]

    asyncio.run(run())
    observed = [call["http_status"] or 200 for call in metrics.calls["consolidation"]]
    assert observed == statuses


def test_embedding_and_rerank_retry_transient_gateway_failures():
    responses = {"vectors.invalid": iter((502, 200)), "ranking.invalid": iter((503, 200))}
    metrics = ProviderMetrics()

    def respond(request):
        status = next(responses[request.url.host])
        if status != 200:
            return httpx.Response(status)
        if request.url.host == "vectors.invalid":
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.25]}]})
        return httpx.Response(200, json={"results": [
            {"index": 0, "relevance_score": 0.75}, {"index": 1, "relevance_score": 0.25},
        ]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            embedding = OpenAIEmbedding(client, Provider("https://vectors.invalid/v1", "test", "embed"), metrics)
            reranker = OpenAIReranker(client, Provider("https://ranking.invalid/v1/rerank", "test", "rank"), metrics)
            assert await embedding.embed(["甲"]) == [[0.25]]
            assert await reranker.rerank("问句", ["乙", "丙"]) == [0.75, 0.25]
            assert await embedding.embed(["甲"]) == [[0.25]]

    asyncio.run(run())
    assert [call["http_status"] for call in metrics.calls["embedding"]] == [502, None]
    assert [call["http_status"] for call in metrics.calls["rerank"]] == [503, None]
