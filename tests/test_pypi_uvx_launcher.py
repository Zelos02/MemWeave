"""Launcher policy, safe cross-format replacement and real offline diagnostics."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from memweave import cli_init, cli_setup, project_modes
from memweave.__main__ import main
from test_project_modes import provider
from test_setup_cli import FILES, registration


@pytest.mark.parametrize("path,cache,temporary", [
    (r"C:\Private Space\UV\cache\archive-v0\slot\Scripts\python.exe", "", True),
    ("/opt/.cache/uv/archive-v1/id/bin/python", "", True),
    ("/tmp/.tmp012345/archive-v0/slot", "", True),
    ("/tmp/uv/cache/.tmpabc/python", "", True),
    ("/tmp/uv/environments-v2/slot", "", True),
    (r"C:\other cache\custom\Scripts\python.exe", "c:/other cache", True),
    ("/tmp/custom-extra/venv", "/tmp/custom", False),
    ("/tmp/pytest-2/archive-v0/.venv/bin/python", "", False),
    ("/tmp/pytest-of-runner/pytest-32/env/bin/python", "", False),
    ("/opt/.local/share/uv/tools/memweave-ai/bin/python", "", False),
    (r"C:\project\uv\tools\memweave-ai\Scripts\python.exe", "", False),
    ("/opt/.pyenv/versions/3.13/bin/python", "", False),
    ("/opt/conda/envs/tools/bin/python", "", False),
    ("/tmp/project/.venv/bin/python", "", False),
])
def test_cache_boundaries(path, cache, temporary):
    assert cli_init._ephemeral(path, "/stable", cache) is temporary
    assert cli_init._ephemeral("/stable", path, cache) is temporary


@pytest.mark.parametrize("command", ["init", "setup"])
@pytest.mark.parametrize("launcher", ["auto", "pinned"])
def test_transient_refusal(tmp_path, monkeypatch, capsys, command, launcher):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "prefix", "/private-marker/.cache/uv/archive-v0/volatile")
    monkeypatch.setattr(sys, "argv", ["memweave", command, "--launcher", launcher, "--json",
                                      "--preset", "local-fast", "--apply"])
    assert main() == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert "private-marker" not in error and "uv tool install" in error and "--launcher uvx" in error
    assert not list(tmp_path.iterdir())
    for explicit in ("portable", "uvx"):
        assert cli_init.prepare(tmp_path, "generic", launcher=explicit)[3]["launcher"] == explicit


@pytest.mark.parametrize("command", ["init", "setup"])
@pytest.mark.parametrize("launcher", ["auto", "pinned", "portable", "uvx"])
def test_portable_alias(tmp_path, monkeypatch, capsys, command, launcher):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["memweave", command, "--launcher", launcher, "--portable", "--json",
                                      "--preset", "local-fast"])
    if launcher in ("auto", "portable"):
        assert main() == 0
        report = json.loads(capsys.readouterr().out)
        assert report["portable"] and report["launcher"] == "portable"
    else:
        assert main() == 2
        assert "conflicts" in json.loads(capsys.readouterr().out)["error"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode,preset", [("openai", ""), *(("local", p) for p in ("", *project_modes.PRESETS))])
def test_uvx_preview_and_apply(tmp_path, mode, preset, monkeypatch):
    monkeypatch.setenv("CHAT_API_KEY", "private-marker")
    root, _, plans, report = cli_init.prepare(tmp_path, ",".join(FILES), mode=mode, preset=preset, launcher="uvx")
    assert report["launcher"] == "uvx" and "PATH" in report["notice"]
    text = json.dumps(report, ensure_ascii=False).replace("\\\\", "\\")
    assert str(tmp_path) not in text and "private-marker" not in text and "PYTHONSAFEPATH" not in text
    cli_init.publish(root, plans, report)
    extra = "" if preset in ("", "local-fast") else "[local-embed]"
    for client in plans:
        argv = ["--from", "memweave-ai" + extra, "memweave-mcp", "--project", str(root), "--agent-id", client]
        if preset:
            argv += ["--preset", preset]
        if mode == "openai":
            argv += ["--mode", "openai"]
        assert registration(root, client) == {"command": "uvx", "args": argv}


@pytest.mark.parametrize("name", FILES)
def test_replace_across_launchers(tmp_path, name):
    root = tmp_path / "demo space 一"
    path = root / FILES[name]
    path.parent.mkdir(parents=True)
    other = ('[mcp_servers.other]\ncommand = "keep me"\n' if name == "codex"
             else '"other": {"value": 1.2345678901234567890}')
    path.write_text(other if name == "codex" else '{"mcpServers": {' + other + '}}', encoding="utf8")
    for option in ("auto", "portable", "uvx", "pinned"):
        if option != "auto":
            with pytest.raises(ValueError, match="Conflicting"):
                cli_init.prepare(root, name, launcher=option)
        project, launch, plans, report = cli_init.prepare(root, name, launcher=option, replace=True)
        cli_init.publish(project, plans, report)
        assert registration(root, name) == cli_init._config(name, project, launch)
        assert other in path.read_text("utf8")
        assert not cli_init.prepare(root, name, launcher=option)[3]["clients"][name]["changed"]


@pytest.mark.parametrize("cloud,found", [(False, True), (False, False), (True, True)])
def test_offline_self_check(tmp_path, monkeypatch, capsys, cloud, found):
    fake = tmp_path / ("uvx.exe" if os.name == "nt" else "uvx")
    if found:
        fake.write_bytes(b"must never run")
        fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    for group in ("CHAT", "EMBEDDING", "CONSOLIDATION"):
        for key, value in provider(group).items():
            monkeypatch.setenv(key, value)
    calls = []
    run = subprocess.run

    def local_only(argv, **options):
        assert argv[:4] == [sys.executable, "-I", "-B", "-m"]
        calls.append(argv[4])
        assert options["env"]["PATH"] == "" and Path(options["cwd"]) != tmp_path
        if len(calls) == 2:
            assert not any(k.endswith("_API_KEY") for k in options["env"])
        return run(argv, **options)

    monkeypatch.setattr(subprocess, "run", local_only)
    mode = ["--mode", "openai"] if cloud else ["--preset", "local-fast"]
    monkeypatch.setattr(sys, "argv", ["memweave", "setup", "--launcher", "uvx", "--clients", "cursor",
                                      "--json", "--apply", *mode])
    assert main() == 0
    check = json.loads(capsys.readouterr().out)["self_check"]
    assert check["launcher"] == "uvx" and check["uvx_on_path"] is found and not check["uvx_executed"]
    assert check["mcp_initialize"] and check["offline_only"] != cloud
    assert check["scope"] == ("configuration-and-local-fast-handshake" if cloud else "local-interpreter-handshake")
    assert calls == ["memweave", "memweave.api.mcp_server"]
    assert registration(tmp_path, "cursor")["command"] == "uvx"


def test_reject_tampered_uvx(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected process"))
    with pytest.raises(ValueError, match="Invalid uvx"):
        cli_setup._self_check(("uvx", ["--from", "untrusted", "memweave-mcp"]))
