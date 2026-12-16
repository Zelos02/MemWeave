"""Gate 2. Synthetic local Git objects avoid any dependency on an existing checkout."""
import builtins
import hashlib
import os
import sqlite3
import subprocess
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.cli_decisions import project_state
from memweave.config import Settings
from memweave.core.anchor_verify import verify_anchors
from memweave.git_probe import git_probe
from memweave.schemas import RepoState
from test_mcp_http import SCOPE, call


def repository(root, files=None):
    """Install a tiny, fixed Git fixture with a directly materialized object database."""
    root.mkdir(exist_ok=True)
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=root, check=True,
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    git("init", "-q", "--object-format=sha1")

    def obj(kind, body):
        raw = f"{kind} {len(body)}\0".encode() + body
        oid = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        target = root / ".git" / "objects" / oid[:2] / oid[2:]
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(zlib.compress(raw))
        return oid

    def snapshot(files):
        tree = obj("tree", b"".join(b"100644 " + name.encode() + b"\0" + bytes.fromhex(obj("blob", content))
                                    for name, content in sorted(files.items())))
        who = "Probe <probe@example.invalid> 1600000000 +0000"
        oid = obj("commit", f"tree {tree}\nauthor {who}\ncommitter {who}\n\nfixture\n".encode())
        (root / ".git" / "HEAD").write_text(oid + "\n", encoding="ascii", newline="\n")
        git("read-tree", "--reset", "-u", tree)
        return oid

    return snapshot(files or {"app.py": b"original\n"}), snapshot, git


@pytest.mark.parametrize("state,reasons", [
    ({}, []),
    ({"current_commit": "b"*40}, ["commit_moved"]),
    ({"current_commit": "b"*40, "changed_paths": []}, []),
    ({"current_commit": "b"*40, "changed_paths": ["other"], "file_hashes": {"main.py": "same"}}, []),
    ({"changed_paths": ["main.py"]}, ["path_changed:main.py"]),
    ({"file_hashes": {"main.py": None}}, ["file_missing:main.py"]),
    ({"file_hashes": {"main.py": "different"}}, ["snippet_changed:main.py"]),
    ({"file_hashes": {"other.py": None}}, []),
])
def test_pure_comparison(monkeypatch, state, reasons):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected IO")

    anchor = {"rel_path": "main.py", "commit_sha": "a"*40, "snippet_hash": "same"}
    with monkeypatch.context() as mp:
        mp.setattr(builtins, "open", forbidden)
        mp.setattr(Path, "open", forbidden)
        mp.setattr(os, "stat", forbidden)
        mp.setattr(subprocess, "Popen", forbidden)
        result = verify_anchors([anchor, anchor], RepoState(**state))
    assert result["reasons"] == reasons and result["needs_reverify"] is bool(reasons)
    assert verify_anchors([{"commit_sha": "a"*40}], RepoState(
        current_commit="b"*40, changed_paths=[]))["reasons"] == ["commit_moved"]


def test_git_changes_and_unrelated_head(tmp_path):
    first, snapshot, git = repository(tmp_path)
    anchor = {"rel_path": "app.py", "commit_sha": first}
    new = snapshot({"app.py": b"original\n", "other": b"new\n"})
    index = tmp_path / ".git" / "index"
    before = index.read_bytes()
    state = git_probe(tmp_path, [anchor])
    assert state["current_commit"] == new and state["changed_paths"] == []
    assert index.read_bytes() == before
    assert verify_anchors([anchor], RepoState(**state))["verification"] == "OK"
    source = tmp_path / "app.py"
    source.write_bytes(b"dirty edit\n")
    assert git_probe(tmp_path, [anchor])["changed_paths"] == ["app.py"]
    git("add", "app.py")
    assert git_probe(tmp_path, [anchor])["changed_paths"] == ["app.py"]
    git("mv", "app.py", "renamed.py")
    both = [anchor, {"rel_path": "renamed.py", "commit_sha": first}]
    state = git_probe(tmp_path, both)
    assert state["changed_paths"] == ["app.py", "renamed.py"] and state["file_hashes"] == {"app.py": None}
    (tmp_path / "new file.py").write_bytes(b"untracked")
    assert "new file.py" in git_probe(tmp_path, [{"rel_path": "new file.py"}])["changed_paths"]
    unknown = dict(anchor, commit_sha="f"*40)
    result = verify_anchors([unknown], RepoState(**git_probe(tmp_path, [unknown])))
    assert "commit_moved" in result["reasons"] and "path_changed:app.py" in result["reasons"]


def test_missing_base_does_not_hide_other_commits(tmp_path):
    base, snapshot, _ = repository(tmp_path)
    head = snapshot({"app.py": b"changed in history\n"})
    old = {"rel_path": "app.py", "commit_sha": base}
    current = dict(old, commit_sha=head)
    missing = dict(old, commit_sha="0" * 40)
    state = RepoState(**git_probe(tmp_path, iter([missing, old, current])))
    assert verify_anchors([old], state)["reasons"] == ["path_changed:app.py"]
    assert verify_anchors([current], state)["verification"] == "OK"
    assert verify_anchors([missing], state)["reasons"] == ["commit_moved"]


def test_non_git_project_skips_sqlite_even_with_existing_database(tmp_path, monkeypatch):
    database = tmp_path / "memweave.sqlite3"
    database.touch()
    assert not (tmp_path / ".git").exists()

    def forbidden(*args, **kwargs):
        pytest.fail("Git state collection opened a database outside a Git project")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    assert project_state(tmp_path, database, SCOPE) == {}


def test_missing_git_and_invalid_paths(tmp_path, monkeypatch):
    assert git_probe(tmp_path) == {}
    (tmp_path / ".git").mkdir()
    calls = []

    def unavailable(*a, **kw):
        calls.append(kw["timeout"])
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", unavailable)
    assert git_probe(tmp_path, [{"rel_path": "../oops"}]) == {} and not calls
    assert git_probe(tmp_path, [{"commit_sha": "--help"}]) == {} and not calls
    assert git_probe(tmp_path) == {} and 0 < calls[0] <= 2


def test_server_only_uses_caller_evidence(tmp_path, monkeypatch):
    app = create_app(Settings(mode="local", sqlite_path=tmp_path / "a.db"), start_worker=False)
    with TestClient(app) as client:
        event = call(client, "ingest_agent_event", dict(SCOPE, content="topazmarker decision",
                     memory_type="decision", expected_version=0, slot_key="build",
                     code_anchors={"paths": ["main.py"], "snippet_hash": "same"}))

        def forbidden(*args, **kwargs):
            pytest.fail("Server attempted to inspect client files or run Git")

        with monkeypatch.context() as mp:
            mp.setattr(subprocess, "Popen", forbidden)
            mp.setattr(Path, "open", forbidden)
            mp.setattr(builtins, "open", forbidden)
            query = dict(SCOPE, query="topazmarker", file_hashes={"main.py": "changed"})
            packet = call(client, "recall_context", query)
            result = call(client, "search_memory", query)
        assert packet["needs_reverify"] and "[NEEDS_REVERIFY: snippet_changed:main.py" in packet["context_markdown"]
        assert result["memories"][0]["needs_reverify"] and result["memories"][0]["content"] == "topazmarker decision"
        source = call(client, "get_source_turn", dict(SCOPE, turn_id=event["source_turn"]["turn_id"]))
        assert source["content"] == "topazmarker decision"
        clean = call(client, "recall_context", dict(SCOPE, query="topazmarker", changed_paths=[]))
        assert "NEEDS_REVERIFY" not in clean["context_markdown"]
