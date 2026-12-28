# Self-hosted operations

Supply a strong database password and a private JSON token file readable by UID 10001. Use the shape in `tokens.example.json` and replace every token with an independent random secret. The example values cannot authenticate. Supply variables from a secret manager or a restricted configuration outside the repository. Avoid logging rendered Compose configuration, client headers or environment dumps. Recreate the app after rotating tokens. Protect the loopback endpoint with a TLS reverse proxy before granting remote access. Leave metrics private unless the network enforces access.

The default mode needs all three provider routes. Use `fake` for an offline PG rehearsal. Mode `local` selects SQLite even with a PG DSN. The single-container example uses local mode. For a new PG volume the init script installs vector and grants the application role schema creation rights within public. Superuser access is local to the container socket. Existing volumes require explicit role provisioning and password rotation by an operator. Changing the environment alone cannot rotate a stored PG password.

## Choose a container image

After supplying the password, tokens and provider settings above, run from the repository root.
Compose defaults to `ghcr.io/zelos02/memweave:latest`. For repeatable deployments, set
`MEMWEAVE_IMAGE` to a published version such as `ghcr.io/zelos02/memweave:0.14.1` once available.
Verify the image provenance and pin the verified manifest digest for an immutable deployment.

```sh
docker compose pull && docker compose up -d --no-build
```

For a source build, use a separate local tag to keep the cached registry image intact.
Prepare the PostgreSQL image first when running with pulls disabled.

```sh
export MEMWEAVE_IMAGE=memweave:local
docker compose build memweave
docker compose up -d --no-build --pull never
```

## SQLite

Use `memweave backup --project . --output daily.tar.gz --include-lock`, then `memweave backup verify daily.tar.gz`. Omit the lock option if there is no project ledger. For a stand-alone file use `--db-path` in place of the project and omit lock flags. Backups contain plaintext. Store them privately with a separately authenticated digest. Verify the source before restoring. The default payload ceiling is 2 GiB, adjustable with `MEMWEAVE_BACKUP_MAX_BYTES`.

Run `memweave restore daily.tar.gz --project . --dry-run` first. Existing counts reflect the last checkpoint if WAL is present. Stop every writer, daemon and standalone reader before installing a snapshot. Add `--force` only after comparing counts and checking free disk space for the original, staged copy and safety snapshot. Restoring a project ledger also requires `--restore-lock`. Verify both files after a crash. Keep the pre-restore database and any companion files together. Rebuild external vector caches from the restored authority as needed.

## PostgreSQL 16

These POSIX shell commands use client tools in the database container. Choose a fresh private working directory and a unique dump name. Keep the dump and the checksum on separate trusted storage. Rehearse on a fresh database with a matching major version and extension. Never restore an untrusted dump.

```sh
set -euC
umask 077
docker compose exec -T postgres pg_dump -U postgres -d memweave -Fc --no-owner --no-acl > nightly.dump
sha256sum nightly.dump > nightly.sha256
sha256sum -c nightly.sha256
docker compose exec -T postgres pg_restore --list < nightly.dump
docker compose exec -T postgres createdb -U postgres --owner=memweave mw_drill
docker compose exec -T postgres psql -U postgres -d mw_drill -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION vector'
docker compose exec -T postgres pg_restore -U postgres -d mw_drill --role=memweave --no-owner --no-acl --exit-on-error --single-transaction --no-comments < nightly.dump
docker compose exec -T postgres psql -U postgres -d mw_drill -v ON_ERROR_STOP=1 -c 'SELECT count(*) FROM turns' -c 'SELECT count(*) FROM memories'
```

Compare counts and sample histories with the source at the dump point. Validate vector retrieval and `/readyz` against the isolated drill before a planned cutover. Stop writers, take a final dump, and retain the original database for rollback. A live dump excludes subsequent writes. Back up token configuration independently.

## Memory Lifecycle (`gc`) & Compliance Redaction (`redact`)

Both commands operate on one existing local SQLite database. Stop the project daemon, Studio and other readers and writers before applying changes. Confirm the runtime directory has no `server.json`. A stale or damaged descriptor also blocks writes. Use `--project .` for the project's local-mode database, or `--db-path FILE` for an explicit file. A project selects the file. Use `--task ID` or `--session ID` to narrow rows within it. Both commands default to a read-only preview. Add `--json` for automation. Exit code 2 indicates a rejected or incomplete operation.

### Collect expired activity

```sh
memweave gc --project . --older-than 90d --json
memweave gc --project . --older-than 90d --apply --json
memweave gc --db-path demo.sqlite3 --before 2026-01-01T00:00:00Z --task demo
memweave gc --db-path demo.sqlite3 --vacuum-only --apply
```

