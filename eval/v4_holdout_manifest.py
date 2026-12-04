"""Freeze and verify the v4.0 public benchmark holdout without replay or providers."""

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path

from eval.benchmark_data import LONGMEMEVAL_TYPES, LOCOMO_TYPES, dataset_rows, load_questions


SEED = 20261203
LOCOMO_FILE = "locomo10.json"
LONGMEMEVAL_FILE = "longmemeval_s_cleaned.json"
SHADOW_REPORT = "v3_3_shadow_results.json"
ATTEMPT_REPORT = "phase4_live_attempt_status.json"
PAYLOAD_HASH = "manifest_payload_sha256"


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def canonical_hash(data) -> str:
    contents = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(contents.encode("utf-8")).hexdigest()


def seeded_order(refs, namespace: str) -> list[str]:
    """SHA-256 order is independent of Python hash seeds and input order."""
    return sorted(refs, key=lambda ref: (canonical_hash([SEED, namespace, ref]), ref))


def historical_exclusions(report_dir: Path) -> tuple[set[str], set[str]]:
    shadow = json.loads((report_dir / SHADOW_REPORT).read_text(encoding="utf-8"))
    attempts = json.loads((report_dir / ATTEMPT_REPORT).read_text(encoding="utf-8"))
    locomo_corpora = {"conv-26"}
    long_ids = set(attempts["datasets"]["longmemeval"]["question_ids"])
    locomo_corpora.update(ref.rsplit(":", 1)[0] for ref in attempts["datasets"]["locomo"]["question_ids"])
    for group in shadow["groups"].values():
        for case in group["cases"]:
            if case["benchmark"] == "locomo":
                locomo_corpora.add(case["corpus_id"])
            elif case["benchmark"] == "longmemeval":
                long_ids.add(case["question_id"])
    return locomo_corpora, long_ids


def select_locomo(path: Path, excluded: set[str]) -> list[dict]:
    questions = defaultdict(dict)
    metadata = {}
    known_corpora = set()
    for question in load_questions(path, "locomo"):
        known_corpora.add(question.corpus)
        if question.corpus in excluded:
            continue
        questions[question.corpus][question.ref] = {
            "question_id": question.ref, "task": question.task, "evidence_unit": question.evidence_unit,
        }
        if question.corpus not in metadata:
            metadata[question.corpus] = {
                "session_count": len(question.sessions),
                "turn_count": sum(len(session.messages) for session in question.sessions),
            }
    if missing := excluded - known_corpora:
        raise ValueError(f"Unknown excluded LoCoMo corpora: {sorted(missing)}")

    tasks = sorted(LOCOMO_TYPES.values())
    eligible = []
    for corpus, records in questions.items():
        counts = Counter(record["task"] for record in records.values())
        if all(counts[task] >= 3 for task in tasks):
            eligible.append(corpus)
    if len(eligible) < 2:
        raise ValueError("Need two unseen LoCoMo corpora with at least three questions per type")

    clusters = []
    for corpus in seeded_order(eligible, "locomo/corpora")[:2]:
        selected = []
        for task in tasks:
            refs = (ref for ref, record in questions[corpus].items() if record["task"] == task)
            selected.extend(questions[corpus][ref] for ref in seeded_order(refs, f"locomo/{corpus}/{task}")[:3])
        clusters.append({"corpus_id": corpus, **metadata[corpus], "questions": selected})
    return clusters


@dataclass(frozen=True)
class LongSource:
    task: str
    evidence_unit: str
    session_count: int
    turn_count: int
    haystack_sha256: str


def long_source(row: dict) -> LongSource:
    task = row["question_type"]
    if task not in LONGMEMEVAL_TYPES:
        raise ValueError(f"Unknown LongMemEval-S question type: {task!r}")
    sessions = row["haystack_sessions"]
    if not sessions or len(sessions) != len(row["haystack_session_ids"]) or len(sessions) != len(row["haystack_dates"]):
        raise ValueError(f"Invalid haystack metadata for {row['question_id']}")
    # Matching compares the whole conversation content, even if dates, IDs, or evidence annotations differ.
    session_hashes = [canonical_hash([(turn["role"], turn["content"]) for turn in session]) for session in sessions]
    evidence_unit = "turn" if any(turn.get("has_answer") is True for session in sessions for turn in session) else "session"
    return LongSource(task, evidence_unit, len(sessions), sum(map(len, sessions)), canonical_hash(sorted(session_hashes)))


