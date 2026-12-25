"""Bounded local inputs and portable, deterministic import records."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import os
from pathlib import Path
import re
import stat
import unicodedata

from .cli_hook import _decode
from .studio_readonly import checked_path
from .sync_files import read
from .sync_ledger import LIMIT, Invalid, _anchors, _digest, _slot, _text, relative

FORMATS = ("auto", "adr", "markdown", "jsonl")
TYPES = ("decision", "fact", "preference", "task_state")
INACTIVE = ("inactive", "retracted", "deprecated", "superseded", "rejected")
EXTENSIONS = (".md", ".markdown", ".jsonl")
IGNORED = {".git", ".venv", "node_modules", "__pycache__"}
FIELDS = {"slot_key", "content", "memory_type", "code_anchors", "recorded_at", "state"}
MAX_ITEMS = 512
REDACTED = "[redacted-slot]"


class ImportErrorCategory(Invalid):
    """Only a controlled reason code may cross the CLI boundary."""


@dataclass(frozen=True, repr=False)
class Source:
    path: Path
    display_source: str
    raw_bytes: bytes
    in_repo_rel_path: str | None
    identity: tuple


@dataclass(frozen=True, repr=False)
class Snapshots:
    roots: tuple
    sources: tuple

    def verify(self, root):
        try:
            if discover(self.roots, root) == self:
                return
        except ImportErrorCategory:
            pass
        raise ImportErrorCategory("file_changed")


def local_path(value):
    raw = str(value)
    if (not raw or raw.startswith(("//", "\\\\")) or re.match("(?i)^f:", raw)
            or any(p.casefold().rstrip(" .") == ".git" or p.casefold().startswith(".env")
                   for p in re.split(r"[\\/]", raw))):
        raise ImportErrorCategory("unsafe_path")
    path = Path(raw).expanduser().absolute()
    if ".." in path.parts:
        raise ImportErrorCategory("unsafe_path")
    if (path.drive.casefold() == "f:" or str(path).startswith(("//", "\\\\"))
            or any(p.casefold() == ".git" or p.casefold().startswith(".env") or p.endswith((" ", "."))
                   for p in path.parts if p != path.anchor)
            or getattr(os.path, "isreserved", lambda _: False)(str(path))):
        raise ImportErrorCategory("unsafe_path")
    return checked_path(path)


def _walk(base):
    if not base.is_dir():
        if base.suffix.lower() not in EXTENSIONS:
            raise ImportErrorCategory("unsafe_path")
        yield base
        return
    pending = [base]
    while pending:
        directory = checked_path(pending.pop())
        for child in directory.iterdir():
            name = child.name.casefold()
            if name in IGNORED or name.startswith(".env"):
                continue
            info = child.lstat()
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(child)
            elif child.suffix.lower() in EXTENSIONS:
                yield local_path(child)


def _label(name):
    try:
        return relative(_text(name))
    except Invalid:
        return "[redacted-source]"


def discover(paths, root):
    """Keep repeated arguments. They must not silently select a duplicate winner."""
    try:
        roots = tuple(local_path(p) for p in paths)
        files = []
        for base in roots:
            for path in _walk(base):
                if len(files) == 256:
                    raise ImportErrorCategory("too_many_files")
                files.append(path)
        result = []
        remaining = 8 * LIMIT
        for path in sorted(files, key=Path.as_posix):
            before = path.lstat()
            data = read(path, min(remaining, LIMIT))
            after = path.lstat()
            if (data is None or not os.path.samestat(before, after)
                    or before.st_mtime_ns != after.st_mtime_ns):
                raise ImportErrorCategory("file_changed")
            remaining -= len(data)
            rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else None
            result.append(Source(path, _label(rel or path.name), data, rel,
                                 (after.st_dev, after.st_ino, after.st_mtime_ns)))
        return Snapshots(roots, tuple(result))
    except Invalid as exc:
        raise ImportErrorCategory(exc.category) from None
    except (OSError, ValueError, RuntimeError):
        raise ImportErrorCategory("unsafe_path") from None


def _time(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not re.fullmatch(
                r"\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d(?::\d\d(?:[.,]\d+)?)?(?:Z|[+-]\d\d:?\d\d)", value):
            raise ValueError
        dt = datetime.fromisoformat(value)
        return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise Invalid("invalid_time") from None


def canonical(raw, root=None, source=None):
    """The sole representation used to plan, transport and persist an active item."""
    if not isinstance(raw, dict) or raw.keys() - FIELDS or raw.get("state", "active") != "active":
        raise Invalid("invalid_entry")
    kind = raw.get("memory_type", "decision")
    if kind not in TYPES:
        raise Invalid("invalid_type")
    slot = _slot(raw.get("slot_key"))
    content = _text(raw.get("content"))
    anchors = _anchors(raw.get("code_anchors", []), slot, root)
    if source is not None:
        groups = [anchors] if isinstance(anchors, dict) else anchors
        if not any(source in a["paths"] for a in groups):
            anchors = _anchors([*groups, {"paths": [source]}], slot, root)
    body = dict(content=content, code_anchors=anchors)
    entry = dict(body, memory_type=kind, slot_key=slot, recorded_at=_time(raw.get("recorded_at")))
    return dict(entry, entry_digest=_digest(entry), content_digest=_digest(body))


def _slug(value):
    value = _text(unicodedata.normalize("NFC", value), LIMIT)
    slug = re.sub("[^a-z0-9]+", "-", value.lower()).strip("-")
    if not slug or not value.isascii() or len(slug) > 42 or re.search(r"[^a-zA-Z0-9 _-]", value):
        tail = hashlib.sha256(value.encode()).hexdigest()[:8]
        slug = (slug[:32].rstrip("-") or "section") + "-" + tail
    return slug


def _frontmatter(lines):
    if not lines or lines[0].strip(" ") != "---":
        return {}, 0
    meta = {}
    for i, line in enumerate(lines[1:], 1):
        if line.strip(" ") == "---":
            if "date" in meta:
                if "recorded_at" in meta:
                    raise Invalid("invalid_time")
                date = meta.pop("date")
                meta["recorded_at"] = date + "T00:00:00Z" if re.fullmatch(r"\d{4}-\d\d-\d\d", date) else date
            return meta, i + 1
        if not line.strip(" ") or line.startswith("#"):
            continue
        key, sep, value = line.partition(":")
        key, value = key.rstrip(" "), value.strip(" ")
        if (not sep or key in meta or key not in ("slot_key", "status", "date", "recorded_at", "memory_type")
                or not value or value[0] in "[{&*!|>%" or value.startswith("- ")):
            raise Invalid("invalid_frontmatter")
        if value[0] in "'\"":
            if len(value) < 3 or value[-1] != value[0] or value[0] in value[1:-1]:
                raise Invalid("invalid_frontmatter")
            value = value[1:-1]
        if ": " in value or any(ord(c) < 32 for c in value):
            raise Invalid("invalid_frontmatter")
        meta[key] = value
    raise Invalid("invalid_frontmatter")


def _prose(lines, start):
    fence = None
    for number, line in enumerate(lines[start:], start + 1):
        marker = re.match(r"^ *(~{3,}|\x60{3,})(.*)$", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif line.strip(" "):
            yield number, line.strip(" ")


_HEADING = re.compile(r"^(#{1,6}) +(.+)$")
_SLOT = re.compile(r"<!-- *memweave:slot=([^<>]*)-->", re.I)
_STATUS = re.compile(r"^(?:\*\*)?status(?:\*\*)? *: *(?:\*\*)?(.+)$", re.I)


@dataclass
class Section:
    line: int
    heading: str
    body: list = field(default_factory=list)


def _sections(lines):
    title, status = "", ""
    sections = [Section(1, "")]
    for n, text in lines:
        head = _HEADING.fullmatch(text)
        if head and head[1] == "#" and not title:
            title = head[2]
        elif head and len(head[1]) in (2, 3):
            sections.append(Section(n, head[2].rstrip("#").rstrip(" ")))
        elif status_line := _STATUS.fullmatch(text):
            status = status or status_line[1]
            sections[-1].body.append(text)
        else:
            sections[-1].body.append(text)
    return title, status, sections


def _content(parts):
    return re.sub(" +", " ", " ".join(p for p in parts if p)).strip(" ")


def _markdown(file, text, fmt):
    lines = text.replace("\r\n", "\n").split("\n")
    meta, start = _frontmatter(lines)
    title, status, sections = _sections(_prose(lines, start))
    statuses = [s for s in sections if s.heading.casefold() == "status"]
    decisions = [s for s in sections if s.heading.casefold() == "decision"]
    status = meta.pop("status", "") or next((s.body[0] for s in statuses if s.body), status)
    if fmt == "auto":
        adr = ("adr" in (p.casefold() for p in file.path.parts[:-1])
               or re.match(r"^\d{3,4}[-_]", file.path.name) or (status or statuses) and decisions)
        fmt = "adr" if adr else "markdown"
    if fmt == "adr":
        for section in sections:
            section.body = [p for p in section.body if not _STATUS.fullmatch(p)]
        selected = next((s for s in decisions if s.body), None)
        if not selected:
            selected = next((s for s in sections if s.body and s not in statuses), sections[0])
        body = selected.body
        if not decisions:
            for index, part in enumerate(body):
                if part.casefold().rstrip(":") == "decision" and index + 1 < len(body):
                    body = body[index + 1:]
                    break
        slot = meta.pop("slot_key", None) or "adr." + _slug(file.path.stem)
        old = re.match(r"(?i)^[* _]*(deprecated|superseded|rejected|obsolete|withdrawn)\b", status)
        yield selected.line, fmt, dict(meta, slot_key=slot, content=_content([title, *body]),
                                       state="inactive" if old else "active")
        return
    seen = Counter()
    for sec in (sections[1:] if len(sections) > 1 else sections):
        heading = _SLOT.sub("", sec.heading).strip(" ")
        if heading.casefold() in ("toc", "contents", "table of contents", "目录"):
            continue
        body = _content(sec.body)
        overrides = _SLOT.findall(sec.heading) + _SLOT.findall(body)
        body = _SLOT.sub("", body).strip(" ")
        if not body and (sec.heading or not title):
            continue
        row = dict(meta)
        try:
            if len(overrides) > 1:
                raise Invalid("invalid_slot")
            if overrides:
                row["slot_key"] = overrides[0].strip(" ")
            if "slot_key" not in row:
                key = "doc." + _slug(file.path.stem)
                if heading:
                    key += "." + _slug(heading)
                seen[key] += 1
                row["slot_key"] = key + (f".{seen[key]}" if seen[key] > 1 else "")
            row["content"] = _content([heading or title, body])
        except Invalid as exc:
            row = exc
        yield sec.line, fmt, row


def _rows(file, fmt):
    if fmt == "auto" and file.path.suffix.lower() == ".jsonl":
        fmt = "jsonl"
    data = file.raw_bytes.removeprefix(b"\xef\xbb\xbf")
    if fmt == "jsonl":
        for number, line in enumerate(data.split(b"\n"), 1):
            if not line.strip():
                continue
            try:
                row = _decode(line.decode("utf8"))
            except (ValueError, RecursionError):
                row = Invalid("invalid_json")
            yield number, fmt, row
    else:
        try:
            yield from _markdown(file, data.decode("utf8"), fmt)
        except UnicodeError:
            yield 1, fmt, Invalid("invalid_encoding")
        except Invalid as exc:
            yield 1, fmt, exc


def key(item):
    return item["memory_type"], item["slot_key"]


def _candidate(raw, root, source, position):
    identity = None
    try:
        if isinstance(raw, Invalid):
            raise raw
        kind = raw.get("memory_type", "decision")
        if kind not in TYPES:
            raise Invalid("invalid_type")
        try:
            slot = _slot(raw.get("slot_key"))
        except Invalid:
            raise Invalid("invalid_slot") from None
        position["slot_key"] = slot
        state = raw.get("state", "active")
        if state == "active":
            identity = kind, slot
        if raw.keys() - FIELDS:
            raise Invalid("invalid_json")
        if state in INACTIVE:
            return None, "skipped_inactive", dict(position, memory_type=kind)
        if state != "active":
            raise Invalid("invalid_state")
        if "recorded_at" in raw and raw["recorded_at"] is None:
            raise Invalid("invalid_time")
        return identity, "ready", canonical(raw, root, source)
    except Invalid as exc:
        return identity, "blocked", dict(position, reason=exc.category)


def parse(snapshots, root, fmt="auto"):
    if fmt not in FORMATS:
        raise ImportErrorCategory("invalid_format")
    candidates = []
    counts = Counter()
    for file in snapshots.sources:
        for line, detected, row in _rows(file, fmt):
            if len(candidates) >= MAX_ITEMS:
                raise ImportErrorCategory("too_many_items")
            pos = dict(source=file.display_source, line=line, slot_key=REDACTED)
            identity, group, value = _candidate(row, root, file.in_repo_rel_path, pos)
            if identity:
                counts[identity] += 1
            candidates.append((identity, group, value, pos, detected))
    result = dict(items=[], blocked=[], skipped_inactive=[], summaries=[])
    for identity, group, value, pos, detected in candidates:
        if identity and counts[identity] > 1:
            result["blocked"].append(dict(pos, reason="duplicate_slot"))
        elif group == "ready":
            result["items"].append(value)
            result["summaries"].append(dict(pos, format=detected, memory_type=identity[0],
                                            code_anchors=value["code_anchors"], preview=value["content"]))
        else:
            result[group].append(value)
    return result
