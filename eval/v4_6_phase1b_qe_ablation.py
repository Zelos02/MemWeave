"""Run the budgeted Phase 1b frozen-query and gated LoCoMo-10 evaluation."""

import argparse
import asyncio
from contextlib import AsyncExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx

from eval import phase4, v4_6_phase1_ablation as phase1
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.v3_3_replay import case_scope
from eval.v4_0d_live import run_lock
from eval.v4_4_locomo100_sample import CACHE_PATHS
from eval.v4_4_locomo100_strategies import backfill, load_replay
from eval.v4_5_locomo100 import DisabledConsolidation, QueryEmbedding, QueryReranker, corpus_settings, evidence_fingerprint
from eval.v4_5_locomo100_diagnose import RecordedReranker, test_receipt
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT, atomic_json, sha256
from eval.v4_5_1_locomo100_protection import SNAPSHOT as V451_SNAPSHOT
from eval.v4_6_phase1_ablation_provider import digest
from eval.v4_6_phase1b_qe_meter import QEMeter, QETransport, SHARED_RETRIEVAL, qe_active, qe_operation
from eval.v4_6_phase1b_qe_report import ABSTENTIONS, B_IDS, LIMIT, TARGETS, stage_a, write_report
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation


STATE = BENCHMARKS / "v4_6_phase1b_state"
PROTECTION = STATE / "protection-snapshot.json"
OFF_PATH = Path("eval/v4_6_phase1_ablation.json")
OUTPUT = Path("eval/v4_6_phase1b_qe_ablation.json")
REPORT = Path("eval/v4_6_phase1b_qe_ablation_report.md")
_original = ContextVar("phase1b_original_query")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def protection(expected=None):
    historical = {"original": read(SNAPSHOT), "v451": read(V451_SNAPSHOT), "phase1": read(phase1.SNAPSHOT)}
    evaluation = Path("eval")
    files = {*evaluation.glob("v4_4_*"), *evaluation.glob("v4_5_*"), *evaluation.glob("locomo100_iter3*"),
             *evaluation.glob("v4_6_phase1_*"), *(p for p in BENCHMARKS.rglob("*") if not p.is_relative_to(STATE))}
    actual = {path.as_posix(): sha256(path) for path in sorted(files) if path.is_file()}
    expected = expected or (read(PROTECTION) if PROTECTION.is_file() else actual)
    inherited = {f"{label}_{key}": value for label, baseline in historical.items()
                 for key, value in (("expected", len(baseline)), ("matched", sum(actual.get(path) == hash_ for path, hash_ in baseline.items())))}
    changed = sorted(path for path in expected.keys() & actual.keys() if expected[path] != actual[path])
    missing, unexpected = sorted(expected.keys() - actual.keys()), sorted(actual.keys() - expected.keys())
    complete = (all(inherited[f"{key}_matched"] == inherited[f"{key}_expected"] for key in historical)
                and tuple(len(historical[key]) for key in historical) == (187, 342, 366)
                and OFF_PATH.as_posix() in expected and (phase1.STATE / "provider-ledger.jsonl").as_posix() in expected
                and not (changed or missing or unexpected))
    return ({**inherited, "all_expected": len(expected), "all_matched": len(expected) - len(changed) - len(missing),
             "inventory_sha256": digest(expected), "changed": changed, "missing": missing, "unexpected": unexpected,
             "complete": complete}, expected)


def frozen_inputs(settings):
    manifest, cohorts, v451, _, questions, annotated, frozen_queries = phase1.inputs(settings)
    result = read(OFF_PATH)
    if (result.get("status") != "complete" or result["manifest_sha256"] != manifest["manifest_sha256"]
            or set(result["statistics"]["paired_75_question_ids"]) != set(annotated)):
        raise ValueError("The Phase 1 QE OFF reference does not match the frozen dialogue sample")
    off = result["arms"]["off"]
    if {row["question_id"] for row in off["cases"]} != set(questions) or len(off["cases"]) != 100:
        raise ValueError("The archived QE OFF arm does not contain exactly the frozen 100 questions")
    cases = {row["question_id"]: row for row in v451["cases"]}
    if any(cases[qid]["judge_correct"] is not False for qid in TARGETS) or any(cases[qid]["category"] != 5 for qid in ABSTENTIONS):
        raise ValueError("The fixed Phase 1b stage B questions do not match the frozen labels")
    return manifest, cohorts, cases, questions, annotated, frozen_queries, off


