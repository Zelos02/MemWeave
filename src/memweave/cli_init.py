"""Generate project-local MCP configuration without installing global plugins."""
from decimal import Decimal, InvalidOperation
import json
import re
import os
import posixpath
import sys
import tempfile
import tomllib
from pathlib import Path

from . import project_modes
from .project_runtime import local_path, project_id

_TARGETS = {
    "codex": ".codex/config.toml",
    "antigravity": ".antigravity/mcp.json",
    "cursor": ".cursor/mcp.json",
    "generic": "mcp.json",
    "claude-code": ".mcp.json",
    "workbuddy": ".workbuddy/mcp.json",
    "vscode": ".vscode/mcp.json",
    "opencode": "opencode.json",
    "gemini-cli": ".gemini/settings.json",
}
_SERVER_KEYS = {"codex": "mcp_servers", "vscode": "servers", "opencode": "mcp"}
_MANUAL_JSON = {
    "windsurf": "~/.codeium/windsurf/mcp_config.json",
    "cline": "<VSCode globalStorage>/saoudrizwan.claude-dev/settings/cline_mcp_settings.json",
    "wps-comate": "~/.wpscomate/agent/mcp.json",
}
_DSH = "deepseek-harness"
_ALIASES = {"claude": "claude-code", "codebuddy": "workbuddy", "dsh": _DSH,
            "copilot": "vscode", "gemini": "gemini-cli", "comate": "wps-comate"}
_NOTICE = ("Local configuration contains machine-specific paths. Do not commit it. "
           "Consider .git/info/exclude for untracked files.")
_ERROR = ("Check the project directory, clients and existing MCP registrations. "
          "Unsafe paths and conflicts are refused. Review files before retrying.")


class LauncherError(ValueError):
    """Only fixed messages without local paths may be shown to the user."""


def _ephemeral(executable, prefix, cache_dir=""):
    """Match uv cache layouts lexically, before any interpreter symlinks are followed."""
    def normalize(value):
        name = os.fspath(value).replace("\\", "/").removeprefix("//?/")
        return posixpath.normpath(name).casefold() if re.match(r"^[A-Za-z]:/", name) else posixpath.normpath(name)

    cache = normalize(cache_dir).rstrip("/") if cache_dir else ""
    for path in (executable, prefix):
        name = normalize(path)
        if cache and name.startswith(cache + "/"):
            return True
        if re.search(r"/uv/(?:cache/)?(?:archive-v[0-9]+|environments-v[0-9]+|\.tmp[\w-]+)(?:/|$)", name):
            return True
        # uv --no-cache uses a transient cache root. A temp directory alone
        # is insufficient evidence (including venv and pytest workspaces).
        if re.search(r"/\.tmp[\w-]+/(?:archive-v[0-9]+|environments-v[0-9]+)(?:/|$)", name):
            return True
    return False


def _uvx(mode, preset):
    from .config import Settings

    config = Settings.from_mapping(project_modes.environment(mode, preset, {}))
    package = "memweave-ai[local-embed]" if config.local_embed else "memweave-ai"
    return "uvx", ["--from", package, "memweave-mcp"]


def _select(launcher, portable):
    if portable and launcher not in ("auto", "portable"):
        raise LauncherError("--portable conflicts with --launcher pinned or uvx.")
    if portable or launcher == "portable":
        return "portable"
    if launcher == "uvx":
        return "uvx"
    if launcher not in ("auto", "pinned"):
        raise LauncherError("Unknown --launcher.")
    if _ephemeral(sys.executable, sys.prefix, os.environ.get("UV_CACHE_DIR", "")):
        raise LauncherError('Cannot pin a temporary uv environment. Use uv tool install '
                            '"memweave-ai[local-embed]" or specify --launcher uvx.')
    return "pinned"


