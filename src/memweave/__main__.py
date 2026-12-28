"""Start a single-worker MemWeave server or inspect its configuration."""

import argparse
from pathlib import Path
import sys

import uvicorn


def main():
    if sys.argv[1:2] == ["pg"]:
        from .cli_pg import main as postgres

        return postgres(sys.argv[2:])

    if len(sys.argv) > 1 and sys.argv[1] in ("backup", "restore"):
        from .cli_backup import main as backup

        return backup(sys.argv[1:])

    if len(sys.argv) > 1 and sys.argv[1] in ("gc", "redact"):
        from .cli_lifecycle import main as lifecycle

        return lifecycle(sys.argv[1:])
    if sys.argv[1:2] == ["projects"]:
        from .cli_projects import main as projects
        return projects(sys.argv[2:])

    if sys.argv[1:2] and (
        (sys.argv[1].startswith(("--host", "--port"))
         and any(arg in ("gc", "redact", "import", "pg") for arg in sys.argv[2:]))
        or (sys.argv[1].startswith("-") and "pg" in sys.argv[2:])
    ):
        # argparse's unknown-argument diagnostic could print the supplied pattern.
        if "--json" in sys.argv:
            print('{"error": "Do not combine maintenance and server options"}')
        else:
            print("Do not combine maintenance and server options", file=sys.stderr)
        return 2

    if sys.argv[1:2] == ["import"]:
        from .cli_import import main as import_files

        return import_files(sys.argv[2:])

    if sys.argv[1:2] == ["sync"]:
        from .cli_sync import main as sync

        return sync(sys.argv[2:])

    if sys.argv[1:2] == ["hook"]:
        from .cli_hook import main as hook

        return hook(sys.argv[2:])

    parser = argparse.ArgumentParser(description=__doc__)
    # An eager argparse version action must never swallow a maintenance command
    # or accept a prefix such as --ver. Keep it out of mixed invocations.
    if len(sys.argv) == 2 and sys.argv[1] in ("-V", "--version", "-h", "--help"):
        from . import __version__

        parser.add_argument("-V", "--version", action="version", version=f"memweave {__version__}")
        if sys.argv[1] in ("-V", "--version"):
            parser.parse_args()

    from . import cli_model, cli_studio, project_modes

    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("pg", help="Inspect, migrate and maintain a PostgreSQL installation")
    commands.add_parser("backup", help="Back up or verify a SQLite archive")
    commands.add_parser("restore", help="Preview or restore a SQLite archive")
    commands.add_parser("gc", help="Preview or reclaim unreferenced SQLite history")
    commands.add_parser("redact", help="Preview or mask sensitive local SQLite content")
    commands.add_parser("projects", help="List, inspect or register local projects")
    commands.add_parser("hook", help="Project SessionStart, Stop and read-only Git checks")
    commands.add_parser("sync", help="Export, diff or import project decisions")
    commands.add_parser("import", help="Preview and import local ADR, Markdown or JSONL files")
    cli_model.register(commands)
    cli_studio.register(commands)
    doctor = commands.add_parser("doctor", allow_abbrev=False, help="Inspect local settings without starting services")
    doctor.add_argument("--json", action="store_true", dest="as_json")
    doctor.add_argument("--env-file", type=Path)
    doctor.add_argument("--db-path", type=Path)
    doctor.add_argument("--probe-db", action="store_true", help="Probe the configured PostgreSQL database read-only")
    init = commands.add_parser("init", allow_abbrev=False, help="Preview or add project MCP registrations")
    init.add_argument("directory", nargs="?", default=".")
    setup = commands.add_parser("setup", allow_abbrev=False, help="Connect a project and test local MCP startup")
    setup.add_argument("--project", default=".", help="Existing local project directory")
    setup.add_argument("--interactive", action="store_true", help="Prompt for project and clients in a terminal")
    setup.add_argument("--yes", action="store_true", help="Confirm writing without a prompt (same as --apply)")
    for command in (init, setup):
        command.add_argument("--mode", choices=("local", "openai"), default="local")
        command.add_argument("--preset", choices=("", *project_modes.PRESETS),
                             default="" if command is init else None)
        command.add_argument("--replace", action="store_true", help="Replace only an existing MemWeave registration")
        command.add_argument("--clients", default="codex,antigravity",
                             help="Comma-separated codex,antigravity,cursor,generic,claude-code (claude), "
                                  "workbuddy (codebuddy),vscode (copilot),opencode,gemini-cli (gemini). "
                                  "Manual snippets for deepseek-harness (dsh), windsurf and cline")
        command.add_argument("--with-rules", action="store_true", help="Include project rules or manual snippets")
        command.add_argument("--with-hooks", action="store_true", help="Include Codex or Claude Code lifecycle hooks")
        command.add_argument("--with-automation", action="store_true", help="Include both rules and lifecycle hooks")
        command.add_argument("--launcher", choices=("auto", "pinned", "portable", "uvx"), default="auto",
                             help="Pin this install (auto/pinned) or use memweave-mcp (portable) or uvx on PATH")
        command.add_argument("--portable", action="store_true", help="Use memweave-mcp on PATH instead of an absolute command")
        command.add_argument("--apply", action="store_true", help="Write the selected registrations")
        command.add_argument("--json", action="store_true", dest="as_json", help="Print a redacted JSON report")
    decisions = commands.add_parser("decisions", help="Read active decisions without starting a service")
    source = decisions.add_mutually_exclusive_group()
    source.add_argument("--project")
    source.add_argument("--db-path")
    decisions.add_argument("--slot")
    decisions.add_argument("--verify", action="store_true")
    decisions.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    if args.command in {"pg", "hook", "sync", "import", "backup", "restore", "gc", "redact", "projects"}:
        parser.error(f"Use memweave {args.command} without server options")
    if args.command == "studio":
        return cli_studio.run(args)
    if args.command == "model":
        return cli_model.run(args)
    if args.command == "setup":
        from .cli_setup import run

        return run(args)
    if args.command == "init":
        from .cli_init import run

        return run(args)
    if args.command == "decisions":
        from .cli_decisions import run

        return run(args)
    if args.command == "doctor":
        from .doctor import diagnose

        return diagnose(args.env_file, args.db_path, as_json=args.as_json, probe_db=args.probe_db)
    uvicorn.run("memweave.api.app:app", host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    raise SystemExit(main())
