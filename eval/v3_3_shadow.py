"""Run the fixed-budget local follow-up shadow without contacting any provider."""

import argparse
import asyncio
import json
import random
from collections import defaultdict
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from eval.benchmark_data import dataset_rows, load_questions, longmemeval_question
from eval.phase4 import answer_prompt, is_disputed_reference, recall, replay, source_units
from eval.phase4_diagnose import LexicalMemoryService, cached_repository
from eval.v3_3_replay import DATASETS, authority_path, case_scope, reconstruct_frozen_prompt
from memweave.agent.chat import READ_TOOLS, READ_TOOLS_EN, VERBATIM_REQUEST, ChatAgent
from memweave.config import Settings
from memweave.core.budget import Assembler, TokenCounter, can_cite_source
from memweave.core.language import question_language
from memweave.core.local_followup import apply_local_followup
from memweave.core.router import route_query
from memweave.schemas import Memory
from memweave.storage.sqlite_store import SQLiteRepository

CONTEXT = 4096
OUTPUT = 640
SEED = 20261203
LARGE_FOLLOWUP_TARGETS = {"conv-26:11", "0a995998"}


def sample(tasks, count, rng):
    """Round-robin balanced strata after shuffling each deterministically sorted stratum."""
    groups = defaultdict(list)
    for task, ref in sorted(tasks):
        groups[task].append(ref)
    for group in groups.values():
        rng.shuffle(group)
    chosen = []
    while len(chosen) < count:
        populated = [group for group in groups.values() if group]
        if not populated:
            raise ValueError(f"Only {len(chosen)} eligible questions for a sample of {count}")
        for group in populated:
            chosen.append(group.pop())
            if len(chosen) == count:
                break
    return chosen


def inputs(data_root, report_root):
    archived = {}
    for benchmark in DATASETS:
        report = json.loads((report_root / f"phase4_{benchmark}_live_v3_2.json").read_text(encoding="utf-8"))
        if report["context_windows"]["same_budget"] != CONTEXT or report["context_windows"]["output"] != OUTPUT:
            raise ValueError("The frozen baseline context does not match the v3.3 shadow")
        archived.update({row["question_id"]: row for row in report["cases"]})

    rng = random.Random(SEED)
    locomo = {question.ref: question for question in load_questions(data_root / DATASETS["locomo"][0], "locomo")}
    tier1 = sample(((q.task, q.ref) for q in locomo.values() if q.corpus == "conv-26" and q.ref not in archived), 20, rng)
    unseen_corpora = sorted({q.corpus for q in locomo.values()} - {"conv-26"})
    selected_corpora = rng.sample(unseen_corpora, 3)
    unseen_locomo = [ref for corpus in selected_corpora for ref in sample(
        ((q.task, q.ref) for q in locomo.values() if q.corpus == corpus), 10, rng,
    )]

    long_path = data_root / DATASETS["longmemeval"][0]
    excluded_base_ids = {ref.removesuffix("_abs") for ref, row in archived.items() if row["benchmark"] == "longmemeval"}
    long_refs = {}
    for row in dataset_rows(long_path):
        ref = row["question_id"]
        base_id = ref.removesuffix("_abs")
        if base_id not in excluded_base_ids:
            long_refs[ref] = ("abstention" if ref.endswith("_abs") else row["question_type"], base_id)
    selected_long = []
    used_base_ids = set()
    for ref in sample(((value[0], ref) for ref, value in long_refs.items()), len(long_refs), rng):
        base_id = long_refs[ref][1]
        if base_id not in used_base_ids:
            selected_long.append(ref)
            used_base_ids.add(base_id)
        if len(selected_long) == 12:
            break
    wanted_long = {ref for ref, row in archived.items() if row["benchmark"] == "longmemeval"} | set(selected_long)
    long_questions = {row["question_id"]: longmemeval_question(row) for row in dataset_rows(long_path)
                      if row["question_id"] in wanted_long}
    questions = {**locomo, **long_questions}
    for ref, row in archived.items():
        question = questions[ref]
        if (question.text, question.task, question.evidence) != (row["question"], row["task"], tuple(row["evidence_ids"])):
            raise ValueError(f"Frozen question changed: {ref}")
    groups = {"old_regression": list(archived), "tier1_same_corpus": tier1,
              "tier2_unseen_raw": [*unseen_locomo, *selected_long]}
    if [len(rows) for rows in groups.values()] != [26, 20, 42]:
        raise ValueError("The declared three shadow samples cannot be built")
    if len(set().union(*map(set, groups.values()))) != 88:
        raise ValueError("Shadow samples overlap")
    return questions, groups, archived


