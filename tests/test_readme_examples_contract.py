"""Run the public examples verbatim through local ASGI with real SQLite and MCP."""

from pathlib import Path
import re
import socket

from fastapi.testclient import TestClient
import pytest

import memweave
from memweave.api.app import create_app
from memweave.config import Settings


@pytest.mark.parametrize("filename", ["README.md", "README_EN.md"])
def test_readme_local_sdk(filename, tmp_path, monkeypatch):
    md = (Path(__file__).resolve().parents[1] / filename).read_text(encoding="utf-8")
    for stale in ("formatted_context", "MCP v2", "Near-SOTA", "准一线"):
        assert stale not in md
    for required in ("Apache-2.0", "memweave doctor", "smoke_local.py --summary", "FINAL_FAIL", "3.80×",
                     "98.87%", "¥0.885", "¥0.233", "¥1.398", "¥2.358", "503 local_mode_unsupported",
                     "41/43", "153/153", "124/153", "122/153", "9,116", "15,486", "MCP · 11 Tools · HTTP & stdio"):
        assert required in md
    snippet, = re.findall(r"```python\n(.*?)\n```", md, re.S)
    monkeypatch.chdir(tmp_path)
    config = Settings(mode="local", sqlite_path=tmp_path / "readme.db")
    with TestClient(create_app(config)) as http:
        # On Windows, asyncio creates a loopback socket pair when starting the event loop.
        monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("network access"))
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("DNS lookup"))
        sdk = memweave.MemWeaveClient
        monkeypatch.setattr(memweave, "MemWeaveClient", lambda url: sdk(url, client=http))
        result = {}
        exec(compile(snippet, filename, "exec"), result)
    current = result["packet"]["context_markdown"]
    then = result["past"]["context_markdown"]
    assert "Jade" in current and "Coral" not in current
    assert "Coral" in then and "Jade" not in then
    assert result["source"] == result["corrected"]["source_turn"]
    assert result["source"]["turn_id"] == result["packet"]["citations"][0]["turn_id"]
