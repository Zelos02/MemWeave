"""MemWeave v4.9: Zero-LLM Retrieval Trio (MemScene Dense+Batched Rerank, Dual-Entity Graph, Multi-Hop Guard) + LoCoMo-100 Eval."""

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
from eval.v4_7_locomo100 import ForbiddenEmbedding, SOURCE_AUTHORITIES, _db_counts, _qdrant_hashes
from eval.v4_7_locomo100_report import build_v47_statistics, write_v47_report
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.dossiers import MAX_DOSSIER_TOKENS, dossier_message_tokens
from memweave.core.scenes import MAX_SCENE_TOKENS, MAX_TOPIC_SCENE_TOKENS, is_topic_scene, scene_message_tokens
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding
from memweave.schemas import Scope

V473_RESULTS = Path("eval/v4_7_3_locomo100_results.json")
V46_RESULTS = Path("eval/v4_6_locomo100_results.json")
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")
V44_RESULTS = Path("eval/v4_4_locomo100_results.json")
V473_STATE = BENCHMARKS / "v4_7_phase1_3_state"
V48_SCENE_STATE = BENCHMARKS / "v4_8_2_evermemos_state"
V49_REBUILD3_STATE = BENCHMARKS / "v4_9_rebuild3_state"

CORPUS_SPECS = {
    "conv-26": {"expected_turn_count": 838, "expected_user_count": 419, "expected_session_count": 19},
    "conv-41": {"expected_turn_count": 1326, "expected_user_count": 663, "expected_session_count": 32},
}
PARALLEL_QUESTIONS = 4
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")


def _state_dir(mode: str) -> Path:
    if mode == "rebuild":
        return BENCHMARKS / "v4_9_rebuild_state"
    if mode == "rebuild-v2":
        return BENCHMARKS / "v4_9_rebuild2_state"
    if mode == "rebuild-v3":
        return BENCHMARKS / "v4_9_rebuild3_state"
    if mode == "v5-track1a":
        return BENCHMARKS / "v5_0_track1a_state"
    if mode == "v0-5-1-zerorebuild":
        return BENCHMARKS / "v0_5_1_zerorebuild_state"
    if mode == "v0-5-3-zerorebuild":
        return BENCHMARKS / "v0_5_3_zerorebuild_state"
    if mode == "v0-5-3-clean-baseline":
        return BENCHMARKS / "v0_5_3_clean_baseline_state"
    if mode == "v0-5-4-clean-online":
        return BENCHMARKS / "v0_5_4_clean_online_state"
    if mode == "v0-5-4-rebuild":
        return BENCHMARKS / "v0_5_4_rebuild_state"
    if mode == "v0-5-5-clean-online":
        return BENCHMARKS / "v0_5_5_clean_online_state"
    if mode == "v0-5-5-rebuild":
        return BENCHMARKS / "v0_5_5_rebuild_state"
    return BENCHMARKS / "v4_9_zerorebuild_state"


def _output_paths(mode: str) -> tuple[Path, Path, Path]:
    if mode == "rebuild":
        return (
            Path("eval/v4_9_rebuild_conv26_results.json"),
            Path("eval/v4_9_locomo100_results.json"),
            Path("eval/v4_9_locomo100_report.md"),
        )
    if mode == "rebuild-v2":
        return (
            Path("eval/v4_9_rebuild2_conv26_results.json"),
            Path("eval/v4_9_rebuild2_locomo100_results.json"),
            Path("eval/v4_9_rebuild2_locomo100_report.md"),
        )
    if mode == "rebuild-v3":
        return (
            Path("eval/v4_9_rebuild3_conv26_results.json"),
            Path("eval/v4_9_rebuild3_locomo100_results.json"),
            Path("eval/v4_9_rebuild3_locomo100_report.md"),
        )
    if mode == "v5-track1a":
        return (
            Path("eval/v5_0_track1a_conv26_results.json"),
            Path("eval/v5_0_track1a_locomo100_results.json"),
            Path("eval/v5_0_track1a_locomo100_report.md"),
        )
    if mode == "v0-5-1-zerorebuild":
        return (
            Path("eval/v0_5_1_zerorebuild_conv26_results.json"),
            Path("eval/v0_5_1_zerorebuild_locomo100_results.json"),
            Path("eval/v0_5_1_zerorebuild_locomo100_report.md"),
        )
    if mode == "v0-5-3-zerorebuild":
        return (
            Path("eval/v0_5_3_zerorebuild_conv26_results.json"),
            Path("eval/v0_5_3_zerorebuild_locomo100_results.json"),
            Path("eval/v0_5_3_zerorebuild_locomo100_report.md"),
        )
    if mode == "v0-5-3-clean-baseline":
        return (
            Path("eval/v0_5_3_clean_baseline_conv26_results.json"),
            Path("eval/v0_5_3_clean_baseline_locomo100_results.json"),
            Path("eval/v0_5_3_clean_baseline_locomo100_report.md"),
        )
    if mode == "v0-5-4-clean-online":
        return (
            Path("eval/v0_5_4_clean_online_conv26_results.json"),
            Path("eval/v0_5_4_clean_online_locomo100_results.json"),
            Path("eval/v0_5_4_clean_online_locomo100_report.md"),
        )
    if mode == "v0-5-4-rebuild":
        return (
            Path("eval/v0_5_4_rebuild_conv26_results.json"),
            Path("eval/v0_5_4_rebuild_locomo100_results.json"),
            Path("eval/v0_5_4_rebuild_locomo100_report.md"),
        )
    if mode == "v0-5-5-clean-online":
        return (
            Path("eval/v0_5_5_clean_online_conv26_results.json"),
            Path("eval/v0_5_5_clean_online_locomo100_results.json"),
            Path("eval/v0_5_5_clean_online_locomo100_report.md"),
        )
    if mode == "v0-5-5-rebuild":
        return (
            Path("eval/v0_5_5_rebuild_conv26_results.json"),
            Path("eval/v0_5_5_rebuild_locomo100_results.json"),
            Path("eval/v0_5_5_rebuild_locomo100_report.md"),
        )
    return (
        Path("eval/v4_9_zerorebuild_conv26_results.json"),
        Path("eval/v4_9_zerorebuild_locomo100_results.json"),
        Path("eval/v4_9_zerorebuild_locomo100_report.md"),
    )


