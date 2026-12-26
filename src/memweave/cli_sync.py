"""Preview or explicitly apply project decision changes. Review Git changes before importing."""
import argparse
import json
import os

from . import project_modes, project_runtime
from .schemas import Scope
from .studio_readonly import checked_path, snapshot
from .sync_files import LOCK, VIEW, markdown, publish, read, target
from .sync_ledger import Invalid, compare, encode, heads, parse, plan


def reminder(root, scope, db):
    """Called only by SessionStart. A broken ledger must not suppress unrelated evidence."""
    try:
        data = read(target(root, LOCK))
        if data is None:
            return ""
        remote = parse(data, root)
        if not remote:
            return ""
        local = heads(db, Scope.model_validate(scope), root) if db is not None else {}
        groups = compare(local, remote)
        available = len(groups["only_in_git"])
        conflicts = sum(len(groups[k]) for k in ("diverged", "retracted_in_git", "retracted_in_local"))
        labels = []
        if available:
            labels.append(f"SYNC_AVAILABLE={available}")
        if conflicts:
            labels.append(f"SYNC_CONFLICT={conflicts}")
        if labels:
            return " ".join(labels) + " | memweave sync diff"
    except Exception:
        pass
    return ""


def _export(args, root, path, data, local, remote, exists):
    entries = {k: h.item for k, h in local.items() if h.item}
    raw = encode(entries)
    changes = dict(added=[], updated=[], deleted=[], unchanged=[])
    for k in sorted(entries.keys() | remote.keys()):
        if k not in remote:
            changes["added"].append(k)
        elif k not in entries:
            changes["deleted"].append(k)
        elif entries[k] == remote[k]:
            changes["unchanged"].append(k)
        else:
            changes["updated"].append(k)
    outputs = [(path, data, raw)]
    if args.markdown:
        view = target(root, VIEW, view=True)
        outputs.append((view, read(view, 2 * 1024 * 1024), markdown(entries)))
    changed = any(old != new for _, old, new in outputs)
    if args.apply and changed:
        if not exists and remote:
            raise Invalid("missing_database")
        publish(outputs)
    return dict(status="unchanged" if not changed else "exported" if args.apply else "preview",
                counts={k: len(v) for k, v in changes.items()}, slots=changes, markdown=args.markdown)


def _run(args):
    root = project_runtime.local_path(checked_path(args.project))
    if not root.is_dir():
        raise Invalid("unsafe_path")
    lock = target(root, args.file)
    data = read(lock)
    if data is None and args.action == "import":
        raise Invalid("missing_ledger")
    remote = {} if data is None else parse(data, root)
    override = os.environ.get("MEMWEAVE_PROJECT_HOME") or os.environ.get("MEMWEAVE_CODEX_HOME")
    if override:
        checked_path(override)
    path = checked_path(project_runtime.project_database(root, args.mode))
    scope = Scope(**project_runtime.project_scope(root, agent_id="sync"))
    exists = path.is_file()
    local = {}
    if exists:
        with snapshot(path) as db:
            local = heads(db, scope, root)
    groups = compare(local, remote)
    summary = dict(action=args.action, exists=exists, lock_exists=data is not None,
                   excluded=sum(h.item is None for h in local.values()))
    if args.action == "diff":
        return 0, dict(summary, counts={k: len(v) for k, v in groups.items()}, slots=groups)
    summary["apply"] = args.apply
    if args.action == "export":
        summary.update(_export(args, root, lock, data, local, remote, exists))
        return 0, summary
    from .sync_write import write

    project_modes.environment(args.mode, args.preset, {})
    batch, guards = plan(local, remote, args.strategy)
    summary.update(batch, counts={k: len(v) for k, v in batch.items()}, written=0, strategy=args.strategy)
    if (args.strategy == "fail" and batch["conflicts"]) or (args.strategy == "prefer-git" and batch["blocked"]):
        return 1, dict(summary, status="conflict")
    if not args.apply:
        return 0, dict(summary, status="preview")
    if batch["changes"]:
        if read(lock) != data:
            raise Invalid("file_changed")
        summary["written"] = write(root, path, scope, args.mode, args.preset, remote, args.strategy, guards)
    return 0, dict(summary, status="imported" if summary["written"] else "unchanged")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid("invalid_arguments")


_FORMATS = ("text", "json", "markdown", "sarif")


