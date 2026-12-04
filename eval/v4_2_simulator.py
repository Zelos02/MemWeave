"""Replay the persisted conv-41 candidates without a vendor or a writable archive."""

import argparse
import asyncio
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from itertools import groupby, islice
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from memweave.core.budget import TokenCounter
from memweave.core.extractor import UsageLedger, extract_batch
from memweave.core.memory import MemoryService
from memweave.llm import ModelReply, json_text
from memweave.profiles import ProfileCatalog
from memweave.schemas import Candidate, Memory, Scope, TokenUsage, Turn
from memweave.storage.base import job_profile_id
from memweave.storage.sqlite_store import SQLiteRepository, _load_memory
from memweave.worker.consolidation import ConsolidationWorker


DATA = Path("data/benchmarks")
REQUESTED_BASELINE = {"extract_calls": 47, "extract_tokens": 190_865, "decision_calls": 209,
                      "decision_tokens": 206_940, "total_tokens": 397_805}
MAX_PROMPT_SLOTS = 32


@dataclass(frozen=True, slots=True)
class ArchiveJob:
    source: Turn
    assistant: Turn
    profile_id: str | None
    agent_id: str
    extraction_marker: bool
    prompt_tokens: int
    output_tokens: int
    receipts: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class ArchivedWrite:
    audit_id: str
    action: str
    memory: Memory
    previous: Memory | None
    confidence: float


@dataclass(frozen=True, slots=True)
class Archive:
    jobs: tuple[ArchiveJob, ...]
    writes: tuple[ArchivedWrite, ...]
    audit_counts: dict[str, int]


def _provider_receipts(data: Path) -> list[int]:
    tokens = []
    for version in ("v4_0d", "v4_0e"):
        ledger = data / f"{version}_live_state" / "provider_ledger.jsonl"
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
        successful = {row["id"]: row for row in rows if "tokens" in row}
        for row in rows:
            if row.get("stage") != "conv-41" or row.get("route") != "consolidation":
                continue
            settlement = successful[row["id"]]
            if settlement["status"] != 200 or type(settlement["tokens"]) is not int or settlement["tokens"] <= 0:
                raise ValueError(f"Unsettled or invalid historical consolidation receipt in {version}")
            tokens.append(settlement["tokens"])
    return tokens


def _align_receipts(jobs: list[ArchiveJob], tokens: list[int]) -> tuple[ArchiveJob, ...]:
    next_receipt = 0
    aligned = []
    for job in jobs:
        total = job.prompt_tokens + job.output_tokens
        first = next_receipt
        remaining = total
        while remaining > 0 and next_receipt < len(tokens):
            remaining -= tokens[next_receipt]
            next_receipt += 1
        receipts = tuple(tokens[first:next_receipt])
        if remaining != 0 or (job.extraction_marker and not receipts):
            raise ValueError(f"Receipt does not match archived job at source sequence {job.source.turn_seq}")
        aligned.append(replace(job, receipts=receipts))
    if next_receipt != len(tokens):
        raise ValueError("Unmatched provider receipts remain after the last archived job")
    return tuple(aligned)


