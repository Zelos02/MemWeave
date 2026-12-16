"""Shared SQL for optional event metadata. The caller owns the authority transaction."""
import json
from collections import defaultdict
from dataclasses import dataclass, field
from uuid import uuid4

from memweave.schemas import AuditLog, EventDetails, MemoryWriteResult, Scope


def task_key(scope: Scope) -> str:
    return json.dumps([scope.tenant_id, scope.user_id, scope.project_id, scope.task_id],
                      ensure_ascii=False, separators=(",", ":"))


@dataclass
class EvidenceDetails:
    sources: dict = field(default_factory=dict)
    anchors: dict = field(default_factory=lambda: defaultdict(list))
    bindings: dict = field(default_factory=lambda: defaultdict(list))
    conflicts: list = field(default_factory=list)


class ProvenanceStorage:
    """Uses the repository's dialect, snapshot and row deserializers."""

    def _event_sql(self, db, sql, params):
        return db.execute(sql.replace("?", self._parameter), params)

    def _replay_event(self, db, scope, details):
        if not details or not details.external_event_id:
            return None
        key = task_key(scope)
        row = self._event_sql(db, """SELECT t.*, p.meta_json FROM turn_provenance p
            JOIN turns t ON t.turn_id=p.turn_id WHERE p.scope_key=? AND p.external_event_id=?
            AND t.tenant_id=? AND t.user_id=? AND t.project_id=? AND t.task_id=?""",
            (key, details.external_event_id, scope.tenant_id, scope.user_id, scope.project_id, scope.task_id)
        ).fetchone()
        if row is None:
            return None
        turn = self._observer_turn(row)
        meta = row["meta_json"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        audit = self._event_sql(db, """SELECT * FROM memory_audit_logs
            WHERE audit_id=? AND scope_key=? AND source_turn_id=?""",
            (meta["audit_id"], key, turn.turn_id)).fetchone()

        def version(mid):
            if mid is None:
                return None
            saved = self._event_sql(db, "SELECT * FROM memories WHERE memory_id=? AND scope_key=?", (mid, key)).fetchone()
            return self._observer_memory(saved)

        return turn, MemoryWriteResult(
            audit=AuditLog.model_validate(dict(audit)), memory=version(audit["target_memory_id"]),
            old_memory=version(audit["old_memory_id"]), idempotent_replay=True,
        )

    def _record_event(self, db, scope: Scope, details: EventDetails | None, turn, result):
        if details is None:
            return
        key = task_key(scope)
        meta = {"audit_id": result.audit.audit_id}
        self._event_sql(db, """INSERT INTO turn_provenance
            (turn_id, scope_key, source_type, external_event_id, event_time, recorded_by_agent, meta_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", (
                turn.turn_id, key, details.source_type, details.external_event_id,
                self._observer_stamp(details.event_time) if details.event_time else None, scope.agent_id,
                json.dumps(meta) if self._parameter == "?" else self._json_value(meta),
            ))
        if result.audit.action not in {"ADD", "UPDATE"}:
            return
        seen = set()
        for anchor in details.anchors():
            for path in anchor.paths or [None]:
                fields = (anchor.repo, anchor.branch, anchor.commit_sha, path, anchor.snippet_hash, anchor.test_summary)
                if fields not in seen:
                    seen.add(fields)
                    self._event_sql(db, """INSERT INTO memory_code_anchors
                        (anchor_id,memory_id,scope_key,repo,branch,commit_sha,rel_path,snippet_hash,test_summary)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (str(uuid4()), result.memory.memory_id, key, *fields))

    def evidence_details(self, scope, turn_ids, *, as_of=None, history=False):
        """Read only authorized sources, siblings and versions from one snapshot."""
        out = EvidenceDetails()
        if not turn_ids:
            return out
        task = (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id)
        key = task_key(scope)
        ids = sorted(set(turn_ids))
        requested = "SELECT value FROM json_each(?)" if self._parameter == "?" else "SELECT unnest(?::text[])"
        values = (json.dumps(ids) if self._parameter == "?" else ids, *task)
        where = f"""t.turn_id IN ({requested}) AND t.tenant_id=? AND t.user_id=?
                    AND t.project_id=? AND t.task_id=?"""
        current = "n.status='active'"
        cutoff = ()
        if as_of is not None:
            stamp = self._observer_stamp(as_of)
            current = "n.valid_from<=? AND (n.valid_to IS NULL OR ?<n.valid_to)"
            cutoff = (stamp, stamp, stamp)
        with self._snapshot_connection() as db:
            for row in self._event_sql(db, f"""SELECT t.turn_id, p.source_type, p.recorded_by_agent,
                p.event_time, p.external_event_id FROM turns t JOIN turn_provenance p ON p.turn_id=t.turn_id
                WHERE {where} AND p.scope_key=?""", (*values, key)):
                out.sources[row["turn_id"]] = {k: v for k, v in dict(row).items() if k != "turn_id" and v is not None}

            # A MERGE may still cite the old source in the replacement version.
            rows = self._event_sql(db, f"""WITH requested AS (
                    SELECT t.turn_id FROM turns t WHERE {where}
                ), cited AS (
                    SELECT r.turn_id, m.memory_id FROM requested r JOIN memories m ON m.source_turn_id=r.turn_id
                    UNION
                    SELECT r.turn_id, s.memory_id FROM requested r JOIN memory_sources s ON s.source_turn_id=r.turn_id
                )
                SELECT c.turn_id, m.memory_id, m.memory_type, m.slot_key, m.version, m.source_turn_id,
                       n.version AS current_version, n.memory_id AS current_id,
                       a.repo, a.branch, a.commit_sha, a.rel_path, a.snippet_hash, a.test_summary, a.anchor_id
                FROM cited c JOIN memories m ON m.memory_id=c.memory_id
                LEFT JOIN memories n ON n.scope_key=m.scope_key AND n.memory_type=m.memory_type
                    AND (n.slot_key=m.slot_key OR (m.slot_key IS NULL AND n.memory_id=m.memory_id))
                    AND NOT n.is_tombstone AND {current}
                LEFT JOIN memory_code_anchors a ON a.memory_id=m.memory_id AND a.scope_key=m.scope_key
                WHERE NOT m.is_tombstone {"AND m.valid_from<=?" if as_of is not None else ""}
                    AND m.scope_key=? AND m.scope_tenant_id=? AND m.scope_user_id=?
                    AND m.scope_project_id=? AND m.scope_task_id=? AND m.visibility='task'
                ORDER BY c.turn_id,m.memory_id,a.rel_path,a.commit_sha,a.anchor_id""",
                (*values, *cutoff, key, *task)).fetchall()

        active = set()
        pending = {}
        for row in rows:
            tid, mid = row["turn_id"], row["memory_id"]
            slot = (tid, row["memory_type"], row["slot_key"])
            live = mid == row["current_id"]
            if live:
                active.add(slot)
            elif row["slot_key"]:
                pending[slot, row["version"]] = row["current_version"]
            if (live or history) and row["anchor_id"]:
                anchor = {k: row[k] for k in ("repo", "branch", "commit_sha", "rel_path", "snippet_hash",
                                               "test_summary") if row[k] is not None}
                anchor["paths"] = [row["rel_path"]] if row["rel_path"] else []
                if anchor not in out.anchors[mid]:
                    out.anchors[mid].append(anchor)
                if mid not in out.bindings[tid]:
                    out.bindings[tid].append(mid)
        live_turns = {k[0] for k in active}
        for (slot, old), version in sorted(pending.items()):
            tid, kind, name = slot
            if tid in live_turns and slot not in active:
                out.conflicts.append(dict(turn_id=tid, memory_type=kind, slot_key=name,
                                          old_version=old, current_version=version))
        return out
