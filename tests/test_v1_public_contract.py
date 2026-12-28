"""Generate and compare the 1.x contract using installed entry points and live registries."""
import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from importlib import metadata
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import sysconfig
import tomllib
from unittest.mock import patch
import venv

from fastapi.testclient import TestClient
import pytest

import memweave
from memweave import (
    backup_ops, import_write, pg_backup_ops, pg_ops, project_runtime, studio_write,
    sync_files, sync_ledger, sync_write, workspace_registry,
)
from memweave.api import mcp_server
from memweave.api.app import create_app
from memweave.config import Settings
from scripts import check_release
from scripts.smoke_distribution import READ_ONLY

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/v1_public_contract.json"
STABLE = "Development Status :: 5 - Production/Stable"
BETA = "Development Status :: 4 - Beta"


def _sdk():
    exports = sorted(memweave.__all__)
    assert len(exports) == len(set(exports)) == 20
    assert all(hasattr(memweave, name) for name in exports)
    clients = (memweave.MemWeaveClient, memweave.AsyncMemWeaveClient)
    methods = {
        cls.__name__: {name: inspect.signature(fn) for name, fn in inspect.getmembers(cls, callable)
                       if not name.startswith("_")}
        for cls in clients
    }
    sync, asynchronous = methods.values()
    assert len(sync) == len(asynchronous) == 33
    assert (sync.keys() - {"close"}) == (asynchronous.keys() - {"aclose"})
    for name, signature in sync.items():
        peer = "aclose" if name == "close" else name
        other = asynchronous[peer]
        assert list(signature.parameters.items()) == list(other.parameters.items())
        if name not in {"local", "chat_stream"}:
            assert signature.return_annotation == other.return_annotation
        method = getattr(clients[1], peer)
        if name == "chat_stream":
            assert inspect.isasyncgenfunction(method)
        else:
            assert inspect.iscoroutinefunction(method) == (name != "local")
    marker = Path(memweave.__file__).with_name("py.typed")
    assert not marker.is_symlink() and marker.is_file() and marker.read_bytes() == b""
    return {
        "all_exports": exports,
        "client_public_methods": {cls: sorted(items) for cls, items in methods.items()},
        "signatures": {
            cls: {name: str(sig).replace("pathlib._local.Path", "pathlib.Path") for name, sig in items.items()}
            for cls, items in methods.items()
        },
        "py_typed_required": True,
    }


async def _mcp(handler):
    async def dispatch(method, **params):
        reply, denied = await handler.dispatch(method, params, legacy_version=None)
        assert not denied
        return reply

    meta = {mcp_server.MCP_META + "protocolVersion": mcp_server.MODERN_VERSION,
            mcp_server.MCP_META + "clientCapabilities": {}}
    versions = (await dispatch("server/discover", _meta=meta))["supportedVersions"]
    assert tuple(versions) == mcp_server.SUPPORTED_VERSIONS and len(versions) == 5
    for version in mcp_server.LEGACY_VERSIONS:
        init = await dispatch("initialize", protocolVersion=version, capabilities={},
                              clientInfo={"name": "contract", "version": "1"})
        assert init["protocolVersion"] == version

    def required(descriptors):
        result = {tool["name"]: sorted(tool["inputSchema"].get("required", [])) for tool in descriptors}
        assert len(result) == 11 and all(name.startswith("memweave_") for name in result)
        return result

    bound = (await dispatch("tools/list", _meta=meta))["tools"]
    unbound = [tool.descriptor() for tool in handler.tools.values()]
    resources = (await dispatch("resources/list", _meta=meta))["resources"]
    templates = (await dispatch("resources/templates/list", _meta=meta))["resourceTemplates"]
    prompts = (await dispatch("prompts/list", _meta=meta))["prompts"]
    assert (len(resources), len(templates), len(prompts)) == (4, 6, 3)
    return {
        "supported_protocol_versions": versions,
        "tools": required(unbound),
        "project_bound_required": required(bound),
        "read_only": sorted(t["name"] for t in bound if t["annotations"]["readOnlyHint"]),
        "static_resources": sorted(row["uri"] for row in resources),
        "resource_templates": sorted(row["uriTemplate"] for row in templates),
        "prompts": sorted(row["name"] for row in prompts),
    }


