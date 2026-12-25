"""Immutable HTTP authorization policy. No request identity lives in this registry."""

from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

_ROLES = {"read": 1, "write": 2, "admin": 3}
_MAX_BYTES = 1024 * 1024
_LEGACY = "legacy_api_key"
_EXAMPLES = {f"REPLACE_WITH_{role.upper()}_TOKEN_32_HEX" for role in _ROLES}


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    id: str
    role: str
    tenants: tuple[str, ...]

    def allows_tenant(self, tenant: str) -> bool:
        return "*" in self.tenants or tenant in self.tenants

    def allows_role(self, role: str) -> bool:
        return _ROLES[self.role] >= _ROLES[role]


def _check(valid):
    if not valid:
        raise ValueError("Invalid API token configuration")


def _object(items):
    result = dict(items)
    _check(len(result) == len(items))
    return result


def _word(value):
    return (isinstance(value, str) and bool(value)
            and all(not ch.isspace() and not unicodedata.category(ch).startswith("C") for ch in value))


def _secret_file(value):
    raw = os.fspath(value)
    drive, tail = os.path.splitdrive(raw)
    _check(raw and not re.match(r"^[\\/]{2}", raw) and ":" not in tail
           and (not drive or os.path.isabs(raw)) and not any(ord(c) < 32 for c in raw)
           and not any(p.casefold().startswith(".env") or p == ".." for p in re.split(r"[\\/]", raw)))
    path = Path(raw).absolute()
    if os.name == "nt":
        # Do not resolve a Windows junction into a network share.
        from .cli_model import safe_path

        path = safe_path(path)
    else:
        # Projected Kubernetes secrets use symlinks inside the volume.
        parent = path.parent.resolve(strict=True)
        path = path.resolve(strict=True)
        _check(path.is_relative_to(parent) and not path.name.casefold().startswith(".env"))
    info = path.stat()
    _check(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= _MAX_BYTES)
    with path.open("rb") as stream:
        _check(os.path.samestat(info, os.fstat(stream.fileno())))
        data = stream.read(_MAX_BYTES + 1)
    _check(len(data) == info.st_size)
    return data.decode("utf-8")


def _digest(token):
    return hashlib.sha256(token.encode("utf-8")).digest()


class TokenRegistry:
    def __init__(self, api_key="", api_tokens=None, api_tokens_file=None):
        try:
            self._entries = self._parse(api_key, api_tokens, api_tokens_file)
        except (ValueError, TypeError, OSError, RecursionError, RuntimeError):
            raise ValueError("Invalid API token configuration") from None

    @staticmethod
    def _parse(key, inline, filename):
        entries = {}
        ids = {_LEGACY}
        if key:
            entries[_digest(key)] = AuthPrincipal(_LEGACY, "admin", ("*",))
        if filename is not None:
            _check(inline is None)
            inline = _secret_file(filename)
        if inline is not None:
            _check(isinstance(inline, str) and len(inline.encode("utf-8")) <= _MAX_BYTES)
            items = json.loads(inline, object_pairs_hook=_object)
            _check(isinstance(items, list) and items)
            for item in items:
                _check(isinstance(item, dict) and item.keys() == {"id", "token", "role", "tenants"})
                name, token, role, tenants = (item[k] for k in ("id", "token", "role", "tenants"))
                _check(_word(name) and len(name) <= 128 and name not in ids)
                _check(_word(token) and role in _ROLES)
                _check(isinstance(tenants, list) and tenants and all(
                    isinstance(t, str) and t and t == t.strip()
                    and all(not unicodedata.category(ch).startswith("C") for ch in t) for t in tenants))
                digest = _digest(token)
                _check(digest not in entries)
                ids.add(name)
                # An unedited example file must leave the service locked, never open.
                entries[digest] = None if token in _EXAMPLES else AuthPrincipal(name, role, tuple(tenants))
        return tuple(entries.items())

    @property
    def enabled(self):
        return bool(self._entries)

    def authenticate(self, token: str) -> AuthPrincipal | None:
        supplied = _digest(token)
        match = None
        for digest, principal in self._entries:
            if hmac.compare_digest(digest, supplied):
                match = principal
        return match


_READ_POSTS = {"/api/v1/memories/search", "/api/v1/context/relations", "/api/v1/context/compare"}


def required_role(method, path):
    if path == "/metrics" or (path + "/").startswith((
            "/api/v1/admin/", "/api/v1/sync/", "/api/v1/studio/", "/api/v1/import/")):
        return "admin"
    if method in ("GET", "HEAD", "OPTIONS") or method == "POST" and (path in _READ_POSTS or path == "/mcp"):
        return "read"
    return "write"
