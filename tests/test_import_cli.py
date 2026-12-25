"""End-to-end contracts in a private project with a synthetic loopback authority."""
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
from threading import Thread
import time

from fastapi import Header, HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest
import uvicorn

from memweave import MemWeaveClient, cli_import, import_parse, import_write, project_runtime
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.schemas import Scope
from memweave.storage.provenance import task_key
from memweave.studio_readonly import snapshot
from memweave.sync_files import LOCK
from memweave.sync_ledger import Invalid, entry
from sync_cases import add, files, lock, project, run, store, sync  # noqa: F401


def invoke(capsys, *args, code=0):
    result = cli_import.main([*map(str, args), "--json"])
    out = capsys.readouterr()
    assert result == code and not out.err, (result, out)
    assert out.out.isascii() and str(Path.cwd()) not in out.out
    return json.loads(out.out)


def rows(root, *items):
    file = root / "input.jsonl"
    file.write_bytes(("\n".join(json.dumps(x) for x in items) + "\n").encode())
    return file


def test_preview_block_skip_and_idempotence(project, capsys):
    root, path, _ = project
    file = rows(root, dict(slot_key="engine", content="Jade"),
                dict(slot_key="private", content="sk-" + "HiddenExample"),
                dict(slot_key="retired", state="inactive"))
    result = invoke(capsys, file)
    assert result == invoke(capsys, "--dry-run", file)
    assert result["status"] == "preview" and not result["exists"] and not result["apply"]
    assert result["counts"] == dict(files=1, ready=1, to_add=1, to_update=0, unchanged=0,
                                    conflicts=0, skipped=0, blocked=1, skipped_inactive=1, written=0)
    denied = invoke(capsys, file, "--apply", code=2)
    assert denied["status"] == "blocked" and "HiddenExample" not in str(denied)
    assert not path.parent.parent.exists()
    args = ("--apply", file, "--skip-blocked")
    assert invoke(capsys, *args)["counts"]["written"] == 1
    before = files(path)
    assert invoke(capsys, file)["counts"]["unchanged"] == 1 and files(path) == before
    replay = invoke(capsys, *args)
    assert replay["status"] == "unchanged" and replay["counts"]["written"] == 0 and files(path) == before
    with snapshot(path) as db:
        for table in ("memories", "turns", "turn_provenance", "memory_audit_logs"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 1


def test_duplicate_all_blocked_and_sanitized(project, capsys, monkeypatch):
    root, path, _ = project
    marker = "ExampleLocalUser"
    monkeypatch.setenv("USERNAME", marker)
    external = root.parent / (marker + ".jsonl")
    external.write_text('{"slot_key":"build","content":"Jade"}', encoding="utf8")
    file = rows(root, dict(slot_key="build", content="Amber"), dict(slot_key=marker, content="avoid"))
    result = invoke(capsys, external, file, "--apply", "--skip-blocked")
    assert result["counts"]["blocked"] == 3 and not result["items"]
    assert sum(r["reason"] == "duplicate_slot" for r in result["blocked"]) == 2
    assert marker not in str(result) and not path.exists()
    assert cli_import.main([str(external), str(file)]) == 0
    text = capsys.readouterr().out
    assert marker not in text and "--skip-blocked" in text and "--apply" in text


def test_optimistic_updates_conflicts_and_tombstones(project, capsys):
    root, path, _ = project
    file = rows(root, dict(slot_key="tier", content="Bronze"))
    invoke(capsys, file, "--apply")
    rows(root, dict(slot_key="tier", content="Gold"), dict(slot_key="build", content="Jade"))
    before = files(path)
    assert invoke(capsys, file)["counts"]["conflicts"] == 1
    fail = invoke(capsys, file, "--apply", code=1)
    assert fail["status"] == "conflict" and not fail["counts"]["written"] and files(path) == before
    skip = invoke(capsys, file, "--apply", "--on-conflict", "skip")
    assert skip["counts"]["skipped"] == skip["counts"]["written"] == 1
    with snapshot(path) as db:
        assert dict(db.execute("SELECT slot_key, content FROM memories")) == {"tier": "Bronze", "build": "Jade"}
    overwrite = ("--apply", "--on-conflict", "overwrite")
    update = invoke(capsys, file, *overwrite)
    assert update["counts"]["to_update"] == update["counts"]["written"] == 1
    lock(root, entry("tier", None))
    assert sync(capsys, "import", "--strategy", "prefer-git", "--apply")["written"] == 1
    assert invoke(capsys, file, "--apply", code=1)["counts"]["conflicts"] == 1
    assert invoke(capsys, file, *overwrite)["counts"]["written"] == 1
    with snapshot(path) as db:
        history = db.execute("SELECT version,content,status FROM memories WHERE slot_key='tier' ORDER BY version")
        assert list(map(tuple, history)) == [(1, "Bronze", "superseded"), (2, "Gold", "superseded"),
                                             (3, "", "archived"), (4, "Gold", "active")]
        assert [r[0] for r in db.execute("""SELECT action FROM memory_audit_logs WHERE slot_key='tier'
                                         ORDER BY source_turn_seq""")] == ["ADD", "UPDATE", "DELETE", "ADD"]


def test_all_types_and_recall(project, capsys, record_property):
    root, path, scope = project
    data = [dict(memory_type=k, slot_key="field." + k, content="citrine " + k) for k in import_parse.TYPES]
    file = rows(root, *data, dict(memory_type="task_state", slot_key="phase", content="ready"))
    assert invoke(capsys, file, "--apply")["counts"]["written"] == 5
    assert invoke(capsys, file, "--apply")["counts"]["unchanged"] == 5
    with snapshot(path) as db:
        events = list(db.execute("SELECT * FROM turn_provenance"))
        assert len({r["external_event_id"] for r in events}) == 5
        assert all(r["scope_key"] == task_key(scope) and r["recorded_by_agent"] == "import"
                   and r["source_type"] == "human_confirmed" for r in events)
        for table in ("memory_audit_logs", "memories"):
            records = list(db.execute("SELECT memory_type,visibility,scope_key FROM " + table))
            assert len(records) == 5
            for r in records:
                user = r["memory_type"] == "preference"
                assert r["visibility"] == ("user" if user else "task")
                assert json.loads(r["scope_key"]) == json.loads(task_key(scope))[:2 if user else 4]
        assert db.execute("SELECT count(*) FROM memory_code_anchors WHERE scope_key=?", (task_key(scope),)).fetchone()[0] == 5
        assert db.execute("SELECT version FROM core_blocks WHERE block_type='task_state'").fetchone()[0] == 2
    recalled = set()
    with MemWeaveClient.local(path) as client:
        for item in data:
            row, = client.search_memories(scope, "", slot_key=item["slot_key"])["memories"]
            assert row["content"] == item["content"] and row["memory_type"] == item["memory_type"]
            recalled.add(row["memory_type"])
        assert "citrine" in client.recall_context(scope, "citrine")["context_markdown"]
    assert recalled == set(import_parse.TYPES)
    record_property("import_recall", f"{len(recalled)}/4")


def test_adr_sync_export(project, capsys, record_property):
    root, path, _ = project
    file = root / "001-engine.md"
    file.write_text("# Storage\n## Decision\nUse Jade", encoding="utf8")
    result = json.loads(run("import", file, "--json", "--apply"))
    assert result["status"] == "imported" and path.is_file()
    export = sync(capsys, "export", "--apply")
    assert export["slots"]["added"] == ["adr.001-engine"]
    ledger = (root / LOCK).read_bytes()
    expected = entry("adr.001-engine", "Storage Use Jade", {"paths": [file.name]})
    assert json.loads(ledger)["decisions"] == [expected]
    assert sync(capsys, "export", "--apply")["status"] == "unchanged"
    assert ledger == (root / LOCK).read_bytes()
    assert json.loads(run("decisions", "--project", ".", "--json"))["decisions"][0]["slot_key"] == "adr.001-engine"
    record_property("import_sync", f"{len(export['slots']['added'])}/1")


def test_atomicity_and_stale_guards(project, record_property, monkeypatch):
    root, path, _ = project
    scope = Scope(**project_runtime.project_scope(root, agent_id="import"))
    items = [import_parse.canonical(dict(slot_key=k, content="Jade")) for k in ("a", "b")]
    _, guards = import_write.plan({}, items, "overwrite")
    with store(path) as repo:
        original = repo._record_event

        def fail(db, s, details, turn, result):
            original(db, s, details, turn, result)
            if result.memory.slot_key == "b":
                raise RuntimeError("injected failure")

        with monkeypatch.context() as patch:
            patch.setattr(repo, "_record_event", fail)
            with pytest.raises(RuntimeError, match="injected failure"):
                import_write.commit(repo, scope, items, "overwrite", guards, len)
        with repo._connection() as db:
            total = sum(db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                        for table in ("turns", "memories", "turn_provenance", "memory_audit_logs"))
            assert total == 0
            record_property("import_rollback", total)
        add(repo, scope, "b", "changed since preview")
        with pytest.raises(Invalid, match="stale_version"):
            import_write.commit(repo, scope, items, "overwrite", guards, len)
        assert [m.slot_key for m in repo.list_memories(scope)] == ["b"]


def test_source_tamper_and_unverified_server(project, capsys, monkeypatch):
    root, path, _ = project
    file = rows(root, dict(slot_key="code", content="Blue"))
    write = import_write.write

    def tamper(*args, **kwargs):
        rows(root, dict(slot_key="code", content="Gold"))
        return write(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(import_write, "write", tamper)
        assert invoke(capsys, file, "--apply", code=2)["error"] == "file_changed"
    assert not path.parent.parent.exists()
    descriptor = path.parent.parent / "server.json"
    descriptor.parent.mkdir()
    for text in ('{"key":"forged"}', "broken", '{"port":1,"port":2}'):
        descriptor.write_text(text, encoding="utf8")
        assert invoke(capsys, file, "--apply", code=2)["error"] == "unverified_service"
        assert not path.exists()


def settings(path, scope, token):
    roles = [dict(id="writer", token="fixture-writer", role="write", tenants=["codex"]),
             dict(id="limited", token="fixture-limited", role="admin", tenants=["other"])]
    return Settings(mode="local", sqlite_path=path, api_key=token, allowed_tenants=("codex",),
                    api_tokens=json.dumps(roles), **{"default_" + k: v for k, v in scope.model_dump().items()})


def test_authenticated_project_daemon(project, capsys, record_property, monkeypatch):
    root, path, scope = project
    token, instance = secrets.token_hex(32), secrets.token_hex(16)
    app = create_app(settings(path, scope, token), start_worker=False)
    statuses = []

    @app.get(project_runtime.CONTROL_PATH)
    async def identify(authorization: str = Header(default="")):
        if authorization != "Bearer " + token:
            raise HTTPException(401)
        return dict(instance=instance, project_id=scope.project_id, mode="local",
                    retrieval="", hybrid=False, offline_profile="bm25")

    @app.middleware("http")
    async def observe(request, call_next):
        reply = await call_next(request)
        if request.url.path == import_write.ROUTE:
            statuses.append(reply.status_code)
        return reply

    def forbid(*args, **kwargs):
        pytest.fail("unexpected embedded write")

    assert import_write.ROUTE not in app.openapi()["paths"]
    monkeypatch.setattr(import_write, "_embedded", forbid)
    descriptor = path.parent.parent / "server.json"
    path.parent.mkdir(parents=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, proxy_headers=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            descriptor.write_text(json.dumps(dict(project_id=scope.project_id, mode="local", key=token,
                                                  instance=instance, port=port, hybrid=False, retrieval="")),
                                  encoding="utf8")
            file = rows(root, dict(slot_key="engine", content="Jade"),
                        dict(slot_key="choice", memory_type="preference", content="Cobalt"))
            assert invoke(capsys, file, "--preset", "local-fast", "--apply", code=2)["error"] == "incompatible_service"
            assert invoke(capsys, file, "--apply")["counts"]["written"] == 2
            assert invoke(capsys, file, "--apply")["status"] == "unchanged"
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                for auth, expected in (("", 401), ("fixture-writer", 403), ("fixture-limited", 403)):
                    headers = {"Authorization": "Bearer " + auth} if auth else {}
                    response = client.post(import_write.ROUTE, json={}, headers=headers)
                    assert response.status_code == expected
                    if auth == "fixture-limited":
                        assert response.json() == {"detail": "Tenant is not authorized."}
                assert statuses == [200, 401, 403, 403]
                record_property("import_rbac", ",".join(map(str, statuses)))
                headers = {"Authorization": "Bearer " + token}
                item = import_parse.canonical(dict(slot_key="other", content="safe"))
                msg = dict(import_write._identity(scope), profile="bm25", items=[item],
                           strategy="fail", guards={"decision:other": None})
                variants = [dict(msg, **{k: "other"}) for k in ("project_id", "user_id", "task_id", "profile")]
                variants += [dict(msg, guards={}), dict(msg, items=[item, item]), dict(msg, extra=1),
                             dict(msg, items=[dict(item, content="sk-" + "HiddenMarker")]),
                             dict(msg, items=[dict(item, content="changed")])]
                for invalid in variants:
                    response = client.post(import_write.ROUTE, headers=headers, json=invalid)
                    assert response.status_code == 409 and "HiddenMarker" not in response.text
                assert client.post(import_write.ROUTE, headers=headers, json=dict(msg, tenant_id="other")).status_code == 403
                raw = b'{"tenant_id":"codex","tenant_id":"other"}'
                assert client.post(import_write.ROUTE, headers=headers, content=raw).status_code == 409
            with snapshot(path) as db:
                assert db.execute("SELECT count(*) FROM memories").fetchone()[0] == 2
        finally:
            server.should_exit = True
            thread.join(30)
            assert not thread.is_alive()


def test_route_rejects_non_loopback_and_oversize(project):
    _, path, scope = project
    token = secrets.token_hex(32)
    headers = {"Authorization": "Bearer " + token}
    item = import_parse.canonical(dict(slot_key="valid", content="Jade"))
    valid = json.dumps(dict(import_write._identity(scope), profile="bm25", items=[item],
                            strategy="fail", guards={"decision:valid": None})).encode()
    for host, body in (("192.0.2.1", valid), ("127.0.0.1", valid.ljust(import_write.WIRE_LIMIT + 1))):
        app = create_app(settings(path, scope, token), start_worker=False)
        with TestClient(app, client=(host, 12345)) as client:
            assert client.post(import_write.ROUTE, headers=headers, content=body).status_code == 409
            assert not app.state.repo.iter_turns()
    assert import_write.ROUTE not in {r.path for r in create_app(Settings(mode="local")).routes}


def test_offline_alternate_database_and_external_source(project, capsys):
    root, path, _ = project
    file = rows(root.parent, dict(slot_key="engine", content="Jade",
                                 code_anchors={"paths": ["app.py"]}))
    result = invoke(capsys, file, "--mode", "openai", "--apply")
    assert result["counts"]["written"] == 1 and not path.exists()
    assert result["items"][0]["source"] == file.name
    assert result["items"][0]["code_anchors"] == {"paths": ["app.py"]}
    assert sync(capsys, "export", "--mode", "openai")["slots"]["added"] == ["engine"]


def test_preference_event_collision_and_block_drift(project, monkeypatch):
    root, path, _ = project
    scope = Scope(**project_runtime.project_scope(root, agent_id="import"))
    item = import_parse.canonical(dict(slot_key="color", content="Jade", memory_type="preference"))
    state = import_parse.canonical(dict(slot_key="state", content="next", memory_type="task_state"))
    with store(path) as repo:
        event_id = import_write.import_event_id(scope, item, 0)
        add(repo, scope, "reserved", "another event", external_event_id=event_id)
        add(repo, scope, "other", "new state", kind="task_state")
        monkeypatch.setattr(repo, "_replay_event", lambda *args: pytest.fail("task audit used for user memory"))
        for row, expected in ((item, "event_collision"), (state, "stale_version")):
            _, guards = import_write.plan({}, [row], "fail")
            with pytest.raises(Invalid, match=expected):
                import_write.commit(repo, scope, [row], "fail", guards, len)
        assert len(repo.list_memories(scope)) == 2


def test_local_hybrid_indexes(project, capsys, monkeypatch):
    root, path, _ = project
    file = rows(root, dict(slot_key="engine", content="Jade"))
    cache = os.environ.get("MEMWEAVE_TEST_EMBED_CACHE")
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", cache or str(root / "absent"))
    command = (file, "--preset", "local-hybrid", "--apply")
    if not cache:
        invoke(capsys, *command, code=2)
        assert not path.exists()
        return
    assert invoke(capsys, *command)["counts"]["written"] == 1
    assert invoke(capsys, *command)["counts"]["unchanged"] == 1
    import sqlite_vec

    with closing(sqlite3.connect(path)) as db:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.enable_load_extension(False)
        for table in ("mw_vec_memory", "mw_vec_turn"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 1


def test_dispatch_and_first_import_doctor(project):
    root, path, _ = project
    before = list(root.iterdir())
    assert b"--apply" in run("import") and b"--skip-blocked" in run("import", "--help")
    for args in (("--host", "HiddenMarker", "import"), ("--port", "HiddenMarker", "import"),
                 ("import", "--host", "HiddenMarker"), ("import", "--apply", "--dry-run", "HiddenMarker")):
        assert b"HiddenMarker" not in run(*args, "--json", code=2)
    smoke = (Path(__file__).resolve().parents[1] / "scripts/smoke_distribution.py").read_text("utf8")
    guard = smoke.split('READ_ONLY = """', 1)[1].split('"""', 1)[0]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEMWEAVE_", "CHAT_"))}
    result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", guard, "doctor", "--json"],
                            capture_output=True, timeout=45, cwd=root, env=env)
    assert result.returncode == 0 and "version" in json.loads(result.stdout)
    assert not path.exists() and before == list(root.iterdir())
