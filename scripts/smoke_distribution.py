"""Run with the installed venv's Python -I -B, outside the source tree."""
from contextlib import chdir
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPConnection
from importlib import metadata, resources
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile
from urllib.parse import urlsplit

READ_ONLY = """
import os, runpy, sys
def guard(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "sqlite3.connect",
                 "os.remove", "os.rename", "os.mkdir", "subprocess.Popen") or (
            event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
        os._exit(97)
sys.addaudithook(guard)
runpy.run_module("memweave", run_name="__main__")
"""


def check(ok, label):
    if not ok:
        raise RuntimeError(label)
    return label


def studio(work, version):
    path = work / "sdk.sqlite3"
    before = {p.name: p.read_bytes() for p in work.glob("sdk.sqlite3*")}
    cmd = [sys.executable, "-I", "-X", "utf8", "-B", "-m", "memweave", "studio", "--db-path", str(path),
           "--port", "0", "--no-browser"]
    denied = subprocess.run([*cmd, "--allow-write"], cwd=work, capture_output=True, timeout=30)
    yield check(denied.returncode == 2 and b"--db-path" in denied.stderr and not denied.stdout
                and before == {p.name: p.read_bytes() for p in work.glob("sdk.sqlite3*")},
                "Studio reject writable db-path")
    with ThreadPoolExecutor(1) as pool, subprocess.Popen(
        cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as child:
        try:
            line = pool.submit(child.stdout.readline).result(timeout=45)
            url = urlsplit(line.decode("ascii").split()[-1])
            yield check(url.hostname == "127.0.0.1" and url.port, "Studio loopback")
            for route in ("/", "/assets/console.js", "/assets/console.css", "/api/studio/overview",
                          "/api/studio/decisions", "/api/studio/search?q=Jade"):
                conn = HTTPConnection(url.hostname, url.port, timeout=15)
                try:
                    conn.request("GET", route)
                    reply = conn.getresponse()
                    body = reply.read()
                    valid = reply.status == 200 and body and reply.getheader("Cache-Control") == "no-store"
                    if route.endswith("overview"):
                        info = json.loads(body)
                        valid = valid and info["version"] == version and info["read_only"] and info["counts"]["turns"] > 0
                    if route.endswith("decisions"):
                        valid = valid and json.loads(body)["decisions"][0]["slot_key"] == "pearl_build"
                    if route.endswith("q=Jade"):
                        valid = valid and any(x["kind"] == "decisions" and x["slot_key"] == "pearl_build"
                                              and "Jade" in x["snippet"] for x in json.loads(body)["results"])
                    yield check(valid, "Studio " + route)
                finally:
                    conn.close()
            conn = HTTPConnection(url.hostname, url.port, timeout=15)
            try:
                conn.request("POST", "/api/studio/decisions/update", body=b"{}")
                reply = conn.getresponse()
                yield check(reply.status == 405 and reply.getheader("Allow") == "GET, HEAD"
                            and json.loads(reply.read())["error"] == "Read only", "Studio read-only POST")
            finally:
                conn.close()
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=15)
    yield check(before == {p.name: p.read_bytes() for p in work.glob("sdk.sqlite3*")}, "Studio files unchanged")


