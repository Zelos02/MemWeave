"""Isolated ledger fixtures shared by the two sync gates."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import mmap
import os
from pathlib import Path
import subprocess
import sys

import pytest

from memweave import cli_sync, project_runtime
from memweave.schemas import EventDetails, MemoryDraft, Scope
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.sync_files import LOCK
from memweave.sync_ledger import encode


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "项目 one"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("MEMWEAVE_MODE", "openai")
    monkeypatch.setenv("CHAT_THINKING", "invalid")
    return root, project_runtime.project_database(root), Scope(**project_runtime.project_scope(root, agent_id="sync"))


@contextmanager
def store(path):
    with closing(SQLiteRepository(path)) as repo:
        repo.initialize()
        yield repo


def add(repo, scope, slot, text, *, source="human_confirmed", version=0, kind="decision", **extra):
    draft = MemoryDraft(content=text, memory_type=kind, slot_key=slot, expected_version=version,
                        visibility="user" if kind == "preference" else "task")
    return repo.ingest_agent_event(scope, draft, len(text), details=EventDetails(source_type=source, **extra))


def sync(capsys, *args, code=0):
    result = cli_sync.main([*args, "--json"])
    output = capsys.readouterr()
    assert not output.err and result == code, (result, output)
    return json.loads(output.out)


def run(*args, code=0):
    result = subprocess.run([sys.executable, "-B", "-m", "memweave", *map(str, args)],
                            capture_output=True, input=b"{}", timeout=45)
    assert result.returncode == code and not result.stderr, result
    return result.stdout


def lock(root, *items):
    path = root / LOCK
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(encode({item["slot_key"]: item for item in items}))
    return path


def files(path):
    result = {}
    for p in path.parent.glob(path.name + "*"):
        info = p.stat()
        h = sha256()
        if info.st_size:
            with p.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                h.update(data)
        result[p.name] = (h.digest(), info.st_mtime_ns, info.st_size)
    return result


@contextmanager
def linked(parent, link):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(parent), str(link))
    else:
        Path(link).symlink_to(parent, target_is_directory=True)
    try:
        yield
    finally:
        os.rmdir(link) if os.name == "nt" else link.unlink()