def _service(root):
    scope = project_runtime.project_scope(root)
    cfg = replace(Settings.from_mapping({"MEMWEAVE_MODE": "local"}), sqlite_path=root / "contract.db",
                  api_key=secrets.token_hex(24), **{"default_" + key: value for key, value in scope.items()})
    app = create_app(cfg, start_worker=False)
    paths = app.openapi()["paths"]
    hidden = ["/api/studio/", "/api/import/"]
    internal = {mod.ROUTE for mod in (studio_write, import_write, sync_write)}
    assert internal <= {route.path for route in app.routes if not getattr(route, "include_in_schema", False)}
    assert internal.isdisjoint(paths)
    assert not any(path.startswith((*hidden, "/api/v1/studio/", "/api/v1/import/", "/api/v1/sync/"))
                   for path in paths)
    routes = sorted(f"{verb.upper()} {path}" for path, methods in paths.items() for verb in methods)
    public = [route for route in routes if " /api/v1/" in route]
    probes = sorted(set(routes) - set(public))
    assert len(public) == 18 and set(probes) == {"GET /healthz", "GET /readyz", "GET /metrics", "POST /mcp"}
    with TestClient(app):
        mcp = asyncio.run(_mcp(app.state.mcp))
    return {"public_probes_and_protocol": probes, "public_v1_endpoints": public,
            "internal_hidden_prefixes": hidden}, mcp


def _run(root, *args, status=0):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEMWEAVE_", "PG", "PYTHONPATH"))}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PIP_NO_INDEX="1",
               PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_CONFIG_FILE=os.devnull,
               HOME=str(root), USERPROFILE=str(root), LOCALAPPDATA=str(root))
    proc = subprocess.run(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf8", timeout=240)
    assert proc.returncode == status, (proc.stdout, proc.stderr)
    return proc


def _exe(name):
    return Path(sysconfig.get_path("scripts")) / (name + (".exe" if os.name == "nt" else ""))


def _cli(root):
    installed = metadata.distribution("memweave-ai")
    entries = {e.name: e.value for e in installed.entry_points if e.group == "console_scripts"}
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]
    assert entries == project["scripts"] and len(entries) == 3
    usage = _run(root, _exe("memweave"), "--help").stdout
    pg = _run(root, _exe("memweave"), "pg", "--help").stdout

    def commands(help_text):
        groups = re.findall(r"\{([a-z]+(?:,[a-z]+)+)\}", help_text)
        assert groups and len(set(groups)) == 1
        return sorted(groups[0].split(","))

    flags = re.search(r"(-V),\s+(--version)\b", usage)
    assert flags and len(commands(usage)) == 15 and len(commands(pg)) == 6
    return {"console_scripts": sorted(entries), "entry_points": entries,
            "version_flags": list(flags.groups()), "top_level_commands": commands(usage),
            "pg_subcommands": commands(pg)}


