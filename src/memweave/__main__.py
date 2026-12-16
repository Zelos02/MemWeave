"""Start a single-worker MemWeave server or inspect its configuration."""

import argparse
from pathlib import Path

import uvicorn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    commands = parser.add_subparsers(dest="command")
    doctor = commands.add_parser("doctor", help="Inspect local settings without starting services")
    doctor.add_argument("--json", action="store_true", dest="as_json")
    doctor.add_argument("--env-file", type=Path)
    doctor.add_argument("--db-path", type=Path)
    args = parser.parse_args()
    if args.command == "doctor":
        from .doctor import diagnose

        return diagnose(args.env_file, args.db_path, as_json=args.as_json)
    uvicorn.run("memweave.api.app:app", host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    raise SystemExit(main())
