"""Static web, integration and CI contracts. No workflow or model downloads."""

from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
import tomllib

import yaml

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/memweave/web"


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = {}
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        assert not any(key.startswith("on") for key in fields)
        if tag == "script":
            assert fields.get("src") and fields["type"] == "module"
            self.scripts.append(fields["src"])
        if "id" in fields:
            assert fields["id"] not in self.controls
            self.controls[fields["id"]] = fields


def test_web_auth_and_syntax(record_property):
    html = (WEB / "index.html").read_text("utf8")
    script = (WEB / "studio.js").read_text("utf8")
    markup = Markup()
    markup.feed(html)
    markup.close()
    assert "演示与 API 调试台" in html and "Demo Workbench" in html and "memweave studio" in html
    assert len(markup.scripts) == 1 and markup.scripts[0].startswith("/studio/studio.js?v=")
    assert not re.search(r"<script\b[^>]*>\s*[^<\s]", html, re.I)
    assert {"auth-open", "auth-clear", "auth-dialog", "auth-form", "auth-token"} <= markup.controls.keys()
    field = markup.controls["auth-token"]
    assert field["type"] == "password" and field["autocomplete"] == "off" and "name" not in field
    assert 'let authToken = ""' in script and 'authToken = authInput.value.trim()' in script
    assert 'headers.Authorization = `Bearer ${authToken}`' in script
    assert "response.status === 401" in script and "authOpen.dataset.required" in script
    assert 'authClear.addEventListener("click"' in script and 'authToken = "";' in script.split("function resetAuth()")[1]
    assert "document.cookie" not in script
    assert not re.search(r"(?:localStorage|sessionStorage|URLSearchParams|console\.\w+)[^;]*(?:authToken|authInput)", script)
    assert not re.search(r"(?:textContent|innerHTML|location\.\w+)\s*=[^;]*authToken", script)
    assert script.count("fetch(") == 2 and script.count("throw await readError(response)") == 2
    assert 'headers: authHeaders("application/json")' in script.split("async function request(")[1].split("\n}")[0]
    assert '...authHeaders("text/event-stream")' in script.split("async function streamChat(")[1].split("\n}")[0]
    assert script.count('mode: "same-origin"') == 2 and script.count('redirect: "error"') == 2
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]["version"]
    assert html.count(f"?v={version}") == 2 and f">v{version}<" in html and f"?v={version}" in script
    checked = []
    node = shutil.which("node")
    if node:
        for asset in sorted(WEB.glob("*.js")):
            subprocess.run([node, "--check", asset], cwd=ROOT, check=True, timeout=30)
            checked.append(asset.name)
        assert {"studio.js", "console.js", "dashboard.js"} <= set(checked)
    record_property("web_auth", f"fetch=2,inline=0,clear=1,unauthorized=401,syntax={len(checked)}")


def test_integration_guides():
    for name in ("cursor", "antigravity-plugin", "claude-code", "codex"):
        guide = (ROOT / "integrations" / name / "README.md").read_text("utf8")
        for stale in ("Once available on PyPI", "Once the PyPI package is available", "MCP v2"):
            assert stale not in guide
        if name in ("cursor", "antigravity-plugin"):
            assert "pypi.org/project/memweave-ai" in guide and "pip install" in guide
            assert all(term in guide for term in ("source_type", "code_anchors", "needs_reverify"))
        else:
            primary, legacy = guide.split("## Legacy HTTP Server Mode（兼容模式）")
            assert "memweave init" in primary and "memweave setup --with-automation" in primary
            assert f"--clients {name}" in primary and ":8000" not in primary and ":8000" in legacy


class UniqueKeys(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        assert len(mapping) == len(node.value), "Duplicate CI key"
        return mapping


def runs(job):
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_cross_platform_workflow(record_property):
    raw = (ROOT / ".github/workflows/ci.yml").read_text("utf8")
    workflow = yaml.load(raw, Loader=UniqueKeys)
    jobs = workflow["jobs"]
    assert "pull_request_target" not in workflow["on"]
    assert {"lint-and-metadata", "test-sqlite", "test-postgres", "docker-smoke",
            "docker-compose-pg-smoke", "test-windows", "test-local-embed"} <= jobs.keys()
    versions = jobs["test-sqlite"]["strategy"]["matrix"]["python-version"]
    assert versions == ["3.11", "3.12", "3.13"]
    for job in jobs.values():
        assert "$" + "{{" not in runs(job) and "secrets." not in runs(job)
        for step in job["steps"]:
            if "uses" in step:
                assert step["uses"] in {"actions/checkout@v6", "actions/setup-python@v6"}
    lint = runs(jobs["lint-and-metadata"])
    for js in ("studio.js", "dashboard.js", "console.js"):
        assert f"node --check src/memweave/web/{js}" in lint
    for source in ("pyproject.toml", "memweave.__version__", 'importlib.metadata.version("memweave-ai")',
                   "antigravity-plugin/plugin.json", "web/index.html", "web/studio.js"):
        assert source in lint
    assert "len({pyproject_ver, runtime_ver, meta_ver, plugin_ver}) == 1" in lint
    assert 'class="release"' in lint and lint.count("re.findall") == 3
    for key, runner, extra in (("test-windows", "windows-latest", "dev"),
                               ("test-local-embed", "ubuntu-latest", "dev,local-embed")):
        job = jobs[key]
        assert job["runs-on"] == runner
        assert job["permissions"] == {"contents": "read"}
        setup, = (step for step in job["steps"] if step.get("uses") == "actions/setup-python@v6")
        assert setup["with"]["python-version"] == "3.12"
        assert f'pip install -e ".[{extra}]"' in runs(job) and "pytest -q" in runs(job)
        modules = re.findall(r"tests/test_\w+\.py", runs(job))
        assert modules and all((ROOT / path).is_file() for path in modules)
    win = runs(jobs["test-windows"])
    assert all(f"tests/test_{name}.py" in win for name in (
        "setup_cli", "local_mode", "backup_restore", "lifecycle_gc", "lifecycle_redact", "sync_check",
        "import_cli", "studio_console", "http_security", "sdk_v018", "optional_qdrant",
    ))
    embed = jobs["test-local-embed"]
    assert embed["steps"][-1]["env"]["HF_HUB_OFFLINE"] == "1"
    assert all(lib in runs(embed) for lib in ("sqlite_vec", "onnxruntime", "tokenizers", "numpy"))
    assert "test_vector_store_contract" in runs(embed) and "model download" not in runs(embed)
    record_property("ci_surface", f"definitions={len(jobs)},matrix_runs={len(jobs)-1+len(versions)},versions=6")
