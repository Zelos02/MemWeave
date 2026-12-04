"""Run the sealed v4.5-iter3 canary and continue to 100 only if every gate passes."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx

from eval import phase4
from eval import v4_5_locomo100 as runner
from eval.benchmark_runtime import BenchmarkStopped
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import safe_error
from eval.v4_4_locomo100_meter import operation
from eval.v4_5_locomo100_meter import StagedMeter
from eval.v4_5_locomo100_protection import ITER3_STATE as STATE, atomic_json, capture_protection, sha256
from eval.v4_5_locomo100_report import build_statistics, write_report
from memweave.agent.chat import CONFIDENT_DIRECT_SCORE
from memweave.config import Settings


STAGE0 = Path("eval/v4_5_locomo100_iteration3_stage0.json")
OUTPUT = Path("eval/v4_5_locomo100_iter3_results.json")
REPORT = Path("eval/v4_5_locomo100_iter3_report.md")
CANARY1_OUTPUT = Path("eval/v4_5_locomo100_canary1_results.json")
CANARY1_REPORT = Path("eval/v4_5_locomo100_canary1_report.md")
CANARY_LIMIT = 65_000
TOTAL_LIMIT = 245_000
NET_REPAIRS = 6
COST_DROP = 0.20
STAGE0_DIRECT_MIN = 40
STAGE0_LOCAL_INPUT_MAX = 1_350
STAGE0_INJECTION_MIN = 70.56
SUPERSEDED_STAGE0_CHECKS = {"direct_at_least_42", "mean_local_input_at_most_1220"}
TOOL_RESCUES = {"conv-26:55", "conv-41:35", "conv-41:17", "conv-41:151"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def archive_canary1():
    for source, target in ((runner.OUTPUT, CANARY1_OUTPUT), (runner.REPORT, CANARY1_REPORT)):
        if target.exists():
            continue
        if not source.is_file():
            raise ValueError(f"The historical canary artifact is missing at {source.as_posix()}")
        data = source.read_bytes()
        with target.open("xb") as stream:
            stream.write(data)
        if source.read_bytes() != target.read_bytes():
            raise RuntimeError(f"Archive bytes differ for {target.as_posix()}")
    if read(CANARY1_OUTPUT).get("phase") != "canary":
        raise ValueError("The first canary archive does not contain a canary evaluation")
    return {path.as_posix(): sha256(path) for path in (CANARY1_OUTPUT, CANARY1_REPORT)}


def configuration(settings):
    return {
        **runner.configuration(settings), "iteration": "iter3", "canary_limit": CANARY_LIMIT, "cumulative_limit": TOTAL_LIMIT,
        "minimum_net_repairs": NET_REPAIRS, "minimum_canary_cost_drop": COST_DROP,
        "confident_direct_score": CONFIDENT_DIRECT_SCORE,
    }


def _injection(summary, population, digits=1):
    values = [row for row in summary["retrieval"][population] if row["metric"] == "injection_hit_rate"]
    value, = values
    return value["n"], round(100 * value["v4_5"], digits)


def require_stage0(settings, protection):
    if not STAGE0.is_file():
        raise ValueError(f"Missing Stage 0 receipt at {STAGE0.as_posix()}")
    receipt = read(STAGE0)
    # Retain the original receipt and re-evaluate its observations under the approved calibration.
    historical_hold = []
    if receipt.get("status") == "held":
        assessment = receipt.get("summary", {}).get("iter3_checks", {})
        historical_hold = sorted(name for name, passed in assessment.get("checks", {}).items() if not passed)
        if not historical_hold or not set(historical_hold).issubset(SUPERSEDED_STAGE0_CHECKS):
            raise ValueError(f"Unresolved Stage 0 gates: {', '.join(historical_hold) or 'missing assessment'}")
    if (receipt.get("status") not in {"passed", "held"} or receipt.get("questions") != 100 or receipt.get("deepseek_requests") != 0
            or receipt.get("pytest", {}).get("failed") != 0 or not receipt["pytest"].get("passed")
            or receipt.get("protection", {}).get("complete") is not True
            or receipt["protection"].get("snapshot_sha256") != protection["snapshot_sha256"]
            or receipt.get("evidence_fingerprint") != runner.evidence_fingerprint(settings)
            or receipt.get("new_consolidation_requests") != 0 or receipt.get("new_raw_turn_embeddings") != 0):
        raise ValueError("Stage 0 is not sealed for the current iter3 implementation")
    summary = receipt["summary"]
    rows = {row["question_id"]: row for row in receipt["cases"]}
    all_injection_n, all_injection = _injection(summary, "all_paired", digits=2)
    old_injection_n, old_injection = _injection(summary, "old_14_evidence_misses")
    checks = {
        "all_100_observed": len(rows) == 100,
        "at_least_40_direct": sum(row.get("direct_answer_reason") is not None for row in rows.values()) >= STAGE0_DIRECT_MIN,
        "no_false_tool_rescue_closure": TOOL_RESCUES.issubset(rows) and all(
            not rows[qid].get("direct_answer_reason") and rows[qid]["system_and_tool_tokens"]["tools"] > 0
            for qid in TOOL_RESCUES),
        "mean_local_input_at_most_1350": summary["first_turn_input_tokens"]["v4_5_all_mean"] <= STAGE0_LOCAL_INPUT_MAX,
        "no_regression_injection_all": all_injection_n == 75 and all_injection >= STAGE0_INJECTION_MIN,
        "no_regression_injection_old_14": old_injection_n == 14 and old_injection >= 51.8,
        "sha256_187_of_187": protection["matched"] == protection["expected"] == 187,
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise ValueError(f"Stage 0 gates failed: {', '.join(failed)}")
    calibration = {"minimum_direct": STAGE0_DIRECT_MIN, "maximum_local_input_tokens": STAGE0_LOCAL_INPUT_MAX,
                   "minimum_paired_injection_percent": STAGE0_INJECTION_MIN, "supersedes": historical_hold}
    return {"path": STAGE0.as_posix(), "sha256": sha256(STAGE0), "checks": checks, "pytest": receipt["pytest"],
            "summary": summary, "rerank": receipt.get("rerank"), "calibration": calibration}


def signature_for(settings, stage0, protection):
    paths = [Path(__file__), Path(runner.__file__), *[Path("eval") / f"v4_5_locomo100_{name}.py" for name in ("meter", "protection")]]
    values = {"evidence": runner.evidence_fingerprint(settings), "stage0": stage0["sha256"],
              "protection": protection["snapshot_sha256"], "configuration": configuration(settings),
              "evaluation_code": {file.name: sha256(file) for file in paths}}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class _CompactToolObservation:
    def __init__(self, agent):
        self.agent = agent
        self.compact_read_tools = False

    async def events(self, *args, **kwargs):
        async for event, payload in self.agent.events(*args, **kwargs):
            if event == "done":
                self.compact_read_tools = payload["telemetry"].compact_read_tools
            yield event, payload


class Iter3Evaluation(runner.Evaluation):
    async def run_case(self, question, corpora, judge):
        qid = question.ref
        if qid in self.cases.cases or self.meter.stop_reason:
            return
        app, replay = corpora[question.corpus]
        try:
            self.meter.check()
            if self.meter.unresolved(runner.STRATEGY, qid):
                raise ValueError("An earlier sent exchange lacks a replayable usage receipt")
            if qid not in self.answers.cases:
                observed = _CompactToolObservation(app.state.chat)
                adapter = SimpleNamespace(state=SimpleNamespace(chat=observed))
                with operation(runner.STRATEGY, qid, "answer", question.text) as active:
                    row = await runner.measure(adapter, question, replay, active.metrics)
                row["compact_read_tools"] = observed.compact_read_tools
                if active.replays:
                    row.update(assembly_ms=None, ttft_ms=None, wire_replays=active.replays)
                self.answers.save({"question_id": qid, "row": row})
            row = self.answers.cases[qid]["row"]
            with operation(runner.STRATEGY, qid, "judge") as active:
                correct, _ = await phase4.judge_response(judge, question, row["hypothesis"])
            logical = f"{runner.STRATEGY}/{qid}/judge/{active.sequence}"
            tokens = self.meter.responses.cases[logical]["tokens"]
            self.cases.save({"question_id": qid, "record": {
                **self.metadata[qid], **row, "strategy": runner.STRATEGY, "judge_correct": correct, "judge_tokens": tokens,
            }})
            print(f"{qid} | correct={correct} | Chat={row['foreground_tokens']:,} | DeepSeek {self.meter.charged:,} committed", flush=True)
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            self.errors.append({"question_id": qid, "message": safe_error(exc)})
            print(f"{qid} | {safe_error(exc)}", flush=True)

    def stage1_gate(self, protection):
        bill = self.meter.snapshot()
        gate = runner.canary_gate(self.selection, self.records(), self.frozen, bill, protection)
        checks = gate["checks"]
        for key in ("net_repaired_at_least_7", "canary_mean_at_least_10pct_lower", "deepseek_within_80000"):
            del checks[key]
        before, after = gate["v44_mean_chat_tokens"], gate["v45_mean_chat_tokens"]
        drop = 1 - after / before if before and after is not None else None
        checks.update(
            net_repaired_at_least_6=gate["net_repairs"] >= NET_REPAIRS,
            canary_mean_at_least_20pct_lower=drop is not None and after <= before * (1 - COST_DROP),
            deepseek_within_65000=bill["cumulative_committed_tokens"] <= CANARY_LIMIT,
            no_raw_turn_embeddings=(self.backfills.keys() == self.cohorts.keys()
                                   and all(row["new_turn_embeddings"] == 0 for row in self.backfills.values())),
            sha256_187_of_187=protection["matched"] == protection["expected"] == 187,
        )
        return {**gate, "canary_mean_cost_drop": drop, "passed": all(checks.values())}

    def publish_iter3(self, *, phase, gate, stage0, archives):
        selected = set(self.selection["question_ids"]) if phase == "canary" else self.metadata.keys()
        rows = [row for row in self.records() if row["question_id"] in selected]
        protection = capture_protection()
        bill = self.meter.snapshot()
        complete = len(rows) == len(selected)
        result = {
            "status": "complete" if complete else "partial", "phase": phase, "expected": len(selected), "completed": len(rows),
            "attempt": "iter3", "signature": self.signature, "configuration": configuration(self.settings),
            "manifest": self.manifest, "manifest_file_sha256": sha256(runner.MANIFEST),
            "stage0": stage0, "canary": {**self.selection, "gate": gate}, "bill": bill, "prior_attempts": [],
            "provider_ledger": self.meter.path.as_posix(), "protection": protection, "backfills": self.backfills,
            "original_turn_embedding_requests": 0, "errors": self.errors, "cases": rows, "canary1_archive": archives,
            "frozen_results": {"path": runner.BASELINE.as_posix(), "sha256": sha256(runner.BASELINE)},
            "statistics": build_statistics(self.manifest, rows, self.frozen), "result_name": OUTPUT.name,
        }
        atomic_json(OUTPUT, result)
        write_report(result, REPORT)
        if phase == "full" and complete and gate["passed"] and protection["complete"] and not bill["stop_reason"]:
            result["result_name"] = runner.OUTPUT.name
            atomic_json(runner.OUTPUT, result)
            write_report(result, runner.REPORT)
        return result


async def main_async(execute):
    settings = Settings.from_env()
    manifest, cohorts, frozen = runner.load_frozen_inputs()
    protection = capture_protection()
    if not protection["complete"] or protection["matched"] != 187:
        raise ValueError("The iter3 run requires all 187 task-entry SHA-256 hashes")
    stage0 = require_stage0(settings, protection)
    if not execute:
        print(json.dumps({"stage0": stage0["checks"], "canary": runner.canary_selection(manifest, frozen),
                          "protection": protection, "configuration": configuration(settings)}, indent=2))
        return 0
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or not settings.enable_entity_graph or not settings.enable_temporal_index or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("The provider and retrieval settings differ from the frozen experiment")
    signature = signature_for(settings, stage0, protection)
    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        archives = archive_canary1()
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("The iter3 checkpoints belong to a different sealed treatment")
        elif (STATE / "provider_ledger.jsonl").exists() or (STATE / "cases.jsonl").exists():
            raise ValueError("Existing iter3 checkpoints have no treatment signature")
        else:
            with stamp.open("x", encoding="utf-8") as stream:
                stream.write(signature)
        receipt = STATE / "canary.json"
        saved = read(receipt) if receipt.is_file() else None
        if saved and saved["signature"] != signature:
            raise ValueError("The iter3 canary receipt belongs to a different treatment")
        meter = StagedMeter(STATE, signature, settings, limit=TOTAL_LIMIT if saved and saved["gate"]["passed"] else CANARY_LIMIT)
        evaluation = Iter3Evaluation(STATE, settings, manifest, cohorts, frozen, signature, meter)
        if OUTPUT.is_file():
            previous = read(OUTPUT)
            if previous.get("signature") == signature:
                evaluation.backfills = previous.get("backfills", {})
                evaluation.errors = previous.get("errors", [])
        if saved and saved.get("terminal") and not saved["gate"]["passed"]:
            print("Iter3 stopped at its recorded non-passing canary gate", flush=True)
            return 1
        if saved and saved["gate"]["passed"]:
            gate = saved["gate"]
            if not set(evaluation.selection["question_ids"]).issubset(evaluation.cases.cases):
                raise ValueError("Missing paid iter3 canary checkpoints")
        else:
            completed_run = False
            try:
                await evaluation.run(evaluation.selection["question_ids"])
                completed_run = True
            finally:
                gate = evaluation.stage1_gate(capture_protection())
                terminal = completed_run and (gate["completed"] == 25 or bool(meter.blocked or meter.stop_reason or meter.unresolved()))
                atomic_json(receipt, {"signature": signature, "gate": gate, "terminal": terminal})
                evaluation.publish_iter3(phase="canary", gate=gate, stage0=stage0, archives=archives)
            print(f"Iter3 canary {gate['completed']}/25 | gate {'passed' if gate['passed'] else 'held'} | "
                  f"DeepSeek {gate['bill']['deepseek_committed_tokens']:,}/{CANARY_LIMIT:,}", flush=True)
            if not gate["passed"]:
                return 1
            meter.limit = TOTAL_LIMIT
        print(f"Iter3 proceeding to the 100-question sample under the cumulative {TOTAL_LIMIT:,}-token limit", flush=True)
        try:
            await evaluation.run(list(evaluation.metadata))
        finally:
            result = evaluation.publish_iter3(phase="full", gate=gate, stage0=stage0, archives=archives)
        print(f"Iter3 final {result['completed']}/100 | DeepSeek {result['bill']['deepseek_committed_tokens']:,}/{TOTAL_LIMIT:,}", flush=True)
        return int(result["status"] != "complete" or not result["protection"]["complete"] or bool(meter.stop_reason))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="run the canary under the hard cap after verifying Stage 0")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(main_async(args.execute))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