def _protected_hashes(state: Path) -> dict[str, str]:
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
        *evaluation.glob("v4_7_phase2*"),
        *evaluation.glob("v4_8_2_*"),
        *evaluation.glob("v4_9_zerorebuild_*"),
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
            raise ValueError(f"Legacy core protection mismatch before v4.9: {legacy_matched}/{len(legacy_core)}")
        state.mkdir(parents=True, exist_ok=True)
        with snapshot_path.open("x", encoding="utf-8") as stream:
            json.dump(observed, stream, indent=2)
            stream.write("\n")
    expected = json.loads(snapshot_path.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    all_changed = sorted(path for path in expected.keys() & observed.keys() if expected[path] != observed[path])
    changed = [path for path in all_changed if not path.startswith("data/benchmarks/v5_0_longmemeval30_state/")]
    changed_external_state = [path for path in all_changed if path.startswith("data/benchmarks/v5_0_longmemeval30_state/")]
    return {
        "snapshot_path": snapshot_path.as_posix(),
        "snapshot_sha256": sha256(snapshot_path),
        "legacy_expected": len(legacy_core),
        "legacy_matched": legacy_matched,
        "all_expected": len(expected),
        "all_matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "changed_external_state": changed_external_state,
        "complete": legacy_matched == len(legacy_core) and not missing and not changed,
    }


async def _rebuild_corpus(
    state: Path,
    corpus_id: str,
    first_question,
    settings: Settings,
    meter: Phase2aMeter,
    counter: TokenCounter,
    metrics: RoutedMetrics,
    *,
    consolidation_cap: int,
    batch_max_turns: int = 16,
    enable_episodes: bool = False,
) -> dict:
    audit_file = state / f"{corpus_id}_consolidation_audit.json"
    if audit_file.is_file():
        return json.loads(audit_file.read_text(encoding="utf-8"))

    p2a_mod.CONSOLIDATION_LIMIT = consolidation_cap
    spec = CORPUS_SPECS[corpus_id]
    source_dir = CACHE_PATHS[corpus_id]
    authority = state / f"{corpus_id}_authority"
    copy_meta_file = state / f"{corpus_id}_raw_copy_report.json"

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
            batch_max_turns=batch_max_turns,
            enable_episode_index=False,
            enable_query_expansion=False,
            enable_weak_rerank_qe=False,
            enable_entity_graph=True,
            enable_temporal_index=True,
            enable_entity_dossiers=False,
            enable_session_scenes=False,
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

        with closing(sqlite3.connect(authority / "benchmark.db")) as conn:
            conn.execute("UPDATE consolidation_jobs SET status='pending' WHERE status='running'")
            conn.commit()

        with phase2a_op("consolidation", corpus_id) as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == corpus_id),
                default=0,
            )
            snapshot = await app.state.consolidation.drain(compact=False, trace=trace)
            print(
                f"[v4.9 {corpus_id} Rebuild] done={snapshot['done']}, pending={snapshot['pending']}, "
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
            ep_bf = 0
            if enable_episodes:
                app.state.memory.enable_episode_index = True
                ep_bf = await app.state.memory.backfill_episode_index(corpus_scope, embed=True)
            print(f"[v4.9 {corpus_id} Rebuild] backfills: graph={graph_bf}, temporal={temp_bf}, episodes={ep_bf}", flush=True)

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
    atomic_json(audit_file, audit)
    print(
        f"[v4.9 {corpus_id} AUDIT] active={audit['memories']['active']} (old {audit['memories']['old_active']}), "
        f"superseded={audit['memories']['superseded']} (old {audit['memories']['old_superseded']}), "
        f"inactive_turns={audit['inactive_superseded_turn_count']} (old {audit['old_inactive_superseded_turn_count']}), "
        f"zero_reembed=(emb={raw_turn_embedding_requests}, sha={vec_check['sha256_match']})",
        flush=True,
    )
    return audit


async def _prepare_clean_baseline_authority(state: Path, corpus_id: str) -> None:
    dst = state / f"{corpus_id}_authority"
    if (dst / "benchmark.db").exists():
        return
    src = V49_REBUILD3_STATE / f"{corpus_id}_authority"
    if not (src / "benchmark.db").exists():
        raise FileNotFoundError(f"Missing clean v4.9.1 authority DB: {src}")
    await asyncio.to_thread(phase4.copy_cached_corpus, src, dst, "benchmark.db", "qdrant", None)
    print(f"[v0.5.3-clean {corpus_id}] Cloned clean v4.9.1 authority DB + Qdrant collections (read-only source)", flush=True)


async def _prepare_zero_rebuild_authority(state: Path, corpus_id: str) -> None:
    dst = state / f"{corpus_id}_authority"
    if (dst / "benchmark.db").exists():
        return
    src_v473 = V473_STATE / f"{corpus_id}_authority"
    src = src_v473 if (src_v473 / "benchmark.db").exists() else SOURCE_AUTHORITIES[corpus_id]
    await asyncio.to_thread(phase4.copy_cached_corpus, src, dst, "benchmark.db", "qdrant", None)
    # Import grounded MemScenes cleanly from v4_8_2_evermemos_state while preserving proven v4.7.3 Entity Dossiers.
    scene_src_db = V48_SCENE_STATE / f"{corpus_id}_authority" / "benchmark.db"
    if scene_src_db.is_file():
        def _copy_scenes() -> int:
            from memweave.schemas import SessionSceneSummary
            from memweave.storage.sqlite_store import SQLiteRepository

            dst_repo = SQLiteRepository(dst / "benchmark.db")
            dst_repo.initialize()
            try:
                uri = scene_src_db.resolve().as_uri() + "?mode=ro&immutable=1"
                with closing(sqlite3.connect(uri, uri=True)) as sconn:
                    sconn.row_factory = sqlite3.Row
                    rows = sconn.execute("SELECT * FROM session_scenes WHERE dirty = 0").fetchall()
                count = 0
                for row in rows:
                    sc = Scope(
                        tenant_id=row["tenant_id"], user_id=row["user_id"], project_id=row["project_id"],
                        task_id=row["task_id"], session_id=row["session_id"],
                    )
                    dst_repo.upsert_session_scene(
                        sc,
                        session_id=row["session_id"],
                        title=row["title"],
                        session_date=row["session_date"],
                        summary_json=SessionSceneSummary.model_validate_json(row["summary_json"]),
                        source_turn_ids=json.loads(row["source_turn_ids"]),
                        content=row["content"],
                        start_turn_seq=row["start_turn_seq"],
                        end_turn_seq=row["end_turn_seq"],
                    )
                    count += 1
                return count
            finally:
                dst_repo.close()

        imported = await asyncio.to_thread(_copy_scenes)
        print(f"[v4.9 {corpus_id}] Imported {imported} grounded MemScenes onto proven v4.7.3 dossiers", flush=True)


async def _refresh_dossiers_and_scenes(
    state: Path,
    corpus_id: str,
    settings: Settings,
    meter: Phase2aMeter,
    counter: TokenCounter,
    metrics: RoutedMetrics,
    *,
    offline_cap: int,
    enable_episodes: bool = False,
) -> tuple[dict, dict]:
    dossier_file = state / f"{corpus_id}_dossier_audit.json"
    scene_file = state / f"{corpus_id}_scene_audit.json"
    if dossier_file.is_file() and scene_file.is_file():
        return (
            json.loads(dossier_file.read_text(encoding="utf-8")),
            json.loads(scene_file.read_text(encoding="utf-8")),
        )

    p2a_mod.CONSOLIDATION_LIMIT = offline_cap
    dst = state / f"{corpus_id}_authority"
    turns_before, mems_before = _db_counts(dst / "benchmark.db")
    turn_vec_dir = dst / "qdrant" / "turns"
    turn_vec_before = {p.relative_to(turn_vec_dir).as_posix(): sha256(p) for p in sorted(turn_vec_dir.rglob("*")) if p.is_file() and p.name != ".lock"}

    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        cfg = replace(
            public_settings(settings, dst),
            retrieval_limit=8, enable_episode_index=enable_episodes, enable_query_expansion=False,
            enable_weak_rerank_qe=False, enable_entity_graph=True, enable_temporal_index=True,
            enable_entity_dossiers=True, enable_session_scenes=True, enable_sufficiency_verifier=False,
        )
        writer = OpenAIConsolidation(client, settings.consolidation, counter, metrics, retry_transient=False)
        embedder = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
        app = create_app(
            cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=embedder, consolidation=writer, compaction=DisabledCompaction(),
            start_worker=False, allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))
        # Guard raw turn vectors strictly!
        app.state.memory.vectors.upsert_turns = lambda _: (_ for _ in ()).throw(
            RuntimeError("Forbidden raw-turn upsert during dossier/scene refresh")
        )

        first = app.state.memory.repo.iter_turns()[0]
        scope = Scope(
            tenant_id=first.tenant_id, user_id=first.user_id, project_id=first.project_id,
            task_id=first.task_id, session_id=first.session_id,
        )

        # 0. Backfill episode index when enabled (idempotent, zero raw-turn re-embed)
        if enable_episodes:
            with phase2a_op("consolidation", f"episodes:{corpus_id}") as active:
                active.sequence = 0
                ep_count = await app.state.memory.backfill_episode_index(scope, embed=True)
            print(f"[v4.9 {corpus_id} Offline] episodes_backfilled={ep_count}", flush=True)

        # 1. Refresh dirty Entity Dossiers
        d_before = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        with phase2a_op("consolidation", f"dossier:{corpus_id}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == f"dossier:{corpus_id}"),
                default=0,
            )
            d_refresh = await app.state.consolidation.refresh_entity_dossiers(scope, min_memories=3, max_entities=12)
        d_after = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]

        # 2. Refresh dirty Session Scenes + index dense scene vectors
        s_before = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        emb_before = meter.snapshot()["routes"]["memory_embedding"]["requests"]
        with phase2a_op("consolidation", f"scene:{corpus_id}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == f"scene:{corpus_id}"),
                default=0,
            )
            s_refresh = await app.state.consolidation.refresh_session_scenes(scope, min_turns=2, concurrency=4, embed=True)
        s_after = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        emb_after = meter.snapshot()["routes"]["memory_embedding"]["requests"]

        dossiers = app.state.memory.repo.get_entity_dossiers(scope, None, include_dirty=True)
        active_ids = {m.memory_id for m in app.state.memory.repo.list_memories(scope, "current")}
        d_inactive = app.state.memory.repo.inactive_source_turn_ids(
            scope, [tid for d in dossiers for tid in d.source_turn_ids],
        )
        scenes = app.state.memory.repo.get_session_scenes(scope, None, include_dirty=True)
        s_inactive = app.state.memory.repo.inactive_source_turn_ids(
            scope, [tid for s in scenes for tid in s.source_turn_ids],
        )
        scene_vecs_present = app.state.memory.vectors.has_scene_vectors(scope)
        scene_vec_count = len(app.state.memory.vectors.get_scene_vectors(scope, [s.scene_id for s in scenes]))

    turns_after, mems_after = _db_counts(dst / "benchmark.db")
    turn_vec_after = {p.relative_to(turn_vec_dir).as_posix(): sha256(p) for p in sorted(turn_vec_dir.rglob("*")) if p.is_file() and p.name != ".lock"}

    d_toks: dict[str, int] = {}
    d_zh = d_pts = d_ver = 0
    for d in dossiers:
        d_toks[d.entity_key] = dossier_message_tokens(d.entity_name, d.summary_json.profile_points, counter, language="en")
        if any(_HAN_RE.search(pt.text) for pt in d.summary_json.profile_points):
            d_zh += 1
        for pt in d.summary_json.profile_points:
            d_pts += 1
            if pt.memory_ids and pt.source_turn_ids and set(pt.memory_ids) <= active_ids and not (set(pt.source_turn_ids) & d_inactive):
                d_ver += 1
    dossier_audit = {
        "corpus_id": corpus_id,
        "dossier_count": len(dossiers),
        "entity_keys": [d.entity_key for d in dossiers],
        "failed_entities": d_refresh.failed,
        "mean_tokens": mean(d_toks.values()) if d_toks else 0.0,
        "max_tokens": max(d_toks.values()) if d_toks else 0,
        "within_cap": all(v <= MAX_DOSSIER_TOKENS for v in d_toks.values()),
        "zh_drift_count": d_zh,
        "total_points": d_pts,
        "provenance_verified": d_ver,
        "provenance_pass_rate": d_ver / d_pts if d_pts else 0.0,
        "inactive_turn_leaks": len(d_inactive),
        "turns_unchanged": turns_before == turns_after,
        "memories_unchanged": mems_before == mems_after,
        "turn_vectors_sha256_match": turn_vec_before == turn_vec_after,
        "offline_tokens": d_after - d_before,
    }

    s_toks: dict[str, int] = {}
    s_zh = s_pts = s_ver = topic_count = 0
    within_cap = True
    for s in scenes:
        is_topic = is_topic_scene(s)
        if is_topic:
            topic_count += 1
        tok = scene_message_tokens(s.title, s.session_date, s.summary_json.points, counter, language="en", topic=is_topic)
        s_toks[s.session_id] = tok
        if tok > (MAX_TOPIC_SCENE_TOKENS if is_topic else MAX_SCENE_TOKENS):
            within_cap = False
        if any(_HAN_RE.search(pt.text) for pt in s.summary_json.points):
            s_zh += 1
        for pt in s.summary_json.points:
            s_pts += 1
            if pt.source_turn_ids and not (set(pt.source_turn_ids) & s_inactive):
                s_ver += 1
    scene_audit = {
        "corpus_id": corpus_id,
        "scene_count": len(scenes),
        "topic_scene_count": topic_count,
        "scene_vectors_present": scene_vecs_present,
        "scene_vector_count": scene_vec_count,
        "scene_embed_requests": emb_after - emb_before,
        "failed_sessions": s_refresh.failed,
        "mean_tokens": mean(s_toks.values()) if s_toks else 0.0,
        "max_tokens": max(s_toks.values()) if s_toks else 0,
        "within_cap": within_cap,
        "zh_drift_count": s_zh,
        "total_points": s_pts,
        "provenance_verified": s_ver,
        "provenance_pass_rate": s_ver / s_pts if s_pts else 0.0,
        "inactive_turn_leaks": len(s_inactive),
        "offline_tokens": s_after - s_before,
    }
    atomic_json(dossier_file, dossier_audit)
    atomic_json(scene_file, scene_audit)
    print(
        f"[v4.9 {corpus_id} Offline] dossiers={dossier_audit['dossier_count']} (prov={d_ver}/{d_pts}, leaks={len(d_inactive)}, tok={dossier_audit['offline_tokens']:,}) | "
        f"scenes={scene_audit['scene_count']} (topics={topic_count}) vecs={scene_vec_count} (prov={s_ver}/{s_pts}, leaks={len(s_inactive)}, tok={scene_audit['offline_tokens']:,})",
        flush=True,
    )
    return dossier_audit, scene_audit


