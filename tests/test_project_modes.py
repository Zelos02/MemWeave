"""The project transport must not inherit the host's model provider policy."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from memweave import project_modes as modes, project_runtime
from memweave.api import mcp_server


class Restricted:
    def __init__(self, allowed):
        self.allowed = allowed

    def get(self, key):
        assert key in self.allowed
        return self.allowed[key]


def provider(group):
    return {group + "_" + key: value for key, value in {
        "MODEL": "test", "BASE_URL": "https://example.invalid", "API_KEY": "fixture", "THINKING": ""}.items()}


@pytest.mark.parametrize("name", ["", *modes.PRESETS])
def test_preset_whitelist(name, tmp_path):
    allowed = {}
    hybrid = name not in ("", "local-fast")
    if hybrid:
        allowed.update(MEMWEAVE_LOCAL_EMBED_CACHE_DIR=str(tmp_path), MEMWEAVE_LOCAL_EMBED_THREADS="1")
    cloud = name not in ("", "local-fast", "local-hybrid")
    if cloud:
        allowed.update(provider("CHAT"))
    data = modes.environment("local", name, Restricted(allowed))
    cfg = modes.settings(data)
    assert cfg.local_preset == name and cfg.local_embed == hybrid
    assert bool(cfg.chat.model) == cloud and not cfg.embedding.model and not cfg.rerank.model
    assert modes.egress("local", name)["offline_only"] != cloud
    assert bool(modes.offline_profile(cfg)) != cloud


def test_openai_and_missing_credentials(tmp_path):
    values = {key: value for g in ("CHAT", "EMBEDDING", "CONSOLIDATION") for key, value in provider(g).items()}
    cfg = modes.settings(modes.environment("openai", "", Restricted(values)))
    assert cfg.chat.model == cfg.embedding.model == cfg.consolidation.model == "test"
    assert not cfg.rerank.model and not modes.offline_profile(cfg)
    for mode, preset in [("openai", ""), ("local", "query-pro"), ("local", "cognitive-offline")]:
        with pytest.raises(ValueError):
            modes.settings(modes.environment(mode, preset, {"MEMWEAVE_LOCAL_EMBED_CACHE_DIR": str(tmp_path)}))


@pytest.mark.parametrize("mode,preset", [("fake", "local-fast"), ("openai", "query-pro"), ("local", "bad")])
def test_invalid_before_open(tmp_path, mode, preset):
    env = dict(os.environ, MEMWEAVE_PROJECT_HOME=str(tmp_path / "unused"))
    result = subprocess.run([sys.executable, "-B", "-m", "memweave.api.mcp_server", "--mode", mode,
                             "--project", str(tmp_path), "--preset", preset],
                            env=env, input=b"", capture_output=True, timeout=30)
    assert result.returncode == 2 and not (tmp_path / "unused").exists()


@pytest.mark.parametrize("preset", ["", "local-fast", "local-hybrid"])
def test_real_offline_project(tmp_path, preset):
    cache = os.environ.get("MEMWEAVE_TEST_EMBED_CACHE")
    env = dict(os.environ, MEMWEAVE_PROJECT_HOME=str(tmp_path / "home"), CHAT_THINKING="invalid",
               EMBEDDING_THINKING="invalid", MEMWEAVE_LOCAL_PRESET="query-pro", MEMWEAVE_MODE="openai",
               MEMWEAVE_QUERY_PLANNER="1", MEMWEAVE_SERVER_URL="invalid",
               MEMWEAVE_LOCAL_EMBED_CACHE_DIR=cache or str(tmp_path / "missing"))
    hello = dict(jsonrpc="2.0", id=1, method="initialize", params={
        "capabilities": {}, "clientInfo": {"name": "modes", "version": "1"}, "protocolVersion": "2025-11-25"})
    code = """
import sys, os
from dotenv import main
def refuse(*a, **kw):
    raise AssertionError('project dotenv access')
main.dotenv_values = refuse
import dotenv
dotenv.dotenv_values = refuse
from memweave.api.mcp_server import main
base=os.environ
from collections.abc import MutableMapping
class Guard(MutableMapping):
    def __getitem__(self, key):
        if key.upper().startswith(('CHAT_', 'RERANK_', 'EMBEDDING_', 'CONSOLIDATION_')):
            raise AssertionError('unwanted environment read')
        return base[key]
    def copy(self): return dict(self)
    def __iter__(self): return iter(base)
    def __len__(self): return len(base)
    def __setitem__(self, key, value): base[key] = value
    def __delitem__(self, key): del base[key]
os.environ = Guard()
main()
"""
    command = [sys.executable, "-B", "-c", code, "--project", str(tmp_path), "--preset", preset]
    child = subprocess.run(command, input=(json.dumps(hello) + "\n").encode(), env=env, cwd=tmp_path,
                           capture_output=True, timeout=60)
    db = tmp_path / "home/local/memweave.sqlite3"
    if preset == "local-hybrid" and not cache:
        assert child.returncode == 2 and not db.exists()
        return
    assert child.returncode == 0 and json.loads(child.stdout)["result"]["protocolVersion"] == "2025-11-25"
    assert db.is_file() and not (tmp_path / "home/openai").exists()
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(db)) as conn:
        has_vec = conn.execute("SELECT count(*) FROM sqlite_master WHERE name='mw_vec_meta'").fetchone()[0]
        assert has_vec == (preset == "local-hybrid")
        if has_vec:
            assert conn.execute("SELECT dim FROM mw_vec_meta").fetchone()[0] == 384


def test_service_must_prove_exact_effective_preset(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "integrations/codex"))
    from launcher import _retrieval

    def service(name):
        data = modes.environment("local", name, {"MEMWEAVE_LOCAL_EMBED_CACHE_DIR": str(tmp_path)})
        config = modes.settings(data)
        return config, project_runtime.LocalService(tmp_path, 1, "test", "local", "unused",
                                                    config.local_embed, _retrieval(data))

    for preset in ("", "local-fast", "local-hybrid"):
        cfg, daemon = service(preset)
        monkeypatch.setattr(project_runtime, "control", lambda s, expected_profile: False)
        assert not modes.compatible(daemon, cfg)
        monkeypatch.setattr(project_runtime, "control", lambda s, expected_profile: expected_profile == (preset or "bm25"))
        assert modes.compatible(daemon, cfg)
        for other in set(modes.OFFLINE) - {preset}:
            assert not modes.compatible(service(other)[1], cfg)
        assert not modes.compatible(replace(daemon, mode="openai"), cfg)
        assert not modes.compatible(replace(daemon, retrieval=daemon.retrieval + "+observer_v2"), cfg)
        assert not modes.compatible(daemon, replace(cfg, query_planner=True))
        assert not modes.compatible(daemon, replace(cfg, context_budget=3100))


def test_mismatch_does_not_fall_through(monkeypatch, tmp_path):
    from argparse import Namespace
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "store"))
    service = project_runtime.LocalService(tmp_path, 1, "test", "local", "unused", False, "")
    monkeypatch.setattr(project_runtime, "discover_running_service", lambda *_: service)
    args = Namespace(mode="local", preset="local-hybrid", project=str(tmp_path), agent_id="test", db_path=None)
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", str(tmp_path / "cache"))
    with pytest.raises(ValueError, match="Incompatible"):
        asyncio.run(mcp_server.run_project(args))
    assert not (tmp_path / "store").exists()
