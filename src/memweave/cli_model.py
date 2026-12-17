"""Status and explicit, checksum-pinned preparation of local ONNX models."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from . import local_embed as embed
from . import model_download as remote


@dataclass(frozen=True)
class Model:
    folder: str
    upstream: str
    revision: str
    prefix: str
    hashes: dict[str, str]
    megabytes: int
    weight_limit: int

    def sources(self, name, source, mirror):
        if source != "huggingface":
            yield f"{remote.GITHUB}/{self.prefix}-{name}"
        if source != "github-release":
            relative = "onnx/" + name if name.endswith(".onnx") else name
            yield f"{mirror or remote.HUB}/{self.upstream}/resolve/{self.revision}/{relative}"


MODELS = {
    "e5": Model(embed.DEFAULT_MODEL, embed.DEFAULT_MODEL, embed.REVISION, "e5-small", embed.SHA256, 135, 160),
    "bge": Model(embed.BGE_MODEL, "Xenova/bge-m3", embed.BGE_REVISION, "bge-m3", embed.BGE_SHA256, 585, 650),
}
SOURCES = ("auto", "github-release", "huggingface")


def safe_path(value):
    raw = str(value)
    if (not raw or re.match(r"^[/\\]{2}|^[a-zA-Z][\w+.-]+:", raw)
            or any(ord(c) < 32 for c in raw) or ".." in Path(raw).parts):
        raise ValueError("Use a local path")
    path = Path(raw).expanduser().absolute()
    if str(path).startswith(("//", "\\\\")):
        raise ValueError("Remote path")
    for part in [*reversed(path.parents), path]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not stat.S_ISDIR(info.st_mode) and (part != path or not stat.S_ISREG(info.st_mode)
                                                        or info.st_nlink != 1))):
            raise ValueError("Unsafe model path")
    return path


def cache_root(directory=None):
    if directory is None:
        directory = os.environ.get("MEMWEAVE_LOCAL_EMBED_CACHE_DIR") or "~/.cache/memweave"
    root = safe_path(directory)
    if root.exists() and not root.is_dir():
        raise ValueError("Invalid cache")
    return root


def _limit(model, name):
    return (model.weight_limit if name.endswith(".onnx") else 32) * 1024**2


def status(alias, directory=None):
    model = MODELS[alias]
    root = cache_root(directory)
    deps = {n: find_spec(n) is not None for n in ("sqlite_vec", "onnxruntime", "tokenizers", "numpy")}
    files = {}
    for name, expected in model.hashes.items():
        path = safe_path(root / model.folder / name)
        valid = False
        if path.is_file() and path.stat().st_size <= _limit(model, name):
            with path.open("rb") as stream:
                valid = hashlib.file_digest(stream, "sha256").hexdigest() == expected
        files[name] = {"exists": path.is_file(), "verified": valid, "attachment": f"{model.prefix}-{name}",
                       "sha256": expected}
    cached = all(item["verified"] for item in files.values())
    return {"model": model.folder, "revision": model.revision, "dependencies": deps, "files": files,
            "cached": cached, "ready": cached and all(deps.values())}


def _local_chunks(directory, model, name):
    for candidate in (directory / model.folder / name, directory / f"{model.prefix}-{name}", directory / name):
        path = safe_path(candidate)
        if path.is_file():
            with path.open("rb") as stream:
                yield os.fstat(stream.fileno()).st_size
                yield from iter(lambda: stream.read(256 * 1024), b"")
            return
    raise FileNotFoundError("Missing model input")


def _stage(path, stream, limit, expected):
    digest = hashlib.sha256()
    count = 0
    with closing(stream), path.open("wb") as sink:
        size = next(stream)
        if size is not None and not 0 < size <= limit:
            raise ValueError("Invalid content length")
        for block in stream:
            count += len(block)
            if count > limit:
                raise ValueError("Model file too large")
            sink.write(block)
            digest.update(block)
        if (size is not None and count != size) or digest.hexdigest() != expected:
            raise ValueError("Model checksum mismatch")
        sink.flush()
        os.fsync(sink.fileno())


@contextmanager
def _model_lock(path):
    # Importing portalocker probes the temp directory for its semaphore defaults.
    # Read-only CLI operations must never create that probe file.
    import portalocker

    try:
        with portalocker.Lock(str(path), mode="a", timeout=60):
            yield
    except portalocker.exceptions.LockException as exc:
        raise RuntimeError("Model cache lock unavailable") from exc


def _prepare(alias, root, directory, source, mirror):
    model = MODELS[alias]
    root.mkdir(parents=True, exist_ok=True)
    lock = safe_path(root / f".{model.prefix}.lock")
    with _model_lock(lock):
        if status(alias, root)["cached"]:
            return True
        # Validate the entire pair before publishing anything. A valid file is immutable
        # under the pinned digest, so readers can never observe a different valid pair.
        with tempfile.TemporaryDirectory(dir=root, prefix=".model-") as tmp:
            for name, expected in model.hashes.items():
                staged = Path(tmp) / name
                limit = _limit(model, name)
                if directory is not None:
                    _stage(staged, _local_chunks(directory, model, name), limit, expected)
                    continue
                for url in model.sources(name, source, mirror):
                    try:
                        _stage(staged, remote.chunks(url), limit, expected)
                        break
                    except remote.Unavailable:
                        continue
                else:
                    raise remote.Unavailable("Model sources unavailable")
            folder = safe_path(root / model.folder)
            folder.mkdir(parents=True, exist_ok=True)
            targets = [safe_path(folder / name) for name in model.hashes]
            if any(path.is_dir() for path in targets):
                raise ValueError("Unexpected directory")
            for path in targets:
                (Path(tmp) / path.name).replace(safe_path(path))
    return False


def _report(alias, args):
    root = cache_root(args.cache_dir)
    mirror = remote.mirror_url(args.hf_mirror) if args.hf_mirror is not None else None
    model = MODELS[alias]
    report = {"model": alias, "source": "local" if args.model_dir is not None else args.source,
              "size_mb": model.megabytes, "already_cached": status(alias, root)["cached"]}
    if report["already_cached"]:
        return dict(report, cached=True)
    directory = None
    if args.model_dir is not None:
        directory = safe_path(args.model_dir)
        if not directory.is_dir():
            raise ValueError("Invalid model directory")
    elif not args.yes:
        if args.as_json or not sys.stdin or not sys.stdin.isatty():
            return dict(report, cached=False, plan="Download requires explicit --yes")
        answer = input(f"Download {alias} (~{model.megabytes} MB) via {args.source} and verify SHA-256? [y/N] ")
        if answer.strip().lower() not in ("yes", "y"):
            return dict(report, cached=False, cancelled=True)
    hit = _prepare(alias, root, directory, args.source, mirror)
    return dict(report, cached=True, already_cached=hit)


def run(args):
    try:
        if args.operation == "status":
            aliases = MODELS if args.model == "all" else [args.model]
            report = {"models": {a: status(a, args.cache_dir) for a in aliases}}
        else:
            report = _report(args.model, args)
    except (ValueError, OSError, RuntimeError, EOFError, KeyboardInterrupt):
        print(json.dumps({"error": "Model preparation failed. Check HTTPS source, local files, SHA-256 and cache."}))
        return 2
    print(json.dumps(report, indent=None if args.as_json else 2))
    return 0


def register(commands):
    model = commands.add_parser("model", help="Inspect or explicitly prepare offline models")
    operations = model.add_subparsers(dest="operation", required=True)
    inspect = operations.add_parser("status", allow_abbrev=False)
    inspect.add_argument("--model", choices=(*MODELS, "all"), default="all")
    download = operations.add_parser("download", allow_abbrev=False)
    download.add_argument("model", choices=MODELS)
    download.add_argument("--source", choices=SOURCES, default="auto")
    download.add_argument("--model-dir")
    download.add_argument("--hf-mirror")
    download.add_argument("--yes", action="store_true", help="Authorize network access for this download")
    for command in (inspect, download):
        command.add_argument("--cache-dir")
        command.add_argument("--json", action="store_true", dest="as_json")
