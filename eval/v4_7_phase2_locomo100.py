"""MemWeave v4.7 Phase 2: Two-stage zero-raw-reembed rebuild + Entity Dossiers + Forward +2 + Weak-Rerank QE."""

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
from eval.phase2a_rebuild import RawCopyReport, copy_raw_authority, verify_raw_turn_vectors_unchanged
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import public_settings, safe_error
from eval.v4_4_locomo100_sample import CACHE_PATHS, load_cohorts, load_manifest
from eval.v4_4_locomo100_strategies import load_replay
from eval.v4_5_locomo100 import measure
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT, atomic_json, sha256
from eval.v4_6_locomo100 import _collect_conv41_audit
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
from eval.v4_7_locomo100 import ForbiddenEmbedding, _db_counts, _qdrant_hashes
from eval.v4_7_locomo100_report import build_v47_statistics, write_v47_report
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.dossiers import MAX_DOSSIER_TOKENS, dossier_message_tokens
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding
from memweave.schemas import Scope

STATE = BENCHMARKS / "v4_7_phase2b_state"
SNAPSHOT = STATE / "protection-snapshot.json"
STAGE1_OUTPUT = Path("eval/v4_7_phase2b_conv26_results.json")
OUTPUT_100 = Path("eval/v4_7_phase2b_locomo100_results.json")
REPORT_100 = Path("eval/v4_7_phase2b_locomo100_report.md")

V473_RESULTS = Path("eval/v4_7_3_locomo100_results.json")
V46_RESULTS = Path("eval/v4_6_locomo100_results.json")
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")
V44_RESULTS = Path("eval/v4_4_locomo100_results.json")

CORPUS_SPECS = {
    "conv-26": {"expected_turn_count": 838, "expected_user_count": 419, "expected_session_count": 19},
    "conv-41": {"expected_turn_count": 1326, "expected_user_count": 663, "expected_session_count": 32},
}
STAGE1_LIMIT = 450_000
TOTAL_LIMIT = 1_050_000
_SIGNATURE_LIMIT = 1_050_000
WEAK_RERANK_THRESHOLD = 0.65
PARALLEL_QUESTIONS = 4
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def _protected_hashes() -> dict[str, str]:
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_locomo100*"),
        *evaluation.glob("v4_5_locomo100*"),
        *evaluation.glob("v4_5_1_locomo100*"),
        *evaluation.glob("v4_6_*"),
        *evaluation.glob("v4_7_locomo100*"),
        *evaluation.glob("v4_7_1_*"),
        *evaluation.glob("v4_7_2_*"),
        *evaluation.glob("v4_7_3_*"),
        *evaluation.glob("v4_7_phase2_conv26*"),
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
            raise ValueError(f"Legacy core protection mismatch before v4.7 Phase 2: {legacy_matched}/{len(legacy_core)}")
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


