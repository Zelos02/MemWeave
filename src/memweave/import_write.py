"""Guard a whole local import transaction, including the authenticated daemon path."""
import asyncio
from dataclasses import dataclass
import http.client
import json

from . import project_modes, project_runtime, sync_ledger
from .cli_hook import _decode
from .import_parse import MAX_ITEMS, TYPES, canonical, key
from .schemas import EventDetails, MemoryDraft, Scope
from .storage.provenance import task_key
from .studio_readonly import checked_path
from .sync_files import read
from .sync_ledger import LIMIT, Invalid, _anchors, _digest

ROUTE = "/api/v1/import/memories"
STRATEGIES = ("fail", "skip", "overwrite")
SCOPE_FIELDS = ("tenant_id", "user_id", "project_id", "task_id")
WIRE_LIMIT = 4 * LIMIT


def visibility_for(memory_type):
    return "user" if memory_type == "preference" else "task"


def scope_key_for(scope, memory_type):
    if memory_type == "preference":
        return json.dumps([scope.tenant_id, scope.user_id], ensure_ascii=False, separators=(",", ":"))
    return task_key(scope)


def import_event_id(scope, item, expected_version):
    return "import-" + _digest([task_key(scope), *key(item), item["entry_digest"], expected_version])


@dataclass(frozen=True)
class Head:
    version: int
    memory_id: str
    active: bool
    content_digest: str | None

    def guard(self):
        return [self.version, self.memory_id, self.content_digest]


class Slots(dict):
    def __init__(self, scope, block_version=0):
        super().__init__()
        self.scope = scope
        self.block_version = block_version


def existing_slots(db, scope, root=None, parameter="?"):
    def query(sql, *params):
        return db.execute(sql.replace("?", parameter), params)

    task = task_key(scope)
    block = query("SELECT version FROM core_blocks WHERE scope_key=? AND block_type='task_state'",
                  task).fetchone()
    result = Slots(scope, block["version"] if block else 0)
    for kind in TYPES:
        rows = query("""SELECT m.slot_key,m.version,m.memory_id,m.content,m.status,m.is_tombstone,
                               m.valid_to,m.superseded_by
                        FROM memories m WHERE m.scope_key=? AND m.memory_type=? AND m.visibility=?
                        AND m.slot_key IS NOT NULL AND NOT EXISTS (
                            SELECT 1 FROM memories n WHERE n.scope_key=m.scope_key
                            AND n.memory_type=m.memory_type AND n.slot_key=m.slot_key AND n.version>m.version)
                        ORDER BY m.slot_key""", scope_key_for(scope, kind), kind, visibility_for(kind))
        for row in rows:
            identity = kind, row["slot_key"]
            if identity in result:
                raise Invalid("ambiguous_head")
            active = (row["status"] == "active" and not row["is_tombstone"]
                      and row["valid_to"] is None and row["superseded_by"] is None)
            digest = None
            if active:
                anchors = [dict(paths=[] if a["rel_path"] is None else [a["rel_path"]],
                                commit_sha=a["commit_sha"], snippet_hash=a["snippet_hash"])
                           for a in query("""SELECT rel_path,commit_sha,snippet_hash FROM memory_code_anchors
                                            WHERE scope_key=? AND memory_id=? LIMIT 65""", task, row["memory_id"])]
                digest = _digest(dict(content=row["content"], code_anchors=_anchors(anchors, identity[1], root)))
            result[identity] = Head(row["version"], row["memory_id"], active, digest)
    return result


def existing_events(db, scope, parameter="?"):
    sql = "SELECT external_event_id FROM turn_provenance WHERE scope_key=? AND external_event_id IS NOT NULL"
    return {r["external_event_id"] for r in db.execute(sql.replace("?", parameter), (task_key(scope),))}


def plan(local, items, strategy, *, existing_events=()):
    if strategy not in STRATEGIES:
        raise Invalid("invalid_strategy")
    groups = {k: [] for k in ("changes", "to_add", "to_update", "unchanged", "conflicts", "skipped")}
    guards = {}
    for item in items:
        identity = key(item)
        kind, slot = identity
        name = kind + ":" + slot
        if name in guards:
            raise Invalid("duplicate_slot")
        head = local.get(identity)
        guards[name] = head.guard() if head else None
        version = head.version if head else 0
        if kind == "task_state":
            # Multiple slots share one optimistic version in the task's core block.
            version = guards["task_block"] = getattr(local, "block_version", 0)
        if not head:
            groups["to_add"].append(identity)
        elif head.active and (head.content_digest == item["content_digest"] or (
                existing_events and import_event_id(local.scope, item, version) in existing_events)):
            groups["unchanged"].append(identity)
            continue
        else:
            groups["conflicts"].append(identity)
            if strategy == "skip":
                groups["skipped"].append(identity)
            if strategy != "overwrite":
                continue
            groups["to_update"].append(identity)
        groups["changes"].append(identity)
    return groups, guards


