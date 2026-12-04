"""Gate-checked live cost validation on synthetic QA and eight frozen LoCoMo sessions."""

import argparse
import asyncio
import json
import shutil
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir, mkdtemp

import httpx

from eval import phase4, qa_cross_domain, qa_live
from eval.benchmark_data import load_questions
from eval.benchmark_runtime import BenchmarkStopped
from eval.phase4_diagnose import LexicalMemoryService
from eval.qa_v3_3_1 import DEEPSEEK_HOST, REJECTED_BEFORE_GENERATION
from eval.v3_3_replay import case_scope
from eval.v4_0d_budget import Budget, BudgetedTransport
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_2_simulator import load_archive, prefix_billing
from eval.v4_holdout_manifest import file_hash
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIConsolidation, OpenAIEmbedding
from memweave.storage.sqlite_store import SQLiteRepository


LIMIT = 100_000
EVAL = Path("eval")
DATA = Path("data/benchmarks")
RESULT = EVAL / "v4_2_results.json"
STATE = DATA / "v4_2_live_state"
SCOPE_NAME = "locomo|conv-41"
AUTHORITY = DATA / "replay-cache-locomo-conv41" / phase4.identifier(SCOPE_NAME) / "benchmark.db"
HISTORIC_LEDGERS = [DATA / f"{version}_live_state" / "provider_ledger.jsonl" for version in ("v4_0d", "v4_0e")]
GATES = {"quality_and_safety", "cost_simulation", "dual_backend_and_integrity", "fixture_and_fake_qa"}
_OPERATIONS = ContextVar("v42_consolidation_operation", default=None)
QA_STAGE = "qa_cross_domain"
REPLAY_STAGE = "conv-41-first8"
STAGE2_WORK_PREFIX = "memweave-v42-conv41-"
DEEPSEEK_FRAMING_MARGIN = 1_024


class StageBudget(Budget):
    def _apply(self, row):
        super()._apply(row)
        if row.get("status") in REJECTED_BEFORE_GENERATION and row.get("tokens") is None:
            # A client cannot prove what a provider billed if it returned no usage.
            self.charged += self.started[row["id"]]["reserve"]
        if self.charged > LIMIT:
            self.stop_reason = "DeepSeek reported usage beyond the v4.2 hard budget"

    def admit(self, stage, route, reserve):
        self.check()
        if reserve:
            reserve += DEEPSEEK_FRAMING_MARGIN
        if self.charged + reserve > LIMIT:
            self._append({"stop": "DeepSeek budget cannot reserve the next request under the 100,000-token cap"})
            self.check()
        key = len(self.started) + 1
        operation = _OPERATIONS.get() if route == "consolidation" else None
        self._append({"id": key, "stage": stage, "route": route, "reserve": reserve, "operation": operation})
        return key

    def snapshot(self, stage=None):
        result = {**super().snapshot(stage), "limit": LIMIT}
        for key, row in self.finished.items():
            start = self.started[key]
            if stage is not None and stage != start["stage"]:
                continue
            if row["status"] in REJECTED_BEFORE_GENERATION and row["tokens"] is None:
                route = result["routes"][start["route"]]
                route["unreported_requests"] += 1
                route["unreported_deepseek_reserve"] += start["reserve"]
        return result

    def transport(self, stage, *, judge=False, inner=None):
        return CheckedTransport(self, stage, judge, inner or httpx.AsyncHTTPTransport())

    def operations(self, stage):
        by_operation = {}
        for key, start in self.started.items():
            if start["stage"] != stage or start["route"] != "consolidation":
                continue
            method = start.get("operation") or "unclassified"
            row = by_operation.setdefault(method, {"attempts": 0, "reported_calls": 0, "reported_tokens": 0})
            row["attempts"] += 1
            settlement = self.finished.get(key, {})
            if settlement.get("tokens") is not None:
                row["reported_calls"] += 1
                row["reported_tokens"] += settlement["tokens"]
        return by_operation


class CheckedTransport(BudgetedTransport):
    async def handle_async_request(self, request):
        self.budget.check()
        if request.url.host == DEEPSEEK_HOST:
            payload = json.loads(await request.aread())
            output = payload.get("max_tokens")
            if (request.method != "POST" or not request.url.path.rstrip("/").endswith("/chat/completions")
                    or payload.get("thinking") != {"type": "disabled"} or type(output) is not int or output <= 0):
                raise ValueError("Unrecognized DeepSeek request or missing explicit output/thinking limit")
        return await super().handle_async_request(request)


