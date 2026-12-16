"""Start and share an isolated MemWeave service between Codex hooks and MCP."""

import argparse
import asyncio
import hashlib
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import portalocker

from install_config import is_disabled
from runtime_mutex import runtime_mutex


PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ID = "project-" + hashlib.sha256(os.fsencode(os.path.normcase(PROJECT_ROOT))).hexdigest()[:16]
TENANT_ID = "codex"
USER_ID = "local-user"
TASK_ID = "project-progress"
START_TIMEOUT = 18.0
MODES = ("fake", "openai", "local")
CONTROL_PATH = "/_memweave_codex/instance"


@dataclass(frozen=True)
class LocalService:
    runtime_dir: Path
    port: int
    instance: str
    mode: str
    api_key: str = field(repr=False)
    hybrid: bool = False
    retrieval: str = ""

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def scope(self) -> dict[str, str]:
        return project_scope()


def project_scope() -> dict[str, str]:
    return {
        "tenant_id": TENANT_ID,
        "user_id": USER_ID,
        "project_id": PROJECT_ID,
        "task_id": TASK_ID,
    }


def runtime_directory() -> Path:
    override = os.environ.get("MEMWEAVE_CODEX_HOME")
    if override:
        return Path(override).expanduser().resolve()
    local_data = Path(os.environ["LOCALAPPDATA"]) if "LOCALAPPDATA" in os.environ else Path.home() / ".local" / "share"
    return (local_data / "MemWeave" / PROJECT_ID).resolve()


def integration_disabled() -> bool:
    return is_disabled(PROJECT_ROOT)


def _provider_environment() -> dict:
    from dotenv import dotenv_values

    return {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}


def runtime_mode(configured: dict | None = None) -> str:
    env = _provider_environment() if configured is None else configured
    mode = env.get("MEMWEAVE_MODE") or "fake"
    if mode not in MODES:
        raise ValueError("MEMWEAVE_MODE must be fake, openai or local")
    return mode


def _metadata_path(runtime: Path) -> Path:
    return runtime / "server.json"


def _with_preset(configured: dict) -> dict:
    if not configured.get("MEMWEAVE_LOCAL_PRESET"):
        return configured
    from memweave.config import expand_local_preset

    return expand_local_preset(configured)


def _hybrid_requested(configured: dict) -> bool:
    configured = _with_preset(configured)
    return runtime_mode(configured) == "local" and (
        configured.get("MEMWEAVE_VECTOR_BACKEND") == "sqlite_vec"
        or str(configured.get("MEMWEAVE_LOCAL_EMBED", "")).lower().strip() in {"true", "1"}
    )


