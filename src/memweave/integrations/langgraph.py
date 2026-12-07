"""Lightweight LangGraph adapter for MemWeave (no hard langgraph dependency)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from memweave.client import AsyncMemWeaveClient, JSON, MemWeaveClient, ScopeInput, _mcp_structured, _scope


def _message_text(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, Mapping):
        content = item.get("content")
        return content.strip() if isinstance(content, str) else ""
    if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], str):
        return item[1].strip()
    content = getattr(item, "content", None)
    return content.strip() if isinstance(content, str) else ""


def _extract_query(state: Mapping[str, Any], query_key: str, messages_key: str) -> str:
    direct = state.get(query_key)
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    messages = state.get(messages_key)
    if isinstance(messages, (list, tuple)) and messages:
        for item in reversed(messages):
            text = _message_text(item)
            if text:
                return text
    return ""


class MemWeaveLangGraphMemory:
    """Drop-in LangGraph node and helper wrapper around MemWeave MCP v2.

    Works with either a synchronous ``MemWeaveClient`` or ``AsyncMemWeaveClient``
    without requiring ``langgraph`` or ``langchain-core`` to be installed.
    """

    def __init__(
        self,
        client: MemWeaveClient | AsyncMemWeaveClient,
        default_scope: ScopeInput,
        *,
        token_budget: int = 1800,
        limit: int = 8,
    ):
        self.client = client
        self.default_scope = _scope(default_scope)
        self.token_budget = token_budget
        self.limit = limit

    def _resolve_scope(self, scope: ScopeInput | None) -> JSON:
        return _scope(scope) if scope is not None else dict(self.default_scope)

    def recall(
        self,
        query: str,
        *,
        scope: ScopeInput | None = None,
        token_budget: int | None = None,
        limit: int | None = None,
        include_task_state: bool = True,
        include_dossiers: bool = True,
        include_scenes: bool = True,
    ) -> JSON:
        if not isinstance(self.client, MemWeaveClient):
            raise TypeError("Use arecall() when wrapping AsyncMemWeaveClient")
        return self.client.recall_context(
            self._resolve_scope(scope),
            query,
            token_budget=self.token_budget if token_budget is None else token_budget,
            limit=self.limit if limit is None else limit,
            include_task_state=include_task_state,
            include_dossiers=include_dossiers,
            include_scenes=include_scenes,
        )

    async def arecall(
        self,
        query: str,
        *,
        scope: ScopeInput | None = None,
        token_budget: int | None = None,
        limit: int | None = None,
        include_task_state: bool = True,
        include_dossiers: bool = True,
        include_scenes: bool = True,
    ) -> JSON:
        if not isinstance(self.client, AsyncMemWeaveClient):
            raise TypeError("Use recall() when wrapping MemWeaveClient")
        return await self.client.recall_context(
            self._resolve_scope(scope),
            query,
            token_budget=self.token_budget if token_budget is None else token_budget,
            limit=self.limit if limit is None else limit,
            include_task_state=include_task_state,
            include_dossiers=include_dossiers,
            include_scenes=include_scenes,
        )

    def remember(
        self,
        content: str,
        *,
        scope: ScopeInput | None = None,
        memory_type: str = "fact",
        slot_key: str | None = None,
        value: Any = None,
        expected_version: int = 0,
        agent_id: str | None = None,
    ) -> JSON:
        if not isinstance(self.client, MemWeaveClient):
            raise TypeError("Use aremember() when wrapping AsyncMemWeaveClient")
        return self.client.ingest_agent_event(
            self._resolve_scope(scope),
            content,
            agent_id=agent_id,
            memory_type=memory_type,
            slot_key=slot_key,
            value=value,
            expected_version=expected_version,
        )

    async def aremember(
        self,
        content: str,
        *,
        scope: ScopeInput | None = None,
        memory_type: str = "fact",
        slot_key: str | None = None,
        value: Any = None,
        expected_version: int = 0,
        agent_id: str | None = None,
    ) -> JSON:
        if not isinstance(self.client, AsyncMemWeaveClient):
            raise TypeError("Use remember() when wrapping MemWeaveClient")
        return await self.client.ingest_agent_event(
            self._resolve_scope(scope),
            content,
            agent_id=agent_id,
            memory_type=memory_type,
            slot_key=slot_key,
            value=value,
            expected_version=expected_version,
        )

    def get_task_state(self, *, scope: ScopeInput | None = None) -> JSON:
        if not isinstance(self.client, MemWeaveClient):
            raise TypeError("Use aget_task_state() when wrapping AsyncMemWeaveClient")
        return _mcp_structured(self.client.mcp_call("memweave_get_task_state", self._resolve_scope(scope)))

    async def aget_task_state(self, *, scope: ScopeInput | None = None) -> JSON:
        if not isinstance(self.client, AsyncMemWeaveClient):
            raise TypeError("Use get_task_state() when wrapping MemWeaveClient")
        return _mcp_structured(await self.client.mcp_call("memweave_get_task_state", self._resolve_scope(scope)))

    def as_recall_node(
        self,
        *,
        query_key: str = "query",
        messages_key: str = "messages",
        output_key: str = "memory_context",
        scope_key: str = "memory_scope",
    ) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
        def node(state: Mapping[str, Any]) -> dict[str, Any]:
            query = _extract_query(state, query_key, messages_key)
            if not query:
                return {output_key: "", f"{output_key}_packet": None}
            packet = self.recall(query, scope=state.get(scope_key))
            return {output_key: packet.get("context_markdown", ""), f"{output_key}_packet": packet}

        return node

    def as_async_recall_node(
        self,
        *,
        query_key: str = "query",
        messages_key: str = "messages",
        output_key: str = "memory_context",
        scope_key: str = "memory_scope",
    ) -> Callable[[Mapping[str, Any]], Awaitable[dict[str, Any]]]:
        async def node(state: Mapping[str, Any]) -> dict[str, Any]:
            query = _extract_query(state, query_key, messages_key)
            if not query:
                return {output_key: "", f"{output_key}_packet": None}
            packet = await self.arecall(query, scope=state.get(scope_key))
            return {output_key: packet.get("context_markdown", ""), f"{output_key}_packet": packet}

        return node

    def as_ingest_node(
        self,
        *,
        content_key: str = "memory_event",
        messages_key: str = "messages",
        memory_type: str = "fact",
        slot_key: str | None = None,
        scope_key: str = "memory_scope",
        output_key: str = "memory_ingested",
    ) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
        def node(state: Mapping[str, Any]) -> dict[str, Any]:
            content = _extract_query(state, content_key, messages_key)
            if not content:
                return {output_key: None}
            result = self.remember(
                content,
                scope=state.get(scope_key),
                memory_type=memory_type,
                slot_key=slot_key,
            )
            return {output_key: result}

        return node
