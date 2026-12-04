"""Run MemWeave v4.5 on the frozen 25-question canary or 100-question sample."""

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
from eval.v4_0d_live import memweave_case, run_lock
from eval.v4_0e_live import ObservedAgent, validate_origin
from eval.v4_3_live import public_settings, safe_error
from eval.v4_4_locomo100_meter import RoutedMetrics, operation
from eval.v4_4_locomo100_sample import CACHE_PATHS, MANIFEST, load_cohorts, load_manifest
from eval.v4_4_locomo100_strategies import CONTEXT_WINDOW, OUTPUT_TOKENS, backfill, load_replay
from eval.v4_5_locomo100_meter import CANARY_LIMIT, TOTAL_LIMIT, SingleStrategyTransport, StagedMeter, prior_ledger
from eval.v4_5_locomo100_protection import STATE, atomic_json, capture_protection, sha256
from eval.v4_5_locomo100_report import build_statistics, write_report
from memweave.agent.chat import TOOL_TRANSCRIPT_COMPACTED_WARNING
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker


BASELINE = Path("eval/v4_4_locomo100_results.json")
STAGE0 = Path("eval/v4_5_locomo100_stage0.json")
OUTPUT = Path("eval/v4_5_locomo100_results.json")
REPORT = Path("eval/v4_5_locomo100_report.md")
STRATEGY = "memweave_v4"
RETRIEVAL_LIMIT = 8
PARALLEL_QUESTIONS = 3


class QueryEmbedding(OpenAIEmbedding):
    _cache_size = 0


class QueryReranker(OpenAIReranker):
    _cache_size = 0


class DisabledConsolidation:
    async def complete(self, *args, **kwargs):
        raise RuntimeError("Consolidation and compaction are disabled in this evaluation")


def load_frozen_inputs():
    manifest = load_manifest()
    frozen = json.loads(BASELINE.read_text(encoding="utf-8"))
    if frozen["manifest"] != manifest or frozen["manifest_file_sha256"] != sha256(MANIFEST):
        raise ValueError("The frozen v4.4 results and manifest disagree")
    return manifest, load_cohorts(manifest), frozen


def configuration(settings):
    return {
        "strategy": STRATEGY, "model": settings.chat.model, "chat_temperature": 0.0,
        "judge": {"model": settings.consolidation.model, "temperature": 0.0, "revision": phase4.JUDGE_REVISION},
        "rerank_model": settings.rerank.model, "embedding_model": settings.embedding.model,
        "context_window": CONTEXT_WINDOW, "max_output_tokens": OUTPUT_TOKENS, "retrieval_limit": RETRIEVAL_LIMIT,
        "canary_limit": CANARY_LIMIT, "cumulative_limit": TOTAL_LIMIT, "parallel_questions": PARALLEL_QUESTIONS,
        "enable_entity_graph": settings.enable_entity_graph, "enable_temporal_index": settings.enable_temporal_index,
        "enable_confident_direct_answer": settings.enable_confident_direct_answer,
        "readonly_max_tool_rounds": settings.readonly_max_tool_rounds,
    }


def evidence_fingerprint(settings):
    files = sorted(file for file in Path("src/memweave").rglob("*") if file.is_file() and file.suffix in {".py", ".json", ".sql"})
    items = {
        "configuration": configuration(settings), "manifest": sha256(MANIFEST), "token_encoding": settings.token_encoding,
        "sources": {file.as_posix(): sha256(file) for file in files},
        "routes": [getattr(settings, name).base_url.strip() for name in ("chat", "consolidation", "embedding", "rerank")],
    }
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


def corpus_settings(settings, path):
    return replace(
        public_settings(settings, path), retrieval_limit=RETRIEVAL_LIMIT,
        enable_confident_direct_answer=settings.enable_confident_direct_answer,
        readonly_max_tool_rounds=settings.readonly_max_tool_rounds,
    )


async def open_corpora(stack, settings, cohorts, *, llm, embedding, reranker):
    corpora = {}
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    for label, questions in cohorts.items():
        temp = Path(stack.enter_context(TemporaryDirectory(prefix=f"memweave-v45-{label}-"))) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, CACHE_PATHS[label], temp, "benchmark.db", "qdrant", None)
        disabled = DisabledConsolidation()
        app = create_app(
            corpus_settings(settings, temp), llm=llm, embedding=embedding, reranker=reranker,
            consolidation=disabled, compaction=disabled, start_worker=False, allow_explicit_writes=False,
        )
        await stack.enter_async_context(app.router.lifespan_context(app))
        corpora[label] = (app, await load_replay(app, questions[0], counter))
    return corpora


