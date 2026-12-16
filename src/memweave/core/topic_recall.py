"""Find statements by a named speaker in dialogues already represented in the candidate pool."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import log
import re

from memweave.schemas import Evidence, EvidenceTrace, Turn
from memweave.storage.lexical import english_words

from .budget import turn_evidence
from .event_retrieval import EventHit, relevance
from .query_expansion import needs_entity_dossier
from .session_recall import named_speaker
from .source import _RECORDED_HEADER, is_assistant_turn

TOPIC_ANCHORS = 24
TOPIC_RADIUS = 12
TOPIC_SLOTS = 4
_SEEDS = 10
_COMMON = re.compile(r"\bboth\b|共同|都", re.I)
# Exclude conversational filler and caption boilerplate from the topic vocabulary.
_STOP = frozenset("""
    yourself doing others just like both really very some good yeah feels make made much only have also
    these takes there that great going little feel would will keep thank thanks love here know want come
    again them getting around other time always last photo photography picture image shared caption never
    nice something happy together amazing ever well said things think awesome sounds cool seeing sure
    look looks might tell because first next need type what person could back already actually being
    anything better take hear sorry agree totally through such over after during
""".split())


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 5:
        return word[:-3] + "y"
    for suffix in ("ing", "ed", "s"):
        if word.endswith(suffix) and len(word) >= len(suffix) + 4 and not word.endswith("ss"):
            return word[:-len(suffix)]
    return word


def _speaker(turn: Turn) -> str:
    header = _RECORDED_HEADER.match(turn.content)
    return header["speaker"].strip().casefold() if header else ""


@dataclass
class _Terms:
    words: set[str]
    phrases: set[tuple[str, str]]
    caption: set[str]


@dataclass(frozen=True)
class TopicMatch:
    turn: Turn
    anchor_id: str
    score: float
    support_id: str | None
    shared: int
    direct: bool


class TopicRanker:
    """Use distinct sessions for coverage, then rank their quotes against the strongest original hits."""

    def __init__(self, query: str, pool: list[Turn]):
        self.query = query
        self.pool = pool
        self.covered = {t.turn_id for t in pool}
        self.names = {word for t in pool for word in english_words(_speaker(t))}
        self.asked = {_speaker(t) for t in pool if named_speaker(t, query)}
        self.common = len(self.asked) >= 2 and bool(_COMMON.search(query))
        self.focus = set(self._terms(query))
        self.seeds = pool[:_SEEDS]
        self.speakers = Counter(_speaker(t) for t in self.seeds)
        self.groups = defaultdict(list)
        self.features: dict[str, _Terms] = {}
        self.df = Counter()
        for rank, turn in enumerate(pool, 1):
            self.groups[turn.session_id].append((rank, turn))
            self.df.update(self.terms(turn).words)

    def _terms(self, text: str) -> list[str]:
        return [_stem(w) for w in english_words(text) if len(w) >= 4 and w not in self.names and w not in _STOP]

    def terms(self, turn: Turn) -> _Terms:
        if turn.turn_id not in self.features:
            body = _RECORDED_HEADER.sub("", turn.content, count=1)
            statement, _, caption = body.partition("[Shared image caption:")
            words = self._terms(statement)
            self.features[turn.turn_id] = _Terms(set(words), set(zip(words, words[1:])), set(self._terms(caption)))
        return self.features[turn.turn_id]

    def _alignment(self, t: Turn) -> tuple[float, Turn | None, int]:
        """Rare co-occurring words carry more information than repeated names and question terms."""
        terms = self.terms(t)
        best = (0.0, None, 0)
        confirmations = set()
        for rank, seed in enumerate(self.seeds, 1):
            if seed.turn_id == t.turn_id:
                continue
            other = self.terms(seed)
            shared = (terms.words & other.words) - self.focus
            strength = sum(log(1 + len(self.pool) / (2 + self.df[w])) * min(len(w) / 8, 1.5)
                           for w in sorted(shared))
            if shared:
                strength += 2 * len(terms.phrases & other.phrases)
            if self.common:
                if _speaker(t) == _speaker(seed):
                    continue
                if len(shared) >= 2 or terms.phrases & other.phrases:
                    confirmations.add(seed.session_id)
                # A caption is useful for comparison only alongside a matching statement.
                caption = (terms.caption & other.caption) - self.focus
                if caption and terms.words & self.focus and other.words & self.focus:
                    strength += max(len(w) for w in caption)
                    shared |= caption
            strength /= 1 + rank * 0.07
            if strength > best[0]:
                best = (strength, seed, len(shared))
        return best[0] + min(3, max(0, len(confirmations) - 1)), best[1], best[2]

    def anchors(self) -> list[Turn]:
        """One anchor per dialogue before spending remaining slots on a distant second topic."""
        main, distant = [], []
        for group in self.groups.values():
            scored = []
            for rank, turn in group:
                score = 1 / (5 + rank)**0.5 + 0.05 * (_speaker(turn) in self.asked)
                score += 0.1 * len(self.focus & self.terms(turn).words) + 0.015 * self._alignment(turn)[0]
                scored.append((score, turn))
            scored.sort(key=lambda v: -v[0])
            best, first = scored[0]
            main.append((best + 0.35 * sum(v for v, _ in scored[1:3]), first))
            for value, turn in scored[1:]:
                if abs(turn.turn_seq - first.turn_seq) > TOPIC_RADIUS:
                    distant.append((value, turn))
                    break
        main.sort(key=lambda v: -v[0])
        distant.sort(key=lambda v: -v[0])
        return [t for _, t in (main + distant)[:TOPIC_ANCHORS]]

    def matches(self, hits: list[EventHit]) -> list[TopicMatch]:
        anchors = {t.turn_id: t.session_id for t in self.pool}
        seen = self.covered.copy()
        entries = defaultdict(list)
        for hit in hits:
            t = hit.turn
            if t.turn_id in seen or is_assistant_turn(t) or anchors.get(hit.anchor_id) != t.session_id:
                continue
            seen.add(t.turn_id)
            if _speaker(t) not in self.asked:
                continue
            strength, support, shared = self._alignment(t)
            direct = self.focus & self.terms(t).words
            if not direct and shared < 2:
                continue
            group = self.groups[t.session_id]
            # An answer or reaction from the other speaker gives local evidence for this topic.
            for _, other in group:
                if _speaker(other) == _speaker(t) or abs(t.turn_seq - other.turn_seq) > 2:
                    continue
                if self.common and direct and (self.terms(t).caption & self.terms(other).words) - self.focus:
                    strength += 6
                    support = other
                    shared = max(1, shared)
                    break
                if shared >= 3 and strength >= 6:
                    strength += 1
                    break
            nearby = max((1 + (_speaker(x) != _speaker(t))) / (1 + abs(t.turn_seq - x.turn_seq)) / (1 + .05 * i)
                         for i, x in group)
            prior = sum(1 / (i + 6) for i, _ in group[:3])
            score = strength + 1.2 * len(direct) + nearby + prior
            if self.common:
                score /= 1 + 0.2 * self.speakers[_speaker(t)]
            entries[t.session_id].append(TopicMatch(t, hit.anchor_id, score, support.turn_id if support else None,
                                                    shared, bool(direct)))
        # Repeated mentions from one long dialogue should not crowd out independent statements.
        ranked = []
        for group in entries.values():
            group.sort(key=lambda v: (-v.score, v.turn.turn_seq))
            ranked.extend((item.score / (1 + i * .3), item) for i, item in enumerate(group))
        ranked.sort(key=lambda pair: (-pair[0], pair[1].turn.turn_seq))
        return [item for _, item in ranked]


def topic_plan(query: str, ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn],
               protected: set[str]) -> tuple[TopicRanker, list[int]] | None:
    if not head or not needs_entity_dossier(query) or any(e.kind != "turn" or e.paired_turn_id for e in ranked):
        return None
    pool = [raw[e.turn_id] for e in ranked if e.turn_id in raw and not is_assistant_turn(raw[e.turn_id])]
    if len(pool) != len(ranked) or not any(named_speaker(t, query) for t in pool):
        return None
    keep = protected | {e.turn_id for e in head}
    ranker = TopicRanker(query, pool)
    # Only replace weak scored tail entries. Never evict an unscored window hit or a selected quote.
    slots = [i for i, e in enumerate(ranked) if i >= 16
             and e.turn_id not in keep and e.rerank_score is not None and relevance(e) < .05
             and not ranker.focus.intersection(ranker.terms(pool[i]).words)]
    if not slots:
        return None
    slots.sort(key=lambda i: (relevance(ranked[i]), -i))
    return (ranker, slots[:TOPIC_SLOTS]) if ranker.focus else None


def replace_topics(ranked: list[Evidence], raw: dict[str, Turn], slots: list[int],
                   matches: list[TopicMatch], trace: list[EvidenceTrace] | None) -> list[TopicMatch]:
    """Keep the candidate budget fixed. Topic support is not a reranker score."""
    chosen = matches[:len(slots)]
    updates = [(i, match, turn_evidence(match.turn, "L3")) for i, match in zip(slots, chosen)]
    for i, match, item in updates:
        if trace is not None:
            trace.append(EvidenceTrace(stage="topic_recall", turn_id=ranked[i].turn_id,
                                       drop_reason="topic_replaced", rank=i + 1))
            trace.append(EvidenceTrace(stage="topic_recall", disposition="observed", turn_id=item.turn_id,
                                       paired_turn_id=match.anchor_id, rank=i + 1))
        raw[item.turn_id] = match.turn
        ranked[i] = item
    return chosen
