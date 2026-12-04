from datetime import UTC, datetime, timedelta

import pytest

from memweave.core import router
from memweave.core.temporal import (
    MAX_TEMPORAL_MENTIONS,
    datetime_from_ms,
    datetime_to_ms,
    extract_temporal_mentions,
    parse_explicit_occurred,
    parse_temporal_query,
    recorded_datetime,
    resolve_temporal_query,
    temporal_query_terms,
)
from memweave.storage.lexical import index_terms

ANCHOR = datetime(2023, 5, 8, tzinfo=UTC)
FALLBACK = datetime(2026, 3, 12, tzinfo=UTC)


def bounds(first, last):
    start = datetime.fromisoformat(first).replace(tzinfo=UTC)
    end = datetime.fromisoformat(last).replace(tzinfo=UTC) + timedelta(days=1, milliseconds=-1)
    return datetime_to_ms(start), datetime_to_ms(end)


@pytest.mark.parametrize("value,day", [
    ("1:56 pm on 8 May, 2023", "2023-05-08"),
    ("8 May 2023", "2023-05-08"),
    ("May 8, 2023", "2023-05-08"),
    ("2023/05/20 (Sat) 02:21", "2023-05-20"),
    ("2023-05-20", "2023-05-20"),
    ("2023年5月8日", "2023-05-08"),
    ("2023-05-20T23:45:01-04:00", "2023-05-21"),
])
def test_recorded_header_formats_are_utc_days_and_not_duplicated_in_body(value, day):
    content = f"[Recorded session date: {value}; original speaker: Jade]\nA jacket."
    anchor = recorded_datetime(content)
    spans = extract_temporal_mentions(content, fallback_created_at=FALLBACK, recorded_anchor=FALLBACK)
    assert anchor.date().isoformat() == day
    assert len(spans) == 1
    assert (spans[0].start_ms, spans[0].end_ms) == bounds(day, day)
    assert (spans[0].span_kind, spans[0].granularity, spans[0].anchor_text) == ("recorded", "day", value)


