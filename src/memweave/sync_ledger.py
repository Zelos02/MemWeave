"""Portable ADRs. Only validated projections cross the boundary of the local ledger."""
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
import re
import unicodedata

from .cli_hook import _decode, _sensitive
from .schemas import CodeAnchor, relative_code_path
from .storage.provenance import task_key
from .studio_readonly import checked_path

LIMIT = 1024 * 1024
STATES = ("in_sync", "only_in_local", "only_in_git", "diverged", "retracted_in_git", "retracted_in_local")
_PRIVATE = re.compile(
    r"(?i)(?:\bproject-[0-9a-f]{16}\b|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
    r"\b[0-9a-f]{32,}\b|(?:^|[^a-z0-9])(?:glpat-|npm_|gh[pousr]_|sk_|eyJ[a-z0-9_-]+\.|AIza)|"
    r"\b(?:localhost|[\w-]+\.(?:internal|corp|lan|local|intranet|private|home|localdomain|cluster|svc))\b|"
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b|(?:^|[^\w])(?:f[cd][0-9a-f]{2}:|fe80:|::1\b)|"
    r"(?:[a-z]:|~|\.\.)[/\\]|//|\\|(?:^|[^\w.])/(?!/)|\$\{?[\w]+|%[\w]+%|%(?:2e|2f|5c|3a)|"
    r"(?:password|passwd|secret|token|api[ _-]?key|credential|authorization|access[ _-]?key)"
    r"['\"]?\s*(?:[:=]|\s+\S)|(?:^|[^\w])(?:user(?:name)?|login|project_id|turn_id|memory_id)\s*[:=])"
)
_DEVICE = re.compile(r"(?i)^(?:con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)(?:\.|$)")


class Invalid(ValueError):
    def __init__(self, category="invalid_ledger", slot="[redacted-slot]"):
        self.category = category
        self.slot = slot
        super().__init__(category)


def _text(raw, limit=512, slot="[redacted-slot]"):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > limit:
        raise Invalid("invalid_length", slot)
    value = unicodedata.normalize("NFKC", raw)
    if (any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in raw)
            or _sensitive(value) or _PRIVATE.search(value)):
        raise Invalid("private_content", slot)
    for key in ("USERNAME", "USER"):
        name = os.environ.get(key)
        if name and re.search(r"(?<!\w)" + re.escape(unicodedata.normalize("NFKC", name)) + r"(?!\w)", value, re.I):
            raise Invalid("private_identity", slot)
    return unicodedata.normalize("NFC", raw)


def _slot(raw):
    value = _text(raw, 128)
    if raw != value or value != value.strip():
        raise Invalid("invalid_slot")
    return value


def relative(raw):
    if not isinstance(raw, str) or not raw or len(raw) > 512:
        raise Invalid("unsafe_path")
    for name in (raw, unicodedata.normalize("NFKC", raw)):
        try:
            parts = relative_code_path(name).split("/")
        except ValueError:
            raise Invalid("unsafe_path") from None
        if (name.startswith("~") or any(_DEVICE.match(p) or any(c in p for c in '<>"|?*')
                                        or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in p)
                                        for p in parts)):
            raise Invalid("unsafe_path")
    return relative_code_path(raw)


def _anchors(anchors, slot, root):
    groups = {}
    if isinstance(anchors, dict):
        anchors = [anchors]
    if not isinstance(anchors, list) or len(anchors) > 64:
        raise Invalid("invalid_anchor", slot)
    for raw in anchors:
        if not isinstance(raw, dict) or raw.keys() - {"paths", "commit_sha", "snippet_hash"}:
            raise Invalid("invalid_anchor", slot)
        try:
            a = CodeAnchor.model_validate(raw)
            if a.commit_sha is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", a.commit_sha):
                raise ValueError
            if a.snippet_hash is not None and not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", a.snippet_hash):
                raise ValueError
            paths = groups.setdefault((a.commit_sha or "", a.snippet_hash or "", not a.paths), set())
            for path in a.paths:
                path = relative(_text(path, slot=slot))
                if root is not None:
                    checked_path(root / path)
                paths.add(path)
        except (TypeError, ValueError, OSError, RuntimeError):
            raise Invalid("invalid_anchor", slot) from None
    result = []
    for (commit, digest, _), paths in sorted(groups.items()):
        item = dict(paths=sorted(paths))
        if commit:
            item["commit_sha"] = commit
        if digest:
            item["snippet_hash"] = digest
        result.append(item)
    if sum(max(1, len(a["paths"])) for a in result) > 64:
        raise Invalid("invalid_anchor", slot)
    return result[0] if len(result) == 1 else result


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf8")).hexdigest()


def event_id(scope, entry, version):
    return "sync-" + _digest([task_key(scope), entry["slot_key"], entry["decision_digest"], version])


