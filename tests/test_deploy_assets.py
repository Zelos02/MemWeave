"""Offline analysis. Compose runs only in a synthetic directory with explicit input."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from memweave.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_is_a_minimal_nonroot_venv():
    docker = (ROOT / "Dockerfile").read_text("utf8")
    assert docker.startswith("ARG PYTHON_IMAGE=python:3.13-slim\n")
    build, runtime = docker.split("FROM " + "$" + "{PYTHON_IMAGE} AS runtime")
    for item in ("AS builder", "ARG PIP_EXTRA_ARGS", "python -m venv /opt/venv", "COPY docs/PYPI_README.md",
                 "pyproject.toml", "MANIFEST.in", "build_backend.py", "LICENSE", "COPY src/",
                 "pip install --no-cache-dir", ".[postgres]"):
        assert item in build
    assert all(key not in docker for key in ("curl ", "COPY . ", "ADD ", "tests/", "eval/", "API_KEY"))
    assert runtime.count("COPY ") == 1 and "COPY --from=builder /opt/venv /opt/venv" in runtime
    for item in ("--uid 10001", "--gid 10001", "-o memweave -g memweave /data", "USER memweave", "EXPOSE 8000",
                 "MEMWEAVE_SQLITE_PATH=/data/memweave.db", "PYTHONDONTWRITEBYTECODE=1", "PYTHONUNBUFFERED=1",
                 "HEALTHCHECK", "http://127.0.0.1:8000/readyz", "timeout=3", 'ENTRYPOINT ["memweave"]',
                 'CMD ["--host", "0.0.0.0", "--port", "8000"]'):
        assert item in runtime
    rules = (ROOT / ".dockerignore").read_text("utf8").splitlines()
    assert rules[0] == "**" and rules.index("docs/*") < rules.index("!docs/PYPI_README.md")
    assert {".git", ".github", ".env", ".env.*", ".venv", "venv", "data/", "dist/", "build/", "eval/",
            "tests/", ".codex/", ".pytest_cache/", ".ruff_cache/", "**/*.py[cod]", "**/__pycache__/",
            "**/*.db*", "**/*.sqlite*"} <= set(rules)


def test_configuration_and_secrets():
    tokens = ROOT / "deploy/tokens.example.json"
    table = json.loads(tokens.read_bytes())
    registry = Settings(api_tokens_file=tokens).token_registry
    assert registry.enabled and {t["role"] for t in table} == {"admin", "read", "write"}
    assert all(t["token"].startswith("REPLACE_WITH_") and registry.authenticate(t["token"]) is None for t in table)
    config = (ROOT / "deploy/.env.docker.example").read_text("utf8")
    assert "# docker run " in config and "127.0.0.1:8000:8000" in config
    values = dict(line.split("=", 1) for line in config.splitlines() if line and not line.startswith("#"))
    assert not values["MEMWEAVE_PG_PASSWORD"] and values["MEMWEAVE_PORT"] == "8000"
    assert values["MEMWEAVE_IMAGE"] == "ghcr.io/zelos02/memweave:latest"
    assert "ghcr.io/zelos02/memweave:0.14.1" in config and "memweave:local" in config
    assert values["MEMWEAVE_MODE"] == "openai" and values["MEMWEAVE_TOKENS_HOST_FILE"].endswith("tokens.example.json")
    for group in ("CHAT", "EMBEDDING", "CONSOLIDATION"):
        assert all(not values[group + "_" + name] for name in ("MODEL", "API_KEY", "BASE_URL"))
    init = (ROOT / "deploy/init-postgres.sql").read_text("utf8")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in init and "NOSUPERUSER" in init
    assert "ALTER ROLE postgres PASSWORD NULL" in init
    runbook = (ROOT / "deploy/OPERATIONS.md").read_text("utf8")
    assert all(item in runbook for item in (values["MEMWEAVE_IMAGE"], "MEMWEAVE_IMAGE",
               "ghcr.io/zelos02/memweave:0.14.1", "docker compose pull && docker compose up -d --no-build",
               "docker compose build memweave"))
    assert all(s in runbook for s in ("pg_dump", "pg_restore", "--single-transaction", "mw_drill"))


@pytest.mark.parametrize("image", [None, "memweave:local"], ids=["default", "override"])
def test_compose_config(tmp_path, record_property, image):
    name = "docker-compose.yml"
    shutil.copyfile(ROOT / name, tmp_path / name)
    (tmp_path / "deploy").mkdir()
    for asset in ("tokens.example.json", "init-postgres.sql"):
        shutil.copyfile(ROOT / "deploy" / asset, tmp_path / "deploy" / asset)
    (tmp_path / "empty.conf").write_bytes(b"")
    raw = yaml.safe_load((tmp_path / name).read_text("utf8"))
    assert raw["services"]["postgres"]["environment"]["POSTGRES_PASSWORD"].startswith(
        "$" + "{MEMWEAVE_PG_PASSWORD:?")
    assert raw["services"]["memweave"]["build"] == "."
    assert raw["services"]["memweave"]["image"] == "${MEMWEAVE_IMAGE:-ghcr.io/zelos02/memweave:latest}"
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "HOME", "USERPROFILE", "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA",
        "PROGRAMFILES", "PROGRAMDATA", "COMSPEC", "SYSTEMDRIVE", "PATHEXT"}}
    env.update(COMPOSE_DISABLE_ENV_FILE="1", MEMWEAVE_PG_PASSWORD="fixture-only:/@?pass")
    if image:
        env["MEMWEAVE_IMAGE"] = image
    result = subprocess.run(["docker", "compose", "--env-file", "empty.conf", "-f", name, "config", "--format", "json"],
                            cwd=tmp_path, env=env, capture_output=True, check=True, timeout=45)
    config = json.loads(result.stdout)
    assert set(config["services"]) == {"memweave", "postgres"}
    pg, app = (config["services"][k] for k in ("postgres", "memweave"))
    assert app["image"] == (image or "ghcr.io/zelos02/memweave:latest")
    assert Path(app["build"]["context"]).resolve() == tmp_path.resolve()
    record_property("compose_image", app["image"])
    assert pg["image"] == "pgvector/pgvector:pg16-bookworm" and not pg.get("ports")
    assert "pg_isready" in pg["healthcheck"]["test"] and config["networks"]["database"]["internal"]
    assert pg["environment"]["POSTGRES_PASSWORD"] == env["MEMWEAVE_PG_PASSWORD"]
    assert set(config["volumes"]) == {"memweave_app_data", "memweave_pg_data"}
    assert any(p["target"] == "/var/lib/postgresql/data" and p["type"] == "volume" for p in pg["volumes"])
    assert app["read_only"] and app["cap_drop"] == ["ALL"] and app["tmpfs"] == ["/tmp"]
    assert app["security_opt"] == ["no-new-privileges:true"]
    assert app["depends_on"]["postgres"]["condition"] == "service_healthy"
    port, = app["ports"]
    assert port["host_ip"] == "127.0.0.1" and str(port["published"]) == "8000" and port["target"] == 8000
    values = app["environment"]
    assert values["MEMWEAVE_MODE"] == "openai" and values["MEMWEAVE_VECTOR_BACKEND"] == "pgvector"
    assert "user=memweave" in values["MEMWEAVE_POSTGRES_DSN"] and values["PGPASSWORD"] == env["MEMWEAVE_PG_PASSWORD"]
    secret, = [p for p in app["volumes"] if p["type"] == "bind"]
    assert secret["source"].endswith("tokens.example.json") and secret["read_only"]
    assert secret["target"] == values["MEMWEAVE_API_TOKENS_FILE"] == "/run/secrets/memweave_tokens.json"
    assert "/readyz" in str(app["healthcheck"]["test"])
    record_property("compose_config_exit", result.returncode)
