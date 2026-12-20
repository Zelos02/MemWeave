"""Run the public examples verbatim through local ASGI with real SQLite and MCP."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import sysconfig
import threading

import pytest


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "integrations/antigravity-plugin"


def _isolate_network(monkeypatch):
    # Windows asyncio uses a short-lived loopback socketpair to wake its own event loop.
    internal = threading.local()
    pair = socket.socketpair

    def socketpair(*args, **kwargs):
        internal.pair = True
        try:
            return pair(*args, **kwargs)
        finally:
            internal.pair = False

    def guard(method):
        def wrapped(*args, **kwargs):
            if not getattr(internal, "pair", False):
                pytest.fail(f"Unexpected network call: {method.__name__}")
            return method(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(socket, "socketpair", socketpair)
    for name in ("connect", "connect_ex", "bind", "listen", "sendto"):
        monkeypatch.setattr(socket.socket, name, guard(getattr(socket.socket, name)))
    for name in ("getaddrinfo", "create_connection", "create_server"):
        monkeypatch.setattr(socket, name, guard(getattr(socket, name)))


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md"])
def test_readme_local_sdk(filename, tmp_path, monkeypatch):
    md = (ROOT / filename).read_text(encoding="utf-8")
    for stale in ("formatted_context", "MCP v2", "Near-SOTA", "准一线", "[!WARNING]"):
        assert stale not in md
    for required in ("Apache-2.0", "memweave doctor", "smoke_local.py --summary", "3.80×",
                     "98.87%", "¥0.885", "¥0.233", "¥1.398", "¥2.358", "503 local_mode_unsupported",
                     "41/43", "docs/BENCHMARKS_V09.md", "MCP · 11 Tools · HTTP & stdio",
                     "memweave init . --apply", "Codex ↔ Antigravity", "Start MemWeave.cmd",
                     "memweave-mcp --project . --agent-id antigravity", "memweave decisions --project . --verify",
                     "MemWeave Studio", "http://127.0.0.1:8000/"):
        assert required in md
    config, = re.findall(r"```json\n(.*?)\n```", md, re.S)
    assert len(config.splitlines()) == 5
    assert json.loads(config) == json.loads((PLUGIN / "mcp.json").read_text(encoding="utf-8"))
    assert json.loads(config)["mcpServers"]["memweave"] == {
        "command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]
    }
    snippet, = re.findall(r"```python\n(.*?)\n```", md, re.S)
    assert snippet.splitlines()[1] == 'with MemWeaveClient.local("pearl-demo.sqlite3") as client:'
    monkeypatch.chdir(tmp_path)
    _isolate_network(monkeypatch)
    exec(compile("\n".join(snippet.splitlines()[:3]), filename, "exec"), {})
    db = tmp_path / "pearl-demo.sqlite3"
    assert db.is_file()
    for replay in (False, True):
        result = {}
        exec(compile(snippet, filename, "exec"), result)
        packet = result["packet"]
        current = packet["context_markdown"]
        then = result["past"]["context_markdown"]
        assert "Jade" in current and "Coral" not in current
        assert "Coral" in then and "Jade" not in then
        assert result["first"]["source_turn"]["source_type"] == "human_confirmed"
        assert result["source"] == result["corrected"]["source_turn"]
        assert result["source"]["turn_id"] == packet["citations"][0]["turn_id"]
        assert result["source"]["source_type"] == "assistant_checkpoint"
        assert result["source"]["code_anchors"][0]["rel_path"] == "src/build.py"
        assert packet["needs_reverify"] and "[NEEDS_REVERIFY: path_changed:src/build.py" in current
        assert result["corrected"].get("idempotent_replay", False) is replay
    db.rename(tmp_path / "released.db")


def test_antigravity_project_instructions():
    for relative in ("README.md", "mcp.json", "skills/memweave-memory/SKILL.md"):
        text = (PLUGIN / relative).read_text(encoding="utf-8")
        for stale in ("MCP v2", "token_budget: 1800", "127.0.0.1:8000"):
            assert stale not in text
        if relative.endswith(".md"):
            assert all(field in text for field in ("source_type", "code_anchors", "needs_reverify"))


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md"])
def test_onboarding_and_portable_stdio(filename, tmp_path):
    md = (ROOT / filename).read_text(encoding="utf-8")
    zh = filename == "README.md"
    sections = md.split("### 方式 " if zh else "### Option ")
    assert len(sections) == 4
    prompt, install, demo = sections[1:]
    assert prompt.startswith("0") and install.startswith("1") and demo.startswith("2")
    assert all(key in prompt for key in (
        "Python 3.11+", ".env", "--clients", "memweave doctor --json", "data_egress.offline_only", "true",
        "独立" if zh else "isolated", "不改当前项目依赖" if zh else "dependencies unchanged",
        "不读写" if zh else "do not read or write"))
    assert prompt.index("memweave init .") < prompt.index("等我确认" if zh else "my approval") < prompt.index("--apply")
    assert all(key in install for key in ("powershell -ExecutionPolicy Bypass -File scripts/install.ps1",
                                          "bash scripts/install.sh", "memweave setup", "Cursor", "PATH"))
    prompts = re.findall(r"^\d\. “([^”]+)”", demo.split("### ")[0], re.M)
    assert len(prompts) == 3
    assert all(word in item for word, item in zip(("Coral", "Jade", "as_of"), prompts))
    assert all(x in md for x in ("--portable", "version-0.14.0-", "`v0.14.0` ·", "`v0.9`",
                                  "`v0.10.0`", "19.934 s", "`v0.11.0` M1", "1,234/1,234"))
    cursor = (ROOT / "integrations/cursor/README.md").read_text("utf8")
    assert "memweave init . --clients cursor --apply" in cursor
    for stale in ("MCP v2", "All 10 MemWeave tools", "[!WARNING]"):
        assert stale not in md and stale not in cursor

    block, = re.findall(r"```json\n(.*?)\n```", md, re.S)
    config = json.loads(block)["mcpServers"]["memweave"]
    scripts = sysconfig.get_path("scripts")
    command = shutil.which(config["command"], path=scripts)
    assert command
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
    env.update(PATH=scripts, MEMWEAVE_PROJECT_HOME=str(tmp_path / "home"), TEMP=str(tmp_path),
               TMP=str(tmp_path), HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONNOUSERSITE="1")
    hello = dict(jsonrpc="2.0", method="initialize", id=1, params={
        "capabilities": {}, "clientInfo": {"name": "readme", "version": "1"}, "protocolVersion": "2025-11-25"})
    process = subprocess.run([command, *config["args"]], cwd=tmp_path, env=env, check=True,
                             input=(json.dumps(hello) + "\n").encode(), capture_output=True, timeout=45)
    result = json.loads(process.stdout)["result"]
    assert result["serverInfo"]["name"] == "memweave" and result["protocolVersion"] == "2025-11-25"


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md"])
def test_mode_switch_previews(filename, tmp_path, monkeypatch, capsys):
    from memweave.__main__ import main

    md = (ROOT / filename).read_text("utf8")
    assert all(f"| `{mode}` |" in md for mode in ("local", "fake", "openai"))
    assert all(t in md for t in ("-FastOnly", "--fast-only", "135 MB", "585 MB", "models-v1",
                                "docs/THIRD_PARTY_MODEL_NOTICES.md", "data_egress", "cognitive-offline"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "home"))
    _isolate_network(monkeypatch)
    for snippet, expected in (
        ("memweave setup --project . --preset local-hybrid --replace --apply", "local-hybrid"),
        ("memweave setup --project . --preset local-fast --replace --apply", "local-fast"),
        ("memweave init . --preset query-pro --replace --json", "query-pro"),
        ("memweave setup --project . --mode openai --replace --apply", "openai"),
        ("memweave model download e5", "e5"),
        ("memweave model download bge", "bge"),
    ):
        assert f"`{snippet}`" in md
        args = shlex.split(snippet.replace("--apply", "--json"))
        if "--json" not in args:
            args.append("--json")
        monkeypatch.setattr(sys, "argv", args)
        assert main() == 0
        result = json.loads(capsys.readouterr().out)
        if args[1] == "model":
            assert result["model"] == expected and not result["cached"] and "--yes" in result["plan"]
        else:
            assert result["replace"] and not result["apply"]
            assert (result["preset"] or result["mode"]) == expected
            assert result["data_egress"]["offline_only"] == expected.startswith("local-")
        assert not list(tmp_path.iterdir())


def test_model_notice_matches_runtime():
    from memweave.cli_model import MODELS

    notice = (ROOT / "docs/THIRD_PARTY_MODEL_NOTICES.md").read_text("utf8")
    assert "MIT License" in notice and "Xenova/bge-m3" in notice
    for model in MODELS.values():
        assert model.revision in notice and model.folder in notice
        for name, digest in model.hashes.items():
            row, = [line for line in notice.splitlines() if f"`{model.prefix}-{name}`" in line]
            assert digest in row


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md", "docs/PYPI_README.md"])
def test_zero_clone_contract(filename, tmp_path, monkeypatch):
    body = (ROOT / filename).read_text("utf8")
    for command in ('uv tool install "memweave-ai[local-embed]"',
                    'pip install "memweave-ai[local-embed]"', 'memweave model download e5',
                    'memweave setup --project .', 'memweave setup --project . --apply',
                    'uvx --from memweave-ai memweave-mcp --project .',
                    'uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid',
                    '--launcher uvx', 'data_egress'):
        assert command in body
    assert "[!WARNING]" not in body
    if not filename.startswith("docs/"):
        assert "https://pypi.org/project/memweave-ai/" in body
        assert "https://img.shields.io/pypi/v/memweave-ai" in body
        assert 'pip install -U "memweave-ai[local-embed]"' in body and "uv tool upgrade memweave-ai" in body
        assert "uv tool install" in body.partition("scripts/install.ps1")[0]
        assert "--launcher portable" in body and "--launcher pinned" in body
        return

    from memweave.project_modes import PRESETS
    assert all(f"`{preset}`" in body for preset in PRESETS)
    assert "[!" not in body and "<" not in body
    links = re.findall(r"(!?)\[[^\]\n]+\]\(([^)]+)\)", body)
    assert len(links) == body.count("](") and 1 <= sum(bool(i) for i, _ in links) <= 2
    for image, target in links:
        prefix = ("https://raw.githubusercontent.com/Zelos02/MemWeave/main/" if image
                  else "https://github.com/Zelos02/MemWeave/blob/main/")
        assert target.startswith(prefix)
        path = (ROOT / target.removeprefix(prefix)).resolve()
        assert path.is_relative_to(ROOT) and path.is_file()
        if image:
            assert path.parent == ROOT / "docs/assets" and path.name.endswith("_en.png")
    code, = re.findall(r"```python\n(.*?)\n```", body, re.S)
    assert len(code.splitlines()) == 3
    for doc in ("README.md", "README_EN.md"):
        assert "```python\n" + code + "\n" in (ROOT / doc).read_text("utf8")
    monkeypatch.chdir(tmp_path)
    _isolate_network(monkeypatch)
    exec(compile(code, filename, "exec"), {})
    (tmp_path / "pearl-demo.sqlite3").rename(tmp_path / "released.sqlite3")


def test_installed_wheel_offline(tmp_path):
    """Exercise the wheel from a second venv, sharing only preinstalled dependency files."""
    import tomllib
    import venv
    import zipfile

    assert not tmp_path.resolve().is_relative_to(ROOT)
    env = {k: v for k, v in os.environ.items() if k in (
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "TEMP", "TMP", "TMPDIR", "PYTHONPATH")}
    env.update(PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_CONFIG_FILE=os.devnull,
               PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUTF8="1", UV_OFFLINE="1",
               HOME=str(tmp_path), USERPROFILE=str(tmp_path), LOCALAPPDATA=str(tmp_path))
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]["version"]
    if package := os.environ.get("MEMWEAVE_TEST_WHEEL"):
        wheel = Path(package).resolve()
    else:
        subprocess.run([sys.executable, "-B", "-c",
                        "import build_backend,sys; build_backend.build_wheel(sys.argv[1])", str(tmp_path)],
                       cwd=ROOT, env=env, check=True, timeout=120)
        wheel, = tmp_path.glob("*.whl")
    assert wheel.name == f"memweave_ai-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        payload = {n[12:] for n in (ROOT / "MANIFEST.in").read_text("utf8").splitlines()
                   if n.startswith("include src/memweave/")}
        info = f"memweave_ai-{version}.dist-info/"
        files = payload | {info + n for n in ("METADATA", "RECORD", "entry_points.txt", "top_level.txt",
                                              "WHEEL", "licenses/LICENSE")}
        assert len(files) == len(archive.namelist()) and files == set(archive.namelist())
        assert all(archive.read(n) == (ROOT / "src" / n).read_bytes() for n in payload)
        assert b"memweave-ai = memweave.__main__:main" in archive.read(info + "entry_points.txt")

    fresh = tmp_path / "clean"
    venv.EnvBuilder(with_pip=True).create(fresh)
    exe = fresh / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    def run(*args):
        return subprocess.check_output([exe, "-I", "-B", *args], cwd=tmp_path, env=env, timeout=180)

    run("-m", "pip", "install", "--no-index", "--no-deps", "--no-cache-dir", str(wheel))
    lib = Path(run("-c", 'import sysconfig,sys;sys.stdout.buffer.write(sysconfig.get_path("purelib").encode())').decode().strip())
    assert lib.is_relative_to(fresh)
    # Add site directories as plain paths. Do not evaluate the parent's editable .pth files.
    deps = dict.fromkeys(sysconfig.get_path(name) for name in ("purelib", "platlib"))
    (lib / "dependencies.pth").write_text("".join(p + "\n" for p in deps), encoding="utf8")
    checks = json.loads(run(str(ROOT / "scripts/smoke_distribution.py"), version))
    assert len(checks) == 18
    assert {"memweave-ai --help", "MCP initialize", "read-only doctor", "SDK write", "SDK recall"} <= set(checks)
