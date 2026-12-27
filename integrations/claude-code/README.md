# MemWeave for Claude Code

## Project setup over stdio

Claude Code can start MemWeave directly in the project. No listening port or separate server is required. Install with `uv tool install memweave-ai`, then open the repository root and preview the MCP registration.

```bash
memweave init . --clients claude-code
```

For MCP alone, review the preview and run `memweave init . --clients claude-code --apply`. To include project rules and lifecycle hooks, use this alternative in the same directory.

```bash
memweave setup --with-automation --project . --clients claude-code
# After reviewing the files, hooks and data_egress
memweave setup --with-automation --project . --clients claude-code --apply
```

Reload Claude Code, review the MCP and hook permissions, and check a saved decision with its source turn. Keep one registration per project.

## Legacy HTTP Server Mode（兼容模式）

Use the following steps only for an existing shared HTTP deployment on port `:8000`. For the Qdrant backend include the `memweave-ai[qdrant]` extra.

### 1. Start the Persistent Local MemWeave Server

Running one persistent local server avoids SQLite/Qdrant file-lock conflicts across multiple terminals/IDEs and keeps the background consolidation worker (Entity Dossiers + MemScenes) active:

```bash
# Option A: Python CLI (single-worker local server)
MEMWEAVE_DEFAULT_TENANT_ID=default \
MEMWEAVE_DEFAULT_USER_ID=developer \
MEMWEAVE_DEFAULT_PROJECT_ID=my-repo \
MEMWEAVE_DEFAULT_TASK_ID=main \
MEMWEAVE_DEFAULT_SESSION_ID=claude-code \
memweave

# Option B: Docker Compose
docker compose up -d
```

> Setting `MEMWEAVE_DEFAULT_*` lets Claude Code call `memweave_recall_context(query="...")` without repeating scope fields on every tool call. Explicit arguments always override defaults, and `MEMWEAVE_ALLOWED_TENANTS` is still strictly enforced.

### 2. Connect MCP over HTTP

Copy `.mcp.json` into your repository root (or merge into `~/.claude.json`):

```json
{
  "mcpServers": {
    "memweave": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

If you need a stdio-only transport, use `mcp.stdio-proxy.json` (`memweave-mcp` with `MEMWEAVE_SERVER_URL=http://127.0.0.1:8000`), which forwards JSON-RPC to the persistent HTTP server with zero local file locks.

### 3. Optional Lifecycle Hooks (`SessionStart` + `Stop`)

Merge `settings.hooks.json` into `.claude/settings.local.json`. Both hooks use only Python's standard library, enforce a 2.5 s timeout, and **fail open** (exit `0`) if MemWeave is offline so development is never blocked.
