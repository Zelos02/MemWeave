"""Resume the signed iter3 run under the user-approved full-evaluation cap."""

import argparse
import asyncio
import json
from pathlib import Path

from eval import locomo100_iter3_live as live
from eval.benchmark_runtime import CaseCheckpoint
from eval.v4_5_locomo100_meter import prior_ledger
from memweave.config import Settings


BASELINE = live.STATE / "closeout-baseline"


def verify_assets():
    preflight = live.read(live.STATE / "live-preflight-sha256.json")
    protection = live.capture_protection()
    if protection != preflight["protected"] or protection["matched"] != 187 or not protection["complete"]:
        raise ValueError("The 187 protected assets differ from the signed iter3 run")
    observed = {
        path.as_posix(): live.sha256(path)
        for path in sorted(Path("src/memweave").rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }
    if len(observed) != 44 or observed != preflight["production_sha256"]:
        raise ValueError("The 44 production hashes differ from the signed iter3 run")
    archives = preflight["canary1_archive_sha256"]
    if any(live.sha256(Path(name)) != digest for name, digest in archives.items()):
        raise ValueError("The first canary archive differs from the signed iter3 run")
    if live.sha256(live.STAGE0) != preflight["stage0_sha256"]:
        raise ValueError("The existing Stage 0 receipt changed")
    return protection, archives, {"expected": 44, "matched": 44, "complete": True}


def save_baseline():
    postflight = live.read(live.STATE / "live-postflight-verification.json")
    BASELINE.mkdir(exist_ok=True)
    paths = (
        (live.OUTPUT, BASELINE / live.OUTPUT.name, postflight["live_result_sha256"]),
        (live.REPORT, BASELINE / live.REPORT.name, postflight["live_report_sha256"]),
    )
    for source, target, digest in paths:
        if not target.exists():
            if live.sha256(source) != digest:
                raise ValueError(f"Cannot archive the original canary output {source}")
            with target.open("xb") as file:
                file.write(source.read_bytes())
        if live.sha256(target) != digest:
            raise ValueError(f"The iter3 canary archive changed at {target}")
    ledger = live.STATE / "provider_ledger.jsonl"
    prefix = BASELINE / ledger.name
    if not prefix.exists():
        with prefix.open("xb") as file:
            file.write(ledger.read_bytes())
    if not ledger.read_bytes().startswith(prefix.read_bytes()):
        raise ValueError("The original iter3 provider ledger is not preserved as an append-only prefix")
    prior = prior_ledger(prefix)
    if (prior["deepseek_committed_tokens"] != 54_768
            or sum(route["requests"] for route in prior["routes"].values()) != 99):
        raise ValueError("The archived canary ledger does not match the approved opening balance")
    return live.read(paths[0][1]), postflight["route_requests_and_settlements"]["started"]


def verify_reuse(evaluation, original, prior_count):
    reused = {row["question_id"]: row for row in original["cases"]}
    if len(reused) != 22 or original["bill"]["cumulative_committed_tokens"] != 54_768:
        raise ValueError("The original canary does not contain the authorized 22 cases and 54,768 Tokens")
    if any(evaluation.cases.cases.get(qid, {}).get("record") != row for qid, row in reused.items()):
        raise ValueError("An original judged checkpoint is missing or changed")
    if any(row["target"] in reused for key, row in evaluation.meter.started.items() if key > prior_count):
        raise ValueError("An original judged question was dispatched again")
    return reused


async def execute():
    settings = Settings.from_env()
    manifest, cohorts, frozen = live.runner.load_frozen_inputs()
    with live.run_lock(live.STATE / "run.lock"):
        protection, archives, production = verify_assets()
        stage0 = live.require_stage0(settings, protection)
        live.validate_origin(settings)
        signature = live.signature_for(settings, stage0, protection)
        if (live.STATE / "signature").read_text(encoding="utf-8") != signature:
            raise ValueError("The current treatment does not match the existing iter3 checkpoint signature")
        canary = live.read(live.STATE / "canary.json")
        if canary["signature"] != signature or canary["gate"]["completed"] != 22:
            raise ValueError("The original iter3 canary receipt does not match the manual approval")
        original, prior_count = save_baseline()
        meter = live.StagedMeter(live.STATE, signature, settings, limit=live.TOTAL_LIMIT)
        evaluation = live.Iter3Evaluation(live.STATE, settings, manifest, cohorts, frozen, signature, meter)
        reused = verify_reuse(evaluation, original, prior_count)
        canary_ids = evaluation.selection["question_ids"]
        pending_canary = [qid for qid in canary_ids if qid not in reused]
        selected = [*pending_canary, *(qid for qid in evaluation.metadata if qid not in canary_ids)]
        if len(selected) != 78 or not set(reused).issubset(canary_ids):
            raise ValueError("The requested continuation must exclude exactly the original 22 cases")
        approval = {
            "approved": True,
            "reused_question_ids": list(reused),
            "prior_deepseek_tokens": 54_768,
            "pending_canary_question_ids": pending_canary,
            "cumulative_deepseek_limit": live.TOTAL_LIMIT,
        }
        print(f"Manual Stage 2 approval | {len(evaluation.cases.cases)}/100 checkpointed | "
              f"DeepSeek {meter.charged:,}/{live.TOTAL_LIMIT:,} | 187/187 assets and 44/44 production files", flush=True)
        try:
            await evaluation.run(selected)
        finally:
            verify_reuse(evaluation, original, prior_count)
            protection, archives, production = verify_assets()
            result = evaluation.publish_iter3(phase="full", gate=canary["gate"], stage0=stage0, archives=archives)
            result["manual_stage2_override"] = approval
            result["production_protection"] = production
            live.atomic_json(live.OUTPUT, result)
        print(f"Closeout {result['completed']}/100 | DeepSeek reported {result['bill']['deepseek_reported_tokens']:,}"
              f" | committed {result['bill']['cumulative_committed_tokens']:,}/{live.TOTAL_LIMIT:,}", flush=True)
        return int(result["status"] != "complete" or bool(meter.stop_reason))


def publish(annotation_path):
    with live.run_lock(live.STATE / "run.lock"):
        protection, archives, production = verify_assets()
        original, prior_count = save_baseline()
        settings = Settings.from_env()
        stage0 = live.require_stage0(settings, protection)
        signature = live.signature_for(settings, stage0, protection)
        result = live.read(live.OUTPUT)
        manifest, _, frozen = live.runner.load_frozen_inputs()
        checkpoint = CaseCheckpoint(live.STATE / "cases.jsonl", signature)
        cases = {row["question_id"]: row for row in result["cases"]}
        expected = {question["question_id"] for question in manifest["questions"]}
        if (result["phase"] != "full" or result["status"] != "complete" or result["signature"] != signature
                or result["completed"] != 100 or len(result["cases"]) != 100 or cases.keys() != expected
                or any(checkpoint.cases.get(qid, {}).get("record") != row for qid, row in cases.items())):
            raise ValueError("Publication requires the complete 100-question iter3 checkpoint")
        reused = {row["question_id"]: row for row in original["cases"]}
        if any(cases[qid] != row for qid, row in reused.items()):
            raise ValueError("An original canary record changed")
        ledger = live.STATE / "provider_ledger.jsonl"
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
        dispatched = [row for row in rows if row["kind"] == "start"]
        if any(row["target"] in reused for row in dispatched if row["id"] > prior_count):
            raise ValueError("An already judged canary question was dispatched again")
        audit = prior_ledger(ledger)
        bill = result["bill"]
        background = result["backfills"]
        if (audit["deepseek_committed_tokens"] != bill["cumulative_committed_tokens"]
                or audit["deepseek_committed_tokens"] > live.TOTAL_LIMIT
                or bill["cumulative_reserved_exposure"] > live.TOTAL_LIMIT
                or any(audit["routes"][name]["reported_tokens"] != route["reported_tokens"]
                       or audit["routes"][name]["requests"] != route["requests"] for name, route in bill["routes"].items())
                or bill["routes"]["consolidation"]["requests"] or result["original_turn_embedding_requests"]
                or set(background) != {question["corpus_id"] for question in manifest["questions"]}
                or any(row["new_turn_embeddings"] for row in background.values())):
            raise ValueError("The final receipts differ from the append-only ledger or the approved constraints")
        if annotation_path:
            annotations = live.read(annotation_path)
            if annotations.keys() != {qid for qid, row in cases.items() if row["judge_correct"] is False}:
                raise ValueError("The attribution file must cover exactly the questions judged incorrect")
            result.update(manual_error_attribution=annotations, manual_error_attribution_path=annotation_path.as_posix())
        result.update(protection=protection, production_protection=production, canary1_archive=archives,
                      statistics=live.build_statistics(manifest, result["cases"], frozen))
        result["closeout_verification"] = {
            "checkpoint_reuse": len(reused),
            "new_judgments": len(cases) - len(reused),
            "prior_provider_requests": prior_count,
            "new_provider_requests": len(dispatched) - prior_count,
            "new_deepseek_reported_tokens": bill["deepseek_reported_tokens"] - 54_768,
            "unresolved_dispatched_requests": bill["unresolved_dispatched_requests"],
        }
        live.atomic_json(live.OUTPUT, result)
        live.write_report(result, live.REPORT)
        result["result_name"] = live.runner.OUTPUT.name
        temporary_report = live.runner.REPORT.with_suffix(".closeout.md")
        live.write_report(result, temporary_report)
        live.atomic_json(live.runner.OUTPUT, result)
        temporary_report.replace(live.runner.REPORT)
        live.atomic_json(live.STATE / "closeout-postflight-verification.json", {
            **result["closeout_verification"],
            "production_protection": production,
            "protected": protection,
            "canary1_archive_sha256": archives,
            "stage0_sha256": stage0["sha256"],
            "result_sha256": live.sha256(live.runner.OUTPUT),
            "report_sha256": live.sha256(live.runner.REPORT),
        })
    print(f"Published 100/100, preserved {len(reused)}/22 checkpoints, and verified 187/187 + 44/44 hashes.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--execute", action="store_true", help="start the manually approved paid continuation")
    mode.add_argument("--publish", action="store_true", help="validate and publish the completed results without requests")
    parser.add_argument("--annotations", type=Path, help="per-question attribution JSON for publication")
    args = parser.parse_args(argv)
    if args.execute:
        return asyncio.run(execute())
    publish(args.annotations)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
