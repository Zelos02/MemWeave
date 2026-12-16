"""Choose original utterances from a fixed pool after local session recall."""
from collections import Counter, defaultdict
import re

from memweave.schemas import Evidence, Turn
from memweave.storage.lexical import english_words

from .event_retrieval import relevance
from .evidence_selection import question_focus
from .query_expansion import needs_entity_dossier
from .session_recall import named_speaker
from .source import _RECORDED_HEADER, is_assistant_turn

_INTERVAL = re.compile(r"\bhow (?:many (?:days|weeks|months|years)|long)\b|相隔|多少(?:天|周|个月|年)", re.I)
_SERIES = re.compile(r"\b(?:how many|order of|chronological|earliest)\b|多少|几次|先后|按时间", re.I)
_TIME = re.compile(
    r"\b(?:today|yesterday|recently|last (?:week|month|year|night|weekend)|\w+s? ago|"
    r"January|February|March|April|May|June|July|August|September|October|November|December)\b"
    r"|\d{4}[-/]\d{1,2}[-/]\d{1,2}|今天|昨天|上周|上个?月|\d+月\d+日", re.I,
)
_EXPERIENCE = re.compile(
    r"\bI(?:'ve| have)?(?: (?:just|recently|finally|actually|also|already|even|really)){0,2} "
    r"(?:\w{3,}ed|bought|did|got|went|took|saw|ran|made|had|met|seen|found|sold|brought|put|came)\b"
    r"|我[^。？！\n]{0,10}(?:过|了)", re.I,
)


def _body(turn: Turn) -> str:
    return _RECORDED_HEADER.sub("", turn.content, count=1).strip()


def _user(item: Evidence, raw: dict[str, Turn], pairs: dict[str, Turn]) -> Turn | None:
    turn = pairs.get(item.turn_id) or raw.get(item.turn_id)
    return turn if turn is not None and not is_assistant_turn(turn) else None


def _facts(query: str, ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn],
           pairs: dict[str, Turn], limit: int) -> list[Evidence]:
    """Look for repeated first-person events in distinct sessions, including the user side of pairs."""
    if _INTERVAL.search(query):
        # An interval needs endpoints. Retain the first four and later dated
        # statements, but avoid repeating undated conversation fillers in a tool round.
        return [item for i, item in enumerate(head)
                if i < 4 or relevance(item) >= 0.2 or
                ((user := _user(item, raw, pairs)) and _TIME.search(_body(user)))]
    if len(head) < 6 or not _SERIES.search(query):
        return head
    focus = {w.rstrip("s") for w in english_words(query) if len(w) >= 4} - {
        "order", "earliest", "latest", "first", "last", "before", "after", "past", "month", "year", "week",
        "making", "made", "time",
    }
    current = {e.turn_id for e in head}
    chronology = re.search(r"\b(?:order of|earliest|before|chronological)\b|按时间|先后|之前", query, re.I)
    users = []
    phrases = Counter()
    for rank, item in enumerate(ranked, 1):
        turn = _user(item, raw, pairs) if item.kind == "turn" else None
        if not turn or turn.token_count > 180:
            continue
        text = _body(turn)
        words = english_words(text)
        bigrams = set(zip(words, words[1:]))
        if item.turn_id in current:
            phrases.update(bigrams)
        source = item.paired_candidate if item.paired_turn_id else item
        dense = source.dense_rank if source else None
        users.append((rank, item, turn, text, words, bigrams, dense or 1000))
    groups = defaultdict(list)
    for rank, item, turn, text, words, bigrams, dense in users:
        match = any(w.rstrip("s") in focus or w.removesuffix("ed") in focus for w in words)
        repeat = sum(phrases[key] >= 2 for key in bigrams)
        event = bool(_EXPERIENCE.search(text))
        dated = bool(_TIME.search(text))
        if not (match or repeat or dense <= 24):
            continue
        if not (event and (dated or match or repeat) or dated and match):
            continue
        priority = ((3 if chronology else 1) * match + 1.5 * dated + event + 0.5 * min(repeat, 4)
                    + 0.5 * (item.turn_id in current)
                    + 1 / (rank + 1) + 1 / (dense + 1))
        groups[turn.session_id].append((priority, item, turn))
    if len(groups) < 3:
        return head
    # Favor the original report over later retellings from the same session.
    winners = []
    established = []
    if not chronology:
        established = [item for _, item, _, text, _, _, dense in users
                       if item.turn_id in current and _EXPERIENCE.search(text)
                       and (_TIME.search(text) or dense <= 5)]
    for group in groups.values():
        group.sort(key=lambda row: row[2].turn_seq)
        score, item, report = max(group, key=lambda row: row[0] + (row[1] is group[0][1]))
        if item not in established:
            winners.append((score, item))
        if _TIME.search(_body(report)) and re.search(r"\bbefore\b|之前", query, re.I):
            prior = [(t.turn_seq, e, d) for _, e, t, _, _, _, d in users
                     if t.session_id == report.session_id and t.turn_seq < report.turn_seq]
            if prior:
                _, context, d = max(prior, key=lambda row: row[0])
                if d <= 12 and context not in established:
                    winners.append((score - 0.25, context))
    winners.sort(key=lambda row: -row[0])
    selected = [*established, *(e for _, e in winners)][:min(len(head), limit)]
    seen = {e.turn_id for e in selected}
    return [*selected, *(e for e in head if e.turn_id not in seen)][:min(limit, len(head))]


