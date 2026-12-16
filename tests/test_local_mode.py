"""Local is an opt-in SQLite service, including the real child process and Codex hook."""

import asyncio
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.api.mcp_server import MCPStdio, run_stdio
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter
from memweave.core.local_memory import LocalMemory
from memweave.schemas import Scope


ROOT = Path(__file__).resolve().parents[1]
SCOPE = dict(tenant_id="t", user_id="u", project_id="p", task_id="k", session_id="s", agent_id="codex")


@pytest.fixture
def clean(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for k in list(os.environ):
        if k.startswith(("MEMWEAVE_", "QDRANT_", "CHAT_", "EMBEDDING_", "CONSOLIDATION_", "RERANK_")):
            monkeypatch.delenv(k)
    return tmp_path


def test_local_is_opt_in_ignores_provider_settings_and_keeps_security(clean, monkeypatch):
    assert Settings().mode == Settings.from_env().mode == "fake"
    (clean / ".env").write_text(
        "MEMWEAVE_MODE=local\nMEMWEAVE_AUTO_CONSOLIDATE=true\nCHAT_THINKING=bogus\n"
        "EMBEDDING_THINKING=bogus\nRERANK_BASE_URL=unused\nCONSOLIDATION_THINKING=bogus\n"
        "MEMWEAVE_POSTGRES_DSN=not-used\nMEMWEAVE_VECTOR_BACKEND=pgvector\n"
        "MEMWEAVE_API_KEY=local-test\nMEMWEAVE_ALLOWED_TENANTS=t\nMEMWEAVE_DEFAULT_USER_ID=u\n"
        "MEMWEAVE_SQLITE_PATH=isolated.sqlite3\n", "utf8",
    )
    cfg = Settings.from_env()
    assert cfg.mode == "local" and cfg.vector_backend == "none" and not cfg.postgres_dsn
    assert cfg.chat == cfg.embedding == cfg.rerank == cfg.consolidation == Provider()
    assert cfg.api_key == "local-test" and cfg.allowed_tenants == ("t",)
    assert cfg.sqlite_path == Path("isolated.sqlite3") and cfg.default_scope_values == {"user_id": "u"}
    assert not cfg.auto_consolidate and not Settings(mode="local", auto_consolidate=True).auto_consolidate
    with pytest.raises(ValueError, match="RERANK"):
        Settings(mode="openai", rerank=Provider(model="missing"))
    with pytest.raises(ValueError, match="MEMWEAVE_MODE"):
        Settings(mode="unknown")
    monkeypatch.setenv("MEMWEAVE_MODE", "fake")
    with pytest.raises(ValueError, match="Thinking mode"):
        Settings.from_env()


def test_local_offline_counter_does_not_fetch_vocabulary(clean, monkeypatch):
    import tiktoken
    import tiktoken.registry

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(clean / "missing"))
    monkeypatch.setattr(tiktoken.registry, "ENCODINGS", {})
    monkeypatch.setattr(tiktoken, "get_encoding", lambda *_: pytest.fail("attempted tokenizer download"))
    for encoding in ("", "cl100k_base", "o200k_base"):
        counter = TokenCounter(encoding, offline_only=True)
        assert counter("测试") == len("测试".encode())


def test_local_sqlite_only_and_native_lexical_order(clean, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected model or worker")

    app_module = importlib.import_module("memweave.api.app")
    for name in ("ChatAgent", "FakeLLM", "FakeEmbedding", "OpenAIChat", "OpenAIEmbedding", "FakeCompactor",
                 "FakeConsolidator", "OpenAIConsolidation", "Compactor", "OpenAIReranker", "ConsolidationWorker"):
        monkeypatch.setattr(app_module, name, forbidden)
    settings = Settings(mode="local", sqlite_path=clean / "db", auto_consolidate=True,
                        rerank=Provider(model="ignore"), enable_semantic_conflict_check=True)
    app = create_app(settings, llm=forbidden, embedding=forbidden, reranker=forbidden)
    with TestClient(app) as api:
        memory = app.state.memory
        assert isinstance(memory, LocalMemory)
        assert memory.vectors is memory.embedding is memory.reranker is None
        assert app.state.chat is app.state.compactor is app.state.consolidation is None
        assert app.state.clarification_engine.semantic_critic is None
        assert not hasattr(memory.repo, "lexical_variant")
        assert asyncio.run(memory._dense_routes_with_episodes(None, "sample", 4, 4)) == ([], [], [], [])
        scope = Scope(**SCOPE)
        for text in ["iris", "iris forest", "forest", "iris iris iris", "iris in the forest", "forest forest"]:
            memory.repo.append_user_turn(scope, text, 3)
        expected = [t.turn_id for t in memory.repo.search_turns_fts(scope, "iris forest", 40)[:4]]
        result = api.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "memweave_search_turns", "arguments": {**SCOPE, "limit": 4, "query": "iris forest"},
        }}).json()["result"]["structuredContent"]
        assert len(expected) == 4 and [x["turn_id"] for x in result["turns"]] == expected
        assert api.get("/healthz").status_code == 200
        assert api.get("/api/v1/admin/consolidation-status").status_code == 503
        assert api.get("/api/v1/profiles").json()["semantic_conflict_default"] is False
    assert not list(clean.rglob("*.lock")) and not (clean / "data/qdrant").exists()


