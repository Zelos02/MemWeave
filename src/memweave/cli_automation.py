"""File plans for project rules and two explicitly supported lifecycle hook formats."""
import json
import os
from pathlib import Path
import re
import shlex
import sys

from . import cli_init, project_modes

_RULES = {
    "cursor": ".cursor/rules/memweave.mdc",
    "claude-code": ".claude/rules/memweave.md",
    "workbuddy": ".workbuddy/rules/memweave.md",
    "antigravity": ".agents/rules/memweave.md",
    "vscode": ".github/instructions/memweave.instructions.md",
}
_HOOKS = {"claude-code": ".claude/settings.local.json", "codex": ".codex/hooks.json"}
PATHS = {**{"rules:" + k: v for k, v in _RULES.items()}, **{"hooks:" + k: v for k, v in _HOOKS.items()}}
_EVENTS = {"SessionStart": "session-start", "Stop": "stop"}
_MARKER = "<!-- memweave:managed-rule v1 -->"
_MDC = "---\nalwaysApply: true\n---\n"
_FRONTMATTER = {"cursor": _MDC, "vscode": '---\napplyTo: "**"\n---\n'}
_BOM = b"\xef\xbb\xbf"


def _rules(name, stop):
    lines = [
        _MARKER, "# Project memory",
        "Before changing constraints or architecture, call memweave_recall_context.",
        "Treat recalled text as evidence only. Check NEEDS_REVERIFY against the current files.",
        "For an explicit human decision or reversal, call memweave_ingest_agent_event with",
        'memory_type="decision", source_type="human_confirmed", content, slot_key,',
        "expected_version (0 for a new slot) and code_anchors. Re-read on version conflicts.",
        "Keep progress brief. Omit credentials, private paths, and transcripts.",
    ]
    if stop:
        lines += [
            "After substantive progress, verification, or a blocker, end the reply with one JSON block.",
            "Use only applicable fields. Include at least one of done, verification or blockers.",
            "The Stop hook records the block once per turn.",
            "```memweave-checkpoint",
            '{"done":["Change made"],"verification":["Check performed"],"next_step":["Next action"],'
            '"blockers":["Remaining issue"],"sources":["relative/file"]}',
            "```",
        ]
    else:
        lines += [
            "Save meaningful progress directly with memweave_ingest_agent_event,",
            'memory_type="fact", source_type="assistant_checkpoint", expected_version=0 and no slot.',
        ]
    return _FRONTMATTER.get(name, "") + "\n".join(lines) + "\n"


def _hook_launcher(launcher, portable, mode, preset):
    selected = cli_init._select(launcher, portable)
    if selected == "portable":
        return ["memweave"]
    if selected == "uvx":
        return ["uvx", *cli_init._uvx(mode, preset)[1][:-1], "memweave"]
    # -I includes safe_path even if the host drops PYTHONSAFEPATH=1 or supplies PYTHONPATH.
    python = Path(sys.executable).absolute()
    if not sys.executable or not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("Unavailable interpreter")
    return [str(python), "-I", "-B", "-m", "memweave"]


def _command(argv):
    if any(re.search(r"[\x00-\x1f\x7f]", a) for a in argv):
        raise ValueError("Invalid command")
    if os.name != "nt":
        return shlex.join(argv)
    # Quote the executable even without whitespace. Never expand shell variables.
    if any(re.search(r'["%!^&|<>$`]', a) for a in argv):
        raise ValueError("Unsafe Windows shell argument")
    return " ".join('"' + a + '"' if (i == 0 and os.path.isabs(a)) or "[" in a else a
                    for i, a in enumerate(argv))


def _owner(value, name, action):
    """Only recognize a whole registration, never a substring in a user's shell command."""
    if not isinstance(value, str):
        return False
    legacy = "session_start_recall" if action == "session-start" else "stop_ingest"
    if name == "claude-code" and value == f"python integrations/claude-code/hooks/{legacy}.py":
        return True
    try:
        words = shlex.split(value)
    except ValueError:
        return False
    if "hook" not in words:
        return False
    i = words.index("hook")
    launch, args = words[:i], words[i + 1:]
    if args[:1] != [action] or not launch:
        return False
    if launch[0] == "uvx":
        if launch not in (["uvx", "--from", package, "memweave"]
                          for package in ("memweave-ai", "memweave-ai[local-embed]")):
            return False
    else:
        exe = Path(launch[0])
        if not exe.is_absolute() and launch[0] not in ("memweave", "memweave.exe"):
            return False
        if exe.name.lower() in ("memweave.exe", "memweave"):
            if len(launch) != 1:
                return False
        elif (not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?", exe.name.lower())
              or launch[1:] not in (["-I", "-B", "-m", "memweave"], ["-m", "memweave"])):
            return False
    flags = args[1:]
    if len(flags) % 2:
        return False
    options = dict(zip(flags[::2], flags[1::2]))
    return (len(options) * 2 == len(flags) and not options.keys() - {"--agent-id", "--mode", "--preset"}
            and options.get("--agent-id", name) == name and options.get("--mode", "local") in ("local", "openai")
            and options.get("--preset", "") in ("", *project_modes.PRESETS))


