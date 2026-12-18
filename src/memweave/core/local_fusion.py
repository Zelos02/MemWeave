"""Local-only selection after authority checks. No persistent query or identity state."""
import math
import re
import asyncio
from collections import Counter
from statistics import median

from memweave.llm import Reranker
from memweave.core.local_evidence import diversify_by_session
from memweave.schemas import Evidence

_SPEAKER = re.compile(
    r"^\s*(?:[【\[]([A-Za-z][\w'-]{1,31}|[\u3400-\u9fff]{2,4})[】\]]"
    r"|([\u3400-\u9fff]{2,4}?)(?=\s*(?:[：:]|说|表示|希望|选择|喜欢|偏好|负责|要求|确认|决定))"
    r"|([A-Z][a-zA-Z'-]{1,30})(?=\s*[:：]|\s+(?:says?|said|prefers?|wants?|chose|likes?|confirmed|decided)\b))"
)
_SHARED = re.compile(
    r"转述|代述|转告|据说|听说|告诉|提到|分别|两人|一起|比较|对比|以及|和|与|、"
    r"|\b(?:and|both|versus|vs|compare|reported|relayed|quoted|according to|told|together|on behalf of)\b",
    re.I,
)


def _mentions(name, text):
    if name.isascii():
        return re.search(r"(?<![a-zA-Z])" + re.escape(name) + r"(?![a-zA-Z])", text, re.I) is not None
    return name in text


def _conflicts(query, candidates):
    if _SHARED.search(query):
        return set()
    people = {}
    for item in candidates:
        match = _SPEAKER.search(item.content)
        if match:
            name = match[match.lastindex].casefold()
            if name not in {"user", "assistant", "system", "用户", "助手"}:
                people[id(item)] = name
    targets = {name for name in people.values() if _mentions(name, query)}
    if len(targets) != 1:
        return set()
    target, = targets
    return {id(item) for item in candidates if id(item) in people and people[id(item)] != target
            and not (_mentions(target, item.content) or _SHARED.search(item.content))}


class SemanticTail:
    """Request-local side channel. Only a successful whole-record fit consumes a slot."""

    def __init__(self, query):
        self.query = query
        self.scores = {}

    def collect(self, authorized):
        # Retain lexical speakers as conflict witnesses, never as dense hits.
        self.scores = {x.turn_id: x.dense_score for x in authorized if x.turn_id}

    def _visible(self, repo, scope, before_seq, exclude):
        from .budget import can_cite_source

        with repo.read_snapshot():
            rows = repo.get_visible_turns(scope, list(self.scores), before_seq=before_seq)
            turns = {t.turn_id: t for t in rows
                     if t.turn_id in self.scores and can_cite_source(t, scope)
                     and t.turn_id not in exclude and t.content.strip()
                     and (before_seq is None or t.turn_seq < before_seq)}
            blocked = repo.inactive_source_turn_ids(scope, list(turns))
            details = repo.evidence_details(scope, list(turns))
            blocked.update(details.bindings)
            blocked.update(c["turn_id"] for c in details.conflicts)
            return [t for uid, t in turns.items() if uid not in blocked], details.sources

    async def fill(self, repo, scope, existing, *, empty, room, admit, before_seq=None, exclude=()):
        """Admit receives an authorized Turn and its metadata from the same snapshot."""
        if not self.scores or room <= 0 or (not empty and room < 200):
            return
        rows, fields = await asyncio.to_thread(self._visible, repo, scope, before_seq, exclude)
        conflicts = _conflicts(self.query, [*rows, *existing])
        scores = [(self.scores[t.turn_id], t) for t in rows
                  if id(t) not in conflicts and self.scores[t.turn_id] is not None
                  and -1 <= self.scores[t.turn_id] <= 1
                  and not re.search(r"\[turns?:", t.content, re.I)]
        if len(scores) < 2:
            return
        scores.sort(key=lambda pair: pair[0], reverse=True)
        center, top = median(s for s, _ in scores), scores[0][0]
        margin, gap, slots = (.015, .025, 3) if empty else (.010, .040, 8)
        seen = {x.turn_id for x in existing}
        bodies = {" ".join(x.content.split()) for x in existing}
        sessions = Counter()
        for score, turn in scores:
            if score < .80 or score - center < margin or top - score > gap:
                break
            body = " ".join(turn.content.split())
            if turn.turn_id in seen or body in bodies or sessions[turn.session_id] >= 2:
                continue
            if admit(turn, fields.get(turn.turn_id, {})):
                sessions[turn.session_id] += 1
                bodies.add(body)
                seen.add(turn.turn_id)
                slots -= 1
                if not slots:
                    break


