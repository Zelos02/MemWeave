"""Exercise both public clients, real embedded lifetimes and bounded retries."""

import asyncio
from contextlib import asynccontextmanager
import inspect
import json
from typing import is_typeddict

import httpx
import pytest

import memweave
import memweave.client as sdk
from memweave import AsyncMemWeaveClient, MemWeaveAPIError, MemWeaveClient, Scope

SCOPE = Scope(user_id="reader", project_id="sdk", task_id="branch", session_id="first", agent_id="python")
URI = "memweave://task/state"


async def invoke(method, *args, **kwargs):
    result = method(*args, **kwargs)
    return await result if inspect.isawaitable(result) else result


@asynccontextmanager
async def mocked(asynchronous, handler, **kwargs):
    transport = httpx.MockTransport(handler)
    if asynchronous:
        async with AsyncMemWeaveClient(transport=transport, **kwargs) as client:
            yield client
    else:
        with MemWeaveClient(transport=transport, **kwargs) as client:
            yield client


def test_local_lifespan_and_file_release(tmp_path, record_property):
    path = tmp_path / "async.db"

    async def exercise():
        original = asyncio.all_tasks()
        async with AsyncMemWeaveClient.local(path, default_scope=SCOPE) as client:
            assert client.default_scope == SCOPE.model_dump()
            assert (await client.ready())["status"] == "ready"
            event = await client.ingest_agent_event(
                SCOPE, "pearlmarker uses Jade.", memory_type="decision", slot_key="pearl_build",
                value="Jade", source_type="human_confirmed", external_event_id="pearl-jade",
            )
            assert event["memory"]["version"] == 1
            packet = await client.recall_context(dict(client.default_scope, session_id="next"), "pearlmarker")
            assert "Jade" in packet["context_markdown"] and packet["citations"]
            turns = (await client.search_turns(SCOPE, "pearlmarker"))["turns"]
            assert event["source_turn"]["turn_id"] in {t["turn_id"] for t in turns}
            resources = (await client.list_resources())["resources"]
            prompts = (await client.list_prompts())["prompts"]
            assert len(resources) == 4 and len(prompts) == 3
            assert len((await client.list_resource_templates())["resourceTemplates"]) == 6
            assert (await client.read_resource(URI))["contents"][0]["uri"] == URI
            assert (await client.get_prompt("session-handoff"))["messages"]
            assert (await client.get_task_state(SCOPE))["task_id"] == SCOPE.task_id
        await client.aclose()
        renamed = path.rename(tmp_path / "closed.db")
        lazy = AsyncMemWeaveClient.local(renamed, default_scope=SCOPE)
        try:
            results = await asyncio.gather(lazy.ready(), lazy.search_turns(SCOPE, "pearlmarker"))
            assert results[0]["status"] == "ready" and results[1]["turns"]
        finally:
            await lazy.aclose()
        renamed.rename(path)
        await asyncio.sleep(0)
        assert not (asyncio.all_tasks() - original)
        record_property("sdk_local", f"resources={len(resources)},prompts={len(prompts)},renamed=2,orphan_tasks=0")

    asyncio.run(exercise())
    with MemWeaveClient.local(path, default_scope=SCOPE) as client:
        assert client.ready()["status"] == "ready"
        assert client.search_turns(SCOPE, "pearlmarker")["turns"]
        assert client.list_resources()["resources"] and client.list_prompts()["prompts"]


