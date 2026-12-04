import json
from collections import Counter

import pytest

from eval.benchmark_data import LOCOMO_TYPES, LONGMEMEVAL_TYPES
from eval.v4_holdout_manifest import (
    ATTEMPT_REPORT,
    LOCOMO_FILE,
    LONGMEMEVAL_FILE,
    PAYLOAD_HASH,
    SHADOW_REPORT,
    build_manifest,
    canonical_hash,
    file_hash,
    freeze_manifest,
    long_source,
)


def write_data(directory, name, rows):
    path = directory / name
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def locomo_record(corpus):
    return {
        "sample_id": corpus,
        "conversation": {
            "session_1_date_time": "1 January 2025",
            "session_1": [{"dia_id": "D1:1", "speaker": "Riley", "text": f"private dialogue {corpus}"}],
        },
        "qa": [{"question": "private question", "answer": "private answer", "category": category,
                "evidence": ["D1:1"]} for category in LOCOMO_TYPES for _ in range(4)],
    }


def long_record(ref, task, source=None):
    return {
        "question_id": ref,
        "question_type": task,
        "question": "private long question",
        "answer": "private long answer",
        "haystack_session_ids": [ref],
        "haystack_dates": ["1 January 2025"],
        "haystack_sessions": [[{"role": "user", "content": source or f"private dialogue {ref}", "has_answer": True}]],
    }


@pytest.fixture
def benchmark_inputs(tmp_path):
    locomo = [locomo_record(corpus) for corpus in ("conv-26", "tier2", "fresh-b", "fresh-a", "fresh-c")]
    base = "historical"
    long = [long_record(f"{task}-{index}", task) for task in sorted(LONGMEMEVAL_TYPES) for index in range(3)]
    long += [long_record(base, "multi-session"), long_record(f"{base}_abs", "multi-session", "abstention context"),
             long_record("renamed", "multi-session", f"private dialogue {base}"),
             long_record("attempted", "single-session-user"), long_record("unused_abs", "multi-session")]
    write_data(tmp_path, LOCOMO_FILE, locomo)
    write_data(tmp_path, LONGMEMEVAL_FILE, long)
    write_data(tmp_path, SHADOW_REPORT, {"groups": {"tier2_unseen_raw": {"cases": [
        {"benchmark": "locomo", "corpus_id": "tier2"}, {"benchmark": "longmemeval", "question_id": f"{base}_abs"},
    ]}}})
    write_data(tmp_path, ATTEMPT_REPORT, {"datasets": {"locomo": {"question_ids": ["conv-26:1"]},
                                                       "longmemeval": {"question_ids": ["attempted"]}}})
    return locomo, long


def test_holdout_is_stratified_unseen_and_order_stable(tmp_path, benchmark_inputs):
    manifest = build_manifest(tmp_path, tmp_path)
    locomo = manifest["benchmarks"]["locomo"]
    long = manifest["benchmarks"]["longmemeval"]
    assert (locomo["corpus_count"], locomo["question_count"], locomo["task_counts"]) == (
        2, 30, dict.fromkeys(LOCOMO_TYPES.values(), 6),
    )
    for cluster in locomo["corpora"]:
        assert cluster["corpus_id"] not in {"conv-26", "tier2"}
        assert cluster["turn_count"] == 1
        assert Counter(row["task"] for row in cluster["questions"]) == dict.fromkeys(LOCOMO_TYPES.values(), 3)
    assert (long["corpus_count"], long["question_count"], long["task_counts"]) == (
        12, 12, dict.fromkeys(LONGMEMEVAL_TYPES, 2),
    )
    assert len({row["haystack_sha256"] for row in long["corpora"]}) == 12
    assert all(len(row["questions"]) == 1 and not row["corpus_id"].endswith("_abs") for row in long["corpora"])
    assert {row["corpus_id"] for row in long["corpora"]}.isdisjoint({"historical", "renamed", "attempted"})
    assert manifest["historical_exclusions"]["longmemeval_duplicate_haystack_ids"] == ["renamed"]
    for dataset, filename in (("locomo", LOCOMO_FILE), ("longmemeval", LONGMEMEVAL_FILE)):
        assert manifest["source_datasets"][dataset]["sha256"] == file_hash(tmp_path / filename)
    assert manifest[PAYLOAD_HASH] == canonical_hash({key: value for key, value in manifest.items() if key != PAYLOAD_HASH})
    assert "private" not in json.dumps(manifest)

    # Report names written after preregistration never become an input to the frozen selection.
    write_data(tmp_path, "phase4_longmemeval_live_v4.json", {"cases": long["corpora"]})
    assert build_manifest(tmp_path, tmp_path) == manifest
    for filename, rows in zip((LOCOMO_FILE, LONGMEMEVAL_FILE), benchmark_inputs, strict=True):
        write_data(tmp_path, filename, list(reversed(rows)))
    assert build_manifest(tmp_path, tmp_path)["benchmarks"] == manifest["benchmarks"]


def test_frozen_manifest_refuses_changes_in_both_modes(tmp_path, benchmark_inputs):
    manifest = build_manifest(tmp_path, tmp_path)
    path = tmp_path / "holdout.json"
    digest = freeze_manifest(path, manifest)
    assert digest == freeze_manifest(path, manifest, check=True) == file_hash(path)
    original = path.read_bytes()
    changed = {**manifest, "seed": -1}
    for check in (False, True):
        with pytest.raises(ValueError, match="Frozen holdout differs"):
            freeze_manifest(path, changed, check=check)
        assert path.read_bytes() == original


def test_haystack_identity_ignores_session_order_and_evidence_flags():
    original = long_record("prior", "multi-session")
    original["haystack_sessions"].append([{"role": "assistant", "content": "context"}])
    original["haystack_session_ids"].append("second")
    original["haystack_dates"].append("2 January 2025")
    related = long_record("unseen-id", "single-session-user")
    related["haystack_sessions"] = [original["haystack_sessions"][1], [{"role": "user", "content": "private dialogue prior"}]]
    related["haystack_session_ids"].append("renamed")
    related["haystack_dates"].append("3 January 2025")
    assert long_source(original).haystack_sha256 == long_source(related).haystack_sha256
