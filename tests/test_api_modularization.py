"""Structural and runtime contracts for the two API entry points."""

import ast
from graphlib import TopologicalSorter
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "src/memweave/api"
MODULES = (
    "mcp_server", "mcp_schemas", "mcp_recall", "mcp_tools", "mcp_protocol", "mcp_transport",
    "app", "app_access", "app_schemas", "app_routes",
)
MCP = {
    "mcp_schemas": (
        "MODERN_VERSION LEGACY_VERSIONS SUPPORTED_VERSIONS MCP_META MAX_FRAME MAX_PENDING _READ_METHODS "
        "RPCError ScopedArguments TimedArguments SearchArguments TurnSearchArguments UpdateArguments "
        "HistoryArguments SourceArguments IngestArguments RecallContextArguments DossierArguments "
        "SceneSearchArguments ContextRelationsArguments ToolError TenantDenied Tool"
    ),
    "mcp_tools": "MemoryTools",
    "mcp_protocol": "reject_constant write_frame error_frame tool_content decode_frame unsupported_protocol MCPHandler",
    "mcp_transport": "MCPStdio MCPHttpProxy run_stdio run_project",
}
REST = {
    "app_access": "APIAccess valid_mcp_origin _LOCAL_UNAVAILABLE _allows_tenant require_tenant",
    "app_schemas": (
        "ChatRequest ConsolidationRequest TaskPathScope StateRequest MemoryRequest SearchRequest "
        "HistoryQuery TurnsQuery ContextRelationsRequest DemoRequest CompareRequest "
        "_VERIFIED_BENCHMARKS task_scope request_profile explicit_write"
    ),
    "mcp_protocol": "MCPHandler error_frame",
    "mcp_tools": "MemoryTools",
    "mcp_schemas": "ContextRelationsArguments MAX_FRAME",
}
PROVIDERS = {
    "agent.chat": "ChatAgent",
    "core.compactor": "Compactor FakeCompactor",
    "llm": "FakeLLM FakeEmbedding OpenAIChat OpenAIEmbedding FakeConsolidator OpenAIConsolidation OpenAIReranker",
    "worker.consolidation": "ConsolidationWorker",
}


@pytest.mark.parametrize(("entry", "sources"), [("mcp_server", MCP), ("app", REST)])
def test_reexports(entry, sources, record_property):
    facade = import_module(f"memweave.api.{entry}")
    names = []
    for module, exports in sources.items():
        owner = import_module(f"memweave.api.{module}")
        for name in exports.split():
            assert getattr(facade, name) is getattr(owner, name), name
            names.append(name)
    record_property("modular", f"{entry} identities={len(names)}")


def test_lifespan_looks_up_providers_on_app(record_property):
    app = import_module("memweave.api.app")
    tree = ast.parse((API / "app.py").read_bytes())
    create, = (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "create_app")
    lifespan, = (n for n in create.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    used = {n.id for n in ast.walk(lifespan) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    for module, exports in PROVIDERS.items():
        owner = import_module(f"memweave.{module}")
        for name in exports.split():
            assert getattr(app, name) is getattr(owner, name)
            assert name in used
    record_property("modular", "lifespan providers=11")


class Imports(ast.NodeVisitor):
    """Include module-level conditionals and class bodies, excluding deferred function bodies."""

    def __init__(self):
        self.dependencies = set()

    def visit_FunctionDef(self, node):
        pass

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Import(self, node):
        self.dependencies.update(alias.name for alias in node.names)

    def visit_ImportFrom(self, node):
        base = resolve_name("." * node.level + (node.module or ""), "memweave.api")
        self.dependencies.add(base)
        self.dependencies.update(f"{base}.{alias.name}" for alias in node.names)


def test_module_budget_and_dependencies(record_property):
    graph = {}
    for module in MODULES:
        file = API / f"{module}.py"
        source = file.read_text(encoding="utf8")
        size = len(source.splitlines())
        assert 0 < size <= 550, (module, size)
        imports = Imports()
        imports.visit(ast.parse(source, filename=file.name))
        graph[module] = {name for name in MODULES if f"memweave.api.{name}" in imports.dependencies}
        record_property("modular", f"{module} lines={size} imports={','.join(sorted(graph[module]))}")
    assert set(TopologicalSorter(graph).static_order()) == set(MODULES)
    assert all(not (deps & {"app", "mcp_server"}) for deps in graph.values())


def isolated(tmp_path, program):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", program], cwd=tmp_path,
        capture_output=True, encoding="utf8", stdin=subprocess.DEVNULL, timeout=90,
    )


@pytest.mark.parametrize("module", MODULES)
def test_cold_import(module, tmp_path, record_property):
    outcome = isolated(tmp_path, f"import memweave.api.{module}")
    assert outcome.returncode == 0, outcome.stderr
    assert not outcome.stdout
    record_property("modular", f"isolated {module} exit=0")


def test_module_entry_preserves_tool_error_details(tmp_path, record_property):
    # Execute the real entry point, replacing only the blocking stdio loop.
    program = """
import asyncio
import json
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from memweave.api import mcp_schemas, mcp_transport

sys.argv = ["memweave.api.mcp_server"]
mcp_transport.run_stdio = AsyncMock(return_value=None)
entry = runpy.run_module("memweave.api.mcp_server", run_name="__main__")
mcp_transport.run_stdio.assert_awaited_once_with()
assert entry["ToolError"] is mcp_schemas.ToolError

async def stale(args):
    raise entry["ToolError"]("stale", {"audit": {"action": "REJECTED_STALE"}})

tool = entry["Tool"]("write", "write", entry["ScopedArguments"], stale, read_only=False)
tools = SimpleNamespace(tools={tool.name: tool}, default_scope={})
handler = entry["MCPHandler"](tools, "1.0.0")
scope = dict(user_id="u", project_id="p", task_id="t", session_id="s")
result = asyncio.run(handler._tool_call({"name": tool.name, "arguments": scope}, entry["MODERN_VERSION"]))
assert result["isError"] is True
assert result["structuredContent"] == {"error": "stale", "audit": {"action": "REJECTED_STALE"}}
assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
"""
    outcome = isolated(tmp_path, program)
    assert outcome.returncode == 0, outcome.stderr
    record_property("modular", "__main__ ToolError identity and structured audit preserved")


def test_manifest_contains_all_api_modules(record_property):
    files = sorted(f"include {f.relative_to(ROOT).as_posix()}" for f in API.glob("*.py"))
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf8").splitlines()
    assert len(files) == 16
    assert [line for line in manifest if line.startswith("include src/memweave/api/")] == files
    record_property("modular", "manifest API modules=16")
