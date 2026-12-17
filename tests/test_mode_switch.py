"""Safe, explicitly authorized edits and isolated diagnostics."""
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tomllib
import venv

import pytest

from memweave import cli_init, cli_setup, project_modes
from memweave.__main__ import main
from test_project_modes import provider
from test_setup_cli import FILES, Terminal, cli, private_report, registration


@pytest.mark.parametrize("preset", project_modes.PRESETS)
def test_four_registrations(tmp_path, preset, monkeypatch):
    monkeypatch.setenv("CHAT_API_KEY", "do-not-serialize")
    root, _, plans, report = cli_init.prepare(tmp_path, ",".join(FILES), preset=preset)
    assert report["preset"] == preset and report["mode"] == "local"
    assert report["data_egress"]["offline_only"] == (preset in project_modes.OFFLINE)
    assert not list(tmp_path.iterdir())
    cli_init.publish(root, plans, report)
    for name, item in report["clients"].items():
        assert item["action"] == "create"
        config = registration(root, name)
        assert config["args"][-2:] == ["--preset", preset]
        assert config.get("env", {}) in ({}, {"PYTHONSAFEPATH": "1"})
        assert not any(s in json.dumps(config) for s in ("do-not-serialize", "CHAT_", "OPENAI_"))
    assert "do-not-serialize" not in json.dumps(report)
    _, _, _, again = cli_init.prepare(root, ",".join(FILES), preset=preset)
    assert all(item["action"] == "unchanged" for item in again["clients"].values())


@pytest.mark.parametrize("old", [
    '[mcp_servers."memweave"] # old\ncommand="old"\nargs=[\n  "keep private",\n]\n'
    '[mcp_servers.memweave.env]\nOLD="hidden"\n',
    "[ 'mcp_servers' . 'memweave' ]\ncommand='old'\nenv = { OLD='hidden' }\n",
    "mcp_servers.memweave.command='old'\nmcp_servers.memweave.env.OLD='hidden'\n",
    "[mcp_servers]\nmemweave = {command='old', env={OLD='hidden'}}\n",
])
def test_precise_toml_edit(tmp_path, old):
    file = tmp_path / FILES["codex"]
    file.parent.mkdir()
    before = 'title = """a string\n[mcp_servers.memweave]\nnot a table"""\n# keep this\n'
    after = '# unrelated\n[mcp_servers.other]\ncommand = "do not edit"\n[ui]\ncolor="green"\n'
    original = b"\xef\xbb\xbf" + (before + old + after).replace("\n", "\r\n").encode()
    file.write_bytes(original)
    with pytest.raises(ValueError, match="Conflicting"):
        cli_init.prepare(tmp_path, "codex", mode="openai")
    root, _, plans, report = cli_init.prepare(tmp_path, "codex", mode="openai", replace=True)
    assert file.read_bytes() == original and report["clients"]["codex"]["action"] == "replace"
    assert not report["data_egress"]["offline_only"] and "/openai/" in report["database"]
    cli_init.publish(root, plans, report)
    new = file.read_bytes()
    parent = "[mcp_servers]\n" if old.startswith("[mcp_servers]\n") else ""
    assert new.startswith(b"\xef\xbb\xbf" + (before + parent + after).replace("\n", "\r\n").encode())
    assert b"\n" not in new.replace(b"\r\n", b"")
    data = tomllib.loads(new.decode("utf-8-sig"))
    assert data["mcp_servers"]["memweave"]["args"][-2:] == ["--mode", "openai"]
    assert b"hidden" not in new and data["mcp_servers"]["other"]["command"] == "do not edit"


@pytest.mark.parametrize("name", ["cursor", "antigravity", "generic"])
def test_json_replaces_only_server_value(tmp_path, name):
    file = tmp_path / FILES[name]
    file.parent.mkdir(exist_ok=True)
    before = b'{"x": 1.2345678901234567891, "mcpServers": {"other":{"value":2},"memweave" : '
    after = b' , "last" : {"env":{"x":true}}}, "more": [5, 4]}\n'
    file.write_bytes(before + b'{"command":"private"}' + after)
    args = ("init", tmp_path, "--clients", name, "--mode", "openai", "--json")
    assert cli(*args, "--apply").returncode == 2
    preview = private_report(cli(*args, "--replace"), tmp_path)
    assert "private" not in json.dumps(preview) and b"private" in file.read_bytes()
    report = private_report(cli(*args, "--replace", "--apply"), tmp_path)
    assert report["clients"][name]["action"] == "replace"
    assert file.read_bytes().startswith(before) and file.read_bytes().endswith(after)
    assert registration(tmp_path, name)["args"][-2:] == ["--mode", "openai"]


@pytest.mark.parametrize("bad", ['{"x":1,"x":2}', '{"other":NaN}', '{"other":1e999999999999999999999}',
                                 '{"mcpServers":[]}',
                                 '{"mcpServers":{"memweave":null}}'])
def test_refuse_ambiguous_json(tmp_path, bad):
    path = tmp_path / "mcp.json"
    path.write_text(bad, encoding="utf8")
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, "codex,generic", replace=True)
    assert list(tmp_path.iterdir()) == [path] and path.read_text("utf8") == bad