def _launcher(portable=False):
    if portable:
        return "memweave-mcp", []
    # Following a venv's python symlink would select the base interpreter.
    python = Path(sys.executable).absolute()
    if not sys.executable or not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("Missing interpreter")
    filename = "memweave-mcp.exe" if os.name == "nt" else "memweave-mcp"
    directories = [python.parent]
    if os.name == "nt" and python.parent == Path(sys.prefix):
        directories.append(python.parent / "Scripts")
    for folder in directories:
        exe = folder / filename
        if (not exe.is_symlink() and exe.is_file() and os.access(exe, os.X_OK)
                and exe.resolve() == exe and exe.stat().st_nlink == 1):
            return str(exe), []
    return str(python), ["-m", "memweave.api.mcp_server"]


def _config(name, root, launch, mode="local", preset=""):
    command, prefix = launch
    config = {"command": command, "args": [*prefix, "--project", str(root), "--agent-id", name]}
    if mode != "local":
        config["args"].extend(["--mode", mode])
    if preset:
        config["args"].extend(["--preset", preset])
    if prefix == ["-m", "memweave.api.mcp_server"]:
        # Keep python -m from importing a project-local package ahead of the installation.
        config["env"] = {"PYTHONSAFEPATH": "1"}
    if name == "vscode":
        config["type"] = "stdio"
    elif name == "opencode":
        local = {"type": "local", "command": [command, *config["args"]], "enabled": True}
        if "env" in config:
            local["environment"] = config["env"]
        return local
    return config


def _toml(config):
    def literal(value):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")

    text = ("[mcp_servers.memweave]\ncommand = " + literal(config["command"])
            + "\nargs = " + literal(config["args"]) + "\n")
    if "env" in config:
        text += 'env = { PYTHONSAFEPATH = "1" }\n'
    if tomllib.loads(text)["mcp_servers"]["memweave"] != config:
        raise ValueError("Configuration did not round trip")
    return text


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return result


def _target(root, name):
    from .cli_model import safe_path

    if name in _TARGETS:
        relative = _TARGETS[name]
    else:
        from .cli_automation import PATHS

        relative = PATHS[name]
    path = safe_path(root / relative)
    if (not path.is_relative_to(root) or path.resolve() != path
            or (path.exists() and (not path.is_file() or path.stat().st_size > 1024**2))):
        raise ValueError("Unsafe configuration path")
    return path


def _json_constant(_):
    raise ValueError("Non-finite JSON number")


def _number(text):
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError("Unsupported JSON exponent") from None


_JSON = json.JSONDecoder(object_pairs_hook=_unique, parse_float=_number, parse_constant=_json_constant)


def _json_edit(text, keys, value):
    """Locate by decoded property names, preserving unrelated numbers, whitespace and order."""
    def skip(pos):
        return re.compile(r"[ \r\n\t]*").match(text, pos).end()

    pos = skip(0)
    for depth, key in enumerate(keys):
        pos = skip(pos + 1)
        if isinstance(key, int):
            # Array indices come from the already decoded document. Append at len(array).
            for i in range(key):
                if i:
                    pos = skip(pos + 1)
                _, end = _JSON.raw_decode(text, pos)
                pos = skip(end)
            if text[pos] == "]":
                if depth + 1 != len(keys):
                    raise ValueError("Missing array member")
                item = json.dumps(value, ensure_ascii=False)
                return text[:pos] + (", " if key else "") + item + text[pos:]
            if key:
                pos = skip(pos + 1)
            continue
        first = True
        while text[pos] != "}":
            if not first:
                pos = skip(pos + 1)
            name, pos = _JSON.raw_decode(text, pos)
            pos = skip(skip(pos) + 1)
            if name == key:
                if depth + 1 == len(keys):
                    _, end = _JSON.raw_decode(text, pos)
                    return text[:pos] + json.dumps(value, ensure_ascii=False) + text[end:]
                break
            _, end = _JSON.raw_decode(text, pos)
            pos = skip(end)
            first = False
        else:
            for nested in reversed(keys[depth + 1:]):
                value = {nested: value}
            item = json.dumps(key) + ": " + json.dumps(value, ensure_ascii=False)
            return text[:pos] + ("" if first else ", ") + item + text[pos:]
    raise ValueError("Invalid server list")


