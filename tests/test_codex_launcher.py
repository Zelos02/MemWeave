import asyncio
import importlib
import json
from pathlib import Path

import pytest

from memweave.api.mcp_server import MCPHttpProxy


@pytest.mark.parametrize("mode", ["fake", "openai", "local"])
def test_opt_in_sqlite_vector_launcher(monkeypatch, tmp_path, mode):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations" / "codex"))
    launcher = importlib.import_module("launcher")
    monkeypatch.setattr(launcher, "PROJECT_ROOT", tmp_path)
    with monkeypatch.context() as mp:
        import os
        mp.setattr(os, "environ", {"MEMWEAVE_MODE": mode, "MEMWEAVE_VECTOR_BACKEND": "sqlite_vec",
                                   "MEMWEAVE_LOCAL_RERANK": "1"})
        settings = launcher._settings(tmp_path / "scratch", "test-only")
        assert settings.vector_backend == "sqlite_vec" and settings.local_rerank == (mode == "local")
        assert launcher._retrieval(os.environ) == ("rerank" if mode == "local" else "sqlite_vec")


def test_codex_proxy_supplies_discovery_cache_metadata(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations" / "codex"))
    launcher = importlib.import_module("launcher")
    service = launcher.LocalService(tmp_path, 8010, "instance", "fake", "test-only")
    monkeypatch.setattr(launcher, "ensure_server", lambda: service)
    discovery = {"capabilities": {"tools": {}}, "supportedVersions": ["2026-07-28"], "resultType": "complete"}
    tools = {"tools": [{"name": "memweave_get_task_state"}], "resultType": "complete"}

    async def forward(_self, raw, _client):
        request = json.loads(raw)
        result = discovery if request["method"] == "server/discover" else tools
        return {"jsonrpc": "2.0", "id": request["id"], "result": dict(result)}

    async def serve(proxy, _input, _output):
        response = await proxy.forward(b'{"jsonrpc":"2.0","id":1,"method":"server/discover"}', None)
        assert response["result"] == {**discovery, "ttlMs": 0, "cacheScope": "private"}
        response = await proxy.forward(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}', None)
        assert response["result"] == tools

    monkeypatch.setattr(MCPHttpProxy, "forward", forward)
    monkeypatch.setattr(MCPHttpProxy, "serve", serve)
    asyncio.run(launcher._mcp(service))


def test_disabled_launcher_does_not_touch_runtime(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations" / "codex"))
    launcher = importlib.import_module("launcher")
    monkeypatch.setattr(launcher, "PROJECT_ROOT", tmp_path)
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(runtime))
    importlib.import_module("install_config").disable_config(tmp_path)
    with pytest.raises(RuntimeError, match="disabled"):
        launcher.ensure_server()
    launcher.stop_server()
    assert not runtime.exists()
