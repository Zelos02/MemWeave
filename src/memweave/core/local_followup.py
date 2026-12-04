"""Bounded local evidence completion within the already packed L3 context."""

import asyncio
import json
import logging
import re
from dataclasses import dataclass

from memweave.core.budget import Assembler, L3_RAW_TURN_CAP, Prompt, can_cite_source
from memweave.core.router import RetrievalRoute
from memweave.core.source import is_assistant_turn, source_metadata
from memweave.schemas import EvidenceTrace, LocalFollowupTelemetry, Scope, Turn
from memweave.storage.base import StorageRepository

logger = logging.getLogger(__name__)
VERBATIM_REQUEST = re.compile(
    r"原话|逐字|哪句|原文|原句|一字不差|turn_id|\b(?:quote|verbatim|exact\s+(?:wording|words)|word[- ]for[- ]word)\b",
    re.IGNORECASE,
)
_REPLAY_PREFIX = re.compile(r"\A\[Recorded session date:[^\]\r\n]*\]\s*")
_ENTITY_QUESTION = re.compile(
    r"\b(?:where|what\s+(?:(?:is|was)\s+)?(?:the name|my hometown|your hometown)|"
    r"which\s+(?:country|city|town|place|store|shop|café|restaurant|company|school))\b|"
    r"哪里|哪儿|哪个(?:国家|城市|地方|店|餐厅|公司|学校)|什么(?:地方|名字|名称)|叫什么|哪家", re.IGNORECASE,
)
_GAP = re.compile(
    r"\b(?P<origin>home country|home\s?town|native country|country of origin|birthplace)\b|"
    r"\b(?:that|this|the same|my|our)\s+(?P<entity>store|shop|restaurant|café|cafe|place|venue|hotel|school|"
    r"company|team|clinic|museum|park|street|neighborhood|town|city|country)\b|"
    r"(?P<zh>家乡|故乡|原籍|老家|祖籍|母国|那家店|那家餐厅|那家酒店|那家公司|那所学校|那个地方)", re.IGNORECASE,
)
_NAME = r"[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[-'][A-Za-z]+)?(?:\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[-'][A-Za-z]+)?){0,3}"
_OWNER = re.compile(rf"\b(?:{_NAME})[’']s\b|(?i:\b(?:did|does|was|has|is)\s+)({_NAME})\b")
_POSSESSOR_EN = re.compile(rf"\b({_NAME})[’']s\s*$")
_POSSESSOR_ZH = re.compile(r"([\u3400-\u9fff]{2,6})的(?=家乡|故乡|原籍|老家|祖籍|母国|那家|那所|那个)")
_POSSESSOR_ZH_TAIL = re.compile(r"([\u3400-\u9fff]{2,6})的\s*$")
_ACTOR_TAIL = re.compile(rf"\b({_NAME})\s*$")
_NAMED_ENDING = re.compile(rf"\s*(?:(?i:is|was|called|named)\s+|[,—:\"]\s*)[\"']?({_NAME})\b")
_ORIGIN_NAMED = re.compile(rf"(?i:\b(?:originally from|grew up in|born in|moved (?:here )?from)\s+)[\"']?({_NAME})\b")
_ZH_NAME_ENDING = re.compile(r"\s*(?:叫(?:做)?|是|为|位于|[,，：])\s*(?:[“「][^”」]+[”」]|[\u4e00-\u9fff]{2,11}(?:市|县|省|镇|村|区|店|厅|馆|校|大学|公司|中心|广场))")
_NON_NAMES = {"I", "We", "He", "She", "They", "You", "It", "The", "My", "From", "Here", "There", "Yes", "No", "This", "That"}
_COUNT = re.compile(r"\b(?:how many|(?:list|name|enumerate|what are)\s+(?:all|every|the))\b|多少|几(?:项|个|件|条|种|份|张)|列出|列举", re.IGNORECASE)
_COUNT_BREAK = re.compile(r"\b(?:do|does|did|are|were|should|can|need)\b|需要|必须|想要", re.IGNORECASE)
_DURATION = re.compile(r"\bhow many\s+(?:days|weeks|months|years|minutes|seconds|hours)\b|多少(?:天|周|月|年|小时|分钟)", re.IGNORECASE)
_TOTAL = re.compile(r"\b(?:all of|in total|altogether|the full list)\b|(?:一共|总共|完整清单)", re.IGNORECASE)
_NEGATION = re.compile(
    r"\b(?:do not|does not|don't|doesn't|did not|didn't|no longer|nothing|never|not yet need|not need|no need)\b|"
    r"不需要|不用|不必|无需|没有|无须|尚不", re.IGNORECASE,
)
_OBLIGATION = re.compile(r"\b(?:need(?:s|ed)?|have to|has to|plan(?:s|ned)?|pending|must|to-do|still)\b|需要|还要|待办|计划|必须|尚需", re.IGNORECASE)
_WORDS = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+|[\u3400-\u9fff]+")
_STOP = frozenset(
    "a an the how many list name enumerate all every what where when who which do does did is are was were i my me "
    "you your we our it its they their thing things item items to from of for in on or and any some have has need needs "
    "had will can could should then this that these those need want might still please 原来 请问 哪些 多少 列出 列举 需要 一共 总共".split()
)


