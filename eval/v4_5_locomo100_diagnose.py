"""Diagnose the frozen benchmark locally, with optional rerank-only fixture recording."""

import argparse
import asyncio
import base64
from collections import Counter
from contextlib import AsyncExitStack
import hashlib
import json
from pathlib import Path
import re
from statistics import mean, median

import httpx

from eval import phase4
from eval.v3_3_replay import case_scope
from eval.v4_4_locomo100_sample import STATE as FROZEN_STATE
from eval.v4_4_locomo100_strategies import backfill
from eval.v4_5_locomo100 import STAGE0, STRATEGY, evidence_fingerprint, load_frozen_inputs, open_corpora
from eval.v4_5_locomo100_protection import STATE, atomic_json, capture_protection, sha256
from memweave.agent.chat import COMPACT_READ_TOOL_NAMES, READ_TOOLS_EN
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import LLMDelta, OpenAIReranker, ProviderMetrics, json_text


RERANK_FIXTURES = STATE / "stage0-rerank.jsonl"
ITER2_STAGE0 = Path("eval/v4_5_locomo100_iteration2_stage0.json")
ITER3_PRIOR_RESCUES = ("conv-26:55", "conv-41:35", "conv-41:17", "conv-41:151")
ITER3_WATCHED = ("conv-26:85", "conv-26:61", "conv-26:76")
RETRIEVAL_MISS_COUNT = 14
REFERENCE_DISPUTES = {"conv-26:2", "conv-26:59", "conv-41:8", "conv-41:64"}
ALREADY_INJECTED = {"conv-26:66"}
METRICS = ("pre_rerank_recall", "primary_recall_at_5", "injection_hit_rate")


class AssemblyProbe:
    async def stream(self, messages, *, tools, max_tokens):
        yield LLMDelta(text="Assembly probe.")


