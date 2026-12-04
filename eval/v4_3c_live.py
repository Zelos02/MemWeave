"""Resume only the gated v4.3c conv-41 questions on a disposable authority copy."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from eval import phase4, qa_live, v4_3_live as matrix, v4_3b_live as frozen
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.qa_v3_3_1 import DEEPSEEK_HOST, REJECTED_BEFORE_GENERATION
from eval.v3_3_replay import case_scope
from eval.v4_0a_shadow import CONTEXT_WINDOW, OUTPUT_TOKENS
from eval.v4_0d_budget import Budget
from eval.v4_0d_live import judge_answer, run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_2_live import DEEPSEEK_FRAMING_MARGIN
from eval.v4_holdout_manifest import file_hash
from memweave.agent.chat import TOOL_TRANSCRIPT_COMPACTED_WARNING
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics


LIMIT = 80_000
CORPUS = "conv-41"
RETEST = "conv-41:37"
TARGETS = (RETEST, "conv-41:50", "conv-41:8", "conv-41:88", "conv-41:99", "conv-41:135",
           "conv-41:1", "conv-41:63", "conv-41:20")
STAGE1_GATES = {"pg_regression", "offline_fixtures", "protection_no_cost"}
PRIOR = Path("eval/v4_3b_results.json")
OUTPUT = Path("eval/v4_3c_results.json")
STATE = Path("data/benchmarks/v4_3c_live_state")
ROUTES = {"chat", "judge", "embedding", "rerank"}
OVERFLOW_TEXT = "当前输入超过上下文预算"


def inspect_tool_messages(messages):
    """Verify each assistant tool-call group has exactly its own responses."""
    outstanding = set()
    matched = placeholders = 0
    seen = set()
    for message in messages:
        role = message["role"]
        if role == "tool":
            key = message.get("tool_call_id")
            if key not in outstanding:
                raise ValueError("The Chat wire has a stray or repeated tool response")
            outstanding.remove(key)
            matched += 1
            try:
                content = json.loads(message["content"])
            except (ValueError, TypeError):
                continue
            if isinstance(content, dict) and (
                content.get("truncated_for_budget") is True or "cleared_tool_result" in content
            ):
                placeholders += 1
        elif outstanding:
            raise ValueError("The Chat wire has an incomplete tool-response group")
        elif calls := message.get("tool_calls"):
            keys = [call.get("id") for call in calls]
            if role != "assistant" or any(not isinstance(key, str) or not key for key in keys):
                raise ValueError("The Chat wire has an invalid assistant tool-call group")
            outstanding = set(keys)
            if len(outstanding) != len(keys) or outstanding & seen:
                raise ValueError("The Chat wire repeats a tool-call ID")
            seen.update(outstanding)
    if outstanding:
        raise ValueError("The Chat wire ends with missing tool responses")
    return {"matched_tool_responses": matched, "tool_placeholders": placeholders}


class ResumeTransport(frozen.DeterministicTransport):
    async def handle_async_request(self, request):
        if request.url.host == DEEPSEEK_HOST and not self.judge:
            payload = json.loads(await request.aread())
            self.budget.wire_audit = inspect_tool_messages(payload["messages"])
            try:
                return await super().handle_async_request(request)
            finally:
                self.budget.wire_audit = None
        return await super().handle_async_request(request)


class ResumeBudget(Budget):
    question_id = None
    wire_audit = None
    blocked_request = None
    peak_reserved_exposure = 0

    def _apply(self, row):
        super()._apply(row)
        if row.get("status") in REJECTED_BEFORE_GENERATION and row.get("tokens") is None:
            self.charged += self.started[row["id"]]["reserve"]
        if "blocked_route" in row:
            self.blocked_request = row
        self.peak_reserved_exposure = max(self.peak_reserved_exposure, self.charged)
        if self.charged > LIMIT:
            self.stop_reason = "DeepSeek reported usage beyond the v4.3c hard budget"

    def admit(self, stage, route, reserve):
        self.check()
        if stage != CORPUS or self.question_id not in TARGETS or route not in ROUTES:
            raise ValueError("v4.3c only permits the nine conv-41 questions and disallows consolidation")
        if reserve:
            reserve += DEEPSEEK_FRAMING_MARGIN
        if self.charged + reserve > LIMIT:
            self._append({"stop": "DeepSeek budget cannot reserve the next request under the 80,000-token cap",
                          "question_id": self.question_id, "blocked_route": route,
                          "required_reserve": reserve, "remaining_before_send": LIMIT - self.charged})
            self.check()
        key = len(self.started) + 1
        self._append({"id": key, "stage": stage, "question_id": self.question_id, "route": route, "reserve": reserve,
                      **({"wire_tool_audit": self.wire_audit} if self.wire_audit is not None else {})})
        return key

    def snapshot(self, stage=None):
        bill = {**super().snapshot(stage), "limit": LIMIT}
        for key, row in self.finished.items():
            start = self.started[key]
            if ((stage is None or stage == start["stage"]) and row["tokens"] is None
                    and row["status"] in REJECTED_BEFORE_GENERATION):
                route = bill["routes"][start["route"]]
                route["unreported_requests"] += 1
                route["unreported_deepseek_reserve"] += start["reserve"]
        return bill

    def transport(self, stage, *, judge=False, inner=None):
        return ResumeTransport(self, stage, judge, inner or httpx.AsyncHTTPTransport())


def stage1_digest(document):
    stage = document.get("stage1", {})
    gates = stage.get("gates", {})
    requests = stage.get("provider_requests")
    if set(gates) != STAGE1_GATES or set(gates.values()) != {"PASS"} or type(requests) is not int or requests != 0:
        raise ValueError(f"Stage 2 requires three offline PASS results with zero provider requests: {gates}")
    return phase4.identifier(json.dumps(stage, sort_keys=True))


def preflight(document):
    digest = stage1_digest(document)
    settings = Settings.from_env()
    validate_origin(settings)
    if any(route.thinking != "disabled" for route in (settings.chat, settings.consolidation)):
        raise ValueError("Both bounded DeepSeek routes must explicitly disable thinking")
    cohorts, archive, sources, manifest = matrix.freeze_cohorts(settings)
    inherited_qa = frozen.older_matrix(settings, cohorts, archive)
    all_questions = {q.ref: q for q in cohorts[CORPUS]}
    before = matrix.read(PRIOR)["stage2"]
    branch = before["stages"][CORPUS]
    judge = before["judge"]
    if ((before["arm3"], before["arm4"], before["chat_temperature"], before["expected"], before["completed"])
            != (True, True, 0.0, 41, 33) or before["holdout_manifest_sha256"] != manifest
            or (judge["model"], judge["revision"], judge["temperature"])
            != ("deepseek-flash", "3.2", 0.0) or judge["model"] != settings.consolidation.model):
        raise ValueError("The frozen v4.3b run does not match the deterministic conv-41 protocol")
    if branch["expected_ids"] != list(all_questions) or branch["completed"] != 7:
        raise ValueError("The frozen v4.3b conv-41 result has different coverage")
    matrix.add_frozen(archive, "v4_3b", branch["cases"], all_questions.values(), variant="arm3_4", require_all=False)
    reused = [ref for ref in all_questions if archive[ref].get("v4_3b", {}).get("judge_correct") is True]
    old_focus = archive[RETEST].get("v4_3b", {})
    unjudged = tuple(ref for ref in all_questions if "v4_3b" not in archive[ref])
    if (len(reused) != 6 or set(reused) & set(TARGETS) or unjudged != TARGETS[1:]
            or old_focus.get("judge_correct") is not False or OVERFLOW_TEXT not in old_focus.get("hypothesis", "")):
        raise ValueError("The nine requested questions do not exactly complement the six frozen passes")
    caches = matrix.validate_caches({CORPUS: all_questions.values()})
    if any(before["authority_caches"].get(path) != info for path, info in caches.items()):
        raise ValueError("The conv-41 authority differs from its frozen v4.3b fingerprint")
    prior_hash = file_hash(PRIOR)
    signature = phase4.identifier(json.dumps({
        "revision": "v4.3c-live.1", "stage1": digest, "cap": LIMIT, "prior": prior_hash,
        "chat_code": file_hash(Path("src/memweave/agent/chat.py")), "manifest": manifest,
        "judge": judge, "caches": caches, "questions": TARGETS, "reused": reused,
        "frozen": {p.as_posix(): file_hash(p) for p in (*sources, frozen.PREVIOUS)},
        "routes": [[route.base_url, route.model, route.thinking] for route in
                   (settings.chat, settings.consolidation, settings.embedding, settings.rerank)],
        "windows": [CONTEXT_WINDOW, OUTPUT_TOKENS], "token_encoding": settings.token_encoding,
        "retrieval_limit": settings.retrieval_limit, "chat_temperature": 0.0,
    }, sort_keys=True))
    return settings, [all_questions[ref] for ref in TARGETS], archive, {
        "signature": signature, "stage1_digest": digest, "holdout_manifest_sha256": manifest,
        "prior_results": PRIOR.as_posix(), "prior_results_sha256": prior_hash, "reused_v4_3b_ids": reused,
        "authority_caches": caches, "judge": judge, "inherited_qa": inherited_qa,
        "arm3": True, "arm4": True, "chat_temperature": 0.0,
        "max_tokens": CONTEXT_WINDOW, "output_tokens": OUTPUT_TOKENS,
    }


async def audited_answer(agent, question, corpus, metrics):
    telemetry = None
    events = agent.events

    async def observe(*args, **kwargs):
        nonlocal telemetry
        async for event, item in events(*args, **kwargs):
            if event == "done":
                telemetry = item["telemetry"]
            yield event, item

    with patch.object(agent, "events", observe):
        result = await frozen.audited_case(agent, question, corpus, metrics)
    result["budget_warnings"] = list(telemetry.budget_warnings)
    result["transcript_compaction_count"] = result["budget_warnings"].count(TOOL_TRANSCRIPT_COMPACTED_WARNING)
    result["cleared_tool_results"] = [ref.model_dump() for ref in telemetry.cleared_tool_results]
    result["cleared_tool_result_count"] = len(result["cleared_tool_results"])
    result["context_overflow_errors"] = result["hypothesis"].count(OVERFLOW_TEXT)
    return result


async def run_questions(settings, questions, archive, budget, saved, answers, judges, errors):
    if all(q.ref in saved.cases for q in questions):
        return
    budget.check()
    first = questions[0]
    path = matrix.corpus_path(first)
    with TemporaryDirectory(prefix="memweave-v43c-conv41-") as directory:
        copy = Path(directory) / "corpus"
        await asyncio.to_thread(phase4.copy_cached_corpus, path.parent, copy, path.name, "qdrant", None)
        local = matrix.public_settings(settings, copy)
        counter = TokenCounter(local.token_encoding, calibrated=True)
        metrics = ProviderMetrics()
        async with (
            httpx.AsyncClient(transport=budget.transport(CORPUS), timeout=90) as client,
            httpx.AsyncClient(transport=budget.transport(CORPUS, judge=True), timeout=60) as judge_client,
        ):
            chat = OpenAIChat(client, settings.chat, metrics, temperature=0.0)
            embedding = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
            reranker = OpenAIReranker(client, settings.rerank, metrics, retry_transient=False)
            judge = OpenAIConsolidation(judge_client, settings.consolidation, counter, retry_transient=False)
            app = create_app(local, llm=chat, embedding=embedding, reranker=reranker, provider_metrics=metrics,
                             start_worker=False, allow_explicit_writes=False)
            scope = case_scope(first)
            async with app.router.lifespan_context(app):
                memory = app.state.memory
                if not memory.enable_entity_graph or not memory.enable_temporal_index:
                    raise ValueError("Both live retrieval channels must be enabled")
                corpus = await phase4.replay(first, scope, memory.repo, counter, reuse=True, enqueue_consolidation=False)
                vectors = await asyncio.to_thread(memory.vectors.get_turn_vectors, scope, list(corpus))
                if vectors.keys() != corpus.keys():
                    raise ValueError("The frozen raw-turn conv-41 vector index is incomplete")
                del vectors
                graph = await memory.backfill_entity_graph(scope)
                temporal = await memory.backfill_temporal_index(scope)
                if not graph["edges"] or not temporal["inserted_spans"]:
                    raise ValueError("The local conv-41 four-route backfill is incomplete")
                backfill = {"graph": graph, "temporal": temporal,
                            "historical_consolidation_tokens": memory.repo.job_usage().total_tokens}
                for q in questions:
                    if q.ref in saved.cases:
                        continue
                    budget.question_id = q.ref
                    try:
                        budget.check()
                        case_requests = [entry for entry in budget.started.values() if entry["question_id"] == q.ref]
                        if q.ref not in answers.cases:
                            if case_requests:
                                raise ValueError("This question has spent receipts but no recoverable answer checkpoint")
                            row = await audited_answer(app.state.chat, q, corpus, metrics)
                            answers.save({"question_id": q.ref, "result": row})
                        row = answers.cases[q.ref]["result"].copy()
                        judge_key = phase4.identifier(json.dumps([q.benchmark, q.ref, row["hypothesis"]], ensure_ascii=False))
                        if judge_key not in judges.cases and any(entry["route"] == "judge" for entry in case_requests):
                            raise ValueError("This question has a Judge receipt but no recoverable verdict checkpoint")
                        await judge_answer(judge, judges, q, row)
                        saved.save({
                            "question_id": q.ref, "corpus_id": q.corpus, "question": q.text, "answer": q.answer,
                            "task": q.task, "evidence_ids": list(q.evidence), "evidence_unit": q.evidence_unit,
                            "backfill": backfill,
                            "results": {"arm3_4": row, **{label: frozen.compact_archived(old)
                                                         for label, old in archive[q.ref].items()}},
                        })
                        print(f"{q.ref} | {budget.charged:,}/{LIMIT:,} DeepSeek tokens committed", flush=True)
                    except BenchmarkStopped as exc:
                        errors.append({"question_id": q.ref, "reason": budget.stop_reason or matrix.safe_error(exc)})
                        return
                    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                        errors.append({"question_id": q.ref, "reason": matrix.safe_error(exc)})


def stage2_record(metadata, budget, saved, answers, errors):
    cases = [saved.cases[ref] for ref in TARGETS if ref in saved.cases]
    bill = budget.snapshot()
    routes = bill["routes"]
    requested = list(budget.started.values())
    reported = budget.finished
    case_receipts = {}
    for ref in TARGETS:
        case_receipts[ref] = [{**row, **({k: reported[row["id"]][k] for k in ("tokens", "status")}
                                      if row["id"] in reported else {"tokens": None, "status": None})}
                              for row in requested if row["question_id"] == ref]
    focus = None
    if RETEST in saved.cases:
        case = saved.cases[RETEST]["results"]
        current = case["arm3_4"]
        focus = {
            "question_id": RETEST, "prior_hypothesis": case["v4_3b"]["hypothesis"],
            "hypothesis": current["hypothesis"], "judge_correct": current["judge_correct"],
            "context_overflow_errors": current["context_overflow_errors"], "tool_calls": current["tool_calls"],
            "provider_calls": current["provider_calls"], "budget_warnings": current["budget_warnings"],
            "transcript_compaction_count": current["transcript_compaction_count"],
            "cleared_tool_results": current["cleared_tool_results"],
            "cleared_tool_result_count": current["cleared_tool_result_count"],
            "injected_source_ids": current["injected_source_ids"],
            "grounded_source_ids": [ref for ref in saved.cases[RETEST]["evidence_ids"] if ref in current["injected_source_ids"]],
            "wire_tool_audit": [row["wire_tool_audit"] for row in case_receipts[RETEST] if "wire_tool_audit" in row],
        }
    return {
        **metadata, "status": "complete" if len(cases) == len(TARGETS) and not errors else "partial",
        "expected": len(TARGETS), "expected_ids": list(TARGETS), "completed": len(cases),
        "complete": len(cases) == len(TARGETS) and not errors,
        "attempted_ids": [ref for ref, calls in case_receipts.items() if calls],
        "unjudged_ids": [ref for ref in TARGETS if ref not in saved.cases],
        "unpaired_answer_ids": [ref for ref in TARGETS if ref in answers.cases and ref not in saved.cases],
        "cases": cases, "errors": errors, "summary": matrix.summarize([case["results"]["arm3_4"] for case in cases]),
        "focus": focus, "provider_ledger": budget.path.as_posix(), "case_receipts": case_receipts, "bill": bill,
        "deepseek_reported_tokens": sum(routes[key]["reported_tokens"] for key in ("chat", "judge")),
        "peak_reserved_exposure": budget.peak_reserved_exposure, "blocked_request": budget.blocked_request,
        "all_requests_receipted": len(reported) == len(requested) and all(end["tokens"] is not None for end in reported.values()),
        "public_consolidation_requests": routes["consolidation"]["requests"],
        "real_qa_provider_requests": sum(row["stage"] != CORPUS for row in requested),
    }


async def execute(prepared):
    settings, questions, archive, metadata = prepared
    signature = metadata["signature"]

    def read_document():
        current = matrix.read(OUTPUT)
        if stage1_digest(current) != metadata["stage1_digest"] or file_hash(PRIOR) != metadata["prior_results_sha256"]:
            raise ValueError("The frozen run or Stage 1 evidence changed after preflight")
        if current.get("stage2", {}).get("signature", signature) != signature:
            raise ValueError("The existing v4.3c report belongs to different inputs")
        return current

    read_document()
    STATE.mkdir(exist_ok=True)
    with run_lock(STATE / "lock"):
        ledger = STATE / "provider_ledger.jsonl"
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("The existing v4.3c checkpoints belong to different inputs")
        elif any(path.name != "lock" for path in STATE.iterdir()):
            raise ValueError("Existing v4.3c state has no matching run signature")
        else:
            stamp.write_text(signature, encoding="utf-8")
        budget = ResumeBudget(ledger, settings)
        if any(row["question_id"] not in TARGETS or row["stage"] != CORPUS or row["route"] not in ROUTES
               for row in budget.started.values()):
            raise ValueError("The ledger contains work outside of the nine authorized questions")
        saved = CaseCheckpoint(STATE / "conv-41.cases.jsonl", signature)
        answers = CaseCheckpoint(STATE / "conv-41.answers.jsonl", signature)
        judges = CaseCheckpoint(STATE / "conv-41.judgments.jsonl", signature)
        if not (saved.cases.keys() <= answers.cases.keys() <= set(TARGETS)):
            raise ValueError("The v4.3c result checkpoints do not match the nine authorized questions")
        errors = []
        try:
            if len(budget.started) != len(budget.finished):
                raise ValueError("The ledger contains unsettled requests, so additional requests are blocked")
            await run_questions(settings, questions, archive, budget, saved, answers, judges, errors)
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            errors.append({"reason": budget.stop_reason or matrix.safe_error(exc)})
        result = stage2_record(metadata, budget, saved, answers, errors)
        qa_live.write_report(OUTPUT, {**read_document(), "stage2": result})
    print(f"{CORPUS}: {result['completed']}/{len(TARGETS)} | {result['deepseek_reported_tokens']:,}/{LIMIT:,} DeepSeek tokens",
          flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Send the nine conv-41 questions after offline gates pass")
    args = parser.parse_args()
    try:
        prepared = preflight(matrix.read(OUTPUT))
        if args.execute:
            return int(not asyncio.run(execute(prepared))["complete"])
        print(json.dumps({"questions": TARGETS, "reused": prepared[-1]["reused_v4_3b_ids"],
                          "limit": LIMIT, "chat_temperature": 0.0, "judge_temperature": 0.0}))
        return 0
    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"Stage 2 blocked: {matrix.safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
