"""Compare saved Phase 4 evidence with provider-free lexical and assembly replays."""

import argparse
import asyncio
import json
import shutil
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from eval.benchmark_data import load_questions
from eval.phase4 import answer_prompt, identifier, replay
from memweave.agent.chat import READ_TOOLS
from memweave.config import Settings
from memweave.core import budget
from memweave.core.memory import MemoryService
from memweave.core.router import route_query
from memweave.schemas import Scope, Turn
from memweave.storage.sqlite_store import SQLiteRepository


DATASETS = {
    "locomo": (
        "locomo10.json", "replay-cache-locomo-v2", ("conv-26:84", "conv-26:27", "conv-26:85", "conv-26:11"),
    ),
    "longmemeval": ("longmemeval_s_cleaned.json", "replay-checkpoint-402", ("0a995998", "6a1eabeb")),
}
POLICIES = (
    ("v3_1_fts", 6, 45),
    ("l0_slots_7", 7, 45),
    ("l0_slots_8", 8, 45),
    ("l3_soft_50", 6, 50),
    ("l3_soft_55", 6, 55),
    ("l3_soft_65", 6, 65),
)


class LexicalMemoryService(MemoryService):
    async def _dense_routes(self, scope, query, memory_limit, turn_limit):
        return [], []


@contextmanager
def cached_repository(authority: Path):
    with TemporaryDirectory(prefix="memweave-phase4-diagnose-") as work:
        copy = Path(work) / authority.name
        shutil.copyfile(authority, copy)
        wal = authority.with_name(authority.name + "-wal")
        if wal.is_file():
            shutil.copyfile(wal, copy.with_name(wal.name))
        with closing(SQLiteRepository(copy)) as repo:
            yield repo


def stable_injection_prefix(cases: list[dict]) -> list[str]:
    prefix = []
    for refs in zip(*(case["results"]["MemWeave"]["injected_source_ids"] for case in cases)):
        if len(set(refs)) != 1:
            break
        prefix.append(refs[0])
    return prefix


def saved_sources(case: dict) -> dict:
    saved = case["results"]["MemWeave"]
    return {key: saved.get(key) for key in (
        "top5_source_ids", "top5_source_pairs", "injected_source_ids", "truncated_source_ids", "assembly_layer_tokens",
    )}


def historical_observation(ref, old, current, stable_v2_prefix, inactive, mode):
    if ref in current["injected_source_ids"]:
        return "saved_injected_truncated" if ref in (current["truncated_source_ids"] or ()) else "saved_injected"
    if ref in inactive and mode == "current":
        return "inactive_superseded_guard"
    if ref in current["top5_source_ids"]:
        return "saved_top5_not_injected_exact_stage_unknown"
    if ref in old["injected_source_ids"] and ref in stable_v2_prefix:
        return "lost_from_v2_stable_injection_prefix_v3_1_stage_unknown"
    return "absent_from_saved_top5_and_injection_exact_stage_unknown"


def source_state(repo, scope, source_turns, blocks, memories):
    watched = {row.turn.turn_id: ref for ref, row in source_turns.items() if row.turn is not None}
    inactive = repo.inactive_source_turn_ids(scope, list(watched))
    slots = defaultdict(set)
    for memory in memories:
        if memory.status != "active" or not memory.slot_key or memory.source_turn_id not in watched:
            continue
        key = "user_profile" if memory.memory_type == "preference" else memory.memory_type
        if any(block.block_type == key and memory.slot_key in block.content_json
               and block.content_json[memory.slot_key] == memory.value for block in blocks):
            slots[watched[memory.source_turn_id]].add(memory.slot_key)
    return {watched[turn_id] for turn_id in inactive}, {ref: sorted(keys) for ref, keys in slots.items()}


def replay_assembly(assembler, user, blocks, current_memories, candidates, selected, sources, pairs, query, mode, refs):
    trace = []
    prompt = assembler.assemble(user, blocks, [], [], [], READ_TOOLS, current_memories,
                                query_mode=mode, query=query, defer_ranked_core=True, trace=trace)
    prompt.telemetry.candidates = candidates
    assembler.add_ranked_core(prompt, user, blocks, current_memories, query, allow_writes=False,
                              max_slots=budget.L0_LARGE_MAX_SLOTS)
    assembler.add_archival(prompt, user, selected, sources, pairs=pairs)
    injected = defaultdict(list)
    for row in prompt.telemetry.injected:
        if row.turn_id in refs and row.layer not in injected[refs[row.turn_id]]:
            injected[refs[row.turn_id]].append(row.layer)
    return {
        "injected_sources": dict(injected),
        "selected_l0_slots": [row.slot_key for row in prompt.telemetry.injected if row.layer == "L0"],
        "assembly_layer_tokens": prompt.telemetry.layers,
        "history_budget": prompt.telemetry.history_budget,
        "trace": trace,
    }


