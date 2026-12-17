"""Run with the installed venv's Python -I -B, outside the source tree."""
from contextlib import chdir
from importlib import metadata, resources
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile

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


def smoke(version, work):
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
    guarded = json.loads(subprocess.check_output([sys.executable, "-I", "-B", "-c", READ_ONLY,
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


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        keep = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
        os.environ.clear()
        os.environ.update(keep, HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp,
                          TMPDIR=tmp, PATH="", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                          PYTHONSAFEPATH="1", MEMWEAVE_PROJECT_HOME=str(work / "runtime"))
        # Windows cannot remove a process's current working directory.
        with chdir(work):
            checks = list(smoke(sys.argv[1], work))
    print(json.dumps(checks))
