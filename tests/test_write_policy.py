"""Regression tests for sentence splitting, negated forget, and prompt language rules."""

from memweave.core.consolidator import DECISION_RULES
from memweave.core.extractor import EXTRACT_PROMPT, _quote_stance
from memweave.core.write_policy import assertion_stance, contains_retraction, user_sentences


def test_english_period_separates_declarative_from_trailing_question():
    raw = (
        "[Recorded session date: 1:36 pm on 3 July, 2023; original speaker: Melanie]\n"
        "Wow, Caroline! That's great! I just signed up for a pottery class yesterday. "
        "It's like therapy for me, letting me express myself and get creative. "
        "Have you found any activities that make you feel the same way?"
    )
    quote = "I just signed up for a pottery class yesterday. It's like therapy for me, letting me express myself and get creative."
    assert _quote_stance(quote, raw) == "asserted"
    assert _quote_stance("Have you found any activities that make you feel the same way?", raw) == "question"


def test_sentence_splitting_preserves_decimals_and_abbreviations():
    raw = "Dr. Smith set the budget to 3.5 million. Should we double check?"
    sentences = [s[0].strip() for s in user_sentences(raw)]
    assert sentences == ["Dr. Smith set the budget to 3.5 million.", "Should we double check?"]
    assert assertion_stance(sentences[0]) == "asserted"
    assert assertion_stance(sentences[1]) == "question"


def test_negated_english_forget_is_not_retraction_but_imperative_forget_is():
    assert contains_retraction("That's a memory I'll never forget.") is False
    assert contains_retraction("I won't forget that trip.") is False
    assert contains_retraction("Please don't forget to send the notes.") is False
    assert contains_retraction("Forget my hobbies.") is True
    assert contains_retraction("Please forget the earlier budget.") is True
    assert contains_retraction("I'll never forget it, and cancel the old plan.") is True


def test_prompts_require_source_language_preservation():
    assert "相同的主语言" in EXTRACT_PROMPT
    assert "禁止把英文原话翻译成中文" in EXTRACT_PROMPT
    assert "保持与原记忆相同的语言" in DECISION_RULES