def smoke(version, work, *, detailed=False):
    import memweave

    dist = metadata.distribution("memweave-ai")
    scripts = Path(sysconfig.get_path("scripts"))
    purelib = Path(sysconfig.get_path("purelib")).resolve()
    yield check(Path(memweave.__file__).resolve().is_relative_to(purelib)
                and Path(dist.locate_file("")).resolve() == purelib
                and not json.loads(dist.read_text("direct_url.json") or "{}").get("dir_info", {}).get("editable")
                and dist.version == memweave.__version__ == version, "installed distribution")
    root = resources.files("memweave")
    for name in ("storage/schema.sql", "storage/schema_pg.sql", "web/index.html", "web/studio.js",
                 "web/styles.css", "web/dashboard.js", "profiles/general.json", "profiles/coding.json",
                 "profiles/academic.json", "profiles/project_collab.json", "profiles/campus_service.json"):
        body = root.joinpath(*name.split("/")).read_text("utf8")
        yield check(bool(json.loads(body) if name.endswith(".json") else body.strip()), name)

    def run(program, *args, data=b""):
        exe = scripts / (program + (".exe" if os.name == "nt" else ""))
        result = subprocess.run([exe, *args], input=data, capture_output=True, cwd=work,
                                check=True, timeout=90)
        return result.stdout

    for command in ("memweave", "memweave-ai"):
        help_text = run(command, "--help")
        yield check(b"doctor" in help_text and b"setup" in help_text, command + " --help")
    before = set(work.rglob("*"))
    diagnosis = json.loads(run("memweave", "doctor", "--json"))
    guarded = json.loads(subprocess.check_output([sys.executable, "-I", "-X", "utf8", "-B", "-c", READ_ONLY,
                                                 "doctor", "--json"], cwd=work, timeout=45))
    yield check(diagnosis == guarded and diagnosis["version"] == version and before == set(work.rglob("*")),
                "read-only doctor")
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "wheel", "version": "1"}}}
    response = json.loads(run("memweave-mcp", "--project", str(work), "--agent-id", "smoke",
                              data=(json.dumps(hello) + "\n").encode()))
    yield check(response["id"] == 1 and response["jsonrpc"] == "2.0"
                and response["result"]["protocolVersion"] == "2025-11-25"
                and response["result"]["serverInfo"] == {"name": "memweave", "version": version},
                "MCP initialize")
    with memweave.MemWeaveClient.local(str(work / "sdk.sqlite3")) as client:
        scope = client.default_scope
        event = client.ingest_agent_event(scope, "pearlmarker uses Jade.", memory_type="decision",
                                          slot_key="pearl_build", value="Jade", source_type="human_confirmed",
                                          external_event_id="pearl-jade")
        yield check(event["memory"]["version"] == 1, "SDK write")
        packet = client.recall_context(dict(scope, session_id="build"), "pearlmarker")
        yield check("Jade" in packet["context_markdown"] and packet["citations"], "SDK recall")
    # Always run Studio. Preserve the original 18-label JSON contract for callers
    # that do not request the expanded inventory.
    studio_help = run("memweave", "studio", "--help")
    extra = [check(b"--no-verify" in studio_help, "studio --help"),
             check(b"--allow-write" in studio_help, "studio --allow-write help")]
    for name in ("console.html", "console.css", "console.js"):
        extra.append(check(root.joinpath("web", name).read_bytes().strip(), "web/" + name))
    extra.extend(studio(work, version))
    help_text = run("memweave", "hook", "--help")
    extra.append(check(all(x in help_text for x in (b"session-start", b"stop", b"git-status")), "hook --help"))
    empty = work / "hook-home"
    previous = os.environ["MEMWEAVE_PROJECT_HOME"]
    before = set(work.rglob("*"))
    try:
        os.environ["MEMWEAVE_PROJECT_HOME"] = str(empty)
        status = json.loads(run("memweave", "hook", "git-status", "--json"))
        extra.append(check(status["exists"] is False and status["counts"]["total"] == 0 and not empty.exists()
                           and set(work.rglob("*")) == before, "hook git-status missing database"))
        help_text = run("memweave", "sync", "--help")
        extra.append(check(all(x in help_text for x in (b"export", b"import", b"diff")), "sync --help"))
        diff = json.loads(run("memweave", "sync", "diff", "--json"))
        extra.append(check(diff["exists"] is False and diff["lock_exists"] is False and not any(diff["counts"].values())
                           and not empty.exists() and set(work.rglob("*")) == before, "sync diff missing database"))
        preview = json.loads(run("memweave", "init", ".", "--clients", "claude-code,workbuddy,deepseek-harness",
                                 "--with-automation", "--json"))
        clients = preview["clients"]
        extra.append(check(not preview["apply"] and clients["claude-code"]["file"] == ".mcp.json"
                           and clients["workbuddy"]["file"] == ".workbuddy/mcp.json"
                           and clients["deepseek-harness"]["action"] == "snippet_only"
                           and preview["automation"]["claude-code"]["hooks"]["changed"]
                           and set(work.rglob("*")) == before, "multi-harness preview"))
    finally:
        os.environ["MEMWEAVE_PROJECT_HOME"] = previous
    if detailed:
        yield from extra
        archive = "portable.tar.gz"
        source = ("--db-path", "sdk.sqlite3")
        saved = json.loads(run("memweave", "backup", *source, "--output", archive, "--json"))
        manifest = saved["manifest"]
        yield check(manifest["table_counts"]["turns"] > 0 and manifest["integrity_check"] == "ok", "backup")
        verified = json.loads(run("memweave", "backup", "verify", archive, "--json"))
        yield check(verified["status"] == "verified" and verified["manifest"] == manifest, "backup verify")
        target = work / "sdk.sqlite3"
        previous = target.read_bytes()
        plan = json.loads(run("memweave", "restore", archive, *source, "--dry-run", "--json"))
        yield check(plan["action"] == "overwrite" and plan["archive_table_counts"] == manifest["table_counts"]
                    and target.read_bytes() == previous, "restore --dry-run")
        done = json.loads(run("memweave", "restore", archive, *source, "--force", "--json"))
        yield check(done["status"] == "restored" and (work / done["pre_restore"]).is_file()
                    and hashlib.sha256(target.read_bytes()).hexdigest() == manifest["db_sha256"], "restore --force")
        names = ("vscode", "opencode", "gemini-cli", "windsurf", "cline", "wps-comate")
        before = {p: p.read_bytes() if p.is_file() else None for p in work.rglob("*")}
        preview = json.loads(run("memweave", "init", ".", "--clients", ",".join(names), "--with-rules", "--json"))
        clients, rules = preview["clients"], preview["automation"]
        yield check(not preview["apply"] and set(clients) == set(names)
                    and clients["vscode"]["config"]["servers"]["memweave"]["type"] == "stdio"
                    and clients["opencode"]["config"]["mcp"]["memweave"]["enabled"] is True
                    and all("memweave" in clients[n]["config"]["mcpServers"] for n in names[2:])
                    and all(clients[n]["action"] == "snippet_only" and not clients[n]["changed"] for n in names[3:])
                    and clients["wps-comate"]["file"] == "~/.wpscomate/agent/mcp.json"
                    and rules["vscode"]["rules"]["file"] == ".github/instructions/memweave.instructions.md"
                    and all(rules[n]["rules"]["action"] == "snippet_only" for n in names[1:])
                    and before == {p: p.read_bytes() if p.is_file() else None for p in work.rglob("*")},
                    "ecosystem clients preview")
        life = work / "lifecycle.sqlite3"
        marker = "lifecycleerasemarker"
        from memweave.storage.sqlite_store import SQLiteRepository
        from memweave.schemas import Scope

        repo = SQLiteRepository(life)
        repo.initialize()
        try:
            repo.append_user_turn(Scope(tenant_id="smoke", user_id="demo", project_id="wheel",
                                        task_id="offline", session_id="local", agent_id="demo"), marker, 5)
        finally:
            repo.close()
        source = ("--db-path", str(life))
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in work.glob(life.name + "*")}
        plan = json.loads(run("memweave", "gc", *source, "--older-than", "0d", "--json"))
        unchanged = before == {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in work.glob(life.name + "*")}
        clean = json.loads(run("memweave", "gc", *source, "--vacuum-only", "--apply", "--json"))
        yield check(unchanged and plan["status"] == "dry_run" and plan["deleted"]["turns"] == 1
                    and clean["status"] == "applied" and clean["integrity_check"] == "ok"
                    and marker.encode() in life.read_bytes(), "gc dry-run & apply")
        reply = run("memweave", "redact", *source, "--match", marker, "--apply", "--json")
        masked = json.loads(reply)
        yield check(masked["status"] == "applied" and masked["affected_rows"]["turns"] == 1
                    and marker.encode() not in reply and all(marker.encode() not in p.read_bytes()
                    for p in work.glob(life.name + "*")), "redact zero-residue")

        import asyncio
        import httpx
        from memweave import project_runtime, workspace_registry
        from memweave.api.studio_console import create_workspace_app

        home = work / "workspace"
        os.environ["MEMWEAVE_WORKSPACE_HOME"] = str(home)

        def projects(*args):
            return json.loads(run("memweave", "projects", *args, "--json"))

        def inventory():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) if p.is_file() else None for p in work.rglob("*")}

        original = inventory()
        empty = projects("list")
        pristine = original == inventory()
        roots, ids = [], []
        for name in ("Amber", "Indigo"):
            root = work / name
            root.mkdir()
            roots.append(root)
            key = projects("add", root, "--name", name)["project_id"]
            ids.append(key)
            db = home / key / "local" / "memweave.sqlite3"
            db.parent.mkdir(parents=True)
            repo = SQLiteRepository(db)
            repo.initialize()
            try:
                repo.append_user_turn(Scope(**project_runtime.project_scope(root)), "Jade " + name, 3)
            finally:
                repo.close()
        before = inventory()
        listed, status = projects("list"), projects("status")
        entries = workspace_registry.discover_projects()
        unchanged = before == inventory()
        removed = projects("remove", ids[0])
        after = inventory()
        rediscovered = projects("list")
        yield check(pristine and not empty["projects"] and unchanged and after == inventory()
                    and listed == status and status["healthy_count"] == 2
                    and {x["project_id"] for x in listed["projects"] if x["registered"]} == set(ids)
                    and removed["status"] == "removed" and rediscovered["healthy_count"] == 2
                    and sum(x["registered"] for x in rediscovered["projects"]) == 1
                    and before.keys() == after.keys() and all(before[p] == after[p] for p in before
                                                               if p != home / "projects.json")
                    and {p: v for p, v in after.items() if not p.is_relative_to(home) and p not in roots} == original,
                    "projects registry & status")

        async def browse():
            app = create_workspace_app(entries, port=8765, verify=False)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://127.0.0.1:8765/api/studio/") as client:
                session = (await client.get("session")).json()
                overview = (await client.get("workspace/overview")).json()
                hits = (await client.get("workspace/search", params={"q": "Jade"})).json()["results"]
                codes = [(await client.request(method, "decisions/update")).status_code
                         for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE")]
                return (session["mode"] == "workspace" and session["read_only"] and not session["allow_write"]
                        and "csrf_token" not in session and overview["healthy_count"] == 2
                        and {x["workspace_project_id"] for x in hits} == set(ids) and set(codes) == {405})

        denied = [subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-m", "memweave", "studio",
                                  *args, "--allow-write", "--no-browser", "--port", "0"],
                                 cwd=work, capture_output=True, timeout=30).returncode
                  for args in (["--all"], ["--projects", *roots])]
        yield check(denied == [2, 2] and asyncio.run(browse()) and after == inventory(),
                    "studio multi-project read-only")
        yield from mcp_extensions(work, scripts, hello)
        yield from import_examples(work, scripts)
        yield from sync_check_examples(work, scripts)
        yield check(b"--probe-db" in run("memweave", "doctor", "--help")
                    and guarded == diagnosis and "probe" not in guarded["storage"], "doctor --probe-db help")

        from fastapi.testclient import TestClient
        from memweave.api.app import create_app
        from memweave.config import Settings

        config = Settings(mode="local", sqlite_path=work / "security.sqlite3", max_body_bytes=65536)
        with TestClient(create_app(config, start_worker=False)) as http:
            page = http.get("/")
            oversized = http.post("/api/v1/memories/search", content=b"x" * 65537)
            yield check(page.status_code == 200 and page.headers["X-Content-Type-Options"] == "nosniff"
                        and page.headers["X-Frame-Options"] == "DENY"
                        and "default-src 'self'" in page.headers["Content-Security-Policy"]
                        and oversized.status_code == 413, "HTTP security headers & body limit")

        async def embedded_sdk():
            async with memweave.AsyncMemWeaveClient.local(work / "async.sqlite3") as sdk:
                target = sdk.default_scope
                saved = await sdk.ingest_agent_event(
                    target, "pearlmarker uses Jade.", memory_type="decision",
                    slot_key="pearl_build", value="Jade", source_type="human_confirmed",
                    external_event_id="pearl-jade",
                )
                hits = await sdk.search_turns(target, "pearlmarker")
                return (len((await sdk.list_resources())["resources"]) == 4
                        and len((await sdk.list_prompts())["prompts"]) == 3
                        and saved["source_turn"]["turn_id"] in {t["turn_id"] for t in hits["turns"]})

        yield check(asyncio.run(embedded_sdk()), "Async SDK local & MCP resources")

        from importlib.util import find_spec
        from memweave.storage.memory_vector_store import InMemoryVectorStore

        if find_spec("qdrant_client") is not None:
            raise RuntimeError("Run detailed distribution checks in a base installation without qdrant-client")
        config = Settings(mode="fake", sqlite_path=work / "fake.sqlite3", auto_consolidate=False)
        app = create_app(config, start_worker=False)
        with TestClient(app), memweave.MemWeaveClient(transport=httpx.ASGITransport(app=app)) as sdk:
            response = sdk.chat(scope, "项目预算定为5000元。")
            stored = sdk.update_task_state(
                scope, "budget", 5000, expected_version=0,
                source_turn_id=response.user_turn["turn_id"], source_turn_seq=response.user_turn["turn_seq"],
            )
            found = sdk.search_memories(scope, "预算", slot_key="budget")["memories"]
            yield check(isinstance(app.state.memory.vectors, InMemoryVectorStore) and response.text
                        and stored["memory"]["value"] == found[0]["value"] == 5000,
                        "Fake mode without qdrant-client")

        yield from postgres_examples(work, version)

        marker = purelib / "memweave" / "py.typed"
        yield check(marker.is_file() and not marker.is_symlink() and marker.stat().st_size == 0, "py.typed")
        for command in ("memweave", "memweave-ai"):
            before = inventory()
            for flag in ("--version", "-V"):
                output = run(command, flag)
                check(output == f"memweave {version}{os.linesep}".encode() and inventory() == before,
                      command + " " + flag)
            yield command + " --version"