def split_channels(items: list[Evidence], *, bge: bool = False, v2: bool = False, strong_ids=None):
    """Calibrate on the entire authorized pool, before pairing or channel caps."""
    scores = [x.dense_score for x in items if x.dense_score is not None]
    if not scores:
        return items, []
    top, center = max(scores), median(scores)
    lexical, additions = [], []
    for item in items:
        if item.fts_rank is not None:
            if v2:
                agree = (item.dense_score is not None and item.dense_score >= .80
                         and top - item.dense_score <= .055 and (item.dense_rank or math.inf) <= 8)
                score = (item.fts_rrf or 0) + ((item.dense_rrf or 0) if agree else 0)
                lexical.append(item.model_copy(update={"rrf_score": score}))
                continue
            lexical.append(item.model_copy(update={
                "rrf_score": item.fts_rrf, "dense_score": None, "dense_rank": None, "dense_rrf": None,
            }))
            continue
        s = item.dense_score
        if s is None:
            continue
        floor, gap, margin, strong = (.50, .10, .05, .72) if bge else (.840, .035, .020, .900)
        if s >= floor and top - s <= gap and (s - center >= margin or s >= strong):
            additions.append(item)
            if v2 and strong_ids is not None and s >= strong and s - center >= margin:
                strong_ids.add((item.kind, item.memory_id or item.turn_id))
    return lexical, additions


def protect_first(items):
    """Keep the best lexical match visible even before downstream truncation."""
    for i, item in enumerate(items):
        if item.fts_rank == 1 or (item.paired_candidate and item.paired_candidate.fts_rank == 1):
            if i:
                items.insert(0, items.pop(i))
            break


def _dedup(items):
    seen = set()
    for x in items:
        if x.session_id and x.kind == "turn":
            key = (x.session_id, " ".join(x.content.split()))
            if key in seen:
                continue
            seen.add(key)
        yield x


def diverse_anchors(query, items, per_session):
    blocked = _conflicts(query, items)
    return diversify_by_session(
        (item for item in items if id(item) not in blocked), lambda x: x.session_id, max_per_session=per_session,
    )


class LocalFusion:
    def __init__(self, reranker: Reranker | None = None, *, bge: bool = False, v2: bool = False):
        self.reranker = reranker
        self.bge = bge
        self.v2 = v2 and not bge and reranker is None

    async def select(self, query, lexical, additions, *, capacity, pool, strong_ids=(), per_session=None):
        seen = {key for x in lexical for key in (x.turn_id, x.paired_turn_id) if key}
        seen_memories = {x.memory_id for x in lexical if x.memory_id}
        unique = []
        for item in sorted(additions, key=lambda x: x.dense_score, reverse=True):
            if item.turn_id in seen or item.memory_id in seen_memories:
                continue
            if item.turn_id:
                seen.add(item.turn_id)
            unique.append(item)
        conflicts = _conflicts(query, [*lexical, *unique])
        anchors = [x for x in lexical if id(x) not in conflicts]
        if per_session:
            protect_first(anchors)
            anchors = diversify_by_session(anchors, lambda item: item.session_id, max_per_session=per_session)
        if self.v2:
            protect_first(anchors)
            anchors = list(_dedup(anchors))
            candidates = [x for x in unique if id(x) not in conflicts]
            if len(anchors) >= capacity:
                # A free-slot candidate alone is insufficient to evict an existing result.
                window = anchors[:capacity]
                extra = next((x for x in candidates if (x.kind, x.memory_id or x.turn_id) in strong_ids), None)
                if extra and capacity > 1:
                    for i in range(capacity - 1, max(0, capacity - 3), -1):
                        last = window[i]
                        if (last.rrf_score or 0) <= (last.fts_rrf or 0) and not last.paired_candidate:
                            if len(list(_dedup([*window, extra]))) > len(window):
                                window[i] = extra
                            break
                return window
            slots = 2 if len(anchors) <= 1 else 1
            return list(_dedup([*anchors, *candidates]))[:min(capacity, len(anchors) + slots)]
        slots = max(0, min(capacity - len(anchors), 2 if len(anchors) <= 1 else 1))
        extra = [x for x in unique if id(x) not in conflicts][:slots]
        if self.reranker is None or not (anchors or extra):
            return [*anchors, *extra]
        batch = [*anchors, *extra][:pool]
        scores = await self.reranker.rerank(query, [x.content for x in batch])
        if len(scores) != len(batch) or not all(math.isfinite(s) for s in scores):
            raise ValueError("Invalid local reranker scores")
        keep = []
        for i, (item, score) in enumerate(zip(batch, scores, strict=True)):
            if score >= .15:
                tier = 2 if i >= len(anchors) else (0 if i == 0 else 1)
                keep.append((tier, -score, item.model_copy(update={"rerank_score": score})))
        keep.sort(key=lambda row: row[:2])
        return [x for _, _, x in keep]