@pytest.mark.parametrize("client", [MemWeaveClient, AsyncMemWeaveClient])
def test_validation(client, tmp_path):
    for options in ({"max_retries": n} for n in (-1, 6, 1.5, True)):
        with pytest.raises(ValueError):
            client(**options)
    for value in (0, -1, 10.1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            client(retry_backoff=value)
    for options in ({"local_preset": "remote"}, {"local_hybrid_tail_backfill": True}):
        with pytest.raises(ValueError):
            client.local(tmp_path / "invalid.db", **options)


def test_typed_results():
    names = ("HealthStatus", "ReadinessStatus", "RecallContextResult", "IngestEventResult",
             "MCPResourceList", "MCPPromptList", "MCPResourceTemplateList", "TaskStateResult", "TurnList")
    for name in names:
        assert name in memweave.__all__ and getattr(memweave, name) is getattr(sdk, name)
        assert is_typeddict(getattr(sdk, name))


@pytest.mark.parametrize("asynchronous", [False, True])
def test_method_contracts(asynchronous, record_property):
    received = []

    def handler(request):
        payload = json.loads(request.content) if request.content else None
        received.append((request, payload))
        result = {"ordinal": len(received)}
        if request.url.path == "/mcp":
            assert request.method == "POST" and payload["jsonrpc"] == "2.0"
            if payload["method"] == "tools/call":
                result = {"structuredContent": result}
            result = {"jsonrpc": "2.0", "id": payload["id"], "result": result}
        return httpx.Response(200, json=result)

    async def run():
        async with mocked(asynchronous, handler) as client:
            calls = (
                (client.ready, (), {}),
                (client.list_turns, (SCOPE,), {"limit": 7}),
                (client.get_session_summary, (SCOPE,), {}),
                (client.get_tool_result, (SCOPE, "a b"), {}),
                (client.analyze_context_relations, (SCOPE, "why"), {"include_scenes": False}),
                (client.compare_strategies, (SCOPE, "compare"), {"enable_semantic_check": False}),
                (client.compact, (SCOPE,), {}),
                (client.rebuild_vector_index, (), {}),
                (client.search_turns, (SCOPE, "phrase"), {"limit": 3}),
                (client.get_task_state, (SCOPE,), {}),
                (client.list_resources, (), {}),
                (client.list_resource_templates, (), {}),
                (client.read_resource, (URI,), {}),
                (client.list_prompts, (), {}),
                (client.get_prompt, ("session-handoff", {"focus": "tests"}), {}),
            )
            for index, (method, args, kwargs) in enumerate(calls, 1):
                result = await invoke(method, *args, **kwargs)
                assert type(result) is dict and result == {"ordinal": index}

    asyncio.run(run())
    assert [(r.method, r.url.path) for r, _ in received[:8]] == [
        ("GET", "/readyz"), ("GET", "/api/v1/turns"), ("GET", "/api/v1/sessions/summary"),
        ("GET", "/api/v1/tool-results/a b"), ("POST", "/api/v1/context/relations"),
        ("POST", "/api/v1/context/compare"), ("POST", "/api/v1/admin/compact"),
        ("POST", "/api/v1/admin/rebuild-vector-index"),
    ]
    assert received[1][0].url.params["limit"] == "7" and b"a%20b" in received[3][0].url.raw_path
    assert received[4][1]["include_scenes"] is False and received[4][1]["limit"] == 6
    assert received[5][1]["enable_semantic_check"] is False and received[5][1]["message"] == "compare"
    assert received[6][1] == SCOPE.model_dump()
    frames = [body for _, body in received[8:]]
    assert [f["method"] for f in frames] == [
        "tools/call", "tools/call", "resources/list", "resources/templates/list", "resources/read",
        "prompts/list", "prompts/get",
    ]
    assert frames[0]["params"]["name"] == "memweave_search_turns"
    assert frames[0]["params"]["arguments"]["limit"] == 3
    assert frames[1]["params"] == {"name": "memweave_get_task_state", "arguments": SCOPE.model_dump()}
    assert frames[4]["params"] == {"uri": URI}
    assert frames[6]["params"] == {"name": "session-handoff", "arguments": {"focus": "tests"}}
    record_property("sdk_methods", f"async={asynchronous},methods={len(received)},rest=8,tools=2,discovery=5")


@pytest.mark.parametrize("asynchronous", [False, True])
def test_read_only_retry_matrix(asynchronous, monkeypatch, record_property):
    calls = []
    delays = []

    async def pause(delay):
        delays.append(delay)

    monkeypatch.setattr(sdk, "sleep", delays.append)
    monkeypatch.setattr(sdk, "async_sleep", pause)

    async def exercise():
        async with mocked(asynchronous, handler, max_retries=2) as client:
            for method, args in ((client.ready, ()), (client.search_memories, (SCOPE, "query")),
                                 (client.search_turns, (SCOPE, "query")), (client.list_resources, ())):
                calls.clear()
                delays.clear()
                assert await invoke(method, *args) == {"ok": True}
                assert len(calls) == 3 and delays == [5.0, 0.4]

        for failure in (502, 504, "transport"):
            attempts = []

            def transient(request):
                attempts.append(request.url)
                if len(attempts) == 1:
                    if failure == "transport":
                        raise httpx.ReadTimeout("delayed", request=request)
                    return httpx.Response(failure)
                return httpx.Response(200, json={"ok": True})

            delays.clear()
            async with mocked(asynchronous, transient, max_retries=1) as client:
                assert await invoke(client.health) == {"ok": True}
            assert len(attempts) == 2 and delays == [0.2]

        def unavailable(request):
            calls.append(request.url.path)
            return httpx.Response(503, json={"detail": "busy"})

        calls.clear()
        delays.clear()
        async with mocked(asynchronous, unavailable) as client:
            with pytest.raises(MemWeaveAPIError):
                await invoke(client.ready)
        assert len(calls) == 1 and delays == []
        async with mocked(asynchronous, unavailable, max_retries=2) as client:
            calls.clear()
            with pytest.raises(MemWeaveAPIError):
                await invoke(client.ready)
            assert len(calls) == 3 and delays == [0.2, 0.4]
            delays.clear()
            source = dict(expected_version=0, source_turn_id="example", source_turn_seq=1)
            change = dict(source, content="Fact", visibility="task", memory_type="fact")
            writes = (
                (client.write_memory, (SCOPE, change), {}),
                (client.ingest_agent_event, (SCOPE, "Fact"), {}),
                (client.update_task_state, (SCOPE, "budget", 5000), source),
                (client.chat, (SCOPE, "hello"), {}),
                (client.compact, (SCOPE,), {}),
                (client.rebuild_vector_index, (), {}),
                (client.consolidate, (), {}),
                (client.mcp_call, ("unknown", {}), {}),
            )
            for method, args, kwargs in writes:
                calls.clear()
                with pytest.raises(MemWeaveAPIError) as rejected:
                    await invoke(method, *args, **kwargs)
                assert rejected.value.status_code == 503
                assert len(calls) == 1 and delays == []
            record_property("sdk_retries", f"async={asynchronous},read=3,cap=5,writes={len(writes)},attempts_each=1")

    def handler(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "999999999"})
        if len(calls) == 2:
            return httpx.Response(503)
        result = {"ok": True}
        if request.url.path == "/mcp":
            frame = json.loads(request.content)
            if frame["method"] == "tools/call":
                result = {"structuredContent": result}
            result = {"jsonrpc": "2.0", "id": frame["id"], "result": result}
        return httpx.Response(200, json=result)

    asyncio.run(exercise())
