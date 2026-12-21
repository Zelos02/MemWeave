"""Local project registry. Paths are opt-in and errors never interpolate input."""
import argparse
import json
import sys

from . import workspace_registry as workspace


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise workspace.WorkspaceError("Invalid arguments. See memweave projects --help")


def _parse(argv):
    parser = _Parser(prog="memweave projects", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, summary in (("list", "List registered and discovered projects"),
                          ("status", "Check databases, Git anchors and sync drift"),
                          ("add", "Register a local directory"),
                          ("remove", "Forget a registration without deleting any database")):
        cmd = commands.add_parser(name, help=summary, allow_abbrev=False)
        cmd.add_argument("--json", action="store_true")
        if name == "add":
            cmd.add_argument("directory", nargs="?", default=".")
            cmd.add_argument("--name")
            cmd.add_argument("--mode", choices=workspace.MODES, default="local")
        elif name == "remove":
            cmd.add_argument("target", help="Project ID, exact alias or directory")
        else:
            cmd.add_argument("--registered-only", action="store_true")
            cmd.add_argument("--show-paths", action="store_true", help="Include local project directories")
            if name == "status":
                cmd.add_argument("--no-verify", action="store_true", help="Skip read-only Git anchor checks")
    return parser.parse_args(argv)


def _run(args):
    if args.action == "add":
        entry = workspace.register_project(args.directory, alias=args.name, mode=args.mode)
        return dict(status="registered", **entry.public())
    if args.action == "remove":
        entry = workspace.unregister_project(args.target)
        return dict(status="removed", **entry.public())
    entries = workspace.discover_projects(include_unregistered=not args.registered_only)
    result = workspace.workspace_status(entries=entries, verify=args.action == "status" and not args.no_verify)
    for row, entry in zip(result["projects"], entries):
        if args.show_paths and entry.root:
            row["root"] = str(entry.root)
        if not entry.registered:
            row["hint"] = "Unregistered. Use memweave projects add DIR to enable Git checks"
    return result


def main(argv):
    try:
        result = _run(_parse(argv))
    except workspace.WorkspaceError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "Cannot access the local workspace. Check paths, permissions and projects.json"}
    if "--json" in argv:
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    elif "error" in result:
        print(result["error"], file=sys.stderr)
    elif "projects" not in result:
        print(result["status"], result["project_id"], result["alias"])
    else:
        print(result["project_count"], "projects,", result["healthy_count"], "ready")
        for row in result["projects"]:
            stale = row["stale_decisions"] if row["verify_available"] else "unknown"
            drift = row["sync_drift"] if row["sync_drift"] is not None else "unknown"
            print(row["alias"], row["project_id"], row["mode"], row["status"],
                  "registered" if row["registered"] else "unregistered", row.get("root", ""))
            print("  Decisions", row["active_decisions"], "stale", stale, "sync drift", drift,
                  "turns", row["turns_count"], "bytes", row["db_bytes"], "last", row["last_activity_at"] or "-")
            if "hint" in row:
                print(" ", row["hint"])
    return 2 if "error" in result else 0
