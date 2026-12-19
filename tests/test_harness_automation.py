"""Project-local registration plans, safe publishing and lifecycle capability contracts."""
import io
import json
import os
from pathlib import Path
import sys
import tomllib

import pytest
import yaml

from memweave import cli_init, cli_setup
from memweave.__main__ import main

CLIENTS = "claude,workbuddy,dsh,codex,antigravity,cursor,generic"
HOOKS = {"claude-code", "codex"}


def files(root):
    return {f.relative_to(root).as_posix(): f.read_bytes() for f in root.rglob("*") if f.is_file()}


def prepare(root, clients=CLIENTS, **kwargs):
    _, _, plans, report = cli_init.prepare(root, clients, **kwargs)
    text = json.dumps(report, ensure_ascii=False).replace("\\\\", "\\")
    assert str(root) not in text and str(Path(sys.executable).parent) not in text
    return plans, report


def test_pure_mcp_contract(tmp_path):
    plans, report = prepare(tmp_path)
    assert "automation" not in report and len(plans) == 6 and len(report["clients"]) == 7
    assert not list(tmp_path.iterdir())
    cli_init.publish(tmp_path, plans, report)
    assert set(files(tmp_path)) == {".mcp.json", ".workbuddy/mcp.json", "mcp.json", ".cursor/mcp.json",
                                    ".antigravity/mcp.json", ".codex/config.toml"}
    for name, item in report["clients"].items():
        if name == "deepseek-harness":
            continue
        body = (tmp_path / item["file"]).read_text("utf8")
        config = (tomllib.loads(body)["mcp_servers"] if name == "codex" else json.loads(body)["mcpServers"])
        assert config["memweave"]["args"][-4:] == ["--project", str(tmp_path.resolve()), "--agent-id", name]


@pytest.mark.parametrize("launcher", ["pinned", "portable", "uvx"])
@pytest.mark.parametrize("command", ["init", "setup"])
def test_dsh_never_writes(command, launcher, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "private"))
    monkeypatch.setattr(cli_setup, "_self_check", lambda *_: pytest.fail("Manual snippets cannot start a server"))
    monkeypatch.setattr(sys, "argv", ["memweave", command, "--clients", "dsh,deepseek-harness",
                                     "--launcher", launcher, "--preset", "local-fast", "--apply",
                                     "--with-automation", "--json"])
    assert main() == 0 and not list(tmp_path.iterdir())
    report = json.loads(capsys.readouterr().out)
    assert not report["apply"] and list(report["clients"]) == ["deepseek-harness"]
    item = report["clients"]["deepseek-harness"]
    assert item["action"] == "snippet_only" and not item["changed"] and "Paste" in item["notice"]
    assert item["file"] == "$DSH_HOME/profiles/web/cordis.patch.yml"
    patch, = yaml.safe_load(item["config"])
    assert patch["id"] == "memweave" and patch["name"] == "@deepseek-ai/dsh-mcp-client"
    config = patch["config"]
    assert config["serverName"] == "memweave" and config["transport"] == "stdio"
    assert config["args"][-6:] == ["--project", "<project>" if launcher == "pinned" else ".",
                                   "--agent-id", "deepseek-harness", "--preset", "local-fast"]
    assert config["command"] in ({"pinned": ("<memweave-mcp>", "<python>"),
                                  "portable": ("memweave-mcp",), "uvx": ("uvx",)}[launcher])
    assert str(tmp_path) not in item["config"] and str(Path(sys.executable).parent) not in item["config"]