def referenced_trace(trace, refs, expected):
    rows = []
    for row in trace:
        turn_ref = refs.get(row.turn_id)
        pair_ref = refs.get(row.paired_turn_id)
        if turn_ref in expected or pair_ref in expected:
            details = row.model_dump(exclude={"turn_id", "paired_turn_id"}, exclude_none=True)
            rows.append({**details, "source_ref": turn_ref, "paired_source_ref": pair_ref})
    return rows


def saved_candidate_prefix(saved, source_turns):
    paired_users = {user: assistant for user, assistant in saved["top5_source_pairs"] or ()}
    paired_assistants = {assistant: user for user, assistant in paired_users.items()}
    seen = set()
    rows = []
    for ref in saved["top5_source_ids"]:
        representative = paired_users.get(ref, ref)
        if representative not in seen and representative in source_turns:
            seen.add(representative)
            item = budget.turn_evidence(source_turns[representative].turn, "L3")
            preceding = paired_assistants.get(representative)
            if preceding in source_turns:
                item = item.model_copy(update={"paired_turn_id": source_turns[preceding].turn.turn_id})
            rows.append(item)
    return rows


def archived_source_cost(assembler, user, source_turn, history):
    prompt = assembler.assemble(user, [], [], [], [], READ_TOOLS, [])
    raw = assembler._archival_turn(source_turn, prompt.telemetry.history_budget, allow_truncate=False)
    memory_costs = []
    for memory in history:
        if memory.source_turn_id != source_turn.turn_id or memory.status != "active":
            continue
        archived = assembler.assemble(user, [], [], [], [], READ_TOOLS, [])
        assembler.add_archival(archived, user, [memory], {source_turn.turn_id: source_turn}, allow_full_budget=True)
        if archived.archival:
            memory_costs.append(archived.telemetry.layers["L3"])
    return {"full_turn_tokens": raw[2] if raw else None, "active_memory_tokens": sorted(memory_costs)}