@contextmanager
def question_operation(stage, question, *, phase="answer"):
    token = _original.set(question.text)
    try:
        with qe_operation(stage, question.ref, question.text, phase=phase) as active:
            yield active
    finally:
        _original.reset(token)


class ReplayEmbedding:
    def __init__(self, frozen, live):
        self.frozen, self.live = frozen, live
        self.originals = set()

    async def embed(self, texts):
        original = _original.get()
        if texts == [original]:
            self.originals.add(original)
            return await self.frozen.embed(texts)
        # The restricted transport verifies this batch against the exact expansion receipt.
        return await self.live.embed(texts)


class ReplayReranker:
    def __init__(self, provider, client):
        self.archive = RecordedReranker(provider.model)
        self.live = QueryReranker(client, provider, retry_transient=False)

    async def rerank(self, query, documents):
        if query != _original.get():
            raise RuntimeError("Phase 1b Rerank must use the original frozen question")
        key = hashlib.sha256(json.dumps([self.archive.model, query, documents], ensure_ascii=False).encode()).hexdigest()
        if key in self.archive.records:
            return await self.archive.rerank(query, documents)
        return await self.live.rerank(query, documents)


class ObservedChat:
    def __init__(self, chat):
        self.chat = chat
        self.info = None
        self.answer = None

    async def events(self, *args, **kwargs):
        async for event, payload in self.chat.events(*args, **kwargs):
            if event == "done":
                self.info = payload["telemetry"]
                self.answer = payload["assistant_turn"].content
            yield event, payload


class StageBChat(OpenAIChat):
    def __init__(self, client, route, meter):
        super().__init__(client, route, temperature=0.0)
        self.meter = meter

    async def stream(self, messages, *, tools, max_tokens):
        active = qe_active()
        required = {key for key, row in self.meter.started.items() if row["stage"] == "A"
                    and row["target"] == active.target and row["route"] in SHARED_RETRIEVAL}
        if not required.issubset(active.replays):
            raise RuntimeError(f"Stage B retrieval did not replay all paid Stage A receipts for {active.target}")
        async for delta in super().stream(messages, tools=tools, max_tokens=max_tokens):
            yield delta


async def open_corpora(stack, settings, cohorts, probe, client, frozen_queries):
    embedding = ReplayEmbedding(frozen_queries, QueryEmbedding(client, settings.embedding, retry_transient=False))
    reranker = ReplayReranker(settings.rerank, client)
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    expansion = OpenAIConsolidation(client, settings.consolidation, counter, retry_transient=False)
    corpora = {}
    for label, questions in cohorts.items():
        temp = Path(stack.enter_context(TemporaryDirectory(prefix=f"memweave-phase1b-{label}-"))) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, CACHE_PATHS[label], temp, "benchmark.db", "qdrant", None)
        config = replace(corpus_settings(settings, temp), mode="openai", enable_query_expansion=True, enable_episode_index=False)
        disabled = DisabledConsolidation()
        app = create_app(config, llm=probe, embedding=embedding, reranker=reranker, consolidation=disabled,
                         compaction=disabled, query_expansion_model=expansion, start_worker=False, allow_explicit_writes=False)
        await stack.enter_async_context(app.router.lifespan_context(app))
        replay = await load_replay(app, questions[0], counter)
        proof = {**await backfill(app.state.memory, replay), "raw_vector_index_sha256": phase1.raw_vector_index(app)}
        corpora[label] = (app, replay, proof)
    return corpora, embedding, reranker


