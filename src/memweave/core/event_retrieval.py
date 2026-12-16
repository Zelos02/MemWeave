"""Bounded second pass over same-session turns before the archive shortlist is cut."""

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from memweave.schemas import Evidence, EvidenceTrace, QueryMode, Scope, Turn
from memweave.storage.base import StorageRepository

from .budget import can_cite_source, turn_evidence
from .query_expansion import needs_entity_dossier, needs_multi_evidence_tools
from .source import _RECORDED_HEADER, is_assistant_turn

EVENT_ANCHORS = 16
EVENT_RADIUS = 4
EVENT_CANDIDATES = 24
EVENT_SHORTLIST = 5
_BROAD = re.compile(
    r"\b(?:order of|in common|both|earliest|most recently|would|might|recommend\w*|suggest\w*|tips)\b"
    r"|排序|顺序|共同|分别|最早|可能|推荐|建议", re.I,
)
_QUESTION = re.compile(r"[?？]|\b(?:how|when|what|which|who|where|why)\b|谁|哪里|什么|怎么|如何|哪天|多少", re.I)
_CAPTION = re.compile(r"\[Shared image caption:[^\]\r\n]*\]", re.I)


def relevance(item: Evidence) -> float:
    """The user utterance can carry the fact even when its paired reply scores poorly."""
    return max((entry.rerank_score for entry in (item, item.paired_candidate)
                if entry and entry.rerank_score is not None and isfinite(entry.rerank_score)), default=0.0)


def broad_query(query: str) -> bool:
    return needs_multi_evidence_tools(query) or needs_entity_dossier(query) or bool(_BROAD.search(query))


def needs_events(query: str, top: float, broad: bool) -> bool:
    return broad or (top < 0.90 and bool(_QUESTION.search(query)))


@dataclass(frozen=True)
class EventHit:
    turn: Turn
    anchor_id: str
    weight: float
    named_reply: bool = False


def session_hits(
    repo: StorageRepository, scope: Scope, ranked: list[Evidence], raw: dict[str, Turn], query: str,
    mode: QueryMode, as_of: datetime | None, before_seq: int | None, excluded: set[str],
    overlap: Callable[[str], float], *, radius: int = EVENT_RADIUS, max_anchors: int = EVENT_ANCHORS,
) -> list[EventHit]:
    """Use a single batched window read. No follow-up provider calls or new embeddings."""
    anchors = {}
    for item in ranked:
        if item.kind != "turn" or item.turn_id not in raw or item.turn_id in excluded:
            continue
        turn = raw[item.turn_id]
        if can_cite_source(turn, scope) and (before_seq is None or turn.turn_seq < before_seq) and (
            as_of is None or turn.created_at <= as_of
        ):
            anchors[turn.turn_id] = turn
        if len(anchors) == max_anchors:
            break
    if not anchors:
        return []
    with repo.read_snapshot():
        windows = repo.get_adjacent_turns(scope, list(anchors), window=radius,
                                          before_seq=before_seq, as_of=as_of)
        ids = set(anchors)
        for key, rows in windows.items():
            if key in anchors:
                ids.update(t.turn_id for t in rows if can_cite_source(t, scope))
        inactive = repo.inactive_source_turn_ids(scope, list(ids)) if mode == "current" else set()
    best: dict[str, EventHit] = {}
    support = defaultdict(int)
    question_speakers: dict[str, str] = {}
    for rank, (key, anchor) in enumerate(anchors.items(), 1):
        if key in inactive:
            continue
        rows = windows.get(key, [])
        header = _RECORDED_HEADER.match(anchor.content)
        question = rank <= EVENT_SHORTLIST and _CAPTION.sub("", anchor.content).rstrip().endswith(("?", "？"))
        before = [t for t in rows if t.turn_seq < anchor.turn_seq]
        after = [t for t in rows if t.turn_seq > anchor.turn_seq]
        for forward, side in ((False, before[::-1]), (True, after)):
            for distance, turn in enumerate(side[:radius], 1):
                if (turn.turn_id in excluded or turn.turn_id in inactive or not can_cite_source(turn, scope)
                        or turn.session_id != anchor.session_id or not turn.content.strip()
                        or (before_seq is not None and turn.turn_seq >= before_seq)
                        or (as_of is not None and turn.created_at > as_of) or is_assistant_turn(turn)):
                    continue
                body = _RECORDED_HEADER.sub("", turn.content).strip()
                if not body:
                    continue
                # Short answers and pronouns are weak standalone matches. Give them
                # credit for the question they answer, retaining their own source ID.
                reply = forward and distance == 1 and anchor.content.rstrip().endswith(("?", "？"))
                if question and header and forward and distance == 1:
                    question_speakers[turn.turn_id] = header["speaker"].strip().casefold()
                # A very short answer may follow a multi-topic message even
                # when the matching question is not its last sentence.
                direct = rank == 1 and forward and distance == 1 and not is_assistant_turn(anchor)
                strength = (1.0 + 0.8 * reply + 0.6 * direct) / ((rank + 1) ** 0.5 * distance)
                support[turn.turn_id] += 1
                if turn.turn_id not in best or strength > best[turn.turn_id].weight:
                    best[turn.turn_id] = EventHit(turn, key, strength)
    hits = []
    for key, hit in best.items():
        body = hit.turn.content
        header = _RECORDED_HEADER.match(body)
        named = named_reply = False
        if header:
            body = body[header.end():].strip()
            speaker = header['speaker'].strip().casefold()
            named = bool(speaker and speaker not in {'user', 'assistant'} and speaker in query.casefold())
            if named and key in question_speakers and question_speakers[key] != speaker:
                named_reply = not speaker.isascii() or bool(
                    re.search(r"(?<![a-z0-9])" + re.escape(speaker) + r"(?![a-z0-9])", query.casefold())
                )
        score = (hit.weight + 0.75 * overlap(body) + 0.12 * min(3, support[key] - 1)
                 + 0.30 * named - 0.15 * body.endswith(('?', '？')))
        hits.append(EventHit(hit.turn, hit.anchor_id, score, named_reply))
    return sorted(hits, key=lambda h: (-h.weight, h.turn.turn_seq))


