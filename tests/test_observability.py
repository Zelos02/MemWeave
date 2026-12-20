"""Readiness and bounded Prometheus exposition, with real transaction boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import re
import threading

import pytest
from fastapi.testclient import TestClient

from memweave import __version__
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.observability import Metrics
from test_auth_rbac import TABLE, auth, frame, ops_app  # noqa: F401
from test_storage_contract import pg_authority  # noqa: F401


def test_readiness_real_transaction_failure_and_close(ops_app, monkeypatch, record_property):
    client = ops_app
    repo = client.app.state.repo
    assert repo is client.app.state.memory.repo
    backend = client.app.state.metrics.backend
    connect = repo._connection
    observations = []

    @contextmanager
    def observed(*, write):
        with connect(write=write) as conn:
            observations.append((write, threading.get_ident()))
            if backend == "postgres":
                assert next(iter(conn.execute("SHOW transaction_read_only").fetchone().values())) == "on"
            else:
                assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            yield conn

    monkeypatch.setattr(repo, "_connection", observed)
    assert client.get("/healthz").json() == {"status": "ok"} and not observations
    result = client.get("/readyz")
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert len(observations) == 1 and observations[0][0] is False
    assert observations[0][1] != threading.get_ident()
    info = result.json()
    assert info["backend"] == backend and info["status"] == "ready" and info["checks"] == {"database": "ok"}
    assert info["latency_ms"] >= 0 and round(info["latency_ms"], 2) == info["latency_ms"]
    assert "memweave_ready_status 1\n" in client.get("/metrics", headers=auth("operator")).text
    monkeypatch.setattr(repo, "_connection", connect)
    with monkeypatch.context() as patch:
        if backend == "postgres":
            # Local, nonexistent database on the real server. No external hosts.
            from psycopg.conninfo import make_conninfo

            patch.setattr(repo, "dsn", make_conninfo(repo.dsn, dbname="absent_readiness_fixture"))
        else:
            patch.setattr(repo, "path", repo.path.with_name("absent_readiness_fixture"))
        failure = client.get("/readyz")
        body = failure.json()
        assert failure.status_code == 503 and body["status"] == "not_ready" and body["checks"] == {"database": "error"}
        assert set(body) == {"status", "backend", "checks", "latency_ms"}
        assert all(word not in failure.text for word in ("absent_readiness", "127.0.0.1", "://", "Traceback"))
        assert "memweave_ready_status 0\n" in client.get("/metrics", headers=auth("operator")).text
    assert client.get("/readyz").status_code == 200
    repo.close()
    assert client.get("/readyz").status_code == 503 and client.get("/healthz").status_code == 200
    record_property("ready_" + backend, "200,503,200,503")


def test_metrics_permissions_and_bounded_labels(ops_app, record_property):
    client = ops_app
    denied = client.get("/metrics")
    assert denied.status_code == 401 and denied.headers["www-authenticate"] == "Bearer"
    for role in ("reader", "writer"):
        assert client.get("/metrics", headers=auth(role)).status_code == 403
    assert client.get("/metrics", headers=auth("legacy")).status_code == 200
    assert client.get("/readyz").status_code == 200
    marker = "private-task-x98"
    assert client.get("/no-such-route/" + marker).status_code == 404
    assert client.get("/api/v1/tasks/" + marker + "/history?q=" + marker, headers=auth("reader")).status_code == 422
    for tool, tenant, status in (("memweave_get_task_state", "red", 200), ("memweave_get_task_state", "blue", 403),
                                 ("memweave_ingest_agent_event", "red", 403), (marker, "red", 200)):
        reply = client.post("/mcp", json=frame(tool, tenant), headers=auth("reader"))
        assert reply.status_code == status
    assert client.post("/mcp", headers=dict(auth("reader"), Origin="null"), json={}).status_code == 403
    reply = client.get("/metrics", headers=auth("operator"))
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    assert reply.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    text = reply.text
    assert text.endswith("\n") and all(value not in text for value in (
        marker, "tenant_id", "fixture-", "Authorization", "127.0.0.1", "red-specific", str(Path.cwd())))
    assert 'route="/api/v1/tasks/{task_id}/history"' in text and 'route="unmatched"' in text
    assert 'memweave_mcp_calls_total{tool="unknown",status="error"} 1' in text
    assert 'memweave_mcp_calls_total{tool="memweave_ingest_agent_event",status="denied"} 1' in text
    assert f'memweave_info{{version="{__version__}"' in text
    for reason, number in (("missing_or_invalid_token", 1), ("insufficient_role", 3),
                           ("tenant_denied", 1), ("invalid_origin", 1)):
        assert f'memweave_auth_rejections_total{{reason="{reason}"}} {number}\n' in text
    check_prometheus(text)
    record_property("metrics_access", "401,403,403,200")


def check_prometheus(text):
    families = {"info": "gauge", "uptime_seconds": "gauge", "ready_status": "gauge",
                "http_requests_total": "counter", "http_request_duration_seconds": "histogram",
                "mcp_calls_total": "counter", "auth_rejections_total": "counter"}
    for name, kind in families.items():
        assert text.count("# HELP memweave_" + name + " ") == 1
        assert text.count(f"# TYPE memweave_{name} {kind}\n") == 1
    samples = {}
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        key, value = line.rsplit(" ", 1)
        assert re.fullmatch(r'memweave_[a-z_]+(?:\{[a-z_]+="[^"]*"(?:,[a-z_]+="[^"]*")*\})?', key)
        assert key not in samples and float(value) >= 0
        samples[key] = float(value)
    prefix = "memweave_http_request_duration_seconds"
    for route in set(re.findall(r'route="([^"]+)"', text)):
        label = f'route="{route}"'
        buckets = [n for k, n in samples.items() if k.startswith(prefix + "_bucket{" + label + ",")]
        assert len(buckets) == 12 and buckets == sorted(buckets)
        assert buckets[-1] == samples[prefix + "_count{" + label + "}"]
        assert samples[prefix + "_sum{" + label + "}"] >= 0


@pytest.mark.parametrize("tokens,public", [(None, False), (TABLE, True)])
def test_public_scraping_is_explicit(tmp_path, tokens, public):
    values = dict(MEMWEAVE_MODE="local", MEMWEAVE_SQLITE_PATH=str(tmp_path / "local.db"),
                  MEMWEAVE_METRICS_PUBLIC=str(public))
    if tokens:
        values["MEMWEAVE_API_TOKENS"] = tokens
    with TestClient(create_app(Settings.from_mapping(values))) as client:
        assert client.get("/metrics").status_code == 200
        assert client.get("/api/v1/profiles").status_code == (401 if tokens else 200)
        client.app.state.memory.hybrid_status = "lexical_until_indexed"
        assert client.get("/readyz").json()["local_hybrid"] == "lexical_until_indexed"
        client.app.state.memory.hybrid_status = "sensitive-diagnostic"
        assert "sensitive" not in client.get("/readyz").text
    with pytest.raises(ValueError):
        Settings.from_mapping({"MEMWEAVE_METRICS_PUBLIC": "perhaps"})


def test_counter_lock_and_cardinality():
    metrics = Metrics(Settings(), ["/readyz"], [])

    def record(i):
        metrics.request(str(i), "/path/" + str(i), 403, 0.012)
        metrics.call(str(i), "error")
        metrics.reject("invalid_origin")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(record, range(512)))
    text = metrics.render()
    check_prometheus(text)
    assert 'memweave_http_requests_total{method="OTHER",route="unmatched",status_class="4xx"} 512\n' in text
    assert 'memweave_mcp_calls_total{tool="unknown",status="error"} 512\n' in text
