"""SQLite online snapshots and offline restore. Archives are private, unsigned data."""

from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time

from . import __version__, project_runtime
from .cli_model import safe_path

MANIFEST = "manifest.json"
DATABASE = "memweave.db"
LEDGER = "decisions.lock.json"
TABLES = ("turns", "memories", "memory_audit_logs", "session_scenes", "entity_dossiers", "episodes", "tasks")
SIDECARS = ("-wal", "-shm", "-journal")
MIB = 1024 * 1024
LOCK_LIMIT = 16 * MIB


class BackupError(ValueError):
    """A constant, safe diagnostic for the CLI."""


def _require(condition, message="Invalid or damaged backup"):
    if not condition:
        raise BackupError(message)


def _limit():
    size = int(os.environ.get("MEMWEAVE_BACKUP_MAX_BYTES", 2 * 1024**3))
    _require(size > 0, "Invalid backup size limit")
    return size


def local(value, *, directory=False):
    """Check spelling before any filesystem access, then check each ancestor."""
    raw = str(value)
    drive, name = os.path.splitdrive(raw)
    if (not raw or re.match(r"^[\\/]{2}", raw) or ":" in name
            or (drive and not os.path.isabs(raw)) or (not directory and raw.endswith(("/", "\\")))
            or any(part.casefold().startswith(".env") for part in re.split(r"[\\/]", raw))
            or (os.name == "nt" and ((os.path.isreserved(raw) if hasattr(os.path, "isreserved")
                                      else Path(raw).is_reserved()) or any(
                p.endswith((".", " ")) for p in Path(raw).parts if p != ".")))):
        raise BackupError("Use a safe local path")
    path = safe_path(raw)
    _require(not path.exists() or path.is_dir() == directory, "Invalid local path")
    return path


def _companions(path):
    return [local(str(path) + ext) for ext in SIDECARS]


def _stamp(path):
    try:
        info = local(path).stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _json(raw):
    def number(text):
        value = float(text)
        _require(math.isfinite(value))
        return value

    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_float=number, parse_constant=number)


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _read_lock(path):
    before = _stamp(path)
    _require(before is not None, "Missing decisions lock")
    with path.open("rb") as f:
        data = f.read(LOCK_LIMIT + 1)
    _require(len(data) == before[2] <= LOCK_LIMIT and before == _stamp(path), "Invalid decisions lock")
    _json(data)
    return data


@contextmanager
def _reader(path, *, live=False):
    uri = path.as_uri() + ("?mode=ro" if live else "?mode=ro&immutable=1")
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        yield db


def _snapshot(source, dest):
    # Pin the end mark before stepping backup. Continuous writers cannot restart it.
    last_progress = time.monotonic()

    def progress(status, remaining, total):
        nonlocal last_progress
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if time.monotonic() - last_progress > 15:
                raise BackupError("Database is busy")
        else:
            last_progress = time.monotonic()

    with _reader(source, live=True) as db, closing(sqlite3.connect(dest)) as copy:
        db.execute("BEGIN")
        db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        db.backup(copy, pages=256, progress=progress, sleep=0.05)


def _counts(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    return {name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] if name in tables else None
            for name in TABLES}


def _inspect(path):
    with path.open("rb") as f:
        _require(f.read(16) == b"SQLite format 3\x00", "Invalid SQLite database")
    with _reader(path) as db:
        for check in ("quick_check", "integrity_check"):
            _require(db.execute("PRAGMA " + check).fetchmany(2) == [("ok",)], "SQLite integrity check failed")
        return dict(integrity_check="ok", schema_user_version=db.execute("PRAGMA user_version").fetchone()[0],
                    table_counts=_counts(db))


def _manifest(database, lock):
    data = dict(format_version=1, memweave_version=__version__, created_at=datetime.now(UTC).isoformat(),
                backend="sqlite", db_file=DATABASE, db_sha256=_digest(database), db_bytes=database.stat().st_size,
                has_decisions_lock=lock is not None, **_inspect(database))
    if lock is not None:
        data.update(decisions_lock_sha256=hashlib.sha256(lock).hexdigest(), decisions_lock_bytes=len(lock))
    return data


def _publish_new(staged, target):
    # os.replace would silently destroy an archive created by a concurrent process.
    _require(_stamp(target) is None, "Destination already exists")
    _sync(staged)
    if os.name == "nt":
        os.rename(staged, target)  # Windows fails if target exists.
    else:
        os.link(staged, target)
        staged.unlink()


def _sync(path):
    with path.open("r+b") as f:
        os.fsync(f.fileno())


def _member(archive, name, stream, size):
    info = tarfile.TarInfo(name)
    info.type = tarfile.REGTYPE
    info.mode = 0o600
    info.size = size
    archive.addfile(info, stream)


