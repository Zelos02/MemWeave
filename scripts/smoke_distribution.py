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
        names = ("vscode", "opencode", "gemini-cli", "windsurf", "cline")
        before = {p: p.read_bytes() if p.is_file() else None for p in work.rglob("*")}
        preview = json.loads(run("memweave", "init", ".", "--clients", ",".join(names), "--with-rules", "--json"))
        clients, rules = preview["clients"], preview["automation"]
        yield check(not preview["apply"] and set(clients) == set(names)
                    and clients["vscode"]["config"]["servers"]["memweave"]["type"] == "stdio"
                    and clients["opencode"]["config"]["mcp"]["memweave"]["enabled"] is True
                    and all("memweave" in clients[n]["config"]["mcpServers"] for n in names[2:])
                    and all(clients[n]["action"] == "snippet_only" and not clients[n]["changed"] for n in names[3:])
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