@pytest.mark.parametrize("flags", [{"with_rules": True}, {"with_hooks": True}, {"with_automation": True}])
def test_capabilities(tmp_path, flags):
    for filename in ("CLAUDE.md", "AGENTS.md", ".cursorrules"):
        (tmp_path / filename).write_text("owner")
    before = files(tmp_path)
    plans, report = prepare(tmp_path, CLIENTS + ",codebuddy,claude-code", **flags)
    assert files(tmp_path) == before and len(report["automation"]) == 7
    cli_init.publish(tmp_path, plans, report)
    for name, data in report["automation"].items():
        assert ("rules" in data) == ("with_hooks" not in flags)
        assert ("hooks" in data) == ("with_rules" not in flags)
        if "rules" in data:
            item = data["rules"]
            if name in ("codex", "deepseek-harness", "generic"):
                assert item["action"] == "snippet_only" and not item["changed"]
                rule = item["snippet"]
            else:
                rule = (tmp_path / item["file"]).read_text("utf8")
                assert item["config"] == rule and "memweave:managed-rule" in rule
                if name == "cursor":
                    assert rule.startswith("---\nalwaysApply: true\n---\n")
            assert len(rule.splitlines()) < 30
            assert all(n in rule for n in ("memweave_recall_context", "NEEDS_REVERIFY", "slot_key",
                                           "expected_version", "code_anchors", "memweave_ingest_agent_event"))
            assert ("memweave-checkpoint" in rule) == (name in HOOKS and "hooks" in data)
            assert "memweave_upsert_decision" not in rule
        if "hooks" in data:
            item = data["hooks"]
            if name in HOOKS:
                hooks = json.loads((tmp_path / item["file"]).read_bytes())["hooks"]
                assert set(hooks) == {"SessionStart", "Stop"}
                assert all(len(v) == 1 and len(v[0]["hooks"]) == 1 for v in hooks.values())
            else:
                assert item["action"] == "not_applicable"
    after = files(tmp_path)
    assert before.items() <= after.items()
    plans, second = prepare(tmp_path, **flags)
    assert all(old == new for _, old, new in plans.values())
    cli_init.publish(tmp_path, plans, second)
    assert after == files(tmp_path)


@pytest.mark.parametrize("name,file", [("claude-code", ".claude/settings.local.json"), ("codex", ".codex/hooks.json")])
def test_merge_replace_preserves_user_commands(tmp_path, name, file):
    path = tmp_path / file
    path.parent.mkdir()
    body = ('{"permissions":{"allow":["existing"]},"env":{"keep":1.00000000000000000009},'
            '"hooks":{"Other":[{"opaque":true}],"Stop":[{"hooks":['
            '{"type":"command","command":"echo memweave hook stop"},'
            '{"type":"command","command":"memweave hook stop","timeout":12},'
            '{"type":"command","command":"unrelated"}]}]}}')
    path.write_bytes(b"\xef\xbb\xbf" + body.encode())
    before = files(tmp_path)
    with pytest.raises(ValueError):
        prepare(tmp_path, name, with_hooks=True)
    assert files(tmp_path) == before
    plans, report = prepare(tmp_path, name, with_hooks=True, replace=True)
    cli_init.publish(tmp_path, plans, report)
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf") and b"1.00000000000000000009" in data
    loaded = json.loads(data)
    assert loaded["permissions"] == {"allow": ["existing"]} and loaded["hooks"]["Other"] == [{"opaque": True}]
    one, middle, last = loaded["hooks"]["Stop"][0]["hooks"]
    assert one["command"] == "echo memweave hook stop" and last["command"] == "unrelated"
    assert middle["timeout"] == 12 and "--agent-id " + name in middle["command"]
    assert set(loaded["hooks"]) == {"Other", "SessionStart", "Stop"}
    plans, _ = prepare(tmp_path, name, with_hooks=True)
    assert all(a == b for _, a, b in plans.values())


def test_legacy_and_array_append(tmp_path):
    settings = tmp_path / ".claude/settings.local.json"
    settings.parent.mkdir()
    user = {"type": "command", "command": "notify"}
    events = {"SessionStart": [{"matcher": "resume", "hooks": [user]}], "Stop": [{"hooks": [
        {"type": "command", "command": "python integrations/claude-code/hooks/stop_ingest.py"}]}]}
    settings.write_text(json.dumps({"hooks": events}), encoding="utf8")
    with pytest.raises(ValueError):
        prepare(tmp_path, "claude", with_hooks=True)
    plans, report = prepare(tmp_path, "claude", with_hooks=True, replace=True, launcher="portable")
    cli_init.publish(tmp_path, plans, report)
    hooks = json.loads(settings.read_bytes())["hooks"]
    assert hooks["SessionStart"][0] == events["SessionStart"][0] and len(hooks["SessionStart"]) == 2
    assert hooks["Stop"][0]["hooks"][0]["command"].startswith("memweave hook stop ")


@pytest.mark.parametrize("content", [b"[]", b'{"hooks":[]}', b'{"hooks":{},"hooks":{}}',
                                     b'{"hooks":{"Stop":{}}}', b'{"hooks":{"Stop":[null]}}',
                                     b'{"n":NaN}', b"x" * (1024**2 + 1)])
