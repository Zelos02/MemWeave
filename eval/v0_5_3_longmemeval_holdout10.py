"""MemWeave v0.5.3: Disjoint 10-Question Unseen LongMemEval-S Holdout & 40-Q Combined Report."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import random
from statistics import mean

from eval import phase4
from eval.benchmark_data import Question, load_questions
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT, atomic_json, sha256
import eval.v4_6_phase2a_conv26 as p2a_mod
from eval.v4_6_phase2a_conv26 import Phase2aMeter, RoutedMetrics
from eval.v5_0_longmemeval30 import (
    DATASET_PATH,
    MANIFEST_PATH as BASE30_MANIFEST_PATH,
    STAGE1_QUOTAS as HOLDOUT_QUOTAS,
    STRATA_ORDER,
    _evaluate_one_question,
    build_summary_and_report,
    mcnemar_exact,
    percentile,
    wilson_ci,
)
from memweave.config import Settings
from memweave.core.budget import TokenCounter

HOLDOUT_MANIFEST_PATH = Path("eval/v0_5_3_longmemeval_holdout10_manifest.json")
HOLDOUT_STATE_DIR = BENCHMARKS / "v0_5_3_longmemeval_holdout10_state"
HOLDOUT_SEED = 20260503
OUT_JSON = Path("eval/v0_5_3_longmemeval_holdout10_results.json")
OUT_MD = Path("eval/v0_5_3_longmemeval_holdout10_report.md")
BASE30_V053_JSON = Path("eval/v0_5_3_longmemeval30_results.json")
COMBINED40_MD = Path("eval/v0_5_3_longmemeval40_report.md")


def build_or_load_holdout_manifest(
    dataset_path: Path = DATASET_PATH,
    manifest_path: Path = HOLDOUT_MANIFEST_PATH,
    exclude_manifest_path: Path = BASE30_MANIFEST_PATH,
) -> dict:
    if manifest_path.is_file():
        return json.loads(manifest_path.read_text(encoding="utf-8"))

    base30 = json.loads(exclude_manifest_path.read_text(encoding="utf-8"))
    excluded_ids = {item["question_id"] for item in base30["items"]}

    questions = load_questions(dataset_path, "longmemeval")
    by_stratum: dict[str, list[Question]] = {k: [] for k in STRATA_ORDER}
    for q in sorted(questions, key=lambda item: item.ref):
        if q.ref in excluded_ids:
            continue
        by_stratum[q.task].append(q)

    rng = random.Random(HOLDOUT_SEED)
    for key in STRATA_ORDER:
        rng.shuffle(by_stratum[key])

    items: list[dict] = []
    cursors = {key: 0 for key in STRATA_ORDER}
    rem = dict(HOLDOUT_QUOTAS)
    while any(rem.values()):
        for key in STRATA_ORDER:
            if rem[key] > 0:
                q = by_stratum[key][cursors[key]]
                cursors[key] += 1
                rem[key] -= 1
                items.append({
                    "stage": 3,
                    "question_id": q.ref,
                    "task": q.task,
                    "official_task": q.official_task,
                    "sessions": len(q.sessions),
                    "turns": sum(len(s.messages) for s in q.sessions),
                    "user_turns": sum(1 for s in q.sessions for m in s.messages if m.speaker == "user"),
                    "question_date": q.date,
                })

    for idx, item in enumerate(items, 1):
        item["index"] = idx

    overlap = excluded_ids & {item["question_id"] for item in items}
    if overlap:
        raise ValueError(f"Holdout manifest overlaps base 30-Q manifest: {sorted(overlap)}")

    payload = {
        "benchmark": "longmemeval-s-holdout10",
        "dataset": dataset_path.as_posix(),
        "dataset_sha256": sha256(dataset_path),
        "excluded_manifest": exclude_manifest_path.as_posix(),
        "excluded_manifest_sha256": base30["manifest_sha256"],
        "excluded_count": len(excluded_ids),
        "seed": HOLDOUT_SEED,
        "total": len(items),
        "quotas": HOLDOUT_QUOTAS,
        "items": items,
    }
    payload["manifest_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    atomic_json(manifest_path, payload)
    return payload


def capture_holdout_protection(state: Path) -> dict:
    snapshot_path = state / "protection-snapshot.json"
    legacy = json.loads(LEGACY_SNAPSHOT.read_text(encoding="utf-8"))
    legacy_core = {k: v for k, v in legacy.items() if not k.endswith(("-wal", "-shm"))}
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_*_results.json"),
        *evaluation.glob("v4_*_report.md"),
        *evaluation.glob("v5_0_*_results.json"),
        *evaluation.glob("v5_0_*_report.md"),
        *evaluation.glob("v0_5_1_*_results.json"),
        *evaluation.glob("v0_5_1_*_report.md"),
        *evaluation.glob("v0_5_2_*_results.json"),
        *evaluation.glob("v0_5_2_*_report.md"),
        *(Path(p) for p in legacy_core if Path(p).is_file()),
    }
    observed = {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}
    legacy_matched = sum(observed.get(path) == digest for path, digest in legacy_core.items())
    if not snapshot_path.exists():
        if legacy_matched != len(legacy_core):
            raise ValueError(f"Legacy protection mismatch: {legacy_matched}/{len(legacy_core)}")
        state.mkdir(parents=True, exist_ok=True)
        atomic_json(snapshot_path, observed)
    expected = json.loads(snapshot_path.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    changed = sorted(path for path in expected.keys() & observed.keys() if expected[path] != observed[path])
    return {
        "snapshot_path": snapshot_path.as_posix(),
        "snapshot_sha256": sha256(snapshot_path),
        "legacy_expected": len(legacy_core),
        "legacy_matched": legacy_matched,
        "all_expected": len(expected),
        "all_matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "complete": legacy_matched == len(legacy_core) and not missing and not changed,
    }


def write_combined_40_report(base30_payload: dict, holdout10_payload: dict, out_md: Path) -> None:
    cases30 = base30_payload["cases"]
    cases10 = holdout10_payload["cases"]
    all40 = [*cases30, *cases10]
    n = len(all40)
    if n == 0:
        return

    def _stats(subset: list[dict]) -> dict:
        m = len(subset)
        mw_ok = sum(1 for c in subset if c["memweave"]["judge_correct"])
        nr_ok = sum(1 for c in subset if c.get("naive_rag") and c["naive_rag"]["judge_correct"])
        wins = sum(1 for c in subset if c["memweave"]["judge_correct"] and not c["naive_rag"]["judge_correct"])
        losses = sum(1 for c in subset if not c["memweave"]["judge_correct"] and c["naive_rag"]["judge_correct"])
        r5_vals = [c["memweave"]["current_mode_recall_at_5"] for c in subset if c["memweave"].get("current_mode_recall_at_5") is not None]
        inj_vals = [c["memweave"]["injection_hit_rate"] for c in subset if c["memweave"].get("injection_hit_rate") is not None]
        nr_r5 = [c["naive_rag"]["current_mode_recall_at_5"] for c in subset if c["naive_rag"].get("current_mode_recall_at_5") is not None]
        return {
            "n": m,
            "mw_ok": mw_ok,
            "mw_ci": wilson_ci(mw_ok, m),
            "nr_ok": nr_ok,
            "nr_ci": wilson_ci(nr_ok, m),
            "wins": wins,
            "losses": losses,
            "p": mcnemar_exact(wins, losses),
            "r5": mean(r5_vals) if r5_vals else 0.0,
            "inj": mean(inj_vals) if inj_vals else 0.0,
            "nr_r5": mean(nr_r5) if nr_r5 else 0.0,
            "chat": mean(c["memweave"]["foreground_tokens"] for c in subset),
            "nr_chat": mean(c["naive_rag"]["foreground_tokens"] for c in subset),
            "ttft_p95": percentile([c["memweave"]["ttft_ms"] for c in subset if c["memweave"].get("ttft_ms") is not None], 0.95),
            "leaks": sum(int(c["memweave"].get("obsolete_leaks", 0)) for c in subset),
        }

    s30, s10, s40 = _stats(cases30), _stats(cases10), _stats(all40)
    lines = [
        f"# MemWeave v0.5.3 · LongMemEval-S 40 题汇总报告（30 题在线复测 + 10 题全新未测留出盲测）",
        "",
        f"- 基础 30 题 Manifest：`eval/v5_0_longmemeval30_manifest.json`（SHA-256 `{base30_payload['manifest_sha256'][:12]}...`，在线复测）",
        f"- 全新 10 题留出 Manifest：`{HOLDOUT_MANIFEST_PATH.as_posix()}`（SHA-256 `{holdout10_payload['manifest_sha256'][:12]}...`，seed `{HOLDOUT_SEED}`，与 30 题 0 重叠纯盲测）",
        f"- Judge：frozen **v3.2** · 淘汰值泄露：**{s40['leaks']}**",
        "",
        "## 一、分口径与合并 40 题核心对比",
        "",
        "| 口径 | 题数 | MemWeave v0.5.3（Wilson 95% CI） | Naive-RAG（Wilson 95% CI） | 净差 | 配对胜–负 | McNemar p | R@5 | 注入命中 | 均题 Chat Tok | 淘汰泄露 |",
        "| :--- | ---: | :--- | :--- | ---: | :---: | ---: | ---: | ---: | ---: | ---: |",
        f"| **全新未测留出盲测（Stage 3）** | {s10['n']} | **{s10['mw_ok']}/{s10['n']} ({100*s10['mw_ok']/s10['n']:.1f}%, {100*s10['mw_ci'][0]:.1f}%–{100*s10['mw_ci'][1]:.1f}%)** | {s10['nr_ok']}/{s10['n']} ({100*s10['nr_ok']/s10['n']:.1f}%, {100*s10['nr_ci'][0]:.1f}%–{100*s10['nr_ci'][1]:.1f}%) | **{100*(s10['mw_ok']-s10['nr_ok'])/s10['n']:+.1f}pp** | {s10['wins']}–{s10['losses']} | {s10['p']:.4f} | {100*s10['r5']:.1f}% | {100*s10['inj']:.1f}% | {s10['chat']:,.1f} | **{s10['leaks']}** |",
        f"| 既有 30 题在线复测（Stage 1+2） | {s30['n']} | **{s30['mw_ok']}/{s30['n']} ({100*s30['mw_ok']/s30['n']:.1f}%, {100*s30['mw_ci'][0]:.1f}%–{100*s30['mw_ci'][1]:.1f}%)** | {s30['nr_ok']}/{s30['n']} ({100*s30['nr_ok']/s30['n']:.1f}%, {100*s30['nr_ci'][0]:.1f}%–{100*s30['nr_ci'][1]:.1f}%) | **{100*(s30['mw_ok']-s30['nr_ok'])/s30['n']:+.1f}pp** | {s30['wins']}–{s30['losses']} | {s30['p']:.4f} | {100*s30['r5']:.1f}% | {100*s30['inj']:.1f}% | {s30['chat']:,.1f} | **{s30['leaks']}** |",
        f"| **合并全量 40 题** | {s40['n']} | **{s40['mw_ok']}/{s40['n']} ({100*s40['mw_ok']/s40['n']:.1f}%, {100*s40['mw_ci'][0]:.1f}%–{100*s40['mw_ci'][1]:.1f}%)** | {s40['nr_ok']}/{s40['n']} ({100*s40['nr_ok']/s40['n']:.1f}%, {100*s40['nr_ci'][0]:.1f}%–{100*s40['nr_ci'][1]:.1f}%) | **{100*(s40['mw_ok']-s40['nr_ok'])/s40['n']:+.1f}pp** | **{s40['wins']}–{s40['losses']}** | **{s40['p']:.4f}** | **{100*s40['r5']:.1f}%** | **{100*s40['inj']:.1f}%** | {s40['chat']:,.1f} | **{s40['leaks']}** |",
        "",
        "## 二、40 题七大任务分层准确率汇总",
        "",
        "| 分层任务 | 题数 | MemWeave v0.5.3 | Naive-RAG | 净差 | 均题 Chat Token |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for stratum in STRATA_ORDER:
        sub = [c for c in all40 if c["task"] == stratum]
        if not sub:
            continue
        mw_c = sum(1 for c in sub if c["memweave"]["judge_correct"])
        nr_c = sum(1 for c in sub if c["naive_rag"]["judge_correct"])
        avg_tok = mean(c["memweave"]["foreground_tokens"] for c in sub)
        lines.append(
            f"| {stratum} | {len(sub)} | {mw_c}/{len(sub)} ({100*mw_c/len(sub):.0f}%) | "
            f"{nr_c}/{len(sub)} ({100*nr_c/len(sub):.0f}%) | {100*(mw_c-nr_c)/len(sub):+.0f}pp | {avg_tok:,.1f} |"
        )
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def run_holdout(args: argparse.Namespace) -> int:
    manifest = build_or_load_holdout_manifest()
    if args.build_manifest_only:
        print(
            f"Holdout manifest ready: {HOLDOUT_MANIFEST_PATH} | total={manifest['total']} "
            f"(excluded={manifest['excluded_count']}) | sha256={manifest['manifest_sha256'][:12]}",
            flush=True,
        )
        for item in manifest["items"]:
            print(
                f"  H10 #{item['index']:02d} {item['question_id']} | {item['task']:25s} | "
                f"sess={item['sessions']:2d} user_turns={item['user_turns']:3d}",
                flush=True,
            )
        return 0

    state = HOLDOUT_STATE_DIR
    protection_before = capture_holdout_protection(state)
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before holdout run: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (
        settings.chat.model != "deepseek-flash"
        or settings.consolidation.model != "deepseek-flash"
        or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
        or phase4.JUDGE_REVISION != "3.2"
    ):
        raise ValueError("Settings do not match frozen benchmark configuration")

    p2a_mod.TOTAL_LIMIT = int(args.budget_limit)
    p2a_mod.CONSOLIDATION_LIMIT = int(args.budget_limit)

    sig_input = {
        "release": "v0.5.3-longmemeval-holdout10",
        "manifest_sha256": manifest["manifest_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
        "scenes": True,
        "sig_budget": int(args.sig_budget_limit if args.sig_budget_limit is not None else args.budget_limit),
    }
    signature = hashlib.sha256(json.dumps(sig_input, sort_keys=True).encode("utf-8")).hexdigest()
    all_questions = {q.ref: q for q in load_questions(DATASET_PATH, "longmemeval")}
    target_items = list(manifest["items"])

    state.mkdir(parents=True, exist_ok=True)
    with run_lock(state / "run.lock"):
        stamp = state / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing holdout state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(state, signature, settings, limit=int(args.budget_limit))
        run_tag = (args.run_tag or "").strip()
        base_cases_cp = CaseCheckpoint(state / "cases.jsonl", signature)
        cases_cp = CaseCheckpoint(state / f"cases_{run_tag}.jsonl", signature) if run_tag else base_cases_cp
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()
        findings: list[dict] = []

        for idx, item in enumerate(target_items, 1):
            qid = item["question_id"]
            if qid in cases_cp.cases:
                cached = cases_cp.cases[qid]["record"]
                print(
                    f"[{idx}/{len(target_items)}] {qid} ({cached['task']}) | CACHED | "
                    f"MW={'PASS' if cached['memweave']['judge_correct'] else 'FAIL'} | "
                    f"total={meter.charged:,}/{args.budget_limit:,}",
                    flush=True,
                )
                continue
            if meter.charged + args.min_headroom > args.budget_limit:
                findings.append({
                    "question_id": qid,
                    "error": f"Stopped cleanly before {qid}: remaining budget {args.budget_limit - meter.charged:,} < {args.min_headroom:,}",
                })
                print(f"[STOP-LOSS] Halting before {qid}: charged={meter.charged:,}/{args.budget_limit:,}", flush=True)
                break
            try:
                rec = await _evaluate_one_question(
                    all_questions[qid], idx, len(target_items), state, settings, meter, counter, metrics,
                    budget_limit=int(args.budget_limit),
                    run_naive_rag=not (args.retest_online_only and qid in base_cases_cp.cases),
                    enable_scenes=True,
                )
                if args.retest_online_only and rec.get("naive_rag") is None and qid in base_cases_cp.cases:
                    rec["naive_rag"] = base_cases_cp.cases[qid]["record"].get("naive_rag")
                cases_cp.save({"question_id": qid, "record": rec})
            except (BenchmarkStopped, Exception) as exc:
                findings.append({"question_id": qid, "error": f"{type(exc).__name__}: {exc}"})
                print(f"[ERROR] {qid}: {type(exc).__name__}: {exc}", flush=True)
                if isinstance(exc, BenchmarkStopped):
                    break

        ordered_cases = [
            cases_cp.cases[item["question_id"]]["record"]
            for item in target_items
            if item["question_id"] in cases_cp.cases
        ]
        protection_after = capture_holdout_protection(state)
        bill = meter.snapshot()
        tag_ver = run_tag.replace("_", ".") if run_tag else "v0.5.3"
        out_json = Path(f"eval/{run_tag}_longmemeval_holdout10_results.json") if run_tag else OUT_JSON
        out_md = Path(f"eval/{run_tag}_longmemeval_holdout10_report.md") if run_tag else OUT_MD
        base30_json = Path(f"eval/{run_tag}_longmemeval30_results.json") if run_tag else BASE30_V053_JSON
        combined40_md = Path(f"eval/{run_tag}_longmemeval40_report.md") if run_tag else COMBINED40_MD
        summary, report_md = build_summary_and_report(
            manifest, ordered_cases, bill, protection_after, 3, int(args.budget_limit), findings,
            version_label=f"{tag_ver} (10-Q Unseen Holdout)",
        )
        payload = {
            "release": f"{tag_ver}-longmemeval-holdout10",
            "stage": 3,
            "status": "complete" if len(ordered_cases) == len(target_items) and not findings else "partial",
            "completed": len(ordered_cases),
            "expected": len(target_items),
            "manifest_sha256": manifest["manifest_sha256"],
            "excluded_manifest_sha256": manifest["excluded_manifest_sha256"],
            "judge_revision": phase4.JUDGE_REVISION,
            "summary": summary,
            "bill": bill,
            "protection": protection_after,
            "findings": findings,
            "cases": ordered_cases,
        }
        atomic_json(out_json, payload)
        out_md.write_text(report_md, encoding="utf-8")

        if len(ordered_cases) == len(target_items) and base30_json.is_file():
            base30_payload = json.loads(base30_json.read_text(encoding="utf-8"))
            write_combined_40_report(base30_payload, payload, combined40_md)

        mw = summary["memweave"]
        nr = summary["naive_rag"]
        nr_str = f" | Naive-RAG: {nr['correct']}/{len(ordered_cases)} ({100*nr['accuracy']:.1f}%)" if nr else ""
        print(
            f"\n=== LongMemEval-S 10-Q UNSEEN HOLDOUT SUMMARY ({len(ordered_cases)}/{len(target_items)}) ===\n"
            f"MemWeave {tag_ver}: {mw['correct']}/{len(ordered_cases)} ({100*mw['accuracy']:.1f}%){nr_str}\n"
            f"Mean Chat: {mw['mean_chat_tokens']:.1f} tok | TTFT P95: {mw['ttft_p95_ms']:.1f} ms | Obsolete leaks: {mw['obsolete_leaks']}\n"
            f"DeepSeek: {bill['deepseek_committed_tokens']:,}/{args.budget_limit:,} | Report: {out_md}",
            flush=True,
        )
        return 0 if len(ordered_cases) == len(target_items) and not findings else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-manifest-only", action="store_true")
    parser.add_argument("--budget-limit", type=int, default=2_200_000)
    parser.add_argument("--sig-budget-limit", type=int, default=None)
    parser.add_argument("--min-headroom", type=int, default=40_000)
    parser.add_argument("--run-tag", default="")
    parser.add_argument("--retest-online-only", action="store_true")
    return asyncio.run(run_holdout(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
