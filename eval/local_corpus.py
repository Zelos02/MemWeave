"""Freeze raw public dialogues for paired, provider-free evaluations."""

import argparse
import asyncio
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from eval.benchmark_data import dataset_rows, locomo_questions, longmemeval_question
from eval.phase4 import identifier, replay
from memweave.core.budget import TokenCounter
from memweave.core.memory import MemoryService
from memweave.llm import FakeEmbedding
from memweave.schemas import Scope
from memweave.storage.sqlite_store import SQLiteRepository


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def calibrated_counter():
    counter = TokenCounter(calibrated=True)
    if counter.encoding is None:
        raise RuntimeError("Set TIKTOKEN_CACHE_DIR to an existing cl100k_base cache before offline replay")
    return counter


def selected(manifest, datasets):
    cases = read(manifest)
    groups = defaultdict(list)
    seen = set()
    for benchmark, spec in cases["datasets"].items():
        path = datasets / spec["name"]
        if digest(path) != spec["sha256"]:
            raise ValueError(f"Dataset checksum mismatch: {path}")
        for row in dataset_rows(path):
            if benchmark == "longmemeval":
                if row["question_id"] not in cases["questions"]:
                    continue
                questions = [longmemeval_question(row)]
            elif benchmark == "locomo":
                questions = locomo_questions(row)
            else:
                raise ValueError(benchmark)
            for q in questions:
                if q.ref in cases["questions"]:
                    if q.ref in seen:
                        raise ValueError(f"Duplicate question: {q.ref}")
                    seen.add(q.ref)
                    groups[identifier(f"{q.benchmark}|{q.corpus}")].append((q, cases["questions"][q.ref]))
    if seen != cases["questions"].keys():
        raise ValueError(f"Missing questions: {cases['questions'].keys() - seen}")
    return groups


async def prepare(args):
    counter = calibrated_counter()
    groups = selected(args.manifest, args.datasets)
    args.output.mkdir(parents=True, exist_ok=False)
    gate = asyncio.Semaphore(args.jobs)

    async def freeze(key, questions):
        async with gate:
            q = questions[0][0]
            folder = args.output / key
            folder.mkdir()
            path = folder / "raw.db"
            scope = Scope(tenant_id="offline", user_id=key, project_id=q.benchmark,
                          task_id="conversation", session_id="replay")
            repo = SQLiteRepository(path)
            await asyncio.to_thread(repo.initialize)
            try:
                # Open the reader before ingestion so WAL checkpoints need not run after each turn.
                repo.list_task_turns(scope)
                corpus = await replay(q, scope, repo, counter, enqueue_consolidation=False)
                if len(corpus) != sum(len(s.messages) for s in q.sessions):
                    raise RuntimeError(f"Incomplete import: {q.corpus}")
                memory = MemoryService(repo, None, FakeEmbedding())
                await memory.backfill_temporal_index(scope)
                await memory.backfill_entity_graph(scope)
            finally:
                repo.close()
            if path.with_name("raw.db-wal").exists():
                raise RuntimeError(f"Uncheckpointed database: {path}")
            write(folder / "sources.json", {
                "scope": scope.model_dump(mode="json"), "corpus": q.corpus, "sha256": digest(path),
                "sources": {k: [v.ref, v.session_ref] for k, v in corpus.items()},
            })
            print(q.corpus, len(corpus), flush=True)

    await asyncio.gather(*(freeze(k, v) for k, v in groups.items()))
    write(args.output / "index.json", {"manifest_sha256": digest(args.manifest),
                                      "corpora": {k: digest(args.output / k / "sources.json") for k in groups}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--datasets", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=2)
    asyncio.run(prepare(parser.parse_args()))
