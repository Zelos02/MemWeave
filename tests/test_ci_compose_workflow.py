"""Validate the added Compose job without invoking a remote workflow."""
import ast
from pathlib import Path

import pytest
import yaml


class UniqueKeys(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError("duplicate workflow key")
        return mapping


def test_compose_workflow_security_contract():
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.load((root / ".github/workflows/ci.yml").read_text("utf8"), Loader=UniqueKeys)
    jobs = workflow["jobs"]
    assert {"lint-and-metadata", "test-sqlite", "test-postgres", "docker-smoke"} <= jobs.keys()
    job = jobs["docker-compose-pg-smoke"]
    assert job["name"] == "Docker Compose PG16 + Security Smoke" and job["permissions"] == {"contents": "read"}
    assert "secrets." not in str(job) and "pull_request_target" not in workflow["on"]
    checkout, smoke = job["steps"]
    assert checkout == {"uses": "actions/checkout@v6", "with": {"persist-credentials": "false"}}
    assert "uses" not in smoke
    program = smoke["run"]
    assert "$" + "{{" not in program
    env = smoke["env"]
    assert env["MEMWEAVE_MODE"] == "fake" and env["MEMWEAVE_RATE_LIMIT_RPM"] == "5"
    assert env["MEMWEAVE_MAX_BODY_BYTES"] == "65536"
    for marker in ("set -euo pipefail", "mktemp -d", "MEMWEAVE_TOKENS_HOST_FILE", "trap cleanup EXIT",
                   "docker compose up -d --build", "docker compose down -v", "pg_isready", "SHOW server_version",
                   "vector_dims", "10001", "/readyz", "postgres", "database", "X-Content-Type-Options",
                   "X-Frame-Options", "Content-Security-Policy", "413", "429", "Retry-After", "/metrics",
                   "401", "403", "200", "memweave_auth_rejections_total", "rate_limited", "body_too_large"):
        assert marker in program
    scripts = program.split("python3 - <<'PY'\n")[1:]
    assert len(scripts) == 2
    for block in scripts:
        ast.parse(block.split("\nPY", 1)[0])


def test_duplicate_keys_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        yaml.load("jobs:\n  smoke: 1\n  smoke: 2\n", Loader=UniqueKeys)