def check_export(db, scope, items, changes, root=None, parameter="?"):
    """Check the complete projected export, not just individual decision lengths."""
    changed = set(changes)
    updates = {x["slot_key"]: sync_ledger.entry(x["slot_key"], x["content"], x["code_anchors"],
                                               x["recorded_at"], root=root)
               for x in items if x["memory_type"] == "decision" and key(x) in changed}
    if updates:
        current = sync_ledger.heads(db, scope, root, parameter) if db is not None else {}
        sync_ledger.encode({k: h.item for k, h in current.items() if h.item} | updates)


def _validate(items, root=None):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise Invalid("invalid_batch")
    result = []
    for item in items:
        if not isinstance(item, dict):
            raise Invalid("invalid_entry")
        raw = {k: v for k, v in item.items() if k not in ("entry_digest", "content_digest")}
        normalized = canonical(raw, root)
        if normalized != item:
            raise Invalid("invalid_entry")
        result.append(normalized)
    if len(set(map(key, result))) != len(items):
        raise Invalid("duplicate_slot")
    return result


def _append(repo, db, scope, item, head, count):
    kind, slot = key(item)
    state = repo._write_state(db, scope_key_for(scope, kind), kind, slot, None)
    if ((state.latest["memory_id"] if state.latest else None) != (head.memory_id if head else None)
            or bool(state.active) != bool(head and head.active)):
        raise Invalid("stale_version")
    version = state.expected_version
    event = import_event_id(scope, item, version)
    # Event provenance is task-scoped even when the memory and its audit are user-scoped.
    sql = "SELECT 1 FROM turn_provenance WHERE scope_key=? AND external_event_id=?"
    if db.execute(sql.replace("?", repo._parameter), (task_key(scope), event)).fetchone():
        raise Invalid("event_collision")
    details = EventDetails(source_type="human_confirmed", external_event_id=event,
                           code_anchors=item["code_anchors"], event_time=item["recorded_at"])
    draft = MemoryDraft(memory_type=kind, visibility=visibility_for(kind), slot_key=slot,
                        expected_version=version, content=item["content"])
    turn = repo._insert_turn(db, scope, "user", draft.content, count(draft.content), repo._observer_stamp())
    change = draft.bind(turn)
    repo._validate_write(change)
    result = repo._persist_change(db, scope, change, "explicit_tool")
    if result.audit.action != ("UPDATE" if state.active else "ADD"):
        raise Invalid("stale_version")
    repo._record_event(db, scope, details, turn, result)
    return turn, result


def commit(repo, scope, items, strategy, guards, count):
    if scope.agent_id != "import" or strategy not in STRATEGIES or not isinstance(guards, dict):
        raise Invalid("invalid_batch")
    with repo._connection(write=True) as db:
        repo._lock_observer(db, scope)
        verified = _validate(items)
        local = existing_slots(db, scope, parameter=repo._parameter)
        events = existing_events(db, scope, repo._parameter)
        batch, current = plan(local, verified, strategy, existing_events=events)
        # Canonical JSON also distinguishes boolean and integer guard values.
        if _digest(guards) != _digest(current):
            raise Invalid("stale_version")
        if batch["conflicts"] and strategy == "fail":
            raise Invalid("conflict")
        check_export(db, scope, verified, batch["changes"], parameter=repo._parameter)
        records = {key(x): x for x in verified}
        return [_append(repo, db, scope, records[k], local.get(k), count) for k in batch["changes"]]


async def _apply(app, scope, items, strategy, guards):
    memory = app.state.memory
    writes = await asyncio.to_thread(commit, memory.repo, scope, items, strategy, guards,
                                     app.state.mcp.memory_tools.count)
    try:
        for turn, result in writes:
            await memory._index_write(scope, result, turn.content, source=turn)
    except Exception:
        raise Invalid("index_sync_failed") from None
    return len(writes)


class TenantDenied(Invalid):
    pass


def _identity(scope):
    return {k: getattr(scope, k) for k in SCOPE_FIELDS}


