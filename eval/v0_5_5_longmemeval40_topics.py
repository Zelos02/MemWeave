"""MemWeave v0.5.5: Isolated LongMemEval-S 40-Q (30-Q + 10-Q Blind Holdout) Incremental Stage 2B Topic-Scene Eval."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
from statistics import mean
from time import perf_counter

import httpx

from eval import phase4
from eval.benchmark_data import Question, load_questions
from eval.benchmark_runtime import CaseCheckpoint
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_5_locomo100_protection import BENCHMARKS, atomic_json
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
from eval.v5_0_longmemeval30 import (
    DATASET_PATH,
    MANIFEST_PATH as BASE30_MANIFEST_PATH,
    STATE_DIR as BASE30_STATE_DIR,
    STRATA_ORDER,
    _db_memory_stats,
    _route_requests,
    _route_tokens,
    build_summary_and_report,
    capture_protection,
    mcnemar_exact,
    percentile,
    wilson_ci,
)
from eval.v0_5_3_longmemeval_holdout10 import (
    HOLDOUT_MANIFEST_PATH,
    HOLDOUT_STATE_DIR,
)
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding
from memweave.schemas import Scope

STATE_DIR = BENCHMARKS / "v0_5_5_longmemeval40_state"
BASE30_FROZEN_RESULTS = Path("eval/v0_5_4_longmemeval30_results.json")
HOLDOUT10_FROZEN_RESULTS = Path("eval/v0_5_4_longmemeval_holdout10_results.json")


def _write_combined40_report(cases30: list[dict], cases10: list[dict], out_md: Path, protection: dict, bill: dict) -> None:
    def _stats(rows: list[dict]) -> dict:
        n = len(rows)
        mw_ok = sum(1 for c in rows if c["memweave"]["judge_correct"])
        nr_ok = sum(1 for c in rows if c["naive_rag"]["judge_correct"])
        wins = sum(1 for c in rows if c["memweave"]["judge_correct"] and not c["naive_rag"]["judge_correct"])
        losses = sum(1 for c in rows if not c["memweave"]["judge_correct"] and c["naive_rag"]["judge_correct"])
        r5 = [c["memweave"]["current_mode_recall_at_5"] for c in rows if c["memweave"].get("current_mode_recall_at_5") is not None]
        inj = [c["memweave"]["injection_hit_rate"] for c in rows if c["memweave"].get("injection_hit_rate") is not None]
        chat = mean(c["memweave"]["foreground_tokens"] for c in rows) if rows else 0.0
        ttft_p95 = percentile([c["memweave"]["ttft_ms"] for c in rows if c["memweave"].get("ttft_ms") is not None], 0.95)
        leaks = sum(int(c["memweave"].get("obsolete_leaks", 0)) for c in rows)
        topic_tok = mean(int(c.get("offline_costs", {}).get("topic_scene_tokens", 0)) for c in rows) if rows else 0.0
        return {
            "n": n, "mw_ok": mw_ok, "nr_ok": nr_ok,
            "mw_ci": wilson_ci(mw_ok, n), "nr_ci": wilson_ci(nr_ok, n),
            "wins": wins, "losses": losses, "p": mcnemar_exact(wins, losses),
            "r5": mean(r5) if r5 else 0.0, "inj": mean(inj) if inj else 0.0,
            "chat": chat, "ttft_p95": ttft_p95, "leaks": leaks, "topic_tok": topic_tok,
        }

    all40 = [*cases30, *cases10]
    s30, s10, s40 = _stats(cases30), _stats(cases10), _stats(all40)
    lines = [
        "# MemWeave v0.5.5 · LongMemEval-S 40 题增量评测报告（Stage 2A 意图深度 + Stage 2B 跨会话主题 MemScenes）",
        "",
        f"- 隔离状态目录：`{STATE_DIR.as_posix()}`（从冻结 `v5_0_longmemeval30_state` 与 `v0_5_3_longmemeval_holdout10_state` 只读克隆，0 原始轮次重嵌，0 全量重巩固）",
        f"- Judge: frozen **v3.2** | 历史资产 SHA-256：**{'PASS' if protection['complete'] else 'FAIL'}** | DeepSeek 实报：**{bill['deepseek_committed_tokens']:,} Token**",
        "",
        "## 一、30 题主测 + 10 题未知盲测 + 40 题合并汇总",
        "",
        "| 子集 | 题数 | MemWeave v0.5.5 (Wilson 95% CI) | Naive-RAG (Wilson 95% CI) | 净差 | 配对胜负 | McNemar p | R@5 | 注入命中 | 均题 Chat Tok | TTFT P95 ms | 均题 Topic Tok | 淘汰值泄露 |",
        "| :--- | ---: | :--- | :--- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| 30 题主测 | {s30['n']} | **{s30['mw_ok']}/{s30['n']} ({100*s30['mw_ok']/s30['n']:.1f}%, {100*s30['mw_ci'][0]:.1f}%–{100*s30['mw_ci'][1]:.1f}%)** | {s30['nr_ok']}/{s30['n']} ({100*s30['nr_ok']/s30['n']:.1f}%, {100*s30['nr_ci'][0]:.1f}%–{100*s30['nr_ci'][1]:.1f}%) | **{100*(s30['mw_ok']-s30['nr_ok'])/s30['n']:+.1f}pp** | {s30['wins']}–{s30['losses']} | {s30['p']:.4f} | {100*s30['r5']:.1f}% | {100*s30['inj']:.1f}% | {s30['chat']:,.1f} | {s30['ttft_p95']:,.1f} | {s30['topic_tok']:,.1f} | **{s30['leaks']}** |",
        f"| **10 题盲测留出集** | {s10['n']} | **{s10['mw_ok']}/{s10['n']} ({100*s10['mw_ok']/s10['n']:.1f}%, {100*s10['mw_ci'][0]:.1f}%–{100*s10['mw_ci'][1]:.1f}%)** | {s10['nr_ok']}/{s10['n']} ({100*s10['nr_ok']/s10['n']:.1f}%, {100*s10['nr_ci'][0]:.1f}%–{100*s10['nr_ci'][1]:.1f}%) | **{100*(s10['mw_ok']-s10['nr_ok'])/s10['n']:+.1f}pp** | {s10['wins']}–{s10['losses']} | {s10['p']:.4f} | {100*s10['r5']:.1f}% | {100*s10['inj']:.1f}% | {s10['chat']:,.1f} | {s10['ttft_p95']:,.1f} | {s10['topic_tok']:,.1f} | **{s10['leaks']}** |",
        f"| **合并全量 40 题** | {s40['n']} | **{s40['mw_ok']}/{s40['n']} ({100*s40['mw_ok']/s40['n']:.1f}%, {100*s40['mw_ci'][0]:.1f}%–{100*s40['mw_ci'][1]:.1f}%)** | {s40['nr_ok']}/{s40['n']} ({100*s40['nr_ok']/s40['n']:.1f}%, {100*s40['nr_ci'][0]:.1f}%–{100*s40['nr_ci'][1]:.1f}%) | **{100*(s40['mw_ok']-s40['nr_ok'])/s40['n']:+.1f}pp** | **{s40['wins']}–{s40['losses']}** | **{s40['p']:.4f}** | **{100*s40['r5']:.1f}%** | **{100*s40['inj']:.1f}%** | {s40['chat']:,.1f} | {s40['ttft_p95']:,.1f} | {s40['topic_tok']:,.1f} | **{s40['leaks']}** |",
        "",
        "## 二、40 题七大任务分层准确率汇总",
        "",
        "| 分层任务 | 题数 | MemWeave v0.5.5 | Naive-RAG | 净差 | 均题 Chat Token |",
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
            f"| {stratum} | {len(sub)} | **{mw_c}/{len(sub)} ({100*mw_c/len(sub):.0f}%)** | "
            f"{nr_c}/{len(sub)} ({100*nr_c/len(sub):.0f}%) | {100*(mw_c-nr_c)/len(sub):+.0f}pp | {avg_tok:,.1f} |"
        )

    missed = [c for c in all40 if not c["memweave"]["judge_correct"]]
    if missed:
        lines.extend(["", "## 三、错题诊断", ""])
        for c in missed:
            mw = c["memweave"]
            lines.extend([
                f"### `{c['question_id']}` ({c['task']})",
                f"- **Question**: {c['question']}",
                f"- **Gold**: `{c['answer']}`",
                f"- **MemWeave** (tok={mw['foreground_tokens']}, inj={mw.get('injection_hit_rate')}): {mw['hypothesis'][:400]}",
                "",
            ])
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _eval_one(
    question: Question,
    src_corpus_dir: Path,
    frozen_nr: dict,
    index: int,
    total: int,
    state: Path,
    settings: Settings,
    meter: Phase2aMeter,
    counter: TokenCounter,
    metrics: RoutedMetrics,
    *,
    budget_limit: int,
) -> dict:
    qid = question.ref
    corpus_dir = state / "corpora" / qid
    if not (corpus_dir / "storage.sqlite").is_file():
        if corpus_dir.exists():
            shutil.rmtree(corpus_dir)
        shutil.copytree(src_corpus_dir, corpus_dir)
    db_path = corpus_dir / "storage.sqlite"
    qdrant_path = corpus_dir / "qdrant"
    topic_done_marker = corpus_dir / ".topics_v055_done"
    cost_cache_path = corpus_dir / "offline_costs.json"
    offline_costs = json.loads(cost_cache_path.read_text(encoding="utf-8")) if cost_cache_path.is_file() else {}

    scope = Scope(
        tenant_id="benchmark", user_id="longmemeval", project_id="longmemeval-s",
        task_id=f"lme-{qid}", session_id="init",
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
            enable_session_scenes=True,
            enable_confident_direct_answer=True,
            retrieval_limit=8,
            readonly_max_tool_rounds=1,
        )
        writer = OpenAIConsolidation(
            client, settings.consolidation, counter, metrics, retry_transient=True, batch_output_tokens=4096,
        )
        chat_model = OpenAIChat(client, settings.chat, metrics, temperature=0.0)
        judge_model = OpenAIConsolidation(client, settings.consolidation, counter, metrics, retry_transient=True)
        embedder = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=True)
        reranker = QueryReranker(client, settings.rerank, metrics, retry_transient=True)
        app = create_app(
            cfg,
            llm=chat_model,
            embedding=embedder,
            consolidation=writer,
            compaction=DisabledCompaction(),
            reranker=reranker,
            start_worker=False,
            allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))
        # Guard raw-turn vectors strictly: zero raw-turn re-embed!
        app.state.memory.vectors.upsert_turns = lambda _: (_ for _ in ()).throw(
            RuntimeError("Forbidden raw-turn upsert during incremental topic scene refresh")
        )

        corpus = await phase4.replay(
            question, scope, app.state.memory.repo, counter, reuse=True, enqueue_consolidation=False,
        )

        # Incremental Stage 2B Topic MemScenes
        topic_count = 0
        if not topic_done_marker.is_file():
            t_before = _route_tokens(meter, "consolidation")
            t_req_before = _route_requests(meter, "consolidation")
            with phase2a_op("consolidation", f"topic_{qid}") as active:
                active.sequence = max(
                    (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                     if s["phase"] == "consolidation" and s["target"] == f"topic_{qid}"),
                    default=0,
                )
                rep = await app.state.consolidation.refresh_topic_scenes(scope, min_sessions=3, max_topics=8, embed=True)
                topic_count = len(rep.refreshed)
            offline_costs["topic_scene_tokens"] = _route_tokens(meter, "consolidation") - t_before
            offline_costs["topic_scene_requests"] = _route_requests(meter, "consolidation") - t_req_before
            offline_costs["topic_scene_count"] = topic_count
            atomic_json(cost_cache_path, offline_costs)
            topic_done_marker.write_text("ok", encoding="utf-8")
        else:
            topic_count = int(offline_costs.get("topic_scene_count", 0))

        # Online Answer
        app.state.memory.embedding = QueryEmbedding(client, settings.embedding, metrics, retry_transient=True)
        qa_scope = scope.model_copy(update={"session_id": f"qa-{qid}"})
        prompt = phase4.answer_prompt(question)
        chat_before = _route_tokens(meter, "chat")
        with phase2a_op("answer", f"mw_{qid}", question=question.text) as active:
            active.sequence = max(
                (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                 if s["phase"] == "answer" and s["target"] == f"mw_{qid}"),
                default=0,
            )
            mw_pred, _history_budget = await phase4.memweave_answer(app.state.chat, question, qa_scope, corpus, prompt)
            mw_chat_tokens = _route_tokens(meter, "chat") - chat_before
            if mw_chat_tokens > 0:
                mw_pred["foreground_tokens"] = mw_chat_tokens
                mw_pred["foreground_token_source"] = "provider"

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

    db_stats = _db_memory_stats(db_path)
    elapsed_s = round(perf_counter() - t0, 1)
    cons_tok = int(offline_costs.get("consolidation_tokens", 0))
    doss_tok = int(offline_costs.get("dossier_tokens", 0))
    scn_tok = int(offline_costs.get("scene_tokens", 0))
    top_tok = int(offline_costs.get("topic_scene_tokens", 0))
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
        "elapsed_s": elapsed_s,
        "db_stats": db_stats,
        "offline_costs": {
            "consolidation_tokens": cons_tok,
            "consolidation_requests": int(offline_costs.get("consolidation_requests", 0)),
            "dossier_tokens": doss_tok,
            "dossier_requests": int(offline_costs.get("dossier_requests", 0)),
            "scene_tokens": scn_tok,
            "scene_requests": int(offline_costs.get("scene_requests", 0)),
            "topic_scene_tokens": top_tok,
            "topic_scene_requests": int(offline_costs.get("topic_scene_requests", 0)),
            "topic_scene_count": topic_count,
            "turn_embedding_tokens": int(offline_costs.get("turn_embedding_tokens", 0)),
            "offline_deepseek_tokens": cons_tok + doss_tok + scn_tok + top_tok,
        },
        "memweave": mw_pred,
        "naive_rag": frozen_nr,
    }
    snap = meter.snapshot()
    scns = [ev.get("session_id") for ev in mw_pred.get("evidence_trace", []) if ev.get("stage") == "session_scene" and ev.get("disposition") == "selected"]
    print(
        f"[v0.5.5 LME {index:02d}/{total:02d}] {qid} ({question.task:24s}) | "
        f"MW={'PASS' if mw_ok else 'FAIL'} NR={'PASS' if frozen_nr['judge_correct'] else 'FAIL'} | "
        f"chat={mw_pred['foreground_tokens']:,} topic={top_tok:,} ({topic_count}) | "
        f"scn={','.join(scns) or '-'} | leak={obsolete_leaks} | {elapsed_s}s | "
        f"DS={snap['deepseek_committed_tokens']:,}/{budget_limit:,}",
        flush=True,
    )
    return record


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--budget-limit", type=int, default=1_200_000)
    args = parser.parse_args()

    m30 = json.loads(BASE30_MANIFEST_PATH.read_text(encoding="utf-8"))
    m10 = json.loads(HOLDOUT_MANIFEST_PATH.read_text(encoding="utf-8"))
    r30_frozen = json.loads(BASE30_FROZEN_RESULTS.read_text(encoding="utf-8"))
    r10_frozen = json.loads(HOLDOUT10_FROZEN_RESULTS.read_text(encoding="utf-8"))
    nr_by_qid = {c["question_id"]: c["naive_rag"] for c in [*r30_frozen["cases"], *r10_frozen["cases"]]}

    state = STATE_DIR
    protection_before = capture_protection(state)
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before v0.5.5 LME40 run: {protection_before}")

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
        "release": "v0.5.5-longmemeval40-topics",
        "m30": m30["manifest_sha256"],
        "m10": m10["manifest_sha256"],
        "model": settings.chat.model,
        "rerank": settings.rerank.model,
        "embedding": settings.embedding.model,
    }
    signature = hashlib.sha256(json.dumps(sig_input, sort_keys=True).encode("utf-8")).hexdigest()
    all_questions = {q.ref: q for q in load_questions(DATASET_PATH, "longmemeval")}

    plan = [
        *((item["question_id"], BASE30_STATE_DIR / "corpora" / item["question_id"], "main30") for item in m30["items"]),
        *((item["question_id"], HOLDOUT_STATE_DIR / "corpora" / item["question_id"], "holdout10") for item in m10["items"]),
    ]

    state.mkdir(parents=True, exist_ok=True)
    with run_lock(state / "run.lock"):
        meter = Phase2aMeter(state, signature, settings, limit=int(args.budget_limit))
        cases_cp = CaseCheckpoint(state / "cases.jsonl", signature)
        counter = TokenCounter(calibrated=True)
        metrics = RoutedMetrics()

        for idx, (qid, src_dir, _split) in enumerate(plan, start=1):
            if qid in cases_cp.cases:
                rec = cases_cp.cases[qid]["record"]
                print(
                    f"[v0.5.5 LME {idx:02d}/{len(plan):02d}] {qid} ({rec['task']:24s}) | "
                    f"MW={'PASS' if rec['memweave']['judge_correct'] else 'FAIL'} (resumed)",
                    flush=True,
                )
                continue
            rec = await _eval_one(
                all_questions[qid], src_dir, nr_by_qid[qid], idx, len(plan),
                state, settings, meter, counter, metrics, budget_limit=int(args.budget_limit),
            )
            cases_cp.save({"question_id": qid, "record": rec})

        cases30 = [cases_cp.cases[item["question_id"]]["record"] for item in m30["items"]]
        cases10 = [cases_cp.cases[item["question_id"]]["record"] for item in m10["items"]]
        protection_after = capture_protection(state)
        bill = meter.snapshot()

        s30, md30 = build_summary_and_report(
            m30, cases30, bill, protection_after, 2, int(args.budget_limit), [], version_label="v0.5.5",
        )
        atomic_json(Path("eval/v0_5_5_longmemeval30_results.json"), {
            "release": "v0.5.5-longmemeval30", "status": "complete", "completed": len(cases30),
            "expected": 30, "manifest_sha256": m30["manifest_sha256"], "judge_revision": phase4.JUDGE_REVISION,
            "summary": s30, "bill": bill, "protection": protection_after, "cases": cases30,
        })
        Path("eval/v0_5_5_longmemeval30_report.md").write_text(md30, encoding="utf-8")

        s10, md10 = build_summary_and_report(
            m10, cases10, bill, protection_after, 1, int(args.budget_limit), [], version_label="v0.5.5",
        )
        atomic_json(Path("eval/v0_5_5_longmemeval_holdout10_results.json"), {
            "release": "v0.5.5-longmemeval-holdout10", "status": "complete", "completed": len(cases10),
            "expected": 10, "manifest_sha256": m10["manifest_sha256"], "judge_revision": phase4.JUDGE_REVISION,
            "summary": s10, "bill": bill, "protection": protection_after, "cases": cases10,
        })
        Path("eval/v0_5_5_longmemeval_holdout10_report.md").write_text(md10, encoding="utf-8")

        out40 = Path("eval/v0_5_5_longmemeval40_report.md")
        _write_combined40_report(cases30, cases10, out40, protection_after, bill)

        all40 = [*cases30, *cases10]
        mw40 = sum(1 for c in all40 if c["memweave"]["judge_correct"])
        mw30 = sum(1 for c in cases30 if c["memweave"]["judge_correct"])
        mw10 = sum(1 for c in cases10 if c["memweave"]["judge_correct"])
        leaks = sum(int(c["memweave"].get("obsolete_leaks", 0)) for c in all40)
        print(
            f"\n=== v0.5.5 LongMemEval-S 40-Q FINAL SUMMARY ===\n"
            f"Combined 40-Q: {mw40}/40 ({100*mw40/40:.1f}%) | 30-Q: {mw30}/30 ({100*mw30/30:.1f}%) | 10-Q Blind Holdout: {mw10}/10 ({100*mw10/10:.1f}%)\n"
            f"Obsolete leaks: {leaks} | Protection SHA-256: {protection_after['complete']} | DeepSeek: {bill['deepseek_committed_tokens']:,}\n"
            f"Report: {out40}",
            flush=True,
        )
        return 0 if protection_after["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
