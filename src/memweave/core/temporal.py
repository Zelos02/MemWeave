"""Parse occurrence-time windows without a model, clock or storage dependency."""

import calendar
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from memweave.schemas import TemporalGranularity, TemporalMention, TemporalQuery
from memweave.storage.lexical import index_terms

from .source import _RECORDED_HEADER

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DAY_MS = 86_400_000
_MIN_MS = (date.min - _EPOCH.date()).days * _DAY_MS
_MAX_MS = (date.max - _EPOCH.date()).days * _DAY_MS + _DAY_MS - 1
_MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
)
_MONTH_NUMBERS = {name[:3]: number for number, name in enumerate(_MONTH_NAMES, start=1)}
_MONTH = "(?:" + "|".join((*_MONTH_NAMES, "sept", *_MONTH_NUMBERS)) + r")\.?"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = re.compile(
    rf"(?<!\d)(?P<year>\d{{4}})(?P<separator>[-/])(?P<month>\d{{1,2}})(?P=separator)(?P<day>\d{{1,2}})(?!\d)"
    r"|(?<!\d)(?P<c_year>\d{4})\s*年\s*(?P<c_month>\d{1,2})\s*月\s*(?P<c_day>\d{1,2})\s*[日号]?"
    rf"|\b(?P<e_month>{_MONTH})\s+(?P<e_day>{_DAY}),?\s+(?P<e_year>\d{{4}})\b"
    rf"|\b(?P<d_day>{_DAY})\s+(?P<d_month>{_MONTH}),?\s+(?P<d_year>\d{{4}})\b",
    re.I,
)
_MONTH_SPAN = re.compile(
    rf"\b(?P<name>{_MONTH})\s+(?P<en_year>\d{{4}})\b"
    r"|(?<!\d)(?P<year>\d{4})(?:\s*年\s*(?P<zh>\d{1,2})\s*月|[-/](?P<iso>\d{1,2})(?![\d/-]))",
    re.I,
)
_SEASON_EN = r"spring|summer|autumn|fall|winter"
_SEASON_ZH = r"[春夏秋冬](?:天|季)"
_SEASON_YEAR = re.compile(
    rf"\b(?P<en>{_SEASON_EN})(?:\s+of)?\s+(?P<year>\d{{4}})\b"
    rf"|(?<!\d)(?P<zh_year>\d{{4}})\s*年\s*(?P<zh>{_SEASON_ZH})",
    re.I,
)
_YEAR = re.compile(r"(?<!\d)(?P<year>\d{4})(?!\d)(?P<zh>\s*年)?")
_YEAR_CUE = re.compile(r"\b(?:in|since|during|from|until|by|of|year|before|after|between)\s*$")
_PRICE_SUFFIX = re.compile(r"^\s*(?:usd\b|dollars?\b|euros?\b|元|块)", re.I)
_BETWEEN = re.compile(r"\bbetween\s*$", re.I)
_FROM = re.compile(r"\bfrom\s*$", re.I)
_RANGE_LINK = re.compile(r"\s*(and|to|through|[-–—]|到|至)\s*", re.I)
_BOUNDARY = re.compile(r"\b(after|since|before|until)\s*$|(早于|先于|晚于|自从|自)\s*$", re.I)
_BOUNDARY_SUFFIX = re.compile(r"^\s*(之前|以前|前(?!后)|之后|以后|以来)")
_QUESTION_DATE = re.compile(r"(?m)^Question date:[^\r\n]*(?:\r?\n|$)", re.I)
_EXPLICIT = re.compile(r"\d{4}-\d{2}(?:-\d{2})?")

