"""Verify portable project decisions using only the ledger and local repository evidence."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import quote

from . import project_runtime
from .core.anchor_verify import verify_anchors
from .git_probe import git_probe
from .schemas import RepoState
from .studio_readonly import checked_path
from .sync_files import LOCK, VIEW, markdown, read, target
from .sync_ledger import Invalid, LIMIT, parse, relative

_OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_UNSAFE_CONFIG = (b"filter.", b"include.", b"includeif.", b"core.worktree", b"extensions.worktreeconfig")
_DIFF = ("--no-ext-diff", "--no-textconv", "--name-only", "--no-renames", "--ignore-submodules=all", "-z")
_COUNTS = ("total_entries", "active", "retracted", "anchored", "unanchored", "ok", "stale", "unknown", "changed_files")
_GUIDE = ("Review with memweave studio --project . --allow-write",
          "Refresh the ledger with memweave sync export --apply")


def _ref(value):
    # Never accept option syntax, ranges, reflogs, revision traversal or object selectors.
    if (not isinstance(value, str) or not value or len(value.encode("utf8")) > 256
            or value.startswith(("-", "/")) or value.endswith(("/", ".")) or ".." in value
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in value.split("/"))
            or any(not (ch.isalnum() or ch in "/._+-#") for ch in value)):
        raise Invalid("invalid_ref")
    return value


def _read(root, name, *, view=False, limit=LIMIT):
    try:
        return read(target(root, name, view=view), limit)
    except Invalid:
        raise
    except (ValueError, RuntimeError, OSError):
        raise Invalid("unsafe_path") from None


def _explicit(root, names, filename):
    paths = set()
    size = count = 0

    def add(name):
        nonlocal count
        count += 1
        if count > 4096:
            raise Invalid("size_limit")
        paths.add(relative(name))

    for name in names:
        if not isinstance(name, str):
            raise Invalid("unsafe_path")
        size += len(name.encode("utf8"))
        if size > LIMIT:
            raise Invalid("size_limit")
        add(name)
    if filename is not None:
        if filename == "-":
            data = getattr(sys.stdin, "buffer", sys.stdin).read(LIMIT - size + 1)
            if isinstance(data, str):
                data = data.encode("utf8")
        else:
            data = _read(root, filename, view=True, limit=LIMIT - size)
        if data is None:
            raise Invalid("missing_change_list")
        if len(data) + size > LIMIT:
            raise Invalid("size_limit")
        if data:
            for line in data.decode("utf8").replace("\r\n", "\n").removesuffix("\n").split("\n"):
                add(line)
    return sorted(paths)


class _Git:
    """Do not discover a parent checkout or execute repository-specified helpers."""

    def __init__(self, root):
        self.root = root
        self.deadline = time.monotonic() + 20
        try:
            meta = checked_path(root / ".git")
            if not meta.is_dir():
                raise Invalid("git_unavailable")
            for name in ("commondir", "gitdir", "config.worktree", "objects/info/alternates",
                         "objects/info/http-alternates", "info/grafts"):
                if checked_path(meta / name).exists():
                    raise Invalid("git_unavailable")
            for name in ("HEAD", "index", "objects", "refs", "packed-refs", "shallow"):
                checked_path(meta / name)
            # Reject includes before even running discovery. Also check Git's parsed key names.
            config = read(meta / "config")
            if config is None or re.search(rb"(?im)^\s*\[\s*(?:include(?:if)?|filter)\b", config):
                raise Invalid("git_unavailable")
            search = os.environ.get("PATH", "")
            executable = shutil.which("git.exe" if os.name == "nt" else "git", path=search)
            if not executable or Path(executable).resolve().is_relative_to(root):
                raise Invalid("git_unavailable")
            self.executable = str(Path(executable).resolve())
            if os.name == "nt" and any((directory / name).exists() for directory in (Path.cwd(), root)
                                       for name in ("git.exe", "git.com", "git.bat", "git.cmd")):
                raise Invalid("git_unavailable")
            self.env = {k: v for k, v in os.environ.items()
                        if k.upper() in {"SYSTEMROOT", "PATH", "WINDIR", "TMP", "TEMP"}}
            self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                            GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_CEILING_DIRECTORIES=str(root.parent),
                            GIT_OPTIONAL_LOCKS="0", GIT_LITERAL_PATHSPECS="1")
            keys = self.run("config", "--local", "--no-includes", "--name-only", "--list")
            if any(key.startswith(_UNSAFE_CONFIG) for key in keys.lower().splitlines()):
                raise Invalid("git_unavailable")
            top = self.run("rev-parse", "--show-toplevel").decode("utf8").splitlines()
            if len(top) != 1 or Path(top[0]).resolve(strict=True) != root:
                raise Invalid("git_unavailable")
        except (OSError, ValueError, RuntimeError):
            raise Invalid("git_unavailable") from None

    def run(self, *args, optional=False):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Invalid("git_unavailable")
        try:
            result = subprocess.run(
                [self.executable, "--no-pager", "--no-replace-objects", "-c", "core.fsmonitor=false",
                 "-c", "core.hooksPath=" + os.devnull, *args],
                cwd=self.root, env=self.env, timeout=left, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            raise Invalid("git_unavailable") from None
        if result.returncode:
            if optional and result.returncode in (1, 128):
                return b""
            raise Invalid("git_unavailable")
        if len(result.stdout) > 8 * LIMIT:
            raise Invalid("git_unavailable")
        return result.stdout

    def resolve(self, name, *, optional=False):
        raw = self.run("rev-parse", "--verify", "--end-of-options", _ref(name) + "^{commit}", optional=optional)
        if not raw and optional:
            return None
        lines = raw.decode("ascii").splitlines()
        if len(lines) != 1 or not _OID.fullmatch(lines[0]):
            raise Invalid("git_unavailable")
        return lines[0]

    def range_state(self, base, head, paths):
        first, last = self.resolve(base), self.resolve(head)
        changed = set()
        for raw in self.run("diff", *_DIFF, first + "..." + last, "--").split(b"\0"):
            if not raw:
                continue
            try:
                changed.add(relative(raw.decode("utf8")))
            except (Invalid, UnicodeDecodeError):
                # An unrepresentable Git filename cannot be a validated ledger anchor.
                continue
        present = set()
        # Keep pathspecs below the Windows command-line bound, even for Unicode paths.
        for start in range(0, len(paths), 24):
            group = paths[start:start + 24]
            output = self.run("ls-tree", "-z", last, "--", *group)
            for row in output.split(b"\0"):
                if row:
                    mode, _, name = row.partition(b"\t")
                    if mode.startswith((b"100644 blob ", b"100755 blob ")):
                        present.add(name.decode("utf8"))
        missing = {path: None for path in paths if path not in present}
        # Retain the full count without feeding unrelated paths into RepoState's bounded fields.
        state = RepoState(current_commit=last, changed_paths=sorted(changed.intersection(paths)), file_hashes=missing)
        return state, len(changed)


def _flatten(item):
    groups = item["code_anchors"]
    for anchor in ([groups] if isinstance(groups, dict) else groups):
        for path in anchor["paths"] or [None]:
            yield dict(rel_path=path, commit_sha=anchor.get("commit_sha"), snippet_hash=anchor.get("snippet_hash"))


def _disk_missing(root, paths):
    return {name: None for name in paths if not checked_path(root / name).is_file()}


def _workspace(root, git, anchors, paths):
    missing = _disk_missing(root, paths)
    if git is None:
        return {None: RepoState(file_hashes=missing)}, 0
    head = git.resolve("HEAD")
    commits = {a["commit_sha"] for a in anchors if a["commit_sha"]}
    if len(commits) > 64 or len(paths) > 512 or sum(map(len, paths)) > 12000:
        raise Invalid("size_limit")
    probe = git_probe(root, anchors, check_index=True)
    if probe.get("current_commit") != head:
        raise Invalid("git_unavailable")
    missing.update(probe.get("file_hashes", {}))
    # The probe's union of historical changes is not evidence against a path-only decision.
    if commits and paths and "working_changes" not in probe:
        current = git_probe(root, [{"rel_path": p} for p in paths], check_index=True)
        if current.get("current_commit") != head or "changed_paths" not in current:
            raise Invalid("git_unavailable")
        dirty = current["changed_paths"]
    else:
        dirty = probe.get("working_changes", probe.get("changed_paths", []))
    states = {None: RepoState(current_commit=head, changed_paths=dirty, file_hashes=missing)}
    changed = set(dirty)
    for oid in sorted(commits):
        known = probe.get("changes_by_commit", {}).get(oid)
        if known is None and not paths and git.resolve(oid, optional=True) == oid:
            known = []
        if known is None:
            # A missing shallow base establishes neither movement nor a clean comparison.
            states[oid] = RepoState(working_changes=dirty, file_hashes=missing)
        else:
            states[oid] = RepoState(current_commit=head, changed_paths=known, file_hashes=missing)
            changed.update(known)
    if git.resolve("HEAD") != head:
        raise Invalid("git_unavailable")
    return states, len(changed)


def _finding(item, anchors, states):
    reasons = set()
    complete = True
    for anchor in anchors:
        state = states.get(anchor["commit_sha"], states[None])
        result = verify_anchors([anchor], state)
        reasons.update(result["reasons"])
        complete &= result["verification"] == "OK"
    verification = "NEEDS_REVERIFY" if reasons else "OK" if complete else "UNKNOWN"
    return dict(slot_key=item["slot_key"], verification=verification, reasons=sorted(reasons),
                paths=sorted({a["rel_path"] for a in anchors if a["rel_path"]}),
                recorded_at=item["recorded_at"], decision_digest=item["decision_digest"])


def _report(mode, fail_on, checked):
    return dict(status="ok", mode=mode, lock_exists=False, markdown_checked=checked,
                markdown_drift=False, fail_on=fail_on, counts=dict.fromkeys(_COUNTS, 0), findings=[])


def check_project(project, *, file=LOCK, base=None, head="HEAD", changed_files=(), changed_files_file=None,
                  fail_on="stale", check_markdown=False, allow_missing=False):
    """Return (exit code, public report). Invalid inputs raise a category-only Invalid."""
    explicit = bool(changed_files) or changed_files_file is not None
    if (fail_on not in ("stale", "unknown", "none") or (explicit and base is not None)
            or (base is None and head != "HEAD") or isinstance(changed_files, (str, bytes))):
        raise Invalid("invalid_arguments")
    if base is not None:
        _ref(base)
        _ref(head)
    try:
        root = project_runtime.local_path(checked_path(project))
        if not root.is_dir() or not isinstance(file, str) or not file.lower().endswith(".json"):
            raise Invalid("unsafe_path")
    except (OSError, ValueError, RuntimeError):
        raise Invalid("unsafe_path") from None
    data = _read(root, file)
    if data is None and not allow_missing:
        raise Invalid("missing_ledger")
    mode = "changed_files" if explicit else "pr_diff" if base is not None else "workspace"
    report = _report(mode, fail_on, check_markdown)
    report["lock_exists"] = data is not None
    try:
        return _assess(root, data, report, base, head, changed_files, changed_files_file)
    except Invalid as error:
        error.lock_exists = report["lock_exists"]
        raise


def _assess(root, data, report, base, head, changed_files, changed_files_file):
    try:
        entries = parse(data, root) if data is not None else {}
    except Invalid:
        raise
    except (ValueError, TypeError, RuntimeError, OverflowError, OSError):
        raise Invalid("invalid_ledger") from None
    active = {k: list(_flatten(item)) for k, item in entries.items() if item["state"] == "active"}
    flat = [anchor for group in active.values() for anchor in group]
    paths = sorted({a["rel_path"] for a in flat if a["rel_path"]})
    if len(paths) > 4096:
        raise Invalid("size_limit")
    if report["mode"] == "changed_files":
        changed = _explicit(root, changed_files, changed_files_file)
        states = {None: RepoState(changed_paths=changed, file_hashes=_disk_missing(root, paths))}
        changed_count = len(changed)
    elif base is not None:
        state, changed_count = _Git(root).range_state(base, head, paths)
        states = {None: state}
    else:
        repo = _Git(root) if os.path.lexists(root / ".git") else None
        states, changed_count = _workspace(root, repo, flat, paths) if flat else ({}, 0)
    if data is None:
        return 0, dict(report, status="missing_allowed")
    if report["markdown_checked"]:
        report["markdown_drift"] = _read(root, VIEW, view=True, limit=2 * LIMIT) != markdown(entries)
    counts = report["counts"]
    counts.update(total_entries=len(entries), active=len(active), retracted=len(entries) - len(active),
                  changed_files=changed_count)
    for slot, anchors in sorted(active.items()):
        if not anchors:
            counts["unanchored"] += 1
            continue
        counts["anchored"] += 1
        finding = _finding(entries[slot], anchors, states)
        report["findings"].append(finding)
        counts[{"OK": "ok", "UNKNOWN": "unknown", "NEEDS_REVERIFY": "stale"}[finding["verification"]]] += 1
    report["status"] = ("stale" if counts["stale"] else "drift" if report["markdown_drift"]
                        else "unknown" if counts["unknown"] else "ok")
    fail_on = report["fail_on"]
    block = counts["stale"] or report["markdown_drift"] or (fail_on == "unknown" and counts["unknown"])
    return int(fail_on != "none" and bool(block)), report


def render_json(report):
    return json.dumps(report, sort_keys=True, ensure_ascii=True, allow_nan=False)


def render_text(report):
    if report["status"] == "error":
        return "sync check error " + report["error"]
    lines = ["sync check " + report["status"] + " (" + report["mode"] + ")",
             " ".join(f"{k}={v}" for k, v in report["counts"].items())]
    if report["markdown_drift"]:
        lines.append("markdown_drift " + VIEW)
    for finding in report["findings"]:
        if finding["verification"] != "OK":
            lines.append(" ".join((finding["verification"], render_json(finding["slot_key"]),
                                   render_json(finding["reasons"]))))
    return "\n".join([*lines, *_GUIDE])


def _cell(text):
    # Character references are parsed as text, never as table, link or raw HTML syntax.
    safe = "".join(ch if ch.isalnum() or ch in " ./_-" else f"&#{ord(ch)};" for ch in text)
    return re.sub(r"(?i)\b(www)\.", r"\1&#46;", safe)


def render_markdown(report):
    lines = ["## MemWeave sync check", "", "**" + report["status"] + "**", ""]
    if report["status"] == "error":
        lines.append(_cell(report["error"]))
    lines.extend(["| Metric | Count |", "|---|---:|"])
    lines.extend(f"| {name} | {count} |" for name, count in report["counts"].items())
    if report["markdown_drift"]:
        lines.extend(["", "markdown_drift " + VIEW])
    lines.extend(["", "| Slot | Status | Reasons | Anchored Paths |", "|---|---|---|---|"])
    for row in report["findings"]:
        if row["verification"] != "OK":
            cells = [row["slot_key"], row["verification"], ", ".join(row["reasons"]), ", ".join(row["paths"])]
            lines.append("| " + " | ".join(map(_cell, cells)) + " |")
    return "\n".join([*lines, "", *_GUIDE])


_RULES = {
    "needs-reverify": "Review a decision affected by a change",
    "file-missing": "An anchored file is missing",
    "unknown-anchor": "Insufficient evidence to verify the decision",
    "markdown-drift": "The generated decisions view is missing or out of date",
    "invalid-ledger": "The decision check could not run safely",
}


def render_sarif(report, *, version):
    rules = [dict(id="memweave/" + key, shortDescription=dict(text=text)) for key, text in _RULES.items()]
    results = []

    def emit(key, path, slot=""):
        location = dict(artifactLocation=dict(uri=quote(path, safe="/")), region=dict(startLine=1))
        literal = slot.replace("{", "{{").replace("}", "}}")
        message = _RULES[key] + (" (" + literal + ")" if slot else "")
        results.append(dict(ruleId="memweave/" + key, level="warning" if key == "unknown-anchor" else "error",
                            message=dict(text=message), locations=[dict(physicalLocation=location)]))

    for row in report["findings"]:
        if row["verification"] == "UNKNOWN":
            for path in row["paths"] or [LOCK]:
                emit("unknown-anchor", path, row["slot_key"])
        elif row["verification"] == "NEEDS_REVERIFY":
            affected = {}
            for reason in row["reasons"]:
                kind, _, path = reason.partition(":")
                if kind == "file_missing":
                    affected[path] = "file-missing"
                else:
                    affected.setdefault(path or LOCK, "needs-reverify")
            for path, key in sorted(affected.items()):
                emit(key, path, row["slot_key"])
    if report["markdown_drift"]:
        emit("markdown-drift", VIEW)
    if report["status"] == "error":
        emit("invalid-ledger", LOCK)
        results[-1]["message"]["text"] += " (" + report["error"] + ")"
    driver = dict(name="MemWeave", version=version, rules=rules)
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [dict(tool=dict(driver=driver), results=results)]}


def output(report, fmt):
    if fmt == "sarif":
        from . import __version__

        return render_json(render_sarif(report, version=__version__))
    return {"json": render_json, "markdown": render_markdown, "text": render_text}[fmt](report)


def error_report(category, *, mode="workspace", fail_on="stale", checked=False):
    return dict(_report(mode, fail_on, checked), status="error", error=category)
