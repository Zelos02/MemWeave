"""Run the frozen v4.5.1 targeted canary and the gated LoCoMo-100 continuation."""

import argparse
import asyncio
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from statistics import mean

from eval import phase4, v4_5_locomo100 as legacy
from eval.locomo100_iter3_live import Iter3Evaluation
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import safe_error
from eval.v4_5_locomo100 import evidence_fingerprint, open_corpora
from eval.v4_5_locomo100_meter import StagedMeter
from eval.v4_5_1_locomo100_protection import STATE, atomic_json, capture_protection, sha256
from eval.v4_5_1_locomo100_report import build_statistics, write_report
from memweave.config import Settings


STAGE0 = Path("eval/v4_5_1_locomo100_stage0.json")
CANARY = Path("eval/v4_5_1_locomo100_canary_manifest.json")
OUTPUT = Path("eval/v4_5_1_locomo100_results.json")
REPORT = Path("eval/v4_5_1_locomo100_report.md")
ITER3 = Path("eval/v4_5_locomo100_results.json")
CANARY_LIMIT = 55_000
TOTAL_LIMIT = 240_000
MAX_PROJECTED_CHAT = 2_150
TARGETS = {
    "A": ("conv-26:30", "conv-26:37", "conv-26:88", "conv-26:140", "conv-26:142",
          "conv-41:6", "conv-41:17", "conv-41:35", "conv-41:39"),
    "B": ("conv-26:85", "conv-26:76", "conv-26:66", "conv-26:61"),
    "C": ("conv-26:134", "conv-26:52", "conv-41:47"),
}
D_REQUIRED = ("conv-26:176", "conv-41:154")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_frozen_inputs():
    manifest, cohorts, v44 = legacy.load_frozen_inputs()
    iter3 = read(ITER3)
    if (iter3.get("configuration", {}).get("iteration") != "iter3" or iter3.get("phase") != "full"
            or iter3.get("completed") != 100 or iter3["manifest"] != manifest
            or iter3["manifest_file_sha256"] != v44["manifest_file_sha256"]):
        raise ValueError("The frozen v4.5-iter3 baseline does not match the complete LoCoMo-100 evaluation")
    return manifest, cohorts, v44, iter3


def canary_selection(manifest, v44, iter3):
    qids = [row["question_id"] for row in manifest["questions"]]
    v44_score = {row["question_id"]: row["judge_correct"] for row in v44["cases"] if row["strategy"] == legacy.STRATEGY}
    iter3_score = {row["question_id"]: row["judge_correct"] for row in iter3["cases"]}
    if len(iter3_score) != 100 or set(iter3_score) != set(qids) or any(type(score) is not bool for score in iter3_score.values()):
        raise ValueError("The frozen v4.5-iter3 Judge coverage is inconsistent")
    regressions = {qid for qid in qids if v44_score.get(qid) is True and not iter3_score[qid]}
    cat5 = {row["question_id"] for row in manifest["questions"] if row["category"] == 5}
    other_misses = {qid for qid in qids if not iter3_score[qid]} - regressions - cat5
    other_correct = {qid for qid in qids if iter3_score[qid]} - cat5
    d_extra = [min((qid for qid in cat5 if qid.startswith(f"{corpus}:") and qid not in D_REQUIRED),
                   key=lambda qid: int(qid.split(":")[1])) for corpus in ("conv-26", "conv-41")]
    chosen = {**{group: list(ids) for group, ids in TARGETS.items()}, "D": [*D_REQUIRED, *d_extra]}
    populations = {"A": regressions, "B": other_misses, "C": other_correct, "D": cat5}
    selected = set().union(*map(set, chosen.values()))
    if (regressions != set(TARGETS["A"]) or len(selected) != 20 or sum(map(len, populations.values())) != 100
            or any(set(ids) - populations[group] for group, ids in chosen.items())):
        raise ValueError("The targeted sample or the mutually exclusive forecast strata differ from the frozen outcome classes")
    return {
        "source_manifest_sha256": manifest["manifest_sha256"], "question_ids": [qid for qid in qids if qid in selected],
        "sample_by_stratum": chosen, "population_by_stratum": {name: len(ids) for name, ids in populations.items()},
        "population_ids_by_stratum": {name: [qid for qid in qids if qid in ids] for name, ids in populations.items()},
        "stratum_descriptions": {
            "A": "iter3 相对 v4.4 的全部回归题", "B": "除 A 组与拒答题外的 iter3 其余错题",
            "C": "iter3 答对的非拒答题", "D": "冻结清单中的全部 Cat 5 拒答题",
        },
    }


