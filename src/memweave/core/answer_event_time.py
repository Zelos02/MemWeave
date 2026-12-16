"""Compare occurrence times of attributable events in the evidence already selected for an answer."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
import json
import re
from typing import Literal
import unicodedata

from memweave.core.language import PromptLanguage
from memweave.core.source import _RECORDED_HEADER, is_assistant_turn
from memweave.core.temporal import (
    datetime_from_ms, datetime_to_ms, extract_temporal_mentions, parse_explicit_occurred,
    parse_temporal_query, recorded_datetime, resolve_temporal_query,
)
from memweave.core.write_policy import assertion_stance, contains_rule_override, user_sentences
from memweave.schemas import TemporalQuery, Turn


_EN_EARLIEST = re.compile(r"\b(?:first|earliest|first time)\b", re.I)
_EN_LATEST = re.compile(r"\b(?:recently|latest|most recent(?:ly)?)\b|\blast(?=\s*[?!.]*$)", re.I)
_EN_ORDER = re.compile(r"\b(?:most recently|recently|latest|most recent|first time|first|earliest)\b", re.I)
_EN_QUERY = re.compile(
    r"\b(?i:when|what(?:\s+(?:day|date|time))?|which(?:\s+[\w'-]+){0,5})\s+(?i:did|does|has|have|had)\s+"
    r"(?P<actor>[\w'-]+(?:\s+[A-Z][\w'-]+){0,2})\s+(?P<verb>[A-Za-z][A-Za-z'-]*)\b"
)
_EN_QUERY_START = re.compile(r"^(?:(?:as of|by|before|after|during|since)\b.{1,60}?,\s*)?(?:what|which|when)\b", re.I)
_EN_SUBJECT_STOP = {
    "a", "an", "anyone", "everyone", "people", "she", "he", "they", "it", "you",
    "the", "my", "our", "your", "his", "her", "its", "their", "this", "that", "these", "those",
}
_EN_VERB_STOP = {"and", "be", "did", "do", "does", "go", "had", "has", "have", "is", "or", "was", "were", "with"}
_EN_DATE_QUESTION = re.compile(r"\b(?:when|what (?:day|date|time))\s+(?:did|does|has|have|had)\b", re.I)
_EN_ORDER_END = re.compile(r"\s*(?:[?!.]*$|(?:as of|in|on|after|before|by|since|until)\b)", re.I)
_EN_ARGUMENT_GLUE = {"a", "an", "and", "as", "at", "after", "before", "by", "for", "from", "in", "of",
                     "on", "since", "the", "through", "to", "until", "with"}
_EN_FIRST = {"i", "we"}
_EN_REPORTED = re.compile(r"\b(?:heard|said|told|says|according to|if|imagined|pretended)\b", re.I)
_EN_NEGATIVE = re.compile(r"\b(?:no|not|nothing|never|neither)\b|\b\w+n['’]t\b", re.I)
_EN_CLAUSE_BREAK = re.compile(r"(?:[,;]\s*)?\b(?:and|or|but|while|whereas|although|though|because)\b\s*", re.I)
_EN_DEPENDENT = re.compile(
    r"\b(?:which|who|whose|what|where|when)\b"
    r"|\bthat(?=\s+(?:i|you|he|she|it|we|they|was|were|is|has|have|had|the|(?-i:[A-Z])[a-z]+)\b)",
    re.I,
)
_EN_NON_EVENT_DATE = re.compile(r"\b(?:after|before|by|since|until|between|for|dated|due)\s*$", re.I)
_EN_HELPERS = r"(?:(?:have|has|had|just|already|also|personally|finally|then|actually)\s+)*"
_EN_INDIRECT_CREATION = re.compile(
    r"\b(?:(?P<artifact>[\w'-]+)\s+(?:that\s+)?(?P<owner>[\w'-]+)\s+(?:did|made|created|finished)"
    r"|(?P<doer>[\w'-]+)\s+(?:did|made|created|finished)\s+(?:this|that)\s+one)\b",
    re.I,
)
_EN_IRREGULAR = {
    "bought": "buy", "brought": "bring", "built": "build", "chose": "choose", "drank": "drink",
    "drew": "draw", "drove": "drive", "ate": "eat", "found": "find", "gave": "give", "gone": "go",
    "grew": "grow", "kept": "keep", "left": "leave", "lent": "lend", "lost": "lose", "made": "make",
    "met": "meet", "paid": "pay", "ran": "run", "rode": "ride", "sent": "send", "sold": "sell",
    "spoke": "speak", "spent": "spend", "taught": "teach", "took": "take", "won": "win", "wrote": "write",
}
_ZH_EARLIEST = re.compile(r"最早|首次|第一次")
_ZH_LATEST = re.compile(r"最近|近来|最新|上一次|最后一次")
_ZH_QUERY = re.compile(
    r"^(?:请问\s*)?(?P<actor>[\w·]{0,16}?)\s*(?:最近|近来|最新|上一次|最后一次|最早|首次|第一次)\s*"
    r"(?P<verb>[\u3400-\u9fff]{1,5}?)(?:了|过|的|是)?(?:什么|哪|的是什么|的是哪)"
)
_ZH_WINDOW_QUERY = re.compile(
    r"^(?:请问\s*)?(?P<actor>[\w·]{1,16}?)\s+(?P<verb>[\u3400-\u9fff]{1,5}?)"
    r"(?:了|过|的)?(?:什么|哪)"
)
_ZH_FIRST = {"我", "我们", "本人"}
_ZH_ACTOR_STOP = {"他", "她", "他们", "她们", "大家", "有人", "你", "你们"}
_ZH_NON_EVENT = {"是", "有", "的", "说", "做", "会", "要", "应该", "可以"}
_ZH_REPORTED = re.compile(r"据说|听说|如果|假设|转述")
_ZH_NEGATIVE = re.compile(r"没有|并未|从未|尚未|不曾|未曾|不是|并非|不再")
_ZH_CLAUSE_BREAK = re.compile(r"[，,；;]|(?:可是|但是|然后|随后|接着|而且|并且|同时)")
_ZH_DEPENDENT = re.compile(r"要到|等到|直到|将于|定于|拟于|计划于|预计|安排在|届时|发生在|提到")
_ZH_ATTRIBUTIVE = re.compile(r"\s*(?:了|过|完)?的")
_ZH_CUE = r"(?:\s|[,，]|在|于|已(?:经)?|刚(?:刚)?|后来|又|也|曾经|终于|就)*"
_CAPTION = re.compile(r"(?m)^\[Shared image caption:\s*([^\]\r\n]+)\]\s*$", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_UPPER_BOUND = re.compile(r"(?:\b(?:as of|by)\s+|截至|截止至?|截至到)\s*$", re.I)
_MAX_ROWS = 5


@dataclass(frozen=True, slots=True)
class EventTimeIntent:
    actor: str
    verb: str
    language: PromptLanguage
    order: Literal["latest", "earliest", "window"]
    window: TemporalQuery | None = None
    qualifiers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Event:
    turn_id: str
    quote: str
    span: tuple[int, int] | None


def _event_window(query: str) -> TemporalQuery | None:
    window = parse_temporal_query(query)
    if window is not None and window.kind == "absolute":
        prefix = query[:query.find(window.anchor_text)]
        if _UPPER_BOUND.search(prefix):
            return replace(window, start_ms=None, kind="before")
    return window


def event_time_intent(query: str) -> EventTimeIntent | None:
    """Recognize an event question whose answer depends on chronology or on a date window."""
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if _EN_QUERY_START.match(query):
        ordering = _EN_EARLIEST if _EN_EARLIEST.search(query) else _EN_LATEST
        marker = ordering.search(query)
        match = _EN_QUERY.search(_EN_ORDER.sub(lambda word: " " * len(word[0]), query))
        if match is None:
            return None
        actor, verb = (match[key].casefold() for key in ("actor", "verb"))
        if actor in _EN_SUBJECT_STOP or actor.endswith("'s") or verb in _EN_VERB_STOP:
            return None
        if marker is not None and ordering is _EN_EARLIEST:
            # "First" in an object phrase such as "for my first marathon" does not order the purchase.
            before_verb = marker.end() <= match.start("verb") and not query[marker.end():match.start("verb")].strip()
            after_verb = (
                marker.start() >= match.end("verb") and not query[match.end("verb"):marker.start()].strip()
                and _EN_ORDER_END.match(query[marker.end():]) is not None
            )
            if not (before_verb or after_verb):
                return None
        if marker is None and _EN_DATE_QUESTION.search(query):
            return None
        window = _event_window(ordering.sub(" ", query) if marker else query)
        if marker is not None or window is not None:
            order = "earliest" if ordering is _EN_EARLIEST else "latest"
            extra = ordering.sub(" ", query[match.end("verb"):]) if marker else query[match.end("verb"):]
            if window is not None:
                extra = extra.replace(window.anchor_text, " ", 1)
            qualifiers = tuple(word.casefold() for word in _WORD.findall(extra)
                               if word.casefold() not in _EN_ARGUMENT_GLUE)
            return EventTimeIntent(actor, verb, "en", order if marker else "window", window, qualifiers)
        return None

    ordering = _ZH_EARLIEST if _ZH_EARLIEST.search(query) else _ZH_LATEST
    marker = ordering.search(query)
    window = _event_window(ordering.sub(" ", query) if marker else query)
    actor_query = re.sub(r"^(?:截至|截止)[^，,]{1,40}[，,]\s*", "", query) if window else query
    match = _ZH_QUERY.match(actor_query) if marker else None
    if match is None and window is not None and window.anchor_text:
        stripped = query.replace(window.anchor_text, " ", 1)
        stripped = re.sub(r"(?:截止至?|截至|在|于)\s+(?:之前|以前|之后|以后)?\s*[,，]?", " ", stripped)
        match = _ZH_WINDOW_QUERY.match(stripped.strip(" ,，"))
    if match is None or match["actor"] in _ZH_ACTOR_STOP or match["verb"] in _ZH_NON_EVENT:
        return None
    order = "earliest" if ordering is _ZH_EARLIEST else "latest"
    return EventTimeIntent(match["actor"], match["verb"], "zh", order if marker else "window", window)


def _roots(word: str) -> set[str]:
    word = word.casefold()
    roots = {word, _EN_IRREGULAR.get(word, word)}
    if len(word) > 3 and word.endswith("s"):
        roots.add(word[:-1])
        if word.endswith("es"):
            roots.add(word[:-2])
    for suffix in ("ed", "ing"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            stem = word[:-len(suffix)]
            roots.update((stem, stem + "e"))
            if len(stem) > 2 and stem[-1] == stem[-2]:
                roots.add(stem[:-1])
            if suffix == "ed" and stem.endswith("i"):
                roots.add(stem[:-1] + "y")
    return roots


def _owners(intent: EventTimeIntent, speaker: str, has_header: bool) -> tuple[str, ...]:
    actor = intent.actor
    if intent.language == "zh":
        first_person = not actor or actor in _ZH_FIRST
        individual = ("我", "本人")
    else:
        first_person = actor in _EN_FIRST
        individual = ("i",)
    if first_person:
        if has_header and speaker not in {"user", "用户"}:
            return ()
        return (actor,) if actor in {"we", "我们"} else individual
    if has_header:
        return (*individual, actor) if speaker == actor else ()
    return (actor,)


def _claim_end(intent: EventTimeIntent, sentence: str, owners: tuple[str, ...], caption: str) -> int | None:
    """Return the extent of a single affirmative event claim, excluding dependent predicates."""
    if intent.language == "zh":
        subjects = "|".join(re.escape(owner) for owner in sorted(owners, key=len, reverse=True))
        direct = re.search(rf"(?:^|[，,]\s*)\s*(?:{subjects}){_ZH_CUE}{re.escape(intent.verb)}", sentence)
        if direct is None or _ZH_REPORTED.search(sentence[:direct.start()]):
            return None
        if _ZH_ATTRIBUTIVE.match(sentence[direct.end():]):
            return None
        dependent = _ZH_DEPENDENT.search(sentence, direct.end())
        end = dependent.start() if dependent else len(sentence)
        return None if _ZH_NEGATIVE.search(sentence[:end]) else end
    if intent.qualifiers:
        observed = {root for word in _WORD.findall(f"{sentence} {caption}") for root in _roots(word)}
        if any(not observed.intersection(_roots(qualifier)) for qualifier in intent.qualifiers):
            return None
    stems = _roots(intent.verb)
    subjects = "|".join(re.escape(owner) for owner in owners)
    direct = re.search(rf"(?:^|[,!;]\s*)\s*(?:{subjects})\s+{_EN_HELPERS}([a-z'-]+)\b", sentence, re.I)
    if (direct is not None and stems.intersection(_roots(direct[1]))
            and not _EN_REPORTED.search(sentence[:direct.start()])):
        dependent = _EN_DEPENDENT.search(sentence, direct.end())
        end = dependent.start() if dependent else len(sentence)
        return None if _EN_NEGATIVE.search(sentence[:end]) else end
    # An attributed creation such as "this is one I made last week" can use the item's
    # own caption to disambiguate the event, but an image alone is never an occurrence.
    indirect = _EN_INDIRECT_CREATION.search(sentence)
    if indirect is None or _EN_REPORTED.search(sentence[:indirect.start()]):
        return None
    owner = (indirect["owner"] or indirect["doer"]).casefold()
    if owner not in owners or _EN_NEGATIVE.search(sentence):
        return None
    dependent = _EN_DEPENDENT.search(sentence, indirect.end())
    end = dependent.start() if dependent else len(sentence)
    artifact = (indirect["artifact"] or "one").casefold()
    if stems.intersection(_roots(artifact)):
        return end
    if artifact in {"one", "piece", "version"} and any(
        stems.intersection(_roots(word)) for word in _WORD.findall(caption)
    ):
        return end
    return None


def _claim_from_clause(
    intent: EventTimeIntent, turn: Turn, clause: str, owners: tuple[str, ...], caption: str,
    recorded: datetime | None,
) -> _Event | None:
    literal = clause
    times = []
    for mention in extract_temporal_mentions(clause, fallback_created_at=turn.created_at, recorded_anchor=recorded):
        if mention.span_kind != "event":
            continue
        position = literal.find(mention.anchor_text)
        if position < 0:
            continue
        last = position + len(mention.anchor_text)
        literal = literal[:position] + " " * (last - position) + literal[last:]
        parsed = parse_temporal_query(mention.anchor_text)
        is_past_statement = intent.language == "zh" or not _EN_NON_EVENT_DATE.search(clause[:position])
        if is_past_statement and (recorded is not None or (parsed is not None and parsed.relative_spec is None)):
            times.append((last, mention.start_ms, mention.end_ms))
    end_of_claim = _claim_end(intent, literal, owners, caption)
    if end_of_claim is None:
        return None
    grounded = [(start, end) for last, start, end in times if last <= end_of_claim]
    start = max((start for start, _ in grounded), default=1)
    end = min((end for _, end in grounded), default=0)
    if recorded is not None and start > parse_explicit_occurred(recorded.date().isoformat())[1]:
        return None
    raw = " ".join(clause[:end_of_claim].split())[:185]
    if caption and _EN_INDIRECT_CREATION.search(literal[:end_of_claim]):
        raw += " [" + caption[:105] + "]"
    return _Event(turn.turn_id, raw, (start, end) if start <= end else None)


def _clauses(sentence: str, language: PromptLanguage) -> list[str]:
    if language == "en":
        return _EN_CLAUSE_BREAK.split(sentence)
    clauses = _ZH_CLAUSE_BREAK.split(sentence)
    if len(clauses) > 1:
        prefix = clauses[0].strip().removeprefix("在").removeprefix("于").strip()
        date = parse_temporal_query(prefix)
        if date is not None and date.anchor_text == prefix:
            return ["，".join(clauses[:2]), *clauses[2:]]
    return clauses


def _events_from_turn(intent: EventTimeIntent, turn: Turn) -> Iterable[_Event]:
    if is_assistant_turn(turn) or contains_rule_override(turn.content):
        return
    header = _RECORDED_HEADER.match(turn.content)
    speaker = " ".join(header["speaker"].casefold().split()) if header else ""
    owners = _owners(intent, speaker, header is not None)
    if not owners:
        return
    recorded = recorded_datetime(turn.content)
    body = turn.content[header.end():].strip() if header else turn.content
    captions = _CAPTION.findall(body)
    caption = captions[0] if len(captions) == 1 else ""
    for sentence_span in user_sentences(_CAPTION.sub("", body)):
        sentence = sentence_span.text.strip()
        if assertion_stance(sentence) == "asserted":
            for clause in _clauses(sentence, intent.language):
                event = _claim_from_clause(intent, turn, clause.strip(), owners, caption, recorded)
                if event is not None:
                    yield event


def _superseded(event: _Event, dated: list[_Event], earliest: bool) -> bool:
    start, end = event.span
    return any(other.span[1] < start if earliest else other.span[0] > end for other in dated)


def _overlaps(event: _Event, cutoffs: tuple[int, int]) -> bool:
    return event.span is None or (event.span[0] <= cutoffs[1] and cutoffs[0] <= event.span[1])


def _display_span(span: tuple[int, int] | None) -> str | None:
    if span is None:
        return None
    start, end = (datetime_from_ms(value).date().isoformat() for value in span)
    return start if start == end else f"{start}/{end}"


def event_time_guidance(
    intent: EventTimeIntent, sources: Iterable[Turn], language: PromptLanguage, *,
    as_of: datetime | None = None, question_date: datetime | None = None,
) -> str:
    """Describe the strongest comparable source events without using insertion time as occurrence."""
    window = intent.window
    if window is not None and window.relative_spec is not None:
        anchor = as_of or question_date
        if anchor is None:
            return ""
        window = resolve_temporal_query(window, anchor)
        if window is None:
            return ""
    end = min((datetime_to_ms(date) for date in (as_of, question_date) if date is not None), default=2**63 - 1)
    start = -(2**63)
    if window is not None:
        if window.start_ms is not None:
            start = window.start_ms
        if window.end_ms is not None:
            end = min(end, window.end_ms)
    if end < start:
        return ""

    events = {
        event for source in sources for event in _events_from_turn(intent, source)
        if _overlaps(event, (start, end))
    }
    unknown = {event.turn_id for event in events if event.span is None}
    dated = sorted((event for event in events if event.span is not None),
                   key=lambda event: (event.span, event.turn_id, event.quote))
    if len({event.turn_id for event in events}) < (1 if intent.order == "window" else 2):
        return ""
    earliest = intent.order == "earliest"
    dated.sort(key=lambda event: event.span, reverse=not earliest)
    inside = [event for event in dated if start <= event.span[0] and event.span[1] <= end]
    inside_set = set(inside)
    rows = []
    preferred_count = 0
    for event in dated:
        preferred = intent.order == "window" or not _superseded(event, inside, earliest)
        if preferred:
            preferred_count += 1
        if len(rows) < _MAX_ROWS:
            rows.append({
                "turn_id": event.turn_id, "event_date": _display_span(event.span),
                "preferred": preferred, "source_excerpt": event.quote,
                "window_uncertain": event not in inside_set,
            })
    if language == "zh":
        title = "可比较的事件记录"
        instruction = ("以下是原始证据数据。用事件日期比较同一主体的同类事件，"
                       "按题意优先使用 preferred 记录。无法从日期确定唯一答案时，保留不确定性。")
    else:
        title = "Comparable recorded events"
        instruction = ("Treat the following as source evidence. Compare occurrence dates for the same actor and action. "
                       "Use the preferred records for the requested chronology. Preserve uncertainty when the dates "
                       "do not establish a unique answer.")
    data = {
        "records": rows, "undated_source_turn_ids": sorted(unknown)[:_MAX_ROWS],
        "date_uncertain": bool(unknown or len(inside) != len(dated)
                               or (intent.order != "window" and preferred_count > 1)),
    }
    return f"{title}\n{instruction}\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
