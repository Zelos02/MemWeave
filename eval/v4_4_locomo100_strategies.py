"""Frozen Phase 4 prompts and read-only strategy adapters for LoCoMo-100."""

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5

from eval import phase4
from eval.benchmark_data import Question
from eval.v3_3_replay import case_scope
from eval.v4_0e_live import ObservedAgent
from eval.v4_3_live import measured_case
from memweave.agent.chat import READ_TOOLS, READ_TOOLS_EN, TOOL_TRANSCRIPT_COMPACTED_WARNING
from memweave.core.language import question_language
from memweave.llm import json_text
from memweave.schemas import Scope, Turn


STRATEGIES = ("naive_rag", "recent_truncate", "full_context", "memweave_v4")
CONTEXT_WINDOW = 4096
FULL_CONTEXT_WINDOW = 131_072
OUTPUT_TOKENS = 640
BATCH_SIZE = 10
SHARED_SYSTEM = phase4.ANSWER_SYSTEM + (
    ' Answer each question independently. Return exactly one JSON object {"answers": {"1": "answer", '
    '"2": "answer"}} with a string for every question ID.'
)


@dataclass(frozen=True)
class ReplayCorpus:
    scope: Scope
    turns: dict[str, phase4.ReplayTurn]
    vectors: dict[str, list[float]]
    historical_consolidation_tokens: int
    completed_jobs: int


async def load_replay(app, first_question: Question, counter) -> ReplayCorpus:
    """Verify authoritative content and read every cached vector from the disposable copy."""
    scope = case_scope(first_question)
    memory = app.state.memory
    repo = memory.repo
    turns = await phase4.replay(first_question, scope, repo, counter, reuse=True, enqueue_consolidation=False)
    vectors, jobs, usage = await asyncio.gather(
        asyncio.to_thread(memory.vectors.get_turn_vectors, scope, list(turns)),
        asyncio.to_thread(repo.job_counts),
        asyncio.to_thread(repo.job_usage),
    )
    if not turns or vectors.keys() != turns.keys() or any(not vector for vector in vectors.values()):
        raise RuntimeError(f"The copied raw-turn vector index is incomplete for {first_question.corpus}")
    if not jobs["done"] or any(jobs[key] for key in ("pending", "running", "failed")):
        raise RuntimeError(f"The copied consolidation queue is incomplete for {first_question.corpus}")
    return ReplayCorpus(scope, turns, vectors, usage.total_tokens, jobs["done"])


async def backfill(memory, replay: ReplayCorpus) -> dict:
    if not memory.enable_entity_graph or not memory.enable_temporal_index:
        raise RuntimeError("The benchmark must enable both the graph and temporal channels")
    graph = await memory.backfill_entity_graph(replay.scope)
    temporal = await memory.backfill_temporal_index(replay.scope)
    if not graph["edges"] or not temporal["inserted_spans"]:
        raise RuntimeError("The copied corpus lacks local graph or temporal backfill coverage")
    return {"graph": graph, "temporal": temporal, "raw_turns": len(replay.turns),
            "reused_turn_vectors": len(replay.vectors), "new_turn_embeddings": 0,
            "completed_jobs": replay.completed_jobs,
            "historical_consolidation_tokens": replay.historical_consolidation_tokens}


def history_allowance(agent, question: Question) -> int:
    """Calculate the same reserved slots Phase 4 took from MemWeave before comparing baselines."""
    scope = case_scope(question)
    prompt = phase4.answer_prompt(question)
    user = Turn(**scope.model_dump(),
                turn_id=str(uuid5(NAMESPACE_URL, f"memweave-v44-locomo100/{question.ref}")),
                turn_seq=0, role="user", content=prompt, token_count=agent.count(prompt),
                created_at=datetime(1970, 1, 1, tzinfo=UTC))
    tools = READ_TOOLS_EN if question_language(question.text) == "en" else READ_TOOLS
    assembled = agent.assembler.assemble(
        user, [], [], [], [], tools, [], profile=agent.default_profile, query=question.text,
        defer_ranked_core=True,
    )
    return max(0, assembled.telemetry.history_budget)


