"""Run the actual composite step offline. Never evaluate caller input as a script."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from sync_cases import linked, lock
from test_sync_check import anchored, fixture_names, repository  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
INPUTS = {"project": ".", "file": ".memweave/decisions.lock.json", "base": "", "head": "HEAD",
          "changed-files-file": "", "fail-on": "stale", "check-markdown": "false", "allow-missing": "false",
          "write-summary": "true", "sarif-file": "", "json-file": "", "python-version": "3.12",
          "memweave-version": "", "package-spec": "memweave-ai", "install-package": "true"}
OUTPUTS = {"status", "exit-code", "stale-count", "unknown-count", "ok-count", "markdown-drift",
           "sarif-file", "json-file"}


class Unique(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        obj = super().construct_mapping(node, deep)
        assert "<<" not in obj and len(obj) == len(node.value)
        return obj


def document(name):
    raw = (ROOT / name).read_text("utf8")
    assert not any(isinstance(t, (yaml.AnchorToken, yaml.AliasToken, yaml.TagToken)) for t in yaml.scan(raw))
    return yaml.load(raw, Loader=Unique)


def action():
    return document("action.yml")


def workflow():
    return document(".github/workflows/sync-check.yml")


def expression(name):
    return "$" + "{{ " + name + " }}"


def test_action_and_workflow_contracts(record_property):
    composite = action()
    assert composite["runs"]["using"] == "composite"
    assert {k: v["default"] for k, v in composite["inputs"].items()} == INPUTS
    assert all(v["description"] for section in ("inputs", "outputs") for v in composite[section].values())
    assert set(composite["outputs"]) == OUTPUTS
    setup, driver = composite["runs"]["steps"]
    assert setup["uses"] == "actions/setup-python@v6" and setup["if"] == "inputs.install-package == 'true'"
    assert setup["with"]["python-version"] == expression("inputs.python-version")
    assert driver["id"] == "check"
    assert driver["env"] == {"MW_" + k.upper().replace("-", "_"): expression("inputs." + k) for k in INPUTS}
    wf = workflow()
    assert set(wf["on"]) == {"workflow_call"} and set(wf["jobs"]) == {"sync-check"}
    call = wf["on"]["workflow_call"]
    assert call["inputs"]["fetch-depth"]["default"] == "0"
    assert wf["permissions"] == {"contents": "read"}
    job = wf["jobs"]["sync-check"]
    assert job["runs-on"] == "ubuntu-latest" and "permissions" not in job
    trusted, project, refs, local = job["steps"]
    for checkout in (trusted, project):
        assert checkout["uses"] == "actions/checkout@v6" and checkout["with"]["persist-credentials"] == "false"
    assert trusted["with"]["repository"] == "Zelos02/MemWeave" and trusted["with"]["ref"] == "v0.17.0"
    assert project["with"]["fetch-depth"] == expression("inputs.fetch-depth")
    assert local["uses"] == "./" and local["id"] == "check"
    assert local["with"]["project"] == project["with"]["path"] + "/" + expression("inputs.project")
    assert set(job["outputs"]) == set(call["outputs"]) == OUTPUTS
    for name in OUTPUTS:
        assert composite["outputs"][name]["value"] == job["outputs"][name] == expression("steps.check.outputs." + name)
        assert call["outputs"][name]["value"] == expression("jobs.sync-check.outputs." + name)
    assert refs["env"]["PR_BASE"] == expression("github.event.pull_request.base.sha")
    assert refs["env"]["PR_HEAD"] == expression("github.event.pull_request.head.sha")
    for step in (*job["steps"], *composite["runs"]["steps"]):
        if "run" in step:
            assert "$" + "{{" not in step["run"] and step["shell"] == "python -I -B -X utf8 {0}"
            ast.parse(step["run"])
            assert "shell=True" not in step["run"] and "os.system(" not in step["run"]
    record_property("sync_yaml", "2")


def execute(step, root, **env):
    # Match the custom shell and use the installed copy, not modules from the caller's checkout.
    argv = [sys.executable, "-I", "-B", "-X", "utf8", "-c", step["run"]]
    return subprocess.run(argv, cwd=root, env=dict(os.environ, **env), stdin=subprocess.DEVNULL,
                          timeout=120, capture_output=True)


def test_pr_defaults_overrides_and_file_mode(tmp_path):
    step = workflow()["jobs"]["sync-check"]["steps"][2]
    file = tmp_path / "refs.txt"
    env = dict(PR_BASE="a" * 40, PR_HEAD="b" * 40, GITHUB_OUTPUT=str(file))
    for base, head, changes, left, right in [
        ("", "", "", env["PR_BASE"], env["PR_HEAD"]), ("main", "feature", "", "main", "feature"),
        ("", "", "paths.txt", "", "HEAD"),
    ]:
        result = execute(step, tmp_path, **env, BASE=base, HEAD=head, CHANGES=changes)
        assert result.returncode == 0 and not result.stderr
        assert file.read_text("utf8").splitlines() == ["base=" + left, "head=" + right]
        file.unlink()
    assert execute(step, tmp_path, **env, BASE="a\nother=1", HEAD="", CHANGES="").returncode == 2
    assert not file.exists()


def simulate(root, code, **values):
    driver = action()["runs"]["steps"][-1]
    inputs = {**INPUTS, "install-package": "false", **values}
    assert set(inputs) == set(INPUTS)
    env = {"MW_" + k.upper().replace("-", "_"): v for k, v in inputs.items()}
    output, summary = root / "outputs", root / "summary"
    output.write_bytes(b"")
    proc = execute(driver, root, **env, GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary),
                   GITHUB_WORKSPACE=str(root))
    assert proc.returncode == code and not proc.stderr, (proc.returncode, proc.stdout, proc.stderr)
    lines = output.read_text("utf8").splitlines()
    fields = dict(line.split("=", 1) for line in lines)
    assert len(lines) == len(OUTPUTS) and set(fields) == OUTPUTS and fields["exit-code"] == str(code)
    assert str(root).encode() not in proc.stdout
    return fields


def test_local_action_real_exit_codes(tmp_path, record_property):
    project = tmp_path / "project-src"
    base, commit, _ = repository(project)
    feature = commit({"app.py": b"updated\n"}, base)
    lock(project, anchored("review|<b>"))
    # An untrusted checkout must not shadow the installed package.
    (tmp_path / "memweave.py").write_text("raise SystemExit(97)\n", encoding="ascii")
    summary = tmp_path / "summary"
    summary.write_bytes(b"Earlier check\n")
    reports = {"json-file": "reports/check.json", "sarif-file": "reports/check.sarif"}
    stale = simulate(tmp_path, 1, project="project-src/.", base=base, head=feature, **reports)
    assert stale == {**reports, "status": "stale", "exit-code": "1", "unknown-count": "0", "ok-count": "0",
                     "stale-count": "1", "markdown-drift": "false"}
    body = summary.read_text("utf8")
    assert body.startswith("Earlier check\n") and "NEEDS_REVERIFY" in body and "review&#124;" in body
    assert "<b>" not in body and tmp_path.name not in body and "Choose Jade." not in body
    doc = json.loads((tmp_path / reports["json-file"]).read_bytes())
    assert doc["status"] == "stale" and doc["counts"]["stale"] == 1 and doc["mode"] == "pr_diff"
    sarif = json.loads((tmp_path / reports["sarif-file"]).read_bytes())
    assert sarif["version"] == "2.1.0" and sarif["runs"][0]["results"][0]["ruleId"] == "memweave/needs-reverify"
    (project / "paths.txt").write_bytes(b"other.py\n")
    options = {"project": project.name, "changed-files-file": "paths.txt", "write-summary": "false"}
    clean = simulate(tmp_path, 0, **options)
    assert clean["status"] == "ok" and clean["ok-count"] == "1" and clean["stale-count"] == "0"
    assert summary.read_text("utf8") == body
    failed = simulate(tmp_path, 2, file="missing.json", **options)
    assert failed["status"] == "error" and failed["stale-count"] == "0"
    record_property("sync_action", "0,1,2")


@pytest.mark.parametrize("unsafe", ["../escape.sarif", "/absolute", "C:/outside", ".git/log", "a\\b",
                                    "a\nforged=1", "nested/../escape", "COM1.json"])
def test_reject_output_before_writing(tmp_path, unsafe):
    child = tmp_path / "work"
    child.mkdir()
    rejected = simulate(child, 2, **{"sarif-file": unsafe, "json-file": "check.json", "allow-missing": "true"})
    assert rejected["status"] == "error" and not (child / "check.json").exists()
    assert not (tmp_path / "escape.sarif").exists() and not (child / "summary").exists()


def test_links_collisions_and_no_install_injection(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    with linked(other, tmp_path / "link"):
        simulate(tmp_path, 2, **{"json-file": "link/report.json", "allow-missing": "true"})
        simulate(tmp_path, 2, **{"project": "link", "allow-missing": "true"})
    assert not list(other.iterdir())
    demo = tmp_path / "demo.json"
    demo.write_bytes(b"existing")
    for options in ({"json-file": demo.name}, {"json-file": "x", "sarif-file": "x"},
                    {"install-package": "true", "package-spec": "--index-url=blocked"},
                    {"install-package": "true", "memweave-version": "0.1.0; echo blocked"},
                    {"base": "-evil\nstatus=ok", "head": "HEAD", "write-summary": "false"}):
        assert simulate(tmp_path, 2, **options)["status"] == "error"
    assert demo.read_bytes() == b"existing" and not (tmp_path / "summary").exists()
