"""Pool failure paths and real PostgreSQL migration, ANN and failover checks."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.episodes import build_episodes
from memweave.observability import probe_database
from memweave.schemas import Scope, SessionSceneSummary
from memweave.storage.pg_pool import PGConnectionPool
from memweave.storage.pg_store import PgVectorStore, PostgresRepository
from memweave.worker.consolidation import ConsolidationWorker
from test_storage_contract import budget_write


class Connection:
    def __init__(self, dsn, *, row_factory):
        self.closed = self.broken = False
        self.info = SimpleNamespace(transaction_status=0)
        self.rollbacks = 0

    def rollback(self):
        self.rollbacks += 1
        self.info.transaction_status = 0

    def close(self):
        self.closed = True


def builtin(connect=Connection, **kwargs):
    return PGConnectionPool("", None, max_size=1, connect_fn=connect, prefer_psycopg_pool=False, **kwargs)


def test_builtin_reuse_timeout_and_discard():
    pool = builtin(timeout=0.03)
    assert pool.backend == "builtin"
    with pytest.raises(ValueError, match="abort"):
        with pool.connection() as first:
            first.info.transaction_status = 3
            with pytest.raises(TimeoutError), pool.connection():
                pytest.fail("A second checkout cannot succeed")
            raise ValueError("abort")
    with pool.connection() as again:
        assert again is first and again.rollbacks == 1
        again.broken = True
    assert first.closed
    with pool.connection() as other:
        assert other is not first
        other.info.transaction_status = 2
        other.rollback = lambda: 1 / 0
    assert other.closed
    with pool.connection() as last:
        assert not last.closed
    pool.close()
    pool.close()
    assert pool.closed and last.closed
    with pytest.raises(RuntimeError), pool.connection():
        pytest.fail("Closed pool issued a connection")


def test_close_unblocks_waiters_and_does_not_interrupt_borrower():
    pool = builtin(timeout=10)
    entered = Event()

    def wait():
        entered.set()
        with pool.connection():
            pytest.fail("Closed pool issued a connection")

    with ThreadPoolExecutor(1) as threads, pool.connection() as busy:
        waiting = threads.submit(wait)
        assert entered.wait(2)
        pool.close()
        with pytest.raises(RuntimeError):
            waiting.result(timeout=2)
        assert not busy.closed
    assert busy.closed


def test_slow_open_outside_lock_and_failure_releases_slot():
    opening, finish = Event(), Event()
    created = []

    def connect(*args, **kwargs):
        if not created:
            created.append(None)
            raise OSError("open failed")
        opening.set()
        assert finish.wait(5)
        created.append(Connection(*args, **kwargs))
        return created[-1]

    pool = builtin(connect)
    with pytest.raises(OSError), pool.connection():
        pytest.fail("Failed open yielded")

    def borrow():
        with pool.connection():
            pytest.fail("Concurrent close should reject the new connection")

    with ThreadPoolExecutor(2) as threads:
        pending = threads.submit(borrow)
        try:
            assert opening.wait(2)
            threads.submit(pool.close).result(timeout=2)
        finally:
            finish.set()
        with pytest.raises(RuntimeError):
            pending.result(timeout=2)
    assert created[-1].closed


def test_fallback_when_optional_package_absent_and_expiry(monkeypatch):
    from memweave.storage import pg_pool

    clock = iter([0.0] * 8)
    monkeypatch.setattr(pg_pool.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(pg_pool, "monotonic", lambda: next(clock))
    pool = PGConnectionPool("", None, connect_fn=Connection, max_lifetime=5.0)
    assert pool.backend == "builtin"
    with pool.connection() as expired:
        pass
    monkeypatch.setattr(pg_pool, "monotonic", lambda: 6.0)
    with pool.connection() as fresh:
        assert expired.closed and fresh is not expired
    pool.close()


@pytest.mark.parametrize("key,value", [
    ("PG_POOL_MIN", "-1"), ("PG_POOL_MIN", "65"), ("PG_POOL_MAX", "0"), ("PG_POOL_MAX", "129"),
    ("PG_POOL_TIMEOUT", "0"), ("PG_POOL_TIMEOUT", "nan"), ("PG_POOL_TIMEOUT", "120.01"),
    ("PGVECTOR_DIM", "-1"), ("PGVECTOR_DIM", "2001"), ("PGVECTOR_DIM", "1.5"),
    ("MAX_BODY_BYTES", "65535"), ("MAX_BODY_BYTES", "67108865"),
    ("RATE_LIMIT_RPM", "-1"), ("RATE_LIMIT_RPM", "100001"),
    ("MAX_CONCURRENT_REQUESTS", "-1"), ("MAX_CONCURRENT_REQUESTS", "1001"),
])
def test_invalid_tuning(key, value):
    with pytest.raises(ValueError, match="2000" if key == "PGVECTOR_DIM" else key):
        Settings.from_mapping({"MEMWEAVE_" + key: value})


def test_configuration_edges():
    defaults = Settings.from_mapping({})
    assert (defaults.pg_pool_min, defaults.pg_pool_max, defaults.pg_pool_timeout, defaults.pgvector_dim) == (1, 8, 10, 0)
    assert (defaults.max_body_bytes, defaults.rate_limit_rpm, defaults.max_concurrent_requests,
            defaults.cors_origins) == (2097152, 0, 0, ())
    for low, high, dim, size in ((0, 1, 1, 65536), (64, 128, 2000, 67108864)):
        cfg = Settings.from_mapping(dict(MEMWEAVE_PG_POOL_MIN=str(low), MEMWEAVE_PG_POOL_MAX=str(high),
                                         MEMWEAVE_PG_POOL_TIMEOUT="120", MEMWEAVE_PGVECTOR_DIM=str(dim),
                                         MEMWEAVE_MAX_BODY_BYTES=str(size), MEMWEAVE_RATE_LIMIT_RPM="100000",
                                         MEMWEAVE_MAX_CONCURRENT_REQUESTS="1000"))
        assert (cfg.pg_pool_min, cfg.pg_pool_max, cfg.pg_pool_timeout, cfg.pgvector_dim) == (low, high, 120, dim)
        assert (cfg.max_body_bytes, cfg.rate_limit_rpm, cfg.max_concurrent_requests) == (size, 100000, 1000)
    with pytest.raises(ValueError):
        Settings(pg_pool_min=3, pg_pool_max=2)
    local = Settings.from_mapping(dict(MEMWEAVE_MODE="local", MEMWEAVE_PG_POOL_TIMEOUT="bad",
                                       MEMWEAVE_PG_POOL_MIN="-3", MEMWEAVE_PGVECTOR_DIM="2001"))
    assert (local.pg_pool_timeout, local.pg_pool_min, local.pgvector_dim) == (10, 1, 0)


@pytest.mark.parametrize("dim", [True, False, 8.0, "8", -1, 2001])
def test_dimension_validation_before_sql(dim):
    with pytest.raises(ValueError):
        Settings(pgvector_dim=dim)
    with pytest.raises(ValueError):
        PgVectorStore(SimpleNamespace(pgvector_dim=0)).ensure_hnsw_indexes(None, dim)


@pytest.fixture
def database():
    dsn = os.getenv("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("MEMWEAVE_TEST_PG_DSN is unset")
    import psycopg
    from psycopg import sql

    name = "mw_production_" + uuid4().hex
    repo = PostgresRepository(dsn, schema=name, pool_max=1, pgvector_dim=8)
    try:
        yield repo
    finally:
        repo.close()
        with psycopg.connect(dsn) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))


SCOPE = Scope(user_id="operator", project_id="project", task_id="review", session_id="demo")


def test_real_pg_pool_reuse_and_close(database, record_property):
    from psycopg.rows import dict_row

    repo = database
    repo.initialize()
    assert repo._pool.backend == "psycopg_pool"
    fallback = PGConnectionPool(repo.dsn, dict_row, max_size=1, prefer_psycopg_pool=False)
    try:
        assert fallback.backend == "builtin"
        for name, checkout in (("official_pid", repo._connection), ("builtin_pid", fallback.connection)):
            pids = []
            for _ in range(3):
                with checkout() as conn:
                    pids.append(conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"])
            assert len(set(pids)) == 1 and not conn.closed and conn.info.transaction_status == 0
            record_property(name, ",".join(map(str, pids)))
            if name == "official_pid":
                repo.close()
            else:
                fallback.close()
            assert conn.closed
    finally:
        fallback.close()


def test_real_pg_upgrade_and_no_repeat_scan(database, monkeypatch, record_property):
    repo = database
    repo.initialize()
    turn = repo.append_user_turn(SCOPE, "Legacy cobalt", 2)
    with repo._connection(write=True) as db:
        db.execute("DROP TABLE schema_migrations")
        db.execute("DELETE FROM turns_fts")
    calls = []
    original = repo._backfill_turns_fts

    def count(db):
        calls.append(1)
        original(db)

    monkeypatch.setattr(repo, "_backfill_turns_fts", count)
    repo.initialize()
    assert calls == [1] and repo.search_turns_fts(SCOPE, "cobalt") == [turn]
    with repo._connection() as db:
        first = db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
        assert [r["version"] for r in first] == [1, 2]
    repo.initialize()
    with repo._connection() as db:
        assert db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall() == first
    assert len(calls) == 1
    record_property("migrations", "versions=1,2 backfills=1,0")


def test_real_pg_hnsw_mixed_dimensions(database, monkeypatch, record_property):
    repo = database
    repo.initialize()
    vectors = PgVectorStore(repo)
    scope = SCOPE
    first = repo.append_user_turn(scope, "Cobalt", 1)
    other = repo.append_user_turn(scope, "Jade", 1)
    memory = repo.write_memory(scope, budget_write(first, 9, 0)).memory
    episode, = build_episodes(scope, [first])
    repo.replace_session_episodes(scope, [episode])
    scene = repo.upsert_session_scene(
        scope, scope.session_id, session_date="", title="Topics", content=first.content,
        summary_json=SessionSceneSummary(title="Topics"), source_turn_ids=[first.turn_id],
        start_turn_seq=first.turn_seq, end_turn_seq=first.turn_seq,
    )
    query = [1.0] + [0.0] * 7
    vectors.upsert(memory, query)
    vectors.upsert_turns([(first, query)])
    vectors.upsert_turns([(other, [1, 0, 0])])
    vectors.upsert_episodes([(episode, query)])
    vectors.upsert_scenes([(scene, query)])
    tables = {"memory_vectors", "turn_vectors", "episode_vectors", "session_scene_vectors"}
    with repo._connection() as db:
        definitions = db.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND indexdef LIKE '%%USING hnsw%%'",
            (repo.schema,),
        ).fetchall()
        assert {r["indexname"] for r in definitions} == {t + "_hnsw_d8" for t in tables}
        assert all("vector_dims" in r["indexdef"] and "vector_cosine_ops" in r["indexdef"] for r in definitions)
        db.execute("SET LOCAL enable_seqscan = off")
        plan = db.execute("""EXPLAIN (COSTS OFF) SELECT v.turn_id FROM turn_vectors v
            WHERE vector_dims(v.embedding) = 8
            ORDER BY (v.embedding::vector(8)) <=> %s::vector(8) LIMIT 1""", (str(query),)).fetchall()
        lines = [row["QUERY PLAN"].strip() for row in plan]
        assert any("Index Scan using turn_vectors_hnsw_d8" in line for line in lines)
        record_property("explain", next(line for line in lines if "Index Scan using" in line))
        assert repo._has_hnsw_iterative_scan == bool(db.execute(
            "SELECT 1 FROM pg_settings WHERE name = 'hnsw.iterative_scan'").fetchone())
    observed = []
    connect = repo._connection

    @contextmanager
    def traced(**kwargs):
        with connect(**kwargs) as db:
            class Trace:
                def execute(self, statement, *args):
                    observed.append(statement)
                    return db.execute(statement, *args)
            yield Trace()

    with monkeypatch.context() as patch:
        patch.setattr(repo, "_connection", traced)
        assert vectors.search(scope, query, 2)[0].memory_id == memory.memory_id
        assert vectors.search_turns(scope, query, 2)[0].turn_id == first.turn_id
        assert vectors.search_episodes(scope, query, 2)[0].episode_id == episode.episode_id
        assert vectors.search_scenes(scope, query, 2)[0].scene_id == scene.scene_id
        assert len([q for q in observed if "ORDER BY (v.embedding::vector(8))" in q]) == 4
        assert all("CASE WHEN" not in q for q in observed)
        assert observed.count("SET LOCAL hnsw.iterative_scan = relaxed_order") == (4 if repo._has_hnsw_iterative_scan else 0)
        assert not vectors.search_turns(scope.model_copy(update={"tenant_id": "other"}), query, 1)
        hit, = vectors.search_turns(scope, [1, 0, 0], 2)
        assert hit.turn_id == other.turn_id and "CASE WHEN" in observed[-1]
        assert vectors.search_turns(scope, [1.0] * 2001, 2) == [] and "CASE WHEN" in observed[-1]
    assert vectors.rebuild_turns([(other, [1, 0, 0])], 3) == 1
    assert vectors.search_turns(scope, [1, 0, 0], 1)[0].turn_id == other.turn_id
    record_property("hnsw", f"indexes=4 ANN=4 exact=3,2001 iterative={repo._has_hnsw_iterative_scan}")


def test_real_pg_readiness(database, record_property):
    assert not probe_database(database)
    config = Settings(postgres_dsn=database.dsn, postgres_schema=database.schema, vector_backend="pgvector",
                      pg_pool_max=1, pgvector_dim=8)
    with TestClient(create_app(config, start_worker=False)) as client:
        assert probe_database(database)
        ready = client.get("/readyz")
        assert ready.status_code == 200 and ready.json()["backend"] == "postgres"
        with database._connection(write=True) as db:
            db.execute("ALTER TABLE turns RENAME TO unavailable_turns")
        assert not probe_database(database) and client.get("/readyz").status_code == 503
    record_property("pg_ready", "absent=false ready=200 missing=503")


def test_real_pg_worker_handoff(database, record_property):
    async def exercise():
        config = Settings(postgres_dsn=database.dsn, postgres_schema=database.schema, vector_backend="pgvector",
                          enable_session_scenes=False, enable_entity_dossiers=False)
        app = create_app(config, start_worker=False)
        peer = create_app(config, start_worker=False)
        async with app.router.lifespan_context(app), peer.router.lifespan_context(peer):
            def worker(state):
                return ConsolidationWorker(state.memory, state.consolidation.model, state.compactor, automatic=True,
                                           batch_size=1, idle_seconds=0.01, lease_poll_seconds=0.05)
            leader, standby = worker(app.state), worker(peer.state)
            running = asyncio.Event()
            recoveries = []
            recover = standby.repo.recover_jobs

            def recovered():
                count = recover()
                recoveries.append(count)
                return count

            async def pause(*args, **kwargs):
                running.set()
                await asyncio.Event().wait()

            leader._extract_group = pause
            standby.repo.recover_jobs = recovered
            user = database.append_user_turn(SCOPE, "hello", 1)
            database.finish_turn(SCOPE, user, "hello", 1)
            try:
                await leader.start()
                await asyncio.wait_for(running.wait(), 10)
                await standby.start()
                await asyncio.sleep(0.16)
                assert not recoveries and database.job_counts()["running"] == 1
                assert not standby.repo.try_acquire_worker_lease()
                previous = leader.repo._worker_lease
                await leader.stop()
                assert previous.closed
                async with asyncio.timeout(15):
                    while database.job_counts()["done"] != 1:
                        await asyncio.sleep(0.05)
                assert recoveries == [1] and standby.repo.try_acquire_worker_lease()
                assert not leader.repo.try_acquire_worker_lease()
                record_property("lease", "A=running B=standby A=closed B=recovered:1 done:1")
            finally:
                await standby.stop()
                await leader.stop()
            # The server releases a session lock after observing TCP shutdown.
            async def await_lease():
                async with asyncio.timeout(5):
                    while not await asyncio.to_thread(database.try_acquire_worker_lease):
                        await asyncio.sleep(0.05)

            await await_lease()
            lost = database._worker_lease
            lost.close()
            await await_lease()
            assert database._worker_lease is not lost and not database._worker_lease.closed
            database.release_worker_lease()

    asyncio.run(exercise())
