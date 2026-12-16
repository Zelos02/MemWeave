"""Exercise the real Codex launcher in a disposable checkout. No user configuration or data."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# Loaded in the isolated driver AND every Python process spawned by the real launcher.
# Keep a durable record even if the production code catches an exception.
GUARD = r'''
import os, sys
from pathlib import Path

root = Path(os.environ["LOCAL_PROBE_ROOT"])
def fail(kind):
    with (root / "violations.txt").open("a", encoding="utf8") as out:
        out.write(kind + "\n")
    raise AssertionError(kind)

def audit(event, args):
    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"):
        address = args[0] if event == "socket.getaddrinfo" else args[-1][0]
        if address not in ("127.0.0.1", "::1"):
            fail("network")
    if event == "import" and args[0].split(".")[0] in ("qdrant_client", "torch", "onnxruntime", "psycopg", "openai"):
        fail("forbidden import " + args[0])
    if event in ("open", "os.mkdir", "sqlite3.connect") and isinstance(args[0], (str, bytes)):
        path = os.fsdecode(args[0]).replace("\\", "/").lower()
        if path.endswith((".lock", "/.env", ".safetensors", ".onnx")) or path == ".env":
            fail("lock or private input")
        if event == "os.mkdir" and path.endswith(("/qdrant", "/vectors")):
            fail("vector directory")
        if event == "sqlite3.connect" and path != ":memory:" and not Path(path).resolve().is_relative_to(root):
            fail("external database")

sys.addaudithook(audit)
try:
    if os.environ.get("LOCAL_PROBE_STRICT") == "1":
        import memweave.llm as llm
        from memweave.agent.chat import ChatAgent
        from memweave.core.compactor import Compactor, FakeCompactor
        from memweave.worker.consolidation import ConsolidationWorker
        def trap(cls):
            def forbidden(*args, **kwargs):
                fail("constructor " + cls.__name__)
            cls.__init__ = forbidden
        for name in ("OpenAIChat","OpenAIEmbedding","OpenAIReranker","OpenAIConsolidation",
                     "FakeLLM","FakeEmbedding","FakeConsolidator"):
            trap(getattr(llm, name))
        for cls in (ChatAgent, Compactor, FakeCompactor, ConsolidationWorker):
            trap(cls)
        class NoQdrant:
            def find_spec(self, fullname, *args):
                if fullname in ("qdrant_client", "memweave.storage.qdrant_store"):
                    fail("QdrantClient import")
        sys.meta_path.insert(0, NoQdrant())
    if "qdrant_client" in sys.modules:
        fail("QdrantClient loaded")
    (root / ("guard-" + str(os.getpid()))).write_text("server" if "_serve" in sys.argv else "driver")
except BaseException:
    import traceback
    traceback.print_exc()
    os._exit(71)
'''


def wait_for_servers(root):
    """The server releases its mutex before CPython closes inherited log handles."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    for marker in root.glob("guard-*"):
        if marker.read_text() != "server":
            continue
        pid = int(marker.name.split("-")[-1])
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == 87:  # PID has already exited.
                continue
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if kernel.WaitForSingleObject(handle, 10000) != 0:
                raise RuntimeError("Local test server did not exit")
        finally:
            kernel.CloseHandle(handle)


