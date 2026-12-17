"""Project onboarding, real stdio, and offline bootstrap across shells."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import zipfile

import pytest

from memweave import __version__, cli_init, cli_setup
from memweave.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
FILES = {"codex": ".codex/config.toml", "antigravity": ".antigravity/mcp.json",
         "cursor": ".cursor/mcp.json", "generic": "mcp.json"}


def cli(*args):
    return subprocess.run([sys.executable, "-B", "-m", "memweave", *args], input=b"",
                          capture_output=True, timeout=90)


def registration(root, name):
    data = (root / FILES[name]).read_bytes()
    if name == "codex":
        return tomllib.loads(data.decode())["mcp_servers"]["memweave"]
    return json.loads(data)["mcpServers"]["memweave"]


def check_stdio(config, work):
    work.mkdir()
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
    env.update(PATH="", MEMWEAVE_PROJECT_HOME=str(work / "storage"), HOME=str(work), USERPROFILE=str(work),
               TEMP=str(work), TMP=str(work), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    env.update(config.get("env", {}))
    hello = dict(jsonrpc="2.0", id=1, method="initialize", params={
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "probe", "version": "1"}})
    process = subprocess.run([config["command"], *config["args"]], env=env, cwd=work,
                             input=(json.dumps(hello) + "\n").encode(), capture_output=True, timeout=45)
    assert process.returncode == 0
    reply = json.loads(process.stdout)
    assert reply["id"] == 1 and reply["jsonrpc"] == "2.0"
    assert reply["result"]["protocolVersion"] == "2025-11-25"
    assert reply["result"]["serverInfo"] == {"name": "memweave", "version": __version__}
    assert (work / "storage/local/memweave.sqlite3").is_file()


def private_report(process, root):
    assert process.returncode == 0 and not process.stderr
    report = json.loads(process.stdout)
    text = json.dumps(report, ensure_ascii=False).replace("\\\\", "\\")
    assert str(root) not in text and str(Path(sys.executable).parent) not in text
    assert "do not commit" in report["notice"].lower()
    return report


class TestInit:
    @pytest.mark.parametrize("name", FILES)
    def test_empty_path(self, tmp_path, name):
        root = tmp_path / "private project 雪"
        root.mkdir()
        args = ("init", root, "--clients", name, "--json")
        preview = private_report(cli(*args), root)
        assert not preview["apply"] and not list(root.iterdir())
        report = private_report(cli(*args, "--apply"), root)
        assert report["apply"] and report["clients"] == preview["clients"]
        config = registration(root, name)
        assert Path(config["command"]).is_absolute() and Path(config["command"]).is_file()
        assert config["args"][-4:] == ["--project", str(root.resolve()), "--agent-id", name]
        check_stdio(config, tmp_path / "client")

    def test_portable(self, tmp_path):
        report = private_report(cli("init", tmp_path, "--clients", ",".join(FILES), "--portable",
                                    "--apply", "--json"), tmp_path)
        assert report["portable"]
        for name in FILES:
            assert registration(tmp_path, name) == {
                "command": "memweave-mcp", "args": ["--project", str(tmp_path.resolve()), "--agent-id", name]}
        assert cli("init", tmp_path, "--apply").returncode == 2

    def test_toml_escaping(self):
        config = {"command": r'X:\Demo Folder\虚拟环境\Scripts\memweave-mcp.exe',
                  "args": ["--project", 'directory "quoted" \\ with space 雪\x7f']}
        assert tomllib.loads(cli_init._toml(config))["mcp_servers"]["memweave"] == config

    def test_fallback_and_untrusted_launcher(self, tmp_path, monkeypatch):
        python = tmp_path / Path(sys.executable).name
        python.write_bytes(b"temporary placeholder")
        python.chmod(0o700)
        exe = tmp_path / ("memweave-mcp.exe" if os.name == "nt" else "memweave-mcp")
        with monkeypatch.context() as mp:
            mp.setattr(sys, "executable", str(python))
            mp.setenv("PATH", str(tmp_path.parent))
            expected = (str(python), ["-m", "memweave.api.mcp_server"])
            assert cli_init._launcher() == expected
            os.link(python, exe)
            assert cli_init._launcher() == expected
            exe.unlink()
            exe.write_bytes(b"console placeholder")
            exe.chmod(0o700)
            assert cli_init._launcher() == (str(exe), [])
            mp.setattr(Path, "is_symlink", lambda path: path == exe)
            assert cli_init._launcher() == expected

        fallback = (sys.executable, expected[1])
        monkeypatch.setattr(cli_init, "_launcher", lambda portable: fallback)
        root, _, plans, report = cli_init.prepare(tmp_path, "codex,cursor")
        cli_init.publish(root, plans, report)
        for name in plans:
            config = registration(root, name)
            assert config["command"] == sys.executable and config["args"][:2] == expected[1]
            assert config["env"]["PYTHONSAFEPATH"] == "1"
        check_stdio(config, tmp_path / "fallback")


class Terminal(io.StringIO):
    def isatty(self):
        return True


class TestSetup:
    @pytest.fixture(autouse=True)
    def empty_cache(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", str(tmp_path / "empty-cache"))

    def test_interactive(self, tmp_path, monkeypatch, capsys):
        project = tmp_path / "private root"
        project.mkdir()
        home = tmp_path / "business"
        monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(home))
        monkeypatch.setattr(sys, "argv", ["memweave", "setup"])
        monkeypatch.setattr(sys, "stdin", Terminal(f"{project}\n5\n\ny\n"))
        assert main() == 0
        output = capsys.readouterr().out
        assert "Review" in output and "Reload" in output
        assert all(word in output for word in ("Coral", "Jade", "as_of", ".antigravity/mcp.json"))
        assert str(tmp_path) not in output and not home.exists()
        for name in ("codex", "antigravity", "cursor"):
            assert registration(project, name)["args"][-4:] == ["--agent-id", name, "--preset", "local-fast"]

    @pytest.mark.parametrize("response", ["\n4\n\n\n", "\n2\n2\nn\n", "\n3\n", "\n6\n"])
    def test_decline_or_incomplete(self, tmp_path, monkeypatch, response):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["memweave", "setup"])
        monkeypatch.setattr(sys, "stdin", Terminal(response))
        monkeypatch.setattr(cli_setup, "_self_check", lambda *_: pytest.fail("Unexpected self-check"))
        assert main() == (0 if response.endswith(("\n\n", "n\n")) else 2)
        assert not list(tmp_path.iterdir())

    def test_non_interactive(self, tmp_path, monkeypatch):
        project = tmp_path / "private project"
        project.mkdir()
        home = tmp_path / "business"
        home.mkdir()
        sentinel = home / "server.json"
        sentinel.write_bytes(b"untouched")
        monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(home))
        monkeypatch.setenv("MEMWEAVE_SQLITE_PATH", str(home / "never.db"))
        monkeypatch.setenv("MEMWEAVE_MODE", "openai")
        monkeypatch.setenv("MEMWEAVE_QUERY_PLANNER", "1")
        args = ("setup", "--project", project, "--clients", "cursor,codex", "--json")
        report = private_report(cli(*args, "--apply", "--yes"), tmp_path)
        assert report["apply"] and set(report["clients"]) == {"cursor", "codex"}
        assert report["self_check"] == dict(offline_only=True, mcp_initialize=True, scope="temporary-local-project")
        assert len(report["try_prompts"]) == 3 and report["next_steps"]
        snapshot = (project / FILES["cursor"]).read_bytes()
        repeat = private_report(cli(*args, "--yes"), tmp_path)
        assert all(not item["changed"] for item in repeat["clients"].values())
        assert (project / FILES["cursor"]).read_bytes() == snapshot
        assert list(home.iterdir()) == [sentinel] and sentinel.read_bytes() == b"untouched"

    @pytest.mark.parametrize("args", [[], ["--json"], ["--clients", "cursor"]])
    def test_preview_never_reads_input(self, tmp_path, monkeypatch, capsys, args):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["memweave", "setup", *args])
        monkeypatch.setattr(sys, "stdin", Terminal() if args else io.StringIO())
        monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("Cannot prompt"))
        assert main() == 0 and not list(tmp_path.iterdir())
        output = capsys.readouterr().out
        assert "Preview only" in output if "--json" not in args else not json.loads(output)["apply"]

    def test_conflict(self, tmp_path):
        target = tmp_path / FILES["cursor"]
        target.parent.mkdir()
        content = b'{"mcpServers":{"memweave":{"command":"private-existing"}}}'
        target.write_bytes(content)
        result = cli("setup", "--project", tmp_path, "--clients", "codex,cursor", "--apply", "--json")
        assert result.returncode == 2 and "error" in json.loads(result.stdout)
        assert b"private-existing" not in result.stdout and not result.stderr
        assert target.read_bytes() == content and not (tmp_path / ".codex").exists()

    def test_check_failure_is_private(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["memweave", "setup", "--project", str(tmp_path), "--apply", "--json"])

        def fail(*a, **kw):
            raise subprocess.TimeoutExpired("private-attempt", 1)

        monkeypatch.setattr(subprocess, "run", fail)
        assert main() == 2 and not list(tmp_path.iterdir())
        out = capsys.readouterr().out
        assert "error" in json.loads(out) and "private-attempt" not in out


# A tiny independent PEP 660 build avoids downloading build tools or application
# packages. Its sole dependency is available only in the local wheel directory.
_BACKEND = r'''
from pathlib import Path
import zipfile


def wheel(directory, name, source, dependency=""):
    filename = name + "-1.0-py3-none-any.whl"
    info = name + "-1.0.dist-info/"
    files = {
        name + "/__init__.py": "",
        name + "/__main__.py": source,
        info + "METADATA": "Metadata-Version: 2.1\nName: " + name + "\nVersion: 1.0\n" + dependency,
        info + "WHEEL": "Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[info + "RECORD"] = "".join(key + ",,\n" for key in [*files, info + "RECORD"])
    with zipfile.ZipFile(Path(directory) / filename, "w") as z:
        for path, body in files.items():
            z.writestr(path, body)
    return filename


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    return wheel(wheel_directory, "memweave", """
import json, sys, onboarding_fixture
from pathlib import Path
assert sys.prefix != sys.base_prefix
Path(sys.prefix).parent.joinpath("received.json").write_text(json.dumps(sys.argv[1:]))
""", "Requires-Dist: onboarding-fixture==1.0\n")
'''


def bootstrap(root, wheels):
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in ("install.ps1", "install.sh", "_install.py"):
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    (root / "pyproject.toml").write_text(
        '[build-system]\nrequires=[]\nbuild-backend="fixture_backend"\nbackend-path=["."]\n')
    (root / "fixture_backend.py").write_text(_BACKEND, encoding="utf-8")
    wheels.mkdir()
    backend = {}
    exec(compile(_BACKEND, "fixture_backend.py", "exec"), backend)
    filename = backend["wheel"](wheels, "onboarding_fixture", "")
    assert zipfile.is_zipfile(wheels / filename)


def execute(command, cwd):
    env = dict(os.environ, PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull,
               PIP_TARGET=str(cwd / "must-not-install-here"), PIP_DISABLE_PIP_VERSION_CHECK="1")
    result = subprocess.run(command, env=env, cwd=cwd, capture_output=True, timeout=150, input=b"")
    assert not (cwd / "must-not-install-here").exists()
    return result


def offline_install(tmp_path, shell, windows):
    project = tmp_path / "project with spaces"
    project.mkdir()
    root = tmp_path / "trusted checkout"
    wheels = tmp_path / "offline wheels"
    bootstrap(root, wheels)
    if windows:
        command = [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                   "-File", root / "scripts/install.ps1", "-Python", sys.executable, "-FastOnly"]
        install = ["-Wheelhouse", wheels, "-NoSetup"]
        setup = ["-Project", project, "-Clients", "codex,cursor", "-Apply"]
    else:
        command = [shell, root / "scripts/install.sh", "--python", sys.executable, "--fast-only"]
        install = ["--wheelhouse", wheels, "--no-setup"]
        setup = ["--project", project, "--clients", "codex,cursor", "--apply"]
    receipt = root / "received.json"
    first = execute([*command, *install], tmp_path)
    assert first.returncode == 0, first.stderr[-1200:]
    assert (root / ".venv/pyvenv.cfg").is_file() and not receipt.exists()
    wheels.rename(root / "wheelhouse")
    second = execute([*command, *setup], tmp_path)
    assert second.returncode == 0, second.stderr[-1200:]
    assert json.loads(receipt.read_bytes()) == [
        "setup", "--preset", "local-fast", "--project", str(project.resolve()), "--clients=codex,cursor", "--apply"]
    assert not (root / ".env").exists() and not list(project.iterdir())


def bash_executable():
    if os.name == "nt":
        # Prefer Git Bash to a Windows Subsystem for Linux launcher with no distribution.
        git = Path(shutil.which("git")).resolve()
        for parent in git.parents:
            if (parent / "bin/bash.exe").is_file():
                return str(parent / "bin/bash.exe")
    return shutil.which("bash")


class TestInstall:
    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell integration")
    def test_powershell(self, tmp_path):
        script = (ROOT / "scripts/install.ps1").read_text("ascii")
        assert "&&" not in script and "||" not in script
        shells = [shutil.which("powershell.exe"), shutil.which("pwsh.exe")]
        assert shells[0]
        for index, shell in enumerate(shells):
            if shell:
                base = tmp_path / str(index)
                base.mkdir()
                offline_install(base, shell, True)

    def test_shell(self, tmp_path):
        shell = bash_executable()
        assert shell
        command = [shell, "scripts/install.sh"]
        assert execute([shell, "-n", "scripts/install.sh"], ROOT).returncode == 0
        python = Path(sys.executable).as_posix()
        help_text = execute([*command, "--python", python, "--help"], ROOT)
        assert help_text.returncode == 0, help_text.stderr
        for flag in ("--wheelhouse", "--clients", "--apply", "--project", "--no-setup", "--python",
                     "--model-dir", "--model-source", "--hf-mirror", "--fast-only", "--replace", "--yes",
                     "--mode", "--preset"):
            assert flag.encode() in help_text.stdout
        assert execute([*command, "--python"], ROOT).returncode != 0
        assert execute([*command, "--python", python, "--wheelhouse", "missing wheels", "--no-setup"],
                       ROOT).returncode != 0
        if os.name != "nt":
            offline_install(tmp_path, shell, False)

    def test_refuse_unrelated_venv(self, tmp_path):
        root = tmp_path / "copy"
        wheels = tmp_path / "wheels"
        bootstrap(root, wheels)
        folder = root / ".venv"
        folder.mkdir()
        args = [sys.executable, "-I", root / "scripts/_install.py", "--wheelhouse", wheels, "--no-setup"]
        assert execute(args, tmp_path).returncode != 0 and not list(folder.iterdir())
