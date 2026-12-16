"""Generate project-local MCP configuration without installing global plugins."""
import json
import os
import tempfile
import tomllib
from pathlib import Path

from .project_runtime import local_path, project_database, project_id

_TARGETS = {"codex": ".codex/config.toml", "antigravity": ".antigravity/mcp.json", "generic": "mcp.json"}


def _config(name, root):
    return {"command": "memweave-mcp", "args": ["--project", str(root), "--agent-id", name]}


def _toml(config):
    return ('[mcp_servers.memweave]\ncommand = "memweave-mcp"\nargs = '
            + json.dumps(config["args"], ensure_ascii=False) + "\n")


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


def _plan(root, name):
    target = _target(root, name)
    original = target.read_bytes() if target.exists() else None
    config = _config(name, root)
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


def run(args):
    try:
        root = local_path(args.directory)
        clients = list(dict.fromkeys(name.strip() for name in args.clients.split(",")))
        if not root.is_dir() or not set(clients) <= _TARGETS.keys():
            raise ValueError("Invalid project or client")
        identity = project_id(root)
        database = project_database(root)
        base = ("<project-home>" if os.environ.get("MEMWEAVE_PROJECT_HOME") else
                "<codex-home>" if os.environ.get("MEMWEAVE_CODEX_HOME") else "<local-data>/MemWeave/" + identity)
        report = {"project_id": identity, "database": f"{base}/local/{database.name}",
                  "apply": args.apply, "clients": {}}
        plans = {name: _plan(root, name) for name in clients}
        for name, (path, old, new) in plans.items():
            config = _config(name, ".")
            snippet = _toml(config) if name == "codex" else {"mcpServers": {"memweave": config}}
            report["clients"][name] = {"file": _TARGETS[name], "config": snippet, "changed": old != new}
        if args.apply:
            for name, plan in plans.items():
                _write(root, name, plan)
    except (ValueError, OSError, RuntimeError, RecursionError, TypeError):
        error = "Invalid project, unsafe path or conflicting client configuration. Check project registrations."
        print(json.dumps({"error": error}) if args.as_json else error)
        return 2
    if args.as_json:
        print(json.dumps(report))
    else:
        print("Applied" if args.apply else "Preview only. Use --apply to pin the project root and write changes.")
        print(identity, report["database"])
        for item in report["clients"].values():
            snippet = item["config"]
            print(item["file"], snippet if isinstance(snippet, str) else json.dumps(snippet, indent=2), sep="\n")
    return 0
