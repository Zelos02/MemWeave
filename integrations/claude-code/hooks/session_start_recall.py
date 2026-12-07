#!/usr/bin/env python3
"""Claude Code SessionStart hook: fetch a compact L0-L3 MemWeave context packet.

Fail-open by design: if MemWeave is offline or times out, exits 0 without blocking the session.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


def _slug(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-")
    return cleaned[:120] or fallback


def _read_stdin() -> dict:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def _build_scope(payload: dict) -> dict[str, str]:
    cwd = Path(payload.get("cwd") or os.getcwd())
    project = os.environ.get("MEMWEAVE_DEFAULT_PROJECT_ID") or _slug(cwd.name, "workspace")
    return {
        "tenant_id": os.environ.get("MEMWEAVE_DEFAULT_TENANT_ID", "default"),
        "user_id": os.environ.get("MEMWEAVE_DEFAULT_USER_ID", os.environ.get("USER") or os.environ.get("USERNAME") or "developer"),
        "project_id": project,
        "task_id": os.environ.get("MEMWEAVE_DEFAULT_TASK_ID", f"{project}-main"),
        "session_id": _slug(str(payload.get("session_id") or os.environ.get("MEMWEAVE_DEFAULT_SESSION_ID") or "claude-code"), "claude-code"),
        "agent_id": os.environ.get("MEMWEAVE_DEFAULT_AGENT_ID", "claude_code"),
    }


def fetch_recall(payload: dict, *, server_url: str | None = None, timeout: float = 2.5) -> str:
    url = (server_url or os.environ.get("MEMWEAVE_SERVER_URL", "http://127.0.0.1:8000")).rstrip("/")
    endpoint = url if url.endswith("/mcp") else f"{url}/mcp"
    query = str(payload.get("prompt") or os.environ.get("MEMWEAVE_SESSION_START_QUERY") or "current task state, architectural decisions, active constraints, and recent context")
    budget = int(os.environ.get("MEMWEAVE_RECALL_TOKEN_BUDGET", "1200"))
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "memweave_recall_context",
            "arguments": {
                **_build_scope(payload),
                "query": query,
                "token_budget": max(200, min(budget, 4000)),
                "limit": 6,
            },
        },
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key := os.environ.get("MEMWEAVE_API_KEY", "").strip():
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result = (data.get("result") or {})
    if result.get("isError"):
        return ""
    structured = result.get("structuredContent") or {}
    return str(structured.get("context_markdown") or "").strip()


def main() -> int:
    payload = _read_stdin()
    try:
        markdown = fetch_recall(payload)
    except Exception:
        return 0
    if markdown:
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": f"# MemWeave Grounded Memory\n\n{markdown}",
            }
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