def _without_server(text):
    """Parse complete TOML statements, including multiline arrays and quoted table names."""
    kept = []
    table = ()
    pending = ""
    effort = 0
    target = ("mcp_servers", "memweave")
    for line in re.findall(r"[^\n]*\n|[^\n]+$", text):
        if not pending and (not line.strip() or line.lstrip().startswith("#")):
            kept.append(line)
            continue
        pending += line
        effort += len(pending)
        if effort > 16 * 1024**2:
            raise ValueError("Cannot safely isolate a large multiline value")
        try:
            statement = tomllib.loads(pending)
        except tomllib.TOMLDecodeError:
            # The whole document was validated first. Never search a value for headers.
            continue
        path = []
        node = statement
        while isinstance(node, dict) and len(node) == 1 and len(path) < 2:
            key, node = next(iter(node.items()))
            path.append(key)
            if isinstance(node, list) and node:
                node = node[0]
        if pending.lstrip().startswith("["):
            table = tuple(path)
            absolute = table
        else:
            absolute = table + tuple(path)
            if not table and absolute == target and re.match(
                r"""^\s*(?:mcp_servers|"mcp_servers"|'mcp_servers')\s*=""", pending
            ):
                raise ValueError("Cannot split an inline server collection")
        if absolute[:2] != target:
            kept.append(pending)
        pending = ""
    if pending:
        raise ValueError("Cannot safely replace TOML registration")
    return "".join(kept)


def _previous(entry):
    # Never echo user-supplied arguments, commands or environment values.
    command = entry.get("command")
    args = command[1:] if isinstance(command, list) else entry.get("args")
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return "custom"
    options = {}
    tokens = iter(args)
    try:
        for arg in tokens:
            flag, sep, value = arg.partition("=")
            if flag not in ("--mode", "--preset", "--project"):
                continue
            if flag in options:
                return "custom"
            options[flag] = value if sep else next(tokens)
            if options[flag].startswith("--"):
                return "custom"
        if not options.get("--project"):
            return "custom"
        mode = options.get("--mode", "local")
        preset = options.get("--preset", "")
        project_modes.providers(mode, preset)
        return mode + "/" + (preset or "default")
    except (StopIteration, ValueError):
        return "custom"


def _plan(root, name, launch=None, *, mode="local", preset="", replace=False, details=None):
    target = _target(root, name)
    original = target.read_bytes() if target.exists() else None
    config = _config(name, root, launch or _launcher(), mode, preset)
    text = (original or b"").decode("utf-8-sig")
    codex = name == "codex"
    key = _SERVER_KEYS.get(name, "mcpServers")
    loads = tomllib.loads if codex else _JSON.decode
    data = loads(text) if text else {}
    if not isinstance(data, dict):
        raise ValueError("Invalid MCP configuration")
    current = data.setdefault(key, {})
    if not isinstance(current, dict):
        raise ValueError("Invalid server list")
    action = "create"
    if "memweave" in current:
        existing = current["memweave"]
        if not isinstance(existing, dict):
            raise ValueError("Invalid registration")
        # JSON 1 compares equal to True in Python, but is invalid for enabled.
        if existing == config and (name != "opencode" or existing.get("enabled") is True):
            action = "unchanged"
        elif not replace:
            raise ValueError("Conflicting registration")
        else:
            action = "replace"
            if details is not None:
                details["previous"] = _previous(existing)
    if details is not None:
        details["action"] = action
    if action == "unchanged":
        return target, original, original
    if codex:
        body = _without_server(text) if action == "replace" else text
        newline = "\r\n" if "\r\n" in text else "\n"
        result = body + (newline if body else "") + _toml(config).replace("\n", newline)
    else:
        result = _json_edit(text or "{}\n", (key, "memweave"), config)
    current["memweave"] = config
    if loads(result) != data:
        raise ValueError("Configuration round trip failed")
    bom = b"\xef\xbb\xbf" if (original or b"").startswith(b"\xef\xbb\xbf") else b""
    updated = bom + result.encode("utf-8")
    if len(updated) > 1024**2:
        raise ValueError("Configuration too large")
    return target, original, updated


