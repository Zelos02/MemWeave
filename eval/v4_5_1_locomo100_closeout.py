"""Continue the sealed v4.5.1 run under the approved C-group waiver."""

import argparse
import asyncio
import hashlib
from pathlib import Path

from eval import v4_5_1_locomo100 as live
from memweave.config import Settings


PLAN = live.STATE / "full-preflight.json"
ITER3_PREFLIGHT = Path("data/benchmarks/v4_5_locomo100_iter3_state/live-preflight-sha256.json")
CHECKPOINTS = ("cases.jsonl", "answers.jsonl", "provider_ledger.jsonl", "wire_responses.jsonl")
OPENING_TOKENS = 39_909
OPENING_REQUESTS = 81


class CloseoutMeter(live.StagedMeter):
    async def admit(self, active, route, logical, fingerprint, reserve):
        if active.target not in self.authorized_questions:
            raise ValueError(f"Question is outside the authorized continuation: {active.target}")
        return await super().admit(active, route, logical, fingerprint, reserve)


def production_hashes():
    sources = {path.as_posix(): live.sha256(path) for path in sorted(Path("src/memweave").rglob("*"))
               if path.is_file() and "__pycache__" not in path.parts}
    historical = live.read(ITER3_PREFLIGHT)["production_sha256"]
    if len(sources) != 44 or sources.keys() != historical.keys():
        raise ValueError("The production inventory differs from the 44 frozen paths")
    # The Stage 0 fingerprint covers Python, JSON and SQL. Verify the other four files here.
    if any(sources[name] != digest for name, digest in historical.items()
           if Path(name).suffix not in {".py", ".json", ".sql"}):
        raise ValueError("A production static asset differs from the protected historical inventory")
    return sources


def capture_prefixes():
    return {name: {"size": (live.STATE / name).stat().st_size, "sha256": live.sha256(live.STATE / name)}
            for name in CHECKPOINTS}


def verify_frozen(plan, reused, meter):
    for name, expected in plan["checkpoint_prefixes"].items():
        with (live.STATE / name).open("rb") as stream:
            observed = hashlib.sha256(stream.read(expected["size"])).hexdigest()
        if observed != expected["sha256"]:
            raise ValueError(f"A Stage 1 checkpoint prefix changed: {name}")
    if (live.sha256(live.STATE / "canary.json") != plan["canary_sha256"]
            or (live.STATE / "signature").read_text(encoding="utf-8") != plan["signature"]):
        raise ValueError("The sealed canary or treatment signature changed")
    if any(row["target"] in reused for key, row in meter.started.items() if key > OPENING_REQUESTS):
        raise ValueError("An original Stage 1 question was dispatched again")
    protection = live.capture_protection()
    if not protection["complete"] or protection != plan["protection"]:
        raise ValueError("The 187 original or 342 extended protection hashes changed")
    if production_hashes() != plan["production_sha256"]:
        raise ValueError("A production file differs from the 44-file preflight snapshot")
    return protection, {"matched": 44, "expected": 44, "complete": True, "changed": [],
                        "snapshot_path": PLAN.as_posix(), "snapshot_sha256": live.sha256(PLAN)}


def publish(evaluation, stage0, gate, approval, protection, source_protection):
    rows = evaluation.records()
    pending = [qid for qid in approval["remaining_question_ids"] if qid not in evaluation.cases.cases]
    approval = {**approval, "new_judged_questions": 80 - len(pending), "unjudged_question_ids": pending}
    result = {
        "phase": "full", "status": "complete" if len(rows) == 100 else "partial", "expected": 100,
        "completed": len(rows), "signature": evaluation.signature, "configuration": live.configuration(evaluation.settings),
        "manifest": evaluation.manifest, "manifest_file_sha256": live.sha256(live.legacy.MANIFEST), "stage0": stage0,
        "canary": {**evaluation.selection, "gate": gate}, "release_override": approval,
        "cases": rows, "bill": evaluation.meter.snapshot(), "protection": protection,
        "source_protection": source_protection, "provider_ledger": evaluation.meter.path.as_posix(),
        "backfills": evaluation.backfills, "original_turn_embedding_requests": 0, "errors": evaluation.errors,
        "frozen_results": {path.as_posix(): live.sha256(path) for path in (live.legacy.BASELINE, live.ITER3)},
        "statistics": live.build_statistics(evaluation.manifest, rows, evaluation.frozen, evaluation.iter3),
    }
    live.atomic_json(live.OUTPUT, result)
    live.write_report(result, live.REPORT)
    return result


