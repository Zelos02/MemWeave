"""MemWeave v4.8 (Full EverMemOS): Grounded Session Scenes + Entity Dossiers + Sufficiency Verifier on LoCoMo-100."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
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
from eval.v4_7_locomo100 import ForbiddenEmbedding, SOURCE_AUTHORITIES, _db_counts, _qdrant_hashes
from eval.v4_7_locomo100_report import build_v47_statistics, write_v47_report
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.dossiers import MAX_DOSSIER_TOKENS, dossier_message_tokens
from memweave.core.scenes import MAX_SCENE_TOKENS, scene_message_tokens
from memweave.llm import OpenAIChat, OpenAIConsolidation
from memweave.schemas import Scope

STATE = BENCHMARKS / "v4_8_2_evermemos_state"
PREV_STATE = BENCHMARKS / "v4_8_evermemos_state"
SNAPSHOT = STATE / "protection-snapshot.json"
OFFLINE_AUDIT_FILE = STATE / "offline_audit.json"
OUTPUT_100 = Path("eval/v4_8_2_evermemos_locomo100_results.json")
REPORT_100 = Path("eval/v4_8_2_evermemos_locomo100_report.md")


class EverMemOSTransport(Phase2aTransport):
    """Allow online sufficiency_check JSON calls and 2nd-hop sub-query embeddings while preserving full metering."""

    def _route(self, request: httpx.Request, payload: dict, active) -> tuple[str, int]:
        path = request.url.path.rstrip("/")
        suffix = path.rsplit("/", 1)[-1]
        if suffix == "completions" and path.endswith("/chat/completions") and active.phase == "answer":
            if payload.get("stream") is not True and payload.get("response_format") == {"type": "json_object"}:
                if payload.get("temperature") != 0 or payload.get("thinking") != {"type": "disabled"}:
                    raise ValueError("Unexpected online verifier request")
                host, model = self.meter.providers["consolidation"]
                if request.method != "POST" or request.url.scheme != "https" or request.url.host != host or payload.get("model") != model:
                    raise ValueError("Unexpected host/model for verifier route")
                return "consolidation", p2a_mod.TOTAL_LIMIT
        elif suffix == "embeddings" and active.phase == "answer":
            inp = payload.get("input")
            if isinstance(inp, list) and 1 <= len(inp) <= 3 and all(isinstance(x, str) for x in inp):
                host, model = self.meter.providers["query_embedding"]
                if request.method != "POST" or request.url.scheme != "https" or request.url.host != host or payload.get("model") != model:
                    raise ValueError("Unexpected host/model for query_embedding route")
                return "query_embedding", p2a_mod.TOTAL_LIMIT
        return super()._route(request, payload, active)

V473_RESULTS = Path("eval/v4_7_3_locomo100_results.json")
V46_RESULTS = Path("eval/v4_6_locomo100_results.json")
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")
V44_RESULTS = Path("eval/v4_4_locomo100_results.json")

OFFLINE_LIMIT = 140_000
TOTAL_LIMIT = 360_000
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
        *evaluation.glob("v4_7_phase2*"),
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
            raise ValueError(f"Legacy core protection mismatch before v4.8: {legacy_matched}/{len(legacy_core)}")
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


async def _run_offline_corpus(
    corpus_id: str, settings: Settings, meter: Phase2aMeter, counter: TokenCounter, metrics: RoutedMetrics,
) -> tuple[dict, dict]:
    src = SOURCE_AUTHORITIES[corpus_id]
    dst = STATE / f"{corpus_id}_authority"
    if not (dst / "benchmark.db").exists():
        await asyncio.to_thread(phase4.copy_cached_corpus, src, dst, "benchmark.db", "qdrant", None)

    turns_before, mems_before = _db_counts(dst / "benchmark.db")
    vec_before = _qdrant_hashes(dst)

    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=EverMemOSTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        cfg = replace(
            public_settings(settings, dst),
            retrieval_limit=8, enable_episode_index=False, enable_query_expansion=False,
            enable_weak_rerank_qe=False, enable_entity_graph=True, enable_temporal_index=True,
            enable_entity_dossiers=True, enable_session_scenes=True, enable_sufficiency_verifier=False,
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

        # 1. Refresh Entity Dossiers
        d_before = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        with phase2a_op("consolidation", f"dossier:{corpus_id}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == f"dossier:{corpus_id}"),
                default=0,
            )
            d_refresh = await app.state.consolidation.refresh_entity_dossiers(scope, min_memories=3, max_entities=12)
        d_after = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]

        # 2. Refresh Grounded Session Scenes (MemScenes)
        s_before = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]
        with phase2a_op("consolidation", f"scene:{corpus_id}") as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "consolidation" and s["target"] == f"scene:{corpus_id}"),
                default=0,
            )
            s_refresh = await app.state.consolidation.refresh_session_scenes(scope, min_turns=2, concurrency=4)
        s_after = meter.snapshot()["routes"]["consolidation"]["reported_tokens"]

        dossiers = app.state.memory.repo.get_entity_dossiers(scope, None, include_dirty=True)
        active_ids = {m.memory_id for m in app.state.memory.repo.list_memories(scope, "current")}
        d_inactive = app.state.memory.repo.inactive_source_turn_ids(
            scope, [tid for d in dossiers for tid in d.source_turn_ids],
        )

        scenes = app.state.memory.repo.get_session_scenes(scope, None, include_dirty=True)
        s_inactive = app.state.memory.repo.inactive_source_turn_ids(
            scope, [tid for s in scenes for tid in s.source_turn_ids],
        )

    turns_after, mems_after = _db_counts(dst / "benchmark.db")
    vec_after = _qdrant_hashes(dst)

    # Audit dossiers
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
        "zh_drift_rate": d_zh / len(dossiers) if dossiers else 0.0,
        "total_points": d_pts,
        "provenance_verified": d_ver,
        "provenance_pass_rate": d_ver / d_pts if d_pts else 0.0,
        "inactive_turn_leaks": len(d_inactive),
        "turns_unchanged": turns_before == turns_after,
        "memories_unchanged": mems_before == mems_after,
        "vectors_sha256_match": vec_before == vec_after,
        "offline_tokens": d_after - d_before,
    }

    # Audit scenes
    s_toks: dict[str, int] = {}
    s_zh = s_pts = s_ver = 0
    for s in scenes:
        s_toks[s.session_id] = scene_message_tokens(s.title, s.session_date, s.summary_json.points, counter, language="en")
        if any(_HAN_RE.search(pt.text) for pt in s.summary_json.points):
            s_zh += 1
        for pt in s.summary_json.points:
            s_pts += 1
            if pt.source_turn_ids and not (set(pt.source_turn_ids) & s_inactive):
                s_ver += 1
    scene_audit = {
        "corpus_id": corpus_id,
        "scene_count": len(scenes),
        "failed_sessions": s_refresh.failed,
        "mean_tokens": mean(s_toks.values()) if s_toks else 0.0,
        "max_tokens": max(s_toks.values()) if s_toks else 0,
        "within_cap": all(v <= MAX_SCENE_TOKENS for v in s_toks.values()),
        "zh_drift_count": s_zh,
        "total_points": s_pts,
        "provenance_verified": s_ver,
        "provenance_pass_rate": s_ver / s_pts if s_pts else 0.0,
        "inactive_turn_leaks": len(s_inactive),
        "offline_tokens": s_after - s_before,
    }
    print(
        f"[v4.8 Offline | {corpus_id}] dossiers={dossier_audit['dossier_count']} ({dossier_audit['offline_tokens']:,} tok) | "
        f"scenes={scene_audit['scene_count']} mean={scene_audit['mean_tokens']:.1f} max={scene_audit['max_tokens']} "
        f"prov={scene_audit['provenance_verified']}/{scene_audit['total_points']} leaks={scene_audit['inactive_turn_leaks']} "
        f"({scene_audit['offline_tokens']:,} tok) | zero_rebuild=({turns_before==turns_after},{mems_before==mems_after},{vec_before==vec_after})",
        flush=True,
    )
    return dossier_audit, scene_audit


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
) -> None:
    authority = STATE / f"{corpus_id}_authority"
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=EverMemOSTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
        ))
        temp_dir = Path(stack.enter_context(
            TemporaryDirectory(prefix=f"memweave-v48-{corpus_id}-", ignore_cleanup_errors=True)
        )) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, authority, temp_dir, "benchmark.db", "qdrant", None)
        cfg = replace(
            public_settings(settings, temp_dir),
            retrieval_limit=8,
            enable_episode_index=False,
            enable_query_expansion=False,
            enable_weak_rerank_qe=False,
            enable_entity_graph=True,
            enable_temporal_index=True,
            enable_entity_dossiers=True,
            enable_session_scenes=True,
            enable_sufficiency_verifier=True,
        )
        disabled = DisabledCompaction()
        verifier_model = OpenAIConsolidation(client, settings.consolidation, counter, metrics, retry_transient=False)
        app = create_app(
            cfg,
            llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
            embedding=QueryEmbedding(client, settings.embedding, metrics, retry_transient=False),
            reranker=QueryReranker(client, settings.rerank, metrics, retry_transient=False),
            consolidation=disabled,
            compaction=disabled,
            query_expansion_model=verifier_model,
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
                try:
                    meter.check()
                    if meter.unresolved(target=q.ref):
                        raise ValueError(f"Unresolved exchange held for {q.ref}")
                    if q.ref not in answers_cp.cases:
                        with phase2a_op("answer", q.ref, q.text) as active:
                            row = await measure(app, q, replay, active.metrics)
                            row["context_overflow_errors"] = row["hypothesis"].count("当前输入超过上下文预算")
                            dossier_evs = [e for e in row["evidence_trace"] if e.get("stage") == "entity_dossier"]
                            sel_dos = [e for e in dossier_evs if e.get("disposition") == "selected"]
                            row["dossier_entities"] = [e["entity_key"] for e in sel_dos if e.get("entity_key")]
                            row["dossier_tokens"] = sum(e.get("dossier_tokens") or 0 for e in sel_dos)
                            row["dossier_stale_purged"] = sum(1 for e in dossier_evs if e.get("drop_reason") == "stale_dossier_purged")
                            scene_evs = [e for e in row["evidence_trace"] if e.get("stage") == "session_scene"]
                            sel_sc = [e for e in scene_evs if e.get("disposition") == "selected"]
                            row["scene_sessions"] = [e["session_id"] for e in sel_sc if e.get("session_id")]
                            row["scene_tokens"] = sum(e.get("scene_tokens") or 0 for e in sel_sc)
                            row["scene_stale_purged"] = sum(1 for e in scene_evs if e.get("drop_reason") == "stale_scene_purged")
                            suff_evs = [e for e in row["evidence_trace"] if e.get("stage") == "sufficiency_verifier"]
                            row["sufficiency_triggered"] = bool(suff_evs)
                            row["sufficiency_expanded"] = bool(suff_evs and suff_evs[0].get("expanded_queries"))
                            row["followup_plus2_selected"] = sum(
                                1 for e in row["evidence_trace"]
                                if e.get("stage") == "followup_assembly" and e.get("disposition") == "selected"
                            )
                        answers_cp.save({"question_id": q.ref, "prediction": row})
                    pred = answers_cp.cases[q.ref]["prediction"].copy()
                    with phase2a_op("judge", q.ref, q.text):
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
                    tags = []
                    if pred.get("dossier_entities"):
                        tags.append("dos:" + ",".join(pred["dossier_entities"]))
                    if pred.get("scene_sessions"):
                        tags.append(f"sc:{len(pred['scene_sessions'])}")
                    if pred.get("sufficiency_expanded"):
                        tags.append("2hop")
                    elif pred.get("sufficiency_triggered"):
                        tags.append("suff")
                    if pred.get("followup_plus2_selected"):
                        tags.append("+2")
                    tag_str = " ".join(tags) or "-"
                    print(
                        f"[v4.8 {corpus_id}] {q.ref} | ok={correct} | tok={pred['foreground_tokens']} | "
                        f"{tag_str} | {len(cases_cp.cases)}/100 | DeepSeek={meter.charged:,}/{p2a_mod.TOTAL_LIMIT:,}",
                        flush=True,
                    )
                except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                    msg = safe_error(exc)
                    findings.append({"target": q.ref, "message": msg})
                    print(f"[v4.8 {corpus_id} ERROR] {q.ref}: {msg}", flush=True)

        await asyncio.gather(*(run_one(q) for q in questions))


def _evaluate_v48_gates(stats: dict, bill: dict, protection: dict, dossier_audits: dict, scene_audits: dict) -> dict:
    s100 = stats["summary"]["all_100"]["memweave_v47"]
    s41 = stats["summary"]["conv41_50"]["memweave_v47"]
    cats = stats["categories"]
    zero_rebuild = all(
        a["turns_unchanged"] and a["memories_unchanged"] and a["vectors_sha256_match"]
        for a in dossier_audits.values()
    )
    zero_leaks = all(a["inactive_turn_leaks"] == 0 for a in dossier_audits.values()) and all(
        a["inactive_turn_leaks"] == 0 for a in scene_audits.values()
    )
    checks = {
        "all_100_judge_ge_90": s100["judge"]["correct"] >= 90 and s100["evaluated"] == 100,
        "conv41_holdout_ge_43": s41["judge"]["correct"] >= 43 and s41["evaluated"] == 50,
        "cat2_preserved_20_20": cats["2"]["arms"]["memweave_v47"]["correct"] == 20,
        "cat5_preserved_21_21": cats["5"]["arms"]["memweave_v47"]["correct"] == 21,
        "mean_chat_tokens_le_1800": s100["foreground_tokens"]["mean"] <= 1800.0,
        "ttft_p95_le_3800ms": (s100["ttft_ms"]["p95"] or 99999) <= 3800.0,
        "deepseek_within_360000": bill["deepseek_committed_tokens"] <= p2a_mod.TOTAL_LIMIT,
        "zero_obsolete_leaks": zero_leaks,
        "zero_raw_turn_reembed": zero_rebuild,
        "zero_unresolved_requests": len(bill["unresolved_requests"]) == 0,
        "protected_sha256_complete": protection["complete"],
    }
    return {
        "checks": checks,
        "passed": sum(bool(v) for v in checks.values()),
        "total": len(checks),
        "all_passed": all(checks.values()),
    }


async def run_v48(args) -> int:
    p2a_mod.CONSOLIDATION_LIMIT = int(args.offline_limit)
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
        raise ValueError(f"Protected assets changed before v4.8: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("Settings do not match frozen benchmark configuration")

    sig_input = {
        "release": "4.8.2-evermemos-step-a",
        "manifest_sha256": manifest["manifest_sha256"],
        "protection": protection_before["snapshot_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
        "total_limit": int(args.total_limit),
    }
    signature = hashlib.sha256(json.dumps(sig_input, sort_keys=True).encode()).hexdigest()

    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing v4.8 state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(STATE, signature, settings, limit=p2a_mod.TOTAL_LIMIT)
        answers_cp = CaseCheckpoint(STATE / "answers.jsonl", signature)
        cases_cp = CaseCheckpoint(STATE / "cases.jsonl", signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()
        findings: list[dict] = []

        if OFFLINE_AUDIT_FILE.is_file():
            offline = json.loads(OFFLINE_AUDIT_FILE.read_text(encoding="utf-8"))
            dossier_audits, scene_audits = offline["dossiers"], offline["scenes"]
        elif (PREV_STATE / "offline_audit.json").is_file():
            # Reuse verified zero-rebuild v4.8 scenes & dossiers (0 offline tokens spent).
            for cid in ("conv-26", "conv-41"):
                dst = STATE / f"{cid}_authority"
                if not (dst / "benchmark.db").exists():
                    await asyncio.to_thread(
                        phase4.copy_cached_corpus, PREV_STATE / f"{cid}_authority", dst, "benchmark.db", "qdrant", None,
                    )
            offline = json.loads((PREV_STATE / "offline_audit.json").read_text(encoding="utf-8"))
            dossier_audits, scene_audits = offline["dossiers"], offline["scenes"]
            atomic_json(OFFLINE_AUDIT_FILE, offline)
        else:
            dossier_audits, scene_audits = {}, {}
            for cid in ("conv-26", "conv-41"):
                d_aud, s_aud = await _run_offline_corpus(cid, settings, meter, counter, metrics)
                dossier_audits[cid] = d_aud
                scene_audits[cid] = s_aud
            atomic_json(OFFLINE_AUDIT_FILE, {"dossiers": dossier_audits, "scenes": scene_audits})

        p2a_mod.CONSOLIDATION_LIMIT = p2a_mod.TOTAL_LIMIT
        for cid in ("conv-26", "conv-41"):
            await _run_corpus_questions(
                cid, cohorts[cid], metadata_by_id, settings, meter,
                answers_cp, cases_cp, counter, metrics, findings,
            )
            sub = [cases_cp.cases[q.ref]["record"] for q in cohorts[cid] if q.ref in cases_cp.cases]
            v473_sub = [c for c in v473["cases"] if c["corpus_id"] == cid]
            print(
                f"=== [v4.8 {cid}] {sum(1 for c in sub if c['judge_correct'])}/{len(sub)} "
                f"(v4.7.3: {sum(1 for c in v473_sub if c['judge_correct'])}/{len(v473_sub)}) | "
                f"mean_tok={mean(c['foreground_tokens'] for c in sub):.1f} ===",
                flush=True,
            )

        all_q = [*cohorts["conv-26"], *cohorts["conv-41"]]
        ordered_cases = [cases_cp.cases[q.ref]["record"] for q in all_q if q.ref in cases_cp.cases]
        protection_after = capture_protection()
        bill = meter.snapshot()
        stats = build_v47_statistics(manifest, ordered_cases, v46, v451, v44)
        gates = _evaluate_v48_gates(stats, bill, protection_after, dossier_audits, scene_audits)

        payload = {
            "release": "4.8-evermemos-step-a",
            "status": "complete" if len(ordered_cases) == 100 and not findings else "partial",
            "completed": len(ordered_cases),
            "expected": 100,
            "manifest_sha256": manifest["manifest_sha256"],
            "judge_revision": phase4.JUDGE_REVISION,
            "dossier_audits": dossier_audits,
            "scene_audits": scene_audits,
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
        cats = stats["categories"]
        suff_trig = sum(1 for c in ordered_cases if c.get("sufficiency_triggered"))
        suff_exp = sum(1 for c in ordered_cases if c.get("sufficiency_expanded"))
        sc_trig = sum(1 for c in ordered_cases if c.get("scene_sessions"))
        p2_trig = sum(1 for c in ordered_cases if c.get("followup_plus2_selected"))
        print(
            f"\n=== MemWeave v4.8 (Full EverMemOS Step A) FINAL SUMMARY ===\n"
            f"All 100: {s100['judge']['correct']}/{s100['evaluated']} | "
            f"Unseen 86: {s86['judge']['correct']}/{s86['evaluated']} | "
            f"conv-26: {s26['judge']['correct']}/{s26['evaluated']} | "
            f"conv-41: {s41['judge']['correct']}/{s41['evaluated']}\n"
            f"Cats: C1={cats['1']['arms']['memweave_v47']['correct']}/21 "
            f"C2={cats['2']['arms']['memweave_v47']['correct']}/20 "
            f"C3={cats['3']['arms']['memweave_v47']['correct']}/18 "
            f"C4={cats['4']['arms']['memweave_v47']['correct']}/20 "
            f"C5={cats['5']['arms']['memweave_v47']['correct']}/21\n"
            f"Mean Chat: {s100['foreground_tokens']['mean']:.1f} tok | "
            f"TTFT P95: {s100['ttft_ms']['p95']:.1f} ms | "
            f"Scenes: {sc_trig}/100 | Suff: {suff_trig}/100 (2-hop: {suff_exp}) | +2: {p2_trig}/100\n"
            f"DeepSeek: {bill['deepseek_committed_tokens']:,}/{p2a_mod.TOTAL_LIMIT:,} | "
            f"Gates: {gates['passed']}/{gates['total']} ({'ALL PASS' if gates['all_passed'] else 'CHECK'})",
            flush=True,
        )
        return 0 if gates["all_passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline-limit", type=int, default=OFFLINE_LIMIT)
    parser.add_argument("--total-limit", type=int, default=TOTAL_LIMIT)
    return asyncio.run(run_v48(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
