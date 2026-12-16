"""Cross-process launcher coordination without creating lock files."""

import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path

from portalocker.exceptions import AlreadyLocked


@contextmanager
def runtime_mutex(directory: Path, timeout: float):
    """Own a directory-scoped OS mutex, automatically released on process exit."""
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
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            result = kernel.WaitForSingleObject(handle, max(0, int(timeout * 1000)))
            if result == 258:  # WAIT_TIMEOUT
                raise AlreadyLocked(str(directory))
            if result not in (0, 128):  # WAIT_OBJECT_0 or WAIT_ABANDONED
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                kernel.ReleaseMutex(handle)
        finally:
            kernel.CloseHandle(handle)
    else:
        import fcntl

        deadline = time.monotonic() + timeout
        fd = os.open(directory, os.O_RDONLY)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise AlreadyLocked(str(directory)) from exc
                    time.sleep(0.08)
            yield
        finally:
            os.close(fd)