def entry(slot, content, anchors=(), recorded_at=None, *, root=None):
    """Build exactly one of the two portable shapes. No local clock fallback."""
    slot = _slot(slot)
    obj = dict(slot_key=slot, state="retracted" if content is None else "active")
    if content is not None:
        obj.update(content=_text(content, slot=slot), code_anchors=_anchors(
            [] if anchors == () else anchors, slot, root))
    if recorded_at is not None:
        if isinstance(recorded_at, str):
            recorded_at = datetime.fromisoformat(recorded_at)
        if not isinstance(recorded_at, datetime) or recorded_at.tzinfo is None:
            raise Invalid("invalid_time", slot)
        recorded_at = recorded_at.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    obj["recorded_at"] = recorded_at
    obj["decision_digest"] = _digest(obj)
    return obj


def encode(entries):
    doc = dict(schema_version=1, decisions=[entries[k] for k in sorted(entries)])
    data = (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf8")
    if len(data) > LIMIT:
        raise Invalid("size_limit")
    return data


def parse(data, root=None):
    if len(data) > LIMIT:
        raise Invalid("size_limit")
    doc = _decode(data.decode("utf8"))
    if (doc.keys() != {"schema_version", "decisions"} or type(doc["schema_version"]) is not int
            or doc["schema_version"] != 1 or not isinstance(doc["decisions"], list)):
        raise Invalid()
    entries = {}
    last = ""
    for raw in doc["decisions"]:
        if not isinstance(raw, dict):
            raise Invalid()
        slot = _slot(raw.get("slot_key"))
        if slot <= last:
            raise Invalid("duplicate_or_unordered", slot)
        last = slot
        obj = entry(slot, raw.get("content"), raw.get("code_anchors", []), raw.get("recorded_at"), root=root)
        if raw.get("decision_digest") != obj["decision_digest"]:
            raise Invalid("digest_mismatch", slot)
        if raw != obj:
            raise Invalid("invalid_entry", slot)
        entries[slot] = obj
    return entries


@dataclass(frozen=True)
class Head:
    version: int
    memory_id: str
    item: dict | None  # None reserves a local slot whose provenance cannot authorize export.

    def guard(self):
        return [self.version, self.memory_id, self.item["decision_digest"] if self.item else None]


def _withdrawal(query, row, scope):
    """Match either a versioned DELETE or the observer's target-less RETRACT."""
    tomb = bool(row["is_tombstone"])
    if tomb:
        if (row["status"] != "archived" or row["content"] != "" or row["valid_from"] != row["valid_to"]
                or row["source_type"] != "human_confirmed"):
            return None
        target = "a.target_memory_id=?"
    else:
        if row["status"] != "superseded" or row["superseded_by"] or not row["valid_to"]:
            return None
        target = "a.target_memory_id IS NULL AND a.old_memory_id=?"
    found = query(f"""SELECT a.old_memory_id, a.source_turn_id, a.source_turn_seq, p.recorded_by_agent,
                  p.external_event_id,p.event_time, old.version,old.superseded_by,old.valid_to,
                  prior.source_type AS prior_type,old.source_turn_id AS prior_turn
              FROM memory_audit_logs a
              JOIN turns t ON t.turn_id=a.source_turn_id AND t.turn_seq=a.source_turn_seq
              JOIN turn_provenance p ON p.turn_id=t.turn_id AND p.scope_key=a.scope_key
              LEFT JOIN memories old ON old.memory_id=a.old_memory_id AND old.scope_key=a.scope_key
                AND old.slot_key=a.slot_key AND old.memory_type='decision' AND old.visibility='task'
                AND old.status='superseded' AND NOT old.is_tombstone
                AND old.scope_tenant_id=t.tenant_id AND old.scope_user_id=t.user_id
                AND old.scope_project_id=t.project_id AND old.scope_task_id=t.task_id
              LEFT JOIN turns ot ON ot.turn_id=old.source_turn_id AND ot.turn_seq=old.source_turn_seq
                AND ot.tenant_id=t.tenant_id AND ot.user_id=t.user_id
                AND ot.project_id=t.project_id AND ot.task_id=t.task_id
              LEFT JOIN turn_provenance prior ON prior.turn_id=ot.turn_id AND prior.scope_key=a.scope_key
              WHERE a.scope_key=? AND a.slot_key=? AND a.memory_type='decision' AND a.visibility='task'
                AND a.action='DELETE' AND a.created_at=? AND p.source_type='human_confirmed'
                AND t.tenant_id=? AND t.user_id=? AND t.project_id=? AND t.task_id=? AND {target}""",
                  (task_key(scope), row["slot_key"], row["valid_to"], scope.tenant_id, scope.user_id,
                   scope.project_id, scope.task_id, row["memory_id"])).fetchall()
    if len(found) != 1:
        return None
    audit = found[0]
    if tomb and (audit["source_turn_id"] != row["source_turn_id"]
                 or audit["source_turn_seq"] != row["source_turn_seq"]):
        return None
    if audit["old_memory_id"] is None:
        if not tomb or row["version"] != 1 or audit["recorded_by_agent"] != "sync":
            return None
        item = entry(row["slot_key"], None, recorded_at=audit["event_time"])
        return item if audit["external_event_id"] == event_id(scope, item, 0) else None
    if (audit["prior_type"] != "human_confirmed" or audit["version"] != row["version"] - int(tomb)
            or audit["valid_to"] != row["valid_to"] or audit["prior_turn"] == audit["source_turn_id"]
            or audit["superseded_by"] != (row["memory_id"] if tomb else None)):
        return None
    return entry(row["slot_key"], None, recorded_at=audit["event_time"])


def heads(db, scope, root=None, parameter="?"):
    def query(sql, params):
        return db.execute(sql.replace("?", parameter), params)

    key = task_key(scope)
    rows = query("""SELECT m.slot_key,m.version,m.memory_id,m.content,m.status,m.is_tombstone,
                    m.valid_from,m.valid_to,m.superseded_by,m.source_turn_id,m.source_turn_seq,
                    p.event_time,p.source_type
                FROM memories m
                LEFT JOIN turns t ON t.turn_id=m.source_turn_id AND t.turn_seq=m.source_turn_seq
                    AND t.tenant_id=m.scope_tenant_id AND t.user_id=m.scope_user_id
                    AND t.project_id=m.scope_project_id AND t.task_id=m.scope_task_id
                LEFT JOIN turn_provenance p ON p.turn_id=t.turn_id AND p.scope_key=m.scope_key
                WHERE m.scope_key=? AND m.scope_tenant_id=? AND m.scope_user_id=?
                    AND m.scope_project_id=? AND m.scope_task_id=? AND m.visibility='task'
                    AND m.memory_type='decision' AND m.slot_key IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM memories n WHERE n.scope_key=m.scope_key
                        AND n.memory_type=m.memory_type AND n.slot_key=m.slot_key AND n.version>m.version)
                ORDER BY m.slot_key""", (key, scope.tenant_id, scope.user_id, scope.project_id, scope.task_id))
    result = {}
    for row in rows:
        slot = row["slot_key"]
        if slot in result:
            raise Invalid("ambiguous_head")
        item = None
        if row["source_type"] == "human_confirmed":
            if (row["status"] == "active" and not row["is_tombstone"] and row["valid_to"] is None
                    and row["superseded_by"] is None):
                anchors = []
                for a in query("""SELECT rel_path,commit_sha,snippet_hash FROM memory_code_anchors
                                  WHERE scope_key=? AND memory_id=? LIMIT 65""", (key, row["memory_id"])):
                    anchors.append(dict(paths=[] if a["rel_path"] is None else [a["rel_path"]],
                                        commit_sha=a["commit_sha"], snippet_hash=a["snippet_hash"]))
                if not isinstance(row["content"], str):
                    raise Invalid()
                item = entry(slot, row["content"], anchors, row["event_time"], root=root)
            else:
                item = _withdrawal(query, row, scope)
        result[slot] = Head(row["version"], row["memory_id"], item)
    return result


def compare(local, remote):
    groups = {key: [] for key in STATES}
    for slot in sorted(remote.keys() | {k for k, h in local.items() if h.item}):
        left = local[slot].item if slot in local else None
        right = remote.get(slot)
        if right is None:
            status = "only_in_local"
        elif slot not in local:
            status = "only_in_git"
        elif left is None:
            status = "diverged"
        elif left["state"] != right["state"]:
            status = "retracted_in_git" if right["state"] == "retracted" else "retracted_in_local"
        elif any(left.get(k) != right.get(k) for k in ("content", "code_anchors")):
            status = "diverged"
        else:
            status = "in_sync"
        groups[status].append(slot)
    return groups


def plan(local, remote, strategy):
    groups = compare(local, remote)
    conflicts = sorted(groups["diverged"] + groups["retracted_in_git"] + groups["retracted_in_local"])
    blocked = [k for k in conflicts if local[k].item is None]
    changed = set(groups["only_in_git"])
    if strategy == "prefer-git":
        changed.update(set(conflicts) - set(blocked))
    guards = {k: local[k].guard() if k in local else None for k in sorted(remote)}
    return dict(conflicts=conflicts, blocked=blocked, changes=sorted(changed),
                unchanged=groups["in_sync"], skipped=sorted(set(conflicts) - changed)), guards
