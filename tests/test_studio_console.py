"""Exercise the isolated Studio surface with synthetic SQLite, Git and loopback fixtures."""
import hashlib
import inspect
import json
import mmap
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from memweave.api.studio_console import create_app
from memweave.project_runtime import project_scope
from memweave.studio_readonly import snapshot

BASE = "http://127.0.0.1:8765"
API = "/api/studio/"
CLI = [sys.executable, "-B", "-m", "memweave", "studio"]
T1, T2, T3 = ("2026-04-02T00:00:0" + str(i) + "Z" for i in range(1, 4))
FIRST, NEXT, LATE, OTHER = (str(UUID(int=i)) for i in range(1, 5))
SCOPE = dict(tenant_id="studio", user_id="ada", project_id="ledger", task_id="build")
QUOTE = '中文  \n<script>alert(1)</script>\n  "raw" & <img onerror=alert(2)>'
OPTIONAL = ("turn_provenance", "memory_code_anchors", "memory_audit_logs", "entity_dossiers", "session_scenes")


def initialize(db):
    db.executescript(files("memweave").joinpath("storage", "schema.sql").read_text(encoding="utf8"))


def insert(db, table, **row):
    db.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
               tuple(row.values()))


def populate(path, scope=SCOPE, commit=None, *, other_scope=None):
    key = json.dumps(list(scope.values()), separators=(",", ":"))
    with closing(sqlite3.connect(path)) as db, db:
        initialize(db)
        db.execute("ALTER TABLE memories ADD COLUMN is_tombstone INTEGER DEFAULT 0")
        for i, (uid, when, text, action) in enumerate([
            (FIRST, T1, "Use blue builds", "ADD"), (NEXT, T2, "Use green builds", "UPDATE"),
            (LATE, T3, "late orange", "REJECTED_STALE"),
        ], 1):
            session = "early" if i == 1 else "review"
            insert(db, "turns", **scope, turn_id=uid, session_id=session, token_count=5, role="user",
                   content=QUOTE if i == 2 else text, created_at=when)
            insert(db, "turn_provenance", turn_id=uid, scope_key=key, source_type="human_confirmed",
                   recorded_by_agent="reviewer", event_time=T3 if i == 1 else when)
            if i != 3:
                insert(db, "memories", **{"scope_" + k: v for k, v in scope.items()}, scope_key=key,
                       memory_id="m" + str(i), scope_session_id=session, scope_agent_id="reviewer",
                       visibility="task", memory_type="decision", slot_key="build_color", content=text,
                       value_json=json.dumps({"color": text.split()[1]}), version=i, valid_from=when,
                       valid_to=T2 if i == 1 else None, status="superseded" if i == 1 else "active",
                       source_turn_id=uid, source_turn_seq=i, created_by="explicit_api")
            insert(db, "memory_audit_logs", audit_id="a" + str(i), action=action, source_turn_id=uid,
                   source_turn_seq=i, reason=text, created_at=when, scope_key=key, slot_key="build_color",
                   memory_type="decision")
        if other_scope is None:
            other_scope = dict(scope, task_id="z-other")
        insert(db, "turns", **other_scope, turn_id=OTHER, session_id="foreign",
               token_count=1, role="assistant", content="other-task-text", created_at=T3)
        if commit:
            insert(db, "memory_code_anchors", memory_id="m2", scope_key=key, anchor_id="a", rel_path="app.py",
                   commit_sha=commit)
        knowledge = dict(**scope, source_turn_ids=json.dumps([NEXT]), version=1,
                         summary_json=json.dumps({"choice": "green"}), updated_at=T3)
        insert(db, "entity_dossiers", **knowledge, dossier_id="d", entity_key="c", entity_name="Color",
               source_memory_ids='["m2"]')
        insert(db, "session_scenes", **knowledge, scene_id="s", title="Review", session_id="review",
               content="scene", start_turn_seq=2, end_turn_seq=3)


def client(path, **kwargs):
    return TestClient(create_app(path, port=8765, **kwargs), base_url=BASE)


@pytest.fixture
def path(tmp_path):
    db = tmp_path / "studio.sqlite3"
    populate(db)
    return db


@pytest.fixture
def ui(path):
    with client(path) as c:
        yield c


def get(c, route, **params):
    res = c.get(API + route, params=params)
    assert res.status_code == 200, res.text
    return res.json()