@pytest.mark.parametrize("text,first,last,granularity", [
    ("2022-04-15", "2022-04-15", "2022-04-15", "day"),
    ("2022/4/15", "2022-04-15", "2022-04-15", "day"),
    ("2022年4月15日", "2022-04-15", "2022-04-15", "day"),
    ("April 15, 2022", "2022-04-15", "2022-04-15", "day"),
    ("15 April 2022", "2022-04-15", "2022-04-15", "day"),
    ("in April 2022", "2022-04-01", "2022-04-30", "month"),
    ("2022年4月", "2022-04-01", "2022-04-30", "month"),
    ("2024-02", "2024-02-01", "2024-02-29", "month"),
    ("during Sept. 2022", "2022-09-01", "2022-09-30", "month"),
    ("in 2019", "2019-01-01", "2019-12-31", "year"),
    ("in 1846", "1846-01-01", "1846-12-31", "year"),
    ("2019年", "2019-01-01", "2019-12-31", "year"),
    ("summer 2023", "2023-06-01", "2023-08-31", "season"),
    ("spring of 2022", "2022-03-01", "2022-05-31", "season"),
    ("2023年冬天", "2023-12-01", "2024-02-29", "season"),
    ("last summer", "2022-06-01", "2022-08-31", "season"),
    ("this summer", "2023-06-01", "2023-08-31", "season"),
    ("next summer", "2024-06-01", "2024-08-31", "season"),
    ("今年夏天", "2023-06-01", "2023-08-31", "season"),
    ("去年冬天", "2022-12-01", "2023-02-28", "season"),
    ("today", "2023-05-08", "2023-05-08", "day"),
    ("yesterday", "2023-05-07", "2023-05-07", "day"),
    ("the day before yesterday", "2023-05-06", "2023-05-06", "day"),
    ("tomorrow", "2023-05-09", "2023-05-09", "day"),
    ("昨天", "2023-05-07", "2023-05-07", "day"),
    ("前天", "2023-05-06", "2023-05-06", "day"),
    ("last Saturday", "2023-05-06", "2023-05-06", "day"),
    ("this past Monday", "2023-05-01", "2023-05-01", "day"),
    ("上周日", "2023-05-07", "2023-05-07", "day"),
    ("next week", "2023-05-15", "2023-05-21", "week"),
    ("上周", "2023-05-01", "2023-05-07", "week"),
    ("last weekend", "2023-05-06", "2023-05-07", "range"),
    ("this weekend", "2023-05-13", "2023-05-14", "range"),
    ("next weekend", "2023-05-20", "2023-05-21", "range"),
    ("上周末", "2023-05-06", "2023-05-07", "range"),
    ("本周末", "2023-05-13", "2023-05-14", "range"),
    ("下周末", "2023-05-20", "2023-05-21", "range"),
    ("this month", "2023-05-01", "2023-05-31", "month"),
    ("下个月", "2023-06-01", "2023-06-30", "month"),
    ("去年", "2022-01-01", "2022-12-31", "year"),
    ("last year", "2022-01-01", "2022-12-31", "year"),
    ("4 years ago", "2019-01-01", "2019-12-31", "year"),
    ("twenty years ago", "2003-01-01", "2003-12-31", "year"),
    ("two weeks ago", "2023-04-24", "2023-04-30", "week"),
    ("两周前", "2023-04-24", "2023-04-30", "week"),
    ("二十年前", "2003-01-01", "2003-12-31", "year"),
    ("a couple of days ago", "2023-05-05", "2023-05-06", "range"),
    ("a few weeks ago", "2023-04-03", "2023-04-30", "range"),
])
def test_event_and_query_date_meanings_match(text, first, last, granularity):
    spans = extract_temporal_mentions(text, fallback_created_at=FALLBACK, recorded_anchor=ANCHOR)
    event, = [span for span in spans if span.span_kind == "event"]
    assert (event.start_ms, event.end_ms, event.granularity) == (*bounds(first, last), granularity)
    parsed = parse_temporal_query(text)
    resolved = resolve_temporal_query(parsed, datetime_to_ms(ANCHOR))
    assert (resolved.start_ms, resolved.end_ms, resolved.granularity) == (event.start_ms, event.end_ms, granularity)


@pytest.mark.parametrize("text,first,last", [
    ("Where was she between April 2022 and May 5, 2022?", "2022-04-01", "2022-05-05"),
    ("from 2022-04 to 2022-05-15", "2022-04-01", "2022-05-15"),
    ("between 2019 and 2020", "2019-01-01", "2020-12-31"),
    ("2022年4月15日到2022年5月1日", "2022-04-15", "2022-05-01"),
    ("2022年4月至2022年8月", "2022-04-01", "2022-08-31"),
])
def test_query_ranges_include_both_endpoints(text, first, last):
    query = router.route_query(text).temporal_query
    assert query.kind == "range"
    assert (query.start_ms, query.end_ms) == bounds(first, last)


def test_open_query_bounds_and_snapshot_precedence():
    since = router.route_query("What happened since April 2022?").temporal_query
    after = router.route_query("What happened after April 2022?").temporal_query
    before = router.route_query("What happened before April 2022?").temporal_query
    assert (since.kind, since.start_ms) == ("since", bounds("2022-04-01", "2022-04-30")[0])
    assert (after.kind, after.start_ms) == ("after", bounds("2022-04-01", "2022-04-30")[1] + 1)
    assert (before.kind, before.end_ms) == ("before", bounds("2022-04-01", "2022-04-30")[0] - 1)
    for text, boundary in (("As of 2026-03-02, what was the value?", "2026-03-02T23:59:59.999999+00:00"),
                           ("before 2026/03/02", "2026-03-01T23:59:59.999999+00:00"),
                           ("截至2026年3月2日的预算", "2026-03-02T23:59:59.999999+00:00")):
        assert router.route_query(text) == router.RetrievalRoute("as_of", datetime.fromisoformat(boundary))


