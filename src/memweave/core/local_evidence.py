"""Shared deterministic boundaries for local retrieval and presentation."""
import re
from collections import Counter
from datetime import date, datetime, timezone

LITERAL = re.compile(
    r"[\w.-]+[/\\][\w.-]+|[a-zA-Z0-9]+_[a-zA-Z0-9_]+|(?<![a-zA-Z0-9])"
    r"(?:[vV]?\d+\.\d+(?:\.\d+)*|[A-Z]{1,12}-?\d{2,})(?![a-zA-Z0-9])"
)
DATE_HINT = "Use record dates for relative times and the latest update."


CHRONO_HINT = (
    "Evidence is ordered chronologically from earliest to latest. Use dates or sequence numbers "
    "for time order and prefer later records when facts update."
)


def chronological_key(created_at, seq):
    """Normalize instants for ordering only. A missing timestamp never becomes a displayed date."""
    if isinstance(created_at, str):
        try:
            created_at = datetime.fromisoformat(created_at)
        except ValueError:
            created_at = None
    if not isinstance(created_at, datetime):
        return False, "", seq
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return True, created_at.astimezone(timezone.utc).isoformat(), seq


def hook_query(query: str, *, head_tail: bool = False) -> str:
    if len(query) <= 600:
        return query
    return query[:180] + "\n…\n" + query[-417:] if head_tail else query[:600]


def record_day(value) -> str | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        value = value.date()
    return value.isoformat() if isinstance(value, date) else None


_WORD = re.compile(r"[a-zA-Z0-9_]{2,}|[\u3400-\u9fff]")
_STOP = frozenset("""the and for with that this what when where which have from how was were are did
does can you your about would could has had into who why its not but his her their they then than there
these those""".split())


def _terms(text):
    previous_han = -2
    for match in _WORD.finditer(text):
        a, b = match.span()
        if b == a + 1:
            if a == previous_han + 1:
                yield a - 1, b, text[a-1:b]
            previous_han = a
        elif (word := match[0].casefold()) not in _STOP:
            yield a, b, word


def query_window(text: str, query: str, max_chars: int = 760, *, hit_cache=None) -> str:
    """Select a single verbatim span. Each hit enters and leaves the window at most once."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    key = (text, query)
    if hit_cache is not None and key in hit_cache:
        hits = hit_cache[key]
    else:
        wanted = {t for _, _, t in _terms(query)}
        hits = [(a, b, t) for a, b, t in _terms(text) if t in wanted]
        if hit_cache is not None:
            hit_cache[key] = hits
    if not hits or hits[-1][1] <= max_chars:
        return head
    freq = Counter(t for _, _, t in hits)
    weights = {t: len(t) * 100000 + 100000 // n for t, n in freq.items()}
    first = {t for _, b, t in hits if b <= max_chars}
    best = len(first), sum(weights[t] for t in first)
    span = None
    active = Counter()
    left = score = 0
    width = max_chars - 2
    for right, (_, end, term) in enumerate(hits):
        active[term] += 1
        if active[term] == 1:
            score += weights[term]
        while left <= right and end - hits[left][0] > width:
            remove = hits[left][2]
            active[remove] -= 1
            if not active[remove]:
                del active[remove]
                score -= weights[remove]
            left += 1
        if (len(active), score) > best:
            best = len(active), score
            span = hits[left][0], end
    if span is None:
        return head
    a, b = span
    start = min(len(text) - width, max(0, (a + b - width) // 2))
    stop = start + width
    boundary = " \n\t.?!。！？,，;；"
    if start:
        start = next((i for i in range(start, min(a, start + 16) + 1) if text[i-1] in boundary), start)
    if stop < len(text):
        stop = next((i for i in range(stop, max(b, stop - 16) - 1, -1) if text[i] in boundary), stop)
    return ("…" if start else "") + text[start:stop] + ("…" if stop < len(text) else "")


def diversify_by_session(items, get_session_id, *, max_per_session: int, protect_first_item: bool = True):
    """Stable second chance for repeated sessions, including the single-session case."""
    counts = Counter()
    preferred, deferred = [], []
    for index, item in enumerate(items):
        session = get_session_id(item)
        if session and counts[session] >= max_per_session and (index or not protect_first_item):
            deferred.append(item)
        else:
            preferred.append(item)
            counts[session] += 1
    return preferred + deferred