async def check_copies(corpora):
    result = {}
    for label, (app, replay, proof) in corpora.items():
        memory = app.state.memory
        entries = await asyncio.to_thread(memory.vectors.get_turn_vectors, replay.scope, list(replay.turns))
        jobs = await asyncio.to_thread(memory.repo.job_counts)
        usage = await asyncio.to_thread(memory.repo.job_usage)
        if (entries.keys() != replay.vectors.keys() or phase1.raw_vector_index(app) != proof["raw_vector_index_sha256"]
                or jobs["done"] != replay.completed_jobs or any(jobs[key] for key in ("pending", "running", "failed"))
                or usage.total_tokens != replay.historical_consolidation_tokens):
            raise RuntimeError(f"The raw vector index or consolidation journal changed on the {label} copy")
        result[label] = {**proof, "raw_vectors_and_consolidation_unchanged": True}
    return result


def question_tokens(meter, qid, route):
    return sum(meter.finished.get(key, {}).get("tokens") or 0 for key, row in meter.started.items()
               if row["target"] == qid and row["route"] == route)


def expansion_row(info, provider_tokens):
    telemetry = info.query_expansion
    if telemetry is None:
        return {"triggered": False, "trigger_reason": None, "expanded_queries": [], "status": "skipped",
                "provider_tokens": provider_tokens, "latency_ms": None}
    return {"triggered": telemetry.triggered, "trigger_reason": telemetry.trigger_reason,
            "expanded_queries": telemetry.expanded_queries, "status": telemetry.status,
            "provider_tokens": provider_tokens, "latency_ms": telemetry.latency_ms}


async def run_a(settings, client, meter, cohorts, questions, frozen_queries, checkpoint):
    probe = phase1.Probe()
    async with AsyncExitStack() as stack:
        corpora, embedding, reranker = await open_corpora(stack, settings, cohorts, probe, client, frozen_queries)
        for qid, question in questions.items():
            if qid in checkpoint.cases:
                continue
            app, replay, _ = corpora[question.corpus]
            observed = ObservedChat(app.state.chat)
            wrapper = SimpleNamespace(state=SimpleNamespace(chat=observed))
            with question_operation("A", question) as active:
                row = await phase1.measure(wrapper, replay, question, probe)
            trace = observed.info.evidence_trace or ()
            if any(event.episode_id for event in trace):
                raise RuntimeError(f"Episode unexpectedly contributed to {qid}")
            qe = expansion_row(observed.info, question_tokens(meter, qid, "expansion"))
            row.update(query_expansion=qe, expansion_candidate_sources=phase4.source_units(
                question, replay.turns, [event.turn_id for event in trace if event.stage == "expansion_channel" and event.drop_reason is None]),
                expansion_trace=[phase1._trace_record(event, replay) for event in trace if event.stage == "expansion_channel"],
                provider_receipt_replays=active.replays)
            if qid in TARGETS:
                hit_refs = set().union(*row["sources"].values()).intersection(question.evidence)
                row["hit_gold_texts"] = {source.ref: source.content for source in replay.turns.values() if source.ref in hit_refs}
            checkpoint.save(row)
            if len(checkpoint.cases) % 10 == 0:
                print(f"Phase 1b Stage A {len(checkpoint.cases)}/100", flush=True)
        proof = await check_copies(corpora)
    return {"copies": proof, "frozen_query_vectors_used_this_invocation": len(embedding.originals),
            "historical_rerank_receipts": reranker.archive.bill()}


