"""MCP memory tool registry and handlers."""

import asyncio
from collections.abc import Mapping

from memweave.agent.chat import state_change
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
from memweave.profiles import Profile, ProfileCatalog
from memweave.schemas import (
    EntityDossier, EventDetails, Evidence, EvidenceTrace, Memory, MemoryDraft,
    MemoryWriteResult, Scope, SessionScene, Turn,
)

from . import mcp_recall
from .mcp_schemas import (
    ContextRelationsArguments, DossierArguments, HistoryArguments, IngestArguments,
    RecallContextArguments, SceneSearchArguments, ScopedArguments, SearchArguments,
    SourceArguments, TenantDenied, Tool, ToolError, TurnSearchArguments, UpdateArguments,
)
from .provenance import SourcedTurn, describe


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
        return await mcp_recall.recall_context(self, args)

    async def _append_semantic_tail(self, scope, tail, packet, dates):
        return await mcp_recall.append_semantic_tail(self, scope, tail, packet, dates)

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
