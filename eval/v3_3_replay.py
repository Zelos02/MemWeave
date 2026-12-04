"""Replay the archived v3.2 first prompt and decompose the paired evidence counts offline."""

import argparse
import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from eval.benchmark_data import Question, load_questions
from eval.phase4 import ReplayTurn, answer_prompt, fitted_context, identifier, recall, replay, source_units
from eval.phase4_diagnose import cached_repository
from memweave.agent.chat import READ_TOOLS, READ_TOOLS_EN, VERBATIM_REQUEST, ChatAgent
from memweave.config import Settings
from memweave.core.budget import Assembler, Prompt, TokenCounter, memory_evidence, turn_evidence
from memweave.core.language import question_language
from memweave.core.memory import MemoryService
from memweave.core.router import route_query
from memweave.schemas import Evidence, Scope, Turn


DATASETS = {
    "locomo": ("locomo10.json", "replay-cache-locomo-v2"),
    "longmemeval": ("longmemeval_s_cleaned.json", "replay-checkpoint-402"),
}


@dataclass
class FrozenPrompt:
    prompt: Prompt
    user: Turn
    corpus: dict[str, ReplayTurn]
    scope: Scope
    matches_saved: bool
    validation: dict


def authority_path(data_root: Path, question: Question) -> Path:
    return (data_root / DATASETS[question.benchmark][1]
            / identifier(f"{question.benchmark}|{question.corpus}") / "benchmark.db")


def case_scope(question: Question) -> Scope:
    return Scope(tenant_id="benchmark", user_id=identifier(f"{question.benchmark}|{question.corpus}"),
                 project_id=question.benchmark, task_id="conversation", session_id="qa-" + identifier(question.ref))


def archived_ranking(trace: list[dict]) -> tuple[list[dict], list[dict]]:
    """The admitted ranks were compacted after tail pruning; recover all original positions."""
    admitted = sorted((row for row in trace if row["stage"] == "selected_for_assembly"), key=lambda row: row["rank"])
    pruned = {row["rank"]: row for row in trace if row.get("drop_reason") == "rerank_tail_pruned"
              and row["stage"] == "shortlist"}
    after_head = sorted((row for row in trace if row.get("drop_reason") == "retrieval_limit"
                         and row["stage"] == "shortlist"), key=lambda row: row["rank"])
    selected = iter(admitted)
    head = [pruned[rank] if rank in pruned else next(selected) for rank in range(1, len(admitted) + len(pruned) + 1)]
    return head + after_head, admitted


async def reconstruct_frozen_prompt(
    repo, question: Question, case: dict, *, counter: TokenCounter, context_window: int = 4096,
    output_tokens: int = 640,
) -> FrozenPrompt:
    scope = case_scope(question)
    saved = case["results"]["MemWeave"]
    query = question.text
    route = route_query(query)
    corpus = await replay(question, scope, repo, counter, reuse=True)
    turns = {key: item.turn for key, item in corpus.items() if item.turn is not None}
    ranked, admitted = archived_ranking(saved["evidence_trace"])
    memory_ids = list(dict.fromkeys(row["memory_id"] for row in ranked if row.get("memory_id")))
    memories = {row.memory_id: row for row in repo.get_visible_memories(scope, memory_ids, route.mode, route.as_of)}
    sources = {row.turn_id: row for row in repo.get_visible_turns(
        scope, list(dict.fromkeys(mem.source_turn_id for mem in memories.values())), as_of=route.as_of,
    )}

    def to_evidence(row: dict) -> Evidence:
        if memory_id := row.get("memory_id"):
            evidence = memory_evidence(memories[memory_id], scope=scope)
        else:
            evidence = turn_evidence(turns[row["turn_id"]], "L3")
        return evidence.model_copy(update={"paired_turn_id": row.get("paired_turn_id"),
                                          "rerank_score": row.get("rerank_score")})

    candidates = [to_evidence(row) for row in ranked]
    entries = [memories[row["memory_id"]] if row.get("memory_id") else turns[row["turn_id"]] for row in admitted]
    pairs = {row["turn_id"]: turns[row["paired_turn_id"]] for row in admitted if row.get("paired_turn_id")}
    tools = READ_TOOLS_EN if question_language(query) == "en" else READ_TOOLS
    settings = Settings(max_tokens=context_window, output_tokens=output_tokens)
    assembler = Assembler(counter, context_window, output_tokens)
    content = answer_prompt(question)
    user = Turn(**scope.model_dump(), turn_id="00000000-0000-4000-8000-000000000000", turn_seq=0, role="user",
                content=content, token_count=counter(content), created_at=datetime.now(UTC))
    blocks = repo.get_core_blocks(scope)
    recent = repo.recent_turns(scope, settings.recent_turns)
    current_memories = repo.list_memories(scope)
    summary = repo.get_session_summary(scope)
    archived_tools = repo.recent_tool_results(scope, settings.recent_turns)
    if route.as_of is not None:
        blocks = [block for block in blocks if block.updated_at <= route.as_of]
        recent = [turn for turn in recent if turn.created_at <= route.as_of]
        archived_tools = [item for item in archived_tools if item.created_at <= route.as_of]
        if summary and summary.updated_at > route.as_of:
            summary = None

    prompt = assembler.assemble(user, blocks, recent, [], [], tools, current_memories, summary=summary,
                                tool_results=archived_tools, query_mode=route.mode, query=query, defer_ranked_core=True)
    prompt.telemetry.candidates = candidates
    assembler.add_ranked_core(prompt, user, blocks, current_memories, query, allow_writes=False)
    if route.mode == "history" and VERBATIM_REQUEST.search(query):
        # These benchmark prompts are transient. The repository-only path has no LLM dependency.
        chat = ChatAgent(MemoryService(repo, None, None), None, settings, counter)
        relevant = [memories[row["memory_id"]] for row in admitted if row.get("memory_id")]
        endpoints = await chat._history_source_turns(scope, prompt, [*relevant, *current_memories])
        assembler.add_archival(prompt, user, endpoints, {}, allow_full_budget=True)
    assembler.add_archival(prompt, user, entries, sources, pairs=pairs)
    assembler.extend_ranked_core(prompt, user, blocks, current_memories, query, allow_writes=False)
    assembler.remove_redundant_core(prompt, current_memories, allow_writes=False)

    refs = source_units(question, corpus, [item.turn_id for item in prompt.telemetry.injected])
    truncated = source_units(question, corpus, prompt.telemetry.truncated_turn_ids)
    top_refs = source_units(question, corpus, [turn_id for item in candidates[:5]
                                             for turn_id in (item.turn_id, item.paired_turn_id)])
    checks = {
        "query_mode": route.mode == saved["query_mode"],
        "layers": prompt.telemetry.layers == saved["assembly_layer_tokens"],
        "ranked_top5_sources": top_refs == saved["top5_source_ids"],
        "ordered_injected_sources": refs == saved["injected_source_ids"],
        "ordered_truncated_sources": truncated == saved["truncated_source_ids"],
    }
    return FrozenPrompt(prompt, user, corpus, scope, all(checks.values()), checks)


