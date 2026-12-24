"""Exercise the offline WPS deliverable, its trust boundaries and the independent deployment."""
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tomllib
import zipfile

import pytest
import yaml

from memweave.config import Settings
from scripts import build_wps_comate_skill as builder

ROOT = Path(__file__).resolve().parents[1]
WPS = ROOT / "integrations/wps-comate"
DEPLOY = WPS / "deploy"
SCRIPT = WPS / "scripts/memweave_skill.py"
PYTHON = [sys.executable, "-I", "-B", "-X", "utf8"]
NAMES = ["SKILL.md", "references/expert_persona_and_sop.md", "references/sample_campus_data.json",
         "scripts/memweave_skill.py"]
CASES = ["campus_reimbursement_conflict", "project_collab_implicit_conflict", "campus_missing_prerequisite"]
EXTRA_CASES = ["academic_paper_evolution", "coding_decision_evolution"]
PROFILES = {"general", "academic", "coding", "campus_service", "project_collab"}
GUARD = """
import runpy, sys
def block(event, args):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.exec", "os.spawn"}:
        raise AssertionError("external operation")
sys.addaudithook(block)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def call(work, *args, code=0, script=SCRIPT):
    proc = subprocess.run([*PYTHON, "-c", GUARD, script, *args], cwd=work, capture_output=True, timeout=45)
    assert proc.returncode == code and not proc.stderr, (proc.returncode, proc.stderr, proc.stdout)
    data = json.loads(proc.stdout.decode("utf8"))
    assert data["ok"] is (code == 0) and data["engine_mode"] == "embedded_fallback"
    assert str(work) not in str(data) and work.name not in proc.stdout.decode("utf8")
    if code:
        assert data["error"]
    else:
        assert set(data["scope"]) == {"tenant_id", "user_id", "project_id", "task_id"}
    return data


def test_no_network_or_dependency_and_profile_parity(record_property):
    tree = ast.parse(SCRIPT.read_text("utf8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(n.name.split(".")[0] for n in node.names)
        if isinstance(node, ast.ImportFrom):
            assert not node.level
            modules.add(node.module.split(".")[0])
        if isinstance(node, ast.Call):
            assert getattr(node.func, "id", None) not in {"__import__", "eval", "exec"}
            assert getattr(node.func, "attr", None) not in {"system", "popen", "import_module", "startfile"}
            if isinstance(node.func, ast.Attribute) and node.func.attr == "execute" and node.args:
                assert not isinstance(node.args[0], (ast.JoinedStr, ast.BinOp))
        if isinstance(node, ast.JoinedStr):
            text = "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
            assert not any(k in text.upper() for k in (
                "SELECT ", "INSERT ", "UPDATE ", "DELETE ", "CREATE ", "DROP ", "ALTER ", "PRAGMA "))
    assert modules <= sys.stdlib_module_names
    assert modules.isdisjoint({"urllib", "http", "socket", "ssl", "subprocess", "httpx", "requests"})
    assert modules <= {"argparse", "contextlib", "datetime", "decimal", "hashlib", "json", "os", "pathlib",
                       "re", "sqlite3", "stat", "sys"}
    script = runpy.run_path(str(SCRIPT))
    assert script["MAX_MISSING_PREREQUISITES"] == 2
    assert set(script["PROFILES"]) == PROFILES
    defaults = dict(slot_aliases={}, numeric_slots=[], required_slots={}, slot_conflicts=[], recommended_slots={})
    for name, rules in script["PROFILES"].items():
        profile = json.loads((ROOT / "src/memweave/profiles" / (name + ".json")).read_bytes())
        assert rules == {key: profile.get(key, empty) for key, empty in defaults.items()}
    record_property("wps_profiles", f"{len(script['PROFILES'])}/{len(PROFILES)}")


def test_dual_mode_handoff():
    _, header, instructions = (WPS / "SKILL.md").read_text("utf8").split("---", 2)
    config = yaml.safe_load(header)
    assert config["name"] == "memweave-campus-context" and config["description"]
    desc = config["description"].strip()
    assert 20 <= len(desc.split()) and len(desc) <= 200
    for name in ("recall_context", "analyze_context_relations", "get_source_turn", "get_task_history",
                 "get_task_state", "update_task_state", "ingest_agent_event"):
        assert "memweave_" + name in instructions
    for path in ("decisions/current", "decisions/stale", "task/state", "project/overview", "turns/{turn_id}"):
        assert "memweave://" + path in instructions
        assert "memweave://scopes/{tenant_id}/{user_id}/{project_id}/{task_id}/" + path in instructions
    for word in ["reverify-stale", "decision-review", "session-handoff", "embedded_fallback", "expected_version",
                 "401", "403", "REJECTED_STALE"]:
        assert word in instructions
    card = (WPS / NAMES[1]).read_text("utf8")
    assert all(name in card for name in CASES + EXTRA_CASES)
    for page in (instructions, card, (WPS / "README.md").read_text("utf8")):
        assert all(word in page for word in PROFILES | {"all-extended"})
    for page in (instructions, card):
        assert "http://" not in page and "https://" not in page and not builder.PRIVATE.search(page)


@pytest.mark.parametrize("bad", [".env", ".ENV.secrets", "bad\nname", "bad\x7fname", "bad\tname",
                                 "../escape.db", "stream:alias", "NUL", ""])
def test_refuse_db_without_echo(tmp_path, bad):
    result = call(tmp_path, "init-demo", "--db", str(tmp_path / bad) if bad else bad, code=1)
    assert set(result) == {"engine_mode", "ok", "error"} and not list(tmp_path.iterdir())


def test_nul_and_bad_arguments(tmp_path):
    # Operating systems cannot transport a NUL through argv.
    code = """import runpy,sys