class FrozenEmbedding:
    def __init__(self, questions, provider):
        starts = {}
        with (FROZEN_STATE / "provider_ledger.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if row["kind"] == "start" and row["route"] == "embedding" and row["strategy"] == "naive_rag":
                    starts[row["id"]] = row
        self.vectors = {}
        with (FROZEN_STATE / "wire_responses.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                response = json.loads(line)
                start = starts.get(int(response["request_id"]))
                if start is None:
                    continue
                query = questions[start["target"]].text
                request = httpx.Request(
                    "POST", provider.base_url.rstrip("/") + "/embeddings",
                    json={"model": provider.model, "input": [query], "encoding_format": "float"},
                )
                key = hashlib.sha256(request.url.path.encode() + b"\0" + request.content).hexdigest()
                if key != start["fingerprint"] or key != response["fingerprint"]:
                    raise ValueError("Frozen embedding receipt disagrees with the configured embedding request")
                vector, = json.loads(base64.b64decode(response["body"]))["data"]
                self.vectors[query] = vector["embedding"]
        if set(self.vectors) != {question.text for question in questions.values()}:
            raise ValueError("Incomplete frozen query embedding coverage")

    async def embed(self, texts):
        return [self.vectors[text] for text in texts]


class RerankOnly(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        if (request.method != "POST" or request.url.scheme != "https" or request.url.host != "dashscope.aliyuncs.com"
                or request.url.path.rsplit("/", 1)[-1] not in {"rerank", "reranks", "text-rerank"}):
            raise RuntimeError("Stage 0 permits only DashScope rerank fixture recording")
        return await super().handle_async_request(request)


class RecordedReranker:
    def __init__(self, model, provider=None):
        self.model, self.provider = model, provider
        self.records = {}
        self.used = set()
        self.fetched = 0
        if RERANK_FIXTURES.exists():
            with RERANK_FIXTURES.open(encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    self.records[row["key"]] = row

    async def rerank(self, query, documents):
        digest = hashlib.sha256(json.dumps([self.model, query, documents], ensure_ascii=False).encode()).hexdigest()
        if digest not in self.records:
            if self.provider is None:
                raise RuntimeError("Missing stage 0 fixture. Run with --record-rerank to collect rerank scores.")
            scores = await self.provider.rerank(query, documents)
            calls = self.provider.metrics.calls
            # Observations are routed by task, even when question execution is concurrent.
            usage = calls["rerank"][-1]["usage"]
            row = {"key": digest, "scores": scores, "usage": usage}
            with RERANK_FIXTURES.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
            self.records[digest] = row
            self.fetched += 1
        self.used.add(digest)
        return self.records[digest]["scores"]

    def bill(self):
        usage = [self.records[key]["usage"] or {} for key in self.used]
        totals = {field: sum(row[field] for row in usage if field in row)
                  for field in sorted({field for row in usage for field in row})}
        return {"fixture_requests": len(usage), "new_in_this_invocation": self.fetched,
                "with_usage": sum(bool(row) for row in usage), "reported_usage": totals}


async def measure(app, replay, question):
    done = None
    async for event, payload in app.state.chat.events(
        case_scope(question), phase4.answer_prompt(question), read_only=True, persist_turn=False,
        retrieval_query=question.text, collect_evidence_trace=True,
    ):
        if event == "error":
            raise RuntimeError(f"Assembly failed for {question.ref}")
        if event == "done":
            done = payload["telemetry"]
    if done is None:
        raise RuntimeError(f"No assembly result for {question.ref}")
    trace = done.evidence_trace
    if any(item.drop_reason == "entity_graph_unavailable" for item in trace):
        raise RuntimeError(f"Graph retrieval fell back for {question.ref}")
    pre = sorted((item for item in trace if item.stage == "pre_rerank"), key=lambda item: item.rank)
    scores = [item.rerank_score for item in done.candidates if item.rerank_score is not None]
    if len(pre) > 1 and not scores:
        raise RuntimeError(f"Rerank failed for {question.ref}")
    ids = {
        "pre_rerank_recall": [item.turn_id for item in pre],
        "pre_rerank_recall_at_26": [item.turn_id for item in pre[:26]],
        "primary_recall_at_5": [item.turn_id for item in done.candidates[:5]],
        "injection_hit_rate": [item.turn_id for item in done.injected],
        "untruncated_injection": [item.turn_id for item in done.injected if item.turn_id not in done.truncated_turn_ids],
    }
    return {
        "question_id": question.ref, "routed_mode": done.query_mode,
        **{metric: phase4.recall(question, replay.turns, values) for metric, values in ids.items()},
        "sources": {metric: phase4.source_units(question, replay.turns, values) for metric, values in ids.items()},
        "adjacent_sources": [({**item.model_dump(exclude_none=True),
                               "source_id": replay.turns[item.turn_id].ref if item.turn_id in replay.turns else None})
                            for item in trace if item.stage in {"adjacent_assembly", "backreference_assembly"}],
        "first_turn_input_tokens": done.usage["prompt_tokens"],
        "assembly_layer_tokens": done.layers,
        "system_and_tool_tokens": {name: done.reserved[name] for name in ("system", "tools")},
        "direct_answer_reason": done.direct_answer_reason,
        "compact_read_tools": done.compact_read_tools,
        "top1_rerank_score": max(scores, default=None),
        "pre_rerank_candidates": len(pre),
    }


def baseline_injected(row, *, first_turn):
    if not first_turn:
        return set(row["injected_source_ids"])
    if not row["tool_call_count"]:
        return set(row["injected_source_ids"])
    return {item["source_id"] for item in row["evidence_trace"]
            if item["stage"] in {"assembly", "core_extension"} and item["disposition"] in {"selected", "truncated"}
            and "source_id" in item}


def score_summary(rows):
    scores = sorted(max((x["rerank_score"] for x in row["post_rerank_shortlist"]
                         if x["rerank_score"] is not None), default=-1) for row in rows)
    valid = [score for score in scores if score >= 0]
    return {"n": len(rows), "scored": len(valid), "min_median_max": [min(valid), median(valid), max(valid)],
            "under_0.50": sum(score < .50 for score in valid), "at_least_0.90": sum(score >= .90 for score in valid)}


def summarize(current, old):
    rows = {row["question_id"]: row for row in current}
    misses = [qid for qid, old_row in old.items() if not old_row["judge_correct"]]
    retrieval = [qid for qid in misses if qid not in REFERENCE_DISPUTES | ALREADY_INJECTED]
    if len(retrieval) != RETRIEVAL_MISS_COUNT:
        raise ValueError("Unexpected number of frozen evidence misses")
    rescues = [row for row in old.values() if row["judge_correct"] and row["tool_call_count"]
               and set(row["evidence_ids"]).intersection(row["new_evidence_source_ids"])]
    comparison = {}
    for label, ids in (("old_19_misses", misses), ("old_14_evidence_misses", retrieval), ("all_paired", list(old))):
        comparisons = []
        for metric in METRICS:
            data = []
            for qid in ids:
                row = old[qid]
                if rows[qid][metric] is None:
                    continue
                if metric == "injection_hit_rate":
                    ids_before = baseline_injected(row, first_turn=True)
                    before = len(ids_before.intersection(row["evidence_ids"])) / len(set(row["evidence_ids"]))
                else:
                    before = row["pre_rerank_recall_at_32" if metric == "pre_rerank_recall" else metric]
                if before is not None:
                    data.append((before, rows[qid][metric]))
            comparisons.append({"metric": metric, "n": len(data), "v4_4": mean(pair[0] for pair in data),
                                "v4_5": mean(pair[1] for pair in data)})
        comparison[label] = comparisons
    return {
        "retrieval": comparison, "evidence_miss_ids": retrieval,
        "pre_rerank_definition": "All actual rerank-pool documents in each version, including graph/time additions.",
        "first_turn_input_tokens": {
            "v4_4_paired_mean": mean(4096 - 640 - row["history_budget"] + sum(row["assembly_layer_tokens"].values())
                                     for row in old.values()),
            "v4_5_paired_mean": mean(rows[qid]["first_turn_input_tokens"] for qid in old),
            "v4_5_all_mean": mean(row["first_turn_input_tokens"] for row in current),
            "layer_means": {layer: mean(row["assembly_layer_tokens"][layer] for row in current) for layer in ("L0", "L3")},
        },
        "direct_answer": dict(Counter(row["direct_answer_reason"] or "tools_eligible" for row in current)),
        "old_score_distribution": {
            "correct_with_injected_evidence_and_no_tools": score_summary(
                [row for row in old.values() if row["judge_correct"] and row["injection_hit_rate"] and not row["tool_call_count"]]),
            "tool_rescue": score_summary(rescues),
            "cat_5": score_summary([row for row in old.values() if row["category"] == 5]),
        },
        "old_tool_rescues": [
            {"question_id": old_row["question_id"], "tool_rounds_old": old_row["provider_calls"] - 1,
             "old_first_turn_sources": sorted(baseline_injected(old_row, first_turn=True).intersection(old_row["evidence_ids"])),
             "recovered_by_old_tool": sorted(set(old_row["new_evidence_source_ids"]).intersection(old_row["evidence_ids"])),
             "new_first_turn_sources": sorted(set(row["sources"]["untruncated_injection"]).intersection(old_row["evidence_ids"])),
             "top1_rerank_score": row["top1_rerank_score"], "direct_answer_reason": row["direct_answer_reason"]}
            for old_row in rescues for row in [rows[old_row["question_id"]]]
        ],
    }


def iter3_checks(rows, summary, settings):
    previous = json.loads(ITER2_STAGE0.read_text(encoding="utf-8"))
    current = {row["question_id"]: row for row in rows}
    previous_rows = {row["question_id"]: row for row in previous["cases"]}
    if previous["status"] != "passed" or previous_rows.keys() != current.keys():
        raise ValueError("A passing iter2 receipt for the same 100 questions is required")

    def recall_by_group(source, group):
        return {metric["metric"]: metric["v4_5"] for metric in source["retrieval"][group]}

    before = {group: recall_by_group(previous["summary"], group) for group in ("all_paired", "old_14_evidence_misses")}
    after = {group: recall_by_group(summary, group) for group in before}
    direct = sum(row["direct_answer_reason"] is not None for row in rows)
    compact = sum(row["compact_read_tools"] for row in rows)
    rescues = {qid: {"direct_answer_reason": current[qid]["direct_answer_reason"],
                     "initial_tools": current[qid]["system_and_tool_tokens"]["tools"],
                     "compact_read_tools": current[qid]["compact_read_tools"]}
               for qid in ITER3_PRIOR_RESCUES}
    local_input = summary["first_turn_input_tokens"]["v4_5_all_mean"]
    calibrated = TokenCounter(settings.token_encoding, calibrated=True)
    compact_en = [tool for tool in READ_TOOLS_EN if tool["function"]["name"] in COMPACT_READ_TOOL_NAMES]
    tools_full, tools_compact = map(json_text, (READ_TOOLS_EN, compact_en))
    checks = {
        "direct_at_least_42": direct >= 42,
        "all_four_prior_rescues_keep_tools": all(item["direct_answer_reason"] is None and item["initial_tools"] > 0
                                                for item in rescues.values()),
        "mean_local_input_at_most_1220": local_input <= 1220,
        "paired_injection_no_regression": after["all_paired"]["injection_hit_rate"] >= before["all_paired"]["injection_hit_rate"],
        "prior_evidence_miss_injection_no_regression": (
            after["old_14_evidence_misses"]["injection_hit_rate"] >= before["old_14_evidence_misses"]["injection_hit_rate"]
        ),
    }
    return {
        "passed": all(checks.values()), "checks": checks,
        "direct_count": direct, "compact_read_tool_count": compact, "rescues": rescues,
        "iter2": before, "iter3": after, "mean_local_input": local_input,
        "iter2_receipt_sha256": sha256(ITER2_STAGE0),
        "english_read_schemas": {"full_local_tokens": calibrated(tools_full),
                                 "compact_local_tokens": calibrated(tools_compact),
                                 "full_utf8_bytes": len(tools_full.encode()),
                                 "compact_utf8_bytes": len(tools_compact.encode())},
        "watched_questions": {
            qid: [{key: row[key] for key in ("sources", "direct_answer_reason", "top1_rerank_score")}
                  for row in (previous_rows[qid], current[qid])]
            for qid in ITER3_WATCHED
        },
    }


def test_receipt(path):
    if path is None:
        return None
    output = path.read_text(encoding="utf-8-sig")
    passed = re.findall(r"\b(\d+) passed\b", output)
    if not passed or re.search(r"\b[1-9]\d* (?:failed|errors?)\b", output):
        raise ValueError("Full pytest log does not show a passing suite")
    skipped = re.findall(r"\b(\d+) skipped\b", output)
    return {"passed": int(passed[-1]), "skipped": int(skipped[-1]) if skipped else 0, "failed": 0,
            "path": path.as_posix(), "sha256": sha256(path)}


async def run(opts):
    settings = Settings.from_env()
    before = capture_protection()
    if not before["complete"]:
        raise ValueError("Historical files have changed")
    _, cohorts, frozen = load_frozen_inputs()
    questions = {q.ref: q for group in cohorts.values() for q in group}
    old = {row["question_id"]: row for row in frozen["cases"] if row["strategy"] == STRATEGY}
    embedding = FrozenEmbedding(questions, settings.embedding)
    tests = test_receipt(opts.pytest_log)
    async with AsyncExitStack() as stack:
        provider = None
        if opts.record_rerank:
            from eval.v4_4_locomo100_meter import RoutedMetrics, operation

            client = await stack.enter_async_context(httpx.AsyncClient(transport=RerankOnly(), timeout=15))
            provider = OpenAIReranker(client, settings.rerank, RoutedMetrics())
        reranker = RecordedReranker(settings.rerank.model, provider)
        corpora = await open_corpora(stack, settings, cohorts, llm=AssemblyProbe(), embedding=embedding, reranker=reranker)
        backfills = {}
        for label, (app, replay) in corpora.items():
            backfills[label] = await backfill(app.state.memory, replay)
        semaphore = asyncio.Semaphore(4)

        async def one(q):
            async with semaphore:
                app, replay = corpora[q.corpus]
                if provider is not None:
                    with operation(STRATEGY, q.ref, "answer", q.text):
                        return await measure(app, replay, q)
                return await measure(app, replay, q)

        rows = await asyncio.gather(*(one(question) for question in questions.values()))
    protection = capture_protection()
    summary = summarize(rows, old)
    if getattr(opts, "iter3", False):
        summary["iter3_checks"] = iter3_checks(rows, summary, settings)
    invariant_gate = (protection == before and protection["complete"] and
                      all(sum(row["assembly_layer_tokens"].values()) <= row["first_turn_input_tokens"] for row in rows))
    if not invariant_gate:
        raise ValueError("Stage 0 invariant failed")
    report = {
        "status": ("passed" if summary.get("iter3_checks", {}).get("passed", True) else "held")
        if tests and opts.accept else "diagnosed", "questions": len(rows),
        "evidence_fingerprint": evidence_fingerprint(settings), "pytest": tests, "deepseek_requests": 0,
        "new_consolidation_requests": 0, "new_raw_turn_embeddings": 0,
        "frozen_query_embeddings": len(embedding.vectors), "rerank": reranker.bill(),
        "protection": protection, "backfills_on_copies": backfills, "summary": summary, "cases": rows,
    }
    if opts.accept and tests is None:
        raise ValueError("--accept requires --pytest-log")
    atomic_json(opts.output, report)
    print(json.dumps({"status": report["status"], "summary": summary, "rerank": report["rerank"]}, indent=2))
    return int(report["status"] == "held")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-rerank", action="store_true", help="Record only missing DashScope rerank fixtures")
    parser.add_argument("--pytest-log", type=Path)
    parser.add_argument("--output", type=Path, default=STAGE0, help="Write a separate receipt for an offline treatment revision")
    parser.add_argument("--accept", action="store_true", help="Seal the reviewed diagnostics and passing test receipt")
    parser.add_argument("--iter3", action="store_true", help="Compare to the sealed iter2 receipt and verify iter3 preconditions")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