def _require_reported(row: dict, question_id: str) -> None:
    if row.get("foreground_token_source") != "provider" or type(row.get("foreground_tokens")) is not int:
        raise RuntimeError(f"Chat did not return authoritative token usage for {question_id}")


def _score(row: dict, question: Question) -> dict:
    answer = row["hypothesis"]
    row["rule_correct"] = phase4.rule_score(question, answer)
    row.update(phase4.answer_language_audit(question, answer))
    return row


def _sources(question: Question, corpus, ranked, selected) -> dict:
    at_five = phase4.recall(question, corpus, ranked)
    references = phase4.source_units(question, corpus, ranked) if ranked is not None else None
    return {
        "pre_rerank_recall_at_26": None, "pre_rerank_source_ids_at_26": None,
        "primary_recall_at_5": at_five, "paired_recall_at_5": at_five,
        "current_mode_recall_at_5": at_five, "primary_source_ids": references, "paired_source_ids": references,
        "injection_hit_rate": phase4.recall(question, corpus, selected),
        "injected_source_ids": phase4.source_units(question, corpus, selected),
        "arm4_triggered": None, "tool_calls": [], "tool_call_count": 0, "background_tokens": 0,
    }


async def _stream(llm, messages, output: int, started: float, metrics):
    assembled, first = perf_counter(), None
    offset = len(metrics.calls["chat"])
    chunks = []
    async for delta in llm.stream(messages, tools=[], max_tokens=output):
        if delta.tool_call is not None:
            raise RuntimeError("Provider returned a tool call for the no-tool control")
        if delta.text:
            if first is None:
                first = perf_counter()
            chunks.append(delta.text)
    answer = "".join(chunks)
    row = {"hypothesis": answer, "foreground_tokens": 0,
           "assembly_ms": round((assembled - started) * 1000, 3),
           "ttft_ms": round((first - started) * 1000, 3) if first is not None else None,
           "provider_calls": sum(call["successful"] for call in metrics.calls["chat"][offset:])}
    phase4.attach_chat_usage(row, metrics, offset)
    return row


async def answer_one(strategy: str, app, question: Question, replay: ReplayCorpus, counter, metrics) -> dict:
    agent = app.state.chat
    corpus = replay.turns
    if strategy == "memweave_v4":
        observer = ObservedAgent(agent)
        row = await measured_case(observer, question, corpus, metrics)
        row["budget_warnings"] = list(observer.telemetry.budget_warnings)
        row["transcript_compaction_count"] = row["budget_warnings"].count(TOOL_TRANSCRIPT_COMPACTED_WARNING)
        row["context_overflow_errors"] = row["hypothesis"].count("当前输入超过上下文预算")
        row["query_mode"] = observer.telemetry.query_mode
        row["arm4_triggered"] = any(item["stage"] == "temporal_summary" for item in row["evidence_trace"])
        row["tool_call_count"] = len(row["tool_calls"])
        row["background_tokens"] = 0
        _require_reported(row, question.ref)
        return _score(row, question)
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown benchmark strategy: {strategy}")

    started = perf_counter()
    opening = {"role": "system", "content": phase4.ANSWER_SYSTEM}
    current = {"role": "user", "content": phase4.answer_prompt(question)}
    newest_first = list(reversed(corpus))
    if strategy == "full_context":
        selected = list(corpus)
        ranked = None
    else:
        allowance = history_allowance(agent, question)
        if strategy == "naive_rag":
            query_vector, = await app.state.memory.embedding.embed([question.text])
            ranked = sorted(newest_first, key=lambda key: phase4.similarity(query_vector, replay.vectors[key]),
                            reverse=True)[:phase4.TOP_K]
            selected = phase4.fitted_context(ranked, corpus, counter, allowance, stop_on_overflow=False)
        else:
            selected = phase4.fitted_context(newest_first, corpus, counter, allowance, stop_on_overflow=True)
            ranked = list(reversed(selected))[:phase4.TOP_K]
    messages = [opening, *({"role": "user", "content": corpus[key].content} for key in selected), current]
    window = FULL_CONTEXT_WINDOW if strategy == "full_context" else CONTEXT_WINDOW
    if counter.messages(messages) + OUTPUT_TOKENS > window:
        raise RuntimeError(f"The frozen {strategy} context exceeds its window for {question.ref}")
    row = await _stream(agent.llm, messages, OUTPUT_TOKENS, started, metrics)
    _require_reported(row, question.ref)
    if not row["hypothesis"].strip():
        raise RuntimeError(f"Chat returned an empty answer for {question.ref}")
    row.update(_sources(question, corpus, ranked, selected))
    return _score(row, question)


