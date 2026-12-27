"""Tenant-scoped PostgreSQL retention and redaction with a locked second plan."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json

from . import backup_ops, lifecycle_ops as life, pg_ops as pg
from .pg_backup_ops import JSON_COLUMNS, _decode, _dump, new_output, pg_backup
from .pg_ops import PgOpsError, require, safe
from .storage.lexical import english_words
from .storage.pg_store import _SCOPE_COLUMNS, _indexed_terms

_VECTORS = {
    "turn_vectors": ("turns", "turn_id"),
    "memory_vectors": ("memories", "memory_id"),
    "episode_vectors": ("episodes", "episode_id"),
    "session_scene_vectors": ("session_scenes", "scene_id"),
}
_FTS = {"turns_fts": "turn_seq", "turns_stem_fts": "turn_seq",
        "episodes_fts": "episode_id", "session_scenes_fts": "scene_id"}
_DELETE = {
    "episodes": "episode_id", "consolidation_jobs": "job_id", "turn_provenance": "turn_id",
    "entity_edges": "entity_id,target_kind,target_id", "temporal_spans": "span_id",
    "turns_fts": "turn_seq", "turns_stem_fts": "turn_seq", "turns": "turn_id",
    "entity_nodes": "entity_id", "session_scenes": "scene_id",
}


@dataclass
class _Plan:
    report: dict
    rows: dict
    vectors: dict
    affected: set


def _scope(*values):
    require(all(v is None or isinstance(v, str) and v.strip() for v in values), "Invalid scope")
    return {k: v for k, v in zip(_SCOPE_COLUMNS, values, strict=True) if v is not None}


def _within(row, scope):
    return all(row.get(k) == v for k, v in scope.items())


def _ids(value):
    require(isinstance(value, list) and all(isinstance(v, str) for v in value), "Invalid turn references")
    return set(value)


def _episodes(db, names, seq):
    groups = defaultdict(set)
    for row in db.execute(f"SELECT * FROM {names['episode_turns']}"):
        groups[row["episode_id"]].update((row["turn_id"], seq[row["turn_seq"]]))
    for row in db.execute(f"SELECT episode_id,start_turn_seq,end_turn_seq FROM {names['episodes']}"):
        groups[row["episode_id"]].update((seq[row["start_turn_seq"]], seq[row["end_turn_seq"]]))
    return groups


def _references(db, names, seq):
    protected = set()
    for table in ("memories", "memory_sources", "memory_audit_logs"):
        for row in db.execute(f"SELECT source_turn_id,source_turn_seq FROM {names[table]}"):
            protected.update((row["source_turn_id"], seq[row["source_turn_seq"]]))
    protected.update(r["turn_id"] for r in db.execute(
        f"SELECT turn_id FROM {names['turn_provenance']} WHERE source_type='human_confirmed'"))
    protected.update(r["source_turn_id"] for r in db.execute(f"SELECT source_turn_id FROM {names['tool_results']}"))
    protected.update(seq[r["last_source_turn_seq"]] for r in db.execute(f"SELECT last_source_turn_seq FROM {names['core_blocks']}"))
    for row in db.execute(f"SELECT covered_until_turn_seq,summary_json FROM {names['session_summaries']}"):
        protected.add(seq[row["covered_until_turn_seq"]])
        stack = [row["summary_json"]]
        while stack:
            obj = stack.pop()
            if isinstance(obj, list):
                stack.extend(obj)
            elif isinstance(obj, dict):
                if "source_turn_id" in obj:
                    protected.add(obj["source_turn_id"])
                if "source_turn_seq" in obj:
                    protected.add(seq[obj["source_turn_seq"]])
                stack.extend(obj.values())
    for row in db.execute(f"SELECT source_turn_ids FROM {names['entity_dossiers']}"):
        protected.update(_ids(row["source_turn_ids"]))
    return protected


def _vectors(db, names, rows):
    result = {}
    for table, (source, column) in _VECTORS.items():
        targets = list(rows.get(source, ()))
        result[table] = {r[column] for r in db.execute(
            f"SELECT {column} FROM {names[table]} WHERE {column}=ANY(%s::text[])", (targets,))} if targets else set()
    return result


def _gc_plan(db, names, cutoff, scope):
    rows = {name: set() for name in _DELETE}
    turns = {r["turn_id"]: r for r in db.execute(
        f"""SELECT turn_id,turn_seq,tenant_id,user_id,project_id,task_id,session_id,created_at,source_turn_ids
           FROM {names['turns']}""")}
    seq = {r["turn_seq"]: key for key, r in turns.items()}

    def old(row):
        return _within(row, scope) and row["created_at"] < cutoff

    eligible = {tid for tid, turn in turns.items() if old(turn)}
    protected = _references(db, names, seq)
    for job in db.execute(f"SELECT job_id,turn_id,source_turn_seq,status,created_at FROM {names['consolidation_jobs']}"):
        assistant, user = job["turn_id"], seq[job["source_turn_seq"]]
        if (job["status"] == "done" and job["created_at"] < cutoff and _within(turns[assistant], scope)
                and _within(turns[user], scope)):
            rows["consolidation_jobs"].add(job["job_id"])
        else:
            protected.update((assistant, user))

    members = _episodes(db, names, seq)
    by_turn = defaultdict(set)
    for row in db.execute(f"SELECT episode_id,tenant_id,user_id,project_id,task_id,session_id,created_at FROM {names['episodes']}"):
        eid = row["episode_id"]
        if not old(row):
            protected.update(members[eid])
        for tid in members[eid]:
            by_turn[tid].add(eid)
    queue = deque((turns.keys() - eligible) | protected)
    seen, visited = set(), set()
    while queue:
        tid = queue.popleft()
        if tid not in turns or tid in seen:
            continue
        seen.add(tid)
        queue.extend(_ids(turns[tid]["source_turn_ids"]))
        for eid in by_turn[tid] - visited:
            visited.add(eid)
            queue.extend(members[eid])
    removed = rows["turns"] = eligible - seen
    rows["episodes"] = {eid for eid, group in members.items() if group <= removed}
    rows["turn_provenance"] = {r["turn_id"] for r in db.execute(f"SELECT turn_id FROM {names['turn_provenance']}")
                               if r["turn_id"] in removed}
    nodes, used = set(), set()
    for table in ("entity_edges", "temporal_spans"):
        columns = _DELETE[table] + ",source_turn_seq"
        if table == "temporal_spans":
            columns += ",target_kind,target_id"
        for row in db.execute(f"SELECT {columns} FROM {names[table]}"):
            if seq[row["source_turn_seq"]] in removed or (
                    row["target_kind"] == "turn" and row["target_id"] in removed):
                if table == "entity_edges":
                    nodes.add(row["entity_id"])
                    rows[table].add((row["entity_id"], row["target_kind"], row["target_id"]))
                else:
                    rows[table].add(row["span_id"])
            elif table == "entity_edges":
                used.add(row["entity_id"])
    task_scope = {k: v for k, v in scope.items() if k != "session_id"}
    for node in db.execute(f"SELECT entity_id,tenant_id,user_id,project_id,task_id FROM {names['entity_nodes']}"):
        nid = node["entity_id"]
        if nid not in used and _within(node, task_scope) and ("session_id" not in scope or nid in nodes):
            rows["entity_nodes"].add(nid)

    def key(r):
        return tuple(r[k] for k in _SCOPE_COLUMNS)

    survivors = turns.keys() - removed
    remaining = {key(turns[k]) for k in survivors}
    for row in db.execute(f"""SELECT scene_id,tenant_id,user_id,project_id,task_id,session_id,source_turn_ids,
                                    updated_at FROM {names['session_scenes']}"""):
        refs = _ids(row["source_turn_ids"])
        if (_within(row, scope) and key(row) not in remaining and not refs & survivors
                and (row["updated_at"] < cutoff or refs & removed)):
            rows["session_scenes"].add(row["scene_id"])
    seqs = {turns[tid]["turn_seq"] for tid in removed}
    for table, column in _FTS.items():
        keys = {"turn_seq": seqs, "episode_id": rows["episodes"], "scene_id": rows["session_scenes"]}[column]
        rows[table] = {r[column] for r in db.execute(f"SELECT {column} FROM {names[table]}") if r[column] in keys}
    deleted = {name: len(keys) for name, keys in rows.items()}
    deleted["episode_turns"] = sum(r["episode_id"] in rows["episodes"]
                                   for r in db.execute(f"SELECT episode_id FROM {names['episode_turns']}"))
    vectors = _vectors(db, names, rows)
    report = dict(deleted=deleted, protected_referenced_turns=len(eligible & seen))
    return _Plan(report, rows, vectors, {k for k, v in deleted.items() if v})


def _delete(db, names, plan):
    for table, key in _DELETE.items():
        keys = plan.rows[table]
        if not keys:
            continue
        if table == "entity_edges":
            with db.cursor() as cursor:
                cursor.executemany(f"DELETE FROM {names['entity_edges']} WHERE entity_id=%s AND target_kind=%s AND target_id=%s",
                                   sorted(keys))
                count = cursor.rowcount
        else:
            kind = "bigint" if key == "turn_seq" else "text"
            count = db.execute(f"DELETE FROM {names[table]} WHERE {key}=ANY(%s::{kind}[])", (list(keys),)).rowcount
        require(count == len(keys), "Deletion count changed")


def _scoped(db, names, table, scope):
    if table == "entity_dossiers" and "session_id" in scope:
        return
    joins = {
        "turn_provenance": f" JOIN {names['turns']} s ON s.turn_id=r.turn_id",
        "memory_audit_logs": f" JOIN {names['turns']} s ON s.turn_id=r.source_turn_id",
        "memory_code_anchors": f" JOIN {names['memories']} s ON s.memory_id=r.memory_id",
    }
    alias = "s" if table in joins else "r"
    prefix = "scope_" if table in ("memories", "memory_code_anchors") else ""
    fields = list(life._FIELDS[table])
    if table == "memories":
        fields.extend(("slot_key", "is_tombstone"))
    if table == "turns":
        fields.append("turn_seq")
    if table == "core_blocks":
        fields.append("scope_key")
    projection = ", ".join(f"r.{f}::text AS {f}" if f in JSON_COLUMNS else f"r.{f}" for f in fields)
    query = f"SELECT {projection} FROM {names[table]} r" + joins.get(table, "")
    params = ()
    if scope and table != "core_blocks":
        query += " WHERE " + " AND ".join(f"{alias}.{prefix}{name}=%s" for name in scope)
        params = tuple(scope.values())
    for row in db.execute(query, params):
        if scope and table == "core_blocks":
            parts = json.loads(row["scope_key"])
            require(isinstance(parts, list) and all(isinstance(v, str) for v in parts), "Invalid block scope")
            if not _within(dict(zip(_SCOPE_COLUMNS, parts)), scope):
                continue
        yield row


def _related(db, names, ids):
    if not ids:
        return dict(memories=0, episodes=0, session_scenes=0)
    seq = {r["turn_seq"]: r["turn_id"] for r in db.execute(f"SELECT turn_seq,turn_id FROM {names['turns']}")}
    memories = set()
    for table in ("memories", "memory_sources"):
        for row in db.execute(f"SELECT memory_id,source_turn_id,source_turn_seq FROM {names[table]}"):
            if row["source_turn_id"] in ids or seq[row["source_turn_seq"]] in ids:
                memories.add(row["memory_id"])
    episodes = sum(bool(group & ids) for group in _episodes(db, names, seq).values())
    scenes = sum(bool(_ids(r["source_turn_ids"]) & ids) for r in db.execute(f"SELECT source_turn_ids FROM {names['session_scenes']}"))
    return dict(memories=len(memories), episodes=episodes, session_scenes=scenes)


def _editable_only(db, names, patterns):
    for table, columns in (("tool_results", "content"), ("session_summaries", "summary_json::text"),
                           ("consolidation_jobs", "last_error"), ("temporal_spans", "anchor_text"),
                           ("entity_nodes", "canonical_name,norm_key"), ("entity_dossiers", "entity_key"),
                           ("memories", "slot_key")):
        for row in db.execute(f"SELECT {columns} FROM {names[table]}"):
            values = list(row.values())
            if table == "session_summaries":
                values.append(json.loads(values[0]))
            while values:
                value = values.pop()
                if isinstance(value, str):
                    require(not patterns.matches(value), "Match outside editable fields")
                elif isinstance(value, list):
                    values.extend(value)
                elif isinstance(value, dict):
                    values.extend(value.keys())
                    values.extend(value.values())


def _document(patterns, text):
    # Match decoded leaves only, and keep JSONB numeric precision intact.
    count = 0

    def visit(value):
        nonlocal count
        if isinstance(value, dict):
            require(not any(patterns.matches(k) for k in value), "Match outside editable fields")
            return {k: visit(v) for k, v in value.items()}
        if isinstance(value, list):
            return [visit(v) for v in value]
        if isinstance(value, str):
            value, hits = patterns.replace(value)
            count += hits
        return value

    doc = visit(_decode(text.encode()))
    return _dump(doc), count


def _redact_plan(db, names, scope, ids, patterns, ledger):
    if patterns.rules and not scope:
        _editable_only(db, names, patterns)
    slots, matched = set(), set()
    updates = {name: {} for name in life._FIELDS}
    counts = dict.fromkeys(updates, 0)
    for table, (key, *fields) in life._FIELDS.items():
        for row in _scoped(db, names, table, scope):
            changes = {}
            identity = row[key]
            if table == "turns" and identity in ids:
                matched.add(identity)
                if row["content"] != patterns.replacement:
                    changes["content"] = patterns.replacement
                    counts[table] += 1
            elif table == "turn_provenance" and identity in matched:
                if row["meta_json"] is not None:
                    meta = json.loads(row["meta_json"])
                    keep = {}
                    audit = meta.get("audit_id") if isinstance(meta, dict) else None
                    if isinstance(audit, str) and db.execute(
                            f"SELECT 1 FROM {names['memory_audit_logs']} WHERE audit_id=%s AND source_turn_id=%s",
                            (audit, identity)).fetchone():
                        require(not patterns.matches(audit), "Match outside editable fields")
                        keep["audit_id"] = audit
                    if meta != keep:
                        changes["meta_json"] = _dump(keep)
                        counts[table] += 1
            elif patterns.rules:
                for name in fields:
                    value = row[name]
                    if value is None:
                        continue
                    new, count = (_document(patterns, value) if name in JSON_COLUMNS else patterns.replace(value))
                    if count:
                        changes[name] = new
                        counts[table] += count
            if not changes:
                continue
            if table in ("turns", "episodes"):
                changes["token_count"] = len(changes["content"].encode("utf8"))
            if table == "memories":
                if row["slot_key"]:
                    slots.add(row["slot_key"])
                content = changes.get("content", row["content"])
                changes["indexed_content"] = "" if row["is_tombstone"] else _indexed_terms(
                    f"{content} {row['slot_key'] or ''}")
            updates[table][identity] = changes
    report = dict(affected_rows={t: len(v) for t, v in updates.items()}, replacements=counts,
                  replacement_count=sum(counts.values()), pattern_count=len(patterns.rules),
                  turn_ids=sorted(patterns.label(k) for k in updates["turns"]),
                  memory_ids=sorted(patterns.label(k) for k in updates["memories"]),
                  affected_slots=sorted(patterns.label(k) for k in slots), related_derived_rows=_related(db, names, matched),
                  **life._ledger(ledger, patterns, slots))
    affected = {t for t, changes in updates.items() if changes}
    for table in ("turns", "episodes", "session_scenes"):
        if table in affected:
            affected.add(table + "_fts")
    if updates["turns"]:
        affected.add("turns_stem_fts")
    return _Plan(report, updates, _vectors(db, names, updates), affected)


def _refresh(db, names, table, row):
    if table not in ("turns", "episodes", "session_scenes"):
        return
    fts = table + "_fts"
    key = _FTS[fts]
    indexed = _indexed_terms(row["content"])
    result = db.execute(f"UPDATE {names[fts]} SET indexed_content=%s WHERE {key}=%s RETURNING indexed_content",
                        (indexed, row[key])).fetchone()
    require(result and result["indexed_content"] == indexed, "FTS verification failed")
    if table == "turns":
        words = " ".join(english_words(row["content"]))
        result = db.execute(f"""UPDATE {names['turns_stem_fts']} SET words=to_tsvector('pg_catalog.english', %s)
                               WHERE turn_seq=%s RETURNING words=to_tsvector('pg_catalog.english', %s) AS ok""",
                            (words, row[key], words)).fetchone()
        require(result and result["ok"], "Stem verification failed")


def _replace(db, names, plan):
    for table, changes in plan.rows.items():
        key = life._FIELDS[table][0]
        for identity, row in changes.items():
            assignments = ", ".join(f"{k}=%s::jsonb" if k in JSON_COLUMNS else f"{k}=%s" for k in row)
            result = db.execute(f"UPDATE {names[table]} SET {assignments} WHERE {key}=%s RETURNING *",
                                (*row.values(), identity))
            require(result.rowcount == 1, "Replacement count changed")
            _refresh(db, names, table, result.fetchone())
    for table, ids in plan.vectors.items():
        if ids:
            column = _VECTORS[table][1]
            count = db.execute(f"DELETE FROM {names[table]} WHERE {column}=ANY(%s::text[])", (list(ids),)).rowcount
            require(count == len(ids), "Vector removal failed")


def _snapshot(db, names):
    # Detect an intervening update even when a second plan has identical counts
    # or the same replacement masks two different original strings.
    digest = hashlib.sha256()
    for table in pg.TABLES:
        digest.update(table.encode())
        with db.cursor(name="mw_plan_versions") as cursor:
            cursor.execute(f"SELECT ctid::text AS tid, xmin::text AS xid FROM {names[table]} ORDER BY ctid")
            for row in cursor:
                digest.update(f"{row['tid']}:{row['xid']}\n".encode())
    return digest.digest()


def _vacuum(writer, target, tables):
    from psycopg import sql
    try:
        for table in sorted(tables):
            writer.execute(sql.SQL("VACUUM ANALYZE {}").format(pg.relation(target, table)))
    except Exception:
        raise PgOpsError("Changes committed. VACUUM ANALYZE failed") from None


def _run(target, planner, apply, output, vacuum, *, redact=False):
    require(type(apply) is bool and type(vacuum) is bool, "Invalid maintenance options")
    dest = new_output(output) if output is not None else None
    with pg.transaction(target) as db:
        pg.check_tables(db, target)
        names = pg.relations(db, target)
        plan = planner(db, names)
        before = _snapshot(db, names) if apply and plan.affected else None
    deleted_vectors = {t: len(ids) for t, ids in plan.vectors.items()}
    result = dict(status="dry_run", backup_path=None, vacuumed=False, append_only_triggers_ok=True,
                  deleted_vectors=deleted_vectors, **plan.report)
    if not apply:
        return result
    with pg.maintenance_guard(target) as writer:
        if not plan.affected:
            return dict(result, status="noop")
        if dest:
            pg_backup(target, dest)
            result["backup_path"] = "[explicit backup]"
        with pg.transaction(target, writer) as db:
            pg.lock_tables(db, target)
            pg.check_tables(db, target)
            names = pg.relations(db, target)
            require(_snapshot(db, names) == before and planner(db, names) == plan,
                    "Database changed during maintenance")
            expected = pg.table_counts(db, target)
            for table, count in {**plan.report.get("deleted", {}), **deleted_vectors}.items():
                expected[table] -= count
            with pg.suspended(db, target):
                if redact:
                    _replace(db, names, plan)
                else:
                    _delete(db, names, plan)
            require(pg.table_counts(db, target) == expected, "Maintenance row counts differ")
            require(not any(_vectors(db, names, plan.rows).values()), "Vector removal failed")
            if redact:
                require(not planner(db, names).affected, "Redaction verification failed")
        if vacuum:
            _vacuum(writer, target, plan.affected | {t for t, ids in plan.vectors.items() if ids})
            result["vacuumed"] = True
        return dict(result, status="applied")


@safe
def pg_gc(target, *, older_than_days=None, before=None, tenant_id=None, user_id=None, project_id=None,
          task_id=None, session_id=None, apply=False, no_backup=False, backup_out=None, vacuum=False):
    scope = _scope(tenant_id, user_id, project_id, task_id, session_id)
    require((older_than_days is None) != (before is None), "Select one time threshold")
    require(type(no_backup) is bool and not (no_backup and backup_out is not None), "Conflicting backup options")
    require(not apply or no_backup or backup_out is not None, "Use --backup-out or --no-backup with --apply")
    if before is not None:
        cutoff = life._utc(before)
    else:
        require(type(older_than_days) is int and older_than_days >= 0, "Invalid age")
        cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
    return _run(target, lambda db, names: _gc_plan(db, names, cutoff, scope), apply, backup_out, vacuum)


@safe
def pg_redact(target, *, turn_ids=(), literals=(), regexes=(), replacement="[REDACTED]", tenant_id=None,
              user_id=None, project_id=None, task_id=None, session_id=None, apply=False, backup_out=None,
              project_root=None, vacuum=False):
    scope = _scope(tenant_id, user_id, project_id, task_id, session_id)
    require(all(not isinstance(group, (str, bytes)) for group in (turn_ids, literals, regexes)))
    ids = set(turn_ids)
    require(all(isinstance(v, str) and v.strip() for v in ids), "Invalid turn selection")
    patterns = life._Patterns(tuple(literals), tuple(regexes), replacement)
    require(ids or patterns.rules, "Specify at least one turn or pattern")
    ledger = None
    if project_root is not None:
        project = pg.local(project_root, directory=True, existing=True)
        ledger = pg.local(project / ".memweave" / backup_ops.LEDGER)
    return _run(target, lambda db, names: _redact_plan(db, names, scope, ids, patterns, ledger),
                apply, backup_out, vacuum, redact=True)