main=runpy.run_path(sys.argv[1])["main"]
sys.exit(main(["init-demo", "--db", "private"+chr(0)+"db"]))"""
    p = subprocess.run([*PYTHON, "-c", code, SCRIPT], cwd=tmp_path, capture_output=True, timeout=30)
    assert p.returncode == 1 and not p.stderr and b"private" not in p.stdout and not json.loads(p.stdout)["ok"]
    call(tmp_path, "ingest", "--unrecognized", str(tmp_path), code=1)
    assert not list(tmp_path.iterdir())


def test_refuse_db_links(tmp_path):
    target = tmp_path / "kept"
    target.write_bytes(b"untouched")
    path = tmp_path / "linked.db"
    os.link(target, path)
    call(tmp_path, "init-demo", "--db", str(path), code=1)
    path.unlink()
    os.link(target, tmp_path / "linked.db-journal")
    call(tmp_path, "init-demo", "--db", str(path), code=1)
    assert target.read_bytes() == b"untouched" and not path.exists()
    folder = tmp_path / "real"
    folder.mkdir()
    link = tmp_path / "alias"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(folder), str(link))
    else:
        link.symlink_to(folder, target_is_directory=True)
    try:
        call(tmp_path, "init-demo", "--db", str(link / "demo.db"), code=1)
        assert not list(folder.iterdir())
    finally:
        os.rmdir(link) if os.name == "nt" else link.unlink()
    # Also test a file symlink, including Windows hosts without SeCreateSymbolicLinkPrivilege.
    check = runpy.run_path(str(SCRIPT))['check_file']
    try:
        link.symlink_to(target)
    except OSError as error:
        assert os.name == "nt" and error.winerror == 1314
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Path, "lstat", lambda self: os.stat_result((stat.S_IFLNK, 0, 0, 1, 0, 0, 0, 0, 0, 0)))
            with pytest.raises(ValueError):
                check(link)
    else:
        try:
            call(tmp_path, "init-demo", "--db", str(link), code=1)
        finally:
            link.unlink()
    assert target.read_bytes() == b"untouched"


def check_scenarios(data):
    cases = data["scenarios"]
    assert [s["id"] for s in cases] == CASES
    originals = json.loads((WPS / "sample_campus_data.json").read_bytes())["scenarios"]
    for case, sample in zip(cases, originals, strict=True):
        assert case["scope"]["task_id"] == "demo-" + sample["id"]
        assert [r["content"] for r in case["turns"]] == sample["turns"]
        assert case["profile_id"] == sample["profile_id"]
        sources = {t["turn_id"]: t["content"] for t in case["turns"]}
        for conflict in case["conflicts"]:
            assert all(conflict[key] for key in ("kind", "title", "detail", "slot_keys", "question",
                                                  "source_turn_ids", "evidence"))
            assert {e["source_turn_id"] for e in conflict["evidence"]} == set(conflict["source_turn_ids"])
            assert all(e["source_content"] == sources[e["source_turn_id"]] for e in conflict["evidence"])
    for case, budgets, key, cost, pairs in (
        (cases[0], ["2000", "1500"], "expense_amount", "2200", [["submission_channel", "special_constraint"]]),
        (cases[1], ["3000", "2000"], "planned_cost", "2600",
         [["meeting_mode", "member_availability"], ["tech_stack", "constraint"]]),
    ):
        chain = case["version_chains"]["budget_limit"]
        assert [v["value_text"] for v in chain] == budgets
        assert [v["status"] for v in chain] == ["superseded", "active"]
        assert [v["version_num"] for v in chain] == [1, 2]
        assert chain[0]["valid_to"] == chain[1]["valid_from"] and chain[1]["valid_to"] is None
        assert case["active_slots"]["budget_limit"] == budgets[1] and case["active_slots"][key] == cost
        assert [c["slot_keys"] for c in case["conflicts"]] == [[key, "budget_limit"], *pairs]
        assert [c["kind"] for c in case["conflicts"]] == ["numeric_exceeds"] + ["incompatible_values"] * len(pairs)
        assert cost + " > " + budgets[1] in case["conflicts"][0]["detail"]
    assert "北京" in cases[1]["active_slots"]["member_availability"]
    assert "纯离线" in cases[1]["active_slots"]["constraint"]
    assert "公网" in cases[1]["active_slots"]["tech_stack"]
    assert not cases[2]["conflicts"]
    assert [q["slot_key"] for q in cases[2]["missing_prerequisites"]] == ["applicant_identity", "campus"]


def test_demo_and_safe_mixed_source(tmp_path, record_property):
    cmd = ("init-demo", "--scenario", "all", "--db", "campus.db")
    demo = call(tmp_path, *cmd)
    check_scenarios(demo)
    assert call(tmp_path, *cmd) == demo
    for index, obsolete, still_live in ((0, "2000", "经费来源"), (1, "3000", "纯离线")):
        args = ("--db", "campus.db", "--task", "demo-" + CASES[index])
        current = call(tmp_path, *args, "recall")
        assert current["mode"] == "current" and obsolete not in json.dumps(current, ensure_ascii=False)
        assert any(t["excerpt"] and still_live in t["source_content"] for t in current["turns"])
        original = demo["scenarios"][index]["turns"][1]
        full = call(tmp_path, *args, "source", "--turn-id", original["turn_id"])
        assert full["content"] == original["content"] and obsolete in full["content"]
        then = call(tmp_path, *args, "recall", "--as-of", original["created_at"])
        assert then["active_slots"]["budget_limit"] == obsolete
        assert then["mode"] == "as_of" and len(then["turns"]) == 2
    one = call(tmp_path, "init-demo", "--scenario", CASES[1], "--db", "solo.db")
    assert one["scenarios"] == [demo["scenarios"][1]]
    record_property("wps_scenarios", "2/3/2")


def test_ingest_stale_source_and_time_boundaries(tmp_path):
    first = "2026-01-01T10:00:00+08:00"
    second = "2026-01-02T02:00:00Z"
    raw = "  上限是 2000 元。\n请按原话记录。  "

    def put(content, value, expected, at, code=0):
        return call(tmp_path, "ingest", "--content", content, "--slot", "预算上限", "--value", value,
                    "--source-type", "human_confirmed", "--expected-version", str(expected), "--timestamp", at,
                    code=code)

    a = put(raw, "2000", 0, first)
    b = put("上限改为 1500 元。", "1500", 1, second)
    assert a["task_version"] == a["slot_version"] == 1 and a["superseded_version_id"] is None
    assert b["task_version"] == b["slot_version"] == 2 and b["superseded_version_id"] == a["version_id"]
    denied = put("未获准的请求", "9600", 1, "2026-01-03T02:00:00Z", code=2)
    assert denied["status"] == "REJECTED_STALE" and denied["expected_version"] == 1
    assert denied["actual_version"] == denied["task_version"] == 2
    history = call(tmp_path, "history", "--slot", "budget_limit")
    assert [a["action"] for a in history["audit_logs"]] == ["CREATED", "SUPERSEDED", "CREATED", "REJECTED_STALE"]
    assert history["audit_logs"][-1]["turn_id"] == denied["turn_id"]
    assert [v["value_text"] for v in history["slot_versions"]] == ["2000", "1500"]
    assert call(tmp_path, "source", "--turn-id", denied["turn_id"])["content"] == "未获准的请求"
    src = call(tmp_path, "source", "--turn-id", a["turn_id"])
    assert src["content"] == raw and src["source_type"] == "human_confirmed" and src["seq"] == 1
    for dimension in ("tenant", "user", "project", "task"):
        args = ("--" + dimension, "other")
        assert call(tmp_path, "source", *args, "--turn-id", a["turn_id"], code=1)["error"] == "not_found"
        assert not call(tmp_path, "history", *args)["audit_logs"]
        assert not call(tmp_path, "recall", *args)["items"]
    past = call(tmp_path, "recall", "--as-of", "2026-01-01T02:00:00Z")
    assert past["mode"] == "as_of" and past["active_slots"] == {"budget_limit": "2000"}
    assert past["items"][0]["source_content"] == raw and past["turns"][0]["source_turn_id"] == a["turn_id"]
    assert all(x not in json.dumps(past) for x in (b["turn_id"], "1500", "2026-01-02", "superseded", "valid_to"))
    assert not call(tmp_path, "recall", "--as-of", "2026-01-01T01:59:59Z")["turns"]
    assert call(tmp_path, "recall", "--as-of", second)["active_slots"] == {"budget_limit": "1500"}
    current = call(tmp_path, "recall", "--query", "上限")
    assert current["active_slots"] == {"budget_limit": "1500"}
    assert all(x not in json.dumps(current) for x in ("2000", a["turn_id"], denied["turn_id"], "9600"))
    assert not call(tmp_path, "recall", "--query", "2000")["turns"]
    call(tmp_path, "recall", "--as-of", "2026-01-01T00:00:00", code=1)
    put("倒序版本", "9400", 2, first, code=1)
    assert call(tmp_path, "history", "--slot", "budget_limit") == history
    next_slot = call(tmp_path, "ingest", "--content", "身份是研究生", "--slot", "identity", "--value", "研究生")
    assert next_slot["task_version"] == 3 and next_slot["slot_version"] == 1
    event = call(tmp_path, "ingest", "--content", "合成备注")
    assert event["task_version"] == 3 and event["slot_version"] is None
    assert call(tmp_path, "recall", "--query", "备注")["turns"][0]["source_turn_id"] == event["turn_id"]
    with closing(sqlite3.connect(tmp_path / ".memweave_skill.sqlite3")) as db:
        for table in ("turns", "audit_logs"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f"DELETE FROM {table}")


def test_task_version_serializes_competing_writers(tmp_path):
    call(tmp_path, "ingest", "--content", "开始")
    with ThreadPoolExecutor(2) as pool:
        writers = [pool.submit(subprocess.run, [*PYTHON, "-c", GUARD, SCRIPT, "ingest", "--slot", name,
                               "--content", name, "--expected-version", "0"], cwd=tmp_path,
                               capture_output=True, timeout=45) for name in ("alpha", "beta")]
        replies = [job.result() for job in writers]
    assert sorted(p.returncode for p in replies) == [0, 2]
    assert all(json.loads(p.stdout)["task_version"] == 1 for p in replies)
    assert len(call(tmp_path, "history")["slot_versions"]) == 1


def test_inline_query_is_not_a_commit(tmp_path):
    put = call(tmp_path, "ingest", "--content", "经费预算 1500 元。", "--slot", "budget", "--value", "1500")
    before = call(tmp_path, "history")
    query = "计划采购 1500.25 元的传感器，可以吗？"
    report = call(tmp_path, "analyze", "--query", query)
    conflict, = report["conflicts"]
    assert conflict["source_turn_ids"] == [put["turn_id"]]
    assert conflict["evidence"][0]["source_content"] == query and conflict["evidence"][0]["source_turn_id"] is None
    assert len(report["missing_prerequisites"]) == 2 and "expense_amount" not in report["active_slots"]
    assert not call(tmp_path, "analyze", "--query", "拟报销金额是 1500 元。")["conflicts"]
    assert not call(tmp_path, "analyze", "--query", "申请人身份是研究生。")["missing_prerequisites"]
    assert before == call(tmp_path, "history")
    report = call(tmp_path, "analyze", "--profile", "project_collab", "--query", "纯离线部署能接公网 API 吗？")
    assert report["conflicts"][0]["slot_keys"] == ["tech_stack", "constraint"]
    assert [q["slot_key"] for q in report["missing_prerequisites"]] == ["project_goal", "deadline"]
    assert before == call(tmp_path, "history")


def test_recommended_labels_and_aliases():
    script = runpy.run_path(str(SCRIPT))

    def parse(profile, text):
        return script["extract"](text, script["PROFILES"][profile], set())

    for name in ("academic", "coding"):
        profile = script["PROFILES"][name]
        for key, description in profile["recommended_slots"].items():
            for label in (description, key, key.replace("_", " ").title(), *profile["slot_aliases"].get(key, [])):
                assert parse(name, f"{label}: A-1") == {key: "A-1"}
    assert parse("academic", "论文主题为检索，实验基线由 Naive-RAG 改为 BM25。数据集：A。") == {
        "paper_topic": "检索", "baseline": "BM25", "dataset": "A"}
    assert parse("academic", "Writing constraint: plain text; Open risk = sampling; deadline: 2026-05-02") == {
        "writing_constraint": "plain text", "open_risk": "sampling", "deadline": "2026-05-02"}
    assert parse("coding", "工程目标是架构迁移，技术栈从 FastAPI 改用 Go Gin，核心约束为接口兼容。") == {
        "project_goal": "架构迁移", "tech_stack": "Go Gin", "constraint": "接口兼容"}
    assert parse("coding", "backend_stack=Go Gin; API spec: v1.2; deadline: Friday.") == {
        "tech_stack": "Go Gin", "api_spec": "v1.2", "deadline": "Friday"}
    assert not parse("coding", "writing_constraint=extra; baseline: BM25; 技术栈是什么？")
    assert not parse("academic", "技术栈是 Go Gin，论文题目是什么？")
    assert not parse("general", "baseline=BM25，预算上限为 10。")


def check_views(work, args, slot, chain, contents):
    first, last = chain
    assert [v["version_num"] for v in chain] == [1, 2]
    assert [v["status"] for v in chain] == ["superseded", "active"]
    assert first["valid_to"] == last["valid_from"] and last["valid_to"] is None
    for i, version in enumerate(chain):
        at = ["--as-of", first["valid_from"]] if i == 0 else []
        view = call(work, *args, "recall", *at)
        rendered = json.dumps(view, ensure_ascii=False)
        assert view["mode"] == ("as_of" if at else "current")
        assert view["active_slots"][slot] == version["value_text"] and chain[1 - i]["value_text"] not in rendered
        if at:
            assert all(v not in rendered for v in (last["source_turn_id"], last["valid_from"], "valid_to",
                                                   "superseded", "task_version"))
        else:
            boundary = call(work, *args, "recall", "--as-of", last["valid_from"])
            assert boundary["active_slots"][slot] == last["value_text"]
            assert first["value_text"] not in json.dumps(boundary, ensure_ascii=False)
        item, = (v for v in view["items"] if v["slot_key"] == slot)
        assert item["version_num"] == i + 1 and item["value_text"] == version["value_text"]
        turn = version["source_turn_id"]
        assert item["source_turn_id"] == turn
        original = call(work, *args, "source", "--turn-id", turn)
        assert original["turn_id"] == turn and original["content"] == contents[i]
        assert item["source_content"] in original["content"]
    assert call(work, *args, "history", "--slot", slot)["slot_versions"] == chain


def test_extended_demo_recall_and_scope(tmp_path, record_property):
    core = call(tmp_path, "init-demo")
    check_scenarios(core)
    cmd = ("init-demo", "--scenario", "all-extended")
    extended = call(tmp_path, *cmd)
    assert call(tmp_path, *cmd) == extended
    assert call(tmp_path, "init-demo", "--scenario", "all") == core
    cases = extended["scenarios"]
    assert cases[:3] == core["scenarios"] and [case["id"] for case in cases] == CASES + EXTRA_CASES
    samples = json.loads((WPS / "sample_campus_data.json").read_bytes())["generalization_scenarios"]
    expected = (
        ("academic", "baseline", ["Naive-RAG", "BM25"], "paper_topic", "dataset", "合成问答集 A"),
        ("coding", "tech_stack", ["FastAPI", "Go Gin"], "project_goal", "constraint", "禁止修改外部兼容接口"),
    )
    for case, sample, (profile, slot, values, stable, added, detail) in zip(cases[3:], samples, expected, strict=True):
        task = "demo-" + case["id"]
        args = ("--task", task)
        assert case["scope"]["task_id"] == task and case["profile_id"] == sample["profile_id"] == profile
        assert case["id"] == sample["id"] and [t["content"] for t in case["turns"]] == sample["turns"]
        one = call(tmp_path, "init-demo", "--scenario", case["id"], "--db", profile + ".db")
        assert one["scenarios"] == [case]
        state = call(tmp_path, *args, "analyze", "--profile", profile, "--query", sample["query"])
        assert not state["query_slots"] and state["version_chains"] == case["version_chains"]
        assert state["active_slots"] == case["active_slots"] and state["active_slots"][added] == detail
        assert state["active_slots"][slot] == values[1] and len(state["active_slots"]) == 6
        assert state["conflicts"] == state["missing_prerequisites"] == []
        assert state["summary"] == dict(conflict_count=0, missing_count=0, evolving_slots=1, semantic_checked=False)
        chain = state["version_chains"][slot]
        assert [v["value_text"] for v in chain] == values
        assert [v["source_turn_id"] for v in chain] == [t["turn_id"] for t in case["turns"][:2]]
        check_views(tmp_path, args, slot, chain, sample["turns"])
        live = call(tmp_path, *args, "recall", "--query", values[0])
        assert not live["turns"] and values[0] not in json.dumps(live)
        kept, = (v for v in live["items"] if v["slot_key"] == stable)
        assert kept["excerpt"] and kept["source_content"] == sample["turns"][0].split("，")[0]
        before = call(tmp_path, *args, "recall", "--as-of", chain[0]["valid_from"])
        assert set(before["active_slots"]) == {stable, slot} and detail not in json.dumps(before, ensure_ascii=False)
        assert call(tmp_path, "source", "--task", "demo-" + CASES[0],
                    "--turn-id", chain[0]["source_turn_id"], code=1)["error"] == "not_found"
    record_property("wps_extended", f"{len(core['scenarios'])}/{len(cases)}")


def test_general_free_slot_history_and_source(tmp_path, record_property):
    args = ("--tenant", "org", "--user", "reviewer", "--project", "office", "--task", "memo")
    slot = "签批节点_custom"
    values = ["初审", "终审"]
    raw = ["  公文转到初审。  ", "公文由初审改为终审。"]
    for i, value in enumerate(values):
        reply = call(tmp_path, *args, "ingest", "--slot", slot, "--content", raw[i], "--value", value,
                     "--timestamp", f"2026-01-0{i + 1}T00:00:00Z", "--expected-version", str(i))
        assert reply["task_version"] == reply["slot_version"] == i + 1
    history = call(tmp_path, *args, "history")
    assert [row["action"] for row in history["audit_logs"]] == ["CREATED", "SUPERSEDED", "CREATED"]
    state = call(tmp_path, *args, "analyze", "--profile", "general", "--query", "需要补交什么？")
    assert state["version_chains"] == {slot: history["slot_versions"]}
    assert state["active_slots"] == {slot: values[1]} and state["profile_id"] == "general"
    assert state["conflicts"] == state["missing_prerequisites"] == []
    assert state["summary"]["evolving_slots"] == 1 and not state["summary"]["semantic_checked"]
    chain = state["version_chains"][slot]
    assert [v["value_text"] for v in chain] == values
    check_views(tmp_path, args, slot, chain, raw)
    assert call(tmp_path, *args, "history") == history
    assert call(tmp_path, *args, "recall")["items"][0]["source_content"] == values[1]
    for pos in range(1, len(args), 2):
        other = [*args]
        other[pos] = "other"
        assert not call(tmp_path, *other, "analyze", "--profile", "general")["active_slots"]
        assert call(tmp_path, *other, "source", "--turn-id", chain[1]["source_turn_id"], code=1)["error"] == "not_found"
    record_property("wps_general", f"{len(chain)}/{state['task_version']}")


def test_zip_repeat_and_run(tmp_path, record_property):
    assert not tmp_path.is_relative_to(ROOT)
    outputs = [tmp_path / name for name in ("one.zip", "two.zip")]
    hashes = []
    for i, output in enumerate(outputs):
        p = subprocess.run([*PYTHON, ROOT / "scripts/build_wps_comate_skill.py", "--output", output,
                            *(["--verify"] if i else []), "--json"], cwd=tmp_path, capture_output=True, timeout=90)
        assert p.returncode == 0 and not p.stderr, (p.stdout, p.stderr)
        report = json.loads(p.stdout)
        assert report["ok"] and report["verified"] and report["members"] == NAMES
        assert report["checks"] == {"all": 3, "extended": 5, "general": 2}
        hashes.append(hashlib.sha256(output.read_bytes()).hexdigest())
        assert report["bytes"] == output.stat().st_size < 1_000_000 and report["sha256"] == hashes[-1]
    assert hashes[0] == hashes[1] and outputs[0].read_bytes() == outputs[1].read_bytes()
    record_property("wps_zip", hashes[0])
    work = tmp_path / "judge"
    work.mkdir()
    with zipfile.ZipFile(outputs[0]) as z:
        assert z.namelist() == NAMES and not z.testzip()
        assert sum(e.file_size for e in z.infolist()) < 1_000_000
        for e in z.infolist():
            assert e.date_time == (2026, 1, 1, 0, 0, 0) and e.compress_type == zipfile.ZIP_DEFLATED
            assert e.external_attr >> 16 == stat.S_IFREG | 0o644
            assert (work / e.filename).resolve().is_relative_to(work) and "\\" not in e.filename
            source = "sample_campus_data.json" if e.filename.endswith(".json") else e.filename
            assert z.read(e) == (WPS / source).read_bytes()
            z.extract(e, work)
    core = call(work, "init-demo", "--scenario", "all", "--db", "judge.db", script=work / NAMES[-1])
    check_scenarios(core)
    extended = call(work, "init-demo", "--scenario", "all-extended", "--db", "judge.db", script=work / NAMES[-1])
    assert extended["scenarios"][:3] == core["scenarios"]
    assert [c["id"] for c in extended["scenarios"]] == CASES + EXTRA_CASES


@pytest.mark.parametrize("name", ["../escape", "/absolute", "scripts\\fake", "unexpected"])
def test_zip_rejects_unlisted_inputs(name):
    sink = BytesIO()
    with zipfile.ZipFile(sink, "w") as bad:
        bad.writestr(name, b"bad")
    with pytest.raises(ValueError):
        builder.verify(sink.getvalue(), builder.inputs())


def test_builder_does_not_overwrite_link_or_package_private_text(tmp_path, monkeypatch):
    original = tmp_path / "existing"
    original.write_bytes(b"unchanged")
    os.link(original, tmp_path / "linked.zip")
    with pytest.raises(ValueError):
        builder.build(tmp_path / "linked.zip", verify_build=False)
    assert original.read_bytes() == b"unchanged"
    sample = tmp_path / "package"
    sample.mkdir()
    monkeypatch.setattr(builder, "ASSETS", sample)
    for data in ("sk-" + "x" * 30, "private" + ".internal", "C:" + "/Users/" + "operator", "/home/" + "operator"):
        (sample / "SKILL.md").write_text(data, encoding="utf8")
        with pytest.raises(ValueError):
            builder.inputs()


def test_caddy_and_tenant_registry():
    path = DEPLOY / "tokens.comate.example.json"
    entries = json.loads(path.read_bytes())
    registry = Settings(api_tokens_file=path).token_registry
    assert registry.enabled and len(entries) == 3 and {row["role"] for row in entries} == {"read", "write", "admin"}
    for row in entries:
        assert row["tenants"] == ["upc-campus"] and row["token"].startswith("REPLACE_WITH_")
        assert registry.authenticate(row["token"]) is None
    caddy = (DEPLOY / "Caddyfile.example").read_text("utf8")
    assert caddy.startswith("{$MEMWEAVE_DOMAIN} {") and caddy.count("{$") == 1
    assert "@allowed path /mcp /api/v1/* /readyz /healthz" in caddy
    assert "respond /metrics 403" in caddy and "respond 404" in caddy
    assert caddy.count("reverse_proxy") == 1 and "reverse_proxy @allowed memweave:8000" in caddy
    assert "X-Content-Type-Options nosniff" in caddy and "Referrer-Policy no-referrer" in caddy
    guide = (DEPLOY / "COMATE_STUDIO_GUIDE.md").read_text("utf8")
    assert all(x in guide for x in ("指定范围—选择组委会", "1080P", "300 MB", "comate.wps.cn/studio"))


def render_compose(tmp_path, *names):
    (tmp_path / "empty.conf").write_bytes(b"")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "HOME", "USERPROFILE", "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA",
        "PROGRAMFILES", "PROGRAMDATA", "COMSPEC", "SYSTEMDRIVE", "PATHEXT"}}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    files = [flag for filename in names for flag in ("-f", filename)]
    return subprocess.run(["docker", "compose", "--env-file", "empty.conf", *files, "config", "--format", "json"],
                          cwd=tmp_path, env=env, capture_output=True, check=True, timeout=45)


def test_separate_compose_configuration(tmp_path, record_property):
    name = "docker-compose.comate.yml"
    for item in (name, "tokens.comate.example.json", "Caddyfile.example"):
        shutil.copyfile(DEPLOY / item, tmp_path / item)
    raw = yaml.safe_load((tmp_path / name).read_bytes())["services"]
    assert set(raw) == {"memweave", "caddy"} and "ports" not in raw["memweave"]
    assert raw["memweave"]["read_only"] and raw["memweave"]["cap_drop"] == ["ALL"]
    if not shutil.which("docker"):
        return
    proc = render_compose(tmp_path, name)
    services = json.loads(proc.stdout)["services"]
    assert set(services) == {"memweave", "caddy"}
    app, proxy = services["memweave"], services["caddy"]
    assert app["image"] == "ghcr.io/zelos02/memweave:latest" and proxy["image"] == "caddy:2.8-alpine"
    assert app["read_only"] and app["cap_drop"] == ["ALL"] and app["tmpfs"] == ["/tmp"]
    assert app["security_opt"] == ["no-new-privileges:true"] and "/readyz" in str(app["healthcheck"]["test"])
    assert not app.get("ports") and list(map(str, app["expose"])) == ["8000"]
    values = app["environment"]
    assert values["MEMWEAVE_MODE"] == "local" and values["MEMWEAVE_PROFILE"] == "campus_service"
    assert values["MEMWEAVE_ALLOWED_TENANTS"] == "upc-campus" and values["MEMWEAVE_METRICS_PUBLIC"] == "false"
    bind, = (v for v in app["volumes"] if v["type"] == "bind")
    assert bind["source"].endswith("tokens.comate.example.json") and bind["read_only"]
    assert bind["target"] == values["MEMWEAVE_API_TOKENS_FILE"] == "/run/secrets/memweave_tokens.json"
    assert any(v["type"] == "volume" and v["target"] == "/data" for v in app["volumes"])
    assert proxy["depends_on"]["memweave"]["condition"] == "service_healthy"
    assert {(int(p["published"]), p["target"]) for p in proxy["ports"]} == {(80, 80), (443, 443)}
    assert any(v["target"] == "/etc/caddy/Caddyfile" and v["read_only"] for v in proxy["volumes"])
    assert any(v["type"] == "volume" and v["target"] == "/data" for v in proxy["volumes"])
    record_property("wps_compose", proc.returncode)


def test_hybrid_dockerfile_matches_local_embed(record_property):
    spec = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))
    dependencies = spec["project"]["optional-dependencies"]["local-embed"]
    assert len(set(dependencies)) == len(dependencies) == 4
    dockerfile = (DEPLOY / "Dockerfile.comate-hybrid").read_text("utf8")
    assert not builder.PRIVATE.search(dockerfile)
    assert all(word not in dockerfile.lower() for word in ("curl", "wget", "copy ", "add ", "password", "secret"))
    lines = [line for line in dockerfile.replace("\\\n", " ").splitlines() if line.strip()]
    base = "ghcr.io/zelos02/memweave:latest"
    assert lines[:3] == ["ARG BASE_IMAGE=" + base, "FROM ${BASE_IMAGE}", "USER root"]
    assert len(lines) == 5 and lines[-1] == "USER memweave"
    install, mkdir = lines[3].split("&&")
    assert shlex.split(install) == ["RUN", "/opt/venv/bin/pip", "install", "--no-cache-dir", *dependencies]
    assert all('"' + package + '"' in install for package in dependencies)
    assert shlex.split(mkdir) == ["install", "-d", "-m", "0755", "-o", "memweave", "-g", "memweave", "/models"]
    base_file = (ROOT / "Dockerfile").read_text("utf8")
    assert all(x in base_file for x in ("--uid 10001", "USER memweave", "/readyz", 'ENTRYPOINT ["memweave"]'))
    record_property("wps_dockerfile", f"{len(shlex.split(install)[4:])}/{len(dependencies)}")


def test_hybrid_compose_merged_configuration(tmp_path, record_property):
    base, overlay = "docker-compose.comate.yml", "docker-compose.comate.hybrid.yml"
    for name in (base, overlay, "Dockerfile.comate-hybrid", "tokens.comate.example.json", "Caddyfile.example"):
        shutil.copyfile(DEPLOY / name, tmp_path / name)
    raw = yaml.safe_load((tmp_path / overlay).read_bytes())
    assert set(raw) == {"services"} and set(raw["services"]) == {"memweave"}
    override = raw["services"]["memweave"]
    assert set(override) == {"image", "build", "environment", "volumes"}
    assert override["image"] == "${MEMWEAVE_HYBRID_IMAGE:-memweave-comate-hybrid:local}"
    assert override["build"] == {"context": ".", "dockerfile": "Dockerfile.comate-hybrid",
                                 "args": {"BASE_IMAGE": "${MEMWEAVE_IMAGE:-ghcr.io/zelos02/memweave:latest}"}}
    assert override["environment"] == {"MEMWEAVE_LOCAL_PRESET": "local-hybrid",
                                       "MEMWEAVE_LOCAL_EMBED_CACHE_DIR": "/models",
                                       "MEMWEAVE_LOCAL_EMBED_THREADS": "${MEMWEAVE_LOCAL_EMBED_THREADS:-2}"}
    assert override["volumes"] == [{"type": "bind", "source": "${MEMWEAVE_MODELS_HOST_DIR:-./models}",
                                     "target": "/models", "read_only": True, "bind": {"create_host_path": False}}]
    proc = render_compose(tmp_path, base, overlay)
    services = json.loads(proc.stdout)["services"]
    assert set(services) == {"memweave", "caddy"}
    app, proxy = services["memweave"], services["caddy"]
    assert app["image"] == "memweave-comate-hybrid:local"
    assert app["build"]["dockerfile"] == "Dockerfile.comate-hybrid"
    assert app["build"]["args"]["BASE_IMAGE"] == "ghcr.io/zelos02/memweave:latest"
    assert app["read_only"] and app["cap_drop"] == ["ALL"] and app["tmpfs"] == ["/tmp"]
    assert app["security_opt"] == ["no-new-privileges:true"] and "/readyz" in str(app["healthcheck"]["test"])
    assert not app.get("ports") and list(map(str, app["expose"])) == ["8000"]
    assert proxy["depends_on"]["memweave"]["condition"] == "service_healthy"
    assert {(int(p["published"]), p["target"]) for p in proxy["ports"]} == {(80, 80), (443, 443)}
    volumes = {v["target"]: v for v in app["volumes"]}
    assert len(app["volumes"]) == len(volumes) == 3 and volumes["/data"]["type"] == "volume"
    model = volumes["/models"]
    assert model["type"] == "bind" and model["read_only"] is True and model["source"].endswith("models")
    assert (model.get("bind") or {}).get("create_host_path", False) is False
    assert not (tmp_path / "models").exists()
    values = app["environment"]
    assert values["MEMWEAVE_LOCAL_PRESET"] == "local-hybrid"
    assert values["MEMWEAVE_LOCAL_EMBED_CACHE_DIR"] == "/models" and values["MEMWEAVE_LOCAL_EMBED_THREADS"] == "2"
    assert values["MEMWEAVE_MODE"] == "local" and values["MEMWEAVE_PROFILE"] == "campus_service"
    assert values["MEMWEAVE_ALLOWED_TENANTS"] == "upc-campus" and values["MEMWEAVE_METRICS_PUBLIC"] == "false"
    registry = volumes[values["MEMWEAVE_API_TOKENS_FILE"]]
    assert registry["read_only"] and registry["source"].endswith("tokens.comate.example.json")
    # Use only the copied example for the application-level configuration check.
    settings = Settings.from_mapping({**values, "MEMWEAVE_API_TOKENS_FILE": str(tmp_path / "tokens.comate.example.json")})
    assert settings.local_embed and settings.local_embed_offline and settings.local_embed_threads == 2
    assert settings.local_embed_cache_dir == Path("/models") and settings.vector_backend == "sqlite_vec"
    record_property("wps_hybrid", proc.returncode)
