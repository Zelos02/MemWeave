# MemWeave

MemWeave keeps project decisions across coding agents and traces long conversations back to the original words. Ask why a choice changed, find the source turn, or check what was true at a particular time. Start with SQLite on one machine. PostgreSQL 16 with pgvector is available for shared storage.

![How a correction travels from an agent to a later conversation](https://raw.githubusercontent.com/Zelos02/MemWeave/main/docs/assets/workflow_correction_en.png)

## Connect a project

Use Python 3.11 or newer. Once the distribution is available, choose one installation method. The command is `memweave` and the Python import is `memweave`. The package to install is **memweave-ai**.

```sh
uv tool install "memweave-ai[local-embed]"
```

Or install in a dedicated virtual environment, especially for the Python SDK.

```sh
pip install "memweave-ai[local-embed]"
```

In your project, prepare the optional E5 model (about 135 MB, SHA-256 checked) and preview the setup.

```sh
memweave model download e5
memweave setup --project .
```

Review `data_egress` and the project files before running `memweave setup --project . --apply`. Reload your IDE. Setup picks offline `local-hybrid` when E5 and its dependencies are ready, otherwise `local-fast`. Skip the download and select `--preset local-fast` for keyword search only. Check local settings with `memweave doctor --json`.

For one-off stdio use, point an MCP client at the project with either command. The second needs a prepared E5 cache.

```sh
uvx --from memweave-ai memweave-mcp --project .
uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid
```

To generate a portable uvx registration, preview `memweave setup --project . --launcher uvx` and add `--apply` after review. The IDE needs uvx on PATH. It may fetch packages on launch. Setup checks the installed local interpreter without running uvx.

## Try three prompts

1. Remember the project's color is Coral. Show me the timestamp.
2. Correct that decision to Jade and keep the old version.
3. In a new conversation, tell me the current color. Use `as_of` at the first timestamp to show the old color and its source.

## Embed in Python

```python
from memweave import MemWeaveClient
with MemWeaveClient.local("pearl-demo.sqlite3") as client:
    print(client.recall_context(client.default_scope, "pearlmarker")["context_markdown"])
```

An empty database has no memories yet. The [full example](https://github.com/Zelos02/MemWeave/blob/main/README_EN.md) writes a decision and reads its history.

## Where data goes

- `local-fast` and `local-hybrid` run offline. Runtime model loading uses only verified cached files.
- `query-pro` and `query-pro-bge` can send queries and candidate evidence to the configured chat provider.
- `cognitive-offline` retrieves locally but can send conversation content for consolidation.
- `cognitive-full` and `cognitive-compact` can use the provider for both retrieval and consolidation.

Review the [preset guide](https://github.com/Zelos02/MemWeave/blob/main/docs/LOCAL_PRESETS.md) and [third-party model notices](https://github.com/Zelos02/MemWeave/blob/main/docs/THIRD_PARTY_MODEL_NOTICES.md) before switching. MemWeave is licensed under [Apache-2.0](https://github.com/Zelos02/MemWeave/blob/main/LICENSE).
