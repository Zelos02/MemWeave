import asyncio
import json
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from eval import smoke_live
from memweave.api.app import create_app
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, ProviderMetrics
from memweave.schemas import MemoryWrite, Scope
from memweave.storage import qdrant_store
from memweave.storage.sqlite_store import SQLiteRepository


def test_smoke_fake_mode_returns_without_constructing_live_app(tmp_path, monkeypatch, capsys):
    config = tmp_path / "offline.env"
    config.write_text("MEMWEAVE_MODE=fake\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["smoke_live", "--env", str(config)])
    monkeypatch.delenv("MEMWEAVE_MODE", raising=False)

    def unexpected(**kwargs):
        raise AssertionError("A fake smoke run must not initialize live providers")

    monkeypatch.setattr(smoke_live, "create_app", unexpected)
    assert smoke_live.main() == 0
    assert "fake" in capsys.readouterr().out


def test_smoke_tracks_actual_usage_and_optional_stream_flag_fallback():
    metrics = ProviderMetrics()
    sent = []

    def response(request):
        packet = json.loads(request.content)
        sent.append((request.url.host, packet))
        if request.url.host == "embedding.test":
            return httpx.Response(200, json={
                "data": [{"index": 0, "embedding": [1, 0]}], "usage": {"prompt_tokens": 7, "total_tokens": 7},
            })
        if request.url.host == "consolidation.test":
            return httpx.Response(200, json={
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            })
        if request.url.host == "compat.test" and "stream_options" in packet:
            return httpx.Response(400, json={"error": {"message": "unsupported stream_options"}})
        if request.url.host == "chat.test" and sum(host == "chat.test" for host, _ in sent) == 1:
            raise httpx.ConnectError("TLS connection interrupted before the request", request=request)
        stream = 'data: {"choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\n'
        if request.url.host == "chat.test":
            stream += 'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":2,"total_tokens":14}}\n\n'
        return httpx.Response(200, text=stream + "data: [DONE]\n\n")

    async def exercise():
        messages = [{"role": "user", "content": "ping"}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
            for host in ("chat.test", "compat.test"):
                model = OpenAIChat(http, Provider(f"https://{host}", "test", "chat", "disabled"), metrics)
                events = [delta async for delta in model.stream(messages, tools=[], max_tokens=20)]
                assert [delta.text for delta in events if delta.text] == ["OK"]
                usages = [delta.usage.model_dump() for delta in events if delta.usage is not None]
                assert usages == ([{"prompt_tokens": 12, "output_tokens": 2, "total_tokens": 14}]
                                  if host == "chat.test" else [])
            completion = OpenAIConsolidation(
                http, Provider("https://consolidation.test", "test", "compact", "disabled"), TokenCounter(), metrics,
            )
            await completion.complete(messages, operation="extract")
            embedding = OpenAIEmbedding(http, Provider("https://embedding.test", "test", "embed"), metrics)
            await embedding.embed(["test"])

    asyncio.run(exercise())
    routes = metrics.snapshot()
    assert routes["chat"]["requests"] == 4
    assert routes["chat"]["successful_requests_without_usage"] == 1
    assert routes["chat"]["usage"] == {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14}
    assert routes["consolidation"]["usage"]["total_tokens"] == 13
    assert routes["embedding"]["usage"] == {"prompt_tokens": 7, "total_tokens": 7}
    assert sent[0][1]["thinking"] == {"type": "disabled"}
    assert "stream_options" in sent[2][1] and "stream_options" not in sent[3][1]


def test_remote_qdrant_uses_an_alias_without_opening_local_directory(tmp_path, monkeypatch):
    local_sdk = QdrantClient(":memory:")
    connection = {}

    def remote_client(**kwargs):
        connection.update(kwargs)
        return local_sdk

    monkeypatch.setattr(qdrant_store, "QdrantClient", remote_client)
    local_path = tmp_path / "unused"
    repo = SQLiteRepository(tmp_path / "index-test.db")
    repo.initialize()
    scope = Scope(user_id="tester", project_id="p", task_id="task", session_id="s")
    turn = repo.append_user_turn(scope, "预算 2000", 4)
    memory = repo.write_memory(scope, MemoryWrite(
        expected_version=0, source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq,
        slot_key="budget", content=turn.content, value=2000, visibility="task", memory_type="task_state",
    )).memory
    vectors = qdrant_store.QdrantVectorStore(
        local_path, url="https://qdrant.test", api_key="test", collection=f"test_{uuid4().hex}",
    )
    try:
        assert connection["url"] == "https://qdrant.test" and connection["api_key"] == "test"
        assert not local_path.exists()
        vectors.upsert(memory, [1, 0])
        assert vectors.search(scope, [1, 0], 5)[0].memory_id == memory.memory_id
        assert vectors.search(scope.model_copy(update={"task_id": "other"}), [1, 0], 5) == []
        assert vectors.rebuild([(memory, [0, 0, 1])], 3) == 1
        assert vectors.search(scope, [0, 0, 1], 5)[0].version == 1
        assert vectors.rebuild([], None) == 0 and vectors.search(scope, [0, 0, 1], 5) == []
    finally:
        vectors.close()


def test_latest_report_can_select_both_phases(tmp_path):
    phase3 = tmp_path / "phase3.json"
    phase4 = tmp_path / "phase4.json"
    for path in (phase3, phase4):
        path.write_text(json.dumps({"phase": path.stem, "summary": {"MemWeave": {}}}), encoding="utf-8")
    settings = Settings(
        sqlite_path=tmp_path / "mem.db", qdrant_path=tmp_path / "qdrant", auto_consolidate=False,
        eval_report=phase3, phase4_eval_report=phase4,
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/eval/latest?report=phase3").json()["phase"] == "phase3"
        assert client.get("/api/v1/eval/latest?report=phase4").json()["phase"] == "phase4"
        assert client.get("/api/v1/eval/latest?report=other").status_code == 422
        phase4.unlink()
        assert client.get("/api/v1/eval/latest").json()["phase"] == "phase3"
