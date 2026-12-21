"""Public CLI, registry and snapshot contracts in independent local directories."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import stat
import sys

import pytest

from memweave import project_runtime, workspace_registry as ws
from memweave.__main__ import main
from memweave.schemas import Scope
from memweave.sync_ledger import entry
from sync_cases import add, files, linked, lock, store
from test_anchor_verify import repository


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dest = tmp_path / "workspace"
    monkeypatch.setenv("MEMWEAVE_WORKSPACE_HOME", str(dest))
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "single"))
    return dest


def command(monkeypatch, capsys, *args, exit_code=0):
    monkeypatch.setattr(sys, "argv", ["memweave", *map(str, args), "--json"])
    result = main()
    output = capsys.readouterr()
    assert result == exit_code and not output.err, output
    return json.loads(output.out)


def directory(path):
    path.mkdir()
    return path


def test_empty_read_only_and_default_location(tmp_path, home, monkeypatch, capsys):
    for action in ("list", "status"):
        assert command(monkeypatch, capsys, "projects", action)["projects"] == []
    assert command(monkeypatch, capsys, "doctor")["storage"]["exists"] is False
    assert not list(tmp_path.iterdir())
    monkeypatch.delenv("MEMWEAVE_WORKSPACE_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert ws.workspace_home() == tmp_path / "MemWeave"
    assert ws.discover_projects() == [] and not list(tmp_path.iterdir())


def test_registration_identity_concurrent_writers_and_replacement_failure(tmp_path, home, monkeypatch):
    roots = [directory(tmp_path / ("repo-" + str(i))) for i in range(5)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        entries = list(pool.map(ws.register_project, roots))
    registry = home / "projects.json"
    data = json.loads(registry.read_bytes())
    assert data["schema_version"] == 1
    assert [x["project_id"] for x in data["projects"]] == sorted(e.project_id for e in entries)
    assert set(ws.discover_projects()) == set(entries)
    if os.name != "nt":
        assert stat.S_IMODE(registry.stat().st_mode) == 0o600
    renamed = ws.register_project(roots[0], alias="Quartz", mode="openai")
    assert renamed.registered_at == entries[0].registered_at and renamed.mode == "openai"
    assert ws.register_project(roots[0]).alias == "Quartz"
    assert len(ws.discover_projects()) == len(roots)
    before = files(registry)

    def interrupt(src, dst):
        assert src.parent == home and dst == registry and json.loads(src.read_bytes())["projects"]
        raise OSError("Interrupted publish")

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError):
        ws.unregister_project(renamed.project_id)
    assert not ws.try_register_project(roots[1])
    assert files(registry) == before and list(home.iterdir()) == [registry]


@pytest.mark.parametrize("bad", [
    "", "{", "[]", '{"schema_version":1,"projects":[],"projects":[]}',
    '{"schema_version":true,"projects":[]}', '{"schema_version":1,"projects":[NaN]}',
    '{"schema_version":1,"projects":[1e400]}', '{"schema_version":1,"projects":[{}]}',
])
def test_corrupt_registry_never_overwritten(tmp_path, home, monkeypatch, capsys, bad):
    path = directory(home) / "projects.json"
    root = directory(tmp_path / "repo")
    path.write_text(bad, encoding="utf8")
    before = files(path)
    for args in [("list",), ("add", root), ("remove", root)]:
        reply = command(monkeypatch, capsys, "projects", *args, exit_code=2)
        assert "projects.json" in reply["error"] and str(tmp_path) not in reply["error"]
    assert not ws.try_register_project(root)
    assert before == files(path)


def test_forged_records_alias_and_project_boundaries(tmp_path, home, monkeypatch, capsys):
    roots = [directory(tmp_path / name) for name in ("Quartz", "Indigo")]
    for root in roots:
        ws.register_project(root, alias="Shared")
    with pytest.raises(ValueError):
        ws.unregister_project("Shared")
    path = home / "projects.json"
    original = json.loads(path.read_bytes())
    first = original["projects"][0]
    for field, value in [("root", original["projects"][1]["root"]), ("mode", ".."),
                         ("project_id", "../other"), ("alias", "name/private"), ("updated_at", "invalid")]:
        forged = dict(original, projects=[{**first, field: value}])
        path.write_text(json.dumps(forged), encoding="utf8")
        with pytest.raises(ValueError):
            ws.discover_projects()
    for alias in ("name\nhidden", "name/other", "a" * 80):
        error = command(monkeypatch, capsys, "projects", "add", roots[0], "--name", alias, exit_code=2)
        assert alias not in error["error"]
    monkeypatch.setenv("MEMWEAVE_WORKSPACE_HOME", str(roots[0] / "private"))
    assert not ws.try_register_project(roots[0])
    directory(roots[0] / ".git")
    assert not ws.try_register_project(roots[1])
    assert not (roots[0] / "private").exists()


@pytest.mark.parametrize("bad", [".env", ".Env.example", "one/../other", "bad\nname", "aux.txt",
                                 "NUL", "keys:stream", "C:relative", r"\\server\share", "//server/tree"])
def test_unsafe_spelling(home, bad):
    with pytest.raises(ValueError):
        ws.register_project(bad)
    assert not home.exists()


def test_links_blocked(tmp_path, home, monkeypatch):
    root = directory(tmp_path / "root")
    with linked(root, tmp_path / "alias"):
        with pytest.raises(ValueError):
            ws.register_project(tmp_path / "alias")
    with linked(root, home):
        with pytest.raises(ValueError):
            ws.discover_projects()
        assert not ws.try_register_project(root)
    directory(home)
    other = tmp_path / "other"
    other.write_bytes(b"{}")
    os.link(other, home / "projects.json")
    assert not ws.try_register_project(root)
    assert other.read_bytes() == b"{}"


@pytest.mark.parametrize("by", ["alias", "project_id", "root"])
def test_cli_lifecycle_and_unregistered_discovery(tmp_path, home, monkeypatch, capsys, by):
    root = directory(tmp_path / "private-folder")
    note = root / "note.txt"
    note.write_text("untouched", encoding="utf8")

    def projects(*args):
        return command(monkeypatch, capsys, "projects", *args)

    registered = projects("add", root, "--name", "Jasper")
    assert registered["project_id"] == project_runtime.project_id(root)
    assert registered["alias"] == "Jasper" and registered["registered"]
    db = home / registered["project_id"] / "local" / "memweave.sqlite3"
    scope = Scope(**project_runtime.project_scope(root))
    registry = home / "projects.json"
    with store(db) as repo:
        add(repo, scope, "build", "Jade marker")
        before = files(db), files(registry), files(note)
        public = projects("list")
        row, = public["projects"]
        assert row["active_decisions"] == row["turns_count"] == 1 and row["last_activity_at"]
        assert row["db_bytes"] > 0 and row["status"] == "ready"
        assert "root" not in row and root.name not in json.dumps(public)
        assert projects("status", "--no-verify") == public
        assert projects("status", "--show-paths")["projects"][0]["root"] == str(root)
        assert (files(db), files(registry), files(note)) == before
    before = files(db), files(note)
    assert projects("remove", root if by == "root" else registered[by])["status"] == "removed"
    assert not projects("list", "--registered-only")["projects"]
    row, = projects("status")["projects"]
    assert not row["registered"] and row["alias"] == registered["project_id"] and row["active_decisions"] == 1
    assert not row["verify_available"] and "projects add" in row["hint"]
    assert before == (files(db), files(note)) and not (tmp_path / "single").exists()


def test_git_and_sync_with_damaged_peers(tmp_path, home, monkeypatch, capsys):
    root = directory(tmp_path / "Atlas")
    head, change, _ = repository(root)
    atlas = ws.register_project(root)
    path = ws.database(atlas, home)
    with store(path) as repo:
        add(repo, Scope(**project_runtime.project_scope(root)), "build", "Jade marker",
            code_anchors={"paths": ["app.py"], "commit_sha": head})
    change({"app.py": b"revision\n"})
    ledger = lock(root, entry("build", "Ruby"))
    ws.register_project(directory(tmp_path / "Empty"))
    gone = ws.register_project(directory(tmp_path / "Moved"))
    gone.root.rmdir()
    broken = ws.database(ws.register_project(directory(tmp_path / "Broken")), home)
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"broken" * 100)
    before = files(path), files(ledger), files(broken), files(home / "projects.json")
    data = command(monkeypatch, capsys, "projects", "status")
    assert (data["project_count"], data["healthy_count"], data["active_decisions"],
            data["stale_decisions"], data["drift_projects"]) == (4, 1, 1, 1, 1)
    rows = {x["alias"]: x for x in data["projects"]}
    assert {k: v["status"] for k, v in rows.items()} == {
        "Atlas": "ready", "Broken": "unreadable", "Empty": "missing_db", "Moved": "missing_dir"}
    assert rows["Atlas"]["verify_available"] and rows["Atlas"]["sync_lock_present"]
    assert rows["Atlas"]["sync_drift"] == 1
    assert not command(monkeypatch, capsys, "projects", "status", "--no-verify")["stale_decisions"]
    assert before == (files(path), files(ledger), files(broken), files(home / "projects.json"))
    ledger.write_bytes(b"{")
    assert ws.inspect_project(atlas)["sync_drift"] is None
    assert ws.inspect_project(atlas)["status"] == "ready"


@pytest.mark.parametrize("action", ["init", "setup"])
def test_onboarding_only_successful_apply_and_fail_open(action, tmp_path, home, monkeypatch, capsys):
    root = directory(tmp_path / "onboard")
    args = [action, *(["--project"] if action == "setup" else []), root, "--clients", "cursor",
            "--preset", "local-fast"]
    preview = command(monkeypatch, capsys, *args)
    assert not preview["apply"] and not home.exists() and not list(root.iterdir())
    applied = command(monkeypatch, capsys, *args, "--apply")
    assert applied["apply"] and applied["clients"] == preview["clients"]
    assert (root / ".cursor/mcp.json").is_file()
    item, = ws.discover_projects()
    assert item.root == root and item.project_id == applied["project_id"] and item.mode == "local"
    registry = home / "projects.json"
    registry.write_bytes(b"{")
    second = directory(tmp_path / "second")
    report = command(monkeypatch, capsys, *(second if x == root else x for x in args), "--apply")
    assert report["apply"] and report.keys() == applied.keys()
    assert registry.read_bytes() == b"{" and (second / ".cursor/mcp.json").is_file()