def select_longmemeval(path: Path, excluded: set[str]) -> tuple[list[dict], set[str]]:
    sources = {}
    for row in dataset_rows(path):
        ref = row["question_id"]
        if ref in sources:
            raise ValueError(f"Duplicate LongMemEval-S question ID: {ref}")
        sources[ref] = long_source(row)
    if missing := excluded - sources.keys():
        raise ValueError(f"Unknown excluded LongMemEval-S questions: {sorted(missing)}")

    excluded_base_ids = {ref.removesuffix("_abs") for ref in excluded}
    seen_haystacks = {source.haystack_sha256 for ref, source in sources.items()
                      if ref.removesuffix("_abs") in excluded_base_ids}
    reused_haystacks = {ref for ref, source in sources.items()
                        if ref.removesuffix("_abs") not in excluded_base_ids and source.haystack_sha256 in seen_haystacks}
    used_haystacks = set(seen_haystacks)
    clusters = []
    for task in sorted(LONGMEMEVAL_TYPES):
        refs = (ref for ref, source in sources.items() if source.task == task
                and not ref.endswith("_abs") and ref not in excluded_base_ids)
        selected = []
        for ref in seeded_order(refs, f"longmemeval/{task}"):
            source = sources[ref]
            if source.haystack_sha256 in used_haystacks:
                continue
            used_haystacks.add(source.haystack_sha256)
            selected.append({
                "corpus_id": ref, "session_count": source.session_count, "turn_count": source.turn_count,
                "haystack_sha256": source.haystack_sha256,
                "questions": [{"question_id": ref, "task": task, "evidence_unit": source.evidence_unit}],
            })
            if len(selected) == 2:
                break
        if len(selected) != 2:
            raise ValueError(f"Need two unseen LongMemEval-S corpora with distinct haystacks for {task!r}")
        clusters.extend(selected)
    return clusters, reused_haystacks


def describe_clusters(corpora: list[dict]) -> dict:
    counts = Counter(question["task"] for corpus in corpora for question in corpus["questions"])
    return {"corpus_count": len(corpora), "question_count": counts.total(),
            "task_counts": dict(sorted(counts.items())), "corpora": corpora}


def build_manifest(data_dir: Path, report_dir: Path) -> dict:
    excluded_locomo, excluded_long = historical_exclusions(report_dir)
    locomo_path = data_dir / LOCOMO_FILE
    long_path = data_dir / LONGMEMEVAL_FILE
    locomo = select_locomo(locomo_path, excluded_locomo)
    longmemeval, reused_haystacks = select_longmemeval(long_path, excluded_long)
    manifest = {
        "schema_version": 1,
        "purpose": "v4.0 cross-corpus holdout preregistration",
        "seed": SEED,
        "selection": {
            "ordering": "Ascending SHA-256 of compact UTF-8 JSON [seed, namespace, identifier], with identifier as tie-break.",
            "locomo": "Two eligible unseen corpus IDs, then three questions per official type in each corpus.",
            "longmemeval": "Two questions per official type, one per haystack. Excludes _abs variants and siblings of historical or attempted questions.",
            "haystack_identity": "SHA-256 of sorted per-session role/content digests, ignoring source IDs, dates, order between sessions and evidence labels. Distinct haystacks may share distractor sessions.",
            "scope": "Only corpus and question metadata are preregistered. No provider calls, replay, questions, answers or gold evidence IDs.",
        },
        "historical_exclusions": {
            "source_reports": [{"file": name, "sha256": file_hash(report_dir / name)}
                               for name in (SHADOW_REPORT, ATTEMPT_REPORT)],
            "policy": "Exclude v3.3 old regression and both shadow tiers, including all Tier 2 LoCoMo corpora and LongMemEval-S haystacks; also exclude planned IDs in the archived incomplete live attempt.",
            "locomo_corpora": sorted(excluded_locomo),
            "longmemeval_question_ids": sorted(excluded_long),
            "longmemeval_base_ids": sorted({ref.removesuffix("_abs") for ref in excluded_long}),
            "longmemeval_duplicate_haystack_ids": sorted(reused_haystacks),
        },
        "source_datasets": {
            name: {"file": path.name, "sha256": file_hash(path)}
            for name, path in (("locomo", locomo_path), ("longmemeval", long_path))
        },
        "benchmarks": {"locomo": describe_clusters(locomo), "longmemeval": describe_clusters(longmemeval)},
    }
    manifest[PAYLOAD_HASH] = canonical_hash(manifest)
    return manifest


def freeze_manifest(path: Path, manifest: dict, *, check: bool = False) -> str:
    expected = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if check:
        actual = path.read_bytes()
        if actual != expected:
            raise ValueError(f"Frozen holdout differs from its source data or recorded selection: {path}")
    else:
        try:
            with path.open("xb") as stream:
                stream.write(expected)
        except FileExistsError:
            return freeze_manifest(path, manifest, check=True)
    return sha256(expected).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v4_holdout_manifest.json"))
    parser.add_argument("--check", action="store_true", help="Validate the frozen file without writing it")
    args = parser.parse_args()
    manifest = build_manifest(args.data_dir, args.report_dir)
    digest = freeze_manifest(args.output, manifest, check=args.check)
    print(f"{args.output} SHA-256 {digest}")
    for name, benchmark in manifest["benchmarks"].items():
        print(f"{name}: {benchmark['corpus_count']} corpora, {benchmark['question_count']} questions")


if __name__ == "__main__":
    main()