async def diagnose_case(question, old_case, current_case, stable_v2_prefix, authority, context, output, limit, counter):
    scope = Scope(tenant_id="benchmark", user_id=identifier(f"{question.benchmark}|{question.corpus}"),
                  project_id=question.benchmark, task_id="conversation", session_id="qa-" + identifier(question.ref))
    with cached_repository(authority) as repo:
        corpus = await replay(question, scope, repo, counter, reuse=True)
        refs = {turn_id: row.ref for turn_id, row in corpus.items()}
        source_turns = {row.ref: row for row in corpus.values()}
        expected = set(question.evidence)
        core_blocks = repo.get_core_blocks(scope)
        current_memories = repo.list_memories(scope)
        history = repo.list_memories(scope, query_mode="history")
        inactive, core_slots = source_state(
            repo, scope, {ref: source_turns[ref] for ref in expected if ref in source_turns}, core_blocks, history,
        )
        route = route_query(question.text)
        service = LexicalMemoryService(repo, None, None)
        trace = []
        candidates, selected, sources, pairs = await service.search_joint(
            scope, question.text, mode=route.mode, as_of=route.as_of, before_seq=None, exclude_turn_ids=set(),
            limit=limit, has_memories=bool(current_memories), has_history=True, trace=trace,
        )

    content = answer_prompt(question)
    user = Turn(**scope.model_dump(), turn_id="00000000-0000-4000-8000-000000000000", turn_seq=0, role="user",
                content=content, token_count=counter(content), created_at=datetime.now(UTC))
    assembler = budget.Assembler(counter, context, output)
    old, current = saved_sources(old_case), saved_sources(current_case)
    trials = {}
    baseline_hit = set()
    for label, l0_slots, l3_percent in POLICIES:
        with patch.object(budget, "L0_LARGE_MAX_SLOTS", l0_slots), patch.object(budget, "L3_SOFT_PERCENT", l3_percent):
            trial = replay_assembly(assembler, user, core_blocks, current_memories, candidates, selected, sources, pairs,
                                    question.text, route.mode, refs)
        matched = expected & trial["injected_sources"].keys()
        if label == "v3_1_fts":
            baseline_hit = matched
        trial["trace"] = referenced_trace(trial["trace"], refs, expected)
        trials[label] = {**trial, "l0_slots": l0_slots, "l3_percent": l3_percent,
                         "injected_gold": sorted(matched), "rescued_gold": sorted(matched - baseline_hit),
                         "lost_gold": sorted(baseline_hit - matched)}

    prefix_candidates = saved_candidate_prefix(current, source_turns)
    prefix_trials = {}
    for slots in (6, 7, 8):
        with patch.object(budget, "L0_LARGE_MAX_SLOTS", slots):
            trial = replay_assembly(assembler, user, core_blocks, current_memories, prefix_candidates, [], {}, {},
                                    question.text, route.mode, refs)
        prefix_trials[str(slots)] = {
            "injected_gold_in_l0": sorted(expected & trial["injected_sources"].keys()),
            "l0_tokens": trial["assembly_layer_tokens"]["L0"],
            "trace": referenced_trace(trial["trace"], refs, expected),
        }
    history_budget = trials["v3_1_fts"]["history_budget"]
    caps = current["assembly_layer_tokens"]
    return {
        "question_id": question.ref, "dataset": question.benchmark, "query_mode": route.mode,
        "expected_evidence": list(question.evidence), "saved_v2": old, "saved_v3_1": current,
        "estimated_saved_v3_1_remaining_l3": min(history_budget - sum(caps.values()), history_budget * 45 // 100 - caps["L3"]),
        "saved_evidence_observations": {
            ref: {"observation": historical_observation(ref, old, current, stable_v2_prefix, inactive, route.mode),
                  "current_core_slots": core_slots.get(ref, []), "superseded_only": ref in inactive,
                  "standalone_archive_cost": archived_source_cost(assembler, user, source_turns[ref].turn, history)
                  if ref in source_turns else None}
            for ref in question.evidence
        },
        "saved_top5_prefix_only_l0_trials": prefix_trials,
        "lexical_replay": {
            "ranked_source_refs": [refs[row.turn_id] for row in candidates if row.turn_id in refs],
            "retrieval_trace": referenced_trace(trace, refs, expected),
            "single_parameter_trials": trials,
        },
    }


async def diagnose(data_root: Path, report_root: Path) -> dict:
    settings = Settings.from_env()
    # The default calibrated counter uses a verified local cache or a local fallback.
    counter = budget.TokenCounter(calibrated=True)
    results = []
    for name, (file, cache, ids) in DATASETS.items():
        old = json.loads((report_root / f"phase4_{name}_live_v2.json").read_text(encoding="utf-8"))
        current = json.loads((report_root / f"phase4_{name}_live_v3_1.json").read_text(encoding="utf-8"))
        old_cases = {row["question_id"]: row for row in old["cases"]}
        current_cases = {row["question_id"]: row for row in current["cases"]}
        questions = {question.ref: question for question in load_questions(data_root / file, name) if question.ref in ids}
        prefix = stable_injection_prefix(old["cases"])
        context, output = current["context_windows"]["same_budget"], current["context_windows"]["output"]
        for ref in ids:
            question = questions[ref]
            authority = data_root / cache / identifier(f"{name}|{question.corpus}") / "benchmark.db"
            results.append(await diagnose_case(question, old_cases[ref], current_cases[ref], prefix, authority,
                                               context, output, settings.retrieval_limit, counter))
    return {
        "provider_requests": 0,
        "method": "Existing reports provide the historical Top 5, injected and truncated source IDs. "
                  "Scoped authority copies prove current source state. FTS-only trials run the same lexical ranking for "
                  "each policy. They do not reproduce the old dense retrieval or external rerank without those original "
                  "query vectors and scores. The saved Top 5 prefix trials test L0 with unknown lower-ranked candidates "
                  "omitted and without scores. An unobserved stage is left unknown. Remaining budget and standalone "
                  "archive costs are reconstructed with a local-only token counter and current prompt template.",
        "cases": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-root", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/phase4_v3_2_diagnosis.json"))
    options = parser.parse_args(argv)
    report = asyncio.run(diagnose(options.data_root, options.report_root))
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Reviewed {len(report['cases'])} cases with zero provider requests. Output: {options.output}")


if __name__ == "__main__":
    main()
