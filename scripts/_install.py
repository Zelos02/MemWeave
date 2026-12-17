"""Shared standard-library bootstrap. Run through install.ps1 or install.sh."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]


def local_directory(value):
    if (not value or value.startswith(("//", "\\\\")) or re.match(r"^[a-zA-Z][\w+.-]+:", value)
            or any(ord(c) < 32 for c in value)):
        raise argparse.ArgumentTypeError("Specify a local directory")
    path = Path(value).expanduser().absolute()
    if not path.is_dir() or str(path.resolve()).startswith(("//", "\\\\")):
        raise argparse.ArgumentTypeError("Local directory not found")
    return path.resolve()


def interpreter(folder):
    # Do not run pip in a redirected tree, an unrelated directory or the base Python.
    cfg = folder / "pyvenv.cfg"
    scripts = folder / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    if folder.is_symlink() or folder.resolve() != folder:
        raise SystemExit("Refusing a redirected .venv")
    if not folder.exists():
        print("Creating an isolated .venv ...", flush=True)
        venv.EnvBuilder(with_pip=True).create(folder)
    if (not cfg.is_file() or cfg.resolve() != cfg or scripts.resolve() != scripts
            or not python.is_file() or (os.name == "nt" and python.is_symlink())
            or not re.search(r"(?im)^include-system-site-packages\s*=\s*false\s*$", cfg.read_text("utf-8"))):
        raise SystemExit("Expected an isolated .venv. Check the checkout and its Python environment.")
    probe = """import sys, sysconfig
from pathlib import Path
folder = Path(sys.argv[1])
ok = (sys.version_info >= (3, 11) and sys.prefix != sys.base_prefix
      and Path(sys.prefix).resolve() == folder
      and all(Path(sysconfig.get_path(k)).resolve().is_relative_to(folder)
              for k in ('purelib', 'platlib', 'scripts')))
sys.exit(0 if ok else 1)"""
    subprocess.run([python, "-I", "-B", "-c", probe, folder], check=True)
    return python


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--python", help="Bootstrap interpreter selected by the shell")
    parser.add_argument("--wheelhouse", type=local_directory)
    parser.add_argument("--project", type=local_directory)
    parser.add_argument("--clients")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-setup", action="store_true")
    options = parser.parse_args()
    if sys.version_info < (3, 11) or not (ROOT / "pyproject.toml").is_file():
        parser.error("Use Python 3.11+ in a MemWeave checkout")
    wheels = options.wheelhouse
    if wheels is None and os.path.lexists(ROOT / "wheelhouse"):
        try:
            wheels = local_directory(str(ROOT / "wheelhouse"))
        except argparse.ArgumentTypeError as exc:
            parser.error(str(exc))

    # Only this process and its children are affected. Ignore inherited pip targets,
    # indexes, user configuration and Python import paths, including during builds.
    offline = os.environ.get("PIP_NO_INDEX")
    for key in list(os.environ):
        if key.upper().startswith(("PIP_", "PYTHON")):
            del os.environ[key]
    os.environ.update(PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1",
                      PYTHONNOUSERSITE="1", PYTHONSAFEPATH="1")
    install = ["-m", "pip", "install", "--no-input"]
    if wheels or offline:
        os.environ["PIP_NO_INDEX"] = "1"
        install.append("--no-index")
    if wheels:
        install.extend(["--find-links", str(wheels)])
    python = interpreter(ROOT / ".venv")
    command = [python, "-I", "-B"]
    subprocess.run([*command, *install, "-e", "."], cwd=ROOT, check=True)
    if not options.no_setup:
        setup = ["-m", "memweave", "setup"]
        if options.project:
            setup.extend(["--project", str(options.project)])
        if options.clients is not None:
            setup.append("--clients=" + options.clients)
        if options.apply:
            setup.append("--apply")
        subprocess.run([*command, *setup], check=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
    except OSError:
        sys.exit("Installation failed. Check directory permissions and Python venv support.")
