"""Validate grounded arithmetic plans and compute results without a provider."""

import calendar
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from memweave.schemas import Scope, Turn

from .calculation_intent import CalculationIntent, Comparison, Operation
from .extractor import cited_numbers
from .source import _RECORDED_HEADER, is_assistant_turn
from .temporal import extract_temporal_mentions, recorded_datetime
from .write_policy import assertion_stance, user_sentences


OperandRole = Literal["start", "end", "left", "right", "entry"]
CalculationStatus = Literal["verified", "bounded_count", "insufficient", "conflict", "unit_mismatch"]


class CalculationOperand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    turn_id: str = Field(min_length=1, max_length=128)
    quote: str = Field(min_length=1, max_length=1024)
    literal: str = Field(min_length=1, max_length=128)
    role: OperandRole
    event_key: str | None = Field(default=None, min_length=1, max_length=160)


class CalculationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    operation: Operation
    # An empty submission is an explicit request for missing evidence.
    operands: list[CalculationOperand] = Field(max_length=24)


@dataclass(frozen=True)
class CalculationResult:
    status: CalculationStatus
    operation: Operation | None = None
    value: Decimal | int | str | None = None
    unit: str | None = None
    source_turn_ids: tuple[str, ...] = ()
    values: tuple[str, ...] = ()
    comparison: Comparison | None = None
    missing_operands: bool = False


@dataclass(frozen=True)
class _GroundedOperand:
    operand: CalculationOperand
    turn: Turn
    start: int
    anchored_date: date | None = None


_ROLES = {
    "elapsed": ("start", "end"),
    "count": ("entry",),
    "sum": ("entry",),
    "difference": ("left", "right"),
    "compare": ("left", "right"),
}
_CURRENCIES = {
    "usd": "USD", "us dollar": "USD", "us dollars": "USD", "美元": "USD", "美金": "USD",
    "$": "$", "dollar": "$", "dollars": "$", "cad": "CAD", "aud": "AUD",
    "cny": "CNY", "rmb": "CNY", "人民币": "CNY", "元人民币": "CNY", "元": "CNY", "块": "CNY", "块钱": "CNY",
    "yuan": "CNY", "chinese yuan": "CNY", "jpy": "JPY", "日元": "JPY", "¥": "¥",
    "eur": "EUR", "euro": "EUR", "euros": "EUR", "欧元": "EUR", "€": "EUR",
    "gbp": "GBP", "英镑": "GBP", "£": "£",
}
_CURRENCY_SIGN_UNITS = {"$": {"USD", "CAD", "AUD"}, "¥": {"CNY", "JPY"}, "£": {"GBP"}}
_UNITS = {**_CURRENCIES, "kg": "kg", "g": "g", "km": "km", "m": "m", "cm": "cm", "人": "人",
          "件": "件", "次": "次", "个": "个", "份": "份", "items": "item", "item": "item",
          "hours": "hour", "hour": "hour", "小时": "hour", "days": "day", "day": "day", "天": "day",
          "weeks": "week", "week": "week", "周": "week", "个月": "month", "months": "month", "month": "month",
          "mpg": "mpg", "mile per gallon": "mpg", "miles per gallon": "mpg", "views": "view", "view": "view",
          "次观看": "view", "次浏览": "view"}
_CURRENCY = "|".join(map(re.escape, sorted(_CURRENCIES, key=len, reverse=True)))
_UNIT = "|".join(map(re.escape, sorted(_UNITS, key=len, reverse=True)))
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|[零〇一二三四五六七八九十百千万亿两点壹贰叁肆伍陆柒捌玖拾佰仟萬億]+|[0-9]+(?:\.[0-9]+)?[万亿]"
_NUMERIC_LITERAL = re.compile(rf"(?:(?P<prefix>{_CURRENCY})\s*)?(?P<number>[+\-负]?(?:{_NUMBER}))(?:\s*(?P<unit>{_UNIT}))?", re.I)
_NUMBER_EDGE = re.compile(r"[0-9零〇一二三四五六七八九十百千万亿两点$€£¥+\-−/%]")
_UNIT_AFTER = re.compile(rf"\s*(?:{_UNIT})(?![a-z])|\s+(?:per\b|a\s+(?:day|week|month|year)\b)|\s*[%°]", re.I)
_BARE_UNIT_AFTER = re.compile(r"\s*(?!(?:and|or|for|from|to|in|on|was|is|were|are)\b)[a-z]", re.I)
_CURRENCY_BEFORE = re.compile(rf"(?:{_CURRENCY})\s*$", re.I)
_CHINESE_AMOUNT_UNIT = re.compile(r"\s*[毫厘升盒瓶包组张条米码粒克公斤万亿]")
_FULL_DATE = re.compile(r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|"
                        r"[A-Za-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}|"
                        r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\.?,?\s+\d{4})", re.I)
