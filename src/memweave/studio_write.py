"""An authenticated, project-bound decision writer. Imported only for opt-in writes."""
import asyncio
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import unicodedata

from . import project_modes, project_runtime
from .cli_hook import _decode
from .core.anchor_verify import verify_anchors
from .git_probe import git_probe
from .schemas import ConsolidationDecision, EventDetails, MemoryDraft, RepoState, Scope
from .storage.provenance import task_key
from .studio_readonly import _FIELDS, _id, checked_path, snapshot
from .sync_files import read
from .sync_ledger import Invalid, _withdrawal, relative

ROUTE = "/api/v1/studio/decision"
ACTIONS = ("reverify", "update", "retract")
MAX_BODY = 64 * 1024
_REASONS = {"reverify": "Studio human reverify", "update": "Studio human update", "retract": "Studio human withdrawal"}


class Rejected(Exception):
    def __init__(self, error, status=409, *, version=None):
        super().__init__(error)
        self.status = status
        self.data = {"error": error, "reasons": [error]}
        if version is not None:
            self.data["current_version"] = version


def project_path(root):
    override = os.environ.get("MEMWEAVE_PROJECT_HOME") or os.environ.get("MEMWEAVE_CODEX_HOME")
    if override:
        checked_path(override)
    if not checked_path(root).is_dir():
        raise ValueError
    return checked_path(project_runtime.project_database(root))


def project(root):
    return Scope(**project_runtime.project_scope(root, agent_id="studio"))


def scope_id(scope):
    return _id([getattr(scope, k) for k in _FIELDS])


def _text(value, length, *, required=True):
    if (not isinstance(value, str) or len(value) > length or (required and not value.strip())
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value)):
        raise Rejected("invalid_input", 400)
    return value.strip()


def validate(scope, action, data):
    if not isinstance(data, dict) or not isinstance(action, str) or action not in ACTIONS:
        raise Rejected("invalid_input", 400)
    if data.get("scope") != scope_id(scope):
        raise Rejected("wrong_scope", 403)
    fields = {"slot_key", "memory_id", "expected_version", "scope", "reason"}
    if action == "update":
        fields.update(("content", "paths"))
        _text(data.get("content"), 2000)
        paths = data.get("paths", [])
        if not isinstance(paths, list) or len(paths) > 64:
            raise Rejected("invalid_input", 400)
        for name in paths:
            if _text(name, 512) != name:
                raise Rejected("invalid_input", 400)
    if (data.keys() - fields or type(data.get("expected_version")) is not int
            or not 1 <= data["expected_version"] < 2**53):
        raise Rejected("invalid_input", 400)
    for key in ("slot_key", "memory_id"):
        if _text(data.get(key), 128) != data[key]:
            raise Rejected("invalid_input", 400)
    _text(data.get("reason", ""), 400, required=False)


def _bind(root, paths, commit_only):
    """Rebind *all* paths or none. Never assert a snippet that we did not measure."""
    if root is None:
        raise Rejected("verification_disabled")
    try:
        checked_path(root / ".git")
        names = sorted({relative(name) for name in paths})
        if len(names) + int(commit_only) > 64 or sum(map(len, names)) > 12000:
            raise Rejected("invalid_anchor")
        checked = [checked_path(root / name) for name in names]
        if any(p == root or not p.is_relative_to(root) or p.is_dir() for p in checked):
            raise Rejected("invalid_anchor")
        if any(not p.is_file() for p in checked):
            raise Rejected("file_missing")
        rows = [{"rel_path": name} for name in names]
        status = git_probe(root, rows, check_index=True)
        head = status.get("current_commit")
        if not head or (names and "changed_paths" not in status):
            raise Rejected("git_unavailable")
        if any(checked_path(p).is_file() is False for p in checked) or status.get("file_hashes"):
            raise Rejected("file_missing")
        if status.get("changed_paths") or status.get("working_changes"):
            raise Rejected("working_changes")
        if commit_only:
            rows.append({"rel_path": None})
        rebound = [dict(row, commit_sha=head) for row in rows]
        if verify_anchors(rebound, RepoState(**status))["verification"] != "OK":
            raise Rejected("unverified_anchor")
        result = [{"commit_sha": head, "paths": names}] if names else []
        if commit_only:
            result.append({"commit_sha": head})
        return result
    except (ValueError, OSError, RuntimeError, TypeError, AttributeError):
        raise Rejected("invalid_anchor") from None


