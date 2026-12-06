"""MemWeave v4.7 Phase 1: Zero-rebuild Grounded Entity Dossiers + LoCoMo-100 evaluation."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack, closing
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from statistics import mean
from tempfile import TemporaryDirectory

import httpx

from eval import phase4
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import public_settings, safe_error
from eval.v4_4_locomo100_sample import load_cohorts, load_manifest
from eval.v4_4_locomo100_strategies import load_replay
from eval.v4_5_locomo100 import measure
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT, atomic_json, sha256
import eval.v4_6_phase2a_conv26 as p2a_mod
from eval.v4_6_phase2a_conv26 import (
    DisabledCompaction,
    Phase2aMeter,
    Phase2aTransport,
    QueryEmbedding,
    QueryReranker,
    RoutedMetrics,
    phase2a_op,
)
from eval.v4_7_locomo100_report import build_v47_statistics, write_v47_report
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.dossiers import MAX_DOSSIER_TOKENS, dossier_message_tokens
from memweave.llm import OpenAIChat, OpenAIConsolidation
from memweave.schemas import Scope

STATE = BENCHMARKS / "v4_7_phase1_state"
SNAPSHOT = STATE / "protection-snapshot.json"
DOSSIER_AUDIT_FILE = STATE / "dossier_audit.json"
OUTPUT_100 = Path("eval/v4_7_locomo100_results.json")
REPORT_100 = Path("eval/v4_7_locomo100_report.md")

SOURCE_AUTHORITIES = {
    "conv-26": BENCHMARKS / "v4_6_phase2a_iter2_state" / "conv-26_authority",
    "conv-41": BENCHMARKS / "v4_6_conv41_state" / "conv-41_authority",
}
V46_RESULTS = Path("eval/v4_6_locomo100_results.json")
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")
V44_RESULTS = Path("eval/v4_4_locomo100_results.json")

DOSSIER_LIMIT = 40_000
TOTAL_LIMIT = 260_000
PARALLEL_QUESTIONS = 4
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def _protected_hashes() -> dict[str, str]:
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_locomo100*"),
        *evaluation.glob("v4_5_locomo100*"),
        *evaluation.glob("v4_5_1_locomo100*"),
        *evaluation.glob("v4_6_*"),
        *evaluation.glob("locomo100_iter3*"),
        *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(STATE)),
    }
    return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}


def capture_protection() -> dict:
    legacy = json.loads(LEGACY_SNAPSHOT.read_text(encoding="utf-8"))
    legacy_core = {k: v for k, v in legacy.items() if not k.endswith(("-wal", "-shm"))}
    observed = _protected_hashes()
    legacy_matched = sum(observed.get(path) == digest for path, digest in legacy_core.items())
    if not SNAPSHOT.exists():
        if legacy_matched != len(legacy_core):
            raise ValueError(f"Legacy core protection mismatch before v4.7: {legacy_matched}/{len(legacy_core)}")
        STATE.mkdir(parents=True, exist_ok=True)
        with SNAPSHOT.open("x", encoding="utf-8") as stream:
            json.dump(observed, stream, indent=2)
            stream.write("\n")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    changed = sorted(path for path in expected.keys() & observed.keys() if expected[path] != observed[path])
    return {
        "snapshot_path": SNAPSHOT.as_posix(),
        "snapshot_sha256": sha256(SNAPSHOT),
        "legacy_expected": len(legacy_core),
        "legacy_matched": legacy_matched,
        "all_expected": len(expected),
        "all_matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "complete": legacy_matched == len(legacy_core) and not missing and not changed,
    }


def _qdrant_hashes(root: Path) -> dict[str, str]:
    qdir = root / "qdrant"
    return {
        p.relative_to(qdir).as_posix(): sha256(p)
        for p in sorted(qdir.rglob("*"))
        if p.is_file() and not p.name.endswith(".lock")
    }


def _db_counts(db: Path) -> tuple[int, int]:
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        turns = conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        mems = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    return turns, mems


class ForbiddenEmbedding:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("Forbidden embedding call during zero-rebuild Phase A dossier refresh")


async def _run_phase_a_corpus(
    corpus_id: str, settings: Settings, meter: Phase2aMeter, counter: TokenCounter, metrics: RoutedMetrics,
) -> dict:
    src = SOURCE_AUTHORITIES[corpus_id]
    dst = STATE / f"{corpus_id}_authority"
    if not (dst / "benchmark.db").exists():
        await asyncio.to_thread(phase4.copy_cached_corpus, src, dst, "benchmark.db", "qdrant", None)

    turns_before, mems_before = _db_counts(dst / "benchmark.db")
    vec_before = _qdrant_hashes(dst)

    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        cfg = replace(
            public_settings(settings, dst),
            retrieval_limit=8, enable_episode_index=False, enable_query_expansion=False,
            enable_entity_graph=True, enable_temporal_index=True, enable_entity_dossiers=True,
        )
        writer = OpenAIConsolidation(client, settings.consolidation, counter, metrics, retry_transient=False)
        app = create_app(
            cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=ForbiddenEmbedding(), consolidation=writer, compaction=DisabledCompaction(),
            start_worker=False, allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))

        first = app.state.memory.repo.iter_turns()[0]
        scope = Scope(
            tenant_id=first.tenant_id, user_id=first.user_id, project_id=first.project_id,
            task_id=first.task_id, session_id=first.session_id,
        )
        before_tokens = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        with phase2a_op("consolidation", f"dossier:{corpus_id}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == f"dossier:{corpus_id}"),
                default=0,
            )
            refresh = await app.state.consolidation.refresh_entity_dossiers(scope, min_memories=3, max_entities=12)
        after_tokens = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        dossiers = app.state.memory.repo.get_entity_dossiers(scope, None, include_dirty=True)
        active_ids = {m.memory_id for m in app.state.memory.repo.list_memories(scope, "current")}
        inactive_all = app.state.memory.repo.inactive_source_turn_ids(
            scope, [tid for d in dossiers for tid in d.source_turn_ids],
        )

    turns_after, mems_after = _db_counts(dst / "benchmark.db")
    vec_after = _qdrant_hashes(dst)

    token_counts: dict[str, int] = {}
    zh_drift = 0
    total_points = 0
    verified_points = 0
    preview: dict[str, list[str]] = {}
    for d in dossiers:
        tok = dossier_message_tokens(d.entity_name, d.summary_json.profile_points, counter, language="en")
        token_counts[d.entity_key] = tok
        texts = [pt.text for pt in d.summary_json.profile_points]
        preview[d.entity_key] = texts
        if any(_HAN_RE.search(t) for t in texts):
            zh_drift += 1
        for pt in d.summary_json.profile_points:
            total_points += 1
            if (pt.memory_ids and pt.source_turn_ids
                    and set(pt.memory_ids) <= active_ids
                    and not (set(pt.source_turn_ids) & inactive_all)):
                verified_points += 1

    audit = {
        "corpus_id": corpus_id,
        "dossier_count": len(dossiers),
        "entity_keys": [d.entity_key for d in dossiers],
        "skipped_count": len(refresh.skipped),
        "failed_entities": refresh.failed,
        "tokens_by_entity": token_counts,
        "mean_tokens": mean(token_counts.values()) if token_counts else 0.0,
        "max_tokens": max(token_counts.values()) if token_counts else 0,
        "within_180_cap": all(v <= MAX_DOSSIER_TOKENS for v in token_counts.values()),
        "zh_drift_count": zh_drift,
        "zh_drift_rate": zh_drift / len(dossiers) if dossiers else 0.0,
        "total_points": total_points,
        "provenance_verified": verified_points,
        "provenance_pass_rate": verified_points / total_points if total_points else 0.0,
        "inactive_turn_leaks": len(inactive_all),
        "turns_unchanged": turns_before == turns_after,
        "memories_unchanged": mems_before == mems_after,
        "vectors_sha256_match": vec_before == vec_after,
        "offline_tokens": after_tokens - before_tokens,
        "preview": preview,
    }
    print(
        f"[v4.7 Phase A | {corpus_id}] dossiers={audit['dossier_count']} ({audit['entity_keys']}) | "
        f"mean_tok={audit['mean_tokens']:.1f} max={audit['max_tokens']} (<=180:{audit['within_180_cap']}) | "
        f"zh_drift={audit['zh_drift_count']}/{audit['dossier_count']} | "
        f"prov={audit['provenance_verified']}/{audit['total_points']} | "
        f"zero_rebuild=(turns:{audit['turns_unchanged']},mems:{audit['memories_unchanged']},vec:{audit['vectors_sha256_match']}) | "
        f"offline_tok={audit['offline_tokens']:,}",
        flush=True,
    )
    return audit


async def _run_corpus_questions(
    corpus_id: str,
    questions,
    metadata_by_id: dict,
    settings: Settings,
    meter: Phase2aMeter,
    answers_cp: CaseCheckpoint,
    cases_cp: CaseCheckpoint,
    counter: TokenCounter,
    metrics: RoutedMetrics,
    findings: list[dict],
    *,
    op_prefix: str = "",
) -> None:
    authority = STATE / f"{corpus_id}_authority"
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        temp_dir = Path(stack.enter_context(
            TemporaryDirectory(prefix=f"memweave-v47-{corpus_id}-", ignore_cleanup_errors=True)
        )) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, authority, temp_dir, "benchmark.db", "qdrant", None)
        cfg = replace(
            public_settings(settings, temp_dir),
            retrieval_limit=8, enable_episode_index=False, enable_query_expansion=False,
            enable_entity_graph=True, enable_temporal_index=True, enable_entity_dossiers=True,
        )
        disabled = DisabledCompaction()
        app = create_app(
            cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=QueryEmbedding(client, settings.embedding, metrics, retry_transient=False),
            reranker=QueryReranker(client, settings.rerank, metrics, retry_transient=False),
            consolidation=disabled, compaction=disabled, start_worker=False, allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))
        replay = await load_replay(app, questions[0], counter)
        judge = OpenAIConsolidation(client, settings.consolidation, counter, retry_transient=False)
        gate = asyncio.Semaphore(PARALLEL_QUESTIONS)

        async def run_one(q):
            async with gate:
                if meter.stop_reason or q.ref in cases_cp.cases:
                    return
                try:
                    meter.check()
                    target_key = f"{op_prefix}{q.ref}"
                    if meter.unresolved(target=target_key):
                        raise ValueError(f"Unresolved exchange held for {target_key}")
                    if q.ref not in answers_cp.cases:
                        with phase2a_op("answer", target_key, q.text) as active:
                            row = await measure(app, q, replay, active.metrics)
                            row["context_overflow_errors"] = row["hypothesis"].count("当前输入超过上下文预算")
                            dossier_evs = [e for e in row["evidence_trace"] if e.get("stage") == "entity_dossier"]
                            selected_evs = [e for e in dossier_evs if e.get("disposition") == "selected"]
                            row["dossier_entities"] = [e["entity_key"] for e in selected_evs if e.get("entity_key")]
                            row["dossier_tokens"] = sum(e.get("dossier_tokens") or 0 for e in selected_evs)
                            row["dossier_stale_purged"] = sum(
                                1 for e in dossier_evs if e.get("drop_reason") == "stale_dossier_purged"
                            )
                        answers_cp.save({"question_id": q.ref, "prediction": row})
                    pred = answers_cp.cases[q.ref]["prediction"].copy()
                    with phase2a_op("judge", target_key, q.text):
                        correct, j_tok = await phase4.judge_response(judge, q, pred["hypothesis"])
                    cases_cp.save({
                        "question_id": q.ref,
                        "record": {
                            **metadata_by_id[q.ref],
                            **pred,
                            "strategy": "memweave_v47",
                            "judge_correct": correct,
                            "judge_tokens": j_tok,
                        },
                    })
                    d_tag = ",".join(pred.get("dossier_entities", [])) or "-"
                    print(
                        f"[v4.7 {corpus_id}] {q.ref} | ok={correct} | tok={pred['foreground_tokens']} | "
                        f"dos={d_tag} | {len(cases_cp.cases)}/100 | DeepSeek={meter.charged:,}/{p2a_mod.TOTAL_LIMIT:,}",
                        flush=True,
                    )
                except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                    msg = safe_error(exc)
                    findings.append({"target": q.ref, "message": msg})
                    print(f"[v4.7 {corpus_id} ERROR] {q.ref}: {msg}", flush=True)

        await asyncio.gather(*(run_one(q) for q in questions))


def _evaluate_gates(stats: dict, v46_stats: dict, bill: dict, protection: dict) -> dict:
    s100 = stats["summary"]["all_100"]["memweave_v47"]
    s41 = stats["summary"]["conv41_50"]["memweave_v47"]
    v46_41 = v46_stats["summary"]["conv41_50"]["memweave_v46"]
    cats = stats["categories"]
    v46_cats = v46_stats["categories"]

    cat1_gain = cats["1"]["arms"]["memweave_v47"]["correct"] - v46_cats["1"]["arms"]["memweave_v46"]["correct"]
    cat3_gain = cats["3"]["arms"]["memweave_v47"]["correct"] - v46_cats["3"]["arms"]["memweave_v46"]["correct"]
    checks = {
        "all_100_judge_ge_86": s100["judge"]["correct"] >= 86 and s100["evaluated"] == 100,
        "cat1_cat3_net_gain": (cat1_gain + cat3_gain) > 0,
        "cat2_preserved_20_20": cats["2"]["arms"]["memweave_v47"]["correct"] == 20,
        "cat5_preserved_21_21": cats["5"]["arms"]["memweave_v47"]["correct"] == 21,
        "conv41_holdout_net_gain_vs_v46": s41["judge"]["correct"] > v46_41["judge"]["correct"],
        "mean_chat_tokens_le_1800": s100["foreground_tokens"]["mean"] <= 1800.0,
        "ttft_p95_le_3200ms": (s100["ttft_ms"]["p95"] or 99999) <= 3200.0,
        "deepseek_within_260000": bill["deepseek_committed_tokens"] <= TOTAL_LIMIT,
        "zero_unresolved_requests": len(bill["unresolved_requests"]) == 0,
        "protected_sha256_complete": protection["complete"],
    }
    return {"passed": all(checks.values()), "checks": checks}


async def run_v47(args) -> int:
    # Phase2aTransport reserves UTF-8 byte length (~4x actual English tokens) before settling.
    p2a_mod.CONSOLIDATION_LIMIT = max(int(args.dossier_limit), 70_000)
    p2a_mod.TOTAL_LIMIT = int(args.total_limit)

    manifest = load_manifest()
    cohorts = load_cohorts(manifest)
    v46 = json.loads(V46_RESULTS.read_text(encoding="utf-8"))
    v451 = json.loads(V451_RESULTS.read_text(encoding="utf-8"))
    v44 = json.loads(V44_RESULTS.read_text(encoding="utf-8"))

    protection_before = capture_protection()
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before v4.7 start: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or not settings.enable_entity_graph or not settings.enable_temporal_index
            or settings.enable_episode_index or settings.enable_query_expansion
            or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("Settings do not match v4.7 frozen base configuration")

    signature_input = {
        "release": "4.7-phase1-dossiers",
        "manifest_sha256": manifest["manifest_sha256"],
        "protection": protection_before["snapshot_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
        "dossier_limit": int(args.dossier_limit),
        "total_limit": p2a_mod.TOTAL_LIMIT,
    }
    signature = hashlib.sha256(json.dumps(signature_input, sort_keys=True).encode()).hexdigest()

    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing v4.7 state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(STATE, signature, settings, limit=p2a_mod.TOTAL_LIMIT)
        answers_cp = CaseCheckpoint(STATE / "answers.jsonl", signature)
        cases_cp = CaseCheckpoint(STATE / "cases.jsonl", signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()

        # Phase A: Zero-rebuild dossier synthesis + audit on both corpora
        if not DOSSIER_AUDIT_FILE.is_file():
            audits = {}
            for corpus_id in ("conv-26", "conv-41"):
                audits[corpus_id] = await _run_phase_a_corpus(corpus_id, settings, meter, counter, metrics)
            atomic_json(DOSSIER_AUDIT_FILE, audits)
        else:
            audits = json.loads(DOSSIER_AUDIT_FILE.read_text(encoding="utf-8"))
            print(f"[v4.7 Phase A] Reused completed dossier audit (DeepSeek={meter.charged:,})", flush=True)

        if args.phase_a:
            bill = meter.snapshot()
            prot = capture_protection()
            print(json.dumps({
                "phase": "A",
                "audits": {k: {fk: fv for fk, fv in v.items() if fk != "preview"} for k, v in audits.items()},
                "bill": {
                    "settled_tokens": bill["settled_tokens"],
                    "offline_dossier_tokens": bill["routes"]["consolidation"]["reported_tokens"],
                    "unresolved_requests": len(bill["unresolved_requests"]),
                },
                "protection_complete": prot["complete"],
            }, ensure_ascii=False, indent=2), flush=True)
            return int(not prot["complete"])

        # Phase B: Online LoCoMo-100 evaluation (conv-26 first, then conv-41)
        metadata_by_id = {row["question_id"]: row for row in manifest["questions"]}
        findings: list[dict] = []

        if args.refresh_dual_conv26:
            dual_qids = [
                q.ref for q in cohorts["conv-26"]
                if q.ref in cases_cp.cases and len(cases_cp.cases[q.ref]["record"].get("dossier_entities", [])) > 1
            ]
            dual_questions = [q for q in cohorts["conv-26"] if q.ref in dual_qids]
            dual_answers_cp = CaseCheckpoint(STATE / "answers_dual_v2.jsonl", signature)
            dual_cases_cp = CaseCheckpoint(STATE / "cases_dual_v2.jsonl", signature)
            if dual_questions:
                print(f"[v4.7] Re-evaluating {len(dual_questions)} conv-26 dual-dossier questions under query-ranked budget.py: {dual_qids}", flush=True)
                await _run_corpus_questions(
                    "conv-26", dual_questions, metadata_by_id, settings, meter,
                    dual_answers_cp, dual_cases_cp, counter, metrics, findings,
                    op_prefix="dual_v2:",
                )
            for qid, entry in dual_cases_cp.cases.items():
                cases_cp.cases[qid] = entry

        await _run_corpus_questions(
            "conv-26", cohorts["conv-26"], metadata_by_id, settings, meter,
            answers_cp, cases_cp, counter, metrics, findings,
        )
        c26_cases = [cases_cp.cases[q.ref]["record"] for q in cohorts["conv-26"] if q.ref in cases_cp.cases]
        c26_ok = sum(1 for r in c26_cases if r.get("judge_correct"))
        c26_tok = mean(r["foreground_tokens"] for r in c26_cases) if c26_cases else 0.0
        print(
            f"[v4.7 Phase B conv-26 SUMMARY] {c26_ok}/{len(c26_cases)} (v4.6 was 44/50) | "
            f"mean_chat={c26_tok:.1f} | DeepSeek={meter.charged:,}/{p2a_mod.TOTAL_LIMIT:,}",
            flush=True,
        )

        if args.conv26_only:
            return 0

        await _run_corpus_questions(
            "conv-41", cohorts["conv-41"], metadata_by_id, settings, meter,
            answers_cp, cases_cp, counter, metrics, findings,
        )

        all_cases = [
            cases_cp.cases[row["question_id"]]["record"]
            for row in manifest["questions"]
            if row["question_id"] in cases_cp.cases
        ]
        bill = meter.snapshot()
        protection_after = capture_protection()
        stats = build_v47_statistics(manifest, all_cases, v46, v451, v44)
        gates = _evaluate_gates(stats, v46["statistics"], bill, protection_after)

        result_100 = {
            "status": "complete" if len(all_cases) == 100 else "partial",
            "expected": 100,
            "completed": len(all_cases),
            "configuration": {
                "release": "4.7-phase1",
                "model": settings.chat.model,
                "judge_revision": phase4.JUDGE_REVISION,
                "enable_entity_dossiers": True,
                "enable_entity_graph": True,
                "enable_temporal_index": True,
                "enable_episode_index": False,
                "enable_query_expansion": False,
                "max_dossier_tokens": MAX_DOSSIER_TOKENS,
            },
            "dossier_audits": audits,
            "bill": bill,
            "protection": protection_after,
            "gates": gates,
            "cases": all_cases,
            "errors": findings,
            "statistics": stats,
        }
        atomic_json(OUTPUT_100, result_100)
        write_v47_report(result_100, REPORT_100)

        s100 = stats["summary"]["all_100"]["memweave_v47"]
        s86 = stats["summary"]["novel_86"]["memweave_v47"]
        s26 = stats["summary"]["conv26_50"]["memweave_v47"]
        s41 = stats["summary"]["conv41_50"]["memweave_v47"]
        print(
            f"[v4.7 100-Q DONE] All={s100['judge']['correct']}/{s100['evaluated']} | "
            f"Unseen86={s86['judge']['correct']}/{s86['evaluated']} | "
            f"conv-26={s26['judge']['correct']}/{s26['evaluated']} | "
            f"conv-41={s41['judge']['correct']}/{s41['evaluated']} | "
            f"MeanChat={s100['foreground_tokens']['mean']:.1f} | "
            f"TTFT_P95={s100['ttft_ms']['p95']:.1f}ms | "
            f"DeepSeek={bill['deepseek_committed_tokens']:,}/{p2a_mod.TOTAL_LIMIT:,} | "
            f"GatesPassed={gates['passed']}",
            flush=True,
        )
        return int(len(all_cases) != 100 or not protection_after["complete"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--phase-a", action="store_true")
    mode.add_argument("--conv26-only", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--refresh-dual-conv26", action="store_true")
    parser.add_argument("--dossier-limit", type=int, default=DOSSIER_LIMIT)
    parser.add_argument("--total-limit", type=int, default=TOTAL_LIMIT)
    try:
        return asyncio.run(run_v47(parser.parse_args()))
    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"v4.7 stopped: {safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
