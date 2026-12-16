"""Capture the real SDK/Hook JSON-RPC envelopes and run the server packing path offline."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.encoders import jsonable_encoder
from test_dual_granularity import CONFIG, SCOPE, reply

from memweave import AsyncMemWeaveClient, MemWeaveClient
from memweave.api.mcp_server import MemoryTools, RecallContextArguments, TurnSearchArguments
from memweave.config import Settings
from memweave.core import dual_recall
from memweave.core.budget import TokenCounter
from memweave.core.local_evidence import hook_query
from memweave.core.local_memory import LocalMemory
from memweave.core.local_observer import LocalObserver
from memweave.storage.sqlite_store import SQLiteRepository

PRESETS = ("", "local-fast", "local-hybrid", "query-pro", "query-pro-bge", "cognitive-offline",
           "cognitive-full", "cognitive-compact")


@pytest.fixture
def store(tmp_path):
    repo = SQLiteRepository(tmp_path / "contract.db")
    repo.initialize()
    try:
        yield repo
    finally:
        repo.close()


@pytest.mark.parametrize("name", PRESETS)
@pytest.mark.parametrize("override", [False, True], ids=["preset", "override"])
def test_preset_on_the_wire(name, override, store, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations" / "codex"))
    import launcher
    import memory_hooks as hooks

    env = dict(MEMWEAVE_MODE="local", MEMWEAVE_LOCAL_PRESET=name)
    cognitive = name.startswith("cognitive-")
    wide = name in PRESETS[3:]
    if override:
        env.update(MEMWEAVE_CONTEXT_BUDGET="3000", MEMWEAVE_HOOK_TOKEN_BUDGET="1250",
                   MEMWEAVE_QUERY_HEAD_TAIL="false", MEMWEAVE_DUAL_GRANULARITY=str(not cognitive),
                   MEMWEAVE_LISTWISE_TIMEOUT_SEC="3")
    cfg = Settings.from_mapping(env)
    dual = not cognitive if override else cognitive
    assert cfg.dual_granularity is dual
    budget, cap = (3000, 8) if override else (4800, 30) if wide else (1800, 8)
    hook_budget = 2400 if wide and not override else 1250
    assert (cfg.context_budget, cfg.hook_token_budget) == (budget, hook_budget)

    query = "marble color"
    turn = store.append_user_turn(SCOPE, "marble color indigo", 4)
    observer = LocalObserver(store, CONFIG, complete=AsyncMock(return_value=reply(turn.content)))
    asyncio.run(observer.consolidate(SCOPE))
    memory = LocalMemory(store, cfg)
    # Only retrieval and model calls are stubbed. Authorization and both renderers are real.
    memory.planner = memory.listwise = None
    memory.search_joint = AsyncMock(return_value=([], [turn], {}, {}))
    tools = MemoryTools(memory, TokenCounter(offline_only=True))
    tools._first_turns = AsyncMock(return_value=[turn])
    pack = Mock(wraps=dual_recall.auto_layers)
    monkeypatch.setattr(dual_recall, "auto_layers", pack)
    monkeypatch.setattr(dual_recall, "layers", AsyncMock(return_value=(
        [(store.list_memories(SCOPE)[0], turn)], [(store.get_session_scenes(SCOPE)[0], [turn])],
    )))
    wire = []
    scope = SCOPE.model_dump(mode="json")

    def handle(request):
        msg = json.loads(request.content)
        tool, args = msg["params"]["name"], msg["params"]["arguments"]
        wire.append(args)
        if tool == "memweave_search_turns":
            call = tools.search_turns(TurnSearchArguments(**args))
        else:
            assert tool == "memweave_recall_context"
            call = tools.recall_context(RecallContextArguments(**args))
        with ThreadPoolExecutor(1) as pool:
            packet = pool.submit(asyncio.run, call).result()
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"],
                                         "result": {"structuredContent": jsonable_encoder(packet)}})

    transport = httpx.MockTransport(handle)

    async def recall_async(options):
        async with AsyncMemWeaveClient(transport=transport) as client:
            return await client.recall_context(scope, query, **options)

    with MemWeaveClient(transport=transport) as client:
        for options in ({}, {"limit": 3}, {"token_budget": 900}, {"token_budget": 900, "limit": 3}):
            raw = client.mcp_call("memweave_recall_context", {**scope, "query": query, **options})
            packet = raw["structuredContent"]
            assert packet == client.recall_context(scope, query, **options) == asyncio.run(recall_async(options))
            assert packet["context_markdown"] and packet["citations"]
            assert packet["token_budget"] == options.get("token_budget", budget)
            for args, call in zip(wire[-3:], memory.search_joint.await_args_list[-3:], strict=True):
                assert {k: args[k] for k in ("token_budget", "limit") if k in args} == options
                fallback = 12 if budget >= 3200 else 8
                assert call.kwargs["limit"] == options.get("limit", fallback if "token_budget" in options else cap)
                assert call.kwargs.get("turns_only", False) is dual

    service = SimpleNamespace(base_url="http://127.0.0.1", api_key="", retrieval=launcher._retrieval(env))
    connect = Mock(side_effect=lambda *a, **kw: MemWeaveClient(*a, **kw, transport=transport))
    render = Mock(wraps=hooks.dual_context)
    monkeypatch.setattr(hooks, "_provider_environment", lambda: env)
    monkeypatch.setattr(hooks, "integration_disabled", lambda: False)
    monkeypatch.setattr(hooks, "runtime_mode", lambda *args: "local")
    monkeypatch.setattr(hooks, "project_scope", lambda: scope)
    monkeypatch.setattr(hooks, "runtime_directory", lambda: tmp_path)
    monkeypatch.setattr(hooks, "ensure_server", lambda **kwargs: service)
    monkeypatch.setattr(hooks, "MemWeaveClient", connect)
    monkeypatch.setattr(hooks, "dual_context", render)
    prompt = query + " z" * 1000 + " indigo"
    output = hooks.run("prompt", dict(prompt=prompt, session_id=SCOPE.session_id))
    delivered = json.loads(output["hookSpecificOutput"]["additionalContext"].splitlines()[-1])
    assert wire[-1]["query"] == hook_query(prompt, head_tail=name in PRESETS[2:] and not override)
    assert wire[-1]["limit"] == (6 if dual and hook_budget == 2400 else 4)
    assert render.called is dual and pack.called is dual and delivered["evidence"]
    if dual:
        assert pack.call_args.kwargs["budget"] == hook_budget
        for key in ("active_facts", "observations", "evidence"):
            assert delivered[key] == render.call_args.args[0][key]
    else:
        assert not {"active_facts", "observations"}.intersection(delivered)
    assert connect.call_args.kwargs["timeout"] == 4 + 5 * cfg.query_planner + cfg.listwise_timeout_sec * cfg.local_listwise
