"""MemWeave v4.7.3 (Phase 1.3): v4.6 DIRECT_INSTRUCTIONS (+entity dossiers) + reused Phase 1.2A 220t dossiers."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from eval import phase4
import eval.v4_7_1_locomo100 as v471_mod
from eval.benchmark_runtime import BenchmarkStopped
from eval.v4_3_live import safe_error
from eval.v4_5_locomo100_protection import BENCHMARKS, atomic_json, sha256

PHASE12_STATE = BENCHMARKS / "v4_7_phase1_2_state"


def _configure_v473() -> None:
    v471_mod.STATE = BENCHMARKS / "v4_7_phase1_3_state"
    v471_mod.SNAPSHOT = v471_mod.STATE / "protection-snapshot.json"
    v471_mod.DOSSIER_AUDIT_FILE = v471_mod.STATE / "dossier_audit.json"
    v471_mod.OUTPUT_100 = Path("eval/v4_7_3_locomo100_results.json")
    v471_mod.REPORT_100 = Path("eval/v4_7_3_locomo100_report.md")

    def _protected_hashes_v473() -> dict[str, str]:
        evaluation = Path("eval")
        paths = {
            *evaluation.glob("v4_4_locomo100*"),
            *evaluation.glob("v4_5_locomo100*"),
            *evaluation.glob("v4_5_1_locomo100*"),
            *evaluation.glob("v4_6_*"),
            *evaluation.glob("v4_7_locomo100*"),
            *evaluation.glob("v4_7_1_locomo100*"),
            *evaluation.glob("v4_7_2_locomo100*"),
            *evaluation.glob("locomo100_iter3*"),
            *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(v471_mod.STATE)),
        }
        return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}

    v471_mod._protected_hashes = _protected_hashes_v473

    # Pre-seed isolated authorities and dossier audit from Phase 1.2A (0 offline DeepSeek tokens).
    v471_mod.STATE.mkdir(parents=True, exist_ok=True)
    for corpus_id in ("conv-26", "conv-41"):
        src = PHASE12_STATE / f"{corpus_id}_authority"
        dst = v471_mod.STATE / f"{corpus_id}_authority"
        if not (dst / "benchmark.db").exists():
            phase4.copy_cached_corpus(src, dst, "benchmark.db", "qdrant", None)
    if not v471_mod.DOSSIER_AUDIT_FILE.exists():
        audit_data = json.loads((PHASE12_STATE / "dossier_audit.json").read_text(encoding="utf-8"))
        atomic_json(v471_mod.DOSSIER_AUDIT_FILE, audit_data)


def main():
    _configure_v473()
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--conv26-only", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--skip-conv26-gate", action="store_true")
    parser.add_argument("--dossier-limit", type=int, default=v471_mod.DOSSIER_LIMIT)
    parser.add_argument("--total-limit", type=int, default=220_000)
    args = parser.parse_args()
    args.phase_a = False
    try:
        rc = asyncio.run(v471_mod.run_v471(args))
        if v471_mod.REPORT_100.is_file():
            text = v471_mod.REPORT_100.read_text(encoding="utf-8")
            text = text.replace("v4.7.1 (Phase 1.1)", "v4.7.3 (Phase 1.3)")
            v471_mod.REPORT_100.write_text(text, encoding="utf-8")
        return rc
    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"v4.7.3 stopped: {safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
