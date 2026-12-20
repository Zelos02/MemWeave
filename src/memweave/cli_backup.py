"""Create, verify and restore private SQLite backups without starting a service."""

import argparse
import json
import os
import sys

from . import backup_ops as ops, project_runtime


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ops.BackupError("Invalid arguments. See --help")


def _arguments(argv):
    verify = argv[:2] == ["backup", "verify"]
    action = "verify" if verify else argv[0]
    parser = _Parser(prog="memweave " + ("backup verify" if verify else action), allow_abbrev=False,
                     description=__doc__, epilog="Use memweave backup verify ARCHIVE to check an archive."
                     if action == "backup" else None)
    parser.add_argument("--json", action="store_true")
    if action != "verify":
        source = parser.add_mutually_exclusive_group()
        source.add_argument("--project", default=".")
        source.add_argument("--db-path")
        parser.add_argument("--mode", choices=project_runtime.MODES, default="local")
    if action == "backup":
        parser.add_argument("--output", required=True)
        parser.add_argument("--include-lock", action="store_true", dest="ledger")
    else:
        parser.add_argument("archive")
        if action == "restore":
            parser.add_argument("--dry-run", action="store_true", help="Verify and compare without writing the target")
            parser.add_argument("--force", action="store_true", help="Save a safety snapshot and replace an existing DB")
            parser.add_argument("--restore-lock", action="store_true", dest="ledger")
    return action, parser.parse_args(argv[2 if verify else 1:])


def _run(action, args):
    if action == "verify":
        with ops.verified(ops.local(args.archive)) as (manifest, _):
            return dict(status="verified", manifest=manifest)
    root = ledger = None
    if args.db_path is not None:
        if args.ledger:
            raise ops.BackupError("Lock options require project mode")
        database = ops.local(args.db_path)
    else:
        root = ops.local(args.project, directory=True)
        if not root.is_dir():
            raise ops.BackupError("Missing project directory")
        override = os.environ.get("MEMWEAVE_PROJECT_HOME") or os.environ.get("MEMWEAVE_CODEX_HOME")
        if override:
            ops.local(override, directory=True)
        runtime = ops.local(project_runtime.runtime_directory(root), directory=True)
        database = ops.local(runtime / args.mode / "memweave.sqlite3")
        if args.ledger:
            ledger = ops.local(root / ".memweave" / ops.LEDGER)
    if action == "backup":
        output = ops.local(args.output)
        if root and output in (runtime / "server.json", root / ".memweave" / ops.LEDGER):
            raise ops.BackupError("Reserved project path")
        return ops.backup(database, output, ledger)
    return ops.restore(ops.local(args.archive), database, root=root, lock=ledger,
                       dry_run=args.dry_run, force=args.force)


def main(argv):
    try:
        result = _run(*_arguments(argv))
    except ops.BackupError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "Operation failed. Check local paths, database, backup and service state"}
    failed = "error" in result
    if "--json" in argv:
        print(json.dumps(result, sort_keys=True))
    elif failed:
        print(result["error"], file=sys.stderr)
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
    return 2 if failed else 0
