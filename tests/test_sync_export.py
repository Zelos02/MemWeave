"""Probe 1. Real local ledgers, active WAL, privacy and deterministic publication."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

import pytest

from memweave import cli_sync, project_runtime, sync_files
from memweave.schemas import Scope
from memweave.sync_files import LOCK, VIEW
from memweave.sync_ledger import entry
from sync_cases import add, files, linked, lock, project, run, store, sync  # noqa: F401


def test_empty_diff_and_preview(project, capsys):
    root, path, _ = project
    report = json.loads(run("sync", "diff", "--json"))
    assert report["exists"] is report["lock_exists"] is False and not any(report["counts"].values())
    assert sync(capsys, "export", "--markdown")["status"] == "preview"
    assert not list(root.iterdir()) and not path.parent.parent.exists()
    p = lock(root, entry("engine", "Jade"))
    before = files(p)
    assert sync(capsys, "export", "--apply", code=2)["error"] == "missing_database"
    assert files(p) == before and not path.parent.parent.exists()


def test_two_projects_identical_projection(project, capsys, monkeypatch):
    first, path, _ = project
    bodies = []
    for n, root in enumerate([first, first.parent / "second"]):
        root.mkdir(exist_ok=True)
        monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(first.parent / ("runtime-" + str(n))))
        path = project_runtime.project_database(root)
        scope = Scope(**project_runtime.project_scope(root, agent_id=f"writer{n}"))
        with store(path) as repo:
            for name in ("fact", "task_state", "preference"):
                add(repo, scope, name, "private-marker", kind=name)
            add(repo, scope, None, "private-marker")
            add(repo, scope, "draft", "private-marker", source="assistant_checkpoint")
            add(repo, scope, "legacy", "private-marker", source="unknown")
            add(repo, scope, "stale", "private-marker")
            add(repo, scope, "stale", "private-marker", version=1, source="tool_output")
            add(repo, scope.model_copy(update={"project_id": "other"}), "outside", "private-marker")
            repo.append_user_turn(scope, "private-marker", 2)
            paths = ["src/c.py", "src/a.py", "src/a.py"]
            turn, result = add(repo, scope, "zeta", "café" if n else "cafe\u0301",
                               event_time="2026-05-01T08:00:00+08:00" if n else "2026-05-01T00:00:00Z",
                               code_anchors=dict(paths=paths[::-1] if n else paths, repo="private-marker",
                                                 commit_sha="a"*40, branch="private-marker"))
            add(repo, scope, "alpha", "Jade 文本")
        args = ["--project", str(root)]
        summary = sync(capsys, "export", *args, "--markdown")
        assert summary["slots"]["added"] == ["alpha", "zeta"] and summary["excluded"] == 3
        assert not list(root.iterdir())
        assert sync(capsys, "export", *args, "--apply", "--markdown")["status"] == "exported"
        body, view = [(root / f).read_bytes() for f in (LOCK, VIEW)]
        assert b"read-only" in view and LOCK.encode() in view
        for private in ("private-marker", scope.project_id, turn.turn_id, result.memory.memory_id,
                        str(root), f"writer{n}"):
            assert private.encode() not in body + view
        assert b"\r" not in body and body.endswith(b"\n")
        doc = json.loads(body)
        assert (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode() == body
        a, z = doc["decisions"]
        assert a["slot_key"] == "alpha" and a["recorded_at"] is None
        assert z["recorded_at"] == "2026-05-01T00:00:00.000000Z"
        assert z["code_anchors"] == {"paths": ["src/a.py", "src/c.py"], "commit_sha": "a"*40}
        for item in (a, z):
            digest = item.pop("decision_digest")
            raw = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            assert digest == hashlib.sha256(raw).hexdigest()
        before = [files(root / f) for f in (LOCK, VIEW)]
        assert sync(capsys, "export", *args, "--markdown", "--apply")["status"] == "unchanged"
        assert before == [files(root / f) for f in (LOCK, VIEW)]
        assert sync(capsys, "diff", *args)["counts"]["in_sync"] == 2
        bodies.append((body, view))
    assert bodies[0] == bodies[1]


@pytest.mark.parametrize("risk", [
    "s"+"k-exampleMarker", "gh"+"p_exampleMarker", "api_key"+"=exampleMarker", "BEARER exampleMarker",
    "-----BEGIN " + "PRIVATE KEY-----", "https" + "://sample:exampleMarker@example.invalid",
    "file" + ":///exampleMarker", "/" + "home/exampleMarker", "X:" + "/exampleMarker",
    "sample" + ".internal", "ｐａｓｓｗｏｒｄ＝exampleMarker", "bad\u2066exampleMarker", "bad\texampleMarker",
    "192."+"168.0.23", "weave" * 105, "a/../exampleMarker", "％ＵＳＥＲ％", "syntheticOwner",
    "d67212bc-6008-4ec9-a089-2d13025aa123", "project-" + "a"*16,
])
def test_private_rejection_is_atomic(project, capsys, risk, monkeypatch):
    root, path, scope = project
    monkeypatch.setenv("USERNAME", "syntheticOwner")
    with store(path) as repo:
        add(repo, scope, "a", "clean")
        add(repo, scope, "b", risk)
    before = files(path)
    for fmt in ([], ["--json"]):
        assert cli_sync.main(["export", "--apply", "--markdown", *fmt]) == 2
        out = capsys.readouterr()
        assert not out.err and "exampleMarker" not in out.out and risk not in out.out and "clean" not in out.out
        if fmt:
            report = json.loads(out.out)
            assert set(report) == {"error", "slot_key"} and report["slot_key"] == "b"
    assert not list(root.iterdir()) and before == files(path)


@pytest.mark.parametrize("field", ["slot", "rel_path", "commit_sha", "snippet_hash"])
def test_private_slot_or_anchor(project, capsys, field):
    root, path, scope = project
    with store(path) as repo:
        add(repo, scope, "token"+"=exampleMarker" if field == "slot" else "engine", "clean",
            code_anchors={"paths": ["ok.py"]})
    if field != "slot":
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"UPDATE memory_code_anchors SET {field}=?", ("sk"+"-exampleMarker",))
    error = sync(capsys, "export", "--apply", code=2)
    assert "exampleMarker" not in str(error)
    assert error["slot_key"] == ("[redacted-slot]" if field == "slot" else "engine")
    assert not list(root.iterdir())


@pytest.mark.parametrize("name", ["../outside", "sub/../../outside", "bad:ads", "X:" + "/outside",
                                  r"\\host\outside", "/absolute", ".git/HEAD", "AUX.json", VIEW, "．．/outside"])
def test_escape(project, capsys, name):
    root, path, _ = project
    for cmd in ("diff", "export", "import"):
        sync(capsys, cmd, "--file", name, *([] if cmd == "diff" else ["--apply"]), code=2)
    assert not path.exists() and not list(root.iterdir())


def test_linked_inputs_and_view(project, capsys):
    root, path, _ = project
    external = root.parent / "outside"
    external.mkdir()
    source = lock(external, entry("engine", "Jade"))
    before = files(source)
    for cmd in ("diff", "export", "import"):
        args = [] if cmd == "diff" else ["--apply"]
        with linked(source.parent, root / ".memweave"):
            sync(capsys, cmd, *args, code=2)
        alias = root / "file.json"
        os.link(source, alias)
        sync(capsys, cmd, "--file", alias.name, *args, code=2)
        alias.unlink()
    assert files(source) == before and not path.exists()
    (root / VIEW).parent.mkdir()
    os.link(source, root / VIEW)
    sync(capsys, "export", "--markdown", "--apply", code=2)
    assert not (root / LOCK).exists()


def test_live_wal_and_atomic_publish(project, monkeypatch, capsys):
    root, path, scope = project
    with store(path) as repo, closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        add(repo, scope, "build", "Committed Jade")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE memories SET content='uncommitted'")
        before = files(path)
        assert len(before) == 3 and before[path.name + "-wal"][2]
        calls = []
        original = os.replace

        def replace(temp, dest):
            assert Path(temp).parent == Path(dest).parent and not Path(dest).exists()
            calls.append(dest)
            original(temp, dest)

        monkeypatch.setattr(sync_files.os, "replace", replace)
        sync(capsys, "export", "--apply", "--markdown")
        assert set(calls) == {root / LOCK, root / VIEW}
        assert "Committed Jade" in (root / LOCK).read_text("utf8")
        assert b"uncommitted" not in (root / LOCK).read_bytes()
        assert json.loads(run("sync", "diff", "--json"))["counts"]["in_sync"] == 1
        assert files(path) == before and writer.in_transaction
        writer.rollback()


def test_retraction_requires_confirmation_of_both_events(project, capsys):
    root, path, scope = project
    with store(path) as repo:
        for n, (original, withdrawal) in enumerate([
            ("human_confirmed", "human_confirmed"), ("unknown", "human_confirmed"),
            ("human_confirmed", "assistant_checkpoint"), ("human_confirmed", "unknown"),
        ]):
            name = "slot" + str(n)
            add(repo, scope, name, "oldMarker", source=original, code_anchors={"paths": ["old.py"]})
            event, _ = add(repo, scope, None, "withdraw", source=withdrawal, kind="fact")
            # The observer closes a row without creating a tombstone version.
            from memweave.schemas import MemoryDraft
            change = MemoryDraft(memory_type="decision", slot_key=name, expected_version=1, visibility="task",
                                 content="withdraw").bind(event)
            assert repo.commit_observation(scope, [(event, 0)], None, [("RETRACT", change)]) == ["DELETE"]
    report = sync(capsys, "export", "--apply")
    assert report["excluded"] == 3
    raw = (root / LOCK).read_bytes()
    assert b"oldMarker" not in raw and b"old.py" not in raw
    assert json.loads(raw)["decisions"] == [entry("slot0", None)]