async def lexical_prompt(repo, assembler, question, corpus, user_scope):
    """Assemble both shadow arms using the same local FTS ranking and original packing policy."""
    route = route_query(question.text)
    settings = Settings(max_tokens=CONTEXT, output_tokens=OUTPUT)
    service = LexicalMemoryService(repo, None, None)
    agent = ChatAgent(service, None, settings, assembler.count)
    user = agent._transient_turn(user_scope, "user", answer_prompt(question))
    blocks = repo.get_core_blocks(user_scope)
    memories = repo.list_memories(user_scope)
    if route.as_of is not None:
        blocks = [block for block in blocks if block.updated_at <= route.as_of]
    tools = READ_TOOLS_EN if question_language(question.text) == "en" else READ_TOOLS
    prompt = assembler.assemble(user, blocks, [], [], [], tools, memories, query_mode=route.mode,
                                query=question.text, defer_ranked_core=True)
    ranked, selected, source_turns, pairs = await service.search_joint(
        user_scope, question.text, mode=route.mode, as_of=route.as_of, before_seq=None, exclude_turn_ids=set(),
        limit=settings.retrieval_limit, has_memories=bool(memories), has_history=bool(corpus),
    )
    prompt.telemetry.candidates = ranked
    assembler.add_ranked_core(prompt, user, blocks, memories, question.text, allow_writes=False)
    if route.mode == "history" and VERBATIM_REQUEST.search(question.text):
        selected_memories = [row for row in selected if isinstance(row, Memory)]
        endpoints = await agent._history_source_turns(user_scope, prompt, [*selected_memories, *memories])
        assembler.add_archival(prompt, user, endpoints, {}, allow_full_budget=True)
    assembler.add_archival(prompt, user, selected, source_turns, pairs=pairs)
    assembler.extend_ranked_core(prompt, user, blocks, memories, question.text, allow_writes=False)
    assembler.remove_redundant_core(prompt, memories, allow_writes=False)
    return prompt, user


async def shadow_case(repo, assembler, question, corpus, prompt, user, *, baseline=None, historical=None):
    info = prompt.telemetry
    before = [item.turn_id for item in info.injected]
    before_cost = info.layers["L3"]
    expected = set(question.evidence)
    base_gold = expected.intersection(source_units(question, corpus, before))

    route = route_query(question.text)
    started = perf_counter()
    result = await apply_local_followup(repo, assembler, prompt, user, question.text, route)
    elapsed = (perf_counter() - started) * 1000
    followup = result.model_dump()
    after = [item.turn_id for item in info.injected]
    old_archive = set(before)
    new_archive = {item.turn_id for item in info.injected if item.layer == "L3" and item.turn_id not in old_archive}
    after_gold = expected.intersection(source_units(question, corpus, after))
    added_sources = {turn_id: corpus[turn_id].turn for turn_id in new_archive if turn_id in corpus}
    allowed_sources = {turn_id for turn_id, turn in added_sources.items() if turn and can_cite_source(turn, user)}
    inactive = (repo.inactive_source_turn_ids(case_scope(question), list(new_archive))
                if new_archive and route.mode == "current" else set())
    timestamp_rejected = [turn_id for turn_id, turn in added_sources.items()
                          if turn and route.as_of is not None and turn.created_at > route.as_of]

    top = info.candidates[:5]
    expanded = list(dict.fromkeys(turn_id for item in top for turn_id in (item.turn_id, item.paired_turn_id)
                                 if turn_id))
    scored = historical["results"]["MemWeave"] if historical else {}
    return {
        "question_id": question.ref, "benchmark": question.benchmark, "corpus_id": question.corpus,
        "task": question.task, "query_mode": route.mode, "evidence_unit": question.evidence_unit,
        "evidence_ids": list(question.evidence),
        "status": "error" if result.error else "ok", "error": result.error,
        "primary_recall_at_5": recall(question, corpus, [entry.turn_id for entry in top]),
        "paired_recall_at_5": recall(question, corpus, expanded), "expanded_turn_count_m": len(expanded),
        "naive_rag_recall_at_m": baseline["naive_rag_recall_at_m"] if baseline else None,
        "injection_hit_rate": recall(question, corpus, after),
        "baseline_injection_hit_rate": recall(question, corpus, before), "disputed_reference": is_disputed_reference(question),
        "local_followup": {**followup, "new_gold_hits": sorted(after_gold - base_gold),
                           "new_l3_source_ids": source_units(question, corpus, sorted(new_archive)),
                           "l3_token_delta": info.layers["L3"] - before_cost},
        "before_l3_tokens": before_cost, "after_l3_tokens": info.layers["L3"],
        "before_gold_hits": sorted(base_gold), "after_gold_hits": sorted(after_gold),
        "lost_gold_hits": sorted(base_gold - after_gold),
        "before_complete_evidence": bool(expected) and base_gold == expected,
        "protection_failures": {"inactive_superseded": sorted(inactive),
                                "cross_scope_or_unknown": sorted(new_archive - allowed_sources),
                                "as_of": sorted(timestamp_rejected)},
        "local_followup_ms": round(elapsed, 3),
        "foreground_tokens": None, "assembly_ms": None, "ttft_ms": None, "judge_correct": None, "rule_correct": None,
        "historical_answers_metrics": {
            key: scored.get(key) for key in ("foreground_tokens", "assembly_ms", "ttft_ms", "judge_correct", "rule_correct")
        } if historical else None,
    }