def _retrieval(configured: dict) -> str:
    configured = _with_preset(configured)
    preset = configured.get("MEMWEAVE_LOCAL_PRESET")
    parts = [f"preset={preset}"] if preset else []
    if _hybrid_requested(configured):
        for flag in ("rerank", "calibrated"):
            if str(configured.get("MEMWEAVE_LOCAL_" + flag.upper(), "")).strip().lower() in {"1", "true"}:
                parts.append(flag)
                break
        if configured.get("MEMWEAVE_LOCAL_EMBED_MODEL") == "BAAI/bge-m3":
            parts.append("bge-m3")
    elif configured.get("MEMWEAVE_VECTOR_BACKEND") == "sqlite_vec":
        parts.append("sqlite_vec")
    if runtime_mode(configured) != "local":
        for flag in ("OBSERVER_CONSOLIDATE", "DUAL_GRANULARITY"):
            if str(configured.get("MEMWEAVE_" + flag, "")).strip().lower() in {"1", "true"}:
                parts.append(flag.lower())
    if runtime_mode(configured) == "local":
        for flag in ("MCP_PAIRED_RENDER", "ADAPTIVE_HOP", "LOCAL_FUSION_V2", "EVIDENCE_DATES", "QUERY_HEAD_TAIL",
                     "EVIDENCE_WINDOW", "MCP_PAIR_PROTECT", "SESSION_DIVERSITY", "LOCAL_LISTWISE", "CHRONO_ORDER",
                     "OBSERVER_CONSOLIDATE", "DUAL_GRANULARITY", "ELASTIC_L3", "SESSION_NEIGHBORS",
                     "DERIVED_BACKSEED"):
            if str(configured.get("MEMWEAVE_" + flag, "")).strip().lower() in {"1", "true"}:
                parts.append(flag.lower())
        if any(flag in parts for flag in ("session_diversity", "mcp_pair_protect", "local_listwise")):
            parts.append("evidence-v3")
        if any(flag in parts for flag in ("mcp_pair_protect", "chrono_order", "dual_granularity")):
            parts.append("packing-v08")
        if "local_listwise" in parts:
            parts.extend([str(int(configured.get("MEMWEAVE_LISTWISE_POOL") or 30)),
                          str(float(configured.get("MEMWEAVE_LISTWISE_TIMEOUT_SEC") or 8))])
    for flag in ("OBSERVER_V2", "REFLECTOR_CONSOLIDATE", "QUERY_PLANNER", "OBSERVER_COMPACT"):
        if str(configured.get("MEMWEAVE_" + flag, "")).strip().lower() in {"true", "1"}:
            parts.append(flag.lower())
    for key, default in (("CONTEXT_BUDGET", 1800), ("HOOK_TOKEN_BUDGET", 1250)):
        budget = int(configured.get("MEMWEAVE_" + key) or default)
        if budget != default:
            parts.append(f"{key.lower()}={budget}")
    return "+".join(parts)


def _read_service(runtime: Path) -> LocalService | None:
    try:
        data = json.loads(_metadata_path(runtime).read_text(encoding="utf-8"))
        port = data["port"]
        instance = data["instance"]
        token = data["key"]
        mode = data["mode"]
        if (
            data["project_id"] == PROJECT_ID
            and type(port) is int and 1 <= port <= 65535
            and isinstance(instance, str) and len(instance) == 32 and instance.isascii() and instance.isalnum()
            and isinstance(token, str) and len(token) == 64 and token.isascii() and token.isalnum()
            and mode in MODES
        ):
            return LocalService(runtime, port, instance, mode, token, data.get("hybrid") is True,
                                data.get("retrieval", ""))
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _control(service: LocalService, method: str = "GET") -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", service.port, timeout=0.5)
    try:
        connection.request(method, CONTROL_PATH, headers={"Authorization": f"Bearer {service.api_key}"})
        with connection.getresponse() as response:
            if response.status != 200:
                return False
            data = json.loads(response.read(512))
            return isinstance(data, dict) and data.get("instance") == service.instance
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def _active_service() -> LocalService | None:
    service = _read_service(runtime_directory())
    if service is None or not _control(service):
        return None
    return service


def running_service() -> LocalService | None:
    service = _active_service()
    if service is not None and runtime_mode() != service.mode:
        raise RuntimeError("A different MemWeave mode is running. Stop it before switching modes, or use a separate MEMWEAVE_CODEX_HOME for tests.")
    if service is not None and service.mode == "local" and service.hybrid != _hybrid_requested(_provider_environment()):
        raise RuntimeError("A different local vector mode is running. Stop it before switching modes.")
    if service is not None and service.retrieval != _retrieval(_provider_environment()):
        raise RuntimeError("Stop the running service before changing the retrieval configuration.")
    return service


@contextmanager
def _startup_lock(runtime: Path, mode: str, timeout: float):
    # Serialize competing modes before inspecting or replacing server.json.
    with runtime_mutex(runtime, timeout):
        if mode == "local":
            yield
        else:
            with portalocker.Lock(runtime / "start.lock", mode="a", timeout=timeout, check_interval=0.08):
                yield


