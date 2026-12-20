"""A separate loopback-only ASGI surface. No shared routes with the demo app."""
import asyncio
import hashlib
import hmac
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
_ROUTES = {"overview", "scopes", "decisions", "timeline", "knowledge", "doctor", "export", "search", "sync-diff"}
_QUERY = {"tenant_id", "user_id", "project_id", "task_id", "scope", "as_of", "status", "q", "session_id",
          "limit", "offset", "slot_id", "format", "fingerprint", "kind"}


def _values(scope, name):
    return [v for k, v in scope["headers"] if k.lower() == name]


def _allowed(scope, port, *, strict=False, writing=False):
    hosts = _values(scope, b"host")
    if len(hosts) != 1 or hosts[0] not in {
            f"{host}:{port}".encode() for host in ("127.0.0.1", "localhost", "[::1]")}:
        return False
    origin = _values(scope, b"origin")
    site = _values(scope, b"sec-fetch-site")
    if strict:
        return (site == [b"same-origin"] and (origin == [b"http://" + hosts[0]] or not writing and not origin)
                and not scope["query_string"])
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


async def _post(scope, receive, token, root, path, verify):
    from .. import studio_write
    from ..cli_hook import _decode

    action = scope["path"].removeprefix(_BASE + "decisions/")
    if action not in studio_write.ACTIONS or scope["path"] != _BASE + "decisions/" + action:
        return _error(404, "Unavailable")
    tokens = _values(scope, b"x-memweave-studio-token")
    if len(tokens) != 1 or not hmac.compare_digest(tokens[0], token.encode("ascii")):
        return _error(403, "Forbidden")
    types = _values(scope, b"content-type")
    if (len(types) != 1 or not re.fullmatch(rb"application/json(?:[ \t]*;[ \t]*charset=utf-8)?", types[0], re.I)
            or _values(scope, b"content-encoding")):
        return _error(415, "JSON required")
    lengths = _values(scope, b"content-length")
    if (len(lengths) > 1 or lengths and (
            not re.fullmatch(rb"[0-9]{1,18}", lengths[0]) or _values(scope, b"transfer-encoding"))):
        return _error(400, "Invalid length")
    if lengths and int(lengths[0]) > studio_write.MAX_BODY:
        return _error(413, "Request too large")
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            while True:
                message = await receive()
                chunk = message.get("body", b"")
                if message["type"] != "http.request":
                    return _error(400, "Incomplete request")
                if len(data) + len(chunk) > studio_write.MAX_BODY:
                    return _error(413, "Request too large")
                data.extend(chunk)
                if not message.get("more_body"):
                    break
        if lengths and int(lengths[0]) != len(data):
            return _error(400, "Invalid length")
        command = _decode(data.decode("utf8"))
    except TimeoutError:
        return _error(408, "Request timeout")
    except (ValueError, RecursionError, OverflowError):
        return _error(400, "Invalid JSON")
    try:
        result = await asyncio.to_thread(studio_write.write, root, path, verify, action, command)
        return JSONResponse(result)
    except studio_write.Rejected as exc:
        return JSONResponse(exc.data, status_code=exc.status)
    except Exception:
        return _error(503, "decision_unavailable")


def create_app(path, *, port, root=None, verify=False, allow_write=False):
    if not 1 <= port <= 65535:
        raise ValueError("Bind the loopback socket first")
    assets = {key: (files("memweave").joinpath("web", name).read_bytes(), media)
              for key, (name, media) in _ASSETS.items()}
    database = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    session = dict(read_only=True, allow_write=False)
    if allow_write:
        import secrets
        from ..studio_readonly import checked_path
        from ..studio_write import project, project_path, scope_id

        if root is None or allow_write is not True:
            raise ValueError("Write access requires a project")
        root, path = checked_path(root), checked_path(path)
        if path != project_path(root) or not path.is_file():
            raise ValueError("Write access requires the project database")
        session = dict(read_only=False, allow_write=True, csrf_token=secrets.token_urlsafe(32),
                       write_scope=scope_id(project(root)), git_verify_enabled=bool(verify))

    def get(url, params):
        if url in assets:
            data, media = assets[url]
            return Response(data, media_type=media)
        if not url.startswith(_BASE):
            raise LookupError
        route = url[len(_BASE):]
        if route == "session":
            if params:
                raise InvalidRequest
            return JSONResponse(session)
        if "kind" in params and route != "search":
            raise InvalidRequest
        if route == "sync-diff" and root is None:
            return JSONResponse(dict(present=False, available=False))
        slot = re.fullmatch(r"slots/(.{1,512})/history", route)
        turn = re.fullmatch(r"turns/([^/]{1,256})", route)
        if not (slot or turn or route in _ROUTES):
            raise LookupError
        if route == "doctor":
            return JSONResponse(diagnostics())
        if route == "overview" and params.get("fingerprint") == "1":
            return JSONResponse(dict(fingerprint=fingerprint(path)))
        stamp = fingerprint(path) if route == "overview" and "as_of" not in params else None
        with snapshot(path) as db:
            reader = Reader(db, params, root, verify)
            if route == "sync-diff":
                return JSONResponse(reader.sync_diff(root))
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
                data["read_only"] = not allow_write or bool(reader.at) or reader.selected != session["write_scope"]
            else:
                data = {"scopes": reader.scopes, "timeline": reader.timeline, "knowledge": reader.knowledge,
                        "decisions": reader.decisions, "search": reader.search}[route]()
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
        writing = method == "POST" and allow_write
        bootstrap = allow_write and scope["path"] == _BASE + "session"
        if not allow_write and method not in {"GET", "HEAD"}:
            response = _error(405, "Read only")
            response.headers["Allow"] = "GET, HEAD"
        elif not _allowed(scope, port, strict=bootstrap or writing, writing=writing):
            response = _error(403, "Local requests only")
        elif writing:
            response = await _post(scope, receive, session["csrf_token"], root, path, verify)
        elif bootstrap and method == "HEAD":
            response = Response(status_code=200)
        elif method not in {"GET", "HEAD"}:
            response = _error(405, "Method not allowed")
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