def backup(source, output, lock_path=None):
    _require(source.is_file() and source.stat().st_size >= 100, "Missing or invalid SQLite database")
    _require(output not in [source, *_companions(source), lock_path] and _stamp(output) is None,
             "Backup destination already exists or is reserved")
    lock = _read_lock(lock_path) if lock_path else None
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local(output.parent, directory=True)) as folder:
        database = Path(folder) / DATABASE
        _snapshot(source, database)
        data = _manifest(database, lock)
        meta = json.dumps(data, sort_keys=True, allow_nan=False).encode()
        _require(len(meta) + data["db_bytes"] + len(lock or b"") <= _limit(), "Backup size limit exceeded")
        staged = Path(folder) / "archive"
        with staged.open("xb") as f, gzip.GzipFile(filename="", fileobj=f, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
                _member(archive, MANIFEST, io.BytesIO(meta), len(meta))
                with database.open("rb") as db:
                    _member(archive, DATABASE, db, data["db_bytes"])
                if lock is not None:
                    _member(archive, LEDGER, io.BytesIO(lock), len(lock))
        staged.chmod(0o600)
        _publish_new(staged, output)
    return dict(status="backed_up", manifest=data)


def _unpack(archive, folder):
    """Parse physical records. Even hidden PAX/GNU metadata must fit the allowlist."""
    limit = _limit()
    caps = {MANIFEST: MIB, LEDGER: LOCK_LIMIT, DATABASE: limit}
    seen = {}
    zeros = bytes(512)
    with gzip.open(archive, "rb") as stream:
        while True:
            header = stream.read(512)
            _require(len(header) == 512)
            if header == zeros:
                _require(stream.read(512) == zeros)
                tail = stream.read(tarfile.RECORDSIZE + 1)
                _require(len(tail) <= tarfile.RECORDSIZE and len(tail) % 512 == 0 and not any(tail))
                break
            entry = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
            name = entry.name
            _require(name in caps and name not in seen and not entry.linkname
                     and entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                     and header[:100] == name.encode().ljust(100, b"\0")
                     and not any(header[345:500]) and 0 < entry.size <= min(limit, caps[name]))
            limit -= entry.size
            digest = hashlib.sha256()
            remaining = entry.size
            with (folder / name).open("xb") as out:
                while remaining:
                    chunk = stream.read(min(MIB, remaining))
                    _require(chunk)
                    digest.update(chunk)
                    out.write(chunk)
                    remaining -= len(chunk)
            seen[name] = (entry.size, digest.hexdigest())
            padding = (-entry.size) % 512
            _require(stream.read(padding) == bytes(padding))
    _require({MANIFEST, DATABASE} <= seen.keys())
    return seen


def _verify(archive, folder):
    members = _unpack(archive, folder)
    data = _json((folder / MANIFEST).read_bytes())
    _require(isinstance(data, dict))
    version, stamp = data.get("memweave_version"), data.get("created_at")
    _require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version))
    _require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", stamp))
    datetime.fromisoformat(stamp)
    expected = dict(format_version=1, memweave_version=version, created_at=stamp, backend="sqlite", db_file=DATABASE,
                    db_bytes=members[DATABASE][0], db_sha256=members[DATABASE][1], has_decisions_lock=LEDGER in members,
                    **_inspect(folder / DATABASE))
    if LEDGER in members:
        _read_lock(folder / LEDGER)
        expected.update(decisions_lock_bytes=members[LEDGER][0], decisions_lock_sha256=members[LEDGER][1])
    # JSON equality also distinguishes true, 1 and 1.0.
    _require(json.dumps(data, sort_keys=True) == json.dumps(expected, sort_keys=True))
    return expected


@contextmanager
def verified(archive):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        yield _verify(archive, folder), folder


def _stopped(root, database):
    if root is not None:
        descriptor = local(database.parent.parent / "server.json")
        _require(not project_runtime.discover_running_service(root, None) and not descriptor.exists(),
                 "Stop the MemWeave service and verify server.json before restoring")


