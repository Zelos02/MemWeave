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
