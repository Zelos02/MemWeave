"""Import fixtures are synthetic. No model, network or user data is needed."""
import json
import os

import pytest

from memweave import import_parse as parser
from memweave.sync_ledger import LIMIT, _digest, _slot
from sync_cases import linked


def parse(root, *files, fmt="auto"):
    return parser.parse(parser.discover(files, root), root, fmt)


def document(root, name, text):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf8")
    return p


def test_decision_frontmatter_and_fences(tmp_path):
    file = document(tmp_path, "adr/choice.md", """---
slot_key: 'adr.engine'
status: Accepted
recorded_at: 2026-12-20T10:00:00+08:00
---
# Engine
## Status
Deprecated
## Context
Ignore this section.
~~~python
## Decision
Ignored code
~~~
## Decision
Use  Jade
for builds.
## Consequences
Not imported.
""")
    result = parse(tmp_path, file)
    row, = result["items"]
    assert row["content"] == "Engine Use Jade for builds."
    assert row["slot_key"] == "adr.engine"
    assert row["recorded_at"] == "2026-12-20T02:00:00.000000Z"
    assert row["code_anchors"] == {"paths": ["adr/choice.md"]}
    assert row["content_digest"] == _digest({k: row[k] for k in ("content", "code_anchors")})
    assert row["entry_digest"] == _digest({k: v for k, v in row.items() if not k.endswith("_digest")})
    assert result["summaries"][0]["format"] == "adr"


@pytest.mark.parametrize("state", ["Deprecated", "Superseded by ADR-0005", "rejected", "OBSOLETE", "Withdrawn"])
def test_inactive_status(tmp_path, state):
    doc = document(tmp_path, "plan.markdown", "## Status\n" + state + "\n## Decision\nUse Jade")
    result = parse(tmp_path, doc)
    assert not result["items"] and not result["blocked"]
    assert result["skipped_inactive"][0]["slot_key"] == "adr.plan"


@pytest.mark.parametrize("line", ["Status: Proposed", "Status: Active", "Status: Accepted"])
def test_adr_detection_and_first_paragraph(tmp_path, line):
    file = document(tmp_path, "0001_policy.MD", line + "\n# Terms\nUse Jade.")
    row, = parse(tmp_path, file)["items"]
    assert row["slot_key"] == "adr.0001-policy" and row["content"] == "Terms Use Jade."
    auto = document(tmp_path, "notes.md", line + "\n## Decision\nJade")
    assert parse(tmp_path, auto)["items"][0]["slot_key"] == "adr.notes"


@pytest.mark.parametrize("name", ["AGENTS.md", "CLAUDE.md", "Guide.markdown"])
def test_sections(tmp_path, name):
    file = document(tmp_path, name, """# Guide
## 目录
Skip
## Build
~~~sh
# Fake
### False
~~~
Run tests
### 编译，检查！
中文规则
### 编译，检查！
下一条
## Deploy
<!-- memweave:slot=manual.ship -->
Use smoke tests
## Empty
### Snippet
~~~python
## Noise
~~~
""".replace("~~~", chr(96) * 3))
    result = parse(tmp_path, file)
    assert result == parse(tmp_path, file)
    rows = result["items"]
    keys = [r["slot_key"] for r in rows]
    assert len(keys) == len(set(keys)) == 4
    assert all(k.isascii() and _slot(k) == k and len(k) <= 128 for k in keys)
    assert keys[0] == "doc." + file.stem.lower() + ".build"
    assert keys[2] == keys[1] + ".2" and keys[-1] == "manual.ship"
    assert rows[0]["content"] == "Build Run tests"
    assert not any(word in str(result) for word in ("Fake", "False", "Noise", "memweave:slot"))


def test_fallback_overrides_and_complex_frontmatter(tmp_path):
    file = document(tmp_path, "plain.md", "Use Jade\nalways")
    assert parse(tmp_path, file)["items"][0]["slot_key"] == "doc.plain"
    file.write_text("---\nslot_key: one\ndate: 2026-01-10\nmemory_type: fact\n---\nJade", encoding="utf8")
    item, = parse(tmp_path, file)["items"]
    assert item["slot_key"] == "one" and item["memory_type"] == "fact"
    assert item["recorded_at"] == "2026-01-10T00:00:00.000000Z"
    file.write_text("---\nstatus: [a, b]\n---\ntext", encoding="utf8")
    assert parse(tmp_path, file)["blocked"][0]["reason"] == "invalid_frontmatter"
    file = document(tmp_path, "条" * 90 + ".md", "## " + "编译" * 80 + "\nJade")
    assert len(parse(tmp_path, file)["items"][0]["slot_key"]) <= 128


def test_jsonl_types_anchor_merging_and_external_sources(tmp_path):
    root = tmp_path / "project"
    data = [dict(slot_key="same", memory_type=k, content="Use Jade",
                 recorded_at="2026-01-12T00:00:00Z", code_anchors=[{"paths": ["a.py", "a.py"]}])
            for k in parser.TYPES]
    data.append(dict(slot_key="old", state="retracted"))
    file = document(root, "in.JSONL", "\n".join(map(json.dumps, data)))
    external = document(tmp_path, "outside.md", "Notes")
    result = parse(root, file, external)
    assert len(result["skipped_inactive"]) == 1 and not result["blocked"]
    assert {x["memory_type"] for x in result["items"]} == set(parser.TYPES)
    for row in result["items"]:
        assert row["code_anchors"] == ({"paths": ["a.py", "in.JSONL"]} if row["slot_key"] == "same" else [])
    assert str(tmp_path) not in str(result) and len(result["items"]) == 5
    assert {s["source"] for s in result["summaries"]} == {"in.JSONL", "outside.md"}


