"""Offline maintenance of a version-9 MemWeave SQLite file. Never initialize a repository."""

from collections import defaultdict, deque
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
import warnings

from . import backup_ops, project_runtime
from .storage.lexical import english_words, index_terms
from .studio_readonly import snapshot

_KINDS = ("turn", "memory", "episode", "scene")
_FTS = ("turns_fts", "turns_stem_fts", "memories_fts", "episodes_fts", "session_scenes_fts")
_RESERVED = ("server.json", backup_ops.LEDGER)
_WARNING = "Run memweave sync export, review Git history and rotate exposed credentials."


class LifecycleError(ValueError):
    """A fixed diagnostic safe for command output."""


def _require(ok, message="Unsafe or unsupported database"):
    if not ok:
        raise LifecycleError(message)


def _local(value, directory=False):
    raw = os.fspath(value)
    parts = re.split(r"[/\\]", raw)
    for part in parts:
        if part in ("", "."):
            continue
        _require(not part.endswith((" ", ".")) and
                 not re.match(r"(?i)^(?:con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)(?:\.|$)", part),
                 "Unsafe local path")
    _require(not (os.name == "nt" and raw.startswith(("\\", "/"))), "Unsafe local path")
    return backup_ops.local(raw, directory=directory)


def match_file(name, stdin):
    """Read a bounded UTF-8 list without exposing filenames or decoding errors."""
    try:
        limit = 1024 * 1024
        if name == "-":
            data = stdin.read(limit + 1)
        else:
            path = _local(name)
            with path.open("rb") as stream:
                data = stream.read(limit + 1).decode("utf-8-sig")
        lines = data.splitlines()
        _require(0 < len(data.encode("utf8")) <= limit and lines and all(lines))
        return lines
    except Exception:
        raise LifecycleError("Invalid match file") from None


@dataclass(frozen=True)
class _Target:
    path: Path
    root: Path | None
    runtime: Path
    ledger: Path | None
    output: Path | None

    def stopped(self):
        for folder in {self.path.parent, self.runtime}:
            _require(not _local(folder / "server.json").exists(), "Stop the service and check server.json")
        if self.root is not None:
            backup_ops._stopped(self.root, self.path)

    def validate(self):
        _require(_local(self.path).is_file() and self.path.stat().st_size >= 100)
        for ext in backup_ops.SIDECARS:
            _local(str(self.path) + ext)
        if self.ledger:
            _local(self.ledger)
        if self.output:
            _require(not _local(self.output).exists(), "Backup destination already exists")


def _target(db_path, project, mode, backup_out):
    _require(mode in project_runtime.MODES and (db_path is None or project is None), "Invalid database selection")
    root = ledger = None
    if db_path is None:
        root = _local("." if project is None else project, directory=True)
        _require(root.is_dir(), "Missing project")
        override = os.environ.get("MEMWEAVE_PROJECT_HOME") or os.environ.get("MEMWEAVE_CODEX_HOME")
        if override:
            _local(override, directory=True)
        runtime = _local(project_runtime.runtime_directory(root), directory=True)
        path = _local(runtime / mode / "memweave.sqlite3")
        ledger = _local(root / ".memweave" / backup_ops.LEDGER)
    else:
        path = _local(db_path)
        runtime = path.parent.parent if path.parent.name in project_runtime.MODES else path.parent
    _require(path.name.casefold() not in _RESERVED and not path.name.lower().endswith(backup_ops.SIDECARS))
    output = _local(backup_out) if backup_out is not None else None
    if output:
        reserved = {path, ledger, *backup_ops._companions(path)}
        _require(output not in reserved and output.name.casefold() not in _RESERVED
                 and not any(p in reserved or p.name.casefold() in _RESERVED for p in output.parents),
                 "Reserved backup destination")
    target = _Target(path, root, runtime, ledger, output)
    target.validate()
    return target


def _ddl(db):
    return dict(db.execute("SELECT name, sql FROM sqlite_schema WHERE type='trigger'"))


