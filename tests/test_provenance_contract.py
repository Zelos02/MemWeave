"""Gate 1. Exercise the same transactions, migration and rendering on both authorities."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError

from memweave.api.mcp_server import IngestArguments, MemoryTools, RecallContextArguments, SourceArguments
from memweave.core.budget import TokenCounter
from memweave.core.local_memory import LocalMemory
from memweave.schemas import EventDetails, MemoryDraft, Scope
from test_storage_contract import authority, pg_authority  # noqa: F401

S = Scope(user_id="u", project_id="project", task_id="task", session_id="one", agent_id="antigravity")
EVENT = EventDetails(source_type="human_confirmed", external_event_id="event-1", event_time="2025-02-10T09:00:00+08:00",
                     code_anchors={"commit_sha": "a"*40, "paths": ["src/a.py", r"src\b.py", "src/a.py"]})


def draft(text, version=0, slot="build"):
    return MemoryDraft(content=text, expected_version=version, slot_key=slot, visibility="task", memory_type="decision")


def count(repo, table):
    with repo._connection() as db:
        return db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]


def columns(repo):
    with repo._connection() as db:
        if repo._parameter == "?":
            return [tuple(row) for table in ("turns", "memories") for row in db.execute(f"PRAGMA table_info({table})")]
        return db.execute("""SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name IN ('turns','memories')
            ORDER BY table_name, ordinal_position""").fetchall()


def test_legacy_and_constraints(authority):
    repo = authority
    old, saved = repo.ingest_agent_event(S, draft("legacy cobalt"), 2)
    before = columns(repo)
    with repo._connection(write=True) as db:
        db.execute("DROP TABLE memory_code_anchors")
        db.execute("DROP TABLE turn_provenance")
    repo.initialize()
    repo.initialize()
    assert columns(repo) == before
    assert repo.get_source_turn(S, old.turn_id) == old
    assert repo.list_memories(S) == [saved.memory]
    tools = MemoryTools(LocalMemory(repo), TokenCounter())
    source = asyncio.run(tools.source(SourceArguments(**S.model_dump(), turn_id=old.turn_id)))
    assert source["source_type"] == "unknown"
    packet = asyncio.run(tools.recall_context(RecallContextArguments(**S.model_dump(), query="cobalt")))
    assert packet["turns"][0].source_type == "unknown" and "unknown" not in packet["context_markdown"]
    assert not count(repo, "turn_provenance")
    with repo._connection() as db:
        if repo._parameter == "?":
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert db.execute("PRAGMA user_version").fetchone()[0] == 9
            names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        else:
            names = {r["indexname"] for r in db.execute("SELECT indexname FROM pg_indexes WHERE schemaname=current_schema()")}
        assert {"anchors_memory", "anchors_path", "anchors_commit", "provenance_event"} <= names
    for sql, values in [
        ("UPDATE turns SET content='changed' WHERE turn_id=?", (old.turn_id,)),
        ("INSERT INTO turn_provenance(turn_id,scope_key,source_type,recorded_by_agent) VALUES (?,'s','bad','a')", (old.turn_id,)),
        ("INSERT INTO turn_provenance(turn_id,scope_key,source_type,recorded_by_agent) VALUES (?,'s','unknown','a')", ("absent",)),
        ("INSERT INTO memory_code_anchors(anchor_id,memory_id,scope_key,rel_path) VALUES ('id',?,'s','../bad')",
         (saved.memory.memory_id,)),
    ]:
        with pytest.raises(Exception) as err, repo._connection(write=True) as db:
            db.execute(sql.replace("?", repo._parameter), values)
        assert "constraint" in str(err.value).lower() or "append-only" in str(err.value).lower()
    assert repo.get_source_turn(S, old.turn_id) == old


def test_same_event_across_clients_and_versions(authority):
    repo = authority
    gate = Barrier(6)

    def submit(i):
        caller = S.model_copy(update={"session_id": str(i), "agent_id": f"agent{i}"})
        gate.wait(timeout=20)
        return repo.ingest_agent_event(caller, draft(f"pearl {i}"), 3, details=EVENT)

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(submit, range(6)))
    assert sum(r.idempotent_replay for _, r in results) == 5
    assert len({t.turn_id for t, _ in results}) == len({r.audit.audit_id for _, r in results}) == 1
    assert {r.memory.version for _, r in results} == {1}
    assert all(count(repo, t) == 1 for t in ("turns", "turns_fts", "memories", "memory_audit_logs", "turn_provenance"))
    assert count(repo, "memory_code_anchors") == 2
    tid = results[0][0].turn_id
    source = asyncio.run(MemoryTools(LocalMemory(repo), TokenCounter()).source(
        SourceArguments(**S.model_dump(), turn_id=tid)))
    assert source["event_time"].startswith("2025-02-10T01:00:00") and source["recorded_by_agent"].startswith("agent")
    assert source["source_type"] == "human_confirmed"
    assert {a["rel_path"] for a in source["code_anchors"]} == {"src/a.py", "src/b.py"}
    repo.ingest_agent_event(S, draft("v2", 1), 1)
    _, replayed = repo.ingest_agent_event(S, draft("v3", 2), 1, details=EVENT)
    assert replayed.idempotent_replay and replayed.memory.version == 1 and repo.list_memories(S)[0].version == 2
    rejected = EVENT.model_copy(update={"external_event_id": "stale"})
    for retry in (False, True):
        _, stale = repo.ingest_agent_event(S, draft("never"), 1, details=rejected)
        assert stale.audit.action == "REJECTED_STALE" and stale.idempotent_replay is retry
    assert count(repo, "memory_code_anchors") == 2
    other = S.model_copy(update={"task_id": "other"})
    assert not repo.evidence_details(other, [tid]).sources
    assert not repo.ingest_agent_event(other, draft("other"), 1, details=EVENT)[1].idempotent_replay


def test_atomic_rollback_and_nullable_ids(authority, monkeypatch):
    actual = authority._record_event

    def fail(*args):
        actual(*args)
        raise RuntimeError("rollback")

    with monkeypatch.context() as m:
        m.setattr(authority, "_record_event", fail)
        with pytest.raises(RuntimeError, match="rollback"):
            authority.ingest_agent_event(S, draft("rollback"), 1, details=EVENT)
    for table in ("turns", "turns_fts", "memories", "memory_audit_logs", "turn_provenance", "memory_code_anchors"):
        assert count(authority, table) == 0
    for i in range(2):
        authority.ingest_agent_event(S, draft("accepted", i), 1, details=EventDetails(source_type="tool_output"))
    assert count(authority, "turn_provenance") == 2


def test_partial_supersession_snapshot_and_replay(authority):
    repo = authority
    turn, _ = repo.ingest_agent_event(S, draft("orchidmarker uses Coral. protocol is Delta."), 7)
    second = repo.write_memory(S, draft("orchidmarker protocol is Delta", slot="protocol").bind(turn))
    tools = MemoryTools(LocalMemory(repo), TokenCounter())
    event = IngestArguments(**S.model_dump(), memory_type="decision", slot_key="build", content="Jade",
                            expected_version=1, external_event_id="correction", source_type="assistant_checkpoint")
    created = asyncio.run(tools.ingest(event))
    replay = asyncio.run(tools.ingest(event))
    assert replay["idempotent_replay"] and replay["source_turn"] == created["source_turn"]
    assert replay["memory"].version == 2 and replay["source_turn"].source_type == "assistant_checkpoint"
    args = RecallContextArguments(**S.model_dump(), query="orchidmarker", query_mode="current")
    now = asyncio.run(tools.recall_context(args))
    assert now["assertion_conflicts"] == [dict(turn_id=turn.turn_id, memory_type="decision", slot_key="build",
                                               old_version=1, current_version=2)]
    assert '"build" v1' in now["context_markdown"] and "v2" in now["context_markdown"]
    assert "Delta" in now["context_markdown"] and repo.get_source_turn(S, turn.turn_id) == turn
    assert tools.count(now["context_markdown"]) == now["token_count"] <= args.token_budget
    past = asyncio.run(tools.recall_context(args.model_copy(update={
        "query_mode": "as_of", "as_of": second.memory.valid_from})))
    assert "assertion_conflicts" not in past and "v2" not in past["context_markdown"]


@pytest.mark.parametrize("data", [
    {"external_event_id": "  "}, {"event_time": "2026-01-01T01:01:01"}, {"source_type": "root"},
    {"code_anchors": {"paths": ["../outside"]}}, {"code_anchors": {"paths": [r"C:\escape"]}},
    {"code_anchors": {"paths": ["/escape"]}}, {"code_anchors": {"paths": ["a/../../b"]}},
    {"code_anchors": {"paths": ["a"], "repo": "https://private.invalid"}},
    {"code_anchors": {"commit_sha": "--help"}}, {"code_anchors": {"paths": ["a"], "test_summary": "Bearer hidden"}},
])
def test_input_boundaries(data):
    with pytest.raises(ValidationError):
        EventDetails(**data)
