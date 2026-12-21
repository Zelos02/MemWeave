"""Offline SQLite lifecycle commands. Never interpolate arguments into diagnostics."""

import argparse
import json
import re
import sys

from . import lifecycle_ops as ops, project_runtime


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ops.LifecycleError("Invalid arguments. See --help")


def _age(value):
    if not re.fullmatch("[0-9]+d", value):
        raise ops.LifecycleError("Expected a non-negative day count")
    return int(value[:-1])


def _run(argv):
    action = argv[0]
    parser = _Parser(prog="memweave " + action, description="Offline SQLite maintenance. Preview unless --apply is set.",
                     allow_abbrev=False)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--project", help="Project directory (default: current directory)")
    source.add_argument("--db-path", help="Existing local SQLite file")
    parser.add_argument("--mode", choices=project_runtime.MODES, default="local")
    write = parser.add_mutually_exclusive_group()
    write.add_argument("--dry-run", action="store_true", help="Read-only preview (default)")
    write.add_argument("--apply", action="store_true", help="Apply changes after stopping all writers")
    parser.add_argument("--task", dest="task_id")
    parser.add_argument("--session", dest="session_id")
    parser.add_argument("--json", action="store_true")
    backup = parser.add_mutually_exclusive_group()
    backup.add_argument("--backup-out", help="New private archive containing original, unmasked data")
    if action == "gc":
        backup.add_argument("--no-backup", action="store_true", help="Disable the automatic pre-GC backup")
        age = parser.add_mutually_exclusive_group(required=True)
        age.add_argument("--older-than", type=_age, dest="older_than_days", metavar="Nd")
        age.add_argument("--before", help="Exclusive ISO 8601 UTC cutoff")
        age.add_argument("--vacuum-only", action="store_true", help="Reclaim free pages without deleting rows")
    else:
        parser.add_argument("--turn-id", action="append", default=[], dest="turn_ids",
                            help="Mask a source turn. Use patterns for derived content.")
        parser.add_argument("--match", action="append", default=[], dest="literals")
        parser.add_argument("--match-file", action="append", default=[], metavar="FILE",
                            help="One literal per line, or - for stdin to avoid shell history")
        parser.add_argument("--regex", action="append", default=[], dest="regexes")
        parser.add_argument("--replacement", default="[REDACTED]")
    options = vars(parser.parse_args(argv[1:]))
    del options["dry_run"], options["json"]
    if action == "gc":
        return ops.gc(**options)
    for name in options.pop("match_file"):
        options["literals"].extend(ops.match_file(name, sys.stdin))
    return ops.redact(**options)


def main(argv):
    try:
        data = _run(argv)
    except ops.LifecycleError as exc:
        data = {"error": str(exc)}
    except Exception:
        data = {"error": "Offline maintenance failed"}
    failed = "error" in data
    if "--json" in argv:
        print(json.dumps(data, sort_keys=True))
    elif failed:
        print(data["error"], file=sys.stderr)
    else:
        print(json.dumps(data, indent=2, sort_keys=True))
    return 2 if failed else 0
