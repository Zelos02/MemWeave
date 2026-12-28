# MemWeave

**A local-first memory engine for both coding agents and long-horizon conversations.**

Tired of coding agents reverting to superseded plans after you open a new session—or chatbots hallucinating details 80 turns into a conversation with no proof? MemWeave keeps **versioned decision chains** and **append-only verbatim turns** in one local SQLite transaction (with PostgreSQL 16 + pgvector available for shared deployments). Trace any claim back to its source turn, time-travel with `as_of`, and flag stale code decisions automatically when anchored files change.

![Coral to Jade decision correction, concurrency guard and as_of audit](https://raw.githubusercontent.com/Zelos02/MemWeave/main/docs/assets/workflow_correction_en.png)

## Why Developers Pick MemWeave

- **Coding agents stay aligned across IDEs & harnesses**: Share one isolated project store across Codex, Antigravity, Cursor, Claude Code, WorkBuddy, VS Code (Copilot), OpenCode, Gemini CLI, and snippet-only Windsurf, Cline, DeepSeek Harness (`dsh`), and WPS Comate (`wps-comate` / `comate`, with standalone dual-mode offline skill packaging across all 5 built-in profiles and optional `local-hybrid` container overlay in `v0.15.4`). Superseded choices stay hidden in `current` view, and changed files surface `NEEDS_REVERIFY`.
- **MCP Resources & Prompts (`v0.15.1`)**: Expose 4 static read-only `memweave://` resources (`decisions/current`, `decisions/stale`, `task/state`, `project/overview`), 6 scoped URI templates (`memweave://turns/{turn_id}` and `memweave://scopes/{tenant_id}/{user_id}/{project_id}/{task_id}/...`), and 3 stateless deterministic prompt workflows (`reverify-stale`, `decision-review`, `session-handoff`) across both stdio and Streamable HTTP—with four-dimension project scope locking, real Git `NEEDS_REVERIFY` detection, and `read`-role multi-tenant RBAC.
- **Automatic memory loop (`memweave hook` & `--with-automation`)**: Built-in `memweave hook session-start`, `stop`, and `git-status` run zero-clone, zero-port over the shared SQLite ledger (WAL-safe read-only recall with `NEEDS_REVERIFY` alerts, strict structured `memweave-checkpoint` idempotent writes, and secret guards). Add `--with-automation` (or opt in during `memweave setup`) to generate standalone client rules and non-destructive JSON hooks without touching existing `CLAUDE.md` or `AGENTS.md`.
- **Long conversations stay verifiable**: Every turn is stored verbatim. Jump from any recalled fact straight back to the original wording or replay any earlier point in time with `as_of`.
- **Git-tracked team decisions (`memweave sync`), PR/CI staleness gate (`memweave sync check`, `v0.16.0`) & cold-start importer (`memweave import`, `v0.15.5`)**: Bootstrap existing repositories offline from ADR Markdown, `CLAUDE.md`/`AGENTS.md` sectioned notes, or structured JSONL via `memweave import` (default read-only `--dry-run` preview with zero-echo secret/path/length guards, fail-closed `--skip-blocked` and `--on-conflict fail|skip|overwrite`, idempotent `external_event_id`, automatic in-repo relative `code_anchors`, and atomic offline or authenticated loopback daemon writes). Export `human_confirmed` slotted decisions and retracted tombstones into a deterministic `.memweave/decisions.lock.json` (plus optional read-only `--markdown` view) with fail-closed secret/path guards—keeping private raw turns and `assistant_checkpoint` notes strictly local. Preview and apply idempotent imports with `--strategy fail|keep-local|prefer-git`, get lightweight `SessionStart` drift reminders, and run zero-database PR/CI staleness gating via `memweave sync check` (`--base`/`--changed-file`, `--fail-on none|stale|unknown`, `--check-markdown`, stdout-only `text|json|markdown|sarif` 2.1.0 output, plus official `action.yml` Composite Action and read-only `.github/workflows/sync-check.yml` Reusable Workflow).
- **Safe single- & multi-repo decision workbench (`memweave studio` + `memweave projects`, `v0.15.0`)**: Strictly read-only by default (in-memory WAL prefix replay, zero write locks, `405` on writes, zero-CDN offline UI) with 4 tabs—active decisions & Git `NEEDS_REVERIFY` staleness (plus a collapsible read-only `.memweave/decisions.lock.json` team diff bar), `as_of` timeline & knowledge, cross-session full-text search, and `doctor` redacted Markdown/JSON export. Pass `memweave studio --project . --allow-write` to unlock same-origin memory-CSRF-protected one-click clean-HEAD reverify, optimistic-lock edits, and `memweave sync`-compatible `RETRACT` tombstones. Manage multiple repositories from a private local registry (`memweave projects add|list|status|remove`, auto-registered fail-open on `init`/`setup --apply` with read-only discovery of legacy local databases) and launch a physically read-only multi-repo overview with cross-repo search and fault isolation via `memweave studio --all` or `memweave studio --projects DIR1 DIR2`.
- **Production self-hosting, `v1.0.0` stability contract, PostgreSQL 16 operations CLI & hardening, leaner installs, SDK parity & cross-platform CI (`v0.14.x`–`v1.0.0`)**: Ships a frozen `1.x` Production/Stable contract across the 20-symbol Python SDK (with PEP 561 `py.typed`), REST `/api/v1/*`, MCP tools/resources/templates/prompts, CLI (`memweave --version` plus 15 top-level and 6 `pg` primary subcommands), and `v1` persistence/archive schemas; run zero-dependency SQLite online hot backups and dry-run restores (`memweave backup`, `backup verify`, `restore --dry-run` / `--force` with `.pre-restore` rollback snapshots and active-daemon guards), provenance-preserving garbage collection (`memweave gc --older-than 90d` / `--vacuum-only`, defaulting to read-only preview with automatic pre-GC backups and zero deletion of decision/audit history), and zero-echo compliance redaction (`memweave redact --match-file -` / `--turn-id` / `--regex`, scrubbing 9 text tables and 5 FTS5 indexes, deleting affected `sqlite-vec` rows, running `VACUUM` + WAL truncation for zero raw-byte residue without creating unmasked backups by default, and warning read-only when `.memweave/decisions.lock.json` is affected); operate production PostgreSQL 16 + `pgvector` through the dedicated `memweave pg` CLI (`v0.19.0`: read-only `pg status`, standalone idempotent `pg migrate`, zero-binary portable logical `pg backup` / offline `pg backup verify` / transactional `pg restore` with `IDENTITY` sequence resets and `--replace-schema` preserving non-MemWeave tables, plus multi-tenant provenance-safe `pg gc` and 9-table `pg redact` with dual maintenance + worker-lease locks, explicit schema-qualified access preventing `public` fallback, and zero DSN or secret echo); install lean without `qdrant-client` by default (`v0.18.0` moves Qdrant to optional `memweave-ai[qdrant]` with a built-in thread-safe `InMemoryVectorStore` fallback for offline `fake` mode), use full sync and async Python SDK parity (`AsyncMemWeaveClient.local()`, MCP Resources/Prompts, exported `TypedDict` responses, and opt-in idempotent read `max_retries`), authenticate the `:8000` web workbench via memory-only Bearer tokens (never persisted to storage or cookies), and ship production PostgreSQL 16 (`memweave-ai[postgres]` with `psycopg[binary,pool]` connection pooling + built-in fallback, versioned `schema_migrations`, lossless partial expression HNSW `pgvector` indexing via `MEMWEAVE_PGVECTOR_DIM` with `hnsw.iterative_scan`, multi-replica advisory leader leases for `ConsolidationWorker`, schema-checking `/readyz`, and explicit read-only `memweave doctor --probe-db`); harden the HTTP surface with default security headers & Studio CSP, streaming body limits (`MEMWEAVE_MAX_BODY_BYTES`, preserving self-bounded local loopback routes), optional token-bucket rate limiting (`MEMWEAVE_RATE_LIMIT_RPM`), heavy-endpoint concurrency caps (`MEMWEAVE_MAX_CONCURRENT_REQUESTS`), strict `MEMWEAVE_CORS_ORIGINS` allowlists, and stateless multi-tenant RBAC (`read` / `write` / `admin` + per-token `tenants` via `MEMWEAVE_API_TOKENS` or `MEMWEAVE_API_TOKENS_FILE`, backward-compatible with `MEMWEAVE_API_KEY`) across REST and MCP; monitor via `/readyz` and zero-dep Prometheus `/metrics`; deploy with prebuilt multi-arch `ghcr.io/zelos02/memweave` images (`linux/amd64`, `linux/arm64`), the non-root `Dockerfile`, PG16 + `pgvector` `docker-compose.yml`, and `deploy/OPERATIONS.md`.
- **Offline by default, transparent on egress**: Run local BM25 or local CPU E5 semantic search (`local-hybrid`, with monotonic empty-context rescue and unused-budget semantic backfill in v0.12.1) at zero API cost. Inspect `data_egress` before enabling any cloud preset.

## Track A: Connect a Coding Agent in 3 Commands

Requires Python 3.11+. Install the **`memweave-ai`** package (the CLI command and Python import remain `memweave`):

```sh
uv tool install "memweave-ai[local-embed]"
```

Using pip instead? Install inside a dedicated virtual environment with:

```sh
pip install "memweave-ai[local-embed]"
```

Then in your target project, prepare the optional E5 model and preview the setup:

```sh
memweave model download e5
memweave setup --project .
```

1. **Optional E5 download**: `memweave model download e5` asks before fetching about 135 MB with SHA-256 verification. Skip it and pass `--preset local-fast` for zero-model keyword search.
2. **Preview, then apply**: `memweave setup --project .` previews `data_egress` and target files without writing. Review the plan, then run `memweave setup --project . --apply` and reload your IDE. Setup selects offline `local-hybrid` when E5 and its dependencies are ready, otherwise `local-fast`. Verify settings anytime with `memweave doctor --json`.

**Prefer a one-off `uvx` launch?** Point your MCP client at the project with either command (the second requires a cached E5 model):

```sh
uvx --from memweave-ai memweave-mcp --project .
uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid
```

To generate a portable `uvx` registration, preview `memweave setup --project . --launcher uvx` and add `--apply` after review (your IDE needs `uvx` on PATH; setup validates locally without running `uvx`).

### Verify in 30 Seconds (3 Prompts)

1. Remember the project's color is Coral. Show me the timestamp.
2. Correct that decision to Jade and keep the old version.
3. In a new conversation, tell me the current color. Use `as_of` at the first timestamp to show the old color and its source.

## Track B: Embed in Chatbots & Python Agents (3 Lines)

No separate HTTP server required. Install `pip install "memweave-ai[local-embed]"` in your script's environment, run `memweave studio --project .` to audit any real local SQLite store in your browser (strictly read-only), or run `memweave` in a clean folder for the zero-config demo:

```python
from memweave import MemWeaveClient
with MemWeaveClient.local("pearl-demo.sqlite3") as client:
    print(client.recall_context(client.default_scope, "pearlmarker")["context_markdown"])
```

See the [full end-to-end Python example and bilingual docs](https://github.com/Zelos02/MemWeave/blob/main/README_EN.md) for writing versioned decisions, checking `needs_reverify`, and tracing source turns.

## Seven Presets & Data Egress

- **100% offline**: `local-fast` (SQLite FTS5 BM25) and `local-hybrid` (BM25 + local CPU E5; runtime loads verified local cache only).
- **Cloud-assisted query selection**: `query-pro` and `query-pro-bge` send queries and authorized candidate excerpts to your configured chat provider.
- **Cognitive consolidation**: `cognitive-offline` retrieves locally and sends consolidation windows to your provider; `cognitive-full` and `cognitive-compact` use your provider for both retrieval and consolidation.

Review the [preset guide](https://github.com/Zelos02/MemWeave/blob/main/docs/LOCAL_PRESETS.md) and [third-party model notices](https://github.com/Zelos02/MemWeave/blob/main/docs/THIRD_PARTY_MODEL_NOTICES.md) before opting into cloud presets. MemWeave is licensed under [Apache-2.0](https://github.com/Zelos02/MemWeave/blob/main/LICENSE).
