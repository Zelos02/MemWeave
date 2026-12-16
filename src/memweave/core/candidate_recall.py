"""Optional second pass over eligible raw sources using an explicitly supplied local reranker.

The primary and local rerankers must use comparable, higher-is-better relevance
scores. The ordinary retrieval path never sends another batch to its provider.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from itertools import islice
from math import isfinite

from memweave.llm import Reranker
from memweave.schemas import Evidence, EvidenceTrace, Turn

from .budget import turn_evidence
from .event_retrieval import EventHit, relevance
from .query_expansion import needs_entity_dossier, needs_multi_evidence_tools
from .session_recall import named_speaker, session_anchors, session_sources
from .source import _RECORDED_HEADER, is_assistant_turn

RECALL_DEPTH = 160
RECALL_BATCH = 160
RECALL_CANDIDATES = 10
RECALL_SHORTLIST = 7
_REFERRING = re.compile(r"^(?:it|this|that|they|those|these)\b|^(?:这|那|它|他们|她们)", re.I)


def _speaker(turn: Turn) -> str:
    header = _RECORDED_HEADER.match(turn.content)
    if not header:
        return ""
    name = header["speaker"].strip().casefold()
    return name if name not in {"user", "assistant"} else ""


def linked_turn(anchor: Turn, nearby: list[EventHit]) -> Turn | None:
    """Look for the speaker's antecedent or their answer across one intervening turn."""
    speaker = _speaker(anchor)
    if not speaker:
        return None
    rows = sorted((h.turn for h in nearby if h.anchor_id == anchor.turn_id
                   and h.turn.session_id == anchor.session_id), key=lambda t: t.turn_seq)
    if _REFERRING.match(_RECORDED_HEADER.sub("", anchor.content).strip()):
        before = [t for t in rows if t.turn_seq < anchor.turn_seq]
        if len(before) >= 2 and _speaker(before[-1]) != speaker and _speaker(before[-2]) == speaker:
            return before[-2]
    after = [t for t in rows if t.turn_seq > anchor.turn_seq]
    if (len(after) >= 2 and _speaker(after[0]) != speaker and _speaker(after[1]) == speaker
            and after[0].content.rstrip().endswith(("?", "？"))):
        return after[1]
    return None


async def recall_sources(
    reranker: Reranker, query: str, ranked: list[Evidence], head: list[Evidence],
    raw: dict[str, Turn], overflow: list[Evidence], hits: list[EventHit], *,
    limit: int, trace: list[EvidenceTrace] | None,
    neighbors: Callable[[Turn], Awaitable[list[EventHit]]] | None = None,
    session_windows: Callable[[list[Turn]], Awaitable[list[EventHit]]] | None = None,
) -> dict[str, str]:
    """Return each added session source's anchor, independent of trace collection."""
    covered = {k for e in ranked for k in (e.turn_id, e.paired_turn_id) if k}
    pending: dict[str, Turn] = {}
    for item in overflow:
        key = item.turn_id
        if key in raw and key not in covered and not is_assistant_turn(raw[key]):
            pending[key] = raw[key]
    for hit in hits:
        key = hit.turn.turn_id
        if key not in covered and not is_assistant_turn(hit.turn):
            pending.setdefault(key, hit.turn)
    batch = list(islice(pending.values(), RECALL_BATCH))
    if not batch:
        return {}
    scores = await reranker.rerank(query, [t.content for t in batch])
    scored = sorted(zip(batch, scores, strict=True), key=lambda pair: -pair[1])
    if any(not isfinite(value) for _, value in scored):
        raise ValueError("Non-finite secondary score")
    top = max((relevance(item) for item in head), default=0.0)
    third = min((relevance(e) for e in head[:3]), default=0)
    best, value = scored[0]
    runner_up = scored[1][1] if len(scored) > 1 else 0.0
    focused = named_speaker(best, query)
    # Keep isolated low-scoring hits out of factual answers. For an inferred
    # profile even the strongest direct evidence may have low absolute scores.
    separated = value >= max(0.001, runner_up * 1.5)
    profile = focused and needs_entity_dossier(query)
    inferred = (profile and top < 0.2 and separated and value >= third
                and not needs_multi_evidence_tools(query))
    direct = value >= 0.5 or (separated and value >= max(0.35, top / 2))
    # A pronoun may need its antecedent. Reserve a follow-up answer only
    # for weak primary evidence where the anchor itself gives a partial clue.
    referring = _REFERRING.match(_RECORDED_HEADER.sub("", best.content).strip())
    seek_context = (inferred and value < top) or (referring and profile and value >= 0.1)
    context = None
    if neighbors and separated and seek_context and value >= 0.2 * top:
        context = linked_turn(best, await neighbors(best))
    additions = {best.turn_id} if direct or inferred or context else set()
    shortlist = scored[:RECALL_CANDIDATES]
    if context and context.turn_id not in covered:
        additions.add(context.turn_id)
        if all(t.turn_id != context.turn_id for t, _ in shortlist):
            score = next((v for t, v in scored if t.turn_id == context.turn_id), None)
            shortlist = [*shortlist[:RECALL_CANDIDATES - 1], (context, score)]
    links = {}
    if session_windows and len(shortlist) == RECALL_CANDIDATES:
        extra = [t for t, _ in shortlist]
        anchors = session_anchors(query, ranked, raw, extra)
        if anchors:
            try:
                windows = await session_windows([anchor.turn for anchor in anchors])
                bridges = session_sources(query, anchors, windows, extra, covered)
            except Exception:
                logging.getLogger(__name__).warning("Session recall unavailable", exc_info=True)
                bridges = []
                if trace is not None:
                    trace.append(EvidenceTrace(stage="session_recall", drop_reason="session_recall_unavailable"))
            supported = {anchor.turn.session_id for anchor in anchors}
            room = [i for i, (t, _) in enumerate(shortlist)
                    if i >= 6 and t.turn_id not in additions and t.session_id not in supported]
            for (t, key), i in zip(bridges, reversed(room)):
                score = next((v for row, v in scored if row.turn_id == t.turn_id), None)
                shortlist[i] = (t, score)
                links[t.turn_id] = key
                if trace is not None:
                    trace.append(EvidenceTrace(stage="session_recall", disposition="observed",
                                               turn_id=t.turn_id, paired_turn_id=key, rank=i + 1))
    for rank, (turn, score) in enumerate(shortlist, 1):
        raw[turn.turn_id] = turn
        item = turn_evidence(turn, "L3").model_copy(update={"rerank_score": score})
        ranked.append(item)
        select = turn.turn_id in additions and len(head) < min(limit, RECALL_SHORTLIST)
        if select:
            head.append(item)
        if trace is not None:
            trace.append(EvidenceTrace(stage="recall_candidate", disposition="selected" if select else "observed",
                                       turn_id=turn.turn_id, rerank_score=score, rank=rank))
    return links
