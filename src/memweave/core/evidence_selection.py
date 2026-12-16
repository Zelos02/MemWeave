"""Choose which side of a retrieved exchange can support the question."""

import re
from collections import Counter
from typing import Literal

from memweave.schemas import Evidence, Turn

from .query_expansion import needs_multi_evidence_tools
from .source import _RECORDED_HEADER, is_assistant_turn

Focus = Literal["personal", "preference", "reply"]
USER_SHORTLIST = 6
_RECALL = re.compile(
    r"\b(?:you (?:previously |once )?(?:said|told|gave|provided|recommended|suggested|mentioned|listed)"
    r"|did you (?:recommend|suggest|say|list)|(?:our|previous|earlier|last) (?:chat|conversation|discussion)"
    r"|remind me)\b|你.{0,8}(?:说过|提到过|建议过|推荐过|给过|列出过)|上次的回复|之前的回答", re.I,
)
_ADVICE = re.compile(
    r"\b(?:recommend(?:ations?)?|suggest(?:ions?)?|tips|any ideas|any advice)\b"
    r"|有什么建议|帮我推荐|给我推荐|有什么好办法", re.I,
)
_PERSONAL = re.compile(r"\b(?:I|my|me)\b|我", re.I)
_PREFERENCE = re.compile(
    r"\b(?:I (?:also |really |particularly )?(?:like|love|prefer|enjoy)|"
    r"I['’]m (?:especially |particularly )?interested in|my favou?rite)\b|我(?:更|特别|最)?(?:喜欢|偏好|感兴趣)", re.I,
)
_ORDER = re.compile(r"\b(?:order of|most recently|earliest|chronological)\b|按时间|先后顺序|最早|最近一次", re.I)
_DATED = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d"
    r"|\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b|\d{1,2}月\d{1,2}[日号]", re.I,
)


def question_focus(query: str) -> Focus | None:
    if len(query) > 480:
        return None
    if _RECALL.search(query):
        return "reply"
    if _ADVICE.search(query):
        return "preference"
    if (_PERSONAL.search(query) and not re.search(r"\b(?:you|your)\b|你|您", query, re.I)
            and (needs_multi_evidence_tools(query) or _ORDER.search(query))):
        return "personal"
    return None


def user_supplements(
    ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn], pairs: dict[str, Turn],
    focus: Focus, *, limit: int, top: float,
) -> list[Evidence]:
    """Recover user matches obscured by pairing or session diversification.

    Use only eligible raw turns and pre-validated pairs. An early user statement
    in a corroborated session often establishes the context for later replies.
    Keep the candidate list, provider scores and primary evidence untouched.
    """
    room = min(USER_SHORTLIST, limit) - len(head)
    if room <= 0 or not pairs or focus == "reply" or (focus == "personal" and top >= 0.8):
        return []
    used = {k for e in head for k in (e.turn_id, e.paired_turn_id) if k}
    sessions = Counter(raw[e.turn_id].session_id for e in head if e.kind == "turn")
    pool = []
    first: dict[str, int] = {}
    # A common date or "I like" in an unrelated conversation is not a match.
    relevant_sessions = set(sessions)
    for rank, e in enumerate(ranked, 1):
        if e.kind != "turn" or e.turn_id not in raw:
            continue
        turn = pairs.get(e.turn_id, raw[e.turn_id])
        if is_assistant_turn(turn):
            continue
        sid = turn.session_id
        if rank <= USER_SHORTLIST:
            relevant_sessions.add(sid)
        first[sid] = min(first.get(sid, turn.turn_seq), turn.turn_seq)
        if e.turn_id in used or turn.turn_id in used:
            continue
        source = e.paired_candidate if e.paired_turn_id else e
        if not source or source.kind != "turn" or source.turn_id != turn.turn_id:
            continue
        dense, lexical = source.dense_rank or 100, source.fts_rank or 100
        pool.append((e, turn, dense, lexical, rank))

    scored = []
    for e, turn, dense, lexical, rank in pool:
        sid = turn.session_id
        context = first[sid] == turn.turn_seq
        same = min(sessions[sid], 2)
        text = _RECORDED_HEADER.sub("", turn.content)
        if focus == "preference":
            preference = sid in relevant_sessions and bool(_PREFERENCE.search(text))
            if min(dense, lexical) > 16 and rank > 8:
                continue
            if not (same or preference or min(dense, lexical) <= 5):
                continue
            score = 0.35 * same + 1.1 * preference + 0.40 * context
        else:
            dated = context and sid in relevant_sessions and _DATED.search(text) is not None
            if dense > 8 and not ((lexical <= 8 and same) or dated or (context and dense <= 12)):
                continue
            score = 0.55 * context + 0.10 * (not same) + 0.60 * dated
        score += 2 / (dense + 2) + 1 / (lexical + 2) + 1 / (rank + 2)
        scored.append((score, e))
    scored.sort(key=lambda row: row[0], reverse=True)
    return [e for _, e in scored[:room]]


def prioritize_user_sources(
    ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn], pairs: dict[str, Turn],
    focus: Focus, *, protected: int, limit: int, top: float,
) -> tuple[list[Evidence], set[str]]:
    """Let direct user matches compete with weak window fillers, never with the protected head."""
    near = {e.turn_id for e in ranked[:USER_SHORTLIST]}
    retained, fallback = head[:protected], []
    for e in head[protected:]:
        if e.turn_id in near or (e.rerank_score or 0) >= 0.15 or e.paired_turn_id:
            retained.append(e)
        else:
            fallback.append(e)
    added = user_supplements(ranked, retained, raw, pairs, focus, limit=limit, top=top)
    if not added:
        return head, set()
    ids = {e.turn_id for e in added}
    tail = [e for e in fallback if e.turn_id not in ids]
    return [*retained, *added, *tail][:min(limit, USER_SHORTLIST)], ids
