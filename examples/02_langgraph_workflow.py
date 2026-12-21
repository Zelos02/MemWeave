"""Hand a revised rollout plan from a planning node to an execution node."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from memweave import MemWeaveClient
from memweave.integrations.langgraph import MemWeaveLangGraphMemory


def plan(memory):
    slot = dict(memory_type="decision", slot_key="rollout_region")
    first = memory.remember("Atlas rollout targets Dublin.", value="Dublin", **slot)
    latest = memory.remember("Atlas rollout targets Lisbon.", value="Lisbon",
                             expected_version=first["memory"]["version"], **slot)
    memory.as_ingest_node()({"memory_event": "Atlas rollout requires a snapshot."})
    return latest["memory"]["version"]


def execute(memory, expected_version):
    state = memory.as_recall_node()({"query": "Atlas rollout"})
    context = state["memory_context"]
    assert "Lisbon" in context and "snapshot" in context and "Dublin" not in context
    # Recheck the active version before using the plan in another session.
    rows = memory.client.search_memories(memory.default_scope, "", slot_key="rollout_region")["memories"]
    active, = rows
    if active["version"] != expected_version or active["value"] != "Lisbon":
        raise RuntimeError("The plan changed during handoff")
    return dict(session=memory.default_scope["session_id"], version=active["version"],
                region=active["value"], context=context)


def run(db_path):
    with MemWeaveClient.local(db_path) as client:
        scope = dict(client.default_scope, task_id=uuid4().hex, session_id="plan")
        version = plan(MemWeaveLangGraphMemory(client, scope))
        executor = MemWeaveLangGraphMemory(client, dict(scope, session_id="execute"))
        return dict(planned_in=scope["session_id"], **execute(executor, version))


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
            print(name.replace("_", " ").capitalize(), value, sep="  ")
