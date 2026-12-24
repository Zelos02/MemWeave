"""Build the standalone WPS Comate upload, independently of the Python distribution."""
import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).absolute().parents[1]
ASSETS = ROOT / "integrations/wps-comate"
DEFAULT = ROOT / "dist/memweave-wps-comate-skill.zip"
MEMBERS = {
    "SKILL.md": "SKILL.md",
    "references/expert_persona_and_sop.md": "references/expert_persona_and_sop.md",
    "references/sample_campus_data.json": "sample_campus_data.json",
    "scripts/memweave_skill.py": "scripts/memweave_skill.py",
}
FIXED = (2026, 1, 1, 0, 0, 0)
LIMIT = 1_000_000
PRIVATE = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[a-z0-9_-]{12,}|AKIA[A-Z0-9]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bBearer\s+[a-z0-9._~+/=-]{16,}"
    r"|(?:api[_-]?key|password|access[_-]?token|secret)['\x22]?\s*[:=]\s*['\x22]?[a-z0-9._/-]{10,}"
    r"|\b[a-z]:[\\/]|/(?:Users|home|root|mnt|Volumes)/|\\\\[a-z0-9.-]+\\"
    r"|\b[a-z0-9.-]+\.(?:internal|private|corp|lan|local|intranet|localdomain)\b"
    r"|\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+"
    r"|https?://[^\s/]+)"
)


def require(condition):
    if not condition:
        raise ValueError("invalid package or unsafe path")