def canary_selection(manifest, frozen):
    old = {row["question_id"]: row for row in frozen["cases"] if row["strategy"] == STRATEGY}
    groups = {"old_wrong": [], "tool_rescue": [], "cat2_or_5": [], "other": []}
    for question in manifest["questions"]:
        qid = question["question_id"]
        row = old.get(qid)
        if row and row["judge_correct"] is False:
            group = "old_wrong"
        elif row and row.get("tool_call_count", 0) > 0 and set(row["evidence_ids"]).intersection(row["new_evidence_source_ids"]):
            group = "tool_rescue"
        elif row and question["category"] in {2, 5}:
            group = "cat2_or_5"
        else:
            group = "other"
        groups[group].append(qid)

    def choose(group, eligible, namespace):
        candidates = [qid for qid in groups[group] if qid in old and eligible(old[qid])]
        return min(candidates, key=lambda qid: hashlib.sha256(f"{manifest['seed']}:{namespace}:{qid}".encode()).digest())

    chosen = {"old_wrong": list(groups["old_wrong"])}
    if len(chosen["old_wrong"]) != 19:
        raise ValueError("The frozen canary must include exactly 19 prior misses")
    for group in ("tool_rescue", "other"):
        chosen[group] = [choose(group, lambda row: row["corpus_id"] == label, f"{group}:{label}") for label in CACHE_PATHS]
    chosen["cat2_or_5"] = [choose("cat2_or_5", lambda row: row["category"] == cat, f"cat:{cat}") for cat in (2, 5)]
    ids = set().union(*chosen.values())
    if len(ids) != 25 or any(old[qid]["judge_correct"] is not True for qid in ids.difference(chosen["old_wrong"])):
        raise ValueError("The frozen canary must include six previously correct controls")
    return {"question_ids": [q["question_id"] for q in manifest["questions"] if q["question_id"] in ids],
            "sample_by_stratum": chosen, "population_by_stratum": {key: len(rows) for key, rows in groups.items()}}


async def measure(app, question, replay, metrics):
    observer = ObservedAgent(app.state.chat)
    row = await memweave_case(observer, question, replay.turns, metrics, True)
    telemetry = observer.telemetry
    pre = sorted((item for item in row["evidence_trace"] if item["stage"] == "pre_rerank"), key=lambda item: item["rank"])
    if [item["rank"] for item in pre] != list(range(1, len(pre) + 1)):
        raise RuntimeError(f"Invalid pre-rerank ranks for {question.ref}")
    if (not row["hypothesis"].strip() or row["foreground_token_source"] != "provider"
            or type(row["foreground_tokens"]) is not int):
        raise RuntimeError(f"Missing answer or authoritative Chat usage for {question.ref}")
    if any(item.get("drop_reason") == "temporal_index_unavailable" for item in row["evidence_trace"]):
        raise RuntimeError(f"The temporal index fell back for {question.ref}")
    if metrics.calls["embedding"] and not any(call["successful"] for call in metrics.calls["embedding"]):
        raise RuntimeError(f"The query embedding fell back for {question.ref}")
    for cutoff in (20, 26, 32):
        ids = [item["turn_id"] for item in pre[:cutoff] if item.get("turn_id")]
        row[f"pre_rerank_recall_at_{cutoff}"] = phase4.recall(question, replay.turns, ids)
        row[f"pre_rerank_source_ids_at_{cutoff}"] = phase4.source_units(question, replay.turns, ids)
    warnings = list(telemetry.budget_warnings)
    row.update(
        pre_rerank_candidate_count=len(pre),
        pre_rerank_recall=phase4.recall(question, replay.turns, [item.get("turn_id") for item in pre]),
        rule_correct=phase4.rule_score(question, row["hypothesis"]),
        arm4_triggered=any(item["stage"] == "temporal_summary" for item in row["evidence_trace"]),
        query_mode=telemetry.query_mode, direct_answer_reason=telemetry.direct_answer_reason,
        tool_rounds=telemetry.tool_rounds, tool_calls=observer.tool_calls, tool_call_count=len(observer.tool_calls),
        search_turns_tool_calls=telemetry.multihop_tool_calls,
        injected_tool_evidence_ids=phase4.source_units(question, replay.turns, telemetry.new_evidence_turn_ids),
        budget_warnings=warnings, transcript_compaction_count=warnings.count(TOOL_TRANSCRIPT_COMPACTED_WARNING),
        provider_calls=telemetry.usage["provider_calls"],
        provider_http_attempts={route: len(metrics.calls[route]) for route in ("chat", "embedding", "rerank")},
        assembly_layer_tokens=telemetry.layers, assembly_quotas=telemetry.quotas, assembly_reserved=telemetry.reserved,
        truncated_source_ids=phase4.source_units(question, replay.turns, telemetry.truncated_turn_ids),
        added_tool_tokens=telemetry.added_tool_tokens, background_tokens=0,
        **phase4.answer_language_audit(question, row["hypothesis"]),
    )
    return row


