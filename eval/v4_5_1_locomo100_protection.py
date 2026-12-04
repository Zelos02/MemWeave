"""Freeze historical LoCoMo assets separately from the v4.5.1 run."""

import json
from pathlib import Path

from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT
from eval.v4_5_locomo100_protection import atomic_json, sha256


STATE = BENCHMARKS / "v4_5_1_locomo100_state"
SNAPSHOT = STATE / "protection-snapshot.json"
LEGACY_COUNT = 187
REQUIRED_ARCHIVES = (
    "eval/v4_5_locomo100_results.json",
    "eval/v4_5_locomo100_report.md",
    "eval/v4_5_locomo100_canary1_results.json",
    "eval/v4_5_locomo100_canary1_report.md",
    "data/benchmarks/v4_5_locomo100_iter3_state/answers.jsonl",
    "data/benchmarks/v4_5_locomo100_iter3_state/cases.jsonl",
    "data/benchmarks/v4_5_locomo100_iter3_state/provider_ledger.jsonl",
    "data/benchmarks/v4_5_locomo100_iter3_state/wire_responses.jsonl",
)


def _file_hashes() -> dict[str, str]:
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_locomo100*"),
        *evaluation.glob("v4_5_locomo100*"),
        *evaluation.glob("locomo100_iter3*"),
        *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(STATE)),
    }
    return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}


def capture_protection() -> dict:
    """Verify original asset hashes and the complete pre-v4.5.1 historical inventory."""
    legacy = json.loads(LEGACY_SNAPSHOT.read_text(encoding="utf-8"))
    if len(legacy) != LEGACY_COUNT:
        raise ValueError("Expected the original 187-entry LoCoMo protection manifest")

    observed = _file_hashes()
    legacy_matched = sum(observed.get(path) == digest for path, digest in legacy.items())
    if not SNAPSHOT.exists():
        if legacy_matched != LEGACY_COUNT or not set(REQUIRED_ARCHIVES).issubset(observed):
            raise ValueError("Historical LoCoMo assets are missing or changed before the v4.5.1 snapshot")
        if (STATE / "signature").exists() or (STATE / "provider_ledger.jsonl").exists():
            raise ValueError("The v4.5.1 protection snapshot must predate live checkpoints")
        STATE.mkdir(parents=True, exist_ok=True)
        with SNAPSHOT.open("x", encoding="utf-8") as stream:
            json.dump(observed, stream, indent=2)
            stream.write("\n")

    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    unexpected = sorted(observed.keys() - expected.keys())
    changed = sorted(path for path in expected.keys() & observed.keys() if expected[path] != observed[path])
    archives = expected.keys() - legacy.keys()
    archive_matched = sum(observed.get(path) == expected[path] for path in archives)
    covers_legacy = all(expected.get(path) == digest for path, digest in legacy.items())
    return {
        "snapshot_path": SNAPSHOT.as_posix(),
        "snapshot_sha256": sha256(SNAPSHOT),
        "expected": LEGACY_COUNT,
        "matched": legacy_matched,
        "archive_expected": len(archives),
        "archive_matched": archive_matched,
        "all_expected": len(expected),
        "all_matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "unexpected": unexpected,
        "complete": covers_legacy and legacy_matched == LEGACY_COUNT and not (missing or changed or unexpected),
    }