def secure(res):
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert res.headers["referrer-policy"] == "no-referrer"
    assert res.headers["cross-origin-resource-policy"] == "same-origin"
    assert "access-control-allow-origin" not in res.headers
    policy = res.headers["content-security-policy"].split("; ")
    assert {"script-src 'self'", "style-src 'self'", "img-src 'self' data:", "connect-src 'self'",
            "frame-ancestors 'none'", "object-src 'none'", "base-uri 'none'", "form-action 'none'",
            "default-src 'self'"} <= set(policy)
    assert "unsafe-" not in str(policy)


@pytest.mark.parametrize("host", ["localhost:8765", "[::1]:8765", "127.0.0.1:8765"])
def test_same_origin(ui, host):
    headers = {"Host": host, "Origin": "http://" + host, "Sec-Fetch-Site": "same-origin"}
    response = ui.get(API + "overview", headers=headers)
    assert response.status_code == 200 and response.json()["read_only"]
    secure(response)
    head = ui.head(API + "overview", headers=headers)
    assert head.status_code == 200 and not head.content
    assert head.headers["content-length"] == str(len(response.content))
    secure(head)


@pytest.mark.parametrize("headers", [
    {"Host": v} for v in ("invalid.example:8765", "localhost", "[::1]:8766", "127.0.0.1:80", "127.1:8765",
                           "localhost.:8765", "localhost:08765", "localhost:8765@invalid.example")
] + [{"Origin": v} for v in ("null", "https://127.0.0.1:8765", "http://localhost:8765",
                              "http://127.0.0.1:8765/", "http://invalid.example")] + [
    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
    [("Origin", BASE), ("Origin", BASE)], [("Sec-Fetch-Site", "none"), ("Sec-Fetch-Site", "cross-site")],
    [("Host", "localhost:8765"), ("Host", "127.0.0.1:8765")],
])
def test_rebinding_and_cross_site(ui, headers):
    for url in ("/", API + "overview", API + "export"):
        res = ui.get(url, headers=headers)
        assert res.status_code == 403 and "invalid.example" not in res.text
        secure(res)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "TRACE", "OPTIONS"])
def test_no_mutating_surface(ui, method):
    for route in ("/", API + "timeline", "/mcp"):
        result = ui.request(method, route, content=b"cannot-write")
        assert result.status_code == 405 and result.headers["allow"] == "GET, HEAD"
        secure(result)


def test_static_and_no_demo_routes(ui):
    page = ui.get("/")
    secure(page)
    assert '<script type="module" src="/assets/console.js"></script>' in page.text
    js = ui.get("/assets/console.js")
    assert "createElement" in js.text and "textContent" in js.text and "innerHTML" not in js.text
    assert ui.get("/assets/console.css").headers["content-type"].startswith("text/css")
    for url in ("/docs", "/openapi.json", "/mcp", "/assets/index.html", "/api/studio/unknown"):
        res = ui.get(url)
        assert res.status_code == 404
        secure(res)


def test_read_only_session_and_search_have_the_original_security_headers(ui):
    for route in ("session", "search?q=builds", "sync-diff"):
        reply = ui.get(API + route)
        assert reply.status_code == 200 and "csrf_token" not in reply.text
        secure(reply)
        head = ui.head(API + route)
        assert head.status_code == 200 and head.content == b""
        secure(head)
    assert get(ui, "session") == {"read_only": True, "allow_write": False}
    assert get(ui, "sync-diff") == {"present": False, "available": False}


@pytest.mark.parametrize("suffix", ["scopes?as_of=bad", "timeline?as_of=2026-01-01", "decisions?status=abc",
                                    "timeline?limit=101", "timeline?offset=-1", "scopes?q=a&q=b",
                                    "export?format=html", "overview?scope=unknown", "timeline?query=bad"])
def test_invalid_filters(ui, suffix):
    response = ui.get(API + suffix)
    assert response.status_code == 400
    secure(response)