def expand_pool(ranked: list[Evidence], hits: list[EventHit], raw: dict[str, Turn],
                trace: list[EvidenceTrace] | None) -> dict[str, float]:
    """Append a bounded, de-duplicated pool. Keep the original model ranks and scores intact."""
    covered = {k for e in ranked for k in (e.turn_id, e.paired_turn_id) if k}
    weights = {}
    added = 0
    for hit in hits:
        key = hit.turn.turn_id
        if key not in covered:
            if added >= EVENT_CANDIDATES:
                continue
            raw[key] = hit.turn
            ranked.append(turn_evidence(hit.turn, "L3"))
            covered.add(key)
            added += 1
            if trace is not None:
                trace.append(EvidenceTrace(stage="event_candidate", disposition="observed",
                                           turn_id=key, paired_turn_id=hit.anchor_id, rank=len(ranked)))
        # Apply dialogue continuity only at selection. Preserve membership and
        # order of the bounded candidate pool for comparable recall metrics.
        weights[key] = hit.weight + (1.0 if hit.named_reply else 0.0)
    return weights


def complete_shortlist(
    ranked: list[Evidence], head: list[Evidence], weights: dict[str, float], raw: dict[str, Turn],
    *, limit: int, top: float, broad: bool,
) -> list[Evidence]:
    """Protect direct evidence first, then fill spare slots from the wider pool."""
    if len(head) >= min(EVENT_SHORTLIST, limit):
        return head
    used = {e.turn_id for e in head}
    sessions = {raw[e.turn_id].session_id for e in head if e.kind == "turn"}
    candidates = []
    for rank, item in enumerate(ranked, 1):
        if item.kind != "turn" or item.turn_id in used:
            continue
        score = relevance(item)
        event = max(weights.get(item.turn_id, 0.0), weights.get(item.paired_turn_id, 0.0))
        turn = raw[item.turn_id]
        # Avoid repeating a long exchange just to fill a slot, especially in a
        # calculation whose second request will include the entire first one.
        if (item.paired_turn_id or turn.token_count > 150) and score < max(0.35, 0.65 * top):
            continue
        close = rank <= (EVENT_SHORTLIST if broad or top < 0.5 else 4)
        dual = (item.dense_rank or 100) <= 8 and (item.fts_rank or 100) <= 8
        if not (close or dual or score >= max(0.03, top * 0.20) or event >= 0.65):
            continue
        if not broad and top >= 0.5 and not (dual or score >= 0.20 * top or event >= 1.15):
            continue
        contiguous = close and broad and sum(
            e.kind == "turn" and e.turn_id not in used and raw[e.turn_id].session_id == turn.session_id
            for e in ranked[:EVENT_SHORTLIST]
        ) >= 2
        priority = (0.35 * close + score + 0.60 * dual + 0.55 * event + 0.90 * contiguous
                    + 0.12 * (broad and turn.session_id not in sessions))
        candidates.append((priority, item, contiguous, dual))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    # Share a second slot only for complementary evidence. Paired exchanges
    # already consume two messages each, so prefer one extra in those chats.
    two = False
    if len(candidates) > 1 and not any(e.paired_turn_id for e in head):
        second, _, contiguous, dual = candidates[1]
        two = contiguous or dual or (top < 0.5 and (broad or second >= 0.65))
    slots = min(limit - len(head), EVENT_SHORTLIST - len(head), 2 if two else 1)
    return [*head, *(item for _, item, _, _ in candidates[:slots])]