class TracedConsolidation(OpenAIConsolidation):
    async def complete(self, messages, *, operation, temperature=None):
        tag = _OPERATIONS.set(operation)
        try:
            return await super().complete(messages, operation=operation, temperature=temperature)
        finally:
            _OPERATIONS.reset(tag)


def require_stage1(report):
    stage = report.get("stage1", {})
    gates = stage.get("gates", {})
    requests = stage.get("provider_requests")
    if set(gates) != GATES or set(gates.values()) != {"PASS"} or type(requests) is not int or requests != 0:
        raise ValueError(f"Stage 2 requires four PASS results and zero Stage 1 provider requests. Recorded gates: {gates}")
    return stage


def replay_inputs():
    manifest = json.loads((EVAL / "v4_holdout_manifest.json").read_text(encoding="utf-8"))
    source = manifest["source_datasets"]["locomo"]
    dataset = DATA / source["file"]
    if file_hash(dataset) != source["sha256"]:
        raise ValueError("The frozen LoCoMo original differs from its manifest digest")
    questions = [q for q in load_questions(dataset, "locomo") if q.corpus == "conv-41"]
    holdout = next(blob for blob in manifest["benchmarks"]["locomo"]["corpora"] if blob["corpus_id"] == "conv-41")
    frozen_ids = {row["question_id"] for row in holdout["questions"]}
    if not questions or len(frozen_ids) != 15 or not frozen_ids.issubset({q.ref for q in questions}):
        raise ValueError("The conv-41 holdout corpus differs from its frozen manifest")
    first = questions[0]
    sessions = first.sessions[:8]
    if len(sessions) != 8:
        raise ValueError("The historical eight-session prefix is unavailable")
    source_ids = {message.ref for session in sessions for message in session.messages}
    eligible = [q for q in questions if q.ref in frozen_ids and q.evidence_unit == "turn" and q.evidence
                and set(q.evidence).issubset(source_ids)]
    if not eligible:
        raise ValueError("No frozen holdout question has complete evidence in the eight-session prefix")
    return replace(first, sessions=sessions), eligible


@contextmanager
def authority_clone():
    with TemporaryDirectory(prefix="memweave-v42-authority-") as directory:
        clone = Path(directory).resolve() / AUTHORITY.name
        shutil.copyfile(AUTHORITY, clone)
        journal = AUTHORITY.with_name(AUTHORITY.name + "-wal")
        if journal.is_file():
            shutil.copyfile(journal, clone.with_name(clone.name + "-wal"))
        yield clone


def snapshot_rows(path, question):
    scope = case_scope(question)
    task = (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id)
    sessions = ["source-" + phase4.identifier(session.ref) for session in question.sessions]
    placeholders = ", ".join("?" for _ in sessions)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        jobs = conn.execute(
            f"""SELECT j.*, t.session_id FROM consolidation_jobs j JOIN turns t ON t.turn_seq = j.source_turn_seq
                WHERE t.tenant_id = ? AND t.user_id = ? AND t.project_id = ? AND t.task_id = ?
                  AND t.session_id IN ({placeholders}) ORDER BY t.turn_seq""", (*task, *sessions),
        ).fetchall()
        expected = [sid for session, sid in zip(question.sessions, sessions, strict=True) for _ in session.messages]
        if [job["session_id"] for job in jobs] != expected:
            raise ValueError("The order or size of the eight replay sessions differs from the immutable corpus")
        sources = [job["source_turn_seq"] for job in jobs]
        placeholders = ", ".join("?" for _ in sources)
        audits = conn.execute(f"""SELECT action, created_at FROM memory_audit_logs
                                  WHERE source_turn_seq IN ({placeholders}) ORDER BY created_at""", sources).fetchall()
        cutoff = audits[-1]["created_at"] if audits else None
        active = 0
        if cutoff is not None:
            active = conn.execute(f"""SELECT COUNT(*) FROM memories m
                WHERE m.scope_tenant_id = ? AND m.scope_user_id = ? AND m.scope_project_id = ? AND m.scope_task_id = ?
                  AND m.source_turn_seq IN ({placeholders}) AND NOT m.is_tombstone
                  AND m.valid_from <= ? AND (m.valid_to IS NULL OR ? < m.valid_to)""", (*task, *sources, cutoff, cutoff)).fetchone()[0]
    by_session = []
    for session, sid in zip(question.sessions, sessions, strict=True):
        members = [job for job in jobs if job["session_id"] == sid]
        by_session.append({"session": session.ref, "turns": len(members), "states": dict(Counter(job["status"] for job in members)),
                           "prompt_tokens": sum(job["prompt_tokens"] for job in members),
                           "output_tokens": sum(job["output_tokens"] for job in members),
                           "extraction_ledger_jobs": sum(job["extraction_usage_attempt"] > 0 for job in members)})
    return {"sessions": by_session, "turns": len(jobs), "states": dict(Counter(job["status"] for job in jobs)),
            "attempt_counts": dict(Counter(job["attempts"] for job in jobs)), "active_memories": active,
            "audit_actions": dict(Counter(row["action"] for row in audits)),
            "local_ledger_prompt_tokens": sum(job["prompt_tokens"] for job in jobs),
            "local_ledger_output_tokens": sum(job["output_tokens"] for job in jobs),
            "transaction_cutoff": cutoff, "before_seq": max(sources) + 1}


