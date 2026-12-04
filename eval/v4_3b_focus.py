"""Replay the first 0a995998 prompt against the frozen v4.3 ranking, without providers."""

import argparse
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from eval import phase4
from eval.benchmark_data import dataset_rows, longmemeval_question
from eval.phase4_diagnose import cached_repository
from eval.v3_3_replay import archived_ranking, authority_path, case_scope
from eval.v4_0a_shadow import CONTEXT_WINDOW, OUTPUT_TOKENS
from eval.v4_holdout_manifest import file_hash
from memweave.agent.chat import ChatAgent
from memweave.config import Settings
from memweave.core import budget
from memweave.core.budget import Assembler, TokenCounter, memory_evidence, turn_evidence
from memweave.core.router import route_query
from memweave.llm import LLMDelta, json_text


QUESTION = "0a995998"
SOURCE = "answer_afa9873b_2:11"
KEY_SENTENCE = ("I think I'll take a break and pick up my dry cleaning for the navy blue blazer "
                "I wore to a meeting a few weeks ago.")
FROZEN_PERCENT = 55


class FrozenRankedEvidence:
    def __init__(self, repo, question, corpus, saved):
        self.repo = repo
        scope = case_scope(question)
        route = route_query(question.text)
        ranked, admitted = archived_ranking(saved["evidence_trace"])
        memory_ids = list(dict.fromkeys(row["memory_id"] for row in ranked if row.get("memory_id")))
        memories = {row.memory_id: row for row in repo.get_visible_memories(scope, memory_ids, route.mode, route.as_of)}
        source_ids = list(dict.fromkeys(memory.source_turn_id for memory in memories.values()))
        sources = {row.turn_id: row for row in repo.get_visible_turns(scope, source_ids, as_of=route.as_of)}
        raw_ids = list(dict.fromkeys(key for row in ranked for key in (row.get("turn_id"), row.get("paired_turn_id")) if key))
        turns = {turn.turn_id: turn for turn in repo.get_visible_turns(scope, raw_ids, as_of=route.as_of)}
        if any(corpus[key].turn != turn for key, turn in turns.items()):
            raise ValueError("A ranked source differs from the original replay authority")

        candidates = []
        for row in ranked:
            if memory_id := row.get("memory_id"):
                evidence = memory_evidence(memories[memory_id], scope=scope)
            else:
                evidence = turn_evidence(turns[row["turn_id"]], "L3")
            candidates.append(evidence.model_copy(update={"paired_turn_id": row.get("paired_turn_id"),
                                                          "rerank_score": row.get("rerank_score")}))
        entries = [memories[row["memory_id"]] if row.get("memory_id") else turns[row["turn_id"]] for row in admitted]
        pairs = {row["turn_id"]: turns[row["paired_turn_id"]] for row in admitted if row.get("paired_turn_id")}

        def ref(key):
            return corpus[key].ref if key in corpus else None

        observed = [{"rank": rank, "source_id": ref(row.turn_id), "paired_source_id": ref(row.paired_turn_id),
                     "rerank_score": row.rerank_score} for rank, row in enumerate(candidates, start=1)]
        if observed != saved["post_rerank_shortlist"]:
            raise ValueError("Reconstructed rerank order, paired sources or scores differ from v4.3")
        self.ranking = candidates, entries, sources, pairs
        self.admitted = [{"rank": row["rank"], "source_id": ref(row.get("turn_id")),
                          "paired_source_id": ref(row.get("paired_turn_id"))} for row in admitted]

    async def search_joint(self, scope, query, **kwargs):
        return self.ranking


class CaptureFirstRequest:
    async def stream(self, messages, *, tools, max_tokens):
        self.messages = messages
        self.tools = tools
        self.max_tokens = max_tokens
        yield LLMDelta(text="Offline assembly only.")


class BudgetInspection(Assembler):
    def add_archival(self, prompt, user, entries, sources, **kwargs):
        info = prompt.telemetry
        before = {key: info.layers[key] for key in ("L0", "L1", "L2")}
        super().add_archival(prompt, user, entries, sources, **kwargs)
        if entries and not kwargs.get("allow_full_budget"):
            self.layers_before_archive = before
            self.layers_after_archive = {key: info.layers[key] for key in before}


