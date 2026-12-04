"""Verify the v4.4 archives and source databases against their task-entry bytes."""

import hashlib
import json
from pathlib import Path


BENCHMARKS = Path("data/benchmarks")
STATE = BENCHMARKS / "v4_5_locomo100_state"
ITER3_STATE = BENCHMARKS / "v4_5_locomo100_iter3_state"
SNAPSHOT = STATE / "protection-snapshot.json"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_json(path: Path, document) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _files() -> dict[str, str]:
    files = (
        *Path("eval").glob("v4_4_locomo100*"),
        *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(STATE) and not path.is_relative_to(ITER3_STATE)),
    )
    return {path.as_posix(): sha256(path) for path in sorted(files) if path.is_file()}


def capture_protection() -> dict:
    observed = _files()
    if not SNAPSHOT.exists():
        if not any(name.startswith("data/benchmarks/v4_4_locomo100_state/") for name in observed):
            raise ValueError("The v4.4 checkpoint directory is missing")
        STATE.mkdir(parents=True, exist_ok=True)
        with SNAPSHOT.open("x", encoding="utf-8") as stream:
            json.dump(observed, stream, indent=2)
            stream.write("\n")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    added = sorted(observed.keys() - expected.keys())
    changed = sorted(name for name in expected.keys() & observed.keys() if expected[name] != observed[name])
    return {
        "snapshot_path": SNAPSHOT.as_posix(),
        "snapshot_sha256": sha256(SNAPSHOT),
        "expected": len(expected),
        "matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "unexpected": added,
        "complete": bool(expected) and not (missing or changed or added),
    }