def test_recent_summer_and_year_queries_resolve_against_the_retrieval_anchor():
    anchor = datetime(2024, 10, 15, tzinfo=UTC)
    for text, first, last in (("for the summer", "2024-06-01", "2024-08-31"),
                              ("in this year", "2024-01-01", "2024-12-31"),
                              ("最近", "2024-09-16", "2024-10-15")):
        parsed = router.route_query(text).temporal_query
        assert (parsed.start_ms, parsed.end_ms, parsed.kind) == (None, None, "relative")
        resolved = resolve_temporal_query(parsed, anchor)
        assert (resolved.start_ms, resolved.end_ms) == bounds(first, last)


def test_weekend_windows_on_sunday_and_across_new_year():
    anchor = datetime(2023, 12, 31, tzinfo=UTC)
    for phrase, first, last in (("last weekend", "2023-12-23", "2023-12-24"),
                                ("this weekend", "2023-12-30", "2023-12-31"),
                                ("next weekend", "2024-01-06", "2024-01-07")):
        resolved = resolve_temporal_query(parse_temporal_query(phrase), anchor)
        assert (resolved.start_ms, resolved.end_ms) == bounds(first, last)


@pytest.mark.parametrize("text", [
    "When did Melanie paint a sunrise?", "What is the budget?", "Where was the 2020 car from?",
    "The price is 2000 dollars and the project number is 2023.", "as of 2025-02-30",
    "How many weeks passed between Maria adopting Coco and Shadow?", "What is the budget?\nQuestion date: 2025-06-24",
    "Do you like weekend picnics?", "周末活动有什么好处？",
])
def test_no_specific_occurrence_window_does_not_trigger(text):
    assert router.route_query(text).temporal_query is None


def test_disabled_route_never_runs_occurrence_parser(monkeypatch):
    def forbidden(_):
        raise AssertionError("disabled parser called")

    monkeypatch.setattr(router, "parse_temporal_query", forbidden)
    assert router.route_query("where did they live in 2019?", enable_temporal=False).temporal_query is None
    assert router.route_query("when did they move?", enable_temporal=False).mode == "history"


def test_explicit_span_validation_deduplication_maximum_and_epoch_arithmetic():
    assert parse_explicit_occurred("2024-02") == (*bounds("2024-02-01", "2024-02-29"), "month")
    assert parse_explicit_occurred("1969-12-31") == (-86_400_000, -1, "day")
    assert datetime_from_ms(-1) == datetime(1969, 12, 31, 23, 59, 59, 999_000, UTC)
    assert datetime_to_ms(datetime(1969, 12, 31, 23, 59, 59, 999_999, UTC)) == -1
    assert parse_explicit_occurred("2023-02-29") is None
    assert parse_explicit_occurred("2024-13") is None
    repeated = "; ".join(["2024-03-01"] * 3 + [f"2024-03-{day:02}" for day in range(2, 30)])
    spans = extract_temporal_mentions(repeated, fallback_created_at=FALLBACK,
                                      explicit_occurred=("2024-03-01", None))
    assert len(spans) == MAX_TEMPORAL_MENTIONS
    assert len({(item.span_kind, item.start_ms, item.end_ms) for item in spans}) == len(spans)
    windows = extract_temporal_mentions("Meeting", fallback_created_at=FALLBACK,
                                        explicit_occurred=("2024-02-03", "2024-03"))
    assert (windows[1].start_ms, windows[1].end_ms, windows[1].granularity) == (
        *bounds("2024-02-03", "2024-03-31"), "range",
    )


def test_temporal_query_terms_keep_shared_index_keys_and_strip_date_glue():
    assert temporal_query_terms("What did Jade wear in April 2022?") == set(index_terms("Jade wear")[1].split())
    assert temporal_query_terms("What are Caroline's plans for the summer?") == set(index_terms("Caroline plans")[1].split())
    assert temporal_query_terms("How many weddings have I attended this year?") == set(index_terms("weddings attended")[1].split())
    keys = temporal_query_terms("请问2024年3月成都活动")
    assert keys == set(index_terms("成都活动")[0].split())
