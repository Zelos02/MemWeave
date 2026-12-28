# MemWeave API stability in 1.x

[简体中文](API_STABILITY_ZH.md) · [Upgrade guide](UPGRADING.md) · [中文版升级指南](UPGRADING_ZH.md)

## 1. Versioning and deprecation

This commitment takes effect with `v1.0.0`. A patch fixes defects within a contract. A minor release may add compatible behavior. A major release can introduce documented breaking changes. For `1.x`, announce a deprecation in the changelog, identify the replacement and show how to migrate. Allow at least one full minor cycle (`1 minor`) to migrate and keep the old behavior throughout 1.x. The first permitted removal is `v2.0.0`.

## 2. Tier 1 · Stable

| Surface | What clients can rely on |
| --- | --- |
| Python SDK | 20 exports, 33 public methods per client, signatures, `py.typed` |
| REST | 4 probes and protocol routes, 18 versioned endpoints, access and error semantics |
| MCP | 5 protocol versions, 11 tools, 4 resources, 6 templates, 3 prompts |
| CLI | 3 entry points, 2 version flags, 15 commands, 6 first-level PG commands |
| Persistence | 2 JSON schemas and 2 archive formats, forward migration on both stores |
| Distribution | 18 ordered default labels, package contents and release checks |

### 2.1 Python SDK

Import from `memweave`. The exported entry points are `MemWeaveClient`, `AsyncMemWeaveClient`, `Scope`, `MemWeaveAPIError` and `__version__`. Both clients expose a synchronous `local` factory. Use `close` or `aclose` for the corresponding client. `chat_stream` returns a synchronous or asynchronous stream. Parameter names, order, kinds, defaults and annotations are recorded in the snapshot.

The 15 result types are listed below.

`ChatReply`, `HealthStatus`, `IndexResult`, `IngestEventResult`, `MCPPromptList`, `MCPPromptResult`, `MCPResourceList`, `MCPResourceResult`, `MCPResourceTemplateList`, `ReadinessStatus`, `RecallContextResult`, `SessionSummaryResult`, `StrategyComparison`, `TaskStateResult`, `TurnList`.

### 2.2 REST

`GET /healthz` checks liveness. `GET /readyz` returns 503 when unavailable. `GET /metrics` exposes metrics under the configured access policy. `POST /mcp` handles JSON-RPC. Use the following methods relative to `/api/v1/`.

| Method | Relative paths |
| --- | --- |
| GET | `profiles`, `tasks/{task_id}/history`, `turns`, `turns/{turn_id}`, `sessions/summary`, `tool-results/{result_id}`, `admin/consolidation-status`, `eval/latest` |
| PATCH | `tasks/{task_id}/state` |
| POST | `chat/stream`, `memories`, `memories/search`, `context/relations`, `context/compare`, `admin/rebuild-vector-index`, `admin/consolidate`, `admin/compact`, `admin/demo` |

When authentication is enabled, send `Authorization: Bearer` with the configured token. Check 401 for missing or invalid credentials and 403 for denied roles, tenants or origins. Typical responses include 200 for success, 404 for missing resources, 409 for conflicts, 413 for oversized bodies, 422 for validation errors and 429 for rate or concurrency limits. Observe `Retry-After` when present. Reconcile writes before replaying them.

### 2.3 MCP

Use `server/discover` for `2026-07-28` and `initialize` for `2025-11-25`, `2025-06-18`, `2025-03-26` or `2024-11-05`. Read the required inputs in `tools/list` for the active scope. A bound project can supply default scope fields.

| Tools | Result |
| --- | --- |
| `memweave_search_memory`, `memweave_search_turns`, `memweave_get_source_turn` | Visible memories, matching turns and original source |
| `memweave_get_task_state`, `memweave_update_task_state`, `memweave_get_task_history` | Versioned state, conditional write and audit trail |
| `memweave_ingest_agent_event`, `memweave_recall_context` | Recorded event with source, context with citations |
| `memweave_get_entity_dossiers`, `memweave_search_scenes`, `memweave_analyze_context_relations` | Entity summaries, scenes and evidence relationships |

With a valid default scope, read `memweave://decisions/current`, `memweave://decisions/stale`, `memweave://task/state` and `memweave://project/overview`. Templates provide those four scoped routes and two source-turn forms. Prompts are `reverify-stale`, `decision-review` and `session-handoff`.

### 2.4 CLI

`memweave` and `memweave-ai` accept `--version` or `-V` alone. Each prints one line, `memweave <version>`, and exits with 0. `memweave-mcp` serves MCP over stdio.

Top-level commands

`doctor`, `init`, `setup`, `decisions`, `studio`, `model`, `hook`, `sync`, `import`, `backup`, `restore`, `gc`, `redact`, `projects`, `pg`.

The `pg` group contains `status`, `migrate`, `backup`, `restore`, `gc` and `redact`. Verification is nested under `pg backup verify`. `--vacuum` is an option for PG garbage collection and redaction.

| Exit | Interpretation |
| --- | --- |
| 0 | Success, including `sync diff` with differences. Hooks can fail open and return `unavailable`. |
| 1 | `sync check` policy failure, `sync import` or `import` conflict. |
| 2 | Invalid arguments, denied PG access, damaged archives or mixed `--version pg`. |

Use `--json` where supported. Inspect both the exit code and the command-specific fields such as `status`, `counts` or `error`. Keep server options separate from maintenance commands.

### 2.5 Persistence and distribution

`.memweave/decisions.lock.json` stores `decisions` and `projects.json` stores `projects`. Both use `schema_version=1`. SQLite and PostgreSQL 16 archives use `format_version=1` with `backend` set to `sqlite` or `postgres` respectively. Archive format and database migration numbers are independent. Supported upgrades preserve older data. Readers reject unknown future formats before writing.

The wheel and sdist include the empty marker. `scripts/check_release.py` requires the Production/Stable classifier and rejects Beta from major version 1 onward. `scripts/smoke_distribution.py` emits the ordered 18-label JSON array by default. The additional checks under `--details` may grow.

## 3. Tier 2 · Internal

Implementation modules `memweave.core.*`, `memweave.storage.*`, `memweave.api.*`, `cli_*` and `*_ops` may be reorganized within 1.x. Studio and import routes under `/api/studio/*` and `/api/import/*` stay outside public OpenAPI. Private daemon writes, `src/memweave/web/*`, tuning variables and `eval/**` can evolve. Integrate through the stable surfaces above.

## 4. How changes are checked

CI compares [the snapshot](../tests/fixtures/v1_public_contract.json) with live interfaces. [Contract tests](../tests/test_v1_public_contract.py) run alongside offline and PG16 recovery tests. Review any difference against the compatibility rules before changing the snapshot.

## 5. Historical measurements

The [changelog](../CHANGELOG.md) and [benchmark notes](BENCHMARKS_CODING_EXT2.md) attribute the long-conversation blind evaluation to `v0.9`. The `v0.10.0` offline setup time of `19.934 s` excluded dependency downloads. In `v0.11.0` M1, local-embed and PG16 each passed `1,234/1,234` tests. The `v0.12.0` code benchmark was `Ext-2a`. These measurements retain their original versions.