def _schema(db):
    _require(db.execute("PRAGMA user_version").fetchone()[0] == 9)
    virtual = dict(db.execute("SELECT name, sql FROM sqlite_schema WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%'"))
    vec = {k for k in _KINDS if "mw_vec_" + k in virtual}
    _require(set(virtual) == set(_FTS) | {"mw_vec_" + k for k in vec})
    _require(all("using fts5" in virtual[n].lower() for n in _FTS))
    _require(all("using vec0" in virtual["mw_vec_" + k].lower() for k in vec))
    for k in _KINDS:
        row = db.execute("SELECT type FROM sqlite_schema WHERE name=?", ("mw_vec_" + k,)).fetchone()
        _require(row is None or k in vec)
    if vec:
        from .storage.sqlite_vec_store import _load
        try:
            _load(db)
        except Exception:
            raise LifecycleError("SQLite vector support is required") from None
    triggers = _ddl(db)
    expected = {}
    schema = Path(__file__).with_name("storage").joinpath("schema.sql").read_text("utf8")
    for name, body in re.findall(r"CREATE TRIGGER IF NOT EXISTS (\w+)(.*?END);", schema, re.S):
        expected[name] = "CREATE TRIGGER " + name + body
    for action in ("UPDATE", "DELETE"):
        name = "tool_results_no_" + action.lower()
        expected[name] = (f"CREATE TRIGGER {name} BEFORE {action} ON tool_results "
                          "BEGIN SELECT RAISE(ABORT, 'Archived tool results are append-only'); END")
    _require(set(triggers) == set(expected) and all(
        triggers[n].replace("CREATE TRIGGER IF NOT EXISTS ", "CREATE TRIGGER ", 1).split() == sql.split()
        for n, sql in expected.items()),
             "Invalid database triggers")
    return triggers, vec


def _check(db, triggers):
    _require(_ddl(db) == triggers, "Trigger check failed")
    _require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "Foreign key check failed")
    for test in ("quick_check", "integrity_check"):
        _require([row[0] for row in db.execute("PRAGMA " + test).fetchmany(2)] == ["ok"], "Integrity check failed")


def _indexes(db, *, redact):
    # Contentless FTS cannot recover old tokens from a DELETE or rebuild command.
    db.execute("INSERT INTO turns_stem_fts(turns_stem_fts) VALUES ('delete-all')")
    db.executemany("INSERT INTO turns_stem_fts(rowid, words) VALUES (?, ?)", (
        (seq, " ".join(english_words(text))) for seq, text in db.execute("SELECT turn_seq, content FROM turns")
    ))
    if not redact:
        return
    # Discard obsolete FTS segments too, including deleted terms still held in shadow tables.
    for name in _FTS:
        if name != "turns_stem_fts":
            db.execute(f"DELETE FROM {name}")
    db.executemany("INSERT INTO turns_fts(rowid,turn_id,lexemes,identifiers) VALUES (?,?,?,?)", (
        (seq, tid, *index_terms(text)) for seq, tid, text in db.execute("SELECT turn_seq,turn_id,content FROM turns")
    ))
    db.executemany("INSERT INTO memories_fts(memory_id,lexemes,identifiers) VALUES (?,?,?)", (
        (mid, *index_terms(f"{text} {slot or ''}")) for mid, text, slot in db.execute(
            "SELECT memory_id,content,slot_key FROM memories WHERE is_tombstone=0 ORDER BY rowid")
    ))
    for table, key in (("episodes", "episode_seq"), ("session_scenes", "scene_seq")):
        db.executemany(f"INSERT INTO {table}_fts(rowid,lexemes,identifiers) VALUES (?,?,?)", (
            (seq, *index_terms(text)) for seq, text in db.execute(f"SELECT {key},content FROM {table}")
        ))
    for name in _FTS:
        if name != "turns_stem_fts":
            db.execute(f"INSERT INTO {name}({name}) VALUES ('rebuild')")


@dataclass
class _Plan:
    report: dict
    rows: dict = field(default_factory=dict)
    vectors: dict = field(default_factory=dict)

    def collect_vectors(self, db, kinds, **ids):
        for kind in _KINDS:
            selected = set(ids.get(kind, ()))
            self.vectors[kind] = set()
            if selected and kind in kinds:
                self.vectors[kind] = {r[0] for r in db.execute(f"SELECT id FROM mw_vec_{kind}") if r[0] in selected}
        self.report["deleted_vectors"] = {k: len(v) for k, v in self.vectors.items()}