def isolated(script, args=(), *, strict=True):
    """Run a driver under the same isolated home and offline guards as its child service."""
    with tempfile.TemporaryDirectory(prefix="memweave-local-") as td:
        root = Path(td).resolve()
        for folder in ("src/memweave", "integrations/codex"):
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".env", "*.db", "*.sqlite3", "*.lock",
            ))
        (root / "scripts").mkdir()
        for p in {Path(script).resolve(), Path(__file__).resolve()}:
            shutil.copyfile(p, root / "scripts" / p.name)
        (root / "sitecustomize.py").write_text(GUARD, encoding="utf8")
        env = {k: v for k, v in os.environ.items() if not k.startswith((
            "MEMWEAVE_", "QDRANT_", "CHAT_", "RERANK_", "EMBEDDING_", "CONSOLIDATION_", "P1B_", "PYTHON",
        )) and not k.lower().endswith("_proxy")}
        env.update(
            MEMWEAVE_CODEX_HOME=str(root / "runtime"), MEMWEAVE_MODE="local",
            LOCAL_PROBE_ROOT=str(root), LOCAL_PROBE_STRICT=str(int(strict)), PYTHONUTF8="1",
            PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
            PYTHONPATH=os.pathsep.join(str(root / k) for k in (".", "src", "integrations/codex")),
        )
        if strict:
            # A missing vocabulary and stale provider options must neither call out nor prevent startup.
            env.update(TIKTOKEN_CACHE_DIR=str(root / "empty-cache"), CHAT_THINKING="unused",
                       RERANK_API_KEY="unused", MEMWEAVE_AUTO_CONSOLIDATE="true",
                       MEMWEAVE_POSTGRES_DSN="unused", QDRANT_URL="http://invalid.invalid")
        result = subprocess.run(
            [sys.executable, "-B", str(root / "scripts" / Path(script).name), "--child", *args],
            cwd=root, env=env, capture_output=True, encoding="utf8",
        )
        wait_for_servers(root)
        violations = root / "violations.txt"
        logs = root / "runtime/service.log"
        if violations.exists() or result.returncode:
            raise RuntimeError("\n".join([
                result.stderr[-2600:], violations.read_text() if violations.exists() else "",
                logs.read_text("utf8", errors="replace")[-2000:] if logs.exists() else "",
            ]))
        count = sum(p.read_text() == "server" for p in root.glob("guard-*"))
        assert count >= 2 and not list(root.rglob("*.lock"))
        assert not [p for p in root.rglob("*") if p.name.lower() in ("qdrant", "vectors", ".memweave.lock")]
        data = json.loads(result.stdout)
        data["guarded_servers"] = count
        data["guard_violations"] = 0
        data["lock_files"] = data["qdrant_files"] = 0
        return data