def canary_gate(selection, rows, frozen, bill, protection):
    old = {row["question_id"]: row for row in frozen["cases"] if row["strategy"] == STRATEGY}
    canary_rows = {row["question_id"]: row for row in rows if row["question_id"] in selection["question_ids"]}
    complete = len(canary_rows) == len(selection["question_ids"])
    prior_wrong = selection["sample_by_stratum"]["old_wrong"]
    repaired = [qid for qid in prior_wrong if canary_rows.get(qid, {}).get("judge_correct") is True]
    regressed = [qid for qid, row in canary_rows.items() if old[qid]["judge_correct"] and row["judge_correct"] is False]
    observed_mean = mean(row["foreground_tokens"] for row in canary_rows.values()) if canary_rows else None
    matched_old_mean = mean(old[qid]["foreground_tokens"] for qid in canary_rows) if canary_rows else None
    projected = None
    if complete:
        projected = sum(
            selection["population_by_stratum"][stratum] * mean(canary_rows[qid]["foreground_tokens"] for qid in qids)
            for stratum, qids in selection["sample_by_stratum"].items()
        ) / sum(selection["population_by_stratum"].values())
    checks = {
        "all_25_judged": complete,
        "net_repaired_at_least_7": len(repaired) - len(regressed) >= 7,
        "regressions_at_most_1": len(regressed) <= 1,
        "canary_mean_at_least_10pct_lower": observed_mean is not None and observed_mean <= 0.9 * matched_old_mean,
        "projected_full_mean_at_most_2000": projected is not None and projected <= 2_000,
        "deepseek_within_80000": bill["cumulative_committed_tokens"] <= CANARY_LIMIT,
        "no_consolidation": bill["routes"]["consolidation"]["requests"] == 0,
        "protected_sha256_match": protection["complete"],
    }
    return {
        "passed": all(checks.values()), "checks": checks, "completed": len(canary_rows),
        "repaired_ids": repaired, "regressed_ids": regressed, "net_repairs": len(repaired) - len(regressed),
        "old_correct": sum(old[qid]["judge_correct"] for qid in canary_rows),
        "new_correct": sum(row["judge_correct"] for row in canary_rows.values()),
        "v44_mean_chat_tokens": matched_old_mean, "v45_mean_chat_tokens": observed_mean,
        "projected_full_mean_chat_tokens": projected, "bill": bill,
    }


def require_stage0(settings, protection, path=STAGE0):
    if not path.is_file():
        raise ValueError(f"Zero-DeepSeek Stage 0 receipt missing at {path.as_posix()}")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if (receipt.get("status") != "passed" or receipt.get("questions") != 100 or receipt.get("deepseek_requests") != 0
            or receipt.get("pytest", {}).get("failed") != 0 or receipt.get("protection", {}).get("complete") is not True
            or receipt["protection"].get("snapshot_sha256") != protection["snapshot_sha256"]
            or receipt.get("evidence_fingerprint") != evidence_fingerprint(settings)):
        raise ValueError("Stage 0 has no passing zero-DeepSeek receipt for the current optimized code and provider settings")
    return {"path": path.as_posix(), "sha256": sha256(path),
            "pytest": receipt.get("pytest"), "rerank": receipt.get("rerank"), "summary": receipt.get("summary")}


def live_signature(settings, protection):
    modules = [*Path("eval").glob("v4_5_locomo100*.py")]
    items = {
        "evidence": evidence_fingerprint(settings), "protection": protection["snapshot_sha256"],
        "code": {file.name: sha256(file) for file in sorted(modules) if "stage0" not in file.name and "report" not in file.name},
    }
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