def _apply(db, plan, operation, triggers):
    if operation == "gc":
        _delete(db, plan, triggers)
    else:
        _replace(db, plan, triggers)
    for kind, ids in plan.vectors.items():
        if ids:
            db.executemany(f"DELETE FROM mw_vec_{kind} WHERE id=?", ((v,) for v in ids))
            _require(not any(r[0] in ids for r in db.execute(f"SELECT id FROM mw_vec_{kind}")), "Vector removal failed")
    _check(db, triggers)


def _write(target, operation, planner, plan, original):
    path = target.path
    completed = False

    def check_sidecars():
        wal = Path(f"{path}-wal").exists()
        shm = Path(f"{path}-shm").exists()
        _require(wal == shm, "Orphaned SQLite sidecar. Keep offline")
        if completed:
            _require(not wal and not shm, "Changes committed but SQLite sidecars remain. Keep offline")

    def release_exclusive():
        # A read releases the lock without competing for a second write transaction.
        _require(db.execute("PRAGMA locking_mode=NORMAL").fetchone()[0] == "normal",
                 "Could not release exclusive mode. Keep offline")
        db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchall()

    def cleanup(action):
        def on_exit(exc_type, error, traceback):
            try:
                action()
            except (sqlite3.Error, OSError, LifecycleError):
                if error is None:
                    raise
                error.add_note("SQLite maintenance cleanup also failed. Keep offline")
        return on_exit

    with ExitStack() as stack:
        if os.name == "posix":
            import fcntl

            handle = stack.enter_context(path.open("r+b"))
            fcntl.lockf(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB, 512, 0x40000000)
        # LIFO on both commit and rollback: release, close, then inspect.
        stack.push(cleanup(check_sidecars))
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                                         isolation_level=None, timeout=0)))
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA secure_delete=ON")
        # Open the shared WAL index before switching to EXCLUSIVE. Otherwise
        # SQLite can use a private index and leave the backup reader's SHM behind.
        _require(db.execute("PRAGMA locking_mode").fetchone()[0] == "normal")
        version = db.execute("PRAGMA data_version").fetchone()[0]
        db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchall()
        _require(db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone()[0] == "exclusive")
        stack.push(cleanup(release_exclusive))
        db.execute("BEGIN IMMEDIATE")
        try:
            _require(db.execute("PRAGMA data_version").fetchone()[0] == version,
                     "Database changed during maintenance")
            current, kinds = _schema(db)
            _require(current == original and planner(db, kinds) == plan, "Database changed during maintenance")
            target.stopped()
            _apply(db, plan, operation, original)
            db.commit()
        except BaseException:
            db.rollback()
            _require(_ddl(db) == original, "Rollback trigger check failed")
            raise
        try:
            db.execute("VACUUM")
            result = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            _require(tuple(result) in ((0, 0, 0), (0, -1, -1)))
            _check(db, original)
            completed = True
        except Exception:
            raise LifecycleError("Changes committed but cleanup or verification failed. Keep offline") from None


def _run(target, operation, planner, apply, automatic=False):
    path = target.path
    with ExitStack() as locks:
        if apply:
            target.stopped()
            for folder in dict.fromkeys((target.runtime, path.parent)):
                locks.enter_context(project_runtime.runtime_mutex(folder))
            target.stopped()
        target.validate()
        identity = backup_ops._stamp(path)
        before = identity[2]
        with snapshot(path) as reader:
            triggers, vec = _schema(reader)
            _check(reader, triggers)
            plan = planner(reader, vec)
        noop = operation == "gc" and not plan.report["vacuum_only"] and not any(plan.report["deleted"].values())
        backup = None
        if apply and not noop:
            target.stopped()
            target.validate()
            _require(backup_ops._stamp(path) == identity, "Database changed during maintenance")
            backup = target.output
            if automatic:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                backup = _local(path.with_name(f"{path.name}.pre-gc.{stamp}.tar.gz"))
            if backup:
                backup_ops.backup(path, backup)
            _require(backup_ops._stamp(path)[:2] == identity[:2], "Database changed during maintenance")
            target.stopped()
            _write(target, operation, planner, plan, triggers)
        after = path.stat().st_size
        return dict(status="dry_run" if not apply else "noop" if noop else "applied",
                    backup_path=(backup.name if automatic else "[explicit backup]") if backup else None,
                    bytes_before=before, bytes_after=after, bytes_reclaimed=max(0, before - after),
                    integrity_check="ok", foreign_key_check_ok=True, append_only_triggers_ok=True, **plan.report)


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    _require(isinstance(value, datetime) and value.utcoffset() == timedelta(0), "Use an explicit UTC time")
    return value


