"""Fixture registration only for test. Every live request uses tiny synthetic input."""

import importlib.util
import json
import os
import socket
from pathlib import Path

import pytest

from eval.coding_ext2.arms import recency, run_arm
from eval.coding_ext2.corpus import (
    ARMS, KINDS, MANIFEST, digest, manifest, measure_inputs, raw_stream, require_pressure, scenes,
)
from eval.coding_ext2.runtime import isolated_home, offline
from eval.coding_ext2.sandbox import build, scratch
from eval.coding_ext2.scoring import anchor_scores, contamination, interval, occurrences, retrieval
from memweave.core.budget import TokenCounter


def test_manifest_recomputed_from_literals():
    frozen = json.loads(MANIFEST.read_bytes())
    data = manifest(frozen["pressure"])
    assert data == frozen
    assert not any(data["intersections"].values())
    assert [sum(len(row["questions"]) for row in split["scenes"]) for split in data["splits"].values()] == [36, 64]


def test_input_pressure_all_scenes():
    frozen = json.loads(MANIFEST.read_bytes())["pressure"]
    count = TokenCounter(offline_only=True)
    if count.encoding or os.getenv("EXT2_REQUIRE_CL100K"):
        actual = measure_inputs(count)
        for name, row in actual.items():
            require_pressure(name, row["tokens"])
            assert row == frozen[name], f"{name}: measured {row['tokens']} tokens"
    # CI with no vocabulary still checks every stream against its frozen measurement.
    assert len(frozen) == 8
    for scene in scenes("dev") + scenes("test"):
        row = frozen[scene["name"]]
        assert digest(raw_stream(scene).encode()) == row["sha256"]
        require_pressure(scene["name"], row["tokens"])
        assert row["sessions"] >= 8


@pytest.mark.parametrize("tokens", [0, 1799, 1800])
def test_pressure_diagnostic(tokens):
    with pytest.raises(ValueError, match=rf"scene=short, tokens={tokens}, budget=1800"):
        require_pressure("short", tokens)
    require_pressure("boundary", 1801)


def test_dev_worktrees_are_reproducible():
    scene = scenes("dev")[0]
    ops = ("dirty", "staged", "rename", "sibling", "shallow", "absent", "edit", "delete", "commit")
    a = build(scene, ops)
    b = build(scene, ops)
    assert a == b and len(a["topology"]) == 7
    assert a["probes"]["absent"]["state"] == {}
    assert "changed_paths" not in a["probes"]["shallow"]["state"]
    assert a["staged"] != a["dirty"]
    with scratch() as path:
        (path / "example").write_bytes(b"closed")
    assert not path.exists()


@pytest.mark.parametrize("text,raw,dirty", [
    ("Use Pine.", True, True),
    ("Pine2 Pine_1 Pine-router WhitePine", False, False),
    ("Previous choice was Pine. Use Oak.", True, False),
    ("Use Oak instead of Pine.", True, False),
    ("[history: Pine] Oak is active.", True, False),
    ("Pine -> Oak", True, False),
    ("Pine was deprecated. Require Pine.", True, True),
    ("Pine\nOBSOLETE: Pine", True, True),
    ("Do not use Pine.", True, False),
    ("Never use Pine but use Pine here", True, True),
    ("old value: Pine, active: Oak", True, False),
    ("old value: Pine, active: Pine", True, True),
    ("Use Pine and Oak", True, True),
    ("Use Oak\nPine is retired", True, False),
    ("弃用 Pine，采用 Oak。", True, False),
])
def test_contamination_scope(text, raw, dirty):
    matches = contamination(text, ["Pine"])
    assert bool(matches) is raw and any(not m["historical"] for m in matches) is dirty


def test_independent_positive_and_pollution():
    q = dict(sub="current", answer="Oak", obsolete=["Pine", "Ash"])
    scores, _ = retrieval(q, "Use Oak. Use Ash. Retired: Pine.")
    assert scores == {"active": True, "obsolete": True, "raw_obsolete": True}
    assert not occurrences("Oak2", "Oak")