def exercise(*, include_source=False):
    import sqlite3
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    import httpx
    import launcher
    import memory_hooks
    import memweave
    from memweave.client import MemWeaveAPIError, MemWeaveClient

    assert ROOT == launcher.PROJECT_ROOT == Path(os.environ["LOCAL_PROBE_ROOT"])
    assert Path(memweave.__file__).resolve().is_relative_to(ROOT)
    home = launcher.runtime_directory()
    assert not home.exists()
    query = "pearlmarker"
    original = "pearlmarker Coral build at lib/coral.py on 2026-06-01"
    corrected = "pearlmarker Jade build at lib/jade.py on 2026-07-08"
    scope = dict(launcher.project_scope(), agent_id="codex")
    a, b, c = (dict(scope, session_id=k) for k in "ABC")

    def start():
        s = launcher.ensure_server()
        assert s.mode == "local" and len(s.api_key) == 64 and launcher.running_service() == s
        return s

    def connect():
        return MemWeaveClient(service.base_url, api_key=service.api_key, timeout=10, trust_env=False)

    try:
        with ThreadPoolExecutor(3) as pool:
            running = list(pool.map(lambda _: start(), range(3)))
        assert len(set(running)) == 1
        service = running[0]
        with connect() as client:
            first = client.ingest_agent_event(a, original, slot_key="pearl_build", value="Coral")
            second = client.ingest_agent_event(a, corrected, slot_key="pearl_build", value="Jade", expected_version=1)
            current = second["source_turn"]
            assert second["memory"]["version"] == 2
            client.ingest_agent_event(b, "Unrelated apricot notes.", slot_key="other")
            client.ingest_agent_event(dict(b, task_id="different"), "pearlmarker forbidden scope.")
            try:
                client.ingest_agent_event(b, "pearlmarker obsolete", slot_key="pearl_build", expected_version=1)
            except MemWeaveAPIError as exc:
                assert exc.body["result"]["structuredContent"]["audit"]["action"] == "REJECTED_STALE"
            else:
                raise AssertionError("Stale event was accepted")
        barrier = threading.Barrier(4)

        def compete(i):
            with connect() as client:
                barrier.wait(timeout=12)
                try:
                    client.ingest_agent_event(b, f"raceresult contender{i}", slot_key="race", expected_version=0)
                    return True
                except MemWeaveAPIError as exc:
                    assert exc.body["result"]["structuredContent"]["audit"]["action"] == "REJECTED_STALE"
                    return False

        with ThreadPoolExecutor(4) as pool:
            winners = list(pool.map(compete, range(4)))
        assert winners.count(True) == 1
        previous = service
        launcher.stop_server()
        wait_for_servers(ROOT)
        assert not (home / "server.json").exists() and not launcher._control(previous)
        service = start()
        assert previous.instance != service.instance and previous.api_key != service.api_key
        with httpx.Client(base_url=service.base_url, trust_env=False) as http:
            assert http.post("/mcp", json={}).status_code == 401
            assert http.post("/v1/chat", json={}).status_code == 401
            http.headers["Authorization"] = "Bearer " + service.api_key
            for path in ("/v1/chat", "/api/v1/chat/stream", "/api/v1/context/compare",
                         "/api/v1/admin/consolidate", "/api/v1/admin/compact", "/api/v1/admin/rebuild-vector-index"):
                reply = http.post(path, json={})
                assert reply.status_code == 503 and reply.json()["detail"]["code"] == "local_mode_unsupported"
            for field in ("tenant_id", "user_id", "project_id", "task_id"):
                denied = http.get("/api/v1/turns/" + current["turn_id"], params={**c, field: "elsewhere"})
                assert denied.status_code == (403 if field == "tenant_id" else 404)
            # The recent window is session-private. Archived task evidence is shared across sessions.
            assert http.get("/api/v1/turns", params=c).json()["turns"] == []
            assert http.get("/api/v1/turns", params=a).json()["turns"]
        payload = memory_hooks.run("prompt", {"session_id": "C", "prompt": query})
        text = payload["hookSpecificOutput"]["additionalContext"]
        evidence = json.loads(text.splitlines()[-1])["evidence"]
        assert [x["source_turn_id"] for x in evidence] == [current["turn_id"]]
        with connect() as client:
            packet = client.recall_context(c, query)
            assert corrected in packet["context_markdown"]
            assert all(x not in text + json.dumps(packet) for x in ("pearlmarker obsolete", "forbidden scope", "Coral"))
            refs = [x["source_turn_id"] for x in evidence] + [x["turn_id"] for x in packet["citations"]]
            assert len(refs) >= 2
            for tid in refs:
                obj = client.mcp_call("memweave_get_source_turn", {**c, "turn_id": tid})["structuredContent"]
                assert obj == client.get_source_turn(c, tid)
                assert obj == current
            at = first["memory"]["valid_from"]
            old = client.search_memories(c, query, query_mode="as_of", as_of=at, slot_key="pearl_build")["memories"]
            assert len(old) == 1 and old[0]["content"] == original and old[0]["status"] == "active"
            assert old[0]["valid_to"] is None and old[0]["superseded_by"] is None
            historical = client.recall_context(c, query, query_mode="as_of", as_of=at)
            assert original in historical["context_markdown"] and "Jade" not in json.dumps(historical)
            race = client.mcp_call("memweave_search_turns", {**c, "query": "raceresult"})["structuredContent"]
            assert [x["content"] for x in race["turns"]] == [f"raceresult contender{winners.index(True)}"]
        with closing(sqlite3.connect(home / "local/memweave.sqlite3")) as db:
            stats = {t: db.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
                     for t in ("consolidation_jobs", "turns", "turns_fts", "entity_edges", "temporal_spans")}
            assert stats["turns"] == stats["turns_fts"] and not stats["consolidation_jobs"]
            assert stats["entity_edges"] and stats["temporal_spans"]
        if include_source:
            stats["verified_turn"] = current["turn_id"]
        return dict(mode="local", cold_restart=True, startup_contenders=3, race_winners=1,
                    stale_rejections=4, exact_rechecks=len(refs), source_errors=0,
                    isolation=["tenant", "user", "project", "task", "session window"], as_of=True,
                    automatic=True, mcp=True, auth_status=401, model_endpoint_status=503,
                    forbidden_constructors=0, external_requests=0, **stats)
    finally:
        launcher.stop_server()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--summary", action="store_true", help="Show the six verified steps")
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run without -O so all checks are active.")
    result = (exercise(include_source=args.summary) if args.child else
              isolated(__file__, ("--summary",) if args.summary else ()))
    if args.summary and not args.child:
        print("Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1")
        print("Step 2  REJECTED_STALE, 4 concurrent writers,"
              f" race_winners={result['race_winners']}, stale_rejections={result['stale_rejections']}")
        print(f"Step 3  Stop and restart the service, cold_restart={json.dumps(result['cold_restart'])}")
        print("Step 4  New session: Jade only, no Coral or cross-task data."
              f" Verbatim [turn:{result['verified_turn']}] checks={result['exact_rechecks']}, source_errors={result['source_errors']}")
        print(f"Step 5  Initial snapshot: Coral only, no Jade, as_of={json.dumps(result['as_of'])}")
        fields = ("external_requests", "guard_violations", "forbidden_constructors", "lock_files", "qdrant_files")
        print("Step 6  Offline isolation: " + ", ".join(f"{k}={result[k]}" for k in fields))
    else:
        print(json.dumps(result, indent=2))
