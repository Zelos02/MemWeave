"""Validate a release against the checkout without importing the package."""
import argparse
import ast
import base64
import configparser
import csv
from email.parser import BytesParser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tarfile
import tomllib
import zipfile

from packaging.metadata import Metadata
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
GITHUB = "https://github.com/Zelos02/MemWeave/blob/main/"
RAW = "https://raw.githubusercontent.com/Zelos02/MemWeave/main/"
SEMVER = r"(?:0|[1-9][0-9]*)"
RESOURCES = {
    "py.typed",
    "web/console.html", "web/console.css", "web/console.js",
    "storage/schema.sql", "storage/schema_pg.sql", "web/index.html", "web/studio.js",
    "web/styles.css", "web/dashboard.js", "profiles/academic.json", "profiles/campus_service.json",
    "profiles/coding.json", "profiles/general.json", "profiles/project_collab.json",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_ref(version, event, ref, name, target):
    require(re.fullmatch(rf"{SEMVER}\.{SEMVER}\.{SEMVER}", version), "Expected a stable release")
    if event == "push":
        require(name == "v" + version and ref == "refs/tags/" + name, "Wrong release tag")
    else:
        require(event == "workflow_dispatch" and ref == "refs/heads/main" and name == "main"
                and target in ("testpypi", "pypi"), "Invalid manual release")


def readme():
    body = (ROOT / "docs/PYPI_README.md").read_text("utf8")
    require(body.startswith("# MemWeave\n") and "\x00" not in body and len(body.encode()) < 32768,
            "Invalid project description")
    require(not re.search(r"(?i)<[^>]*>|\\|\[!|^\s*\[[^\]]+\]:", body, re.M), "Unsupported Markdown")
    links = re.findall(r"(!?)\[([^\]\n]+)\]\(([^()\s]+)\)", body)
    require(len(links) == body.count("](") and 1 <= sum(bool(x[0]) for x in links) <= 2,
            "Malformed links or missing illustration")
    for image, _, url in links:
        base = RAW if image else GITHUB
        path = url.removeprefix(base)
        require(url.startswith(base) and re.fullmatch(r"[A-Za-z0-9_./-]+", path)
                and not path.startswith("/") and ".." not in path
                and (re.fullmatch(r"docs/assets/\w+_en\.png", path) if image else
                     path in ("README.md", "README_EN.md", "LICENSE", "docs/LOCAL_PRESETS.md",
                              "docs/THIRD_PARTY_MODEL_NOTICES.md"))
                and (ROOT / path).is_file(), "Broken or noncanonical project link")
    fences = re.findall(r"^```(\w*)$", body, re.M)
    require(fences == ["sh", "", "sh", "", "sh", "", "sh", "", "python", ""], "Unbalanced code fences")
    return body


def project():
    p = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]
    require(p["name"] == "memweave-ai" and p["license"] == "Apache-2.0" and p["license-files"] == ["LICENSE"]
            and "Apache License" in (ROOT / "LICENSE").read_text("utf8"), "Distribution identity or license")
    plugin = json.loads((ROOT / "integrations/antigravity-plugin/plugin.json").read_text("utf8"))
    tree = ast.parse((ROOT / "src/memweave/__init__.py").read_text("utf8"))
    versions = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "__version__" for t in n.targets)]
    require(versions == [p["version"]] == [plugin["version"]], "Release versions differ")
    return p


def metadata(raw, p):
    Metadata.from_email(raw, validate=True)
    msg = BytesParser().parsebytes(raw)
    if int(p["version"].split(".", 1)[0]) >= 1:
        classifiers = set(msg.get_all("Classifier", []))
        require("Development Status :: 5 - Production/Stable" in classifiers
                and "Development Status :: 4 - Beta" not in classifiers,
                "Stable classifier required for >=1.0.0")
    for key, value in {
        "Name": p["name"], "Version": p["version"], "Requires-Python": p["requires-python"],
        "License-Expression": "Apache-2.0", "License-File": "LICENSE",
        "Author": "Zelos02", "Description-Content-Type": "text/markdown",
    }.items():
        require(msg.get_all(key) == [value], "Unexpected " + key)
    require(not msg.get("Author-email") and not msg.get("Maintainer-email"), "Private contact metadata")
    require(set(msg.get_all("Project-URL", [])) == {f"{k}, {v}" for k, v in p["urls"].items()}, "URLs")
    required = {Requirement(d) for d in p["dependencies"]}
    extras = p["optional-dependencies"]
    required.update(Requirement(f'{d}; extra == "{name}"') for name, deps in extras.items() for d in deps)
    require(set(map(Requirement, msg.get_all("Requires-Dist", []))) == required, "Unexpected dependencies")
    require(set(msg.get_all("Provides-Extra", [])) == set(extras), "Extras mismatch")
    description = msg.get_payload(decode=True).decode("utf8").replace("\r\n", "\n")
    require(description.rstrip("\n") == readme().rstrip("\n"), "Description mismatch")


