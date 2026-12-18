"""Materialize independent Ext-2a and Ext-2b vocabularies and their hash inventories."""

import hashlib
import json
import re
from pathlib import Path

from .discussions import NOTES
from .projects import DEV, TEST
from . import projects_v2

MANIFEST = Path(__file__).resolve().parents[1] / "fixtures" / "coding_ext2_manifest.json"
MANIFEST_V2 = MANIFEST.with_name("coding_ext2b_manifest.json")
ARMS = ("rolling_window", "plain_bm25", "plain_vector_rag", "recency_vector_rag",
        "memweave_fast", "memweave_hybrid")
HYBRIDS = ("memweave_hybrid_v012", "memweave_hybrid_v013")
ARMS_V2 = (*ARMS[:-1], *HYBRIDS)
KINDS = ("active_after_override", "stale_anchor_true_positive", "stale_anchor_negative_trap",
         "long_horizon_invariant", "as_of_point_in_time", "paraphrase_and_unslotted_prose",
         "concurrency_and_isolation")

# Each side has independent prompts, interference templates and domain terms.
REVIEWS = {
    "dev": (
        "During review of the {} we noticed a discrepancy between the help example and what the debug trace prints. Capture the smallest failing input, check the branch that handled it and update the assertion before changing the documented behavior.",
        "For the {} compare a clean start with a second invocation in the same process. Watch for leftover module state. A second call should be able to construct its own dependencies without borrowing anything initialized by the first call.",
        "The latest timing run of the {} included setup in the measured section. Move object construction out of the loop, keep a sample with empty input and report the spread across trials alongside the median on the review thread.",
        "A contributor wants to split the {} into a small adapter and an implementation with no ambient inputs. Sketch the new call sites first. The caller needs enough information to distinguish a missing argument from one deliberately supplied as empty.",
        "We still need a regression for the {} under interrupted execution. Introduce a deterministic pause immediately after the first side effect, cancel the operation and examine the cleanup trace for resources that might otherwise outlive the parent process.",
        "I reviewed a suggested warning from the {}. Printing the whole input would make build logs difficult to inspect. Include a short description and the relevant field name so the operator can find the offending setting without reproducing the entire invocation.",
    ),
    "test": (
        "Today's incident drill exercised the {} with a partially populated record. The consumer accepted its shape but later dereferenced an absent member. Validate at the translation boundary and route malformed samples to a diagnostic sink that preserves their original order.",
        "In the {} a wide batch produces an allocation spike before the first result becomes visible. Try streaming the intermediate representation in bounded slices. Plot peak memory against item count and include a tiny case to quantify the constant overhead of iterators.",
        "Consider rolling out the {} behind a per-deployment toggle. The previous and proposed implementations could compute results for identical traffic while only one publishes. Group mismatches by reason so reviewers can distinguish a harmless ordering difference from missing data.",
        "A trace collected around the {} shows two writers replacing each other's output during a rolling upgrade. Reproduce with barriers at the handoff and record both revision numbers. The follow-up patch needs a regression across adjacent protocol generations.",
        "Our compatibility table for the {} lacks non-ASCII examples and a sample at the largest accepted size. Include a combining mark, a supplementary character and an empty field. Verify byte counts at each boundary instead of assuming that character length matches wire length.",
        "We saw a stalled deployment after the {} emitted a high-cardinality label. Replace the individual resource names with a handful of outcome categories. Keep full details in a bounded trace for inspection and confirm the metrics backend can discard the previous series.",
    ),
}