class Evaluation:
    def __init__(self, root, settings, manifest, cohorts, frozen, signature, meter):
        self.root = root
        self.settings = settings
        self.manifest = manifest
        self.cohorts = cohorts
        self.frozen = frozen
        self.signature = signature
        self.meter = meter
        self.selection = canary_selection(manifest, frozen)
        self.metadata = {item["question_id"]: item for item in manifest["questions"]}
        self.answers = CaseCheckpoint(root / "answers.jsonl", signature)
        self.cases = CaseCheckpoint(root / "cases.jsonl", signature)
        self.backfills = {}
        self.errors = []

    def records(self):
        return [self.cases.cases[qid]["record"] for qid in self.metadata if qid in self.cases.cases]

    async def run_case(self, question, corpora, judge):
        qid = question.ref
        if qid in self.cases.cases or self.meter.stop_reason:
            return
        app, replay = corpora[question.corpus]
        try:
            self.meter.check()
            if self.meter.unresolved(STRATEGY, qid):
                raise ValueError("An earlier sent exchange lacks a replayable usage receipt")
            if qid not in self.answers.cases:
                with operation(STRATEGY, qid, "answer", question.text) as active:
                    row = await measure(app, question, replay, active.metrics)
                if active.replays:
                    row.update(assembly_ms=None, ttft_ms=None, wire_replays=active.replays)
                self.answers.save({"question_id": qid, "row": row})
            row = self.answers.cases[qid]["row"]
            with operation(STRATEGY, qid, "judge") as active:
                correct, _ = await phase4.judge_response(judge, question, row["hypothesis"])
            logical = f"{STRATEGY}/{qid}/judge/{active.sequence}"
            tokens = self.meter.responses.cases[logical]["tokens"]
            self.cases.save({"question_id": qid, "record": {
                **self.metadata[qid], **row, "strategy": STRATEGY, "judge_correct": correct, "judge_tokens": tokens,
            }})
            commitment = self.meter.previous_committed + self.meter.charged
            print(f"{qid} | correct={correct} | Chat={row['foreground_tokens']:,} | DeepSeek {commitment:,} committed", flush=True)
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            self.errors.append({"question_id": qid, "message": safe_error(exc)})
            print(f"{qid} | {safe_error(exc)}", flush=True)

    async def run(self, selected):
        questions = {q.ref: q for cohort in self.cohorts.values() for q in cohort}
        pending = [questions[qid] for qid in selected if qid not in self.cases.cases]
        if not pending or self.meter.stop_reason:
            return
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=SingleStrategyTransport(self.meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
            ))
            metrics = RoutedMetrics()
            corpora = await open_corpora(
                stack, self.settings, self.cohorts,
                llm=OpenAIChat(client, self.settings.chat, metrics, temperature=0.0),
                embedding=QueryEmbedding(client, self.settings.embedding, metrics, retry_transient=False),
                reranker=QueryReranker(client, self.settings.rerank, metrics, retry_transient=False),
            )
            for label, (app, replay) in corpora.items():
                self.backfills[label] = await backfill(app.state.memory, replay)
            counter = TokenCounter(self.settings.token_encoding, calibrated=True)
            judge = OpenAIConsolidation(client, self.settings.consolidation, counter, retry_transient=False)
            for start in range(0, len(pending), PARALLEL_QUESTIONS):
                blocked = len(self.meter.blocked)
                await asyncio.gather(*(self.run_case(question, corpora, judge) for question in pending[start:start + PARALLEL_QUESTIONS]))
                if self.meter.stop_reason or len(self.meter.blocked) > blocked:
                    break

    def publish(self, *, canary, selected, prior, stage0, stage1):
        rows = [row for row in self.records() if row["question_id"] in selected]
        protection = capture_protection()
        bill = self.meter.snapshot()
        if canary and (stage1 is None or not stage1["passed"]):
            stage1 = canary_gate(self.selection, rows, self.frozen, bill, protection)
            atomic_json(self.root / "canary.json", {"signature": self.signature, "gate": stage1})
        complete = len(rows)
        result = {
            "status": "complete" if complete == len(selected) else "partial", "phase": "canary" if canary else "full",
            "expected": len(selected), "completed": complete, "attempt": self.root.name, "signature": self.signature,
            "configuration": configuration(self.settings), "manifest": self.manifest, "manifest_file_sha256": sha256(MANIFEST),
            "stage0": stage0, "canary": {**self.selection, "gate": stage1}, "bill": bill, "prior_attempts": prior,
            "provider_ledger": self.meter.path.as_posix(), "protection": protection, "backfills": self.backfills,
            "original_turn_embedding_requests": 0, "errors": self.errors, "cases": rows,
            "frozen_results": {"path": BASELINE.as_posix(), "sha256": sha256(BASELINE)},
            "statistics": build_statistics(self.manifest, rows, self.frozen),
        }
        atomic_json(OUTPUT, result)
        write_report(result, REPORT)
        return result