async def measure(question, corpus, ranking, counter, percent):
    settings = Settings(max_tokens=CONTEXT_WINDOW, output_tokens=OUTPUT_TOKENS,
                        enable_entity_graph=True, enable_temporal_index=True)
    capture = CaptureFirstRequest()
    agent = ChatAgent(ranking, capture, settings, counter)
    assembler = BudgetInspection(counter, settings.max_tokens, settings.output_tokens)
    agent.assembler = assembler
    info = None
    with patch.object(budget, "L3_TOP_EVIDENCE_SOFT_PERCENT", percent):
        async for event, payload in agent.events(case_scope(question), phase4.answer_prompt(question), read_only=True,
                                                 persist_turn=False, retrieval_query=question.text, collect_evidence_trace=True):
            if event == "done":
                info = payload["telemetry"]
    if info is None or info.usage["provider_calls"] != 1 or not hasattr(capture, "messages"):
        raise ValueError("No first prompt was assembled within the context window")

    archive_trace = [{**event.model_dump(exclude_none=True), "source_id": corpus[event.turn_id].ref}
                     for event in info.evidence_trace if event.stage == "assembly" and event.layer == "L3"]
    archive_rows = {}
    for message in capture.messages:
        if message["role"] != "system" or not message["content"].startswith("Archived source turn\n"):
            continue
        data = json.loads(message["content"].split("\n", 1)[1])
        src = corpus[data["turn_id"]]
        archive_rows[src.ref] = {"content": data["content"], "message_tokens": counter.message(message),
                                 "truncated": data["turn_id"] in info.truncated_turn_ids,
                                 "unchanged_text": data["content"] == src.content}

    slots = []
    turns_by_ref = {row.ref: row.turn for row in corpus.values()}
    for row in ranking.admitted[:6]:
        slot = {**row, "sources": []}
        for source in (row["paired_source_id"], row["source_id"]):
            if source is None:
                continue
            turn = turns_by_ref[source]
            archive = archive_rows.get(source, {})
            full = assembler._archival_turn(turn, settings.max_tokens, allow_truncate=False, language="en")
            slot["sources"].append({"source_id": source, "raw_content_tokens": counter(turn.content),
                                    "full_archive_message_tokens": full[2], "injected": bool(archive),
                                    "message_tokens": archive.get("message_tokens", 0),
                                    "truncated": archive.get("truncated"), "unchanged_text": archive.get("unchanged_text"),
                                    "trace": [event for event in archive_trace if event["source_id"] == source]})
        slot["message_tokens"] = sum(source["message_tokens"] for source in slot["sources"])
        slots.append(slot)

    focus = archive_rows.get(SOURCE, {})
    encoded_input = counter.messages(capture.messages) + counter(json_text(capture.tools))
    top_cap = max(info.quotas["L3"], info.history_budget * percent // 100)
    tail_cap = assembler._soft_archive_budget(info)
    head_tokens = sum(slot["message_tokens"] for slot in slots[:4])
    free_before_archive = info.history_budget - sum(assembler.layers_before_archive.values())
    return {"top5_soft_percent": percent, "tail_soft_percent": budget.L3_SOFT_PERCENT,
            "max_tokens": info.max_tokens, "history_budget": info.history_budget, "reserved": info.reserved,
            "quotas": info.quotas, "layers": info.layers, "rendered_input_tokens": encoded_input,
            "rendered_total_with_output_reserve": encoded_input + capture.max_tokens,
            "layers_before_archive": assembler.layers_before_archive, "layers_after_archive": assembler.layers_after_archive,
            "free_before_archive": free_before_archive, "top5_cap_tokens": top_cap, "tail_cap_tokens": tail_cap,
            "raw_turn_cap_tokens": budget.L3_RAW_TURN_CAP, "paired_assistant_cap_tokens": budget.L3_PAIRED_ASSISTANT_CAP,
            "first_four_ranks_tokens": head_tokens,
            "rank5_room_tokens": max(0, min(top_cap, free_before_archive) - head_tokens),
            "rank6_room_tokens": max(0, min(tail_cap, free_before_archive) - head_tokens - slots[4]["message_tokens"]),
            "focus": {"source_id": SOURCE, "injected": bool(focus), **focus,
                      "contains_key_sentence": KEY_SENTENCE in focus.get("content", "")},
            "ranked_archive_slots": slots, "archive_trace": archive_trace}


async def run(data, frozen):
    frozen_case = next(row for row in json.loads(frozen.read_text(encoding="utf-8"))["stage2"]["stages"]
                       ["old-longmemeval"]["cases"] if row["question_id"] == QUESTION)
    saved = frozen_case["results"]["arm3_4"]
    raw = next(row for row in dataset_rows(data / "longmemeval_s_cleaned.json") if row["question_id"] == QUESTION)
    question = longmemeval_question(raw)
    if question.text != frozen_case["question"] or list(question.evidence) != frozen_case["evidence_ids"]:
        raise ValueError("Frozen case metadata differs from the public question")
    source_path = authority_path(data, question)
    authority_hash = file_hash(source_path)
    counter = TokenCounter(calibrated=True)
    with cached_repository(source_path) as repo:
        # All repository reads now use query-only handles. Reject any write protocol call as well.
        connection = repo._connection

        def read_only_connection(*, write=False):
            if write:
                raise ValueError("The offline assembly replay must not mutate the cache copy")
            return connection()

        with patch.object(repo, "_connection", read_only_connection):
            corpus = await phase4.replay(question, case_scope(question), repo, counter, reuse=True, enqueue_consolidation=False)
            ranking = FrozenRankedEvidence(repo, question, corpus, saved)
            control = await measure(question, corpus, ranking, counter, FROZEN_PERCENT)
            updated = await measure(question, corpus, ranking, counter, budget.L3_TOP_EVIDENCE_SOFT_PERCENT)

    frozen_trace = [row for row in saved["evidence_trace"] if row["stage"] == "assembly" and row["layer"] == "L3"]
    criteria = {
        "frozen_history_budget": control["history_budget"] == saved["history_budget"],
        "frozen_quotas": control["quotas"] == saved["assembly_quotas"],
        "frozen_layer_token_counts": control["layers"] == saved["assembly_layer_tokens"],
        "frozen_archive_trace": control["archive_trace"] == frozen_trace,
        "frozen_target_truncated": control["focus"]["truncated"] is True and not control["focus"]["contains_key_sentence"],
        "rank5_complete": updated["focus"]["injected"] and updated["focus"]["unchanged_text"] is True
        and updated["focus"]["truncated"] is False and updated["focus"]["contains_key_sentence"],
        "rank6_45pct_cap": updated["rank6_room_tokens"] == 0 and updated["ranked_archive_slots"][5]["message_tokens"] == 0
        and updated["ranked_archive_slots"][5]["sources"][0]["trace"][0]["drop_reason"] == "l3_budget_cap",
        "total_budget_respected": all(row["rendered_total_with_output_reserve"] <= CONTEXT_WINDOW for row in (control, updated)),
        "protected_layers_unchanged": control["layers_before_archive"] == control["layers_after_archive"]
        == updated["layers_before_archive"] == updated["layers_after_archive"]
        and all(control["layers"][key] == updated["layers"][key] for key in ("L0", "L1", "L2")),
        "authority_sha256_unchanged": file_hash(source_path) == authority_hash,
    }
    return {"pass": all(criteria.values()), "checks": criteria, "question_id": QUESTION,
            "source_id": SOURCE, "third_item_key_sentence": KEY_SENTENCE, "provider_requests": 0,
            "token_counter": counter.encoding.name if counter.encoding is not None else "calibrated_local_estimator",
            "authority_db_sha256": authority_hash, "frozen_result_sha256": file_hash(frozen),
            "frozen_pre_rerank_rank": next(row["rank"] for row in saved["evidence_trace"]
                                           if row["stage"] == "pre_rerank" and row.get("source_id") == SOURCE),
            "frozen_rerank_rank": next(row["rank"] for row in ranking.admitted if row["source_id"] == SOURCE),
            "control_v4_3": control, "candidate_v4_3b": updated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--frozen", type=Path, default=Path("eval/v4_3_results.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.data, args.frozen))
    encoded = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded, end="")
    return int(not result["pass"])


if __name__ == "__main__":
    raise SystemExit(main())
