#!/usr/bin/env python3
"""Claude Code Stop hook: persist high-signal session outcomes to MemWeave.

Fail-open by design: if MemWeave is offline, busy, or times out, exits 0 without blocking Claude Code.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

MIN_CHARS = 24
MAX_CHARS = 2000


def _slug(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-")
    return cleaned[:120] or fallback


def _read_stdin() -> dict:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def _extract_summary(payload: dict) -> str:
    for key in ("summary", "last_assistant_message", "response", "content"):
        value = payload.get(key)
        if isinstance(value, str) and len(value.strip()) >= MIN_CHARS:
            return value.strip()[:MAX_CHARS]
    return ""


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


def post_event(payload: dict, *, server_url: str | None = None, timeout: float = 2.5) -> bool:
    if payload.get("stop_hook_active"):
        return False
    summary = _extract_summary(payload)
    if not summary:
        return False
    url = (server_url or os.environ.get("MEMWEAVE_SERVER_URL", "http://127.0.0.1:8000")).rstrip("/")
    endpoint = url if url.endswith("/mcp") else f"{url}/mcp"
    scope = _build_scope(payload)
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "memweave_ingest_agent_event",
            "arguments": {
                **scope,
                "content": summary,
                "memory_type": "fact",
                "expected_version": 0,
            },
        },
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key := os.environ.get("MEMWEAVE_API_KEY", "").strip():
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result = data.get("result") or {}
    return not bool(result.get("isError"))


def main() -> int:
    payload = _read_stdin()
    try:
        post_event(payload)
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
