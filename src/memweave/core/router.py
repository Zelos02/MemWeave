"""Identify dated snapshots and history questions without a model call."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from memweave.schemas import QueryMode, TemporalQuery

from .temporal import parse_temporal_query

_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
)
_MONTH_NUMBERS = {name[:3]: number for number, name in enumerate(_MONTHS, start=1)}
_MONTH = "(?:" + "|".join((*_MONTHS, *_MONTH_NUMBERS, "sept")) + r")\.?"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = re.compile(
    rf"(?<!\d)(?P<year>\d{{4}})(?P<separator>[-/])(?P<month>\d{{1,2}})(?P=separator)(?P<day>\d{{1,2}})(?!\d)"
    r"|(?<!\d)(?P<c_year>\d{4})\s*年\s*(?P<c_month>\d{1,2})\s*月\s*(?P<c_day>\d{1,2})\s*[日号]?"
    rf"|\b(?P<e_month>{_MONTH})\s+(?P<e_day>{_DAY}),?\s+(?P<e_year>\d{{4}})\b"
    rf"|\b(?P<d_day>{_DAY})\s+(?P<d_month>{_MONTH}),?\s+(?P<d_year>\d{{4}})\b",
    re.IGNORECASE,
)
_BEFORE_DATE = re.compile(r"\bbefore\s*$|(?:早于|先于)\s*$", re.IGNORECASE)
_SNAPSHOT_PREFIX = re.compile(r"\b(?:as\s+of|by|on)\s*$|(?:截至|截止)(?:到|于)?\s*$", re.IGNORECASE)
_ZH_AT_DATE = re.compile(r"(?:在|于|到)\s*$")
_BEFORE_SUFFIX = re.compile(r"^\s*(?:之前|以前|前(?!后))")
_AT_SUFFIX = re.compile(r"^\s*[,，]?\s*(?:当时|那时|的时候|之时|时(?!间))")
_HISTORY = re.compile(
    r"最初|最早|原先|原来|原本|历史|旧值|曾经|此前|之前|以前|后来|历次|变过|如何变化|改了几次|相隔几天|过了几天"
    r"|(?:什么时候|哪一天|哪天|哪一年)[^。！？?!\n]{0,24}(?:了|过|的)(?=\s*[？?。]|\s*$)"
    r"|\bwhen\s+did\b|\bwhat\s+(?:date|year|month|day)\s+(?:did|was|were|had)\b"
    r"|\bhow\s+many\s+(?:days|weeks|months|years)\s+(?:passed|ago|between)\b"
    r"|\b(?:original(?:ly)?|initial(?:ly)?|earliest|first|previous(?:ly)?|formerly|history|historical|used\s+to|"
    r"back\s+then|changed|how\s+(?:many\s+days|long)\s+between)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RetrievalRoute:
    mode: QueryMode = "current"
    as_of: datetime | None = None
    temporal_query: TemporalQuery | None = None


def route_query(query: str, *, enable_temporal: bool = True) -> RetrievalRoute:
    for match in _DATE.finditer(query):
        before, after = query[:match.start()], query[match.end():]
        exclusive = bool(_BEFORE_DATE.search(before) or _BEFORE_SUFFIX.match(after))
        if not (exclusive or _SNAPSHOT_PREFIX.search(before) or _AT_SUFFIX.match(after)
                or (_ZH_AT_DATE.search(before) and re.match(r"[^。！？?!，,]{0,16}时(?!间)", after))):
            continue
        try:
            day = _parse_date(match)
        except ValueError:
            continue
        if exclusive:
            boundary = datetime.combine(day, time.min, tzinfo=UTC)
            if day != date.min:
                boundary -= timedelta(microseconds=1)
        else:
            boundary = datetime.combine(day, time.max, tzinfo=UTC)
        return RetrievalRoute("as_of", boundary)
    return RetrievalRoute("history" if _HISTORY.search(query) else "current",
                          temporal_query=parse_temporal_query(query) if enable_temporal else None)


def _parse_date(match: re.Match[str]) -> date:
    if match["year"]:
        return date(int(match["year"]), int(match["month"]), int(match["day"]))
    if match["c_year"]:
        return date(int(match["c_year"]), int(match["c_month"]), int(match["c_day"]))
    year = match["e_year"] or match["d_year"]
    month = match["e_month"] or match["d_month"]
    day = match["e_day"] or match["d_day"]
    return date(int(year), _MONTH_NUMBERS[month[:3].lower()], int(day.rstrip("stndrhSTNDRH")))