def historical_billing(snapshot):
    verified = prefix_billing(load_archive(DATA), len(snapshot["sessions"]))
    for session, receipts in zip(snapshot["sessions"], verified["by_session"], strict=True):
        fields = ("turns", "prompt_tokens", "output_tokens")
        if (receipts["session_id"] != "source-" + phase4.identifier(session["session"])
                or any(session[key] != receipts[key] for key in fields)
                or session["extraction_ledger_jobs"] != receipts["extract_calls"]):
            raise ValueError("The historical provider receipts do not reconcile the exact eight-session outbox")
        session.update(provider_tokens=receipts["total_tokens"], provider_calls=receipts["total_calls"],
                       extract_calls=receipts["extract_calls"], extract_tokens=receipts["extract_tokens"],
                       decide_calls=receipts["decision_calls"], decide_tokens=receipts["decision_tokens"])
    return {"provider_tokens": verified["total_tokens"], "provider_calls": verified["total_calls"],
            "extract_calls": verified["extract_calls"], "extract_tokens": verified["extract_tokens"],
            "decide_calls": verified["decision_calls"], "decide_tokens": verified["decision_tokens"],
            "sources": [path.as_posix() for path in HISTORIC_LEDGERS],
            "basis": "Chronological HTTP settlements are matched to individual outbox jobs. Each extraction is "
                     "independently marked on its first informative job. Historical replay disabled compaction."}


async def lexical_recall(repo, seed, questions, snapshot, counter, retrieval_limit):
    corpus = await phase4.replay(seed, case_scope(seed), repo, counter, reuse=True, enqueue_consolidation=False)
    service = LexicalMemoryService(repo, None, None)
    cutoff = snapshot["transaction_cutoff"]
    rows = []
    for q in questions:
        scope = case_scope(q)
        trace = []
        ranked, *_ = await service.search_joint(
            scope, q.text, mode="as_of" if cutoff else "current", as_of=datetime.fromisoformat(cutoff) if cutoff else None,
            before_seq=snapshot["before_seq"], exclude_turn_ids=set(), limit=retrieval_limit,
            has_memories=bool(snapshot["active_memories"]), has_history=True, trace=trace,
        )
        pre = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
        primary = [item.turn_id for item in ranked[:5]]
        pairs = [key for item in ranked[:5] for key in (item.turn_id, item.paired_turn_id) if key]
        rows.append({"question_id": q.ref, "gold": list(q.evidence),
                     "pre_rerank_r20": phase4.recall(q, corpus, [item.turn_id for item in pre]),
                     "primary_r5": phase4.recall(q, corpus, primary), "paired_r5": phase4.recall(q, corpus, pairs)})
    return rows


