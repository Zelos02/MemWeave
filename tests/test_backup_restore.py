"""Only disposable databases, projects, loopback daemons and deliberately malformed archives."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import io
import json
import mmap
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from threading import Event

import pytest

from memweave import backup_ops as ops, cli_backup, project_runtime, __version__
from memweave.storage.sqlite_store import SQLiteRepository


def cli(capsys, *args, error=False):
    result = cli_backup.main([*map(str, args), "--json"])
    out, err = capsys.readouterr()
    assert not err and result == (2 if error else 0), out
    data = json.loads(out)
    assert ("error" in data) == error
    return data


def make(path, number):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("CREATE TABLE turns(i); PRAGMA user_version=7;")
        with db:
            db.executemany("INSERT INTO turns VALUES (?)", [(i,) for i in range(number)])


def count(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return db.execute("SELECT count(*) FROM turns").fetchone()[0]


@pytest.fixture
def archive(tmp_path, capsys):
    original = tmp_path / "source.db"
    make(original, 12)
    output = tmp_path / "copies" / "snapshot.tar.gz"
    cli(capsys, "backup", "--db-path", original, "--output", output)
    return output


def test_live_wal_online_cli(tmp_path, record_property):
    path = tmp_path / "live #1.db"
    output = tmp_path / "live.tar.gz"
    ready, stop = Event(), Event()

    def writer():
        with closing(sqlite3.connect(path, timeout=15)) as db:
            db.execute("PRAGMA wal_autocheckpoint=0")
            writes = 0
            while not stop.is_set():
                with db:
                    db.execute("INSERT INTO turns VALUES (zeroblob(128))")
                writes += 1
                ready.set()
                stop.wait(0.005)
            return writes

    with closing(sqlite3.connect(path)) as owner, ThreadPoolExecutor(1) as pool:
        assert owner.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        owner.execute("PRAGMA wal_autocheckpoint=0")
        owner.execute("CREATE TABLE turns(payload)")
        owner.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with owner:
            owner.executemany("INSERT INTO turns VALUES (zeroblob(6000))", [()] * 500)
        assert count(path) == 0
        wal, shm = Path(str(path) + "-wal"), Path(str(path) + "-shm")
        prefix = wal.read_bytes()
        live = pool.submit(writer)
        try:
            assert ready.wait(10)
            proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "memweave", "backup",
                                   "--db-path", str(path), "--output", str(output), "--json"],
                                  cwd=tmp_path, capture_output=True, timeout=60, check=True)
        finally:
            stop.set()
        writes = live.result()
        assert writes > 1 and wal.read_bytes().startswith(prefix)
        with shm.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            assert m[:48] == m[48:96]
        total = owner.execute("SELECT count(*) FROM turns").fetchone()[0]
        assert total == 500 + writes and owner.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        with ops.verified(output) as (meta, folder):
            rows = count(folder / ops.DATABASE)
            assert 501 <= rows <= total and rows == meta["table_counts"]["turns"]
            assert meta == json.loads(proc.stdout)["manifest"]
            record_property("wal_snapshot_rows", rows)
            record_property("wal_source_rows", total)
            record_property("wal_commits", writes)


def test_portable_manifest_and_preview(archive, tmp_path, capsys):
    data = cli(capsys, "backup", "verify", archive)["manifest"]
    assert data["memweave_version"] == __version__ and data["schema_user_version"] == 7
    assert data["table_counts"] == {k: 12 if k == "turns" else None for k in ops.TABLES}
    assert not data["has_decisions_lock"] and str(tmp_path) not in str(data)
    with tarfile.open(archive, "r:gz") as a:
        assert a.getnames() == ["manifest.json", "memweave.db"]
        assert all(m.type == tarfile.REGTYPE and m.mode == 0o600 and not m.linkname for m in a)
        assert hashlib.sha256(a.extractfile("memweave.db").read()).hexdigest() == data["db_sha256"]
    dest = tmp_path / "absent" / "restore.db"
    command = ("restore", archive, "--db-path", dest)
    assert cli(capsys, *command, "--dry-run")["action"] == "create" and not dest.parent.exists()
    assert cli(capsys, *command)["pre_restore"] is None and count(dest) == 12
    before = {p: p.read_bytes() for p in dest.parent.iterdir()}
    assert cli(capsys, *command, "--dry-run")["target_table_counts"] == data["table_counts"]
    cli(capsys, *command, error=True)
    assert before == {p: p.read_bytes() for p in dest.parent.iterdir()}


def test_no_clobber_or_partial_publish(archive, tmp_path, capsys, monkeypatch):
    db = tmp_path / "source.db"
    original = archive.read_bytes()
    for invalid in (archive, archive.parent, db, str(db) + "-wal"):
        cli(capsys, "backup", "--db-path", db, "--output", invalid, error=True)
    assert original == archive.read_bytes()
    out = tmp_path / "raced.tar.gz"
    real = ops._publish_new

    def race(staged, target):
        target.write_bytes(b"independent")
        real(staged, target)

    monkeypatch.setattr(ops, "_publish_new", race)
    cli(capsys, "backup", "--db-path", db, "--output", out, error=True)
    assert out.read_bytes() == b"independent"


@pytest.mark.parametrize("broken", [False, True])
def test_force_keeps_safety_copy(archive, tmp_path, capsys, broken):
    dest = tmp_path / "old.db"
    if broken:
        dest.write_bytes(b"not sqlite" * 40)
    else:
        make(dest, 21)
    old = dest.read_bytes()
    for suffix in ("-shm", "-wal"):
        Path(str(dest) + suffix).write_bytes(b"")
    result = cli(capsys, "restore", archive, "--db-path", dest, "--force")
    safety = tmp_path / result["pre_restore"]
    assert ".pre-restore." in safety.name and count(dest) == 12
    assert (safety.read_bytes() == old) if broken else (count(safety) == 21)
    assert not any(p.exists() for p in ops._companions(dest))


def test_force_preserves_uncheckpointed_wal(archive, tmp_path, capsys):
    old = tmp_path / "former.db"
    target = tmp_path / "target.db"
    with closing(sqlite3.connect(old)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE turns(i)")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with db:
            db.execute("INSERT INTO turns VALUES (5)")
        shutil.copyfile(old, target)
        shutil.copyfile(str(old) + "-wal", str(target) + "-wal")
    files = {p: p.read_bytes() for p in tmp_path.glob("target.db*")}
    command = ("restore", archive, "--db-path", target)
    plan = cli(capsys, *command, "--dry-run")
    assert plan["checkpoint_only"] and plan["target_table_counts"]["turns"] == 0
    assert files == {p: p.read_bytes() for p in tmp_path.glob("target.db*")}
    response = cli(capsys, *command, "--force")
    assert count(tmp_path / response["pre_restore"]) == 1 and count(target) == 12
    assert not any(p.exists() for p in ops._companions(target))


@pytest.mark.parametrize("mode", ["local", "fake", "openai"])
def test_explicit_lock_roundtrip(tmp_path, mode, capsys, monkeypatch):
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    path = project_runtime.project_database(tmp_path, mode)
    path.parent.mkdir(parents=True)
    make(path, 7)
    lock = tmp_path / ".memweave" / ops.LEDGER
    lock.parent.mkdir()
    archive = tmp_path / "locked.tar.gz"
    backup = ("backup", "--include-lock", "--mode", mode, "--output", archive)
    cli(capsys, *backup, error=True)
    for raw in (b"{", b"\xff", b'{"a":1,"a":2}', b"[NaN]"):
        lock.write_bytes(raw)
        cli(capsys, *backup, error=True)
        assert not archive.exists()
    original = '{"value":"示例"}\n'.encode()
    lock.write_bytes(original)
    m = cli(capsys, *backup)["manifest"]
    assert m["decisions_lock_sha256"] == hashlib.sha256(original).hexdigest()
    assert m["decisions_lock_bytes"] == len(original)
    restore = ("restore", archive, "--project", tmp_path, "--mode", mode)
    path.unlink()
    lock.write_bytes(b"{}")
    cli(capsys, *restore)
    assert lock.read_bytes() == b"{}" and count(path) == 7
    cli(capsys, *restore, "--force", "--restore-lock")
    assert lock.read_bytes() == original


def test_missing_lock_or_unverified_service_never_swaps(archive, tmp_path, capsys, monkeypatch):
    home = tmp_path / "runtime"
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(home))
    path = project_runtime.project_database(tmp_path)
    path.parent.mkdir(parents=True)
    make(path, 2)
    command = ("restore", archive, "--project", tmp_path, "--force")
    cli(capsys, *command, "--restore-lock", error=True)
    (home / "server.json").write_text("{", "utf8")
    result = cli(capsys, *command, error=True)
    assert "Stop" in result["error"] and count(path) == 2
    assert list(path.parent.iterdir()) == [path]


def test_modified_lock_member_never_installed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "home"))
    path = project_runtime.project_database(tmp_path)
    path.parent.mkdir(parents=True)
    make(path, 8)
    lock = tmp_path / ".memweave" / ops.LEDGER
    lock.parent.mkdir()
    lock.write_bytes(b"[1]")
    saved = tmp_path / "saved.tar.gz"
    cli(capsys, "backup", "--project", tmp_path, "--include-lock", "--output", saved)
    with tarfile.open(saved) as tar:
        data = {m.name: tar.extractfile(m).read() for m in tar}
    data[ops.LEDGER] = b"[2]"
    with tarfile.open(saved, "w:gz") as tar:
        for name, raw in data.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    cli(capsys, "restore", saved, "--project", tmp_path, "--restore-lock", "--force", error=True)
    assert lock.read_bytes() == b"[1]" and list(path.parent.iterdir()) == [path]


def test_active_project_daemon_blocks_restore(archive, tmp_path, capsys, monkeypatch):
    root = tmp_path / "repo"
    runtime = tmp_path / "home"
    launcher = root / "integrations/codex/launcher.py"
    shutil.copytree(Path(__file__).resolve().parents[1] / "integrations/codex", launcher.parent,
                    ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.delenv("MEMWEAVE_PROJECT_HOME", raising=False)
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(runtime))
    monkeypatch.setenv("MEMWEAVE_MODE", "local")

    def control(action):
        subprocess.run([sys.executable, "-B", str(launcher), action], cwd=root,
                       check=True, timeout=45, capture_output=True)

    try:
        control("ensure")
        assert project_runtime.discover_running_service(root)
        path = project_runtime.project_database(root)
        before = path.read_bytes()
        result = cli(capsys, "restore", archive, "--project", root, "--force", error=True)
        assert "Stop" in result["error"] and path.read_bytes() == before
        assert not list(path.parent.glob("*.pre-restore.*")) and project_runtime.discover_running_service(root)
    finally:
        if (runtime / "server.json").exists():
            control("stop")


def test_busy_storage_and_failed_install_preserve_previous(tmp_path, archive, capsys, monkeypatch):
    path = tmp_path / "original.db"
    make(path, 4)
    before = path.read_bytes()
    command = ("restore", archive, "--db-path", path, "--force")
    with project_runtime.runtime_mutex(tmp_path):
        result = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "memweave", *map(str, command)],
                                cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 2 and path.read_bytes() == before
    real = ops._inspect

    def failure(p):
        if p == path:
            raise OSError("simulated failure")
        return real(p)

    monkeypatch.setattr(ops, "_inspect", failure)
    cli(capsys, *command, error=True)
    assert path.read_bytes() == before and len(list(tmp_path.glob("*.pre-restore.*"))) == 1


@pytest.mark.parametrize("name", ["//host.invalid/shared", r"\\host.invalid\shared", "file:///example",
                                  "https://example.invalid/file", ".env-test", "folder/../name", "name:stream"])
def test_forbidden_paths(name, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for args in (("backup", "verify", name), ("backup", "--db-path", name, "--output", "new"),
                 ("restore", "archive", "--db-path", name)):
        assert name not in str(cli(capsys, *args, error=True))
    assert not list(tmp_path.iterdir())


def test_bad_options_and_database(tmp_path, capsys):
    db = tmp_path / "bad.db"
    db.write_bytes(b"X" * 4096)
    out = tmp_path / "output"
    for flags in ([], ["--include-lock"], ["--project", tmp_path]):
        cli(capsys, "backup", "--db-path", db, "--output", out, *flags, error=True)
    cli(capsys, "restore", out, "--db-path", db, "--restore-lock", error=True)
    assert list(tmp_path.iterdir()) == [db]
    os.link(db, tmp_path / "alias")
    cli(capsys, "backup", "--db-path", db, "--output", out, error=True)


@pytest.mark.parametrize("kind", ["duplicate", "escape", "absolute", "symlink", "hardlink", "fifo", "device",
                                  "directory", "pax", "extra", "truncated", "missing", "version", "bytes", "rows",
                                  "digest", "flag", "schema", "spoof", "limit", "header", "tail"])
def test_verify_and_both_restore_paths_fail_closed(archive, tmp_path, kind, capsys, monkeypatch):
    with tarfile.open(archive, "r:gz") as a:
        data = {n: a.extractfile(n).read() for n in a.getnames()}
    meta = json.loads(data[ops.MANIFEST])
    if kind == "version":
        meta["format_version"] = True
    if kind == "rows":
        meta["table_counts"]["turns"] += 1
    if kind == "digest":
        meta["db_sha256"] = "0" * 64
    if kind == "bytes":
        meta["db_bytes"] += 1
    if kind == "schema":
        meta["schema_user_version"] += 1
    if kind == "flag":
        meta["has_decisions_lock"] = True
    if kind == "spoof":
        data[ops.DATABASE] = bytes(meta["db_bytes"])
        meta["db_sha256"] = hashlib.sha256(data[ops.DATABASE]).hexdigest()
    if kind == "missing":
        del data[ops.DATABASE]
    if kind == "limit":
        monkeypatch.setenv("MEMWEAVE_BACKUP_MAX_BYTES", "1024")
    data[ops.MANIFEST] = json.dumps(meta).encode()
    if kind == "header":
        data[ops.MANIFEST] += b" " * 1024**2
    with tarfile.open(archive, "w:gz") as tar:
        for name, raw in data.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            if kind == "pax":
                info.pax_headers = {"comment": "unexpected"}
            tar.addfile(info, io.BytesIO(raw))
        types = {"symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE,
                 "device": tarfile.CHRTYPE, "directory": tarfile.DIRTYPE}
        names = {"duplicate": ops.DATABASE, "escape": "../escape", "absolute": "/escape", "extra": "extra"}
        if kind in types or kind in names:
            info = tarfile.TarInfo(names.get(kind, ops.LEDGER))
            info.type = types.get(kind, tarfile.REGTYPE)
            info.size = 2
            tar.addfile(info, io.BytesIO(b"{}"))
    if kind == "truncated":
        archive.write_bytes(archive.read_bytes()[:-6])
    if kind == "tail":
        archive.write_bytes(archive.read_bytes() + b"trailing")
    dest = tmp_path / "dest.db"
    make(dest, 8)
    before = dest.read_bytes()
    cli(capsys, "backup", "verify", archive, error=True)
    for option in ("--dry-run", "--force"):
        cli(capsys, "restore", archive, "--db-path", dest, option, error=True)
    assert dest.read_bytes() == before and not list(tmp_path.glob("*.pre-restore.*"))


def test_real_schema_reopens_after_backup(tmp_path, capsys):
    source = tmp_path / "schema.db"
    repo = SQLiteRepository(source)
    repo.initialize()
    repo.close()
    saved = tmp_path / "schema.tar.gz"
    cli(capsys, "backup", "--db-path", source, "--output", saved)
    target = tmp_path / "restored.db"
    m = cli(capsys, "restore", saved, "--db-path", target)["manifest"]
    assert m["table_counts"]["turns"] == 0 and m["table_counts"]["tasks"] is None
    again = SQLiteRepository(target)
    again.initialize()
    assert not again.iter_turns()
    again.close()
