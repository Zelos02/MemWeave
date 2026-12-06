import asyncio
import json

import httpx
import pytest

from eval.v4_6_phase1b_qe_meter import BudgetBlocked, QEMeter, QETransport, ReceiptUnavailable, qe_operation
from memweave.config import Provider, Settings


TARGET = "conv-26:24"
QUESTION = "What helps the person unwind?"
CHAT = "https://api.deepseek.com/chat/completions"
EMBEDDING = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
RERANK = "https://dashscope.aliyuncs.com/compatible-api/v1/reranks"
QUERIES = ["practice relaxation", "creative hobbies"]


def meter_for(path, **kwargs):
    deepseek = Provider("https://api.deepseek.com", "test-key", "deepseek-flash", "disabled")
    settings = Settings(chat=deepseek, consolidation=deepseek,
                        embedding=Provider(EMBEDDING.removesuffix("/embeddings"), "test-key", "text-embedding-v4"),
                        rerank=Provider(RERANK, "test-key", "qwen3-rerank"))
    targets = {TARGET: QUESTION}
    return QEMeter(path, "fixture", settings, stage_a_targets=targets, stage_b_targets=targets, **kwargs)


def structured(user, *, tokens=96, system="fixture"):
    return {"model": "deepseek-flash", "messages": [{"role": "system", "content": system},
                                                     {"role": "user", "content": json.dumps(user)}],
            "max_tokens": tokens, "stream": False, "thinking": {"type": "disabled"}, "temperature": 0}


def expansion():
    return {**structured({"query": QUESTION}), "response_format": {"type": "json_object"}}


def embed(queries):
    return {"model": "text-embedding-v4", "input": queries, "encoding_format": "float"}


def rerank():
    return {"model": "qwen3-rerank", "query": QUESTION, "documents": ["one", "two"], "top_n": 2}


def answer():
    return {**structured({}, tokens=640), "stream": True, "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": QUESTION}]}


def test_phase1b_stage_routes_replay_retrieval_and_count_all_deepseek(tmp_path):
    meter = meter_for(tmp_path)
    dispatched = []

    async def provider(request):
        payload = json.loads(request.content)
        dispatched.append((request.url, payload))
        if str(request.url) != CHAT:
            return httpx.Response(200, json={"usage": {"total_tokens": 14}})
        if payload["stream"]:
            # Exercise real byte-stream buffering and SSE settlement before model parsing.
            class Stream(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield b'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":9}}\n\n'
                    yield b"data: [DONE]\n\n"

            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Stream())
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"queries": QUERIES})}}],
                                         "usage": {"total_tokens": 40}})

    async def run():
        async with httpx.AsyncClient(transport=QETransport(meter, httpx.MockTransport(provider))) as client:
            with qe_operation("A", TARGET, QUESTION):
                with pytest.raises(ValueError, match="Stage B chat"):
                    await client.post(CHAT, json=answer())
                with pytest.raises(ValueError, match="generated"):
                    await client.post(EMBEDDING, json=embed([QUESTION]))
                with pytest.raises(ValueError, match="96-token"):
                    await client.post(CHAT, json=structured({"query": QUESTION}, tokens=2048))
                await client.post(CHAT, json=expansion())
                with pytest.raises(ValueError, match="generated"):
                    await client.post(EMBEDDING, json=embed(["prefabricated", "not generated"]))
                await client.post(EMBEDDING, json=embed(QUERIES))
                await client.post(RERANK, json=rerank())
            with qe_operation("B", TARGET, QUESTION), pytest.raises(ValueError, match="requires the Stage A gate"):
                await client.post(CHAT, json=answer())

            meter.authorize_stage_b()
            with qe_operation("B", TARGET, QUESTION) as active:
                await client.post(CHAT, json=expansion())
                await client.post(EMBEDDING, json=embed(QUERIES))
                await client.post(RERANK, json=rerank())
                assert active.replays == [1, 2, 3]
                async with client.stream("POST", CHAT, json=answer()) as response:
                    assert [line async for line in response.aiter_lines()][-2] == "data: [DONE]"
            with qe_operation("B", TARGET, QUESTION, phase="judge"):
                await client.post(CHAT, json=structured(
                    {"dataset": "locomo", "question": QUESTION, "response": "Volunteering"},
                    tokens=2048, system="You grade a memory benchmark. Reply with exactly yes or no.",
                ))

    asyncio.run(run())
    bill = meter.snapshot()
    assert len(dispatched) == bill["requests"] == 5
    assert bill["deepseek_reported_tokens"] == bill["deepseek_committed_tokens"] == 189
    assert (bill["routes"]["expansion"]["reported_tokens"], bill["routes"]["chat"]["reported_tokens"],
            bill["routes"]["judge"]["reported_tokens"]) == (40, 109, 40)
    assert bill["routes"]["consolidation"]["requests"] == 0
    assert all(bill["routes"][route]["replayed_requests"] == 1 for route in ("expansion", "embedding", "rerank"))
    assert not bill["unresolved_dispatched_requests"]


def test_phase1b_unreceipted_dispatch_keeps_reservation_and_cannot_repeat(tmp_path):
    dispatched = 0

    async def no_usage(_):
        nonlocal dispatched
        dispatched += 1
        return httpx.Response(429, json={})

    async def try_expansion(meter):
        async with httpx.AsyncClient(transport=QETransport(meter, httpx.MockTransport(no_usage))) as client:
            with qe_operation("A", TARGET, QUESTION), pytest.raises(ReceiptUnavailable):
                await client.post(CHAT, json=expansion())

    meter = meter_for(tmp_path)
    asyncio.run(try_expansion(meter))
    assert meter.charged == meter.started[1]["reserve"] > 96
    assert meter.unresolved(target=TARGET) == [meter.started[1]]

    reopened = meter_for(tmp_path)
    asyncio.run(try_expansion(reopened))
    assert reopened.charged == meter.charged
    assert reopened.snapshot()["deepseek_reported_tokens"] == 0
    assert dispatched == 1


def test_phase1b_budget_admission_blocks_without_dispatch(tmp_path):
    meter = meter_for(tmp_path, limit=100)

    async def reject_transport(_):
        pytest.fail("A request that cannot reserve its maximum cost reached the provider")

    async def run():
        async with httpx.AsyncClient(transport=QETransport(meter, httpx.MockTransport(reject_transport))) as client:
            with qe_operation("A", TARGET, QUESTION), pytest.raises(BudgetBlocked):
                await client.post(CHAT, json=expansion())

    asyncio.run(run())
    bill = meter.snapshot()
    assert bill["requests"] == bill["deepseek_committed_tokens"] == 0
    assert bill["capacity_blocks"][0]["remaining"] == 100
