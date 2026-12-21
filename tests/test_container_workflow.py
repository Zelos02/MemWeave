"""Inspect the publication boundary and execute its isolated tag calculation offline."""
from pathlib import Path
import os
import re
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
IMAGE = "ghcr.io/zelos02/memweave"
OWNER = "github.repository == 'Zelos02/MemWeave'"


class UniqueKeys(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        assert len(result) == len(node.value)
        return result


@pytest.fixture
def workflow():
    body = (ROOT / ".github/workflows/publish-container.yml").read_text("utf-8")
    assert "secrets." not in body and not re.search(r"\bsecrets\s*\[", body)
    return yaml.load(body, Loader=UniqueKeys)


def test_publication_boundary(workflow):
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["on"]) == {"push", "workflow_dispatch"}
    assert workflow["on"]["push"] == {"tags": ["v[0-9]+.[0-9]+.[0-9]+"]}
    publish = workflow["on"]["workflow_dispatch"]["inputs"]["publish"]
    assert publish["type"] == "boolean" and publish["default"] == "false"
    assert set(workflow["jobs"]) == {"verify-image", "publish-ghcr"}
    verify = workflow["jobs"]["verify-image"]
    push = workflow["jobs"]["publish-ghcr"]
    assert "permissions" not in verify and verify["if"] == (
        OWNER + " && (github.event_name == 'push' || github.ref == 'refs/heads/main') && github.event.deleted != true")
    assert push["needs"] == "verify-image"
    assert push["if"] == (OWNER + " && ((github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')) || "
                          "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' "
                          "&& inputs.publish == true))")
    assert push["permissions"] == {"contents": "read", "packages": "write",
                                   "id-token": "write", "attestations": "write"}
    for job in (verify, push):
        assert job["runs-on"] == "ubuntu-latest"
        assert job["steps"][0] == {"uses": "actions/checkout@v6", "with": {"persist-credentials": "false"}}
        assert all("${{" not in step.get("run", "") for step in job["steps"])
    assert verify["steps"][1] == {"uses": "actions/setup-python@v6", "with": {"python-version": "3.12"}}
    assert verify["outputs"] == {"tags": "${{ steps.release.outputs.tags }}",
                                 "version": "${{ steps.release.outputs.version }}"}


@pytest.mark.parametrize("event,ref,tags", [
    ("push", "refs/tags/v1.23.4", ["1.23.4", "1.23", "latest"]),
    ("workflow_dispatch", "refs/heads/main", ["sha-" + "a" * 40]),
    ("workflow_dispatch", "refs/tags/v1.23.4", []),
    ("workflow_dispatch", "refs/heads/feature", []),
    ("push", "refs/tags/v1.23.5", []),
    ("push", "refs/tags/v1.23.4\nlatest", []),
    ("push", "refs/heads/main", []),
    ("pull_request", "refs/heads/main", []),
])
def test_tags(workflow, event, ref, tags, tmp_path):
    release = workflow["jobs"]["verify-image"]["steps"][2]
    assert release["id"] == "release"
    script = release["run"].removeprefix("python -I - <<'PY'\n").removesuffix("PY\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.23.4"\n', encoding="utf-8")
    output = tmp_path / "output"
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
    env.update(GITHUB_REF=ref, GITHUB_EVENT_NAME=event, GITHUB_SHA="a" * 40, GITHUB_OUTPUT=str(output), PYTHONUTF8="1")
    result = subprocess.run([sys.executable, "-I", "-X", "utf8", "-B", "-"], input=script, cwd=tmp_path,
                            env=env, capture_output=True, encoding="utf-8", timeout=20)
    if not tags:
        assert result.returncode != 0 and not output.exists() and "Unexpected ref" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert output.read_text("utf-8").splitlines() == [
            "version=1.23.4", "tags<<END", *(IMAGE + ":" + tag for tag in tags), "END"]


def test_smoke_controls(workflow):
    build, smoke = workflow["jobs"]["verify-image"]["steps"][3:]
    assert build["run"] == "docker build -t memweave:release-smoke ."
    body = smoke["run"]
    for word in ("set -euo pipefail", "--network none", "--read-only", "--tmpfs /data:uid=10001",
                 "--cap-drop ALL", "--security-opt no-new-privileges:true", 'id -u)" = "10001"',
                 "MEMWEAVE_MODE=local", "MEMWEAVE_METRICS_PUBLIC=false", "docker rm -f", "trap ",
                 'get("/readyz")', 'ready["checks"]["database"] == "ok"', 'get("/metrics")[0] == 401',
                 'get("/metrics", "read")[0] == 403', 'get("/metrics", "admin")', "status == 200",
                 "memweave_ready_status 1", "token_hex(24)"):
        assert word in body
    programs = re.findall(r"<<'PY'\n(.*?)\nPY\n", body, re.S)
    assert len(programs) == 2
    for program in programs:
        compile(program, "<container smoke>", "exec")


def test_registry_and_provenance(workflow):
    steps = workflow["jobs"]["publish-ghcr"]["steps"]
    assert [s["uses"] for s in steps[1:]] == [
        "docker/setup-qemu-action@v4", "docker/setup-buildx-action@v4", "docker/login-action@v4",
        "docker/build-push-action@v7", "actions/attest-build-provenance@v4"]
    assert steps[3]["with"] == {"registry": "ghcr.io", "username": "${{ github.actor }}",
                                "password": "${{ github.token }}"}
    assert steps[4]["id"] == "build"
    build = steps[4]["with"]
    assert build["platforms"] == "linux/amd64,linux/arm64" and build["push"] == "true" and build["context"] == "."
    assert build["tags"] == "${{ needs.verify-image.outputs.tags }}"
    assert build["labels"].splitlines() == [
        "org.opencontainers.image.source=https://github.com/Zelos02/MemWeave",
        "org.opencontainers.image.version=${{ needs.verify-image.outputs.version }}",
        "org.opencontainers.image.revision=${{ github.sha }}", "org.opencontainers.image.licenses=Apache-2.0"]
    assert steps[-1]["with"] == {"subject-name": IMAGE, "subject-digest": "${{ steps.build.outputs.digest }}",
                                 "push-to-registry": "true"}
