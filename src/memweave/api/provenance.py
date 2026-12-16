"""Attach authorized response metadata after selection, without changing retrieval."""
import asyncio
import json
from datetime import UTC, datetime

from memweave.core.anchor_verify import verify_anchors
from memweave.schemas import Memory, RepoState, Turn


class SourcedTurn(Turn, extra="allow"):
    source_type: str = "unknown"


class SourcedMemory(Memory, extra="allow"):
    source_type: str = "unknown"


def _fields(details, tid, anchors, state):
    fields = dict(details.sources.get(tid, {}))
    if stamp := fields.get("event_time"):
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp)
        fields["event_time"] = stamp.astimezone(UTC).isoformat()
    if anchors:
        fields.update(code_anchors=anchors, **verify_anchors(anchors, state))
    return fields


async def describe(repo, scope, packet, state=None, *, mode="current", as_of=None, counter=None, fit=None):
    """Never hydrate an ID removed by source authorization."""
    turns = packet.get("turns", ())
    memories = packet.get("memories", ())
    ids = {t.turn_id for t in turns}
    ids.update(m.source_turn_id for m in memories if isinstance(m, Memory))
    if not ids:
        return packet
    state = state or RepoState()
    details = await asyncio.to_thread(repo.evidence_details, scope, list(ids), as_of=as_of, history=mode == "history")
    notes = []
    if details.conflicts:
        packet["assertion_conflicts"] = details.conflicts
        for item in details.conflicts:
            version = item["current_version"]
            replacement = f"v{version}" if version is not None else "withdrawn"
            slot = json.dumps(item["slot_key"], ensure_ascii=False)
            notes.append(f'[SUPERSEDED: {slot} v{item["old_version"]} → {replacement} turn:{item["turn_id"]}]')

    alerts = {}
    for collection, model in (("turns", SourcedTurn), ("memories", SourcedMemory)):
        if collection not in packet:
            continue
        rows = []
        for obj in packet[collection]:
            if isinstance(obj, dict):
                rows.append(obj)
                continue
            if isinstance(obj, Memory):
                tid = obj.source_turn_id
                anchors = details.anchors.get(obj.memory_id, [])
            else:
                tid = obj.turn_id
                anchors = [a for mid in details.bindings.get(tid, ()) for a in details.anchors[mid]]
            fields = _fields(details, tid, anchors, state)
            if isinstance(obj, Turn) and details.conflicts and mode != "history":
                conflicts = [item for item in details.conflicts if item["turn_id"] == tid]
                if conflicts:
                    fields["assertion_conflicts"] = conflicts
            if fields.get("needs_reverify"):
                alerts.setdefault(tid, set()).update(fields["reasons"])
            rows.append(model(**obj.model_dump(), **fields))
        packet[collection] = rows
    for tid, reasons in sorted(alerts.items()):
        notes.append(f"[NEEDS_REVERIFY: {', '.join(sorted(reasons))} turn:{tid}]")
    if alerts:
        packet.update(needs_reverify=True, reasons=sorted(set.union(*alerts.values())))
    if notes and "context_markdown" in packet:
        # Reserve warnings before any stale prose. Full sources remain available by ID.
        text = "\n".join(notes) + "\n\n" + packet["context_markdown"]
        packet["context_markdown"] = fit(text, packet["token_budget"])
        packet["token_count"] = counter(packet["context_markdown"])
    return packet
