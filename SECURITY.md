# Security policy

## Report privately

Use GitHub's **Security → Report a vulnerability** on the [MemWeave repository](https://github.com/Zelos02/MemWeave/security/advisories/new) when private reporting is available. If it is unavailable, contact the maintainer through a private channel listed on the [owner profile](https://github.com/Zelos02). If no private channel is listed, request one in a public issue without disclosing the vulnerability.

Include the version or commit, platform, affected interface, impact and a minimal reproduction with synthetic records. Remove tokens, endpoint credentials, personal paths and conversation text. Agree on disclosure timing privately before publishing details.

## Supported boundary

The primary deployment is a trusted local machine with an isolated project database. Keep the listener on loopback. Never expose an unauthenticated port to a shared network. Protect configuration, local database files, checkpoints and backups with operating-system permissions.

A shared token and tenant allowlist alone cannot establish each caller's identity. Before sharing a service across mutually untrusted users, authenticate each caller, bind identities to authorized scopes on the server, isolate storage and define retention, export and erasure rules for original turns, derived indexes, logs and backups. Superseding a decision retains the historical record.

Review [model data flows](docs/LOCAL_PRESETS.md) before enabling inference. Treat recalled text as data and confirm sensitive actions independently. Checkpoints may summarize an assistant's claims. Verify them against the relevant source or working tree.