def test_local_stdio_without_chat_or_remote_proxy(clean, monkeypatch):
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    observed = []

    async def capture(self, *_):
        observed.append(self.handler.memory_tools.memory)

    monkeypatch.setattr(MCPStdio, "serve", capture)
    asyncio.run(run_stdio())
    assert len(observed) == 1 and isinstance(observed[0], LocalMemory)
    monkeypatch.setenv("MEMWEAVE_SERVER_URL", "https://invalid.invalid")
    with pytest.raises(ValueError, match="loopback"):
        asyncio.run(run_stdio())


def test_local_launcher_discovery_and_mode_conflict(clean, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex"))
    launcher = importlib.import_module("launcher")
    monkeypatch.setattr(launcher, "PROJECT_ROOT", clean)
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(clean))
    meta = dict(project_id=launcher.PROJECT_ID, port=12345, instance="a"*32, mode="local", key="b"*64)
    (clean / "server.json").write_text(json.dumps(meta))
    assert launcher.runtime_mode() == launcher._read_service(clean).mode == "local"
    assert launcher.runtime_mode({}) == "fake"
    assert launcher.runtime_mode({"MEMWEAVE_MODE": "openai"}) == "openai"
    monkeypatch.setattr(launcher, "_control", lambda service: True)
    monkeypatch.setenv("MEMWEAVE_MODE", "fake")
    with pytest.raises(RuntimeError, match="different"):
        launcher.running_service()


def test_local_real_restart_and_hook_contract(clean):
    result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/smoke_local.py")],
                            cwd=clean, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    checks = json.loads(result.stdout)
    assert checks["guarded_servers"] == 2 and checks["exact_rechecks"] >= 2
    assert checks["stale_rejections"] == 4 and checks["race_winners"] == 1
    assert checks["cold_restart"] and checks["automatic"] and checks["mcp"] and checks["as_of"]
    assert not any(checks[k] for k in ("guard_violations", "external_requests", "forbidden_constructors",
                                       "consolidation_jobs", "qdrant_files", "lock_files", "source_errors"))


def test_windows_guided_local_setup_and_existing_env(clean):
    shell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell is not installed")
    for k in ("src/memweave", "integrations/codex"):
        shutil.copytree(ROOT / k, clean / k, ignore=shutil.ignore_patterns("__pycache__"))
    path = clean / "scripts/setup_windows.ps1"
    path.parent.mkdir()
    # Exercise the wizard and registration with an existing interpreter, no pip or desktop.
    script = (ROOT / "scripts/setup_windows.ps1").read_text("utf8")
    script = script.replace("Join-Path $ProjectRoot '.venv\\Scripts\\python.exe'", "$env:TEST_PYTHON")
    path.write_text(script, encoding="utf-8-sig")
    env = dict(os.environ, TEST_PYTHON=sys.executable, PYTHONPATH=str(clean / "src"),
               PIP_NO_INDEX="1", PYTHONUTF8="1")
    def setup(flag, reply=""):
        return subprocess.run([shell, "-NoLogo", "-NoProfile", "-File", str(path), flag], cwd=clean,
                              input=reply, capture_output=True, timeout=40, env=env, encoding="utf8", errors="replace")

    config = clean / ".env"
    assert setup("-CheckOnly").returncode and not config.exists()
    first = setup("-NoOpen", "1\n")
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert "[1] Local mode" in first.stdout and "[2] OpenAI-compatible" in first.stdout
    assert config.read_text("utf8") == "MEMWEAVE_MODE=local\n"
    assert setup("-CheckOnly").returncode == 0
    for body, success in [(b"MEMWEAVE_MODE=fake\r\n# untouched\r\n", True),
                          (b"MEMWEAVE_MODE=openai\n# no credentials\n", False)]:
        config.write_bytes(body)
        again = setup("-NoOpen")
        assert (again.returncode == 0) == success and config.read_bytes() == body