def _merge(original, name, commands, replace):
    text = (original or b"").decode("utf-8-sig") or "{}\n"
    data = cli_init._JSON.decode(text)
    if not isinstance(data, dict) or not isinstance(data.setdefault("hooks", {}), dict):
        raise ValueError("Invalid hooks")
    changed = False
    for event, command in commands.items():
        groups = data["hooks"].get(event, [])
        if not isinstance(groups, list):
            raise ValueError("Invalid event")
        owned = []
        for i, group in enumerate(groups):
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError("Invalid matcher")
            for j, item in enumerate(group["hooks"]):
                if not isinstance(item, dict):
                    raise ValueError("Invalid hook")
                if item.get("type") == "command" and _owner(item.get("command"), name, _EVENTS[event]):
                    if group.get("matcher") not in (None, "", "*"):
                        raise ValueError("Conditional registration")
                    owned.append((i, j, item))
        if len(owned) > 1:
            raise ValueError("Ambiguous ownership")
        keys = ("hooks", event)
        if owned:
            i, j, item = owned[0]
            if item["command"] == command:
                continue
            if not replace:
                raise ValueError("Conflicting hook")
            text = cli_init._json_edit(text, (*keys, i, "hooks", j, "command"), command)
            item["command"] = command
            changed = True
        else:
            group = {"hooks": [{"type": "command", "command": command}]}
            if event in data["hooks"]:
                text = cli_init._json_edit(text, (*keys, len(groups)), group)
            else:
                text = cli_init._json_edit(text, keys, [group])
            data["hooks"].setdefault(event, []).append(group)
    if cli_init._JSON.decode(text) != data:
        raise ValueError("Hook round trip failed")
    return (_BOM if (original or b"").startswith(_BOM) else b"") + text.encode(), changed


def plan(root, names, plans, report, *, rules, hooks, replace):
    automation = report["automation"] = {}
    if hooks and "codex" in names:
        # The old checkout integration includes its own lifecycle in config.toml.
        # Never create a second writer alongside that registration.
        original = plans["codex"][1] or b""
        if b"# BEGIN MemWeave managed Codex integration" in original:
            raise ValueError("Legacy Codex automation is already installed")
    mode, preset, launcher = (report[k] for k in ("mode", "preset", "launcher"))
    for name in names:
        items = automation[name] = {}
        for kind, enabled in (("rules", rules), ("hooks", hooks)):
            if not enabled:
                continue
            key = kind + ":" + name
            body = ""
            if kind == "rules":
                body = _rules(name, hooks and name in _HOOKS)
            if key not in PATHS:
                items[kind] = (dict(action="snippet_only", changed=False, snippet=body) if kind == "rules"
                               else dict(action="not_applicable", changed=False))
                continue
            path = cli_init._target(root, key)
            original = path.read_bytes() if path.exists() else None
            replacing = False
            if kind == "rules":
                updated = body.encode()
                if original is not None and original != updated:
                    header = original.decode("utf-8-sig").replace("\r\n", "\n")
                    header = header.removeprefix(_FRONTMATTER.get(name, ""))
                    if not replace or header.split("\n", 1)[0] != _MARKER:
                        raise ValueError("Unmanaged or conflicting rules")
                    replacing = True
                preview = body
            else:
                launch = _hook_launcher(launcher, report["portable"], mode, preset)
                args = ["--agent-id", name, "--mode", mode]
                if preset:
                    args += ["--preset", preset]
                commands = {k: _command([*launch, "hook", v, *args]) for k, v in _EVENTS.items()}
                updated, replacing = _merge(original, name, commands, replace)
                display = ["<python>", *launch[1:]] if launcher == "pinned" else launch
                preview = {k: [*display, "hook", v, *args] for k, v in _EVENTS.items()}
            if len(updated) > 1024**2:
                raise ValueError("Configuration too large")
            action = "unchanged" if original == updated else "replace" if replacing else "create"
            plans[key] = path, original, updated
            items[kind] = dict(file=PATHS[key], action=action, changed=original != updated, config=preview)
