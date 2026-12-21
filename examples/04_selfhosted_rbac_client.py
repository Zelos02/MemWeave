"""Exercise a local ASGI server with tenant-scoped tokens and private metrics."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi.testclient import TestClient
from memweave.api.app import create_app
from memweave.cli_model import safe_path
from memweave.config import Settings


def run(db_path):
    path = safe_path(db_path)
    if path.name.lower().startswith(".env"):
        raise ValueError("Use a dedicated demo database")
    tokens = {role: uuid4().hex for role in ("write", "read", "admin")}
    registry = [dict(id=role, role=role, token=token, tenants=["*" if role == "admin" else "team-alpha"])
                for role, token in tokens.items()]
    config = Settings(mode="local", sqlite_path=path, api_tokens=json.dumps(registry))
    scope = dict(user_id="demo", project_id="rollout", task_id=uuid4().hex, session_id="review", agent_id="demo")

    def auth(role):
        return {"Authorization": "Bearer " + tokens[role]}

    def call(role, tool, tenant="team-alpha", **fields):
        arguments = dict(scope, tenant_id=tenant, **fields)
        request = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name=tool, arguments=arguments))
        return client.post("/mcp", headers=auth(role), json=request)

    with TestClient(create_app(config, start_worker=False)) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 200 and ready.json()["status"] == "ready"
        change = dict(content="Atlas rollout uses canaries.", memory_type="decision",
                      slot_key="rollout", value="canaries", expected_version=0)
        write = "memweave_ingest_agent_event"
        recall = "memweave_recall_context"
        saved = call("write", write, **change)
        assert saved.status_code == 200 and not saved.json()["result"]["isError"]
        other = call("write", recall, tenant="team-beta", query="Atlas")
        assert other.status_code == 403 and "Tenant is not authorized" in other.text
        read = call("read", recall, query="Atlas")
        assert read.status_code == 200 and "canaries" in read.text
        denied = call("read", write, **change)
        assert denied.status_code == 403 and denied.json()["error"]["code"] == -32003

        anonymous = client.get("/metrics")
        reader = client.get("/metrics", headers=auth("read"))
        admin = client.get("/metrics", headers=auth("admin"))
        codes = dict(anonymous=anonymous.status_code, read=reader.status_code, admin=admin.status_code)
        assert codes == {"anonymous": 401, "read": 403, "admin": 200}
        samples = [line for line in admin.text.splitlines() if line.startswith(
            ("memweave_ready_status ", "memweave_info{", "memweave_auth_rejections_total{"))]
        assert "memweave_ready_status 1" in samples
        return dict(ready=ready.json()["status"], ready_http=ready.status_code, write=saved.status_code,
                    read=read.status_code, cross_tenant=other.status_code, read_write=denied.status_code,
                    metrics=codes, samples=samples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", type=Path, help="Keep runs in a dedicated SQLite file")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.db_path is None:
        with TemporaryDirectory() as folder:
            result = run(Path(folder) / "example.sqlite3")
    else:
        result = run(args.db_path)
    if args.json:
        print(json.dumps(result))
    else:
        print(__doc__)
        for name, value in result.items():
            if name == "samples":
                value = "\n" + "\n".join(value)
            print(name.replace("_", " ").capitalize(), value, sep="  ")
