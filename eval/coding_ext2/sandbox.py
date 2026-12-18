"""Closed, reproducible git object graphs. Never change the caller's worktree."""

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import zlib
from contextlib import contextmanager
from pathlib import Path

from .corpus import digest


@contextmanager
def scratch():
    # chmod before deletion on Windows. No retry of a failed operation.
    path = Path(tempfile.mkdtemp(prefix="ext2-")).resolve()
    try:
        yield path
    finally:
        if os.name == "nt":
            for base, _, names in os.walk(path):
                for name in names:
                    file = Path(base, name)
                    if not file.is_symlink() and not file.stat().st_mode & stat.S_IWRITE:
                        file.chmod(stat.S_IWRITE | stat.S_IREAD)
        shutil.rmtree(path)
        if path.exists():
            raise RuntimeError("Scratch directory survived cleanup")


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_CEILING_DIRECTORIES=str(root.parent),
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_AUTHOR_DATE="1700000000 +0000", GIT_COMMITTER_DATE="1700000000 +0000")
    return subprocess.run(["git", "--no-replace-objects", "-c", "core.autocrlf=false", "-c",
                           "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args],
                          cwd=root, check=True, env=env, timeout=12, stdin=subprocess.DEVNULL,
                          capture_output=True).stdout.decode("utf8").strip()


def put(root, kind, body):
    raw = f"{kind} {len(body)}\0".encode() + body
    oid = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
    path = root / ".git" / "objects" / oid[:2] / oid[2:]
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(zlib.compress(raw))
    return oid


def tree(root, files):
    entries = {}
    for path, data in files.items():
        first, sep, rest = path.partition("/")
        if sep:
            entries.setdefault(first, {})[rest] = data
        else:
            entries[first] = data
    result = bytearray()
    for name, data in sorted(entries.items()):
        if isinstance(data, dict):
            mode, ref = "40000", tree(root, data)
        else:
            mode, ref = "100644", put(root, "blob", data)
        result.extend(f"{mode} {name}\0".encode() + bytes.fromhex(ref))
    return put(root, "tree", bytes(result))


def snapshot(root, files, seq, message, parent=""):
    author = f"Fixture <fixture@example.invalid> {1700000000 + 60 * seq} +0000"
    base = f"parent {parent}\n" if parent else ""
    body = (f"tree {tree(root, files)}\n{base}author {author}\ncommitter {author}\n\n{message}\n")
    return put(root, "commit", body.encode())


def checkout(root, files, head, *, shallow=False):
    meta = root / ".git"
    (meta / "refs/heads/main").write_bytes((head + "\n").encode())
    if shallow:
        (meta / "shallow").write_bytes((head + "\n").encode())
    git(root, "read-tree", "--reset", "-u", head)
    if any((root / name).read_bytes() != data for name, data in files.items()):
        raise AssertionError("Checkout did not preserve bytes")


def initialize(root):
    root.mkdir()
    git(root, "init", "-q", "--template=", "--initial-branch=main", "--object-format=sha1")
    with (root / ".git/config").open("ab") as config:
        config.write(f"\n[core]\n\tautocrlf = false\n\thooksPath = {os.devnull}\n".encode())


def history(temp, scene):
    paths = scene["paths"]
    package, func, params, before, after = scene["code"]
    root, shallow, absent = (temp / part for part in ("project", "shallow", "export"))
    initialize(root)
    initialize(shallow)

    def logic(expr):
        return f"def {func}({params}):\n    return {expr}\n".encode()

    files = {
        package + "/__init__.py": f"from .{func}_policy import {func}\n".encode(),
        paths["edit"]: logic(before),
        paths["rename"]: b"def normalize(label):\n    return label.strip()\n",
        paths["delete"]: b"def fallback(values):\n    return next(iter(values), None)\n",
        paths["dirty"]: b"def parse(value):\n    return value.split(',')\n",
        paths["staged"]: b"def display(value):\n    return str(value)\n",
        paths["sibling"]: f"def service():\n    return '{scene['name']}'\n".encode(),
        paths["neighbor"]: b"LEVEL = 0\n",
    }
    base = parent = snapshot(root, files, 0, "Introduce " + package)
    for seq in range(1, 4):
        files[paths["neighbor"]] = f"LEVEL = {seq}\n".encode()
        parent = snapshot(root, files, seq, "Adjust diagnostics", parent)
    files[paths["edit"]] = logic(after)
    files[paths["added"]] = b"def count(rows):\n    return len(rows)\n"
    parent = snapshot(root, files, 4, "Revise policy and add counters", parent)
    files[paths["renamed"]] = files.pop(paths["rename"])
    parent = snapshot(root, files, 5, "Promote helper", parent)
    del files[paths["delete"]]
    head = snapshot(root, files, 6, "Remove obsolete fallback", parent)
    # Only materialize the final tree and its one commit in the depth-one repository.
    assert head == snapshot(shallow, files, 6, "Remove obsolete fallback", parent)
    checkout(root, files, head)
    checkout(shallow, files, head, shallow=True)
    exported = absent / paths["sibling"]
    exported.parent.mkdir(parents=True)
    exported.write_bytes(files[paths["sibling"]])
    (root / paths["dirty"]).write_bytes(b"def parse(value):\n    return value.splitlines()\n")
    (root / paths["staged"]).write_bytes(b"def display(value):\n    return repr(value)\n")
    git(root, "add", "--", paths["staged"])
    topology = git(root, "rev-list", "--parents", "--reverse", "HEAD").splitlines()
    assert len(topology) == 7 and topology[0] == base
    assert all(b.split()[1:] == [a.split()[0]] for a, b in zip(topology, topology[1:]))
    assert git(shallow, "rev-list", "HEAD") == head
    assert not (shallow / ".git/objects" / base[:2] / base[2:]).exists()
    staged = git(root, "diff", "--cached", "--name-only")
    dirty = git(root, "diff", "--name-only")
    assert (staged, dirty) == (paths["staged"], paths["dirty"])
    record = dict(base=base, head=head, topology=topology, index=git(root, "ls-files", "--stage"),
                  staged=staged, dirty=dirty,
                  files={f: digest((root / f).read_bytes()) for f in sorted(files)})
    return dict(normal=root, shallow=shallow, absent=absent), record


def build(scene, operations):
    from memweave.git_probe import git_probe

    with scratch() as temp:
        roots, record = history(temp, scene)
        probes = {}
        for op in operations:
            anchor = dict(commit_sha=record["base"])
            if op != "commit":
                anchor["rel_path"] = scene["paths"].get(op, scene["paths"]["sibling"])
            root = roots.get(op, roots["normal"])
            state = git_probe(root, [anchor])
            if op == "absent":
                assert state == {}
            else:
                assert state["current_commit"] == record["head"]
                if op == "shallow":
                    assert state["changes_by_commit"] == {} and "changed_paths" not in state
                elif op != "commit":
                    assert state["changed_paths"] == ([] if op == "sibling" else [anchor["rel_path"]])
                    assert (anchor["rel_path"] in state["file_hashes"]) == (op in {"delete", "rename"})
            probes[op] = dict(anchor=anchor, state=state)
        record["probes"] = probes
    return record


def check_rebuilds():
    from .corpus import scenes

    results = []
    for split in ("dev", "test"):
        for scene in scenes(split):
            ops = ("edit", "rename", "delete", "dirty", "staged", "commit", "sibling", "absent", "shallow")
            first = build(scene, ops)
            second = build(scene, ops)
            if first != second:
                raise ValueError("Nondeterministic Git state")
            results.append(dict(scene=scene["name"], split=split, sha256=digest(first), **first))
    return results
