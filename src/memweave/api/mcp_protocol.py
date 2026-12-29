"""MCP JSON-RPC framing and dispatch shared by HTTP and stdio."""

import json
import logging
from typing import BinaryIO

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from memweave.auth import AuthPrincipal
from memweave.llm import json_text

from . import mcp_resources as resources
from .mcp_schemas import (
    LEGACY_VERSIONS, MAX_FRAME, MCP_META, MODERN_VERSION, RPCError, SUPPORTED_VERSIONS,
    TenantDenied, ToolError,
)
from .mcp_tools import MemoryTools

logger = logging.getLogger("memweave.api.mcp_server")


def reject_constant(value: str):
    raise ValueError(f"Invalid JSON constant: {value}")


def write_frame(output: BinaryIO, data: dict) -> None:
    output.write(json_text(data).encode("utf-8") + b"\n")
    output.flush()


def error_frame(request_id, code: int, message: str, data: dict | None = None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def tool_content(data: dict, is_error: bool, *, structured: bool) -> dict:
    body = jsonable_encoder(data)
    result = {"content": [{"type": "text", "text": json_text(body)}], "isError": is_error}
    if structured:
        result["structuredContent"] = body
    return result


def decode_frame(raw: bytes) -> tuple[str | int | None, str, object]:
    try:
        request = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RPCError(-32700, "Parse error.") from exc
    if not isinstance(request, dict):
        raise RPCError(-32600, "Invalid request.")
    request_id, method = request.get("id"), request.get("method")
    if request.get("jsonrpc") != "2.0" or not isinstance(method, str) or (
        "id" in request and type(request_id) not in {str, int}
    ):
        raise RPCError(-32600, "Invalid request.")
    return request_id, method, request.get("params", {})


def unsupported_protocol(version: str) -> RPCError:
    return RPCError(-32022, "Unsupported protocol version.", {
        "supported": list(SUPPORTED_VERSIONS), "requested": version,
    })


class MCPHandler:
    _CAPABILITIES = {"tools": {}, "resources": {}, "prompts": {}}

    def __init__(self, tools: MemoryTools, version: str):
        self.memory_tools = tools
        self.tools = tools.tools
        self.default_scope = dict(tools.default_scope)
        self.server_info = {"name": "memweave", "version": version}

    async def _tool_call(self, params: dict, version: str, *, principal=None) -> dict:
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise RPCError(-32602, "Tool calls require a name and an arguments object.")
        tool = self.tools.get(name)
        if tool is None:
            raise RPCError(-32602, "Unknown tool.")
        if not tool.read_only and principal and not principal.allows_role("write"):
            raise RPCError(-32003, "Insufficient role.")
        structured = version >= "2025-06-18"
        merged_args = {**self.default_scope, **arguments} if self.default_scope else arguments
        try:
            checked = tool.arguments.model_validate(merged_args)
        except ValidationError as exc:
            errors = [
                {"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
                for item in exc.errors(include_url=False, include_context=False, include_input=False)
            ]
            return tool_content({"error": "Invalid tool arguments.", "fields": errors}, True, structured=structured)
        if principal:
            self.memory_tools._scope(checked, principal=principal)
        try:
            return tool_content(await tool.handler(checked), False, structured=structured)
        except TenantDenied:
            raise
        except ToolError as exc:
            return tool_content({"error": str(exc), **exc.details}, True, structured=structured)
        except ValueError as exc:
            return tool_content({"error": str(exc)}, True, structured=structured)

    @staticmethod
    def _modern(method, params, legacy_version):
        meta = params.get("_meta", {})
        if not isinstance(meta, dict):
            raise RPCError(-32602, "_meta must be an object.")
        protocol = meta.get(f"{MCP_META}protocolVersion")
        modern = method == "server/discover" or any(
            f"{MCP_META}{key}" in meta for key in ("protocolVersion", "clientCapabilities", "clientInfo")
        )
        if modern:
            if not isinstance(protocol, str) or not isinstance(meta.get(f"{MCP_META}clientCapabilities"), dict):
                raise RPCError(-32602, "Modern MCP requires protocolVersion and clientCapabilities in _meta.")
            if protocol != MODERN_VERSION:
                raise unsupported_protocol(protocol)
        elif legacy_version is None and method != "ping":
            raise RPCError(-32600, "Initialize the MCP connection before calling tools.")
        return modern

    async def dispatch(
        self, method: str, params: dict, *, legacy_version: str | None, already_initialized: bool = False,
        principal: AuthPrincipal | None = None, metrics=None,
    ) -> tuple[dict, bool]:
        if method == "initialize":
            requested = params.get("protocolVersion")
            if not isinstance(requested, str) or not isinstance(params.get("capabilities"), dict):
                raise RPCError(-32602, "Initialization requires protocolVersion and capabilities.")
            info = params.get("clientInfo")
            if not isinstance(info, dict) or not all(isinstance(info.get(key), str) for key in ("name", "version")):
                raise RPCError(-32602, "Initialization requires clientInfo.name and clientInfo.version.")
            if already_initialized:
                raise RPCError(-32600, "This connection already initialized.")
            negotiated = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
            return {"protocolVersion": negotiated, "serverInfo": self.server_info, "capabilities": self._CAPABILITIES}, False

        modern = self._modern(method, params, legacy_version)
        tenant_denied = False
        if method == "ping":
            result = {}
        elif method == "server/discover":
            result = {"supportedVersions": list(SUPPORTED_VERSIONS), "capabilities": self._CAPABILITIES}
        elif method in {"resources/list", "resources/templates/list", "prompts/list"}:
            if params.get("cursor") is not None:
                raise RPCError(-32602, "This static list has no additional pages.")
            if method == "resources/list":
                result = {"resources": resources.list_resources(self.default_scope)}
            elif method == "resources/templates/list":
                result = {"resourceTemplates": resources.list_resource_templates()}
            else:
                result = {"prompts": resources.list_prompts()}
        elif method == "prompts/get":
            result = resources.get_prompt(params.get("name"), params.get("arguments", {}), self.default_scope)
        elif method == "resources/read":
            try:
                result = await resources.read_resource(self.memory_tools, params, principal=principal)
            except TenantDenied as exc:
                tenant_denied = True
                if metrics:
                    metrics.reject("tenant_denied")
                raise RPCError(-32003, str(exc)) from None
        elif method == "tools/list":
            if params.get("cursor") is not None:
                raise RPCError(-32602, "This static tool list has no additional pages.")
            result = {"tools": [tool.descriptor(self.default_scope) for tool in self.tools.values()]}
        elif method == "tools/call":
            version = MODERN_VERSION if modern else legacy_version
            outcome = "error"
            try:
                result = await self._tool_call(params, version, principal=principal)
                if not result["isError"]:
                    outcome = "ok"
            except TenantDenied as exc:
                tenant_denied = True
                outcome = "denied"
                if metrics:
                    metrics.reject("tenant_denied")
                result = tool_content({"error": str(exc)}, True, structured=version >= "2025-06-18")
            except RPCError as exc:
                if exc.code == -32003:
                    outcome = "denied"
                    if metrics:
                        metrics.reject("insufficient_role")
                raise
            finally:
                if metrics:
                    metrics.call(params.get("name"), outcome)
        else:
            raise RPCError(-32601, "Method not found.")
        if modern:
            result = {"resultType": "complete", "_meta": {f"{MCP_META}serverInfo": self.server_info}, **result}
        return result, tenant_denied

    async def handle_http(self, raw: bytes, *, protocol_version: str | None = None,
                          principal: AuthPrincipal | None = None, metrics=None) -> tuple[int, dict | None]:
        if len(raw) > MAX_FRAME:
            return 413, error_frame(None, -32600, "Request exceeds the HTTP frame limit.")
        try:
            request_id, method, params = decode_frame(raw)
        except RPCError as exc:
            return 200, error_frame(None, exc.code, exc.message, exc.data)
        if protocol_version is not None and protocol_version not in SUPPORTED_VERSIONS:
            exc = unsupported_protocol(protocol_version)
            return 400, error_frame(request_id, exc.code, exc.message, exc.data)
        if not isinstance(params, dict):
            return (400 if request_id is None else 200), error_frame(request_id, -32602, "Params must be an object.")
        meta = params.get("_meta")
        if protocol_version is not None and isinstance(meta, dict) and (
            f"{MCP_META}protocolVersion" in meta and meta[f"{MCP_META}protocolVersion"] != protocol_version
        ):
            return 400, error_frame(request_id, -32020, "The protocol version header differs from _meta.")
        if request_id is None:
            return 202, None
        try:
            result, tenant_denied = await self.dispatch(method, params, legacy_version=protocol_version or LEGACY_VERSIONS[0],
                                                        principal=principal, metrics=metrics)
        except RPCError as exc:
            if exc.code == -32003:
                return 403, error_frame(request_id, exc.code, exc.message)
            return 400 if exc.code == -32022 else 200, error_frame(request_id, exc.code, exc.message, exc.data)
        except Exception:
            logger.exception("MCP request failed")
            return 200, error_frame(request_id, -32603, "Internal server error.")
        return (403 if tenant_denied else 200), {"jsonrpc": "2.0", "id": request_id, "result": result}
