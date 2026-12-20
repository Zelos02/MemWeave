"""Bounded client-side Git metadata collection. Never open an anchored file as text."""
import os
import re
import subprocess
import time
from pathlib import Path

from .project_runtime import local_path
from .schemas import relative_code_path

_OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def git_probe(project_root, anchors=(), *, check_index=False) -> dict:
    deadline = time.monotonic() + 2
    try:
        root = local_path(project_root)
        anchors = list(anchors)
        if not (root / ".git").exists():
            return {}
        paths = sorted({relative_code_path(a["rel_path"]) for a in anchors if a.get("rel_path")})
        bases = {a["commit_sha"].lower() for a in anchors if a.get("commit_sha")}
        if (sum(map(len, paths)) > 12000 or len(paths) > 512 or len(bases) > 64
                or any(not _OID.fullmatch(b) for b in bases)):
            return {}
        # Never pass a directory pathspec (which can expand to an entire subtree).
        for name in paths:
            target = root / name
            if target.resolve() != target or target.is_dir():
                return {}
        env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "PATH", "TEMP", "TMP", "WINDIR"}}
        env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_LITERAL_PATHSPECS="1",
                   GIT_ALLOW_PROTOCOL="", GIT_CEILING_DIRECTORIES=str(root.parent))

        def git(*args):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            return subprocess.run(
                ["git", "--no-pager", "--no-replace-objects", "-c", "core.fsmonitor=false",
                 "-c", "core.hooksPath=" + os.devnull, *args], cwd=root,
                check=True, timeout=left, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=env,
            ).stdout

        if check_index:
            # Do not run a repository-defined clean filter during a governance check.
            keys = git("config", "--local", "--no-includes", "--name-only", "--list").lower().splitlines()
            if any(key.startswith((b"filter.", b"include.", b"includeif.", b"extensions.worktreeconfig",
                                   b"core.worktree")) for key in keys):
                return {}
        data = git("rev-parse", "--show-toplevel", "--verify", "HEAD").decode("utf8").splitlines()
        if len(data) != 2 or Path(data[0]).resolve() != root or not _OID.fullmatch(data[1]):
            return {}
        head = data[1]
        if not paths:
            return {"current_commit": head}

        def names(*args):
            output = git(*args, "--", *paths)
            return {name for name in output.decode("utf8").split("\0") if name in paths}

        flags = ("--no-ext-diff", "--no-textconv", "--name-only", "--no-renames", "--ignore-submodules=all", "-z")
        dirty = names("diff", *flags, "--cached", "HEAD") | names("diff", *flags)
        dirty.update(names("ls-files", "--others", "--exclude-standard", "-z"))
        if check_index:
            # A clean diff alone also accepts ignored files, skipped index entries and submodules.
            tracked = set()
            for row in git("ls-tree", "-z", head, "--", *paths).decode("utf8").split("\0"):
                mode, _, name = row.partition("\t")
                if mode.startswith(("100644 blob ", "100755 blob ")):
                    tracked.add(name)
            normal = {line[2:] for line in git("ls-files", "-v", "-z", "--", *paths).decode("utf8").split("\0")
                      if line.startswith("H ")}
            dirty.update(set(paths) - (tracked & normal))
        missing = {}
        for name in paths:
            target = root / name
            if target.resolve() != target:
                dirty.add(name)
            elif not target.is_file():
                missing[name] = None

        changes = {}
        for base in sorted(bases):
            try:
                changes[base] = sorted(dirty if base == head else dirty | names("diff", *flags, base + "..HEAD"))
            except subprocess.CalledProcessError:
                # A shallow/missing base must not hide a later, available comparison.
                continue
        if git("rev-parse", "--verify", "HEAD").decode("ascii").strip() != head:
            return {}
        if time.monotonic() > deadline:
            return {}
        if len(changes) != len(bases):
            return {"current_commit": head, "file_hashes": missing, "changes_by_commit": changes,
                    "working_changes": sorted(dirty)}
        result = {"current_commit": head, "changed_paths": sorted(dirty), "file_hashes": missing}
        if changes:
            result["changes_by_commit"] = changes
            result["changed_paths"] = sorted(dirty.union(*changes.values()))
        return result
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, AttributeError, TypeError):
        return {}
