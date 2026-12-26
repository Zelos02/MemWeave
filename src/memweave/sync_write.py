"""One atomic decision batch for both repositories, embedded or authenticated loopback."""
import asyncio
import json
from uuid import uuid4

from . import project_modes, project_runtime
from .cli_hook import _decode
from .schemas import ConsolidationDecision, EventDetails, MemoryDraft, MemoryWriteResult, Scope
from .storage.provenance import task_key
from .studio_readonly import checked_path
from .sync_ledger import LIMIT, Invalid, encode, event_id, heads, parse, plan

ROUTE = "/api/v1/sync/decisions"
STRATEGIES = ("fail", "keep-local", "prefer-git")


def _first_tombstone(repo, db, scope, change):
    # DELETE on a missing target is deliberately a NOOP for ordinary writes.
    # A freshly cloned ledger needs a real v1 tombstone, without a fictitious v0.
    stamp = repo._observer_stamp()
    key = task_key(scope)
    mid = str(uuid4())
    repo._insert_memory(db, scope, key, change, None, "explicit_tool", mid, 1, stamp, deleting=True)
    audit = repo._audit(db, change, key, "DELETE", mid, None, "Imported withdrawal", stamp, "explicit_tool", 1.0)
    return MemoryWriteResult(memory=None, audit=audit)


def _append(repo, db, scope, item, head, count):
    slot = item["slot_key"]
    version = head.version if head else 0
    state = repo._write_state(db, task_key(scope), "decision", slot, None)
    if (state.expected_version != version or (head and state.latest["memory_id"] != head.memory_id)
            or bool(state.active) != bool(head and head.item["state"] == "active")):
        raise Invalid("stale_version", slot)
    details = EventDetails(source_type="human_confirmed", external_event_id=event_id(scope, item, version),
                           code_anchors=item.get("code_anchors"), event_time=item["recorded_at"])
    if repo._replay_event(db, scope, details):
        raise Invalid("event_collision", slot)
    deleting = item["state"] == "retracted"
    draft = MemoryDraft(memory_type="decision", visibility="task", slot_key=slot, expected_version=version,
                        content="Decision withdrawn." if deleting else item["content"])
    turn = repo._insert_turn(db, scope, "user", draft.content, count(draft.content), repo._observer_stamp())
    change = draft.bind(turn)
    repo._validate_write(change)
    if deleting and head is None:
        result = _first_tombstone(repo, db, scope, change)
    else:
        decision = None
        if deleting:
            decision = ConsolidationDecision(action="DELETE", expected_version=version, memory_type="decision",
                                             visibility="task", slot_key=slot, target_memory_id=head.memory_id,
                                             confidence=1, reason="Confirmed Git withdrawal")
        result = repo._persist_change(db, scope, change, "explicit_tool", decision)
    expected = "DELETE" if deleting else "UPDATE" if state.active else "ADD"
    if result.audit.action != expected:
        raise Invalid("stale_version", slot)
    repo._record_event(db, scope, details, turn, result)
    return turn, result


def commit(repo, scope, remote, strategy, guards, count):
    """Replan under the same authority lock as other writers, before inserting any turns."""
    if strategy not in STRATEGIES or scope.agent_id != "sync" or guards.keys() != remote.keys():
        raise Invalid()
    with repo._connection(write=True) as db:
        repo._lock_observer(db, scope)
        current = heads(db, scope, parameter=repo._parameter)
        batch, actual = plan(current, remote, strategy)
        if (batch["conflicts"] and strategy == "fail") or (batch["blocked"] and strategy == "prefer-git"):
            raise Invalid("conflict")
        same = set(batch["unchanged"])
        if any(actual[k] != guards[k] and k not in same for k in remote):
            raise Invalid("stale_version")
        return [_append(repo, db, scope, remote[k], current.get(k), count) for k in batch["changes"]]


async def _apply(app, scope, remote, strategy, guards):
    memory = app.state.memory
    written = await asyncio.to_thread(commit, memory.repo, scope, remote, strategy, guards,
                                      app.state.mcp.memory_tools.count)
    for turn, result in written:
        await memory._index_write(scope, result, turn.content, source=turn)
    return len(written)


async def receive(request):
    """APIAccess has authenticated the request. Bind identity to the server's own configuration."""
    config = request.app.state.config
    profile = project_modes.offline_profile(config)
    principal = getattr(request.state, "auth_principal", None)
    if (not config.api_key or not profile or not request.client or request.client.host != "127.0.0.1"
            or principal is None or principal.id != "legacy_api_key" or not principal.allows_role("admin")):
        raise Invalid("invalid_service")
    data = bytearray()
    async for chunk in request.stream():
        if len(chunk) + len(data) > LIMIT * 4:
            raise Invalid("size_limit")
        data.extend(chunk)
    msg = _decode(data.decode("utf8"))
    if msg.keys() != {"project_id", "profile", "ledger", "strategy", "guards"} or msg["profile"] != profile:
        raise Invalid()
    scope = Scope(**dict(config.default_scope_values, session_id="sync", agent_id="sync"))
    if (scope.project_id != msg["project_id"] or scope.tenant_id != project_runtime.TENANT_ID
            or scope.task_id != project_runtime.TASK_ID or scope.user_id != project_runtime.USER_ID
            or config.allowed_tenants and scope.tenant_id not in config.allowed_tenants):
        raise Invalid()
    remote = parse(msg["ledger"].encode("utf8"))
    return {"written": await _apply(request.app, scope, remote, msg["strategy"], msg["guards"])}


async def _embedded(config, scope, remote, strategy, guards):
    from .api.app import create_app

    app = create_app(config, start_worker=False)
    async with app.router.lifespan_context(app):
        return await _apply(app, scope, remote, strategy, guards)


def write(root, path, scope, mode, preset, remote, strategy, guards):
    for suffix in ("", "-wal", "-shm", "-journal"):
        checked_path(str(path) + suffix)
    descriptor = checked_path(path.parent.parent / "server.json")
    service = project_runtime.discover_running_service(root, None)
    offline = mode == "local" and preset in project_modes.OFFLINE
    config = project_modes.settings({
        **project_modes.environment("local", preset if offline else ""),
        "MEMWEAVE_SQLITE_PATH": str(path),
        "MEMWEAVE_ALLOWED_TENANTS": scope.tenant_id,
    })
    if service:
        if not offline or not project_modes.compatible(service, config):
            raise Invalid("incompatible_service")
        from . import MemWeaveClient

        message = dict(project_id=scope.project_id, profile=project_modes.offline_profile(config),
                       ledger=encode(remote).decode(), strategy=strategy, guards=guards)
        with MemWeaveClient(service.base_url, api_key=service.api_key, trust_env=False) as client:
            reply = client._json("POST", ROUTE, content=json.dumps(message, ensure_ascii=False).encode("utf8"))
            return reply["written"]
    if descriptor.exists():
        raise Invalid("unverified_service")
    path.parent.mkdir(parents=True, exist_ok=True)
    with project_runtime.runtime_mutex(checked_path(path.parent)):
        if checked_path(descriptor).exists():
            raise Invalid("unverified_service")
        for suffix in ("", "-wal", "-shm", "-journal"):
            checked_path(str(path) + suffix)
        return asyncio.run(_embedded(config, scope, remote, strategy, guards))
