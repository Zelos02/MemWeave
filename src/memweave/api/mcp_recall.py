"""Assemble budgeted MCP context and fill the remaining semantic tail."""

import asyncio
from math import isfinite

from memweave.core.budget import can_cite_source
from memweave.core.episodes import EpisodeMatch
from memweave.core.router import route_query
from memweave.llm import json_text
from memweave.schemas import EntityDossier, EvidenceTrace, Memory, QueryMode, SessionScene, Turn

from .mcp_schemas import RecallContextArguments
from .provenance import SourcedTurn, describe


async def recall_context(tools, args: RecallContextArguments) -> dict:
    scope = tools._scope(args)
    paired_render = getattr(tools.memory, "paired_render", False)
    dual = getattr(tools.memory, "dual_granularity", False)
    protect = paired_render and getattr(tools.memory, "pair_protect", False)
    chrono = getattr(tools.memory, "chrono_order", False)
    dates = (paired_render or chrono) and getattr(tools.memory, "evidence_dates", False)
    hop = getattr(tools.memory, "adaptive_hop", None)
    ceiling = getattr(tools.memory, "context_budget", 1800)
    if hasattr(tools.memory, "search_hook_turns") or paired_render or chrono or hop is not None or ceiling != 1800:
        cap = 12 if ceiling >= 3200 else 8
        requested = args.token_budget if "token_budget" in args.model_fields_set else ceiling
        if getattr(tools.memory, "elastic_l3", False) and min(ceiling, requested) >= 3200:
            cap = 30
        args = args.model_copy(update={
            "limit": min(cap, args.limit) if "limit" in args.model_fields_set else cap,
            "token_budget": min(ceiling, args.token_budget) if "token_budget" in args.model_fields_set else ceiling,
        })
    route_text = args.query
    if dual and args.query_mode is None:
        from memweave.core.dual_recall import summary_instruction

        route_text = summary_instruction(route_text)
    route = route_query(route_text, enable_temporal=tools.memory.enable_temporal_index)
    if args.query_mode is not None:
        mode: QueryMode = args.query_mode
        as_of = args.as_of if args.query_mode == "as_of" else None
    else:
        mode, as_of = route.mode, route.as_of

    views = None
    if getattr(tools.memory, "planner", None):
        from memweave.core.local_planner import GLOBAL, choose, collect

        views = await collect(tools.memory, scope, args.query, mode, as_of, scenes=args.include_scenes)
    planned = views if views and not views.plan.fallback else None

    async def read_state():
        if dual or mode == "as_of" or not args.include_task_state:
            return None  # L0 has no historical versions.
        blocks = await asyncio.to_thread(tools.repo.get_core_blocks, scope)
        return next((block for block in blocks if block.block_type == "task_state"), None)

    async def structured():
        if dual:
            from memweave.core.dual_recall import layers

            return await layers(tools.memory, scope, args.query, as_of, scenes=args.include_scenes, views=planned)
        return await asyncio.to_thread(tools.repo.list_memories, scope, mode, as_of)

    task_state, visible, has_history = await asyncio.gather(
        read_state(), structured(),
        asyncio.to_thread(tools.repo.has_prior_turns, scope, as_of=as_of),
    )

    trace: list[EvidenceTrace] = []
    batched_scenes: list[SessionScene] = []
    want_scenes = not dual and args.include_scenes and mode == "current" and as_of is None and tools.memory.enable_session_scenes
    selector_trace = {} if getattr(tools.memory, "listwise", None) else None
    elastic = getattr(tools.memory, "elastic_l3", False) and args.token_budget >= 3200
    neighbors = getattr(tools.memory, "session_neighbors", False)
    backseed = dual and getattr(tools.memory, "derived_backseed", False)
    queue = None
    if elastic or neighbors or backseed:
        from memweave.core.elastic_context import ContextQueue, backseed_ids

        seeds = backseed_ids(visible, planned.plan.queries if planned else [args.query]) if backseed else ()
        if elastic or neighbors or seeds:
            queue = ContextQueue(elastic, neighbors, seeds)
            protect = True
    queue_args = {"context_queue": queue} if queue else {}
    tail = (tools.memory.semantic_tail(args.query, mode)
            if getattr(tools.memory, "tail_backfill", False) else None)
    if tail is not None:
        queue_args["semantic_tail"] = tail
    if planned:
        candidates, selected, source_turns, pairs = await choose(
            tools.memory, scope, planned, mode, as_of, args.limit, selector_trace, paired=True, **queue_args,
        )
    else:
        candidates, selected, source_turns, pairs = await tools.memory.search_joint(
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
            _, more, sources, neighbors = await tools.memory.search_joint(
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
    if not dual and args.include_dossiers and mode == "current" and as_of is None and tools.memory.enable_entity_dossiers:
        dossiers = await tools.memory.retrieve_entity_dossiers(
            scope, args.query, mode=mode, as_of=as_of, trace=trace,
        )
        obsolete_filtered = sum(
            1 for item in trace if item.drop_reason in {"stale_dossier_purged", "stale_scene_purged", "inactive_turn"}
        )
        dossiers, extra_d = await tools._purify_dossiers(scope, dossiers)
        obsolete_filtered += extra_d

    scenes: list[SessionScene] = []
    if want_scenes:
        raw_scenes = list(batched_scenes)
        if not raw_scenes:
            raw_scenes = await tools.memory.retrieve_session_scenes(
                scope, args.query, mode=mode, as_of=as_of, top1_score=top1_score, max_scenes=1, trace=trace,
            )
        purified_scenes, extra_s = await tools._purify_scenes(scope, raw_scenes)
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
        inactive = await asyncio.to_thread(tools.repo.inactive_source_turn_ids, scope, list(attached_ids), **opts)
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
        header_tok = tools.count(header)
        if header_tok + 4 > remaining:
            return []
        kept_lines: list[str] = []
        kept_indices: list[int] = []
        block_text = header
        for idx, line in enumerate(lines):
            candidate = block_text + line + "\n"
            if tools.count(candidate) <= remaining:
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
                fitted = tools._fit_text(line, remaining - header_tok - tools.count(suffix) - 2)
                if fitted and suffix:
                    fitted += suffix
                    if tools.count(header + fitted + "\n") > remaining:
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
        used_tokens = tools.count("\n\n".join(sections))
        return kept_indices

    # L0: Task State
    derived_facts, derived_scenes = [], []
    if dual:
        from memweave.core.dual_recall import mcp_layers

        sections, (derived_facts, derived_scenes), charges = mcp_layers(
            visible, dates, budget, tools.count, expanded=ceiling != 1800,
            prefer_global=bool(planned and planned.plan.intent in GLOBAL),
        )
        hop_info["layer_tokens"] = charges
        used_tokens = tools.count("\n\n".join(sections))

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
        hint_reserve = tools.count(DATE_HINT + "\n") + 2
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
            sections, evidence_lines, evidence_items, args.query, budget - reserve_extra, tools.count, dates=dates,
            chrono_order=chrono, protect=protect, packed_ids=packed_ids,
            priority_count=(sum(id(item) in priorities for item, _ in evidence_items)
                            if priorities is not None else None),
            diagnostics=hop_info.setdefault("packing", {}) if protect else None,
            **({"context": context, "protect_primary": True} if queue else {}),
        )
        if section:
            sections.append(section)
            used_tokens = tools.count("\n\n".join(sections))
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
            sections, evidence_index, evidence_lines, evidence_items, kept_ev_indices, budget, tools.count, dates=dates,
        )
    if tools.count(context_markdown) > budget:
        context_markdown = tools._fit_text(context_markdown, budget)
    token_count = tools.count(context_markdown)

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

    packet = await describe(tools.repo, scope, {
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
    }, args, mode=mode, as_of=as_of, counter=tools.count, fit=tools._fit_text)
    if tail is not None:
        await tools._append_semantic_tail(scope, tail, packet, dates)
    return packet


async def append_semantic_tail(tools, scope, tail, packet, dates):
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
        cost = tools.count(text)
        if cost > budget:
            return False
        packet["turns"].append(SourcedTurn(**turn.model_dump(), **fields))
        packet["citations"].append(dict(turn_id=turn.turn_id, turn_seq=turn.turn_seq,
                                         session_id=turn.session_id, role=turn.role, snippet=turn.content[:200]))
        packet.update(context_markdown=text, token_count=cost)
        return True

    await tail.fill(tools.repo, scope, packet["turns"], empty=empty,
                    room=budget - packet["token_count"], admit=admit)
