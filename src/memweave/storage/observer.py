"""A window, its indexes and its durable, sparse cursor share one authority transaction."""
import json

from memweave.core.budget import can_cite_source
from memweave.schemas import MemoryWrite

_LEGACY = "observer/v1 "
_PREFIX = "observer/v2 "


class CoveredFragments(set):
    """Keep the original (turn_seq, offset) set view alongside merged character ranges."""

    def __init__(self, records=()):
        super().__init__()
        self.ranges = {}
        for record in sorted(map(tuple, records)):
            seq, start = record[:2]
            # A v1 offset proves at most one historical 8k slice.
            end = record[2] if len(record) == 3 else start + 8000
            if start < 0 or end <= start:
                raise ValueError("Invalid observer cursor")
            self.add((seq, start))
            spans = self.ranges.setdefault(seq, [])
            if spans and start <= spans[-1][1]:
                spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
            else:
                spans.append((start, end))

    def gaps(self, seq, start, end):
        """Yield the complement inside [start, end), clipped to this turn."""
        for left, right in self.ranges.get(seq, ()):
            if left >= end:
                break
            if start < left:
                yield start, left
            start = max(start, right)
            if start >= end:
                return
        if start < end:
            yield start, end


class ObserverStorage:
    def observer_slot_candidates(self, scope, cutoff, start):
        """Project only ranking fields. Rehydrate and authorize the winners before use."""
        p = self._parameter
        with self._connection() as db:
            return db.execute(
                f"""SELECT memory_id, slot_key, content, source_turn_seq FROM memories
                    WHERE scope_tenant_id={p} AND scope_user_id={p}
                      AND scope_project_id={p} AND scope_task_id={p}
                      AND (visibility IN ('user','task') OR (visibility='session' AND scope_session_id={p}))
                      AND status='active' AND NOT is_tombstone AND slot_key <> ''
                      AND valid_from <= {p} AND source_turn_seq < {p}
                    ORDER BY valid_from, source_turn_seq, memory_id""",
                (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id, scope.session_id,
                 self._observer_stamp(cutoff), start),
            ).fetchall()

    def scenes_by_id(self, scope, ids):
        if not ids:
            return []
        params = (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id)
        p = self._parameter
        marks = ",".join([p] * len(ids))
        with self._connection() as db:
            rows = db.execute(
                f"""SELECT * FROM session_scenes WHERE tenant_id={p} AND user_id={p}
                    AND project_id={p} AND task_id={p} AND scene_id IN ({marks}) AND NOT dirty""",
                (*params, *ids),
            )
            return [self._observer_scene(row) for row in rows]

    def _observer_claims(self, db, scope):
        param = self._parameter
        rows = db.execute(
            f"""SELECT reason FROM memory_audit_logs WHERE scope_key={param} AND action='NOOP'
                AND created_by='sleep_worker' AND (reason LIKE {param} OR reason LIKE {param})""",
            (self._observer_key(scope, "task"), _LEGACY + "%", _PREFIX + "%"),
        )
        return CoveredFragments(part for row in rows for part in json.loads(row["reason"].split(" ", 1)[1]))

    def observed_fragments(self, scope):
        with self._connection() as db:
            return self._observer_claims(db, scope)

    def commit_observation(self, scope, fragments, scene, facts, vectors=None, embeddings=None):
        """Reauthorize all input and derive both version and effective time inside the lock."""
        ids, parts = {}, []
        for fragment in fragments:
            turn, start = fragment[:2]
            ids[turn.turn_id] = turn
            end = fragment[2] if len(fragment) == 3 else getattr(fragment, "end", min(len(turn.content), start + 8000))
            if not 0 <= start < end <= len(turn.content):
                raise ValueError("Invalid observation interval")
            parts.append((turn.turn_seq, start, end))
        key = self._observer_key(scope, "task")
        actions = []
        with self._connection(write=True) as db:
            self._lock_observer(db, scope)
            covered = self._observer_claims(db, scope)
            last_end = {}
            for seq, start, end in sorted(parts):
                if start < last_end.get(seq, 0) or list(covered.gaps(seq, start, end)) != [(start, end)]:
                    return ["ALREADY_APPLIED"]
                last_end[seq] = end
            rows = self._visible_turn_rows(db, scope, list(ids), None, None)
            sources = {r["turn_id"]: self._observer_turn(r) for r in rows}
            if sources != ids or self._inactive_source_ids(db, scope, list(ids)):
                raise ValueError("Window no longer authorized")
            writes = []
            for op, change in facts:
                turn = sources[change.source_turn_id]
                if turn.turn_seq != change.source_turn_seq:
                    raise ValueError("Mismatched source")
                target = scope.model_copy(update={"session_id": turn.session_id})
                self._validate_write(change)
                slot_scope = self._observer_key(target, change.visibility)
                state = self._write_state(db, slot_scope, change.memory_type, change.slot_key, None)
                latest = state.latest
                stamp = self._observer_stamp(turn.created_at)
                if latest and (latest["source_turn_seq"] > turn.turn_seq or latest["valid_from"] > stamp
                               or (latest["valid_to"] and latest["valid_to"] > stamp)
                               or latest["scope_project_id"] != scope.project_id
                               or latest["scope_task_id"] != scope.task_id):
                    actions.append("REJECTED_STALE")
                    continue
                active = state.active
                if op == "RETRACT":
                    if not active:
                        actions.append("NOOP")
                        continue
                    p = self._parameter
                    db.execute(f"UPDATE memories SET status='superseded',valid_to={p} WHERE memory_id={p}",
                               (stamp, active["memory_id"]))
                    self._audit(db, change, slot_scope, "DELETE", None, active["memory_id"],
                                "Observer retraction", stamp, "sleep_worker", None)
                    self._mark_written_entities_dirty(db, target, change, active, None, stamp)
                    actions.append("DELETE")
                    continue
                if active and active["content"] == change.content and op == "ADD":
                    actions.append("NOOP")
                    continue
                change = change.model_copy(update={"expected_version": state.expected_version})
                result = self._persist_change(db, target, change, "sleep_worker", observed_at=stamp)
                actions.append(result.audit.action)
                if result.audit.action in ("ADD", "UPDATE"):
                    writes.append(result.memory)
            saved = None
            if scene:
                selected = [sources[k] for k in scene["source_turn_ids"]]
                if not selected or any(uid not in scene["source_turn_ids"]
                                       for pt in scene["summary_json"].points for uid in pt.source_turn_ids):
                    raise ValueError("Invalid scene sources")
                saved = self.upsert_session_scene(scope, **scene, start_turn_seq=min(t.turn_seq for t in selected),
                                                  end_turn_seq=max(t.turn_seq for t in selected), _transaction=db)
            if vectors is not None and (saved or writes):
                if hasattr(vectors, "write_observation"):
                    vectors.write_observation(db, writes, saved, embeddings)
                else:
                    # External mirrors must always be reauthorized by ID on read.
                    for memory in writes:
                        vectors.upsert(memory, embeddings[memory.content])
                    if saved:
                        vectors.upsert_scenes([(saved, embeddings[saved.content])])
            end = fragments[-1][0]
            marker = MemoryWrite(visibility="task", memory_type="fact", expected_version=0, content="cursor",
                                 source_turn_id=end.turn_id, source_turn_seq=end.turn_seq)
            self._audit(db, marker, key, "NOOP", None, None, _PREFIX + json.dumps(parts, separators=(",", ":")),
                        self._observer_stamp(), "sleep_worker", None)
        return actions

    def commit_aliases(self, scope, replacements):
        """Link versions across distinct slots without rewriting either source."""
        applied = []
        p = self._parameter
        with self._connection(write=True) as db:
            self._lock_observer(db, scope)
            for old, new, key in sorted(replacements, key=lambda pair: pair[0].source_turn_seq):
                if (old.source_turn_seq >= new.source_turn_seq or old.valid_from > new.valid_from
                        or old.memory_type != new.memory_type or old.visibility != new.visibility
                        or not old.slot_key or not new.slot_key or old.slot_key == new.slot_key
                        or key not in (old.slot_key, new.slot_key)
                        or not all(can_cite_source(m, scope) for m in (old, new))):
                    continue
                rows = db.execute(
                    f"SELECT * FROM memories WHERE memory_id IN ({p},{p}) AND status='active' AND NOT is_tombstone",
                    (old.memory_id, new.memory_id),
                ).fetchall()
                current = {row["memory_id"]: row for row in rows}
                if len(rows) != 2 or len({r["scope_key"] for r in rows}) != 1:
                    continue
                if any(self._observer_memory(current[m.memory_id]) != m for m in (old, new)):
                    continue
                bound = db.execute(
                    f"SELECT memory_id,source_turn_id FROM memory_sources WHERE memory_id IN ({p},{p})",
                    (old.memory_id, new.memory_id),
                ).fetchall()
                if {(r["memory_id"], r["source_turn_id"]) for r in bound} != {
                    (m.memory_id, m.source_turn_id) for m in (old, new)
                }:
                    continue
                ids = [old.source_turn_id, new.source_turn_id]
                sources = {r["turn_id"]: self._observer_turn(r)
                           for r in self._visible_turn_rows(db, scope, ids, None, None)}
                if len(sources) != 2 or self._inactive_source_ids(db, scope, ids):
                    continue
                if any(sources[m.source_turn_id].turn_seq != m.source_turn_seq
                       or sources[m.source_turn_id].created_at > m.valid_from for m in (old, new)):
                    continue
                stamp = self._observer_stamp(new.valid_from)
                change = MemoryWrite(visibility=old.visibility, memory_type=old.memory_type, slot_key=old.slot_key,
                                     source_turn_id=new.source_turn_id, source_turn_seq=new.source_turn_seq,
                                     expected_version=old.version, content=new.content)
                db.execute(f"UPDATE memories SET status='superseded',valid_to={p},superseded_by={p} WHERE memory_id={p}",
                           (stamp, new.memory_id, old.memory_id))
                self._audit(db, change, rows[0]["scope_key"], "UPDATE", new.memory_id, old.memory_id,
                            "reflector_merge:" + key, stamp, "sleep_worker", None)
                self._mark_written_entities_dirty(db, scope, change, current[old.memory_id], new.memory_id, stamp)
                applied.append((old.memory_id, new.memory_id))
        return applied

    def commit_reflection(self, scope, scene, vectors=None, embeddings=None):
        ids = scene["source_turn_ids"]
        with self._connection(write=True) as db:
            self._lock_observer(db, scope)
            sources = [self._observer_turn(r) for r in self._visible_turn_rows(db, scope, ids, None, None)]
            points = scene["summary_json"].points
            if (not ids or not points or any(not x.source_turn_ids for x in points)
                    or {u for x in points for u in x.source_turn_ids} != set(ids)
                    or {t.turn_id for t in sources if can_cite_source(t, scope)} != set(ids)
                    or self._inactive_source_ids(db, scope, ids)):
                raise ValueError("Invalid topic provenance")
            stamp = int(max(t.created_at for t in sources).timestamp() * 1_000_000)
            if not scene["session_id"].startswith("topic:") or not scene["session_id"].endswith(":" + str(stamp)):
                raise ValueError("Invalid topic watermark")
            saved = self.upsert_session_scene(scope, **scene, start_turn_seq=min(t.turn_seq for t in sources),
                                              end_turn_seq=max(t.turn_seq for t in sources), _transaction=db)
            if vectors is not None:
                if hasattr(vectors, "write_observation"):
                    vectors.write_observation(db, [], saved, embeddings)
                else:
                    vectors.upsert_scenes([(saved, embeddings[saved.content])])
            return saved