The cutoff is exclusive. Use exactly one time selector, or choose `--vacuum-only` without any filters to compact the file without deleting rows. GC preserves all memory versions, decision sources, audits, code anchors and core blocks. It also protects human confirmations, unfinished work and sources required by retained episodes. It removes eligible unreferenced turns, finished jobs, expired episodes, unused graph data, empty scenes and their index entries. Review the proposed counts before applying.

Before changing the file, GC creates a private `<database>.pre-gc.<UTC timestamp>.tar.gz` in the same directory. Select a fresh path with `--backup-out FILE` or explicitly opt out with `--no-backup`. A no-op GC does not create an archive. Run `memweave backup verify FILE` before using the restore procedure above. Budget space for the archive, WAL and SQLite's VACUUM work file.

### Mask sensitive content

```sh
memweave redact --project . --match-file - --json
memweave redact --project . --match-file - --apply --json
memweave redact --db-path demo.sqlite3 --turn-id turn_123 --json
```

Provide one nonempty literal per line on stdin and finish with EOF. Prefer a protected input stream over command-line secrets, which can remain in process listings and shell history. Repeated `--match` and `--regex` options are supported. Regular expressions use a restricted subset with bounded complexity. Empty matches, lookarounds, backreferences and nested repetition are rejected. The default mask is `[REDACTED]`. Use a nonempty `--replacement` of at most 128 characters.

A turn ID masks the whole turn and clears its provenance metadata. Check `related_derived_rows` and supply patterns for copies in derived text. Patterns cover turn and episode content, memory content and values, scene titles, content and summaries, dossier names and summaries, core block values, audit reasons, provenance metadata and anchor test summaries. JSON keys and identifiers remain structural. Task-wide dossiers and shared blocks are outside a single-session filter. Review other scopes, archived tools and other stores separately. A match outside editable fields can block an unrestricted operation.

Redaction creates **no unmasked backup by default**. An explicit `--backup-out FILE` deliberately preserves original secrets. Secure or retire that archive and any older backups under the applicable retention policy. Maintenance rebuilds affected search indexes, invalidates affected vectors, runs VACUUM and truncates the WAL. Files with vector collections require sqlite-vec. Rebuild missing vectors from the sanitized source when needed. If cleanup fails after commit, keep the database offline and check it before reopening. Compaction addresses the live database files. It cannot erase filesystem snapshots, previously freed device blocks or copies held elsewhere.

The team ledger `.memweave/decisions.lock.json` is read-only. If `decisions_lock_warning` is true, rerun `memweave sync export`, inspect the resulting changes and Git history, and rotate exposed credentials. Direct database mode cannot check a project ledger.