def seal_canary(selection):
    if CANARY.is_file():
        if read(CANARY) != selection:
            raise ValueError("The existing v4.5.1 canary manifest differs from the fixed selection")
    else:
        with CANARY.open("x", encoding="utf-8") as stream:
            json.dump(selection, stream, ensure_ascii=False, indent=2)
            stream.write("\n")


def configuration(settings):
    return {**legacy.configuration(settings), "iteration": "v4.5.1", "canary_limit": CANARY_LIMIT,
            "cumulative_limit": TOTAL_LIMIT, "projected_chat_limit": MAX_PROJECTED_CHAT}


def require_stage0(settings, protection, manifest):
    if not STAGE0.is_file():
        raise ValueError(f"Missing Stage 0 receipt at {STAGE0.as_posix()}")
    receipt = read(STAGE0)
    diagnostic_checks = receipt.get("summary", {}).get("v451_checks", {}).get("checks", {})
    if (receipt.get("status") != "passed" or receipt.get("questions") != 100 or receipt.get("deepseek_requests") != 0
            or receipt.get("pytest", {}).get("failed") != 0 or not receipt["pytest"].get("passed")
            or receipt.get("protection", {}).get("complete") is not True
            or receipt["protection"].get("snapshot_sha256") != protection["snapshot_sha256"]
            or receipt.get("evidence_fingerprint") != evidence_fingerprint(settings)
            or receipt.get("new_consolidation_requests") != 0 or receipt.get("new_raw_turn_embeddings") != 0
            or not diagnostic_checks or not all(value is True for value in diagnostic_checks.values())):
        failed = ", ".join(name for name, value in diagnostic_checks.items() if value is not True)
        raise ValueError(f"Stage 0 is not sealed for the current v4.5.1 implementation{f' ({failed})' if failed else ''}")
    summary = receipt["summary"]
    rows = {row["question_id"]: row for row in receipt["cases"]}
    if set(rows) != {q["question_id"] for q in manifest["questions"]} or len(receipt["cases"]) != len(rows):
        raise ValueError("Stage 0 results do not cover the frozen questions exactly once")
    injection, = [item for item in summary["retrieval"]["all_paired"] if item["metric"] == "injection_hit_rate"]
    checks = {
        "oregon_source_fully_injected": "D18:3" in rows["conv-41:35"].get("complete_raw_archival_sources", ()),
        "all_three_backreference_turns_injected": {"D18:15", "D18:16", "D18:17"}.issubset(
            rows["conv-26:76"].get("complete_raw_archival_sources", ())
        ),
        "conv_26_85_d2_8_fully_injected": "D2:8" in rows["conv-26:85"].get("complete_raw_archival_sources", ()),
        "conv_41_67_d1_12_fully_injected": "D1:12" in rows["conv-41:67"].get("complete_raw_archival_sources", ()),
        "conv_41_47_d1_4_fully_injected": "D1:4" in rows["conv-41:47"].get("complete_raw_archival_sources", ()),
        "conv_41_5_d3_15_fully_injected": "D3:15" in rows["conv-41:5"].get("complete_raw_archival_sources", ()),
        "aggregation_and_recency_keep_two_tools": all(
            not rows[qid].get("direct_answer_reason") and rows[qid].get("compact_read_tools") is True
            and rows[qid].get("first_turn_tool_names") == ["get_task_history", "search_turns"]
            and rows[qid]["system_and_tool_tokens"]["tools"] > 0 for qid in ("conv-41:6", "conv-26:37")
        ),
        "mean_local_input_at_most_1450": mean(row["first_turn_input_tokens"] for row in rows.values()) <= 1_450,
        "paired_injection_at_least_70_56_percent": injection["n"] == 75 and round(100 * injection["v4_5"], 2) >= 70.56,
        "sha256_187_of_187": protection["complete"] is True and protection["matched"] == protection["expected"] == 187,
    }
    if failed := [key for key, passed in checks.items() if not passed]:
        raise ValueError(f"Stage 0 observations fail the local gates: {', '.join(failed)}")
    return {"path": STAGE0.as_posix(), "sha256": sha256(STAGE0), "checks": checks, "pytest": receipt["pytest"],
            "rerank": receipt.get("rerank"), "summary": summary}


