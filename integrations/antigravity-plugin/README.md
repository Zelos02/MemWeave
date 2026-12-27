# Antigravity and Codex project memory

Save a decision in one client and check its source in the other. Each host starts its own stdio process. Point both at the same project directory and use the same local runtime settings.

## Connect a project

Install [MemWeave from PyPI](https://pypi.org/project/memweave-ai/) with `uv tool install "memweave-ai[local-embed]"` or run `pip install "memweave-ai[local-embed]"` in a dedicated environment. In the project, optionally prepare E5 with `memweave model download e5`. Preview `memweave setup --project .`, review `data_egress` and add `--apply` to connect both clients. To generate a uvx registration, add `--launcher uvx` to both commands. Both IDEs must find uvx on PATH and uvx may download packages on launch.

1. [Install MemWeave](../../README_EN.md#option-1--do-it-yourself-three-commands-zero-clone) and select Codex and Antigravity. The wizard recommends offline E5 retrieval when ready and falls back to BM25. If it already wrote your registrations, skip step 2.
2. From the project root, run `memweave init .` to preview the project ID and files. Run `memweave init . --apply` to add the missing entries. It preserves unrelated registrations and rejects conflicting MemWeave entries.
3. Use `.codex/config.toml` in Codex. Import the `memweave` entry from `.antigravity/mcp.json` into Antigravity's MCP settings if the host requires it. The generated files pin the local project path. Keep them private and reload the clients.

For plugin hosts that start in the project root, the bundled [mcp.json](mcp.json) runs `memweave-mcp --project . --agent-id antigravity`. Install the [memory skill](skills/memweave-memory/SKILL.md) with the plugin. Use just one MemWeave registration per host. If the host starts elsewhere, use the generated entry with its fixed project path.

The bundled template needs `memweave-mcp` on PATH. Generated registrations pin the executable by default. Both the template and a manual `init` without a preset use BM25. To change both clients after preparing E5, preview `memweave setup --project . --preset local-hybrid --replace`, then add `--apply` and reload both clients.

Only a compatible, verified offline daemon can be reused. Stop an incompatible daemon before switching. With no running service, both processes open the same SQLite WAL database directly. No manual server startup is needed.

## Check the handoff

Ask Antigravity to record a build decision with `memory_type="decision"`, a stable `slot_key`, its actual `source_type` and `code_anchors` containing project-relative paths. Ask Codex to recall it and follow its turn ID. If a tracked file changes, check `needs_reverify` and its reasons before relying on the decision. From the project root run `memweave decisions --project . --verify`. An `UNKNOWN` result means more evidence is needed.
