"""Bounded reads and per-file atomic publication of the Git ledger and its view."""
from contextlib import ExitStack
import json
import os
import stat

from .studio_readonly import checked_path
from .sync_ledger import Invalid, LIMIT, relative

LOCK = ".memweave/decisions.lock.json"
VIEW = ".memweave/DECISIONS.md"


def target(root, name, *, view=False):
    name = relative(name)
    if not view and name.casefold().endswith((".md", ".markdown")):
        raise Invalid("unsafe_path")
    path = checked_path(root / name)
    if not path.is_relative_to(root) or path == root:
        raise Invalid("unsafe_path")
    return path


def _stamp(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Invalid("unsafe_path")
    # Windows fstat and lstat can report different creation/change times.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def read(path, limit=LIMIT):
    checked_path(path)
    try:
        before = _stamp(path.lstat())
    except FileNotFoundError:
        return None
    if before[2] > limit:
        raise Invalid("size_limit")
    with open(path, "rb", opener=_open) as f:
        if _stamp(os.fstat(f.fileno())) != before:
            raise Invalid("file_changed")
        data = f.read(limit + 1)
    if len(data) != before[2] or _stamp(checked_path(path).lstat()) != before:
        raise Invalid("file_changed")
    return data


def _open(name, flags):
    return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)


def markdown(entries):
    lines = ["# Project decisions", "",
             "Generated read-only view. Review the JSON ledger before importing.",
             f"The only default sync source is `{LOCK}`.", ""]
    for key, item in sorted(entries.items()):
        # Indented code blocks keep untrusted Markdown and embedded HTML inert.
        lines.extend(["    " + key + " [" + item["state"] + "]"])
        if item["state"] == "active":
            lines.append("    " + item["content"])
            if item["code_anchors"]:
                lines.append("    " + json.dumps(item["code_anchors"], ensure_ascii=False, sort_keys=True))
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf8")


def publish(outputs):
    """Validate every destination before creating directories. Stage the complete set first."""
    from secrets import token_hex

    with ExitStack() as cleanup:
        prepared = []
        for path, original, data in outputs:
            if read(path, LIMIT * 2) != original:
                raise Invalid("file_changed")
            if data == original:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            parent = checked_path(path.parent)
            identity = parent.stat()
            temp = parent / (".sync-" + token_hex(16) + ".tmp")
            with open(temp, "xb", opener=_open) as f:
                cleanup.callback(temp.unlink, missing_ok=True)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
                stamp = _stamp(os.fstat(f.fileno()))
            prepared.append((path, original, temp, identity, stamp[:3]))
        for path, original, temp, identity, stamp in prepared:
            if (not os.path.samestat(checked_path(path.parent).stat(), identity)
                    or _stamp(checked_path(temp).lstat())[:3] != stamp or read(path, LIMIT * 2) != original):
                raise Invalid("file_changed")
            os.replace(temp, path)
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
