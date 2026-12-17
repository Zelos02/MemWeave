"""Shared standard-library bootstrap. Run through install.ps1 or install.sh."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]


def local_directory(value):
    if (not value or re.match(r"^[/\\]{2}|^[a-zA-Z][\w+.-]+:", value)
            or any(ord(c) < 32 for c in value)):
        raise argparse.ArgumentTypeError("Specify a local directory")
    path = Path(value).expanduser().absolute()
    if not path.is_dir() or str(path.resolve()).startswith(("//", "\\\\")):
        raise argparse.ArgumentTypeError("Local directory not found")
    return path.resolve()


def model_directory(value):
    path = local_directory(value)
    if path != Path(value).expanduser().absolute():
        raise argparse.ArgumentTypeError("Use a local model directory without redirects")
    return path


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


def select_preset(command, options, offline):
    if options.mode == "openai":
        return ""
    if options.fast_only or options.preset in ("local-fast", ""):
        return "local-fast" if options.fast_only else options.preset
    preset = options.preset or "local-hybrid"
    model = "bge" if preset == "query-pro-bge" else "e5"
    size = 585 if model == "bge" else 135
    model_cli = [*command, "-m", "memweave", "model"]

    def ready():
        try:
            raw = subprocess.check_output([*model_cli, "status", "--model", model, "--json"])
            value = json.loads(raw)["models"][model]["ready"]
            if not isinstance(value, bool):
                raise ValueError("Invalid model status")
            return value
        except (subprocess.CalledProcessError, ValueError, KeyError, TypeError):
            # A failed inspection must never authorize a new network attempt.
            if preset != "local-hybrid":
                raise SystemExit("Cannot verify the selected model. Check the cache before retrying.") from None
            return None

    state = ready()
    if state is None:
        print("Cannot verify the model cache. Check its path and permissions.", flush=True)
        return "local-fast"
    if state:
        return preset
    download = [*model_cli, "download", model, "--source", options.model_source, "--json"]
    authorized = False
    reason = "Model download not authorized or offline install."
    if options.model_dir:
        download.extend(["--model-dir", str(options.model_dir)])
        authorized = True
    elif not offline:
        if options.hf_mirror is not None:
            download.append("--hf-mirror=" + options.hf_mirror)
        authorized = options.yes
        if not authorized and not options.no_setup and sys.stdin and sys.stdin.isatty():
            print(f"Prepare {model} (~{size} MB), SHA-256 verified, offline CPU inference at no API cost.")
            print("Source:", options.model_source, "(auto: GitHub models-v1, then HuggingFace or selected mirror)")
            try:
                authorized = input("Download now? [y/N] ").strip().lower() in ("y", "yes")
            except EOFError:
                authorized = False
        if authorized:
            download.append("--yes")
    if authorized:
        result = subprocess.run(download, stdout=subprocess.PIPE)
        if not result.returncode and ready():
            return preset
        reason = "Model verification, download or local dependencies failed."
    if preset != "local-hybrid":
        raise SystemExit(f"{reason} Prepare {model} before enabling {preset}.")
    print(reason, flush=True)
    return "local-fast"


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--python", help="Bootstrap interpreter selected by the shell")
    parser.add_argument("--wheelhouse", type=local_directory)
    parser.add_argument("--project", type=local_directory)
    parser.add_argument("--clients")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-setup", action="store_true")
    parser.add_argument("--fast-only", action="store_true", help="Base install and offline BM25 only")
    parser.add_argument("--model-dir", type=model_directory)
    parser.add_argument("--hf-mirror")
    parser.add_argument("--model-source", choices=("auto", "github-release", "huggingface"), default="auto")
    parser.add_argument("--preset", choices=("", "local-fast", "local-hybrid", "query-pro", "query-pro-bge",
                                             "cognitive-offline", "cognitive-full", "cognitive-compact"))
    parser.add_argument("--mode", choices=("local", "openai"), default="local")
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--yes", action="store_true", help="Authorize model download only")
    options = parser.parse_args()
    if options.hf_mirror is not None and not options.hf_mirror.strip():
        parser.error("Specify an HTTPS mirror origin")
    if options.mode == "openai" and (options.fast_only or options.preset):
        parser.error("openai cannot use a local preset")
    if options.fast_only and options.preset not in (None, "local-fast"):
        parser.error("--fast-only requires local-fast")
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
    offline = bool(wheels or offline or options.model_dir)
    if offline:
        os.environ["PIP_NO_INDEX"] = "1"
        install.append("--no-index")
    if wheels:
        install.extend(["--find-links", str(wheels)])
    python = interpreter(ROOT / ".venv")
    command = [python, "-I", "-B"]
    base = options.fast_only or options.mode == "openai" or options.preset in ("local-fast", "")
    pip = [*command, *install, "-e"]
    if not base and subprocess.run([*pip, ".[local-embed]"], cwd=ROOT).returncode:
        if options.preset not in (None, "local-hybrid"):
            raise SystemExit("The selected preset requires local-embed. Complete your wheelhouse and retry.")
        print("Missing local-embed dependencies. Supply all wheels or use --fast-only.", flush=True)
        base = True
        options.fast_only = True
    if base:
        subprocess.run([*pip, "."], cwd=ROOT, check=True)
    preset = select_preset(command, options, offline)
    if preset == "local-fast":
        print("Using local-fast (offline BM25). To upgrade, install the extra in this venv from the checkout:")
        print('  python -m pip install -e ".[local-embed]"')
        print("Then, in the target project:")
        print("  memweave model download e5")
        print("  memweave setup --project . --preset local-hybrid --replace --apply", flush=True)
    if not options.no_setup:
        setup = ["-m", "memweave", "setup"]
        interactive = not (options.apply or options.project or options.clients or options.replace or options.yes)
        if interactive and sys.stdin and sys.stdin.isatty():
            setup.append("--interactive")
        if options.mode != "local":
            setup.extend(["--mode", options.mode])
        elif not ("--interactive" in setup and preset == "local-hybrid" and options.preset is None):
            setup.extend(["--preset", preset])
        if options.replace:
            setup.append("--replace")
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