def signature_for(settings, stage0, protection):
    paths = [Path(__file__), Path(legacy.__file__), Path("eval/locomo100_iter3_live.py"),
             Path("eval/v4_5_locomo100_meter.py"), Path("eval/v4_5_1_locomo100_protection.py")]
    values = {
        "evidence": evidence_fingerprint(settings), "stage0": stage0["sha256"], "protection": protection["snapshot_sha256"],
        "canary_manifest": sha256(CANARY), "configuration": configuration(settings),
        "evaluation_code": {file.name: sha256(file) for file in paths},
    }
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def canary_gate(selection, rows, bill, protection, backfills):
    samples = selection["sample_by_stratum"]
    outcomes = {row["question_id"]: row for row in rows if row["question_id"] in selection["question_ids"]
                and type(row.get("judge_correct")) is bool and row.get("foreground_token_source") == "provider"}
    groups = {}
    floor = Fraction()
    for group, qids in samples.items():
        complete = [qid for qid in qids if qid in outcomes]
        correct = [qid for qid in complete if outcomes[qid]["judge_correct"] is True]
        chat = [outcomes[qid]["foreground_tokens"] for qid in complete]
        population = selection["population_by_stratum"][group]
        floor += Fraction(population * sum(chat), len(qids) * 100)
        groups[group] = {"expected": len(qids), "judged": len(complete), "correct": len(correct), "correct_question_ids": correct,
                         "unjudged_question_ids": [qid for qid in qids if qid not in outcomes],
                         "mean_chat_tokens": mean(chat) if chat else None, "total_chat_tokens": sum(chat), "population": population}
    complete = len(outcomes) == 20
    checks = {
        "all_20_judged": complete,
        "a_at_least_5_or_a_plus_b_at_least_6": groups["A"]["correct"] >= 5 or groups["A"]["correct"] + groups["B"]["correct"] >= 6,
        "c_3_of_3": groups["C"]["correct"] == 3,
        "d_4_of_4": groups["D"]["correct"] == 4,
        "projected_chat_mean_at_most_2150": complete and floor <= MAX_PROJECTED_CHAT,
        "deepseek_within_55000": bill["cumulative_committed_tokens"] <= CANARY_LIMIT,
        "no_consolidation": bill["routes"]["consolidation"]["requests"] == 0,
        "no_raw_turn_embeddings": set(backfills) == {"conv-26", "conv-41"} and all(entry["new_turn_embeddings"] == 0 for entry in backfills.values()),
        "sha256_187_of_187": protection["complete"] is True and protection["matched"] == protection["expected"] == 187,
    }
    return {"passed": all(checks.values()), "checks": checks, "groups": groups, "completed": len(outcomes),
            "correct": sum(group["correct"] for group in groups.values()), "bill": bill,
            "projected_full_mean_chat_tokens": float(floor) if complete else None, "observed_cost_floor": float(floor)}


class Evaluation(Iter3Evaluation):
    def __init__(self, settings, manifest, cohorts, v44, iter3, signature, meter):
        super().__init__(STATE, settings, manifest, cohorts, v44, signature, meter)
        self.iter3 = iter3
        self.selection = canary_selection(manifest, v44, iter3)

    def publish_v451(self, phase, gate, stage0):
        rows = self.records()
        selected = self.selection["question_ids"] if phase == "canary" else self.metadata
        rows = [row for row in rows if row["question_id"] in selected]
        result = {
            "phase": phase, "status": "complete" if len(rows) == len(selected) else "partial",
            "expected": len(selected), "completed": len(rows), "signature": self.signature, "configuration": configuration(self.settings),
            "manifest": self.manifest, "manifest_file_sha256": sha256(legacy.MANIFEST), "stage0": stage0,
            "canary": {**self.selection, "gate": gate}, "cases": rows, "bill": self.meter.snapshot(),
            "protection": capture_protection(), "provider_ledger": self.meter.path.as_posix(),
            "backfills": self.backfills, "original_turn_embedding_requests": 0, "errors": self.errors,
            "frozen_results": {path.as_posix(): sha256(path) for path in (legacy.BASELINE, ITER3)},
            "statistics": build_statistics(self.manifest, rows, self.frozen, self.iter3),
        }
        atomic_json(OUTPUT, result)
        write_report(result, REPORT)
        return result


