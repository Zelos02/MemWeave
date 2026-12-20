"""Studio opt-in writes through the public loopback and both authoritative stores."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
from threading import Barrier

from fastapi.testclient import TestClient
import pytest

from memweave import project_runtime, studio_write
from memweave.api.app import create_app as service_app
from memweave.api.studio_console import create_app
from memweave.config import Settings
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.studio_readonly import snapshot
from memweave.sync_ledger import heads, entry
from studio_cases import SITE, TOKEN, advance, headers, seed, studio_scope, submit
from sync_cases import add, files, linked, lock, project, store, sync  # noqa: F401
from test_anchor_verify import repository
from test_storage_contract import authority, pg_authority  # noqa: F401
from test_studio_console import API, BASE, CLI, client, get, secure

WRITE = API + "decisions/update"


def test_cli_denies_direct_database_and_implicit_project(project):
    root, path, _ = project
    seed(project)
    initial = files(path)
    for source in (["--db-path", str(path)], []):
        proc = subprocess.run([*CLI, *source, "--allow-write", "--no-browser", "--port", "0"],
                              input=b"", capture_output=True, timeout=25)
        assert proc.returncode == 2 and not proc.stdout and b"--allow-write" in proc.stderr
        assert b"Traceback" not in proc.stderr and str(path).encode() not in proc.stderr
    with pytest.raises(ValueError):
        create_app(path, port=8765, allow_write=True)
    with pytest.raises(ValueError):
        create_app(path.parent / "wrong.db", port=8765, root=root, allow_write=True)
    assert files(path) == initial


def test_readonly_wal_no_mutations(project, monkeypatch):
    root, path, scope = project
    with store(path) as repo, closing(sqlite3.connect(path)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        add(repo, scope, "build", "Jade marker")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE memories SET content='pending'")
        ledger = lock(root, entry("build", "Jade marker"))
        before = files(path), files(ledger)
        assert len(before[0]) == 3
        with client(path, root=root) as ui:
            def no_token(*args):
                pytest.fail("A read-only session must never mint a token")
            monkeypatch.setattr(secrets, "token_urlsafe", no_token)
            assert get(ui, "session") == {"allow_write": False, "read_only": True}
            for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
                for endpoint in (WRITE, API + "decisions/reverify", API + "decisions/retract", API + "session"):
                    response = ui.request(method, endpoint, json={})
                    assert response.status_code == 405 and response.headers["allow"] == "GET, HEAD"
                    secure(response)
            assert get(ui, "sync-diff")["in_sync"]
            assert not get(ui, "search", q="pending")["results"]
            assert get(ui, "search", q="Jade", kind="decisions")["results"][0]["snippet"] == "Jade marker"
            assert get(ui, "overview")["read_only"]
        assert (files(path), files(ledger)) == before
        writer.rollback()


@pytest.mark.parametrize("bad", [
    {}, {"Sec-Fetch-Site": "none"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
    {**SITE, "Origin": "null"}, {**SITE, "Host": "localhost:8764"},
    [("Sec-Fetch-Site", "same-origin")] * 2, [("Sec-Fetch-Site", "same-origin"), ("Origin", BASE), ("Origin", BASE)]
])
def test_bootstrap_requires_browser_origin(project, bad):
    root, path, _ = project
    target = seed(project)
    before = files(path)
    with client(path, root=root, allow_write=True, verify=True) as ui:
        res = ui.get(API + "session", headers=bad)
        assert res.status_code == 403 and "csrf_token" not in res.text
        secure(res)
        h = headers(ui)
        token = h[TOKEN]
        assert len(token) >= 43
        info = ui.get(API + "session", headers=h).json()
        assert info == dict(read_only=False, allow_write=True, csrf_token=token,
                            write_scope=target["scope"], git_verify_enabled=True)
        assert ui.get(API + "session?scope=anything", headers=h).status_code == 403
        assert not ui.head(API + "session", headers=h).content
        assert token not in ui.get("/").text and token not in ui.get("/assets/console.js").text
        with client(path, root=root, allow_write=True) as other:
            assert headers(other)[TOKEN] != token
    assert before == files(path) and token.encode() not in path.read_bytes()


@pytest.mark.parametrize("case,status", [
    ("host",403), ("port",403), ("missing-origin",403), ("cross-origin",403), ("missing-site",403),
    ("wrong-site",403), ("missing-token",403), ("wrong-token",403), ("query",403), ("cookie",403),
    ("double-origin",403), ("double-site",403), ("double-token",403), ("double-type",415),
    ("text",415), ("charset",415), ("encoding",415), ("no-type",415), ("too-large",413), ("stream",413),
    ("duplicate",400), ("nested",400), ("invalid-utf8",400), ("control",400), ("NaN",400), ("Infinity",400),
    ("overflow",400), ("non-object",400), ("bool",400), ("extra",400), ("empty",400), ("too-long",400),
    ("invisible",400), ("bad-version",400), ("reason",400), ("paths",400), ("time",400),
])
def test_no_write_on_invalid_request(project, case, status):
    root, path, _ = project
    body = dict(seed(project), content="private-marker")
    initial = files(path)
    with client(path, root=root, allow_write=True) as ui:
        h = dict(headers(ui), **{"Content-Type": "application/json"})
        token = h[TOKEN]
        url = WRITE
        if case in ("host", "port"):
            h["Host"] = "bad.invalid:8765" if case == "host" else "localhost:8764"
        elif case.startswith("missing"):
            h.pop({"missing-origin": "Origin", "missing-site": "Sec-Fetch-Site", "missing-token": TOKEN}[case])
        elif case in ("query", "cookie"):
            h.pop(TOKEN)
            if case == "query":
                url += "?token=" + token
            else:
                h["Cookie"] = "token=" + token
        elif case in ("cross-origin", "wrong-site", "wrong-token"):
            h[{"cross-origin":"Origin", "wrong-site":"Sec-Fetch-Site", "wrong-token":TOKEN}[case]] = "null"
        elif case.startswith("double"):
            key = {"double-origin":"Origin", "double-site":"Sec-Fetch-Site", "double-token":TOKEN,
                   "double-type":"Content-Type"}[case]
            h = [*h.items(), (key, h[key])]
        elif case in ("text", "charset"):
            h["Content-Type"] = "text/plain" if case == "text" else "application/json; charset=utf-16"
        elif case == "encoding":
            h["Content-Encoding"] = "gzip"
        elif case == "no-type":
            del h["Content-Type"]
        body.update({"bool":dict(expected_version=True), "extra":dict(source_type="unknown"),
                     "empty":dict(content="  "), "too-long":dict(content="x"*2001), "invisible":dict(content="a\u200b"),
                     "bad-version":dict(expected_version=0), "reason":dict(reason="a"*401),
                     "paths":dict(paths=["a"]*65), "time":dict(as_of="now")}.get(case, {}))
        raw = json.dumps(body).encode()
        raw = {"duplicate":b'{"content":"extra",'+raw[1:], "nested":b'{"z":{"a":1,"a":2}}',
               "invalid-utf8":b"\xff", "control":b'{"a":"\x01"}', "non-object":b"[]",
               "NaN":b'{"a":NaN}', "Infinity":b'{"a":Infinity}', "overflow":b'{"a":1e9999}',
               "too-large":b" "*65537, "stream":iter([b" "*60000,b" "*5537])}.get(case, raw)
        result = ui.post(url, headers=h, content=raw)
        secure(result)
        assert result.status_code == status and token not in result.text and "private-marker" not in result.text
    assert files(path) == initial


def test_reverify_git_multi_path_and_cleanup(project):
    root, path, _ = project
    first, change, _ = repository(root, {"app.py":b"old\n", "second.py":b"old\n"})
    target = seed(project, code_anchors={"paths":["second.py","app.py"], "commit_sha":first,
                                          "snippet_hash":sha256(b"old").hexdigest()})
    final = change({"app.py":b"new\n", "second.py":b"old\n"})
    with client(path, root=root, allow_write=True, verify=True) as ui:
        old, = get(ui, "decisions")["decisions"]
        assert old["verification"] == "NEEDS_REVERIFY"
        reply = submit(ui, "reverify", dict(target, reason="Reviewed both"))
        assert reply["version"] == 2 and reply["action"] == "UPDATE"
        current, = get(ui, "decisions")["decisions"]
        assert current["verification"] == "OK" and current["commit_sha"] == [final]
        assert sorted(current["paths"]) == ["app.py","second.py"] and current["content"] == old["content"]
        assert current["source_type"] == "human_confirmed" and current["recorded_by_agent"] == "studio"
        assert "Reviewed both" in get(ui, "slots/build/history")["audits"][-1]["reason"]
        with snapshot(path) as db:
            rows = db.execute("SELECT memory_id,snippet_hash FROM memory_code_anchors").fetchall()
            assert len(rows) == 4 and all(bool(h) == (m == old["memory_id"]) for m,h in rows)
        next_target = advance(target, reply)
        submit(ui, "update", dict(next_target, content="new text", paths=["app.py"]))
        assert get(ui, "decisions")["decisions"][0]["verification"] == "OK"


@pytest.mark.parametrize("case", ["missing","dirty","staged","untracked","ignored","no-git","no-head",
                                  "no-anchors","off","escape","junction","directory","sensitive","assume"])
def test_uncertain_anchor_never_advances(project, case):
    root, path, _ = project
    name = "app.py"
    extra = {}
    if case != "no-git":
        base, _, git = repository(root)
        if case == "missing":
            (root/name).unlink()
        if case in ("dirty","staged","assume"):
            if case == "assume":
                git("update-index","--assume-unchanged",name)
            (root/name).write_bytes(b"dirty\n")
            if case == "staged":
                git("add","--",name)
        if case in ("untracked","ignored"):
            name = "untracked.py"
            (root/name).write_bytes(b"new")
            if case == "ignored":
                (root/".git"/"info").mkdir(exist_ok=True)
                (root/".git"/"info"/"exclude").write_text(name+"\n", encoding="utf8")
        if case == "no-head":
            (root/".git"/"HEAD").write_bytes(b"ref: refs/heads/unborn\n")
        extra["commit_sha"] = base
    else:
        (root/name).write_bytes(b"local")
    if case == "directory":
        name = "directory"
        (root/name).mkdir()
    anchors = None if case == "no-anchors" else dict(paths=[name], **extra)
    target = seed(project, code_anchors=anchors)
    before = files(path)
    with client(path, root=root, verify=case!="off", allow_write=True) as ui:
        if case in ("escape", "sensitive", "junction"):
            name = {"escape":"../app.py", "sensitive":".env-example", "junction":"dir/app.py"}[case]
            outside = root.parent/"outside"
            outside.mkdir()
            with linked(outside, root/"dir"):
                reason = submit(ui, "update", dict(target, paths=[name], content="safe"),409)
            assert reason["error"] == "invalid_anchor"
        else:
            reason = submit(ui, "reverify", target,409)
            expected = {"missing":"file_missing", "off":"verification_disabled", "no-git":"git_unavailable",
                        "no-head":"git_unavailable", "no-anchors":"invalid_anchor", "directory":"invalid_anchor"}
            assert reason["reasons"] == [expected.get(case,"working_changes")]
    assert before == files(path)


def test_no_verify_edit_conflict_history_and_tombstone(project, capsys):
    root, path, scope = project
    target = seed(project,code_anchors={"paths":["app.py"]})
    with client(path,root=root,verify=False,allow_write=True) as ui:
        first = get(ui,"decisions")["decisions"][0]
        change = dict(target,content="  Ruby marker   ")
        assert submit(ui, "update",dict(change,paths=["app.py"]),409)["error"] == "verification_disabled"
        h = dict(headers(ui), **{"Content-Type":"application/json; charset=utf-8"})
        raw = json.dumps(change).encode()
        res = ui.post(WRITE,headers=h,content=raw.ljust(65536))
        assert res.status_code == 200 and res.json()["version"] == 2
        second = get(ui,"decisions")["decisions"][0]
        assert second["content"] == "Ruby marker" and second["verification"] == "UNKNOWN" and not second["paths"]
        before = files(path)
        assert submit(ui,"update",change,409)["current_version"] == 2
        assert submit(ui,"retract",dict(target,expected_version=2),409)["current_version"] == 2
        assert files(path) == before
        answer = submit(ui,"retract",dict(advance(target,res.json()),reason="retired"))
        assert answer["action"] == "DELETE" and answer["version"] == 3
        assert get(ui,"decisions")["decisions"] == []
        assert submit(ui,"retract",advance(target,res.json()),409)["current_version"] == 3
        history = get(ui,"slots/build/history")
        assert [v["version"] for v in history["versions"]] == [1,2,3]
        assert [v["operation"] for v in history["audits"]] == ["ADD","UPDATE","RETRACT"]
        assert history["versions"][-1]["tombstone"] and history["versions"][-1]["content"] == ""
        for expected in (first,second):
            old, = get(ui,"decisions",as_of=expected["valid_from"])["decisions"]
            assert old["content"] == expected["content"] and old["version"] == expected["version"]
    with snapshot(path) as db:
        assert heads(db,scope)["build"].item == entry("build",None)
        assert db.execute("SELECT COUNT(*) FROM turn_provenance WHERE source_type='human_confirmed' "
                          "AND recorded_by_agent='studio'").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM memories_fts WHERE memory_id=?", (second["memory_id"],)).fetchone()[0] == 1
    sync(capsys,"export","--apply")
    assert json.loads((root/".memweave/decisions.lock.json").read_bytes())["decisions"] == [entry("build",None)]


def test_unconfirmed_withdrawal_does_not_forge_prior_source(project):
    root,path,_ = project
    target = seed(project,source="assistant_checkpoint")
    before = files(path)
    with client(path,root=root,allow_write=True) as ui:
        assert submit(ui,"retract",target,409)["error"] == "confirmation_required"
        assert files(path) == before
        reply = submit(ui,"update",dict(target,content="Human revision"))
        assert submit(ui,"retract",advance(target,reply))["version"] == 3


@pytest.mark.parametrize("field", ["tenant_id","user_id","project_id","task_id"])
def test_cannot_write_other_scope(project, field):
    root,path,scope = project
    target = seed(project)
    foreign = scope.model_copy(update={field:"foreign"})
    with store(path) as repo:
        _, result = add(repo,foreign,"build","other")
    before = files(path)
    with client(path,root=root,allow_write=True) as ui:
        sid = studio_write.scope_id(foreign)
        assert get(ui,"overview",scope=sid)["read_only"]
        assert not get(ui,"overview",scope=target["scope"])["read_only"]
        submit(ui,"retract",dict(target,scope=sid,memory_id=result.memory.memory_id),403)
        submit(ui,"retract",dict(target,memory_id=result.memory.memory_id),409)
        submit(ui,"update",dict(target,content="new",**{field:"foreign"}),400)
    assert before == files(path)


@pytest.mark.parametrize("descriptor", [b"{", b"{}", b'{"port":0,"port":1}', b" "*8193])
def test_unverifiable_service_never_falls_back(project, monkeypatch, descriptor):
    root,path,_ = project
    target = seed(project)
    marker = path.parent.parent/"server.json"
    marker.write_bytes(descriptor)
    before = files(path)
    monkeypatch.setattr(studio_write,"_embedded",lambda *a: pytest.fail("Unsafe fallback"))
    with client(path,root=root,allow_write=True) as ui:
        assert submit(ui,"update",dict(target,content="new"),503)["error"] == "unverified_service"
    assert before == files(path) and marker.read_bytes() == descriptor


def test_authenticated_service_updates_indexes(project, monkeypatch):
    root,path,scope = project
    target = seed(project)
    launcher = root/"integrations/codex/launcher.py"
    shutil.copytree(Path(__file__).resolve().parents[1]/"integrations/codex",launcher.parent,
                    ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.delenv("MEMWEAVE_PROJECT_HOME")
    monkeypatch.delenv("CHAT_THINKING")
    monkeypatch.setenv("MEMWEAVE_CODEX_HOME",str(path.parent.parent))
    monkeypatch.setenv("MEMWEAVE_MODE","local")
    cache = os.environ.get("MEMWEAVE_TEST_EMBED_CACHE")
    if cache:
        monkeypatch.setenv("MEMWEAVE_LOCAL_PRESET","local-hybrid")
        monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR",cache)

    def control(name):
        subprocess.run([sys.executable,"-B",str(launcher),name],cwd=root,check=True,capture_output=True,timeout=75)

    try:
        control("ensure")
        service = project_runtime.discover_running_service(root)
        assert service and service.hybrid == bool(cache)
        monkeypatch.setattr(SQLiteRepository,"initialize",lambda *a: pytest.fail("Bypassed daemon"))
        with client(path,root=root,allow_write=True) as ui:
            with monkeypatch.context() as m:
                m.setattr(studio_write.project_modes,"compatible",lambda *a:False)
                submit(ui,"update",dict(target,content="not committed"),409)
            reply = submit(ui,"update",dict(target,content="Indigo marker"))
            assert reply["version"] == 2
            assert submit(ui,"retract",target,409)["current_version"] == 2
            with snapshot(path) as db:
                assert heads(db,scope)["build"].item == entry("build","Indigo marker")
                assert db.execute("SELECT count(*) FROM memories_fts WHERE memory_id=?",(reply["memory_id"],)).fetchone()[0] == 1
            if cache:
                import sqlite_vec
                with closing(sqlite3.connect(path)) as db:
                    db.enable_load_extension(True)
                    sqlite_vec.load(db)
                    db.enable_load_extension(False)
                    for kind in ("turn","memory"):
                        assert db.execute("SELECT count(*) FROM mw_vec_"+kind).fetchone()[0] >= 1
            assert submit(ui,"retract",advance(target,reply))["action"] == "DELETE"
            with snapshot(path) as db:
                assert heads(db,scope)["build"].item == entry("build",None)
    finally:
        if (path.parent.parent/"server.json").exists():
            control("stop")


def test_internal_route_hidden_authenticated_and_loopback(project):
    root,path,scope = project
    command = seed(project)
    config = Settings.from_mapping({"MEMWEAVE_MODE":"local","MEMWEAVE_SQLITE_PATH":str(path),
        "MEMWEAVE_API_KEY":secrets.token_hex(32),**{"MEMWEAVE_DEFAULT_"+k.upper():v for k,v in scope.model_dump().items()}})
    assert studio_write.ROUTE not in {r.path for r in service_app().routes}
    app = service_app(config,start_worker=False)
    assert studio_write.ROUTE in {r.path for r in app.routes} and studio_write.ROUTE not in app.openapi()["paths"]
    auth = {"Authorization":"Bearer "+config.api_key}
    msg = dict(action="retract",command=command,verify=False,profile="bm25",project_id=scope.project_id)
    with TestClient(app) as ui:
        assert ui.post(studio_write.ROUTE,json=msg).status_code == 401
        assert ui.post(studio_write.ROUTE,json=msg,headers=auth).status_code == 403
        with TestClient(app,client=("127.0.0.1",3485)) as local:
            for changes in ({"project_id":"wrong"},{"profile":"wrong"},{"extra":"field"}):
                assert local.post(studio_write.ROUTE,json={**msg,**changes},headers=auth).status_code in (403,409)
    with snapshot(path) as db:
        assert heads(db,scope)["build"].version == 1


def test_authority_one_winner_and_rollback(project, authority, monkeypatch):
    root,_,_ = project
    scope = studio_scope(root)
    _, saved = add(authority,scope,"build","initial")
    target = dict(scope=studio_write.scope_id(scope),slot_key="build",expected_version=1,
                  memory_id=saved.memory.memory_id,content="edited")
    barrier = Barrier(2)

    def race(_):
        barrier.wait(timeout=20)
        try:
            return studio_write.commit(authority,scope,"update",target,None,len)[1]
        except studio_write.Rejected as err:
            return err

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(race,range(2)))
    error, = [x for x in outcomes if isinstance(x,studio_write.Rejected)]
    edited, = [x for x in outcomes if not isinstance(x,studio_write.Rejected)]
    assert error.status == 409 and error.data["current_version"] == 2 and edited.memory.version == 2
    retract = dict(target,expected_version=2,memory_id=edited.memory.memory_id)
    del retract["content"]
    original = authority._record_event

    def rollback(*args):
        original(*args)
        raise RuntimeError("injected rollback")

    with monkeypatch.context() as m:
        m.setattr(authority,"_record_event",rollback)
        with pytest.raises(RuntimeError,match="injected rollback"):
            studio_write.commit(authority,scope,"retract",retract,None,len)
    assert len(authority.task_history(scope,"build")) == 2
    _, deleted = studio_write.commit(authority,scope,"retract",retract,None,len)
    assert deleted.audit.action == "DELETE" and not authority.list_memories(scope)
    for expected in (saved.memory, edited.memory):
        previous, = authority.list_memories(scope,"as_of",expected.valid_from)
        assert previous.memory_id == expected.memory_id and previous.content == expected.content
    with authority._connection() as db:
        assert heads(db,scope,parameter=authority._parameter)["build"].item == entry("build",None)
        for name in ("turns","memories","memory_audit_logs","turn_provenance"):
            assert db.execute("SELECT count(*) AS n FROM "+name).fetchone()["n"] == 3