def decompose(counter: TokenCounter, question: Question, case: dict, frozen: FrozenPrompt, repo) -> dict:
    prompt = frozen.prompt
    legacy = case["results"]["MemWeave"]
    candidates = prompt.telemetry.candidates[:5]
    primary = [item.turn_id for item in candidates if item.turn_id]
    expanded = list(dict.fromkeys(turn_id for item in candidates for turn_id in (item.turn_id, item.paired_turn_id)
                                 if turn_id))
    m = len(expanded)
    naive_at_5 = case["results"]["Naive-RAG"]["current_mode_recall_at_5"]
    naive_at_m = None
    dense_status = "no_annotated_denominator" if naive_at_5 is None else "historic_dense_ranks_not_retained"
    bounds = None
    if naive_at_5 is not None and m >= 5:
        gold_count = len(set(question.evidence))
        hits = round(naive_at_5 * gold_count)
        bounds = [hits / gold_count, min(gold_count, hits + m - 5) / gold_count]
        if m == 5:
            naive_at_m, dense_status = naive_at_5, "exact_saved_at_5"
        elif bounds[0] == bounds[1]:
            naive_at_m, dense_status = bounds[0], "exact_saturated_saved_at_5"

    layer_tokens = Counter({"L0": prompt.telemetry.layers["L0"], "L3_memory": 0, "L3_raw_turn": 0, "tool": 0})
    archive = [item for item in prompt.telemetry.injected if item.layer == "L3"]
    for message, evidence in zip(prompt.archival, archive, strict=True):
        layer_tokens["L3_memory" if evidence.kind == "memory" else "L3_raw_turn"] += counter.message(message)
    if layer_tokens["L3_memory"] + layer_tokens["L3_raw_turn"] != prompt.telemetry.layers["L3"]:
        raise ValueError("Archived prompt message accounting differs from aggregate L3")
    budget = prompt.telemetry.history_budget
    fts_ids = [turn.turn_id for turn in repo.search_turns_fts(frozen.scope, question.text, m)
               if turn.turn_id in frozen.corpus] if m else []
    fts_packed = fitted_context(fts_ids, frozen.corpus, counter, budget, stop_on_overflow=False)
    fts_tokens = sum(counter.message({"role": "user", "content": frozen.corpus[key].content}) for key in fts_packed)
    return {
        "question_id": question.ref, "corpus_id": question.corpus, "task": question.task,
        "evidence_unit": question.evidence_unit, "evidence_ids": list(question.evidence), "status": "ok",
        "primary_recall_at_5": recall(question, frozen.corpus, primary),
        "paired_recall_at_5": recall(question, frozen.corpus, expanded),
        "expanded_turn_count_m": m, "expanded_turn_ids": expanded,
        "naive_rag_recall_at_m": naive_at_m, "naive_rag_recall_at_m_bounds": bounds,
        "naive_rag_recall_at_m_status": dense_status,
        "injection_hit_rate": legacy["injection_hit_rate"],
        "disputed_reference": case["disputed_reference"],
        "equal_history_budget": {
            "history_token_budget": budget,
            "memweave_reconstructed_first_prompt_tokens": dict(layer_tokens),
            "memweave_reconstructed_first_prompt_injection_hit_rate": recall(
                question, frozen.corpus, [item.turn_id for item in prompt.telemetry.injected],
            ),
            "memweave_historic_subsequent_tool_tokens": None,
            "naive_rag_historic_per_kind_tokens": None,
            "naive_rag_historic_injection_hit_rate_at_5": case["results"]["Naive-RAG"]["injection_hit_rate"],
            "fts_same_m_proxy": {
                "recall_at_m": recall(question, frozen.corpus, fts_ids),
                "injection_hit_rate": recall(question, frozen.corpus, fts_packed),
                "injected_tokens": {"L0": 0, "L3_memory": 0, "L3_raw_turn": fts_tokens, "tool": 0},
                "injected_source_ids": source_units(question, frozen.corpus, fts_packed),
            },
        },
        "frozen_prompt_matches_saved": frozen.matches_saved, "frozen_prompt_validation": frozen.validation,
        "local_followup": None,
        **{key: legacy[key] for key in ("foreground_tokens", "assembly_ms", "ttft_ms", "judge_correct", "rule_correct")},
    }


