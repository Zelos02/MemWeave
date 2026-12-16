import json

import pytest

from eval.local_compare import compare
from eval.local_corpus import write
from eval.local_retrieval import dated_operands, offline_only, packets


def test_probe_reads_only_source_bound_quotes_and_rejects_ambiguous_events():
    messages = [
        {"role": "system", "content": "Instructions"},
        {"role": "user", "name": "a", "content": "I ordered the box on 1/15."},
        {"role": "system", "content": "Archive\n" + json.dumps(
            {"sources": [{"turn_id": "b", "content": "It arrived on 1/20."}]},
        )},
        {"role": "user", "name": "question", "content": "Did it arrive on 1/21? I ordered it on 1/14."},
    ]
    assert [key for key, _ in packets(messages)] == ["a", "b"]
    assert [(o["turn_id"], o["literal"]) for o in dated_operands(messages)] == [("a", "1/15"), ("b", "1/20")]
    messages.insert(-1, {"role": "user", "content": "[source_turn_id=c]\nI ordered a key on 1/10."})
    assert [o["turn_id"] for o in dated_operands(messages)] == ["b"]


def test_network_guard_denies_connections_before_dialing():
    with pytest.raises(RuntimeError, match="Network access"):
        offline_only("socket.connect", (None, ("127.0.0.1", 80)))


def test_comparison_counts_empty_candidates_keeps_unlabeled_cost_and_rejects_drift(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for folder, hits in ((a, []), (b, ["ref"])):
        folder.mkdir()
        write(folder / "config.json", {"sources": {"agent.py": folder.name}, "model": "same"})
        write(folder / "complete.json", {"questions": 2})
        common = dict(benchmark="test", cohort="public", corpus="c", unit="turn", unresolved=[])
        write(folder / "cases.json", [
            dict(common, id="q", target=["ref"], hits={"last_full": hits}, input_tokens=10, rounds=[{"tokens": 10}]),
            dict(common, id="u", target=[], hits={"last_full": []}, input_tokens=20, rounds=[{"tokens": 20}]),
        ])
    scores = compare(a, b)["all"]
    assert scores["scored"] == 1 and scores["tokens"] == [15, 15]
    assert scores["last_full"]["questions"] == [0, 1]
    assert scores["last_full"]["gains"] == ["q"]
    write(b / "config.json", {"sources": {}, "model": "different"})
    with pytest.raises(ValueError, match="configurations differ"):
        compare(a, b)
