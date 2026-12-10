"""Resolve requested quotations and source links against authoritative task turns."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from memweave.core.budget import can_cite_source
from memweave.core.language import PromptLanguage, question_language
from memweave.core.router import RetrievalRoute
from memweave.llm import json_text
from memweave.profiles import Profile
from memweave.schemas import ClarificationReport, Memory, Scope, Turn
from memweave.storage.base import StorageRepository

_REQUEST = re.compile(
    r"(?:引用|找出|给出|查看|读取|贴出|哪句|哪一轮|是什么)[^。！？?\n]{0,28}(?:原话|原文|原句|来源|turn_id)"
    r"|(?:原话|原文|原句)[^。！？?\n]{0,12}(?:是什么|哪句|逐字)|逐字引用|注明来源"
    r"|(?:读取|查看)\s*(?:原话\s*)?turn_id"
    r"|\b(?:quote\s+(?:the|this|that|my|his|her|their|exact)|verbatim|word[- ]for[- ]word|exact\s+(?:wording|words)"
    r"|cite\s+(?:the|your|a)\s+source|show\s+(?:the\s+)?original\s+(?:turn|text))\b",
    re.IGNORECASE,
)
_VALUE_QUESTION = re.compile(
    r"(?:是多少|有多少|是什么|是哪[天日个种]|何时|什么时候|几号|哪天|确认.{0,6}原话)"
    r"|\b(?:what\s+(?:is|was|are|were)|which\s+(?:is|was)|when\s+(?:is|was))\b", re.IGNORECASE,
)
_RECORD_QUOTE = re.compile(r"^\s*(?:请|帮我|麻烦)?\s*(?:逐字)?(?:引用|给出|读取|调出|查看)|^\s*(?:please\s+)?quote\b",
                           re.IGNORECASE)
_DECISION_QUESTION = re.compile(
    r"(?:是否可以|能不能|可不可以|可以[^。？?]*吗|有没有冲突|如有冲突|检查.{0,8}冲突|如何|怎么)"
    r"|\b(?:can|should|may)\s+(?:I|we|they)\b", re.IGNORECASE,
)
_CURRENT = re.compile(r"当前|现在|目前|现行|最新|\b(?:current(?:ly)?|latest|now)\b", re.IGNORECASE)
_INITIAL = re.compile(
    r"最初|最早|第一版|\b(?:original(?:ly)?|initial(?:ly)?|earliest|first)\b"
    r"(?!\s+(?:wording|words?|text|quote|turn|statement)\b)", re.IGNORECASE,
)
_LAST = re.compile(r"上一次|上一版|\b(?:previous|last)\s+version\b", re.IGNORECASE)
_PAST = re.compile(r"原先|旧版|此前|之前|历史|\b(?:former(?:ly)?|previous(?:ly)?|historical)\b", re.IGNORECASE)
_TURN_ORDINAL = re.compile(
    r"第\s*(?:\d+|[一二三四五六七八九十百]+)\s*(?:轮|条(?:消息|原话))"
    r"|\b(?:turn|message)\s*#?\s*\d+\b|\b(?:first|second|third|\d+(?:st|nd|rd|th))\s+(?:turn|message)\b",
    re.IGNORECASE,
)
_UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
_EXACT_ID = re.compile(rf"\bturn_id\s*[:=：]\s*[`\"']?({_UUID})\b", re.IGNORECASE)
_QUOTE = re.compile(r'“([^”\n]+)”|「([^」\n]+)」|『([^』\n]+)』|"([^"\n]+)"')
_GENERIC_NAMES = {
    "budget": ("预算", "预算上限"),
    "budget_limit": ("预算上限", "预算"),
    "deadline": ("截止日期", "截止时间", "截止日", "due date"),
    "constraint": ("约束", "限制"),
    "plan": ("计划方案", "方案"),
    "project_code": ("项目代号",),
    "tech_stack": ("技术栈", "技术选型"),
    "baseline": ("实验基线", "基线"),
    "dataset": ("数据集",),
}


def requests_citation(query: str) -> bool:
    return bool(_REQUEST.search(query) or _EXACT_ID.search(query))


def citation_language(query: str) -> PromptLanguage:
    return question_language(_EXACT_ID.sub("", query))


def targets_record_value(query: str) -> bool:
    """Use direct lookup only for clearly phrased record-value or turn-ID requests."""
    value_questions = _VALUE_QUESTION.findall(query)
    ids = _EXACT_ID.findall(query)
    mixes_versions = _CURRENT.search(query) and (_INITIAL.search(query) or _LAST.search(query) or _PAST.search(query))
    if mixes_versions or _TURN_ORDINAL.search(query) or len(value_questions) > 1 or len(ids) > 1:
        return False
    return not _DECISION_QUESTION.search(query) and bool(ids or value_questions or _RECORD_QUOTE.search(query))


@dataclass(frozen=True)
class QuotedRecord:
    memory: Memory | None
    source: Turn | None
    version_label: tuple[str, str] | None = None


@dataclass(frozen=True)
class QuoteAnswer:
    records: tuple[QuotedRecord, ...]
    ambiguous: bool = False


def _slot_mentions(query: str, memories: Sequence[Memory], profile: Profile) -> set[str]:
    slots = {profile.canonical_slot(memory.slot_key) for memory in memories if memory.slot_key}
    mentions = set()
    query = query.casefold()
    for slot in slots:
        names = (slot, slot.replace("_", " "), *profile.slot_aliases.get(slot, ()), *_GENERIC_NAMES.get(slot, ()))
        for name in dict.fromkeys(names):
            pattern = re.escape(name.casefold())
            if name.isascii():
                pattern = rf"(?<![\w]){pattern}(?![\w])"
            mentions.update((match.start(), match.end(), slot) for match in re.finditer(pattern, query))
    return {
        slot for start, end, slot in mentions
        if not any(a <= start and end <= b and (a, b) != (start, end) for a, b, _ in mentions)
    }


def resolve_quote(
    repo: StorageRepository, scope: Scope, query: str, route: RetrievalRoute, profile: Profile,
    before_seq: int | None,
) -> QuoteAnswer | None:
    match = _EXACT_ID.search(query)
    if match:
        turns = repo.get_visible_turns(scope, [match[1].lower()], before_seq=before_seq, as_of=route.as_of)
        return QuoteAnswer((QuotedRecord(None, turns[0] if turns else None),))

    mode = route.mode
    initial = _INITIAL.search(query)
    current = _CURRENT.search(query)
    last = _LAST.search(query)
    if route.as_of is None:
        if initial or last or _PAST.search(query):
            mode = "history"
        elif current:
            mode = "current"

    memories = repo.list_memories(scope, mode, route.as_of)
    slots = _slot_mentions(query, memories, profile)
    candidates = [
        memory for memory in reversed(memories)
        if memory.slot_key and profile.canonical_slot(memory.slot_key) in slots
        and (before_seq is None or memory.source_turn_seq < before_seq)
    ]
    if not candidates:
        return None

    labels: list[tuple[str, str] | None]
    if mode == "history" and len(slots) == 1:
        historical = [memory for memory in candidates if memory.status != "active"]
        if initial:
            candidates = [candidates[-1]]
        elif last:
            candidates = historical[:1]
        else:
            candidates = historical
        if not candidates:
            return None
        labels = [("历史记录", "Historical")] * min(len(candidates), 2)
    elif mode == "current":
        labels = [("当前生效", "Current")] * min(len(candidates), 2)
    else:
        labels = [None] * min(len(candidates), 2)

    explicit_multiple = len(slots) == len(candidates) == 2 and bool(re.search(r"分别|各自|\band\b", query, re.IGNORECASE))
    return _resolve_records(repo, scope, candidates[:2], labels, before_seq, route,
                            ambiguous=len(candidates) > 1 and not explicit_multiple)


def _resolve_records(
    repo: StorageRepository, scope: Scope, memories: Sequence[Memory], labels: Sequence[tuple[str, str] | None],
    before_seq: int | None, route: RetrievalRoute, *, ambiguous: bool = False,
) -> QuoteAnswer:
    ids = [memory.source_turn_id for memory in memories if can_cite_source(memory, scope)]
    turns = {turn.turn_id: turn for turn in repo.get_visible_turns(scope, ids, before_seq=before_seq, as_of=route.as_of)}
    return QuoteAnswer(tuple(
        QuotedRecord(memory, turns.get(memory.source_turn_id) if can_cite_source(memory, scope) else None, label)
        for memory, label in zip(memories, labels, strict=True)
    ), ambiguous=ambiguous)


def format_source(turn: Turn, language: PromptLanguage, *, include_content: bool = True) -> str:
    label = "Source turn" if language == "en" else "原话"
    if include_content:
        return f"{label} (turn_id: {turn.turn_id})\n{turn.content}"
    notice = "Open the source to read the full turn." if language == "en" else "点击来源查看完整原话。"
    return f"{label} (turn_id: {turn.turn_id})\n{notice}"


def missing_source_notice(language: PromptLanguage) -> str:
    return "The original wording could not be verified." if language == "en" else "原话暂无法核验。"


def format_quote_answer(answer: QuoteAnswer, language: PromptLanguage, *, include_content: bool = True) -> str:
    english = language == "en"
    parts = []
    for record in answer.records:
        if record.memory:
            value = record.memory.value if record.memory.value is not None else record.memory.content
            text = value if isinstance(value, str) else json_text(value)
            version = record.version_label[int(english)] if record.version_label else ("Recorded value" if english else "记录值")
            if answer.ambiguous:
                label = record.memory.content
                parts.append(f"{version}: {label}")
            else:
                parts.append(f"{version}: {text}")
        parts.append(format_source(record.source, language, include_content=include_content)
                     if record.source else missing_source_notice(language))
    if answer.ambiguous:
        parts.append("Which of these records did you mean?" if english else "请确认你指的是哪一条记录。")
    return "\n\n".join(parts)


def verify_clarification_sources(
    repo: StorageRepository, scope: Scope, report: ClarificationReport, *, before_seq: int | None = None,
) -> ClarificationReport:
    ids = list(dict.fromkeys(source for item in report.items for source in item.source_turn_ids))
    visible = {turn.turn_id for turn in repo.get_visible_turns(scope, ids, before_seq=before_seq)} if ids else set()
    return report.model_copy(update={"items": [
        item.model_copy(update={"source_turn_ids": [source for source in item.source_turn_ids if source in visible]})
        for item in report.items
    ]})


def match_reply_sources(reply: str, turns: Sequence[Turn]) -> list[Turn]:
    """Accept named turns or exact fragments uniquely present in admitted evidence."""
    fragments = {next(part for part in match.groups() if part) for match in _QUOTE.finditer(reply)}
    selected = {}
    for turn in turns:
        if re.search(rf"(?<![a-f0-9]){re.escape(turn.turn_id)}(?![a-f0-9])", reply, re.IGNORECASE):
            selected[turn.turn_id] = turn
    for fragment in sorted(fragments, key=lambda text: (reply.find(text), text)):
        if len(fragment) >= 8:
            matches = [turn for turn in turns if fragment in turn.content]
            if len(matches) == 1:
                selected.setdefault(matches[0].turn_id, matches[0])
    return list(selected.values())[:2]
