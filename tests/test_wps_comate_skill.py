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
import shutil
import sqlite3
import stat
import subprocess
import sys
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


def test_no_network_or_dependency_and_profile_parity():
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
    assert modules <= sys.stdlib_module_names
    assert modules.isdisjoint({"urllib", "http", "socket", "ssl", "subprocess", "httpx", "requests"})
    assert modules <= {"argparse", "contextlib", "datetime", "decimal", "hashlib", "json", "os", "pathlib",
                       "re", "sqlite3", "stat", "sys"}
    script = runpy.run_path(str(SCRIPT))
    assert script["MAX_MISSING_PREREQUISITES"] == 2
    assert set(script["PROFILES"]) == {"campus_service", "project_collab"}
    for name, rules in script["PROFILES"].items():
        profile = json.loads((ROOT / "src/memweave/profiles" / (name + ".json")).read_bytes())
        assert set(rules) == {"slot_aliases", "numeric_slots", "required_slots", "slot_conflicts"}
        assert all(rules[k] == profile[k] for k in rules)


def test_dual_mode_handoff():
    _, header, instructions = (WPS / "SKILL.md").read_text("utf8").split("---", 2)
    config = yaml.safe_load(header)
    assert config["name"] == "memweave-campus-context" and config["description"]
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
    assert all(name in card for name in CASES)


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
    check_scenarios(call(work, "init-demo", "--scenario", "all", "--db", "judge.db", script=work / NAMES[-1]))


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


def test_separate_compose_configuration(tmp_path, record_property):
    name = "docker-compose.comate.yml"
    for item in (name, "tokens.comate.example.json", "Caddyfile.example"):
        shutil.copyfile(DEPLOY / item, tmp_path / item)
    raw = yaml.safe_load((tmp_path / name).read_bytes())["services"]
    assert set(raw) == {"memweave", "caddy"} and "ports" not in raw["memweave"]
    assert raw["memweave"]["read_only"] and raw["memweave"]["cap_drop"] == ["ALL"]
    if not shutil.which("docker"):
        return
    (tmp_path / "empty.conf").write_bytes(b"")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "HOME", "USERPROFILE", "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA",
        "PROGRAMFILES", "PROGRAMDATA", "COMSPEC", "SYSTEMDRIVE", "PATHEXT"}}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    proc = subprocess.run(["docker", "compose", "--env-file", "empty.conf", "-f", name, "config", "--format", "json"],
                          cwd=tmp_path, env=env, capture_output=True, check=True, timeout=45)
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
