import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from memweave.config import Provider, Settings
from memweave.core.memory import MemoryService
from memweave.llm import FakeEmbedding, OpenAIReranker, ProviderMetrics
from memweave.schemas import Memory, Scope


SCOPE = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
AS_OF = datetime(2026, 12, 3, tzinfo=UTC)


class LexicalRepository:
    def __init__(self, count):
        self.rows = [Memory(
            **SCOPE.model_dump(), memory_id=f"m{i}", visibility="task", memory_type="fact",
            slot_key=f"slot{i}", content=f"文档{i}", version=1, status="active", valid_from=AS_OF,
            valid_to=None, superseded_by=None, source_turn_id=f"turn{i}", source_turn_seq=i,
            created_by="explicit_api",
        ) for i in range(1, count + 1)]

    def search_fts(self, scope, query, mode, as_of, slot_key, limit):
        return self.rows[:limit]

    def get_visible_memories(self, scope, ids, mode, as_of, slot_key):
        return [row for row in self.rows if row.memory_id in ids]


def test_rerank_settings_are_optional_and_retrieval_limit_is_validated(tmp_path, monkeypatch):
    for name in ("RERANK_BASE_URL", "RERANK_API_KEY", "RERANK_MODEL", "MEMWEAVE_RETRIEVAL_LIMIT"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("RERANK_BASE_URL=\nRERANK_API_KEY=\nRERANK_MODEL=\n", encoding="utf-8")
    settings = Settings.from_env(env)
    assert settings.rerank == Provider()
    assert settings.retrieval_limit == 8

    monkeypatch.setenv("RERANK_BASE_URL", "https://rerank.invalid/v1")
    with pytest.raises(ValueError, match="RERANK_BASE_URL, RERANK_API_KEY and RERANK_MODEL"):
        Settings.from_env(env)
    monkeypatch.setenv("RERANK_API_KEY", "test")
    monkeypatch.setenv("RERANK_MODEL", "rank")
    monkeypatch.setenv("MEMWEAVE_RETRIEVAL_LIMIT", "30")
    settings = Settings.from_env(env)
    assert settings.rerank == Provider("https://rerank.invalid/v1", "test", "rank")
    assert settings.retrieval_limit == 30
    for invalid in ("0", "31"):
        monkeypatch.setenv("MEMWEAVE_RETRIEVAL_LIMIT", invalid)
        with pytest.raises(ValueError, match="MEMWEAVE_RETRIEVAL_LIMIT"):
            Settings.from_env(env)


@pytest.mark.parametrize(("path", "expected"), [
    ("/v1/rerank", ["/v1/rerank"]),
    ("/v1/reranks", ["/v1/reranks"]),
    ("/v1/services/rerank/text-rerank/text-rerank", ["/v1/services/rerank/text-rerank/text-rerank"]),
    ("/v1", ["/v1/rerank", "/v1/reranks"]),
])
def test_rerank_provider_paths_payloads_and_usage(path, expected):
    paths = []
    metrics = ProviderMetrics()
    native = path.endswith("/text-rerank")

    def respond(request):
        paths.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer test"
        body = json.loads(request.content)
        inputs = {"query": "问句", "documents": ["甲", "乙"]}
        assert body == ({"model": "rank", "input": inputs, "parameters": {"top_n": 2}} if native else {
            "model": "rank", **inputs, "top_n": 2,
        })
        if path == "/v1" and request.url.path.endswith("/rerank"):
            return httpx.Response(404)
        result = {"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}]}
        return httpx.Response(200, json={**({"output": result} if native else result), "usage": {"total_tokens": 19}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            reranker = OpenAIReranker(client, Provider(f"https://rerank.invalid{path}", "test", "rank"), metrics)
            assert await reranker.rerank("问句", ["甲", "乙"]) == [0.2, 0.9]

    asyncio.run(run())
    assert paths == expected
    assert metrics.snapshot()["rerank"]["usage"] == {"total_tokens": 19}
    assert metrics.snapshot()["rerank"]["successful_requests"] == 1


def test_freshness_is_current_only_and_rrf_is_unmodified():
    class NoEmbedding:
        async def embed(self, texts):
            pytest.fail("A lexical-only search must not call Embedding")

    service = MemoryService(LexicalRepository(2), None, NoEmbedding())

    async def run():
        for mode, sequence in (("current", [2, 1]), ("history", [1, 2]), ("as_of", [1, 2])):
            evidence, selected = await service.search(SCOPE, "问句", mode, AS_OF, allow_dense=False)
            assert [row.source_turn_seq for row in selected] == sequence
            assert {item.fts_rank: item.rrf_score for item in evidence} == {1: 1 / 61, 2: 1 / 62}

    asyncio.run(run())


@pytest.mark.parametrize("failure", [None, "timeout", "http", "invalid"])
def test_rerank_keeps_tail_and_falls_back_losslessly(failure, caplog):
    sent = []

    def respond(request):
        documents = json.loads(request.content)["documents"]
        sent.append(documents)
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if failure == "http":
            return httpx.Response(500)
        scores = [{"index": i, "relevance_score": i / len(documents)} for i in range(len(documents))]
        if failure == "invalid":
            scores[-1]["index"] = 0
        return httpx.Response(200, json={"results": scores})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = Provider("https://rerank.invalid/v1/rerank", "test", "rank")
            service = MemoryService(LexicalRepository(25), None, FakeEmbedding(), OpenAIReranker(client, route))
            local = await service.search(SCOPE, "问句", limit=22, allow_dense=False)
            assert not sent
            reranked = await service.search(SCOPE, "问句", limit=22, allow_dense=False, use_rerank=True)
        assert sent == [[row.content for row in local[0][:20]]]
        if failure:
            assert reranked == local
            assert "Reranking failed; using local scores" in caplog.text
        else:
            evidence, selected = reranked
            assert [row.memory_id for row in evidence[:20]] == [row.memory_id for row in reversed(local[0][:20])]
            assert evidence[20:] == local[0][20:]
            assert [row.memory_id for row in selected] == [row.memory_id for row in evidence[:22]]
            assert evidence[0].rerank_score == 0.95
            assert evidence[0].rrf_score == local[0][19].rrf_score

    asyncio.run(run())


def test_rerank_success_cache_is_bounded_lru_and_singletons_are_local(monkeypatch):
    sent = []

    def respond(request):
        payload = json.loads(request.content)
        sent.append((payload["model"], payload["query"], payload["documents"]))
        return httpx.Response(200, json={"results": [
            {"index": 0, "relevance_score": 0.25}, {"index": 1, "relevance_score": 0.75},
        ]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = Provider("https://rerank.invalid/v1/rerank", "test", "rank")
            reranker = OpenAIReranker(client, route)
            assert reranker._cache_size == 256
            monkeypatch.setattr(reranker, "_cache_size", 2)
            assert await reranker.rerank("问句", []) == []
            assert await reranker.rerank("问句", ["甲"]) == [1.0]
            assert not sent

            docs = ["甲", "乙"]
            result = await reranker.rerank("问句", docs)
            result[0] = 1.0
            assert await reranker.rerank("另一问句", docs) == [0.25, 0.75]
            assert await reranker.rerank("问句", docs) == [0.25, 0.75]
            assert await reranker.rerank("问句", docs[::-1]) == [0.25, 0.75]
            assert await reranker.rerank("问句", docs) == [0.25, 0.75]
            assert await reranker.rerank("另一问句", docs) == [0.25, 0.75]

            reranker.route = Provider(route.base_url, route.api_key, "rank-next")
            assert await reranker.rerank("问句", docs) == [0.25, 0.75]

    asyncio.run(run())
    assert sent == [
        ("rank", "问句", ["甲", "乙"]), ("rank", "另一问句", ["甲", "乙"]),
        ("rank", "问句", ["乙", "甲"]), ("rank", "另一问句", ["甲", "乙"]),
        ("rank-next", "问句", ["甲", "乙"]),
    ]


def test_rerank_failures_are_not_cached():
    responses = iter([
        httpx.Response(500),
        httpx.Response(200, json={"results": [{"index": 1, "relevance_score": 0.75}]}),
        httpx.Response(200, json={"results": [
            {"index": 0, "relevance_score": 0.25}, {"index": 1, "relevance_score": 0.75},
        ]}),
    ])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: next(responses))) as client:
            route = Provider("https://rerank.invalid/v1/rerank", "test", "rank")
            reranker = OpenAIReranker(client, route, retry_transient=False)
            with pytest.raises(httpx.HTTPStatusError):
                await reranker.rerank("问句", ["甲", "乙"])
            with pytest.raises(ValueError, match="unexpected number"):
                await reranker.rerank("问句", ["甲", "乙"])
            assert await reranker.rerank("问句", ["甲", "乙"]) == [0.25, 0.75]
            assert await reranker.rerank("问句", ["甲", "乙"]) == [0.25, 0.75]

    asyncio.run(run())