async def run_b(settings, client, meter, cohorts, questions, v451, frozen_queries, stage_a_checkpoint, answers, cases):
    chat = StageBChat(client, settings.chat, meter)
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    judge = OpenAIConsolidation(client, settings.consolidation, counter, retry_transient=False)
    async with AsyncExitStack() as stack:
        corpora, embedding, reranker = await open_corpora(stack, settings, cohorts, chat, client, frozen_queries)
        for qid in B_IDS:
            if qid in cases.cases:
                continue
            question = questions[qid]
            if qid not in answers.cases:
                app, replay, _ = corpora[question.corpus]
                observed = ObservedChat(app.state.chat)
                with question_operation("B", question) as active:
                    async for event, _ in observed.events(case_scope(question), phase4.answer_prompt(question), read_only=True,
                                                           persist_turn=False, retrieval_query=question.text, collect_evidence_trace=True):
                        if event == "error":
                            raise RuntimeError(f"Stage B Chat failed for {qid}")
                if observed.info is None or not observed.answer or not observed.answer.strip():
                    raise RuntimeError(f"Stage B Chat returned no answer for {qid}")
                qe = expansion_row(observed.info, question_tokens(meter, qid, "expansion"))
                if qe["expanded_queries"] != stage_a_checkpoint.cases[qid]["query_expansion"]["expanded_queries"]:
                    raise RuntimeError(f"Stage B expansion differs from the Stage A record for {qid}")
                answers.save({"question_id": qid, "answer": observed.answer, "provider_receipt_replays": active.replays,
                              "first_turn_expansion": qe})
            answer = answers.cases[qid]
            with question_operation("B", question, phase="judge"):
                correct, _ = await phase4.judge_response(judge, question, answer["answer"])
            tokens = {key: question_tokens(meter, qid, key) for key in ("expansion", "chat", "judge")}
            tokens.update(inclusive_total=sum(tokens.values()), incremental_stage_b=tokens["chat"] + tokens["judge"])
            cases.save({**answer, "reference": v451[qid]["answer"], "baseline_answer": v451[qid]["hypothesis"],
                        "baseline_correct": v451[qid]["judge_correct"], "judge_correct": correct, "tokens": tokens})
            print(f"Phase 1b Stage B {len(cases.cases)}/10", flush=True)
        return {"copies": await check_copies(corpora), "frozen_query_vectors_used_this_invocation": len(embedding.originals),
                "historical_rerank_receipts": reranker.archive.bill()}


def signature_for(settings, proof, manifest, tests):
    paths = (Path(__file__), Path(__file__).with_name("v4_6_phase1b_qe_meter.py"))
    return digest({"evidence": evidence_fingerprint(settings), "protection": proof["inventory_sha256"],
                   "manifest": manifest["manifest_sha256"], "pytest": tests["sha256"], "stage_b_ids": B_IDS,
                   "limit": LIMIT, "runner": {path.name: sha256(path) for path in paths}})


def publish(result, meter, stage_a_checkpoint, stage_b_checkpoint, expected, failure=None, *, interim=False):
    result["status"] = "partial" if failure else "stage_a_complete" if interim else "complete"
    result["error"] = failure
    result["bill"] = meter.snapshot()
    result["protection"]["after"] = protection(expected)[0]
    a = result["stage_a"]
    a["cases"] = list(stage_a_checkpoint.cases.values())
    a["completed"] = len(a["cases"])
    b = result["stage_b"]
    b["cases"] = [stage_b_checkpoint.cases[qid] for qid in B_IDS if qid in stage_b_checkpoint.cases]
    if b["status"] != "not_started":
        b["completed"] = len(b["cases"])
        b["semantic_repairs"] = sum(row["question_id"] in TARGETS and row["judge_correct"] and not row["baseline_correct"] for row in b["cases"])
        b["abstention_correct"] = sum(row["question_id"] in ABSTENTIONS and row["judge_correct"] for row in b["cases"])
        b["status"] = "complete" if b["completed"] == 10 else "partial"
    if not result["protection"]["after"]["complete"]:
        result.update(status="partial", error="A protected historical asset changed during Phase 1b")
    atomic_json(OUTPUT, result)
    write_report(result, REPORT)