_EN_NUMBERS = {word: number for number, word in enumerate((
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
), 1)}
_ZH_DIGITS = {word: number for number, word in enumerate("一二三四五六七八九", 1)}
_ZH_DIGITS["两"] = 2
_RELATIVE_EN = re.compile(
    r"\b(?P<exact>the day before yesterday|day before yesterday|yesterday|today|tomorrow|recently)\b"
    r"|\b(?P<weekday_prefix>last|this past)\s+(?P<weekday>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    rf"|\b(?P<direction>last|this|next)\s+(?P<unit>weekend|week|month|year|{_SEASON_EN})\b"
    rf"|\b(?:for|in|during|over)\s+(?:the\s+)?(?P<season>{_SEASON_EN})\b"
    rf"|\b(?P<number>\d{{1,6}}|{'|'.join(_EN_NUMBERS)}|a couple of|a few)\s+"
    r"(?P<ago_unit>day|week|month|year)s?\s+ago\b",
    re.I,
)
_RELATIVE_ZH = re.compile(
    rf"(?P<season_year>前年|去年|今年|明年)\s*(?P<season>{_SEASON_ZH})"
    r"|上(?:周|星期|礼拜)\s*(?:星期|礼拜)?(?P<weekday>[一二三四五六日天])"
    r"|(?<![\d一二三四五六七八九十两])(?P<number>\d{1,6}|[一二三四五六七八九两]?十[一二三四五六七八九]?|[一二三四五六七八九两])"
    r"\s*(?P<unit>个?星期|个?月|天|周|年)前"
    r"|(?P<exact>前天|昨天|今天|明天|最近|近来|上周末|这周末|本周末|下周末|上周|这周|本周|下周|"
    r"上个月|这个月|本月|下个月|前年|去年|今年|明年)"
)
_WEEKDAYS = {word: index for index, word in enumerate(
    ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
)}
_ZH_WEEKDAYS = dict(zip("一二三四五六日天", (0, 1, 2, 3, 4, 5, 6, 6)))
_SEASONS = {"spring": 3, "summer": 6, "autumn": 9, "winter": 12}
_SEASON_ALIAS = {"fall": "autumn", "春": "spring", "夏": "summer", "秋": "autumn", "冬": "winter"}
_DIRECTIONS = {"last": -1, "this": 0, "next": 1, "前年": -2, "去年": -1, "今年": 0, "明年": 1}
_EN_EXACT = {"the day before yesterday": ("day", -2), "day before yesterday": ("day", -2),
             "yesterday": ("day", -1), "today": ("day", 0), "tomorrow": ("day", 1)}
_ZH_EXACT = {
    "前天": ("day", -2), "昨天": ("day", -1), "今天": ("day", 0), "明天": ("day", 1),
    "上周末": ("weekend", -1), "这周末": ("weekend", 0), "本周末": ("weekend", 0), "下周末": ("weekend", 1),
    "上周": ("week", -1), "这周": ("week", 0), "本周": ("week", 0), "下周": ("week", 1),
    "上个月": ("month", -1), "这个月": ("month", 0), "本月": ("month", 0), "下个月": ("month", 1),
    **{name: ("year", offset) for name, offset in _DIRECTIONS.items() if name.endswith("年")},
}
_ZH_UNITS = {"天": "day", "周": "week", "星期": "week", "个星期": "week", "月": "month", "个月": "month", "年": "year"}
_STRIP_STOP = (
    "a an and are as at after before between by did do does for from had has have how i in is it many of on s "
    "since the to through until was were what when where which who why with 相隔 什么时候 什么 哪些 哪天 请问"
)
_STOP_KEYS = frozenset(key for group in index_terms(_STRIP_STOP) for key in group.split()) | {"zzhanboundaryzz"}

Bounds = tuple[int, int, TemporalGranularity]
RelativeSpec = tuple[str, int, int]
MAX_TEMPORAL_MENTIONS = 16


@dataclass(frozen=True, slots=True)
class _Found:
    start: int
    end: int
    bounds: Bounds | None = None
    relative: RelativeSpec | None = None


def datetime_to_ms(value: datetime) -> int:
    delta = (value if value.tzinfo is not None else value.replace(tzinfo=UTC)) - _EPOCH
    return delta // timedelta(milliseconds=1)


def datetime_from_ms(value: int) -> datetime:
    return _EPOCH + timedelta(milliseconds=value)


def _days(start: date, end: date, granularity: TemporalGranularity) -> Bounds:
    return ((start - _EPOCH.date()).days * _DAY_MS,
            (end - _EPOCH.date()).days * _DAY_MS + _DAY_MS - 1, granularity)


def _month_bounds(year: int, month: int) -> Bounds:
    return _days(date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]), "month")


def _year_bounds(year: int) -> Bounds:
    return _days(date(year, 1, 1), date(year, 12, 31), "year")


def _season_bounds(year: int, season: str) -> Bounds:
    first = _SEASONS[season]
    last_year, last_month = (year + 1, 2) if first == 12 else (year, first + 2)
    return _days(date(year, first, 1), date(last_year, last_month, calendar.monthrange(last_year, last_month)[1]), "season")


