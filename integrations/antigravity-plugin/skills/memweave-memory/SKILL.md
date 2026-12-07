---
name: memweave-memory
description: Grounded cross-session memory recall, entity dossiers, MemScenes, and task-state auditing through MemWeave MCP v2. Use before cross-session planning, debugging, or recording durable project decisions.
---

# MemWeave Grounded Memory (Antigravity)

Use the `memweave` MCP server for deterministic, verifiable cross-session memory.

## Core Workflow

1. **One-Call Recall**: Invoke `memweave_recall_context` with a concise query and `token_budget: 1800` to retrieve a bounded L0–L3 context packet (task state, active memories, entity dossiers, complementary MemScenes, verbatim `turn_id` citations).
2. **Deep Provenance**:
   - Call `memweave_get_entity_dossiers` for grounded per-entity summaries.
   - Call `memweave_search_scenes` for cross-session thematic capsules.
   - Call `memweave_get_source_turn` to verify verbatim original wording.
3. **Authoritative Updates**:
   - Call `memweave_get_task_state` then `memweave_update_task_state` (with `expected_version`) when updating task slots so stale values are cleanly superseded.
   - Call `memweave_ingest_agent_event` to record durable engineering decisions or findings verbatim.
