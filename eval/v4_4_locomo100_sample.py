"""Freeze and verify the LoCoMo-100 sample and its local authorities."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from eval.benchmark_data import LOCOMO_TYPES, Question, load_questions
from eval.v4_holdout_manifest import canonical_hash, file_hash


SEED = 20261204
TARGET_PER_CATEGORY = 10
TARGET_PER_CORPUS = 50
DATA = Path("data/benchmarks")
EVAL = Path("eval")
SOURCE = DATA / "locomo10.json"
MANIFEST = EVAL / "v4_4_locomo100_manifest.json"
STATE = DATA / "v4_4_locomo100_state"
CACHE_PATHS = {
    "conv-26": DATA / "replay-cache-locomo-v2" / "edb2914b1d9f922993da5ba0",
    "conv-41": DATA / "replay-cache-locomo-conv41" / "3975a92f1c6b7f62f421181f",
}
CORPUS_COUNTS = {"conv-26": 199, "conv-41": 193}
LEGACY_REPORT = EVAL / "phase4_locomo_live_v3_2.json"
LEGACY_MANIFEST = EVAL / "v4_holdout_manifest.json"
LEGACY_V44_REPORT = EVAL / "v4_4_report.md"
PROTECTION_SNAPSHOT = STATE / "protection-snapshot.json"
INHERITED_PROTECTION = Path(gettempdir()) / "memweave-v44-offline" / "protected.json"
INHERITED_SHA256 = "2c8ff534da7ca15adb99c86053a51462eb0e7ed9e05a9052ebdf230b70715cda"
INHERITED_COUNT = 304
NEW_REPORTS = {MANIFEST, *(EVAL / f"v4_4_locomo100_{part}.{ext}"
                         for part, ext in (("results", "json"), ("report", "md")))}
REPORT_SUFFIXES = {".md", ".json", ".jsonl", ".txt", ".csv", ".tsv", ".xlsx", ".pdf", ".pptx"}


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_new(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def seeded_order(values, namespace: str) -> list:
    return sorted(values, key=lambda value: (canonical_hash([SEED, namespace, value]), value))


def source_questions() -> dict[str, Question]:
    return {q.ref: q for q in load_questions(SOURCE, "locomo") if q.corpus in CORPUS_COUNTS}


def overlap_ids(questions: dict[str, Question], holdout: dict) -> dict[str, list[str]]:
    old_cases = read(LEGACY_REPORT)["cases"]
    holdout_rows = [row for row in holdout["benchmarks"]["locomo"]["corpora"] if row["corpus_id"] == "conv-41"]
    if len(holdout_rows) != 1:
        raise ValueError("Expected exactly one frozen conv-41 holdout")
    rows = {"conv-26": old_cases, "conv-41": holdout_rows[0]["questions"]}
    ids_by_corpus = {}
    for corpus, expected in (("conv-26", 20), ("conv-41", 15)):
        ids = []
        for case in rows[corpus]:
            question = questions.get(case["question_id"])
            if question is None or question.corpus != corpus:
                raise ValueError(f"Mismatched historical case {case['question_id']}")
            if (case["task"], case["evidence_unit"]) != (question.task, question.evidence_unit):
                raise ValueError(f"Mismatched frozen question type {question.ref}")
            if corpus == "conv-26" and (case["question"], case["evidence_ids"]) != (question.text, list(question.evidence)):
                raise ValueError(f"Mismatched frozen question metadata {question.ref}")
            ids.append(question.ref)
        if len(ids) != expected or len(set(ids)) != expected:
            raise ValueError(f"Expected {expected} unique historical cases for {corpus}")
        ids_by_corpus[corpus] = ids
    return ids_by_corpus


def quota_for(groups: dict[int, list[str]], corpus: str) -> tuple[dict[int, int], list[int]]:
    quota = {category: min(TARGET_PER_CATEGORY, len(refs)) for category, refs in groups.items()}
    order = seeded_order(groups.keys(), f"{corpus}/redistribution")
    while sum(quota.values()) < TARGET_PER_CORPUS:
        fill = [category for category in order if quota[category] < len(groups[category])]
        if not fill:
            raise ValueError(f"Insufficient questions in {corpus}")
        for category in fill[:TARGET_PER_CORPUS - sum(quota.values())]:
            quota[category] += 1
    return quota, order


def question_record(question: Question, historical: set[str]) -> dict:
    return {
        "question_id": question.ref, "corpus_id": question.corpus, "category": question.official_task,
        "task": question.task, "question": question.text, "answer": question.answer,
        "evidence_ids": list(question.evidence), "evidence_unit": question.evidence_unit,
        "previously_evaluated": question.ref in historical,
    }


def build_manifest(questions: dict[str, Question] | None = None) -> dict:
    questions = source_questions() if questions is None else questions
    source_sha256 = file_hash(SOURCE)
    holdout = read(LEGACY_MANIFEST)
    if source_sha256 != holdout["source_datasets"]["locomo"]["sha256"]:
        raise ValueError("The official LoCoMo corpus differs from the protected holdout fingerprint")
    histories = overlap_ids(questions, holdout)
    selected = []
    corpora = {}
    for corpus, count in CORPUS_COUNTS.items():
        groups: dict[int, list[str]] = {category: [] for category in LOCOMO_TYPES}
        for q in questions.values():
            if q.corpus == corpus:
                groups[q.official_task].append(q.ref)
        if sum(map(len, groups.values())) != count:
            raise ValueError(f"Expected {count} source questions for {corpus}")
        quota, order = quota_for(groups, corpus)
        ids = [ref for category, refs in groups.items()
               for ref in seeded_order(refs, f"{corpus}/category/{category}")[:quota[category]]]
        historical = set(histories[corpus])
        records = [question_record(questions[ref], historical) for ref in seeded_order(ids, f"{corpus}/execution")]
        overlap = sum(row["previously_evaluated"] for row in records)
        selected.extend(records)
        corpora[corpus] = {
            "available_count": count, "selected_count": len(records), "previously_evaluated_count": overlap,
            "new_count": len(records) - overlap, "available_by_category": {str(i): len(rows) for i, rows in groups.items()},
            "selected_by_category": {str(i): n for i, n in quota.items()}, "redistribution_order": order,
        }
    overlap = sum(row["previously_evaluated"] for row in selected)
    manifest = {
        "schema_version": 1, "seed": SEED, "selected_count": len(selected),
        "previously_evaluated_count": overlap, "new_count": len(selected) - overlap,
        "source": {"path": SOURCE.as_posix(), "sha256": source_sha256},
        "historical_overlap_sources": [
            {"path": path.as_posix(), "sha256": file_hash(path)} for path in (LEGACY_REPORT, LEGACY_MANIFEST)
        ],
        "historical_question_ids": histories,
        "selection": {
            "target_per_corpus": TARGET_PER_CORPUS, "target_per_category": TARGET_PER_CATEGORY,
            "ordering": "Ascending SHA-256 of canonical UTF-8 JSON [seed, namespace, identifier], then identifier.",
            "redistribution": "Cycle through the seeded category order, skipping exhausted categories.",
            "execution_order": "Independently seeded within each corpus; category does not determine batch position.",
            "historical_overlap": "Flagged only; prior evaluation does not affect quota, order, or selection.",
            "sha256_method": "Canonical compact JSON, sorted keys, UTF-8, no ASCII escaping, excluding manifest_sha256.",
        },
        "corpora": corpora, "questions": selected,
    }
    return {**manifest, "manifest_sha256": canonical_hash(manifest)}


def load_manifest(path: Path = MANIFEST) -> dict:
    manifest = read(path)
    recorded = manifest.pop("manifest_sha256")
    if canonical_hash(manifest) != recorded:
        raise ValueError("The frozen LoCoMo-100 payload failed SHA-256 validation")
    return {**manifest, "manifest_sha256": recorded}


def load_cohorts(manifest: dict | None = None) -> dict[str, list[Question]]:
    manifest = load_manifest() if manifest is None else manifest
    questions = source_questions()
    if build_manifest(questions) != manifest:
        raise ValueError("The manifest differs from the preregistered source and seeded selection")
    return {corpus: [questions[row["question_id"]] for row in manifest["questions"] if row["corpus_id"] == corpus]
            for corpus in CORPUS_COUNTS}


def production_paths() -> set[str]:
    return {file.as_posix() for file in Path("src/memweave").rglob("*")
            if file.is_file() and "__pycache__" not in file.parts and file.suffix.lower() != ".pyc"}


def historical_paths() -> set[str]:
    found = set()
    for folder in (Path("docs"), DATA, EVAL):
        for file in folder.rglob("*"):
            if not file.is_file() or file.name.startswith("~$") or file.is_relative_to(STATE) or file in NEW_REPORTS:
                continue
            if folder != EVAL or file.suffix.lower() in REPORT_SUFFIXES:
                found.add(file.as_posix())
    return found


def inspect_hashes(files: dict[str, str]) -> dict[str, list[str]]:
    missing, changed, unreadable = [], [], []
    root = Path.cwd().resolve()
    for name, digest in files.items():
        file = Path(name)
        if not file.resolve().is_relative_to(root) or not file.is_file():
            missing.append(name)
            continue
        try:
            if file_hash(file) != digest:
                changed.append(name)
        except OSError:
            unreadable.append(name)
    return {"missing": missing, "changed": changed, "unreadable": unreadable}


def capture_protection(previous: Path = INHERITED_PROTECTION) -> dict:
    if not PROTECTION_SNAPSHOT.exists():
        inherited = read(previous)
        if len(inherited) != INHERITED_COUNT or file_hash(previous) != INHERITED_SHA256:
            raise ValueError("The inherited 304-file protection snapshot differs from v4.4")
        inherited_problems = inspect_hashes(inherited)
        document_drift = inherited_problems["changed"]
        if (inherited_problems["missing"] or inherited_problems["unreadable"]
                or any(not name.startswith("docs/") for name in document_drift)):
            raise ValueError(f"The inherited v4.4 protected assets changed: {inherited_problems}")
        new = historical_paths() - inherited.keys()
        added_docs = sorted(new - {LEGACY_V44_REPORT.as_posix()})
        if LEGACY_V44_REPORT.as_posix() not in new or any(not name.startswith("docs/") for name in added_docs):
            raise ValueError(f"Unexpected files relative to v4.4 protected assets: {sorted(new)}")
        # The prior run proves the historical cache and reports. Freeze the current
        # workspace copies of documentation already revised before this task.
        files = {**inherited, **{name: file_hash(Path(name)) for name in [*document_drift, *new]}}
        production = {name: file_hash(Path(name)) for name in sorted(production_paths())}
        STATE.mkdir(parents=True, exist_ok=True)
        write_new(PROTECTION_SNAPSHOT, {
            "inherited_snapshot_sha256": INHERITED_SHA256,
            "preexisting_document_updates": sorted(document_drift),
            "preexisting_document_additions": added_docs,
            "historical_files": dict(sorted(files.items())),
            "production_files": production,
        })
    return verify_protection()


def verify_protection() -> dict:
    snapshot = read(PROTECTION_SNAPSHOT)
    historical = snapshot["historical_files"]
    production = snapshot["production_files"]
    added_docs = snapshot["preexisting_document_additions"]
    if (snapshot["inherited_snapshot_sha256"] != INHERITED_SHA256 or len(historical) != INHERITED_COUNT + 1 + len(added_docs)
            or LEGACY_V44_REPORT.as_posix() not in historical or not production):
        raise ValueError("Invalid LoCoMo-100 protection snapshot")
    integrity = {}
    for label, expected, observed in (("historical", historical, historical_paths()),
                                      ("production", production, production_paths())):
        mismatches = inspect_hashes(expected)
        added = sorted(observed - expected.keys())
        integrity[label] = {
            "expected": len(expected), "matched": len(expected) - sum(map(len, mismatches.values())),
            **mismatches, "unexpected": added, "complete": not (added or any(mismatches.values())),
        }
    return {
        "snapshot_path": PROTECTION_SNAPSHOT.as_posix(), "snapshot_sha256": file_hash(PROTECTION_SNAPSHOT),
        "inherited_snapshot_sha256": INHERITED_SHA256,
        "preexisting_document_updates": snapshot["preexisting_document_updates"],
        "preexisting_document_additions": added_docs, **integrity,
        "complete": all(group["complete"] for group in integrity.values()),
    }


async def cache_preflight(cohorts: dict[str, list[Question]] | None = None) -> dict:
    from eval.phase4 import copy_cached_corpus, replay
    from eval.v3_3_replay import case_scope
    from memweave.core.budget import TokenCounter
    from memweave.storage.qdrant_store import QdrantVectorStore
    from memweave.storage.sqlite_store import SQLiteRepository

    cohorts = load_cohorts() if cohorts is None else cohorts
    checks = {}
    for corpus, authority in CACHE_PATHS.items():
        sqlite = authority / "benchmark.db"
        if not sqlite.is_file() or not (authority / "qdrant" / "turns").is_dir():
            raise ValueError(f"Missing complete frozen authority tree for {corpus}")
        with TemporaryDirectory(prefix="memweave-locomo100-preflight-") as temporary:
            copy = Path(temporary) / "corpus"
            copy_cached_corpus(authority, copy, sqlite.name, "qdrant", None)
            repo = SQLiteRepository(copy / sqlite.name)
            vectors = None
            try:
                repo.initialize()
                q = cohorts[corpus][0]
                scope = case_scope(q)
                replayed = await replay(q, scope, repo, TokenCounter(), reuse=True, enqueue_consolidation=False)
                jobs = repo.job_counts()
                history = repo.job_usage()
                expected_turns = sum(len(session.messages) for session in q.sessions)
                if jobs["done"] != expected_turns or any(jobs[key] for key in ("failed", "running", "pending")):
                    raise ValueError(f"Incomplete consolidation journal in {corpus}: {jobs}")
                vectors = QdrantVectorStore(copy / "qdrant")
                present = vectors.get_turn_vectors(scope, list(replayed))
                if present.keys() != replayed.keys() or len(present) != expected_turns:
                    raise ValueError(f"Incomplete raw-turn vector cache in {corpus}")
                checks[corpus] = {
                    "path": authority.as_posix(), "database_sha256": file_hash(sqlite), "replay_turns": len(replayed),
                    "indexed_raw_turns": len(present), "consolidation_jobs": jobs,
                    "historical_consolidation_tokens": history.total_tokens,
                }
            finally:
                if vectors is not None:
                    vectors.close()
                repo.close()
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior-protection", type=Path, default=INHERITED_PROTECTION,
                        help="Required only when creating the pre-change protection snapshot")
    parser.add_argument("--preflight", action="store_true", help="Verify both stores using disposable copies")
    args = parser.parse_args()
    protection = capture_protection(args.prior_protection)
    if not protection["complete"]:
        raise ValueError(f"Current protected assets differ: {protection}")
    if MANIFEST.exists():
        manifest = load_manifest()
        cohorts = load_cohorts(manifest)
    else:
        manifest = build_manifest()
        write_new(MANIFEST, manifest)
        cohorts = load_cohorts(manifest)
    output = {key: manifest[key] for key in (
        "seed", "selected_count", "previously_evaluated_count", "new_count", "corpora", "manifest_sha256"
    )}
    output["manifest_file_sha256"] = file_hash(MANIFEST)
    if args.preflight:
        output["cache_preflight"] = asyncio.run(cache_preflight(cohorts))
        after = verify_protection()
        if after != protection:
            raise ValueError("Protected assets changed during disposable-cache verification")
    output["protection"] = protection
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
