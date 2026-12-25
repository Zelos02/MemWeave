"""Preview local ADR, Markdown and JSONL files. Only --apply approves writes."""
import argparse
import json
import os

from . import import_parse, import_write, project_modes, project_runtime
from .schemas import Scope
from .studio_readonly import checked_path, snapshot
from .sync_ledger import Invalid


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid("invalid_arguments")


def _run(args):
    root = import_parse.local_path(args.project)
    if not root.is_dir():
        raise Invalid("unsafe_path")
    project_modes.providers(args.mode, args.preset)
    sources = import_parse.discover(args.paths, root)
    parsed = import_parse.parse(sources, root, args.format)
    items = parsed["items"]
    override = os.environ.get("MEMWEAVE_PROJECT_HOME") or os.environ.get("MEMWEAVE_CODEX_HOME")
    if override:
        import_parse.local_path(override)
    path = checked_path(project_runtime.project_database(root, args.mode))
    scope = Scope(**project_runtime.project_scope(root, agent_id="import"))
    exists = path.is_file()

    def preview(db):
        local = import_write.existing_slots(db, scope, root) if db is not None else import_write.Slots(scope)
        events = import_write.existing_events(db, scope) if db is not None else ()
        batch, guards = import_write.plan(local, items, args.on_conflict, existing_events=events)
        import_write.check_export(db, scope, items, batch["changes"], root)
        return batch, guards

    if exists:
        with snapshot(path) as db:
            batch, guards = preview(db)
    else:
        batch, guards = preview(None)
    counts = {k: len(batch[k]) for k in ("to_add", "to_update", "unchanged", "conflicts", "skipped")}
    counts.update(files=len(sources.sources), ready=counts["to_add"], written=0,
                  blocked=len(parsed["blocked"]), skipped_inactive=len(parsed["skipped_inactive"]))
    unchanged = set(batch["unchanged"])
    conflicts = set(batch["conflicts"])
    for summary, item in zip(parsed["summaries"], items, strict=True):
        k = import_parse.key(item)
        summary["status"] = "unchanged" if k in unchanged else "conflicts" if k in conflicts else "ready"
    result = dict(status="preview", apply=args.apply, exists=exists, format=args.format,
                  on_conflict=args.on_conflict, skip_blocked=args.skip_blocked, counts=counts,
                  items=parsed["summaries"], blocked=parsed["blocked"], skipped_inactive=parsed["skipped_inactive"])
    if not args.apply:
        return 0, result
    if counts["blocked"] and not args.skip_blocked:
        return 2, dict(result, status="blocked")
    if counts["conflicts"] and args.on_conflict == "fail":
        return 1, dict(result, status="conflict")
    if not batch["changes"]:
        return 0, dict(result, status="unchanged")
    written = import_write.write(root, path, scope, args.mode, args.preset, items, args.on_conflict,
                                 guards, source_snapshots=sources)
    if written != len(batch["changes"]):
        raise Invalid("unexpected_result")
    counts["written"] = written
    return 0, dict(result, status="imported")


def _print(report):
    print("import", report["status"], report.get("error", ""))
    if "counts" not in report:
        return
    print(" ".join(f"{k}={v}" for k, v in report["counts"].items()))
    for name in ("items", "blocked", "skipped_inactive"):
        for row in report[name]:
            print(row.get("status", name), json.dumps(row["source"]), row["line"],
                  json.dumps(row["slot_key"]), row.get("reason", "") or json.dumps(row.get("preview", "")))
    if not report["apply"]:
        print("Review the preview before using --apply.")
    if report["blocked"]:
        print("Correct blocked entries or explicitly use --skip-blocked.")
    if report["counts"]["conflicts"]:
        print("Choose --on-conflict skip or --on-conflict overwrite after review.")


def main(argv):
    parser = _Parser(prog="memweave import", description=__doc__, allow_abbrev=False)
    parser.add_argument("paths", nargs="+", help="Local files or directories to scan")
    parser.add_argument("--project", default=".")
    parser.add_argument("--mode", choices=("local", "openai"), default="local", help="Target database only")
    parser.add_argument("--preset", choices=("", *project_modes.PRESETS), default="")
    parser.add_argument("--format", choices=import_parse.FORMATS, default="auto")
    parser.add_argument("--on-conflict", choices=import_write.STRATEGIES, default="fail")
    parser.add_argument("--skip-blocked", action="store_true", help="Omit every blocked item")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="Read-only preview (default)")
    action.add_argument("--apply", action="store_true", help="Approve and import the selected records")
    parser.add_argument("--json", action="store_true", help="Print a redacted JSON report")
    if not argv:
        parser.print_help()
        return 0
    try:
        code, report = _run(parser.parse_intermixed_args(argv))
    except Invalid as exc:
        code, report = 2, dict(status="blocked", error=exc.category)
    except Exception:
        code, report = 2, dict(status="blocked", error="invalid_or_unavailable")
    if "--json" in argv:
        print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    else:
        _print(report)
    return code
