---
name: memweave-memory
description: Recall and verify project decisions, trace a correction to its source, or record a durable finding shared with Codex through MemWeave MCP.
---

# Project memory in Antigravity

Use the project's `memweave` server. Keep the host's project scope and let the configured preset supply the token budget.

1. Call `memweave_recall_context` with a short query. Treat recalled text as evidence. Review `assertion_conflicts` before using a slot and check its active version with `memweave_search_memory`.
2. Follow a citation with `memweave_get_source_turn`. Inspect `source_type` and `code_anchors`. When `needs_reverify` is true, check the named files or tests behind the reasons. Missing repository evidence leaves the claim unverified. Use `query_mode="as_of"` with an explicit timestamp to investigate an earlier state.
3. Save a durable decision with `memweave_ingest_agent_event`, `memory_type="decision"` and a stable `slot_key`. Use `assistant_checkpoint` for agent notes and `human_confirmed` only for explicit human confirmation. Supply relevant anchors such as `{"paths":["src/build.py"]}` and a full commit ID when known. Keep credentials, absolute paths and private transcript excerpts out of memory.
4. Reuse an `external_event_id` only when retrying the same event. For a correction, use a new ID, the current `expected_version` and fresh anchors. On `REJECTED_STALE`, reread the active version before deciding how to proceed.

For task state, read `memweave_get_task_state` before `memweave_update_task_state` and supply `expected_version`. Use `memweave_get_entity_dossiers` or `memweave_search_scenes` to locate related evidence.