def test_decision_history_and_stale(ui):
    stats = get(ui, "overview")
    assert stats["counts"] == dict(active_decisions=1, turns=3, history=1, audits=3, rejected_stale=1,
                                   NEEDS_REVERIFY=0, OK=0, UNKNOWN=1, entity_dossiers=1, session_scenes=1)
    assert stats["fingerprint"] == get(ui, "overview", fingerprint=1)["fingerprint"]
    item, = get(ui, "decisions", task_id="build", status="UNKNOWN", q="GREEN")["decisions"]
    assert item["value"] == {"color": "green"} and item["version"] == 2 and item["source_turn_id"] == NEXT
    assert item["source_type"] == "human_confirmed" and item["recorded_by_agent"] == "reviewer"
    assert "untrusted" in item["prompt"] and item["slot_key"] in item["prompt"]
    assert get(ui, "decisions", q="' OR 1=1 --")["decisions"] == []
    chain = get(ui, "slots/build_color/history")
    assert chain == get(ui, "slots/selected/history", slot_id=item["slot_id"])
    assert [x["version"] for x in chain["versions"]] == [1, 2]
    assert [x["action"] for x in chain["audits"]] == ["ADD", "UPDATE", "REJECTED_STALE"]
    assert [x["source_turn_id"] for x in chain["audits"]] == [FIRST, NEXT, LATE]


def test_tombstone(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE memories SET is_tombstone=1 WHERE version=2")
        db.execute("UPDATE memory_audit_logs SET action='DELETE' WHERE audit_id='a2'")
    with client(path) as c:
        assert not get(c, "decisions")["decisions"]
        history = get(c, "slots/build_color/history")
        assert history["versions"][-1]["tombstone"]
        assert history["audits"][1]["action"] == "DELETE" and history["audits"][1]["operation"] == "RETRACT"


def test_timeline_as_of_at_boundary(ui):
    at = "2026-04-02T08:00:01+08:00"
    for route in ("scopes", "timeline", "decisions", "knowledge", "overview", "slots/build_color/history",
                  "turns/" + FIRST, "export"):
        res = ui.get(API + route, params={"as_of": at})
        assert res.status_code == 200
        assert all(v not in res.text for v in (NEXT, LATE, OTHER, T2, T3, "green", "orange", "z-other"))
    assert get(ui, "turns/" + FIRST, as_of=at)["event_time"] is None
    assert ui.get(API + "turns/" + NEXT, params={"as_of": at}).status_code == 404
    assert get(ui, "knowledge", as_of=at)["historical_hidden"]
    assert get(ui, "slots/build_color/history", as_of=at)["versions"][0]["valid_to"] is None
    assert get(ui, "overview", as_of=at)["counts"]["history"] == 0
    assert get(ui, "scopes", as_of=at)["sessions"] == ["early"]
    for when, version in [(T1, 1), ("2026-04-02T00:00:01.999999Z", 1), (T2, 2)]:
        mem, = get(ui, "timeline", as_of=when)["memories"]
        assert mem["version"] == version


def test_timeline_paging_and_verbatim(ui):
    data = get(ui, "scopes")
    assert len(data["scopes"]) == 2 and len(data["timestamps"]) == 3
    assert data["sessions"] == ["early", "review"]
    assert get(ui, "timeline", limit=1)["more"]
    assert get(ui, "timeline", limit=1, offset=1)["turns"][0]["turn_id"] == NEXT
    assert len(get(ui, "timeline", session_id="review", q="ALERT")["turns"]) == 1
    assert not get(ui, "timeline", session_id="early", q="alert")["turns"]
    res = ui.get(API + "turns/" + NEXT)
    assert res.headers["content-type"].startswith("application/json")
    assert res.json()["content"] == QUOTE
    assert ui.get(API + "turns/" + OTHER).status_code == 404
    assert get(ui, "turns/" + OTHER, task_id="z-other")["content"] == "other-task-text"
    assert not get(ui, "decisions", task_id="z-other")["decisions"]


def test_ambiguous_task_and_source_isolation(tmp_path):
    path = tmp_path / "studio.sqlite3"
    populate(path, other_scope=dict(SCOPE, tenant_id="z", task_id="build"))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE session_scenes SET source_turn_ids=?", (json.dumps([OTHER]),))
    with client(path) as c:
        choices = get(c, "scopes")["scopes"]
        assert len(choices) == 2 and choices[0]["id"] != choices[1]["id"]
        assert c.get(API + "overview?task_id=build").status_code == 400
        assert c.get(API + "turns/" + OTHER, params=SCOPE).status_code == 404
        assert not get(c, "knowledge", scope=choices[0]["id"])["session_scenes"]
        assert get(c, "turns/" + OTHER, scope=choices[1]["id"])["content"] == "other-task-text"


def test_knowledge_links(ui):
    records = get(ui, "knowledge")
    for table in ("entity_dossiers", "session_scenes"):
        item, = records[table]
        assert item["summary"]["choice"] == "green"
        uid, = item["source_turn_ids"]
        assert get(ui, "turns/" + uid)["content"] == QUOTE


@pytest.mark.parametrize("missing", [*OPTIONAL, "all"])
def test_legacy_tables(path, missing):
    with closing(sqlite3.connect(path)) as db, db:
        for table in OPTIONAL if missing == "all" else [missing]:
            db.execute("DROP TABLE " + table)
        db.execute("ALTER TABLE memories DROP COLUMN is_tombstone")
    before = path.read_bytes()
    with client(path) as c:
        for route in ("overview", "scopes", "timeline", "decisions", "slots/build_color/history",
                      "turns/" + NEXT, "knowledge"):
            data = get(c, route)
            assert data["available"] == {t: missing not in ("all", t) for t in OPTIONAL}
        for t in ("entity_dossiers", "session_scenes"):
            assert bool(data[t]) == (missing not in ("all", t))
        assert c.get(API + "export").status_code == 200
    assert before == path.read_bytes()


def test_privacy_and_allowlisted_exports(path, monkeypatch):
    private = ["sk-" + "9" * 32, "only-here." + "internal", "Q:" + "/home/masked", "/home/" + "private"]
    secret = " ".join(private)
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", str(path.parent / "empty-cache"))
    monkeypatch.setenv("MEMWEAVE_MODE", "local")
    monkeypatch.setenv("MEMWEAVE_API_KEY", secret)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE memories SET content=?,value_json=? WHERE version=2",
                   (secret, json.dumps({"password": "not-for-copying"})))
        db.execute("UPDATE memory_audit_logs SET reason=?", (secret,))
    with client(path) as c:
        doctor = get(c, "doctor")
        assert not doctor["console_egress"] and doctor["mode_source"] == "env"
        assert doctor["models"] == {"e5": False, "bge_m3": False} and "modules" in doctor["data_egress"]
        assert get(c, "turns/" + NEXT)["content"] == QUOTE
        for url in ("decisions", "slots/build_color/history", "timeline", "doctor", "overview"):
            body = json.dumps(get(c, url))
            assert all(t not in body for t in [*private, "not-for-copying", path.name, "empty-cache"])
        for fmt in ("json", "markdown"):
            reply = c.get(API + "export", params={"format": fmt})
            assert reply.status_code == 200 and reply.headers["content-disposition"].startswith("attachment;")
            secure(reply)
            assert "分享前" in reply.text and "REJECTED_STALE" in reply.text
            assert all(x not in reply.text for x in [*private, "not-for-copying", NEXT, "build_color",
                                                      "blue", "orange", "<script", "onerror", "reviewer"])
            if fmt == "json":
                assert reply.json()["decisions"][0]["version"] == 2