async def preflight(report):
    stage1 = require_stage1(report)
    settings = Settings.from_env()
    validate_origin(settings)
    if settings.chat.thinking != "disabled" or settings.consolidation.thinking != "disabled":
        raise ValueError("Both DeepSeek routes must explicitly disable thinking for this bounded run")
    seed, questions = replay_inputs()
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    with authority_clone() as clone:
        historic = snapshot_rows(clone, seed)
        if historic["states"] != {"done": historic["turns"]} or historic["attempt_counts"] != {1: historic["turns"]}:
            raise ValueError("The frozen historical prefix contains unfinished or retried jobs")
        historic["billing"] = historical_billing(historic)
        repo = SQLiteRepository(clone)
        try:
            repo.initialize()
            historic["lexical_recall"] = await lexical_recall(repo, seed, questions, historic, counter, settings.retrieval_limit)
        finally:
            repo.close()
    qa_reference = []
    for number in (1, 2, 3):
        path = EVAL / f"qa_cross_domain_results_v3_4_run{number}.json"
        runs = json.loads(path.read_text(encoding="utf-8"))
        routes = runs["provider_routes"]
        qa_reference.append({"report": path.as_posix(), "chat": routes["chat"]["usage"]["total_tokens"],
                             "consolidation": routes["consolidation"]["usage"]["total_tokens"]})
    projection = max(row["chat"] + row["consolidation"] for row in qa_reference) + historic["billing"]["provider_tokens"] * 0.55
    if projection > LIMIT:
        raise ValueError(f"Historical complete-QA cost plus the 45% replay target projects {projection:.0f}, above budget")
    gate_digest = phase4.identifier(json.dumps(stage1, sort_keys=True))
    signature = phase4.identifier(json.dumps({
        "revision": "v4.2-live.1", "stage1": gate_digest, "limit": LIMIT,
        "authority_db": file_hash(AUTHORITY), "historical_ledgers": [file_hash(path) for path in HISTORIC_LEDGERS],
        "sessions": [session.ref for session in seed.sessions], "qa_reports": qa_reference,
        "routes": [[route.base_url, route.model, route.thinking] for route in
                   (settings.chat, settings.consolidation, settings.embedding, settings.rerank)],
        "settings": [settings.max_tokens, settings.output_tokens, settings.recent_turns,
                     settings.retrieval_limit, settings.token_encoding],
    }, sort_keys=True))
    return settings, seed, questions, historic, qa_reference, projection, signature, gate_digest


async def cross_domain(settings, budget):
    error = None
    qa_settings = replace(settings, enable_entity_graph=False, enable_temporal_index=False)
    with TemporaryDirectory(prefix="memweave-v42-qa-") as directory:
        runner = qa_cross_domain.CrossDomainAcceptance(qa_settings, Path(directory), None,
            provider_transport=lambda: budget.transport(QA_STAGE))
        try:
            budget.check()
            await runner.run()
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            error = budget.stop_reason or type(exc).__name__
        completed = len(runner.cases)
        passed = sum(case["status"] == "PASS" for case in runner.cases)
        by_case = {case["id"]: case["status"] for case in runner.cases}
        return {"expected": len(qa_cross_domain.CASE_IDS), "completed": completed, "passed": passed,
                "complete": completed == len(qa_cross_domain.CASE_IDS) and error is None,
                "commitment_version_chain_a2_c2": {key: by_case.get(key) for key in ("A2", "C2")},
                "error": error, "cases": runner.cases, "bill": budget.snapshot(QA_STAGE)}


def work_path():
    marker = STATE / "replay_workspace.json"
    if marker.exists():
        path = Path(json.loads(marker.read_text(encoding="utf-8"))["path"]).resolve()
    else:
        path = Path(mkdtemp(prefix=STAGE2_WORK_PREFIX)).resolve()
        qa_live.write_report(marker, {"path": str(path)})
    if path.parent != Path(gettempdir()).resolve() or not path.name.startswith(STAGE2_WORK_PREFIX) or not path.is_dir():
        raise ValueError("The replay workspace is missing or outside its dedicated temporary directory")
    return path


def quote_checks(trace):
    passed = sum(row["stage"] == "extract_stance" for row in trace)
    failed = sum(row["stage"] == "extract_filter" and row.get("reason") == "quote_supports" for row in trace)
    return {"passed": passed, "failed": failed, "checked": passed + failed}