def test_invalid_hooks_refused(tmp_path, content):
    path = tmp_path / ".codex/hooks.json"
    path.parent.mkdir()
    path.write_bytes(content)
    with pytest.raises(ValueError):
        prepare(tmp_path, "codex", with_hooks=True, replace=True)
    assert files(tmp_path) == {".codex/hooks.json": content}


def test_rule_marker_and_hardlink(tmp_path):
    path = tmp_path / ".workbuddy/rules/memweave.md"
    path.parent.mkdir(parents=True)
    path.write_text("owned by user\n<!-- memweave:managed-rule v1 -->")
    with pytest.raises(ValueError):
        prepare(tmp_path, "codebuddy", with_rules=True, replace=True)
    assert len(files(tmp_path)) == 1
    path.write_text("<!-- memweave:managed-rule v1 -->\nolder")
    with pytest.raises(ValueError):
        prepare(tmp_path, "workbuddy", with_rules=True)
    plans, report = prepare(tmp_path, "workbuddy", with_rules=True, replace=True)
    assert report["automation"]["workbuddy"]["rules"]["action"] == "replace"
    os.link(path, tmp_path / "alias")
    with pytest.raises(ValueError):
        cli_init.publish(tmp_path, plans, report)
    assert not (tmp_path / ".workbuddy/mcp.json").exists()


def test_linked_parent(tmp_path):
    folder = tmp_path / "other"
    folder.mkdir()
    link = tmp_path / ".agents"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(folder), str(link))
    else:
        link.symlink_to(folder, target_is_directory=True)
    try:
        with pytest.raises(ValueError):
            prepare(tmp_path, "antigravity", with_rules=True)
        assert not list(folder.iterdir())
    finally:
        os.rmdir(link) if os.name == "nt" else link.unlink()


@pytest.mark.parametrize("name", ["claude", "codebuddy"])
def test_lossless_servers(tmp_path, name):
    target = tmp_path / (".mcp.json" if name == "claude" else ".workbuddy/mcp.json")
    target.parent.mkdir(exist_ok=True)
    raw = b'{"mcpServers":{"other":{"command":"stay"}},"number":3.00000000000000001}'
    target.write_bytes(raw)
    plans, report = prepare(tmp_path, name, with_hooks=True, launcher="uvx", preset="local-hybrid")
    cli_init.publish(tmp_path, plans, report)
    assert b"3.00000000000000001" in target.read_bytes() and b'"command":"stay"' in target.read_bytes()
    assert json.loads(target.read_bytes())["mcpServers"]["memweave"]["args"][1] == "memweave-ai[local-embed]"
    if name == "claude":
        hooks = json.loads((tmp_path / ".claude/settings.local.json").read_bytes())
        assert "memweave-ai[local-embed]" in hooks["hooks"]["Stop"][0]["hooks"][0]["command"]


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("answer,auto", [("\ny\n", True), ("y\n", True), ("n\ny\n", False)])
def test_setup_choice(tmp_path, monkeypatch, capsys, answer, auto):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["memweave", "setup", "--interactive", "--preset", "local-fast"])
    monkeypatch.setattr(sys, "stdin", Terminal("\n6\n" + answer))
    monkeypatch.setattr(cli_setup, "_self_check", lambda *_: {"mcp_initialize": True})
    assert main() == 0 and (tmp_path / ".mcp.json").is_file()
    assert (tmp_path / ".claude/settings.local.json").exists() is auto
    assert (tmp_path / ".claude/rules/memweave.md").exists() is auto
    assert str(tmp_path) not in capsys.readouterr().out


@pytest.mark.parametrize("flags", [[], ["--with-hooks"], ["--with-rules"], ["--with-automation"]])
def test_setup_noninteractive_preview(tmp_path, monkeypatch, capsys, flags):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["memweave", "setup", "--json", "--clients", "claude", "--preset", "", *flags])
    assert main() == 0 and not list(tmp_path.iterdir())
    assert ("automation" in json.loads(capsys.readouterr().out)) == bool(flags)


def test_codex_old_lifecycle_refused(tmp_path):
    cfg = tmp_path / ".codex/config.toml"
    cfg.parent.mkdir()
    cfg.write_text("# BEGIN MemWeave managed Codex integration\n[hooks]\n")
    with pytest.raises(ValueError):
        prepare(tmp_path, "codex", with_automation=True, replace=True)
    assert not (cfg.parent / "hooks.json").exists()
