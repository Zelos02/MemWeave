"""HTTP policy for the main service. All mutable limits are scoped to one app."""
from collections import OrderedDict
from ipaddress import IPv6Address
import math
import re
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse, PlainTextResponse, Response

_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
_HEAVY = frozenset({"/api/v1/chat/stream", "/api/v1/context/compare"})
_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def valid_origin(value):
    """Reject ambiguous authorities before URL parsing can strip control characters."""
    if (not isinstance(value, str) or not value.isascii() or not value.startswith(("http://", "https://"))
            or re.search(r"[\x00-\x20\x7f@*?#%\\]", value) or "/" in value.split("://", 1)[1]):
        return False
    try:
        site = urlsplit(value)
        if not site.hostname or site.port == 0 or site.netloc.endswith(":"):
            return False
        if site.netloc.startswith("["):
            IPv6Address(site.hostname)
            return re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", site.netloc) is not None
        return len(site.hostname) <= 253 and all(_LABEL.fullmatch(part) for part in site.hostname.split("."))
    except ValueError:
        return False


class TokenBucketLimiter:
    def __init__(self, rpm: int, max_keys: int = 10_000):
        if type(rpm) is not int or rpm < 1 or type(max_keys) is not int or max_keys < 1:
            raise ValueError("Rate and bucket capacity must be positive integers")
        self._rpm = rpm
        self._max_keys = max_keys
        self._buckets = OrderedDict()
        self._lock = Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        with self._lock:
            now = monotonic()
            tokens, previous = self._buckets.pop(key, (self._rpm, now))
            tokens = min(self._rpm, tokens + (now - previous) * self._rpm / 60)
            allowed = tokens >= 1
            self._buckets[key] = (tokens - int(allowed), now)
            if len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
            return (True, 0) if allowed else (False, max(1, math.ceil((1 - tokens) * 60 / self._rpm)))


class _BodyTooLarge(BaseException):
    """Escape even route-level 'except Exception' handlers before they translate the error."""


class SecurityMiddleware:
    """Pure ASGI request and response wrappers, inside the existing metrics observer."""

    def __init__(self, config, *, self_bounded_routes=()):
        self._self_bounded_routes = frozenset(self_bounded_routes)
        self._limit = config.max_body_bytes
        self._origins = frozenset(config.cors_origins)
        self._rate = TokenBucketLimiter(config.rate_limit_rpm) if config.rate_limit_rpm else None
        capacity = config.max_concurrent_requests
        self._slots = BoundedSemaphore(capacity) if capacity else None

    @staticmethod
    def _headers(message, path, origin):
        headers = MutableHeaders(scope=message)
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        if path in ("", "/", "/studio") or path.startswith("/studio/"):
            headers.setdefault("Content-Security-Policy", _CSP)
        if origin is not None:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, MCP-Protocol-Version"
            headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, OPTIONS"
            if "origin" not in {v.strip().lower() for v in headers.get("vary", "").split(",")}:
                headers.add_vary_header("Origin")

    async def __call__(self, app, request, path, receive, send, check):
        scope = request.scope
        state = request.app.state
        origins = request.headers.getlist("origin")
        origin = origins[0] if len(origins) == 1 and origins[0] in self._origins else None
        if path == "/mcp" and not state.config.token_registry.enabled:
            origin = None
        started = False

        async def respond(message):
            nonlocal started
            if message["type"] == "http.response.start":
                self._headers(message, path, origin)
                started = True
            await send(message)

        async def reject(reason, status, retry=None):
            state.metrics.reject(reason)
            headers = {"Cache-Control": "no-store"}
            if retry is not None:
                headers["Retry-After"] = str(retry)
            await JSONResponse({"detail": reason}, status_code=status, headers=headers)(scope, receive, respond)

        if origin is not None and request.method == "OPTIONS":
            return await Response(status_code=204)(scope, receive, respond)

        api = (path + "/").startswith("/api/v1/")
        # APIAccess strips trailing slashes for authorization. Only the exact
        # registered POST may hand byte accounting to its streaming reader.
        self_bounded = (request.method == "POST" and path in self._self_bounded_routes
                        and not scope["path"].endswith("/"))
        if api:
            lengths = request.headers.getlist("content-length")
            if lengths:
                length = lengths[0].strip()
                if len(lengths) != 1 or not length.isascii() or not length.isdecimal():
                    return await JSONResponse({"detail": "Invalid Content-Length"}, status_code=400,
                                              headers={"Cache-Control": "no-store"})(scope, receive, respond)
                length = length.lstrip("0") or "0"
                if not self_bounded and (len(length) > len(str(self._limit)) or int(length) > self._limit):
                    return await reject("body_too_large", 413)

        denied = check(request, path, state.config)
        if self._rate and path not in ("/healthz", "/readyz"):
            principal = request.state.auth_principal
            host = request.client.host if request.client else "unknown"
            allowed, retry = self._rate.allow(f"p:{principal.id}" if principal else f"ip:{host}")
            if not allowed:
                return await reject("rate_limited", 429, retry)
        if denied is not None:
            return await denied(scope, receive, respond)

        slots = self._slots if path in _HEAVY else None
        if slots and not slots.acquire(blocking=False):
            return await reject("concurrency_limited", 429, 1)
        size = 0

        async def limited_receive():
            nonlocal size
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > self._limit:
                    raise _BodyTooLarge
            return message

        try:
            # These endpoints never ask FastAPI for a body. Discard each chunk
            # before dispatch, in particular before starting a rebuild.
            if api and (request.method in {"GET", "HEAD"} or path == "/api/v1/admin/rebuild-vector-index"):
                while (await limited_receive()).get("more_body", False):
                    pass
            await app(scope, limited_receive if api and not self_bounded else receive, respond)
        except _BodyTooLarge:
            if started:
                raise
            await reject("body_too_large", 413)
        except Exception:
            if not started:
                await PlainTextResponse("Internal Server Error", status_code=500)(scope, receive, respond)
            raise
        finally:
            if slots:
                slots.release()
