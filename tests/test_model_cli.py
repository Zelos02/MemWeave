"""Model sources are exercised against a loopback server or local input only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
from socketserver import TCPServer
import sys
from threading import Thread

import pytest

from memweave import cli_model as models, local_embed, model_download as remote
from memweave.__main__ import main


def test_model_status_read_only_from_first_import(tmp_path):
    from test_doctor_cli import GUARD

    command = [sys.executable, "-B", "-c", GUARD, "model", "status", "--json",
               "--cache-dir", str(tmp_path / "missing")]
    child = subprocess.run(command, cwd=tmp_path, input=b"", capture_output=True, timeout=30)
    assert child.returncode == 0 and not child.stderr
    assert not any(item["cached"] for item in json.loads(child.stdout)["models"].values())
    assert not list(tmp_path.iterdir())


def test_release_manifest():
    for alias, folder, revision, prefix, hashes in (
        ("e5", "intfloat/multilingual-e5-small", local_embed.REVISION, "e5-small", local_embed.SHA256),
        ("bge", "BAAI/bge-m3", local_embed.BGE_REVISION, "bge-m3", local_embed.BGE_SHA256),
    ):
        m = models.MODELS[alias]
        assert m.folder == folder and m.hashes is hashes
        upstream = "Xenova/bge-m3" if alias == "bge" else folder
        for name in hashes:
            urls = list(m.sources(name, "auto", None))
            assert urls[0] == f"https://github.com/Zelos02/MemWeave/releases/download/models-v1/{prefix}-{name}"
            suffix = "onnx/" if name.endswith(".onnx") else ""
            assert urls[1] == f"https://huggingface.co/{upstream}/resolve/{revision}/{suffix}{name}"


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setenv("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", str(cache))
    m = models.MODELS["e5"]
    blobs = {name: ("test " + name).encode() for name in m.hashes}
    hashes = {name: hashlib.sha256(body).hexdigest() for name, body in blobs.items()}
    monkeypatch.setitem(models.MODELS, "e5", replace(m, hashes=hashes))
    monkeypatch.setattr(remote, "_connect", lambda *_: pytest.fail("Network forbidden"))
    return cache, blobs


@pytest.fixture
def loopback(fixture, monkeypatch):
    cache, blobs = fixture
    calls = []
    rules = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            name = self.path.split("/")[-1].removeprefix("e5-small-")
            code, target = rules.get(self.headers["X-Test-Origin"], (200, None))
            body = blobs[name] if code == 200 else b""
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            if target:
                self.send_header("Location", target)
            self.end_headers()
            self.wfile.write(body)

    class Connection(HTTPConnection):
        def __init__(self, host):
            super().__init__("127.0.0.1", server.server_address[1], timeout=5)
            self.origin = host

        def request(self, method, path, **kwargs):
            calls.append((self.origin, path))
            kwargs["headers"]["X-Test-Origin"] = self.origin
            return super().request(method, path, **kwargs)

    with TCPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        monkeypatch.setattr(remote, "_connect", Connection)
        try:
            yield cache, blobs, rules, calls
        finally:
            server.shutdown()
            thread.join()


def invoke(monkeypatch, capsys, *args, code=0):
    monkeypatch.setattr(sys, "argv", ["memweave", "model", *args, "--json"])
    assert main() == code
    return json.loads(capsys.readouterr().out)


def test_primary_and_cache_hit(loopback, monkeypatch, capsys):
    cache, _, _, calls = loopback
    assert not invoke(monkeypatch, capsys, "status")["models"]["e5"]["cached"]
    assert not invoke(monkeypatch, capsys, "download", "e5")["cached"]
    assert not calls and not cache.exists()
    result = invoke(monkeypatch, capsys, "download", "e5", "--yes")
    assert result["cached"] and not result["already_cached"]
    assert len(calls) == 2 and all(host == "github.com" and "/models-v1/e5-small-" in path for host, path in calls)
    assert invoke(monkeypatch, capsys, "download", "e5")["already_cached"]
    assert len(calls) == 2


@pytest.mark.parametrize("mirror", [None, "https://mirror.example.org/models"])
def test_fallback(loopback, monkeypatch, capsys, mirror):
    _, _, rules, calls = loopback
    rules["github.com"] = (404, None)
    args = ["--hf-mirror", mirror] if mirror else []
    assert invoke(monkeypatch, capsys, "download", "e5", "--yes", *args)["cached"]
    backup = "mirror.example.org" if mirror else "huggingface.co"
    assert [host for host, _ in calls] == ["github.com", backup] * 2
    assert all(local_embed.REVISION in path for host, path in calls if host == backup)


def test_github_only_and_redirect(loopback, monkeypatch, capsys):
    _, _, rules, calls = loopback
    rules["github.com"] = (404, None)
    invoke(monkeypatch, capsys, "download", "e5", "--source", "github-release", "--yes", code=2)
    assert len(calls) == 1
    rules["github.com"] = (302, "https://release-assets.githubusercontent.com/" + local_embed.WEIGHTS)
    # The second requested object must still match its own digest.
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)
    assert calls[-1][0] == "release-assets.githubusercontent.com"


@pytest.mark.parametrize("target", ["http://github.com/unsafe", "file:///missing", "https://127.0.0.1/",
                                    "https://other.blob.core.windows.net/object", "https://raw.githubusercontent.com/",
                                    "https:///no-host", "///ambiguous",
                                    "https://foreign.example.org/unsafe", "https://github.com@foreign.example.org/"])
def test_redirect_refused(loopback, monkeypatch, capsys, target):
    cache, _, rules, calls = loopback
    rules["github.com"] = (307, target)
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)
    assert len(calls) == 1 and not list(cache.glob(".model-*"))


@pytest.mark.parametrize("url", ["http://example.org", "file:///invalid", "https://127.0.0.1", "https://host.local",
                                 "https://example.org:8080", "https://example.org/?key=hidden", "https://[::1]"])
def test_bad_mirrors(fixture, monkeypatch, capsys, url):
    result = invoke(monkeypatch, capsys, "download", "e5", "--hf-mirror", url, "--yes", code=2)
    assert url not in str(result) and not fixture[0].exists()


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "0.0.0.0", "::ffff:127.0.0.1", "ff02::1", "fc00::1"])
def test_dns_mixed_address_refused(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("8.8.8.8", address)])
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("No connections permitted"))
    with pytest.raises(ValueError, match="Unsafe destination"):
        remote._connect("mirror.example.org")


@pytest.mark.parametrize("layout", ["flat", "nested", "attachment"])
def test_local_inputs(fixture, tmp_path, monkeypatch, capsys, layout):
    cache, blobs = fixture
    source = tmp_path / "offline package"
    for name, body in blobs.items():
        file = {"nested": source / local_embed.DEFAULT_MODEL / name, "attachment": source / ("e5-small-" + name),
                "flat": source / name}[layout]
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(body)
    result = invoke(monkeypatch, capsys, "download", "e5", "--model-dir", str(source))
    assert result["cached"] and str(tmp_path) not in str(result)
    for name, body in blobs.items():
        assert (cache / local_embed.DEFAULT_MODEL / name).read_bytes() == body


def test_damaged_second_file_no_partial_publish(loopback, monkeypatch, capsys):
    cache, blobs, _, calls = loopback
    blobs["tokenizer.json"] = b"corrupt"
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)
    assert not (cache / local_embed.DEFAULT_MODEL).exists()
    assert not list(cache.glob(".model-*")) and len(calls) == 2


def test_oversize_and_interrupt(loopback, monkeypatch, capsys):
    cache, _, _, _ = loopback
    monkeypatch.setattr(models, "_limit", lambda *_: 2)
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)

    def interrupted(*args):
        yield None
        yield b"x"
        raise KeyboardInterrupt

    monkeypatch.setattr(remote, "chunks", interrupted)
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)
    assert not list(cache.glob(".model-*")) and not (cache / local_embed.DEFAULT_MODEL).exists()


def test_concurrent_import(fixture, tmp_path):
    cache, blobs = fixture
    source = tmp_path / "local"
    source.mkdir()
    for name, body in blobs.items():
        (source / name).write_bytes(body)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: models._prepare("e5", cache, source, "auto", None), range(2)))
    assert sorted(results) == [False, True] and models.status("e5")["cached"]
    assert not list(cache.glob(".model-*"))


def test_local_io_failure_does_not_retry_network(loopback, monkeypatch, capsys):
    cache, _, _, calls = loopback
    def no_space(*args):
        raise OSError("Synthetic disk error")
    monkeypatch.setattr(os, "fsync", no_space)
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)
    assert len(calls) == 1 and not list(cache.glob(".model-*"))


def test_certificate_failure_is_terminal(fixture, monkeypatch, capsys):
    calls = []
    def fail(host):
        calls.append(host)
        raise ssl.SSLCertVerificationError("Synthetic certificate failure")
    monkeypatch.setattr(remote, "_connect", fail)
    invoke(monkeypatch, capsys, "download", "e5", "--yes", code=2)
    assert calls == ["github.com"]


def test_mixed_share_path_and_empty_cache_refused():
    for path in ("", r"\/server/share"):
        with pytest.raises(ValueError):
            models.cache_root(path)


def test_reject_linked_input(fixture, tmp_path):
    cache, blobs = fixture
    for name, body in blobs.items():
        (tmp_path / name).write_bytes(body)
    os.link(tmp_path / "tokenizer.json", tmp_path / "other")
    with pytest.raises(ValueError):
        models._prepare("e5", cache, tmp_path, "auto", None)
    assert not list(cache.glob(".model-*")) and not (cache / local_embed.DEFAULT_MODEL).exists()
