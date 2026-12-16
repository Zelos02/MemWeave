"""Request-local MCP priority boundary, source expansion and authorized preview data."""
import asyncio
from collections import Counter
from dataclasses import dataclass, field, replace

from memweave.core.budget import can_cite_source, turn_evidence
from memweave.core.local_evidence import _terms
from memweave.core.local_fusion import _conflicts
from memweave.core.local_listwise import Option
from memweave.core.source import is_assistant_turn


def backseed_ids(layers, queries):
    """Only matching facts and specifically supported scene points can nominate a turn."""
    facts, scenes = layers
    terms = [{t for _, _, t in _terms(q)} for q in queries]

    def relevant(text):
        words = {t for _, _, t in _terms(text)}
        return any(wanted and len(wanted & words) >= min(2, len(wanted)) for wanted in terms)

    ids = {}
    for fact, source in facts:
        if fact.source_turn_id == source.turn_id and relevant(fact.content):
            ids[source.turn_id] = None
    for scene, turns in scenes:
        if scene.session_id.split(":")[:2] == ["topic", "global_timeline"]:
            continue
        allowed = {t.turn_id for t in turns}
        for point in scene.summary_json.points:
            if relevant(point.text):
                ids.update(dict.fromkeys(u for u in point.source_turn_ids if u in allowed))
    return tuple(ids)[:12]


async def _allowed(repo, scope, rows, at, query, *, anchors=()):
    valid = {t.turn_id: t for t in rows if can_cite_source(t, scope) and (at is None or t.created_at <= at)}
    if not valid:
        return {}
    inactive = await asyncio.to_thread(repo.inactive_source_turn_ids, scope, list(valid), as_of=at)
    live = [v for k, v in valid.items() if k not in inactive]
    blocked = _conflicts(query, [*anchors, *live])
    return {t.turn_id: t for t in live if id(t) not in blocked}


async def adjacent(repo, scope, query, anchors, at, *, visible=None):
    """A neighboring turn is data only. It cannot authorize an anchor or another hop."""
    if not anchors:
        return {}
    nearby = await asyncio.to_thread(repo.get_adjacent_turns, scope, list(anchors),
                                     window_before=1, window_after=1, as_of=at)
    rows = [t for uid, group in nearby.items() if uid in anchors for t in group
            if t.session_id == anchors[uid].session_id and t.turn_seq != anchors[uid].turn_seq]
    allowed = await _allowed(repo, scope, rows, at, query, anchors=(visible or anchors).values())
    context = {}
    for uid, anchor in anchors.items():
        sides = {}
        for t in nearby.get(uid, ()):
            if t.turn_id not in allowed or t.session_id != anchor.session_id or t.turn_seq == anchor.turn_seq:
                continue
            side = t.turn_seq < anchor.turn_seq
            if side not in sides or abs(t.turn_seq - anchor.turn_seq) < abs(sides[side].turn_seq - anchor.turn_seq):
                sides[side] = allowed[t.turn_id]
        if sides:
            context[uid] = tuple(sorted(sides.values(), key=lambda v: v.turn_seq))
    return context


def tiers(priority, pool, limit, diverse):
    """Session quotas count anchors. Associated quotations do not create additional anchors."""
    counts, used, output = Counter(), set(), []
    for rows, cap, width in ((priority, 2, min(12, limit)), (pool, 4, min(30, limit))):
        for opt in rows:
            if len(output) >= width:
                break
            session = opt.turn.session_id
            if (diverse and counts[session] >= cap) or not used.isdisjoint(opt.identifiers):
                continue
            used.update(opt.identifiers)
            counts[session] += 1
            output.append(opt)
        if cap == 2:
            boundary = len(output)
    return output, boundary


