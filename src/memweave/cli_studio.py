"""Run Studio on a pre-bound numeric loopback socket, without starting the demo runtime."""
import socket
import sqlite3
import sys
import webbrowser

import uvicorn


def register(commands):
    parser = commands.add_parser("studio", allow_abbrev=False,
                                 help="Browse a local project in Studio (read-only by default)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--project", metavar="DIR", help="Project folder (default: current directory)")
    source.add_argument("--db-path", metavar="PATH", help="Existing local SQLite file, without Git checks")
    source.add_argument("--all", action="store_true", help="Browse the local workspace (read-only)")
    source.add_argument("--projects", metavar="DIR", nargs="+", help="Open selected projects without registering")
    parser.add_argument("--host", dest="studio_host", choices=("127.0.0.1", "::1"), help="Numeric loopback only")
    parser.add_argument("--port", type=int, default=8765, help="Port (default: 8765, use 0 for automatic)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser")
    parser.add_argument("--no-verify", action="store_true", help="Disable read-only Git anchor checks")
    parser.add_argument("--allow-write", action="store_true",
                        help="Enable controlled local decision changes with --project (default: read-only)")


def run(args):
    multi = args.all or args.projects is not None
    if multi and args.allow_write:
        print("Workspaces are read-only. Use memweave studio --project DIR --allow-write.", file=sys.stderr)
        return 2
    if args.allow_write and (args.db_path is not None or not args.project):
        print("--allow-write requires --project DIR and cannot be used with --db-path.", file=sys.stderr)
        return 2

    from .api.studio_console import create_app, create_workspace_app
    from .project_runtime import project_database
    from .studio_readonly import Reader, checked_path, snapshot

    host = args.studio_host or args.host
    if host not in ("127.0.0.1", "::1") or args.host not in ("127.0.0.1", "::1") or not 0 <= args.port <= 65535:
        print("Use numeric loopback and a port between 0 and 65535.", file=sys.stderr)
        return 2
    try:
        if multi:
            from . import workspace_registry as workspace
            workspace.workspace_home()
            entries = workspace.freeze(workspace.discover_projects() if args.all else
                                       (workspace.project_entry(item) for item in args.projects))
        else:
            root = checked_path(args.project or ".") if args.db_path is None else None
            if root is not None and not root.is_dir():
                raise ValueError
            if args.allow_write:
                from .studio_write import project_path
                project_path(root)
            path = checked_path(project_database(root) if root else args.db_path)
            with snapshot(path) as db:
                Reader(db, {})
    except (OSError, ValueError, RuntimeError, sqlite3.Error, TypeError, OverflowError):
        if multi:
            print("Cannot open workspace. Check projects.json and local directories. "
                  "Use memweave projects add DIR or --projects DIR.", file=sys.stderr)
            return 2
        print("Cannot read a complete local MemWeave database. Check the database and WAL, "
              "run memweave setup --project . or use memweave for the demo.", file=sys.stderr)
        return 2
    ipv6 = host == "::1"
    try:
        with socket.socket(socket.AF_INET6 if ipv6 else socket.AF_INET, socket.SOCK_STREAM) as sock:
            if ipv6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((host, args.port))
            port = sock.getsockname()[1]
            if multi:
                app = create_workspace_app(entries, port=port, verify=not args.no_verify)
            else:
                app = create_app(path, root=root, verify=not args.no_verify and root is not None, port=port,
                                 allow_write=args.allow_write)
            url = f"http://{'[::1]' if ipv6 else host}:{port}/"
            config = uvicorn.Config(app, host=host, port=port, proxy_headers=False, server_header=False,
                                    ws="none", http="h11", access_log=False, log_level="critical",
                                    lifespan="off", timeout_keep_alive=3)
            sock.listen(64)
            mode = "write-enabled" if args.allow_write else "read-only"
            print(f"MemWeave Studio ({mode}) {url}", flush=True)
            if not args.no_browser and sys.stdin and sys.stdin.isatty() and sys.stdout.isatty():
                try:
                    webbrowser.open(url, new=2)
                except (OSError, webbrowser.Error):
                    pass
            uvicorn.Server(config).run(sockets=[sock])
    except KeyboardInterrupt:
        return 0
    except OSError:
        print("Cannot start Studio. Check that the selected loopback port is available.", file=sys.stderr)
        return 2
    return 0
