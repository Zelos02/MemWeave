"""Private project directory and physically read-only workspace views."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import unicodedata
from urllib.parse import unquote

from . import backup_ops, project_runtime
from .cli_hook import _decode, _sensitive
from .git_probe import git_probe
from .studio_readonly import Reader, snapshot
from .sync_files import read

PROJECT_ID = re.compile(r"project-[a-f0-9]{16}")
MODES = ("local", "openai")
MAX_PROJECTS = 64
_MAX_REGISTRY = 1024 * 1024
_DEVICE = re.compile(r"(?i)(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(?:\..*)?")
_FIELDS = {"project_id", "root", "mode", "alias", "registered_at", "updated_at"}
_THREAD_LOCK = threading.RLock()


@contextmanager
def _workspace_mutex(directory, *, timeout=5.0):
    """Align POSIX non-blocking flock with Windows WaitForSingleObject under brief contention."""
    deadline = time.monotonic() + timeout
    with _THREAD_LOCK:
        while True:
            try:
                with project_runtime.runtime_mutex(directory):
                    yield
                    return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)


class WorkspaceError(ValueError):
    """Messages in this class are safe to display without arguments."""


def _require(value, message="Invalid project or unsafe workspace path"):
    if not value:
        raise WorkspaceError(message)


def _spelling(value):
    raw = os.fspath(value)
    _require(isinstance(raw, str) and 0 < len(raw) <= 4096)
    _require(not raw.startswith(("\\", "//")) and not (os.name == "nt" and raw.startswith("/")))
    drive, tail = os.path.splitdrive(raw)
    _require((not drive or os.path.isabs(raw)) and ":" not in tail)
    _require(not any(unicodedata.category(x) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for x in raw))
    for part in re.split(r"[/\\]", tail):
        if part in {"", "."}:
            continue
        _require(not part.endswith((".", " ")) and not part.casefold().startswith(".env")
                 and not _DEVICE.fullmatch(part) and not any(c in part for c in '<>"|?*'))
    return raw


def _directory(value):
    raw = _spelling(value)
    path = backup_ops.local(_spelling(Path(raw).expanduser().absolute()), directory=True)
    _require(path.resolve() == path)
    return path


def workspace_home():
    override = os.environ.get("MEMWEAVE_WORKSPACE_HOME")
    if override:
        return _directory(override)
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return _directory(_directory(base) / "MemWeave")


def _private(text):
    normalized = unicodedata.normalize("NFKC", unquote(text))
    if (_sensitive(" ".join(normalized.splitlines())) or "\\" in normalized
            or re.search(r"(?<![A-Za-z0-9_.-])/|[\u202a-\u202e\u2066-\u2069]", normalized)):
        return True
    for name in (os.environ.get("USER"), os.environ.get("USERNAME"), Path.home().name):
        if name and re.search(r"(?<!\w)" + re.escape(unicodedata.normalize("NFKC", name)) + r"(?!\w)",
                              normalized, re.I):
            return True
    return False


def public_text(value):
    if isinstance(value, str) and _private(value):
        return "[redacted]"
    return value


def _alias(value, fallback):
    if not isinstance(value, str):
        raise WorkspaceError("Invalid project alias")
    name = unicodedata.normalize("NFKC", value).strip()
    if (not re.fullmatch(r"[\w][\w .()+-]{0,63}", name) or _private(name)
            or PROJECT_ID.fullmatch(name) or _DEVICE.fullmatch(name)):
        return fallback
    return name


@dataclass(frozen=True)
class Project:
    project_id: str
    alias: str
    root: Path | None
    mode: str
    registered_at: str | None = None
    updated_at: str | None = None

    @property
    def registered(self):
        return self.registered_at is not None

    def public(self):
        return dict(project_id=self.project_id, alias=_alias(self.alias, self.project_id),
                    registered=self.registered, mode=self.mode)


def project_entry(root, *, alias=None, mode="local"):
    path = _directory(root)
    _require(path.is_dir() and mode in MODES)
    key = project_runtime.project_id(path)
    name = _alias(path.name if alias is None else alias, key)
    _require(alias is None or name != key, "Use a short, non-private project name")
    return Project(key, name, path, mode)


def _validate(entry):
    _require(isinstance(entry, Project) and PROJECT_ID.fullmatch(entry.project_id) and entry.mode in MODES)
    if entry.root is not None:
        # Check the stored identity lexically. Resolve and check the real tree only
        # inside the per-project boundary so a moved root cannot break its peers.
        path = entry.root
        _require(path.is_absolute() and _spelling(path))
        key = "project-" + hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()[:16]
        _require(entry.project_id == key)
    else:
        _require(not entry.registered and entry.alias == entry.project_id)
    return entry


def _registry(home):
    return backup_ops.local(home / "projects.json")


def _load(home):
    try:
        raw = read(_registry(home), _MAX_REGISTRY)
        if raw is None:
            return {}
        data = _decode(raw.decode("utf8"))
        rows = data.get("projects")
        _require(data.keys() == {"schema_version", "projects"} and type(data["schema_version"]) is int
                 and data["schema_version"] == 1 and isinstance(rows, list) and len(rows) <= MAX_PROJECTS)
        entries = {}
        previous = ""
        for row in rows:
            _require(isinstance(row, dict) and row.keys() == _FIELDS and all(type(x) is str for x in row.values()))
            path = Path(_spelling(row["root"]))
            _require(str(path) == row["root"] and row["project_id"] > previous)
            alias = row["alias"]
            _require(0 < len(alias) <= 64 and alias.strip() == alias and
                     re.fullmatch(r"[\w][\w .()+-]{0,63}", alias))
            start, end = (datetime.fromisoformat(row[k]) for k in ("registered_at", "updated_at"))
            _require(start.tzinfo and end.tzinfo and start <= end)
            entry = _validate(Project(**{**row, "root": path}))
            previous = entry.project_id
            entries[previous] = entry
        return entries
    except (ValueError, TypeError, RuntimeError, OSError, OverflowError, RecursionError):
        raise WorkspaceError("Cannot read projects.json. Check its schema and local permissions") from None


def _outside(home, roots):
    _require(not any(home.is_relative_to(root) for root in roots),
             "Keep the workspace registry outside project directories")
    for directory in (home, *home.parents):
        try:
            (directory / ".git").lstat()
        except FileNotFoundError:
            continue
        raise WorkspaceError("Keep the workspace registry outside Git working trees")


def _save(home, entries):
    _require(len(entries) <= MAX_PROJECTS, "Workspace project limit exceeded")
    _outside(home, (entry.root for entry in entries.values()))
    rows = [dict(vars(entries[k]), root=str(entries[k].root)) for k in sorted(entries)]
    data = (json.dumps(dict(schema_version=1, projects=rows), ensure_ascii=False, indent=2,
                       allow_nan=False) + "\n").encode("utf8")
    _require(len(data) <= _MAX_REGISTRY, "Workspace registry is too large")
    target = _registry(home)
    staged = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=home, prefix=".projects-", delete=False) as stream:
            staged = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _require(_directory(home) == home and _registry(home) == target)
        _require(backup_ops.local(staged) == staged)
        os.chmod(staged, 0o600)
        os.replace(staged, target)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def register_project(root, *, alias=None, mode="local"):
    entry = project_entry(root, alias=alias, mode=mode)
    home = workspace_home()
    _outside(home, [entry.root])
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _workspace_mutex(_directory(home)):
        entries = _load(home)
        old = entries.get(entry.project_id)
        now = datetime.now(UTC).isoformat()
        if old:
            _require(old.root == entry.root)
        entry = replace(entry, alias=old.alias if old and alias is None else entry.alias,
                        registered_at=old.registered_at if old else now, updated_at=now)
        _save(home, {**entries, entry.project_id: entry})
        return entry


def try_register_project(root, *, mode="local"):
    try:
        register_project(root, mode=mode)
        return True
    except Exception:
        return False


def unregister_project(identifier):
    home = workspace_home()
    _require(home.is_dir(), "No registered projects")
    name = os.fspath(identifier)
    with _workspace_mutex(home):
        entries = _load(home)
        matches = [k for k, item in entries.items() if item.alias == name]
        if name in entries:
            key = name
        elif matches:
            _require(len(matches) == 1, "Ambiguous project name. Use a project ID")
            key = matches[0]
        else:
            key = project_runtime.project_id(_directory(name))
        _require(key in entries, "Project is not registered")
        removed = entries.pop(key)
        _outside(home, [removed.root])
        _save(home, entries)
        return removed


def discover_projects(*, include_unregistered=True, mode="local"):
    _require(mode in MODES)
    home = workspace_home()
    if not home.exists():
        return []
    with _workspace_mutex(home):
        entries = _load(home)
    if include_unregistered:
        for candidate in home.glob("project-*"):
            key = candidate.name
            if key in entries or not PROJECT_ID.fullmatch(key):
                continue
            try:
                path = backup_ops.local(candidate / mode / "memweave.sqlite3")
                if path.is_file():
                    entries[key] = Project(key, key, None, mode)
            except (ValueError, OSError, RuntimeError):
                continue
    return [entries[k] for k in sorted(entries)]


def freeze(entries):
    unique = {}
    for item in entries:
        entry = _validate(item)
        _require(entry.project_id not in unique or unique[entry.project_id] == entry,
                 "Conflicting project registrations")
        unique[entry.project_id] = entry
        _require(len(unique) <= MAX_PROJECTS, "Select up to 64 projects with --projects")
    _require(unique, "No projects found. Use memweave projects add DIR")
    return tuple(unique[k] for k in sorted(unique))


def database(entry, home):
    _validate(entry)
    return backup_ops.local(_directory(home) / entry.project_id / entry.mode / "memweave.sqlite3")


def project_root(entry):
    if entry.root is None:
        return None
    root = _directory(entry.root)
    _require(root.is_dir() and project_runtime.project_id(root) == entry.project_id)
    return root


def git_available(root, verify):
    if not verify or not root:
        return False
    try:
        metadata = _directory(root / ".git")
        if not metadata.is_dir():
            return False
        for key in ("HEAD", "config", "index", "objects/info/alternates", "commondir"):
            path = backup_ops.local(metadata / key)
            if key in ("objects/info/alternates", "commondir") and path.exists():
                return False
        return bool(git_probe(root, check_index=True).get("current_commit"))
    except (OSError, RuntimeError, ValueError):
        return False


@contextmanager
def view(entry, home, params, verify=False):
    path = database(entry, home)
    root = project_root(entry)
    enabled = git_available(root, verify)
    with snapshot(path) as db:
        # Independent per-database VM budget. A malformed or oversized query
        # cannot consume an unlimited number of steps in the global scan.
        remaining = 2000

        def exhausted():
            nonlocal remaining
            remaining -= 1
            return remaining < 0

        db.set_progress_handler(exhausted, 10000)
        yield Reader(db, params, root, enabled)


def inspect_project(entry, *, verify=True, home=None):
    data = dict(**entry.public(), status="unreadable", db_exists=False, db_bytes=0,
                active_decisions=0, stale_decisions=0, turns_count=0, last_activity_at=None,
                sync_lock_present=False, sync_drift=None, verify_available=False)
    try:
        home = workspace_home() if home is None else home
        path = database(entry, home)
        if path.is_file():
            data.update(db_exists=True, db_bytes=path.stat().st_size)
        if entry.root and not _directory(entry.root).is_dir():
            return dict(data, status="missing_dir")
        if not data["db_exists"]:
            return dict(data, status="missing_db")
        with view(entry, home, {}, verify) as reader:
            counts = reader.overview()["counts"]
            where, args = reader._turns()
            stamp = reader.db.execute(
                f"SELECT max(studio_time(t.created_at)) FROM turns t WHERE {where}", args).fetchone()[0]
            sync = reader.sync_diff(entry.root) if entry.root else {}
            drift = (sum(n for k, n in sync["counts"].items() if k != "in_sync")
                     if sync.get("available") else None)
            ready = dict(data, status="ready", turns_count=counts["turns"], last_activity_at=stamp,
                         active_decisions=counts["active_decisions"], stale_decisions=counts["NEEDS_REVERIFY"],
                         verify_available=bool(reader.root), sync_lock_present=bool(sync.get("present")),
                         sync_drift=drift)
        return ready
    except Exception:
        return data


def workspace_status(*, entries=None, verify=True, include_unregistered=True, mode="local", home=None):
    if entries is None:
        entries = discover_projects(include_unregistered=include_unregistered, mode=mode)
    projects = [inspect_project(entry, verify=verify, home=home) for entry in entries]
    return dict(projects=projects, project_count=len(projects),
                healthy_count=sum(p["status"] == "ready" for p in projects),
                active_decisions=sum(p["active_decisions"] for p in projects),
                stale_decisions=sum(p["stale_decisions"] for p in projects),
                drift_projects=sum(bool(p["sync_drift"]) for p in projects))