async def replay_conv41(settings, seed, questions, historic, budget):
    path = work_path()
    database = path / "benchmark.db"
    reuse = database.exists()
    trace_path = path / "quote_checks.json"
    per_session_checks = json.loads(trace_path.read_text(encoding="utf-8")) if trace_path.exists() else {}
    benchmark = Settings(mode="openai", sqlite_path=database, qdrant_path=path / "qdrant",
                         max_tokens=4096, output_tokens=640, auto_consolidate=False, batch_max_turns=16,
                         retrieval_limit=settings.retrieval_limit, chat=settings.chat, consolidation=settings.consolidation,
                         embedding=settings.embedding, rerank=settings.rerank, token_encoding=settings.token_encoding)
    counter = TokenCounter(benchmark.token_encoding, calibrated=True)
    error, live, scores = None, None, []
    async with httpx.AsyncClient(transport=budget.transport(REPLAY_STAGE), timeout=90) as client:
        writer = TracedConsolidation(client, benchmark.consolidation, counter, retry_transient=False,
                                     batch_output_tokens=4096)
        embedding = OpenAIEmbedding(client, benchmark.embedding, retry_transient=False)
        app = create_app(benchmark, consolidation=writer, compaction=writer, embedding=embedding)
        async with app.router.lifespan_context(app):
            state = app.state
            repo = state.memory.repo
            scope = case_scope(seed)
            await phase4.replay(seed, scope, repo, counter, reuse=reuse, enqueue_consolidation=not reuse)
            result_before = snapshot_rows(database, seed)
            try:
                for session, before, older in zip(seed.sessions, result_before["sessions"], historic["sessions"], strict=True):
                    if before["states"] == {"done": before["turns"]}:
                        continue
                    budget.check()
                    room = LIMIT - budget.charged
                    expected_cost = older["provider_tokens"] * 0.55
                    if room < expected_cost + DEEPSEEK_FRAMING_MARGIN:
                        error = (f"Stopped before {session.ref}: remaining {room:,} is below the {expected_cost:.0f}-token "
                                 "session cost target plus request framing reserve")
                        break
                    trace = []
                    session_scope = scope.model_copy(update={"session_id": "source-" + phase4.identifier(session.ref)})
                    try:
                        await state.consolidation.drain(scope=session_scope, compact=False, trace=trace)
                    finally:
                        counts = per_session_checks.setdefault(session.ref, {"passed": 0, "failed": 0, "checked": 0})
                        for key, value in quote_checks(trace).items():
                            counts[key] += value
                        qa_live.write_report(trace_path, per_session_checks)
                    print(f"conv-41 {session.ref} · {budget.charged:,}/{LIMIT:,} DeepSeek tokens committed", flush=True)
            except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                error = budget.stop_reason or type(exc).__name__
            finally:
                await asyncio.to_thread(repo.recover_jobs)
            live = snapshot_rows(database, seed)
            if live["states"] == {"done": live["turns"]}:
                scores = await lexical_recall(repo, seed, questions, live, counter, benchmark.retrieval_limit)
    done = live["states"].get("done", 0)
    full = done == historic["turns"] and error is None
    report = {"complete": full, "error": error, "completed_turns": done, "expected_turns": historic["turns"],
              "old": historic, "new": live, "provider_operations": budget.operations(REPLAY_STAGE),
              "bill": budget.snapshot(REPLAY_STAGE), "quote_check_per_session": per_session_checks}
    new_tokens = report["bill"]["routes"]["consolidation"]["reported_tokens"]
    old_tokens = historic["billing"]["provider_tokens"]
    checked = sum(row["checked"] for row in per_session_checks.values())
    passed = sum(row["passed"] for row in per_session_checks.values())
    report.update({"new_consolidation_tokens": new_tokens, "quote_checks": {"passed": passed, "checked": checked,
                   "rate": passed / checked if checked else None},
                   "quote_checks_complete": set(per_session_checks) == {session.ref for session in seed.sessions},
                   "old_tokens_per_turn": old_tokens / historic["turns"],
                   "new_tokens_per_turn": new_tokens / done if full else None,
                   "token_reduction": 1 - new_tokens / old_tokens if full else None,
                   "new_lexical_recall": scores,
                   "complete_session_ids": [row["session"] for row in live["sessions"] if row["states"] == {"done": row["turns"]}]})
    if full:
        report["call_reduction"] = 1 - report["bill"]["routes"]["consolidation"]["requests"] / historic["billing"]["provider_calls"]
        metrics = ("pre_rerank_r20", "primary_r5", "paired_r5")
        report["lexical_recall_non_decreasing"] = bool(scores) and all(
            sum(row[key] for row in scores) >= sum(row[key] for row in historic["lexical_recall"]) for key in metrics
        )
        report["reported_token_reconciliation"] = (
            report["bill"]["routes"]["consolidation"]["unreported_requests"] == 0
            and new_tokens == live["local_ledger_prompt_tokens"] + live["local_ledger_output_tokens"]
        )
    return report


def write_stage2(stage2):
    report = json.loads(RESULT.read_text(encoding="utf-8"))
    require_stage1(report)
    qa_live.write_report(RESULT, {**report, "stage2": stage2})