def test_real_git_and_verification_boundaries(tmp_path):
    from test_anchor_verify import repository

    root = tmp_path / "project"
    head, _, _ = repository(root, {"app.py": b"original\n", "sibling.py": b"stable\n"})
    scope = {k: project_scope(root)[k] for k in SCOPE}
    db = tmp_path / "project.sqlite3"
    populate(db, scope, head)
    with client(db, root=root, verify=True) as c:
        (root / "sibling.py").write_bytes(b"sibling changed\n")
        ok, = get(c, "decisions", status="OK")["decisions"]
        assert ok["paths"] == ["app.py"] and ok["commit_sha"] == [head] and not ok["reasons"]
        (root / "app.py").write_bytes(b"changed file\n")
        changed, = get(c, "decisions", status="NEEDS_REVERIFY")["decisions"]
        assert changed["reasons"] == ["path_changed:app.py"]
        assert get(c, "overview")["counts"]["NEEDS_REVERIFY"] == 1
        assert get(c, "decisions", as_of=T2)["decisions"][0]["verification"] == "UNKNOWN"
        (root / "app.py").unlink()
        assert "file_missing:app.py" in get(c, "decisions")["decisions"][0]["reasons"]
    for options in ({"root": root, "verify": False}, {}):
        with client(db, **options) as c:
            assert not get(c, "overview")["git_enabled"]
            assert get(c, "decisions")["decisions"][0]["verification"] == "UNKNOWN"


