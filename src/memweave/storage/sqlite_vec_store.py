"""Transactional sqlite-vec indexes. The authority owns the SQLite file and all visibility decisions."""
import json
import math
import sqlite3
import struct
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from memweave.schemas import EpisodeVectorHit, SceneVectorHit, TurnVectorHit, VectorHit

_KINDS = {"memory": VectorHit, "turn": TurnVectorHit, "episode": EpisodeVectorHit, "scene": SceneVectorHit}


def _load(db):
    try:
        import sqlite_vec
        db.enable_load_extension(True)
        try:
            sqlite_vec.load(db)
        finally:
            db.enable_load_extension(False)
    except (ImportError, OSError, AttributeError, sqlite3.Error) as exc:
        raise RuntimeError("Install memweave-ai[sqlite-vec] or memweave-ai[local-embed] and use SQLite with loadable extensions.") from exc


def _key(*parts):
    # Unambiguous, including delimiters, embedded NULs and Unicode.
    return json.dumps(parts, separators=(",", ":"))


def _fields(obj):
    return (_key(obj.tenant_id, obj.user_id), _key(obj.project_id), _key(obj.task_id), _key(obj.session_id))


def _filters(kind, scope, visibilities=None):
    owner, project, task, session = _fields(scope)
    task_filter = ("owner=? AND project=? AND task=?", (owner, project, task))
    if kind != "memory":
        yield task_filter
        return
    if visibilities is None or "user" in visibilities:
        yield "owner=? AND visibility='user'", (owner,)
    if visibilities is None or "task" in visibilities:
        yield task_filter[0] + " AND visibility='task'", task_filter[1]
    if visibilities is None or "session" in visibilities:
        yield task_filter[0] + " AND visibility='session' AND session=?", (*task_filter[1], session)


