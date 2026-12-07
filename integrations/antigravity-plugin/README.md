# MemWeave Antigravity Plugin

Plug-and-play Antigravity plugin bundling the MemWeave MCP v2 endpoint and `memweave-memory` skill.

## Quickstart

1. Start the persistent local MemWeave server:

```bash
MEMWEAVE_DEFAULT_TENANT_ID=default \
MEMWEAVE_DEFAULT_USER_ID=developer \
MEMWEAVE_DEFAULT_PROJECT_ID=my-repo \
MEMWEAVE_DEFAULT_TASK_ID=main \
MEMWEAVE_DEFAULT_SESSION_ID=antigravity \
memweave
```

2. Install or symlink `integrations/antigravity-plugin` into your Antigravity plugins directory (`~/.gemini/config/plugins/memweave`).
3. Prefer the default Streamable HTTP endpoint (`http://127.0.0.1:8000/mcp`) for multi-window lock safety and active background consolidation. If you prefer stdio transport, set `"command": "memweave-mcp"` with `"env": {"MEMWEAVE_SERVER_URL": "http://127.0.0.1:8000"}`.
