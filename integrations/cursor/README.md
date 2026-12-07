# MemWeave for Cursor

Drop-in MCP v2 config and always-on Cursor rule for grounded cross-session memory.

## Quickstart

1. Start the persistent local MemWeave server (keeps background consolidation active and avoids multi-window file locks):

```bash
MEMWEAVE_DEFAULT_TENANT_ID=default \
MEMWEAVE_DEFAULT_USER_ID=developer \
MEMWEAVE_DEFAULT_PROJECT_ID=my-repo \
MEMWEAVE_DEFAULT_TASK_ID=main \
MEMWEAVE_DEFAULT_SESSION_ID=cursor \
memweave
```

2. Copy `.cursor/mcp.json` and `.cursor/rules/memweave.mdc` into your workspace's `.cursor/` folder.
3. Reload Cursor MCP servers. All 10 MemWeave tools (including `memweave_recall_context`, `memweave_get_entity_dossiers`, and `memweave_search_scenes`) will be available immediately.

### Stdio Proxy Fallback (Optional)

If your Cursor setup prefers stdio transport, point `.cursor/mcp.json` at the lock-free HTTP proxy:

```json
{
  "mcpServers": {
    "memweave": {
      "command": "memweave-mcp",
      "env": {
        "MEMWEAVE_SERVER_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```
