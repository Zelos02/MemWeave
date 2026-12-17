"""Exercise installer policy without invoking package repositories or remote providers."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.fixture
def installer(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("installer", Path(__file__).parents[1] / "scripts/_install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "interpreter", lambda _: "python")
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(module.os, "environ", {})
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    calls = []
    states = {"ready": False, "missing": False, "failed": False}

    def stub(cmd, **kw):
        calls.append(cmd)
        if "download" in cmd and not states["failed"]:
            states["ready"] = True
        failed = (".[local-embed]" in cmd and states["missing"]) or ("download" in cmd and states["failed"])
        return subprocess.CompletedProcess(cmd, int(failed), b"{}")

    def status(cmd):
        calls.append(cmd)
        if states.get("invalid"):
            raise subprocess.CalledProcessError(2, cmd)
        return json.dumps({"models": {name: {"ready": states["ready"]} for name in ("e5", "bge")}}).encode()

    monkeypatch.setattr(module.subprocess, "run", stub)
    monkeypatch.setattr(module.subprocess, "check_output", status)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["install", *args])
        module.main()
        return calls

    return run, states


@pytest.mark.parametrize("case", ["no-consent", "refused", "download-failed", "missing-wheel", "fast", "cached"])
def test_fallback_policy(installer, case, monkeypatch, capsys):
    run, states = installer
    states.update(ready=case == "cached", missing=case == "missing-wheel", failed=case == "download-failed")
    if case == "refused":
        class Terminal(io.StringIO):
            def isatty(self):
                return True
        monkeypatch.setattr(sys, "stdin", Terminal("n\n"))
    calls = run(*{"fast": ["--fast-only"], "download-failed": ["--yes"]}.get(case, []))
    assert bool([cmd for cmd in calls if "download" in cmd]) == (case == "download-failed")
    assert ("." if case == "fast" else ".[local-embed]") in calls[0]
    assert "setup" in calls[-1] and "--apply" not in calls[-1] and "--yes" not in calls[-1]
    if case == "cached":
        assert "local-hybrid" in calls[-1]
    else:
        assert "local-fast" in calls[-1] and "memweave model download e5" in capsys.readouterr().out


def test_yes_only_authorizes_model(installer):
    run, _ = installer
    calls = run("--yes", "--model-source", "huggingface", "--hf-mirror", "https://mirror.example.org", "--replace")
    download, = [cmd for cmd in calls if "download" in cmd]
    assert "--yes" in download and "huggingface" in download
    assert "--hf-mirror=https://mirror.example.org" in download
    assert "local-hybrid" in calls[-1] and "--replace" in calls[-1]
    assert "--apply" not in calls[-1] and "--yes" not in calls[-1]


def test_explicit_cloud_does_not_silently_change(installer):
    run, states = installer
    states["failed"] = True
    with pytest.raises(SystemExit, match="Prepare bge"):
        run("--yes", "--preset", "query-pro-bge", "--apply")


def test_explicit_openai_uses_base_only(installer):
    run, _ = installer
    calls = run("--mode", "openai", "--replace", "--apply")
    assert len(calls) == 2 and "." in calls[0]
    assert calls[1][-4:] == ["--mode", "openai", "--replace", "--apply"]


def test_unreadable_cache_does_not_start_download(installer):
    run, states = installer
    states["invalid"] = True
    calls = run("--yes", "--apply")
    assert "local-fast" in calls[-1] and not any("download" in cmd for cmd in calls)
    with pytest.raises(SystemExit, match="Cannot verify"):
        run("--yes", "--preset", "query-pro")