async def run(data_root: Path, report_root: Path, counter: TokenCounter) -> dict:
    datasets = {}
    for name, (file, _) in DATASETS.items():
        source = report_root / f"phase4_{name}_live_v3_2.json"
        old = json.loads(source.read_text(encoding="utf-8"))
        by_id = {case["question_id"]: case for case in old["cases"]}
        questions = {q.ref: q for q in load_questions(data_root / file, name) if q.ref in by_id}
        if set(questions) != set(by_id):
            raise ValueError(f"Cached report does not match dataset questions: {name}")
        rows = []
        for ref, case in by_id.items():
            question = questions[ref]
            with cached_repository(authority_path(data_root, question)) as repo:
                frozen = await reconstruct_frozen_prompt(
                    repo, question, case, counter=counter, context_window=old["context_windows"]["same_budget"],
                    output_tokens=old["context_windows"]["output"],
                )
                rows.append(decompose(counter, question, case, frozen, repo))
        available = [value for row in rows if (value := row["naive_rag_recall_at_m"]) is not None]
        bounds = [row["naive_rag_recall_at_m_bounds"] for row in rows if row["naive_rag_recall_at_m_bounds"] is not None]
        annotated_rows = [row for row in rows if row["evidence_ids"]]
        datasets[name] = {
            "source_report": source.name, "questions": len(rows), "annotated_questions": len(annotated_rows),
            "primary_recall_at_5": sum(row["primary_recall_at_5"] for row in annotated_rows) / len(annotated_rows),
            "paired_recall_at_5": sum(row["paired_recall_at_5"] for row in annotated_rows) / len(annotated_rows),
            "expanded_turn_count_m": dict(sorted(Counter(row["expanded_turn_count_m"] for row in annotated_rows).items())),
            "naive_rag_exact_at_m_questions": len(available),
            "naive_rag_exact_at_m_subset_macro_recall": sum(available) / len(available) if available else None,
            "naive_rag_at_m_macro_recall_bounds": [sum(values) / len(values) for values in zip(*bounds)] if bounds else None,
            "frozen_prompt_matches_saved": sum(row["frozen_prompt_matches_saved"] for row in rows),
            "cases": rows,
        }
    return {
        "provider_requests": 0,
        "method": {
            "frozen_assembly": "Archived rank traces hydrate scoped memories, turns and pairs from SQLite copies and use the v3.2 assembler. First-prompt estimates are checked against the saved layer, source and truncation lists. No subsequent tool transcript is reconstructed.",
            "dense_naive_at_m": "The historical dense path discarded ranks past five before packing, and retained neither query vectors nor per-kind costs. M=5 values are exact saved recalls. For M>5, complete recall at five is still exact. The other dense equal-count values are null and have monotonic evidence bounds where defined.",
            "same_budget_proxy": "FTS is a provider-free raw-turn sensitivity comparator with M turns and the same assembly history allowance. It is not the historical dense Naive-RAG ranking. Token splits count actual packed messages with the local calibrated tokenizer.",
        },
        "datasets": datasets,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-root", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v3_3_baseline_decomposition.json"))
    args = parser.parse_args()
    counter = TokenCounter(Settings.from_env().token_encoding, calibrated=True)
    report = asyncio.run(run(args.data_root, args.report_root, counter))
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, block in report["datasets"].items():
        print(f"{name}: {block['frozen_prompt_matches_saved']}/{block['questions']} saved prompts reproduced")


if __name__ == "__main__":
    main()
