"""PEP 517 backend. Only literal manifest inputs enter a release build."""
from contextlib import chdir, contextmanager
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
import re
import stat
import tarfile
from tempfile import TemporaryDirectory

from setuptools import build_meta

# Editable installs must reference the real working tree, never the staging tree.
build_editable = build_meta.build_editable
get_requires_for_build_editable = build_meta.get_requires_for_build_editable
prepare_metadata_for_build_editable = build_meta.prepare_metadata_for_build_editable

_CONTROL = {"LICENSE", "pyproject.toml", "docs/PYPI_README.md", "MANIFEST.in", "build_backend.py"}
_PAYLOAD = re.compile(r"src/memweave/(?:py\.typed|(?:\w+/)*\w+\.py|storage/schema(?:_pg)?\.sql|"
                      r"profiles/\w+\.json|web/\w+\.(?:html|css|js))", re.ASCII)


def _read(name):
    path = Path(name)
    for part in (*path.parents, path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Release inputs cannot be links")
    if not path.is_file() or info.st_nlink != 1:
        raise ValueError("Expected a single regular release file")
    return path.read_bytes()


@contextmanager
def _stage():
    with TemporaryDirectory() as temp:
        tree = Path(temp).resolve() / "source"
        names = {}
        for line in _read("MANIFEST.in").decode("utf8").splitlines():
            name = line.removeprefix("include ")
            if (line == name or name.casefold() in names or
                    (name not in _CONTROL and not _PAYLOAD.fullmatch(name))):
                raise ValueError("Use unique literal release file names")
            names[name.casefold()] = name
            target = tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_read(name))
        if not _CONTROL.issubset(names.values()):
            raise ValueError("Incomplete source manifest")
        with chdir(tree):
            yield tuple(names.values())


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    output = str(Path(metadata_directory).resolve())
    with _stage():
        return build_meta.prepare_metadata_for_build_wheel(output, config_settings)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    output = str(Path(wheel_directory).resolve())
    metadata = str(Path(metadata_directory).resolve()) if metadata_directory else None
    with _stage():
        return build_meta.build_wheel(output, config_settings, metadata)


def build_sdist(sdist_directory, config_settings=None):
    # setuptools' sdist includes egg-info even with global exclusions. Keep its
    # Core Metadata, but archive exactly the same inputs as the wheel build.
    output = Path(sdist_directory).resolve()
    output.mkdir(exist_ok=True, parents=True)
    with _stage() as files, TemporaryDirectory() as metadata:
        folder = build_meta.prepare_metadata_for_build_wheel(metadata, config_settings)
        body = (Path(metadata) / folder / "METADATA").read_bytes()
        headers = BytesParser().parsebytes(body, headersonly=True)
        version = headers["Version"]
        if headers["Name"] != "memweave-ai" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise ValueError("Unexpected release identifier")
        base = "memweave_ai-" + version
        path = output / (base + ".tar.gz")
        with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
            for name in ("PKG-INFO", *files):
                data = body if name == "PKG-INFO" else _read(name)
                item = tarfile.TarInfo(base + "/" + name)
                item.size = len(data)
                archive.addfile(item, BytesIO(data))
        return path.name