async def main_async(args):
    settings = Settings.from_env()
    manifest, cohorts, frozen = load_frozen_inputs()
    protection = capture_protection()
    if not protection["complete"]:
        raise ValueError("A protected v4.4 asset or benchmark authority changed relative to the v4.5 task-entry snapshot")
    selection = canary_selection(manifest, frozen)
    if not args.execute and not args.report_only:
        print(json.dumps({"canary": selection, "configuration": configuration(settings), "protection": protection}, indent=2))
        return 0
    if args.execute:
        validate_origin(settings)
        if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
                or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
                or phase4.JUDGE_REVISION != "3.2" or not settings.enable_entity_graph or not settings.enable_temporal_index):
            raise ValueError("The live settings differ from the frozen models, Judge protocol or graph/temporal channels")
    stage0 = require_stage0(settings, protection, args.stage0_receipt) if args.execute else None
    signature = live_signature(settings, protection)
    root = STATE / f"attempt-{args.attempt}"
    limit = CANARY_LIMIT if args.canary else TOTAL_LIMIT
    with run_lock(STATE / "run.lock"):
        stamp = root / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing checkpoints have a different fingerprint. A changed treatment requires a new --attempt")
        elif root.exists() or args.report_only:
            raise ValueError("Existing benchmark state has no matching run signature")
        else:
            root.mkdir()
            with stamp.open("x", encoding="utf-8") as stream:
                stream.write(signature)
        receipt = root / "canary.json"
        stage1 = None
        if receipt.is_file():
            saved = json.loads(receipt.read_text(encoding="utf-8"))
            if saved["signature"] != signature:
                raise ValueError("The canary receipt does not match the treatment")
            stage1 = saved["gate"]
        if not args.canary and not (stage1 and stage1["passed"]):
            raise ValueError("Stage 2 requires the passing 25-question receipt from this attempt")
        prior = [prior_ledger(path) for path in sorted(STATE.glob("attempt-*/provider_ledger.jsonl")) if path.parent != root]
        committed = sum(item["deepseek_committed_tokens"] for item in prior)
        meter = StagedMeter(root, signature, settings, limit=limit, previous_committed=committed)
        evaluation = Evaluation(root, settings, manifest, cohorts, frozen, signature, meter)
        selected = selection["question_ids"] if args.canary else list(evaluation.metadata)
        if not args.canary and not set(selection["question_ids"]).issubset(evaluation.cases.cases):
            raise ValueError("The canary receipt has missing paid question checkpoints")
        if OUTPUT.is_file():
            current = json.loads(OUTPUT.read_text(encoding="utf-8"))
            if current.get("signature") == signature and current.get("attempt") == root.name:
                stage0 = stage0 or current.get("stage0")
                evaluation.backfills = current.get("backfills", {})
                if args.canary and current.get("phase") == "full":
                    raise ValueError("Full evaluation has started. Its report already contains the frozen canary findings")
        try:
            if args.execute:
                await evaluation.run(selected)
        finally:
            result = evaluation.publish(canary=args.canary, selected=selected, prior=prior, stage0=stage0, stage1=stage1)
        gate = result["canary"]["gate"]
        print(f"{result['phase']} {result['completed']}/{result['expected']} | canary gate {'passed' if gate['passed'] else 'held'} | "
              f"DeepSeek committed {result['bill']['cumulative_committed_tokens']:,}/{limit:,}", flush=True)
        return int(result["status"] != "complete" or not gate["passed"] or not result["protection"]["complete"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="send metered provider requests after the prior stage passes")
    mode.add_argument("--report-only", action="store_true", help="render existing checkpoint records without provider requests")
    parser.add_argument("--canary", action="store_true", help="run the frozen 25-question canary under the 80,000-token cap")
    parser.add_argument("--attempt", default="1", help="checkpoint name for an independently verified treatment revision")
    parser.add_argument("--stage0-receipt", type=Path, default=STAGE0, help="passing receipt for this particular treatment")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,23}", args.attempt):
        parser.error("invalid --attempt name")
    try:
        return asyncio.run(main_async(args))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