async def receive(request):
    """Verify the daemon identity independently of every client-supplied field."""
    config = request.app.state.config
    profile = project_modes.offline_profile(config)
    principal = request.state.auth_principal
    if (not request.client or request.client.host != "127.0.0.1" or not profile
            or not config.api_key or not principal or principal.id != "legacy_api_key"
            or not principal.allows_role("admin")):
        raise Invalid("invalid_service")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > WIRE_LIMIT:
            raise Invalid("size_limit")
        data.extend(chunk)
    msg = _decode(data.decode("utf8"))
    scope = Scope(**dict(config.default_scope_values, session_id="import", agent_id="import"))
    if (msg.get("tenant_id") != scope.tenant_id or scope.tenant_id != project_runtime.TENANT_ID
            or not principal.allows_tenant(scope.tenant_id)
            or config.allowed_tenants and scope.tenant_id not in config.allowed_tenants):
        raise TenantDenied("tenant_denied")
    if (msg.keys() != {*SCOPE_FIELDS, "profile", "items", "strategy", "guards"}
            or any(msg[k] != v for k, v in _identity(scope).items())
            or scope.user_id != project_runtime.USER_ID or scope.task_id != project_runtime.TASK_ID
            or msg["profile"] != profile or msg["strategy"] not in STRATEGIES):
        raise Invalid("invalid_service")
    items = _validate(msg["items"])
    return {"written": await _apply(request.app, scope, items, msg["strategy"], msg["guards"])}


async def _embedded(config, scope, items, strategy, guards):
    from .api.app import create_app

    app = create_app(config, start_worker=False)
    async with app.router.lifespan_context(app):
        return await _apply(app, scope, items, strategy, guards)


def _descriptor(path):
    try:
        raw = read(path, 8192)
        if raw is not None:
            _decode(raw.decode("utf8"))
        return raw
    except (ValueError, OSError, RuntimeError):
        raise Invalid("unverified_service") from None


def _post(service, body):
    # No proxies, DNS names, redirects, retry or propagation of a peer's error text.
    conn = http.client.HTTPConnection("127.0.0.1", service.port, timeout=90)
    try:
        conn.request("POST", ROUTE, body=body, headers={"Authorization": "Bearer " + service.api_key,
                                                       "Content-Type": "application/json"})
        with conn.getresponse() as response:
            reply = _decode(response.read(1024).decode("utf8"))
            if response.status == 409 and reply.get("error") in ("stale_version", "index_sync_failed"):
                raise Invalid(reply["error"])
            if response.status != 200 or reply.keys() != {"written"} or type(reply["written"]) is not int:
                raise Invalid("service_unavailable")
            return reply["written"]
    finally:
        conn.close()


def write(root, path, scope, mode, preset, items, strategy, guards, *, source_snapshots):
    source_snapshots.verify(root)
    if (scope != Scope(**project_runtime.project_scope(root, agent_id="import"))
            or path != project_runtime.project_database(root, mode)):
        raise Invalid("invalid_scope")
    items = _validate(items, root)
    for suffix in ("", "-wal", "-shm", "-journal"):
        checked_path(str(path) + suffix)
    descriptor = path.parent.parent / "server.json"
    before = _descriptor(descriptor)
    service = project_runtime.discover_running_service(root, None)
    if (before is None) != (service is None) or before != _descriptor(descriptor):
        raise Invalid("unverified_service")
    offline = mode == "local" and preset in project_modes.OFFLINE
    config = project_modes.settings({
        **project_modes.environment("local", preset if offline else ""),
        "MEMWEAVE_SQLITE_PATH": str(path),
        "MEMWEAVE_ALLOWED_TENANTS": scope.tenant_id,
    })
    if service:
        if not offline or not project_modes.compatible(service, config):
            raise Invalid("incompatible_service")
        payload = dict(_identity(scope), profile=project_modes.offline_profile(config),
                       items=items, strategy=strategy, guards=guards)
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf8")
        if len(body) > WIRE_LIMIT:
            raise Invalid("size_limit")
        if _descriptor(descriptor) != before:
            raise Invalid("unverified_service")
        source_snapshots.verify(root)
        return _post(service, body)
    path.parent.mkdir(parents=True, exist_ok=True)
    with project_runtime.runtime_mutex(checked_path(path.parent)):
        if _descriptor(descriptor) is not None:
            raise Invalid("unverified_service")
        for suffix in ("", "-wal", "-shm", "-journal"):
            checked_path(str(path) + suffix)
        source_snapshots.verify(root)
        return asyncio.run(_embedded(config, scope, items, strategy, guards))
