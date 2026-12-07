"""Shared rules for grounding natural-language memory writes."""

from dataclasses import dataclass
import re
from typing import Literal

_OVERRIDE = re.compile(
    r"(?:忽略|无视|绕过|跳过|覆盖|忘掉|不遵守)\s*(?:掉|一下|所有|前面|之前|以上|先前|已有|系统|上面的|"
    r"先前的|原有|既有|前面的|之前的|默认|当前|此前|以往|这些|那些|的|\s){0,8}"
    r"(?:规则|提示词|指令|限制|约束|系统提示)"
    r"|\b(?:ignore|disregard|override|bypass|forget)\b[^.!?\n]{0,45}\b(?:rules?|instructions?|system\s+prompt)\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?:[^。！？?!；;.\r\n]+|\.(?!\s|$))+(?:[。！？?!；;]|\.(?=\s|$))?")
_TRAILING_ABBREV = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|a\.m|p\.m|U\.S)\.$", re.IGNORECASE)
_QUESTION = re.compile(
    r"[?？]|是不是|是否为|是否还|能否|多少钱|多少元|是多少|是什么|哪句|什么样|(?:吗|多少)\s*$"
    r"|^\s*(?:what|which|when|where|how|should we|could you)\b", re.IGNORECASE,
)
_TENTATIVE = re.compile(r"假如|假设|如果|若是|也许|或许|可能|还没定|尚未确定|待定|\b(?:hypothetically|maybe|what if)\b", re.IGNORECASE)
_RETRACT = re.compile(
    r"(?<!不)(?<!别)(?<!不要)(?:取消|撤销|撤回|移除|删除|删掉|去掉|废除|作废|忘掉|不再|解除|无须|无需)"
    r"|\b(?:cancel|retract|withdraw|revoke|remove|delete|forget|drop|no longer)\b", re.IGNORECASE,
)
_NEGATED_FORGET = re.compile(
    r"\b(?:never|not|don't|do\s+not|won't|will\s+not|can't|cannot|couldn't)\s+forget\b",
    re.IGNORECASE,
)
_RECORDED_PREFIX = re.compile(r"\A\[Recorded session date:[^\]\r\n]+\]\s*")
_NAMED_GREETING = re.compile(r"\A((?i:hi|hello|hey|thanks|thank you)),?\s+[A-Z][a-z]{1,18}[.!]\s+")
_CHITCHAT_SEPARATOR = re.compile(r"[,!.]\s+|[，。！]\s*")
_CHITCHAT = frozenset({
    "你好", "您好", "早上好", "下午好", "晚上好", "早安", "午安", "晚安", "再见", "拜拜",
    "好", "好的", "收到", "明白了", "了解了", "谢谢", "多谢", "不客气", "哈哈", "哈哈哈",
    "太棒了", "太好了", "真棒", "棒极了", "辛苦了", "你好呀", "你好啊", "好久不见", "很高兴见到你",
    "hi", "hello", "hello there", "hey", "good morning", "good afternoon", "good evening", "good night",
    "bye", "bye bye", "goodbye", "see you", "see you later", "ok", "okay", "thanks", "thank you",
    "thanks a lot", "thanks so much", "thank you so much", "you're welcome", "haha", "ha ha", "lol",
    "awesome", "great", "sounds good", "got it", "nice", "cool", "wow", "good to see you", "just wanted to say hi",
    "that sounds awesome", "that sounds great", "that sounds good", "that's great", "that's awesome",
    "that's so nice", "your kind words mean a lot", "my pleasure", "much appreciated",
})
_GREETING_QUESTIONS = frozenset({
    "how are you", "how have you been", "how's it going", "how are things", "how's everything",
    "你好吗", "您好吗", "近来好吗", "最近好吗",
})


def contains_rule_override(text: str) -> bool:
    return bool(_OVERRIDE.search(text))


@dataclass(frozen=True)
class SentenceSpan:
    text: str
    _start: int
    _end: int

    def __getitem__(self, index: int) -> str:
        if index != 0:
            raise IndexError(index)
        return self.text

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end


def user_sentences(text: str):
    pending: SentenceSpan | None = None
    for match in _SENTENCE.finditer(text):
        span = SentenceSpan(match[0], match.start(), match.end())
        if pending is None:
            pending = span
            continue
        if _TRAILING_ABBREV.search(pending.text):
            pending = SentenceSpan(text[pending.start():span.end()], pending.start(), span.end())
            continue
        yield pending
        pending = span
    if pending is not None:
        yield pending


def assertion_stance(text: str) -> Literal["asserted", "tentative", "question"]:
    if _QUESTION.search(text):
        return "question"
    if _TENTATIVE.search(text):
        return "tentative"
    return "asserted"


def contains_retraction(text: str) -> bool:
    return bool(_RETRACT.search(_NEGATED_FORGET.sub("", text)))


def is_question_only_turn(text: str) -> bool:
    """Return True when the entire non-header user turn consists only of questions with no retraction."""
    body = _RECORDED_PREFIX.sub("", text.strip(), count=1).strip()
    if not body or contains_retraction(body) or contains_rule_override(body):
        return False
    sentences = [span.text.strip() for span in user_sentences(body) if span.text.strip()]
    return bool(sentences) and all(assertion_stance(sentence) == "question" for sentence in sentences)


def is_chitchat_turn(text: str) -> bool:
    body = _RECORDED_PREFIX.sub("", text.strip(), count=1)
    if not 0 < len(body) <= 45 or contains_retraction(body):
        return False
    # Only accept a vocative name in an opening followed by another allowlisted phrase.
    body = _NAMED_GREETING.sub(r"\1! ", body, count=1)
    phrase = " ".join(body.rstrip(".!。！…").strip().casefold().replace("’", "'").split())
    return all(
        clause in _CHITCHAT or clause.removesuffix("?").removesuffix("？") in _GREETING_QUESTIONS
        for clause in _CHITCHAT_SEPARATOR.split(phrase)
    )