def _within(row, task, session, prefix=""):
    return ((task is None or row[prefix + "task_id"] == task) and
            (session is None or row[prefix + "session_id"] == session))


def _keys(value):
    result = json.loads(value)
    _require(isinstance(result, list) and all(isinstance(v, str) for v in result))
    return set(result)


def _episode_sources(db, sequences):
    groups = defaultdict(set)
    for eid, tid, seq in db.execute("SELECT episode_id,turn_id,turn_seq FROM episode_turns"):
        groups[eid].update((tid, sequences[seq]))
    for eid, first, last in db.execute("SELECT episode_id,start_turn_seq,end_turn_seq FROM episodes"):
        groups[eid].update((sequences[first], sequences[last]))
    return groups


def _references(db, sequences):
    protected = set()
    for table in ("memories", "memory_sources", "memory_audit_logs"):
        for tid, seq in db.execute(f"SELECT source_turn_id,source_turn_seq FROM {table}"):
            protected.update((tid, sequences[seq]))
    protected.update(r[0] for r in db.execute("SELECT turn_id FROM turn_provenance WHERE source_type='human_confirmed'"))
    protected.update(r[0] for r in db.execute("SELECT source_turn_id FROM tool_results"))
    protected.update(sequences.get(r[0]) for r in db.execute("SELECT last_source_turn_seq FROM core_blocks"))
    for seq, data in db.execute("SELECT covered_until_turn_seq,summary_json FROM session_summaries"):
        protected.add(sequences[seq])
        for key, value in db.execute("SELECT key,atom FROM json_tree(?) WHERE key IN ('source_turn_id','source_turn_seq')",
                                     (data,)):
            protected.add(value if key == "source_turn_id" else sequences[value])
    for row in db.execute("SELECT source_turn_ids FROM entity_dossiers"):
        protected.update(_keys(row[0]))
    return protected