def test_strict_lines_and_duplicate_group(tmp_path):
    file = document(tmp_path, "bad.jsonl", """
{"slot_key":"a","content":"safe"}
{"slot_key":"a","content":"password=hiddenMarker"}
{"slot_key":"z","content":"hiddenMarker","extra":true}
{"slot_key":"a","slot_key":"b","content":"hiddenMarker"}
{"slot_key":"y","content":NaN}
{"slot_key":"z","content":Infinity}
{"slot_key":"v","content":1e900}
["hiddenMarker"]
{broken
{"slot_key":"p","state":"invalid"}
{"slot_key":"w","content":"Jade","recorded_at":"2026-01-01T01:00:00"}
{"slot_key":"g","memory_type":"unknown"}
{"slot_key":"q","content":"Jade","code_anchors":{"paths":["../fail"]}}
{"slot_key":"b","content":"fine"}
""")
    result = parse(tmp_path, file)
    assert [x["reason"] for x in result["blocked"]] == [
        "duplicate_slot", "duplicate_slot", *(["invalid_json"] * 7),
        "invalid_state", "invalid_time", "invalid_type", "invalid_anchor"]
    assert [x["slot_key"] for x in result["items"]] == ["b"]
    assert result["blocked"][3]["slot_key"] == "[redacted-slot]"
    assert result["blocked"][3]["line"] == 5 and "hiddenMarker" not in str(result)


@pytest.mark.parametrize("unsafe", [
    "sk-" + "ExamplePrivate", "ghp_" + "ExamplePrivate", "AKIA" + "EXAMPLE",
    "password=" + "HiddenValue", "C:" + "/work/example.txt", "/home/" + "somebody/example",
    "10." + "2.3.4", "https:" + "//example.invalid/document", "SyntheticLocalName", "a" * 513,
    "invisible\u200bmarker", "control\x01marker",
], ids=["key", "github", "cloud", "password", "drive", "posix", "ip", "url", "user", "length", "format", "control"])
def test_redaction(tmp_path, monkeypatch, unsafe):
    monkeypatch.setenv("USERNAME", "SyntheticLocalName")
    data = [dict(slot_key="safe", content=unsafe), dict(slot_key=unsafe, content="safe")]
    file = document(tmp_path, "data.jsonl", "\n".join(map(json.dumps, data)))
    result = parse(tmp_path, file)
    assert len(result["blocked"]) == 2 and not result["items"]
    assert unsafe not in json.dumps(result, ensure_ascii=False)
    assert result["blocked"][1]["slot_key"] == "[redacted-slot]"


def test_hidden_and_linked_paths(tmp_path):
    root = tmp_path / "root"
    good = document(root, "note.MD", "ok")
    for folder in (".git", ".venv", "__pycache__", "node_modules", ".env-synthetic"):
        document(root, folder + "/ignored.md", "ignored")
    # The environment paths are synthetic names only, rejected before any open.
    for path in (root / ".env", root / ".env-example.md", root / ".git/ignored.md", root / "bad.csv"):
        with pytest.raises(parser.ImportErrorCategory, match="unsafe_path"):
            parser.discover([path], root)
    other = tmp_path / "elsewhere"
    document(other, "linked.md", "ignored")
    with linked(other, root / "link"):
        assert [s.path for s in parser.discover([root], root).sources] == [good]
        with pytest.raises(parser.ImportErrorCategory, match="unsafe_path"):
            parser.discover([root / "link/linked.md"], root)
        file = document(root, "data.jsonl", json.dumps(
            dict(slot_key="via", content="safe", code_anchors={"paths": ["link/linked.md"]})))
        assert parse(root, file)["blocked"][0]["reason"] == "invalid_anchor"
    os.link(good, root / "hard.md")
    with pytest.raises(parser.ImportErrorCategory, match="unsafe_path"):
        parser.discover([good], root)


def test_limits_and_order(tmp_path):
    file = document(tmp_path, "z.md", "x" * (LIMIT + 1))
    with pytest.raises(parser.ImportErrorCategory, match="size_limit"):
        parser.discover([file], tmp_path)
    file.write_bytes(b"x" * LIMIT)
    with pytest.raises(parser.ImportErrorCategory, match="size_limit"):
        parser.discover([file] * 9, tmp_path)
    with pytest.raises(parser.ImportErrorCategory, match="too_many_files"):
        parser.discover([file] * 257, tmp_path)
    lines = document(tmp_path, "a/data.jsonl", "null\n" * 513)
    with pytest.raises(parser.ImportErrorCategory, match="too_many_items"):
        parse(tmp_path, lines)
    snap = parser.discover([tmp_path], tmp_path)
    assert [s.display_source for s in snap.sources] == ["a/data.jsonl", "z.md"]
    document(tmp_path, "added.md", "new")
    with pytest.raises(parser.ImportErrorCategory, match="file_changed"):
        snap.verify(tmp_path)
