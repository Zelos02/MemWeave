"""Generate project-local MCP configuration without installing global plugins."""
import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path

from .project_runtime import local_path, project_id

_TARGETS = {
    "codex": ".codex/config.toml",
    "antigravity": ".antigravity/mcp.json",
    "cursor": ".cursor/mcp.json",
    "generic": "mcp.json",
}
_NOTICE = ("Local configuration contains machine-specific paths. Do not commit it. "
           "Consider .git/info/exclude for untracked files.")
_ERROR = ("Check the project directory, clients and existing MCP registrations. "
          "Unsafe paths and conflicts are refused. Review files before retrying.")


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


def _config(name, root, launch):
    command, prefix = launch
    config = {"command": command, "args": [*prefix, "--project", str(root), "--agent-id", name]}
    if prefix:
        # Keep python -m from importing a project-local package ahead of the installation.
        config["env"] = {"PYTHONSAFEPATH": "1"}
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
    path = root / _TARGETS[name]
    if (path.is_symlink() or path.parent.is_symlink() or path.resolve() != path
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 1024**2))):
        raise ValueError("Unsafe configuration path")
    return path


def _plan(root, name, launch=None):
    target = _target(root, name)
    original = target.read_bytes() if target.exists() else None
    config = _config(name, root, launch or _launcher())
    text = (original or b"").decode("utf-8-sig")
    if name == "codex":
        current = tomllib.loads(text).get("mcp_servers", {})
        updated = (original or b"") + (b"\n" if text else b"") + _toml(config).encode()
        if isinstance(current, dict) and "memweave" not in current:
            tomllib.loads(updated.decode("utf-8-sig"))
    else:
        data = json.loads(text, object_pairs_hook=_unique) if text else {}
        if not isinstance(data, dict):
            raise ValueError("Invalid MCP configuration")
        current = data.setdefault("mcpServers", {})
        updated = None
    if not isinstance(current, dict):
        raise ValueError("Invalid server list")
    if "memweave" in current:
        if current["memweave"] != config:
            raise ValueError("Conflicting registration")
        updated = original
    elif name != "codex":
        current["memweave"] = config
        updated = (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    return target, original, updated


def _write(root, name, plan):
    path, original, updated = plan
    if original == updated:
        return
    path.parent.mkdir(exist_ok=True)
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


def prepare(directory, clients, portable=False):
    root = local_path(directory)
    names = list(dict.fromkeys(name.strip() for name in clients.split(",")))
    if not root.is_dir() or not set(names) <= _TARGETS.keys():
        raise ValueError("Invalid project or client")
    launch = _launcher(portable)
    plans = {name: _plan(root, name, launch) for name in names}
    identity = project_id(root)
    base = ("<project-home>" if os.environ.get("MEMWEAVE_PROJECT_HOME") else
            "<codex-home>" if os.environ.get("MEMWEAVE_CODEX_HOME") else "<local-data>/MemWeave/" + identity)
    report = {"project_id": identity, "database": f"{base}/local/memweave.sqlite3",
              "portable": portable, "apply": False, "notice": _NOTICE, "clients": {}}
    command, prefix = launch
    display = command if portable else "<python>" if prefix else "<memweave-mcp>"
    for name, (_, old, new) in plans.items():
        config = _config(name, "<project>", (display, prefix))
        snippet = _toml(config) if name == "codex" else {"mcpServers": {"memweave": config}}
        report["clients"][name] = {"file": _TARGETS[name], "config": snippet, "changed": old != new}
    return root, launch, plans, report


def publish(root, plans, report):
    for name, plan in plans.items():
        _write(root, name, plan)
    report["apply"] = True


def show(report, as_json):
    if as_json:
        print(json.dumps(report))
        return
    print("Applied." if report["apply"] else "Preview only. Use --apply to write changes.")
    print(report["project_id"], report["database"])
    print(report["notice"])
    for item in report["clients"].values():
        snippet = item["config"]
        print(item["file"], snippet if isinstance(snippet, str) else json.dumps(snippet, indent=2), sep="\n")


def failure(as_json, message=_ERROR):
    print(json.dumps({"error": message}) if as_json else message)
    return 2


def run(args):
    try:
        root, _, plans, report = prepare(args.directory, args.clients, args.portable)
        if args.apply:
            publish(root, plans, report)
    except (ValueError, OSError, RuntimeError, TypeError):
        return failure(args.as_json)
    show(report, args.as_json)
    return 0
