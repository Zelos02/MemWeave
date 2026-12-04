"""Run the frozen, four-strategy LoCoMo-100 comparison with resumable receipts."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from eval import phase4
from eval.benchmark_runtime import BenchmarkStopped, BenchmarkTransport, CaseCheckpoint
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import public_settings, safe_error
from eval.v4_4_locomo100_meter import CapacityReached, FRAMING_MARGIN, LIMIT, Meter, RoutedMetrics, Transport, operation
from eval.v4_4_locomo100_sample import CACHE_PATHS, MANIFEST, cache_preflight, load_cohorts, load_manifest, verify_protection
from eval.v4_4_locomo100_stats import build_statistics, write_report
from eval.v4_4_locomo100_strategies import (
    BATCH_SIZE, CONTEXT_WINDOW, FULL_CONTEXT_WINDOW, OUTPUT_TOKENS, STRATEGIES,
    answer_batch, answer_one, backfill, combine_fallback, full_batch_prompt, load_replay,
)
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker


OUTPUT = Path("eval/v4_4_locomo100_results.json")
REPORT = Path("eval/v4_4_locomo100_report.md")
STATE = Path("data/benchmarks/v4_4_locomo100_state")
PARALLEL_QUESTIONS = 4
ORIGINAL_LIMIT = 700_000
# This revision changed recovery from a run-wide pause to a case-specific hold.
# Reuse the first revision's signature only when every other frozen input matches.
FIRST_RUN_CODE = {
    "v4_4_locomo100.py":"b0e3c38123be5bb1db1ca6be13b5b35f8992f4e1e45e77758325474efdffff73",
    "v4_4_locomo100_meter.py":"b2b1eaf10fc466cbd512392d109eb7566952431b895b126e5366cb93c8d252c8",
}


class QueryEmbedding(OpenAIEmbedding):
    _cache_size = 0


class QueryReranker(OpenAIReranker):
    _cache_size = 0


class DisabledConsolidation:
    async def complete(self, *args, **kwargs):
        raise ValueError("No consolidation or compaction is allowed")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare():
    manifest = load_manifest()
    cohorts = load_cohorts(manifest)
    protection = verify_protection()
    if not protection["complete"]:
        raise ValueError("A protected asset differs from the task-entry snapshot")
    settings = Settings.from_env()
    validate_origin(settings)
    if ((settings.chat.model, settings.consolidation.model, phase4.JUDGE_REVISION) != ("deepseek-flash", "deepseek-flash", "3.2")
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or not settings.enable_entity_graph or not settings.enable_temporal_index):
        raise ValueError("The configured models, Judge protocol and enabled retrieval must match the frozen experiment")
    configuration = {
        "release":"4.4.0", "strategies":STRATEGIES, "model":settings.chat.model, "chat_temperature":0.0,
        "judge":{"model":settings.consolidation.model, "temperature":0.0, "revision":phase4.JUDGE_REVISION},
        "rerank_model":settings.rerank.model, "embedding_model":settings.embedding.model,
        "context_window":CONTEXT_WINDOW, "full_context_window":FULL_CONTEXT_WINDOW,
        "max_single_output_tokens":OUTPUT_TOKENS, "full_context_batch_size":BATCH_SIZE, "retrieval_limit":8,
        "enable_entity_graph":True, "enable_temporal_index":True, "seed":manifest["seed"],
        "execution_order":"Five rounds of ten questions per conversation. Each round follows the four-strategy order.",
        "parallel_questions":PARALLEL_QUESTIONS, "original_budget_limit":ORIGINAL_LIMIT, "deepseek_limit":LIMIT,
    }
    modules = [Path(__file__), *(Path(__file__).with_name(f"v4_4_locomo100_{name}.py") for name in ("meter","strategies","sample"))]
    run_fingerprint = {**configuration, "manifest_file_sha256":sha(MANIFEST), "protection":protection["snapshot_sha256"],
                       "code":{path.name:sha(path) for path in modules}, "token_encoding":settings.token_encoding,
                       "routes":[getattr(settings, key).base_url for key in ("chat","consolidation","embedding","rerank")]}
    signature = phase4.identifier(json.dumps(run_fingerprint, sort_keys=True))
    stamp = STATE/"signature"
    if stamp.is_file():
        previous = {**run_fingerprint, "code":{**run_fingerprint["code"],**FIRST_RUN_CODE}}
        compatible = phase4.identifier(json.dumps(previous,sort_keys=True))
        if stamp.read_text(encoding="utf-8") == compatible:
            signature = compatible
    return settings, configuration, signature, manifest, cohorts, protection


async def open_corpora(stack, bundle, client=None, *, read_only_forecast=False):
    settings, _, _, _, cohorts, _ = bundle
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    metrics = RoutedMetrics()
    corpora = {}
    for label, questions in cohorts.items():
        original = CACHE_PATHS[label]
        temp = Path(stack.enter_context(TemporaryDirectory(prefix=f"memweave-locomo100-{label}-"))) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, original, temp, "benchmark.db", "qdrant", None)
        config = replace(public_settings(settings,temp), retrieval_limit=8)
        disabled = DisabledConsolidation()
        if read_only_forecast:
            app = create_app(replace(config,mode="fake"), start_worker=False, allow_explicit_writes=False)
        else:
            app = create_app(
                config, llm=OpenAIChat(client,settings.chat,metrics,temperature=0.0),
                embedding=QueryEmbedding(client,settings.embedding,metrics,retry_transient=False),
                reranker=QueryReranker(client,settings.rerank,metrics,retry_transient=False),
                consolidation=disabled, compaction=disabled, start_worker=False, allow_explicit_writes=False,
            )
        await stack.enter_async_context(app.router.lifespan_context(app))
        replay = await load_replay(app,questions[0],counter)
        corpora[label] = (app, replay)
    return counter, corpora


def estimate(cohorts, corpora, counter):
    legacy = json.loads(Path("eval/phase4_locomo_live_v3_2.json").read_text(encoding="utf-8"))["summary"]
    promoted = json.loads(Path("eval/v4_3c_results.json").read_text(encoding="utf-8"))["aggregate65"]["suites"]
    full = {}
    requests = []
    for label, rows in cohorts.items():
        _, replay = corpora[label]
        costs = []
        for start in range(0,len(rows),BATCH_SIZE):
            messages, output = full_batch_prompt(replay.turns,rows[start:start+BATCH_SIZE])
            allowance = counter.messages(messages)+output
            if allowance > FULL_CONTEXT_WINDOW:
                raise ValueError(f"The full context and reserved output exceed the window for {label}")
            costs.append(allowance)
            requests.append(BenchmarkTransport.reservation({"messages":messages,"max_tokens":output})+FRAMING_MARGIN)
        full[label] = sum(costs)
    expected = {
        "naive_rag":round(100*(legacy["Naive-RAG"]["foreground_tokens"]/20+200)),
        "recent_truncate":round(100*(legacy["Recent-Truncate"]["foreground_tokens"]/20+200)),
        "full_context":sum(full.values())+20_000,
        "memweave_v4":round(50*(promoted["old-locomo"]["foreground_tokens"]/20
                                +promoted["conv-41"]["foreground_tokens"]/15)+20_000),
    }
    return {"strategy_chat_plus_judge_estimates":expected,"estimated_total":sum(expected.values()),
            "limit":LIMIT,"full_context_local_input_plus_max_output":full,
            "largest_single_conservative_reservation":max(requests),
            "method":"Prior vendor Chat means, 200 Judge tokens per case and local complete-context prompts with maximum outputs."}


def atomic_json(path, document):
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    temporary.replace(path)


def paired_round(cohorts, round_number):
    start = round_number*BATCH_SIZE
    groups = {label:rows[start:start+BATCH_SIZE] for label,rows in cohorts.items()}
    ordered = [question for row in zip(*groups.values(),strict=True) for question in row]
    return groups, ordered


class Evaluation:
    def __init__(self, bundle, meter):
        self.settings, self.config, self.signature, self.manifest, self.cohorts, self.initial_protection = bundle
        self.meter = meter
        self.answers = CaseCheckpoint(STATE/"answers.jsonl",self.signature)
        self.cases = CaseCheckpoint(STATE/"cases.jsonl",self.signature)
        self.batches = CaseCheckpoint(STATE/"full_context_batches.jsonl",self.signature)
        self.findings = []
        self.backfills = {}
        self.forecast = None
        self.error_review = {}
        self.independent_verification = None

    def case_key(self, strategy, question):
        return f"{strategy}/{question.ref}"

    def write(self, *, final=False):
        cases = [row["record"] for row in self.cases.cases.values()]
        order = {row["question_id"]:index for index,row in enumerate(self.manifest["questions"])}
        cases.sort(key=lambda row:(order[row["question_id"]],STRATEGIES.index(row["strategy"])))
        status = "complete" if len(cases)==400 else "partial"
        protection = verify_protection() if final else self.initial_protection
        bill = self.meter.snapshot()
        reason = bill["stop_reason"] or (
            "A conservative request reservation exceeded the remaining DeepSeek budget" if bill["capacity_blocks"] and status!="complete" else None
        )
        if reason is None and bill["unresolved_dispatched_requests"] and status!="complete":
            reason = "Sent requests without confirmed usage were held at their full reservation and not resent"
        errors = dict.fromkeys((item["strategy"],item["target"],item["message"]) for item in self.findings)
        result = {
            "status":status,"stop_reason":reason,"expected":400,"completed":len(cases),"signature":self.signature,
            "configuration":self.config,"manifest":self.manifest,"manifest_file_sha256":sha(MANIFEST),
            "budget_estimate":self.forecast,"bill":bill,"protection":protection,
            "backfills":self.backfills, "cases":cases,
            "errors":[{"strategy":k[0],"target":k[1],"message":k[2]} for k in errors],
            "provider_ledger":self.meter.path.as_posix(),"original_turn_embedding_requests":0,
            "full_context_batches":[row["batch"] for row in self.batches.cases.values()],
        }
        if final:
            result["error_review"] = self.error_review
            result["statistics"] = build_statistics(self.manifest, cases, error_overrides=self.error_review)
            verifier = self.independent_verification
            if verifier and self.meter.path.is_file() and verifier.get("ledger_sha256") == sha(self.meter.path):
                result["independent_verification"] = verifier
            write_report(result,REPORT)
        atomic_json(OUTPUT,result)
        return result

    def failure(self, strategy, target, error):
        message = self.meter.stop_reason or str(error) if isinstance(error,BenchmarkStopped) else safe_error(error)
        self.findings.append({"strategy":strategy,"target":target,"message":message})
        print(f"{strategy} {target}: {message}",flush=True)

    async def run_batch(self, label, group, number, counter, corpora):
        key = f"{label}/batch-{number}"
        if key not in self.batches.cases:
            app,replay = corpora[label]
            try:
                if self.meter.unresolved("full_context",key):
                    raise ValueError("A sent batch lacks a provider receipt. Its exchange was held without a resend.")
                with operation("full_context",key,"answer") as active:
                    row = await answer_batch(app,group,replay,counter,active.metrics,batch_id=key)
                if active.replays:
                    row.update(wire_replays=active.replays)
                    for prediction in row["rows"].values():
                        prediction.update(assembly_ms=None,ttft_ms=None,wire_replays=active.replays)
                self.batches.save({"question_id":key,"batch":row})
            except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                self.failure("full_context",key,exc)
                return {}
        return self.batches.cases[key]["batch"]

    async def run_case(self, strategy, question, counter, corpora, judge, batch=None):
        key = self.case_key(strategy,question)
        if key in self.cases.cases:
            return
        app,replay = corpora[question.corpus]
        try:
            self.meter.check()
            if self.meter.unresolved(strategy,question.ref):
                raise ValueError("A sent exchange lacks a provider receipt and was held without a resend.")
            if key not in self.answers.cases:
                if batch is not None and question.ref in batch["rows"]:
                    prediction = batch["rows"][question.ref]
                else:
                    with operation(strategy,question.ref,"answer",question.text) as active:
                        prediction = await answer_one(strategy,app,question,replay,counter,active.metrics)
                    if active.replays:
                        prediction.update(assembly_ms=None,ttft_ms=None,wire_replays=active.replays)
                    if batch is not None:
                        prediction = combine_fallback(batch,question.ref,prediction)
                self.answers.save({"question_id":key,"prediction":prediction})
            prediction = self.answers.cases[key]["prediction"].copy()
            with operation(strategy,question.ref,"judge"):
                correct,tokens = await phase4.judge_response(judge,question,prediction["hypothesis"])
            metadata = next(item for item in self.manifest["questions"] if item["question_id"]==question.ref)
            self.cases.save({"question_id":key,"record":{**metadata,**prediction,
                            "strategy":strategy,"judge_correct":correct,"judge_tokens":tokens}})
            print(f"{strategy} {question.ref} | {len(self.cases.cases)}/400 | {self.meter.charged:,} committed",flush=True)
        except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            self.failure(strategy,question.ref,exc)

    async def group_cases(self, jobs, handler):
        gate = asyncio.Semaphore(PARALLEL_QUESTIONS)

        async def run(job):
            async with gate:
                if not self.meter.stop_reason:
                    await handler(job)

        await asyncio.gather(*(run(job) for job in jobs))

    async def run(self, bundle, *, inner=None):
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=Transport(self.meter,inner),timeout=httpx.Timeout(180,connect=20,write=45,pool=45),
            ))
            counter,corpora = await open_corpora(stack,bundle,client)
            self.forecast = estimate(self.cohorts,corpora,counter)
            print(json.dumps(self.forecast,ensure_ascii=False),flush=True)
            judge = OpenAIConsolidation(client,self.settings.consolidation,counter,retry_transient=False)
            for label,(app,replay) in corpora.items():
                self.backfills[label] = await backfill(app.state.memory,replay)
            for index in range(50//BATCH_SIZE):
                groups,ordered = paired_round(self.cohorts,index)
                previous_blocks = len(self.meter.blocked)
                for strategy in STRATEGIES:
                    if self.meter.stop_reason:
                        break
                    batches = {}
                    if strategy=="full_context":
                        for label,group in groups.items():
                            batches[label] = await self.run_batch(label,group,index+1,counter,corpora)
                    eligible = [q for q in ordered if strategy!="full_context" or batches.get(q.corpus)]

                    async def run(question):
                        await self.run_case(strategy,question,counter,corpora,judge,batches.get(question.corpus))

                    await self.group_cases(eligible,run)
                    self.write()
                if self.meter.stop_reason or len(self.meter.blocked)>previous_blocks:
                    break


async def main_async(args):
    bundle = prepare()
    if not args.execute and not args.report_only:
        proof = await cache_preflight(bundle[4])
        async with AsyncExitStack() as stack:
            counter,corpora = await open_corpora(stack,bundle,read_only_forecast=True)
            forecast = estimate(bundle[4],corpora,counter)
        print(json.dumps({"manifest":bundle[3]["manifest_sha256"],"budget_estimate":forecast,
                          "cache_preflight":proof,"protection":bundle[-1]},ensure_ascii=False,indent=2))
        return 0
    with run_lock(STATE/"run.lock"):
        signature = bundle[2]
        stamp = STATE/"signature"
        if stamp.exists():
            if stamp.read_text(encoding="utf-8")!=signature:
                raise ValueError("Existing benchmark state does not match the frozen run")
        elif any((STATE/name).exists() for name in ("provider_ledger.jsonl","cases.jsonl","answers.jsonl")):
            raise ValueError("Existing checkpoints have no run signature")
        elif args.execute:
            stamp.write_text(signature,encoding="utf-8")
        meter = Meter(STATE,signature,bundle[0])
        evaluation = Evaluation(bundle,meter)
        if OUTPUT.is_file():
            current = json.loads(OUTPUT.read_text(encoding="utf-8"))
            if current.get("signature")==signature:
                evaluation.forecast=current.get("budget_estimate")
                evaluation.backfills=current.get("backfills",{})
                evaluation.findings=current.get("errors",[])
                evaluation.error_review=current.get("error_review",{})
                evaluation.independent_verification=current.get("independent_verification")
        if args.execute and not meter.stop_reason and len(evaluation.cases.cases)<400:
            try:
                await evaluation.run(bundle)
            finally:
                evaluation.write(final=True)
        else:
            evaluation.write(final=True)
        print(f"{len(evaluation.cases.cases)}/400 | DeepSeek {meter.snapshot()['deepseek_reported_tokens']:,}/{LIMIT:,}",flush=True)
        return int(len(evaluation.cases.cases)!=400)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute",action="store_true",help="Send the frozen paid comparison under the hard meter")
    mode.add_argument("--report-only",action="store_true",help="Regenerate results from durable local checkpoints")
    try:
        return asyncio.run(main_async(parser.parse_args()))
    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1,f"Benchmark stopped: {safe_error(exc)}\n")


if __name__=="__main__":
    raise SystemExit(main())