async def execute(prepared):
    settings, seed, questions, historic, reference, projection, signature, gate_digest = prepared
    def read_verified_report():
        report = json.loads(RESULT.read_text(encoding="utf-8"))
        if phase4.identifier(json.dumps(require_stage1(report), sort_keys=True)) != gate_digest:
            raise ValueError("Stage 1 evidence changed after the paid run was prepared")
        return report

    read_verified_report()
    STATE.mkdir(exist_ok=True)
    with run_lock(STATE / "lock"):
        source = STATE / "signature"
        if source.exists() and source.read_text(encoding="utf-8") != signature:
            raise ValueError("The existing Stage 2 ledger belongs to different inputs")
        if not source.exists():
            if (STATE / "provider_ledger.jsonl").exists():
                raise ValueError("The existing Stage 2 ledger lacks its run signature")
            source.write_text(signature, encoding="utf-8")
        budget = StageBudget(STATE / "provider_ledger.jsonl", settings)
        stage2 = read_verified_report().get("stage2", {})
        if stage2.get("signature", signature) != signature:
            raise ValueError("Saved Stage 2 output does not match the current run")
        stage2.update(signature=signature, historical_projection_tokens=projection, qa_v3_4_reference=reference,
                      provider_ledger=(STATE / "provider_ledger.jsonl").as_posix())
        if QA_STAGE not in stage2:
            if any(route["requests"] for route in budget.snapshot(QA_STAGE)["routes"].values()):
                stage2[QA_STAGE] = {"complete": False, "error": "A previous QA invocation was interrupted without a result",
                                    "bill": budget.snapshot(QA_STAGE)}
            else:
                stage2[QA_STAGE] = await cross_domain(settings, budget)
            billed = stage2[QA_STAGE]["bill"]["routes"]["consolidation"]["reported_tokens"]
            stage2[QA_STAGE]["consolidation_reduction_vs_v3_4"] = (
                [1 - billed / row["consolidation"] for row in reference] if stage2[QA_STAGE]["complete"] else None
            )
            write_stage2(stage2)
        if not stage2.get(REPLAY_STAGE, {}).get("complete"):
            read_verified_report()
            if budget.stop_reason:
                stage2.setdefault(REPLAY_STAGE, {"complete": False, "error": budget.stop_reason,
                                  "expected_turns": historic["turns"], "old": historic, "bill": budget.snapshot(REPLAY_STAGE)})
            else:
                stage2[REPLAY_STAGE] = await replay_conv41(settings, seed, questions, historic, budget)
            write_stage2(stage2)
        qa = stage2[QA_STAGE]
        replay = stage2[REPLAY_STAGE]
        stage2["bill"] = budget.snapshot()
        routes = stage2["bill"]["routes"]
        stage2["deepseek_reported_tokens"] = sum(routes[name]["reported_tokens"] for name in ("chat", "consolidation", "judge"))
        stage2["deepseek_usage_fully_reported"] = not any(routes[name]["unreported_requests"]
                                                           for name in ("chat", "consolidation", "judge"))
        stage2["complete"] = qa["complete"] and replay["complete"]
        stage2["passed"] = bool(stage2["complete"] and qa["passed"] == qa["expected"]
                                and replay["token_reduction"] >= 0.45 and replay["lexical_recall_non_decreasing"]
                                and replay["reported_token_reconciliation"] and replay["quote_checks_complete"]
                                and stage2["deepseek_usage_fully_reported"] and not budget.stop_reason)
        write_stage2(stage2)
        if replay["complete"] and (STATE / "replay_workspace.json").exists():
            # work_path validates the resolved location before deletion.
            shutil.rmtree(work_path())
            (STATE / "replay_workspace.json").unlink()
        return stage2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Send requests only after offline preflight checks pass")
    args = parser.parse_args()
    try:
        report = json.loads(RESULT.read_text(encoding="utf-8"))
        prepared = asyncio.run(preflight(report))
        if not args.execute:
            _, _, questions, historic, _, projection, _, _ = prepared
            print(json.dumps({"historical": historic, "paired_recall_questions": [q.ref for q in questions],
                              "projected_tokens": projection, "limit": LIMIT}, ensure_ascii=False))
            return 0
        return int(not asyncio.run(execute(prepared))["passed"])
    except (ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
        parser.exit(1, f"Stage 2 blocked: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
