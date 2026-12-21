"""Export function schemas and run the handlers locally to trace a decision."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from memweave import MemWeaveClient
from memweave.integrations.openai_agents import MemWeaveOpenAIAgentsToolkit


def run(db_path):
    with MemWeaveClient.local(db_path) as client:
        scope = dict(client.default_scope, task_id=uuid4().hex)
        toolkit = MemWeaveOpenAIAgentsToolkit(client, scope)
        specs = {spec.name: spec for spec in toolkit.tool_specs()}
        schemas = [spec.to_openai_tool() for spec in specs.values()]
        write = specs["memweave_ingest_agent_event"].handler
        slot = dict(memory_type="decision", slot_key="archive_format")
        draft = write("Orchid archives use CSV.", value="CSV", **slot)
        text = "Orchid archives use Parquet."
        final = write(text, value="Parquet", expected_version=draft["memory"]["version"], **slot)

        packet = toolkit.dispatch("memweave_recall_context", {"query": "Orchid archives"})
        assert "Parquet" in packet["context_markdown"] and "CSV" not in packet["context_markdown"]
        citation = packet["citations"][0]["turn_id"]
        source = specs["memweave_get_source_turn"].handler(turn_id=citation)
        assert source == final["source_turn"] and source["content"] == text
        return dict(tools=schemas, version=final["memory"]["version"],
                    context=packet["context_markdown"], source=source["content"])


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
            if name == "tools":
                value = ", ".join(item["function"]["name"] for item in value)
            print(name.replace("_", " ").capitalize(), value, sep="  ")