def _corroboration(
    query: str, extra: list[Evidence], head: list[Evidence], raw: dict[str, Turn],
) -> list[Evidence]:
    """Find another independent report by the same named speaker in the fixed secondary pool."""
    first = raw[extra[0].turn_id]
    header = _RECORDED_HEADER.match(first.content)
    if not header or not named_speaker(first, query) or not needs_entity_dossier(query):
        return []
    speaker = header["speaker"].strip().casefold()
    names = {word for item in extra if (m := _RECORDED_HEADER.match(item.content))
             for word in english_words(m["speaker"])}

    def terms(t: Turn) -> Counter:
        text = _body(t).partition("[Shared image caption:")[0]
        return Counter(w for w in english_words(text) if len(w) >= 7 and w not in names)

    original = terms(first)
    for item in extra[1:]:
        turn = raw[item.turn_id]
        label = _RECORDED_HEADER.match(turn.content)
        if (item in head or turn.session_id == first.session_id or not label
                or label["speaker"].strip().casefold() != speaker):
            continue
        common = original.keys() & terms(turn).keys()
        if sum(min(original[w], 2) for w in common) >= 2:
            return [item]
    return []


def select_session_evidence(
    query: str, ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn], pairs: dict[str, Turn],
    links: dict[str, str], *, limit: int, extra: list[Evidence],
) -> list[Evidence]:
    if not head or any(e.kind != "turn" for e in head):
        return head
    if pairs and question_focus(query) == "personal":
        return _facts(query, ranked, head, raw, pairs, limit)
    # For a weak multi-party lookup, keep the entire exchange together. An
    # isolated response may leave the place or beneficiary unspecified.
    if (links and len(head) + 2 <= min(limit, 7) and max(map(relevance, head)) < 0.2
            and re.search(r"\b(?:who|which)\b|谁|哪", query, re.I)):
        available = {e.turn_id: e for e in ranked if e.kind == "turn" and not e.paired_turn_id}
        by_anchor = defaultdict(list)
        for key, anchor in links.items():
            if named_speaker(raw[key], query):
                by_anchor[anchor].append(raw[key])
        for anchor, rows in by_anchor.items():
            if len(rows) < 2:
                continue
            rows.sort(key=lambda t: t.turn_seq)
            if named_speaker(raw[anchor], query):
                rows = [raw[anchor], *rows]
                rows.sort(key=lambda t: t.turn_seq)
            exchange = [available[t.turn_id] for t in rows if t.turn_id in available and available[t.turn_id] not in head]
            if len(exchange) >= 2:
                return [*head[:3], *exchange[:2], *head[3:]]
    # In an explicit comparison, a relevant caption and a second independent
    # photo from the same speaker can qualify a weak textual match.
    if (len(head) + 2 <= min(limit, 7) and max(map(relevance, head)) < 0.1
            and re.search(r"\bor\b|还是|或者", query, re.I)):
        topic = {w.rstrip("s") for w in english_words(query) if len(w) > 3}
        photos = defaultdict(dict)
        for item in extra:
            t = raw[item.turn_id]
            caption = t.content.partition("[Shared image caption:")[2]
            if caption and item not in head and named_speaker(t, query):
                name = _RECORDED_HEADER.match(t.content)["speaker"].strip().casefold()
                overlap = any(w.rstrip("s") in topic for w in english_words(caption))
                photos[name].setdefault(t.session_id, (item, overlap))
        for sessions in photos.values():
            if len(sessions) >= 2 and any(match for _, match in sessions.values()):
                support = sorted(sessions.values(), key=lambda row: not row[1])
                return [*head[:3], support[0][0], support[1][0], *head[3:]]
    if extra and len(head) < min(limit, 6) and relevance(extra[0]) >= 0.02:
        support = _corroboration(query, extra, head, raw)
        if support:
            prefix = head[:3]
            if extra[0] in head and extra[0] not in prefix:
                prefix.append(extra[0])
            return [*prefix, *support, *(e for e in head if e not in prefix)]
    return head
