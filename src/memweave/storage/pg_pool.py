"""Bounded PostgreSQL pools. Transactions belong to the borrower."""
from __future__ import annotations

from contextlib import contextmanager, suppress
import importlib.util
import logging
import math
from threading import Condition, Lock
from time import monotonic

logger = logging.getLogger(__name__)
_notice_lock = Lock()
_notified = False


def _fallback_notice():
    global _notified
    with _notice_lock:
        if _notified:
            return
        _notified = True
    logger.info("Using the built-in PostgreSQL pool. Install memweave-ai[postgres] for psycopg_pool.")


def _healthy(conn):
    return not conn.closed and not conn.broken


def _reset(conn):
    try:
        if not _healthy(conn):
            return False
        # libpq's IDLE is zero. Do not import the driver in the fallback test path.
        if conn.info.transaction_status != 0:
            conn.rollback()
        return _healthy(conn) and conn.info.transaction_status == 0
    except Exception:
        return False


def _discard(conn):
    with suppress(Exception):
        conn.close()


class PGConnectionPool:
    def __init__(self, dsn, row_factory, min_size=1, max_size=8, timeout=10.0,
                 max_lifetime=3600.0, connect_fn=None, prefer_psycopg_pool=True):
        if (type(min_size) is not int or type(max_size) is not int or not 0 <= min_size <= 64
                or not max(1, min_size) <= max_size <= 128):
            raise ValueError("Invalid PostgreSQL pool sizes")
        if (type(timeout) not in (int, float) or not 0 < timeout <= 120
                or not math.isfinite(max_lifetime) or max_lifetime <= 0):
            raise ValueError("Invalid PostgreSQL pool timeout or lifetime")
        self._dsn, self._row_factory = dsn, row_factory
        self._max_size, self._timeout, self._lifetime = max_size, timeout, max_lifetime
        self._condition = Condition()
        self._closed = False
        self._idle = []
        self._size = 0  # includes reservations for connections being established
        self._pool = None
        if prefer_psycopg_pool and importlib.util.find_spec("psycopg_pool") is not None:
            from psycopg_pool import ConnectionPool

            self._pool = ConnectionPool(
                dsn, min_size=min_size, max_size=max_size, timeout=timeout,
                max_lifetime=max_lifetime, kwargs={"row_factory": row_factory}, open=True,
            )
            self.backend = "psycopg_pool"
        else:
            if connect_fn is None:
                from psycopg import connect
                connect_fn = connect
            self._connect = connect_fn
            self.backend = "builtin"
            _fallback_notice()

    @property
    def closed(self):
        with self._condition:
            return self._closed

    def _free_slot(self):
        with self._condition:
            self._size -= 1
            self._condition.notify()

    def _borrow(self):
        deadline = monotonic() + self._timeout
        while True:
            with self._condition:
                if self._closed:
                    raise RuntimeError("PostgreSQL pool is closed")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("PostgreSQL pool checkout timed out")
                if self._idle:
                    conn, born = self._idle.pop()
                elif self._size < self._max_size:
                    self._size += 1
                    break
                else:
                    self._condition.wait(remaining)
                    continue
            if _healthy(conn) and monotonic() - born < self._lifetime:
                return conn, born
            _discard(conn)
            self._free_slot()
        try:
            conn = self._connect(self._dsn, row_factory=self._row_factory)
        except BaseException:
            self._free_slot()
            raise
        if self.closed or not _healthy(conn):
            _discard(conn)
            self._free_slot()
            raise RuntimeError("PostgreSQL connection unavailable")
        return conn, monotonic()

    @contextmanager
    def connection(self):
        if self._pool is not None:
            conn = self._pool.getconn()
            try:
                yield conn
            finally:
                if not _reset(conn):
                    _discard(conn)
                self._pool.putconn(conn)
            return

        conn, born = self._borrow()
        try:
            yield conn
        finally:
            reusable = _reset(conn) and monotonic() - born < self._lifetime
            with self._condition:
                keep = reusable and not self._closed
                if keep:
                    self._idle.append((conn, born))
                    self._condition.notify()
            if not keep:
                _discard(conn)
                self._free_slot()

    def close(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            idle, self._idle = self._idle, []
            self._size -= len(idle)
            self._condition.notify_all()
        if self._pool is not None:
            self._pool.close()
        for conn, _ in idle:
            _discard(conn)