_MONTH_DAY = re.compile(r"(?:[a-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?|\d{1,2}\s*月\s*\d{1,2}\s*[日号])", re.I)
_SLASH_DAY = re.compile(r"([0-9]{1,2})/([0-9]{1,2})")
_DAY_OF_MONTH = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+of\s+([a-z]+\.?)(?:[ ,]+(\d{4}))?", re.I)
_RELATIVE_DAYS = {"today": 0, "yesterday": -1, "tomorrow": 1, "今天": 0, "昨天": -1, "明天": 1,
                  "前天": -2, "the day before yesterday": -2, "day before yesterday": -2}
_SAME_DAY = re.compile(r"\btoday\b|今天|今日", re.I)
_NON_OBSERVED = re.compile(
    r"\b(?:not|never|will|would|shall|plan(?:ned|s)?\s+to|going\s+to)\b|n[’']t\b|[’']ll\b"
    r"|没有|还没|尚未|未能|打算|计划|预计|将于", re.I,
)
_UNCERTAIN_OPERAND = re.compile(
    r"\b(?:may|might|could)\s+(?:have|be|begin|start|end|finish|complete|cost|spend|pay|occur|happen|take)\b",
    re.I,
)
_UNIT_LABELS_ZH = {
    "day": "天", "week": "周", "month": "个月", "year": "年", "hour": "小时", "item": "项", "view": "次观看",
}


def _date_from_literal(text: str, turn: Turn) -> date | None:
    normalized = unicodedata.normalize("NFKC", text).strip()
    recorded = recorded_datetime(turn.content)
    if match := _DAY_OF_MONTH.fullmatch(normalized):
        day, month, year = match.groups()
        normalized = f"{month} {day}" + (f" {year}" if year else "")
    if normalized.casefold() in _RELATIVE_DAYS:
        if recorded is None and _RECORDED_HEADER.match(turn.content):
            return None
        anchor = recorded or turn.created_at
        return anchor.date() + timedelta(days=_RELATIVE_DAYS[normalized.casefold()])
    slash = _SLASH_DAY.fullmatch(normalized)
    if slash or _MONTH_DAY.fullmatch(normalized):
        if recorded is None:
            return None
        if slash:
            first, second = map(int, slash.groups())
            if first <= 12 and second <= 12 and first != second:
                return None
            month, day_of_month = sorted((first, second))
        # A year-free date is usable only when it belongs unambiguously near the source date.
        candidates = []
        for year in range(max(1, recorded.year - 1), min(9999, recorded.year + 1) + 1):
            if slash:
                dated = f"{year:04}-{month:02}-{day_of_month:02}"
            else:
                dated = f"{year}年{normalized}" if "月" in normalized else f"{normalized} {year}"
            if day := _absolute_date(dated, turn.created_at):
                if abs((day - recorded.date()).days) <= 182:
                    candidates.append(day)
        return candidates[0] if len(candidates) == 1 else None
    return _absolute_date(normalized, turn.created_at)


def _absolute_date(text: str, created_at: datetime) -> date | None:
    if not _FULL_DATE.fullmatch(text):
        return None
    for mention in extract_temporal_mentions(text, fallback_created_at=created_at):
        if mention.span_kind == "event" and mention.granularity == "day" and mention.anchor_text == text:
            return date(1970, 1, 1) + timedelta(milliseconds=mention.start_ms)
    return None


def _number_from_literal(evidence: _GroundedOperand) -> tuple[Decimal, str | None] | None:
    literal = evidence.operand.literal
    text = unicodedata.normalize("NFKC", literal).strip()
    match = _NUMERIC_LITERAL.fullmatch(text)
    if match is None:
        return None
    prefix, number, suffix = match.group("prefix", "number", "unit")
    prefix_unit = _CURRENCIES[prefix.lower()] if prefix else None
    suffix_unit = _UNITS[suffix.lower()] if suffix else None
    if prefix_unit and suffix_unit and prefix_unit != suffix_unit:
        if suffix_unit not in _CURRENCY_SIGN_UNITS.get(prefix_unit, set()):
            return None
        unit = suffix_unit
    else:
        unit = prefix_unit or suffix_unit
    before = unicodedata.normalize("NFKC", evidence.turn.content[max(0, evidence.start - 12):evidence.start])
    end = evidence.start + len(literal)
    after = unicodedata.normalize("NFKC", evidence.turn.content[end:end + 16])
    if before and (_NUMBER_EDGE.fullmatch(before[-1]) or re.search(r"\d[.,:]$", before)
                   or _CURRENCY_BEFORE.search(before)):
        return None
    if after and (_NUMBER_EDGE.fullmatch(after[0]) or re.match(r"[.,:]\d", after) or _UNIT_AFTER.match(after)):
        return None
    if unit is None and (_BARE_UNIT_AFTER.match(after) or _CHINESE_AMOUNT_UNIT.match(after)):
        return None
    if len(number) > 24:
        return None
    with localcontext() as context:
        context.prec = 60
        values = cited_numbers(number)
    if len(values) != 1:
        return None
    return next(iter(values)), unit