def _prepare(query, scope, action, command, root):
    key = task_key(scope)
    row = query("""SELECT m.*,t.turn_id AS bound_turn,p.source_type
        FROM memories m LEFT JOIN turns t ON t.turn_id=m.source_turn_id AND t.turn_seq=m.source_turn_seq
          AND t.tenant_id=m.scope_tenant_id AND t.user_id=m.scope_user_id
          AND t.project_id=m.scope_project_id AND t.task_id=m.scope_task_id
        LEFT JOIN turn_provenance p ON p.turn_id=t.turn_id AND p.scope_key=m.scope_key
        WHERE m.scope_key=? AND m.memory_type='decision' AND m.slot_key=?
        ORDER BY m.version DESC LIMIT 1""", (key, command["slot_key"])).fetchone()
    if (row is None or row["visibility"] != "task" or not row["bound_turn"]
            or any(row["scope_" + k] != getattr(scope, k) for k in _FIELDS)):
        raise Rejected("slot_unavailable")
    if (row["status"] != "active" or row["valid_to"] is not None or row["superseded_by"] is not None
            or row["is_tombstone"] or row["memory_id"] != command["memory_id"]
            or row["version"] != command["expected_version"]):
        raise Rejected("stale_version", version=row["version"])
    if action == "retract" and row["source_type"] != "human_confirmed":
        raise Rejected("confirmation_required")
    if action == "reverify":
        if root is None:
            raise Rejected("verification_disabled")
        anchors = query("""SELECT rel_path,commit_sha FROM memory_code_anchors
                         WHERE scope_key=? AND memory_id=? LIMIT 65""", (key, row["memory_id"])).fetchall()
        if not anchors or len(anchors) > 64 or any(not a["rel_path"] and not a["commit_sha"] for a in anchors):
            raise Rejected("invalid_anchor")
        paths = [a["rel_path"] for a in anchors if a["rel_path"] is not None]
        return row, _bind(root, paths, len(paths) < len(anchors))
    return row, _bind(root, command["paths"], False) if command.get("paths") else []


