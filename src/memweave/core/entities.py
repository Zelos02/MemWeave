"""Extract bounded, deterministic entity mentions from transcript and query text."""

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from itertools import islice

from memweave.schemas import EntityMention
from memweave.storage.lexical import index_terms

from .source import _RECORDED_HEADER

MAX_LOCAL_ENTITIES = 20
MAX_SEMANTIC_ENTITIES = 5
_MAX_ENTITY_LENGTH = 128
_QUOTED = re.compile(
    r'「([^」\r\n]+)」|『([^』\r\n]+)』|《([^》\r\n]+)》|【([^】\r\n]+)】|“([^”\r\n]+)”|‘([^’\r\n]+)’'
    r'|"([^"\r\n]+)"|`([^`\r\n]+)`|(?<!\w)\'([^\'\r\n]+)\'(?!\w)'
)
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]+")
_LATIN = r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ſ]"
_WORD = re.compile(rf"{_LATIN}[A-Za-z0-9À-ÖØ-öø-ÿĀ-ſ]*(?:[-_./'’][A-Za-z0-9À-ÖØ-öø-ÿĀ-ſ]+)*(?:\+\+|#)?")
_CODE_SUFFIX = re.compile(r"[\w. -]+(?:\+\+|#)$")
_STOP = frozenset((
    "a an and are as at be been before being but by can could did do does doing done down each either even every "
    "first for from get gets got going goes good had has have having he hello her here hers herself hey hi him "
    "himself his how i if in into is it its itself just last least less let like lot made make many may me might "
    "mine more most much must my myself need needed new next no nor not now of off often okay on once one only or "
    "other our ours ourselves out over per really remember said same saw say says see seen several shall she "
    "should since so some still such sure take tell than thank thanks that the their them themselves then there "
    "these they thing things this those though through thus to today together tomorrow too took toward try up "
    "upon us use used using very via want was we well went were what when where whether which while who whom "
    "whose why will with within without would yeah year years yes yesterday yet you your yours yourself "
    "user assistant recorded session date original speaker message content response reply conversation chat system "
    "please also again anything around away back because else enough ever forever however maybe together someone something"
).split())
_HAN_STOP = frozenset((
    "用户 助手 时间 日期 原始 记录 对话 会话 说话 话人 信息 内容 告诉 知道 什么 怎么 如何 哪些 哪个 还有 已经 可以 这个 那个 "
    "这些 那些 因为 所以 如果 然后 但是 以及 或者 并且 一个 一些 一下 一点 时候 之前 之后 其中 他们 我们 你们 他的 我的 你的 "
    "这里 那里 相关 需要 想要 不是 可能 比较 非常 确认 是否 认为 目前 今天 昨天 明天 很好 谢谢 请问 进行 通过 用于 "
    "的是 了的 的了 这是 那是"
).split())
_NON_PLURAL = {"analysis", "business", "canvas", "gas", "news", "series", "species", "status", "tennis"}


def _canonical_name(value: str) -> str:
    cleaned = " ".join(unicodedata.normalize("NFKC", value).split())
    cleaned = re.sub(r"^[\W_]+", "", cleaned)
    if not _CODE_SUFFIX.fullmatch(cleaned):
        cleaned = re.sub(r"[\W_]+$", "", cleaned)
    return cleaned


def _singular(word: str) -> str:
    if not word.isascii() or len(word) <= 3 or word in _NON_PLURAL:
        return word
    if len(word) > 4 and word.endswith("ies") and word[-4] not in "aeiou":
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "xes", "zes", "sses")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is", "as")):
        return word[:-1]
    return word


def _key(canonical: str) -> str:
    key = re.sub(r"['’]s\b", "", canonical.casefold()).replace("_", " ")
    pieces = key.split()
    if not pieces:
        return ""
    pieces[-1] = _singular(pieces[-1])
    return " ".join(pieces)


def normalize_entity_key(value: str) -> str:
    return _key(_canonical_name(value))


def _mention(value: str, kind: str) -> EntityMention | None:
    canonical = _canonical_name(value)
    norm = _key(canonical)
    if not (1 <= len(canonical) <= _MAX_ENTITY_LENGTH and 1 <= len(norm) <= _MAX_ENTITY_LENGTH):
        return None
    if norm in _HAN_STOP or all(word in _STOP for word in norm.split()):
        return None
    if kind != "person" and (len(norm) < 2 or not any(char.isalpha() for char in norm)):
        return None
    return EntityMention(canonical_name=canonical, norm_key=norm, entity_type=kind)


def _runs(
    text: str, matches: list[re.Match[str]], accept: Callable[[str], bool],
) -> Iterator[list[str]]:
    run: list[str] = []
    previous_end = 0
    for match in matches:
        word = match.group()
        if run and not text[previous_end:match.start()].isspace():
            yield run
            run = []
        if accept(word):
            run.append(word)
        elif run:
            yield run
            run = []
        previous_end = match.end()
    if run:
        yield run


def _content_word(word: str) -> bool:
    return len(word) > 1 and word.casefold() not in _STOP and _key(word) not in _STOP


def _local_labels(text: str) -> Iterator[tuple[str, str]]:
    if header := _RECORDED_HEADER.match(text):
        yield header["speaker"], "person"
        text = text[header.end():]

    for quote in _QUOTED.finditer(text):
        yield next(group for group in quote.groups() if group is not None), "concept"

    english = list(_WORD.finditer(text))
    named = list(_runs(text, english, lambda w: w[0].isupper() and _content_word(w)))
    for run in named:
        if 2 <= len(run) <= 6:
            yield " ".join(run), "name"
    for run in named:
        for word in run:
            yield word, "name"

    # Use the FTS tokenizer's Han bigrams. The ASCII boundary marker cannot pass
    # the two-character Han test below.
    han, _ = index_terms(" ".join(_HAN.findall(text)))
    for word in han.split():
        if len(word) == 2 and _HAN.fullmatch(word):
            yield word, "concept"

    for run in _runs(text, english, _content_word):
        for left, right in zip(run, run[1:]):
            yield f"{left} {right}", "concept"
    for word in english:
        if _content_word(word.group()) and len(word.group()) >= 4:
            yield word.group(), "concept"


def _unique(labels: Iterable[tuple[str, str]]) -> Iterator[EntityMention]:
    seen: set[str] = set()
    for value, kind in labels:
        entity = _mention(value, kind)
        if entity is not None and entity.norm_key not in seen:
            seen.add(entity.norm_key)
            yield entity


def extract_local_entities(text: str) -> list[EntityMention]:
    """Extract entity keys without a model or language-specific dependencies."""
    normalized = unicodedata.normalize("NFKC", text)
    return list(islice(_unique(_local_labels(normalized)), MAX_LOCAL_ENTITIES))


def merge_entity_mentions(text: str, semantic_labels: Iterable[str]) -> list[EntityMention]:
    """Add the extractor's optional concept labels after local mentions."""
    local = {entity.norm_key: entity for entity in extract_local_entities(text)}
    semantic = _unique((name, "concept") for name in semantic_labels)
    for entity in islice(semantic, MAX_SEMANTIC_ENTITIES):
        local.setdefault(entity.norm_key, entity)
    return list(local.values())