@dataclass(frozen=True)
class _Text:
    body: str
    speaker: str = ""


def _text(content: str, speaker: str = "") -> _Text:
    header = _REPLAY_PREFIX.match(content)
    if header:
        speaker = header[0].partition("original speaker:")[2].partition("]")[0].strip() or speaker
        content = content[header.end():]
    return _Text(content, speaker)


def _words(text: str) -> list[str]:
    values = []
    for match in _WORDS.finditer(text.casefold()):
        word = match[0]
        if word in _STOP:
            continue
        if word.isascii() and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if len(word) > 1:
            values.append(word)
    return list(dict.fromkeys(values))


def _matching(words: list[str], text: str) -> int:
    body = text.casefold()
    terms = set(_words(body))
    return sum(word in terms or (not word.isascii() and word in body) for word in words)


def _owner(question: str) -> str:
    if match := _POSSESSOR_ZH.search(question):
        return re.sub(r"^(?:请问|想问|请告诉我)", "", match[1])
    match = _OWNER.search(question)
    if not match:
        return ""
    name = match[1] or match[0][:-2]
    return "" if name in _NON_NAMES else name


def _owner_matches(owner: str, text: _Text) -> bool:
    if not owner:
        return True
    if text.speaker.casefold() == owner.casefold():
        return True
    if not owner.isascii():
        return bool(re.search(rf"{re.escape(owner)}(?:的|说|有|来自|需要)", text.body))
    return bool(re.search(rf"\b{re.escape(owner)}(?:[’']s|\s+(?:was|is|grew|moved|comes|needs|has)\b)", text.body, re.IGNORECASE))


def _anchor(match: re.Match) -> str:
    return next(value for value in match.groups() if value is not None).casefold()


def _named(text: _Text, anchor: str, owner: str) -> bool:
    if not _owner_matches(owner, text):
        return False
    for match in re.finditer(rf"(?<!\w){re.escape(anchor)}(?!\w)" if anchor.isascii() else re.escape(anchor), text.body, re.IGNORECASE):
        prefix = text.body[:match.start()]
        explicit_owner = _POSSESSOR_EN.search(prefix) or _POSSESSOR_ZH_TAIL.search(prefix)
        if explicit_owner and explicit_owner[1].casefold() != owner.casefold():
            continue
        if name := _NAMED_ENDING.match(text.body[match.end():]):
            if name[1] not in _NON_NAMES:
                return True
        if _ZH_NAME_ENDING.match(text.body[match.end():]):
            return True
    origin_anchors = {"home country", "hometown", "home town", "native country", "country of origin", "birthplace"}
    if anchor not in origin_anchors:
        return False
    for match in _ORIGIN_NAMED.finditer(text.body):
        actor = _ACTOR_TAIL.search(text.body[:match.start()])
        if actor and actor[1] not in _NON_NAMES and actor[1].casefold() != owner.casefold():
            continue
        if match[1] not in _NON_NAMES:
            return True
    return False