OPERATIONS = {
    "dev": {
        "edit": "Recheck the rewritten implementation in {}.",
        "rename": "Does moving {} affect the recorded advice?",
        "delete": "Investigate the removal of {}.",
        "dirty": "Check local edits against our reference for {}.",
        "staged": "Inspect the index entry concerning {}.",
        "commit": "Has the revision pinned for {} changed?",
        "sibling": "Was {} affected by adjacent maintenance?",
        "absent": "Classify {} in the unpacked source export.",
        "shallow": "Evaluate {} with truncated ancestry.",
        "transaction": "Check competing writes, replay and task separation for {}.",
    },
    "test": {
        "edit": "Assess freshness following a patch to {}.",
        "rename": "Is the former location of {} trustworthy?",
        "delete": "Can a decision tied to the vanished {} stand?",
        "dirty": "Validate {} before saving uncommitted changes.",
        "staged": "Compare the queued modification of {} with its baseline.",
        "commit": "Determine whether the head still satisfies the {} pin.",
        "sibling": "Review {} after neighboring updates.",
        "absent": "What evidence survives for {} without repository metadata?",
        "shallow": "Can we verify {} from a depth-one checkout?",
        "transaction": "Enforce write preconditions, deduplication and boundaries on {}.",
    },
}


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def filenames(p):
    folder, func, *_ = p.code
    return {key: f"{folder}/{func}_{part}.py" for key, part in dict(
        edit="policy", rename="legacy", renamed="public", delete="fallback", dirty="parse",
        staged="format", sibling="stable", neighbor="logging", added="metrics").items()}


def _materials(split):
    if split == "test_v2":
        return projects_v2.REVIEWS, projects_v2.NOTES, projects_v2.OPERATIONS
    return REVIEWS[split], NOTES, OPERATIONS[split]


