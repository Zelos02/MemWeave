"""Static publishing controls. No workflow is triggered by this suite."""
import importlib.util
from pathlib import Path
import re

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_release", ROOT / "scripts/check_release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class UniqueKeys(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        assert len(mapping) == len(node.value)
        return mapping


def workflow(name):
    return yaml.load((ROOT / ".github/workflows" / name).read_text("utf8"), Loader=UniqueKeys)


def test_ci_identity():
    steps = workflow("ci.yml")["jobs"]["lint-and-metadata"]["steps"]
    script = steps[-1]["run"]
    for check in ('project["name"] == "memweave-ai"', 'importlib.metadata.version("memweave-ai")',
                  'project["license"] == "Apache-2.0"', 'project["license-files"] == ["LICENSE"]',
                  'len({pyproject_ver, runtime_ver, meta_ver, plugin_ver}) == 1'):
        assert check in script
    project = release.project()
    assert project["scripts"] == {"memweave": "memweave.__main__:main",
                                  "memweave-ai": "memweave.__main__:main",
                                  "memweave-mcp": "memweave.api.mcp_server:main"}
    assert not any(d.startswith("qdrant-client") for d in project["dependencies"]) and project["optional-dependencies"]["qdrant"] == ["qdrant-client>=1.13,<2"]


def test_manifest_and_landing_page():
    files = release.inputs()
    assert {f.relative_to(ROOT).as_posix() for f in (ROOT / "src/memweave").rglob("*.py")} == {
        f for f in files if f.endswith(".py") and f.startswith("src/")}
    assert all(not n.startswith(("data/", ".git/", ".env", ".venv/")) and
               ".egg-info" not in n and ".sqlite" not in n and "__pycache__" not in n for n in files)
    assert [n for n in files if n.startswith("docs/")] == ["docs/PYPI_README.md"]
    assert "memweave-ai[local-embed]" in release.readme()


def test_release_graph():
    wf = workflow("publish-pypi.yml")
    assert wf["permissions"] == {"contents": "read"}
    assert set(wf["on"]) == {"push", "workflow_dispatch"}
    target = wf["on"]["workflow_dispatch"]["inputs"]["target"]
    assert target["type"] == "choice" and target["default"] == "testpypi"
    assert target["options"] == ["testpypi", "pypi"] and target["required"] == "true"
    assert wf["on"]["push"] == {"tags": ["v[0-9]+.[0-9]+.[0-9]+"]}
    assert set(wf["jobs"]) == {"build-and-verify", "publish-testpypi", "publish-pypi"}
    build = wf["jobs"]["build-and-verify"]
    assert "permissions" not in build and "github.repository == 'Zelos02/MemWeave'" in build["if"]
    assert build["steps"][0]["with"]["persist-credentials"] == "false"
    assert build["steps"][-1]["uses"] == "actions/upload-artifact@v6"
    assert build["steps"][-1]["with"]["path"] == "dist/"
    assert build["outputs"]["digest"] == "${{ steps.hash.outputs.digest }}"
    script = "\n".join(s.get("run", "") for s in build["steps"])
    commands = ["scripts/check_release.py --event", "ruff check", "python -m build", "twine check --strict",
                "scripts/check_release.py --dist dist", "pip install --no-index", "smoke_distribution.py", "sha256sum"]
    positions = [script.index(c) for c in commands]
    assert positions == sorted(positions)
    assert "${{" not in script and "secrets." not in str(wf)


@pytest.mark.parametrize("target", ["testpypi", "pypi"])
def test_oidc_isolation(target):
    wf = workflow("publish-pypi.yml")
    job = wf["jobs"]["publish-" + target]
    assert job["needs"] == "build-and-verify" and job["permissions"] == {"id-token": "write"}
    host = "test.pypi.org" if target == "testpypi" else "pypi.org"
    assert job["environment"] == {"name": target, "url": "https://" + host + "/p/memweave-ai"}
    assert "github.event_name == 'workflow_dispatch'" in job["if"] and "refs/heads/main" in job["if"]
    assert f"inputs.target == '{target}'" in job["if"]
    assert ("github.event_name == 'push'" in job["if"]) == (target == "pypi")
    download, match, publish = job["steps"]
    assert download["uses"] == "actions/download-artifact@v7"
    assert download["with"] == {"name": "python-dist", "path": "dist"}
    assert "needs.build-and-verify.outputs.digest" in match["env"]["EXPECTED"]
    assert "sha256sum dist/*.tar.gz dist/*.whl" in match["run"] and "$EXPECTED" in match["run"]
    assert publish["uses"] == "pypa/gh-action-pypi-publish@release/v1"
    assert publish["with"]["skip-existing"] == "false"
    if target == "testpypi":
        assert publish["with"]["repository-url"] == "https://test.pypi.org/legacy/"
    else:
        assert "repository-url" not in publish["with"] and publish["with"]["attestations"] == "true"


@pytest.mark.parametrize("name", ["models-v1", "v1.2.3a", "v1.2.3-rc1", "v01.2.3", "v1.2.4", "v1.2.3\n",
                                  "v1.2.3/extra", "v1.2.3+build", "v１.2.3", "v1.2.3$(echo bad)"])
def test_invalid_tag(name):
    with pytest.raises(ValueError):
        release.check_ref("1.2.3", "push", "refs/tags/" + name, name, "")
    if name != "v1.2.4":
        with pytest.raises(ValueError):
            release.check_ref(name.removeprefix("v"), "push", "refs/tags/" + name, name, "")
    if name == "models-v1":
        glob, = workflow("publish-pypi.yml")["on"]["push"]["tags"]
        assert not re.fullmatch(glob.replace(".", r"\."), name)


def test_manual_and_tag_routes():
    release.check_ref("1.2.3", "push", "refs/tags/v1.2.3", "v1.2.3", "")
    for target in ("testpypi", "pypi"):
        release.check_ref("1.2.3", "workflow_dispatch", "refs/heads/main", "main", target)
    for event, ref, target in [("workflow_dispatch", "refs/heads/other", "pypi"),
                               ("workflow_dispatch", "refs/heads/main", "custom"),
                               ("pull_request", "refs/heads/main", "pypi"),
                               ("push", "refs/heads/main", "pypi")]:
        with pytest.raises(ValueError):
            release.check_ref("1.2.3", event, ref, "main", target)
