"""MemWeave v4.7.2 (Phase 1.2): Converged 3-section 220-tok Dossiers + calibrated online instructions."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

import httpx

import eval.v4_7_1_locomo100 as v471_mod
from eval.benchmark_runtime import BenchmarkStopped
from eval.v4_3_live import safe_error
from eval.v4_5_locomo100_protection import BENCHMARKS, sha256


def _configure_v472() -> None:
    v471_mod.STATE = BENCHMARKS / "v4_7_phase1_2_state"
    v471_mod.SNAPSHOT = v471_mod.STATE / "protection-snapshot.json"
    v471_mod.DOSSIER_AUDIT_FILE = v471_mod.STATE / "dossier_audit.json"
    v471_mod.OUTPUT_100 = Path("eval/v4_7_2_locomo100_results.json")
    v471_mod.REPORT_100 = Path("eval/v4_7_2_locomo100_report.md")

    def _protected_hashes_v472() -> dict[str, str]:
        evaluation = Path("eval")
        paths = {
            *evaluation.glob("v4_4_locomo100*"),
            *evaluation.glob("v4_5_locomo100*"),
            *evaluation.glob("v4_5_1_locomo100*"),
            *evaluation.glob("v4_6_*"),
            *evaluation.glob("v4_7_locomo100*"),
            *evaluation.glob("v4_7_1_locomo100*"),
            *evaluation.glob("locomo100_iter3*"),
            *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(v471_mod.STATE)),
        }
        return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}

    v471_mod._protected_hashes = _protected_hashes_v472


def main():
    _configure_v472()
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--phase-a", action="store_true")
    mode.add_argument("--conv26-only", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--skip-conv26-gate", action="store_true")
    parser.add_argument("--dossier-limit", type=int, default=v471_mod.DOSSIER_LIMIT)
    parser.add_argument("--total-limit", type=int, default=v471_mod.TOTAL_LIMIT)
    try:
        rc = asyncio.run(v471_mod.run_v471(parser.parse_args()))
        if v471_mod.REPORT_100.is_file():
            text = v471_mod.REPORT_100.read_text(encoding="utf-8")
            text = text.replace("v4.7.1 (Phase 1.1)", "v4.7.2 (Phase 1.2)")
            v471_mod.REPORT_100.write_text(text, encoding="utf-8")
        return rc
    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"v4.7.2 stopped: {safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
