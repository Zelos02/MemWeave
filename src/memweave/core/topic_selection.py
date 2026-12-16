"""Choose complementary quotes from a fixed pool. Never construct a new source."""
import re
from math import sqrt

from memweave.schemas import Evidence, Turn
from memweave.storage.lexical import english_words

from .event_retrieval import relevance
from .evidence_selection import question_focus
from .source import _RECORDED_HEADER, is_assistant_turn
from .topic_recall import TopicMatch, TopicRanker, _speaker

_FIRST_PERSON = re.compile(r"\b(?:I|we)\b|我", re.I)


def _body(turn: Turn) -> str:
    return _RECORDED_HEADER.sub("", turn.content, count=1).partition("[Shared image caption:")[0].strip()


def _reply(query: str, ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn],
           pairs: dict[str, Turn]) -> list[Evidence]:
    """Let a specific, well separated past reply use the space taken by weak unrelated matches."""
    first = head[0]
    if first.turn_id not in pairs or not is_assistant_turn(raw[first.turn_id]) or relevance(first) < .7:
        return head
    original = raw[first.turn_id]
    others = [e for e in ranked if e.turn_id in pairs and e.turn_id != first.turn_id]
    # Multiple plausible answers can signal an ambiguous request. Keep the original ordering.
    if any(relevance(e) >= .7 for e in others):
        return head
    focus = set(english_words(query))
    missing = focus - set(english_words(_body(original)))
    # A response followed by a clarification in the same conversation can complete a partial answer.
    later = [e for e in others if raw[e.turn_id].session_id == original.session_id
             and raw[e.turn_id].turn_seq > original.turn_seq]
    if later:
        next_reply = min(later, key=lambda e: raw[e.turn_id].turn_seq)
        if relevance(next_reply) >= .2 and missing.intersection(english_words(_body(raw[next_reply.turn_id]))):
            return [first, next_reply]
    return [first]


def _common(head: list[Evidence], raw: dict[str, Turn], matches: list[TopicMatch],
            ranker: TopicRanker) -> list[Turn]:
    """Prefer two different people giving independent first-person accounts of the same subject."""
    best = None
    for match in matches:
        statement = match.turn
        if not _FIRST_PERSON.search(_body(statement)):
            continue
        left = ranker.terms(statement)
        for item in head:
            other = raw[item.turn_id]
            if (_speaker(other) not in ranker.asked or _speaker(other) == _speaker(statement)
                    or other.session_id == statement.session_id or not _FIRST_PERSON.search(_body(other))):
                continue
            right = ranker.terms(other)
            phrases = left.phrases & right.phrases
            captions = ((left.caption & right.caption) - ranker.focus
                        if left.words & ranker.focus and right.words & ranker.focus else set())
            if not phrases and not captions:
                continue
            # Repetitions of the question alone cannot establish the shared detail.
            content = (left.words & right.words) - ranker.focus
            if not captions and not content:
                continue
            overlap = sum(len(w) for w in content | captions)
            key = (len(phrases) + len(captions), overlap, match.score)
            if best is None or key > best[0]:
                best = key, statement, other
    return list(best[1:]) if best else []


def _similarity(left: set[str], right: set[str]) -> float:
    """Cosine of binary topic-term vectors, without another model call."""
    if not left or not right:
        return 0.0
    return len(left & right) / sqrt(len(left) * len(right))


def _diverse(matches: list[TopicMatch], seeds: list[Turn], ranker: TopicRanker) -> list[Turn]:
    """Maximal marginal relevance using normalized support and redundancy with retained quotes."""
    if not matches:
        return []
    context = [ranker.terms(t).words for t in seeds]
    matches = [m for m in matches if ranker.terms(m.turn).words not in context]
    if not matches:
        return []
    peak = max(m.score for m in matches)
    if peak <= 0:
        return []
    # Keep the strongest match first. Diversify only subsequent additions.
    strongest = max(matches, key=lambda m: m.score)
    selected = [strongest.turn]
    context.append(ranker.terms(strongest.turn).words)

    def marginal(match: TopicMatch) -> float:
        terms = ranker.terms(match.turn).words
        closest = max((_similarity(terms, other) for other in context), default=0.0)
        return match.score / peak - closest

    pending = [m for m in matches if m.turn.session_id != strongest.turn.session_id]
    while pending and len(selected) < 2:
        best = max(pending, key=marginal)
        if marginal(best) <= 0:
            break
        selected.append(best.turn)
        context.append(ranker.terms(best.turn).words)
        pending = [v for v in pending if v.turn.session_id != best.turn.session_id]
    return selected