async def execute(settings, frozen, before, expected, tests):
    manifest, cohorts, v451, questions, annotated, frozen_queries, off = frozen
    STATE.mkdir(parents=True, exist_ok=True)
    signature = signature_for(settings, before, manifest, tests)
    with run_lock(STATE / "run.lock"):
        if not PROTECTION.is_file():
            atomic_json(PROTECTION, expected)
        if not protection(expected)[0]["complete"]:
            raise ValueError("Historical assets changed before Phase 1b dispatch")
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing Phase 1b receipts belong to a different signed treatment")
        else:
            if any((STATE / name).is_file() for name in ("provider_ledger.jsonl", "stage_a_cases.jsonl", "stage_b_cases.jsonl")):
                raise ValueError("Existing Phase 1b state lacks a treatment signature")
            with stamp.open("x", encoding="utf-8") as stream:
                stream.write(signature)
        for route in ("chat", "consolidation", "embedding", "rerank"):
            getattr(settings, route).require(route.upper())
        targets = {qid: question.text for qid, question in questions.items()}
        meter = QEMeter(STATE, signature, settings, stage_a_targets=targets,
                        stage_b_targets={qid: targets[qid] for qid in B_IDS}, limit=LIMIT)
        a = CaseCheckpoint(STATE / "stage_a_cases.jsonl", signature)
        b_answers = CaseCheckpoint(STATE / "stage_b_answers.jsonl", signature)
        b = CaseCheckpoint(STATE / "stage_b_cases.jsonl", signature)
        assessment_path = STATE / "stage_a_gate.json"
        result = {"signature": signature, "pytest": tests, "deepseek_limit": LIMIT, "manifest_sha256": manifest["manifest_sha256"],
                  "protection": {"before": before}, "qe_off": {"path": OFF_PATH.as_posix(), "sha256": sha256(OFF_PATH)},
                  "stage_a": {"statistics": None}, "stage_b": {"status": "not_started", "fixed_question_ids": B_IDS},
                  "new_raw_turn_embeddings": 0, "new_consolidation_requests": 0}
        failure = None
        try:
            transport = QETransport(meter, httpx.AsyncHTTPTransport())
            async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(45, connect=15), trust_env=False) as client:
                if len(a.cases) < 100 or not assessment_path.is_file():
                    proof = await run_a(settings, client, meter, cohorts, questions, frozen_queries, a)
                else:
                    saved = read(assessment_path)
                    if saved["signature"] != signature:
                        raise ValueError("Stage A gate receipt belongs to a different signed treatment")
                    proof = saved["proof"]
                stats = stage_a(off["cases"], list(a.cases.values()), annotated, meter.snapshot()["routes"]["expansion"]["reported_tokens"])
                result["stage_a"].update(statistics=stats, **proof)
                if not assessment_path.is_file():
                    atomic_json(assessment_path, {"signature": signature, "gate": stats["gate"], "proof": proof})
                if meter.unresolved() or meter.stop_reason:
                    raise ValueError(meter.stop_reason or "Unconfirmed provider receipts prevent a complete Phase 1b accounting")
                if stats["gate"]["passed"] and protection(expected)[0]["complete"]:
                    publish(result, meter, a, b, expected, interim=True)
                    meter.authorize_stage_b()
                    result["stage_b"]["status"] = "running"
                    if len(b.cases) < 10:
                        result["stage_b"].update(await run_b(settings, client, meter, cohorts, questions, v451, frozen_queries, a, b_answers, b))
        except (BenchmarkStopped, RuntimeError, OSError, ValueError, httpx.HTTPError) as exc:
            failure = str(exc) if isinstance(exc, (BenchmarkStopped, RuntimeError, ValueError)) else type(exc).__name__
        finally:
            publish(result, meter, a, b, expected, failure)
        if result["status"] == "partial":
            raise ValueError(result["error"] or "Phase 1b evaluation is incomplete")
        print(json.dumps({"status": result["status"], "stage_a": result["stage_a"]["statistics"]["gate"],
                          "stage_b": result["stage_b"]["status"], "bill": result["bill"]}, ensure_ascii=False, indent=2))


async def main_async(args):
    settings = Settings.from_env()
    before, expected = protection()
    if not before["complete"]:
        raise ValueError("Phase 1b historical asset verification failed")
    frozen = frozen_inputs(settings)
    if not args.execute:
        print(json.dumps({"status": "audit", "protection": before, "questions": len(frozen[3]), "annotated": len(frozen[4]),
                          "frozen_vectors": len(frozen[5].vectors), "off": sha256(OFF_PATH), "fixed_stage_b": B_IDS}, indent=2))
        return
    if tests := test_receipt(args.pytest_log):
        await execute(settings, frozen, before, expected, tests)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="verify all frozen inputs and protected bytes offline")
    mode.add_argument("--execute", action="store_true", help="run Stage A and any authorized Stage B under the hard cap")
    parser.add_argument("--pytest-log", type=Path, help="passing full-suite receipt for --execute")
    args = parser.parse_args(argv)
    if args.execute and not args.pytest_log:
        parser.error("--execute requires --pytest-log")
    try:
        asyncio.run(main_async(args))
    except (ValueError, RuntimeError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