async def _run_corpus_questions(
    state: Path,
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
    enable_session_scenes: bool = True,
    enable_episodes: bool = False,
) -> None:
    authority = state / f"{corpus_id}_authority"
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        temp_dir = Path(stack.enter_context(
            TemporaryDirectory(prefix=f"memweave-v49-{corpus_id}-", ignore_cleanup_errors=True)
        )) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, authority, temp_dir, "benchmark.db", "qdrant", None)
        cfg = replace(
            public_settings(settings, temp_dir),
            retrieval_limit=8,
            enable_episode_index=enable_episodes,
            enable_query_expansion=False,
            enable_weak_rerank_qe=False,
            enable_entity_graph=True,
            enable_temporal_index=True,
            enable_entity_dossiers=True,
            enable_session_scenes=enable_session_scenes,
            enable_sufficiency_verifier=False,
        )
        disabled = DisabledCompaction()
        app = create_app(
            cfg,
            llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=QueryEmbedding(client, settings.embedding, metrics, retry_transient=False),
            reranker=QueryReranker(client, settings.rerank, metrics, retry_transient=False),
            consolidation=disabled,
            compaction=disabled,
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
                            selected_dos = [e for e in dossier_evs if e.get("disposition") == "selected"]
                            row["dossier_entities"] = [e["entity_key"] for e in selected_dos if e.get("entity_key")]
                            row["dossier_tokens"] = sum(e.get("dossier_tokens") or 0 for e in selected_dos)
                            row["dossier_stale_purged"] = sum(
                                1 for e in dossier_evs if e.get("drop_reason") == "stale_dossier_purged"
                            )
                            scene_evs = [e for e in row["evidence_trace"] if e.get("stage") == "session_scene"]
                            selected_scn = [e for e in scene_evs if e.get("disposition") == "selected"]
                            row["scene_sessions"] = [e["session_id"] for e in selected_scn if e.get("session_id")]
                            row["scene_tokens"] = sum(e.get("scene_tokens") or 0 for e in selected_scn)
                            row["scene_stale_purged"] = sum(
                                1 for e in scene_evs if e.get("drop_reason") == "stale_scene_purged"
                            )
                            row["followup_plus2_selected"] = sum(
                                1 for e in row["evidence_trace"]
                                if e.get("stage") == "followup_assembly" and e.get("disposition") == "selected"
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
                    s_tag = ",".join(pred.get("scene_sessions", [])) or "-"
                    p2 = " [+2]" if pred.get("followup_plus2_selected") else ""
                    print(
                        f"[v4.9 {corpus_id}] {q.ref} | ok={correct} | tok={pred['foreground_tokens']} | "
                        f"asm={pred['assembly_ms']:.0f}ms | rerank={pred['rerank_successful_requests']} | "
                        f"dos={d_tag} scn={s_tag}{p2} | {len(cases_cp.cases)}/100 | DeepSeek={meter.charged:,}/{stage_budget_cap:,}",
                        flush=True,
                    )
                except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                    msg = safe_error(exc)
                    findings.append({"target": q.ref, "message": msg})
                    print(f"[v4.9 {corpus_id} ERROR] {q.ref}: {msg}", flush=True)

        await asyncio.gather(*(run_one(q) for q in questions))


def _evaluate_v49_gates(
    stats: dict, bill: dict, protection: dict, dossier_audits: dict, scene_audits: dict,
    rebuild_audits: dict | None,
) -> dict:
    s100 = stats["summary"]["all_100"]["memweave_v47"]
    s41 = stats["summary"]["conv41_50"]["memweave_v47"]
    cats = stats["categories"]
    zero_leaks = (
        all(a["inactive_turn_leaks"] == 0 for a in dossier_audits.values())
        and all(a["inactive_turn_leaks"] == 0 for a in scene_audits.values())
    )
    zero_reembed = all(a["turn_vectors_sha256_match"] for a in dossier_audits.values())
    if rebuild_audits:
        zero_reembed = zero_reembed and all(
            a["raw_turn_embedding_requests"] == 0 and a["raw_turn_vector_check"]["sha256_match"]
            for a in rebuild_audits.values()
        )
    checks = {
        "all_100_judge_ge_89": s100["judge"]["correct"] >= 89 and s100["evaluated"] == 100,
        "conv41_holdout_ge_42": s41["judge"]["correct"] >= 42 and s41["evaluated"] == 50,
        "cat2_preserved_20_20": cats["2"]["arms"]["memweave_v47"]["correct"] == 20,
        "cat5_preserved_21_21": cats["5"]["arms"]["memweave_v47"]["correct"] == 21,
        "mean_chat_tokens_le_1800": s100["foreground_tokens"]["mean"] <= 1800.0,
        "ttft_p95_le_3200ms": (s100["ttft_ms"]["p95"] or 99999) <= 3200.0,
        "deepseek_within_budget": bill["deepseek_committed_tokens"] <= p2a_mod.TOTAL_LIMIT,
        "zero_obsolete_leaks": zero_leaks,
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


async def run_v49(args) -> int:
    state = _state_dir(args.mode)
    stage1_out, out_100, rep_100 = _output_paths(args.mode)
    p2a_mod.TOTAL_LIMIT = int(args.total_limit)
    manifest = load_manifest()
    cohorts = load_cohorts(manifest)
    v44 = json.loads(V44_RESULTS.read_text(encoding="utf-8"))
    v451 = json.loads(V451_RESULTS.read_text(encoding="utf-8"))
    v46 = json.loads(V46_RESULTS.read_text(encoding="utf-8"))
    v473 = json.loads(V473_RESULTS.read_text(encoding="utf-8"))
    metadata_by_id = {c["question_id"]: c for c in v46["cases"]}

    protection_before = capture_protection(state)
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before v4.9: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("Settings do not match frozen benchmark configuration")

    sig_input = {
        "release": f"4.9-{args.mode}",
        "manifest_sha256": manifest["manifest_sha256"],
        "protection": protection_before["snapshot_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
        "scenes": True,
        "total_limit": int(args.sig_total_limit if args.sig_total_limit is not None else args.total_limit),
    }
    signature = hashlib.sha256(json.dumps(sig_input, sort_keys=True).encode()).hexdigest()

    state.mkdir(parents=True, exist_ok=True)
    with run_lock(state / "run.lock"):
        stamp = state / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing v4.9 state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(state, signature, settings, limit=p2a_mod.TOTAL_LIMIT)
        answers_cp = CaseCheckpoint(state / "answers.jsonl", signature)
        cases_cp = CaseCheckpoint(state / "cases.jsonl", signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()
        findings: list[dict] = []

        rebuild_audits: dict[str, dict] = {}
        dossier_audits: dict[str, dict] = {}
        scene_audits: dict[str, dict] = {}

        # Stage 1: conv-26
        use_episodes = False
        if args.stage in (1, 0):
            if args.mode in ("rebuild", "rebuild-v2", "rebuild-v3", "v5-track1a", "v0-5-4-rebuild", "v0-5-5-rebuild"):
                rebuild_audits["conv-26"] = await _rebuild_corpus(
                    state, "conv-26", cohorts["conv-26"][0], settings, meter, counter, metrics,
                    consolidation_cap=min(args.stage1_limit, meter.charged + 360_000),
                    batch_max_turns=28 if args.mode == "v5-track1a" else 16,
                    enable_episodes=use_episodes,
                )
            elif args.mode in ("v0-5-3-clean-baseline", "v0-5-4-clean-online", "v0-5-5-clean-online"):
                await _prepare_clean_baseline_authority(state, "conv-26")
            else:
                await _prepare_zero_rebuild_authority(state, "conv-26")

            d26, s26 = await _refresh_dossiers_and_scenes(
                state, "conv-26", settings, meter, counter, metrics,
                offline_cap=min(args.stage1_limit, meter.charged + 90_000),
                enable_episodes=use_episodes,
            )
            dossier_audits["conv-26"], scene_audits["conv-26"] = d26, s26

            await _run_corpus_questions(
                state, "conv-26", cohorts["conv-26"], metadata_by_id, settings, meter,
                answers_cp, cases_cp, counter, metrics, findings,
                stage_budget_cap=args.stage1_limit,
                enable_episodes=use_episodes,
            )

            c26_cases = [cases_cp.cases[q.ref]["record"] for q in cohorts["conv-26"] if q.ref in cases_cp.cases]
            c26_ok = sum(1 for c in c26_cases if c["judge_correct"])
            c26_cat2 = sum(1 for c in c26_cases if c["category"] == 2 and c["judge_correct"])
            c26_cat5 = sum(1 for c in c26_cases if c["category"] == 5 and c["judge_correct"])
            c26_cat2_n = sum(1 for c in c26_cases if c["category"] == 2)
            c26_cat5_n = sum(1 for c in c26_cases if c["category"] == 5)
            c26_mean_tok = mean(c["foreground_tokens"] for c in c26_cases) if c26_cases else 0.0
            c26_ttfts = sorted(c["ttft_ms"] for c in c26_cases if c.get("ttft_ms") is not None)
            c26_ttft_p95 = c26_ttfts[int(0.95 * (len(c26_ttfts) - 1))] if c26_ttfts else 0.0
            c26_scn = sum(1 for c in c26_cases if c.get("scene_sessions"))
            c26_p2 = sum(1 for c in c26_cases if c.get("followup_plus2_selected"))
            v473_c26 = {c["question_id"]: c for c in v473["cases"] if c["corpus_id"] == "conv-26"}
            wins = [c["question_id"] for c in c26_cases if c["judge_correct"] and not v473_c26[c["question_id"]]["judge_correct"]]
            losses = [c["question_id"] for c in c26_cases if not c["judge_correct"] and v473_c26[c["question_id"]]["judge_correct"]]
            wrong = [c["question_id"] for c in c26_cases if not c["judge_correct"]]
            stage1_pass = (
                len(c26_cases) == 50
                and c26_ok >= args.stage1_min_correct
                and c26_cat2 == c26_cat2_n
                and c26_cat5 == c26_cat5_n
                and c26_mean_tok <= 1800.0
                and d26["inactive_turn_leaks"] == 0
                and s26["inactive_turn_leaks"] == 0
            )
            stage1_summary = {
                "stage": 1,
                "mode": args.mode,
                "corpus": "conv-26",
                "evaluated": len(c26_cases),
                "correct": c26_ok,
                "v473_correct": sum(1 for c in v473_c26.values() if c["judge_correct"]),
                "cat2": f"{c26_cat2}/{c26_cat2_n}",
                "cat5": f"{c26_cat5}/{c26_cat5_n}",
                "wins_vs_v473": wins,
                "losses_vs_v473": losses,
                "remaining_wrong": wrong,
                "mean_chat_tokens": round(c26_mean_tok, 1),
                "ttft_p95_ms": round(c26_ttft_p95, 1),
                "scene_injected": c26_scn,
                "followup_plus2_selected": c26_p2,
                "stage1_pass": stage1_pass,
                "rebuild_audit": rebuild_audits.get("conv-26"),
                "dossier_audit": d26,
                "scene_audit": s26,
                "bill": meter.snapshot(),
                "protection": capture_protection(state),
                "findings": findings,
                "cases": c26_cases,
            }
            atomic_json(stage1_out, stage1_summary)
            print(
                f"\n=== v4.9 STAGE 1 (conv-26, mode={args.mode}) SUMMARY ===\n"
                f"Judge: {c26_ok}/{len(c26_cases)} (v4.7.3: {stage1_summary['v473_correct']}/50) | "
                f"Cat2={c26_cat2}/{c26_cat2_n} Cat5={c26_cat5}/{c26_cat5_n} | Gate (>={args.stage1_min_correct}): {'PASS' if stage1_pass else 'FAIL'}\n"
                f"Wins vs v4.7.3: {wins} | Losses vs v4.7.3: {losses}\n"
                f"Remaining wrong ({len(wrong)}): {wrong}\n"
                f"Mean Chat: {c26_mean_tok:.1f} tok | TTFT P95: {c26_ttft_p95:.1f} ms | "
                f"Scenes injected: {c26_scn}/50 | +2 followup: {c26_p2}/50 | "
                f"DeepSeek: {meter.charged:,}/{args.stage1_limit:,}",
                flush=True,
            )
            if args.stage == 1:
                return 0 if stage1_pass else 2
            if not stage1_pass:
                print("[v4.9 STOP-LOSS] Stage 1 gate FAILED; halting before conv-41 holdout!", flush=True)
                return 2

        # Stage 2: conv-41 holdout + full 100-Q report
        if args.stage in (2, 0):
            if "conv-26" not in dossier_audits:
                dossier_audits["conv-26"] = json.loads((state / "conv-26_dossier_audit.json").read_text(encoding="utf-8"))
                scene_audits["conv-26"] = json.loads((state / "conv-26_scene_audit.json").read_text(encoding="utf-8"))
                if args.mode in ("rebuild", "rebuild-v2", "rebuild-v3", "v5-track1a", "v0-5-4-rebuild", "v0-5-5-rebuild"):
                    rebuild_audits["conv-26"] = json.loads((state / "conv-26_consolidation_audit.json").read_text(encoding="utf-8"))

            if args.mode in ("rebuild", "rebuild-v2", "rebuild-v3", "v5-track1a", "v0-5-4-rebuild", "v0-5-5-rebuild"):
                rebuild_audits["conv-41"] = await _rebuild_corpus(
                    state, "conv-41", cohorts["conv-41"][0], settings, meter, counter, metrics,
                    consolidation_cap=min(args.total_limit, meter.charged + 580_000),
                    batch_max_turns=28 if args.mode == "v5-track1a" else 16,
                    enable_episodes=use_episodes,
                )
            elif args.mode in ("v0-5-3-clean-baseline", "v0-5-4-clean-online", "v0-5-5-clean-online"):
                await _prepare_clean_baseline_authority(state, "conv-41")
            else:
                await _prepare_zero_rebuild_authority(state, "conv-41")

            d41, s41 = await _refresh_dossiers_and_scenes(
                state, "conv-41", settings, meter, counter, metrics,
                offline_cap=min(args.total_limit, meter.charged + 110_000),
                enable_episodes=use_episodes,
            )
            dossier_audits["conv-41"], scene_audits["conv-41"] = d41, s41

            await _run_corpus_questions(
                state, "conv-41", cohorts["conv-41"], metadata_by_id, settings, meter,
                answers_cp, cases_cp, counter, metrics, findings,
                stage_budget_cap=args.total_limit,
                enable_episodes=use_episodes,
            )

            all_q = [*cohorts["conv-26"], *cohorts["conv-41"]]
            ordered_cases = [cases_cp.cases[q.ref]["record"] for q in all_q if q.ref in cases_cp.cases]
            protection_after = capture_protection(state)
            bill = meter.snapshot()
            stats = build_v47_statistics(manifest, ordered_cases, v46, v451, v44)
            gates = _evaluate_v49_gates(
                stats, bill, protection_after, dossier_audits, scene_audits,
                rebuild_audits if args.mode in ("rebuild", "rebuild-v2", "rebuild-v3", "v5-track1a", "v0-5-4-rebuild", "v0-5-5-rebuild") else None,
            )
            for a in dossier_audits.values():
                a.setdefault("zh_drift_rate", a["zh_drift_count"] / a["dossier_count"] if a.get("dossier_count") else 0.0)
                a.setdefault("vectors_sha256_match", a.get("turn_vectors_sha256_match", True))
            payload = {
                "release": f"4.9-{args.mode}",
                "status": "complete" if len(ordered_cases) == 100 and not findings else "partial",
                "completed": len(ordered_cases),
                "expected": 100,
                "manifest_sha256": manifest["manifest_sha256"],
                "judge_revision": phase4.JUDGE_REVISION,
                "rebuild_audits": rebuild_audits or None,
                "dossier_audits": dossier_audits,
                "scene_audits": scene_audits,
                "bill": bill,
                "protection": protection_after,
                "statistics": stats,
                "gates": gates,
                "findings": findings,
                "cases": ordered_cases,
            }
            atomic_json(out_100, payload)
            write_v47_report(payload, rep_100)

            s100 = stats["summary"]["all_100"]["memweave_v47"]
            s86 = stats["summary"]["novel_86"]["memweave_v47"]
            s26_sum = stats["summary"]["conv26_50"]["memweave_v47"]
            s41_sum = stats["summary"]["conv41_50"]["memweave_v47"]
            v473_map = {c["question_id"]: c for c in v473["cases"]}
            all_wins = [c["question_id"] for c in ordered_cases if c["judge_correct"] and not v473_map[c["question_id"]]["judge_correct"]]
            all_losses = [c["question_id"] for c in ordered_cases if not c["judge_correct"] and v473_map[c["question_id"]]["judge_correct"]]
            scn_total = sum(1 for c in ordered_cases if c.get("scene_sessions"))
            p2_total = sum(1 for c in ordered_cases if c.get("followup_plus2_selected"))
            print(
                f"\n=== v4.9 (100-Q, mode={args.mode}) FINAL SUMMARY ===\n"
                f"All 100: {s100['judge']['correct']}/{s100['evaluated']} | "
                f"Unseen 86: {s86['judge']['correct']}/{s86['evaluated']} | "
                f"conv-26: {s26_sum['judge']['correct']}/{s26_sum['evaluated']} | "
                f"conv-41: {s41_sum['judge']['correct']}/{s41_sum['evaluated']}\n"
                f"Wins vs v4.7.3 ({len(all_wins)}): {all_wins}\n"
                f"Losses vs v4.7.3 ({len(all_losses)}): {all_losses}\n"
                f"Mean Chat: {s100['foreground_tokens']['mean']:.1f} tok | "
                f"Asm P50/P95: {s100['assembly_ms']['p50']:.1f}/{s100['assembly_ms']['p95']:.1f} ms | "
                f"TTFT P50/P95: {s100['ttft_ms']['p50']:.1f}/{s100['ttft_ms']['p95']:.1f} ms\n"
                f"Scenes injected: {scn_total}/100 | +2 followup: {p2_total}/100 | "
                f"DeepSeek: {bill['deepseek_committed_tokens']:,}/{args.total_limit:,} | "
                f"Gates: {gates['passed']}/{gates['total']} ({'ALL PASS' if gates['all_passed'] else 'INCOMPLETE'})",
                flush=True,
            )
            return 0 if gates["all_passed"] else 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("zero-rebuild", "rebuild", "rebuild-v2", "rebuild-v3", "v5-track1a", "v0-5-1-zerorebuild", "v0-5-3-zerorebuild", "v0-5-3-clean-baseline", "v0-5-4-clean-online", "v0-5-4-rebuild", "v0-5-5-clean-online", "v0-5-5-rebuild"), default="zero-rebuild")
    parser.add_argument("--stage", type=int, choices=(0, 1, 2), default=0,
                        help="0=Stage 1 then Stage 2 if pass, 1=conv-26 only, 2=conv-41 + 100-Q report")
    parser.add_argument("--stage1-min-correct", type=int, default=46)
    parser.add_argument("--stage1-limit", type=int, default=260_000)
    parser.add_argument("--total-limit", type=int, default=320_000)
    parser.add_argument("--sig-total-limit", type=int, default=None)
    return asyncio.run(run_v49(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