@pytest.mark.parametrize("command", ["init", "setup"])
def test_invalid_mode_preset(tmp_path, command):
    path_args = ["--project", tmp_path] if command == "setup" else [tmp_path]
    p = cli(command, *path_args, "--preset", "local-fast", "--mode", "openai", "--apply", "--json")
    assert p.returncode == 2 and "error" in json.loads(p.stdout) and not list(tmp_path.iterdir())


def test_unsplittable_toml_kept_verbatim(tmp_path):
    file = tmp_path / FILES["codex"]
    file.parent.mkdir()
    original = b'mcp_servers = { memweave = { command = "old" }, other = { command = "keep" } }\n'
    file.write_bytes(original)
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, "codex", replace=True)
    assert file.read_bytes() == original


def test_old_mode_preview_is_unambiguous():
    args = ["--project=private", "--mode=openai"]
    assert cli_init._previous({"args": args}) == "openai/default"
    assert cli_init._previous({"args": [*args, "--mode", "local"]}) == "custom"
    assert cli_init._previous({"args": ["--project", "private", "--preset=not-a-preset"]}) == "custom"
    with pytest.raises(ValueError):
        cli_init.prepare(r"\/server/share", "generic")


def test_cloud_configuration_only(tmp_path, monkeypatch):
    for group in ("CHAT", "EMBEDDING", "CONSOLIDATION"):
        for key, value in provider(group).items():
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "unused"))
    result = cli("setup", "--project", tmp_path, "--mode", "openai", "--clients", "generic", "--json", "--apply")
    report = private_report(result, tmp_path)
    assert report["self_check"] == dict(offline_only=False, mcp_initialize=False, scope="configuration-only")
    assert len(report["data_egress"]["required_env"]) == 9
    assert list(tmp_path.iterdir()) == [tmp_path / "mcp.json"]
    for value in ("fixture", "example.invalid"):
        assert value not in json.dumps(report) + (tmp_path / "mcp.json").read_text("utf8")


@pytest.mark.parametrize("confirm", [False, True])
def test_interactive_replace(tmp_path, monkeypatch, capsys, confirm):
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", str(tmp_path / "no-cache"))
    root, _, plans, report = cli_init.prepare(tmp_path, "cursor", mode="openai")
    cli_init.publish(root, plans, report)
    monkeypatch.setattr(sys, "argv", ["memweave", "setup"])
    answer = "y" if confirm else "n"
    monkeypatch.setattr(sys, "stdin", Terminal(f"{tmp_path}\n4\n2\n{answer}\n"))
    assert main() == 0
    output = capsys.readouterr().out
    assert "openai/default" in output and "local-fast" in output
    assert registration(root, "cursor")["args"][-1] == ("local-fast" if confirm else "openai")


def test_recommended_mode(monkeypatch):
    from argparse import Namespace
    args = Namespace(preset=None, mode="local")
    for ready in (True, False):
        monkeypatch.setattr(cli_setup.cli_model, "status", lambda _: {"ready": ready})
        assert cli_setup._selection(args, False) == ("local", "local-hybrid" if ready else "local-fast")
    args.preset = ""
    assert cli_setup._selection(args, False) == ("local", "")


def test_setup_model_and_provider_isolation(tmp_path):
    cache = os.environ.get("MEMWEAVE_TEST_EMBED_CACHE")
    project = tmp_path / "project"
    project.mkdir()
    env = dict(os.environ, MEMWEAVE_PROJECT_HOME=str(tmp_path / "unused"), **provider("CHAT"),
               MEMWEAVE_LOCAL_EMBED_CACHE_DIR=cache or str(tmp_path / "missing"))
    args = ["-m", "memweave", "setup", "--project", str(project), "--clients", "generic", "--json", "--apply"]
    if not cache:
        result = subprocess.run([sys.executable, *args, "--preset", "local-hybrid"], env=env, input=b"",
                                capture_output=True, timeout=60)
        assert result.returncode == 2 and not list(project.iterdir())
    else:
        # Doctor uses isolated mode. Give this disposable interpreter the local test
        # dependencies without relying on PYTHONPATH or changing the active venv.
        from importlib.util import find_spec

        sandbox = tmp_path / "test-env"
        venv.EnvBuilder(with_pip=False).create(sandbox)
        python = sandbox / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        lib = sandbox / ("Lib" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}")
        paths = [str(Path(__file__).resolve().parents[1] / "src"), sysconfig.get_path("purelib")]
        paths.extend(str(Path(find_spec(n).origin).parents[1]) for n in ("onnxruntime", "sqlite_vec", "numpy", "tokenizers"))
        (lib / "site-packages/local-test.pth").write_text("import sys; sys.path[:0]=" + ascii(paths) + "\n",
                                                        encoding="ascii")
        for preset, more in [("local-hybrid", []), ("query-pro", ["--preset", "query-pro", "--replace"])]:
            result = subprocess.run([python, "-I", "-B", *args, *more], env=env, input=b"",
                                    capture_output=True, timeout=120)
            report = private_report(result, tmp_path)
            assert report["preset"] == preset and registration(project, "generic")["args"][-1] == preset
            assert report["self_check"]["mcp_initialize"] == (preset == "local-hybrid")
            assert report["data_egress"]["offline_only"] == (preset == "local-hybrid")
            assert "example.invalid" not in (project / "mcp.json").read_text("utf8")
    assert not (tmp_path / "unused").exists()
