"""Recognize explicitly requested read-only calculations and their date anchors."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import Literal, cast

from .temporal import _EN_NUMBERS, _number, datetime_from_ms, parse_temporal_query

CalculationOperation = Literal["elapsed", "count", "sum", "difference", "compare"]
Operation = CalculationOperation
DateUnit = Literal["day", "week", "month", "year"]
WindowKind = Literal["fixed_days", "rolling_calendar", "previous_calendar"]
Comparison = Literal["earlier", "later", "larger", "smaller"]
AnchorSource = Literal["provided", "question_marker", "explicit", "missing"]


@dataclass(frozen=True, slots=True)
class DateWindow:
    kind: WindowKind
    amount: int
    unit: DateUnit

    def bounds(self, anchor: date) -> tuple[date, date]:
        """Return inclusive calendar dates under the given reference date."""
        if self.amount < 1:
            raise ValueError("A date window must have positive length")
        if self.kind == "fixed_days" and self.unit in {"day", "week"}:
            days = self.amount * (7 if self.unit == "week" else 1)
            return anchor - timedelta(days=days - 1), anchor
        if self.kind == "previous_calendar" and self.amount == 1:
            if self.unit == "week":
                monday = anchor - timedelta(days=anchor.weekday())
                return monday - timedelta(days=7), monday - timedelta(days=1)
            if self.unit == "month":
                first = anchor.replace(day=1)
                return _months_before(first, 1), first - timedelta(days=1)
            if self.unit == "year":
                return date(anchor.year - 1, 1, 1), date(anchor.year - 1, 12, 31)
        if self.kind == "rolling_calendar" and self.unit in {"month", "year"}:
            months = self.amount * (12 if self.unit == "year" else 1)
            return _months_before(anchor, months), anchor
        raise ValueError("Unsupported date window")


@dataclass(frozen=True, slots=True)
class CalculationIntent:
    operation: Operation
    anchor: date | None = None
    window: DateWindow | None = None
    unit: DateUnit | None = None
    comparison: Comparison | None = None
    anchor_source: AnchorSource = "missing"


_EN_UNIT = r"day|week|month|year"
_ZH_UNIT = {"天": "day", "日": "day", "周": "week", "星期": "week", "礼拜": "week", "月": "month", "年": "year"}
_QUESTION_DATE = re.compile(r"^[ \t]*(?:question date|提问日期|问题日期)[ \t]*[:：][ \t]*([^\r\n]*)", re.I | re.M)
_AS_OF = re.compile(r"(?:\bas of\b|截至(?:到|于)?|截止(?:到|于))\s*", re.I)
_EN_NUMBER = r"\d{1,4}|" + "|".join(("a", "an", *_EN_NUMBERS))
_EN_WINDOW = re.compile(
    rf"\b(past|last|previous)\s+(?:({_EN_NUMBER})\s+)?({_EN_UNIT})s?\b", re.I,
)
_ZH_WINDOW = re.compile(
    r"(?:过去|最近|近|此前)\s*(\d{1,4}|[一二三四五六七八九两]?十[一二三四五六七八九]?|[一二三四五六七八九两])"
    r"\s*个?\s*(星期|礼拜|天|日|周|月|年)",
)
_ZH_PREVIOUS = re.compile(r"上(?:一)?个月|上一月|上月|上(?:一)?周|上(?:一)?个?(?:星期|礼拜)|上一年|去年")
_REQUESTED_UNIT = re.compile(
    rf"\b(?:how many|number of)\s+({_EN_UNIT})s?\b|(?:多少|几)\s*个?\s*(星期|礼拜|天|日|周|月|年)",
    re.I,
)
_COUNT = re.compile(
    r"\b(?:how many|count (?:the|all)|(?:total )?number of)\b"
    r"|(?:多少|几)(?:个|次|场|项|件|笔|条|回|人|部|篇|份|家|门|套|活动|会议|事件|申请|订单|记录)|(?:统计|数一下)",
    re.I,
)
_DISTINCT_COUNT = re.compile(
    r"\b(?:how many|count (?:the|all)|number of)\s+(?:distinct|unique|different)\b"
    r"|(?:多少|几)(?:个|次|场|项|件|笔|条|回|人)\s*(?:不同|不重复)|(?:去重统计|统计不同|统计不重复)",
    re.I,
)
_ELAPSED_REQUEST = re.compile(
    r"\bhow long\b[^?!]*|(?:相隔|间隔|耗时|用时|历时|过了|花了|用了|还有|剩下)\s*(?:多少|几)(?:天|日|周|个月|月|年|个?(?:星期|礼拜))",
    re.I,
)
_ELAPSED_ENDPOINT = re.compile(
    r"\b(?:between|before|after|until|till|since|when|apart|elapsed|passed)\b"
    r"|\bfrom\b[^?!]+\b(?:to|through)\b"
    r"|相隔|间隔|(?:从|自)[^。！？?!]+(?:到|至)|之前|以后|之后|以来|之间|截至|截止|(?:到|距|离)[^。！？?!]+还有"
    r"|(?:发生|开始|通过|完成|买到|买下|收到|拿到|拿下|提交|截止|获批|交付|投资)(?:了|的时候|之时|时)|时(?:已经|已)",
    re.I,
)
_ELAPSED_TAKE = re.compile(r"\b(?:did|does|will|would)\s+it\s+take\b", re.I)
_DIFFERENCE = re.compile(
    r"\bhow\s+(?:much|many)\s+(?:\S+\s+){0,3}(?:more|less|fewer)\b"
    r"|\b(?:calculate|compute|work out)\s+(?:the\s+)?(?:difference|gap)\b"
    r"|\b(?:difference|gap)\s+(?:in|between)\b[^?!.]{0,100}\b(?:costs?|prices?|amounts?|counts?|budgets?|fees?|values?|scores?|rates?|quantities|percentages?)\b"
    r"|相差(?:了)?\s*(?:多少|几)|差(?:额|值)\s*(?:是|为)?\s*(?:多少|几)|(?:多|少|高|低)(?:出|了)\s*(?:多少|几)"
    r"|(?:超出|超过|低于)\s*[^。！？?!，,]{0,20}(?:多少|几)|(?:计算|算出)[^。！？?!]{0,60}(?:差值|差额)",
    re.I,
)
_SUM = re.compile(
    r"\b(?:sum\s+of|add\s+up|combined\s+total|total\s+combined)\b"
    r"|\b(?:calculate|compute|work out)\s+(?:the\s+)?total\b"
    r"|(?:合计|总计|加起来|相加)[^。！？?!]{0,18}(?:多少|几)|(?:算出|计算)[^。！？?!]{0,40}(?:合计|总和|相加|总额)",
    re.I,
)
_TOTAL = re.compile(
    r"\b(?:what (?:is|was|are|were)|how (?:many|much))\b[^?!.]{0,120}\b(?:total|combined)\b"
    r"|(?:一共|总共|总额|总数)[^。！？?!]{0,32}(?:多少|几)",
    re.I,
)
_PAIR = re.compile(r"\b(?:and|or|versus|vs\.?)\b|(?:以及|和|与|及|或者|还是|两者|二者|两项)", re.I)
_ACROSS = re.compile(r"\bacross\b", re.I)
_WRITE_COMMAND = re.compile(
    r"(?:^|\b(?:and|then)\s+)\s*(?:(?:please|(?:can|could|would) you)\s+)?"
    r"(?:update|set|change|revise|replace|increase|decrease|reset|record|delete|save|remove)\s+"
    r"|(?:^|[，,；;]|并|再)\s*(?:请|帮我)?\s*(?:修改|更新|设置|录入|写入|保存|删除|"
    r"(?:把|将)[^。！？?!，,；;\n]{1,35}(?:改为|改成|修改为|更新为|设为|设置为|录入|写入|保存|删除))",
    re.I,
)
_EN_COMPARE = re.compile(
    r"\b(?:which|who)\b[^?!.]{0,160}\b(?:first|earlier|sooner|later|last|higher|lower|greater|larger|smaller|cheaper|more expensive)\b",
    re.I,
)
_ZH_COMPARE = re.compile(r"(?:哪个|哪一个|哪项|哪一项|哪次|谁)[^。！？?!]{0,45}(?:更早|更晚|先|在前|更高|更低|更大|更小|更贵|更便宜)")
_COMPARE_SCOPE = re.compile(
    r"\b(?:dates?|deadlines?|timestamps?|due|duration|costs?|prices?|amounts?|budgets?|counts?|values?|scores?|rates?|quantities|percentages?)\b"
    r"|\b(?:compare|calculate|compute|sort)\b|\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b"
    r"|(?:日期|截止|到期|时间|时长|金额|预算|费用|价格|开销|成本|数额|数量|得分|比较|计算|对比)",
    re.I,
)
_EARLIER = re.compile(r"\b(?:first|earlier|sooner)\b|更早|先|在前", re.I)
_LATER = re.compile(r"\b(?:later|last)\b|更晚", re.I)
_SMALLER = re.compile(r"\b(?:lower|smaller|cheaper)\b|更低|更小|更便宜", re.I)


def _months_before(anchor: date, months: int) -> date:
    year, zero_based_month = divmod(anchor.year * 12 + anchor.month - 1 - months, 12)
    month = zero_based_month + 1
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


def _date_windows(question: str) -> set[DateWindow]:
    windows = set()
    for match in _EN_WINDOW.finditer(question):
        prefix, number, unit_text = match.groups()
        prefix = prefix.lower()
        unit = cast(DateUnit, unit_text.lower())
        amount = _number(number.lower()) if number and number.lower() not in {"a", "an"} else 1
        singular_previous = number is None and prefix in {"last", "previous"}
        if singular_previous and unit != "day" and not (
            prefix == "last" and re.search(r"\bthe\s+$", question[:match.start()], re.I)
        ):
            windows.add(DateWindow("previous_calendar", amount, unit))
        else:
            kind = "rolling_calendar" if unit in {"month", "year"} else "fixed_days"
            windows.add(DateWindow(kind, amount, unit))
    for match in _ZH_WINDOW.finditer(question):
        number, unit_text = match.groups()
        unit = cast(DateUnit, _ZH_UNIT[unit_text])
        kind = "rolling_calendar" if unit in {"month", "year"} else "fixed_days"
        windows.add(DateWindow(kind, _number(number), unit))
    for match in _ZH_PREVIOUS.finditer(question):
        label = match.group()
        unit = "month" if label.endswith("月") else "year" if label.endswith("年") else "week"
        windows.add(DateWindow("previous_calendar", 1, unit))
    return windows


def _exact_date(text: str) -> date | None:
    text = text.strip()
    parsed = parse_temporal_query(text)
    if (parsed and parsed.start_ms is not None and parsed.kind == "absolute"
            and parsed.granularity == "day" and text.startswith(parsed.anchor_text)):
        return datetime_from_ms(parsed.start_ms).date()
    return None


def _question_anchor(
    question: str, question_date: date | datetime | None, context: str,
) -> tuple[date | None, AnchorSource]:
    explicit = {_exact_date(question[match.end():match.end() + 80]) for match in _AS_OF.finditer(question)}
    if explicit:
        return (next(iter(explicit)), "explicit") if len(explicit) == 1 and None not in explicit else (None, "missing")
    if question_date is not None:
        return question_date.date() if isinstance(question_date, datetime) else question_date, "provided"
    marked = {_exact_date(value) for value in _QUESTION_DATE.findall(context)}
    return (next(iter(marked)), "question_marker") if len(marked) == 1 and None not in marked else (None, "missing")


def detect_calculation_intent(
    question: str, *, question_date: date | datetime | None = None, question_context: str | None = None,
) -> CalculationIntent | None:
    """Identify a calculation request without guessing event endpoints or a missing reference date."""
    marker = _QUESTION_DATE.search(question)
    text = (question[:marker.start()] if marker else question).strip()
    if _WRITE_COMMAND.search(text):
        return None
    windows = _date_windows(text)
    if len(windows) > 1:
        return None
    window = next(iter(windows), None)
    operation: Operation
    comparison: Comparison | None = None
    unit: DateUnit | None = None
    if match := _REQUESTED_UNIT.search(text):
        unit = cast(DateUnit, match[1].lower() if match[1] else _ZH_UNIT[match[2]])
    paired = _PAIR.search(text) is not None
    if _DIFFERENCE.search(text):
        operation = "difference"
    elif _SUM.search(text) or (_TOTAL.search(text) and (paired or _ACROSS.search(text))):
        operation = "sum"
    elif paired and _COMPARE_SCOPE.search(text) and (match := _EN_COMPARE.search(text) or _ZH_COMPARE.search(text)):
        cue = match.group()
        operation = "compare"
        if _EARLIER.search(cue):
            comparison = "earlier"
        elif _LATER.search(cue):
            comparison = "later"
        else:
            comparison = "smaller" if _SMALLER.search(cue) else "larger"
    elif (unit is not None or _ELAPSED_REQUEST.search(text)) and (
        _ELAPSED_ENDPOINT.search(text) or (not paired and _ELAPSED_TAKE.search(text))
    ):
        operation = "elapsed"
    elif unit is None and (
        (window is not None and _COUNT.search(text))
        or (_DISTINCT_COUNT.search(text) and parse_temporal_query(text) is None)
    ):
        operation = "count"
    else:
        return None
    anchor, anchor_source = _question_anchor(text, question_date, question_context or question)
    return CalculationIntent(operation, anchor, window if operation == "count" else None, unit, comparison, anchor_source)