def _service_lock(runtime: Path, mode: str):
    if mode == "local":
        storage = runtime / "local"
        storage.mkdir(exist_ok=True)
        return runtime_mutex(storage, 0)
    return portalocker.Lock(runtime / "server.lock", mode="a", timeout=0)


def _server_has_lock(runtime: Path, mode: str) -> bool:
    try:
        with _service_lock(runtime, mode):
            return False
    except portalocker.exceptions.AlreadyLocked:
        return True


def ensure_server(timeout: float = START_TIMEOUT) -> LocalService:
    if integration_disabled():
        raise RuntimeError("MemWeave Codex integration is disabled for this checkout.")
    if service := running_service():
        return service

    runtime = runtime_directory()
    runtime.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    logfile = runtime / "service.log"
    mode = runtime_mode()
    try:
        with _startup_lock(runtime, mode, timeout):
            if integration_disabled():
                raise RuntimeError("MemWeave Codex integration is disabled for this checkout.")
            if service := running_service():
                return service
            process = None
            if not _server_has_lock(runtime, mode):
                with logfile.open("ab") as output:
                    detached = (
                        {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                        if os.name == "nt" else {"start_new_session": True}
                    )
                    process = subprocess.Popen(
                        [sys.executable, "-B", str(Path(__file__).resolve()), "_serve"],
                        cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                        **detached,
                    )

            while time.monotonic() < deadline:
                if service := running_service():
                    return service
                if process is not None and process.poll() is not None and not _server_has_lock(runtime, mode):
                    break
                time.sleep(0.08)
    except portalocker.exceptions.AlreadyLocked as exc:
        raise RuntimeError(f"MemWeave startup is already in progress. See {logfile}.") from exc
    raise RuntimeError(f"MemWeave did not become ready. See {logfile}.")


def stop_server(timeout: float = START_TIMEOUT) -> None:
    runtime = runtime_directory()
    if not runtime.is_dir():
        return
    # The user may have changed .env since the current instance started.
    existing = _read_service(runtime)
    mode = existing.mode if existing else runtime_mode()
    with _startup_lock(runtime, mode, timeout):
        if current := _read_service(runtime):
            mode = current.mode
        deadline = time.monotonic() + timeout
        requested = False
        while _server_has_lock(runtime, mode):
            if not requested and (service := _active_service()):
                requested = _control(service, "POST")
            if time.monotonic() >= deadline:
                raise RuntimeError("The isolated MemWeave service did not stop in time.")
            time.sleep(0.08)


def _settings(runtime: Path, api_key: str):
    from memweave.config import Settings

    dotenv = PROJECT_ROOT / ".env"
    configured = _provider_environment()
    mode = runtime_mode(configured)
    storage = runtime / mode
    original_database = (PROJECT_ROOT / (configured.get("MEMWEAVE_SQLITE_PATH") or "data/memweave.db")).resolve()
    original_vectors = (PROJECT_ROOT / (
        configured.get("QDRANT_PATH") or configured.get("MEMWEAVE_QDRANT_PATH") or "data/qdrant"
    )).resolve()
    database = (storage / "memweave.sqlite3").resolve()
    vectors = (storage / "vectors").resolve()
    if database == original_database or any(
        local.is_relative_to(original_vectors) or original_vectors.is_relative_to(local)
        for local in (database, vectors)
    ) or original_database.is_relative_to(vectors):
        raise ValueError("MEMWEAVE_CODEX_HOME must keep Codex storage separate from existing storage.")
    os.environ.update({
        "MEMWEAVE_MODE": mode,
        "MEMWEAVE_SQLITE_PATH": str(database),
        "QDRANT_PATH": str(vectors),
        "QDRANT_URL": "",
        "QDRANT_API_KEY": "",
        "QDRANT_COLLECTION": "memweave_codex",
        "MEMWEAVE_POSTGRES_DSN": "",
        "MEMWEAVE_VECTOR_BACKEND": "sqlite_vec" if (_hybrid_requested(configured)
                                    or configured.get("MEMWEAVE_VECTOR_BACKEND") == "sqlite_vec") else "qdrant",
        "MEMWEAVE_API_KEY": api_key,
        "MEMWEAVE_ALLOWED_TENANTS": TENANT_ID,
        "MEMWEAVE_DEFAULT_TENANT_ID": TENANT_ID,
        "MEMWEAVE_DEFAULT_USER_ID": USER_ID,
        "MEMWEAVE_DEFAULT_PROJECT_ID": PROJECT_ID,
        "MEMWEAVE_DEFAULT_TASK_ID": TASK_ID,
        "MEMWEAVE_DEFAULT_SESSION_ID": "codex",
        "MEMWEAVE_DEFAULT_AGENT_ID": "codex",
    })
    return Settings.from_env(dotenv)


def _serve(runtime: Path) -> None:
    import uvicorn
    from fastapi import Header, HTTPException

    from memweave.api.app import create_app

    token = secrets.token_hex(32)
    instance = secrets.token_hex(16)
    settings = _settings(runtime, token)
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False))

    def authenticate(authorization: str) -> None:
        if not secrets.compare_digest(authorization.encode("utf-8"), f"Bearer {token}".encode("ascii")):
            raise HTTPException(401, "Authentication required")

    @app.get(CONTROL_PATH, include_in_schema=False)
    async def service_identity(authorization: str = Header(default="")):
        authenticate(authorization)
        return {"instance": instance}

    @app.post(CONTROL_PATH, include_in_schema=False)
    async def shutdown_service(authorization: str = Header(default="")):
        authenticate(authorization)
        server.should_exit = True
        return {"instance": instance}

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        state = _metadata_path(runtime)
        temporary_state = runtime / f"server-{instance}.tmp"
        fd = os.open(temporary_state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump({
                "project_id": PROJECT_ID, "port": port, "instance": instance,
                "mode": settings.mode, "key": token,
                "hybrid": settings.local_embed,
                "retrieval": _retrieval(_provider_environment()),
            }, output)
        try:
            temporary_state.replace(state)
            server.run(sockets=[listener])
        finally:
            temporary_state.unlink(missing_ok=True)
            state.unlink(missing_ok=True)


async def _mcp(service: LocalService) -> None:
    import httpx

    from memweave.api.mcp_server import MCPHttpProxy, RPCError, decode_frame

    class LocalProxy(MCPHttpProxy):
        async def forward(self, raw, client):
            _, method, _ = decode_frame(raw)
            try:
                current = await asyncio.to_thread(ensure_server)
            except (OSError, RuntimeError) as exc:
                raise RPCError(-32000, "The local MemWeave service could not start.") from exc
            self.endpoint = f"{current.base_url}/mcp"
            self.api_key = current.api_key
            frame = await super().forward(raw, client)
            if method == "server/discover" and frame and (result := frame.get("result")):
                # Codex's Rust SDK requires explicit cache metadata to decode discovery.
                result.setdefault("ttlMs", 0)
                result.setdefault("cacheScope", "private")
            return frame

    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        proxy = LocalProxy(service.base_url, api_key=service.api_key, client=client)
        await proxy.serve(sys.stdin.buffer, sys.stdout.buffer)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("ensure", "status", "stop", "mcp", "_serve"))
    args = parser.parse_args()
    try:
        if args.command == "_serve":
            runtime = runtime_directory()
            with _service_lock(runtime, runtime_mode()):
                if not integration_disabled():
                    _serve(runtime)
            return 0
        if args.command == "stop":
            stop_server()
            return 0
        if args.command == "status":
            service = _active_service()
            if service is None:
                print("MemWeave is not running.", file=sys.stderr)
                return 1
        else:
            service = ensure_server()
        if args.command == "mcp":
            asyncio.run(_mcp(service))
        else:
            print(service.base_url)
        return 0
    except (OSError, RuntimeError, ValueError, portalocker.exceptions.LockException) as exc:
        print(f"MemWeave: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