def _gc_plan(db, kinds, cutoff, task, session):
    vacuum = cutoff is None
    rows = {n: set() for n in ("episodes", "consolidation_jobs", "turn_provenance", "entity_edges",
                               "temporal_spans", "turns", "entity_nodes", "session_scenes")}
    counts = dict.fromkeys((*rows, "episode_turns", "turns_fts", "turns_stem_fts", "episodes_fts", "session_scenes_fts"), 0)
    plan = _Plan(dict(deleted=counts, vacuum_only=vacuum, protected_referenced_turns=0), rows)
    if vacuum:
        plan.collect_vectors(db, kinds)
        return plan
    turns = {r["turn_id"]: r for r in db.execute(
        "SELECT turn_id,turn_seq,tenant_id,user_id,project_id,task_id,session_id,created_at,source_turn_ids FROM turns")}
    seq = {r["turn_seq"]: tid for tid, r in turns.items()}

    def old(row):
        return _within(row, task, session) and _utc(row["created_at"]) < cutoff

    eligible = {tid for tid, t in turns.items() if old(t)}
    protected = _references(db, seq)
    for job, tid, source, status, stamp in db.execute(
            "SELECT job_id,turn_id,source_turn_seq,status,created_at FROM consolidation_jobs"):
        # The assistant turn ID and the user source sequence refer to different turns.
        source_id = seq[source]
        if (status == "done" and _utc(stamp) < cutoff and _within(turns[tid], task, session)
                and _within(turns[source_id], task, session)):
            rows["consolidation_jobs"].add(job)
        else:
            protected.update((tid, source_id))

    # A protected member protects the entire episode, including overlapping episodes.
    members = _episode_sources(db, seq)
    by_turn = defaultdict(set)
    for row in db.execute("SELECT episode_id,task_id,session_id,created_at FROM episodes"):
        eid = row["episode_id"]
        if not old(row):
            protected.update(members[eid])
        for tid in members[eid]:
            by_turn[tid].add(eid)
    queue = deque((turns.keys() - eligible) | protected)
    seen = set()
    while queue:
        tid = queue.popleft()
        if tid in seen or tid not in turns:
            continue
        seen.add(tid)
        queue.extend(_keys(turns[tid]["source_turn_ids"]))
        for eid in by_turn.pop(tid, ()):
            queue.extend(members[eid])
    removed = rows["turns"] = eligible - seen
    plan.report["protected_referenced_turns"] = len(eligible & seen)
    rows["episodes"] = {eid for eid, group in members.items() if group <= removed}
    rows["turn_provenance"] = {r[0] for r in db.execute("SELECT turn_id FROM turn_provenance") if r[0] in removed}
    nodes = set()
    used = set()
    for rid, node, kind, target, source in db.execute(
            "SELECT rowid,entity_id,target_kind,target_id,source_turn_seq FROM entity_edges"):
        if (kind == "turn" and target in removed) or seq[source] in removed:
            rows["entity_edges"].add(rid)
            nodes.add(node)
        else:
            used.add(node)
    for rid, kind, target, source in db.execute("SELECT rowid,target_kind,target_id,source_turn_seq FROM temporal_spans"):
        if (kind == "turn" and target in removed) or seq[source] in removed:
            rows["temporal_spans"].add(rid)
    for nid, task_id in db.execute("SELECT entity_id,task_id FROM entity_nodes"):
        if (nid not in used and (task is None or task == task_id) and (session is None or nid in nodes)):
            rows["entity_nodes"].add(nid)

    def key(r):
        return tuple(r[n] for n in ("tenant_id", "user_id", "project_id", "task_id", "session_id"))

    survivors = turns.keys() - removed
    remaining = {key(r) for tid, r in turns.items() if tid not in removed}
    for scene in db.execute("SELECT * FROM session_scenes"):
        if (_within(scene, task, session) and key(scene) not in remaining
                and not (_keys(scene["source_turn_ids"]) & survivors)
                and (_utc(scene["updated_at"]) < cutoff or _keys(scene["source_turn_ids"]) & removed)):
            rows["session_scenes"].add(scene["scene_id"])
    counts.update({k: len(v) for k, v in rows.items()})
    counts["episode_turns"] = sum(r[0] in rows["episodes"] for r in db.execute("SELECT episode_id FROM episode_turns"))
    counts["turns_fts"] = counts["turns_stem_fts"] = len(removed)
    counts["episodes_fts"] = len(rows["episodes"])
    counts["session_scenes_fts"] = len(rows["session_scenes"])
    plan.collect_vectors(db, kinds, turn=removed, episode=rows["episodes"], scene=rows["session_scenes"])
    return plan


def _delete(db, plan, triggers):
    rows = plan.rows
    if rows["turns"]:
        db.execute("DROP TRIGGER turns_no_delete")
    for table, key in (("episodes", "episode_id"), ("consolidation_jobs", "job_id"),
                       ("turn_provenance", "turn_id"), ("entity_edges", "rowid"), ("temporal_spans", "rowid"),
                       ("turns", "turn_id"), ("entity_nodes", "entity_id"), ("session_scenes", "scene_id")):
        if not rows[table]:
            continue
        if table == "turns":
            db.executemany("DELETE FROM turns_fts WHERE rowid=(SELECT turn_seq FROM turns WHERE turn_id=?)",
                           ((tid,) for tid in rows[table]))
        changed = db.executemany(f"DELETE FROM {table} WHERE {key}=?", ((v,) for v in rows[table]))
        _require(changed.rowcount == len(rows[table]), "Deletion count changed")
    if rows["turns"]:
        _indexes(db, redact=False)
        db.execute(triggers["turns_no_delete"])


def _scope(task, session):
    _require(all(v is None or (isinstance(v, str) and v.strip()) for v in (task, session)), "Invalid scope")