def postgres_examples(work, version):
    import io
    import socket
    import tarfile
    from memweave.pg_backup_ops import COLUMNS

    def invoke(*args, dsn="", status=0):
        env = dict(os.environ, MEMWEAVE_POSTGRES_DSN=dsn)
        process = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-m", "memweave", "pg", *args],
                                 cwd=work, env=env, capture_output=True, timeout=30)
        check(process.returncode == status and not process.stderr, "pg process")
        return process.stdout

    help_text = invoke("--help")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        marker = os.urandom(12).hex()
        dsn = f"host=127.0.0.1 port={sock.getsockname()[1]} password={marker}"
        error = invoke("status", "--json", dsn=dsn, status=2)
    yield check(all(v in help_text for v in (b"status", b"migrate", b"backup", b"restore", b"gc", b"redact"))
                and set(json.loads(error)) == {"error"} and marker.encode() not in error
                and dsn.encode() not in error and b"127.0.0.1" not in error, "pg CLI help & DSN redaction")

    stamp = "2026-01-01T00:00:00+00:00"
    tables = dict.fromkeys(COLUMNS, b"")
    tables["schema_migrations"] = b"".join(
        json.dumps(dict(version=i, name="fixture", applied_at=stamp)).encode() + b"\n" for i in (1, 2))
    manifest = dict(format_version=1, backend="postgres", memweave_version=version, created_at=stamp,
                    schema_version=2, pgvector_version="0.8.0", includes_vectors=True, total_rows=2,
                    has_decisions_lock=False, tables={
                        name: dict(rows=raw.count(b"\n"), bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
                        for name, raw in tables.items()})
    replies = []
    for bad in (False, True):
        path = work / ("bad.tar.gz" if bad else "good.tar.gz")
        if bad:
            tables["schema_migrations"] = tables["schema_migrations"].replace(b"fixture", b"altered")
        with tarfile.open(path, "w:gz", format=tarfile.USTAR_FORMAT) as tar:
            members = {"manifest.json": json.dumps(manifest).encode()}
            members.update({f"tables/{k}.jsonl": v for k, v in tables.items()})
            for name, raw in members.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(raw), 0o600
                tar.addfile(info, io.BytesIO(raw))
        replies.append(json.loads(invoke("backup", "verify", str(path), "--json", status=2 if bad else 0)))
    yield check(len(tables) == 27 and replies[0] == {"status": "verified", "manifest": manifest}
                and set(replies[1]) == {"error"}, "pg backup offline verify")


def import_examples(work, scripts):
    project = work / "manual"
    project.mkdir()
    home = work / "manual-runtime"
    env = dict(os.environ, MEMWEAVE_PROJECT_HOME=str(home))
    exe = scripts / ("memweave.exe" if os.name == "nt" else "memweave")
    marker = "sk-" + "SyntheticSmokeValue"
    (project / "001-engine.md").write_text("# Engine\n## Decision\nUse Jade.\n", encoding="utf8")
    (project / "notes.md").write_text("## Example\n" + marker, encoding="utf8")

    def invoke(*argv):
        result = subprocess.run([exe, *argv], cwd=project, env=env, capture_output=True, check=True, timeout=90)
        if marker.encode() in result.stdout + result.stderr:
            raise RuntimeError("Unsafe import output")
        return result.stdout

    before = set(work.rglob("*"))
    help_text = invoke("import", "--help")
    preview = json.loads(invoke("import", ".", "--json"))
    yield check(b"--dry-run" in help_text and preview["status"] == "preview" and not preview["exists"]
                and preview["counts"]["ready"] == preview["counts"]["blocked"] == 1
                and not home.exists() and set(work.rglob("*")) == before, "import --help & dry-run preview")
    args = ("import", ".", "--apply", "--skip-blocked", "--json")
    first = json.loads(invoke(*args))
    again = json.loads(invoke(*args))
    export = json.loads(invoke("sync", "export", "--json"))
    yield check(first["status"] == "imported" and first["counts"]["written"] == 1
                and again["status"] == "unchanged" and again["counts"]["written"] == 0
                and export["slots"]["added"] == ["adr.001-engine"], "import --apply idempotent & sync parity")


def sync_check_examples(work, scripts):
    exe = scripts / ("memweave.exe" if os.name == "nt" else "memweave")
    env = dict(os.environ, MEMWEAVE_PROJECT_HOME=str(work / "manual-runtime"))
    empty = work / "without-ledger"
    empty.mkdir()

    def inventory():
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None)
                for p in work.rglob("*")}

    def verify(root, expected, *args):
        before = inventory()
        proc = subprocess.run([exe, "sync", "check", *args], cwd=root, env=env, capture_output=True, timeout=90)
        check(proc.returncode == expected and not proc.stderr and inventory() == before, "read-only sync check")
        return proc.stdout

    help_text = verify(empty, 0, "--help")
    denied = verify(empty, 2)
    allowed = json.loads(verify(empty, 0, "--allow-missing", "--format", "json"))
    yield check(b"--fail-on" in help_text and b"--format" in help_text and b"missing_ledger" in denied
                and allowed["status"] == "missing_allowed" and not allowed["lock_exists"],
                "sync check --help & lockfile guard")

    # Export the anchored ADR from the import smoke once, before the read-only checks.
    project = work / "manual"
    export = subprocess.check_output([exe, "sync", "export", "--apply", "--json"], cwd=project, env=env, timeout=90)
    check(json.loads(export)["status"] == "exported", "fixture export")
    args = ("--changed-file", "001-engine.md", "--format")
    report = json.loads(verify(project, 1, *args, "json"))
    summary = verify(project, 1, *args, "markdown")
    sarif = json.loads(verify(project, 1, *args, "sarif"))
    result, = sarif["runs"][0]["results"]
    yield check(report["findings"][0]["verification"] == "NEEDS_REVERIFY"
                and report["findings"][0]["reasons"] == ["path_changed:001-engine.md"]
                and b"adr.001-engine" in summary and b"<" not in summary and b">" not in summary
                and sarif["version"] == "2.1.0" and result["ruleId"] == "memweave/needs-reverify"
                and result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "001-engine.md",
                "sync check PR diff & SARIF")


