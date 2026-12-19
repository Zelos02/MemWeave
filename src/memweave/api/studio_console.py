"""A separate loopback-only ASGI surface. No shared routes with the demo app."""
import asyncio
import hashlib
import json
import re
import sqlite3
from importlib.resources import files
from urllib.parse import parse_qsl

from starlette.responses import JSONResponse, Response

from ..studio_readonly import InvalidRequest, Reader, diagnostics, fingerprint, markdown, snapshot

_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
                               "object-src 'none'; worker-src 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}
_ASSETS = {
    "/": ("console.html", "text/html"),
    "/assets/console.css": ("console.css", "text/css"),
    "/assets/console.js": ("console.js", "text/javascript"),
}
_BASE = "/api/studio/"
_ROUTES = {"overview", "scopes", "decisions", "timeline", "knowledge", "doctor", "export"}
_QUERY = {"tenant_id", "user_id", "project_id", "task_id", "scope", "as_of", "status", "q", "session_id",
          "limit", "offset", "slot_id", "format", "fingerprint"}


def _allowed(scope, port):
    def values(name):
        return [v for k, v in scope["headers"] if k.lower() == name]

    hosts = values(b"host")
    if len(hosts) != 1 or hosts[0] not in {
            f"{host}:{port}".encode() for host in ("127.0.0.1", "localhost", "[::1]")}:
        return False
    origin = values(b"origin")
    site = values(b"sec-fetch-site")
    return (origin in ([], [b"http://" + hosts[0]]) and site in ([], [b"same-origin"], [b"none"]))


def _query(data):
    if len(data) > 8192:
        raise InvalidRequest
    try:
        pairs = parse_qsl(data.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=20)
    except ValueError:
        raise InvalidRequest from None
    parsed = dict(pairs)
    if (len(parsed) != len(pairs) or parsed.keys() - _QUERY
            or any("\0" in v or len(v) > 1024 for v in parsed.values())):
        raise InvalidRequest
    return parsed


def _error(status, message):
    return JSONResponse({"error": message}, status_code=status)


def _download(report, fmt):
    if fmt == "markdown":
        data, suffix, media = markdown(report), "md", "text/markdown"
    else:
        data = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        suffix, media = "json", "application/json"
    return Response(data, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="memweave-audit.{suffix}"'})


def create_app(path, *, port, root=None, verify=False):
    if not 1 <= port <= 65535:
        raise ValueError("Bind the loopback socket first")
    assets = {key: (files("memweave").joinpath("web", name).read_bytes(), media)
              for key, (name, media) in _ASSETS.items()}
    database = hashlib.sha256(str(path).encode()).hexdigest()[:12]

    def get(url, params):
        if url in assets:
            data, media = assets[url]
            return Response(data, media_type=media)
        if not url.startswith(_BASE):
            raise LookupError
        route = url[len(_BASE):]
        slot = re.fullmatch(r"slots/(.{1,512})/history", route)
        turn = re.fullmatch(r"turns/([^/]{1,256})", route)
        if not (slot or turn or route in _ROUTES):
            raise LookupError
        if route == "doctor":
            return JSONResponse(diagnostics())
        if route == "overview" and params.get("fingerprint") == "1":
            return JSONResponse(dict(fingerprint=fingerprint(path)))
        stamp = fingerprint(path) if "as_of" not in params else None
        with snapshot(path) as db:
            reader = Reader(db, params, root, verify)
            if route == "export":
                fmt = params.get("format", "markdown")
                if fmt not in {"markdown", "json"} or params.keys() - {
                        "scope", "tenant_id", "user_id", "project_id", "task_id", "as_of", "format"}:
                    raise InvalidRequest
                return _download(reader.export(), fmt)
            if turn:
                data = reader.turn(turn[1])
            elif slot:
                data = reader.history(slot[1])
            elif route == "overview":
                data = dict(database=database, fingerprint=stamp, **reader.overview())
            else:
                data = {"scopes": reader.scopes, "timeline": reader.timeline, "knowledge": reader.knowledge,
                        "decisions": reader.decisions}[route]()
            data.update(scope=reader.selected,
                        available=reader.available, as_of=reader.at)
            return JSONResponse(data)

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        method = scope["method"]
        if not _allowed(scope, port):
            response = _error(403, "Local requests only")
        elif method not in {"GET", "HEAD"}:
            response = _error(405, "Read only")
            response.headers["Allow"] = "GET, HEAD"
        else:
            try:
                response = await asyncio.to_thread(get, scope["path"], _query(scope["query_string"]))
            except InvalidRequest:
                response = _error(400, "Invalid filter, time or ambiguous scope")
            except LookupError:
                response = _error(404, "Unavailable")
            except (ValueError, TypeError, OSError, sqlite3.Error, RuntimeError, OverflowError):
                response = _error(503, "Read-only snapshot unavailable. Check the file or checkpoint with the writer.")
        response.headers.update(_HEADERS)
        if method == "HEAD":
            response.body = b""
        await response(scope, receive, send)
    return app
