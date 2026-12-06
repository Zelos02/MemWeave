"""Run MemWeave v4.6 on held-out conv-41 (isolated rebuild + 50 Qs) and synthesize 100-Q report."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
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
from eval.phase2a_rebuild import RawCopyReport, copy_raw_authority, verify_raw_turn_vectors_unchanged
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import public_settings, safe_error
from eval.v4_4_locomo100_sample import CACHE_PATHS, load_cohorts, load_manifest
from eval.v4_4_locomo100_strategies import load_replay
from eval.v4_5_locomo100 import measure
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT, atomic_json, sha256
from eval.v4_6_locomo100_report import build_100_statistics, write_100_report
from eval.v4_6_phase2a_conv26 import (
    DisabledCompaction,
    Phase2aMeter,
    Phase2aTransport,
    QueryEmbedding,
    QueryReranker,
    RoutedMetrics,
    _dia_turn_maps,
    phase2a_op,
)
import eval.v4_6_phase2a_conv26 as p2a_mod
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding
from memweave.schemas import Scope


STATE = BENCHMARKS / "v4_6_conv41_state"
AUTHORITY = STATE / "conv-41_authority"
SNAPSHOT = STATE / "protection-snapshot.json"
AUDIT_FILE = STATE / "consolidation_audit.json"
CONV41_OUTPUT = Path("eval/v4_6_conv41_results.json")
CONV26_ITER3 = Path("eval/v4_6_phase2a_iter3_conv26_results.json")
OUTPUT_100 = Path("eval/v4_6_locomo100_results.json")
REPORT_100 = Path("eval/v4_6_locomo100_report.md")
V44_RESULTS = Path("eval/v4_4_locomo100_results.json")
V45_ITER3_RESULTS = Path("eval/v4_5_locomo100_iter3_results.json")
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")

CONSOLIDATION_LIMIT = 560_000
TOTAL_LIMIT = 680_000
PARALLEL_QUESTIONS = 4


def _protected_hashes() -> dict[str, str]:
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_locomo100*"),
        *evaluation.glob("v4_5_locomo100*"),
        *evaluation.glob("v4_5_1_locomo100*"),
        *evaluation.glob("v4_6_phase1*"),
        *evaluation.glob("v4_6_phase2a*"),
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
            raise ValueError(f"Legacy core protection mismatch before conv-41: {legacy_matched}/{len(legacy_core)}")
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


def _collect_conv41_audit(
    new_db: Path, old_db: Path, copy_report, vec_check: dict, trace: list[dict],
    first_question, raw_turn_embedding_requests: int, raw_turn_upsert_calls: int,
) -> dict:
    _, dia_to_tid = _dia_turn_maps(new_db, first_question)

    def db_stats(db: Path) -> dict:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            status_counts = dict(conn.execute("SELECT status, COUNT(*) FROM memories GROUP BY status").fetchall())
            jobs = dict(conn.execute("SELECT status, COUNT(*) FROM consolidation_jobs GROUP BY status").fetchall())
            actions = dict(conn.execute("SELECT action, COUNT(*) FROM memory_audit_logs GROUP BY action").fetchall())
            has_ms = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_sources'").fetchone())
            if has_ms:
                multi = conn.execute(
                    "SELECT COUNT(*) FROM (SELECT memory_id FROM memory_sources GROUP BY memory_id HAVING COUNT(DISTINCT source_turn_id) > 1)"
                ).fetchone()[0]
                active_sources = {
                    r[0] for r in conn.execute(
                        """SELECT source_turn_id FROM memories WHERE status='active' AND is_tombstone=0
                           UNION
                           SELECT ms.source_turn_id FROM memory_sources ms
                           JOIN memories m ON m.memory_id = ms.memory_id
                           WHERE m.status='active' AND m.is_tombstone=0"""
                    ).fetchall()
                }
                all_non_tomb = {
                    r[0] for r in conn.execute(
                        """SELECT source_turn_id FROM memories WHERE is_tombstone=0
                           UNION
                           SELECT ms.source_turn_id FROM memory_sources ms
                           JOIN memories m ON m.memory_id = ms.memory_id WHERE m.is_tombstone=0"""
                    ).fetchall()
                }
            else:
                multi = 0
                active_sources = {r[0] for r in conn.execute("SELECT DISTINCT source_turn_id FROM memories WHERE status='active' AND is_tombstone=0").fetchall()}
                all_non_tomb = {r[0] for r in conn.execute("SELECT DISTINCT source_turn_id FROM memories WHERE is_tombstone=0").fetchall()}
            zh_active = sum(
                1 for (content,) in conn.execute("SELECT content FROM memories WHERE status='active' AND is_tombstone=0").fetchall()
                if re.search(r"[\u4e00-\u9fff]", content or "")
            )
            return {
                "status_counts": status_counts, "jobs": jobs, "actions": actions,
                "multi_source_count": multi, "active_source_count": len(active_sources),
                "inactive_guarded_count": len(all_non_tomb - active_sources), "zh_active_count": zh_active,
            }

    new_s, old_s = db_stats(new_db), db_stats(old_db)
    raw_cands = 0
    per_turn_cands = Counter()
    filter_reasons = Counter()
    llm_merge = persisted_merge = merge_to_update = merge_to_noop = 0
    for ev in trace:
        stage = ev.get("stage")
        if stage == "extract_output":
            cands = ev.get("candidates") or []
            raw_cands += len(cands)
            for item in cands:
                if isinstance(item, dict) and item.get("source_turn_id"):
                    per_turn_cands[item["source_turn_id"]] += 1
        elif stage == "extract_filter":
            filter_reasons[ev.get("reason") or "unknown"] += 1
        elif stage == "decide":
            ch = (ev.get("choice") or {}).get("action")
            dc = (ev.get("decision") or {}).get("action")
            if ch == "MERGE":
                llm_merge += 1
                if dc == "UPDATE":
                    merge_to_update += 1
                elif dc == "NOOP":
                    merge_to_noop += 1
        elif stage == "apply_job":
            for r in ev.get("results") or []:
                if r.get("action") == "MERGE":
                    persisted_merge += 1
    if not trace:
        with closing(sqlite3.connect(new_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            audit_rows = conn.execute("SELECT action, reason FROM memory_audit_logs").fetchall()
            for tid, cnt in conn.execute("SELECT source_turn_id, COUNT(*) FROM memories GROUP BY source_turn_id").fetchall():
                per_turn_cands[tid] = cnt
        persisted_merge = sum(1 for a, _ in audit_rows if a == "MERGE")
        merge_to_update = sum(1 for a, r in audit_rows if a == "UPDATE" and r in {"单值或明确更正必须覆盖旧值。", "同一字段存在互斥值。"})
        merge_to_noop = sum(1 for a, r in audit_rows if a == "NOOP" and r == "新旧内容无法在单条记忆上限内完整合并。")
        llm_merge = persisted_merge + merge_to_update + merge_to_noop
        raw_cands = len(audit_rows)

    counts_all = [per_turn_cands.get(tid, 0) for tid in dia_to_tid.values()]
    counts_sorted = sorted(counts_all)
    p95_idx = min(len(counts_sorted) - 1, int(0.95 * (len(counts_sorted) - 1))) if counts_sorted else 0
    return {
        "copy_report": copy_report.__dict__ if hasattr(copy_report, "__dict__") else copy_report,
        "raw_turn_vector_check": vec_check,
        "raw_turn_embedding_requests": raw_turn_embedding_requests,
        "raw_turn_upsert_calls": raw_turn_upsert_calls,
        "jobs": {k: new_s["jobs"].get(k, 0) for k in ("done", "pending", "running", "failed")},
        "memories": {
            "active": new_s["status_counts"].get("active", 0),
            "superseded": new_s["status_counts"].get("superseded", 0),
            "archived": new_s["status_counts"].get("archived", 0),
            "zh_active": new_s["zh_active_count"],
            "old_active": old_s["status_counts"].get("active", 0),
            "old_superseded": old_s["status_counts"].get("superseded", 0),
            "old_zh_active": old_s["zh_active_count"],
        },
        "audit_actions": new_s["actions"],
        "merge_breakdown": {
            "llm_selected_merge": llm_merge,
            "persisted_merge": persisted_merge,
            "downgraded_to_update": merge_to_update,
            "downgraded_to_noop": merge_to_noop,
        },
        "memory_sources_multi_source_count": new_s["multi_source_count"],
        "active_source_turn_count": new_s["active_source_count"],
        "inactive_superseded_turn_count": new_s["inactive_guarded_count"],
        "old_inactive_superseded_turn_count": old_s["inactive_guarded_count"],
        "extraction": {
            "raw_candidates": raw_cands,
            "passed_quote": max(0, raw_cands - filter_reasons.get("quote_supports", 0)),
            "filtered_total": sum(filter_reasons.values()),
            "filter_reasons": dict(filter_reasons),
            "candidates_per_turn_mean": mean(counts_all) if counts_all else 0.0,
            "candidates_per_turn_p95": float(counts_sorted[p95_idx]) if counts_sorted else 0.0,
        },
    }


async def run_conv41_and_100(args) -> int:
    # Configure shared Phase2aMeter/Phase2aTransport caps for conv-41 (663 user turns)
    p2a_mod.CONSOLIDATION_LIMIT = int(args.consolidation_limit)
    p2a_mod.TOTAL_LIMIT = int(args.total_limit)

    manifest = load_manifest()
    cohorts = load_cohorts(manifest)
    conv41_questions = cohorts["conv-41"]
    v44 = json.loads(V44_RESULTS.read_text(encoding="utf-8"))
    v45_iter3 = json.loads(V45_ITER3_RESULTS.read_text(encoding="utf-8")) if V45_ITER3_RESULTS.is_file() else None
    v451 = json.loads(V451_RESULTS.read_text(encoding="utf-8"))
    conv26_res = json.loads(CONV26_ITER3.read_text(encoding="utf-8"))

    protection_before = capture_protection()
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before conv-41 start: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or not settings.enable_entity_graph or not settings.enable_temporal_index
            or settings.enable_episode_index or settings.enable_query_expansion
            or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("Settings do not match v4.6 frozen configuration")

    source_dir = CACHE_PATHS["conv-41"]
    signature_input = {
        "release": "4.6-conv41", "corpus": "conv-41", "manifest_sha256": manifest["manifest_sha256"],
        "protection": protection_before["snapshot_sha256"], "model": settings.chat.model,
        "rerank": settings.rerank.model, "embedding": settings.embedding.model,
        "consolidation_limit": CONSOLIDATION_LIMIT, "total_limit": TOTAL_LIMIT,
    }
    signature = hashlib.sha256(json.dumps(signature_input, sort_keys=True).encode()).hexdigest()

    if args.preflight_only:
        with TemporaryDirectory(prefix="memweave-v46-c41-pre-", ignore_cleanup_errors=True) as tmp:
            tmp_auth = Path(tmp) / "conv-41_authority"
            rep = copy_raw_authority(
                source_dir / "benchmark.db", source_dir / "qdrant" / "turns",
                tmp_auth / "benchmark.db", tmp_auth / "qdrant",
                expected_turn_count=1326, expected_user_count=663, expected_session_count=32,
            )
            print(json.dumps({"preflight": "passed", "copy_report": rep.__dict__, "protection": protection_before},
                             ensure_ascii=False, indent=2))
        return 0

    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing conv-41 state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(STATE, signature, settings, limit=p2a_mod.TOTAL_LIMIT)
        answers_cp = CaseCheckpoint(STATE / "answers.jsonl", signature)
        cases_cp = CaseCheckpoint(STATE / "cases.jsonl", signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()

        # Step 1: Build isolated conv-41 authority + consolidate 663 turns
        if not AUDIT_FILE.is_file():
            copy_meta_file = STATE / "raw_copy_report.json"
            if not (AUTHORITY / "benchmark.db").exists():
                copy_report = copy_raw_authority(
                    source_dir / "benchmark.db", source_dir / "qdrant" / "turns",
                    AUTHORITY / "benchmark.db", AUTHORITY / "qdrant",
                    expected_turn_count=1326, expected_user_count=663, expected_session_count=32,
                )
                atomic_json(copy_meta_file, copy_report.__dict__)
            else:
                copy_report = RawCopyReport(**json.loads(copy_meta_file.read_text(encoding="utf-8")))

            trace: list[dict] = []
            raw_turn_embedding_requests = 0
            raw_turn_upsert_calls = 0

            async with AsyncExitStack() as stack:
                client = await stack.enter_async_context(httpx.AsyncClient(
                    transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
                ))
                cfg = replace(
                    public_settings(settings, AUTHORITY),
                    retrieval_limit=8, batch_max_turns=16,
                    enable_episode_index=False, enable_query_expansion=False,
                    enable_entity_graph=True, enable_temporal_index=True,
                )
                writer = OpenAIConsolidation(
                    client, settings.consolidation, counter, metrics, retry_transient=False, batch_output_tokens=4096,
                )
                embedder = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
                app = create_app(
                    cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
                    embedding=embedder, consolidation=writer, compaction=DisabledCompaction(),
                    start_worker=False, allow_explicit_writes=False,
                )
                await stack.enter_async_context(app.router.lifespan_context(app))

                orig_index_turns = app.state.memory.index_turns

                def guarded_upsert_turns(entries):
                    nonlocal raw_turn_upsert_calls
                    raw_turn_upsert_calls += 1
                    raise RuntimeError("Forbidden raw-turn vector upsert during conv-41 consolidation")

                async def guarded_index_turns(scope, turns, *, concurrency=1):
                    nonlocal raw_turn_embedding_requests
                    before = meter.snapshot()["routes"]["memory_embedding"]["requests"]
                    res = await orig_index_turns(scope, turns, concurrency=concurrency)
                    after = meter.snapshot()["routes"]["memory_embedding"]["requests"]
                    raw_turn_embedding_requests += max(0, after - before)
                    if after != before:
                        raise RuntimeError("Forbidden raw-turn embedding request during conv-41 consolidation")
                    return res

                app.state.memory.vectors.upsert_turns = guarded_upsert_turns
                app.state.memory.index_turns = guarded_index_turns

                with closing(sqlite3.connect(AUTHORITY / "benchmark.db")) as _rconn:
                    _rconn.execute("UPDATE consolidation_jobs SET status='pending' WHERE status='running' AND prompt_tokens=0")
                    _rconn.commit()

                with phase2a_op("consolidation", "conv-41") as active:
                    active.sequence = max(
                        (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                         if s["phase"] == "consolidation" and s["target"] == "conv-41"),
                        default=0,
                    )
                    snapshot = await app.state.consolidation.drain(compact=False, trace=trace)
                    print(f"[v4.6 conv-41 Step 1] drain finished: done={snapshot['done']}, pending={snapshot['pending']}, "
                          f"failed={snapshot['failed']}, DeepSeek={meter.charged:,}/{p2a_mod.CONSOLIDATION_LIMIT:,}", flush=True)
                    if snapshot["pending"] or snapshot["running"] or snapshot["failed"] or snapshot["done"] != 663:
                        raise RuntimeError(f"conv-41 consolidation incomplete: {snapshot}")
                    first = app.state.memory.repo.iter_turns()[0]
                    corpus_scope = Scope(
                        tenant_id=first.tenant_id, user_id=first.user_id, project_id=first.project_id,
                        task_id=first.task_id, session_id=first.session_id,
                    )
                    graph_bf = await app.state.memory.backfill_entity_graph(corpus_scope)
                    temp_bf = await app.state.memory.backfill_temporal_index(corpus_scope)
                    print(f"[v4.6 conv-41 Step 1] backfills: graph={graph_bf}, temporal={temp_bf}", flush=True)

            vec_check = verify_raw_turn_vectors_unchanged(
                AUTHORITY / "qdrant" / "turns", copy_report.copied_vector_files_sha256, copy_report.copied_vector_point_count,
            )
            audit = _collect_conv41_audit(
                AUTHORITY / "benchmark.db", source_dir / "benchmark.db",
                copy_report, vec_check, trace, conv41_questions[0],
                raw_turn_embedding_requests, raw_turn_upsert_calls,
            )
            atomic_json(AUDIT_FILE, audit)
            print(f"[v4.6 conv-41 Step 1 AUDIT] active={audit['memories']['active']} (old {audit['memories']['old_active']}), "
                  f"zh_active={audit['memories']['zh_active']} (old {audit['memories']['old_zh_active']}), "
                  f"superseded={audit['memories']['superseded']} (old {audit['memories']['old_superseded']}), "
                  f"merge={audit['merge_breakdown']}, guarded={audit['inactive_superseded_turn_count']} (old {audit['old_inactive_superseded_turn_count']})",
                  flush=True)
        else:
            audit = json.loads(AUDIT_FILE.read_text(encoding="utf-8"))
            print(f"[v4.6 conv-41 Step 1] Reused completed consolidation audit (DeepSeek={meter.charged:,})", flush=True)

        if args.consolidate_only:
            return 0

        # Step 2: Run all 50 conv-41 frozen questions
        metadata_by_id = {row["question_id"]: row for row in manifest["questions"] if row["corpus_id"] == "conv-41"}
        findings: list[dict] = []

        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
            ))
            temp_dir = Path(stack.enter_context(TemporaryDirectory(prefix="memweave-v46-conv41-", ignore_cleanup_errors=True))) / "authority"
            await asyncio.to_thread(phase4.copy_cached_corpus, AUTHORITY, temp_dir, "benchmark.db", "qdrant", None)
            cfg = replace(
                public_settings(settings, temp_dir),
                retrieval_limit=8, enable_episode_index=False, enable_query_expansion=False,
                enable_entity_graph=True, enable_temporal_index=True,
            )
            disabled = DisabledCompaction()
            app = create_app(
                cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
                embedding=QueryEmbedding(client, settings.embedding, metrics, retry_transient=False),
                reranker=QueryReranker(client, settings.rerank, metrics, retry_transient=False),
                consolidation=disabled, compaction=disabled, start_worker=False, allow_explicit_writes=False,
            )
            await stack.enter_async_context(app.router.lifespan_context(app))
            replay = await load_replay(app, conv41_questions[0], counter)
            graph_bf = await app.state.memory.backfill_entity_graph(replay.scope)
            temporal_bf = await app.state.memory.backfill_temporal_index(replay.scope)
            if not graph_bf["edges"]:
                raise RuntimeError("Copied conv-41 corpus lacks entity graph edges")
            judge = OpenAIConsolidation(client, settings.consolidation, counter, retry_transient=False)
            gate = asyncio.Semaphore(PARALLEL_QUESTIONS)

            async def run_one(q):
                async with gate:
                    if meter.stop_reason or q.ref in cases_cp.cases:
                        return
                    try:
                        meter.check()
                        if meter.unresolved(target=q.ref):
                            raise ValueError(f"Unresolved exchange held for {q.ref}")
                        if q.ref not in answers_cp.cases:
                            with phase2a_op("answer", q.ref, q.text) as active:
                                row = await measure(app, q, replay, active.metrics)
                                row["context_overflow_errors"] = row["hypothesis"].count("当前输入超过上下文预算")
                            answers_cp.save({"question_id": q.ref, "prediction": row})
                        pred = answers_cp.cases[q.ref]["prediction"].copy()
                        with phase2a_op("judge", q.ref, q.text):
                            correct, j_tok = await phase4.judge_response(judge, q, pred["hypothesis"])
                        cases_cp.save({
                            "question_id": q.ref,
                            "record": {**metadata_by_id[q.ref], **pred, "strategy": "memweave_v46",
                                       "judge_correct": correct, "judge_tokens": j_tok},
                        })
                        print(f"[v4.6 conv-41 Step 2] {q.ref} | ok={correct} | tok={pred['foreground_tokens']} | "
                              f"{len(cases_cp.cases)}/50 | DeepSeek={meter.charged:,}/{p2a_mod.TOTAL_LIMIT:,}", flush=True)
                    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                        msg = safe_error(exc)
                        findings.append({"target": q.ref, "message": msg})
                        print(f"[v4.6 conv-41 Step 2 ERROR] {q.ref}: {msg}", flush=True)

            await asyncio.gather(*(run_one(q) for q in conv41_questions))

        ordered_41 = [q.ref for q in conv41_questions]
        conv41_cases = [cases_cp.cases[qid]["record"] for qid in ordered_41 if qid in cases_cp.cases]
        bill_41 = meter.snapshot()
        protection_after = capture_protection()

        atomic_json(CONV41_OUTPUT, {
            "status": "complete" if len(conv41_cases) == 50 else "partial",
            "expected": 50, "completed": len(conv41_cases), "signature": signature,
            "consolidation_audit": audit, "cases": conv41_cases, "errors": findings,
            "bill": bill_41, "protection": protection_after,
        })

        # Synthesize unified 100-question MemWeave v4.6 results (conv-26 iter3 + conv-41)
        conv26_cases = [{**row, "strategy": "memweave_v46"} for row in conv26_res["cases"]]
        by_qid = {row["question_id"]: row for row in [*conv26_cases, *conv41_cases]}
        all_cases = [by_qid[row["question_id"]] for row in manifest["questions"] if row["question_id"] in by_qid]
        stats_100 = build_100_statistics(manifest, all_cases, v44, v45_iter3, v451)
        result_100 = {
            "status": "complete" if len(all_cases) == 100 else "partial",
            "expected": 100, "completed": len(all_cases),
            "configuration": {
                "release": "4.6", "model": settings.chat.model, "judge_revision": phase4.JUDGE_REVISION,
                "enable_episode_index": False, "enable_query_expansion": False,
                "enable_entity_graph": True, "enable_temporal_index": True,
                "conv26_source": CONV26_ITER3.as_posix(), "conv41_source": CONV41_OUTPUT.as_posix(),
            },
            "consolidation_audits": {"conv-26": conv26_res["consolidation_audit"], "conv-41": audit},
            "bills": {"conv-26 (iter3 online reuse)": conv26_res["bill"], "conv-41 (rebuild + online)": bill_41},
            "protection": protection_after,
            "cases": all_cases,
            "errors": findings,
            "statistics": stats_100,
        }
        atomic_json(OUTPUT_100, result_100)
        write_100_report(result_100, REPORT_100)
        s100 = stats_100["summary"]["all_100"]["memweave_v46"]
        s86 = stats_100["summary"]["novel_86"]["memweave_v46"]
        s41 = stats_100["summary"]["conv41_50"]["memweave_v46"]
        print(f"[v4.6 100-Q DONE] All={s100['judge']['correct']}/{s100['evaluated']} | "
              f"Unseen86={s86['judge']['correct']}/{s86['evaluated']} | "
              f"conv-41={s41['judge']['correct']}/{s41['evaluated']} | "
              f"MeanChat100={s100['foreground_tokens']['mean']:.1f} | "
              f"conv41_DeepSeek={bill_41['deepseek_committed_tokens']:,}/{p2a_mod.TOTAL_LIMIT:,}", flush=True)
        return int(len(all_cases) != 100 or not protection_after["complete"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight-only", action="store_true")
    mode.add_argument("--consolidate-only", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--consolidation-limit", type=int, default=CONSOLIDATION_LIMIT)
    parser.add_argument("--total-limit", type=int, default=TOTAL_LIMIT)
    try:
        return asyncio.run(run_conv41_and_100(parser.parse_args()))
    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"v4.6 conv-41 stopped: {safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