def failure(question, exc):
    keys = ("primary_recall_at_5", "paired_recall_at_5", "expanded_turn_count_m", "naive_rag_recall_at_m",
            "injection_hit_rate", "foreground_tokens", "assembly_ms", "ttft_ms", "judge_correct", "rule_correct")
    return {"question_id": question.ref, "benchmark": question.benchmark, "corpus_id": question.corpus,
            "task": question.task, "evidence_unit": question.evidence_unit, "evidence_ids": list(question.evidence),
            "status": "error", "error": f"{type(exc).__name__}: {exc}",
            "disputed_reference": is_disputed_reference(question), "local_followup": None, **dict.fromkeys(keys)}


def group_summary(cases):
    ok = [row for row in cases if row["status"] == "ok"]
    annotated = [row for row in ok if row["evidence_ids"]]
    sufficient = [row for row in annotated if row["before_complete_evidence"]]
    triggered = [row for row in ok if row["local_followup"]["triggered"]]
    rates = {key: mean(row[key] for row in annotated) if annotated else None
             for key in ("baseline_injection_hit_rate", "injection_hit_rate")}
    evidence_net = (round(rates["injection_hit_rate"] - rates["baseline_injection_hit_rate"], 10) if annotated else None)
    return {
        "total": len(cases), "ok": len(ok), "errors": len(cases) - len(ok), "annotated": len(annotated),
        "corpora": len({row["corpus_id"] for row in cases}),
        "as_of_questions": sum(row["query_mode"] == "as_of" for row in ok),
        "triggered": len(triggered), "trigger_rate": len(triggered) / len(ok) if ok else None,
        "replaced_cases": sum(bool(row["local_followup"]["replaced_turn_ids"]) for row in ok),
        "rescued_gold_cases": [row["question_id"] for row in annotated if row["local_followup"]["new_gold_hits"]],
        "lost_gold_cases": [row["question_id"] for row in annotated if row["lost_gold_hits"]],
        "fully_annotated_support_cases": len(sufficient),
        "fully_annotated_support_triggers": [row["question_id"] for row in sufficient if row["local_followup"]["triggered"]],
        "fully_annotated_support_trigger_rate": (
            sum(row["local_followup"]["triggered"] for row in sufficient) / len(sufficient) if sufficient else None
        ),
        **rates, "injection_hit_rate_net_change": evidence_net,
        "l3_token_delta": sum(row["local_followup"]["l3_token_delta"] for row in ok),
        "l3_positive_delta_cases": [row["question_id"] for row in ok if row["local_followup"]["l3_token_delta"] > 0],
        "protection_failure_cases": [row["question_id"] for row in ok if any(row["protection_failures"].values())],
    }