def _support(head: list[Evidence], raw: dict[str, Turn], matches: list[TopicMatch],
             ranker: TopicRanker) -> list[Turn]:
    """Require a shared detail with an already selected quote from another session."""
    by_id = {e.turn_id for e in head[:3]}
    accepted = []
    for match in matches:
        if match.support_id not in by_id:
            continue
        seed = raw[match.support_id]
        if seed.session_id == match.turn.session_id or _speaker(seed) != _speaker(match.turn):
            continue
        left, right = ranker.terms(seed), ranker.terms(match.turn)
        shared = (left.words & right.words) - ranker.focus
        if len(shared) < 2 or not (left.words & ranker.focus or right.words & ranker.focus
                                   or left.phrases & right.phrases):
            continue
        accepted.append(match)
    return _diverse(accepted, [raw[k] for k in by_id], ranker)


def choose_quotes(query: str, ranked: list[Evidence], head: list[Evidence], raw: dict[str, Turn],
                  pairs: dict[str, Turn], ranker: TopicRanker | None, matches: list[TopicMatch],
                  prior_supplements: set[str]) -> list[Evidence]:
    """Keep the original lead and never increase the shortlist or change the candidate list."""
    if not head or any(e.kind != "turn" or e.turn_id not in raw for e in head):
        return head
    if pairs:
        if question_focus(query) == "reply":
            return _reply(query, ranked, head, raw, pairs)
        return head
    if not ranker or not matches or len(head) < 4:
        return head
    if ranker.common:
        choices = _common(head, raw, matches, ranker)
    else:
        choices = _support(head, raw, matches, ranker)
    if not choices:
        return head
    by_id = {e.turn_id: e for e in ranked}
    # Keep short exchanges intact. A reply and its antecedent may be weak individually.
    protected = {e.turn_id for e in head[:3]} | prior_supplements
    for e in head:
        t = raw[e.turn_id]
        if e.rerank_score is None or relevance(e) >= .7 or any(
            v.turn_id != e.turn_id and raw[v.turn_id].session_id == t.session_id
            and abs(t.turn_seq - raw[v.turn_id].turn_seq) <= 4 for v in head
        ):
            protected.add(e.turn_id)
    selected = [by_id[t.turn_id] for t in choices if t.turn_id in by_id]
    # The same statement may be the only witness from a second speaker.
    if ranker.common:
        shared = ranker.terms(choices[0]).phrases
        # Put the other speaker's corroboration ahead of repeated accounts by the
        # new speaker. The final token budget may admit only part of the shortlist.
        for item in sorted(head, key=lambda e: _speaker(raw[e.turn_id]) == _speaker(choices[0])):
            if shared & ranker.terms(raw[item.turn_id]).phrases:
                protected.add(item.turn_id)
                if item not in selected:
                    selected.append(item)
    eligible = [e for e in head if e not in selected and e.turn_id not in protected]
    needed = sum(e not in head for e in selected)
    if not eligible or not needed:
        return head
    if needed > len(eligible):
        selected = selected[:len(eligible)]
        needed = sum(e not in head for e in selected)
    remove = sorted(eligible, key=relevance)[:needed]
    if ranker.common:
        result = [*head[:3], *(e for e in selected if e not in head[:3])]
        result.extend(e for e in head if e not in result and e not in remove)
        return result
    # Preserve the positions of all other evidence, especially a multi-turn exchange.
    replacements = iter(e for e in selected if e not in head)
    return [next(replacements) if e in remove else e for e in head]