def _ground(
    plan: CalculationPlan, turns: Sequence[Turn], scope: Scope, before_seq: int | None, as_of: datetime | None,
) -> list[_GroundedOperand]:
    visible = {
        turn.turn_id: turn for turn in turns
        if (turn.tenant_id, turn.user_id, turn.project_id, turn.task_id)
        == (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id)
        and not is_assistant_turn(turn)
        and (before_seq is None or turn.turn_seq < before_seq)
        and (as_of is None or turn.created_at <= as_of)
    }
    grounded = []
    for operand in plan.operands:
        turn = visible.get(operand.turn_id)
        if turn is None or operand.quote != operand.quote.strip() or operand.literal != operand.literal.strip():
            continue
        header = _RECORDED_HEADER.match(turn.content)
        body_start = header.end() if header else 0
        quote_start = turn.content.find(operand.quote)
        literal_pos = operand.quote.find(operand.literal)
        if (quote_start < 0 or turn.content.find(operand.quote, quote_start + 1) >= 0
                or (literal_pos >= 0 and operand.quote.find(operand.literal, literal_pos + 1) >= 0)
                or assertion_stance(operand.quote) != "asserted"):
            continue
        literal_start = quote_start + literal_pos
        if literal_pos < 0 or literal_start < body_start:
            if header is not None and plan.operation in {"elapsed", "count", "compare"}:
                quoted_body = operand.quote[max(0, body_start - quote_start):]
                anchor = _verified_recorded_date(operand, turn, header["date"].strip(), quoted_body)
                if anchor is not None:
                    grounded.append(_GroundedOperand(operand, turn, header.start("date"), anchor))
            continue
        sentence = next((span.text for span in user_sentences(turn.content[body_start:])
                         if span.start() <= literal_start - body_start < span.end()), None)
        if sentence is not None and assertion_stance(sentence) == "asserted" and not _UNCERTAIN_OPERAND.search(sentence):
            grounded.append(_GroundedOperand(operand, turn, literal_start))
    return grounded


def _verified_recorded_date(operand: CalculationOperand, turn: Turn, recorded_text: str, quoted_body: str) -> date | None:
    """A recorded date is an event date only when the quoted event explicitly happened today."""
    recorded = recorded_datetime(turn.content)
    date_literal = re.sub(r"\s+\([^()]+\)$", "", operand.literal)
    if (recorded is None or operand.literal not in recorded_text or
            (operand.literal != recorded_text and _date_from_literal(date_literal, turn) != recorded.date())):
        return None
    sentences = [span.text for span in user_sentences(quoted_body)]
    if operand.event_key is None and len(sentences) != 1:
        return None
    matches = [sentence for sentence in sentences
               if _SAME_DAY.search(sentence) and assertion_stance(sentence) == "asserted"
               and not (_UNCERTAIN_OPERAND.search(sentence) or _NON_OBSERVED.search(sentence))
               and (operand.event_key is None or _event_identity(operand.event_key, sentence))]
    if len(matches) != 1:
        return None
    if any(mention.span_kind == "event" and not _SAME_DAY.fullmatch(mention.anchor_text)
           for mention in extract_temporal_mentions(matches[0], fallback_created_at=recorded)):
        return None
    return recorded.date()


