# Antigravity and Codex project memory

Save a decision in one client and check its source in the other. Each host starts its own stdio process. Point both at the same project directory and use the same local runtime settings.

## Connect a project

1. [Install MemWeave](../../README_EN.md#three-minutes-zero-api-keys) and make `memweave-mcp` available on both clients' PATH.
2. From the project root, run `memweave init .` to preview the project ID and files. Run `memweave init . --apply` to add the missing entries. It preserves unrelated registrations and rejects conflicting MemWeave entries.
3. Use `.codex/config.toml` in Codex. Import the `memweave` entry from `.antigravity/mcp.json` into Antigravity's MCP settings if the host requires it. The generated files pin the local project path. Keep them private and reload the clients.

For plugin hosts that start in the project root, the bundled [mcp.json](mcp.json) runs `memweave-mcp --project . --agent-id antigravity`. Install the [memory skill](skills/memweave-memory/SKILL.md) with the plugin. Use just one MemWeave registration per host. If the host starts elsewhere, use the generated entry with its fixed project path.

A verified local project service is reused when available. Otherwise both processes open the same SQLite WAL database directly. Neither workflow requires starting a server by hand.

## Check the handoff

Ask Antigravity to record a build decision with `memory_type="decision"`, a stable `slot_key`, its actual `source_type` and `code_anchors` containing project-relative paths. Ask Codex to recall it and follow its turn ID. If a tracked file changes, check `needs_reverify` and its reasons before relying on the decision. From the project root run `memweave decisions --project . --verify`. An `UNKNOWN` result means more evidence is needed.
