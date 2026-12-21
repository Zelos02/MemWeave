"""Correct a color decision, check the source and replay the first answer."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from memweave import MemWeaveAPIError, MemWeaveClient


def run(db_path):
    with MemWeaveClient.local(db_path) as client:
        chat = dict(client.default_scope, task_id=uuid4().hex, session_id="planning")
        build = dict(chat, session_id="build")
        decision = dict(memory_type="decision", slot_key="pearl_build", source_type="human_confirmed",
                        code_anchors={"paths": ["src/build.py"]})
        first = client.ingest_agent_event(chat, "Pearlmarker uses Coral.", value="Coral", **decision)
        v1 = first["memory"]["version"]
        correction = "Pearlmarker uses Jade."
        second = client.ingest_agent_event(chat, correction, value="Jade", expected_version=v1, **decision)
        v2 = second["memory"]["version"]
        assert (v1, v2) == (1, 2)

        # A second writer still holds v1. Only a stale-version rejection is expected.
        try:
            client.ingest_agent_event(build, "Use Amber.", value="Amber", expected_version=1, **decision)
        except MemWeaveAPIError as error:
            failure = json.loads(error.body["result"]["content"][0]["text"])
            stale = failure["audit"]["action"]
            if stale != "REJECTED_STALE":
                raise
        else:
            raise RuntimeError("A stale edit was accepted")

        now = client.recall_context(build, "Pearlmarker", changed_paths=["src/build.py"])
        warning = "NEEDS_REVERIFY: path_changed:src/build.py"
        assert now["needs_reverify"] and warning in now["context_markdown"]
        assert "Jade" in now["context_markdown"] and "Coral" not in now["context_markdown"]
        turn = client.get_source_turn(build, now["citations"][0]["turn_id"])
        assert turn == second["source_turn"] and turn["content"] == correction

        then = client.recall_context(build, "Pearlmarker", query_mode="as_of", as_of=first["memory"]["valid_from"])
        assert "Coral" in then["context_markdown"] and "Jade" not in json.dumps(then)
        assert all(c["turn_id"] == first["source_turn"]["turn_id"] for c in then["citations"])
        return dict(versions=[v1, v2], stale_write=stale, current=now["context_markdown"],
                    source=turn["content"], as_of=then["context_markdown"])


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