def _date_operand(evidence: _GroundedOperand) -> date | None:
    if evidence.anchored_date is not None:
        return evidence.anchored_date
    literal = evidence.operand.literal
    end = evidence.start + len(literal)
    before = evidence.turn.content[max(0, evidence.start - 12):evidence.start]
    after = evidence.turn.content[end:end + 12]
    if (before and before[-1].isascii() and (before[-1].isalnum() or before[-1] in "-/")) or (
        after and after[0].isascii() and (after[0].isalnum() or after[0] in "-/")
    ):
        return None
    normalized = unicodedata.normalize("NFKC", literal)
    if (_MONTH_DAY.fullmatch(normalized) or _SLASH_DAY.fullmatch(normalized)) and (
        re.search(r"\d{4}\s*年?\s*$", before) or re.match(r"\s*,?\s*\d{4}\b", after)
    ):
        return None
    if _SLASH_DAY.fullmatch(normalized) and (
        re.search(r"\d[.,:/-]\s*$", before) or re.match(r"\s*[/％%]|[.,:]\d", after)
        or re.match(r"\s*(?:of\b|cup|tsp|tbsp|inch|kg\b|lit(?:er|re)|份|杯|勺|公斤)", after, re.I)
    ):
        return None
    try:
        return _date_from_literal(literal, evidence.turn)
    except (ValueError, OverflowError):
        return None


def _elapsed(start: date, end: date, unit: str | None) -> tuple[int, str]:
    days = (end - start).days
    if unit == "week" and days % 7 == 0:
        return days // 7, "week"
    if unit in {"month", "year"}:
        months = (end.year - start.year) * 12 + end.month - start.month
        if end.day == min(start.day, calendar.monthrange(end.year, end.month)[1]):
            if unit == "month":
                return months, "month"
            if months % 12 == 0:
                return months // 12, "year"
    return days, "day"


def verify_calculation(
    intent: CalculationIntent, plan: CalculationPlan, turns: Sequence[Turn], scope: Scope, *,
    before_seq: int | None = None, as_of: datetime | None = None,
) -> CalculationResult:
    operation = intent.operation
    if (plan.operation != operation or any(item.role not in _ROLES[operation] for item in plan.operands)
            or (operation == "compare" and intent.comparison is None)):
        return CalculationResult("insufficient", operation)
    if not plan.operands:
        return CalculationResult("insufficient", operation, missing_operands=True)
    grounded = _ground(plan, turns, scope, before_seq, as_of)
    if operation == "count":
        return _verify_count(intent, grounded)

    date_based = operation == "elapsed" or (operation == "compare" and intent.comparison in {"earlier", "later"})
    parsed = [(item, _date_operand(item) if date_based else _number_from_literal(item)) for item in grounded]
    verified = [(item, value) for item, value in parsed if value is not None]
    sources = tuple(dict.fromkeys(item.turn.turn_id for item, _ in verified))
    if len(verified) != len(plan.operands):
        return CalculationResult("insufficient", operation, source_turn_ids=sources)

    groups = {role: {value for item, value in verified if item.operand.role == role} for role in _ROLES[operation]}
    if operation != "sum" and any(len(values) > 1 for values in groups.values()):
        return CalculationResult("conflict", operation, source_turn_ids=sources)
    if not all(groups.values()):
        return CalculationResult("insufficient", operation, source_turn_ids=sources, missing_operands=True)

    if date_based:
        first, second = (next(iter(values)) for values in groups.values())
        if operation == "elapsed":
            if second < first:
                return CalculationResult("conflict", operation, source_turn_ids=sources)
            answer, unit = _elapsed(first, second, intent.unit)
        else:
            answer, unit = _comparison(first, second, intent.comparison), None
        return CalculationResult("verified", operation, answer, unit, sources,
                                 (first.isoformat(), second.isoformat()), comparison=intent.comparison)

    # Identical occurrences in the exact same source are never added twice. Distinct source literals can have equal values.
    numbers = {
        (item.turn.turn_id, item.start, item.operand.role): value for item, value in verified
    }
    if operation == "sum" and len(numbers) < 2:
        return CalculationResult("insufficient", operation, source_turn_ids=sources, missing_operands=True)
    units = {unit for _, unit in numbers.values()}
    if len(units) != 1:
        return CalculationResult("unit_mismatch", operation, source_turn_ids=sources)
    unit = next(iter(units))
    with localcontext() as context:
        context.prec = 60
        if operation == "sum":
            answer = sum((number for number, _ in numbers.values()), Decimal(0))
            values = tuple(_decimal_text(number) for number, _ in numbers.values())
        else:
            left, right = (next(iter(values))[0] for values in groups.values())
            answer = left - right if operation == "difference" else _comparison(left, right, intent.comparison)
            values = (_decimal_text(left), _decimal_text(right))
    return CalculationResult("verified", operation, answer, unit, sources, values, comparison=intent.comparison)