def _check(parser, argv):
    # Keep argument errors machine-readable without echoing any offending value.
    from . import sync_check

    fmt = "text"
    for index, token in enumerate(argv):
        value = argv[index + 1] if token == "--format" and index + 1 < len(argv) else token.removeprefix("--format=")
        if token.partition("=")[0] == "--format" and value in _FORMATS:
            fmt = value
    if "--json" in argv:
        fmt = "json"
    context = {}
    try:
        args = parser.parse_args(argv)
        explicit = bool(args.changed_file) or args.changed_files_file is not None
        context = dict(mode="changed_files" if explicit else "pr_diff" if args.base is not None else "workspace",
                       fail_on=args.fail_on, checked=args.check_markdown)
        if ((args.as_json and args.format not in (None, "json"))
                or (args.head is not None and (explicit or args.base is None))):
            raise Invalid("invalid_arguments")
        code, report = sync_check.check_project(
            args.project, file=args.file, base=args.base, head="HEAD" if args.head is None else args.head,
            changed_files=args.changed_file, changed_files_file=args.changed_files_file, fail_on=args.fail_on,
            check_markdown=args.check_markdown, allow_missing=args.allow_missing,
        )
    except Invalid as exc:
        code, report = 2, sync_check.error_report(exc.category, **context)
        report["lock_exists"] = getattr(exc, "lock_exists", False)
    except Exception:
        code, report = 2, sync_check.error_report("invalid_or_unavailable", **context)
    print(sync_check.output(report, fmt))
    return code


def main(argv):
    parser = _Parser(prog="memweave sync", allow_abbrev=False, description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (("export", "Preview a deterministic Git ledger"), ("diff", "Compare without writing"),
                              ("import", "Preview changes to local decisions")):
        cmd = commands.add_parser(action, allow_abbrev=False, help=help_text)
        cmd.add_argument("--project", default=".")
        cmd.add_argument("--mode", choices=("local", "openai"), default="local")
        cmd.add_argument("--file", default=LOCK, help="Project-relative JSON ledger")
        cmd.add_argument("--json", action="store_true", dest="as_json")
        if action != "diff":
            cmd.add_argument("--apply", action="store_true", help="Apply the previewed changes")
        if action == "export":
            cmd.add_argument("--markdown", action="store_true", help="Also generate a read-only " + VIEW)
        if action == "import":
            cmd.add_argument("--preset", choices=("", *project_modes.PRESETS), default="")
            cmd.add_argument("--strategy", choices=("fail", "keep-local", "prefer-git"), default="fail")
    check = commands.add_parser("check", allow_abbrev=False, help="Verify the Git ledger without a database")
    check.add_argument("--project", default=".", help="Local repository root")
    check.add_argument("--file", default=LOCK, help="Project-relative JSON ledger")
    check.add_argument("--base", help="Compare the PR head to its merge base with this ref")
    check.add_argument("--head", help="Target commit for --base (default HEAD)")
    check.add_argument("--changed-file", action="append", default=[], help="Changed relative path, repeatable")
    check.add_argument("--changed-files-file", help="Project-relative path list, one per line, or - for stdin")
    check.add_argument("--fail-on", choices=("none", "stale", "unknown"), default="stale")
    check.add_argument("--check-markdown", action="store_true", help="Check the generated " + VIEW)
    check.add_argument("--allow-missing", action="store_true", help="Allow an absent ledger")
    check.add_argument("--format", choices=_FORMATS, help="Report format (default text)")
    check.add_argument("--json", action="store_true", dest="as_json", help="Shortcut for --format json")
    if not argv:
        parser.print_help()
        return 0
    if argv[0] == "check":
        return _check(parser, argv)
    try:
        code, result = _run(parser.parse_args(argv))
    except Invalid as exc:
        code, result = 2, dict(error=exc.category, slot_key=exc.slot)
    except Exception:
        code, result = 2, dict(error="invalid_or_unavailable", slot_key="[redacted-slot]")
    if "--json" in argv:
        print(json.dumps(result, ensure_ascii=True))
    elif code == 2:
        print(result["error"], json.dumps(result["slot_key"]))
    else:
        print("sync", result["action"], result.get("status", ""), "excluded", result["excluded"])
        for name, count in result["counts"].items():
            slots = result.get("slots", result)[name]
            print(name, count, *[json.dumps(k) for k in slots])
        if result.get("markdown"):
            print("Read-only view", VIEW)
    return code