def _write(root, name, plan):
    path, original, updated = plan
    if original == updated:
        return
    _target(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    _target(root, name)
    # Own cleanup before the first file is created, including conversion, flush
    # and close failures. Staging on the same filesystem permits atomic publish.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".memweave-") as scratch:
        with tempfile.NamedTemporaryFile(dir=scratch, delete=False) as output:
            staged = Path(output.name)
            output.write(updated)
            output.flush()
            os.fsync(output.fileno())
        if _target(root, name) != path or (path.read_bytes() if path.exists() else None) != original:
            raise ValueError("Configuration changed during setup")
        if original is None:
            os.link(staged, path)
        else:
            staged.replace(path)


def _dsh(launcher, display, prefix, mode, preset):
    directory = "<project>" if launcher == "pinned" else "."
    config = _config(_DSH, directory, (display, prefix), mode, preset)
    lines = ["- id: memweave", "  name: '@deepseek-ai/dsh-mcp-client'", "  config:",
             "    serverName: memweave", "    transport: stdio"]
    lines += [f"    {k}: {json.dumps(v)}" for k, v in config.items()]
    notice = ("Replace the project and executable placeholders locally, or use --launcher portable or uvx."
              if launcher == "pinned" else "Start in the project root with the command on PATH.")
    return dict(action="snippet_only", changed=False, file="$DSH_HOME/profiles/web/cordis.patch.yml",
                config="\n".join(lines) + "\n", notice="Paste the YAML item manually. " + notice)


def client_names(clients):
    return list(dict.fromkeys(_ALIASES.get(n, n) for n in map(str.strip, clients.split(","))))


def prepare(directory, clients, portable=False, *, mode="local", preset="", replace=False, launcher="auto",
            with_rules=False, with_hooks=False, with_automation=False, replace_automation=None):
    launcher = _select(launcher, portable)
    portable = launcher == "portable"
    egress = project_modes.egress(mode, preset)
    names = client_names(clients)
    if with_rules or with_hooks or with_automation or set(names) & {"vscode", "opencode", "gemini-cli"}:
        from .cli_model import safe_path

        # Reject linked roots before local_path can resolve away their identity.
        directory = safe_path(directory)
    root = local_path(directory)
    if not root.is_dir() or not set(names) <= _TARGETS.keys() | _MANUAL_JSON.keys() | {_DSH}:
        raise ValueError("Invalid project or client")
    launch = _uvx(mode, preset) if launcher == "uvx" else _launcher(portable)
    details = {name: {} for name in names}
    plans = {name: _plan(root, name, launch, mode=mode, preset=preset, replace=replace,
                         details=details[name]) for name in names if name in _TARGETS}
    identity = project_id(root)
    base = ("<project-home>" if os.environ.get("MEMWEAVE_PROJECT_HOME") else
            "<codex-home>" if os.environ.get("MEMWEAVE_CODEX_HOME") else "<local-data>/MemWeave/" + identity)
    report = {"project_id": identity, "database": f"{base}/{mode}/memweave.sqlite3",
              "mode": mode, "preset": preset, "replace": replace, "data_egress": egress,
              "launcher": launcher, "portable": portable, "apply": False, "notice": _NOTICE, "clients": {}}
    if launcher == "uvx":
        report["notice"] += " The IDE needs uvx on PATH and may download packages at startup."
    if preset and preset != "local-fast":
        report["index_notice"] = ("Existing turns may need a manual vector rebuild. Use separate databases "
                                  "for E5 and BGE-M3. Stop incompatible daemons before switching.")
    command, prefix = launch
    display = command if launcher != "pinned" else "<python>" if prefix else "<memweave-mcp>"
    for name in names:
        if name == _DSH:
            report["clients"][name] = _dsh(launcher, display, prefix, mode, preset)
            continue
        directory = "." if name in _MANUAL_JSON and launcher != "pinned" else "<project>"
        config = _config(name, directory, (display, prefix), mode, preset)
        key = _SERVER_KEYS.get(name, "mcpServers")
        snippet = _toml(config) if name == "codex" else {key: {"memweave": config}}
        if name in _MANUAL_JSON:
            notice = ("Replace the project and executable placeholders locally." if launcher == "pinned"
                      else "Start in the project root or replace '.' with its absolute path.")
            report["clients"][name] = dict(action="snippet_only", changed=False, file=_MANUAL_JSON[name],
                                           config=snippet, notice="Merge the JSON manually. " + notice)
            continue
        _, old, new = plans[name]
        report["clients"][name] = {**details[name], "file": _TARGETS[name], "config": snippet, "changed": old != new}
    if with_rules or with_hooks or with_automation:
        from . import cli_automation

        cli_automation.plan(root, names, plans, report, rules=with_rules or with_automation,
                            hooks=with_hooks or with_automation,
                            replace=replace if replace_automation is None else replace_automation)
    return root, launch, plans, report


def publish(root, plans, report):
    for name, (path, original, _) in plans.items():
        if _target(root, name) != path or (path.read_bytes() if path.exists() else None) != original:
            raise ValueError("Configuration changed after preview")
    for name, plan in plans.items():
        _write(root, name, plan)
    report["apply"] = bool(plans)


def show(report, as_json):
    if as_json:
        print(json.dumps(report))
        return
    if all(c["action"] == "snippet_only" for c in report["clients"].values()):
        print("Manual snippets only. No files written.")
    else:
        print("Applied." if report["apply"] else "Preview only. Use --apply to write changes.")
    print(report["project_id"], report["database"])
    print("Mode", report["mode"], "preset", report["preset"] or "(default)")
    print("Launcher", report["launcher"])
    print("Data egress", json.dumps(report["data_egress"]))
    if not report["data_egress"]["offline_only"]:
        print("Cloud features can send authorized data. Set provider variables in the IDE process only.")
    if "index_notice" in report:
        print(report["index_notice"])
    print(report["notice"])
    for item in report["clients"].values():
        snippet = item["config"]
        print(item["action"], item.get("previous", ""), item["file"])
        if "notice" in item:
            print(item["notice"])
        print(snippet if isinstance(snippet, str) else json.dumps(snippet, indent=2))
    for name, entries in report.get("automation", {}).items():
        for kind, item in entries.items():
            print(name, kind, item["action"], item.get("file", ""))
            body = item.get("config", item.get("snippet", ""))
            if body:
                print(body if isinstance(body, str) else json.dumps(body, indent=2))


def failure(as_json, message=_ERROR):
    print(json.dumps({"error": message}) if as_json else message)
    return 2


def register_applied(directory, report):
    if not report["apply"]:
        return
    try:
        from .workspace_registry import try_register_project
        try_register_project(directory, mode=report["mode"])
    except Exception:
        # Even a failed optional import must not invalidate a successful setup.
        pass


def run(args):
    try:
        root, _, plans, report = prepare(args.directory, args.clients, args.portable,
                                         mode=args.mode, preset=args.preset, replace=args.replace, launcher=args.launcher,
                                         with_rules=args.with_rules, with_hooks=args.with_hooks,
                                         with_automation=args.with_automation)
        if args.apply:
            publish(root, plans, report)
            register_applied(args.directory, report)
    except LauncherError as error:
        return failure(args.as_json, str(error))
    except (ValueError, OSError, RuntimeError, TypeError):
        return failure(args.as_json)
    show(report, args.as_json)
    return 0
