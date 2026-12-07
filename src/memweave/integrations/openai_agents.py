"""Lightweight OpenAI Agents SDK / Function-Tool adapter for MemWeave."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from memweave.client import AsyncMemWeaveClient, JSON, MemWeaveClient, ScopeInput, _mcp_structured, _scope


@dataclass(frozen=True, slots=True)
class OpenAIAgentToolSpec:
    """Framework-neutral tool definition compatible with OpenAI Agents SDK & Responses API."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def as_function_tool(self) -> Any:
        """Return an ``agents.FunctionTool`` if ``openai-agents`` is installed, else a schema-annotated callable."""
        try:
            from agents import function_tool  # type: ignore[import-not-found]
        except ImportError:
            setattr(self.handler, "tool_schema", self.to_openai_tool())
            return self.handler
        return function_tool(name_override=self.name, description_override=self.description)(self.handler)


def _parse_args(arguments: Mapping[str, Any] | str) -> dict[str, Any]:
    if isinstance(arguments, str):
        parsed = json.loads(arguments) if arguments.strip() else {}
        if not isinstance(parsed, dict):
            raise ValueError("Tool arguments JSON must decode to an object")
        return parsed
    return dict(arguments)


class MemWeaveOpenAIAgentsToolkit:
    """Expose MemWeave MCP v2 tools and instruction hooks to OpenAI Agents SDK / Responses API."""

    def __init__(
        self,
        client: MemWeaveClient | AsyncMemWeaveClient,
        default_scope: ScopeInput,
        *,
        token_budget: int = 1800,
    ):
        self.client = client
        self.default_scope = _scope(default_scope)
        self.token_budget = token_budget

    def _scope(self, overrides: Mapping[str, Any] | None = None) -> JSON:
        merged = dict(self.default_scope)
        if overrides:
            for key in ("tenant_id", "user_id", "project_id", "task_id", "session_id", "agent_id"):
                if key in overrides and overrides[key]:
                    merged[key] = overrides[key]
        return _scope(merged)

    def tool_specs(self) -> list[OpenAIAgentToolSpec]:
        is_async = isinstance(self.client, AsyncMemWeaveClient)

        if is_async:
            async def recall_context(query: str, token_budget: int = self.token_budget, limit: int = 8) -> JSON:
                assert isinstance(self.client, AsyncMemWeaveClient)
                return await self.client.recall_context(
                    self._scope(), query, token_budget=token_budget, limit=limit,
                )

            async def get_entity_dossiers(query: str = "", entity_keys: list[str] | None = None, limit: int = 5) -> JSON:
                assert isinstance(self.client, AsyncMemWeaveClient)
                return await self.client.get_entity_dossiers(
                    self._scope(), entity_keys=entity_keys, query=query, limit=limit,
                )

            async def search_scenes(query: str = "", limit: int = 3) -> JSON:
                assert isinstance(self.client, AsyncMemWeaveClient)
                return await self.client.search_scenes(self._scope(), query, limit=limit)

            async def get_task_state() -> JSON:
                assert isinstance(self.client, AsyncMemWeaveClient)
                return _mcp_structured(await self.client.mcp_call("memweave_get_task_state", self._scope()))

            async def ingest_agent_event(
                content: str, memory_type: str = "fact", slot_key: str | None = None,
                value: Any = None, expected_version: int = 0,
            ) -> JSON:
                assert isinstance(self.client, AsyncMemWeaveClient)
                return await self.client.ingest_agent_event(
                    self._scope(), content, memory_type=memory_type,
                    slot_key=slot_key, value=value, expected_version=expected_version,
                )

            async def get_source_turn(turn_id: str) -> JSON:
                assert isinstance(self.client, AsyncMemWeaveClient)
                return _mcp_structured(await self.client.mcp_call(
                    "memweave_get_source_turn", {**self._scope(), "turn_id": turn_id},
                ))
        else:
            def recall_context(query: str, token_budget: int = self.token_budget, limit: int = 8) -> JSON:
                assert isinstance(self.client, MemWeaveClient)
                return self.client.recall_context(
                    self._scope(), query, token_budget=token_budget, limit=limit,
                )

            def get_entity_dossiers(query: str = "", entity_keys: list[str] | None = None, limit: int = 5) -> JSON:
                assert isinstance(self.client, MemWeaveClient)
                return self.client.get_entity_dossiers(
                    self._scope(), entity_keys=entity_keys, query=query, limit=limit,
                )

            def search_scenes(query: str = "", limit: int = 3) -> JSON:
                assert isinstance(self.client, MemWeaveClient)
                return self.client.search_scenes(self._scope(), query, limit=limit)

            def get_task_state() -> JSON:
                assert isinstance(self.client, MemWeaveClient)
                return _mcp_structured(self.client.mcp_call("memweave_get_task_state", self._scope()))

            def ingest_agent_event(
                content: str, memory_type: str = "fact", slot_key: str | None = None,
                value: Any = None, expected_version: int = 0,
            ) -> JSON:
                assert isinstance(self.client, MemWeaveClient)
                return self.client.ingest_agent_event(
                    self._scope(), content, memory_type=memory_type,
                    slot_key=slot_key, value=value, expected_version=expected_version,
                )

            def get_source_turn(turn_id: str) -> JSON:
                assert isinstance(self.client, MemWeaveClient)
                return _mcp_structured(self.client.mcp_call(
                    "memweave_get_source_turn", {**self._scope(), "turn_id": turn_id},
                ))

        return [
            OpenAIAgentToolSpec(
                name="memweave_recall_context",
                description="Retrieve a token-budgeted L0-L3 grounded context packet (task state, active memories, entity dossiers, MemScenes, verbatim citations) with 0% obsolete leaks.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Focused retrieval query."},
                        "token_budget": {"type": "integer", "minimum": 200, "maximum": 8000, "default": self.token_budget},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
                    },
                    "required": ["query"],
                },
                handler=recall_context,
            ),
            OpenAIAgentToolSpec(
                name="memweave_get_entity_dossiers",
                description="Fetch active-verified entity dossiers with verbatim turn_id provenance.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "default": ""},
                        "entity_keys": {"type": "array", "items": {"type": "string"}},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                    },
                },
                handler=get_entity_dossiers,
            ),
            OpenAIAgentToolSpec(
                name="memweave_search_scenes",
                description="Search cross-session grounded MemScenes capsules.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "default": ""},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
                    },
                },
                handler=search_scenes,
            ),
            OpenAIAgentToolSpec(
                name="memweave_get_task_state",
                description="Read the current L0 task state and optimistic-lock version.",
                parameters={"type": "object", "properties": {}},
                handler=get_task_state,
            ),
            OpenAIAgentToolSpec(
                name="memweave_ingest_agent_event",
                description="Record an agent decision, fact, or task_state update verbatim into MemWeave.",
                parameters={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "memory_type": {"type": "string", "enum": ["fact", "decision", "task_state"], "default": "fact"},
                        "slot_key": {"type": "string"},
                        "value": {},
                        "expected_version": {"type": "integer", "minimum": 0, "default": 0},
                    },
                    "required": ["content"],
                },
                handler=ingest_agent_event,
            ),
            OpenAIAgentToolSpec(
                name="memweave_get_source_turn",
                description="Fetch the verbatim original source turn by turn_id.",
                parameters={
                    "type": "object",
                    "properties": {"turn_id": {"type": "string"}},
                    "required": ["turn_id"],
                },
                handler=get_source_turn,
            ),
        ]

    def openai_tools(self) -> list[dict[str, Any]]:
        return [spec.to_openai_tool() for spec in self.tool_specs()]

    def function_tools(self) -> list[Any]:
        return [spec.as_function_tool() for spec in self.tool_specs()]

    def dispatch(self, name: str, arguments: Mapping[str, Any] | str) -> JSON:
        if isinstance(self.client, AsyncMemWeaveClient):
            raise TypeError("Use adispatch() when wrapping AsyncMemWeaveClient")
        spec = {item.name: item for item in self.tool_specs()}.get(name)
        if spec is None:
            raise KeyError(f"Unknown MemWeave tool: {name}")
        return spec.handler(**_parse_args(arguments))

    async def adispatch(self, name: str, arguments: Mapping[str, Any] | str) -> JSON:
        if not isinstance(self.client, AsyncMemWeaveClient):
            raise TypeError("Use dispatch() when wrapping MemWeaveClient")
        spec = {item.name: item for item in self.tool_specs()}.get(name)
        if spec is None:
            raise KeyError(f"Unknown MemWeave tool: {name}")
        return await spec.handler(**_parse_args(arguments))

    def build_instructions(
        self, base_instructions: str, query: str, *, token_budget: int | None = None,
    ) -> str:
        if not isinstance(self.client, MemWeaveClient):
            raise TypeError("Use abuild_instructions() when wrapping AsyncMemWeaveClient")
        packet = self.client.recall_context(
            self._scope(), query, token_budget=self.token_budget if token_budget is None else token_budget,
        )
        markdown = str(packet.get("context_markdown") or "").strip()
        if not markdown:
            return base_instructions
        return f"{base_instructions.rstrip()}\n\n# Grounded Memory (MemWeave)\n\n{markdown}"

    async def abuild_instructions(
        self, base_instructions: str, query: str, *, token_budget: int | None = None,
    ) -> str:
        if not isinstance(self.client, AsyncMemWeaveClient):
            raise TypeError("Use build_instructions() when wrapping MemWeaveClient")
        packet = await self.client.recall_context(
            self._scope(), query, token_budget=self.token_budget if token_budget is None else token_budget,
        )
        markdown = str(packet.get("context_markdown") or "").strip()
        if not markdown:
            return base_instructions
        return f"{base_instructions.rstrip()}\n\n# Grounded Memory (MemWeave)\n\n{markdown}"
