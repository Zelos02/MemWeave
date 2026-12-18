"""python -m eval.coding_ext2 --split dev --output <new directory> --e5-cache-dir <cache>"""

import argparse
import json
import os
import platform
from pathlib import Path

from .runtime import offline


def main(attempts):
    from memweave.core.budget import TokenCounter
    from memweave.local_embed import LocalONNXEmbedding, SHA256
    from .arms import run_arm
    from .corpus import ARMS, ARMS_V2, HYBRIDS, KINDS, MANIFEST, MANIFEST_V2, digest, raw_stream, require_pressure, verify
    from .runtime import forbid_degradation, isolated_home
    from .sandbox import build, scratch
    from .scoring import summarize

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--split", choices=["dev", "test", "all", "test_v2"], required=True)
    p.add_argument("--arms", nargs="+", choices=(*ARMS, *HYBRIDS))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--e5-cache-dir", type=Path, default=os.getenv("MEMWEAVE_TEST_EMBED_CACHE"))
    p.add_argument("--token-budget", type=int, default=1800)
    args = p.parse_args()
    manifest = MANIFEST_V2 if args.split == "test_v2" else MANIFEST
    if args.split == "test_v2" and args.arms is not None and tuple(args.arms) != ARMS_V2:
        p.error("Ext-2b requires the seven registered arms in order")
    args.arms = args.arms or (ARMS_V2 if args.split == "test_v2" else ARMS)
    if not __debug__:
        p.error("Assertions are required")
    if len(set(args.arms)) != len(args.arms) or args.token_budget != 1800:
        p.error("Use distinct arms and the frozen 1800 token budget")
    vector = any("vector" in a or a.startswith("memweave_hybrid") for a in args.arms)
    if vector and not args.e5_cache_dir:
        p.error("A local E5 cache root is required for these arms")
    cache = args.e5_cache_dir.resolve(strict=True) if vector else None
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)

    def save(name, obj):
        with (out / name).open("x", encoding="utf8", newline="\n") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False, allow_nan=False)
            f.write("\n")

    count = TokenCounter(offline_only=True)
    if not count.encoding or count.encoding.name != "cl100k_base":
        raise RuntimeError("Install the pinned cl100k_base cache offline")
    embed = LocalONNXEmbedding(cache_dir=cache) if vector else None
    inputs = {f.name: digest(f.read_bytes()) for f in sorted(Path(__file__).parent.glob("*.py"))}
    import memweave
    engine = Path(memweave.__file__).parent
    files = {f.relative_to(engine).as_posix(): digest(f.read_bytes()) for f in sorted(engine.rglob("*.py"))}
    splits = ["dev", "test"] if args.split == "all" else [args.split]
    runs = {s: verify(s) for s in splits}
    lengths = json.loads(manifest.read_bytes())["pressure"]
    for batch in runs.values():
        for scene in batch:
            body = raw_stream(scene)
            actual = count(body)
            name = scene["name"]
            require_pressure(name, actual, args.token_budget)
            if actual != lengths[name]["tokens"] or digest(body.encode()) != lengths[name]["sha256"]:
                raise ValueError(f"Input mismatch: scene={name}, tokens={actual}")
    config = dict(split=args.split, arms=args.arms, budget=args.token_budget, model=SHA256 if vector else {},
                  fingerprint=embed.fingerprint if vector else None, threads=2, device="CPU",
                  encoding=count.encoding.name, manifest_sha256=digest(manifest.read_bytes()), code=inputs,
                  engine_sha256=digest(files), version=memweave.__version__, python=platform.python_version(),
                  recency=dict(bonus=0.04, half_life=24), latency="nearest rank, reads only")
    save("config.json", config)
    cases, summary = [], {}
    with scratch() as temp, isolated_home(temp, cache), forbid_degradation(), (
        out / "receipts.jsonl"
    ).open("x", encoding="utf8", newline="\n") as journal:
        for split, batch in runs.items():
            start = len(cases)
            for scene in batch:
                name = scene["name"]
                ops = [q["sub"] for q in scene["questions"] if q["kind"] in KINDS[1:3]]
                git = build(scene, ops)
                save(name + "-history.json", git)

                def record(case):
                    receipt = dict(split=split, **case)
                    journal.write(json.dumps(receipt, ensure_ascii=False, allow_nan=False) + "\n")
                    journal.flush()
                    cases.append(receipt)

                for arm in args.arms:
                    if attempts:
                        raise RuntimeError("Network violation")
                    db = temp / f"{name}-{arm}.sqlite3"
                    writes = run_arm(arm, scene, db, git["probes"], embed, count, args.token_budget, record)
                    if writes:
                        save(f"{name}-{arm}-events.json", writes)
                    print(split, name, arm, len(scene["questions"]), flush=True)
            rows = cases[start:]
            assert len(rows) == len({(r["id"], r["arm"]) for r in rows}) == sum(
                len(s["questions"]) for s in batch) * len(args.arms)
            summary[split] = summarize(rows)
    if attempts:
        raise RuntimeError("Network violation")
    save("cases.json", cases)
    save("summary.json", summary)
    save("complete.json", dict(cases=len(cases), external_attempts=len(attempts), scratch_removed=not temp.exists(),
                               sha256={f.name: digest(f.read_bytes()) for f in sorted(out.iterdir())}))


if __name__ == "__main__":
    with offline(process=True) as violations:
        main(violations)