@dataclass
class ContextQueue:
    elastic: bool
    neighbors: bool
    seeds: tuple = ()
    priority: int | None = None
    context: dict = field(default_factory=dict)

    async def select(self, memory, scope, query, mode, at, candidates, raw, head, limit, trace, *, planned=False):
        """Preserve the unplanned baseline head. Merge authorized channels for subsequent slots."""
        repo = memory.repo
        if self.seeds:
            fresh = await asyncio.to_thread(repo.get_visible_turns, scope, list(self.seeds), as_of=at)
            raw = {**raw, **{t.turn_id: t for t in fresh if t.turn_id in self.seeds}}
        visible = await _allowed(repo, scope, raw.values(), at, query)
        seeds = {uid: 1 / (60 + rank) for rank, uid in enumerate(self.seeds, 1) if uid in visible}
        ranked = {x.turn_id: x for x in candidates if x.turn_id in visible}
        # The planner has already merged all views. Newly nominated IDs have no prior channel rank.
        order = {uid: 1 / (60 + i) for i, uid in enumerate(ranked, 1)} if planned else {}
        for uid, score in seeds.items():
            row = ranked.get(uid) or turn_evidence(visible[uid], "L3")
            ranked[uid] = row.model_copy(update={"rrf_score": (row.rrf_score or 0) + score, "injected": True})
        if planned:
            keys = sorted(ranked, key=lambda uid: order.get(uid, 0) + seeds.get(uid, 0), reverse=True) if seeds else list(ranked)
        else:
            keys = sorted(ranked, key=lambda uid: ranked[uid].rrf_score or 0, reverse=True)
        first = [ev.turn_id for ev in head if ev.turn_id in visible]
        selector = getattr(memory, "listwise", None) if trace is not None else None
        if not first and not seeds and not selector and not planned:
            self.priority = 0
            return [], []
        for row in head:
            if row.turn_id in visible:
                ranked.setdefault(row.turn_id, row)
        if not planned:
            keys = list(dict.fromkeys([*first, *keys]))
        # Each pair can consume at most two ranked entries.
        capacity = min(30, selector.pool if selector else 30)
        keys = keys[:2 * capacity]
        turns = {u: visible[u] for u in keys}
        assistants = {u: t for u, t in turns.items() if is_assistant_turn(t)}
        links = await memory._preceding_users(scope, mode, at, set(), assistants)
        if hasattr(memory, "paired_options"):
            links = await memory.paired_options(scope, turns, links, at)
        safe = await _allowed(repo, scope, links.values(), at, query, anchors=turns.values())
        pairs = {}
        for uid, other in links.items():
            if uid not in turns or other.turn_id not in safe or turns[uid].session_id != other.session_id:
                continue
            user, reply = sorted((turns[uid], other), key=lambda t: t.turn_seq)
            if (user.role == "user" and not is_assistant_turn(user) and is_assistant_turn(reply)
                    and user.turn_seq < reply.turn_seq):
                pairs[uid], pairs[other.turn_id] = other, turns[uid]
        pool, used = [], set()
        for uid in keys:
            opt = Option(ranked[uid], turns[uid], pairs.get(uid))
            if used.isdisjoint(opt.identifiers):
                used.update(opt.identifiers)
                pool.append(opt)
            if len(pool) == capacity:
                break
        if self.neighbors:
            anchors = {o.turn.turn_id: o.turn for o in pool if not o.neighbor}
            nearby = await adjacent(repo, scope, query, anchors, at, visible=visible)
            pool = [replace(o, context=nearby.get(o.turn.turn_id, ())) for o in pool]
        k = min(limit, 12 if memory.context_budget >= 3200 else 8)
        main = pool[:k] if planned else [o for o in pool if o.turn.turn_id in first][:k]
        if not main and seeds:
            main = [o for o in pool if o.turn.turn_id in seeds][:k]
        ranked_pool = pool if self.elastic else [o for o in pool if o.turn.turn_id in seeds]
        if selector:
            choice = await selector.select(query, pool, k, [o.turn.turn_id for o in main], trace)
            if choice:
                main = choice[:getattr(choice, "priority_count", len(choice))]
                if not self.elastic:
                    ranked_pool = choice
        if self.elastic:
            selected, self.priority = tiers(main, ranked_pool, limit, memory.session_diversity)
        else:
            by_id = {o.turn.turn_id: o for o in [*main, *ranked_pool]}
            selected, self.priority = list(by_id.values())[:limit], len(main)
        if selector:
            trace.update(priority_count=self.priority, filled_count=len(selected) - self.priority)
        self.context = {o.turn.turn_id: o.context for o in selected if o.context}
        return [o.evidence for o in pool], selected
