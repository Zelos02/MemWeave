"""Measure Episode OFF/ON on disposable copies of the frozen LoCoMo-100 authorities."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from eval import phase4
from eval.v3_3_replay import case_scope
from eval.v4_4_locomo100_sample import CACHE_PATHS
from eval.v4_4_locomo100_strategies import backfill, load_replay
from eval.v4_5_locomo100 import DisabledConsolidation, corpus_settings, evidence_fingerprint
from eval.v4_5_locomo100_diagnose import AssemblyProbe, FrozenEmbedding, test_receipt
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT, atomic_json, sha256
from eval.v4_5_1_locomo100 import load_frozen_inputs as load_v451_inputs
from eval.v4_5_1_locomo100_protection import SNAPSHOT as V451_SNAPSHOT, STATE as V451_STATE
from eval.v4_6_phase1_ablation_provider import EpisodeOnlyTransport, FrozenQueriesAndEpisodes, PairedReranker, ProviderLedger, digest
from eval.v4_6_phase1_ablation_report import summarize, write_report
from eval.v4_0d_live import run_lock
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIEmbedding, OpenAIReranker


STATE = BENCHMARKS / "v4_6_phase1_state"
SNAPSHOT = STATE / "protection-snapshot.json"
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")
V451_STAGE0 = Path("eval/v4_5_1_locomo100_stage0.json")
OUTPUT = Path("eval/v4_6_phase1_ablation.json")
REPORT = Path("eval/v4_6_phase1_ablation_report.md")
REFERENCE = 1_500
REQUIRED_V451 = {V451_RESULTS.as_posix(), V451_STAGE0.as_posix(), "eval/v4_5_1_locomo100_report.md",
                 *(f"{V451_STATE.as_posix()}/{name}" for name in ("provider_ledger.jsonl", "wire_responses.jsonl", "cases.jsonl", "answers.jsonl"))}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def inventory():
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_*"), *evaluation.glob("v4_5_*"), *evaluation.glob("locomo100_iter3*"),
        *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(STATE)),
    }
    return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}


def protection(reference=None):
    originals, prior = read(LEGACY_SNAPSHOT), read(V451_SNAPSHOT)
    current = inventory()
    reference = reference or (read(SNAPSHOT) if SNAPSHOT.is_file() else current)
    missing = sorted(reference.keys() - current.keys())
    unexpected = sorted(current.keys() - reference.keys())
    changed = sorted(name for name in reference.keys() & current.keys() if reference[name] != current[name])
    original_matches = sum(current.get(name) == baseline for name, baseline in originals.items())
    prior_matches = sum(current.get(name) == baseline for name, baseline in prior.items())
    v451 = {key for key in reference if key.startswith(("eval/v4_5_1_", V451_STATE.as_posix() + "/"))}
    v451_matches = sum(reference[name] == current.get(name) for name in v451)
    complete = (len(originals) == original_matches == 187 and len(prior) == prior_matches == 342
                and REQUIRED_V451.issubset(v451) and not (missing or changed or unexpected))
    return ({"original_expected": len(originals), "original_matched": original_matches,
             "prior_expected": len(prior), "prior_matched": prior_matches, "v451_expected": len(v451),
             "v451_matched": v451_matches, "all_expected": len(reference), "all_matched": len(reference) - len(missing) - len(changed),
             "inventory_sha256": digest(reference), "snapshot_path": SNAPSHOT.as_posix() if SNAPSHOT.is_file() else None,
             "missing": missing, "changed": changed, "unexpected": unexpected, "complete": complete}, reference)


def inputs(settings):
    manifest, cohorts, v44, _ = load_v451_inputs()
    frozen = read(V451_RESULTS)
    stage0 = read(V451_STAGE0)
    if (frozen.get("completed") != 100 or frozen.get("status") != "complete" or frozen.get("phase") != "full"
            or frozen.get("manifest") != manifest or stage0.get("status") != "passed" or stage0.get("deepseek_requests") != 0):
        raise ValueError("The v4.5.1 LoCoMo result and Stage 0 receipt must match the frozen evaluation")
    questions = {question.ref: question for cohort in cohorts.values() for question in cohort}
    originals = {row["question_id"] for row in v44["cases"] if row["strategy"] == "memweave_v4" and type(row.get("judge_correct")) is bool}
    annotated = [qid for qid, question in questions.items() if qid in originals and question.evidence]
    if len(questions) != 100 or len(annotated) != 75 or len(frozen["statistics"]["v46_candidates"]) != 10:
        raise ValueError("Unexpected freeze coverage for the 100 questions, 75 evidence pairs, or ten candidate misses")
    frozen_queries = FrozenEmbedding(questions, settings.embedding)
    return manifest, cohorts, frozen, stage0, questions, annotated, frozen_queries


class Probe(AssemblyProbe):
    def __init__(self):
        self.tool_names = ContextVar("phase1_first_turn_tools")

    async def stream(self, messages, *, tools, max_tokens):
        self.tool_names.set(sorted(tool["function"]["name"] for tool in tools))
        async for delta in super().stream(messages, tools=tools, max_tokens=max_tokens):
            yield delta


def _constituents(evidence):
    return evidence.episode_turn_ids or ([evidence.turn_id] if evidence.turn_id else [])


def _trace_record(event, replay):
    row = event.model_dump(exclude_none=True)
    if event.turn_id in replay.turns:
        row["source_id"] = replay.turns[event.turn_id].ref
    if event.episode_turn_ids:
        row["episode_sources"] = [replay.turns[id].ref for id in event.episode_turn_ids if id in replay.turns]
    return row


async def measure(app, replay, question, probe):
    done = None
    async for event, data in app.state.chat.events(
        case_scope(question), phase4.answer_prompt(question), read_only=True, persist_turn=False,
        retrieval_query=question.text, collect_evidence_trace=True,
    ):
        if event == "error":
            raise RuntimeError(f"Assembly failed for {question.ref}")
        if event == "done":
            done = data["telemetry"]
    if done is None:
        raise RuntimeError(f"No prompt assembly telemetry for {question.ref}")
    trace = done.evidence_trace or ()
    if any(item.drop_reason in {"entity_graph_unavailable", "temporal_index_unavailable", "episode_index_unavailable"}
           for item in trace):
        raise RuntimeError(f"A retrieval channel fell back for {question.ref}")
    pre = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
    scores = [item.rerank_score for item in done.candidates if item.rerank_score is not None]
    if len(pre) > 1 and not scores:
        raise RuntimeError(f"No Rerank scores for {question.ref}")
    injected = [item.turn_id for item in done.injected]
    truncated = set(done.truncated_turn_ids)
    ids = {
        "pre_rerank_recall": [turn for item in pre for turn in _constituents(item)],
        "primary_recall_at_5": [turn for item in done.candidates[:5] for turn in _constituents(item)],
        "first_turn_injection_hit_rate": injected,
        "untruncated_injection": [id for id in injected if id not in truncated],
    }
    tools = probe.tool_names.get()
    episode_turns = [item.turn_id for item in done.injected if item.episode_id]
    gold_turn_ids = {turn_id for turn_id, source in replay.turns.items() if source.ref in question.evidence}
    return {
        "question_id": question.ref, "mode": done.query_mode, "evidence_ids": list(question.evidence),
        **{metric: phase4.recall(question, replay.turns, values) for metric, values in ids.items()},
        "sources": {metric: phase4.source_units(question, replay.turns, values) for metric, values in ids.items()},
        "input_tokens": done.usage["prompt_tokens"], "l0_tokens": done.layers["L0"], "l3_tokens": done.layers["L3"],
        "direct_answer_reason": done.direct_answer_reason, "tools": tools,
        "pre_rerank_candidates": len(pre),
        "episode_rerank_candidates": sum(item.episode_id is not None for item in pre),
        "episode_injected_sources": phase4.source_units(question, replay.turns, episode_turns),
        "trace": [_trace_record(event, replay) for event in trace
                  if event.episode_id or event.turn_id in gold_turn_ids],
    }


async def open_corpora(stack, settings, cohorts, enabled, probe, embedding, reranker):
    corpora = {}
    counter = TokenCounter(settings.token_encoding, calibrated=True)
    for label, questions in cohorts.items():
        temp = Path(stack.enter_context(TemporaryDirectory(prefix=f"memweave-phase1-{label}-"))) / "authority"
        await asyncio.to_thread(phase4.copy_cached_corpus, CACHE_PATHS[label], temp, "benchmark.db", "qdrant", None)
        disabled = DisabledConsolidation()
        app = create_app(replace(corpus_settings(settings, temp), enable_episode_index=enabled), llm=probe, embedding=embedding,
                         reranker=reranker, consolidation=disabled, compaction=disabled, start_worker=False,
                         allow_explicit_writes=False)
        await stack.enter_async_context(app.router.lifespan_context(app))
        corpora[label] = (app, await load_replay(app, questions[0], counter))
    return corpora


async def build_episodes(memory, replay, label, embedding):
    count = await memory.backfill_episode_index(replay.scope, embed=False)
    sessions = sorted({row.turn.session_id for row in replay.turns.values()})
    episodes = []
    for session in sessions:
        scope = replay.scope.model_copy(update={"session_id": session})
        episodes.extend(await asyncio.to_thread(memory.repo.list_session_episodes, scope))
    if not count or len(episodes) != count or any(set(episode.turn_ids) - replay.turns.keys() for episode in episodes):
        raise RuntimeError(f"The persisted Episode inventory for {label} does not match its frozen turns")
    embedding.episodes_by_scope[label] = {episode.content for episode in episodes}
    embedding.active_scope = label
    try:
        indexed = await memory.backfill_episode_index(replay.scope, embed=True)
    finally:
        embedding.active_scope = None
    if indexed != count or not embedding.episodes_by_scope[label].issubset(embedding.episode_vectors):
        raise RuntimeError(f"The temporary authority did not receive every expected Episode vector for {label}")
    return {"episodes": count, "distinct_episode_contents": len(embedding.episodes_by_scope[label]),
            "embedding_inputs": embedding.episode_requests[label]}


def raw_vector_index(app):
    # Qdrant's local cosine search may normalize the in-memory arrays in place.
    path = app.state.config.qdrant_path / "turns"
    files = {file.relative_to(path).as_posix(): sha256(file) for file in sorted(path.rglob("*"))
             if file.is_file() and file.suffix in {".sqlite", ".json"}}
    if not any(name.endswith(".sqlite") for name in files):
        raise RuntimeError("The temporary raw-turn vector index lacks its persisted SQLite files")
    return digest(files)


async def run_arm(settings, cohorts, questions, frozen_queries, *, enabled, client=None):
    probe = Probe()
    live_embedding = OpenAIEmbedding(client, settings.embedding, retry_transient=False) if enabled else None
    live_reranker = OpenAIReranker(client, settings.rerank, retry_transient=False) if enabled else None
    embedding = FrozenQueriesAndEpisodes(frozen_queries, live_embedding)
    reranker = PairedReranker(settings.rerank.model, {q.text: qid for qid, q in questions.items()}, live_reranker, enabled=enabled)
    rows = []
    copies = {}
    async with AsyncExitStack() as stack:
        corpora = await open_corpora(stack, settings, cohorts, enabled, probe, embedding, reranker)
        original_indices = {label: raw_vector_index(app) for label, (app, _) in corpora.items()}
        for label, (app, replay) in corpora.items():
            memory = app.state.memory
            copies[label] = await backfill(memory, replay)
            if enabled:
                copies[label]["episodes"] = await build_episodes(memory, replay, label, embedding)
        for question in questions.values():
            app, replay = corpora[question.corpus]
            rows.append(await measure(app, replay, question, probe))
            if len(rows) % 10 == 0:
                print(f"Episode {'ON' if enabled else 'OFF'} | {len(rows)}/100", flush=True)
        for label, (app, replay) in corpora.items():
            memory = app.state.memory
            vectors = await asyncio.to_thread(memory.vectors.get_turn_vectors, replay.scope, list(replay.turns))
            jobs = await asyncio.to_thread(memory.repo.job_counts)
            usage = await asyncio.to_thread(memory.repo.job_usage)
            if (vectors.keys() != replay.vectors.keys() or raw_vector_index(app) != original_indices[label]
                    or jobs["done"] != replay.completed_jobs or any(jobs[key] for key in ("pending", "running", "failed"))
                    or usage.total_tokens != replay.historical_consolidation_tokens):
                raise RuntimeError(f"Raw vectors or the consolidation journal changed on the {label} copy")
            copies[label]["raw_vectors_and_consolidation_unchanged"] = True
            copies[label]["raw_vector_index_sha256"] = original_indices[label]
    expected_reranks = {row["question_id"] for row in rows if row["pre_rerank_candidates"] > 1}
    if len(rows) != 100 or len(embedding.queries) != 100 or reranker.recorded_queries | reranker.new_queries != expected_reranks:
        raise RuntimeError("Expected complete 100-question assembly, frozen query embeddings, and Rerank receipts for every multi-candidate pool")
    if not enabled and (len(reranker.archived.used) != 99 or reranker.new_queries):
        raise RuntimeError("Episode OFF did not reuse the 99 exact historical Rerank receipts")
    return {"cases": rows, "copies": copies, "recorded_query_vectors_used": len(embedding.queries),
            "historical_rerank_receipts": reranker.archived.bill(), "new_rerank_questions": sorted(reranker.new_queries)}


def fingerprint(settings, protected, manifest, tests):
    packages = [Path(__file__), Path(__file__).with_name("v4_6_phase1_ablation_provider.py")]
    return digest({"production": evidence_fingerprint(settings), "protection": protected["inventory_sha256"],
                   "manifest": manifest["manifest_sha256"], "pytest": tests["sha256"],
                   "script_files": {path.name: sha256(path) for path in packages}})


async def execute(settings, run_inputs, proof, reference, pytest_log):
    manifest, cohorts, frozen, stage0, questions, annotated, frozen_queries = run_inputs
    tests = test_receipt(pytest_log)
    signature = fingerprint(settings, proof, manifest, tests)
    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        if not SNAPSHOT.is_file():
            atomic_json(SNAPSHOT, reference)
        proof, _ = protection(reference)
        if not proof["complete"]:
            raise ValueError("The frozen authority or a historical artifact changed before Phase 1")
        stamp = STATE / "signature"
        ledger_path = STATE / "provider-ledger.jsonl"
        if stamp.is_file() and stamp.read_text(encoding="utf-8") != signature:
            raise ValueError("Existing Phase 1 state belongs to a different sealed implementation")
        if not stamp.is_file():
            if ledger_path.is_file():
                raise ValueError("An unbound Phase 1 provider ledger exists")
            with stamp.open("x", encoding="utf-8") as stream:
                stream.write(signature)
        for name in ("embedding", "rerank"):
            getattr(settings, name).require(name.upper())
        ledger = ProviderLedger(ledger_path)
        if ledger.snapshot()["unconfirmed_requests"]:
            raise ValueError("A previous Phase 1 dispatch has no usage receipt; the benchmark stopped before sending further requests")
        completed = {"off": None, "on": None}
        failure = None
        try:
            completed["off"] = await run_arm(settings, cohorts, questions, frozen_queries, enabled=False)
            verify_off(completed["off"], stage0)
            if fingerprint(settings, proof, manifest, tests) != signature or not protection(reference)[0]["complete"]:
                raise ValueError("The Phase 1 signature or frozen assets changed before the ON arm")
            transport = EpisodeOnlyTransport(settings, ledger, httpx.AsyncHTTPTransport())
            async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(40, connect=15), trust_env=False) as client:
                completed["on"] = await run_arm(settings, cohorts, questions, frozen_queries, enabled=True, client=client)
        except (RuntimeError, OSError, ValueError, httpx.HTTPError) as error:
            failure = str(error) if isinstance(error, (RuntimeError, ValueError)) else type(error).__name__
        finally:
            final, _ = protection(reference)
            bill = ledger.snapshot()
            statistics = summarize(completed, annotated, frozen) if all(completed.values()) else None
            complete = bool(statistics and final["complete"] and not failure and not bill["unconfirmed_requests"]
                            and fingerprint(settings, proof, manifest, tests) == signature)
            result = {
                "status": "complete" if complete else "partial", "signature": signature, "error": failure,
                "manifest_sha256": manifest["manifest_sha256"], "pytest": tests, "input_token_reference": REFERENCE,
                "statistics": statistics, "arms": completed, "bill": bill, "protection": {"before": proof, "after": final},
                "provider_ledger": ledger_path.as_posix(), "frozen_baseline": V451_RESULTS.as_posix(),
            }
            atomic_json(OUTPUT, result)
            write_report(result, REPORT)
        if not complete:
            raise ValueError(f"Phase 1 ablation incomplete{f': {failure}' if failure else ''}")
        print(json.dumps({"status": "complete", "statistics": statistics["summary"], "bill": bill}, ensure_ascii=False, indent=2))


def verify_off(arm, stage0):
    baseline = {row["question_id"]: row for row in stage0["cases"]}
    for row in arm["cases"]:
        previous = baseline[row["question_id"]]
        compared = {"pre_rerank_recall": "pre_rerank_recall", "primary_recall_at_5": "primary_recall_at_5",
                    "first_turn_injection_hit_rate": "injection_hit_rate", "untruncated_injection": "untruncated_injection"}
        if any(row[key] != previous[old] for key, old in compared.items()):
            raise ValueError(f"Episode OFF evidence metrics differ from frozen v4.5.1 for {row['question_id']}")
        if row["input_tokens"] != previous["first_turn_input_tokens"] or row["tools"] != previous["first_turn_tool_names"]:
            raise ValueError(f"Episode OFF prompt assembly differs from frozen v4.5.1 for {row['question_id']}")


async def main_async(args):
    settings = Settings.from_env()
    proof, reference = protection()
    if not proof["complete"]:
        raise ValueError("Phase 1 historical protection verification failed")
    run_inputs = inputs(settings)
    manifest, cohorts, frozen, stage0, questions, annotated, frozen_queries = run_inputs
    if args.execute:
        await execute(settings, run_inputs, proof, reference, args.pytest_log)
    else:
        archived = PairedReranker(settings.rerank.model, {q.text: qid for qid, q in questions.items()}, None, enabled=False)
        summary = {"status": "audit", "protected": proof, "questions": len(questions), "annotated": len(annotated),
                   "frozen_query_vectors": len(frozen_queries.vectors), "historical_rerank_cache_entries": len(archived.archived.records)}
        if args.dry_run:
            result = await run_arm(settings, cohorts, questions, frozen_queries, enabled=False)
            verify_off(result, stage0)
            if not protection(reference)[0]["complete"]:
                raise ValueError("A protection hash changed during the OFF dry run")
            summary.update(status="off_exact_match", historical_rerank_receipts=result["historical_rerank_receipts"], copies=result["copies"])
        print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="verify the frozen inventory and recorded providers without network access")
    mode.add_argument("--dry-run", action="store_true", help="verify Episode OFF on disposable copies without network access")
    mode.add_argument("--execute", action="store_true", help="run the bounded DashScope-only Episode OFF/ON ablation")
    parser.add_argument("--pytest-log", type=Path, help="full passing test receipt required with --execute")
    args = parser.parse_args(argv)
    if args.execute and not args.pytest_log:
        parser.error("--execute requires --pytest-log")
    try:
        asyncio.run(main_async(args))
    except (RuntimeError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