def mcp_extensions(work, scripts, hello):
    exe = scripts / ("memweave-mcp.exe" if os.name == "nt" else "memweave-mcp")
    with ThreadPoolExecutor(1) as pool, subprocess.Popen(
        [exe, "--project", str(work)], cwd=work, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        serial = 0

        def request(method, params=None, *, notify=False):
            nonlocal serial
            serial += 1
            frame = dict(jsonrpc="2.0", method=method, params=params or {})
            if not notify:
                frame["id"] = serial
            proc.stdin.write(json.dumps(frame).encode() + b"\n")
            proc.stdin.flush()
            if not notify:
                reply = json.loads(pool.submit(proc.stdout.readline).result(timeout=45))
                check(reply["jsonrpc"] == "2.0" and reply["id"] == serial, method)
                return reply

        try:
            info = request("initialize", hello["params"])["result"]
            request("notifications/initialized", notify=True)
            event = request("tools/call", {"name": "memweave_ingest_agent_event", "arguments": {
                "content": "Use Jade for the wheel.", "memory_type": "decision",
                "slot_key": "wheel_choice", "expected_version": 0,
            }})["result"]["structuredContent"]
            tid = event["source_turn"]["turn_id"]
            listed = request("resources/list")["result"]["resources"]
            templates = request("resources/templates/list")["result"]["resourceTemplates"]
            paths = ["decisions/current", "decisions/stale", "task/state", "project/overview"]
            uris = ["memweave://" + path for path in paths]
            bodies = []
            for uri in [*uris, "memweave://turns/" + tid]:
                item, = request("resources/read", {"uri": uri})["result"]["contents"]
                check(item["uri"] == uri and item["mimeType"] == "application/json", "resource format")
                bodies.append(json.loads(item["text"]))
            yield check(info["capabilities"] == {"tools": {}, "resources": {}, "prompts": {}}
                        and [r["uri"] for r in listed] == uris and len(templates) == 6
                        and all(t["uriTemplate"] for t in templates)
                        and all(r["mimeType"] == "application/json" for r in listed + templates)
                        and bodies[0]["decisions"][0]["source_turn_id"] == tid
                        and bodies[1]["stale_decisions"] == [] and bodies[2]["version"] == 0
                        and bodies[3]["active_decision_count"] == 1
                        and bodies[4]["turn_id"] == tid and bodies[4]["content"] == "Use Jade for the wheel.",
                        "MCP resources & templates")
            names = [p["name"] for p in request("prompts/list")["result"]["prompts"]]
            messages = [request("prompts/get", {"name": n})["result"]["messages"][0] for n in names]
            denied = request("prompts/get", {"name": "missing"})
            yield check(names == ["reverify-stale", "decision-review", "session-handoff"]
                        and all(m["role"] == "user" and m["content"]["type"] == "text"
                                and "memweave://" in m["content"]["text"] for m in messages)
                        and denied["error"]["code"] == -32602, "MCP prompts")
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
        check(proc.returncode == 0, "MCP exit")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        keep = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
        os.environ.clear()
        os.environ.update(keep, HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp,
                          TMPDIR=tmp, PATH="", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                          PYTHONSAFEPATH="1", PYTHONUTF8="1", MEMWEAVE_PROJECT_HOME=str(work / "runtime"))
        # Windows cannot remove a process's current working directory.
        with chdir(work):
            checks = list(smoke(sys.argv[1], work, detailed="--details" in sys.argv[2:]))
    print(json.dumps(checks))
