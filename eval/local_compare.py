"""Summarize two completed runs with identical data, models, budgets and probe."""

import argparse
from pathlib import Path
from statistics import mean

from eval.local_corpus import read, write


def load_run(path):
    rows = read(path / "cases.json")
    indexed = {row["id"]: row for row in rows}
    if len(rows) != len(indexed) or len(rows) != read(path / "complete.json")["questions"]:
        raise ValueError(f"Missing or duplicate rows in {path}")
    return indexed


def metrics(pairs):
    scored = [(a, b) for a, b in pairs if a["target"]]
    result = {
        "questions": len(pairs), "scored": len(scored),
        "targets": sum(len(a["target"]) for a, _ in scored),
        "unresolved": {a["id"]: a["unresolved"] for a, _ in pairs if a["unresolved"]},
        "tokens": [round(mean(pair[i]["input_tokens"] for pair in pairs), 2) for i in range(2)],
        "first_tokens": [round(mean(pair[i]["rounds"][0]["tokens"] for pair in pairs), 2) for i in range(2)],
        "followup": [[pair[i]["id"] for pair in pairs if len(pair[i]["rounds"]) > 1] for i in range(2)],
    }
    for key in pairs[0][0]["hits"]:
        full = [{p[i]["id"] for p in scored if p[i]["target"] == p[i]["hits"][key]} for i in range(2)]
        result[key] = {
            "sources": [sum(len(p[i]["hits"][key]) for p in scored) for i in range(2)],
            "questions": list(map(len, full)), "gains": sorted(full[1] - full[0]), "losses": sorted(full[0] - full[1]),
        }
    return result


def compare(before, after):
    configs = [read(p / "config.json") for p in (before, after)]
    for config in configs:
        config.pop("sources")
    if configs[0] != configs[1]:
        raise ValueError("Evaluation configurations differ")
    left, right = load_run(before), load_run(after)
    if not left or left.keys() != right.keys():
        raise ValueError("Question sets differ")
    pairs = [(row, right[key]) for key, row in left.items()]
    for a, b in pairs:
        if any(a[key] != b[key] for key in ("cohort", "benchmark", "target", "unit", "corpus", "unresolved")):
            raise ValueError(f"Different labels or corpus: {a['id']}")
    groups = {"all": pairs}
    for key in sorted({row["cohort"] for row in left.values()}):
        groups[key] = [pair for pair in pairs if pair[0]["cohort"] == key]
    if "diagnostic" in groups and "public" in groups:
        groups["public40"] = groups["diagnostic"] + groups["public"]
    if "history" in groups:
        for dataset in {a["benchmark"] for a, _ in groups["history"]}:
            groups["history_" + dataset] = [p for p in groups["history"] if p[0]["benchmark"] == dataset]
    return {name: metrics(group) for name, group in groups.items()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    if args.output.exists():
        cli.error("Choose a new output file")
    summary = compare(args.before, args.after)
    write(args.output, summary)
    for label, item in summary.items():
        print(label, item["scored"], {k: v["questions"] for k, v in item.items()
                                      if isinstance(v, dict) and "questions" in v}, item["tokens"])
