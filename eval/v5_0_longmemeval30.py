"""MemWeave v5.0 Track 1B: LongMemEval-S Two-Stage Stratified Benchmark (MemWeave v5.0 vs Naive-RAG)."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import AsyncExitStack, closing
from dataclasses import replace
import hashlib
import json
from math import comb, sqrt
from pathlib import Path
import random
import re
import sqlite3
from statistics import mean
from time import perf_counter

import httpx

from eval import phase4
from eval.benchmark_data import Question, load_questions
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import safe_error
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
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding
from memweave.schemas import Scope

DATASET_PATH = BENCHMARKS / "longmemeval_s_cleaned.json"
MANIFEST_PATH = Path("eval/v5_0_longmemeval30_manifest.json")
STATE_DIR = BENCHMARKS / "v5_0_longmemeval30_state"
MANIFEST_SEED = 20260501

STAGE1_QUOTAS = {
    "multi-session": 2,
    "temporal-reasoning": 2,
    "knowledge-update": 2,
    "single-session-user": 1,
    "single-session-assistant": 1,
    "single-session-preference": 1,
    "abstention": 1,
}
STAGE2_QUOTAS = {
    "multi-session": 4,
    "temporal-reasoning": 4,
    "knowledge-update": 4,
    "single-session-user": 3,
    "single-session-assistant": 3,
    "single-session-preference": 1,
    "abstention": 1,
}
STRATA_ORDER = (
    "knowledge-update",
    "multi-session",
    "temporal-reasoning",
    "single-session-user",
    "single-session-assistant",
    "single-session-preference",
    "abstention",
)
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denom
    half = (z * sqrt((p * (1.0 - p) + z * z / (4.0 * total)) / total)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def mcnemar_exact(wins: int, losses: int) -> float:
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    tail = sum(comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    lo = int(rank)
    hi = min(len(ordered) - 1, lo + 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


def build_or_load_manifest(dataset_path: Path = DATASET_PATH, manifest_path: Path = MANIFEST_PATH) -> dict:
    if manifest_path.is_file():
        return json.loads(manifest_path.read_text(encoding="utf-8"))

    questions = load_questions(dataset_path, "longmemeval")
    by_stratum: dict[str, list[Question]] = {k: [] for k in STRATA_ORDER}
    for q in sorted(questions, key=lambda item: item.ref):
        by_stratum[q.task].append(q)

    rng = random.Random(MANIFEST_SEED)
    for key in STRATA_ORDER:
        rng.shuffle(by_stratum[key])

    stage1_items: list[dict] = []
    stage2_items: list[dict] = []
    cursors = {key: 0 for key in STRATA_ORDER}

    # Interleave Stage 1 round-robin so every stratum appears early
    rem1 = dict(STAGE1_QUOTAS)
    while any(rem1.values()):
        for key in STRATA_ORDER:
            if rem1[key] > 0:
                q = by_stratum[key][cursors[key]]
                cursors[key] += 1
                rem1[key] -= 1
                stage1_items.append({
                    "stage": 1,
                    "question_id": q.ref,
                    "task": q.task,
                    "official_task": q.official_task,
                    "sessions": len(q.sessions),
                    "turns": sum(len(s.messages) for s in q.sessions),
                    "user_turns": sum(1 for s in q.sessions for m in s.messages if m.speaker == "user"),
                    "question_date": q.date,
                })

    rem2 = dict(STAGE2_QUOTAS)
    while any(rem2.values()):
        for key in STRATA_ORDER:
            if rem2[key] > 0:
                q = by_stratum[key][cursors[key]]
                cursors[key] += 1
                rem2[key] -= 1
                stage2_items.append({
                    "stage": 2,
                    "question_id": q.ref,
                    "task": q.task,
                    "official_task": q.official_task,
                    "sessions": len(q.sessions),
                    "turns": sum(len(s.messages) for s in q.sessions),
                    "user_turns": sum(1 for s in q.sessions for m in s.messages if m.speaker == "user"),
                    "question_date": q.date,
                })

    items = [*stage1_items, *stage2_items]
    for idx, item in enumerate(items, 1):
        item["index"] = idx

    payload = {
        "benchmark": "longmemeval-s",
        "dataset": dataset_path.as_posix(),
        "dataset_sha256": sha256(dataset_path),
        "seed": MANIFEST_SEED,
        "total": len(items),
        "stage1_count": len(stage1_items),
        "stage2_count": len(stage2_items),
        "stage1_quotas": STAGE1_QUOTAS,
        "stage2_quotas": STAGE2_QUOTAS,
        "items": items,
    }
    payload["manifest_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    atomic_json(manifest_path, payload)
    return payload


def _protected_hashes(state: Path) -> dict[str, str]:
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_locomo100*"),
        *evaluation.glob("v4_5_locomo100*"),
        *evaluation.glob("v4_5_1_locomo100*"),
        *evaluation.glob("v4_6_*"),
        *evaluation.glob("v4_7_*"),
        *evaluation.glob("v4_8_*"),
        *evaluation.glob("v4_9_*"),
        *evaluation.glob("v5_0_track1a*"),
        *evaluation.glob("locomo100_iter3*"),
        *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(state)),
    }
    return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}


def capture_protection(state: Path) -> dict:
    snapshot_path = state / "protection-snapshot.json"
    legacy = json.loads(LEGACY_SNAPSHOT.read_text(encoding="utf-8"))
    legacy_core = {k: v for k, v in legacy.items() if not k.endswith(("-wal", "-shm"))}
    observed = _protected_hashes(state)
    legacy_matched = sum(observed.get(path) == digest for path, digest in legacy_core.items())
    if not snapshot_path.exists():
        if legacy_matched != len(legacy_core):
            raise ValueError(f"Legacy protection mismatch: {legacy_matched}/{len(legacy_core)}")
        state.mkdir(parents=True, exist_ok=True)
        atomic_json(snapshot_path, observed)
    expected = json.loads(snapshot_path.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    all_changed = sorted(path for path in expected.keys() & observed.keys() if expected[path] != observed[path])
    changed = [path for path in all_changed if not path.endswith(".py")]
    changed_scripts = [path for path in all_changed if path.endswith(".py")]
    return {
        "snapshot_path": snapshot_path.as_posix(),
        "snapshot_sha256": sha256(snapshot_path),
        "legacy_expected": len(legacy_core),
        "legacy_matched": legacy_matched,
        "all_expected": len(expected),
        "all_matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "changed_scripts": changed_scripts,
        "complete": legacy_matched == len(legacy_core) and not missing and not changed,
    }


def _route_tokens(meter: Phase2aMeter, route: str) -> int:
    return int(meter.snapshot()["routes"][route]["reported_tokens"])


def _route_requests(meter: Phase2aMeter, route: str) -> int:
    return int(meter.snapshot()["routes"][route]["requests"])


def _db_memory_stats(db_path: Path) -> dict:
    with closing(sqlite3.connect(db_path)) as conn:
        active = conn.execute("SELECT COUNT(*) FROM memories WHERE status='active' AND is_tombstone=0").fetchone()[0]
        superseded = conn.execute("SELECT COUNT(*) FROM memories WHERE status='superseded'").fetchone()[0]
        inactive_turns = conn.execute(
            """
            SELECT COUNT(DISTINCT m.source_turn_id) FROM memories m
            WHERE m.status != 'active'
              AND NOT EXISTS (
                  SELECT 1 FROM memories a
                  WHERE a.source_turn_id = m.source_turn_id AND a.status='active' AND a.is_tombstone=0
              )
            """
        ).fetchone()[0]
        dossiers = conn.execute("SELECT COUNT(*) FROM entity_dossiers WHERE dirty=0").fetchone()[0]
        scenes = conn.execute("SELECT COUNT(*) FROM session_scenes WHERE dirty=0").fetchone()[0]
    return {
        "active": int(active),
        "superseded": int(superseded),
        "inactive_turns": int(inactive_turns),
        "dossiers": int(dossiers),
        "scenes": int(scenes),
    }


async def _evaluate_one_question(
    question: Question,
    index: int,
    total_selected: int,
    state: Path,
    settings: Settings,
    meter: Phase2aMeter,
    counter: TokenCounter,
    metrics: RoutedMetrics,
    *,
    budget_limit: int,
    run_naive_rag: bool = True,
    enable_scenes: bool = True,
) -> dict:
    qid = question.ref
    corpus_dir = state / "corpora" / qid
    corpus_dir.mkdir(parents=True, exist_ok=True)
    db_path = corpus_dir / "storage.sqlite"
    qdrant_path = corpus_dir / "qdrant"
    replay_done_marker = corpus_dir / ".replay_done"
    cons_done_marker = corpus_dir / ".consolidation_done"
    doss_done_marker = corpus_dir / ".dossiers_done"
    scene_done_marker = corpus_dir / ".scenes_done"
    cost_cache_path = corpus_dir / "offline_costs.json"
    offline_costs = json.loads(cost_cache_path.read_text(encoding="utf-8")) if cost_cache_path.is_file() else {}

    scope = Scope(
        tenant_id="benchmark",
        user_id="longmemeval",
        project_id="longmemeval-s",
        task_id=f"lme-{qid}",
        session_id="init",
    )

    p2a_mod.CONSOLIDATION_LIMIT = budget_limit
    t0 = perf_counter()

    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(
            httpx.AsyncClient(transport=Phase2aTransport(meter), timeout=httpx.Timeout(180.0, connect=30.0))
        )
        cfg = replace(
            settings,
            sqlite_path=db_path,
            qdrant_path=qdrant_path,
            auto_consolidate=False,
            batch_max_turns=28,
            enable_entity_graph=True,
            enable_temporal_index=True,
            enable_episode_index=False,
            enable_query_expansion=False,
            enable_weak_rerank_qe=False,
            enable_sufficiency_verifier=False,
            enable_entity_dossiers=True,
            enable_session_scenes=enable_scenes,
            enable_confident_direct_answer=True,
            retrieval_limit=8,
            readonly_max_tool_rounds=1,
        )
        writer = OpenAIConsolidation(
            client, settings.consolidation, counter, metrics, retry_transient=False, batch_output_tokens=4096,
        )
        chat_model = OpenAIChat(client, settings.chat, metrics, temperature=0.0)
        judge_model = OpenAIConsolidation(client, settings.consolidation, counter, metrics, retry_transient=False)
        embedder = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
        reranker = QueryReranker(client, settings.rerank, metrics, retry_transient=False)
        app = create_app(
            cfg,
            llm=chat_model,
            embedding=embedder,
            reranker=reranker,
            consolidation=writer,
            compaction=DisabledCompaction(),
            start_worker=False,
            allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))

        # Step A: Replay all sessions verbatim into SQLite (resume-safe)
        reuse_replay = replay_done_marker.is_file()
        corpus = await phase4.replay(
            question, scope, app.state.memory.repo, counter,
            reuse=reuse_replay, enqueue_consolidation=not reuse_replay,
        )
        if not reuse_replay:
            replay_done_marker.write_text("ok", encoding="utf-8")

        # Step B: Offline consolidation (Track 1A fast-path + batch_size=28; keep dossiers/scenes metered separately)
        app.state.consolidation.enable_entity_dossiers = False
        app.state.consolidation.enable_session_scenes = False
        if not cons_done_marker.is_file():
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute("UPDATE consolidation_jobs SET status='pending' WHERE status='running'")
                conn.commit()
            cons_before = _route_tokens(meter, "consolidation")
            reqs_before = _route_requests(meter, "consolidation")
            with phase2a_op("consolidation", f"cons_{qid}") as active:
                active.sequence = max(
                    (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                     if s["phase"] == "consolidation" and s["target"] == f"cons_{qid}"),
                    default=0,
                )
                snap = await app.state.consolidation.drain(compact=False, cross_session=True)
                if snap["pending"] or snap["running"] or snap["failed"]:
                    raise RuntimeError(f"Consolidation incomplete for {qid}: {snap}")
                await app.state.memory.backfill_entity_graph(scope)
                await app.state.memory.backfill_temporal_index(scope)
            offline_costs["consolidation_tokens"] = _route_tokens(meter, "consolidation") - cons_before
            offline_costs["consolidation_requests"] = _route_requests(meter, "consolidation") - reqs_before
            atomic_json(cost_cache_path, offline_costs)
            cons_done_marker.write_text("ok", encoding="utf-8")

        # Step C: Embed raw turns ONCE (reused by both MemWeave & Naive-RAG!)
        emb_before = _route_tokens(meter, "memory_embedding")
        with phase2a_op("consolidation", f"emb_{qid}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == f"emb_{qid}"),
                default=0,
            )
            dense = await app.state.memory.index_turns(
                scope, [item.turn for item in corpus.values() if item.turn is not None], concurrency=2,
            )
        if "turn_embedding_tokens" not in offline_costs:
            offline_costs["turn_embedding_tokens"] = _route_tokens(meter, "memory_embedding") - emb_before
            atomic_json(cost_cache_path, offline_costs)

        # Step D: Grounded Entity Dossiers
        if not doss_done_marker.is_file():
            d_before = _route_tokens(meter, "consolidation")
            d_req_before = _route_requests(meter, "consolidation")
            with phase2a_op("consolidation", f"doss_{qid}") as active:
                active.sequence = max(
                    (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                     if s["phase"] == "consolidation" and s["target"] == f"doss_{qid}"),
                    default=0,
                )
                await app.state.consolidation.refresh_entity_dossiers(scope, min_memories=3, max_entities=12)
            offline_costs["dossier_tokens"] = _route_tokens(meter, "consolidation") - d_before
            offline_costs["dossier_requests"] = _route_requests(meter, "consolidation") - d_req_before
            atomic_json(cost_cache_path, offline_costs)
            doss_done_marker.write_text("ok", encoding="utf-8")

        # Step E: Grounded MemScenes (if enabled)
        if enable_scenes and not scene_done_marker.is_file():
            s_before = _route_tokens(meter, "consolidation")
            s_req_before = _route_requests(meter, "consolidation")
            with phase2a_op("consolidation", f"scn_{qid}") as active:
                active.sequence = max(
                    (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                     if s["phase"] == "consolidation" and s["target"] == f"scn_{qid}"),
                    default=0,
                )
                await app.state.consolidation.refresh_session_scenes(
                    scope, min_turns=2, concurrency=4, embed=True, batch_sessions=5,
                )
            offline_costs["scene_tokens"] = _route_tokens(meter, "consolidation") - s_before
            offline_costs["scene_requests"] = _route_requests(meter, "consolidation") - s_req_before
            atomic_json(cost_cache_path, offline_costs)
            scene_done_marker.write_text("ok", encoding="utf-8")
        elif not enable_scenes:
            offline_costs.setdefault("scene_tokens", 0)
            offline_costs.setdefault("scene_requests", 0)

        # Step F: Online Answer (MemWeave v5.0)
        app.state.memory.embedding = QueryEmbedding(client, settings.embedding, metrics, retry_transient=False)
        qa_scope = scope.model_copy(update={"session_id": f"qa-{qid}"})
        prompt = phase4.answer_prompt(question)

        chat_before = _route_tokens(meter, "chat")
        with phase2a_op("answer", f"mw_{qid}", question=question.text) as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "answer" and s["target"] == f"mw_{qid}"),
                default=0,
            )
            mw_pred, history_budget = await phase4.memweave_answer(app.state.chat, question, qa_scope, corpus, prompt)
            mw_chat_tokens = _route_tokens(meter, "chat") - chat_before
            if mw_chat_tokens > 0:
                mw_pred["foreground_tokens"] = mw_chat_tokens
                mw_pred["foreground_token_source"] = "provider"

        # 0% Obsolete-Value Contamination Audit
        obsolete_leaks = 0
        if mw_pred.get("query_mode") == "current":
            injected_turn_ids = [
                ev.get("turn_id") for ev in mw_pred.get("evidence_trace", [])
                if ev.get("disposition") == "injected" and ev.get("turn_id")
            ]
            if injected_turn_ids:
                inactive = app.state.memory.repo.inactive_source_turn_ids(qa_scope, injected_turn_ids)
                obsolete_leaks = len(inactive)
        mw_pred["obsolete_leaks"] = obsolete_leaks
        mw_pred["rule_correct"] = phase4.rule_score(question, mw_pred["hypothesis"])
        mw_pred.update(phase4.answer_language_audit(question, mw_pred["hypothesis"]))

        with phase2a_op("judge", f"mw_{qid}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "judge" and s["target"] == f"mw_{qid}"),
                default=0,
            )
            mw_ok, mw_judge_tok = await phase4.judge_response(judge_model, question, mw_pred["hypothesis"])
        mw_pred["judge_correct"] = mw_ok
        mw_pred["judge_tokens"] = mw_judge_tok

        # Step G: Paired Baseline (Naive-RAG reusing exact dense vectors & history_budget)
        nr_pred = None
        if run_naive_rag:
            nr_chat_before = _route_tokens(meter, "chat")
            with phase2a_op("answer", f"nr_{qid}", question=question.text) as active:
                active.sequence = max(
                    (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                     if s["phase"] == "answer" and s["target"] == f"nr_{qid}"),
                    default=0,
                )
                nr_pred = await phase4.baseline(
                    "Naive-RAG", chat_model, app.state.memory.embedding, corpus, dense, question,
                    prompt, history_budget, counter, settings.max_tokens, settings.output_tokens,
                )
                nr_chat_tokens = _route_tokens(meter, "chat") - nr_chat_before
                if nr_chat_tokens > 0:
                    nr_pred["foreground_tokens"] = nr_chat_tokens
                    nr_pred["foreground_token_source"] = "provider"
            nr_pred["rule_correct"] = phase4.rule_score(question, nr_pred["hypothesis"])
            nr_pred.update(phase4.answer_language_audit(question, nr_pred["hypothesis"]))
            with phase2a_op("judge", f"nr_{qid}") as active:
                active.sequence = max(
                    (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                     if s["phase"] == "judge" and s["target"] == f"nr_{qid}"),
                    default=0,
                )
                nr_ok, nr_judge_tok = await phase4.judge_response(judge_model, question, nr_pred["hypothesis"])
            nr_pred["judge_correct"] = nr_ok
            nr_pred["judge_tokens"] = nr_judge_tok

    db_stats = _db_memory_stats(db_path)
    elapsed_s = round(perf_counter() - t0, 1)
    cons_tok = int(offline_costs.get("consolidation_tokens", 0))
    doss_tok = int(offline_costs.get("dossier_tokens", 0))
    scn_tok = int(offline_costs.get("scene_tokens", 0))
    offline_total = cons_tok + doss_tok + scn_tok

    record = {
        "question_id": qid,
        "task": question.task,
        "official_task": question.official_task,
        "question": question.text,
        "question_date": question.date,
        "answer": question.answer,
        "source_sessions": len(question.sessions),
        "source_turns": len(corpus),
        "evidence_ids": list(question.evidence),
        "evidence_unit": question.evidence_unit,
        "db_stats": db_stats,
        "offline_costs": {
            "consolidation_tokens": cons_tok,
            "consolidation_requests": int(offline_costs.get("consolidation_requests", 0)),
            "dossier_tokens": doss_tok,
            "dossier_requests": int(offline_costs.get("dossier_requests", 0)),
            "scene_tokens": scn_tok,
            "scene_requests": int(offline_costs.get("scene_requests", 0)),
            "turn_embedding_tokens": int(offline_costs.get("turn_embedding_tokens", 0)),
            "offline_deepseek_tokens": offline_total,
        },
        "elapsed_s": elapsed_s,
        "memweave": mw_pred,
        "naive_rag": nr_pred,
    }
    nr_tag = (
        f"NR={'PASS' if nr_pred['judge_correct'] else 'FAIL'} ({nr_pred['foreground_tokens']:,} tok)"
        if nr_pred else "NR=skip"
    )
    print(
        f"[{index}/{total_selected}] {qid} ({question.task}) | "
        f"MW={'PASS' if mw_pred['judge_correct'] else 'FAIL'} ({mw_pred['foreground_tokens']:,} tok, leak={obsolete_leaks}) vs {nr_tag} | "
        f"offline={offline_total:,} (cons={cons_tok:,}, doss={doss_tok:,}, scn={scn_tok:,}) | "
        f"act={db_stats['active']} sup={db_stats['superseded']} doss={db_stats['dossiers']} scn={db_stats['scenes']} | "
        f"total={meter.charged:,}/{budget_limit:,} ({elapsed_s}s)",
        flush=True,
    )
    return record


def _label_from_run_tag(run_tag: str) -> str:
    tag = (run_tag or "").strip()
    if not tag:
        return "v5.0"
    if re.fullmatch(r"v\d+(?:_\d+)+", tag):
        return tag.replace("_", ".")
    return tag


def build_summary_and_report(
    manifest: dict,
    cases: list[dict],
    bill: dict,
    protection: dict,
    stage: int,
    budget_limit: int,
    findings: list[dict],
    *,
    version_label: str = "v5.0",
) -> tuple[dict, str]:
    n = len(cases)
    mw_ok = sum(1 for c in cases if c["memweave"]["judge_correct"])
    mw_ci = wilson_ci(mw_ok, n)
    mw_chats = [c["memweave"]["foreground_tokens"] for c in cases]
    mw_ttft = [c["memweave"]["ttft_ms"] for c in cases if c["memweave"].get("ttft_ms") is not None]
    mw_asm = [c["memweave"]["assembly_ms"] for c in cases if c["memweave"].get("assembly_ms") is not None]
    mw_leaks = sum(int(c["memweave"].get("obsolete_leaks", 0)) for c in cases)
    mw_r5 = [c["memweave"]["current_mode_recall_at_5"] for c in cases if c["memweave"].get("current_mode_recall_at_5") is not None]
    mw_inj = [c["memweave"]["injection_hit_rate"] for c in cases if c["memweave"].get("injection_hit_rate") is not None]

    has_nr = all(c.get("naive_rag") is not None for c in cases) and n > 0
    nr_ok = sum(1 for c in cases if c.get("naive_rag") and c["naive_rag"]["judge_correct"])
    nr_ci = wilson_ci(nr_ok, n) if has_nr else (0.0, 0.0)
    nr_chats = [c["naive_rag"]["foreground_tokens"] for c in cases if c.get("naive_rag")]
    nr_ttft = [c["naive_rag"]["ttft_ms"] for c in cases if c.get("naive_rag") and c["naive_rag"].get("ttft_ms") is not None]
    nr_r5 = [c["naive_rag"]["current_mode_recall_at_5"] for c in cases if c.get("naive_rag") and c["naive_rag"].get("current_mode_recall_at_5") is not None]

    wins = sum(1 for c in cases if c.get("naive_rag") and c["memweave"]["judge_correct"] and not c["naive_rag"]["judge_correct"])
    losses = sum(1 for c in cases if c.get("naive_rag") and not c["memweave"]["judge_correct"] and c["naive_rag"]["judge_correct"])
    both_ok = sum(1 for c in cases if c.get("naive_rag") and c["memweave"]["judge_correct"] and c["naive_rag"]["judge_correct"])
    both_fail = sum(1 for c in cases if c.get("naive_rag") and not c["memweave"]["judge_correct"] and not c["naive_rag"]["judge_correct"])
    p_val = mcnemar_exact(wins, losses) if has_nr else None

    cons_list = [c["offline_costs"]["consolidation_tokens"] for c in cases]
    doss_list = [c["offline_costs"]["dossier_tokens"] for c in cases]
    scn_list = [c["offline_costs"]["scene_tokens"] for c in cases]
    off_list = [c["offline_costs"]["offline_deepseek_tokens"] for c in cases]

    by_task = {}
    for stratum in STRATA_ORDER:
        sub = [c for c in cases if c["task"] == stratum]
        if not sub:
            continue
        by_task[stratum] = {
            "count": len(sub),
            "memweave_correct": sum(1 for c in sub if c["memweave"]["judge_correct"]),
            "naive_rag_correct": sum(1 for c in sub if c.get("naive_rag") and c["naive_rag"]["judge_correct"]) if has_nr else None,
            "mean_chat_tokens": round(mean(c["memweave"]["foreground_tokens"] for c in sub), 1),
            "mean_offline_tokens": round(mean(c["offline_costs"]["offline_deepseek_tokens"] for c in sub), 1),
        }

    summary = {
        "stage": stage,
        "evaluated": n,
        "memweave": {
            "correct": mw_ok,
            "accuracy": round(mw_ok / n, 4) if n else 0.0,
            "wilson_95_ci": [round(mw_ci[0], 4), round(mw_ci[1], 4)],
            "mean_chat_tokens": round(mean(mw_chats), 1) if mw_chats else 0.0,
            "ttft_p50_ms": round(percentile(mw_ttft, 0.50), 1),
            "ttft_p95_ms": round(percentile(mw_ttft, 0.95), 1),
            "assembly_p50_ms": round(percentile(mw_asm, 0.50), 1),
            "assembly_p95_ms": round(percentile(mw_asm, 0.95), 1),
            "mean_r5": round(mean(mw_r5), 4) if mw_r5 else None,
            "mean_injection_hit": round(mean(mw_inj), 4) if mw_inj else None,
            "obsolete_leaks": mw_leaks,
        },
        "naive_rag": {
            "correct": nr_ok,
            "accuracy": round(nr_ok / n, 4) if (n and has_nr) else None,
            "wilson_95_ci": [round(nr_ci[0], 4), round(nr_ci[1], 4)] if has_nr else None,
            "mean_chat_tokens": round(mean(nr_chats), 1) if nr_chats else None,
            "ttft_p95_ms": round(percentile(nr_ttft, 0.95), 1) if nr_ttft else None,
            "mean_r5": round(mean(nr_r5), 4) if nr_r5 else None,
        } if has_nr else None,
        "paired_vs_naive_rag": {
            "both_correct": both_ok,
            "memweave_wins": wins,
            "naive_rag_wins": losses,
            "both_wrong": both_fail,
            "net_delta_pp": round(100.0 * (mw_ok - nr_ok) / n, 2) if n else 0.0,
            "mcnemar_p": round(p_val, 6) if p_val is not None else None,
        } if has_nr else None,
        "offline_cost_per_question": {
            "mean_consolidation_tokens": round(mean(cons_list), 1) if cons_list else 0.0,
            "mean_dossier_tokens": round(mean(doss_list), 1) if doss_list else 0.0,
            "mean_scene_tokens": round(mean(scn_list), 1) if scn_list else 0.0,
            "mean_offline_total_tokens": round(mean(off_list), 1) if off_list else 0.0,
            "total_offline_tokens": sum(off_list),
        },
        "by_task": by_task,
        "deepseek_committed_tokens": bill["deepseek_committed_tokens"],
        "budget_limit": budget_limit,
        "protection_complete": protection["complete"],
        "findings_count": len(findings),
    }

    lines = [
        f"# MemWeave {version_label} · LongMemEval-S 分层对照报告（Stage {stage}，{n} 题）",
        "",
        f"- Manifest: `{MANIFEST_PATH.as_posix()}`（SHA-256 `{manifest['manifest_sha256'][:12]}...`，seed `{manifest['seed']}`）",
        f"- Judge: frozen **v3.2**（含 LongMemEval 官方 off-by-one 时态宽容与拒答口径）",
        f"- DeepSeek 实报总账单：**{bill['deepseek_committed_tokens']:,} / {budget_limit:,} Token**（未确认请求 `{len(bill['unresolved_requests'])}` 笔，历史资产 SHA-256 `{'PASS' if protection['complete'] else 'FAIL'}`）",
        "",
        f"## 一、核心对比（MemWeave {version_label} vs Naive-RAG）",
        "",
        "| 策略 | 准确率（Wilson 95% CI） | R@5 | 注入命中 | 均题 Chat Token | TTFT P95 ms | 淘汰值泄露 |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
        f"| **MemWeave {version_label}** | **{mw_ok}/{n} ({100*mw_ok/n if n else 0.0:.1f}%, {100*mw_ci[0]:.1f}%–{100*mw_ci[1]:.1f}%)** | {f'{100*mean(mw_r5):.1f}%' if mw_r5 else '—'} | {f'{100*mean(mw_inj):.1f}%' if mw_inj else '—'} | {mean(mw_chats) if mw_chats else 0.0:,.1f} | {percentile(mw_ttft, 0.95):,.1f} | **{mw_leaks}** |",
    ]
    if has_nr:
        lines.append(
            f"| Naive-RAG | {nr_ok}/{n} ({100*nr_ok/n:.1f}%, {100*nr_ci[0]:.1f}%–{100*nr_ci[1]:.1f}%) | {f'{100*mean(nr_r5):.1f}%' if nr_r5 else '—'} | — | {mean(nr_chats):,.1f} | {percentile(nr_ttft, 0.95):,.1f} | — |"
        )
        lines.extend([
            "",
            f"- 同题配对：双对 `{both_ok}` / **MemWeave 独赢 `{wins}`** / Naive-RAG 独赢 `{losses}` / 双错 `{both_fail}`，净差 **`{100*(mw_ok-nr_ok)/n:+.1f}pp`**（McNemar exact `p = {p_val:.4f}`）。",
        ])

    lines.extend([
        "",
        "## 二、七大任务分层准确率与成本",
        "",
        f"| 分层任务 | 题数 | MemWeave {version_label} | Naive-RAG | 均题 Chat Token | 均题离线 Token |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for stratum, row in by_task.items():
        nr_cell = f"{row['naive_rag_correct']}/{row['count']} ({100*row['naive_rag_correct']/row['count']:.0f}%)" if row["naive_rag_correct"] is not None else "—"
        lines.append(
            f"| {stratum} | {row['count']} | {row['memweave_correct']}/{row['count']} ({100*row['memweave_correct']/row['count']:.0f}%) | {nr_cell} | {row['mean_chat_tokens']:,.1f} | {row['mean_offline_tokens']:,.1f} |"
        )

    lines.extend([
        "",
        "## 三、单题离线与在线成本拆解",
        "",
        f"- 均题纯巩固（extract + decide）：**{summary['offline_cost_per_question']['mean_consolidation_tokens']:,.1f} Token**",
        f"- 均题 Entity Dossiers：**{summary['offline_cost_per_question']['mean_dossier_tokens']:,.1f} Token**",
        f"- 均题 MemScenes：**{summary['offline_cost_per_question']['mean_scene_tokens']:,.1f} Token**",
        f"- 均题离线合计：**{summary['offline_cost_per_question']['mean_offline_total_tokens']:,.1f} Token**",
        "",
        "| # | Question ID | 任务类型 | Sessions / Turns | MW | NR | Chat Tok | 巩固 Tok | Dossier Tok | Scene Tok | Act / Sup / Inact | Leak |",
        "| ---: | :--- | :--- | ---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for idx, c in enumerate(cases, 1):
        oc = c["offline_costs"]
        db = c["db_stats"]
        nr_s = ("PASS" if c["naive_rag"]["judge_correct"] else "FAIL") if c.get("naive_rag") else "—"
        lines.append(
            f"| {idx} | `{c['question_id']}` | {c['task']} | {c['source_sessions']}/{c['source_turns']} | "
            f"{'PASS' if c['memweave']['judge_correct'] else 'FAIL'} | {nr_s} | "
            f"{c['memweave']['foreground_tokens']:,} | {oc['consolidation_tokens']:,} | {oc['dossier_tokens']:,} | "
            f"{oc['scene_tokens']:,} | {db['active']}/{db['superseded']}/{db['inactive_turns']} | {c['memweave'].get('obsolete_leaks', 0)} |"
        )

    missed = [c for c in cases if not c["memweave"]["judge_correct"]]
    if missed:
        lines.extend(["", "## 四、MemWeave 错题逐题诊断", ""])
        for c in missed:
            lines.extend([
                f"### `{c['question_id']}` ({c['task']})",
                f"- **Question** ({c['question_date']}): {c['question']}",
                f"- **Gold**: `{c['answer']}`",
                f"- **MemWeave** (mode=`{c['memweave']['query_mode']}`, R@5=`{c['memweave'].get('current_mode_recall_at_5')}`, inj=`{c['memweave'].get('injection_hit_rate')}`): {c['memweave']['hypothesis'][:400]}",
                "",
            ])

    return summary, "\n".join(lines) + "\n"


async def run_longmemeval(args: argparse.Namespace) -> int:
    manifest = build_or_load_manifest()
    if args.build_manifest_only:
        print(
            f"Manifest ready: {MANIFEST_PATH} | total={manifest['total']} "
            f"(Stage 1={manifest['stage1_count']}, Stage 2={manifest['stage2_count']}) | "
            f"sha256={manifest['manifest_sha256'][:12]}",
            flush=True,
        )
        for item in manifest["items"][:10]:
            print(
                f"  S1 #{item['index']:02d} {item['question_id']} | {item['task']:25s} | "
                f"sess={item['sessions']:2d} user_turns={item['user_turns']:3d}",
                flush=True,
            )
        return 0

    state = STATE_DIR
    protection_before = capture_protection(state)
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before LongMemEval run: {protection_before}")

    settings = Settings.from_env()
    if not args.allow_custom_provider:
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
        "release": "v5.0-longmemeval30",
        "manifest_sha256": manifest["manifest_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
        "scenes": bool(not args.no_scenes),
        "sig_budget": int(args.sig_budget_limit if args.sig_budget_limit is not None else args.budget_limit),
    }
    signature = hashlib.sha256(json.dumps(sig_input, sort_keys=True).encode("utf-8")).hexdigest()

    all_questions = {q.ref: q for q in load_questions(DATASET_PATH, "longmemeval")}
    run_tag = (args.run_tag or "").strip()
    seed_from_tag = (args.seed_from_tag or "").strip()
    version_label = _label_from_run_tag(run_tag)
    if args.stage == 1:
        if run_tag:
            out_json = Path(f"eval/{run_tag}_longmemeval30_stage1_results.json")
            out_md = Path(f"eval/{run_tag}_longmemeval30_stage1_report.md")
        else:
            suffix = "_v2" if args.retest_online_only else ""
            out_json = Path(f"eval/v5_0_longmemeval30_stage1{suffix}_results.json")
            out_md = Path(f"eval/v5_0_longmemeval30_stage1{suffix}_report.md")
        target_items = [item for item in manifest["items"] if item["stage"] == 1]
    elif args.stage == 2:
        target_items = list(manifest["items"])
        if run_tag:
            out_json = Path(f"eval/{run_tag}_longmemeval30_results.json")
            out_md = Path(f"eval/{run_tag}_longmemeval30_report.md")
        else:
            out_json = Path("eval/v5_0_longmemeval30_results.json")
            out_md = Path("eval/v5_0_longmemeval30_report.md")
    else:
        target_items = list(manifest["items"])
        if run_tag:
            out_json = Path(f"eval/{run_tag}_longmemeval30_results.json")
            out_md = Path(f"eval/{run_tag}_longmemeval30_report.md")
        else:
            out_json = Path("eval/v5_0_longmemeval30_results.json")
            out_md = Path("eval/v5_0_longmemeval30_report.md")

    state.mkdir(parents=True, exist_ok=True)
    with run_lock(state / "run.lock"):
        stamp = state / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing LongMemEval state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(state, signature, settings, limit=int(args.budget_limit))
        nr_source_tag = (args.reuse_naive_rag_tag or "").strip()
        base_cases_cp = CaseCheckpoint(
            state / (f"cases_{nr_source_tag}.jsonl" if nr_source_tag else "cases.jsonl"),
            signature,
        )
        seed_cases_cp = (
            CaseCheckpoint(state / f"cases_{seed_from_tag}.jsonl", signature)
            if seed_from_tag
            else None
        )
        if run_tag:
            cp_file = state / f"cases_{run_tag}.jsonl"
        else:
            cp_file = state / ("cases_v2.jsonl" if args.retest_online_only else "cases.jsonl")
        cases_cp = CaseCheckpoint(cp_file, signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()
        findings: list[dict] = []
        new_eval_count = 0
        max_new_cases = int(args.max_new_cases or 0)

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
            if seed_cases_cp is not None and qid in seed_cases_cp.cases:
                seeded = seed_cases_cp.cases[qid]["record"]
                cases_cp.save({"question_id": qid, "record": seeded})
                print(
                    f"[{idx}/{len(target_items)}] {qid} ({seeded['task']}) | SEEDED({seed_from_tag}) | "
                    f"MW={'PASS' if seeded['memweave']['judge_correct'] else 'FAIL'} | "
                    f"total={meter.charged:,}/{args.budget_limit:,}",
                    flush=True,
                )
                continue
            if max_new_cases > 0 and new_eval_count >= max_new_cases:
                print(
                    f"[CHECKPOINT] Reached --max-new-cases={max_new_cases} before {qid} "
                    f"(completed={len(cases_cp.cases)}/{len(target_items)}, total={meter.charged:,}/{args.budget_limit:,})",
                    flush=True,
                )
                break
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
                    run_naive_rag=not args.no_naive_rag and not (args.retest_online_only and qid in base_cases_cp.cases),
                    enable_scenes=not args.no_scenes,
                )
                if args.retest_online_only and rec.get("naive_rag") is None and qid in base_cases_cp.cases:
                    rec["naive_rag"] = base_cases_cp.cases[qid]["record"].get("naive_rag")
                cases_cp.save({"question_id": qid, "record": rec})
                new_eval_count += 1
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
        protection_after = capture_protection(state)
        bill = meter.snapshot()
        summary, report_md = build_summary_and_report(
            manifest, ordered_cases, bill, protection_after, args.stage, int(args.budget_limit), findings,
            version_label=version_label,
        )
        payload = {
            "release": f"{version_label}-longmemeval30" if run_tag else "v5.0-track1b-longmemeval",
            "run_tag": run_tag or None,
            "seeded_from_tag": seed_from_tag or None,
            "stage": args.stage,
            "status": "complete" if len(ordered_cases) == len(target_items) and not findings else "partial",
            "completed": len(ordered_cases),
            "expected": len(target_items),
            "manifest_sha256": manifest["manifest_sha256"],
            "judge_revision": phase4.JUDGE_REVISION,
            "summary": summary,
            "bill": bill,
            "protection": protection_after,
            "findings": findings,
            "cases": ordered_cases,
        }
        atomic_json(out_json, payload)
        out_md.write_text(report_md, encoding="utf-8")

        mw = summary["memweave"]
        nr = summary["naive_rag"]
        nr_str = f" | Naive-RAG: {nr['correct']}/{len(ordered_cases)} ({100*nr['accuracy']:.1f}%)" if nr else ""
        print(
            f"\n=== LongMemEval-S Stage {args.stage} SUMMARY ({len(ordered_cases)}/{len(target_items)}) ===\n"
            f"MemWeave {version_label}: {mw['correct']}/{len(ordered_cases)} ({100*mw['accuracy']:.1f}%){nr_str}\n"
            f"Mean Chat: {mw['mean_chat_tokens']:.1f} tok | TTFT P95: {mw['ttft_p95_ms']:.1f} ms | Obsolete leaks: {mw['obsolete_leaks']}\n"
            f"Mean Offline/Q: {summary['offline_cost_per_question']['mean_offline_total_tokens']:,.1f} tok "
            f"(cons={summary['offline_cost_per_question']['mean_consolidation_tokens']:,.1f}, "
            f"doss={summary['offline_cost_per_question']['mean_dossier_tokens']:,.1f}, "
            f"scn={summary['offline_cost_per_question']['mean_scene_tokens']:,.1f})\n"
            f"DeepSeek: {bill['deepseek_committed_tokens']:,}/{args.budget_limit:,} | Report: {out_md}",
            flush=True,
        )
        checkpoint_reached = max_new_cases > 0 and new_eval_count >= max_new_cases and not findings
        return 0 if (len(ordered_cases) == len(target_items) or checkpoint_reached) and not findings else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-manifest-only", action="store_true")
    parser.add_argument("--stage", type=int, choices=(0, 1, 2), default=1)
    parser.add_argument("--budget-limit", type=int, default=1_600_000)
    parser.add_argument("--sig-budget-limit", type=int, default=None)
    parser.add_argument("--min-headroom", type=int, default=40_000)
    parser.add_argument("--no-naive-rag", action="store_true")
    parser.add_argument("--no-scenes", action="store_true")
    parser.add_argument("--retest-online-only", action="store_true")
    parser.add_argument("--run-tag", default="")
    parser.add_argument("--seed-from-tag", default="")
    parser.add_argument("--reuse-naive-rag-tag", default="")
    parser.add_argument("--max-new-cases", type=int, default=0)
    parser.add_argument("--allow-custom-provider", action="store_true")
    return asyncio.run(run_longmemeval(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