def _schemas(root):
    encoded = sync_ledger.encode({"build": sync_ledger.entry("build", "Choose Jade")})
    assert sync_ledger.encode(sync_ledger.parse(encoded)) == encoded
    home, project = root / "registry", root / "project"
    project.mkdir()
    with patch.dict(os.environ, MEMWEAVE_WORKSPACE_HOME=str(home)):
        entry = workspace_registry.register_project(project)
        assert entry.project_id in workspace_registry._load(home)
        registered = workspace_registry._registry(home).read_bytes()

    def shape(raw):
        data = json.loads(raw)
        return {"schema_version": data["schema_version"], "top_level_keys": sorted(data)}

    sqlite = backup_ops.backup(root / "contract.db", root / "snapshot.tar.gz")["manifest"]
    tables = {name: {"rows": 0, "bytes": 0, "sha256": sha256(b"").hexdigest()}
              for name in pg_backup_ops.COLUMNS}
    postgres = pg_backup_ops._manifest(memweave.__version__, datetime.now(UTC).isoformat(),
                                       max(pg_ops.VERSIONS), "0.8.0", True, tables, None)

    def format_fields(manifest):
        return {k: manifest[k] for k in ("backend", "format_version")}

    return {"decisions_lock": dict(shape(encoded), path=sync_files.LOCK),
            "workspace_registry": shape(registered),
            "sqlite_backup_manifest": format_fields(sqlite),
            "postgres_backup_manifest": format_fields(postgres)}


def _smoke_labels(root):
    # CI also runs editable installs. In that case exercise a wheel in a clean
    # interpreter, with dependency directories added without executing .pth hooks.
    python = Path(sys.executable)
    dist = metadata.distribution("memweave-ai")
    if json.loads(dist.read_text("direct_url.json") or "{}").get("dir_info", {}).get("editable"):
        from build_backend import build_wheel

        target = root / "fresh"
        venv.EnvBuilder(with_pip=True).create(target)
        python = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        wheel = root / build_wheel(str(root))
        _run(root, python, "-I", "-B", "-m", "pip", "install", "--no-index", "--no-deps", str(wheel))
        location = _run(root, python, "-I", "-B", "-X", "utf8", "-c",
                        'import sysconfig; print(sysconfig.get_path("purelib"))')
        lib = Path(location.stdout.strip())
        assert lib.resolve().is_relative_to(target.resolve())
        deps = dict.fromkeys(sysconfig.get_path(n) for n in ("purelib", "platlib"))
        (lib / "dependencies.pth").write_text("".join(d + "\n" for d in deps), encoding="utf8")
    output = _run(root, python, "-I", "-B", "-X", "utf8",
                  ROOT / "scripts/smoke_distribution.py", memweave.__version__)
    labels = json.loads(output.stdout)
    assert len(labels) == len(set(labels)) == 18
    return labels


def snapshot(root):
    sdk = _sdk()
    rest, mcp = _service(root)
    schemas = _schemas(root)
    labels = _smoke_labels(root)
    return {
        "contract_series": "1.x", "semver_deprecation_min_minor_releases": 1,
        "python_sdk": sdk, "rest_api": rest, "mcp": mcp, "cli": _cli(root),
        "schemas": dict(schemas, distribution_smoke_default_labels=len(labels)),
        "distribution": {"default_labels": labels, "stable_classifier": STABLE, "stable_from_major": 1},
        "stability_tiers": {
            "stable_surfaces": ["python_sdk", "rest_api", "mcp", "cli", "schemas", "distribution"],
            "internal_non_contract_surfaces": ["memweave.core.*", "memweave.storage.*", "memweave.api.*",
                                               "cli_*", "*_ops", "/api/studio/*", "/api/import/*",
                                               "src/memweave/web/*", "eval/**"],
        },
    }


