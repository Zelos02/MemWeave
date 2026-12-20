"""Project identity and authenticated loopback discovery shared with the Codex adapter."""
import hashlib
import http.client
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

TENANT_ID = "codex"
USER_ID = "local-user"
TASK_ID = "project-progress"
CONTROL_PATH = "/_memweave_codex/instance"
MODES = ("fake", "openai", "local")


def local_path(path) -> Path:
    raw = str(path)
    if (not raw or re.match(r"^[/\\]{2}|^[a-zA-Z][\w+.-]+:", raw)
            or any(ord(c) < 32 for c in raw)):
        raise ValueError("Use a local filesystem path")
    return Path(raw).expanduser().resolve()


def project_id(project_root) -> str:
    root = local_path(project_root)
    return "project-" + hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()[:16]


def project_scope(project_root, *, agent_id="mcp") -> dict[str, str]:
    return dict(tenant_id=TENANT_ID, user_id=USER_ID, project_id=project_id(project_root),
                task_id=TASK_ID, session_id=agent_id, agent_id=agent_id)


def runtime_directory(project_root) -> Path:
    override = os.environ.get("MEMWEAVE_PROJECT_HOME") or os.environ.get("MEMWEAVE_CODEX_HOME")
    if override:
        return local_path(override)
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return local_path(base) / "MemWeave" / project_id(project_root)


def project_database(project_root, mode="local") -> Path:
    runtime = runtime_directory(project_root)
    path = runtime / mode / "memweave.sqlite3"
    if mode not in MODES or path.resolve() != path:
        raise ValueError("Unsafe project storage path")
    return path


@dataclass(frozen=True)
class LocalService:
    runtime_dir: Path
    port: int
    instance: str
    mode: str
    api_key: str = field(repr=False)
    hybrid: bool = False
    retrieval: str = ""
    project_id: str = ""

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def scope(self) -> dict[str, str]:
        return dict(tenant_id=TENANT_ID, user_id=USER_ID, project_id=self.project_id, task_id=TASK_ID)


def read_service(runtime: Path, expected_project: str) -> LocalService | None:
    path = runtime / "server.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
            return None
        data = json.loads(path.read_bytes())
        port, instance, token, mode = (data[k] for k in ("port", "instance", "key", "mode"))
        if (data["project_id"] == expected_project and type(port) is int and 1 <= port <= 65535
                and re.fullmatch("[a-zA-Z0-9]{32}", instance) and re.fullmatch("[a-zA-Z0-9]{64}", token)
                and mode in MODES and isinstance(data.get("retrieval", ""), str)):
            return LocalService(runtime, port, instance, mode, token, data.get("hybrid") is True,
                                data.get("retrieval", ""), expected_project)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        pass
    return None


def control(service: LocalService, method: str = "GET", *, expected_profile=None) -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", service.port, timeout=0.5)
    try:
        connection.request(method, CONTROL_PATH, headers={"Authorization": f"Bearer {service.api_key}"})
        with connection.getresponse() as response:
            if response.status != 200:
                return False
            data = json.loads(response.read(2048))
            if expected_profile is not None:
                return (isinstance(data, dict) and data.get("instance") == service.instance
                        and data.get("mode") == service.mode and data.get("project_id") == service.project_id
                        and data.get("offline_profile") == expected_profile
                        and data.get("retrieval") == service.retrieval and data.get("hybrid") is service.hybrid)
            return (isinstance(data, dict) and data.get("instance") == service.instance
                    and data.get("mode", service.mode) == service.mode
                    and data.get("project_id", service.project_id) == service.project_id)
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def discover_running_service(project_root, expected_mode="local") -> LocalService | None:
    service = read_service(runtime_directory(project_root), project_id(project_root))
    if service and (expected_mode is None or service.mode == expected_mode) and control(service):
        return service
    return None


@contextmanager
def runtime_mutex(directory: Path):
    """Match the launcher's runtime_mutex on the local storage directory, without a lock file."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        key = hashlib.sha256(os.fsencode(os.path.normcase(directory.resolve()))).hexdigest()
        handle = kernel.CreateMutexW(None, False, "Local\\MemWeave-" + key)
        if not handle:
            raise BlockingIOError("Storage busy")
        try:
            if kernel.WaitForSingleObject(handle, 1500) not in (0, 128):
                raise BlockingIOError("Storage busy")
            try:
                yield
            finally:
                kernel.ReleaseMutex(handle)
        finally:
            kernel.CloseHandle(handle)
    else:
        import fcntl

        fd = os.open(directory, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)
