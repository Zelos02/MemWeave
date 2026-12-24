"""Preview project registrations and check the installed local transport before publishing."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import __version__, cli_init, cli_model, project_modes

_CHOICES = {
    "1": "codex,antigravity",
    "2": "antigravity",
    "3": "codex",
    "4": "cursor",
    "5": "codex,antigravity,cursor",
    "6": "claude-code",
    "7": "workbuddy",
    "8": "deepseek-harness",
    "9": "vscode",
    "10": "opencode",
    "11": "gemini-cli",
    "12": "windsurf",
    "13": "cline",
    "14": "wps-comate",
}
_TRY = [
    "Use MemWeave to remember the demo project's color is Coral. Show me its timestamp.",
    "Correct the same decision to Jade. Keep the previous version.",
    "What is the current color? Use as_of at the first timestamp to show the old color and its source.",
]


def _questions(default_project, default_clients):
    project = input("1. Project directory [Enter for default]: ").strip() or default_project
    print("2. Choose your assistants")
    print("   [1] Codex + Antigravity (recommended)   [2] Antigravity   [3] Codex")
    print("   [4] Cursor   [5] Codex + Antigravity + Cursor")
    print("   [6] Claude Code   [7] WorkBuddy   [8] DeepSeek Harness (manual snippet)")
    print("   [9] VS Code (Copilot)   [10] OpenCode   [11] Gemini CLI")
    print("   [12] Windsurf (manual snippet)   [13] Cline (manual snippet)")
    print("   [14] WPS Comate (manual snippet)")
    print("   Or enter comma-separated client names.")
    choice = input("Select [Enter for default]: ").strip()
    if not choice:
        return project, default_clients
    return project, _CHOICES.get(choice, choice)


def _selection(args, interactive):
    if args.preset is not None or args.mode == "openai":
        return args.mode, args.preset or ""
    state = cli_model.status("e5")
    default = "local-hybrid" if state["ready"] else "local-fast"
    if not interactive:
        return "local", default
    print("3. Choose a mode and preset. Recommended:", default)
    if not state["ready"]:
        missing = [name for name, installed in state["dependencies"].items() if not installed]
        if missing:
            print("Missing dependencies:", ", ".join(missing))
        if not state["cached"]:
            print("Verified E5 files missing. Prepare with memweave model download e5.")
    print("[1] local-hybrid (offline E5)   [2] local-fast (offline BM25)")
    print("[3] query-pro (cloud selection)   [4] openai (cloud providers)")
    print("Other cloud presets: query-pro-bge, cognitive-offline (cloud consolidation), "
          "cognitive-full, cognitive-compact")
    value = input("Number or preset [Enter for recommendation]: ").strip() or default
    value = {"1": "local-hybrid", "2": "local-fast", "3": "query-pro", "4": "openai"}.get(value, value)
    return ("openai", "") if value == "openai" else ("local", value)


def _uvx_on_path():
    # Do not execute a candidate, search the working directory or resolve UNC paths.
    for entry in os.get_exec_path():
        folder = Path(entry.strip('"'))
        if not folder.is_absolute() or str(folder).startswith(("\\\\", "//")):
            continue
        candidate = folder / ("uvx.exe" if os.name == "nt" else "uvx")
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return True
    return False


def _self_check(launch, mode="local", preset=""):
    command, prefix = launch
    uvx = command == "uvx"
    if uvx:
        if launch != cli_init._uvx(mode, preset):
            raise ValueError("Invalid uvx registration")
        command, prefix = sys.executable, ["-I", "-B", "-m", "memweave.api.mcp_server"]
    elif command == "memweave-mcp":
        match = shutil.which(command)
        trusted, fallback = cli_init._launcher()
        if fallback or not match or Path(match).absolute() != Path(trusted):
            raise ValueError("Portable command unavailable in this environment")
        command = trusted

    values = project_modes.environment(mode, preset)
    config = project_modes.settings(values)
    cloud = bool(project_modes.providers(mode, preset))
    if config.local_embed:
        values["MEMWEAVE_LOCAL_EMBED_CACHE_DIR"] = str(cli_model.cache_root())
        if not cli_model.status("bge" if preset == "query-pro-bge" else "e5")["ready"]:
            raise ValueError("Missing local model or dependencies")

    with tempfile.TemporaryDirectory(prefix="memweave-check-") as directory:
        work = Path(directory)
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
        env.update(PATH="", HOME=directory, USERPROFILE=directory, LOCALAPPDATA=directory,
                   TMP=directory, TEMP=directory, TMPDIR=directory, PYTHONNOUSERSITE="1",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONSAFEPATH="1", **values,
                   MEMWEAVE_PROJECT_HOME=str(work / "runtime"))
        settings = work / "check.cfg"
        settings.touch()

        def invoke(argv, data=b""):
            result = subprocess.run(argv, cwd=work, env=env, input=data, capture_output=True,
                                    timeout=60, check=True)
            return json.loads(result.stdout)

        doctor = invoke([sys.executable, "-I", "-B", "-m", "memweave", "doctor", "--json",
                         "--env-file", str(settings), "--db-path", str(work / "unused.sqlite3")])
        if (doctor["mode"] != mode or doctor["local_preset"] != preset
                or doctor["data_egress"]["offline_only"] is not (not cloud)
                or doctor["storage"]["exists"] or doctor["version"] != __version__):
            raise ValueError("Unexpected diagnostics")
        if config.local_embed and not all(doctor["dependencies"][key] for key in (
                "model_cache_ready", "sqlite_vec", "onnxruntime", "tokenizers", "numpy")):
            raise ValueError("Incomplete offline model")
        if cloud and not uvx:
            return {"offline_only": False, "mcp_initialize": False, "scope": "configuration-only"}
        if cloud:
            # Exercise a separate offline transport without passing provider credentials.
            for key in values:
                env.pop(key, None)
            mode, preset = "local", "local-fast"
            env.update(project_modes.environment(mode, preset, {}))
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "memweave-setup", "version": __version__}}}
        reply = invoke([command, *prefix, "--project", directory, "--agent-id", "setup",
                        "--db-path", str(work / "check.sqlite3"), "--mode", mode, "--preset", preset],
                       (json.dumps(hello) + "\n").encode())
        if (reply["jsonrpc"] != "2.0" or reply["id"] != 1
                or reply["result"]["protocolVersion"] != hello["params"]["protocolVersion"]
                or reply["result"]["serverInfo"] != {"name": "memweave", "version": __version__}):
            raise ValueError("Unexpected MCP response")
        if uvx:
            return {"launcher": "uvx", "uvx_on_path": _uvx_on_path(), "uvx_executed": False,
                    "offline_only": not cloud, "mcp_initialize": True,
                    "scope": "configuration-and-local-fast-handshake" if cloud else "local-interpreter-handshake"}
        return {"offline_only": True, "mcp_initialize": True, "scope": "temporary-local-project"}


def run(args):
    interactive = ((len(sys.argv) == 2 or args.interactive) and not args.as_json
                   and sys.stdin is not None and sys.stdin.isatty())
    try:
        project, clients = _questions(args.project, args.clients) if interactive else (args.project, args.clients)
        mode, preset = _selection(args, interactive)
        # Preserve the original interactive replacement prompt for legacy clients.
        explicit = set(cli_init.client_names(clients)) & {"vscode", "opencode", "gemini-cli"}

        def prepare(automatic):
            return cli_init.prepare(project, clients, args.portable, mode=mode, preset=preset,
                                    replace=args.replace or (interactive and not explicit), launcher=args.launcher,
                                    with_rules=args.with_rules, with_hooks=args.with_hooks,
                                    with_automation=automatic, replace_automation=args.replace)

        recommend = interactive and not (args.with_automation or args.with_hooks or args.with_rules)
        if recommend:
            try:
                root, launch, plans, report = prepare(True)
            except (OSError, ValueError):
                root, launch, plans, report = prepare(False)
                answer = input("Automation refused. Review MCP only instead? [y/N] ").strip().lower()
                if answer not in ("y", "yes"):
                    print("Cancelled. No files written.")
                    return 0
                recommend = False
        else:
            root, launch, plans, report = prepare(args.with_automation)
        if not plans:
            cli_init.show(report, args.as_json)
            return 0
        if interactive:
            print("4. Review the registrations")
            cli_init.show(report, False)
            replacing = any(item["action"] == "replace" for item in report["clients"].values())
            question = "Replace the listed MemWeave registrations" if replacing else "Write these registrations"
            confirmed = False
            if recommend:
                answer = input("Include automation (rules and supported SessionStart/Stop hooks)? "
                               "[Y/n] Enter to review, y to confirm and write the listed changes, "
                               "n for MCP only: ").strip().lower()
                confirmed = answer in ("y", "yes")
                if answer in ("n", "no"):
                    root, launch, plans, report = prepare(False)
                    cli_init.show(report, False)
                elif answer and not confirmed:
                    raise ValueError("Unknown option")
            if not confirmed:
                try:
                    confirmed = input(question + " after checks? [y/N] ").strip().lower() in ("y", "yes")
                except EOFError:
                    confirmed = False
            if not confirmed:
                print("Cancelled. No files written.")
                return 0
        elif not (args.apply or args.yes):
            cli_init.show(report, args.as_json)
            return 0

        try:
            report["self_check"] = _self_check(launch, mode, preset)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            return cli_init.failure(args.as_json, "Local checks failed. Check provider variables, memweave model "
                                    "status, installation and portable PATH. No registrations written.")
        cli_init.publish(root, plans, report)
        if args.apply or args.yes:
            cli_init.register_applied(project, report)
    except cli_init.LauncherError as error:
        return cli_init.failure(args.as_json, str(error))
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
        if report["self_check"]["mcp_initialize"]:
            print("Local doctor and MCP initialize passed in a temporary project.")
            if report["launcher"] == "uvx":
                print("Checked with the local interpreter. uvx was not run. Found on this PATH:",
                      report["self_check"]["uvx_on_path"])
                if not report["self_check"]["offline_only"]:
                    print("Cloud configuration checked locally. Handshake used local-fast.")
        else:
            print("Configuration checked locally. No provider request or cloud handshake performed.")
        print(*steps, sep="\n")
        print("Try these prompts. Start a new conversation for the third.")
        for number, prompt in enumerate(_TRY, 1):
            print(number, prompt)
    return 0
