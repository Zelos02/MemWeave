"""Session-level recall using distinct supporting turns and bounded, read-only windows."""
from collections import defaultdict
from dataclasses import dataclass
import re

from memweave.schemas import Evidence, Turn

from .event_retrieval import EventHit
from .evidence_selection import question_focus
from .source import _RECORDED_HEADER, is_assistant_turn

SESSION_LIMIT = 6
SESSION_SLOTS = 2
SESSION_RADIUS = 10


@dataclass(frozen=True)
class SessionAnchor:
    turn: Turn
    support: float
    personal: bool


def session_anchors(query: str, ranked: list[Evidence], raw: dict[str, Turn],
                    extra: list[Turn]) -> list[SessionAnchor]:
    """Vote once per source, using multiple primary hits to seed a small number of sessions."""
    personal = question_focus(query) == "personal"
    primary = defaultdict(dict)
    secondary = defaultdict(list)
    for rank, item in enumerate(ranked[:12], 1):
        if item.kind != "turn":
            continue
        t = raw.get(item.paired_turn_id) or raw.get(item.turn_id)
        if t is not None and not is_assistant_turn(t):
            primary[t.session_id].setdefault(t.turn_id, (rank, t))
    for rank, t in enumerate(extra, 1):
        secondary[t.session_id].append((rank, t))
    anchors = []
    for sid, sources in primary.items():
        if len(sources) < 2:
            continue
        votes = sum(1 / (rank + 4) for rank, _ in list(sources.values())[:3])
        if personal:
            # A later exchange may omit the personal event introduced near the start.
            first = min((t for _, t in sources.values()), key=lambda t: t.turn_seq)
            anchors.append(SessionAnchor(first, votes, True))
        elif sid in secondary:
            # Expand toward the other end of the exchange, not around the same
            # high-scoring primary already visited by the original event pass.
            for rank, t in secondary[sid][:2]:
                anchors.append(SessionAnchor(t, votes + 1 / (rank + 4), False))
    anchors.sort(key=lambda a: -a.support)
    return anchors[:SESSION_LIMIT]


def named_speaker(turn: Turn, query: str) -> bool:
    header = _RECORDED_HEADER.match(turn.content)
    if not header:
        return False
    name = header["speaker"].strip().casefold()
    if not name or name in {"user", "assistant"}:
        return False
    if not name.isascii():
        return name in query.casefold()
    return bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", query.casefold()))


def session_sources(
    query: str, anchors: list[SessionAnchor], hits: list[EventHit],
    extra: list[Turn], covered: set[str],
) -> list[tuple[Turn, str]]:
    """Retrieve early user facts or bridge two independent matches in the same dialogue."""
    windows = defaultdict(list)
    for hit in hits:
        windows[hit.anchor_id].append(hit.turn)
    secondary = {t.turn_id for t in extra}
    votes = []
    for a in anchors:
        anchor = a.turn
        key = anchor.turn_id
        rows = sorted((t for t in windows[key] if t.session_id == anchor.session_id and not is_assistant_turn(t)),
                      key=lambda t: t.turn_seq)
        if a.personal:
            if rows and rows[0].turn_seq < anchor.turn_seq and rows[0].turn_id not in covered:
                votes.append((a.support, rows[0], key))
            continue
        for forward in (False, True):
            side = ([t for t in rows if t.turn_seq > anchor.turn_seq] if forward
                    else [t for t in reversed(rows) if t.turn_seq < anchor.turn_seq])
            # Restrict the gap to the material before an independently retrieved
            # source. A session match alone does not authorize unrelated neighbors.
            end = next((i for i, t in enumerate(side) if t.turn_id in covered), None)
            if end is None or not 1 <= end <= 4:
                continue
            for distance, t in enumerate(side[:end], 1):
                if t.turn_id in secondary:
                    continue
                strength = a.support + 0.16 * named_speaker(t, query) + 0.04 * forward + 0.03 / distance
                strength -= 0.08 * t.content.rstrip().endswith(("?", "？"))
                votes.append((strength, t, key))
    votes.sort(key=lambda row: -row[0])
    winners = {}
    for _, t, source in votes:
        winners.setdefault(t.turn_id, (t, source))
    return list(winners.values())[:SESSION_SLOTS]
