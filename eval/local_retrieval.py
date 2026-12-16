"""Compare raw-turn retrieval and the actual requests sent to an offline probe."""

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from eval.local_corpus import calibrated_counter, digest, read, selected, write
from eval.phase4 import answer_prompt, identifier
from memweave.agent.chat import ChatAgent
from memweave.config import Settings
from memweave.core.memory import MemoryService
from memweave.llm import FakeEmbedding, LLMDelta, ToolCall, json_text
from memweave.schemas import Scope
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository


def offline_only(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        raise RuntimeError("Network access is disabled for local evaluation")


def packets(messages):
    """Read the text bound to each visible source ID, excluding the current question."""
    for message in messages[1:-1]:
        content = message.get("content") or ""
        if message.get("name"):
            yield message["name"], content
        elif match := re.match(r"\[source_turn_id=([^\]]+)\]\n", content):
            yield match[1], content[match.end():]
        elif message["role"] in {"system", "tool"}:
            for line in content.splitlines():
                if not line.startswith("{"):
                    continue
                row = json.loads(line)
                for item in row.get("sources", [row]):
                    if item.get("turn_id") and item.get("content"):
                        yield item["turn_id"], item["content"]


_EVENT = re.compile(
    r"\b(?P<event>bought|purchased|ordered|submitted|started|arrived|received|delivered|completed|finished)"
    r"\b[^.!?\n]{0,75}?\bon\s+(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2})(?![\d/])", re.I,
)


def dated_operands(messages):
    """Limited literal probe for elapsed-time tests. Never sees reference answers or labels."""
    hits = defaultdict(dict)
    for key, body in packets(messages):
        for match in _EVENT.finditer(body):
            start = match["event"].lower() in {"bought", "purchased", "ordered", "submitted", "started"}
            role = "start" if start else "end"
            hits[role][key, match[0]] = dict(turn_id=key, role=role, quote=match[0], literal=match["date"])
    return [next(iter(rows.values())) for rows in hits.values() if len(rows) == 1]


class Probe:
    def __init__(self):
        self.requests = []

    async def stream(self, messages, *, tools, max_tokens):
        request = deepcopy(dict(messages=messages, tools=tools, max_tokens=max_tokens))
        self.requests.append(request)
        for tool in tools:
            fn = tool["function"]
            if fn["name"] == "submit_calculation":
                operation, = fn["parameters"]["properties"]["operation"]["enum"]
                operands = dated_operands(messages) if operation == "elapsed" else []
                request["plan"] = {"operation": operation, "operands": operands}
                yield LLMDelta(tool_call=ToolCall("offline", fn["name"], request["plan"]))
                return
        yield LLMDelta(text="Offline request capture.")


async def measure(agent, probe, scope, question, cohort, sources, turns):
    probe.requests.clear()
    scope = scope.model_copy(update={"session_id": "qa-" + identifier(question.ref)})
    lexical = agent.repo.search_turns_fts(scope, question.text, 40)
    done = None
    async for event, payload in agent.events(
        scope, answer_prompt(question), read_only=True, persist_turn=False, retrieval_query=question.text,
        collect_evidence_trace=True,
    ):
        if event == "error":
            raise RuntimeError(payload["detail"])
        if event == "done":
            done = payload
    if not done or not probe.requests:
        raise RuntimeError(f"No probe request for {question.ref}")
    info = done["telemetry"]
    unit = 0 if question.evidence_unit == "turn" else 1

    def refs(ids):
        return list(dict.fromkeys(sources[k][unit] for k in ids if k))

    def ranked(entries):
        return refs(k for e in entries for k in (e.turn_id, e.paired_turn_id))

    rounds = []
    for request in probe.requests:
        visible = list(packets(request["messages"]))
        full = refs(k for k, text in visible if turns[k].content.partition("\n")[2] in text)
        cost = agent.count.messages(request["messages"])
        if request["tools"]:
            cost += agent.count(json_text(request["tools"]))
        if cost + request["max_tokens"] > agent.settings.max_tokens:
            raise RuntimeError(f"Request over budget: {question.ref}")
        rounds.append(dict(visible=refs(k for k, _ in visible), full=full, tokens=cost))
    metrics = {
        "lexical40": refs(t.turn_id for t in lexical), "ranked5": ranked(info.candidates[:5]),
        "candidates": ranked(info.candidates), "first_visible": rounds[0]["visible"],
        "first_full": rounds[0]["full"], "last_visible": rounds[-1]["visible"], "last_full": rounds[-1]["full"],
    }
    target = set(question.evidence)
    # Frozen LoCoMo labels occasionally group two IDs in one field. Preserve
    # that field as a miss, as in the historical denominator, and expose it.
    known = set(refs(sources))
    unresolved = target - known
    if any(not {s.strip() for s in label.split(";")} <= known for label in unresolved):
        raise ValueError(f"Missing official source for {question.ref}")
    return {
        "id": question.ref, "cohort": cohort, "benchmark": question.benchmark, "task": question.task,
        "unit": question.evidence_unit, "target": sorted(target), "unresolved": sorted(unresolved), "rounds": rounds,
        "hits": {name: sorted(target.intersection(hits)) for name, hits in metrics.items()},
        "input_tokens": sum(r["tokens"] for r in rounds), "calculation": info.calculation.model_dump()
        if info.calculation else None, "reply": done["assistant_turn"].content,
    }, {"requests": probe.requests, "telemetry": info.model_dump(mode="json", exclude_none=True),
        "lexical40": metrics["lexical40"]}


async def evaluate(args):
    counter = calibrated_counter()
    index = read(args.raw / "index.json")
    if index["manifest_sha256"] != digest(args.manifest):
        raise ValueError("The seed manifest has changed")
    cases = selected(args.manifest, args.datasets)
    args.output.mkdir(parents=True, exist_ok=False)
    receipts = args.output / "receipts"
    receipts.mkdir()
    settings = Settings(mode="fake", auto_consolidate=False, max_tokens=args.window, output_tokens=args.reserve)
    embedding, reranker = FakeEmbedding(), None
    if args.encoder:
        from eval.local_models import LocalModels

        embedding = reranker = LocalModels(args.encoder, args.reranker, cache=args.cache,
                                          device=args.device, batch_size=args.batch_size, max_length=args.length)
    source = Path(sys.modules["memweave"].__file__).parent
    config = dict(manifest_sha256=digest(args.manifest), seeds_sha256=digest(args.raw / "index.json"),
                  counter=counter.encoding.name, window=args.window, reserve=args.reserve,
                  retrieval_limit=settings.retrieval_limit, consolidation=False, chat="Probe", network=False,
                  model=reranker.protocol if reranker else "FakeEmbedding", evaluator=digest(Path(__file__)),
                  sources={p.relative_to(source).as_posix(): digest(p)
                           for p in source.rglob("*") if p.suffix in {".py", ".sql", ".json"}})
    write(args.output / "config.json", config)
    start = perf_counter()
    result = []
    for key, group in cases.items():
        group = [(q, c) for q, c in group if not args.cohort or c in args.cohort]
        if not group:
            continue
        seed = args.raw / key
        if digest(seed / "sources.json") != index["corpora"][key]:
            raise RuntimeError("Source mapping changed")
        meta = read(seed / "sources.json")
        scope = Scope.model_validate(meta["scope"])
        with TemporaryDirectory(dir=args.output) as scratch:
            clone = Path(scratch) / "clone.db"
            shutil.copyfile(seed / "raw.db", clone)
            if digest(clone) != meta["sha256"]:
                raise RuntimeError("Seed checksum mismatch")
            repo = SQLiteRepository(clone)
            repo.initialize()
            vectors = QdrantVectorStore(Path(scratch) / "q")
            try:
                memory = MemoryService(repo, vectors, embedding, reranker, enable_entity_graph=True,
                                       enable_temporal_index=True, enable_entity_dossiers=True,
                                       enable_session_scenes=True)
                turns = {t.turn_id: t for t in repo.list_task_turns(scope)}
                if turns.keys() != meta["sources"].keys():
                    raise RuntimeError("Inconsistent seed")
                data = await embedding.embed([turn.content for turn in turns.values()])
                if vectors.upsert_turns(zip(turns.values(), data, strict=True)) != len(turns):
                    raise RuntimeError("Incomplete vector index")
                probe = Probe()
                agent = ChatAgent(memory, probe, settings, counter)
                for q, cohort in group:
                    row, capture = await measure(agent, probe, scope, q, cohort, meta["sources"], turns)
                    # An as-of cutoff can leave no eligible turns. Count the empty
                    # retrieval as a miss without treating it as an inference failure.
                    candidates = capture["telemetry"]["candidates"]
                    if reranker and (reranker.failed or (
                        candidates and not any(e.get("rerank_score") is not None for e in candidates)
                    )):
                        raise RuntimeError(f"Local reranking missing on {q.ref}")
                    row["corpus"] = key
                    row["receipt"] = f"receipts/{identifier(q.ref)}.json"
                    write(args.output / row["receipt"], capture)
                    result.append(row)
            finally:
                vectors.close()
                repo.close()
        write(args.output / "cases.json", result)
        stats = {"questions": len(result), "elapsed_s": perf_counter() - start,
                 "models": dict(reranker.stats) if reranker else {}}
        write(args.output / "progress.json", stats)
        print(meta["corpus"], len(result), round(stats["elapsed_s"], 1), flush=True)
    if reranker:
        reranker.close()
    if not result:
        raise ValueError("No cases selected")
    write(args.output / "complete.json", stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "raw", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--datasets", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--cohort", action="append")
    parser.add_argument("--encoder", type=Path)
    parser.add_argument("--reranker", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--length", type=int, default=512)
    parser.add_argument("--window", type=int, default=16384)
    parser.add_argument("--reserve", type=int, default=1024)
    args = parser.parse_args()
    if any([args.encoder, args.reranker, args.cache]) and not all([args.encoder, args.reranker, args.cache]):
        parser.error("Pass --encoder, --reranker and --cache together for local semantic evaluation")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      TOKENIZERS_PARALLELISM="false")
    # Windows builds the event loop's wakeup socket pair over loopback.
    with asyncio.Runner() as runner:
        sys.addaudithook(offline_only)
        runner.run(evaluate(args))


if __name__ == "__main__":
    main()