async def main_async(execute=False, prepare_only=False):
    settings = Settings.from_env()
    manifest, cohorts, v44, iter3 = load_frozen_inputs()
    protection = capture_protection()
    if not protection["complete"] or protection["matched"] != 187:
        raise ValueError("The v4.5.1 evaluation requires all 187 original hashes and the sealed archive hashes")
    selection = canary_selection(manifest, v44, iter3)
    seal_canary(selection)
    if prepare_only:
        print(json.dumps({"canary": selection, "protection": protection}, indent=2))
        return 0
    stage0 = require_stage0(settings, protection, manifest)
    if not execute:
        print(json.dumps({"stage0": stage0["checks"], "canary": selection, "protection": protection,
                          "configuration": configuration(settings)}, indent=2))
        return 0
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or not settings.enable_entity_graph or not settings.enable_temporal_index or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("The provider and retrieval settings differ from the frozen evaluation")
    signature = signature_for(settings, stage0, protection)
    with run_lock(STATE / "run.lock"):
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing checkpoints belong to a different sealed treatment")
        elif (STATE / "provider_ledger.jsonl").exists() or (STATE / "cases.jsonl").exists():
            raise ValueError("Existing v4.5.1 checkpoints have no treatment signature")
        else:
            with stamp.open("x", encoding="utf-8") as stream:
                stream.write(signature)
        receipt = STATE / "canary.json"
        saved = read(receipt) if receipt.is_file() else None
        if saved and saved["signature"] != signature:
            raise ValueError("The canary receipt belongs to a different treatment")
        if saved and saved.get("terminal") and not saved["gate"]["passed"]:
            print("The recorded 20-question gate held. Full evaluation did not start", flush=True)
            return 1
        meter = StagedMeter(STATE, signature, settings, limit=TOTAL_LIMIT if saved and saved["gate"]["passed"] else CANARY_LIMIT)
        evaluation = Evaluation(settings, manifest, cohorts, v44, iter3, signature, meter)
        if OUTPUT.is_file():
            previous = read(OUTPUT)
            if previous.get("signature") == signature:
                evaluation.backfills = previous.get("backfills", {})
                evaluation.errors = previous.get("errors", [])
        if saved and saved["gate"]["passed"]:
            gate = saved["gate"]
            if not set(selection["question_ids"]).issubset(evaluation.cases.cases):
                raise ValueError("Missing paid v4.5.1 canary checkpoints")
        else:
            finished = False
            try:
                await evaluation.run(selection["question_ids"])
                finished = True
            finally:
                gate = canary_gate(selection, evaluation.records(), meter.snapshot(), capture_protection(), evaluation.backfills)
                atomic_json(receipt, {"signature": signature, "gate": gate, "terminal": finished})
                evaluation.publish_v451("canary", gate, stage0)
            print(f"v4.5.1 canary {gate['completed']}/20 | gate {'passed' if gate['passed'] else 'held'} | "
                  f"DeepSeek {gate['bill']['deepseek_committed_tokens']:,}/{CANARY_LIMIT:,}", flush=True)
            if not gate["passed"]:
                return 1
            meter.limit = TOTAL_LIMIT
        print(f"v4.5.1 continuing to the 100-question sample under the cumulative {TOTAL_LIMIT:,}-token limit", flush=True)
        try:
            await evaluation.run(list(evaluation.metadata))
        finally:
            result = evaluation.publish_v451("full", gate, stage0)
        print(f"v4.5.1 full {result['completed']}/100 | DeepSeek {result['bill']['deepseek_committed_tokens']:,}/{TOTAL_LIMIT:,}", flush=True)
        return int(result["status"] != "complete" or not result["protection"]["complete"] or bool(meter.stop_reason))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true", help="seal the fixed targeted manifest and verify protected assets")
    mode.add_argument("--execute", action="store_true", help="send metered requests after Stage 0 passes")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(main_async(args.execute, args.prepare))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