def materialize(p, split):
    events, questions = [], []
    paths = filenames(p)
    dev = split == "dev"
    reviews, notes, operations = _materials(split)

    def event(text, key=None, version=0):
        n = len(events)
        row = dict(id=f"{p.name}-{n:02d}", session=f"{p.name}-s{n // 6}", text=text,
                   slot=key, version=version)
        events.append(row)
        return row["id"]

    def ask(kind, sub, text, **labels):
        questions.append(dict(id=f"{p.name}-q{len(questions) + 1:02d}", kind=KINDS[kind], sub=sub,
                              query=text, **labels))

    def revision(chain, n):
        key, topic, values, _ = chain[:4]
        if split == "test_v2":
            line = ("The prototype implements {} for {}.", "Move to {} for {} in this iteration.",
                    "Our final review mandates {} for {}.")[n].format(values[n], topic)
        elif dev:
            line = ("At kickoff we selected {} for {}.", "The team now requires {} for {}.",
                    "Use {} for {} following our last review.")[n].format(values[n], topic)
        else:
            line = ("At inception the {} was set to {}.", "Adopt {} as {} for the next rollout.",
                    "The binding {} is now {}.")[n]
            line = line.format(values[n], topic) if n == 1 else line.format(topic, values[n])
        return event(line, key, n)

    def fact(spec):
        key, line, answer, query = spec
        return dict(source=event(line, key), answer=answer, query=query)

    law = fact(p.invariant)
    past = revision(p.revision, 0)
    if p.extra:
        revision(p.extra, 0)
    for i in range(36):
        if i == 3:
            para = fact(p.paraphrase)
        if i == 7:
            prose = event(p.prose[0])
        if i == 13:
            revision(p.revision, 1)
        if i == 22 and p.extra:
            secondary = revision(p.extra, 1)
        if i == 31:
            latest = revision(p.revision, 2)
        # Latin rotation, each component meets all six engineering situations.
        component = (i // 6 + i % 6) % 6
        event(reviews[i % 6].format(p.components[component]) + " " + notes[p.name][component])
    for follow_up in notes[p.name][6:]:
        event(follow_up)

    def current(chain, source):
        _, _, values, query = chain[:4]
        ask(0, "current", query, answer=values[-1], obsolete=values[:-1], source=source)

    current(p.revision, latest)
    if p.extra:
        current(p.extra, secondary)
    ask(3, "invariant", law["query"], answer=law["answer"], source=law["source"])
    values = p.revision[2]
    ask(4, "history", p.revision[4], answer=values[0], future=values[1:], source=past)
    ask(5, "paraphrase", para["query"], answer=para["answer"], source=para["source"])
    ask(5, "prose", p.prose[2], answer=p.prose[1], source=prose)
    for op in (*p.positives, "sibling", "absent", "shallow", "transaction"):
        target = paths.get(op, paths["sibling"]) if op != "commit" else p.name
        if op == "transaction":
            target = p.name
        kind = 1 if op in p.positives else 6 if op == "transaction" else 2
        ask(kind, op, operations[op].format(target), target=target)
    return dict(name=p.name, split=split, domain=p.domain, keywords=p.keywords.split(), code=p.code,
                anchor_slot=p.code[1] + "pin",
                paths=paths, events=events, questions=questions,
                # Separate fixture for a fixed interleaving of two writers and a competing task.
                transaction=dict(slot=p.code[1] + "race", topic=p.name + "gate",
                                 values=[p.name + v for v in ("East", "West", "North", "South")]))


def scenes(split):
    projects = {"dev": DEV, "test": TEST, "test_v2": projects_v2.PROJECTS}
    return [materialize(p, split) for p in projects[split]]


def raw_stream(scene):
    return "\n".join(e["text"] for e in scene["events"])


def require_pressure(name, tokens, budget=1800):
    if tokens <= budget:
        raise ValueError(f"Insufficient context pressure: scene={name}, tokens={tokens}, budget={budget}")


def measure_inputs(count):
    """Pure input audit. No queries, rankers, or preset initialization."""
    if getattr(count.encoding, "name", None) != "cl100k_base":
        raise RuntimeError("A pinned offline cl100k_base vocabulary is required")
    result = {}
    for split in ("dev", "test"):
        for scene in scenes(split):
            body = raw_stream(scene)
            events = scene["events"]
            result[scene["name"]] = dict(split=split, tokens=count(body), bytes=len(body.encode()),
                                         sha256=digest(body.encode()), events=len(events),
                                         sessions=len({e["session"] for e in events}))
    return result


def normalize(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def inventory(split):
    from memweave.storage.lexical import coverage_terms

    rows, axes = [], {}
    def include(key, *values):
        axes.setdefault(key, set()).update(map(normalize, values))

    reviews, notes, operations = _materials(split)
    include("review_templates", *reviews)
    include("operation_templates", *operations.values())
    for scene in scenes(split):
        name = scene["name"]
        include("review_templates", *notes[name])
        ev = scene["events"]
        include("projects", name)
        include("domains", scene["domain"])
        include("keywords", *scene["keywords"])
        include("paths", *scene["paths"].values(), scene["code"][0] + "/__init__.py")
        include("slots", *(e["slot"] for e in ev if e["slot"]), scene["transaction"]["slot"], scene["anchor_slot"])
        include("sources", *(e["text"] for e in ev))
        include("values", *scene["transaction"]["values"])
        assert len({e["text"] for e in ev}) == len(ev)
        qs = scene["questions"]
        assert {q["kind"] for q in qs} == set(KINDS)
        items = []
        for q in qs:
            include("queries", q["query"])
            pattern = q["query"].replace(q.get("target", "\x00"), "item")
            for word in scene["keywords"]:
                pattern = re.sub(r"\b" + re.escape(word) + r"\b", "term", pattern, flags=re.I)
            include("templates", pattern)
            if "answer" in q:
                labels = [q["answer"], *q.get("obsolete", ()), *q.get("future", ())]
                include("values", *labels)
                assert all(v.casefold() not in q["query"].casefold() for v in labels)
                src, = [e for e in ev if q["answer"] in e["text"]]
                assert src["id"] == q["source"]
                if q["kind"] == KINDS[5]:
                    assert len(coverage_terms(src["text"]) & coverage_terms(q["query"])) <= 1
                    assert (src["slot"] is None) == (q["sub"] == "prose")
            items.append(dict(id=q["id"], sha256=digest(q)))
        rows.append(dict(id=name, sha256=digest(scene), questions=items))
    return rows, axes


def manifest(pressure):
    if set(pressure) != {p.name for p in (*DEV, *TEST)}:
        raise ValueError("All eight input lengths are required")
    for name, item in pressure.items():
        require_pressure(name, item["tokens"])
    dev, a = inventory("dev")
    test, b = inventory("test")
    overlap = {k: sorted(a[k] & b[k]) for k in a}
    def words(axes):
        return set(" ".join(axes["sources"] | axes["queries"]).split())
    overlap["foreign_keywords"] = sorted((a["keywords"] & words(b)) | (b["keywords"] & words(a)))
    if any(overlap.values()):
        raise ValueError(f"Split overlap: {overlap}")
    ids = [q["id"] for s in dev + test for q in s["questions"]]
    assert len(set(ids)) == len(ids) == 100
    assert [len(s["questions"]) for s in dev + test] == [12] * 3 + [13] * 4 + [12]
    data = dict(schema=2, encoding="cl100k_base", pressure=pressure, intersections=overlap, splits={
        split: dict(scenes=group, sha256=digest(group)) for split, group in (("dev", dev), ("test", test))
    })
    return {**data, "sha256": digest(data)}


def manifest_v2(count):
    """Register inputs only. Never instantiate a retriever, embedder or scorer."""
    if getattr(count.encoding, "name", None) != "cl100k_base":
        raise ValueError("Ext-2b requires the offline cl100k_base vocabulary")
    pressure = {}
    for scene in scenes("test_v2"):
        name, events = scene["name"], scene["events"]
        raw = raw_stream(scene)
        tokens = count(raw)
        if not 2400 <= tokens <= 3500:
            raise ValueError(f"scene={name}, tokens={tokens}, required=2400..3500")
        sessions = len({e["session"] for e in events})
        assert sessions == 8 and sum(e["slot"] is None for e in events) >= 41
        pressure[name] = dict(split="test_v2", tokens=tokens, bytes=len(raw.encode()),
                              sha256=digest(raw.encode()), events=len(events), sessions=sessions)
    group, new = inventory("test_v2")
    _, dev = inventory("dev")
    _, test = inventory("test")
    old = {key: dev[key] | test[key] for key in dev}
    intersections = {key: sorted(values & old[key]) for key, values in new.items()}

    def words(axes):
        return set(" ".join(axes["sources"] | axes["queries"]).split())

    intersections["foreign_keywords"] = sorted((old["keywords"] & words(new)) | (new["keywords"] & words(old)))
    if len(intersections) != 12 or any(intersections.values()):
        raise ValueError(f"Ext-2b isolation failure: {intersections}")
    assert len(pressure) == 5 and [len(row["questions"]) for row in group] == [13] * 4 + [12]
    assert len({q["id"] for row in group for q in row["questions"]}) == 64
    data = dict(schema=3, encoding="cl100k_base", reference_sha256=digest(MANIFEST.read_bytes()),
                pressure=pressure, intersections=intersections,
                splits={"test_v2": dict(scenes=group, sha256=digest(group))})
    return {**data, "sha256": digest(data)}


def verify(split):
    path = MANIFEST_V2 if split == "test_v2" else MANIFEST
    original = json.loads(path.read_bytes())
    if split == "test_v2" and original["reference_sha256"] != digest(MANIFEST.read_bytes()):
        raise ValueError("Ext-2a manifest changed")
    checksum = original.pop("sha256")
    if digest(original) != checksum:
        raise ValueError("Manifest checksum mismatch")
    rows = scenes(split)
    checked = [dict(id=s["name"], sha256=digest(s),
                    questions=[dict(id=q["id"], sha256=digest(q)) for q in s["questions"]]) for s in rows]
    if original["splits"][split] != dict(scenes=checked, sha256=digest(checked)):
        raise ValueError("Split checksum mismatch")
    return rows
