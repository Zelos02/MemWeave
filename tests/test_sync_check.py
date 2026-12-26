"""Decision checks use only synthetic ledgers and local, disposable Git objects."""
import hashlib
import io
import json
import os
import subprocess
import sys
import zlib

import pytest

from memweave import __version__, cli_sync
from memweave.sync_files import VIEW, markdown
from memweave.sync_ledger import LIMIT, entry
from sync_cases import linked, lock


@pytest.fixture(autouse=True)
def fixture_names(tmp_path, record_property):
    yield
    maximum = max(len(p.name.encode("utf8")) for p in (tmp_path, *tmp_path.rglob("*")))
    assert 0 < maximum <= 220
    record_property("sync_names", maximum)


def anchored(slot="engine", path="app.py", **anchor):
    return entry(slot, "Choose Jade.", dict(paths=[path] if path else [], **anchor),
                 recorded_at="2026-01-01T00:00:00Z")


def repository(root):
    """Create a branchable fixture without remote refs, signing, hooks or global Git config."""
    root.mkdir(exist_ok=True)
    meta = root / ".git"
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TMP", "TEMP"}}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=" + os.devnull, *args],
                       env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=20)

    git("init", "-q", "--template=", "--initial-branch=main", "--object-format=sha1")

    def obj(kind, data):
        raw = f"{kind} {len(data)}\0".encode() + data
        oid = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        path = meta / "objects" / oid[:2] / oid[2:]
        path.parent.mkdir(exist_ok=True)
        if not path.exists():
            path.write_bytes(zlib.compress(raw))
        return oid

    def commit(files, parent=None, *, checkout=True):
        tree = obj("tree", b"".join(b"100644 " + name.encode() + b"\0" + bytes.fromhex(obj("blob", body))
                                    for name, body in sorted(files.items())))
        identity = "Fixture <fixture@example.invalid> 1600000000 +0000"
        link = f"parent {parent}\n" if parent else ""
        oid = obj("commit", f"tree {tree}\n{link}author {identity}\ncommitter {identity}\n\nsnapshot\n".encode())
        if checkout:
            (meta / "HEAD").write_bytes((oid + "\n").encode())
            git("read-tree", "--reset", "-u", tree)
        return oid

    base = commit({"app.py": b"original\n"})
    (meta / "refs/heads/main").write_bytes((base + "\n").encode())
    return base, commit, git


def invoke(capsys, root, *flags, code=0):
    actual = cli_sync.main(["check", "--project", str(root), *flags])
    output = capsys.readouterr()
    assert not output.err and actual == code, (actual, output)
    assert str(root) not in output.out and root.as_posix() not in output.out
    return output.out


def report(capsys, root, *flags, code=0):
    raw = invoke(capsys, root, *flags, "--json", code=code)
    obj = json.loads(raw)
    assert raw == json.dumps(obj, sort_keys=True, ensure_ascii=True) + "\n"
    assert (obj["status"] == "error") == (code == 2)
    return obj