def inputs():
    controls = {"LICENSE", "pyproject.toml", "MANIFEST.in", "build_backend.py", "docs/PYPI_README.md"}
    files = (ROOT / "MANIFEST.in").read_text("utf8").splitlines()
    paths = [s.removeprefix("include ") for s in files]
    require(len({n.casefold() for n in paths}) == len(paths) and controls <= set(paths), "Bad manifest")
    for name in set(paths) - controls:
        require(name.startswith("src/memweave/") and (name[13:] in RESOURCES or
                re.fullmatch(r"src/memweave/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.py", name)), "Non-release input")
    require(all("src/memweave/" + n in paths for n in RESOURCES | {"__init__.py", "__main__.py"}),
            "Missing core resources")
    return {name: (ROOT / name).read_bytes() for name in paths}


def record(items, filename):
    rows = list(csv.reader(io.StringIO(items[filename].decode("utf8"))))
    require(len(rows) == len(items) and {r[0] for r in rows} == items.keys(), "Bad RECORD inventory")
    for name, checksum, size in rows:
        digest = base64.urlsafe_b64encode(hashlib.sha256(items[name]).digest()).decode().rstrip("=")
        expected = ("", "") if name == filename else ("sha256=" + digest, str(len(items[name])))
        require((checksum, size) == expected, "Bad RECORD checksum")


def audit(folder):
    p = project()
    sources = inputs()
    base = "memweave_ai-" + p["version"]
    info = base + ".dist-info/"
    wheel = folder / (base + "-py3-none-any.whl")
    sdist = folder / (base + ".tar.gz")
    require(set(folder.iterdir()) == {sdist, wheel} and not any(f.is_symlink() for f in (sdist, wheel)),
            "Expected exactly one wheel and one sdist")
    with tarfile.open(sdist, "r:gz") as archive:
        entries = archive.getmembers()
        names = {base + "/" + n for n in [*sources, "PKG-INFO"]}
        require(len(entries) == len(names) and {e.name for e in entries} == names and
                all(e.isfile() and not e.linkname and e.size < 10**7 for e in entries), "Unsafe sdist")
        for e in entries:
            data = archive.extractfile(e).read()
            name = e.name.split("/", 1)[1]
            if name == "PKG-INFO":
                metadata(data, p)
            else:
                require(sources[name] == data, "sdist input mismatch")
    payload = {n[4:]: b for n, b in sources.items() if n.startswith("src/")}
    payload[info + "licenses/LICENSE"] = sources["LICENSE"]
    expected = set(payload) | {info + n for n in ("METADATA", "RECORD", "WHEEL", "entry_points.txt", "top_level.txt")}
    with zipfile.ZipFile(wheel) as archive:
        require(len(archive.namelist()) == len(expected) and set(archive.namelist()) == expected and
                all(stat.S_IFMT(e.external_attr >> 16) in (0, stat.S_IFREG) and e.file_size < 10**7
                    for e in archive.infolist()), "Unsafe wheel")
        items = {n: archive.read(n) for n in expected}
    require(all(items[n] == b for n, b in payload.items()), "Wheel payload mismatch")
    metadata(items[info + "METADATA"], p)
    record(items, info + "RECORD")
    scripts = configparser.ConfigParser(interpolation=None)
    scripts.read_string(items[info + "entry_points.txt"].decode())
    require(scripts.sections() == ["console_scripts"] and dict(scripts["console_scripts"]) == p["scripts"],
            "Unexpected entry points")
    require(items[info + "top_level.txt"].strip() == b"memweave", "Unexpected top-level packages")
    return {path.name: {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size,
                        "members": sorted(members)} for path, members in ((sdist, names), (wheel, expected))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", action="store_true")
    parser.add_argument("--dist", type=Path)
    args = parser.parse_args()
    version = project()["version"]
    readme()
    if args.event:
        check_ref(version, os.getenv("GITHUB_EVENT_NAME"), os.getenv("GITHUB_REF"),
                  os.getenv("GITHUB_REF_NAME"), os.getenv("RELEASE_TARGET"))
    if args.dist:
        print(json.dumps(audit(args.dist), indent=2))
