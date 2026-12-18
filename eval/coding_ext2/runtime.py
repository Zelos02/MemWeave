"""Process isolation for the CLI and lightweight context managers for unit tests."""

import logging
import os
import socket
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


@contextmanager
def offline(*, process=False):
    from contextlib import ExitStack

    local = threading.local()
    original = socket.socketpair
    attempts = []

    def pair(*a, **kw):
        local.pair = True
        try:
            return original(*a, **kw)
        finally:
            local.pair = False

    def protect(fn):
        def guarded(*a, **kw):
            if not getattr(local, "pair", False):
                attempts.append(fn.__name__)
                raise RuntimeError("Network access blocked")
            return fn(*a, **kw)
        return guarded

    with ExitStack() as stack:
        stack.enter_context(patch.object(socket, "socketpair", pair))
        for obj, methods in ((socket.socket, ("connect", "connect_ex", "bind", "listen", "sendto", "sendmsg")),
                             (socket, ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr",
                                       "create_connection", "create_server"))):
            for method in methods:
                if hasattr(obj, method):
                    stack.enter_context(patch.object(obj, method, protect(getattr(obj, method))))
        if process:
            # Catch C-level paths even if a caller swallows a socket exception.
            def audit(event, args):
                if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg",
                             "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
                    if not getattr(local, "pair", False):
                        attempts.append(event)
                        raise RuntimeError("Socket operation blocked")
            sys.addaudithook(audit)
        yield attempts
        if attempts:
            raise RuntimeError("A network operation was attempted")


@contextmanager
def isolated_home(temp, cache):
    home = temp / "home"
    link = home / ".cache" / "memweave"
    link.parent.mkdir(parents=True)
    if cache:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(cache), str(link))
        else:
            link.symlink_to(cache, target_is_directory=True)
    try:
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)):
            if cache and Path("~/.cache/memweave").expanduser().resolve() != cache:
                raise RuntimeError("Unexpected embedding root")
            yield
    finally:
        if cache:
            if os.name == "nt":
                os.rmdir(link)  # Detach only the junction, never visit the model tree.
            else:
                link.unlink()


@contextmanager
def forbid_degradation():
    class Errors(logging.Handler):
        def emit(self, record):
            if record.name.startswith("memweave") and (record.exc_info or "vector" in record.getMessage().lower()):
                raise RuntimeError("Local index reported a fallback")

    guard = Errors(logging.WARNING)
    logger = logging.getLogger("memweave")
    logger.addHandler(guard)
    try:
        yield
    finally:
        logger.removeHandler(guard)
        guard.close()