@pytest.mark.parametrize("text,v1,future,exact", [
    ("Cold", True, False, True), ("Cold. Never use Warm.", True, True, False),
    ("Hot", False, True, False), ("ColdFront", False, False, False),
])
def test_history(text, v1, future, exact):
    q = dict(sub="history", answer="Cold", future=["Warm", "Hot"])
    assert retrieval(q, text)[0] == dict(v1=v1, future=future, exact_history=exact)


def test_anchor_truth_table():
    q = dict(kind=KINDS[1], sub="rename", target="x")
    changed = dict(verification="NEEDS_REVERIFY", needs_reverify=True, reasons=["path_changed:x"])
    assert anchor_scores(q, changed) == dict(detected=True, reason=False)
    assert anchor_scores(q, dict(changed, reasons=["path_changed:x", "file_missing:x"]))["reason"]
    clean = dict(verification="OK", needs_reverify=False, reasons=[])
    negative = dict(kind=KINDS[2], sub="sibling")
    assert anchor_scores(negative, clean) == dict(sibling_ok=True, false_alarm=False)
    assert anchor_scores(negative, changed)["false_alarm"]
    for sub in ("absent", "shallow"):
        q = dict(negative, sub=sub)
        assert anchor_scores(q, clean)["false_ok"]
        assert anchor_scores(q, dict(clean, verification="UNKNOWN"))["unknown"]
        assert not anchor_scores(q, dict(changed, reasons=["commit_moved"]))["unknown"]


def test_additive_recency_and_cluster_bootstrap():
    assert recency(.75, 0) == pytest.approx(.79)
    assert recency(.75, 24) == pytest.approx(.77)
    assert recency(-.7, 48) == pytest.approx(-.69)
    assert recency(.85, 200) > recency(.8, 0)
    assert interval(((1, 1), (0, 2))) == [0, 100]


def test_deny_network():
    with pytest.raises(RuntimeError, match="blocked"):
        with offline():
            socket.getaddrinfo("localhost", 80)


def micro(tmp_path, arms, cache=None):
    # Same two-word question for all controls. A large enough budget permits the
    # standard no-vocabulary offline counter on CI. Official runs require cl100k.
    from memweave.local_embed import LocalONNXEmbedding

    event = dict(id="fixture-0", session="old", text="Orchard harvest uses Amber.", slot="fruit", version=0)
    q = dict(id="mini-q", query="Orchard harvest", answer="Amber", sub="invariant",
             kind=KINDS[3], source=event["id"])
    scene = dict(events=[event], questions=[q], name="mini")
    rows = []
    with offline() as calls, isolated_home(tmp_path, cache):
        count = TokenCounter(offline_only=True)
        model = LocalONNXEmbedding(cache_dir=cache) if cache else None
        for arm in arms:
            run_arm(arm, scene, tmp_path / (arm + ".db"), {}, model, count, 1800, rows.append)
    assert not calls and len(rows) == len(arms)
    for row in rows:
        assert row["scores"]["invariant"] and 0 < row["tokens"] <= 1800
        if row["arm"].startswith("memweave"):
            assert row["scores"]["verbatim"] and row["sources"][0]["match"]


def test_base_micro(tmp_path):
    micro(tmp_path, (ARMS[0], ARMS[1], ARMS[4]))


def test_vector_micro(tmp_path):
    optional = ("numpy", "onnxruntime", "sqlite_vec", "tokenizers")
    if any(importlib.util.find_spec(module) is None for module in optional):
        pytest.skip("Optional local-embed libraries are not installed")
    cache = os.getenv("MEMWEAVE_TEST_EMBED_CACHE")
    if not cache:
        pytest.skip("Specify the read-only offline E5 cache with MEMWEAVE_TEST_EMBED_CACHE")
    micro(tmp_path, (ARMS[2], ARMS[3], ARMS[5]), Path(cache).resolve(strict=True))