async def _rebuild_corpus(
    corpus_id: str,
    first_question,
    settings: Settings,
    meter: Phase2aMeter,
    counter: TokenCounter,
    metrics: RoutedMetrics,
    *,
    consolidation_cap: int,
) -> dict:
    audit_file = STATE / f"{corpus_id}_consolidation_audit.json"
    if audit_file.is_file():
        return json.loads(audit_file.read_text(encoding="utf-8"))

    p2a_mod.CONSOLIDATION_LIMIT = consolidation_cap
    spec = CORPUS_SPECS[corpus_id]
    source_dir = CACHE_PATHS[corpus_id]
    authority = STATE / f"{corpus_id}_authority"
    copy_meta_file = STATE / f"{corpus_id}_raw_copy_report.json"

    if not (authority / "benchmark.db").exists():
        copy_report = copy_raw_authority(
            source_dir / "benchmark.db",
            source_dir / "qdrant" / "turns",
            authority / "benchmark.db",
            authority / "qdrant",
            **spec,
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
            public_settings(settings, authority),
            retrieval_limit=8,
            batch_max_turns=16,
            enable_episode_index=False,
            enable_query_expansion=False,
            enable_weak_rerank_qe=False,
            enable_entity_graph=True,
            enable_temporal_index=True,
            enable_entity_dossiers=False,  # refresh dossiers cleanly in dedicated step after backfills
        )
        writer = OpenAIConsolidation(
            client, settings.consolidation, counter, metrics, retry_transient=False, batch_output_tokens=4096,
        )
        embedder = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
        app = create_app(
            cfg,
            llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=embedder,
            consolidation=writer,
            compaction=DisabledCompaction(),
            start_worker=False,
            allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))

        orig_index_turns = app.state.memory.index_turns

        def guarded_upsert_turns(entries):
            nonlocal raw_turn_upsert_calls
            raw_turn_upsert_calls += 1
            raise RuntimeError(f"Forbidden raw-turn vector upsert during {corpus_id} consolidation")

        async def guarded_index_turns(scope, turns, *, concurrency=1):
            nonlocal raw_turn_embedding_requests
            before = meter.snapshot()["routes"]["memory_embedding"]["requests"]
            res = await orig_index_turns(scope, turns, concurrency=concurrency)
            after = meter.snapshot()["routes"]["memory_embedding"]["requests"]
            raw_turn_embedding_requests += max(0, after - before)
            if after != before:
                raise RuntimeError(f"Forbidden raw-turn embedding request during {corpus_id} consolidation")
            return res

        app.state.memory.vectors.upsert_turns = guarded_upsert_turns
        app.state.memory.index_turns = guarded_index_turns

        with closing(sqlite3.connect(authority / "benchmark.db")) as _rconn:
            _rconn.execute("UPDATE consolidation_jobs SET status='pending' WHERE status='running'")
            _rconn.commit()

        with phase2a_op("consolidation", corpus_id) as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == corpus_id),
                default=0,
            )
            snapshot = await app.state.consolidation.drain(compact=False, trace=trace)
            print(
                f"[Phase2 {corpus_id} Rebuild] drain done={snapshot['done']}, pending={snapshot['pending']}, "
                f"failed={snapshot['failed']}, DeepSeek={meter.charged:,}/{consolidation_cap:,}",
                flush=True,
            )
            if snapshot["pending"] or snapshot["running"] or snapshot["failed"] or snapshot["done"] != spec["expected_user_count"]:
                raise RuntimeError(f"{corpus_id} consolidation incomplete: {snapshot}")
            first = app.state.memory.repo.iter_turns()[0]
            corpus_scope = Scope(
                tenant_id=first.tenant_id, user_id=first.user_id, project_id=first.project_id,
                task_id=first.task_id, session_id=first.session_id,
            )
            graph_bf = await app.state.memory.backfill_entity_graph(corpus_scope)
            temp_bf = await app.state.memory.backfill_temporal_index(corpus_scope)
            print(f"[Phase2 {corpus_id} Rebuild] backfills: graph={graph_bf}, temporal={temp_bf}", flush=True)

    vec_check = verify_raw_turn_vectors_unchanged(
        authority / "qdrant" / "turns",
        copy_report.copied_vector_files_sha256,
        copy_report.copied_vector_point_count,
    )
    audit = _collect_conv41_audit(
        authority / "benchmark.db",
        source_dir / "benchmark.db",
        copy_report,
        vec_check,
        trace,
        first_question,
        raw_turn_embedding_requests,
        raw_turn_upsert_calls,
    )
    # Track fact ADD disambiguations (slot_key ending with __<8 hex>)
    with closing(sqlite3.connect((authority / "benchmark.db").resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        disamb = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE memory_type='fact' AND slot_key LIKE '%\\_________' ESCAPE '\\'"
        ).fetchone()[0]
        disamb_rows = [
            (r[0], r[1][:90]) for r in conn.execute(
                "SELECT slot_key, content FROM memories WHERE memory_type='fact' AND slot_key GLOB '*__[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'"
            ).fetchall()
        ]
    audit["disambiguated_fact_slots"] = len(disamb_rows)
    audit["disambiguated_fact_samples"] = disamb_rows[:20]
    atomic_json(audit_file, audit)
    print(
        f"[Phase2 {corpus_id} AUDIT] active={audit['memories']['active']} (old {audit['memories']['old_active']}), "
        f"superseded={audit['memories']['superseded']} (old {audit['memories']['old_superseded']}), "
        f"inactive_turns={audit['inactive_superseded_turn_count']} (old {audit['old_inactive_superseded_turn_count']}), "
        f"disamb_facts={audit['disambiguated_fact_slots']}, "
        f"zero_reembed=(emb={raw_turn_embedding_requests}, upsert={raw_turn_upsert_calls}, sha={vec_check['sha256_match']})",
        flush=True,
    )
    return audit


async def _refresh_dossiers(
    corpus_id: str, settings: Settings, meter: Phase2aMeter, counter: TokenCounter, metrics: RoutedMetrics,
    *, dossier_cap: int,
) -> dict:
    dossier_file = STATE / f"{corpus_id}_dossier_audit.json"
    if dossier_file.is_file():
        return json.loads(dossier_file.read_text(encoding="utf-8"))

    p2a_mod.CONSOLIDATION_LIMIT = dossier_cap
    dst = STATE / f"{corpus_id}_authority"
    turns_before, mems_before = _db_counts(dst / "benchmark.db")
    vec_before = _qdrant_hashes(dst)

    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        cfg = replace(
            public_settings(settings, dst),
            retrieval_limit=8, enable_episode_index=False, enable_query_expansion=False,
            enable_weak_rerank_qe=False, enable_entity_graph=True, enable_temporal_index=True,
            enable_entity_dossiers=True,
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
    zh_drift = total_points = verified_points = 0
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
        "within_cap": all(v <= MAX_DOSSIER_TOKENS for v in token_counts.values()),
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
    atomic_json(dossier_file, audit)
    print(
        f"[Phase2 {corpus_id} Dossiers] count={audit['dossier_count']} ({audit['entity_keys']}) | "
        f"mean_tok={audit['mean_tokens']:.1f} max={audit['max_tokens']} | "
        f"prov={audit['provenance_verified']}/{audit['total_points']} | offline_tok={audit['offline_tokens']:,}",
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
    stage_budget_cap: int,
) -> None:
    authority = STATE / f"{corpus_id}_authority"
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        temp_dir = Path(stack.enter_context(
            TemporaryDirectory(prefix=f"memweave-v47p2-{corpus_id}-", ignore_cleanup_errors=True)
        )) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, authority, temp_dir, "benchmark.db", "qdrant", None)
        cfg = replace(
            public_settings(settings, temp_dir),
            retrieval_limit=8,
            enable_episode_index=False,
            enable_query_expansion=False,
            enable_weak_rerank_qe=True,
            weak_rerank_qe_threshold=WEAK_RERANK_THRESHOLD,
            enable_entity_graph=True,
            enable_temporal_index=True,
            enable_entity_dossiers=True,
        )
        disabled = DisabledCompaction()
        qe_model = OpenAIConsolidation(client, settings.consolidation, counter, metrics, retry_transient=False)
        app = create_app(
            cfg,
            llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=QueryEmbedding(client, settings.embedding, metrics, retry_transient=False),
            reranker=QueryReranker(client, settings.rerank, metrics, retry_transient=False),
            consolidation=disabled,
            compaction=disabled,
            query_expansion_model=qe_model,
            start_worker=False,
            allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))
        replay = await load_replay(app, questions[0], counter)
        judge = OpenAIConsolidation(client, settings.consolidation, counter, retry_transient=False)
        gate = asyncio.Semaphore(PARALLEL_QUESTIONS)

        async def run_one(q):
            async with gate:
                if meter.stop_reason or q.ref in cases_cp.cases:
                    return
                if meter.charged >= stage_budget_cap:
                    meter.stop_reason = f"Stage budget cap {stage_budget_cap:,} reached"
                    return
                try:
                    meter.check()
                    target_key = q.ref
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
                            row["followup_plus2_selected"] = sum(
                                1 for e in row["evidence_trace"]
                                if e.get("stage") == "followup_assembly" and e.get("disposition") == "selected"
                            )
                            row["weak_rerank_qe_triggered"] = any(
                                e.get("stage") == "expansion_channel" for e in row["evidence_trace"]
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
                    extras = []
                    if pred.get("followup_plus2_selected"):
                        extras.append("+2")
                    if pred.get("weak_rerank_qe_triggered"):
                        extras.append("QE")
                    ex_tag = f" [{','.join(extras)}]" if extras else ""
                    print(
                        f"[Phase2 {corpus_id}] {q.ref} | ok={correct} | tok={pred['foreground_tokens']} | "
                        f"dos={d_tag}{ex_tag} | {len(cases_cp.cases)}/100 | DeepSeek={meter.charged:,}/{stage_budget_cap:,}",
                        flush=True,
                    )
                except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                    msg = safe_error(exc)
                    findings.append({"target": q.ref, "message": msg})
                    print(f"[Phase2 {corpus_id} ERROR] {q.ref}: {msg}", flush=True)

        await asyncio.gather(*(run_one(q) for q in questions))


def _evaluate_phase2_gates(stats: dict, bill: dict, protection: dict, rebuild_audits: dict) -> dict:
    s100 = stats["summary"]["all_100"]["memweave_v47"]
    s41 = stats["summary"]["conv41_50"]["memweave_v47"]
    cats = stats["categories"]
    zero_reembed = all(
        a["raw_turn_embedding_requests"] == 0
        and a["raw_turn_upsert_calls"] == 0
        and a["raw_turn_vector_check"]["sha256_match"]
        for a in rebuild_audits.values()
    )
    checks = {
        "all_100_judge_ge_90": s100["judge"]["correct"] >= 90 and s100["evaluated"] == 100,
        "conv41_holdout_ge_43": s41["judge"]["correct"] >= 43 and s41["evaluated"] == 50,
        "cat2_preserved_20_20": cats["2"]["arms"]["memweave_v47"]["correct"] == 20,
        "cat5_preserved_21_21": cats["5"]["arms"]["memweave_v47"]["correct"] == 21,
        "mean_chat_tokens_le_1800": s100["foreground_tokens"]["mean"] <= 1800.0,
        "ttft_p95_le_3200ms": (s100["ttft_ms"]["p95"] or 99999) <= 3200.0,
        "deepseek_within_budget": bill["deepseek_committed_tokens"] <= p2a_mod.TOTAL_LIMIT,
        "zero_raw_turn_reembed": zero_reembed,
        "zero_unresolved_requests": len(bill["unresolved_requests"]) == 0,
        "protected_sha256_complete": protection["complete"],
    }
    return {
        "checks": checks,
        "passed": sum(bool(v) for v in checks.values()),
        "total": len(checks),
        "all_passed": all(checks.values()),
    }


async def run_phase2(args) -> int:
    p2a_mod.TOTAL_LIMIT = int(args.total_limit)
    manifest = load_manifest()
    cohorts = load_cohorts(manifest)
    v44 = json.loads(V44_RESULTS.read_text(encoding="utf-8"))
    v451 = json.loads(V451_RESULTS.read_text(encoding="utf-8"))
    v46 = json.loads(V46_RESULTS.read_text(encoding="utf-8"))
    v473 = json.loads(V473_RESULTS.read_text(encoding="utf-8"))
    metadata_by_id = {c["question_id"]: c for c in v46["cases"]}

    protection_before = capture_protection()
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before Phase 2: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("Settings do not match frozen benchmark configuration")

    sig_input = {
        "release": "4.7-phase2b",
        "manifest_sha256": manifest["manifest_sha256"],
        "protection": protection_before["snapshot_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
        "weak_rerank_threshold": WEAK_RERANK_THRESHOLD,
        "total_limit": _SIGNATURE_LIMIT,
    }
    signature = hashlib.sha256(json.dumps(sig_input, sort_keys=True).encode()).hexdigest()

    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing v4.7 Phase 2 state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(STATE, signature, settings, limit=p2a_mod.TOTAL_LIMIT)
        answers_cp = CaseCheckpoint(STATE / "answers.jsonl", signature)
        cases_cp = CaseCheckpoint(STATE / "cases.jsonl", signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()
        findings: list[dict] = []

        if args.stage in (1, 0):
            c26_rebuild = await _rebuild_corpus(
                "conv-26", cohorts["conv-26"][0], settings, meter, counter, metrics,
                consolidation_cap=min(args.stage1_limit, meter.charged + 340_000),
            )
            c26_dossiers = await _refresh_dossiers(
                "conv-26", settings, meter, counter, metrics,
                dossier_cap=min(args.stage1_limit, meter.charged + 80_000),
            )
            await _run_corpus_questions(
                "conv-26", cohorts["conv-26"], metadata_by_id, settings, meter,
                answers_cp, cases_cp, counter, metrics, findings,
                stage_budget_cap=args.stage1_limit,
            )
            c26_cases = [cases_cp.cases[q.ref]["record"] for q in cohorts["conv-26"] if q.ref in cases_cp.cases]
            c26_ok = sum(1 for c in c26_cases if c["judge_correct"])
            c26_mean_tok = mean(c["foreground_tokens"] for c in c26_cases) if c26_cases else 0.0
            c26_qe = sum(1 for c in c26_cases if c.get("weak_rerank_qe_triggered"))
            c26_p2 = sum(1 for c in c26_cases if c.get("followup_plus2_selected"))
            v473_c26 = {c["question_id"]: c for c in v473["cases"] if c["corpus_id"] == "conv-26"}
            wins = [c["question_id"] for c in c26_cases if c["judge_correct"] and not v473_c26[c["question_id"]]["judge_correct"]]
            losses = [c["question_id"] for c in c26_cases if not c["judge_correct"] and v473_c26[c["question_id"]]["judge_correct"]]
            wrong = [c["question_id"] for c in c26_cases if not c["judge_correct"]]
            stage1_summary = {
                "stage": 1,
                "corpus": "conv-26",
                "evaluated": len(c26_cases),
                "correct": c26_ok,
                "v473_correct": sum(1 for c in v473_c26.values() if c["judge_correct"]),
                "wins_vs_v473": wins,
                "losses_vs_v473": losses,
                "remaining_wrong": wrong,
                "mean_chat_tokens": round(c26_mean_tok, 1),
                "qe_triggered": c26_qe,
                "followup_plus2_selected": c26_p2,
                "stage1_gate_ge_47": len(c26_cases) == 50 and c26_ok >= 47,
                "rebuild_audit": c26_rebuild,
                "dossier_audit": c26_dossiers,
                "bill": meter.snapshot(),
                "protection": capture_protection(),
                "findings": findings,
                "cases": c26_cases,
            }
            atomic_json(STAGE1_OUTPUT, stage1_summary)
            print(
                f"\n=== STAGE 1 (conv-26) SUMMARY ===\n"
                f"Judge: {c26_ok}/{len(c26_cases)} (v4.7.3: {stage1_summary['v473_correct']}/50) | "
                f"Gate >=47/50: {'PASS' if stage1_summary['stage1_gate_ge_47'] else 'FAIL'}\n"
                f"Wins vs v4.7.3: {wins} | Losses vs v4.7.3: {losses}\n"
                f"Remaining wrong ({len(wrong)}): {wrong}\n"
                f"Mean Chat: {c26_mean_tok:.1f} tok | QE triggered: {c26_qe} | +2 followup: {c26_p2} | "
                f"DeepSeek charged: {meter.charged:,}/{args.stage1_limit:,}",
                flush=True,
            )
            if args.stage == 1:
                return 0 if stage1_summary["stage1_gate_ge_47"] else 2

        if args.stage in (2, 0):
            c26_rebuild_file = STATE / "conv-26_consolidation_audit.json"
            c26_dossier_file = STATE / "conv-26_dossier_audit.json"
            if not c26_rebuild_file.is_file() or not c26_dossier_file.is_file():
                raise RuntimeError("Run --stage 1 (conv-26) before --stage 2 (conv-41)")
            c26_rebuild = json.loads(c26_rebuild_file.read_text(encoding="utf-8"))
            c26_dossiers = json.loads(c26_dossier_file.read_text(encoding="utf-8"))

            c41_rebuild = await _rebuild_corpus(
                "conv-41", cohorts["conv-41"][0], settings, meter, counter, metrics,
                consolidation_cap=min(args.total_limit, meter.charged + 580_000),
            )
            c41_dossiers = await _refresh_dossiers(
                "conv-41", settings, meter, counter, metrics,
                dossier_cap=min(args.total_limit, meter.charged + 80_000),
            )
            await _run_corpus_questions(
                "conv-41", cohorts["conv-41"], metadata_by_id, settings, meter,
                answers_cp, cases_cp, counter, metrics, findings,
                stage_budget_cap=args.total_limit,
            )

            all_q = [*cohorts["conv-26"], *cohorts["conv-41"]]
            ordered_cases = [cases_cp.cases[q.ref]["record"] for q in all_q if q.ref in cases_cp.cases]
            protection_after = capture_protection()
            bill = meter.snapshot()
            rebuild_audits = {"conv-26": c26_rebuild, "conv-41": c41_rebuild}
            dossier_audits = {"conv-26": c26_dossiers, "conv-41": c41_dossiers}
            stats = build_v47_statistics(ordered_cases, v46, v451, v44)
            gates = _evaluate_phase2_gates(stats, bill, protection_after, rebuild_audits)

            payload = {
                "release": "4.7-phase2b",
                "status": "complete" if len(ordered_cases) == 100 and not findings else "partial",
                "completed": len(ordered_cases),
                "expected": 100,
                "manifest_sha256": manifest["manifest_sha256"],
                "judge_revision": phase4.JUDGE_REVISION,
                "rebuild_audits": rebuild_audits,
                "dossier_audits": dossier_audits,
                "bill": bill,
                "protection": protection_after,
                "statistics": stats,
                "gates": gates,
                "findings": findings,
                "cases": ordered_cases,
            }
            atomic_json(OUTPUT_100, payload)
            write_v47_report(payload, REPORT_100)

            s100 = stats["summary"]["all_100"]["memweave_v47"]
            s86 = stats["summary"]["novel_86"]["memweave_v47"]
            s26 = stats["summary"]["conv26_50"]["memweave_v47"]
            s41 = stats["summary"]["conv41_50"]["memweave_v47"]
            qe_total = sum(1 for c in ordered_cases if c.get("weak_rerank_qe_triggered"))
            p2_total = sum(1 for c in ordered_cases if c.get("followup_plus2_selected"))
            print(
                f"\n=== PHASE 2 (100-Q) FINAL SUMMARY ===\n"
                f"All 100: {s100['judge']['correct']}/{s100['evaluated']} | "
                f"Unseen 86: {s86['judge']['correct']}/{s86['evaluated']} | "
                f"conv-26: {s26['judge']['correct']}/{s26['evaluated']} | "
                f"conv-41: {s41['judge']['correct']}/{s41['evaluated']}\n"
                f"Mean Chat: {s100['foreground_tokens']['mean']:.1f} tok | "
                f"TTFT P95: {s100['ttft_ms']['p95']:.1f} ms | "
                f"QE triggered: {qe_total}/100 | +2 followup: {p2_total}/100\n"
                f"DeepSeek: {bill['deepseek_committed_tokens']:,}/{TOTAL_LIMIT:,} | "
                f"Gates: {gates['passed']}/{gates['total']} ({'ALL PASS' if gates['all_passed'] else 'INCOMPLETE'})",
                flush=True,
            )
            return 0 if gates["all_passed"] else 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", type=int, choices=(0, 1, 2), default=1,
                        help="1=conv-26 stop-loss stage, 2=held-out conv-41 + 100-Q report, 0=both")
    parser.add_argument("--stage1-limit", type=int, default=STAGE1_LIMIT)
    parser.add_argument("--total-limit", type=int, default=TOTAL_LIMIT)
    return asyncio.run(run_phase2(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
