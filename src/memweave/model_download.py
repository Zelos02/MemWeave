"""Restricted transport used only by the explicit model preparation command."""
import http.client
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit

GITHUB = "https://github.com/Zelos02/MemWeave/releases/download/models-v1"
HUB = "https://huggingface.co"
_TIMEOUT = 30
_MAX_REDIRECTS = 5
_GITHUB_ASSETS = frozenset({
    "release-assets.githubusercontent.com", "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
})
_HUB_ASSETS = frozenset({
    "cas-bridge.xethub.hf.co", "cdn-lfs.huggingface.co", "cdn-lfs.hf.co",
    "cdn-lfs-us-1.hf.co", "cdn-lfs-eu-1.hf.co",
})


class Unavailable(OSError):
    """An unavailable upstream may be retried on the next pinned source."""


def _url(url, *, mirror=False):
    if (not url.isascii() or "\\" in url or "#" in url or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
        raise ValueError("Unsafe URL")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.netloc.lower() not in (host, host + ":443")
            or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or len(host) > 253 or host.endswith((".localhost", ".internal", ".local", ".lan"))):
        raise ValueError("Use a public HTTPS origin")
    if mirror and (parts.query or "?" in url or not re.fullmatch(r"[/a-zA-Z0-9._~-]*", parts.path)
                   or any(p in (".", "..") for p in parts.path.split("/"))):
        raise ValueError("Unsafe mirror")
    return parts


def mirror_url(value):
    _url(value, mirror=True)
    return value.rstrip("/")


def _public(address):
    ip = ipaddress.ip_address(address)
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
            or ip.is_unspecified or ip.is_private):
        return False
    if ip.version == 6:
        return not (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local
                    or ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48"))
    return ip not in ipaddress.ip_network("192.0.0.0/24")


def _connect(host):
    # Resolve once. Connect to the inspected sockaddr, with TLS still checking the original host.
    records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not records or any(not _public(addr[0]) for _, _, _, _, addr in records):
        raise ValueError("Unsafe destination")
    context = ssl.create_default_context()
    for family, kind, proto, _, address in records[:4]:
        with socket.socket(family, kind, proto) as raw:
            raw.settimeout(_TIMEOUT)
            try:
                raw.connect(address)
            except OSError:
                continue
            conn = http.client.HTTPSConnection(host, timeout=_TIMEOUT, context=context)
            conn.sock = context.wrap_socket(raw, server_hostname=host)
            return conn
    raise Unavailable("Cannot reach model source")


def chunks(url):
    """Only transport availability can trigger a second source, never a cache write error."""
    try:
        yield from _transfer(url)
    except (ssl.SSLCertVerificationError, http.client.InvalidURL):
        raise ValueError("Unsafe model connection") from None
    except (OSError, http.client.HTTPException):
        raise Unavailable("Source not available") from None


def _transfer(url):
    origin = _url(url).hostname
    assets = _GITHUB_ASSETS if origin == "github.com" else _HUB_ASSETS
    deadline = time.monotonic() + 600
    for hop in range(_MAX_REDIRECTS + 1):
        parts = _url(url)
        host = parts.hostname
        if host != origin and host not in assets:
            raise ValueError("Unexpected redirect host")
        if time.monotonic() > deadline:
            raise ValueError("Model download deadline exceeded")
        conn = _connect(host)
        try:
            path = parts.path or "/"
            conn.request("GET", path + ("?" + parts.query if parts.query else ""),
                         headers={"Accept-Encoding": "identity", "User-Agent": "MemWeave-model"})
            with conn.getresponse() as response:
                if time.monotonic() > deadline:
                    raise ValueError("Model download deadline exceeded")
                if response.status in (301, 302, 303, 307, 308):
                    locations = response.headers.get_all("Location", [])
                    if len(locations) != 1:
                        raise ValueError("Ambiguous redirect")
                    target = locations[0]
                    if (not target or hop == _MAX_REDIRECTS or "\\" in target or target.startswith("///")
                            or any(ord(c) <= 32 for c in target)):
                        raise ValueError("Invalid redirect")
                    if urlsplit(target).scheme:
                        _url(target)
                    url = urljoin(url, target)
                    continue
                if response.status != 200:
                    raise Unavailable("Source not available")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("Unexpected content encoding")
                lengths = response.headers.get_all("Content-Length", [])
                if lengths and (len(lengths) != 1 or not re.fullmatch("[0-9]+", lengths[0])
                                or response.getheader("Transfer-Encoding") is not None):
                    raise ValueError("Ambiguous response length")
                yield response.length
                while block := response.read1(256 * 1024):
                    if time.monotonic() > deadline:
                        raise ValueError("Model download deadline exceeded")
                    yield block
                return
        finally:
            conn.close()
