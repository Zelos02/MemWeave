---
name: memweave-memory
description: Grounded cross-session memory recall, entity dossiers, MemScenes, and task-state auditing via MemWeave MCP v2.
---

# MemWeave Grounded Memory (Claude Code)

Use MemWeave as the source of truth for cross-session decisions, constraints, entity profiles, and task state.

## When to Call Tools

1. **Before planning or multi-file edits** — call `memweave_recall_context` with a focused query and `token_budget: 1800`. This returns a single bounded L0–L3 packet (task state, active memories, entity dossiers, MemScenes, verbatim `turn_id` citations) with **0% obsolete-value leaks**.
2. **For entity summaries or multi-session inventory** — call `memweave_get_entity_dossiers` with `entity_keys` or `query`.
3. **For broad thematic/session recall** — call `memweave_search_scenes` with `query`.
4. **To verify exact wording** — call `memweave_get_source_turn` with a cited `turn_id`.
5. **When locking an architecture decision, constraint, or milestone** — call `memweave_ingest_agent_event` (or `memweave_update_task_state` using `expected_version` from `memweave_get_task_state`).

## Rules
- Never guess overwritten or superseded values; rely on `current` mode unless the user explicitly asks for `history` or `as_of`.
- Always cite `turn_id` when quoting prior decisions or user constraints.
