"""The workspace is a frozen set of read-only snapshots, never a file browser."""
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from memweave import project_runtime, workspace_registry as ws
from memweave.api.studio_console import create_app, create_workspace_app
from memweave.schemas import Scope
from memweave.sync_ledger import entry
from sync_cases import add, files, linked, lock, store
from test_studio_console import API, BASE, CLI, get, secure


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "data-root"
    monkeypatch.setenv("MEMWEAVE_WORKSPACE_HOME", str(home))
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "ignored"))
    monkeypatch.setenv("USERNAME", "synthetic-operator")
    monkeypatch.chdir(tmp_path)
    return home


def make_project(home, alias, *, seed=True):
    root = home.parent / ("private-root-" + alias)
    root.mkdir()
    project = ws.register_project(root, alias=alias)
    if seed:
        scope = Scope(**project_runtime.project_scope(root))
        with store(ws.database(project, home)) as repo:
            add(repo, scope, "build", "Jade " + alias)
            add(repo, scope.model_copy(update={"task_id": "other"}), "build", "Jade forbidden")
    return project


def client(*items):
    return TestClient(create_workspace_app(items, port=8765, verify=False), base_url=BASE)


@pytest.mark.parametrize("options", [
    ["--all"], ["--all", "--allow-write"], ["--projects", ".", "--allow-write"],
    ["--projects", "missing"], ["--projects", ".", "--all"], ["--db-path", "none", "--all"],
    ["--projects", ".", "--project", "."],
])
def test_cli_rejects_unsafe_or_empty_without_writes(home, tmp_path, options):
    p = subprocess.run([*CLI, *options, "--port", "0", "--no-browser"], input=b"", capture_output=True, timeout=35)
    assert p.returncode == 2 and not p.stdout and b"Traceback" not in p.stderr
    assert not list(tmp_path.iterdir()) and str(tmp_path).encode() not in p.stderr
    if options == ["--all"]:
        assert b"projects add" in p.stderr
    if "--allow-write" in options:
        assert b"studio --project DIR --allow-write" in p.stderr


def test_explicit_cli_dedup_and_single_write_still_opt_in(home, monkeypatch):
    import uvicorn
    from memweave.__main__ import main

    root = home.parent / "explicit"
    root.mkdir()
    sessions = []

    def inspect(server, sockets):
        port = sockets[0].getsockname()[1]
        with TestClient(server.config.app, base_url="http://127.0.0.1:" + str(port)) as app:
            response = app.get(API + "session", headers={"Sec-Fetch-Site": "same-origin"})
            secure(response)
            sessions.append(response.json())

    monkeypatch.setattr(uvicorn.Server, "run", inspect)
    monkeypatch.setattr(sys, "argv", ["memweave", "studio", "--projects", str(root), str(root),
                                     "--no-browser", "--port", "0"])
    assert main() == 0 and not home.exists()
    assert sessions[0] == dict(mode="workspace", read_only=True, allow_write=False,
                               project_count=1, git_verify_enabled=True)
    with store(project_runtime.project_database(root)) as repo:
        add(repo, Scope(**project_runtime.project_scope(root)), "build", "Jade marker")
    monkeypatch.setattr(sys, "argv", ["memweave", "studio", "--project", str(root), "--allow-write",
                                     "--no-browser", "--port", "0"])
    assert main() == 0 and not home.exists()
    assert sessions[1]["allow_write"] and sessions[1]["csrf_token"] and not sessions[1]["read_only"]