def commit(repo, scope, action, command, root, count):
    """Run identical guard, source, provenance, version and audit steps for SQLite and PG."""
    validate(scope, action, command)
    if (scope.agent_id != "studio" or scope.session_id != "studio"
            or (scope.tenant_id, scope.user_id, scope.task_id) != (
                project_runtime.TENANT_ID, project_runtime.USER_ID, project_runtime.TASK_ID)
            or (root is not None and scope.project_id != project_runtime.project_id(root))):
        raise Rejected("wrong_scope", 403)
    deleting = action == "retract"
    with repo._connection(write=True) as db:
        repo._lock_observer(db, scope)

        def query(sql, values):
            return repo._event_sql(db, sql, values)

        old, anchors = _prepare(query, scope, action, command, root)
        version = old["version"]
        slot = old["slot_key"]
        state = repo._write_state(db, task_key(scope), "decision", slot, old["memory_id"])
        if not state.active or state.expected_version != version or state.active["memory_id"] != old["memory_id"]:
            raise Rejected("stale_version", version=state.expected_version)
        text = "Decision withdrawn." if deleting else old["content"]
        if action == "update":
            text = command["content"].strip()
        fields = {"value": repo._observer_memory(old).value} if action == "reverify" else {}
        draft = MemoryDraft(content=text, visibility="task", memory_type="decision", slot_key=slot,
                            expected_version=version, **fields)
        reason = _REASONS[action]
        if note := command.get("reason", "").strip():
            reason += " · " + note
        decision = ConsolidationDecision(action="DELETE" if deleting else "UPDATE", expected_version=version,
                                         visibility="task", memory_type="decision", slot_key=slot,
                                         target_memory_id=old["memory_id"], confidence=1, reason=reason)
        details = EventDetails(source_type="human_confirmed", code_anchors=anchors)
        turn = repo._insert_turn(db, scope, "user", text, count(text), repo._observer_stamp())
        change = draft.bind(turn)
        repo._validate_write(change)
        result = repo._persist_change(db, scope, change, "explicit_tool", decision)
        if result.audit.action != decision.action or result.audit.old_memory_id != old["memory_id"]:
            raise Rejected("stale_version", version=version)
        repo._record_event(db, scope, details, turn, result)
        latest = repo._write_state(db, task_key(scope), "decision", slot, None).latest
        if latest["version"] != version + 1 or latest["memory_id"] != result.audit.target_memory_id:
            raise Rejected("stale_version", version=version)
        if deleting:
            tomb = query("""SELECT m.*,p.source_type FROM memories m JOIN turn_provenance p
                          ON m.source_turn_id=p.turn_id AND m.scope_key=p.scope_key WHERE m.memory_id=?""",
                         (latest["memory_id"],)).fetchone()
            try:
                if not tomb or not _withdrawal(query, tomb, scope):
                    raise Rejected("invalid_withdrawal")
            except Invalid:
                raise Rejected("invalid_withdrawal") from None
        if anchors:
            paths = [name for a in anchors for name in a.get("paths", [])]
            if _bind(root, paths, any(not a.get("paths") for a in anchors)) != anchors:
                raise Rejected("working_changes")
    return turn, result


async def _apply(app, scope, action, command, root):
    memory = app.state.memory
    turn, result = await asyncio.to_thread(commit, memory.repo, scope, action, command, root,
                                           app.state.mcp.memory_tools.count)
    await memory._index_write(scope, result, turn.content, source=turn)
    return dict(action=result.audit.action, version=command["expected_version"] + 1,
                memory_id=result.audit.target_memory_id)


async def receive(request):
    """APIAccess already checked the bearer header. Never accept a client-supplied local path."""
    config = request.app.state.config
    profile = project_modes.offline_profile(config)
    if (not profile or not config.api_key or not request.client or request.client.host != "127.0.0.1"
            or request.scope["query_string"] or request.headers.getlist("content-type") != ["application/json"]):
        raise Rejected("unverified_service", 403)
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > MAX_BODY * 2:
            raise Rejected("size_limit", 413)
        raw.extend(part)
    msg = _decode(raw.decode("utf8"))
    if (msg.keys() != {"profile", "project_id", "action", "command", "verify"}
            or msg["profile"] != profile or type(msg["verify"]) is not bool):
        raise Rejected("incompatible_service")
    root = checked_path(Path.cwd())
    scope = project(root)
    defaults = config.default_scope_values
    if (scope.project_id != msg["project_id"] or any(defaults.get(k) != getattr(scope, k) for k in _FIELDS)
            or config.allowed_tenants and scope.tenant_id not in config.allowed_tenants
            or checked_path(config.sqlite_path) != project_path(root)):
        raise Rejected("wrong_scope", 403)
    _paths(root, checked_path(config.sqlite_path))
    return await _apply(request.app, scope, msg["action"], msg["command"], root if msg["verify"] else None)


async def _embedded(config, scope, action, command, root):
    from .api.app import create_app

    app = create_app(config, start_worker=False)
    async with app.router.lifespan_context(app):
        return await _apply(app, scope, action, command, root)


