"""PostgreSQL operations. Write commands preview changes unless --apply is set."""

import argparse
import json
import logging
import sys

from . import backup_ops, lifecycle_ops
from .pg_backup_ops import pg_backup, pg_backup_verify, pg_restore
from .pg_lifecycle_ops import pg_gc, pg_redact
from .pg_ops import PgOpsError, local, pg_migrate, pg_status, require, resolve_pg_target


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise PgOpsError("Invalid arguments. See memweave pg --help")


def _arguments(argv):
    require(not any(arg.split("=", 1)[0] == "--dsn" for arg in argv),
            "Set MEMWEAVE_POSTGRES_DSN in the environment")
    verify = argv[:2] == ["backup", "verify"]
    if verify:
        parser = _Parser(prog="memweave pg backup verify", allow_abbrev=False,
                         description="Verify a private archive offline without a PostgreSQL driver.")
        parser.add_argument("archive")
        parser.add_argument("--json", action="store_true")
        return "verify", parser.parse_args(argv[2:])

    parser = _Parser(prog="memweave pg", allow_abbrev=False, description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("status", "Inspect schema, indexes, jobs and worker lease (read-only)"),
        ("migrate", "Plan or apply schema and pgvector migrations"),
        ("backup", "Export a private archive or use backup verify ARCHIVE offline"),
        ("restore", "Compare or restore a verified archive"),
        ("gc", "Reclaim expired unreferenced history"),
        ("redact", "Mask sensitive content and invalidate old vectors"),
    ):
        cmd = commands.add_parser(name, allow_abbrev=False, help=help_text, description=help_text)
        cmd.add_argument("--json", action="store_true")
        cmd.add_argument("--env-file", metavar="PATH", help="Local configuration, overridden by the environment")
        cmd.add_argument("--schema", metavar="NAME")
        if name not in ("status", "backup"):
            action = cmd.add_mutually_exclusive_group()
            action.add_argument("--dry-run", action="store_true", help="Preview without writing (default)")
            action.add_argument("--apply", action="store_true", help="Apply after stopping service writers")
        if name in ("migrate", "restore"):
            cmd.add_argument("--pgvector-dim", metavar="N", type=int, help="HNSW dimension, 0 to 2000")
        if name in ("backup", "restore", "redact"):
            cmd.add_argument("--project", metavar="DIR", help="Project containing .memweave/decisions.lock.json")
        if name == "backup":
            cmd.add_argument("--output", required=True, metavar="ARCHIVE")
            cmd.add_argument("--include-lock", action="store_true")
            cmd.add_argument("--exclude-vectors", action="store_true")
        elif name == "restore":
            cmd.add_argument("archive")
            cmd.add_argument("--replace-schema", action="store_true", help="Replace only known MemWeave tables")
            cmd.add_argument("--restore-lock", action="store_true")
        if name in ("gc", "redact"):
            for opt in ("tenant", "user", "project", "task", "session"):
                cmd.add_argument("--project-id" if opt == "project" else "--" + opt, dest=opt + "_id")
            cmd.add_argument("--vacuum", action="store_true", help="VACUUM ANALYZE after a successful change")
            backup = cmd.add_mutually_exclusive_group()
            backup.add_argument("--backup-out", metavar="FILE", help="Private pre-change archive in plaintext")
            if name == "gc":
                backup.add_argument("--no-backup", action="store_true")
                age = cmd.add_mutually_exclusive_group(required=True)
                age.add_argument("--older-than", metavar="Nd", type=_days, dest="older_than_days")
                age.add_argument("--before", metavar="UTC", help="Exclusive ISO 8601 UTC cutoff")
            else:
                cmd.add_argument("--turn-id", action="append", default=[], dest="turn_ids")
                cmd.add_argument("--match", action="append", default=[], dest="literals")
                cmd.add_argument("--match-file", action="append", default=[], help="UTF-8 literals or - for stdin")
                cmd.add_argument("--regex", action="append", default=[], dest="regexes")
                cmd.add_argument("--replacement", default="[REDACTED]")
    args = parser.parse_args(argv)
    return args.command, args


def _days(raw):
    require(raw.endswith("d") and raw[:-1].isascii() and raw[:-1].isdecimal(), "Invalid day count")
    return int(raw[:-1])


def _run(action, args):
    if action == "verify":
        return pg_backup_verify(args.archive)
    options = vars(args).copy()
    target = resolve_pg_target(env_file=options.pop("env_file"), schema=options.pop("schema"),
                               pgvector_dim=options.pop("pgvector_dim", None))
    for key in ("json", "dry_run", "command"):
        options.pop(key, None)
    if action == "status":
        return pg_status(target)
    if action == "migrate":
        return pg_migrate(target, **options)
    if action in ("backup", "restore"):
        lock = None
        requested = args.include_lock if action == "backup" else args.restore_lock
        require(requested == (args.project is not None), "Specify --project with a decisions lock option")
        if requested:
            root = local(args.project, directory=True, existing=True)
            lock = root / ".memweave" / backup_ops.LEDGER
        if action == "backup":
            return pg_backup(target, args.output, exclude_vectors=args.exclude_vectors, lock_path=lock)
        return pg_restore(target, args.archive, apply=args.apply, replace_schema=args.replace_schema, lock_path=lock)
    if action == "gc":
        return pg_gc(target, **options)
    for path in options.pop("match_file"):
        options["literals"].extend(lifecycle_ops.match_file(path, sys.stdin))
    return pg_redact(target, project_root=options.pop("project"), **options)


def main(argv):
    previous = logging.root.manager.disable
    try:
        # Pool retry logs and configuration parsers can include connection details.
        logging.disable(logging.CRITICAL)
        result = _run(*_arguments(argv))
    except PgOpsError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "PostgreSQL operation failed. Check options and inputs"}
    finally:
        logging.disable(previous)
    failed = "error" in result
    if "--json" in argv:
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    elif failed:
        print(result["error"], file=sys.stderr)
    else:
        print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 2 if failed else 0