def _verify_count(intent: CalculationIntent, grounded: Sequence[_GroundedOperand]) -> CalculationResult:
    window = None
    if intent.window is not None:
        if intent.anchor is None:
            return CalculationResult("insufficient", "count")
        try:
            window = intent.window.bounds(intent.anchor)
        except (ValueError, OverflowError):
            return CalculationResult("insufficient", "count")

    found = {}
    for item in grounded:
        key = item.operand.event_key
        if key is None or key.strip() != key or not any(c.isalpha() for c in key):
            continue
        identity = _event_identity(key, item.operand.quote)
        if not identity:
            continue
        if window is None and item.operand.literal != key:
            continue
        if window is not None and (key in item.operand.literal or item.operand.literal in key):
            continue
        day = _date_operand(item) if window else None
        if window is not None and (day is None or not window[0] <= day <= window[1]):
            continue
        found.setdefault((identity, day), (key, item.turn.turn_id))
    if not found:
        return CalculationResult("insufficient", "count")
    return CalculationResult("bounded_count", "count", len(found), "item",
                             tuple(dict.fromkeys(turn_id for _, turn_id in found.values())),
                             tuple(label for label, _ in found.values()))


def _event_identity(label: str, quote: str) -> tuple[str, ...]:
    """Use only words present in the verified quote, independent of display order and punctuation."""
    words = Counter(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", label).casefold()))
    if label not in quote:
        available = Counter(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", quote).casefold()))
        if words - available:
            return ()
    return tuple(sorted(words.keys() - {"a", "an", "at", "for", "in", "of", "on", "the"}))


def _comparison(left: date | Decimal, right: date | Decimal, direction: str | None) -> str:
    if left == right:
        return "equal"
    prefer_smaller = direction in {"earlier", "smaller"}
    return "left" if (left < right) == prefer_smaller else "right"


def _decimal_text(value: Decimal | int) -> str:
    if not value:
        return "0"
    text = format(value, "f") if isinstance(value, Decimal) else str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _format_quantity(value: Decimal | int | str, unit: str | None, english: bool) -> str:
    text = value if isinstance(value, str) else _decimal_text(value)
    if unit in {"$", "€", "£", "¥"}:
        return f"{unit}{text}"
    if unit is None:
        return text
    if english and unit in _UNIT_LABELS_ZH and text not in {"1", "-1"}:
        return f"{text} {unit}s"
    label = unit if english else (_UNIT_LABELS_ZH.get(unit, unit) if unit != "CNY" else "元")
    return f"{text} {label}"


def format_calculation(result: CalculationResult, language: Literal["en", "zh"]) -> str:
    english = language == "en"
    if result.status == "bounded_count":
        listing = (", " if english else "、").join(result.values)
        if english:
            return f"I verified {result.value} distinct records: {listing}. The records may be incomplete."
        return f"我核实了 {result.value} 条不同记录：{listing}。现有记录可能不全。"
    if result.status == "conflict":
        return ("The source values conflict. Which record should I use?" if english
                else "来源记录中的数值或日期互相冲突。请确认应以哪条记录为准。")
    if result.status == "unit_mismatch":
        return ("The source values use different or unspecified units. Which units should I use?" if english
                else "来源数值的单位不同或未注明。请确认应使用的单位。")
    if result.value is None:
        return ("There is insufficient verified information for this calculation. Can you confirm the missing dates or values?"
                if english else "现有来源不足以核实这项计算。请确认所需的日期或数值。")
    if result.operation == "compare":
        left, right = (_format_quantity(value, result.unit, english) for value in result.values)
        if result.value == "equal":
            return f"The two values are equal: {left}." if english else f"两项相等，均为 {left}。"
        label, selected = ("first", left) if result.value == "left" else ("second", right)
        comparison = result.comparison or "larger"
        if english:
            return f"The {label} value is {comparison}: {selected} ({left} vs. {right})."
        word = {"earlier": "更早", "later": "更晚", "larger": "更大", "smaller": "更小"}[comparison]
        return f"{'第一项' if result.value == 'left' else '第二项'}{word}，为 {selected}（{left} 与 {right}）。"
    quantity = _format_quantity(result.value, result.unit, english)
    if result.operation == "elapsed":
        start, end = result.values
        return f"From {start} to {end}, {quantity} elapsed." if english else f"从 {start} 到 {end}，相隔 {quantity}。"
    if result.operation == "difference":
        return f"The first value minus the second is {quantity}." if english else f"第一项减第二项等于 {quantity}。"
    return f"The sum of the verified values is {quantity}." if english else f"核实到的数值合计为 {quantity}。"