@contextmanager
def _exclusive(directory):
    """Match the launcher's runtime_mutex on the local storage directory, without a lock file."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        key = hashlib.sha256(os.fsencode(os.path.normcase(directory.resolve()))).hexdigest()
        handle = kernel.CreateMutexW(None, False, "Local\\MemWeave-" + key)
        if not handle:
            raise Rejected("service_busy", 503)
        try:
            if kernel.WaitForSingleObject(handle, 1500) not in (0, 128):
                raise Rejected("service_busy", 503)
            try:
                yield
            finally:
                kernel.ReleaseMutex(handle)
        finally:
            kernel.CloseHandle(handle)
    else:
        import fcntl

        fd = os.open(directory, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)


def _paths(root, path):
    if path != project_path(root) or not path.is_file():
        raise Rejected("wrong_scope", 403)
    for suffix in ("-wal", "-shm", "-journal"):
        if checked_path(str(path) + suffix).is_dir():
            raise Rejected("invalid_database")
    return checked_path(path.parent.parent / "server.json")


def _forward(service, config, scope, action, command, verify):
    from .client import MemWeaveAPIError, MemWeaveClient

    msg = dict(profile=project_modes.offline_profile(config), project_id=scope.project_id,
               action=action, command=command, verify=verify)
    try:
        with MemWeaveClient(service.base_url, api_key=service.api_key, trust_env=False, timeout=25) as client:
            reply = client._json("POST", ROUTE, json=msg)
    except MemWeaveAPIError as exc:
        if exc.status_code == 409 and isinstance(exc.body, dict):
            error = exc.body.get("error")
            if error in ("stale_version", "git_unavailable", "working_changes", "file_missing",
                         "invalid_anchor", "confirmation_required", "slot_unavailable", "invalid_withdrawal"):
                version = exc.body.get("current_version")
                raise Rejected(error, version=version if type(version) is int else None) from None
        raise Rejected("unverified_service", 503) from None
    if (reply.get("action") != ("DELETE" if action == "retract" else "UPDATE")
            or reply.get("version") != command["expected_version"] + 1
            or not isinstance(reply.get("memory_id"), str)):
        raise Rejected("unverified_service", 503)
    from uuid import UUID
    return dict(action=reply["action"], version=reply["version"], memory_id=str(UUID(reply["memory_id"])))


def write(root, path, verify, action, command):
    scope = project(root)
    validate(scope, action, command)
    bound = root if verify else None
    descriptor = _paths(root, path)
    original = path.stat()
    with snapshot(path) as db:
        _prepare(db.execute, scope, action, command, bound)
        hybrid = db.execute("SELECT 1 FROM sqlite_schema WHERE name='mw_vec_memory'").fetchone() is not None

    try:
        raw = read(descriptor, 8192)
        if raw is not None:
            data = _decode(raw.decode("utf8"))
            if (data.get("project_id") != scope.project_id or data.get("mode") != "local"
                    or type(data.get("hybrid", False)) is not bool):
                raise ValueError
        service = project_runtime.discover_running_service(root, None)
        if (service is None) != (raw is None) or read(descriptor, 8192) != raw:
            raise ValueError
    except (OSError, ValueError, TypeError, RuntimeError):
        raise Rejected("unverified_service", 503) from None
    if service:
        preset = "local-hybrid" if service.hybrid else "local-fast" if service.retrieval else ""
    else:
        preset = "local-hybrid" if hybrid else os.environ.get("MEMWEAVE_LOCAL_PRESET", "")
    if preset not in project_modes.OFFLINE:
        raise Rejected("incompatible_service")
    config = project_modes.settings({**project_modes.environment("local", preset),
        "MEMWEAVE_SQLITE_PATH": str(path), "MEMWEAVE_ALLOWED_TENANTS": scope.tenant_id})
    if service:
        if (service.project_id != scope.project_id or (hybrid and not service.hybrid)
                or not project_modes.compatible(service, config)
                or read(_paths(root, path), 8192) != raw or not os.path.samestat(original, path.stat())):
            raise Rejected("incompatible_service")
        return _forward(service, config, scope, action, command, verify)
    with _exclusive(path.parent):
        if read(_paths(root, path), 8192) is not None or not os.path.samestat(original, path.stat()):
            raise Rejected("unverified_service", 503)
        return asyncio.run(_embedded(config, scope, action, command, bound))
