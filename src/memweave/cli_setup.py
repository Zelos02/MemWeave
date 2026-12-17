"""Preview project registrations and check the installed local transport before publishing."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import __version__, cli_init

_CHOICES = {
    "1": "codex,antigravity",
    "2": "antigravity",
    "3": "codex",
    "4": "cursor",
    "5": "codex,antigravity,cursor",
}
_TRY = [
    "Use MemWeave to remember the demo project's color is Coral. Show me its timestamp.",
    "Correct the same decision to Jade. Keep the previous version.",
    "What is the current color? Use as_of at the first timestamp to show the old color and its source.",
]


def _questions():
    project = input("1. Project directory [current directory]: ").strip() or "."
    print("2. Choose your assistants")
    print("   [1] Codex + Antigravity (recommended)   [2] Antigravity   [3] Codex")
    print("   [4] Cursor   [5] All three")
    choice = input("Select [1]: ").strip() or "1"
    if choice not in _CHOICES:
        raise ValueError("Unknown option")
    return project, _CHOICES[choice]


def _self_check(launch):
    command, prefix = launch
    if command == "memweave-mcp":
        match = shutil.which(command)
        trusted, fallback = cli_init._launcher()
        if fallback or not match or Path(match).absolute() != Path(trusted):
            raise ValueError("Portable command unavailable in this environment")
        command = trusted

    with tempfile.TemporaryDirectory(prefix="memweave-check-") as directory:
        work = Path(directory)
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
        env.update(PATH="", HOME=directory, USERPROFILE=directory, LOCALAPPDATA=directory,
                   TMP=directory, TEMP=directory, TMPDIR=directory, PYTHONNOUSERSITE="1",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONSAFEPATH="1", MEMWEAVE_MODE="local",
                   MEMWEAVE_PROJECT_HOME=str(work / "runtime"))
        settings = work / "check.cfg"
        settings.touch()

        def invoke(argv, data=b""):
            result = subprocess.run(argv, cwd=work, env=env, input=data, capture_output=True,
                                    timeout=30, check=True)
            return json.loads(result.stdout)

        doctor = invoke([sys.executable, "-I", "-B", "-m", "memweave", "doctor", "--json",
                         "--env-file", str(settings), "--db-path", str(work / "unused.sqlite3")])
        if (doctor["mode"] != "local" or doctor["data_egress"]["offline_only"] is not True
                or doctor["storage"]["exists"] or doctor["version"] != __version__):
            raise ValueError("Unexpected diagnostics")
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "memweave-setup", "version": __version__}}}
        reply = invoke([command, *prefix, "--project", directory, "--agent-id", "setup",
                        "--db-path", str(work / "check.sqlite3")], (json.dumps(hello) + "\n").encode())
        if (reply["jsonrpc"] != "2.0" or reply["id"] != 1
                or reply["result"]["protocolVersion"] != hello["params"]["protocolVersion"]
                or reply["result"]["serverInfo"] != {"name": "memweave", "version": __version__}):
            raise ValueError("Unexpected MCP response")
        return {"offline_only": True, "mcp_initialize": True, "scope": "temporary-local-project"}


def run(args):
    interactive = len(sys.argv) == 2 and sys.stdin is not None and sys.stdin.isatty()
    try:
        project, clients = _questions() if interactive else (args.project, args.clients)
        root, launch, plans, report = cli_init.prepare(project, clients, args.portable)
        if interactive:
            print("3. Review the registrations")
            cli_init.show(report, False)
            if input("Check locally and write these files? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Cancelled. No files written.")
                return 0
        elif not (args.apply or args.yes):
            cli_init.show(report, args.as_json)
            return 0

        try:
            report["self_check"] = _self_check(launch)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            return cli_init.failure(args.as_json, "Local doctor or MCP startup failed. Check the installation "
                                    "and, for --portable, PATH. No registrations written.")
        cli_init.publish(root, plans, report)
    except (EOFError, KeyboardInterrupt):
        return cli_init.failure(args.as_json, "Cancelled. Review registrations before retrying.")
    except (ValueError, OSError, RuntimeError, TypeError):
        return cli_init.failure(args.as_json)
    steps = ["Reload your IDE and enable the MemWeave MCP server for this project."]
    if "antigravity" in plans:
        steps.append("If needed, import .antigravity/mcp.json in Antigravity.")
    report.update(next_steps=steps, try_prompts=_TRY)
    cli_init.show(report, args.as_json)
    if not args.as_json:
        print("Local doctor and MCP initialize passed in a temporary project.")
        print(*steps, sep="\n")
        print("Try these prompts. Start a new conversation for the third.")
        for number, prompt in enumerate(_TRY, 1):
            print(number, prompt)
    return 0