def plain(info):
    return not (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def regular(path, *, output=False):
    drive, tail = os.path.splitdrive(str(path))
    require(not str(path).startswith(("//", "\\")) and drive.lower() != "f:" and ":" not in tail)
    require(not drive or path.is_absolute())
    path = path.absolute()
    require(not re.search(r"[\x00-\x1f\x7f]", str(path)) and ".." not in path.parts)
    require(not any(p.lower().startswith(".env") or p.endswith((" ", ".")) for p in path.parts))
    for folder in reversed(path.parents):
        if output and not os.path.lexists(folder):
            folder.mkdir()
        info = folder.lstat()
        require(plain(info) and stat.S_ISDIR(info.st_mode))
    if not output or os.path.lexists(path):
        info = path.lstat()
        require(plain(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        if not output:
            require(info.st_size < LIMIT)
    return path


def inputs():
    payload = {}
    for name, source in sorted(MEMBERS.items()):
        path = regular(ASSETS / source)
        data = path.read_bytes()
        require(data and not PRIVATE.search(data.decode("utf-8")))
        payload[name] = data
    require(sum(map(len, payload.values())) < LIMIT)
    return payload


def package(payload):
    sink = BytesIO()
    with zipfile.ZipFile(sink, "w") as archive:
        for name, blob in sorted(payload.items()):
            info = zipfile.ZipInfo(name, FIXED)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, blob, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    require(sink.tell() < LIMIT)
    return sink.getvalue()


def check_cases(result):
    require(result["ok"] and result["engine_mode"] == "embedded_fallback")
    campus, project, missing = result["scenarios"]
    require([c["id"] for c in (campus, project, missing)] == [
        "campus_reimbursement_conflict", "project_collab_implicit_conflict", "campus_missing_prerequisite"])
    for case, values, key, cost, pairs in (
        (campus, ["2000", "1500"], "expense_amount", "2200", [("submission_channel", "special_constraint")]),
        (project, ["3000", "2000"], "planned_cost", "2600",
         [("meeting_mode", "member_availability"), ("tech_stack", "constraint")]),
    ):
        chain = case["version_chains"]["budget_limit"]
        require([v["value_text"] for v in chain] == values)
        require([v["status"] for v in chain] == ["superseded", "active"])
        require(case["active_slots"]["budget_limit"] == values[-1] and case["active_slots"][key] == cost)
        require([tuple(c["slot_keys"]) for c in case["conflicts"]] == [(key, "budget_limit"), *pairs])
        require(all(c["evidence"] and c["source_turn_ids"] for c in case["conflicts"]))
    require(not missing["conflicts"] and [q["slot_key"] for q in missing["missing_prerequisites"]]
            == ["applicant_identity", "campus"])


def check_evolution(run, task, analysis, slot, values, contents):
    chain = analysis["version_chains"][slot]
    require(not analysis["conflicts"] and not analysis["missing_prerequisites"])
    require(analysis["active_slots"][slot] == values[-1])
    require([v["value_text"] for v in chain] == values)
    require([v["status"] for v in chain] == ["superseded", "active"])
    require([v["version_num"] for v in chain] == [1, 2] and chain[0]["valid_to"] == chain[1]["valid_from"])
    for i, version in enumerate(chain):
        at = ["--as-of", version["valid_from"]] if i == 0 else []
        view = run("recall", "--task", task, *at)
        require(view["mode"] == ("as_of" if at else "current") and view["active_slots"][slot] == values[i])
        rendered = json.dumps(view, ensure_ascii=False)
        require(values[1 - i] not in rendered)
        if at:
            require(chain[1]["source_turn_id"] not in rendered and "valid_to" not in rendered)
        turn_id = version["source_turn_id"]
        require(any(v["slot_key"] == slot and v["source_turn_id"] == turn_id and v["value_text"] == values[i]
                    for v in view["items"]))
        source = run("source", "--task", task, "--turn-id", turn_id)
        require(source["turn_id"] == turn_id and source["content"] == contents[i])


def check_extracted(work, env):
    def run(*args):
        proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "scripts/memweave_skill.py",
                               *args, "--db", "demo.db"],
                              cwd=work, env=env, capture_output=True, check=True, timeout=60)
        result = json.loads(proc.stdout)
        require(result["ok"] and result["engine_mode"] == "embedded_fallback")
        return result

    core = run("init-demo", "--scenario", "all")
    check_cases(core)
    extended = run("init-demo", "--scenario", "all-extended")["scenarios"]
    require(extended[:3] == core["scenarios"] and len(extended) == 5)
    samples = json.loads((work / "references/sample_campus_data.json").read_bytes())["generalization_scenarios"]
    expected = (("academic_paper_evolution", "academic", "baseline", ["Naive-RAG", "BM25"]),
                ("coding_decision_evolution", "coding", "tech_stack", ["FastAPI", "Go Gin"]))
    for case, sample, (name, profile, slot, values) in zip(extended[3:], samples, expected, strict=True):
        task = "demo-" + name
        require(case["id"] == sample["id"] == name and case["scope"]["task_id"] == task)
        require(case["profile_id"] == profile and [t["content"] for t in case["turns"]] == sample["turns"])
        check_evolution(run, task, case, slot, values, sample["turns"])

    task, slot = "memo", "approval_stage"
    values = ["初审", "复核"]
    contents = ["  公文进入初审。", "公文转到复核。"]
    for i, value in enumerate(values):
        change = run("ingest", "--task", task, "--content", contents[i], "--slot", slot, "--value", value,
                     "--expected-version", str(i), "--timestamp", f"2026-01-0{i + 1}T00:00:00Z")
        require(change["task_version"] == change["slot_version"] == i + 1)
    state = run("analyze", "--task", task, "--profile", "general")
    require(state["profile_id"] == "general" and state["active_slots"] == {slot: values[1]})
    check_evolution(run, task, state, slot, values, contents)
    return {"all": len(core["scenarios"]), "extended": len(extended), "general": state["task_version"]}


def verify(blob, payload):
    require(len(blob) < LIMIT)
    with zipfile.ZipFile(BytesIO(blob)) as archive:
        require(archive.namelist() == sorted(MEMBERS) == sorted(payload))
        require(sum(e.file_size for e in archive.infolist()) < LIMIT)
        for entry in archive.infolist():
            require(entry.orig_filename == entry.filename and entry.date_time == FIXED
                    and entry.compress_type == zipfile.ZIP_DEFLATED
                    and entry.external_attr >> 16 == (stat.S_IFREG | 0o644))
            require(archive.read(entry) == payload[entry.filename])
        require(archive.testzip() is None)
        temp = Path(tempfile.gettempdir()).resolve(strict=True)
        require(not temp.is_relative_to(ROOT))
        work = Path(tempfile.mkdtemp(prefix="comate-check-", dir=temp))
        initial = work.lstat()
        require(plain(initial) and work.resolve() == work and work.parent == temp)
        try:
            for name in sorted(MEMBERS):
                target = work / name
                require(target.resolve().is_relative_to(work))
                target.parent.mkdir(exist_ok=True)
                with target.open("xb") as out:
                    out.write(archive.read(name))
                require(regular(target).read_bytes() == payload[name])
            env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
            env.update(HOME=str(work), USERPROFILE=str(work), TEMP=str(work), TMP=str(work), PATH="")
            return check_extracted(work, env)
        finally:
            require(work.parent == temp and work.resolve(strict=True) == work and plain(work.lstat())
                    and os.path.samestat(work.lstat(), initial))
            # All extracted files were created here as writable files. Refuse links before cleanup.
            for path in work.rglob("*"):
                info = path.lstat()
                require(plain(info) and (stat.S_ISDIR(info.st_mode)
                                        or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)))
            def readonly(fn, path, exc):
                if fn not in (os.unlink, os.remove) or not isinstance(exc, PermissionError):
                    raise exc
                item = Path(path)
                require(item.is_relative_to(work) and item.resolve(strict=True) == item)
                require(os.path.samestat(work.lstat(), initial))
                regular(item, output=True)
                info = item.lstat()
                if not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
                    raise exc
                os.chmod(item, info.st_mode | stat.S_IWRITE)
                fn(item)

            if sys.version_info >= (3, 12):
                shutil.rmtree(work, onexc=readonly)
            else:
                shutil.rmtree(work, onerror=lambda fn, path, error: readonly(fn, path, error[1]))


def build(output, *, verify_build=True):
    require(output.suffix.lower() == ".zip")
    payload = inputs()
    blob = package(payload)
    checks = verify(blob, payload) if verify_build else None
    destination = regular(output, output=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as f:
        scratch = Path(f.name)
        f.write(blob)
    try:
        require(regular(scratch).read_bytes() == blob)
        regular(destination, output=True)
        os.replace(scratch, destination)
    finally:
        scratch.unlink(missing_ok=True)
    return dict(ok=True, verified=verify_build, checks=checks, members=sorted(payload),
                bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    parser.add_argument("--verify", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = build(args.output, verify_build=args.verify)
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile, KeyError, RuntimeError, TypeError):
        report = dict(ok=False, error="build_or_verification_failed")
    if args.json or not report["ok"]:
        print(json.dumps(report))
    else:
        print(args.output.name, report["bytes"], "bytes", report["sha256"])
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
