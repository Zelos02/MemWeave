"""HTTP and MCP origin, role and tenant checks."""

from ipaddress import ip_address
from time import monotonic
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope as ASGIScope, Send

from memweave.auth import required_role
from memweave.schemas import Scope

from .app_schemas import TaskPathScope
from .http_security import valid_origin


def valid_mcp_origin(request: Request, api_key_required: bool, cors_origins=()) -> bool:
    origins = request.headers.getlist("origin")
    if not origins:
        return True
    if len(origins) != 1 or not valid_origin(origins[0]):
        return False
    if api_key_required and origins[0] in cors_origins:
        return True
    try:
        site = urlsplit(origins[0])
        target = urlsplit(str(request.url))
        if (site.scheme not in {"http", "https"} or not site.hostname or site.username is not None
                or site.path or site.query or site.fragment or site.scheme != target.scheme
                or site.hostname != target.hostname):
            return False
        default_port = 443 if site.scheme == "https" else 80
        if (site.port or default_port) != (target.port or default_port):
            return False
        return api_key_required or site.hostname == "localhost" or ip_address(site.hostname).is_loopback
    except ValueError:
        return False


_LOCAL_UNAVAILABLE = {
    "/v1/chat", "/api/v1/chat", "/api/v1/chat/stream", "/api/v1/context/compare",
    "/api/v1/admin/compact", "/api/v1/admin/consolidate", "/api/v1/admin/consolidation-status",
    "/api/v1/admin/rebuild-vector-index", "/api/v1/admin/demo",
}


class APIAccess:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        state = request.app.state
        started = monotonic()
        status = 500

        async def observe(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            path = scope["path"]
            mount = scope.get("root_path", "").rstrip("/")
            if mount and path.startswith(mount + "/"):
                path = path[len(mount):]
            await state.security(self.app, request, path.rstrip("/"), receive, observe, self._check)
        finally:
            route = getattr(scope.get("route"), "path", None)
            state.metrics.request(scope["method"], route, status, monotonic() - started)

    @staticmethod
    def _check(request, path, config):
        is_mcp = path == "/mcp"
        local_unavailable = path in _LOCAL_UNAVAILABLE and config.mode == "local"
        if path == "/api/v1/admin/rebuild-vector-index" and config.local_embed:
            local_unavailable = False
        protected = (is_mcp or (path + "/").startswith("/api/v1/") or local_unavailable
                     or (path == "/metrics" and not config.metrics_public))
        request.state.auth_principal = None
        if not protected:
            return None

        def deny(reason, detail, status=403):
            request.app.state.metrics.reject(reason)
            headers = {"Cache-Control": "no-store"}
            if status == 401:
                headers["WWW-Authenticate"] = "Bearer"
            return JSONResponse({"detail": detail}, status_code=status, headers=headers)

        registry = config.token_registry
        if registry.enabled:
            headers = request.headers.getlist("authorization")
            parts = headers[0].split() if len(headers) == 1 else []
            if len(parts) != 2 or parts[0].lower() != "bearer":
                return deny("missing_or_invalid_token", "Authentication required.", 401)
            principal = registry.authenticate(parts[1])
            if principal is None:
                return deny("missing_or_invalid_token", "Authentication required.", 401)
            request.state.auth_principal = principal
            if not principal.allows_role(required_role(request.method, path)):
                return deny("insufficient_role", "Insufficient role.")
            if (path + "/").startswith(("/api/v1/sync/", "/api/v1/studio/", "/api/v1/import/")):
                tenant = config.default_tenant_id.strip() or "codex"
                if not _allows_tenant(request, tenant):
                    return deny("tenant_denied", "Tenant is not authorized.")
            # These operations act on the entire authority, without a scoped body.
            if path in {"/api/v1/admin/consolidate", "/api/v1/admin/consolidation-status",
                        "/api/v1/admin/rebuild-vector-index", "/api/v1/eval/latest"} and "*" not in principal.tenants:
                return deny("tenant_denied", "Tenant is not authorized.")
        if is_mcp and not valid_mcp_origin(request, registry.enabled, config.cors_origins):
            return deny("invalid_origin", "Origin is not authorized.")
        if local_unavailable:
            return JSONResponse({"detail": {
                "code": "local_mode_unsupported", "mode": "local",
                "message": "Local mode provides offline SQLite memory only. Use MCP recall_context "
                           "or memweave_get_source_turn. Switch to openai mode for model features.",
            }}, status_code=503)
        return None


def _allows_tenant(request, tenant):
    tenants = request.app.state.config.allowed_tenants
    principal = request.state.auth_principal
    return (not tenants or tenant in tenants) and (principal is None or principal.allows_tenant(tenant))


def require_tenant(request: Request, scope: Scope | TaskPathScope) -> None:
    if not _allows_tenant(request, scope.tenant_id):
        request.app.state.metrics.reject("tenant_denied")
        raise HTTPException(403, "Tenant is not authorized.")
