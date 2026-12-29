"""Shared MCP tools, resources and prompts for stdio and HTTP."""

import argparse
import asyncio
import sys

from .mcp_protocol import (
    MCPHandler,
    decode_frame,
    error_frame,
    reject_constant,
    tool_content,
    unsupported_protocol,
    write_frame,
)
from .mcp_schemas import (
    LEGACY_VERSIONS,
    MAX_FRAME,
    MAX_PENDING,
    MCP_META,
    MODERN_VERSION,
    SUPPORTED_VERSIONS,
    _READ_METHODS as _READ_METHODS,
    ContextRelationsArguments,
    DossierArguments,
    HistoryArguments,
    IngestArguments,
    RPCError,
    RecallContextArguments,
    SceneSearchArguments,
    ScopedArguments,
    SearchArguments,
    SourceArguments,
    TenantDenied,
    TimedArguments,
    Tool,
    ToolError,
    TurnSearchArguments,
    UpdateArguments,
)
from .mcp_tools import MemoryTools
from .mcp_transport import MCPHttpProxy, MCPStdio, run_project, run_stdio

__all__ = [
    "MODERN_VERSION", "LEGACY_VERSIONS", "SUPPORTED_VERSIONS", "MCP_META", "MAX_FRAME", "MAX_PENDING",
    "RPCError", "ScopedArguments", "TimedArguments", "SearchArguments", "TurnSearchArguments",
    "UpdateArguments", "HistoryArguments", "SourceArguments", "IngestArguments", "RecallContextArguments",
    "DossierArguments", "SceneSearchArguments", "ContextRelationsArguments", "ToolError", "TenantDenied",
    "Tool", "MemoryTools", "reject_constant", "write_frame", "error_frame", "tool_content", "decode_frame",
    "unsupported_protocol", "MCPHandler", "MCPStdio", "MCPHttpProxy", "run_stdio", "run_project", "main",
]


def main() -> None:
    from memweave.project_modes import PRESETS

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project")
    parser.add_argument("--mode", choices=("local", "fake", "openai"), default="local")
    parser.add_argument("--preset", choices=("", *PRESETS), default="")
    parser.add_argument("--agent-id", default="mcp")
    parser.add_argument("--db-path")
    args = parser.parse_args()
    if len(sys.argv) == 1:
        asyncio.run(run_stdio())
        return
    try:
        asyncio.run(run_project(args))
    except Exception:
        parser.exit(2, "Cannot open project memory. Check mode, preset, provider environment, model cache "
                       "and database fingerprint. Stop any incompatible project daemon first.\n")


if __name__ == "__main__":
    main()