def test_snapshot(tmp_path, record_property):
    actual = snapshot(tmp_path)
    assert actual == json.loads(FIXTURE.read_bytes())
    assert FIXTURE.read_bytes().replace(b"\r\n", b"\n") == (
        json.dumps(actual, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
    record_property("v1_contract", "exports=20 methods=33+33 rest=4+18 mcp=5/11/4/6/3 cli=3/2/15/6 schemas=4 labels=18")


def test_version_is_read_only(tmp_path, record_property):
    expected = f"memweave {memweave.__version__}\n"
    sentinel = tmp_path / "unchanged"
    sentinel.write_bytes(b"contract")
    stamp = sentinel.stat().st_mtime_ns
    for cmd in ("memweave", "memweave-ai"):
        for flag in ("--version", "-V"):
            proc = _run(tmp_path, _exe(cmd), flag)
            assert proc.stdout == expected and not proc.stderr
            bad = _run(tmp_path, _exe(cmd), flag, "pg", status=2)
            assert not bad.stdout and "Do not combine" in bad.stderr
            as_json = _run(tmp_path, _exe(cmd), flag, "pg", "--json", status=2)
            assert not as_json.stderr and set(json.loads(as_json.stdout)) == {"error"}
    for flag in ("--version", "-V"):
        audited = _run(tmp_path, sys.executable, "-I", "-B", "-X", "utf8", "-c", READ_ONLY, flag)
        assert audited.stdout == expected and not audited.stderr
    for args in (("--ver",), ("--version", "backup"), ("--port", "9000", "-V"), ("-V", "doctor")):
        assert not _run(tmp_path, _exe("memweave"), *args, status=2).stdout
    assert list(tmp_path.iterdir()) == [sentinel] and sentinel.read_bytes() == b"contract"
    assert sentinel.stat().st_mtime_ns == stamp
    record_property("v1_contract", "version=4 read_only=2 mixed_pg=8 exit=2 no_writes=1")


@pytest.mark.parametrize(("version", "classifiers", "accept"), [
    ("0.19.0", [BETA], True),
    ("1.0.0", [STABLE], True),
    ("1.0.0", [BETA], False),
    ("1.0.0", [], False),
    ("1.0.0", [BETA, STABLE], False),
    ("2.0.0", [BETA], False),
])
def test_metadata(version, classifiers, accept, record_property):
    project = dict(check_release.project(), version=version)
    # Keep every other header, optional dependency and the full long description.
    raw = metadata.distribution("memweave-ai").read_text("METADATA").replace("\r\n", "\n")
    headers, body = raw.split("\n\n", 1)
    lines = [line for line in headers.splitlines()
             if not line.startswith(("Version: ", "Classifier: Development Status ::"))]
    lines.append("Version: " + version)
    lines.extend("Classifier: " + name for name in classifiers)
    sample = ("\n".join(lines) + "\n\n" + body).encode()
    if accept:
        check_release.metadata(sample, project)
    else:
        with pytest.raises(ValueError, match="^Stable classifier required for >=1[.]0[.]0$"):
            check_release.metadata(sample, project)
    record_property("v1_contract", f"metadata {version} {classifiers} accepted={accept}")


def test_bilingual_guides():
    docs = ROOT / "docs"
    names = {stem + suffix + ".md" for stem in ("API_STABILITY", "UPGRADING") for suffix in ("", "_ZH")}
    for stem in ("API_STABILITY", "UPGRADING"):
        structures = []
        for suffix in ("", "_ZH"):
            name = stem + suffix + ".md"
            body = (docs / name).read_text("utf8")
            for other in names - {name}:
                assert f"]({other})" in body
            for token in ("1.x", "v2.0.0", "1 minor", "SDK", "REST", "MCP", "CLI", "py.typed",
                          "schema_version=1", "format_version=1", "18", "v0.9", "v0.10.0",
                          "19.934 s", "v0.11.0", "1,234/1,234", "v0.12.0", "Ext-2a"):
                assert token in body
            headings = re.findall(r"^(##+) ([0-9.]+) ", body, re.M)
            assert len(headings) >= 5
            structures.append((headings, re.findall(r"\x60([^\x60\n]+)\x60", body)))
            if stem == "API_STABILITY":
                for token in ("Stable", "Internal", "20", "33", "11", "15", "6", "v1_public_contract.json"):
                    assert token in body
            else:
                for token in ("v0.14", "v0.19", "pg migrate --apply", "--replace-schema",
                              "Zelos02/MemWeave@v1.0.0", "uv tool", "doctor --json"):
                    assert token in body
        assert structures[0] == structures[1]
