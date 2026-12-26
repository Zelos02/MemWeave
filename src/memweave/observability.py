"""Per-process liveness, readiness and bounded Prometheus series."""

from collections import Counter
from threading import Lock
from time import monotonic

from . import __version__

_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
_METHODS = frozenset({"GET", "POST", "PATCH", "PUT", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"})
_REASONS = ("missing_or_invalid_token", "insufficient_role", "tenant_denied", "invalid_origin",
            "rate_limited", "concurrency_limited", "body_too_large")


class RepositoryLifecycle:
    """Remember application shutdown even when the driver has no persistent connection."""

    closed = False

    def close(self):
        self.closed = True
        super().close()


def probe_database(repo):
    """The existing read transactions return sqlite3.Row or psycopg dict_row."""
    try:
        if getattr(repo, "closed", False) or (hasattr(repo, "path") and repo.path.stat().st_size < 100):
            return False
        with repo._connection(write=False) as connection:
            row = connection.execute("SELECT 1").fetchone()
            value = next(iter(row.values())) if isinstance(row, dict) else row[0]
            if hasattr(repo, "schema"):
                # Never fall through search_path into the extension's schema.
                from psycopg import sql

                query = sql.SQL("SELECT 1 FROM {}.turns LIMIT 1").format(sql.Identifier(repo.schema))
            else:
                query = "SELECT 1 FROM turns LIMIT 1"
            connection.execute(query).fetchone()
            return value == 1 and not getattr(repo, "closed", False)
    except Exception:
        return False


def _escape(value):
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Metrics:
    def __init__(self, config, routes, tools):
        self.backend = "postgres" if config.postgres_dsn else "sqlite"
        self.mode = config.mode
        self._routes = frozenset(routes)
        self._tools = frozenset(tools)
        self._start = monotonic()
        self._lock = Lock()
        self._ready = 0
        self._requests = Counter()
        self._durations = {}
        self._calls = Counter()
        self._rejections = Counter()

    def ready(self, ok):
        with self._lock:
            self._ready = int(ok)

    def reject(self, reason):
        if reason in _REASONS:
            with self._lock:
                self._rejections[reason] += 1

    def call(self, tool, status):
        name = tool if isinstance(tool, str) and tool in self._tools else "unknown"
        with self._lock:
            self._calls[name, status if status in ("ok", "denied") else "error"] += 1

    def request(self, method, route, status, elapsed):
        method = method if method in _METHODS else "OTHER"
        route = route if route in self._routes else "unmatched"
        group = f"{status // 100}xx" if 200 <= status <= 599 else "5xx"
        with self._lock:
            self._requests[method, route, group] += 1
            if route not in self._durations:
                self._durations[route] = [0] * len(_BUCKETS) + [0, 0.0]
            bins = self._durations[route]
            for i, bound in enumerate(_BUCKETS):
                if elapsed <= bound:
                    bins[i] += 1
            bins[-2] += 1
            bins[-1] += elapsed

    def render(self):
        with self._lock:
            ready = self._ready
            requests = self._requests.copy()
            durations = {k: tuple(v) for k, v in self._durations.items()}
            calls, rejections = self._calls.copy(), self._rejections.copy()
        lines = []

        def family(name, kind, help_text):
            name = "memweave_" + name
            lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"))
            return name

        info = family("info", "gauge", "Build and active service configuration.")
        lines.append(f'{info}{{version="{__version__}",mode="{self.mode}",backend="{self.backend}"}} 1')
        uptime = family("uptime_seconds", "gauge", "Elapsed seconds since application startup.")
        lines.append(f"{uptime} {monotonic() - self._start:.6f}")
        gauge = family("ready_status", "gauge", "Whether the latest database probe succeeded.")
        lines.append(f"{gauge} {ready}")
        http = family("http_requests_total", "counter", "Completed HTTP requests.")
        for (method, route, status), n in sorted(requests.items()):
            lines.append(f'{http}{{method="{method}",route="{_escape(route)}",status_class="{status}"}} {n}')
        hist = family("http_request_duration_seconds", "histogram", "HTTP duration including response streaming.")
        for route, bins in sorted(durations.items()):
            label = f'route="{_escape(route)}"'
            for bound, n in zip((*_BUCKETS, "+Inf"), bins[:-1], strict=True):
                lines.append(f'{hist}_bucket{{{label},le="{bound}"}} {n}')
            lines.extend((f"{hist}_sum{{{label}}} {bins[-1]:.9f}", f"{hist}_count{{{label}}} {bins[-2]}"))
        mcp = family("mcp_calls_total", "counter", "MCP tool calls by outcome.")
        for (tool, status), n in sorted(calls.items()):
            lines.append(f'{mcp}{{tool="{tool}",status="{status}"}} {n}')
        denied = family("auth_rejections_total", "counter", "Rejected authorization attempts.")
        for reason in _REASONS:
            lines.append(f'{denied}{{reason="{reason}"}} {rejections[reason]}')
        return "\n".join(lines) + "\n"