def inventory(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


def test_missing_and_custom_ledger(tmp_path, capsys):
    assert report(capsys, tmp_path, code=2)["error"] == "missing_ledger"
    allowed = report(capsys, tmp_path, "--allow-missing")
    assert allowed["status"] == "missing_allowed" and not allowed["lock_exists"]
    assert not list(tmp_path.iterdir())
    path = lock(tmp_path, entry("choice", "Choose Jade."), entry("former", None))
    path.rename(tmp_path / "custom.json")
    ok = report(capsys, tmp_path, "--file=custom.json", "--format=json")
    assert ok["lock_exists"] and ok["status"] == "ok" and not ok["findings"]
    assert ok["counts"] == dict(total_entries=2, active=1, anchored=0, unanchored=1, retracted=1, ok=0,
                                stale=0, unknown=0, changed_files=0)


@pytest.mark.parametrize("damage", ["syntax", "duplicate", "order", "digest", "oversize", "key", "host", "path"])
def test_corrupt_or_sensitive_never_echoes(tmp_path, capsys, damage):
    path = lock(tmp_path, anchored(), entry("other", None))
    doc = json.loads(path.read_bytes())
    item = doc["decisions"][0]
    marker = "sk-" + "SyntheticBlockedExample"
    if damage == "syntax":
        path.write_bytes(b"{")
    elif damage == "duplicate":
        path.write_bytes(b'{"schema_version":1,' + path.read_bytes()[1:])
    elif damage == "oversize":
        path.write_bytes(b" " * (LIMIT + 1))
    else:
        if damage == "order":
            doc["decisions"].reverse()
        elif damage == "digest":
            item["decision_digest"] = "f" * 64
        else:
            item["content"] = {"key": marker, "host": "db." + "internal", "path": str(tmp_path)}[damage]
        path.write_text(json.dumps(doc), encoding="utf8")
    for fmt in ("json", "text", "markdown", "sarif"):
        raw = invoke(capsys, tmp_path, "--format", fmt, "--allow-missing", "--fail-on=none", code=2)
        assert marker not in raw and "db.internal" not in raw and tmp_path.name not in raw
        if fmt == "json":
            err = json.loads(raw)["error"]
            if damage in ("key", "host", "path"):
                assert err == "private_content"
            elif damage == "digest":
                assert err == "digest_mismatch"
        if fmt == "sarif":
            assert json.loads(raw)["runs"][0]["results"][0]["ruleId"] == "memweave/invalid-ledger"


def test_linked_and_hardlinked_inputs(tmp_path, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    target = lock(tmp_path, anchored())
    with linked(target.parent, root / ".memweave"):
        assert report(capsys, root, "--allow-missing", code=2)["error"] == "unsafe_path"
    second = root / "linked.json"
    os.link(target, second)
    try:
        assert report(capsys, root, "--file=linked.json", code=2)["error"] == "unsafe_path"
    finally:
        second.unlink()
    if os.name != "nt":
        second.symlink_to(target)
        try:
            assert report(capsys, root, "--file=linked.json", code=2)["error"] == "unsafe_path"
        finally:
            second.unlink()


def test_markdown_bytes(tmp_path, capsys, record_property):
    item = entry("coding", "Choose Jade.")
    lock(tmp_path, item)
    view = tmp_path / VIEW
    flag = "--check-markdown"
    assert report(capsys, tmp_path, flag, code=1)["status"] == "drift"
    assert not view.exists()
    view.write_bytes(markdown({"coding": item}))
    clean = report(capsys, tmp_path, flag)
    assert clean["markdown_checked"] and not clean["markdown_drift"]
    view.write_bytes(view.read_bytes() + b" ")
    before = inventory(tmp_path)
    assert report(capsys, tmp_path, flag, code=1)["markdown_drift"]
    assert report(capsys, tmp_path, flag, "--fail-on=none")["status"] == "drift"
    assert report(capsys, tmp_path, flag, "--fail-on=unknown", code=1)["status"] == "drift"
    assert not report(capsys, tmp_path)["markdown_checked"]
    assert before == inventory(tmp_path)
    record_property("sync_markdown", "0,1")


def test_sources_and_branch_divergence(tmp_path, capsys, record_property):
    base, commit, _ = repository(tmp_path)
    upstream = commit({"app.py": b"upstream\n"}, base, checkout=False)
    (tmp_path / ".git/refs/heads/main").write_bytes((upstream + "\n").encode())
    sibling = commit({"app.py": b"original\n", "other.py": b"new\n"}, base)
    feature = commit({"app.py": b"feature\n"}, base, checkout=False)
    deleted = commit({"other.py": b"new\n"}, base, checkout=False)
    lock(tmp_path, anchored(), entry("free", "Use Jade."), entry("old", None))
    before = inventory(tmp_path)
    clean = report(capsys, tmp_path)
    assert clean["mode"] == "workspace" and clean["counts"]["ok"] == 1
    pr = report(capsys, tmp_path, "--base", "main")
    assert pr["mode"] == "pr_diff" and pr["counts"]["changed_files"] == 1
    assert pr["findings"][0]["verification"] == "OK"
    assert pr == report(capsys, tmp_path, "--base", upstream, "--head", sibling)
    stale = report(capsys, tmp_path, "--base", base, "--head", feature, code=1)
    assert stale["counts"] == dict(total_entries=3, active=2, retracted=1, unanchored=1, anchored=1, ok=0,
                                   stale=1, unknown=0, changed_files=1)
    finding, = stale["findings"]
    assert finding["verification"] == "NEEDS_REVERIFY" and finding["reasons"] == ["path_changed:app.py"]
    missing = report(capsys, tmp_path, "--base", base, "--head", deleted, code=1)
    assert "file_missing:app.py" in missing["findings"][0]["reasons"] and (tmp_path / "app.py").exists()
    explicit = report(capsys, tmp_path, "--changed-file=app.py", code=1)
    assert explicit["mode"] == "changed_files" and explicit["findings"] == stale["findings"]
    assert inventory(tmp_path) == before
    record_property("sync_sources", "workspace,pr_diff,changed_files")


def test_unknown_ref_and_disconnected_histories(tmp_path, capsys):
    base, commit, _ = repository(tmp_path)
    orphan = commit({"app.py": b"different\n"}, checkout=False)
    lock(tmp_path, anchored())
    for left, right in ((base, orphan), ("missing", base), (base, "missing")):
        failed = report(capsys, tmp_path, "--base", left, "--head", right, "--fail-on=none", code=2)
        assert failed["error"] == "git_unavailable"


def test_worktree_index_and_deletion(tmp_path, capsys):
    _, _, git = repository(tmp_path)
    lock(tmp_path, anchored())
    source = tmp_path / "app.py"
    source.write_bytes(b"working copy changed\n")
    assert report(capsys, tmp_path, code=1)["findings"][0]["reasons"] == ["path_changed:app.py"]
    git("add", "--", "app.py")
    source.write_bytes(b"original\n")
    assert report(capsys, tmp_path, code=1)["counts"]["stale"] == 1
    source.unlink()
    assert "file_missing:app.py" in report(capsys, tmp_path, code=1)["findings"][0]["reasons"]


def test_history_keeps_separate_baselines_and_handles_shallow(tmp_path, capsys):
    old, commit, _ = repository(tmp_path)
    current = commit({"app.py": b"new revision\n"}, old)
    lock(tmp_path, anchored("pinned", commit_sha=old), anchored("same", commit_sha=current),
         anchored("plain"), anchored("revision", None, commit_sha=old))
    records = report(capsys, tmp_path, code=1)["findings"]
    assert {r["slot_key"]: r["reasons"] for r in records} == {
        "pinned": ["path_changed:app.py"], "same": [], "plain": [], "revision": ["commit_moved"]}
    assert sum(r["verification"] == "OK" for r in records) == 2
    lock(tmp_path, anchored(commit_sha=old))
    (tmp_path / ".git/shallow").write_bytes((current + "\n").encode())
    (tmp_path / ".git/objects" / old[:2] / old[2:]).unlink()
    shallow = report(capsys, tmp_path, "--fail-on", "stale")
    assert shallow["status"] == "unknown" and shallow["findings"][0]["reasons"] == []
    assert report(capsys, tmp_path, "--fail-on", "unknown", code=1)["counts"]["unknown"] == 1
    assert report(capsys, tmp_path, "--base", old, code=2)["error"] == "git_unavailable"
    (tmp_path / "app.py").write_bytes(b"still dirty\n")
    assert report(capsys, tmp_path, code=1)["findings"][0]["reasons"] == ["path_changed:app.py"]


def test_policy_matrix_without_git(tmp_path, capsys, record_property):
    lock(tmp_path, anchored())
    source = tmp_path / "app.py"
    source.write_bytes(b"text\n")
    for policy in ("none", "stale", "unknown"):
        flags = ("--fail-on", policy)
        unknown = report(capsys, tmp_path, *flags, code=int(policy == "unknown"))
        assert unknown["status"] == "unknown" and unknown["counts"]["unknown"] == 1
        assert report(capsys, tmp_path, *flags, "--changed-file=other")["status"] == "ok"
        changed = report(capsys, tmp_path, *flags, "--changed-file=app.py", code=int(policy != "none"))
        assert changed["status"] == "stale"
        assert report(capsys, tmp_path, *flags, "--base=main", code=2)["error"] == "git_unavailable"
    source.unlink()
    assert report(capsys, tmp_path, code=1)["findings"][0]["reasons"] == ["file_missing:app.py"]
    record_property("sync_matrix", "none,stale,unknown")


def test_file_stdin_and_arguments(tmp_path, capsys, monkeypatch):
    lock(tmp_path, anchored())
    (tmp_path / "app.py").write_bytes(b"text\n")
    changes = tmp_path / "changed.txt"
    changes.write_bytes(b"other.py\r\napp.py\r\nother.py\r\n")
    flags = ("--changed-file", "other.py", "--changed-files-file")
    result = report(capsys, tmp_path, *flags, changes.name, code=1)
    assert result["counts"]["changed_files"] == 2
    monkeypatch.setattr(sys, "stdin", io.StringIO("app.py\n"))
    assert result == report(capsys, tmp_path, *flags, "-", code=1)
    assert result == report(capsys, tmp_path, "--changed-file=app.py", "--changed-file=other.py", code=1)
    changes.write_bytes(b"")
    assert report(capsys, tmp_path, "--changed-files-file", changes.name)["status"] == "ok"
    changes.write_bytes(b"a\n" * 4096)
    assert report(capsys, tmp_path, "--changed-files-file", changes.name)["counts"]["changed_files"] == 1
    assert report(capsys, tmp_path, *flags, changes.name, code=2)["error"] == "size_limit"
    for raw in (b"a" * (LIMIT + 1), b"a\n\nb", b"../escape\n", b"\xff", b".git/HEAD\n"):
        changes.write_bytes(raw)
        report(capsys, tmp_path, "--changed-files-file", changes.name, code=2)


@pytest.mark.parametrize("args", [
    ["--base", "-evil"], ["--base=-evil"], ["--base=main..other"], ["--base=a b"],
    ["--base=a\nb"], ["--base=main\0other"], ["--base=" + "界" * 86], ["--base=HEAD^"],
    ["--base=main", "--head=--output=leak"], ["--base=main", "--head=HEAD@{0}"],
    ["--head=main"], ["--head=HEAD", "--changed-file=app.py"], ["--base=main", "--changed-file=app.py"],
    ["--file=/outside.json"], ["--file=../outside.json"], ["--file=notes.md"], ["--file=aux.json"],
    ["--changed-file=../outside"], ["--changed-files-file=../outside"], ["--changed-file=CON"],
    ["--format=sarif"], ["--fail-on=no"], ["--cha=app.py"],
])
def test_argument_rejection_precedes_git(tmp_path, capsys, args, monkeypatch):
    lock(tmp_path, anchored())

    def forbidden(*args, **kwargs):
        pytest.fail("invalid input reached Git")

    monkeypatch.setattr(subprocess, "run", forbidden)
    assert report(capsys, tmp_path, *args, code=2)["error"]
    assert not (tmp_path / "leak").exists()


def test_blocked_config_and_metadata(tmp_path, capsys, record_property):
    repository(tmp_path)
    lock(tmp_path, anchored())
    config = tmp_path / ".git/config"
    clean = config.read_bytes()
    for section, setting in (('filter "unsafe"', "clean = forbidden"), ("include", "path = other"),
                             ('includeIf "gitdir:*"', "path = extra"), ("extensions", "worktreeConfig = true"),
                             ("core", "worktree = ..")):
        config.write_bytes(clean + f"\n[{section}]\n\t{setting}\n".encode())
        for flags in ((), ("--base=HEAD",)):
            assert report(capsys, tmp_path, *flags, code=2)["error"] == "git_unavailable"
    record_property("sync_config", "5")
    config.write_bytes(clean)
    (tmp_path / ".git/commondir").write_bytes(b"..\n")
    assert report(capsys, tmp_path, code=2)["error"] == "git_unavailable"


def test_git_boundary_and_root_check(tmp_path, capsys, monkeypatch):
    repository(tmp_path)
    lock(tmp_path, anchored())
    original = subprocess.run
    calls = []

    def observe(command, **options):
        calls.append(command)
        assert options["cwd"] == tmp_path and options["stdin"] == subprocess.DEVNULL
        assert command[1:7] == ["--no-pager", "--no-replace-objects", "-c", "core.fsmonitor=false",
                                "-c", "core.hooksPath=" + os.devnull]
        git_env = {k: v for k, v in options["env"].items() if k.startswith("GIT_")}
        assert git_env == dict(GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0",
                               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
                               GIT_CEILING_DIRECTORIES=str(tmp_path.parent), GIT_LITERAL_PATHSPECS="1")
        if "--show-toplevel" in command:
            return subprocess.CompletedProcess(command, 0, str(tmp_path.parent).encode("utf8") + b"\n")
        return original(command, **options)

    monkeypatch.setattr(subprocess, "run", observe)
    assert report(capsys, tmp_path, "--base=main", code=2)["error"] == "git_unavailable"
    assert len(calls) == 2 and "--show-toplevel" in calls[-1]


def test_stdout_formats_and_escaping(tmp_path, capsys, record_property):
    slot = "bad|<img>" + chr(96) + "[go](doc)"
    source = "doc [go](x).py"
    item = anchored(slot, source)
    lock(tmp_path, item)
    (tmp_path / source).write_bytes(b"x")
    flags = ("--changed-file", source, "--format")
    before = inventory(tmp_path)
    plain = invoke(capsys, tmp_path, *flags, "text", code=1)
    assert "NEEDS_REVERIFY" in plain and "memweave sync export --apply" in plain
    assert "memweave studio --project . --allow-write" in plain
    obj = json.loads(invoke(capsys, tmp_path, *flags, "json", code=1))
    assert obj["findings"] == [dict(slot_key=slot, verification="NEEDS_REVERIFY", paths=[source],
                                    reasons=["path_changed:" + source], recorded_at=item["recorded_at"],
                                    decision_digest=item["decision_digest"])]
    summary = invoke(capsys, tmp_path, *flags, "markdown", code=1)
    assert all(x not in summary for x in ("<", ">", chr(96), "[go]", "](doc)", "bad|", "Choose Jade."))
    assert all(x in summary for x in ("&#124;", "&#96;", "&#60;", "&#91;", "NEEDS_REVERIFY"))
    sarif = json.loads(invoke(capsys, tmp_path, *flags, "sarif", code=1))
    assert sarif["$schema"] == "https://json.schemastore.org/sarif-2.1.0.json" and sarif["version"] == "2.1.0"
    run, = sarif["runs"]
    driver = run["tool"]["driver"]
    assert driver["name"] == "MemWeave" and driver["version"] == __version__
    assert sorted(rule["id"] for rule in driver["rules"]) == [
        "memweave/file-missing", "memweave/invalid-ledger", "memweave/markdown-drift",
        "memweave/needs-reverify", "memweave/unknown-anchor"]
    result, = run["results"]
    assert result["ruleId"] == "memweave/needs-reverify"
    assert result["locations"][0]["physicalLocation"] == {
        "artifactLocation": {"uri": "doc%20%5Bgo%5D%28x%29.py"}, "region": {"startLine": 1}}
    assert inventory(tmp_path) == before
    unknown = json.loads(invoke(capsys, tmp_path, "--format=sarif"))
    assert unknown["runs"][0]["results"][0]["ruleId"] == "memweave/unknown-anchor"
    (tmp_path / source).unlink()
    missing = json.loads(invoke(capsys, tmp_path, "--format=sarif", "--check-markdown", code=1))
    assert [r["ruleId"] for r in missing["runs"][0]["results"]] == [
        "memweave/file-missing", "memweave/markdown-drift"]
    record_property("sync_formats", "text,json,markdown,sarif")


def test_fresh_interpreter_has_no_writes_or_database(tmp_path, record_property):
    lock(tmp_path, anchored())
    (tmp_path / "app.py").write_bytes(b"data")
    audit = """
import os, runpy, sys
def guard(event, args):
    if event in ("sqlite3.connect", "subprocess.Popen", "socket.connect", "socket.getaddrinfo",
                 "socket.sendto", "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.chmod", "os.utime") or (
            event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
        os._exit(97)
sys.addaudithook(guard)
runpy.run_module("memweave", run_name="__main__")
"""
    before = inventory(tmp_path)
    proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", audit,
                           "sync", "check", "--json", "--changed-file=app.py"], cwd=tmp_path,
                          env=dict(os.environ, MEMWEAVE_PROJECT_HOME=str(tmp_path / "unused")),
                          capture_output=True, timeout=60)
    assert proc.returncode == 1 and not proc.stderr and json.loads(proc.stdout)["status"] == "stale"
    assert inventory(tmp_path) == before
    record_property("sync_readonly", "0")