def load_archive(data: Path = DATA) -> Archive:
    cache = data / "replay-cache-locomo-conv41"
    paths = sorted(cache.glob("*/benchmark.db"))
    if len(paths) != 1:
        raise ValueError("Expected one frozen conv-41 authority database")
    authority = paths[0]
    with TemporaryDirectory(prefix="memweave-v42-archive-copy-") as work:
        database = Path(work) / authority.name
        copyfile(authority, database)
        wal = authority.with_name(authority.name + "-wal")
        if wal.is_file():
            copyfile(wal, database.with_name(database.name + "-wal"))
        with closing(sqlite3.connect(database)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            turns = {row["turn_seq"]: Turn.model_validate(dict(row)) for row in connection.execute("SELECT * FROM turns")}
            turns_by_id = {turn.turn_id: turn for turn in turns.values()}
            jobs = []
            for row in connection.execute("SELECT * FROM consolidation_jobs ORDER BY source_turn_seq"):
                if row["status"] != "done":
                    raise ValueError("Frozen replay includes an uncompleted consolidation job")
                jobs.append(ArchiveJob(
                    turns[row["source_turn_seq"]], turns_by_id[row["turn_id"]], job_profile_id(row["job_id"]),
                    row["agent_id"], bool(row["extraction_usage_attempt"]), row["prompt_tokens"], row["output_tokens"],
                ))
            memories = {row["memory_id"]: _load_memory(row) for row in connection.execute("SELECT * FROM memories")}
            audits = connection.execute("SELECT * FROM memory_audit_logs ORDER BY source_turn_seq, rowid").fetchall()
            counts = Counter(row["action"] for row in audits)
            writes = tuple(ArchivedWrite(row["audit_id"], row["action"], memories[row["target_memory_id"]],
                                         memories.get(row["old_memory_id"]), row["confidence"])
                           for row in audits if row["action"] in {"ADD", "UPDATE"})
    if counts != {"ADD": 237, "UPDATE": 42, "NOOP": 11} or len(jobs) != 663 or len(memories) != len(writes):
        raise ValueError("Archive no longer matches the frozen 663-job, 290-audit conv-41")
    if any(write.action == "UPDATE" and write.previous is None for write in writes):
        raise ValueError("A frozen UPDATE lost its provenance predecessor")
    return Archive(_align_receipts(jobs, _provider_receipts(data)), writes, dict(counts))


def prefix_jobs(archive: Archive, session_limit: int | None = None) -> tuple[ArchiveJob, ...]:
    sessions = groupby(archive.jobs, key=lambda job: job.source.session_id)
    return tuple(job for _, jobs in islice(sessions, session_limit) for job in jobs)


def receipt_summary(jobs: tuple[ArchiveJob, ...]) -> dict:
    extract = tuple(job.receipts[0] for job in jobs if job.extraction_marker)
    decisions = tuple(token for job in jobs for token in job.receipts[int(job.extraction_marker):])
    single = tuple(batch[0].receipts[0] for batch in replay_batches(jobs) if len(batch) == 1)
    total = sum(extract) + sum(decisions)
    return {
        "sessions": len({job.source.session_id for job in jobs}), "turns": len(jobs),
        "extract_calls": len(extract), "extract_tokens": sum(extract),
        "extract_single_calls": len(single), "extract_single_tokens": sum(single),
        "extract_batch_calls": len(extract) - len(single), "extract_batch_tokens": sum(extract) - sum(single),
        "decision_calls": len(decisions), "decision_tokens": sum(decisions),
        "total_calls": len(extract) + len(decisions), "total_tokens": total, "tokens_per_turn": total / len(jobs),
        "prompt_tokens": sum(job.prompt_tokens for job in jobs), "output_tokens": sum(job.output_tokens for job in jobs),
    }


def prefix_billing(archive: Archive, session_limit: int = 8) -> dict:
    jobs = prefix_jobs(archive, session_limit)
    by_session = groupby(jobs, key=lambda job: job.source.session_id)
    return {**receipt_summary(jobs), "by_session": [
        {"session_id": session_id, **receipt_summary(tuple(group))} for session_id, group in by_session
    ]}


def replay_batches(jobs: tuple[ArchiveJob, ...]):
    batch = []
    for job in jobs:
        if job.extraction_marker and batch:
            yield batch
            batch = []
        if batch and job.source.session_id != batch[0].source.session_id:
            raise ValueError("A historical extraction batch crosses sessions")
        if not batch and not job.extraction_marker:
            raise ValueError("Historical batch is missing its extraction usage marker")
        batch.append(job)
    if batch:
        yield batch


def _write_key(memory: Memory) -> tuple:
    return memory.source_turn_seq, memory.visibility, memory.memory_type, memory.slot_key


def _candidate(write: ArchivedWrite, source: Turn) -> Candidate:
    memory = write.memory
    return Candidate(
        slot_key=memory.slot_key, memory_type=memory.memory_type, visibility=memory.visibility,
        content=memory.content, value=memory.value, confidence=write.confidence,
        source_turn_id=source.turn_id, source_turn_seq=source.turn_seq,
    )


class ArchivedDecisionOracle:
    """Reveal action labels only for real candidates and previously visible update targets."""

    def __init__(self, writes: tuple[ArchivedWrite, ...]):
        self.by_key = {_write_key(write.memory): write for write in writes}
        self.counter = TokenCounter(calibrated=True)
        self.calls = []
        self.missing_update_targets = []

    def _choice(self, item: dict) -> dict:
        candidate = item["candidate"]
        key = tuple(candidate[field] for field in ("source_turn_seq", "visibility", "memory_type", "slot_key"))
        write = self.by_key[key]
        if write.action == "ADD":
            return {"action": "ADD", "target_memory_id": None, "reason": "Historical append"}
        previous = write.previous
        targets = [entry for entry in (item.get("current"), *item.get("similar", ())) if entry is not None]
        for target in targets:
            if (target["slot_key"] == previous.slot_key and json_text(target.get("value")) == json_text(previous.value)
                    and target["content"] == previous.content):
                return {"action": "UPDATE", "target_memory_id": target["memory_id"], "reason": "Visible historical predecessor"}
        self.missing_update_targets.append({"source_turn_seq": key[0], "slot_key": key[-1]})
        return {"action": "NOOP", "target_memory_id": None, "reason": "Historical predecessor absent from request"}

    async def complete(self, messages, *, operation):
        payload = json.loads(messages[-1]["content"])
        if operation in {"extract", "extract_batch"}:
            slots = sum(len(keys) for keys in payload.get("active_slots", {}).values())
            response = {"candidates": []}
            items = len(payload["turns"]) if operation == "extract_batch" else 1
        elif operation == "decide_batch":
            slots = None
            response = {"decisions": [{"index": item["index"], **self._choice(item)} for item in payload["requests"]]}
            items = len(payload["requests"])
        elif operation == "decide":
            slots, response, items = None, self._choice(payload), 1
        else:
            raise ValueError(f"Unexpected offline model operation {operation}")
        text = json_text(response)
        usage = TokenUsage(prompt_tokens=self.counter.messages(messages), output_tokens=self.counter(text))
        self.calls.append({"operation": operation, "items": items, "prompt_tokens": usage.prompt_tokens,
                           "output_tokens": usage.output_tokens,
                           "active_slots": slots})
        return ModelReply(text, usage)


class LocalDecisionMemory(MemoryService):
    async def _dense_routes(self, scope, query, memory_limit, turn_limit):
        return [], []

    async def sync_results(self, results):
        # FTS is already maintained by the same SQLite transaction as each memory.
        return None


def _memory_state(memory: Memory) -> tuple:
    return (memory.tenant_id, memory.user_id, memory.project_id, memory.task_id, memory.session_id, memory.agent_id,
            memory.source_turn_seq, memory.visibility, memory.memory_type, memory.slot_key,
            memory.content, json_text(memory.value), memory.version, memory.status)


def _lineage_checks(archive, trace, memories, source_ids) -> list[dict]:
    by_id = {memory.memory_id: memory for memory in memories}
    events = {
        (entry["source_turn_seq"], decision["visibility"], decision["memory_type"], decision["slot_key"]): result
        for entry in trace if entry["stage"] == "apply_job"
        for decision, result in zip(entry["decisions"], entry["results"], strict=True)
    }
    checks = []
    for write in archive.writes:
        seq, _, _, slot = key = _write_key(write.memory)
        result = events.get(key, {})
        memory, previous = by_id.get(result.get("memory_id")), by_id.get(result.get("old_memory_id"))
        action = result.get("action")
        same = (action == write.action and memory is not None and _memory_state(memory) == _memory_state(write.memory)
                and memory.source_turn_id == source_ids[seq])
        if write.previous is not None:
            same = (same and previous is not None and _memory_state(previous) == _memory_state(write.previous)
                    and previous.superseded_by == memory.memory_id
                    and previous.source_turn_id == source_ids[write.previous.source_turn_seq])
        else:
            same = same and previous is None
        checks.append({"source_turn_seq": seq, "slot_key": slot, "archive_action": write.action,
                       "replay_action": action, "version": write.memory.version,
                       "predecessor_source_turn_seq": write.previous.source_turn_seq if write.previous else None,
                       "matched": bool(same)})
    return checks


async def simulate(archive: Archive) -> dict:
    oracle = ArchivedDecisionOracle(archive.writes)
    by_seq = defaultdict(list)
    for write in archive.writes:
        by_seq[write.memory.source_turn_seq].append(write)
    trace, source_ids = [], {}
    profiles = ProfileCatalog()
    with TemporaryDirectory(prefix="memweave-v42-decision-replay-") as directory:
        with closing(SQLiteRepository(Path(directory) / "benchmark.db")) as repo:
            repo.initialize()
            service = LocalDecisionMemory(repo, None, None)
            worker = ConsolidationWorker(service, oracle, None, automatic=False, batch_size=16, idle_seconds=0)
            for batch in replay_batches(archive.jobs):
                first = batch[0]
                scope = Scope(**first.source.model_dump(), agent_id=first.agent_id)
                recovered = {}
                for item in batch:
                    source = repo.append_user_turn(scope, item.source.content, item.source.token_count)
                    assistant = repo.finish_turn(scope, source, item.assistant.content, item.assistant.token_count,
                                                 profile_id=item.profile_id)
                    if (source.turn_seq, assistant.turn_seq) != (item.source.turn_seq, item.assistant.turn_seq):
                        raise ValueError("Fresh replay disagrees with archived source chronology")
                    source_ids[source.turn_seq] = source.turn_id
                    recovered[source.turn_seq] = [_candidate(write, source) for write in by_seq[source.turn_seq]]
                claimed = repo.claim_batch(len(batch), scope=scope)
                if tuple(job.source_turn_seq for job in claimed) != tuple(recovered):
                    raise ValueError("Claimed jobs do not match the archived extraction batch")
                profile = profiles.resolve(first.profile_id or profiles.default.id)
                active, recent = await worker._active_slot_hints(scope)
                options = {"profile": profile, "active_slots": active, "recent_slots": recent, "include_temporal": False}
                for chunk in worker._extract_chunks(claimed, options):
                    await extract_batch(chunk, UsageLedger(oracle), **options)
                await worker._process_group(claimed, recovered, trace=trace)
            counts, memories, usage = repo.job_counts(), repo.iter_memories(), repo.job_usage()

    checks = _lineage_checks(archive, trace, memories, source_ids)
    update_counts = Counter(case["matched"] for case in checks if case["archive_action"] == "UPDATE")
    decision_calls = [row for row in oracle.calls if row["operation"].startswith("decide")]
    extraction_calls = [row for row in oracle.calls if row["operation"].startswith("extract")]
    max_slots = max(row["active_slots"] for row in extraction_calls)
    reduction = 1 - len(decision_calls) / REQUESTED_BASELINE["decision_calls"]
    decision_prompt_tokens = sum(row["prompt_tokens"] for row in decision_calls)
    decision_output_tokens = sum(row["output_tokens"] for row in decision_calls)
    ledger_matches = (usage.prompt_tokens, usage.output_tokens) == (decision_prompt_tokens, decision_output_tokens)
    return {
        "corpus": "conv-41", "provider_requests": 0, "consolidation_provider_tokens": 0,
        "archived_baseline_task_reference": REQUESTED_BASELINE, "archive_reconciled": receipt_summary(archive.jobs),
        "archive_prefix_8_sessions": prefix_billing(archive), "archive_audit_counts": archive.audit_counts,
        "nonreconstructed_noops": archive.audit_counts.get("NOOP", 0), "job_counts": counts,
        "source_matching": len(source_ids), "replay_memory_count": len(memories),
        "lineage_matches": sum(case["matched"] for case in checks), "lineage_expected": len(checks),
        "update_matches": update_counts[True], "update_expected": sum(update_counts.values()), "lineage_checks": checks,
        "oracle_missing_update_targets": oracle.missing_update_targets,
        "decision_requests": len(decision_calls), "decision_operations": dict(Counter(row["operation"] for row in decision_calls)),
        "decision_request_reduction": reduction,
        "decision_reduction_if_each_unreconstructed_noop_adds_one_call": 1 - (
            len(decision_calls) + archive.audit_counts.get("NOOP", 0)
        ) / REQUESTED_BASELINE["decision_calls"],
        "decisions_in_provider_requests": sum(row["items"] for row in decision_calls),
        "estimated_decision_prompt_tokens": decision_prompt_tokens, "simulated_decision_output_tokens": decision_output_tokens,
        "decision_usage_ledger_matches": ledger_matches,
        "extraction_prompt_requests": len(extraction_calls), "max_prompt_active_slots": max_slots,
        "estimated_extraction_prompt_tokens": sum(row["prompt_tokens"] for row in extraction_calls),
        "local_token_estimator": oracle.counter.encoding.name if oracle.counter.encoding else "calibrated character estimate",
        "pass": (reduction >= 0.65 and update_counts[True] == 42 and max_slots <= MAX_PROMPT_SLOTS and ledger_matches
                 and counts == {"pending": 0, "running": 0, "done": 663, "failed": 0}
                 and len(memories) == len(checks) and all(case["matched"] for case in checks)),
        "method": {
            "candidates": "Archived committed post-extraction contents, values, canonical slots, and exact source turns. "
                          "Raw model extraction outputs, original source_quote fields, and unnormalized aliases were not persisted.",
            "decisions": "The offline oracle only selects an UPDATE predecessor present in the real new request. "
                         "The repository independently validates versions, the authoritative target, and source provenance.",
            "search": "Real SQLite scope, slot and lexical retrieval. No simulated provider embeddings were used.",
            "extraction": "Build the real extraction request with current slot hints. An empty deterministic extraction reply "
                          "captures prompt size; archived committed candidates are supplied to the decision stage separately.",
            "receipts": "Archive read from a temporary SQLite/WAL copy. Positive provider receipts aligned in call order "
                        "against each source job's exact persisted usage. The first receipt of each extraction marker "
                        "is classified as extraction. Requested 209 remains the decision-reduction gate denominator.",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--prefix-summary", type=int)
    options = parser.parse_args()
    archive = load_archive(options.data)
    if options.prefix_summary is None:
        report = asyncio.run(simulate(archive))
    else:
        if not 1 <= options.prefix_summary <= 32:
            parser.error("--prefix-summary must select between 1 and 32 archived sessions")
        report = prefix_billing(archive, options.prefix_summary)
    if options.output:
        with options.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    print(json.dumps({key: value for key, value in report.items() if key != "lineage_checks"}, ensure_ascii=False))
    raise SystemExit(not report.get("pass", True))


if __name__ == "__main__":
    main()