def _parse_date(match: re.Match[str]) -> date:
    if match["year"]:
        return date(int(match["year"]), int(match["month"]), int(match["day"]))
    if match["c_year"]:
        return date(int(match["c_year"]), int(match["c_month"]), int(match["c_day"]))
    year = match["e_year"] or match["d_year"]
    month = match["e_month"] or match["d_month"]
    day = match["e_day"] or match["d_day"]
    return date(int(year), _MONTH_NUMBERS[month[:3].lower()], int(day.rstrip("stndrhSTNDRH")))


def _recorded_date(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        pass
    for match in _DATE.finditer(value):
        try:
            return datetime.combine(_parse_date(match), datetime.min.time(), UTC)
        except ValueError:
            continue
    return None


def recorded_datetime(content: str) -> datetime | None:
    """Read a transcript's recorded date from its existing provenance header."""
    header = _RECORDED_HEADER.match(content)
    return _recorded_date(header["date"].strip()) if header else None


def parse_explicit_occurred(value: str) -> Bounds | None:
    """Accept the ISO calendar-day and calendar-month values allowed in extraction."""
    text = value.strip()
    if not _EXPLICIT.fullmatch(text):
        return None
    try:
        if len(text) == 7:
            return _month_bounds(int(text[:4]), int(text[5:]))
        day = date.fromisoformat(text)
        return _days(day, day, "day")
    except ValueError:
        return None


def _season_name(en: str | None, zh: str | None = None) -> str:
    value = en.lower() if en else zh[0]
    return _SEASON_ALIAS.get(value, value)


def _number(text: str) -> int:
    if text.isdecimal():
        return int(text)
    if text in _EN_NUMBERS:
        return _EN_NUMBERS[text]
    if "十" in text:
        tens, ones = text.split("十")
        return _ZH_DIGITS.get(tens, 1) * 10 + _ZH_DIGITS.get(ones, 0)
    return _ZH_DIGITS[text]


def _english_relative(match: re.Match[str]) -> RelativeSpec:
    if exact := match["exact"]:
        if exact.lower() == "recently":
            return "day", -29, 0
        unit, offset = _EN_EXACT[exact.lower()]
    elif weekday := match["weekday"]:
        unit, offset = "weekday", _WEEKDAYS[weekday.lower()]
    elif unit := match["unit"]:
        unit = _season_name(unit)
        offset = _DIRECTIONS[match["direction"].lower()]
    elif season := match["season"]:
        unit, offset = _season_name(season), 0
    else:
        unit, number = match["ago_unit"].lower(), match["number"].lower()
        if number == "a couple of":
            return unit, -3, -2
        if number == "a few":
            return unit, -5, -2
        offset = -_number(number)
    return unit, offset, offset


def _chinese_relative(match: re.Match[str]) -> RelativeSpec:
    if year := match["season_year"]:
        unit, offset = _season_name(None, match["season"]), _DIRECTIONS[year]
    elif weekday := match["weekday"]:
        unit, offset = "weekday", _ZH_WEEKDAYS[weekday]
    elif number := match["number"]:
        unit, offset = _ZH_UNITS[match["unit"]], -_number(number)
    else:
        exact = match["exact"]
        if exact in {"最近", "近来"}:
            return "day", -29, 0
        unit, offset = _ZH_EXACT[exact]
    return unit, offset, offset


def _nonoverlapping(matches: list[_Found]) -> Iterator[_Found]:
    end = 0
    for item in sorted(matches, key=lambda match: (match.start, -match.end)):
        if item.start >= end:
            end = item.end
            if item.bounds is not None or item.relative is not None:
                yield item


def _time_expressions(value: str, *, allow_range_years: bool = False) -> Iterator[_Found]:
    matches = []
    for match in _DATE.finditer(value):
        try:
            day = _parse_date(match)
            bounds = _days(day, day, "day")
        except ValueError:
            bounds = None
        matches.append(_Found(*match.span(), bounds))
    for match in _MONTH_SPAN.finditer(value):
        try:
            if name := match["name"]:
                bounds = _month_bounds(int(match["en_year"]), _MONTH_NUMBERS[name[:3].lower()])
            else:
                bounds = _month_bounds(int(match["year"]), int(match["zh"] or match["iso"]))
        except ValueError:
            bounds = None
        matches.append(_Found(*match.span(), bounds))
    for match in _SEASON_YEAR.finditer(value):
        try:
            bounds = _season_bounds(int(match["year"] or match["zh_year"]), _season_name(match["en"], match["zh"]))
        except ValueError:
            bounds = None
        matches.append(_Found(*match.span(), bounds))
    for match in _YEAR.finditer(value):
        year = int(match["year"])
        if year == 0 or _PRICE_SUFFIX.match(value[match.end():]):
            continue
        prefix = value[max(0, match.start() - 24):match.start()].lower()
        has_year_context = bool(match["zh"] or _YEAR_CUE.search(prefix))
        plausible_bare_year = 1900 <= year <= 2100 and (allow_range_years or value.strip(" ?!.。？！") == match["year"])
        if has_year_context or plausible_bare_year:
            matches.append(_Found(*match.span(), _year_bounds(year)))
    matches.extend(_Found(*match.span(), relative=_english_relative(match)) for match in _RELATIVE_EN.finditer(value))
    matches.extend(_Found(*match.span(), relative=_chinese_relative(match)) for match in _RELATIVE_ZH.finditer(value))
    return _nonoverlapping(matches)


def _relative_window(anchor: date, unit: str, offset: int) -> Bounds:
    if unit == "day":
        day = anchor + timedelta(days=offset)
        return _days(day, day, "day")
    if unit == "weekday":
        day = anchor - timedelta(days=(anchor.weekday() - offset) % 7 or 7)
        return _days(day, day, "day")
    if unit == "week":
        monday = anchor + timedelta(days=offset * 7 - anchor.weekday())
        return _days(monday, monday + timedelta(days=6), "week")
    if unit == "weekend":
        saturday = anchor + timedelta(days=offset * 7 + 5 - anchor.weekday())
        return _days(saturday, saturday + timedelta(days=1), "range")
    if unit == "month":
        year, month = divmod(anchor.year * 12 + anchor.month - 1 + offset, 12)
        return _month_bounds(year, month + 1)
    if unit == "year":
        return _year_bounds(anchor.year + offset)
    return _season_bounds(anchor.year + offset, unit)


def _resolve_relative(spec: RelativeSpec, anchor: date) -> Bounds | None:
    unit, first, last = spec
    try:
        start, end, granularity = _relative_window(anchor, unit, first)
        if first != last:
            _, end, _ = _relative_window(anchor, unit, last)
            granularity = "range"
        return start, end, granularity
    except (KeyError, ValueError, OverflowError):
        return None


def _relative_granularity(spec: RelativeSpec) -> TemporalGranularity:
    unit, first, last = spec
    if first != last or unit == "weekend":
        return "range"
    if unit in _SEASONS:
        return "season"
    if unit == "weekday":
        return "day"
    return unit


def extract_temporal_mentions(
    content: str, *, fallback_created_at: datetime, recorded_anchor: datetime | None = None,
    explicit_occurred: tuple[str | None, str | None] = (None, None),
) -> list[TemporalMention]:
    header = _RECORDED_HEADER.match(content)
    parsed = _recorded_date(header["date"].strip()) if header else None
    anchor = parsed or recorded_anchor or fallback_created_at
    day = (anchor.astimezone(UTC) if anchor.tzinfo is not None else anchor).date()
    start, end, granularity = _days(day, day, "day")
    anchor_text = header["date"].strip() if parsed and header else day.isoformat()
    output = [TemporalMention("recorded", granularity, start, end, anchor_text)]
    explicit_start, explicit_end = (parse_explicit_occurred(value) if value is not None else None
                                    for value in explicit_occurred)
    if explicit_start is not None or explicit_end is not None:
        first, last, unit = explicit_start or explicit_end
        text = explicit_occurred[0] if explicit_start is not None else explicit_occurred[1]
        if explicit_start is not None and explicit_end is not None and explicit_end[1] >= first:
            last, unit = explicit_end[1], "range"
            text = f"{text} to {explicit_occurred[1]}"
        output.append(TemporalMention("event", unit, first, last, text or ""))

    seen = {(item.span_kind, item.start_ms, item.end_ms) for item in output}
    body = content[header.end():] if header else content
    for item in _time_expressions(body):
        bounds = item.bounds or _resolve_relative(item.relative, day)
        if bounds is None:
            continue
        start, end, unit = bounds
        key = ("event", start, end)
        if key not in seen:
            output.append(TemporalMention("event", unit, start, end, body[item.start:item.end]))
            seen.add(key)
        if len(output) >= MAX_TEMPORAL_MENTIONS:
            break
    return output


def _absolute_query(text: str, expressions: list[_Found]) -> TemporalQuery | None:
    for left, right in zip(expressions, expressions[1:]):
        if left.bounds is None or right.bounds is None:
            continue
        prefix = text[:left.start]
        bridge = _RANGE_LINK.fullmatch(text[left.end:right.start])
        if bridge is None:
            continue
        connector = bridge[1].lower()
        if connector in {"到", "至", "-", "–", "—"} or (connector == "and" and _BETWEEN.search(prefix)) or (
            connector in {"to", "through"} and _FROM.search(prefix)
        ):
            start, end = min(left.bounds[0], right.bounds[0]), max(left.bounds[1], right.bounds[1])
            return TemporalQuery(start, end, "range", "range", text[left.start:right.end])
    return None


def _absolute_boundary(text: str, item: _Found) -> TemporalQuery:
    start, end, unit = item.bounds
    prefix = _BOUNDARY.search(text[:item.start])
    suffix = _BOUNDARY_SUFFIX.match(text[item.end:])
    cue = (prefix[1] or prefix[2]).lower() if prefix else suffix[1] if suffix else ""
    anchor_text = text[item.start:item.end]
    if cue in {"before", "早于", "先于", "之前", "以前", "前"} and start > _MIN_MS:
        return TemporalQuery(_MIN_MS, start - 1, "range", "before", anchor_text)
    if cue in {"after", "晚于", "之后", "以后"} and end < _MAX_MS:
        return TemporalQuery(end + 1, _MAX_MS, "range", "after", anchor_text)
    if cue in {"since", "自从", "自", "以来"}:
        return TemporalQuery(start, _MAX_MS, "range", "since", anchor_text)
    if cue == "until":
        return TemporalQuery(_MIN_MS, end, "range", "before", anchor_text)
    return TemporalQuery(start, end, unit, "absolute", anchor_text)


def parse_temporal_query(query: str) -> TemporalQuery | None:
    """Find one bounded occurrence-time intent or a specification awaiting an anchor."""
    text = _QUESTION_DATE.sub("", query)
    expressions = list(_time_expressions(text))
    if interval := _absolute_query(text, expressions):
        return interval
    if re.search(r"\b(?:between|from)\b.+\b(?:and|to|through)\b", text, re.I):
        if interval := _absolute_query(text, list(_time_expressions(text, allow_range_years=True))):
            return interval
    for item in expressions:
        if item.bounds is not None:
            return _absolute_boundary(text, item)
        if item.relative is not None:
            return TemporalQuery(None, None, _relative_granularity(item.relative), "relative",
                                 text[item.start:item.end], item.relative)
    if (season := text.strip(" ?!。？！").lower()) in _SEASONS or season == "fall":
        return TemporalQuery(None, None, "season", "relative", text.strip(), (_season_name(season), 0, 0))
    return None


def resolve_temporal_query(query: TemporalQuery, anchor: datetime | int) -> TemporalQuery | None:
    """Return a concrete occurrence-time range under a scoped UTC anchor."""
    if query.relative_spec is None:
        return query
    try:
        instant = datetime_from_ms(anchor) if isinstance(anchor, int) else anchor
        day = (instant.astimezone(UTC) if instant.tzinfo is not None else instant).date()
    except (ValueError, OverflowError):
        return None
    bounds = _resolve_relative(query.relative_spec, day)
    return replace(query, start_ms=bounds[0], end_ms=bounds[1], granularity=bounds[2]) if bounds else None


def temporal_query_terms(text: str) -> set[str]:
    """Get lexical query keys after removing occurrence dates and temporal glue."""
    text = _QUESTION_DATE.sub("", text)
    chunks, offset = [], 0
    for item in _time_expressions(text):
        chunks.append(text[offset:item.start])
        offset = item.end
    chunks.append(text[offset:])
    words, identifiers = index_terms(" ".join(chunks))
    return (set(words.split()) | set(identifiers.split())) - _STOP_KEYS