def gc(db_path=None, *, project=None, mode="local", older_than_days=None, before=None, task_id=None, session_id=None,
       vacuum_only=False, apply=False, no_backup=False, backup_out=None):
    """Preview or remove expired, unreferenced activity without changing memory history."""
    try:
        _scope(task_id, session_id)
        _require(all(type(x) is bool for x in (apply, no_backup, vacuum_only)), "Invalid options")
        _require(not (no_backup and backup_out is not None), "Conflicting backup options")
        if vacuum_only:
            _require(all(x is None for x in (older_than_days, before, task_id, session_id)), "Unexpected vacuum filter")
            cutoff = None
        else:
            _require((older_than_days is None) != (before is None), "Select one time threshold")
            if before is not None:
                cutoff = _utc(before)
            else:
                _require(type(older_than_days) is int and older_than_days >= 0, "Invalid age")
                cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
        target = _target(db_path, project, mode, backup_out)
        return _run(target, "gc", lambda db, kinds: _gc_plan(db, kinds, cutoff, task_id, session_id),
                    apply, not no_backup and backup_out is None)
    except LifecycleError:
        raise
    except Exception:
        raise LifecycleError("GC failed. Check the offline database, options and paths") from None


def _regex(source):
    # Limit backtracking without accepting empty matches, lookarounds or references.
    from re import _parser as parser

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        tree = parser.parse(source, 0)
        _require(tree.getwidth()[0] > 0, "Empty regular expression match")
        atoms = {parser.LITERAL, parser.NOT_LITERAL, parser.IN, parser.ANY}
        budget = 0
        variable = False
        for i, (op, value) in enumerate(tree):
            if op in atoms or op == parser.AT:
                budget += 1
                continue
            _require(op in (parser.MAX_REPEAT, parser.MIN_REPEAT), "Unsupported regular expression")
            low, high, inside = value
            _require(len(inside) == 1 and inside[0][0] in atoms, "Unsafe regular expression")
            if high != low:
                _require(not variable and (i == len(tree) - 1 or
                         (i and tree[0][0] == parser.AT) or high <= 256), "Unsafe regular expression")
                variable = True
            budget += low if high == parser.MAXREPEAT else high
        _require(budget <= 4096, "Regular expression too large")
        return re.compile(source)


class _Patterns:
    def __init__(self, literals, regexes, replacement):
        _require(isinstance(replacement, str) and 0 < len(replacement) <= 128 and
                 all(unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in replacement),
                 "Invalid replacement")
        self.replacement = replacement
        self.sources = (*literals, *regexes)
        _require(len(self.sources) <= 256 and all(isinstance(v, str) and 0 < len(v) <= 4096 for v in self.sources)
                 and all(len(v) <= 512 for v in regexes), "Invalid match pattern")
        self.rules = [re.compile(re.escape(v)) for v in literals] + [_regex(v) for v in regexes]
        _require(not self.matches(replacement), "Replacement matches a pattern")

    def matches(self, text):
        return any(rule.search(text) for rule in self.rules)

    def label(self, value):
        if (not isinstance(value, str) or not re.fullmatch(r"[\w./-]{1,128}", value)
                or self.matches(value) or any(v in value for v in self.sources)):
            return "[hidden]"
        return value

    def replace(self, text):
        if not self.rules or not text:
            return text, 0
        # Take the union of overlapping spans from the original. Never expand replacement escapes.
        import heapq

        hits = heapq.merge(*(rule.finditer(text) for rule in self.rules), key=lambda m: m.start())
        output = []
        end = count = 0
        for hit in hits:
            if hit.start() >= end:
                output.extend((text[end:hit.start()], self.replacement))
                count += 1
            end = max(end, hit.end())
        if not count:
            return text, 0
        output.append(text[end:])
        value = "".join(output)
        _require(not self.matches(value), "Replacement creates another match")
        return value, count

    def document(self, text):
        count = 0

        def walk(value):
            nonlocal count
            if isinstance(value, str):
                value, changes = self.replace(value)
                count += changes
            elif isinstance(value, list):
                value = [walk(v) for v in value]
            elif isinstance(value, dict):
                # Keys identify slots and schema fields. Never collapse or rename them.
                _require(not any(self.matches(k) for k in value), "Pattern also matches a structural key")
                value = {k: walk(v) for k, v in value.items()}
            return value

        result = walk(backup_ops._json(text.encode("utf8")))
        if not count:
            return text, 0
        return json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")), count