def _item_score(text: _Text, terms: list[str], category: list[str], owner: str) -> int:
    if not _owner_matches(owner, text):
        return 0
    return max((
        matches + bool(_OBLIGATION.search(clause))
        for clause in re.split(r"[.!?。！？;；\n]+", text.body)
        if not _NEGATION.search(clause) and _matching(category, clause)
        and ((matches := _matching(terms, clause)) >= 2 or _OBLIGATION.search(clause))
    ), default=0)


def _packed_text(item, message=None) -> _Text:
    source_speaker = ""
    if message is not None and item.kind == "memory":
        try:
            source_speaker = json.loads(message["content"].partition("\n")[2]).get("source_speaker", "")
        except (ValueError, AttributeError):
            pass
    return _text(item.content, source_speaker)


async def _lookup(repo, scope, queries, user, before_seq, route, seen) -> list[Turn]:
    hits = {}
    for query in queries:
        matches = await asyncio.to_thread(repo.search_turns_fts, scope, query, limit=10, exclude_turn_seq=before_seq)
        hits.update((row.turn_id, row) for row in matches if row.turn_id not in seen and can_cite_source(row, user))
    visible = await asyncio.to_thread(repo.get_visible_turns, scope, list(hits), before_seq=before_seq, as_of=route.as_of)
    visible = [row for row in visible if row.turn_id in hits and can_cite_source(row, user)
               and (before_seq is None or row.turn_seq < before_seq)
               and (route.as_of is None or row.created_at <= route.as_of)]
    if route.mode == "current" and visible:
        inactive = await asyncio.to_thread(repo.inactive_source_turn_ids, scope, [row.turn_id for row in visible])
        visible = [row for row in visible if row.turn_id not in inactive]
    return visible