For PostgreSQL, use the dedicated `memweave pg gc` and `memweave pg redact` commands below (or your database administrator's retention, audited maintenance and backup procedures). Review replicas, WAL archives and recovery snapshots independently. The top-level SQLite `memweave gc` and `memweave redact` commands never connect to PostgreSQL.

## PostgreSQL Pooling, HNSW Indexing & HTTP Security (`v0.17.0`)

- **Connection pool & versioned migrations**: `memweave-ai[postgres]` installs `psycopg[binary,pool]` (falling back to the built-in bounded pool if `psycopg_pool` is absent). Tune pool sizing with `MEMWEAVE_PG_POOL_MIN` (default `1`, `0..64`), `MEMWEAVE_PG_POOL_MAX` (default `8`, `1..128`), and `MEMWEAVE_PG_POOL_TIMEOUT` (default `10.0` seconds). Schema upgrades are tracked in `schema_migrations` so restarts skip repeated `turns_fts` backfills.
- **Lossless partial expression HNSW indexes**: Set `MEMWEAVE_PGVECTOR_DIM` (`1..2000`, default `0` disabled) to maintain partial expression HNSW indexes across all four vector tables without altering the untyped `vector` columns. On `pgvector >= 0.8`, matching ANN queries enable `hnsw.iterative_scan = relaxed_order` per transaction; mismatched dimensions or vectors over `2000` dimensions fall back cleanly to exact scans.
- **Multi-replica consolidation safety**: When multiple replicas share one PostgreSQL schema, `ConsolidationWorker` acquires a schema-scoped PostgreSQL session advisory lock. Only the leader replica runs `recover_jobs()` and background consolidation; standbys poll and take over automatically if the leader disconnects.
- **Read-only PG diagnostics**: `memweave doctor --json` remains strictly offline by default. Pass `memweave doctor --probe-db --json` to perform a 3-second read-only probe reporting reachability, `pgvector` version, `schema_version`, and core table counts without disclosing DSNs or credentials. `/readyz` checks `SELECT 1 FROM turns LIMIT 1` in the active schema and returns `503` if core tables are absent.
- **HTTP boundary hardening**: Main-server responses emit `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and strict CSP on `/` and `/studio/*`. `/api/v1/*` enforces a streaming body cap via `MEMWEAVE_MAX_BODY_BYTES` (default `2097152` bytes, `413` on overflow; mounted local loopback maintenance routes retain their own streaming limits). Configure optional per-principal/per-IP token-bucket throttling with `MEMWEAVE_RATE_LIMIT_RPM` (default `0` in standalone mode, `120` in `docker-compose.yml`), heavy-endpoint concurrency caps with `MEMWEAVE_MAX_CONCURRENT_REQUESTS` (default `0`, `16` in Compose), and strict explicit CORS allowlists with `MEMWEAVE_CORS_ORIGINS` (no wildcards or paths). `GET /api/v1/eval/latest` requires a wildcard (`*`) tenant token when authentication is enabled.

## PostgreSQL 16 Operations CLI (`v0.19.0`)

Use the dedicated `memweave pg` namespace for schema inspection, standalone migrations, portable logical archives, tenant-scoped garbage collection, and compliance redaction on PostgreSQL 16 + `pgvector`. Connection settings come from `MEMWEAVE_POSTGRES_DSN`, `MEMWEAVE_POSTGRES_SCHEMA` (default `public`, overridable with `--schema NAME`), and `MEMWEAVE_PGVECTOR_DIM`, optionally loaded from `--env-file PATH` (environment variables take precedence). Command-line `--dsn` flags are intentionally rejected so credentials never enter shell history or process listings, and all error paths emit fixed safe diagnostics with zero DSN or pattern echo (exit code `2`).

All queries and writes verify schema `USAGE` privileges and `current_schemas(false)` ordering and address every table with schema-qualified identifiers so a restricted role can never silently fall back to `public`. Mutating `--apply` commands acquire both a schema-scoped maintenance advisory lock and the `ConsolidationWorker` leader lease (refusing to proceed if a live worker holds the lease), lock target tables with `ACCESS EXCLUSIVE MODE NOWAIT`, briefly toggle append-only triggers inside the same transaction, and verify trigger state and row counts before committing.

```sh
# 1. Read-only health, migrations, trigger & HNSW inspection (zero writes)
memweave pg status --json

# 2. Standalone idempotent migration (preview by default; suitable for InitContainers)
memweave pg migrate --dry-run --json
memweave pg migrate --apply --pgvector-dim 384 --json

# 3. Portable zero-binary logical backup, offline verification (no DB or psycopg needed) & restore
memweave pg backup --output pg-nightly.tar.gz --include-lock --project . --json
memweave pg backup verify pg-nightly.tar.gz --json
memweave pg restore pg-nightly.tar.gz --schema staging --dry-run --json
memweave pg restore pg-nightly.tar.gz --schema staging --apply --pgvector-dim 384 --json

# 4. Multi-tenant provenance-safe GC (explicit --backup-out FILE or --no-backup required on --apply)
memweave pg gc --older-than 90d --tenant team-a --task sprint-1 --json
memweave pg gc --older-than 90d --tenant team-a --task sprint-1 --apply --backup-out pre-gc.tar.gz --vacuum --json

# 5. Multi-tenant compliance redaction (no unmasked backup by default; updates FTS sources & clears vectors)
memweave pg redact --tenant team-a --match-file - --json
memweave pg redact --tenant team-a --match-file - --apply --vacuum --json
```

`memweave pg backup` exports all 27 MemWeave tables in one `REPEATABLE READ READ ONLY` transaction (or 23 tables with `--exclude-vectors`) into a strict USTAR `.tar.gz` with per-table SHA-256 digests and optional `decisions.lock.json`. `memweave pg restore --apply --replace-schema` truncates only known MemWeave tables (`RESTRICT`) and leaves non-MemWeave application tables in the same schema untouched, resets all three `IDENTITY` sequences (`turns.turn_seq`, `memory_audit_logs.event_seq`, `tool_results.result_seq`), and re-verifies append-only triggers. For very large databases or point-in-time recovery, continue pairing logical drills with `pg_dump -Fc` / physical PITR backups above.

## Stability Contract & Upgrading (`v1.0.0`)

Starting with `v1.0.0`, MemWeave freezes its `1.x` public stability contract across the Python SDK (`py.typed`), REST `/api/v1/*`, MCP tools/resources/templates/prompts, CLI (`memweave --version` and all subcommands), and `v1` persistence/archive schemas. Upgrading from `v0.14`–`v0.19` requires zero breaking schema or archive changes—review [docs/API_STABILITY.md](../docs/API_STABILITY.md) and [docs/UPGRADING.md](../docs/UPGRADING.md) before rolling production upgrades.
