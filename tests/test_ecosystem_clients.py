"""Project edits, manual snippets and interactive setup share the same client schemas."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from memweave import cli_init, cli_setup
from memweave.__main__ import main
from scripts.smoke_distribution import READ_ONLY


PROJECT = {
    "vscode": (".vscode/mcp.json", "servers"),
    "opencode": ("opencode.json", "mcp"),
    "gemini-cli": (".gemini/settings.json", "mcpServers"),
}
MANUAL = {"windsurf": "~/.codeium/windsurf/mcp_config.json",
          "cline": "<VSCode globalStorage>/saoudrizwan.claude-dev/settings/cline_mcp_settings.json",
          "wps-comate": "~/.wpscomate/agent/mcp.json"}
CLIENTS = "copilot,vscode,opencode,gemini,gemini-cli,windsurf,cline,comate,wps-comate"
RULE = ".github/instructions/memweave.instructions.md"
HEADER = '---\napplyTo: "**"\n---\n<!-- memweave:managed-rule v1 -->\n'


def snapshot(path):
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def private(report, root):
    raw = json.dumps(report, ensure_ascii=False).replace("\\\\", "\\")
    assert str(root) not in raw and str(Path(sys.executable).parent) not in raw
    assert "secret-marker" not in raw


def registration(name, entry):
    if name == "opencode":
        assert entry["type"] == "local" and entry["enabled"] is True
        assert isinstance(entry["command"], list) and not {"args", "env"} & entry.keys()
        return entry["command"]
    if name == "vscode":
        assert entry["type"] == "stdio"
    else:
        assert "type" not in entry
    return [entry["command"], *entry["args"]]


@pytest.mark.parametrize("launcher", ["auto", "pinned", "portable", "uvx"])
@pytest.mark.parametrize("mode,preset", [("local", "local-fast"), ("local", "local-hybrid"), ("openai", "")])
def test_matrix(launcher, mode, preset, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "private"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "private"))
    root = tmp_path / "demo project 雪"
    root.mkdir()
    for path in ["AGENTS.md", "GEMINI.md", ".github/copilot-instructions.md"]:
        target = root / path
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"user-owned")
    before = snapshot(root)
    options = dict(mode=mode, preset=preset, launcher=launcher, with_automation=True)
    _, launch, plans, report = cli_init.prepare(root, CLIENTS, **options)
    assert list(report["clients"]) == [*PROJECT, *MANUAL] and not report["apply"]
    assert snapshot(root) == before and set(plans) == {*PROJECT, "rules:vscode"}
    private(report, tmp_path)
    pinned = launcher in ("auto", "pinned")
    command, prefix = launch
    if pinned:
        assert Path(command).is_absolute()
        display = "<python>" if prefix else "<memweave-mcp>"
    elif launcher == "uvx":
        package = "memweave-ai[local-embed]" if preset == "local-hybrid" else "memweave-ai"
        assert launch == ("uvx", ["--from", package, "memweave-mcp"])
        display = command
    else:
        assert launch == ("memweave-mcp", [])
        display = command
    cli_init.publish(root, plans, report)
    for name, item in report["clients"].items():
        key = PROJECT[name][1] if name in PROJECT else "mcpServers"
        assert list(item["config"]) == [key]
        entry = item["config"][key]["memweave"]
        project = "<project>" if pinned or name in PROJECT else "."
        flags = ["--agent-id", name]
        if mode != "local":
            flags += ["--mode", mode]
        if preset:
            flags += ["--preset", preset]
        assert registration(name, entry) == [display, *prefix, "--project", project, *flags]
        if name in PROJECT:
            path = PROJECT[name][0]
            assert item["action"] == "create" and item["file"] == path and item["changed"]
            actual = json.loads((root / path).read_bytes())[key]["memweave"]
            assert registration(name, actual) == [command, *prefix, "--project", str(root.resolve()), *flags]
        else:
            assert item["action"] == "snippet_only" and not item["changed"]
            assert item["file"] == MANUAL[name] and item["notice"]
        automation = report["automation"][name]
        assert automation["hooks"] == {"action": "not_applicable", "changed": False}
        rule = automation["rules"]
        if name == "vscode":
            assert rule["file"] == RULE and rule["action"] == "create"
            body = (root / RULE).read_bytes().decode("utf-8")
            assert body.startswith(HEADER) and body == rule["config"]
        else:
            assert rule["action"] == "snippet_only" and not rule["changed"]
            body = rule["snippet"]
        assert "memweave_ingest_agent_event" in body and "Stop hook" not in body
    after = snapshot(root)
    assert set(after) == {*before, RULE, *(p for p, _ in PROJECT.values())}
    assert all(after[p] == b for p, b in before.items()) and not (tmp_path / "private").exists()
    _, _, repeat, again = cli_init.prepare(root, CLIENTS, **options)
    assert all(again["clients"][n]["action"] == "unchanged" for n in PROJECT)
    assert again["automation"]["vscode"]["rules"]["action"] == "unchanged"
    cli_init.publish(root, repeat, again)
    assert snapshot(root) == after


def test_python_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_init, "_launcher", lambda _: (sys.executable, ["-m", "memweave.api.mcp_server"]))
    _, _, plans, report = cli_init.prepare(tmp_path, CLIENTS, launcher="pinned")
    private(report, tmp_path)
    cli_init.publish(tmp_path, plans, report)
    for name, item in report["clients"].items():
        key = PROJECT[name][1] if name in PROJECT else "mcpServers"
        entry = item["config"][key]["memweave"]
        field = "environment" if name == "opencode" else "env"
        assert entry[field] == {"PYTHONSAFEPATH": "1"}
        assert registration(name, entry)[:3] == ["<python>", "-m", "memweave.api.mcp_server"]
        if name in PROJECT:
            assert json.loads((tmp_path / item["file"]).read_bytes())[key]["memweave"][field] == entry[field]


@pytest.mark.parametrize("name", PROJECT)
def test_preserve_and_replace(name, tmp_path):
    filename, key = PROJECT[name]
    path = tmp_path / filename
    path.parent.mkdir(exist_ok=True)
    left = (b'\xef\xbb\xbf{\r\n  "n":1.000000000000000000001, "' + key.encode() +
            b'" : {"other": {"args":[false, 7e+11]}, "mem\\u0077eave" : ')
    right = b'  }, "tail" : [null,{}]}\r\n'
    private_path = str(tmp_path / "secret-marker")
    args = ["--project", private_path, "--preset=local-fast"]
    old = {"command": [private_path, *args]} if name == "opencode" else {"command": private_path, "args": args}
    original = left + json.dumps(old).encode() + right
    path.write_bytes(original)
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, name)
    assert path.read_bytes() == original
    _, _, plans, report = cli_init.prepare(tmp_path, name, launcher="portable", replace=True)
    private(report, tmp_path)
    item = report["clients"][name]
    assert item["action"] == "replace" and item["previous"] == "local/local-fast"
    cli_init.publish(tmp_path, plans, report)
    raw = path.read_bytes()
    assert raw.startswith(left) and raw.endswith(right)
    assert registration(name, json.loads(raw)[key]["memweave"]) == [
        "memweave-mcp", "--project", str(tmp_path.resolve()), "--agent-id", name]
    assert cli_init.prepare(tmp_path, name, launcher="portable")[3]["clients"][name]["action"] == "unchanged"


@pytest.mark.parametrize("name", PROJECT)
@pytest.mark.parametrize("bad", ['{"x":0,"x":1}', '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}',
                                 '[]', '{"KEY":[]}', '{"KEY":{"memweave":null}}', '{/* comment */}'])
def test_refuse_invalid_document(name, bad, tmp_path):
    filename, key = PROJECT[name]
    path = tmp_path / filename
    path.parent.mkdir(exist_ok=True)
    original = bad.replace("KEY", key).encode()
    path.write_bytes(original)
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, CLIENTS, replace=True, with_rules=True)
    assert snapshot(tmp_path) == {filename: original}


def test_opencode_requires_boolean_and_redacts_unknown_args(tmp_path):
    _, _, plans, report = cli_init.prepare(tmp_path, "opencode")
    cli_init.publish(tmp_path, plans, report)
    path = tmp_path / "opencode.json"
    data = json.loads(path.read_bytes())
    server = data["mcp"]["memweave"]
    server["enabled"] = 1
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, "opencode")
    server["command"] += ["--mode=secret-marker"]
    path.write_text(json.dumps(data), encoding="utf-8")
    report = cli_init.prepare(tmp_path, "opencode", replace=True)[3]
    private(report, tmp_path)
    assert report["clients"]["opencode"]["previous"] == "custom"


def test_rule_ownership_and_preflight(tmp_path):
    path = tmp_path / RULE
    path.parent.mkdir(parents=True)
    path.write_bytes(b'---\napplyTo: "**"\n---\nmy rules\n<!-- memweave:managed-rule v1 -->\n')
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, "copilot", with_rules=True, replace=True)
    assert list(snapshot(tmp_path)) == [RULE]
    path.write_bytes((HEADER + "previous\n").replace("\n", "\r\n").encode("utf-8-sig"))
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, "copilot", with_rules=True)
    _, _, plans, report = cli_init.prepare(tmp_path, "copilot", with_rules=True, replace=True)
    assert report["automation"]["vscode"]["rules"]["action"] == "replace"
    cli_init.publish(tmp_path, plans, report)
    assert path.read_bytes().decode().startswith(HEADER)
    _, _, plans, report = cli_init.prepare(tmp_path, CLIENTS, with_rules=True)
    path.write_bytes(b"user edited after preview")
    before = snapshot(tmp_path)
    with pytest.raises(ValueError):
        cli_init.publish(tmp_path, plans, report)
    assert snapshot(tmp_path) == before
    os.link(path, tmp_path / "alias")
    with pytest.raises(ValueError):
        cli_init.prepare(tmp_path, "copilot", with_rules=True, replace=True)


@pytest.mark.parametrize("command", ["init", "setup"])
@pytest.mark.parametrize("launcher", ["auto", "pinned", "portable", "uvx"])
def test_manual_only_never_writes(command, launcher, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(variable, str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_setup, "_self_check", lambda *_: pytest.fail("manual client launched a server"))
    monkeypatch.setattr(sys, "argv", ["memweave", command, "--clients", "windsurf,cline,wps-comate,comate",
                                     "--launcher", launcher, "--preset", "local-fast",
                                     "--replace", "--with-rules", "--apply", "--json"])
    assert main() == 0
    report = json.loads(capsys.readouterr().out)
    private(report, tmp_path)
    assert not report["apply"] and list(tmp_path.rglob("*")) == [home]
    assert list(report["clients"]) == list(MANUAL)
    assert all(c["action"] == "snippet_only" and not c["changed"] for c in report["clients"].values())


@pytest.mark.parametrize("command", ["init", "setup"])
@pytest.mark.parametrize("client,options", [("wps-comate", []), ("comate", ["--replace", "--with-automation"]),
                                             ("wps-comate", ["--with-hooks", "--mode", "openai"])])
def test_comate_standalone(command, client, options, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "MEMWEAVE_WORKSPACE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv("CHAT_API_KEY", "secret-marker")
    monkeypatch.setattr(cli_setup, "_self_check", lambda *_: pytest.fail("unexpected self-check"))
    monkeypatch.setattr(sys, "argv", ["memweave", command, "--clients", client, "--apply", "--json", *options])
    assert main() == 0
    output = capsys.readouterr()
    assert not output.err and not list(tmp_path.iterdir())
    report = json.loads(output.out)
    private(report, tmp_path)
    assert not report["apply"] and "self_check" not in report and list(report["clients"]) == ["wps-comate"]
    item = report["clients"]["wps-comate"]
    assert item["action"] == "snippet_only" and item["changed"] is False
    assert item["file"] == MANUAL["wps-comate"]
    if options:
        assert report["automation"]["wps-comate"]["hooks"] == {"action": "not_applicable", "changed": False}


@pytest.mark.parametrize("command", ["init", "setup"])
def test_cli_preview_and_apply(command, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = ["memweave", command, "--clients", CLIENTS, "--launcher", "pinned", "--preset", "local-fast",
            "--with-rules", "--json"]
    monkeypatch.setattr(sys, "argv", args)
    assert main() == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["apply"] and not list(tmp_path.iterdir())
    monkeypatch.setattr(sys, "argv", [*args, "--apply"])
    assert main() == 0
    report = json.loads(capsys.readouterr().out)
    private(report, tmp_path)
    assert report["apply"] and report["clients"] == preview["clients"]
    if command == "setup":
        assert report["self_check"]["mcp_initialize"]
    assert set(snapshot(tmp_path)) == {RULE, *(p for p, _ in PROJECT.values())}


def test_interactive_menu(monkeypatch, capsys):
    choices = ["codex,antigravity", "antigravity", "codex", "cursor", "codex,antigravity,cursor",
               "claude-code", "workbuddy", "deepseek-harness", *PROJECT, *MANUAL]
    for index, name in enumerate(choices, 1):
        responses = iter(["", str(index)])
        monkeypatch.setattr("builtins.input", lambda _: next(responses))
        assert cli_setup._questions(".", "default") == (".", name)
    output = capsys.readouterr().out
    assert choices[13] == "wps-comate" and "[14] WPS Comate (manual snippet)" in output
    assert all("[" + str(n) + "]" in output for n in range(1, 15))


def test_first_import_read_only(tmp_path):
    result = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", READ_ONLY, "doctor", "--json"],
                            cwd=tmp_path, capture_output=True, check=True, timeout=45)
    assert json.loads(result.stdout)["storage"]["exists"] is False and not list(tmp_path.iterdir())