async def closeout(execute):
    settings = Settings.from_env()
    with live.run_lock(live.STATE / "run.lock"):
        manifest, cohorts, v44, iter3 = live.load_frozen_inputs()
        protection = live.capture_protection()
        if not protection["complete"] or protection["matched"] != 187 or protection["all_matched"] != 342:
            raise ValueError("The protection manifests do not match the sealed run")
        stage0 = live.require_stage0(settings, protection, manifest)
        live.validate_origin(settings)
        signature = live.signature_for(settings, stage0, protection)
        canary_path = live.STATE / "canary.json"
        saved = live.read(canary_path)
        gate = saved["gate"]
        if (saved["signature"] != signature or (live.STATE / "signature").read_text(encoding="utf-8") != signature
                or not saved["terminal"] or gate["completed"] != 20 or gate["passed"]
                or {key for key, passed in gate["checks"].items() if passed is not True} != {"c_3_of_3"}
                or gate["bill"]["cumulative_committed_tokens"] != OPENING_TOKENS):
            raise ValueError("Existing checkpoints do not match the authorized 20-question canary")
        selection = live.canary_selection(manifest, v44, iter3)
        live.seal_canary(selection)
        reused = selection["question_ids"]
        remaining = [q["question_id"] for q in manifest["questions"] if q["question_id"] not in reused]
        if (len(set(reused)) != 20 or len(set(remaining)) != 80
                or set(selection["sample_by_stratum"]["C"]) - set(gate["groups"]["C"]["correct_question_ids"]) != {"conv-41:47"}):
            raise ValueError("The authorization must cover precisely the 80 remaining questions and the single C-group miss")
        meter = CloseoutMeter(live.STATE, signature, settings, limit=live.TOTAL_LIMIT)
        meter.authorized_questions = set(remaining)
        evaluation = live.Evaluation(settings, manifest, cohorts, v44, iter3, signature, meter)
        previous = live.read(live.OUTPUT)
        if previous["signature"] != signature or previous["canary"]["gate"] != gate:
            raise ValueError("Published results disagree with the sealed canary")
        evaluation.backfills = previous["backfills"]
        evaluation.errors = previous["errors"]
        if (not set(reused).issubset(evaluation.cases.cases) or not set(reused).issubset(evaluation.answers.cases)
                or live.canary_gate(selection, evaluation.records(), gate["bill"], protection, evaluation.backfills) != gate):
            raise ValueError("Canary checkpoints do not reproduce the originally published gate")
        if not PLAN.exists():
            if (set(evaluation.cases.cases) != set(reused) or set(evaluation.answers.cases) != set(reused)
                    or len(meter.started) != OPENING_REQUESTS or set(meter.started) != set(meter.finished)
                    or set(row["target"] for row in meter.started.values()) != set(reused)
                    or {**meter.snapshot(), "limit": live.CANARY_LIMIT} != gate["bill"]):
                raise ValueError("The live checkpoints do not have the authorized opening balance")
            live.atomic_json(PLAN, {"signature": signature, "canary_sha256": live.sha256(canary_path),
                                    "protection": protection, "production_sha256": production_hashes(),
                                    "checkpoint_prefixes": capture_prefixes()})
        plan = live.read(PLAN)
        verify_frozen(plan, reused, meter)
        approval = {
            "approved": True, "waived_gate": "c_3_of_3", "reason": "人工豁免 C 组唯一未过题 conv-41:47",
            "prior_deepseek_tokens": OPENING_TOKENS, "cumulative_deepseek_limit": live.TOTAL_LIMIT,
            "reused_question_ids": reused, "remaining_question_ids": remaining, "original_checkpoints_preserved": True,
        }
        print(f"Closeout preflight | judged {len(evaluation.cases.cases)}/100 | 20 reused | "
              f"DeepSeek {meter.charged:,}/{live.TOTAL_LIMIT:,} | SHA-256 187/187 + 342/342 + 44/44", flush=True)
        if not execute:
            return 0
        try:
            await evaluation.run(remaining)
        finally:
            protection, source_protection = verify_frozen(plan, reused, meter)
            result = publish(evaluation, stage0, gate, approval, protection, source_protection)
        print(f"Closeout {result['completed']}/100 | DeepSeek {result['bill']['cumulative_committed_tokens']:,}/"
              f"{live.TOTAL_LIMIT:,}", flush=True)
        return int(result["status"] != "complete" or bool(meter.stop_reason))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="send metered requests for the 80 approved questions")
    args = parser.parse_args()
    try:
        return asyncio.run(closeout(args.execute))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{live.safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