def _safety_copy(path, temp, handle):
    """Recover any committed WAL on a private replica. Never checkpoint the target."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    safety = path.with_name(f"{path.name}.pre-restore.{stamp}.db")
    _require(_stamp(safety) is None, "Pre-restore snapshot already exists")
    replica = temp / "replica"
    if handle is None:
        shutil.copyfile(path, temp / "original")
    else:
        with (temp / "original").open("xb") as original:
            shutil.copyfileobj(handle, original)
    (temp / "original").chmod(0o600)
    shutil.copyfile(temp / "original", replica)
    for suffix in ("-wal", "-journal"):
        old = local(str(path) + suffix)
        if old.exists():
            shutil.copyfile(old, str(replica) + suffix)
    staged = temp / "safety"
    try:
        _require(replica.stat().st_size >= 100, "Invalid SQLite database")
        _snapshot(replica, staged)
        _inspect(staged)
    except (sqlite3.DatabaseError, BackupError) as exc:
        if isinstance(exc, sqlite3.DatabaseError) and (getattr(exc, "sqlite_errorcode", 0) & 255) not in (
                sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_FORMAT, sqlite3.SQLITE_ERROR):
            raise
        if isinstance(exc, BackupError) and str(exc) == "Database is busy":
            raise
        # Keep the original bytes, even when SQLite cannot interpret them.
        shutil.copyfile(temp / "original", staged)
        for suffix in ("-wal", "-journal"):
            old = local(str(path) + suffix)
            if old.exists():
                copy = temp / ("safety" + suffix)
                shutil.copyfile(old, copy)
                copy.chmod(0o600)
                _publish_new(copy, local(str(safety) + suffix))
    staged.chmod(0o600)
    _publish_new(staged, safety)
    return safety


def _install(path, folder, meta, root, lock, force):
    sides = _companions(path)
    states = {item: _stamp(item) for item in [path, *sides]}
    exists = states[path] is not None
    _require(not exists or force, "Target exists. Use --force to save a safety snapshot and replace it")
    _require(exists or not any(states.values()), "Orphaned SQLite companion files")
    lock_stamp = _stamp(lock) if lock else None
    with ExitStack() as stack:
        handle = None
        if exists and os.name == "posix":
            # SQLite's file-lock range also guards non-project processes on Unix.
            import fcntl

            handle = stack.enter_context(path.open("r+b"))
            fcntl.lockf(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB, 512, 0x40000000)
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=path.parent)))
        staged = temp / "replacement"
        shutil.copyfile(folder / DATABASE, staged)
        staged.chmod(0o600)
        _sync(staged)
        _require(_digest(staged) == meta["db_sha256"])
        if lock:
            lock.parent.mkdir(parents=True, exist_ok=True)
            ledger = Path(stack.enter_context(tempfile.TemporaryDirectory(
                dir=local(lock.parent, directory=True)))) / LEDGER
            shutil.copyfile(folder / LEDGER, ledger)
            ledger.chmod(0o600)
            _sync(ledger)
            _require(_digest(ledger) == meta["decisions_lock_sha256"])
        safety = _safety_copy(path, temp, handle) if exists else None
        _stopped(root, path)
        _require(all(_stamp(p) == state for p, state in states.items()), "Target changed during restore")
        moved = []
        installed = False
        try:
            for p in sides:
                if states[p] is not None:
                    saved = temp / p.name
                    os.replace(p, saved)
                    moved.append((saved, p))
            if exists:
                os.replace(staged, path)
            else:
                _publish_new(staged, path)
            installed = True
            _inspect(path)
            if lock:
                _require(_stamp(lock) == lock_stamp, "Decisions lock changed during restore")
                if lock_stamp is None:
                    _publish_new(ledger, lock)
                else:
                    os.replace(ledger, lock)
        except BaseException:
            if installed:
                if safety:
                    os.replace(temp / "original", path)
                else:
                    path.unlink()
            for saved, original in reversed(moved):
                os.replace(saved, original)
            raise
        return safety


def restore(archive, path, *, root=None, lock=None, dry_run=False, force=False):
    sides = _companions(path)
    _require(archive not in [path, *sides, lock] and (not lock or lock not in [path, *sides]), "Conflicting paths")
    with verified(archive) as (meta, folder):
        _require(not lock or meta["has_decisions_lock"], "Archive contains no decisions lock")
        exists = path.is_file()
        if dry_run:
            current = None
            if exists:
                try:
                    with _reader(path) as db:
                        current = _counts(db)
                except sqlite3.DatabaseError:
                    pass
            return dict(status="dry_run", action="overwrite" if exists else "create", target_exists=exists,
                        checkpoint_only=sides[0].exists(), target_table_counts=current,
                        archive_table_counts=meta["table_counts"], manifest=meta, restore_lock=bool(lock))
        _require(not exists or force, "Target exists. Use --force to save a safety snapshot and replace it")
        _stopped(root, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with ExitStack() as locks:
            if root is not None:
                locks.enter_context(project_runtime.runtime_mutex(local(path.parent.parent, directory=True)))
            locks.enter_context(project_runtime.runtime_mutex(local(path.parent, directory=True)))
            _stopped(root, path)
            safety = _install(path, folder, meta, root, lock, force)
        return dict(status="restored", manifest=meta, restored_lock=bool(lock),
                    pre_restore=safety.name if safety else None)
