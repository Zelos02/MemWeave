"""Register the Codex integration in the current checkout's local configuration."""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile


BEGIN = "# BEGIN MemWeave managed Codex integration"
END = "# END MemWeave managed Codex integration"
BLOCK = re.compile(rf"(?m)^{re.escape(BEGIN)}\r?\n.*?^{re.escape(END)}(?:\r?\n|$)", re.DOTALL)
STARTUP_GRACE_KEY = "mcp_optional_startup_grace_ms"
STARTUP_GRACE = f"# Wait briefly for the first MCP catalog on cold starts.\n{STARTUP_GRACE_KEY} = 5000\n\n"
DISABLED_NAME = "memweave.disabled"


def powershell_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def hook_command(python: Path, script: Path, action: str) -> str:
    # The outer command has no shell-specific quotes. Codex can invoke it from
    # either cmd or PowerShell, even when the checkout path contains spaces.
    call = f"& {powershell_quote(str(python))} -B {powershell_quote(str(script))} {action}; exit $LASTEXITCODE"
    payload = base64.b64encode(call.encode("utf-16-le")).decode("ascii")
    return f"powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand {payload}"


def managed_config(project: Path, python: Path) -> str:
    integrations = project / "integrations" / "codex"
    launcher = integrations / "launcher.py"
    hooks = integrations / "memory_hooks.py"
    lines = [
        BEGIN,
        "# The lifecycle handlers run integrations/codex/memory_hooks.py in this checkout.",
        "[mcp_servers.memweave]",
        f"command = {json.dumps(str(python), ensure_ascii=False)}",
        f"args = {json.dumps(['-B', str(launcher), 'mcp'], ensure_ascii=False)}",
        f"cwd = {json.dumps(str(project), ensure_ascii=False)}",
        "startup_timeout_sec = 30",
    ]
    for event, action, description in (
        ("SessionStart", "recall", "MemWeave: loading recent progress"),
        ("UserPromptSubmit", "prompt", "MemWeave: finding relevant progress"),
        ("Stop", "checkpoint", "MemWeave: saving progress"),
    ):
        lines += ["", f"[[hooks.{event}]]"]
        if event == "SessionStart":
            lines.append('matcher = "^(startup|resume|fork)$"')
        lines += [
            f"[[hooks.{event}.hooks]]",
            'type = "command"',
            f"command = {json.dumps(hook_command(python, hooks, action))}",
            "timeout = 25",
            f"statusMessage = {json.dumps(description)}",
        ]
    return "\n".join([*lines, END, ""])


def without_managed_block(existing: str) -> str:
    managed = list(BLOCK.finditer(existing))
    if len(managed) > 1 or existing.count(BEGIN) != len(managed) or existing.count(END) != len(managed):
        raise ValueError("The existing MemWeave configuration markers are incomplete or duplicated.")
    return BLOCK.sub("", existing)


def update_config(existing: str, block: str) -> str:
    original = tomllib.loads(without_managed_block(existing))
    if "memweave" in original.get("mcp_servers", {}):
        raise ValueError("A different MCP server named memweave is already configured in this project.")
    newline = "\r\n" if "\r\n" in existing else "\n"
    block = block.replace("\n", newline)
    if match := BLOCK.search(existing):
        result = existing[:match.start()] + block + existing[match.end():]
    else:
        separator = "" if not existing else newline if existing.endswith("\n") else newline * 2
        result = existing + separator + block
    if STARTUP_GRACE_KEY not in original:
        # Put this before any TOML tables. Allow a normal cold start without
        # making MemWeave a required server or overriding a user's setting.
        result = STARTUP_GRACE.replace("\n", newline) + result
    tomllib.loads(result)
    return result


def is_disabled(project: Path) -> bool:
    return (project / ".codex" / DISABLED_NAME).exists()


def configuration_paths(project: Path) -> tuple[Path, Path]:
    directory = project / ".codex"
    target = directory / "config.toml"
    marker = directory / DISABLED_NAME
    if any(path.is_symlink() for path in (directory, target, marker)) or directory.resolve().parent != project.resolve():
        raise ValueError("The project .codex configuration must be inside this checkout.")
    return target, marker


def write_config(target: Path, updated: bytes) -> None:
    target.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, prefix=".memweave-", delete=False) as staged:
        staged.write(updated)
    path = Path(staged.name)
    try:
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


def configure(project: Path, python: Path, *, check: bool = False) -> bool:
    target, marker = configuration_paths(project)
    current = target.read_bytes() if target.exists() else b""
    bom = b"\xef\xbb\xbf" if current.startswith(b"\xef\xbb\xbf") else b""
    updated = bom + update_config(current.decode("utf-8-sig"), managed_config(project, python)).encode("utf-8")
    if check:
        return current == updated and not marker.exists()
    if current != updated:
        write_config(target, updated)
    marker.unlink(missing_ok=True)
    return True


def disable_config(project: Path) -> None:
    target, marker = configuration_paths(project)
    current = target.read_bytes() if target.exists() else b""
    bom = b"\xef\xbb\xbf" if current.startswith(b"\xef\xbb\xbf") else b""
    remaining = without_managed_block(current.decode("utf-8-sig"))
    remaining = remaining.removeprefix(STARTUP_GRACE).removeprefix(STARTUP_GRACE.replace("\n", "\r\n"))
    tomllib.loads(remaining)
    # Close the restart gate before Codex reloads the changed configuration.
    marker.parent.mkdir(exist_ok=True)
    marker.touch(exist_ok=True)
    updated = bom + remaining.encode("utf-8")
    if updated != current:
        write_config(target, updated)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Check the registration without writing files.")
    action.add_argument("--disable", action="store_true", help="Disable the local Codex integration.")
    args = parser.parse_args()
    try:
        project = Path(__file__).resolve().parents[2]
        if args.disable:
            disable_config(project)
            print("MemWeave Codex registration removed and auto-start disabled.")
            return 0
        ready = configure(project, Path(sys.executable), check=args.check)
    except (OSError, ValueError) as exc:
        message = type(exc).__name__ if isinstance(exc, (OSError, tomllib.TOMLDecodeError)) else str(exc)
        print(f"MemWeave Codex setup could not update .codex/config.toml: {message}", file=sys.stderr)
        return 2
    if not ready:
        print("Run Start MemWeave.cmd to register the project with Codex.", file=sys.stderr)
        return 1
    print("MemWeave MCP and lifecycle hooks are registered in .codex/config.toml.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