def test_workspace_security_and_frozen_membership(home):
    p = make_project(home, "Atlas")
    db = ws.database(p, home)
    before = files(db)
    with client(p) as app:
        assert get(app, "session") == dict(mode="workspace", read_only=True, allow_write=False,
                                           project_count=1, git_verify_enabled=False)
        q = {"workspace_project": p.project_id}
        secure(app.get("/"))
        for route in ("session", "workspace/overview", "decisions/update", "unknown"):
            for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT"):
                response = app.request(method, API + route, params=q)
                secure(response)
                assert response.status_code == 405 and response.headers["allow"] == "GET, HEAD"
        for headers in ({"Host": "example.invalid"}, {"Origin": "http://example.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Host": "127.0.0.1:9999"}):
            response = app.get(API + "workspace/overview", headers=headers)
            secure(response)
            assert response.status_code == 403
        head = app.head(API + "workspace/overview")
        assert head.status_code == 200 and not head.content
        for bad in ("", "../other", r"\\server\share", "project-" + "a" * 17, p.project_id + "/../",
                    str(db), "project-" + "F" * 16, ".env", "project-%2f"):
            response = app.get(API + "overview", params={"workspace_project": bad})
            assert response.status_code == 400
            assert not bad or bad not in response.text
        assert app.get(API + "overview").status_code == 400
        assert app.get(API + "overview", params=list(q.items()) * 2).status_code == 400
        for route in ("session", "workspace/overview", "workspace/search?q=Jade"):
            assert app.get(API + route, params=q).status_code == 400
        other = make_project(home, "New")
        ws.unregister_project(p.project_id)
        assert app.get(API + "decisions", params={"workspace_project": other.project_id}).status_code == 404
        assert get(app, "overview", **q)["counts"]["active_decisions"] == 1
        assert get(app, "workspace/overview")["project_count"] == 1
    assert files(db) == before
    with TestClient(create_app(db, port=8765), base_url=BASE) as app:
        assert app.get(API + "overview", params=q).status_code == 400
        assert get(app, "session") == {"allow_write": False, "read_only": True}


def test_overview_search_routes_and_damage_isolation(home):
    a, b = [make_project(home, alias) for alias in ("Atlas", "Birch")]
    ledger = lock(a.root, entry("build", "Ruby"))
    missing, broken = [make_project(home, alias, seed=False) for alias in ("Empty", "Damaged")]
    damage = ws.database(broken, home)
    damage.parent.mkdir(parents=True)
    damage.write_bytes(b"bad database" * 50)
    paths = [ledger, home / "projects.json", *(ws.database(p, home) for p in (a, b, missing, broken))]
    before = list(map(files, paths))
    with client(b, missing, broken, a, a) as app:
        data = get(app, "workspace/overview")
        assert data["project_count"] == 4 and data["healthy_count"] == data["active_decisions"] == 2
        assert data["drift_projects"] == 1 and data["stale_decisions"] == 0
        assert {x["alias"]: x["status"] for x in data["projects"]} == {
            "Atlas": "ready", "Birch": "ready", "Empty": "missing_db", "Damaged": "unreadable"}
        assert "private-root" not in json.dumps(data)
        for p in (broken, missing):
            for route in ("overview", "doctor", "export", "scopes", "sync-diff", "timeline", "decisions"):
                r = app.get(API + route, params={"workspace_project": p.project_id})
                assert r.status_code == 503 and "private-root" not in r.text
        results = get(app, "workspace/search", q="JADE", kind="decisions")
        assert results == get(app, "workspace/search", q="jade", kind="decisions")
        assert len(results["results"]) == 2 and results["unavailable"] == 2
        assert {x["project_alias"] for x in results["results"]} == {"Atlas", "Birch"}
        assert not get(app, "workspace/search", q="forbidden")["results"]
        for hit in results["results"]:
            project = a if hit["project_alias"] == a.alias else b
            assert hit["workspace_project_id"] == project.project_id
            assert hit["snippet"] == "Jade " + project.alias
            q = dict(workspace_project=project.project_id, scope=hit["scope"])
            assert get(app, "overview", **q)["read_only"]
            assert get(app, "scopes", **q)["scope"] == hit["scope"]
            assert get(app, "sync-diff", **q)["present"] == (project == a)
            assert get(app, "search", q="Jade", kind="decisions", **q)["results"][0]["snippet"] == hit["snippet"]
            assert get(app, "turns/" + hit["turn_id"], **q)["content"] == hit["snippet"]
            assert get(app, "slots/selected/history", slot_id=hit["slot_id"], **q)["slot_key"] == "build"
            for route in ("timeline", "decisions", "knowledge", "doctor"):
                item = get(app, route, **q)
                assert "private-root" not in json.dumps(item) and "forbidden" not in json.dumps(item)
            for fmt in ("json", "markdown"):
                report = app.get(API + "export", params=dict(q, format=fmt))
                assert report.status_code == 200 and "attachment" in report.headers["content-disposition"]
                assert "private-root" not in report.text and "Jade" not in report.text
    assert list(map(files, paths)) == before