def _ledger(path, patterns, slots):
    count = 0
    affected = set()
    if path and path.exists():
        data = backup_ops._read_lock(path)
        raw = patterns.replace(data.decode("utf8"))[1]
        decoded = 0

        def visit(value):
            nonlocal decoded
            if isinstance(value, dict):
                slot = value.get("slot_key")
                if isinstance(slot, str) and slot in slots:
                    affected.add(slot)
                for item in value.values():
                    visit(item)
            elif isinstance(value, list):
                for item in value:
                    visit(item)
            elif isinstance(value, str):
                decoded += patterns.replace(value)[1]

        visit(backup_ops._json(data))
        count = max(raw, decoded)
    warning = bool(count or affected)
    return dict(decisions_lock_warning=warning, decisions_lock_match_count=count,
                decisions_lock_affected_slots=sorted(patterns.label(k) for k in affected),
                decisions_lock_action=_WARNING if warning else None)


_FIELDS = {
    "turns": ("turn_id", "content"),
    "memories": ("memory_id", "content", "value_json"),
    "episodes": ("episode_id", "content"),
    "session_scenes": ("scene_id", "title", "content", "summary_json"),
    "entity_dossiers": ("dossier_id", "entity_name", "summary_json"),
    "core_blocks": ("block_id", "content_json"),
    "memory_audit_logs": ("audit_id", "reason"),
    "turn_provenance": ("turn_id", "meta_json"),
    "memory_code_anchors": ("anchor_id", "test_summary"),
}


def _scope_rows(db, table, task, session):
    if task is None and session is None:
        yield from db.execute(f"SELECT * FROM {table}")
        return
    if table == "core_blocks":
        for row in db.execute("SELECT * FROM core_blocks"):
            key = json.loads(row["scope_key"])
            if (isinstance(key, list) and (task is None or len(key) >= 4 and key[3] == task)
                    and (session is None or len(key) >= 5 and key[4] == session)):
                yield row
        return
    if table == "entity_dossiers":
        if session is None:
            yield from db.execute("SELECT * FROM entity_dossiers WHERE task_id=?", (task,))
        return
    source = {
        "turn_provenance": "turn_provenance r JOIN turns s ON s.turn_id=r.turn_id",
        "memory_audit_logs": "memory_audit_logs r JOIN turns s ON s.turn_id=r.source_turn_id",
        "memory_code_anchors": "memory_code_anchors r JOIN memories s ON s.memory_id=r.memory_id",
    }.get(table)
    prefix = "scope_" if table in ("memories", "memory_code_anchors") else ""
    if source:
        query = f"SELECT r.*,s.{prefix}task_id,s.{prefix}session_id FROM {source}"
    else:
        query = f"SELECT * FROM {table}"
    for row in db.execute(query):
        if _within(row, task, session, prefix):
            yield row


def _related(db, ids):
    seq = dict(db.execute("SELECT turn_seq,turn_id FROM turns"))
    memory = set()
    for table in ("memories", "memory_sources"):
        for mid, tid, source in db.execute(f"SELECT memory_id,source_turn_id,source_turn_seq FROM {table}"):
            if tid in ids or seq[source] in ids:
                memory.add(mid)
    episodes = sum(bool(refs & ids) for refs in _episode_sources(db, seq).values())
    scenes = sum(bool(_keys(r[0]) & ids) for r in db.execute("SELECT source_turn_ids FROM session_scenes"))
    return dict(memories=len(memory), episodes=episodes, session_scenes=scenes)


