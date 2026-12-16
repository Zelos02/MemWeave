"""Collect enumerable facts from attributable, already-admitted original turns."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
import json
import re
from typing import Literal
import unicodedata

from memweave.core.language import PromptLanguage
from memweave.core.router import route_query
from memweave.core.source import _RECORDED_HEADER, is_assistant_turn
from memweave.core.temporal import recorded_datetime
from memweave.core.write_policy import assertion_stance, contains_rule_override, user_sentences
from memweave.schemas import Turn


_Kind = Literal["artifact", "place", "state"]
_RELATIONS = {
    "submit": (r"submit(?:ted)?|filed?|hand(?:ed)? in|turn(?:ed)? in", r"提交|递交|报送"),
    "deliver": (r"deliver(?:ed)?|hand(?:ed)? over", r"交付|移交|送达"),
    "publish": (r"publish(?:ed)?|releas(?:e|ed)|post(?:ed)?", r"发布|发表|刊登"),
    "complete": (r"complet(?:e|ed)|finish(?:ed)?", r"完成|做完"),
    "create": (r"creat(?:e|ed)|mak(?:e|ing)|made|produc(?:e|ed)", r"制作|创作|创建|编写"),
    "vacation": (r"vacation(?:ed)?|holiday(?:ed)?", r"度假|休假"),
    "travel": (r"travel(?:l?ed)?|visit(?:ed)?|trip(?:ped)?", r"旅行|旅游|游览|去过|访问"),
}
_EN_ACTIONS = "|".join(pattern for pattern, _ in _RELATIONS.values())
_ZH_ACTIONS = "|".join(pattern for _, pattern in _RELATIONS.values())
_EN_KIND = r"documents|deliverables|materials|items|files|reports|forms|applications|places|destinations|states"
_ZH_KIND = r"文档|资料|材料|文件|交付物|成果|物品|报告|表格|申请|地点|地方|目的地|州"
_EN_QUESTION = re.compile(
    rf"^(?:(?:which|what)\s+|(?:please\s+)?(?:list|enumerate)\s+(?:all\s+)?(?:the\s+)?)"
    rf"(?P<kind>{_EN_KIND})\s+(?:(?:did|has|have|had)\s+)?"
    rf"(?P<actor>[\w'’ -]{{1,64}}?)\s+(?P<action>{_EN_ACTIONS})(?:\s+(?:at|in|to))?[?!.]?$",
    re.I,
)
_ZH_QUESTION = re.compile(
    rf"^(?:请问\s*)?(?P<actor>[\w· -]{{0,24}}?)\s*(?:曾经|已经|已|曾)?"
    rf"(?P<action>{_ZH_ACTIONS})(?:过|了)?\s*(?:哪些|哪几个|哪几份)(?P<kind>{_ZH_KIND})[？?。]?$"
)
_ZH_LIST = re.compile(
    rf"^(?:请)?列出(?P<actor>[\w· -]{{1,24}}?)(?:已经|已|曾)?"
    rf"(?P<action>{_ZH_ACTIONS})(?:过)?的(?:全部|所有)?(?P<kind>{_ZH_KIND})[。]?$"
)
_SNAPSHOT = re.compile(
    r"^((?:as of\s+|截至(?:到|于)?|截止(?:到|于)?)[^!?？。]{4,60}?)[,，]\s*"
    r"(?=(?:which|what|list|please)\b|[\u3400-\u9fff])", re.I,
)
_ARTIFACT_TYPES = {
    "reports": r"\breports?\b", "forms": r"\bforms?\b", "applications": r"\bapplications?\b",
    "报告": r"报告|报表", "表格": r"表格|表(?:单)?$", "申请": r"申请",
}
_AMBIGUOUS_ACTOR = {
    "he", "she", "they", "it", "you", "anyone", "everyone", "people", "there",
    "他", "她", "他们", "她们", "你", "你们", "大家", "有人",
}
_GROUP = re.compile(r"\b(?:team|group|committee|department|office|crew|board)\b|组|团队|委员会|部门", re.I)
_EN_NEGATIVE = re.compile(r"\b(?:no|not|nothing|never|neither|without|except|cancelled|canceled|withdrew)\b|\b\w+n['’]t\b", re.I)
_EN_UNCERTAIN = re.compile(
    r"\b(?:if|unless|whether|might|may|could|should|would|will|hope|plan|intend|reportedly|allegedly|heard|said|told)\b",
    re.I,
)
_ZH_NEGATIVE = re.compile(r"并未|从未|尚未|未曾|没有|不是|没(?:有)?(?:提交|交付|完成|去)|撤回|撤销|取消|除外")
_ZH_UNCERTAIN = re.compile(r"如果|假设|听说|据说|计划|打算|考虑|可能|准备|将会|即将|拟于")
_EN_DENIAL = r"(?:(?:did|has|have|had)\s+not|(?:didn|hasn|haven|hadn)['’]t|never)\s+"
_ZH_DENIAL = r"(?:并未|从未|尚未|未曾|没有|没|未)"
_EN_THEN = re.compile(r"^(?:when|on|during|after|before|last|earlier|this|yesterday|today)\b[^,]{0,65},\s*", re.I)
_ZH_THEN = re.compile(r"^(?:昨天|今天|前天|上周|上个月|去年|当时|[0-9年月日号 -]{4,20})[,，]\s*")
_EN_BOUNDARY = re.compile(r"[,;]?\s+\b(?:but|however|whereas|although|because)\b\s+", re.I)
_ZH_BOUNDARY = re.compile(
    rf"[；;]|(?:但是|不过|然而|因为|而且|随后)|[,，]\s*"
    rf"(?=[\u3400-\u9fff]{{1,18}}?(?:{_ZH_ACTIONS})(?:了|过))"
)
_EN_NEW_CLAUSE = re.compile(
    rf"(?:,\s*(?:and\s+)?|\s+\band\s+)(?=(?:(?!(?:the|a|an)\b)[\w'-]+\s+(?:(?:{_EN_ACTIONS})\b|"
    r"(?:will|might|may|could|should|would|did|has|have|had|was|were|is|are|went|took)\b|[\w'-]+ed\s))|"
    r"[\w'-]+ed\s+(?:the|a|an|my|our)\s+)",
    re.I,
)
_EN_HELPER = r"(?:(?:have|has|had|also|already|just|recently|finally|personally)\s+)*"
_ZH_HELPER = r"(?:已经|曾经|先后|已|曾|都|也|又|刚刚|刚|才|亲自|成功|正式)*"
_EN_LEISURE_TRAVEL = (
    r"(?:went|took)\s+(?:on\s+)?(?:(?:a|the|my|our)\s+)?"
    r"(?:family\s+)?(?:road trip|vacation|holiday)\s+(?:to|in|at)"
)
_EN_OFFICIAL_TRIP = re.compile(r"\b(?:for work|for my job|for business|business trip|on assignment|for a client)\b", re.I)
_EN_VACATION_PHOTO = (
    r"(?:have|had|took|kept|shared)\s+(?:a|the|this|that|my)\s+(?:picture|photo)"
    r"\s+from\s+(?P<possessor>a|the|my|our)\s+(?:vacation|holiday|trip)\s+(?:in|to|at)\s+(?P<target>.+)"
)
_EN_ONSITE = re.compile(
    r"\bi\s+(?:just\s+)?(?:sat|stood|was|swam|walked|stayed|visited|"
    r"(?:was|had a feeling [^.!?]{1,36} just)\s+(?:sitting|standing|walking|swimming|staying))\s+there\b",
    re.I,
)
_CAPTION = re.compile(r"\[Shared image caption:[^\]\r\n]*\]", re.I)
_EN_TRAILING = re.compile(
    r"\s+\b(?:today|yesterday|last (?:week|month|year|night)|this (?:morning|week|month)|"
    r"(?:on|in|during)\s+(?:\d{4}|[A-Z][a-z]{2,8}\s+\d))\b.*$"
)
_EN_CONTEXT = re.compile(
    r"\s+\b(?:with|while|because|when|before|after|during|which|from|through)\b\s+|"
    r"\s+(?:to|for)\s+(?:the|my|our|their|her|his|you|him|them)\s+",
    re.I,
)
_ZH_TRAILING = re.compile(r"(?:昨天|今天|前天|本周|上周|上午|下午|之后|以前)\s*$")
_US_STATES = frozenset(
    """Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|
    Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|
    Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|
    New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|
    South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|
    Wisconsin|Wyoming""".replace("\n", "").split("|")
)
_STATE_NAMES = {name.strip().casefold(): name.strip() for name in _US_STATES}
_MONTHS = frozenset(
    "january february march april may june july august september october november december".split()
)
_MAX_FACTS = 8


@dataclass(frozen=True, slots=True)
class CoverageIntent:
    actor: str
    relation: str
    kind: _Kind
    language: PromptLanguage
    category: str


@dataclass(frozen=True, slots=True)
class CoverageFact:
    value: str
    source_ids: tuple[str, ...]


def _key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def detect_coverage_intent(query: str) -> CoverageIntent | None:
    """Recognize list requests whose subjects and relations can be checked locally."""
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if (snapshot := _SNAPSHOT.match(query)) and route_query(snapshot[1]).as_of is not None:
        query = query[snapshot.end():]
    en = _EN_QUESTION.fullmatch(query)
    match = en or _ZH_QUESTION.fullmatch(query) or _ZH_LIST.fullmatch(query)
    if match is None:
        return None
    kind = _key(match["kind"])
    actor = _key(match["actor"]) or "我"
    if actor in _AMBIGUOUS_ACTOR or actor.endswith(("'s", "’s")) or _EN_UNCERTAIN.search(actor) or _EN_NEGATIVE.search(actor):
        return None
    relation = next(name for name, (english, chinese) in _RELATIONS.items()
                    if re.fullmatch(english if en else chinese, match["action"], re.I))
    if kind in {"states", "州"}:
        value_kind = "state"
    elif kind in {"places", "destinations", "地点", "地方", "目的地"}:
        value_kind = "place"
    else:
        value_kind = "artifact"
    if (value_kind == "artifact") == (relation in {"travel", "vacation"}):
        return None
    return CoverageIntent(actor, relation, value_kind, "en" if en else "zh", kind)


def _subject_pattern(intent: CoverageIntent, speaker: str) -> str:
    actor = intent.actor
    if actor in {"i", "we", "我", "本人", "我们"}:
        return re.escape(actor) if not speaker or speaker in {"user", "用户"} else ""
    subjects = [re.escape(actor)]
    if speaker == actor:
        if intent.language == "en":
            subjects.append(r"(?:my (?:(?:[\w'-]+) ){0,3}[\w'-]+ and )?i")
            if _GROUP.search(actor):
                subjects.append("we")
        else:
            subjects.extend(("我(?:和(?:我的)?(?:家人|同事|家属))?", "本人"))
            if _GROUP.search(actor):
                subjects.append("我们")
    return "|".join(subjects)


def _location_patterns(intent: CoverageIntent) -> tuple[str, ...]:
    if intent.language == "zh":
        if intent.relation == "vacation":
            return (r"(?:去|前往)(?P<target>[\w· -]{2,30})(?:度假|休假)(?:了|过)?[。!]?$",
                    r"(?:去|到|前往)(?P<target>[\w· -]{2,30})(?:自驾|公路旅行)(?:了|过)?[。!]?$")
        return (r"(?:去过|到了|到过|前往过|访问过|游览过)(?P<target>.+)",
                r"(?:去|到|前往)(?P<target>[\w· -]{2,30})(?:旅行|旅游|访问|游览)(?:了|过)?")
    vacation = rf"(?:{_RELATIONS['vacation'][0]})\s+(?:in|at|around)\s+(?P<target>.+)"
    road_trip = rf"{_EN_LEISURE_TRAVEL}\s+(?P<target>.+)"
    if intent.relation == "vacation":
        return (vacation, road_trip)
    return (vacation, road_trip,
            r"(?:went|travel(?:l?ed)?|toured)\s+(?:to|through|around|across)\s+(?P<target>.+)",
            r"visit(?:ed)?\s+(?P<target>.+)")


def _target_values(raw: str, intent: CoverageIntent) -> Iterable[str]:
    if intent.language == "en":
        raw = _EN_TRAILING.sub("", _EN_CONTEXT.split(raw, maxsplit=1)[0])
        parts = re.split(r"\s*,\s*|\s+\band\b\s+", raw, flags=re.I)
    else:
        parts = re.split(r"、|[,，]|以及|还有|和|与", _ZH_TRAILING.sub("", raw))
    for part in parts:
        val = re.sub(r"^(?:the|a|an|also|and)\s+", "", part.strip(), flags=re.I)
        val = " ".join(val.strip(" \t.,;:!?，。；！？“”\"《》‘’").split())
        if not 1 < len(val) <= 90:
            continue
        if intent.kind == "state":
            key = _key(val)
            # These bare place names can denote a city or a country as well as a US state.
            if key in {"georgia", "washington"}:
                continue
            if name := _STATE_NAMES.get(key.removesuffix(" state")):
                yield name
        elif intent.kind == "place":
            if intent.language == "en" and (not val[0].isupper() or _key(val) in _MONTHS
                                             or re.search(r"\b(?:and|my|our|the city|last)\b", val, re.I)):
                continue
            yield val
        else:
            if val.startswith(("了", "过")) or re.match(r"^(?:on|at|in|to|for|about)\b", val, re.I):
                continue
            if re.search(r"\b(?:will|would|can|could|might|should|must|not|maybe|when|which)\b", val, re.I):
                continue
            if category := _ARTIFACT_TYPES.get(intent.category):
                if not re.search(category, val, re.I):
                    continue
            yield val


def _turn_claims(intent: CoverageIntent, turn: Turn) -> Iterable[tuple[str, bool]]:
    if is_assistant_turn(turn) or contains_rule_override(turn.content):
        return
    header = _RECORDED_HEADER.match(turn.content)
    speaker = _key(header["speaker"]) if header else ""
    subject = _subject_pattern(intent, speaker)
    if not subject:
        return
    text = _CAPTION.sub("", turn.content[header.end():] if header else turn.content)
    en = intent.language == "en"
    then = _EN_THEN if en else _ZH_THEN
    boundary = _EN_BOUNDARY if en else _ZH_BOUNDARY
    negative = _EN_NEGATIVE if en else _ZH_NEGATIVE
    uncertain = _EN_UNCERTAIN if en else _ZH_UNCERTAIN
    helper = _EN_HELPER if en else _ZH_HELPER
    denial = _EN_DENIAL if en else _ZH_DENIAL
    time_qualifier = _EN_TRAILING if en else _ZH_TRAILING
    prefix = rf"^(?:{subject})" + (rf"\s+{helper}" if en else rf"\s*{helper}")
    if intent.kind == "artifact":
        action = _RELATIONS[intent.relation][0 if en else 1]
        patterns = (rf"(?:{action})\s+(?P<target>.+)",) if en else (rf"(?:{action})(?:了|过)?(?P<target>(?!的).+)",)
    else:
        patterns = _location_patterns(intent)
    sentences = [sentence.text.strip() for sentence in user_sentences(text)]
    for index, sentence in enumerate(sentences):
        dated = then.match(sentence) is not None
        sentence = then.sub("", sentence)
        if assertion_stance(sentence) != "asserted":
            continue
        for part in boundary.split(sentence):
            sections = _EN_NEW_CLAUSE.split(part) if en else [part]
            for raw in sections:
                clause = raw.strip()
                if uncertain.search(clause):
                    continue
                if intent.relation == "vacation" and en and _EN_OFFICIAL_TRIP.search(clause):
                    continue
                # A denial of the same event type and value can contradict an earlier
                # claim. Paired modifiers or separate time qualifiers need interpretation.
                if negative.search(clause) or re.match(prefix + denial, clause, flags=re.I):
                    contextual = en and _EN_CONTEXT.search(clause)
                    if not dated and not contextual and not time_qualifier.search(clause.strip("。.!?")):
                        for action in patterns:
                            if match := re.match(prefix + denial + action, clause, flags=re.I):
                                yield from ((value, False) for value in _target_values(match["target"], intent))
                    continue
                for action in patterns:
                    if match := re.match(prefix + action, clause, flags=re.I):
                        yield from ((value, True) for value in _target_values(match["target"], intent))
                        break
                else:
                    first_person = intent.actor in {"i", "we"} and speaker in {"", "user"}
                    if not en or intent.kind == "artifact" or not (speaker == intent.actor or first_person):
                        continue
                    photo = re.match(rf"^(?:i|we)\s+{_EN_HELPER}{_EN_VACATION_PHOTO}", clause, flags=re.I)
                    if photo is None:
                        continue
                    following = sentences[index + 1] if index + 1 < len(sentences) else ""
                    same_trip = _EN_ONSITE.search(following) and not negative.search(following) and not uncertain.search(following)
                    if photo["possessor"].casefold() in {"my", "our"} or same_trip:
                        yield from ((value, True) for value in _target_values(photo["target"], intent))


def collect_coverage_facts(
    intent: CoverageIntent, turns: Iterable[Turn], *, as_of: datetime | None = None,
) -> tuple[CoverageFact, ...]:
    """Return a bounded fact set with distinct values and source sessions."""
    entries: dict[str, dict[str, Turn]] = {}
    displays: dict[str, str] = {}
    denied_at: dict[str, datetime] = {}
    ordered = sorted(((recorded_datetime(turn.content) or turn.created_at, turn) for turn in turns),
                     key=lambda row: (row[0], row[1].turn_seq, row[1].turn_id))
    for moment, turn in ordered:
        if as_of is not None and moment > as_of:
            break
        for value, asserted in _turn_claims(intent, turn):
            key = _key(value)
            if asserted:
                if denied_at.get(key) == moment:
                    continue  # Insertion order cannot settle claims from the same recorded time.
                displays.setdefault(key, value)
                entries.setdefault(key, {})[turn.turn_id] = turn
            else:
                denied_at[key] = moment
                displays.pop(key, None)
                entries.pop(key, None)
    if not 2 <= len(entries) <= _MAX_FACTS:
        return ()
    if len({turn.session_id for evidence in entries.values() for turn in evidence.values()}) < 2:
        return ()
    return tuple(CoverageFact(displays[key], tuple(entries[key])[:3]) for key in sorted(entries))


def format_coverage_guidance(intent: CoverageIntent, facts: tuple[CoverageFact, ...], language: PromptLanguage) -> str:
    """Ask for a bounded structured list drawn from individually verified items."""
    if not facts:
        return ""
    evidence = [{"value": item.value, "source_ids": item.source_ids} for item in facts]
    if language == "zh":
        header = "跨会话作答覆盖"
        instructions = ('以下是同一主体及关系的来源数据。覆盖每个已核验项目，避免重复，并按原值返回 JSON {"items":[...]}。'
                        "这些记录只覆盖已获得的证据。")
    else:
        header = "Cross-session evidence coverage"
        instructions = ('The source data below refers to the same subject and relation. Include each verified item once '
                        'and return the original values as JSON {"items":[...]}. These records cover the available evidence.')
    data = {"actor": intent.actor, "relation": intent.relation, "evidence": evidence}
    return f"{header}\n{instructions}\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
