import pytest

from memweave.core.extractor import quote_supports
from memweave.schemas import Candidate


def candidate(quote, value):
    return Candidate(
        memory_type="task_state", visibility="task", slot_key="budget",
        content=f"预算：{value} 元", value=value, confidence=1,
        source_turn_id="known-source", source_turn_seq=4, source_quote=quote,
    )


@pytest.mark.parametrize(("quote", "number"), [
    ("改成两千元", 2000),
    ("原定五千块", 5000),
    ("收三百五十元", 350),
    ("费用 1.5 万元", 15000),
    ("预算是 ２千", 2000),
    ("负三百五十元", -350),
    ("壹萬貳仟元", 12000),
    ("一千零五元", 1005),
    ("￥5,000 元", 5000),
    ("预算为三百五", 350),
    ("归还 1万2千 元", 12000),
])
def test_numeric_quote_accepts_normalized_value(quote, number):
    raw = f"用户原话：{quote}，请保留。"
    assert quote_supports(candidate(quote, number), raw)
    assert quote_supports(candidate(quote, str(number)), raw)
    assert quote_supports(candidate(quote, f"{number} 元"), raw)


@pytest.mark.parametrize(("quote", "number", "raw"), [
    ("预算两千元", 2000, "预算五千元"),
    ("预算两千元", 5000, "预算两千元"),
    ("费用1.5万", 1.5, "费用1.5万"),
    ("预算2千", 2, "预算2千"),
    ("归还 1万2千", 2000, "归还 1万2千"),
    ("一起讨论方案", 1, "一起讨论方案"),
    ("价格5000元", "500", "价格5000元"),
])
def test_numeric_quote_rejects_fabricated_or_partial_value(quote, number, raw):
    assert not quote_supports(candidate(quote, number), raw)


@pytest.mark.parametrize("value", [
    ["pottery", {"secondary": "hiking"}],
    {"activities": ["pottery", "hiking"]},
])
def test_nested_json_values_require_each_leaf_in_the_source_quote(value):
    quote = "I enjoy pottery and hiking."
    item = candidate(quote, value)
    assert quote_supports(item, quote)
    missing = candidate(quote, {"activities": ["pottery", "cycling"]})
    assert not quote_supports(missing, quote)
    assert not quote_supports(candidate(quote, []), quote)
    assert not quote_supports(candidate(quote, {}), quote)
    assert not quote_supports(candidate(quote, ["pottery", "   "]), quote)