class SQLiteVecStore:
    """One model space per file. Every collection replacement is a single SQLite transaction."""

    def __init__(self, path: Path | str, dimension: int | None = None, *, fingerprint: str = "manual"):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        self._lock = RLock()
        self.fingerprint = fingerprint
        self._db = sqlite3.connect(self.path, timeout=15, check_same_thread=False, isolation_level=None)
        try:
            _load(self._db)
            with self._transaction() as db:
                db.execute("CREATE TABLE IF NOT EXISTS mw_vec_meta (id INTEGER PRIMARY KEY CHECK(id=1), "
                           "dim INTEGER NOT NULL, fingerprint TEXT NOT NULL)")
                dim = self._check(db, dimension)
                if dim is not None:
                    for kind in _KINDS:
                        ddl = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (f"mw_vec_{kind}",)).fetchone()
                        if not ddl or f"embedding FLOAT[{dim}]" not in ddl[0]:
                            raise ValueError("Stored vec0 dimension differs from metadata. Rebuild a clean copy.")
        except BaseException:
            self.close()
            raise

    @property
    def dimension(self):
        # A first write can be committed or rolled back on the authority's connection.
        with self._lock:
            return self._check(self._db, None)

    def _check(self, db, dim):
        row = db.execute("SELECT dim,fingerprint FROM mw_vec_meta WHERE id=1").fetchone()
        if row:
            if row[1] != self.fingerprint or (dim is not None and dim != row[0]):
                raise ValueError("Vector model fingerprint or dimension changed. Back up SQLite and rebuild in a clean copy.")
            return row[0]
        if dim is None:
            return None
        if type(dim) is not int or not 1 <= dim <= 8192:
            raise ValueError("Invalid vector dimension")
        db.execute("INSERT INTO mw_vec_meta VALUES(1,?,?)", (dim, self.fingerprint))
        for kind in _KINDS:
            db.execute(f"CREATE VIRTUAL TABLE mw_vec_{kind} USING vec0("
                       "id TEXT PRIMARY KEY,owner TEXT PARTITION KEY,project TEXT,task TEXT,session TEXT,"
                       f"visibility TEXT,version INTEGER,embedding FLOAT[{dim}] distance_metric=cosine,chunk_size=128)")
        return dim

    @contextmanager
    def _transaction(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            with self._db:
                yield self._db

    @staticmethod
    def _blob(vector, dim):
        if len(vector) != dim or not dim:
            raise ValueError("Unexpected vector dimension")
        try:
            blob = struct.pack(f"<{dim}f", *vector)
        except (OverflowError, struct.error) as exc:
            raise ValueError("Invalid float32 vector") from exc
        norm = math.hypot(*struct.unpack(f"<{dim}f", blob))
        if not 1e-18 < norm < 1e18:
            raise ValueError("The cosine vector must be nonzero and finite")
        return blob

    def _put(self, db, kind, entries, dimension=None, *, replace=False):
        rows = list(entries)
        if dimension is None and rows:
            dimension = len(rows[0][1])
        dim = self._check(db, dimension)
        if dim is None:
            return 0
        table = f"mw_vec_{kind}"
        if replace:
            db.execute(f"DELETE FROM {table}")
        for obj, vector in rows:
            key = getattr(obj, kind + "_id")
            blob = self._blob(vector, dim)
            if not replace:
                db.execute(f"DELETE FROM {table} WHERE id=?", (key,))
            db.execute(f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?)",
                       (key, *_fields(obj), getattr(obj, "visibility", "task"), getattr(obj, "version", 0), blob))
        return len(rows)

    def write_source(self, db, turn, memory, vectors):
        """Join an existing authority transaction, without nesting or committing it."""
        if not db.in_transaction:
            raise RuntimeError("An active authority transaction is required")
        _load(db)
        self._put(db, "turn", [(turn, vectors[0])])
        self._put(db, "memory", [(memory, vectors[-1])])

    def write_observation(self, db, memories, scene, embeddings):
        if not db.in_transaction:
            raise RuntimeError("An active authority transaction is required")
        _load(db)
        if memories:
            self._put(db, "memory", [(m, embeddings[m.content]) for m in memories])
        if scene:
            self._put(db, "scene", [(scene, embeddings[scene.content])])

    def write_turn(self, db, turn, vector):
        if not db.in_transaction:
            raise RuntimeError("An active authority transaction is required")
        _load(db)
        self._put(db, "turn", [(turn, vector)])

    def replace_authority(self, memories, turns):
        # Reserve the writer before snapshotting authoritative rows. Readers continue in WAL.
        with self._transaction() as db:
            return sum(self._put(db, kind, rows(), replace=True)
                       for kind, rows in (("memory", memories), ("turn", turns)))

    def _write(self, kind, rows, dimension=None, *, replace=False):
        with self._transaction() as db:
            return self._put(db, kind, rows, dimension, replace=replace)

    def _search(self, kind, scope, vector, limit, *, visibilities=None):
        if limit <= 0:
            return []
        with self._lock, self._db as db:
            db.execute("BEGIN")
            dim = self._check(db, None)
            if dim is None:
                return []
            if len(vector) == dim and not any(vector):
                return []
            blob = self._blob(vector, dim)
            matches = []
            for where, args in _filters(kind, scope, visibilities):
                # vec0 receives all constraints before constructing its KNN heap.
                sql = (f"SELECT id,version,distance FROM mw_vec_{kind} WHERE {where} "
                       "AND embedding MATCH ? AND k=? ORDER BY distance")
                matches.extend(db.execute(sql, (*args, blob, limit)))
        matches.sort(key=lambda row: (row[2], row[0]))
        return [_KINDS[kind](**{kind + "_id": key}, score=1.0 - distance,
                             **({"version": version} if kind == "memory" else {}))
                for key, version, distance in matches[:limit]]

    def _has(self, kind, scope):
        with self._lock:
            if self._check(self._db, None) is None:
                return False
            filters = _filters(kind, scope) if scope else [("1", ())]
            return any(self._db.execute(f"SELECT 1 FROM mw_vec_{kind} WHERE {where} LIMIT 1", args).fetchone()
                       for where, args in filters)

    def _by_ids(self, db, kind, scope, ids):
        dim = self._check(db, None)
        if not dim:
            return {}
        result = {}
        for key in dict.fromkeys(ids):
            for where, params in _filters(kind, scope):
                row = db.execute(f"SELECT embedding FROM mw_vec_{kind} WHERE id=? AND {where}", (key, *params)).fetchone()
                if row:
                    result[key] = list(struct.unpack(f"<{dim}f", row[0]))
                    break
        return result

    def _get(self, kind, scope, ids):
        with self._lock:
            return self._by_ids(self._db, kind, scope, ids)

    def _delete(self, kind, scope, ids):
        with self._transaction() as db:
            keys = self._by_ids(db, kind, scope, ids)
            db.executemany(f"DELETE FROM mw_vec_{kind} WHERE id=?", ((k,) for k in keys))

    def close(self):
        with self._lock:
            self._db.close()

    def upsert(self, memory, vector):
        self._write("memory", [(memory, vector)])

    def upsert_memories(self, entries):
        return self._write("memory", entries)

    def search_observer_slots(self, scope, vector, limit, visibilities):
        return self._search("memory", scope, vector, limit, visibilities=visibilities)

    def search(self, scope, vector, limit):
        return self._search("memory", scope, vector, limit)

    def rebuild(self, entries, dimension):
        return self._write("memory", entries, dimension, replace=True)

    def has_memory_vectors(self, scope=None):
        return self._has("memory", scope)

    def get_memory_vectors(self, scope, memory_ids):
        return self._get("memory", scope, memory_ids)

    def delete_memories(self, scope, memory_ids):
        self._delete("memory", scope, memory_ids)

    def upsert_turn(self, turn, vector):
        self._write("turn", [(turn, vector)])

    def upsert_turns(self, entries):
        return self._write("turn", entries)

    def search_turns(self, scope, vector, limit):
        return self._search("turn", scope, vector, limit)

    def rebuild_turns(self, entries, dimension):
        return self._write("turn", entries, dimension, replace=True)

    def has_turn_vectors(self, scope=None):
        return self._has("turn", scope)

    def get_turn_vectors(self, scope, turn_ids):
        return self._get("turn", scope, turn_ids)

    def delete_turns(self, scope, turn_ids):
        self._delete("turn", scope, turn_ids)

    def upsert_episode(self, episode, vector):
        self._write("episode", [(episode, vector)])

    def upsert_episodes(self, entries):
        return self._write("episode", entries)

    def search_episodes(self, scope, vector, limit):
        return self._search("episode", scope, vector, limit)

    def rebuild_episodes(self, entries, dimension):
        return self._write("episode", entries, dimension, replace=True)

    def has_episode_vectors(self, scope=None):
        return self._has("episode", scope)

    def get_episode_vectors(self, scope, episode_ids):
        return self._get("episode", scope, episode_ids)

    def delete_episodes(self, scope, episode_ids):
        self._delete("episode", scope, episode_ids)

    def upsert_scene(self, scene, vector):
        self._write("scene", [(scene, vector)])

    def upsert_scenes(self, entries):
        return self._write("scene", entries)

    def search_scenes(self, scope, vector, limit):
        return self._search("scene", scope, vector, limit)

    def rebuild_scenes(self, entries, dimension):
        return self._write("scene", entries, dimension, replace=True)

    def has_scene_vectors(self, scope=None):
        return self._has("scene", scope)

    def get_scene_vectors(self, scope, scene_ids):
        return self._get("scene", scope, scene_ids)

    def delete_scenes(self, scope, scene_ids):
        self._delete("scene", scope, scene_ids)