def _redact_plan(db, kinds, target, patterns, ids, task, session):
    slots = set()
    matched_ids = set()
    updates = {n: {} for n in _FIELDS}
    counts = dict.fromkeys(_FIELDS, 0)
    for table, (key, *fields) in _FIELDS.items():
        for row in _scope_rows(db, table, task, session):
            changes = {}
            if table == "turns" and row[key] in ids:
                matched_ids.add(row[key])
                if row["content"] != patterns.replacement:
                    changes["content"] = patterns.replacement
                    counts[table] += 1
            elif table == "turn_provenance" and row[key] in matched_ids:
                if row["meta_json"] is not None:
                    meta = backup_ops._json(row["meta_json"].encode("utf8"))
                    # Idempotent event replay dereferences this internal audit pointer.
                    keep = {}
                    if isinstance(meta, dict) and isinstance(meta.get("audit_id"), str):
                        audit = meta["audit_id"]
                        if db.execute("SELECT 1 FROM memory_audit_logs WHERE audit_id=? AND source_turn_id=?",
                                      (audit, row[key])).fetchone():
                            _require(not patterns.matches(audit), "Match outside editable fields")
                            keep["audit_id"] = audit
                    if meta != keep:
                        changes["meta_json"] = json.dumps(keep, separators=(",", ":"))
                        counts[table] += 1
            elif patterns.rules:
                for name in fields:
                    old = row[name]
                    if old is None:
                        continue
                    transform = patterns.document if name.endswith("_json") else patterns.replace
                    new, count = transform(old)
                    if count:
                        counts[table] += count
                        changes[name] = new
            if changes:
                if table in ("turns", "episodes"):
                    # Conservative offline byte bound. No tokenizer download or inference.
                    changes["token_count"] = len(changes["content"].encode("utf8"))
                if table == "memories" and row["slot_key"]:
                    slots.add(row["slot_key"])
                updates[table][row[key]] = changes
    # Other migrated tables can also retain text. Never claim an unscoped scrub
    # succeeded if it would require editing an archive or an identity column.
    if patterns.rules and task is None and session is None:
        for table, columns in (("tool_results", "content"), ("session_summaries", "summary_json"),
                               ("consolidation_jobs", "last_error"), ("temporal_spans", "anchor_text"),
                               ("entity_nodes", "canonical_name,norm_key"), ("entity_dossiers", "entity_key"),
                               ("memories", "slot_key")):
            for row in db.execute(f"SELECT {columns} FROM {table}"):
                _require(not any(v and patterns.matches(v) for v in row), "Match outside editable fields")
    result = dict(affected_rows={n: len(v) for n, v in updates.items()}, replacements=counts,
                  replacement_count=sum(counts.values()), pattern_count=len(patterns.rules),
                  turn_ids=sorted(patterns.label(k) for k in updates["turns"]),
                  memory_ids=sorted(patterns.label(k) for k in updates["memories"]),
                  affected_slots=sorted(patterns.label(k) for k in slots),
                  related_derived_rows=_related(db, matched_ids),
                  **_ledger(target.ledger, patterns, slots))
    plan = _Plan(result, updates)
    plan.collect_vectors(db, kinds, turn=updates["turns"], memory=updates["memories"],
                         episode=updates["episodes"], scene=updates["session_scenes"])
    return plan


def _replace(db, plan, triggers):
    turns = plan.rows["turns"]
    if turns:
        db.execute("DROP TRIGGER turns_no_update")
    for table, rows in plan.rows.items():
        key = _FIELDS[table][0]
        for identity, values in rows.items():
            assignments = ", ".join(f"{n}=?" for n in values)
            changed = db.execute(f"UPDATE {table} SET {assignments} WHERE {key}=?", (*values.values(), identity))
            _require(changed.rowcount == 1, "Replacement count changed")
    _indexes(db, redact=True)
    if turns:
        db.execute(triggers["turns_no_update"])


def redact(db_path=None, *, project=None, mode="local", turn_ids=(), literals=(), regexes=(), replacement="[REDACTED]",
           task_id=None, session_id=None, apply=False, backup_out=None):
    """Mask matches in all supported text fields. Only explicit requests create plaintext backups."""
    try:
        _scope(task_id, session_id)
        _require(type(apply) is bool)
        _require(all(not isinstance(group, (bytes, str)) for group in (turn_ids, literals, regexes)))
        ids = set(turn_ids)
        _require(all(isinstance(v, str) and v.strip() for v in ids), "Invalid turn selection")
        patterns = _Patterns(tuple(literals), tuple(regexes), replacement)
        _require(ids or patterns.rules, "Specify at least one turn or pattern")
        target = _target(db_path, project, mode, backup_out)

        def planner(db, kinds):
            return _redact_plan(db, kinds, target, patterns, ids, task_id, session_id)

        return _run(target, "redact", planner, apply)
    except LifecycleError:
        raise
    except Exception:
        raise LifecycleError("Redaction failed. Check the offline database, options and paths") from None