async def run(data_root, report_root, counter):
    questions, groups, old_cases = inputs(data_root, report_root)
    decomposition = json.loads((report_root / "v3_3_baseline_decomposition.json").read_text(encoding="utf-8"))
    fair_baselines = {row["question_id"]: row for dataset in decomposition["datasets"].values()
                      for row in dataset["cases"]}
    assembler = Assembler(counter, CONTEXT, OUTPUT)
    results = {}
    with TemporaryDirectory(prefix="memweave-v33-raw-") as folder:
        for label, refs in groups.items():
            cases = []
            by_corpus = defaultdict(list)
            for ref in refs:
                by_corpus[questions[ref].corpus].append(questions[ref])
            for cluster, bundled in by_corpus.items():
                first = bundled[0]
                if label == "tier2_unseen_raw":
                    repo = SQLiteRepository(Path(folder) / f"{cluster}.sqlite")
                    repo.initialize()
                    try:
                        corpus = await replay(first, case_scope(first), repo, counter, enqueue_consolidation=False)
                        job_counts = repo.job_counts()
                        if (repo.list_memories(case_scope(first)) or repo.job_usage().total_tokens
                                or any(job_counts[key] for key in ("pending", "running", "failed"))):
                            raise RuntimeError(f"Unexpected memories, usage or runnable jobs in raw-only {cluster}")
                        for question in bundled:
                            try:
                                prompt, user = await lexical_prompt(repo, assembler, question, corpus, case_scope(question))
                                cases.append(await shadow_case(repo, assembler, question, corpus, prompt, user))
                            except Exception as exc:
                                cases.append(failure(question, exc))
                    finally:
                        repo.close()
                else:
                    with cached_repository(authority_path(data_root, first)) as repo:
                        corpus = await replay(first, case_scope(first), repo, counter, reuse=True) if label != "old_regression" else None
                        for question in bundled:
                            try:
                                if label == "old_regression":
                                    old = old_cases[question.ref]
                                    frozen = await reconstruct_frozen_prompt(repo, question, old, counter=counter)
                                    if not frozen.matches_saved:
                                        raise ValueError(f"Frozen prompt did not match v3.2: {frozen.validation}")
                                    cases.append(await shadow_case(repo, assembler, question, frozen.corpus,
                                                                   frozen.prompt, frozen.user,
                                                                   baseline=fair_baselines[question.ref], historical=old))
                                else:
                                    prompt, user = await lexical_prompt(repo, assembler, question, corpus, case_scope(question))
                                    cases.append(await shadow_case(repo, assembler, question, corpus, prompt, user))
                            except Exception as exc:
                                cases.append(failure(question, exc))
                print(f"{label} {cluster}: {len(cases)}/{len(refs)}", flush=True)
            results[label] = {
                "sampled_refs": refs, "summary": group_summary(cases), "cases": cases,
                "by_benchmark": {name: group_summary([row for row in cases if row["benchmark"] == name])
                                 for name in sorted({row["benchmark"] for row in cases})},
                "by_corpus": {name: group_summary([row for row in cases if row["corpus_id"] == name])
                              for name in sorted(by_corpus)},
            }

    old = results["old_regression"]["summary"]
    held = [results[key]["summary"] for key in ("tier1_same_corpus", "tier2_unseen_raw")]
    all_summaries = [old, *held]
    gate1 = (not old["errors"] and bool(LARGE_FOLLOWUP_TARGETS.intersection(old["rescued_gold_cases"]))
             and (old["injection_hit_rate_net_change"] or 0) > 0 and not old["lost_gold_cases"])
    gate2 = all(not block["errors"] and block["injection_hit_rate_net_change"] is not None
                and block["injection_hit_rate_net_change"] >= 0
                and block["fully_annotated_support_trigger_rate"] is not None
                and block["fully_annotated_support_trigger_rate"] <= 0.05 for block in held)
    gate3 = all(not block["errors"] and not block["l3_positive_delta_cases"]
                and not block["protection_failure_cases"] for block in all_summaries)
    return {
        "seed": SEED, "provider_requests": 0, "chat_window": CONTEXT, "output_reserved": OUTPUT,
        "mode_by_group": {"old_regression": "exact_frozen_v3_2_first_prompt",
                          "tier1_same_corpus": "same_corpus_cached_fts_and_memories_without_dense_or_rerank",
                          "tier2_unseen_raw": "unseen_raw_only_fts_without_memories_dense_or_rerank"},
        "metric_notes": {"evidence_sufficient_proxy": "All annotated source IDs already visible before follow-up. Unannotated cases are excluded.",
                         "answers": "The shadow changes packed evidence only. New answer metrics, foreground provider tokens, assembly and TTFT are null.",
                         "raw_time": "Corpus dates remain in the replay text exactly as in v3.2. The SQLite as-of guard uses stored turn timestamps.",
                         "rank_limits": "Primary and paired recall use the frozen initial list; appended evidence is checked in final injection."},
        "groups": results,
        "shadow_gates": {"1_old_regression_net_rescue_without_loss": "PASS" if gate1 else "FAIL",
                         "2_holdouts_nonnegative_within_false_trigger_limit": "PASS" if gate2 else "FAIL",
                         "3_fixed_tokens_and_scope_guards": "PASS" if gate3 else "FAIL"},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-root", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v3_3_shadow_results.json"))
    args = parser.parse_args()
    counter = TokenCounter(Settings.from_env().token_encoding, calibrated=True)
    report = asyncio.run(run(args.data_root, args.report_root, counter))
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(report["shadow_gates"], flush=True)


if __name__ == "__main__":
    main()