def test_missing_project_and_db_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMWEAVE_PROJECT_HOME", str(tmp_path / "no-runtime"))
    for args in (["--db-path", str(tmp_path / "missing.sqlite3")], ["--project", str(tmp_path)]):
        res = subprocess.run([*CLI, "--no-browser", "--port", "0", *args], capture_output=True, timeout=45)
        assert res.returncode == 2 and b"memweave setup --project ." in res.stderr
        assert b"missing.sqlite3" not in res.stderr and b"Traceback" not in res.stderr
        assert not list(tmp_path.iterdir())
    with client(tmp_path / "missing.sqlite3") as c:
        res = c.get(API + "overview")
        assert res.status_code == 503 and "missing.sqlite3" not in res.text
        secure(res)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("args", [
    ["--host", "0.0.0.0"], ["--host", "localhost"], ["--host", "::"], ["--host", "192.0.2.1"],
    ["--host", "127.0.0.2"], ["--port", "-1"], ["--port", "65536"], ["--project", "."],
])
def test_refuse_bind_and_conflicting_sources(path, args):
    res = subprocess.run([*CLI, "--no-browser", "--db-path", str(path), *args], capture_output=True, timeout=35)
    assert res.returncode == 2 and not res.stdout and b"Traceback" not in res.stderr


def test_loopback_cli_port_zero(path):
    help_text = subprocess.check_output([*CLI, "--help"], timeout=30)
    for flag in (b"--project", b"--db-path", b"--no-browser", b"--no-verify", b"--port", b"--host"):
        assert flag in help_text
    before = path.read_bytes()
    with ThreadPoolExecutor(1) as pool, subprocess.Popen(
        [*CLI, "--db-path", str(path), "--port", "0", "--no-browser", "--no-verify"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as p:
        try:
            url = urlsplit(pool.submit(p.stdout.readline).result(timeout=45).decode("ascii").split()[-1])
            assert url.hostname == "127.0.0.1" and url.port
            for route, headers, status in [
                ("/", {}, 200), (API + "timeline", {}, 200), (API + "export", {"Origin": "null"}, 403),
                (API + "doctor", {"Host": "localhost:0"}, 403),
                (API + "overview", {"Sec-Fetch-Site": "cross-site"}, 403),
            ]:
                with closing(HTTPConnection(url.hostname, url.port, timeout=15)) as conn:
                    conn.request("GET", route, headers=headers)
                    response = conn.getresponse()
                    assert response.status == status and response.read()
                    secure(response)
        finally:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=15)
    assert before == path.read_bytes()


def test_incomplete_sidecar_and_unrecognized_db(tmp_path):
    path = tmp_path / "empty.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE unrelated(data)")
    with client(path) as c:
        assert c.get(API + "overview").status_code == 503
        wal = Path(str(path) + "-wal")
        wal.write_bytes(b"not-a-wal")
        assert c.get(API + "overview").status_code == 503
        assert not Path(str(path) + "-shm").exists()
        assert wal.read_bytes() == b"not-a-wal"


def writer():
    """Separate SQLite writer. Keep a pending transaction open at each read barrier."""
    import sqlite3
    import sys

    db = sqlite3.connect(sys.argv[1], timeout=0)
    assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    db.execute("PRAGMA wal_autocheckpoint=0")
    for n in range(1, 10):
        key, at = str(n), "2026-05-01T00:00:0" + str(n) + "Z"
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO turns(turn_id,tenant_id,user_id,project_id,task_id,session_id,role,content,"
                   "token_count,created_at) VALUES (?,'a','b','c','d','s','user',?,1,?)", (key, key, at))
        db.execute("""INSERT INTO memories(memory_id,scope_key,scope_tenant_id,scope_user_id,scope_project_id,
                    scope_task_id,scope_session_id,scope_agent_id,visibility,memory_type,slot_key,content,version,
                    status,valid_from,source_turn_id,source_turn_seq,created_by)
                    VALUES (?, '["a","b","c","d"]','a','b','c','d','s','r','task','decision',?,?,1,
                    'active',?,?,?,'explicit_api')""", (key, key, key, at, key, n))
        if n > 1:
            print(n - 1, flush=True)
            if sys.stdin.readline().strip() != "advance":
                break
        if n < 9:
            db.commit()
        else:
            db.rollback()
    db.close()


