"""Shared MCP tools, resources and prompts for stdio and HTTP."""

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import BinaryIO, Literal

import httpx
from fastapi.encoders import jsonable_encoder
from pydantic import Field, JsonValue, ValidationError, field_validator, model_validator

from memweave.agent.chat import state_change
from memweave.api import mcp_resources as resources
from memweave.api.mcp_resources import RPCError, ScopedArguments
from memweave.api.provenance import SourcedTurn, describe
from memweave.auth import AuthPrincipal
from memweave.core.budget import TokenCounter, can_cite_source, memory_evidence
from memweave.core.citations import verify_clarification_sources
from memweave.core.clarification import ClarificationEngine, build_version_chains
from memweave.core.entities import extract_local_entities, normalize_entity_key
from memweave.core.episodes import EpisodeMatch
from memweave.core.extractor import profile_fields
from memweave.core.memory import MemoryService
from memweave.core.router import route_query
from memweave.core.scenes import is_topic_scene
from memweave.llm import json_text
from memweave.profiles import Profile, ProfileCatalog, ProfileId
from memweave.storage.base import validate_snapshot
from memweave.schemas import (
    EntityDossier,
    EventDetails,
    RepoState,
    Evidence,
    EvidenceTrace,
    Identifier,
    Memory,
    MemoryDraft,
    MemoryWriteResult,
    QueryMode,
    Scope,
    SessionScene,
    Turn,
)

logger = logging.getLogger(__name__)
MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_VERSIONS = (MODERN_VERSION, *LEGACY_VERSIONS)
MCP_META = "io.modelcontextprotocol/"
MAX_FRAME = 4 * 1024 * 1024
MAX_PENDING = 16
_READ_METHODS = {"resources/list", "resources/templates/list", "resources/read", "prompts/list", "prompts/get"}


class TimedArguments(ScopedArguments):
    query_mode: QueryMode = "current"
    as_of: datetime | None = None

    @model_validator(mode="after")
    def require_timestamp(self):
        validate_snapshot(self.query_mode, self.as_of)
        return self


class SearchArguments(TimedArguments, RepoState):
    query: str = Field(default="", max_length=100000)
    slot_key: Identifier | None = None
    limit: int = Field(default=5, ge=1, le=100, strict=True)
    joint: bool = False


class TurnSearchArguments(TimedArguments, RepoState):
    query: str = Field(min_length=1, max_length=100000)
    limit: int = Field(default=5, ge=1, le=20, strict=True)

    @field_validator("query")
    @classmethod
    def nonblank_query(cls, query: str) -> str:
        if not query.strip():
            raise ValueError("Search query must not be blank")
        return query.strip()


class UpdateArguments(ScopedArguments):
    slot_key: Identifier
    value: JsonValue
    expected_version: int = Field(ge=0, strict=True)
    source_turn_id: Identifier
    source_turn_seq: int = Field(gt=0, strict=True)
    profile_id: ProfileId | None = None


class HistoryArguments(ScopedArguments):
    slot_key: Identifier | None = None


class SourceArguments(ScopedArguments):
    turn_id: Identifier


class IngestArguments(ScopedArguments, EventDetails):
    agent_id: Identifier
    content: str = Field(min_length=1, max_length=50000)
    memory_type: Literal["fact", "decision", "task_state"] = "fact"
    slot_key: Identifier | None = None
    value: JsonValue = None
    expected_version: int = Field(ge=0, strict=True)
    profile_id: ProfileId | None = None

    @model_validator(mode="after")
    def validate_event(self):
        if not self.content.strip():
            raise ValueError("The event must contain source text")
        if self.memory_type == "task_state" and self.slot_key is None:
            raise ValueError("A task state event requires a slot_key")
        return self


class RecallContextArguments(ScopedArguments, RepoState):
    query: str = Field(min_length=1, max_length=100000)
    query_mode: QueryMode | None = None
    as_of: datetime | None = None
    token_budget: int = Field(default=1800, ge=200, le=8000, strict=True)
    limit: int = Field(default=8, ge=1, le=30, strict=True)
    include_task_state: bool = True
    include_dossiers: bool = True
    include_scenes: bool = True

    @field_validator("query")
    @classmethod
    def nonblank_query(cls, query: str) -> str:
        if not query.strip():
            raise ValueError("Recall query must not be blank")
        return query.strip()

    @model_validator(mode="after")
    def require_timestamp(self):
        validate_snapshot(self.query_mode, self.as_of)
        return self


class DossierArguments(ScopedArguments):
    entity_keys: list[Identifier] | None = None
    query: str = Field(default="", max_length=100000)
    limit: int = Field(default=5, ge=1, le=20, strict=True)


class SceneSearchArguments(ScopedArguments):
    query: str = Field(default="", max_length=100000)
    limit: int = Field(default=3, ge=1, le=10, strict=True)


class ContextRelationsArguments(ScopedArguments):
    query: str = Field(default="", max_length=100000)
    profile_id: ProfileId | None = None
    enable_semantic_check: bool | None = None
    include_dossiers: bool = True
    include_scenes: bool = True
    limit: int = Field(default=6, ge=1, le=20, strict=True)


class ToolError(ValueError):
    """A tool failed after the protocol request was validated."""

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.details = details or {}


class TenantDenied(ToolError):
    def __init__(self):
        super().__init__("Tenant is not authorized.")


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[ScopedArguments]
    handler: Callable[[ScopedArguments], Awaitable[dict]]
    read_only: bool = True

    def descriptor(self, default_scope: Mapping[str, str] | None = None) -> dict:
        schema = self.arguments.model_json_schema()
        if default_scope:
            required = list(schema.get("required", ()))
            props = schema.get("properties", {})
            for key, value in default_scope.items():
                if key in props and value:
                    props[key] = {**props[key], "default": value}
                    if key in required:
                        required.remove(key)
            if required:
                schema["required"] = required
            else:
                schema.pop("required", None)
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": schema,
            "annotations": {"readOnlyHint": self.read_only},
        }


