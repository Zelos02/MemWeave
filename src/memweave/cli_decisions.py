"""Read a scoped snapshot without starting the app or initializing a database."""
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path

from .core.anchor_verify import verify_anchors
from .git_probe import git_probe
from .project_runtime import local_path, project_database, project_scope
from .schemas import RepoState, Scope
from .storage.provenance import task_key


@contextmanager
def readonly(path: Path):
    path = local_path(path)
    if not path.is_file() or path.name.lower().startswith(".env"):
        raise ValueError("Missing database")
    wal, shm = (Path(str(path) + suffix) for suffix in ("-wal", "-shm"))
    live = wal.is_file()
    if live and (not shm.is_file() or wal.is_symlink() or shm.is_symlink()):
        raise ValueError("Incomplete WAL snapshot")
    uri = path.as_uri() + "?mode=ro" + ("" if live else "&immutable=1")
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        yield db
        if not live and wal.is_file():
            raise ValueError("Snapshot changed while reading")


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def project_state(root, path, scope):
    """Only send path metadata for previously authorized anchors to project MCP."""
    try:
        if not (local_path(root) / ".git").exists():
            return {}
        with readonly(path) as db:
            if "memory_code_anchors" not in _tables(db):
                return {}
            rows = db.execute("""SELECT DISTINCT a.rel_path,a.commit_sha FROM memory_code_anchors a
                JOIN memories m ON m.memory_id=a.memory_id AND m.scope_key=a.scope_key
                WHERE a.scope_key=? AND m.status='active' AND NOT m.is_tombstone LIMIT 513""",
                (task_key(Scope.model_validate(scope)),)).fetchall()
        return git_probe(root, [dict(r) for r in rows]) if 0 < len(rows) <= 512 else {}
    except (ValueError, TypeError, OSError, RuntimeError, sqlite3.Error):
        return {}


_SENSITIVE = re.compile(
    r"(?i)[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]|://|@|(?:^|\s)(?:/|\\|[a-z]:)|"
    r"(?:bearer|password|passwd|secret|token|api[_-]?key|private[_-]?key|sk-|gh[pousr]_|AKIA)|"
    r"[\w-]+\.(?:com|org|net|cn|local|internal|invalid|io|dev|corp|lan)\b|[a-z0-9+/=_-]{48,}"
)


def _safe(value):
    if isinstance(value, str) and (_SENSITIVE.search(value) or len(value) > 512):
        return "[redacted]"
    return value


def decisions(path, root=None, *, slot=None, verify=False):
    params = []
    where = ["m.status='active'", "m.memory_type='decision'", "NOT m.is_tombstone"]
    if root:
        where.append("m.scope_key=?")
        params.append(task_key(Scope.model_validate(project_scope(root))))
    if slot is not None:
        where.append("m.slot_key=?")
        params.append(slot)
    with readonly(path) as db:
        tables = _tables(db)
        source = "NULL AS source_type,NULL AS recorded_by_agent,NULL AS event_time"
        joins = ""
        if "turn_provenance" in tables:
            source = "p.source_type,p.recorded_by_agent,p.event_time"
            joins += " LEFT JOIN turn_provenance p ON p.turn_id=m.source_turn_id AND p.scope_key=m.scope_key"
        anchor = "NULL AS rel_path,NULL AS commit_sha"
        if "memory_code_anchors" in tables:
            anchor = "a.rel_path,a.commit_sha"
            joins += " LEFT JOIN memory_code_anchors a ON a.memory_id=m.memory_id AND a.scope_key=m.scope_key"
        rows = db.execute(f"""SELECT m.memory_id,m.slot_key,m.version,m.valid_from,{source},{anchor}
            FROM memories m {joins} WHERE {' AND '.join(where)}
            ORDER BY m.slot_key,m.memory_id,rel_path,commit_sha""", params).fetchall()
    items, groups = {}, defaultdict(list)
    for row in rows:
        mid = row["memory_id"]
        if mid not in items:
            item = {key: _safe(row[key]) for key in ("slot_key", "version", "valid_from", "recorded_by_agent", "event_time")}
            items[mid] = dict(item, source_type=_safe(row["source_type"]) or "unknown", paths=[], commit_sha=[])
        if row["rel_path"] or row["commit_sha"]:
            groups[mid].append(dict(rel_path=row["rel_path"], commit_sha=row["commit_sha"]))
        for key, out in (("rel_path", "paths"), ("commit_sha", "commit_sha")):
            value = row[key]
            if value and value not in items[mid][out]:
                items[mid][out].append(value if key == "commit_sha" and re.fullmatch(
                    r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value) else _safe(value))
    if verify:
        state = RepoState(**git_probe(root, [a for group in groups.values() for a in group]))
        for mid, item in items.items():
            item.update(verify_anchors(groups[mid], state))
            item["reasons"] = [_safe(r) for r in item["reasons"]]
    return list(items.values())


def run(args):
    try:
        root = None if args.db_path else local_path(args.project or ".")
        if args.verify and not root:
            raise ValueError("Verification requires a project")
        path = local_path(args.db_path) if args.db_path else project_database(root)
        result = decisions(path, root, slot=args.slot, verify=args.verify)
    except (OSError, RuntimeError, ValueError, TypeError, sqlite3.Error):
        error = "Cannot read decisions. Check the local database and use --project for --verify."
        print(json.dumps({"error": error}) if args.as_json else error)
        return 2
    if args.as_json:
        print(json.dumps({"decisions": result}, ensure_ascii=True))
    elif not result:
        print("No active decisions.")
    else:
        for row in result:
            print(f"{row['slot_key'] or '(unslotted)'} v{row['version']}  {row['source_type']} "
                  f"({row['recorded_by_agent'] or 'unknown'})  {row['event_time'] or row['valid_from']}  "
                  + " ".join([*row["paths"], *row["commit_sha"], row.get("verification", ""), *row.get("reasons", [])]))
    return 0