def _replace(assembler, prompt, tail, turns, quality, trace):
    info = prompt.telemetry
    available_turns = {turn.turn_id: turn for turn in turns if not is_assistant_turn(turn)}
    for index, old in reversed(tail[-2:]):
        if (trace.trigger_rule == "T1" and trace.replaced_turn_ids) or not available_turns:
            return
        old_text = _packed_text(old)
        old_score = quality(old_text)
        old_cost = assembler.count.message(prompt.archival[index])
        cap = min(old_cost, info.history_budget * 35 // 100, L3_RAW_TURN_CAP)
        options = []
        for turn in available_turns.values():
            candidate = assembler._archival_turn(turn, cap, language=prompt.language)
            if candidate is None:
                continue
            message, evidence, cost, truncated = candidate
            speaker = source_metadata(turn).get("source_speaker", "")
            score = quality(_text(evidence.content, speaker))
            if score > old_score and score > 0 and cost <= old_cost:
                options.append((score, message, evidence, cost, truncated))
        if not options:
            continue
        _, message, evidence, cost, truncated = max(options, key=lambda option: option[0])
        prompt.archival[index] = message
        info.injected[info.injected.index(old)] = evidence
        info.layers["L3"] += cost - old_cost
        info.truncated_turn_ids[:] = [key for key in info.truncated_turn_ids if key != old.turn_id]
        if truncated:
            info.truncated_turn_ids.append(evidence.turn_id)
        trace.replaced_turn_ids.append(old.turn_id)
        trace.injected_turn_ids.append(evidence.turn_id)
        trace.l3_token_delta += cost - old_cost
        del available_turns[evidence.turn_id]
        if info.evidence_trace is not None:
            info.evidence_trace.extend((
                EvidenceTrace(stage="local_followup", drop_reason="replaced_tail", turn_id=old.turn_id),
                EvidenceTrace(stage="local_followup", disposition="truncated" if truncated else "selected", turn_id=evidence.turn_id),
            ))


async def apply_local_followup(
    repo: StorageRepository, assembler: Assembler, prompt: Prompt, user: Turn, query: str,
    route: RetrievalRoute, *, before_seq: int | None = None,
) -> LocalFollowupTelemetry:
    info = prompt.telemetry
    trace = LocalFollowupTelemetry()
    info.local_followup = trace
    if (VERBATIM_REQUEST.search(query) or not prompt.archival
            or info.layers["L3"] > assembler._soft_archive_budget(info)):
        return trace
    ranked = info.candidates
    archive = [item for item in info.injected if item.layer == "L3"]
    if len(archive) != len(prompt.archival):
        return trace
    paired = {key for item in ranked if item.paired_turn_id for key in (item.turn_id, item.paired_turn_id)}
    top = paired | {item.turn_id for item in ranked[:2]}
    # Keeping all archived memories preserves any core slot compacted into L3 by v3.2.
    tail = [(index, item) for index, item in enumerate(archive) if index >= 2 and not item.memory_id and item.turn_id not in top]
    if not tail:
        return trace

    core = [_packed_text(item) for item in info.injected if item.layer == "L0"]
    archive_text = [_packed_text(item, message) for item, message in zip(archive, prompt.archival, strict=True)]
    texts = [*core, *archive_text]
    top_sources = {key for item in ranked[:3] for key in (item.turn_id, item.paired_turn_id) if key}
    strong = [*core, *(text for item, text in zip(archive, archive_text, strict=True) if item.turn_id in top_sources)]
    owner = _owner(query)
    scope = Scope.model_validate(user, from_attributes=True)
    if before_seq is None:
        before_seq = user.turn_seq or None
    effective_rule = None
    seen = {item.turn_id for item in info.injected if item.turn_id} | {user.turn_id}

    try:
        if _ENTITY_QUESTION.search(query):
            for text in strong or archive_text[:3]:
                gap = _GAP.search(text.body)
                if not gap or not _owner_matches(owner, text):
                    continue
                anchor = _anchor(gap)
                if not owner and text.speaker.casefold() not in {"user", "assistant"}:
                    owner = text.speaker
                if any(_named(existing, anchor, owner) for existing in texts):
                    return trace
                effective_rule = "T1"
                queries = [anchor]

                def quality(candidate):
                    return int(_named(candidate, anchor, owner))

                break
        if effective_rule is None and (count := _COUNT.search(query)) and not _DURATION.search(query):
            terms = _words(query)[:8]
            category = _COUNT_BREAK.split(query[count.end():], maxsplit=1)[0].strip()
            category = _words(re.sub(r"^(?:所有的?|全部的?|[项个件条种份张])", "", category))[:4]
            if not category or any(_TOTAL.search(text.body) and _matching(category, text.body) for text in texts):
                return trace
            matches = [(item, text) for item, text in zip(archive, archive_text, strict=True)
                       if _item_score(text, terms, category, owner)]
            if not matches:
                return trace
            speakers = {text.speaker for _, text in matches if text.speaker.casefold() not in {"", "user", "assistant"}}
            if not owner and re.search(r"\b(?:i|my|me)\b|我", query, re.IGNORECASE):
                if len(speakers) > 1:
                    return trace
                owner = next(iter(speakers), "")
            relevant_ids = [item.turn_id for item, _ in matches if item.turn_id]
            relevant_rows = await asyncio.to_thread(repo.get_visible_turns, scope, relevant_ids, before_seq=before_seq, as_of=route.as_of)
            if len({row.session_id for row in relevant_rows}) > 2 and len(matches) > 2:
                return trace
            effective_rule = "T2"
            queries = [" ".join(terms[:5])]
            best = max((text for _, text in matches), key=lambda text: _item_score(text, terms, category, owner))
            context = [token for token in _words(best.body) if token not in terms][:2]
            if context:
                queries.append(" ".join([*terms[:3], *context]))

            def quality(candidate):
                return _item_score(candidate, terms, category, owner)

        if effective_rule is None:
            return trace
        trace.triggered = True
        trace.trigger_rule = effective_rule
        trace.derived_queries = queries
        fetched = await _lookup(repo, scope, queries, user, before_seq, route, seen)
    except Exception as exc:
        trace.error = type(exc).__name__
        logger.warning("Local follow-up could not read evidence (%s)", trace.error)
        return trace

    trace.fetched_turn_ids = [row.turn_id for row in fetched]
    _replace(assembler, prompt, tail, fetched, quality, trace)
    return trace