def digest_files(folder):
    result = {}
    for file in folder.iterdir():
        # On Windows the writer locks individual SHM bytes. A read-only map
        # can inspect all bytes without acquiring or mutating any of the locks.
        with file.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            result[file.name] = hashlib.sha256(data).digest()
    return result


def test_live_wal_readonly_process_guard(tmp_path, record_property, monkeypatch):
    db_path = tmp_path / "live.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        initialize(db)
    writes, connections, statements = [], [], []
    active = False

    def guard(event, args):
        if not active:
            return
        if event == "sqlite3.connect":
            connections.append(str(args[0]))
            assert str(args[0]).endswith("?mode=ro&immutable=1")
        if event == "open" and not isinstance(args[0], int):
            if not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                return
        elif event not in {"os.remove", "os.rename", "os.mkdir", "os.truncate", "os.chmod", "os.rmdir"}:
            return
        if any(isinstance(v, str) and str(tmp_path) in v for v in args):
            writes.append(event)
            raise AssertionError("Writer operation in Studio process")

    connect = sqlite3.connect
    internal = "ATTACH x AS 'main'"
    loads = []
    detached = 0

    class ObservedConnection(sqlite3.Connection):
        def deserialize(self, *args, **kwargs):
            # Match only SQLite's exact internal trace, only during this call.
            trace = []
            self.set_trace_callback(trace.append)
            try:
                return super().deserialize(*args, **kwargs)
            finally:
                self.set_trace_callback(statements.append)
                self.counts.append(trace.count(internal))
                statements.extend(sql for sql in trace if sql != internal)

    def observed(*args, **kwargs):
        connection = connect(*args, factory=ObservedConnection, **kwargs)
        connection.counts = []
        loads.append(connection.counts)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", observed)
    sys.addaudithook(guard)
    cmd = [sys.executable, "-B", "-c", inspect.getsource(writer) + "\nwriter()", str(db_path)]
    stamps = set()
    with client(db_path) as c, ThreadPoolExecutor(1) as pool, subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as child:
        try:
            for count in range(1, 9):
                line = pool.submit(child.stdout.readline).result(timeout=30)
                assert line.strip() == str(count).encode()
                before = digest_files(tmp_path)
                assert set(before) == {db_path.name + ext for ext in ("", "-wal", "-shm")}
                active = True
                with snapshot(db_path) as view:
                    assert view.execute("PRAGMA query_only").fetchone()[0] == 1
                    assert view.execute("PRAGMA trusted_schema").fetchone()[0] == 0
                    in_memory = [row[2] == "" for row in view.execute("PRAGMA database_list") if row[1] == "main"]
                    assert in_memory == [True], "Expected one detached, in-memory main database"
                    detached += 1
                stats = get(c, "overview")
                stamps.add(stats["fingerprint"])
                assert stats["counts"]["active_decisions"] == stats["counts"]["turns"] == count
                assert get(c, "timeline", limit=1)["turns"][0]["content"] == str(count)
                assert len(get(c, "decisions")["decisions"]) == count
                assert c.get(API + "turns/" + str(count + 1)).status_code == 404
                assert len(get(c, "export", format="json")["decisions"]) == count
                active = False
                assert digest_files(tmp_path) == before
                child.stdin.write(b"advance\n")
                child.stdin.flush()
            assert child.wait(timeout=20) == 0
        finally:
            active = False
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=15)
    assert not writes and len(stamps) == 8 and len(connections) == 48
    assert sum(sql == "PRAGMA query_only=ON" for sql in statements) == len(connections)
    forbidden = ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "REPLACE", "VACUUM", "ATTACH")
    violations = [prefix for sql in statements for prefix in forbidden if sql.lstrip().upper().startswith(prefix)]
    assert not violations, f"Forbidden SQL prefixes (redacted): {violations}"
    internal_count = sum(sum(counts) for counts in loads)
    assert internal_count == len(connections), "Unexpected internal ATTACH count"
    assert loads == [[1] for _ in connections], "Expected one deserialize and one internal ATTACH per connection"
    assert detached == 8
    for name, value in dict(visible_commits=8, hidden_pending=8, unchanged_files=24, connections=len(connections),
                            sql_observations=len(statements) + internal_count, writes=len(writes), conflicts=0,
                            internal_attach=internal_count, forbidden_sql=len(violations), detached_main=detached).items():
        record_property(name, value)