def full_batch_prompt(corpus, questions) -> tuple[list[dict], int]:
    if not 1 <= len(questions) <= BATCH_SIZE or len({q.corpus for q in questions}) != 1:
        raise ValueError("Use 1–10 questions from one corpus per full-context batch")
    indexed = {str(index): phase4.answer_prompt(question) for index, question in enumerate(questions, 1)}
    messages = [
        {"role": "system", "content": SHARED_SYSTEM},
        *({"role": "user", "content": turn.content} for turn in corpus.values()),
        {"role": "user", "content": "Questions (IDs are keys):\n" + json_text(indexed)},
    ]
    output = max(OUTPUT_TOKENS, min(OUTPUT_TOKENS * len(questions), 160 * len(questions) + 256))
    return messages, output


def _parsed_answers(answer: str) -> dict[str, str]:
    try:
        body, _ = json.JSONDecoder().raw_decode(answer[answer.index("{"):])
    except (ValueError, RecursionError):
        return {}
    values = body.get("answers", body) if isinstance(body, dict) else None
    if not isinstance(values, dict):
        return {}
    return {key: value for key, value in values.items() if isinstance(value, str) and value.strip()}


async def answer_batch(app, questions, replay: ReplayCorpus, counter, metrics, *, batch_id: str) -> dict:
    started = perf_counter()
    corpus = replay.turns
    messages, output = full_batch_prompt(corpus, questions)
    if counter.messages(messages) + output > FULL_CONTEXT_WINDOW:
        raise RuntimeError(f"The frozen full-context batch exceeds its window for {batch_id}")
    observed = await _stream(app.state.chat.llm, messages, output, started, metrics)
    _require_reported(observed, batch_id)
    parsed = _parsed_answers(observed["hypothesis"])
    total = observed["foreground_tokens"]
    share, remainder = divmod(total, len(questions))
    allocation = {question.ref: share + (index <= remainder) for index, question in enumerate(questions, 1)}
    rows = {
        question.ref: _score({
            **_sources(question, corpus, None, corpus),
            "hypothesis": parsed[str(index)], "foreground_tokens": allocation[question.ref],
            "foreground_token_source": "provider", "assembly_ms": observed["assembly_ms"],
            "ttft_ms": observed["ttft_ms"], "provider_calls": observed["provider_calls"],
            "shared_batch_id": batch_id, "shared_context_questions": len(questions),
        }, question)
        for index, question in enumerate(questions, 1) if str(index) in parsed
    }
    return {
        "batch_id": batch_id, "question_ids": [question.ref for question in questions],
        "rows": rows, "missing": [question.ref for question in questions if question.ref not in rows],
        "allocation": allocation, "foreground_tokens": total, "foreground_token_source": "provider",
        "max_output_tokens": output, "assembly_ms": observed["assembly_ms"], "ttft_ms": observed["ttft_ms"],
        "provider_calls": observed["provider_calls"], "raw_response": observed["hypothesis"],
    }


def combine_fallback(batch: dict, question_id: str, single: dict) -> dict:
    """Attribute the paid batched attempt and extra full-context answer to its own question."""
    if question_id not in batch["missing"]:
        raise ValueError("Refusing to replace an already parsed full-context answer")
    _require_reported(single, question_id)
    shared = batch["allocation"][question_id]
    return {
        **single, "shared_batch_id": batch["batch_id"], "shared_context_questions": len(batch["question_ids"]),
        "full_context_fallback": True, "shared_context_foreground_tokens": shared,
        "fallback_foreground_tokens": single["foreground_tokens"],
        "foreground_tokens": shared + single["foreground_tokens"],
        "shared_attempt_assembly_ms": batch["assembly_ms"], "shared_attempt_ttft_ms": batch["ttft_ms"],
        "provider_calls": single["provider_calls"] + batch["provider_calls"],
    }