def test_search_limits_privacy_and_time(home):
    a, b = [make_project(home, name) for name in ("Atlas", "Birch")]
    with store(ws.database(a, home)) as repo:
        scope = Scope(**project_runtime.project_scope(a.root))
        _, first = add(repo, scope, "stack", "Platinum original")
        add(repo, scope, "stack", "Platinum future", version=1)
        for marker in ("synthetic-operator", str(a.root)):
            repo.append_user_turn(scope, marker + " " + "word " * 30 + "Violet private-tail", 10)
        for i in range(45):
            repo.append_user_turn(scope, "Pine sample " + str(i), 3)
    with client(a, b) as app:
        route = "workspace/search"
        for params in ({}, {"q": " "}, {"q": "x" * 257}, {"q": "a\nb"}, {"q": "x", "kind": "sql"},
                       {"q": "x", "limit": 0}, {"q": "x", "limit": 101}, {"q": "x", "offset": 1},
                       {"q": "x", "as_of": "2026-01-01"}, {"q": "x", "path": "other"}):
            assert app.get(API + route, params=params).status_code == 400
        page = get(app, route, q="Jade", limit=1)
        assert page["more"] and len(page["results"]) == 1
        assert len(get(app, route, q="Pine")["results"]) == 20
        page = get(app, route, q="Pine", limit=100)
        assert len(page["results"]) == 40 and page["more"]
        past = get(app, route, q="Platinum", as_of=first.memory.valid_from.isoformat())
        assert "original" in json.dumps(past) and "future" not in json.dumps(past)
        hits = get(app, route, q="Violet")["results"]
        assert len(hits) == 2 and all(x["snippet"] == "[redacted]" for x in hits)
        q = dict(workspace_project=a.project_id)
        for hit in hits:
            assert get(app, "turns/" + hit["turn_id"], **q)["content"] == "[redacted]"
        for item in [get(app, "timeline", **q, limit=100), get(app, "search", **q, q="Violet")]:
            text = json.dumps(item)
            assert all(x not in text for x in ("synthetic-operator", "private-root", "private-tail"))


def test_missing_root_bad_wal_and_swapped_directory(home):
    a, b = [make_project(home, name) for name in ("Atlas", "Birch")]
    db = ws.database(a, home)
    with client(a, b) as app:
        def isolated(reason):
            overview = get(app, "workspace/overview")
            assert overview["healthy_count"] == 1
            assert next(p for p in overview["projects"] if p["alias"] == a.alias)["status"] == reason
            assert app.get(API + "scopes", params={"workspace_project": a.project_id}).status_code == 503
            hits = get(app, "workspace/search", q="Jade", kind="decisions")["results"]
            assert len(hits) == 1 and hits[0]["workspace_project_id"] == b.project_id

        orphan = Path(str(db) + "-shm")
        orphan.write_bytes(bytes(32768))
        isolated("unreadable")
        assert orphan.stat().st_size == 32768
        orphan.rename(home / "synthetic-orphan")
        a.root.rename(home.parent / "moved")
        isolated("missing_dir")
        with linked(b.root, a.root):
            isolated("unreadable")