class MemoryTools:
    def __init__(
        self, memory: MemoryService, counter: TokenCounter,
        profiles: ProfileCatalog | None = None, allowed_tenants: tuple[str, ...] = (),
        default_scope: Mapping[str, str] | None = None,
        clarification_engine: ClarificationEngine | None = None,
        enable_semantic_conflict_check: bool = False,
    ):
        self.memory, self.repo, self.count = memory, memory.repo, counter
        self.profiles = profiles if profiles is not None else ProfileCatalog()
        self.allowed_tenants = frozenset(allowed_tenants)
        self.clarification_engine = clarification_engine or ClarificationEngine()
        self.enable_semantic_conflict_check = enable_semantic_conflict_check
        self.default_scope = {
            key: value.strip()
            for key, value in (default_scope or {}).items()
            if key in Scope.model_fields and isinstance(value, str) and value.strip()
        }
        self.tools = {tool.name: tool for tool in (
            Tool("memweave_search_memory", "Search visible memories in current, as_of, or history mode.",
                 SearchArguments, self.search),
            Tool("memweave_search_turns", "Search verbatim source turns in the same task across sessions.",
                 TurnSearchArguments, self.search_turns),
            Tool("memweave_get_task_state", "Read the current task state and its optimistic-lock version.",
                 ScopedArguments, self.get_state),
            Tool("memweave_update_task_state", "Update one task slot using its version and an existing source turn.",
                 UpdateArguments, self.update_state, False),
            Tool("memweave_get_task_history", "Read the task audit trail, optionally filtered to a slot.",
                 HistoryArguments, self.history),
            Tool("memweave_get_source_turn", "Read the verbatim source in the same task, including from another session.",
                 SourceArguments, self.source),
            Tool("memweave_ingest_agent_event", "Record another agent's event verbatim and store its task-scoped fact, decision, or state.",
                 IngestArguments, self.ingest, False),
            Tool("memweave_recall_context",
                 "Assemble a token-budgeted L0-L3 context packet (task state, grounded memories, entity dossiers, session scenes, verbatim citations) with zero obsolete-value leaks.",
                 RecallContextArguments, self.recall_context),
            Tool("memweave_get_entity_dossiers",
                 "Read active-verified grounded entity dossiers with source_turn_ids provenance, filtering stale/obsolete profiles.",
                 DossierArguments, self.get_entity_dossiers),
            Tool("memweave_search_scenes",
                 "Search grounded cross-session MemScenes (session capsules) with source_turn_ids provenance and obsolete-value filtering.",
                 SceneSearchArguments, self.search_scenes),
            Tool("memweave_analyze_context_relations",
                 "Analyze cross-turn context relations: active task state, version evolution chains, entity dossiers, topic MemScenes, and two-tier conflict/prerequisite clarifications.",
                 ContextRelationsArguments, self.analyze_context_relations),
        )}

    def _scope(self, args: ScopedArguments, *, principal: AuthPrincipal | None = None) -> Scope:
        if ((self.allowed_tenants and args.tenant_id not in self.allowed_tenants)
                or (principal and not principal.allows_tenant(args.tenant_id))):
            raise TenantDenied()
        return args.scope()

    def _profile(self, profile_id: str | None) -> Profile:
        try:
            return self.profiles.resolve(profile_id)
        except KeyError as exc:
            raise ToolError("Unknown profile_id") from exc

    async def search(self, args: SearchArguments) -> dict:
        scope = self._scope(args)
        if args.joint:
            return await self._joint_search(scope, args)
        candidates, memories = await self.memory.search(
            scope, args.query, args.query_mode, args.as_of, args.slot_key, args.limit,
        )
        return await describe(self.repo, scope, {"candidates": candidates, "memories": memories}, args,
                              mode=args.query_mode, as_of=args.as_of if args.query_mode == "as_of" else None)

    async def _joint_search(self, scope: Scope, args: SearchArguments) -> dict:
        if not args.query.strip():
            _, selected = await self.memory.search(
                scope, args.query, args.query_mode, args.as_of, args.slot_key, args.limit,
            )
            ids = list(dict.fromkeys(item.source_turn_id for item in selected if can_cite_source(item, scope)))
            cutoff = args.as_of if args.query_mode == "as_of" else None
            sources = await asyncio.to_thread(self.repo.get_visible_turns, scope, ids, as_of=cutoff) if ids else []
            candidates = [memory_evidence(item, scope=scope) for item in selected]
            packet = self._joint_result(scope, candidates, selected, {turn.turn_id: turn for turn in sources}, {})
            return await describe(self.repo, scope, packet, args, mode=args.query_mode, as_of=cutoff)

        route = route_query(args.query, enable_temporal=self.memory.enable_temporal_index)
        if "query_mode" in args.model_fields_set:
            mode, as_of = args.query_mode, args.as_of if args.query_mode == "as_of" else None
        else:
            mode, as_of = route.mode, route.as_of
        visible, has_history = await asyncio.gather(
            asyncio.to_thread(self.repo.list_memories, scope, mode, as_of, args.slot_key),
            asyncio.to_thread(self.repo.has_prior_turns, scope, as_of=as_of),
        )
        candidates, selected, source_turns, pairs = await self.memory.search_joint(
            scope, args.query, mode=mode, as_of=as_of, before_seq=None, exclude_turn_ids=set(),
            limit=args.limit, has_memories=bool(visible), has_history=has_history,
            temporal_query=route.temporal_query,
        )
        if args.slot_key is not None:
            candidates = [item for item in candidates if item.kind != "memory" or item.slot_key == args.slot_key]
            eligible = {item.memory_id: item for item in visible}
            matching = [eligible[item.memory_id] for item in candidates if item.memory_id in eligible]
            remaining = args.limit - min(len(matching), args.limit)
            selected = [*matching[:args.limit], *[item for item in selected if isinstance(item, (Turn, EpisodeMatch))][:remaining]]
        packet = self._joint_result(scope, candidates, selected, source_turns, pairs)
        return await describe(self.repo, scope, packet, args, mode=mode, as_of=as_of)

    @staticmethod
    def _joint_result(
        scope: Scope, candidates: list[Evidence], selected: list[Memory | Turn | EpisodeMatch],
        source_turns: dict[str, Turn], pairs: dict[str, Turn],
    ) -> dict:
        memories = []
        turns = {}
        for item in selected:
            if isinstance(item, Memory):
                citable = can_cite_source(item, scope)
                memories.append(item if citable else item.model_dump(exclude={"source_turn_id", "source_turn_seq"}))
                sources = (source_turns.get(item.source_turn_id),) if citable else ()
            elif isinstance(item, EpisodeMatch):
                sources = item.turns
            else:
                sources = (item, pairs.get(item.turn_id))
            for turn in sources:
                if turn is not None and can_cite_source(turn, scope):
                    turns[turn.turn_id] = turn
        return {"candidates": candidates, "memories": memories, "turns": list(turns.values())}

    async def search_turns(self, args: TurnSearchArguments) -> dict:
        tail = (self.memory.semantic_tail(args.query, args.query_mode)
                if getattr(self.memory, "tail_backfill", False) else None)
        packet = await self._search_turns(args, **({"semantic_tail": tail} if tail else {}))
        scope = self._scope(args)
        packet = await describe(self.repo, scope, packet, args, mode=args.query_mode,
                                as_of=args.as_of if args.query_mode == "as_of" else None)
        if tail is not None and len(packet["turns"]) < min(4, args.limit):
            turns = packet["turns"]
            budget = self.memory.hook_token_budget

            def cost(items):
                # Charge the complete serialized records, including IDs and provenance.
                return self.count(json_text([t.model_dump(mode="json") for t in items]))

            def admit(turn, fields):
                if len(turns) >= min(4, args.limit) or len(turn.content) > 760:
                    return False
                extra = SourcedTurn(**turn.model_dump(), **fields, semantic_tail=True)
                if cost([*turns, extra]) > budget:
                    return False
                turns.append(extra)
                return True

            await tail.fill(self.repo, scope, turns, empty=not turns, room=budget - cost(turns), admit=admit)
        return packet

    async def _search_turns(self, args: TurnSearchArguments, *, semantic_tail=None) -> dict:
        scope = self._scope(args)
        if getattr(self.memory, "query_head_tail", False):
            from memweave.core.local_evidence import hook_query

            args = args.model_copy(update={"query": hook_query(args.query, head_tail=True)})
        hop = getattr(self.memory, "adaptive_hop", None)
        if getattr(self.memory, "dual_granularity", False):
            from memweave.core.dual_recall import auto_layers, layers

            at = args.as_of if args.query_mode == "as_of" else None
            trace = {} if getattr(self.memory, "listwise", None) else None
            hook_budget = getattr(self.memory, "hook_token_budget", 1250)
            if hook_budget >= 2400 and "limit" not in args.model_fields_set:
                args = args.model_copy(update={"limit": 6})
            views = None
            if getattr(self.memory, "planner", None):
                from memweave.core.local_planner import choose, collect

                views = await collect(self.memory, scope, args.query, args.query_mode, at)
            if views and not views.plan.fallback:
                (_, primary, _, _), derived = await asyncio.gather(
                    choose(self.memory, scope, views, args.query_mode, at,
                           min(args.limit, 6 if hook_budget >= 2400 else 4), trace, paired=False),
                    layers(self.memory, scope, args.query, at, views=views),
                )
            else:
                primary, derived = await asyncio.gather(
                    self._first_turns(scope, args, selector_trace=trace), layers(self.memory, scope, args.query, at),
                )
            ids = [v.turn_id for v in primary]
            inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, ids, as_of=at)
            allowed = [v for v in primary if can_cite_source(v, scope) and v.turn_id not in inactive
                       and (at is None or v.created_at <= at)]
            packet = auto_layers(derived, allowed, args.query, self.memory.evidence_dates, self.count, budget=hook_budget)
            by_id = {v.turn_id: v for v in allowed}
            turns = [by_id[e["source_turn_id"]].model_copy(update={"content": e["excerpt"]})
                     for e in packet["evidence"]]
            return {"turns": turns, **packet, **({"planner": views.diagnostics} if views else {}), **({"listwise": trace} if trace is not None else {})}
        if getattr(self.memory, "listwise", None):
            selector_trace = {}
            turns = await self._first_turns(scope, args, selector_trace=selector_trace)
            return {"turns": turns, "listwise": selector_trace}
        if hop is None:
            return {"turns": await self._first_turns(scope, args, semantic_tail=semantic_tail)}
        from memweave.core.local_hop import supplement

        args = args.model_copy(update={"limit": min(4, args.limit), "query": args.query[:600]})
        primary = await self._first_turns(scope, args)
        queries, info = await hop.plan(args.query, args.query_mode, args.as_of, primary, args.limit)
        batches = [await self._first_turns(scope, args.model_copy(update={"query": q})) for q in queries]
        combined = supplement(primary, batches, args.limit, scope, query=args.query if hop.v2 else None)
        inactive = set()
        if args.query_mode == "current" and combined:
            inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, [t.turn_id for t in combined])
        turns = [self._hook_excerpt(t, args.query) for t in combined
                 if can_cite_source(t, scope) and t.turn_id not in inactive
                 and (args.as_of is None or t.created_at <= args.as_of)]
        return {"turns": turns, "adaptive_hop": info}

    def _hook_excerpt(self, turn, query):
        from memweave.core.local_evidence import query_window

        excerpt = query_window(turn.content, query) if getattr(self.memory, "evidence_window", False) else turn.content[:760]
        return turn.model_copy(update={"content": excerpt})

    async def _first_turns(self, scope, args, *, selector_trace=None, semantic_tail=None):
        if hasattr(self.memory, "search_hook_turns"):
            options = {"selector_trace": selector_trace} if selector_trace is not None else {}
            if semantic_tail is not None:
                options["semantic_tail"] = semantic_tail
            turns = await self.memory.search_hook_turns(scope, args, **options)
            return [self._hook_excerpt(t, args.query) for t in turns]

        def scoped_turns():
            with self.repo.read_snapshot():
                rows = self.repo.search_turns_fts(
                    scope, args.query, max(40, args.limit * 4),
                    query_mode=args.query_mode, as_of=args.as_of if args.query_mode == "as_of" else None,
                )
                visible = [turn for turn in rows if can_cite_source(turn, scope)]
                if args.query_mode == "current":
                    inactive = self.repo.inactive_source_turn_ids(scope, [turn.turn_id for turn in visible])
                    visible = [turn for turn in visible if turn.turn_id not in inactive]
                if getattr(self.memory, "session_diversity", False):
                    from memweave.core.local_fusion import diverse_anchors

                    visible = diverse_anchors(args.query, visible, 2)
                if getattr(self.memory, "evidence_window", False):
                    return [self._hook_excerpt(t, args.query) for t in visible[:min(args.limit, 4)]]
                return visible[:args.limit]

        return await asyncio.to_thread(scoped_turns)

    async def get_state(self, args: ScopedArguments) -> dict:
        blocks = await asyncio.to_thread(self.repo.get_core_blocks, self._scope(args))
        state = next((block for block in blocks if block.block_type == "task_state"), None)
        return {"task_id": args.task_id, "task_state": state, "core_blocks": blocks}

    async def update_state(self, args: UpdateArguments) -> dict:
        scope = self._scope(args)
        change = state_change(
            args.slot_key, args.value, expected_version=args.expected_version,
            source_turn_id=args.source_turn_id, source_turn_seq=args.source_turn_seq,
            profile=self._profile(args.profile_id),
        )
        result = await self.memory.write(scope, change, task_state=True, created_by="explicit_tool")
        packet = await describe(self.repo, scope, {"memories": [result.memory] if result.memory else []})
        return self._verified_result(result, memory=packet["memories"][0] if result.memory else None)

    async def history(self, args: HistoryArguments) -> dict:
        logs = await asyncio.to_thread(self.repo.task_history, self._scope(args), args.slot_key)
        return {"task_id": args.task_id, "audit_logs": logs}

    async def source(self, args: SourceArguments) -> dict:
        scope = self._scope(args)
        turn = await asyncio.to_thread(self.repo.get_source_turn, scope, args.turn_id)
        if turn is None or not can_cite_source(turn, scope):
            raise ToolError("Source turn is not visible in this task.")
        packet = await describe(self.repo, scope, {"turns": [turn]}, mode="history")
        return packet["turns"][0].model_dump(mode="json")

    async def ingest(self, args: IngestArguments) -> dict:
        scope = self._scope(args)
        profile = self._profile(args.profile_id)
        fields = {
            "memory_type": args.memory_type, "slot_key": args.slot_key, "visibility": "task",
            **args.model_dump(include={"value"}, exclude_unset=True),
        }
        if args.slot_key is not None:
            fields.update(profile_fields(args.slot_key, args.value, args.memory_type, "task", profile, {}))
            if "value" not in args.model_fields_set:
                fields.pop("value")
        draft = MemoryDraft(content=args.content, expected_version=args.expected_version, **fields)
        metadata = args.model_dump(include=set(EventDetails.model_fields), exclude_unset=True)
        details = EventDetails.model_validate(metadata) if metadata else None
        event, result = await self.memory.ingest_agent_event(scope, draft, self.count(args.content), details=details)
        packet = await describe(self.repo, scope, {"turns": [event], "memories": [result.memory] if result.memory else []},
                                mode="history")
        return self._verified_result(result, source_turn=packet["turns"][0],
                                     memory=packet["memories"][0] if result.memory else None,
                                     **({"idempotent_replay": True} if result.idempotent_replay else {}))

    def _fit_text(self, text: str, max_tokens: int) -> str:
        if max_tokens <= 0 or not text:
            return ""
        if self.count(text) <= max_tokens:
            return text
        lo, hi = 0, len(text)
        best = ""
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = text[:mid].rstrip() + ("..." if mid < len(text) else "")
            if self.count(candidate) <= max_tokens:
                best = candidate
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    async def _purify_dossiers(
        self, scope: Scope, dossiers: list[EntityDossier],
    ) -> tuple[list[EntityDossier], int]:
        verified: list[EntityDossier] = []
        filtered = 0
        for dossier in dossiers:
            if not dossier.summary_json.profile_points or not dossier.source_memory_ids or not dossier.source_turn_ids:
                await asyncio.to_thread(self.repo.mark_entity_dossiers_dirty, scope, [dossier.entity_key])
                filtered += 1
                continue
            stale = await asyncio.to_thread(self.memory._is_dossier_stale, scope, dossier)
            if stale:
                await asyncio.to_thread(self.repo.mark_entity_dossiers_dirty, scope, [dossier.entity_key])
                filtered += 1
                continue
            verified.append(dossier)
        return verified, filtered

    async def _purify_scenes(
        self, scope: Scope, scenes: list[SessionScene],
    ) -> tuple[list[SessionScene], int]:
        verified: list[SessionScene] = []
        filtered = 0
        for scene in scenes:
            if not scene.summary_json.points or not scene.source_turn_ids:
                await asyncio.to_thread(self.repo.mark_session_scenes_dirty, scope, [scene.session_id])
                filtered += 1
                continue
            inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, scene.source_turn_ids)
            if inactive:
                await asyncio.to_thread(self.repo.mark_session_scenes_dirty, scope, [scene.session_id])
                filtered += 1
                continue
            verified.append(scene)
        return verified, filtered

    async def get_entity_dossiers(self, args: DossierArguments) -> dict:
        scope = self._scope(args)
        keys: list[str] | None = None
        if args.entity_keys:
            normalized = [normalize_entity_key(item) or item.strip().casefold() for item in args.entity_keys]
            keys = list(dict.fromkeys(key for key in normalized if key))
        elif args.query.strip():
            mentions = extract_local_entities(args.query)
            keys = list(dict.fromkeys(
                [m.norm_key for m in mentions if m.entity_type in {"person", "name"}]
                + [m.norm_key for m in mentions if m.entity_type not in {"person", "name"}]
            ))
            if not keys:
                return {"dossiers": [], "stale_filtered_count": 0}
        rows = await asyncio.to_thread(self.repo.get_entity_dossiers, scope, keys, include_dirty=False)
        verified, stale_filtered = await self._purify_dossiers(scope, rows)
        return {"dossiers": verified[:args.limit], "stale_filtered_count": stale_filtered}

    async def search_scenes(self, args: SceneSearchArguments) -> dict:
        scope = self._scope(args)
        stale_filtered = 0
        if args.query.strip():
            trace: list[EvidenceTrace] = []
            scenes = await self.memory.retrieve_session_scenes(
                scope, args.query, mode="current", max_scenes=args.limit, trace=trace,
            )
            stale_filtered += sum(1 for item in trace if item.drop_reason == "stale_scene_purged")
            if not scenes:
                raw_fts = await asyncio.to_thread(
                    self.repo.search_session_scenes_fts, scope, args.query, limit=max(args.limit * 2, 4),
                )
                scenes, extra_filtered = await self._purify_scenes(scope, raw_fts)
                stale_filtered += extra_filtered
            else:
                scenes, extra_filtered = await self._purify_scenes(scope, scenes)
                stale_filtered += extra_filtered
        else:
            raw_all = await asyncio.to_thread(self.repo.get_session_scenes, scope, None, include_dirty=False)
            scenes, extra_filtered = await self._purify_scenes(scope, raw_all)
            stale_filtered += extra_filtered
        return {"scenes": scenes[:args.limit], "stale_filtered_count": stale_filtered}

    async def recall_context(self, args: RecallContextArguments) -> dict:
        scope = self._scope(args)
        paired_render = getattr(self.memory, "paired_render", False)
        dual = getattr(self.memory, "dual_granularity", False)
        protect = paired_render and getattr(self.memory, "pair_protect", False)
        chrono = getattr(self.memory, "chrono_order", False)
        dates = (paired_render or chrono) and getattr(self.memory, "evidence_dates", False)
        hop = getattr(self.memory, "adaptive_hop", None)
        ceiling = getattr(self.memory, "context_budget", 1800)
        if hasattr(self.memory, "search_hook_turns") or paired_render or chrono or hop is not None or ceiling != 1800:
            cap = 12 if ceiling >= 3200 else 8
            requested = args.token_budget if "token_budget" in args.model_fields_set else ceiling
            if getattr(self.memory, "elastic_l3", False) and min(ceiling, requested) >= 3200:
                cap = 30
            args = args.model_copy(update={
                "limit": min(cap, args.limit) if "limit" in args.model_fields_set else cap,
                "token_budget": min(ceiling, args.token_budget) if "token_budget" in args.model_fields_set else ceiling,
            })
        route_text = args.query
        if dual and args.query_mode is None:
            from memweave.core.dual_recall import summary_instruction

            route_text = summary_instruction(route_text)
        route = route_query(route_text, enable_temporal=self.memory.enable_temporal_index)
        if args.query_mode is not None:
            mode: QueryMode = args.query_mode
            as_of = args.as_of if args.query_mode == "as_of" else None
        else:
            mode, as_of = route.mode, route.as_of

        views = None
        if getattr(self.memory, "planner", None):
            from memweave.core.local_planner import GLOBAL, choose, collect

            views = await collect(self.memory, scope, args.query, mode, as_of, scenes=args.include_scenes)
        planned = views if views and not views.plan.fallback else None

        async def read_state():
            if dual or mode == "as_of" or not args.include_task_state:
                return None  # L0 has no historical versions.
            blocks = await asyncio.to_thread(self.repo.get_core_blocks, scope)
            return next((block for block in blocks if block.block_type == "task_state"), None)

        async def structured():
            if dual:
                from memweave.core.dual_recall import layers

                return await layers(self.memory, scope, args.query, as_of, scenes=args.include_scenes, views=planned)
            return await asyncio.to_thread(self.repo.list_memories, scope, mode, as_of)

        task_state, visible, has_history = await asyncio.gather(
            read_state(), structured(),
            asyncio.to_thread(self.repo.has_prior_turns, scope, as_of=as_of),
        )

        trace: list[EvidenceTrace] = []
        batched_scenes: list[SessionScene] = []
        want_scenes = not dual and args.include_scenes and mode == "current" and as_of is None and self.memory.enable_session_scenes
        selector_trace = {} if getattr(self.memory, "listwise", None) else None
        elastic = getattr(self.memory, "elastic_l3", False) and args.token_budget >= 3200
        neighbors = getattr(self.memory, "session_neighbors", False)
        backseed = dual and getattr(self.memory, "derived_backseed", False)
        queue = None
        if elastic or neighbors or backseed:
            from memweave.core.elastic_context import ContextQueue, backseed_ids

            seeds = backseed_ids(visible, planned.plan.queries if planned else [args.query]) if backseed else ()
            if elastic or neighbors or seeds:
                queue = ContextQueue(elastic, neighbors, seeds)
                protect = True
        queue_args = {"context_queue": queue} if queue else {}
        tail = (self.memory.semantic_tail(args.query, mode)
                if getattr(self.memory, "tail_backfill", False) else None)
        if tail is not None:
            queue_args["semantic_tail"] = tail
        if planned:
            candidates, selected, source_turns, pairs = await choose(
                self.memory, scope, planned, mode, as_of, args.limit, selector_trace, paired=True, **queue_args,
            )
        else:
            candidates, selected, source_turns, pairs = await self.memory.search_joint(
                scope, args.query, mode=mode, as_of=as_of, before_seq=None, exclude_turn_ids=set(),
                limit=args.limit, has_memories=not dual and bool(visible), has_history=has_history, **queue_args,
                temporal_query=route.temporal_query, trace=trace,
                **({"turns_only": True} if dual else {}),
                scenes_out=batched_scenes if want_scenes else None,
                **({"selector_trace": selector_trace} if selector_trace is not None else {}),
            )
        hop_info = {"listwise": selector_trace} if selector_trace is not None else {}
        if views:
            hop_info["planner"] = views.diagnostics
        if dual or planned:
            hop = None
        if hop is not None:
            from memweave.core.local_hop import supplement

            queries, info = await hop.plan(args.query, mode, as_of, selected, args.limit)
            hop_info["adaptive_hop"] = info
            batches = []
            for query in queries:
                _, more, sources, neighbors = await self.memory.search_joint(
                    scope, query, mode=mode, as_of=as_of, before_seq=None, exclude_turn_ids=set(),
                    limit=args.limit, has_memories=bool(visible), has_history=has_history,
                    temporal_query=route.temporal_query, trace=[],
                )
                batches.append(more)
                for key, value in sources.items():
                    source_turns.setdefault(key, value)
                for key, value in neighbors.items():
                    pairs.setdefault(key, value)
            selected = supplement(selected, batches, args.limit, scope, query=args.query if hop.v2 else None)
        priorities = None
        if queue and queue.priority is not None:
            priorities = {id(item) for item in selected[:queue.priority]}
        elif selector_trace and not selector_trace.get("fallback_reason") and "priority_count" in selector_trace:
            priorities = {id(item) for item in selected[:selector_trace["priority_count"]]}
        top1_score = max(
            (item.rerank_score for item in candidates
             if item.rerank_score is not None and isfinite(item.rerank_score)),
            default=0.0,
        )

        dossiers: list[EntityDossier] = []
        obsolete_filtered = sum(
            1 for item in trace if item.drop_reason in {"stale_dossier_purged", "stale_scene_purged", "inactive_turn"}
        )
        if not dual and args.include_dossiers and mode == "current" and as_of is None and self.memory.enable_entity_dossiers:
            dossiers = await self.memory.retrieve_entity_dossiers(
                scope, args.query, mode=mode, as_of=as_of, trace=trace,
            )
            obsolete_filtered = sum(
                1 for item in trace if item.drop_reason in {"stale_dossier_purged", "stale_scene_purged", "inactive_turn"}
            )
            dossiers, extra_d = await self._purify_dossiers(scope, dossiers)
            obsolete_filtered += extra_d

        scenes: list[SessionScene] = []
        if want_scenes:
            raw_scenes = list(batched_scenes)
            if not raw_scenes:
                raw_scenes = await self.memory.retrieve_session_scenes(
                    scope, args.query, mode=mode, as_of=as_of, top1_score=top1_score, max_scenes=1, trace=trace,
                )
            purified_scenes, extra_s = await self._purify_scenes(scope, raw_scenes)
            obsolete_filtered += extra_s
            if purified_scenes and (not dossiers or top1_score < 0.78):
                scenes = purified_scenes[:1]

        # Recheck every attached source, including pairs, after retrieval and
        # before rendering either the markdown or the structured citations.
        attached_ids = set(source_turns)
        for item in selected:
            if isinstance(item, Turn):
                attached_ids.add(item.turn_id)
                if item.turn_id in pairs:
                    attached_ids.add(pairs[item.turn_id].turn_id)
            elif isinstance(item, EpisodeMatch):
                attached_ids.update(t.turn_id for t in item.turns)
        inactive = set()
        if queue:
            attached_ids.update(t.turn_id for group in queue.context.values() for t in group)
        if (queue or dual or mode == "current" or selector_trace is not None) and attached_ids:
            opts = {"as_of": as_of} if as_of else {}
            inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, list(attached_ids), **opts)
            obsolete_filtered += len(inactive)

        def eligible(turn: Turn) -> bool:
            return (can_cite_source(turn, scope) and turn.turn_id not in inactive
                    and (as_of is None or turn.created_at <= as_of))

        # Assemble bounded L0-L3 context_markdown within args.token_budget
        budget = args.token_budget
        sections: list[str] = []
        used_tokens = 0

        def try_append_section(heading: str, lines: list[str], *, section_cap: int | None = None,
                               keep_citations: bool = False) -> list[int]:
            nonlocal used_tokens
            if not lines or used_tokens >= budget:
                return []
            remaining = budget - used_tokens
            if section_cap is not None:
                remaining = min(remaining, section_cap)
            header = f"## {heading}\n"
            header_tok = self.count(header)
            if header_tok + 4 > remaining:
                return []
            kept_lines: list[str] = []
            kept_indices: list[int] = []
            block_text = header
            for idx, line in enumerate(lines):
                candidate = block_text + line + "\n"
                if self.count(candidate) <= remaining:
                    block_text = candidate
                    kept_lines.append(line)
                    kept_indices.append(idx)
                elif not kept_lines:
                    suffix = ""
                    if keep_citations and evidence_items[idx][1]:
                        item, linked = evidence_items[idx]
                        if isinstance(item, (Memory, Turn)):
                            suffix = f" [turn:{linked[0].turn_id}]"
                        else:
                            suffix = f" [turns:{','.join(t.turn_id for t in linked[:3])}]"
                        line = line.removesuffix(suffix)
                    fitted = self._fit_text(line, remaining - header_tok - self.count(suffix) - 2)
                    if fitted and suffix:
                        fitted += suffix
                        if self.count(header + fitted + "\n") > remaining:
                            fitted = ""
                    if fitted:
                        block_text = header + fitted + "\n"
                        kept_lines.append(fitted)
                        kept_indices.append(idx)
                    break
                else:
                    break
            if not kept_lines:
                return []
            sections.append(block_text.rstrip())
            used_tokens = self.count("\n\n".join(sections))
            return kept_indices

        # L0: Task State
        derived_facts, derived_scenes = [], []
        if dual:
            from memweave.core.dual_recall import mcp_layers

            sections, (derived_facts, derived_scenes), charges = mcp_layers(
                visible, dates, budget, self.count, expanded=ceiling != 1800,
                prefer_global=bool(planned and planned.plan.intent in GLOBAL),
            )
            hop_info["layer_tokens"] = charges
            used_tokens = self.count("\n\n".join(sections))

        included_task_state = None
        if args.include_task_state and task_state is not None and task_state.content_json:
            state_lines = [
                f"- {slot}: {json_text(val)}" for slot, val in sorted(task_state.content_json.items())
            ]
            if try_append_section("Task State (L0)", state_lines, section_cap=max(120, budget // 4)):
                included_task_state = task_state

        # Reserve modest room for dossiers & scenes so primary evidence doesn't starve them
        reserve_extra = (min(260, budget // 4) if dossiers else 0) + (min(180, budget // 5) if scenes else 0)
        evidence_cap = max(120, budget - used_tokens - reserve_extra)
        if dates:
            from memweave.core.local_evidence import DATE_HINT
            from memweave.core.paired_render import date_tag

        evidence_lines: list[str] = []
        if chrono:
            from memweave.core.paired_render import sequence_tag

        evidence_items: list[tuple[Memory | Turn | EpisodeMatch, list[Turn]]] = []
        for item in selected:
            if isinstance(item, Memory):
                citable = can_cite_source(item, scope)
                src = source_turns.get(item.source_turn_id) if citable else None
                if (hop is not None or paired_render or chrono) and citable and (src is None or not eligible(src)):
                    continue
                cite = f" [turn:{item.source_turn_id} #{item.source_turn_seq}]" if citable else ""
                slot_prefix = f"[{item.memory_type}:{item.slot_key}] " if item.slot_key else f"[{item.memory_type}] "
                tag = date_tag(src) if dates and citable else ""
                if chrono and citable:
                    tag = sequence_tag(src, dates)
                if (dates or chrono) and citable:
                    cite = f" [turn:{item.source_turn_id}]"
                evidence_lines.append(f"- {tag}{slot_prefix}{item.content}{cite}")
                evidence_items.append((item, [src] if src is not None and eligible(src) else []))
            elif isinstance(item, EpisodeMatch):
                citable_turns = [t for t in item.turns if eligible(t)]
                if not citable_turns:
                    continue
                cite = f" [turns:{','.join(t.turn_id for t in citable_turns[:3])}]"
                if chrono:
                    citable_turns.sort(key=lambda t: t.turn_seq)
                excerpt = "\n\n".join((sequence_tag(t, dates) if chrono else date_tag(t) if dates else "")
                                        + t.content for t in citable_turns)
                evidence_lines.append(f"- [episode] {excerpt}{cite}")
                evidence_items.append((item, citable_turns))
            elif isinstance(item, Turn):
                if not eligible(item):
                    continue
                cite = f" [turn:{item.turn_id} #{item.turn_seq}]"
                tag = date_tag(item) if dates else ""
                if dates:
                    cite = f" [turn:{item.turn_id}]"
                evidence_lines.append(f"- {tag}[{item.role}] {item.content}{cite}")
                paired = pairs.get(item.turn_id)
                attached = [item]
                if (paired is not None and eligible(paired) and paired.session_id == item.session_id
                        and (not chrono or paired_render)):
                    attached.append(paired)
                evidence_items.append((item, attached))

        evidence_index = len(sections)
        # Charge a multi-day hint before fitting the primary records. Neighbors are
        # accepted only when the complete rendered packet (including hint) fits.
        hint_reserve = 0
        if dates and len({date_tag(t) for item, linked in evidence_items
                          for t in (linked[:1] if isinstance(item, Turn) else linked) if date_tag(t)}) > 1:
            hint_reserve = self.count(DATE_HINT + "\n") + 2
        packed_ids = set()
        context = {}
        if queue and queue.context:
            from memweave.core.local_fusion import _conflicts

            anchors = [t for t, _ in evidence_items if isinstance(t, Turn)]
            related = [t for group in queue.context.values() for t in group if eligible(t)]
            blocked = _conflicts(args.query, [*anchors, *related])
            context = {a.turn_id: [t for t in queue.context.get(a.turn_id, ())
                                   if t.session_id == a.session_id and eligible(t) and id(t) not in blocked]
                       for a in anchors if a.turn_id not in pairs}
        if protect or chrono:
            from memweave.core.paired_render import protected_section

            section, kept_ev_indices = protected_section(
                sections, evidence_lines, evidence_items, args.query, budget - reserve_extra, self.count, dates=dates,
                chrono_order=chrono, protect=protect, packed_ids=packed_ids,
                priority_count=(sum(id(item) in priorities for item, _ in evidence_items)
                                if priorities is not None else None),
                diagnostics=hop_info.setdefault("packing", {}) if protect else None,
                **({"context": context, "protect_primary": True} if queue else {}),
            )
            if section:
                sections.append(section)
                used_tokens = self.count("\n\n".join(sections))
        else:
            kept_ev_indices = try_append_section("Grounded Evidence (L3)", evidence_lines,
                                                 section_cap=evidence_cap - hint_reserve, keep_citations=dates)
            used_tokens += hint_reserve
        packed_memories = [v.item for v in derived_facts]
        packed_turns: dict[str, Turn] = {
            t.turn_id: t for v in (*derived_facts, *derived_scenes) for t in v.sources
        }
        for idx in kept_ev_indices:
            item, attached_turns = evidence_items[idx]
            if isinstance(item, Memory):
                citable = can_cite_source(item, scope)
                packed_memories.append(
                    item if citable else item.model_dump(exclude={"source_turn_id", "source_turn_seq"})
                )
            for turn in attached_turns:
                if not protect or turn.turn_id in packed_ids:
                    packed_turns[turn.turn_id] = turn

        for group in context.values():
            for turn in group:
                if turn.turn_id in packed_ids:
                    packed_turns[turn.turn_id] = turn

        # Entity Dossiers (L3 grounded profile)
        packed_dossiers: list[EntityDossier] = []
        if dossiers:
            dossier_lines = []
            for d in dossiers:
                pts = "; ".join(pt.text for pt in d.summary_json.profile_points)
                cite = f" [turns:{','.join(d.source_turn_ids[:4])}]" if d.source_turn_ids else ""
                dossier_lines.append(f"- **{d.entity_name}**: {pts}{cite}")
            kept_d = try_append_section("Entity Dossiers", dossier_lines, section_cap=min(300, max(160, budget // 4)))
            packed_dossiers = [dossiers[idx] for idx in kept_d]

        # Session Scenes (L3 MemScene capsule)
        packed_scenes: list[SessionScene] = [v.item for v in derived_scenes]
        if scenes:
            scene_lines = []
            for s in scenes:
                pts = "; ".join(pt.text for pt in s.summary_json.points)
                date_tag = f" ({s.session_date})" if s.session_date else ""
                cite = f" [turns:{','.join(s.source_turn_ids[:4])}]" if s.source_turn_ids else ""
                scene_lines.append(f"- **{s.title}**{date_tag}: {pts}{cite}")
            kept_s = try_append_section("Session Scene", scene_lines, section_cap=min(220, max(140, budget // 5)))
            packed_scenes = [scenes[idx] for idx in kept_s]

        context_markdown = "\n\n".join(sections)
        if paired_render and not (protect or chrono):
            from memweave.core.paired_render import render_pairs

            context_markdown = render_pairs(
                sections, evidence_index, evidence_lines, evidence_items, kept_ev_indices, budget, self.count, dates=dates,
            )
        if self.count(context_markdown) > budget:
            context_markdown = self._fit_text(context_markdown, budget)
        token_count = self.count(context_markdown)

        citations = [
            {
                "turn_id": turn.turn_id,
                "turn_seq": turn.turn_seq,
                "session_id": turn.session_id,
                "role": turn.role,
                "snippet": turn.content[:200],
            }
            for turn in sorted(packed_turns.values(), key=lambda t: t.turn_seq)
        ]

        packet = await describe(self.repo, scope, {
            "query_mode": mode,
            "as_of": as_of,
            "token_budget": budget,
            "token_count": token_count,
            "context_markdown": context_markdown,
            "task_state": included_task_state,
            "memories": packed_memories,
            "turns": list(packed_turns.values()),
            "dossiers": packed_dossiers,
            "scenes": packed_scenes,
            "citations": citations,
            "obsolete_filtered_count": obsolete_filtered,
            **hop_info,
        }, args, mode=mode, as_of=as_of, counter=self.count, fit=self._fit_text)
        if tail is not None:
            await self._append_semantic_tail(scope, tail, packet, dates)
        return packet

    async def _append_semantic_tail(self, scope, tail, packet, dates):
        """Keep the final, warning-inclusive packet as a byte-for-byte prefix."""
        from memweave.core.paired_render import sequence_tag

        prefix = packet["context_markdown"]
        heading = ("\n\n" if prefix else "") + "## Additional Evidence (L3, by relevance)"
        budget = packet["token_budget"]
        empty = not any(packet[k] for k in ("turns", "memories", "dossiers", "scenes"))

        def admit(turn, fields):
            text = packet["context_markdown"]
            if text == prefix:
                text += heading
            text += f"\n- {sequence_tag(turn, dates)}[{turn.role}] {turn.content} [turn:{turn.turn_id}]"
            cost = self.count(text)
            if cost > budget:
                return False
            packet["turns"].append(SourcedTurn(**turn.model_dump(), **fields))
            packet["citations"].append(dict(turn_id=turn.turn_id, turn_seq=turn.turn_seq,
                                             session_id=turn.session_id, role=turn.role, snippet=turn.content[:200]))
            packet.update(context_markdown=text, token_count=cost)
            return True

        await tail.fill(self.repo, scope, packet["turns"], empty=empty,
                        room=budget - packet["token_count"], admit=admit)

    async def analyze_context_relations(self, args: ContextRelationsArguments) -> dict:
        scope = self._scope(args)
        profile = self._profile(args.profile_id)
        blocks, active_memories, history_memories = await asyncio.gather(
            asyncio.to_thread(self.repo.get_core_blocks, scope),
            asyncio.to_thread(self.repo.list_memories, scope, "current"),
            asyncio.to_thread(self.repo.list_memories, scope, "history"),
        )
        enable_semantic = (
            self.enable_semantic_conflict_check
            if args.enable_semantic_check is None
            else args.enable_semantic_check
        )
        clarification = await self.clarification_engine.analyze(
            args.query,
            profile,
            active_memories,
            blocks,
            history_memories=history_memories,
            enable_semantic=enable_semantic,
            include_missing_prerequisites=bool(args.query.strip()),
        )
        clarification = await asyncio.to_thread(verify_clarification_sources, self.repo, scope, clarification)
        version_chains = build_version_chains(history_memories, profile)

        dossiers: list[EntityDossier] = []
        if args.include_dossiers:
            dossiers_res = await self.get_entity_dossiers(
                DossierArguments(**scope.model_dump(), query=args.query, limit=args.limit),
            )
            dossiers = dossiers_res["dossiers"]

        scenes: list[SessionScene] = []
        if args.include_scenes:
            raw_scenes = await asyncio.to_thread(self.repo.get_session_scenes, scope, None, include_dirty=False)
            scenes, _ = await self._purify_scenes(scope, raw_scenes)
            scenes = scenes[: args.limit]

        task_state = next((b for b in blocks if b.block_type == "task_state"), None)
        active_by_slot = {}
        for mem in active_memories:
            if mem.slot_key:
                canonical = profile.canonical_slot(mem.slot_key)
                prev = active_by_slot.get(canonical)
                if prev is None or mem.source_turn_seq >= prev.source_turn_seq:
                    active_by_slot[canonical] = mem
        active_state_items = [
            {
                "slot_key": slot,
                "label": profile.recommended_slots.get(slot, slot),
                "value": mem.value if mem.value is not None else mem.content,
                "content": mem.content,
                "version": mem.version,
                "source_turn_id": mem.source_turn_id if can_cite_source(mem, scope) else None,
                "source_turn_seq": mem.source_turn_seq if can_cite_source(mem, scope) else None,
            }
            for slot, mem in sorted(active_by_slot.items())
        ]
        conflict_count = sum(
            1 for item in clarification.items
            if item.kind in {"slot_conflict", "value_conflict", "semantic_conflict", "version_ambiguity"}
        )
        missing_count = sum(1 for item in clarification.items if item.kind == "missing_prerequisite")
        topic_scene_count = sum(1 for sc in scenes if is_topic_scene(sc))
        return {
            "profile_id": profile.id,
            "profile_label": profile.label,
            "proactive_clarification": profile.proactive_clarification,
            "task_state": task_state,
            "active_state": active_state_items,
            "version_chains": version_chains,
            "dossiers": dossiers,
            "scenes": scenes,
            "clarification": clarification,
            "summary": {
                "active_slots": len(active_state_items),
                "evolving_slots": len(version_chains),
                "conflict_count": conflict_count,
                "missing_prerequisite_count": missing_count,
                "dossier_count": len(dossiers),
                "scene_count": len(scenes),
                "topic_scene_count": topic_scene_count,
            },
        }

    @staticmethod
    def _verified_result(result: MemoryWriteResult, **fields) -> dict:
        body = {**result.model_dump(mode="json"), **fields}
        if result.audit.action == "REJECTED_STALE":
            raise ToolError(result.audit.reason, body)
        return body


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


class MCPStdio:
    def __init__(self, tools: MemoryTools, version: str):
        self.handler = MCPHandler(tools, version)
        self.legacy_version: str | None = None
        self.legacy_initialized = False

    async def dispatch(self, method: str, params: dict) -> dict:
        result, _ = await self.handler.dispatch(
            method, params, legacy_version=self.legacy_version if self.legacy_initialized else None,
            already_initialized=self.legacy_version is not None,
        )
        if method == "initialize":
            self.legacy_version = result["protocolVersion"]
        return result

    async def serve(self, source: BinaryIO, output: BinaryIO) -> None:
        pending: dict[str | int, asyncio.Task[None]] = {}

        async def respond(request_id, method, params):
            try:
                result = await self.dispatch(method, params)
                frame = {"jsonrpc": "2.0", "id": request_id, "result": result}
            except RPCError as exc:
                frame = error_frame(request_id, exc.code, exc.message, exc.data)
            except Exception:
                logger.exception("MCP request failed")
                frame = error_frame(request_id, -32603, "Internal server error.")
            write_frame(output, frame)

        try:
            while line := await asyncio.to_thread(source.readline, MAX_FRAME + 1):
                if len(line) > MAX_FRAME:
                    write_frame(output, error_frame(None, -32700, "Request exceeds the stdio frame limit."))
                    break
                try:
                    request_id, method, params = decode_frame(line)
                except RPCError as exc:
                    write_frame(output, error_frame(None, exc.code, exc.message, exc.data))
                    continue
                if not isinstance(params, dict):
                    if request_id is not None:
                        write_frame(output, error_frame(request_id, -32602, "Params must be an object."))
                    continue
                if request_id is None:
                    if method == "notifications/initialized" and self.legacy_version:
                        self.legacy_initialized = True
                    elif method == "notifications/cancelled":
                        cancelled_id = params.get("requestId")
                        if type(cancelled_id) in {str, int} and cancelled_id in pending:
                            pending[cancelled_id].cancel()
                    continue
                if request_id in pending:
                    write_frame(output, error_frame(request_id, -32600, "Duplicate in-flight request ID."))
                elif method in {"tools/call", "resources/read"}:
                    if len(pending) >= MAX_PENDING:
                        write_frame(output, error_frame(request_id, -32603, "Too many in-flight tool calls."))
                        continue
                    task = asyncio.create_task(respond(request_id, method, params))
                    pending[request_id] = task
                    task.add_done_callback(lambda finished, key=request_id: pending.pop(key, None))
                else:
                    await respond(request_id, method, params)
        finally:
            tasks = list(pending.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class MCPHttpProxy:
    """Lightweight lock-free stdio-to-HTTP bridge for a persistent MemWeave server."""

    def __init__(
        self, server_url: str, *, api_key: str = "", timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ):
        base = server_url.rstrip("/")
        self.endpoint = base if base.endswith("/mcp") else f"{base}/mcp"
        self.api_key = api_key.strip()
        self.timeout = timeout
        self._injected_client = client
        self.protocol_version: str | None = None

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    async def forward(self, raw: bytes, client: httpx.AsyncClient) -> dict | None:
        request_id, method, params = decode_frame(raw)
        headers = self._headers()
        meta = params.get("_meta") if isinstance(params, dict) else None
        if isinstance(meta, dict) and meta.get(f"{MCP_META}protocolVersion") == MODERN_VERSION:
            headers["MCP-Protocol-Version"] = MODERN_VERSION
        try:
            response = await client.post(self.endpoint, content=raw, headers=headers)
        except httpx.HTTPError as exc:
            if request_id is None:
                return None
            return error_frame(
                request_id, -32000,
                f"MemWeave server unreachable at {self.endpoint}. Start it with 'memweave' or 'docker compose up -d'.",
                {"detail": str(exc)},
            )
        if request_id is None or response.status_code == 202 or not response.content.strip():
            return None
        try:
            payload = response.json()
        except ValueError:
            return error_frame(
                request_id, -32000,
                f"Unexpected non-JSON response ({response.status_code}) from {self.endpoint}.",
            )
        if method == "initialize" and isinstance(payload, dict):
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(version := result.get("protocolVersion"), str):
                self.protocol_version = version
        return payload

    async def serve(self, source: BinaryIO, output: BinaryIO) -> None:
        owns_client = self._injected_client is None
        client = self._injected_client or httpx.AsyncClient(timeout=self.timeout)
        try:
            while line := await asyncio.to_thread(source.readline, MAX_FRAME + 1):
                if len(line) > MAX_FRAME:
                    write_frame(output, error_frame(None, -32700, "Request exceeds the stdio frame limit."))
                    break
                if not line.strip():
                    continue
                try:
                    frame = await self.forward(line, client)
                except RPCError as exc:
                    write_frame(output, error_frame(None, exc.code, exc.message, exc.data))
                    continue
                if frame is not None:
                    write_frame(output, frame)
        finally:
            if owns_client:
                await client.aclose()


async def run_stdio() -> None:
    server_url = os.environ.get("MEMWEAVE_SERVER_URL", "").strip()
    if server_url:
        from dotenv import dotenv_values

        mode = os.environ.get("MEMWEAVE_MODE") or dotenv_values(".env").get("MEMWEAVE_MODE")
        api_key = os.environ.get("MEMWEAVE_API_KEY", "")
        if mode == "local":
            url = httpx.URL(server_url)
            if url.scheme not in {"http", "https"} or url.host not in {"127.0.0.1", "::1"}:
                raise ValueError("Local mode requires a numeric loopback MEMWEAVE_SERVER_URL")
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                await MCPHttpProxy(server_url, api_key=api_key, client=client).serve(sys.stdin.buffer, sys.stdout.buffer)
        else:
            await MCPHttpProxy(server_url, api_key=api_key).serve(sys.stdin.buffer, sys.stdout.buffer)
        return

    from .app import create_app

    app = create_app(start_worker=False)
    async with app.router.lifespan_context(app):
        # Under python -m this module also exists as __main__. Bind tools here
        # so the dispatcher recognizes its own ToolError and retains audit details.
        server = MCPStdio(MemoryTools(
            app.state.memory, app.state.mcp.memory_tools.count, app.state.profiles, app.state.config.allowed_tenants,
            default_scope=app.state.config.default_scope_values,
            clarification_engine=app.state.clarification_engine,
            enable_semantic_conflict_check=app.state.config.enable_semantic_conflict_check,
        ), app.version)
        await server.serve(sys.stdin.buffer, sys.stdout.buffer)


async def run_project(args):
    """Bind both stdio transports to the same project and client identity."""
    from memweave.cli_decisions import project_state
    from memweave import project_modes
    from memweave.project_runtime import (
        discover_running_service, local_path, project_database, project_scope, runtime_directory,
    )
    from .app import create_app

    values = project_modes.environment(args.mode, args.preset)
    root = local_path(args.project or ".")
    if not root.is_dir():
        raise ValueError("Project missing")
    mode = args.mode
    path = local_path(args.db_path) if args.db_path else project_database(root, mode)
    if path.name.lower().startswith(".env"):
        raise ValueError("Invalid database")
    scope = Scope.model_validate(project_scope(root, agent_id=args.agent_id)).model_dump()
    config = project_modes.settings({
        **values, "MEMWEAVE_SQLITE_PATH": str(path),
        "QDRANT_PATH": str(runtime_directory(root) / mode / "vectors"),
        "MEMWEAVE_ALLOWED_TENANTS": scope["tenant_id"],
    })
    service = None if args.db_path else await asyncio.to_thread(discover_running_service, root, None)

    async def prepare(method, params, legacy_version):
        if not isinstance(params, dict):
            return params, None
        if method in _READ_METHODS:
            MCPHandler._modern(method, params, legacy_version)
        if method == "resources/read":
            resource = resources.parse_resource_uri(params.get("uri"), scope, project_bound=True)
            meta = params.get("_meta", {})
            if resource.route in {"decisions/stale", "project/overview"} and resources.REPO_KEY not in meta:
                state = await asyncio.to_thread(project_state, root, path, scope)
                if state:
                    meta = {**meta, resources.REPO_KEY: state}
            resources.repo_state(meta)
            return {**params, "uri": resource.uri, "_meta": meta}, resource
        if method != "tools/call":
            return params, None
        supplied = params.get("arguments", {})
        if not isinstance(supplied, dict):
            raise RPCError(-32602, "Tool arguments must be an object.")
        if any(k != "session_id" and k in supplied and supplied[k] != v for k, v in scope.items()):
            raise RPCError(-32602, "Project scope or client identity mismatch.")
        arguments = {**scope, **supplied}
        if (params.get("name") in ("memweave_recall_context", "memweave_search_memory", "memweave_search_turns")
                and not RepoState.model_fields.keys() & arguments.keys()):
            arguments.update(await asyncio.to_thread(project_state, root, path, arguments))
        return {**params, "arguments": arguments}, None

    def decorate(method, result):
        if method == "server/discover":
            result.update(ttlMs=0, cacheScope="private")
        if method == "tools/list":
            for tool in result.get("tools", []):
                properties = tool["inputSchema"]["properties"]
                for field, value in scope.items():
                    if field in properties:
                        properties[field]["default"] = value
        return result

    if service:
        if not await asyncio.to_thread(project_modes.compatible, service, config):
            raise ValueError("Incompatible project daemon")

        class ProjectProxy(MCPHttpProxy):
            initialized = False

            async def forward(self, raw, client):
                request_id, method, params = decode_frame(raw)
                if method == "notifications/initialized" and request_id is None and self.protocol_version:
                    self.initialized = True
                if method in _READ_METHODS and request_id is None:
                    return None
                try:
                    scoped, resource = await prepare(method, params, self.protocol_version if self.initialized else None)
                    if resource:
                        scoped["uri"] = resource.scoped_uri()
                except RPCError as exc:
                    return error_frame(request_id, exc.code, exc.message, exc.data)
                if scoped is not params:
                    raw = json_text({**json.loads(raw), "params": scoped}).encode()
                response = await super().forward(raw, client)
                if response and isinstance(response.get("result"), dict):
                    if resource:
                        response["result"]["contents"][0]["uri"] = resource.uri
                    decorate(method, response["result"])
                return response

        async with httpx.AsyncClient(timeout=30, trust_env=False, follow_redirects=False) as client:
            proxy = ProjectProxy(service.base_url, api_key=service.api_key, client=client)
            await proxy.serve(sys.stdin.buffer, sys.stdout.buffer)
        return

    class ProjectStdio(MCPStdio):
        async def dispatch(self, method, params):
            scoped, _ = await prepare(method, params, self.legacy_version if self.legacy_initialized else None)
            result = await super().dispatch(method, scoped)
            return decorate(method, result)

    app = create_app(config, start_worker=False)
    async with app.router.lifespan_context(app):
        tools = MemoryTools(app.state.memory, app.state.mcp.memory_tools.count, app.state.profiles,
                            config.allowed_tenants, default_scope=scope,
                            clarification_engine=app.state.clarification_engine)
        await ProjectStdio(tools, app.version).serve(sys.stdin.buffer, sys.stdout.buffer)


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
