# Upgrading MemWeave to v1.0.0

[简体中文](UPGRADING_ZH.md) · [API stability](API_STABILITY.md) · [中文版稳定性契约](API_STABILITY_ZH.md)

## 1. Compatibility and preparation

The upgrade from `v0.14` through `v0.19` to `v1.0.0` introduces no breaking changes to the supported interfaces. Use the target commands below only after that version is published. Preserve your old package or image, configuration, database, lock file and registry. Test recovery on an isolated copy before switching traffic. Stop writers for the final backup. Protect plaintext archives like the source database.

The `1.x` contract covers Python SDK imports and `py.typed`, REST probes and 18 endpoints, MCP client configuration, CLI behavior, persisted data and 18 default distribution labels. Deprecated functionality stays available for at least one complete minor release (`1 minor`) and through the entire 1.x series. Breaking removals can first occur in `v2.0.0`.

SQLite databases and PostgreSQL 16 schemas migrate forward. `.memweave/decisions.lock.json` and `projects.json` retain `schema_version=1`. Backups from both stores use `format_version=1`. Preserve existing MCP registrations and Docker Compose settings. If an old installation predates a maintenance command, first make a native backup and use a compatible maintenance CLI on a copy.

## 2. Personal SQLite installation

From the project directory, confirm the correct project and mode. With a ledger, add `--include-lock` to the backup. For a standalone database use `--db-path` instead of project selection and save the ledger separately. Pick a new archive name on each run.

```sh
memweave backup --project . --output before.tar.gz --json
memweave backup verify before.tar.gz --json
```

After verification, use the package manager that owns the installation. For pip run `python -m pip install --upgrade "memweave-ai==1.0.0"`. For uv tool run `uv tool install --force "memweave-ai==1.0.0"`. Retain any extras required by your deployment. Reopen the project, check counts and look up a known source.

```sh
memweave --version
memweave doctor --json
memweave decisions --project . --verify --json
memweave projects list --registered-only --json
```

## 3. PostgreSQL 16 and Docker Compose

Use an operator installation with the PostgreSQL extra and an authorized connection in `MEMWEAVE_POSTGRES_DSN`. Keep `MEMWEAVE_POSTGRES_SCHEMA` and `MEMWEAVE_PGVECTOR_DIM` aligned with the running service. The example uses `app_data` as the target schema. Substitute your own value throughout. Check the selected database, stop writers and preserve a native dump as described in [Operations](../deploy/OPERATIONS.md).

```sh
memweave pg status --schema app_data --json
memweave pg backup --schema app_data --output before-pg.tar.gz --json
memweave pg backup verify before-pg.tar.gz --json
```

Verify offline. Compare rows in all 27 tables and keep vectors for full recovery. Pin `MEMWEAVE_IMAGE` to the published release and update the operator package with `python -m pip install --upgrade "memweave-ai[postgres]==1.0.0"`. Review the dry run before applying. Keep existing volumes.

```sh
memweave pg migrate --dry-run --schema app_data --json
memweave pg migrate --apply --schema app_data --json
docker compose up -d memweave
memweave pg status --schema app_data --json
```

Check `GET /readyz` for 200 and confirm status, migrations, indexes and a sample source turn. If the schema is inaccessible, correct its grants before proceeding. Never change the target to `public` as a workaround.

## 4. Team ledger, CI and MCP

Keep the reviewed ledger under version control. Run `memweave sync diff --json` and inspect differences even on exit 0. Preview `memweave sync import --json`, resolve conflicts and then append `--apply`. Check with `memweave sync check --json`. Pin the sync-check Action to `uses: Zelos02/MemWeave@v1.0.0` when available. Restart MCP clients with the original project and verify discovery, tools and a read-only resource.

## 5. Rollback

Stop writers and preserve any writes made after the backup in a separate export. Restore the original configuration and check the archive again. For SQLite, preview first. A new target is restored directly. Replacing an existing database requires `--force` and creates a safety copy. Add `--restore-lock` only for project archives containing a lock.

```sh
memweave backup verify before.tar.gz --json
memweave restore before.tar.gz --project . --dry-run --json
memweave restore before.tar.gz --project . --force --json
```

For PostgreSQL, rehearse in a fresh schema. Proceed with replacement only after confirming the exact destination and a separate safety dump. `--replace-schema` replaces data in known MemWeave tables, so check counts, sequences, triggers and vectors before restarting.

```sh
memweave pg backup verify before-pg.tar.gz --json
memweave pg restore before-pg.tar.gz --schema recovery --dry-run --json
memweave pg restore before-pg.tar.gz --schema recovery --apply --json
memweave pg status --schema recovery --json
memweave pg restore before-pg.tar.gz --schema app_data --dry-run --json
memweave pg restore before-pg.tar.gz --schema app_data --apply --replace-schema --json
memweave pg status --schema app_data --json
```

Reinstall the previous package or revert the pinned image. Restore the matching registry and ledger. Check readiness, decisions and source history before reopening writes. If an unknown schema or archive version is reported, retain the original and use a reader that supports it. Do not edit version fields to force acceptance.

## 6. Historical measurements

The [changelog](../CHANGELOG.md) and [benchmark notes](BENCHMARKS_CODING_EXT2.md) attribute the long-conversation blind evaluation to `v0.9`. The `v0.10.0` offline setup time of `19.934 s` excluded dependency downloads. In `v0.11.0` M1, local-embed and PG16 each passed `1,234/1,234` tests. The `v0.12.0` code benchmark was `Ext-2a`. These measurements retain their original versions.
