"""Probe 2. Import contracts shared with Studio, the SDK, hooks and the loopback service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

from memweave import MemWeaveClient, project_runtime
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.studio_readonly import snapshot
from memweave.sync_files import VIEW
from memweave.sync_ledger import Invalid, entry, event_id, heads, plan
from memweave.sync_write import commit
from sync_cases import add, files, linked, lock, project, run, store, sync  # noqa: F401
from test_anchor_verify import repository
from test_storage_contract import authority, pg_authority  # noqa: F401
from test_studio_console import client as studio, get

PREFER = ("--apply", "--strategy", "prefer-git")


def counts(repo):
    with repo._connection() as db:
        return {t: db.execute("SELECT count(*) AS n FROM " + t).fetchone()["n"] for t in
                ("memories", "turns", "turn_provenance", "memory_audit_logs", "memory_code_anchors")}


def test_clone_and_replay(project, capsys):
    root, path, scope = project
    base, _, _ = repository(root)
    item = entry("engine", "citrinemarker Jade", {"paths": ["app.py"], "commit_sha": base},
                 "2026-12-01T11:00:00Z")
    p = lock(root, item)
    (root / VIEW).write_bytes(b"not a document:\xff")
    before = files(p)
    assert sync(capsys, "import")["changes"] == ["engine"] and not path.parent.parent.exists()
    assert json.loads(run("sync", "import", "--apply", "--json"))["written"] == 1
    previous = files(path)
    assert sync(capsys, "import", "--apply")["written"] == 0 and files(path) == previous
    assert sync(capsys, "diff")["slots"]["in_sync"] == ["engine"]
    assert sync(capsys, "export", "--apply")["status"] == "unchanged" and files(p) == before
    assert (root / VIEW).read_bytes() == b"not a document:\xff"
    with snapshot(path) as db:
        record = db.execute("SELECT * FROM turn_provenance").fetchone()
        assert record["recorded_by_agent"] == "sync" and record["source_type"] == "human_confirmed"
        assert record["external_event_id"] == event_id(scope, item, 0)
        assert db.execute("SELECT count(*) FROM turns").fetchone()[0] == 1
        assert [r[0] for r in db.execute("SELECT version FROM memories")] == [1]
    row, = json.loads(run("decisions", "--project", ".", "--verify", "--json"))["decisions"]
    assert row["verification"] == "OK" and row["paths"] == ["app.py"] and row["commit_sha"] == [base]
    with studio(path, root=root, verify=True) as ui:
        row, = get(ui, "decisions")["decisions"]
        assert row["content"] == item["content"] and row["recorded_by_agent"] == "sync"
    with MemWeaveClient.local(path) as sdk:
        current, = sdk.search_memories(scope, "", slot_key="engine")["memories"]
        assert current["content"] == item["content"] and current["code_anchors"][0]["rel_path"] == "app.py"
        past = sdk.recall_context(scope, "citrinemarker", query_mode="as_of", as_of=current["valid_from"])
        assert "Jade" in past["context_markdown"]


def test_conflict_strategies_and_retraction(project, capsys):
    root, path, scope = project
    with store(path) as repo:
        _, saved = add(repo, scope, "zeta", "opalmarker Jade", code_anchors={"paths": ["prior.py"]})
        add(repo, scope, "local", "retained")
    original = saved.memory
    new = entry("zeta", "opalmarker Ruby", {"paths": ["new.py"]})
    extra = entry("alpha", "safe")
    p = lock(root, new, extra)
    before = files(path)
    for opt in ([], ["--apply"]):
        result = sync(capsys, "import", *opt, code=1)
        assert result["conflicts"] == ["zeta"] and result["written"] == 0 and files(path) == before
    assert sync(capsys, "diff")["slots"]["only_in_local"] == ["local"]
    result = sync(capsys, "import", "--strategy", "keep-local", "--apply")
    assert result["written"] == 1 and result["skipped"] == ["zeta"]
    assert sync(capsys, "import", *PREFER)["written"] == 1
    with MemWeaveClient.local(path) as sdk:
        past = sdk.recall_context(scope, "opalmarker", query_mode="as_of", as_of=original.valid_from)
        assert "Jade" in past["context_markdown"] and "Ruby" not in past["context_markdown"]
        active, = sdk.search_memories(scope, "", slot_key="zeta")["memories"]
        assert active["version"] == 2 and active["content"] == new["content"]
    deleted = entry("zeta", None)
    lock(root, deleted, extra)
    assert sync(capsys, "diff")["slots"]["retracted_in_git"] == ["zeta"]
    assert sync(capsys, "import", "--apply", code=1)["status"] == "conflict"
    assert sync(capsys, "import", *PREFER)["written"] == 1
    assert sync(capsys, "import", "--apply")["written"] == 0
    with MemWeaveClient.local(path) as sdk:
        assert not sdk.search_memories(scope, "", slot_key="zeta")["memories"]
        past = sdk.search_memories(scope, "", slot_key="zeta", query_mode="as_of", as_of=active["valid_from"])
        assert past["memories"][0]["content"] == new["content"]
    with studio(path, root=root) as ui:
        history = get(ui, "slots/zeta/history")
        assert [r["operation"] for r in history["audits"]] == ["ADD", "UPDATE", "RETRACT"]
        assert [r["version"] for r in history["versions"]] == [1, 2, 3]
        assert history["versions"][-1]["tombstone"] and history["versions"][-1]["content"] == ""
    sync(capsys, "export", "--apply")
    assert json.loads(p.read_bytes())["decisions"][-1] == deleted
    assert all(x not in p.read_bytes() for x in (b"opalmarker", b"prior.py", b"new.py"))
    lock(root, new)
    assert sync(capsys, "diff")["slots"]["retracted_in_local"] == ["zeta"]
    assert sync(capsys, "import", "--apply", code=1)["conflicts"] == ["zeta"]
    assert sync(capsys, "import", *PREFER)["written"] == 1
    with snapshot(path) as db:
        assert heads(db, scope)["zeta"].version == 4
        assert db.execute("SELECT count(DISTINCT external_event_id) FROM turn_provenance").fetchone()[0] == 4


def test_unconfirmed_slot_is_reserved(project, capsys):
    root, path, scope = project
    with store(path) as repo:
        add(repo, scope, "engine", "localMarker", source="assistant_checkpoint")
    lock(root, entry("engine", "newMarker"))
    before = files(path)
    result = sync(capsys, "import", *PREFER, code=1)
    assert result["blocked"] == ["engine"] and "Marker" not in str(result)
    assert files(path) == before


def test_multiple_anchor_groups_and_mode_isolation(project, capsys):
    root, path, scope = project
    fields = [{"commit_sha": "c"*64}, {"paths": ["app.py"], "commit_sha": "d"*40},
              {"paths": ["lib/one.py"], "snippet_hash": "e"*64}]
    p = lock(root, entry("engine", "Jade", fields))
    args = ["--mode", "openai", "--file", "custom.json"]
    p.rename(root / "custom.json")
    assert sync(capsys, "import", *args, "--apply")["written"] == 1
    assert sync(capsys, "export", *args, "--apply")["status"] == "unchanged"
    assert not path.exists() and project_runtime.project_database(root, "openai").is_file()
    assert not p.exists()


@pytest.mark.parametrize("case", [
    "digest", "extra", "duplicate_key", "duplicate_slot", "nan", "infinity", "bad_version", "state",
    "over_limit", "tomb_body", "path", "secret", "unsorted", "null", "broken", "encoding", "infinite_exponent",
])
def test_invalid_lock_leaves_no_storage(project, capsys, case):
    root, path, _ = project
    item = entry("build", "safe")
    doc = {"schema_version": 1, "decisions": [item]}
    if case == "digest":
        item["content"] = "changed"
    elif case == "extra":
        item["private"] = "forbidden"
    elif case == "duplicate_slot":
        doc["decisions"].append(item)
    elif case == "bad_version":
        doc["schema_version"] = True
    elif case == "state":
        item["state"] = "archived"
    elif case == "tomb_body":
        item["state"] = "retracted"
    elif case == "path":
        item["code_anchors"] = dict(paths=["../outside"])
    elif case == "secret":
        item["content"] = "token" + "=exampleMarker"
    elif case == "unsorted":
        doc["decisions"].append(entry("alpha", "safe"))
    if case != "digest":
        del item["decision_digest"]
        item["decision_digest"] = sha256(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    raw = {"duplicate_key": b'{"schema_version":1,"decisions":[],"decisions":[]}',
           "nan": b'{"schema_version":NaN,"decisions":[]}', "infinity": b'{"schema_version":Infinity}',
           "infinite_exponent": b'{"schema_version":1e9999}', "over_limit": b" " * (1024**2 + 1),
           "null": b"null", "broken": b"{", "encoding": b"\xff"}.get(case, json.dumps(doc).encode())
    p = lock(root)
    p.write_bytes(raw)
    before = files(p)
    for command in ("diff", "import", "export"):
        opts = [] if command == "diff" else ["--apply"]
        assert "exampleMarker" not in str(sync(capsys, command, *opts, code=2))
    assert not path.parent.parent.exists() and files(p) == before


def test_anchor_symlink_and_unsafe_file(project, capsys):
    root, path, _ = project
    external = root.parent / "outside"
    external.mkdir()
    p = lock(root, entry("build", "safe", {"paths": ["dir/app.py"]}))
    with linked(external, root / "dir"):
        sync(capsys, "import", "--apply", code=2)
    with linked(p.parent, root / "links"):
        sync(capsys, "import", "--file", "links/" + p.name, "--apply", code=2)
    sync(capsys, "import", "--file", "../outside.json", "--apply", code=2)
    assert not path.exists()


def test_session_start_uses_one_snapshot_and_fails_open(project, capsys, monkeypatch):
    from contextlib import contextmanager
    from memweave import cli_hook

    root, path, scope = project
    args = ("hook", "session-start", "--budget", "200")
    assert not run(*args)
    p = lock(root, entry("build", "onlyGitMarker"))
    before = files(p)
    msg = json.loads(run(*args))["hookSpecificOutput"]["additionalContext"]
    assert "SYNC_AVAILABLE=1" in msg and "onlyGitMarker" not in msg and len(msg.encode()) <= 200
    assert files(p) == before and not path.parent.parent.exists()
    sync(capsys, "import", "--apply")
    plain = run(*args)
    assert b"SYNC_" not in plain and b"onlyGitMarker" in plain
    p.unlink()
    assert run(*args) == plain
    for data in (b"{", b"!" * (1024**2 + 1)):
        p.write_bytes(data)
        assert run(*args) == plain
    lock(root, entry("build", None), entry("other", "hiddenGitMarker"))
    before = files(path)
    seen = []

    @contextmanager
    def observe(db_path):
        with snapshot(db_path) as db:
            seen.append(db)
            yield db

    monkeypatch.setattr(cli_hook, "snapshot", observe)
    rows, progress, notice = cli_hook._read(root, path, scope.model_dump(), True)
    assert len(seen) == 1
    packet = cli_hook._context(rows, progress, 200, notice)["hookSpecificOutput"]["additionalContext"]
    assert all(k in packet for k in ("SYNC_CONFLICT=1", "SYNC_AVAILABLE=1", "memweave sync diff"))
    assert "hiddenGitMarker" not in packet and len(packet.encode()) <= 200 and files(path) == before
    assert json.loads(run(*args))["hookSpecificOutput"]["additionalContext"] == packet


def test_real_authenticated_daemon(project, monkeypatch, capsys):
    root, path, scope = project
    launcher = root / "integrations/codex/launcher.py"
    shutil.copytree(Path(__file__).resolve().parents[1] / "integrations/codex", launcher.parent,
                    ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.delenv("MEMWEAVE_PROJECT_HOME")
    monkeypatch.delenv("CHAT_THINKING")
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME", str(path.parent.parent))
    monkeypatch.setenv("MEMWEAVE_MODE", "local")

    def control(command):
        subprocess.run([sys.executable, "-B", str(launcher), command], cwd=root,
                       capture_output=True, timeout=45, check=True)

    def direct_forbidden(*args):
        pytest.fail("Bypassed authenticated daemon")

    try:
        control("ensure")
        assert project_runtime.discover_running_service(root)
        monkeypatch.setattr(SQLiteRepository, "initialize", direct_forbidden)
        lock(root, entry("m", "Jade"))
        assert sync(capsys, "import", "--preset", "local-fast", "--apply", code=2)["error"] == "incompatible_service"
        assert sync(capsys, "import", "--apply")["written"] == 1
        lock(root, entry("m", None))
        assert sync(capsys, "import", *PREFER)["written"] == 1
        with snapshot(path) as db:
            assert heads(db, scope)["m"].item == entry("m", None)
    finally:
        if (path.parent.parent / "server.json").exists():
            control("stop")


def test_hybrid_offline_contract(project, capsys, monkeypatch):
    root, path, _ = project
    lock(root, entry("m", "Cobalt build"))
    cache = os.environ.get("MEMWEAVE_TEST_EMBED_CACHE")
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", cache or str(root / "absent"))
    cmd = ("import", "--preset", "local-hybrid", "--apply")
    if not cache:
        sync(capsys, *cmd, code=2)
        assert not path.exists()
        return
    assert sync(capsys, *cmd)["written"] == 1
    assert sync(capsys, *cmd)["written"] == 0
    import sqlite_vec

    with closing(sqlite3.connect(path)) as db:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.enable_load_extension(False)
        for kind in ("memory", "turn"):
            assert db.execute("SELECT count(*) FROM mw_vec_" + kind).fetchone()[0] == 1


def test_authority_versions_and_first_tombstone(project, authority):
    _, _, scope = project
    repo = authority

    def apply(*items):
        remote = {x["slot_key"]: x for x in items}
        with repo._connection() as db:
            local = heads(db, scope, parameter=repo._parameter)
        _, guards = plan(local, remote, "prefer-git")
        return commit(repo, scope, remote, "prefer-git", guards, len)

    a, b, tomb = entry("build", "A"), entry("build", "B"), entry("build", None)
    (_, first), = apply(a)
    assert not apply(a)
    (_, second), = apply(b)
    (_, third), = apply(a)
    (_, withdrawal), = apply(tomb)
    assert withdrawal.audit.action == "DELETE" and withdrawal.old_memory.memory_id == third.memory.memory_id
    assert not repo.list_memories(scope)
    for result in (first, second, third):
        old, = repo.list_memories(scope, "as_of", result.memory.valid_from)
        assert old.content == result.memory.content
    assert not repo.list_memories(scope, "as_of", withdrawal.audit.created_at)
    assert not apply(tomb)
    (_, restored), = apply(a)
    assert restored.memory.version == 5
    baseline = counts(repo)
    assert baseline["turns"] == baseline["memories"] == baseline["turn_provenance"] == 5
    orphan = entry("withdrawn", None)
    assert len(apply(orphan)) == 1 and not apply(orphan)
    with repo._connection() as db:
        current = heads(db, scope, parameter=repo._parameter)
        assert current["withdrawn"].item == orphan and current["withdrawn"].version == 1
    assert [a.action for a in repo.task_history(scope, "build")] == ["ADD", "UPDATE", "UPDATE", "DELETE", "ADD"]


def test_authority_all_or_nothing(project, authority, monkeypatch):
    _, _, scope = project
    repo = authority
    remote = {key: entry(key, "version one") for key in ("a", "z")}
    _, guards = plan({}, remote, "fail")
    original = repo._record_event

    def fail(db, s, details, turn, result):
        original(db, s, details, turn, result)
        if result.memory.slot_key == "z":
            raise RuntimeError("injected second event failure")

    with monkeypatch.context() as m:
        m.setattr(repo, "_record_event", fail)
        with pytest.raises(RuntimeError, match="injected second"):
            commit(repo, scope, remote, "fail", guards, len)
    assert not any(counts(repo).values())
    add(repo, scope, "z", "changed since preview")
    before = counts(repo)
    with pytest.raises(Invalid, match="stale_version"):
        commit(repo, scope, remote, "prefer-git", guards, len)
    assert counts(repo) == before


def test_concurrent_batch_replay(project, authority):
    _, _, scope = project
    repo = authority
    remote = {"build": entry("build", "Jade")}
    _, guards = plan({}, remote, "fail")
    gate = Barrier(4)

    def apply(_):
        gate.wait(timeout=20)
        return len(commit(repo, scope, remote, "fail", guards, len))

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(apply, range(4))) == [0, 0, 0, 1]
    assert counts(repo) == dict(memories=1, turns=1, turn_provenance=1, memory_audit_logs=1, memory_code_anchors=0)
