"""Interval, payload and transactional tests on both repository implementations."""

from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import AsyncMock

import pytest
from test_dual_granularity import SCOPE, repo, run  # noqa: F401

from memweave.config import Settings
from memweave.core.local_observer import LocalObserver
from memweave.schemas import MemoryWrite
from memweave.storage.observer import CoveredFragments

OK = ('{"scene":{"points":[]},"facts":[]}', {})


def observe(store, compact, replies):
    complete = AsyncMock(side_effect=replies)
    cfg = Settings(mode="local", observer_v2=True, observer_compact=compact)
    stats = run(LocalObserver(store, cfg, complete=complete).consolidate(SCOPE))
    return stats, [t["content"] for call in complete.await_args_list
                   for t in json.loads(call.args[0]["messages"][1]["content"])["turns"]]


@pytest.mark.parametrize("compact_first", [False, True], ids=["A_v2_to_compact", "B_compact_to_v2"])
def test_switch_only_submits_uncovered_text(repo, compact_first):
    head, gap, tail = ("a" * 20000, "b" * 5000, "") if compact_first else ("a" * 8000, "b" * 8000, "c" * 1500)
    turn = repo.append_user_turn(SCOPE, head + gap + tail, 10)
    replies = [OK, TimeoutError(), TimeoutError()] + ([OK] if tail else [])
    stats, sent = observe(repo, compact_first, replies)
    assert stats["committed"] == (2 if tail else 1)
    assert sent == [head, gap, gap] + ([tail] if tail else [])
    stats, sent = observe(repo, not compact_first, [OK])
    assert stats["committed"] == 1 and sent == [gap]
    assert repo.observed_fragments(SCOPE).ranges == {turn.turn_seq: [(0, len(turn.content))]}
    for mode in (False, True):
        assert observe(repo, mode, []) == ({}, [])


@pytest.mark.parametrize("compact", [False, True])
def test_legacy_cursor_c(repo, compact):
    turn = repo.append_user_turn(SCOPE, "a" * 8000 + "b" * 8000 + "c" * 1500, 10)
    marker = MemoryWrite(visibility="task", memory_type="fact", expected_version=0, content="cursor",
                         source_turn_id=turn.turn_id, source_turn_seq=turn.turn_seq)
    with repo._connection(write=True) as db:
        repo._audit(db, marker, repo._observer_key(SCOPE, "task"), "NOOP", None, None,
                    "observer/v1 " + json.dumps([[turn.turn_seq, x] for x in (0, 16000)]),
                    repo._observer_stamp(), "sleep_worker", None)
    stats, sent = observe(repo, compact, [OK])
    assert stats["committed"] == 1 and sent == ["b" * 8000]
    assert observe(repo, not compact, []) == ({}, [])


def test_atomic_overlap_d(repo):
    turn = repo.append_user_turn(SCOPE, "a" * 17500, 10)

    def submit(left):
        return repo.commit_observation(SCOPE, [(turn, left, left + 8000)], None, [])

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(submit, [0] * 4))
    assert results.count([]) == 1 and results.count(["ALREADY_APPLIED"]) == 3
    assert submit(0) == submit(7999) == ["ALREADY_APPLIED"]
    assert repo.commit_observation(SCOPE, [(turn, 8000, 8100), (turn, 8099, 8200)], None, []) == ["ALREADY_APPLIED"]
    assert submit(8000) == []
    assert repo.observed_fragments(SCOPE).ranges == {turn.turn_seq: [(0, 16000)]}


def test_merged_gaps_are_clipped_per_turn():
    cursor = CoveredFragments([(1, 9, 20), [1, 1, 4], (1, 3, 5), (1, 5, 6), (2, 0)])
    assert list(cursor.gaps(1, 0, 22)) == [(0, 1), (6, 9), (20, 22)]
    assert list(cursor.gaps(1, 7, 8)) == [(7, 8)]
    assert list(cursor.gaps(2, 100, 9000)) == [(8000, 9000)]
