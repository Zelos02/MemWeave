import asyncio
import json

import pytest

from memweave.core.entities import MAX_LOCAL_ENTITIES, extract_local_entities, merge_entity_mentions
from memweave.llm import ModelReply
from memweave.schemas import Candidate, Scope, TokenUsage
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker


def test_local_entities_recognize_speaker_names_compounds_and_quoted_terms():
    mentions = {mention.norm_key: mention for mention in extract_local_entities(
        "[Recorded session date: 2024-01-11; original speaker: Ada Lovelace]\n"
        "Thanks. My research laboratory is North River Lab. I read ‘Travel Notebooks’ "
        "and maintain data pipelines using C++."
    )}
    assert mentions["ada lovelace"].entity_type == "person"
    assert mentions["north river lab"].canonical_name == "North River Lab"
    assert {"travel notebook", "research laboratory", "data pipeline", "c++"} <= mentions.keys()
    assert not {"thanks", "user", "assistant", "recorded", "session", "date", "speaker"} & mentions.keys()


def test_local_entities_share_cjk_lexical_terms_and_deduplicate_normalized_keys():
    mentions = extract_local_entities("项目部署了「边缘计量」与《海边游记》，并使用实体索引。边缘计量已生效。")
    normalized = [mention.norm_key for mention in mentions]
    assert {"边缘计量", "海边游记", "实体", "索引"} <= set(normalized)
    assert len(set(normalized)) == len(normalized)
    repeated = extract_local_entities("Read ‘Ｎｅｔｗｏｒｋ Ｆｉｌｔｅｒｓ’ for guidance on network filter maintenance.")
    assert [item.norm_key for item in repeated].count("network filter") == 1
    assert len(extract_local_entities(" ".join(f"segment{i}" for i in range(40)))) <= MAX_LOCAL_ENTITIES


def test_semantic_labels_augment_local_mentions_and_filter_noise():
    mentions = merge_entity_mentions("The laboratory uses network scanners.", [
        "assistant", "  NETWORK_SCANNER!  ", "Inspection Equipment", "network scanner",
    ])
    keys = [mention.norm_key for mention in mentions]
    assert keys.count("network scanner") == 1
    assert "inspection equipment" in keys
    assert "assistant" not in keys


class _StoredMemory:
    def __init__(self, repo):
        self.repo = repo

    async def search(self, scope, query, *, limit):
        return [], []

    async def sync_results(self, results):
        pass

    async def index_turns(self, scope, turns):
        pass


class _EntityProbe:
    def __init__(self, labels):
        self.labels = labels
        self.calls = []

    async def complete(self, messages, *, operation):
        self.calls.append(operation)
        assert operation == "extract"
        assert "entities" in messages[0]["content"]
        request = json.loads(messages[-1]["content"])
        return ModelReply(json.dumps({"candidates": [{
            "memory_type": "fact", "visibility": "task", "slot_key": "workshop_equipment",
            "confidence": 1.0, "value": "network scanners", "content": request["user_text"],
            "source_quote": request["user_text"], "source_turn_id": request["source_turn_id"],
            "source_turn_seq": request["source_turn_seq"], "entities": self.labels,
        }]}), TokenUsage())


@pytest.mark.parametrize("labels", [["Inspection Equipment", 4, {}], {"not": "a list"}])
def test_worker_indexes_committed_entities_without_an_additional_model_call(tmp_path, labels):
    repo = SQLiteRepository(tmp_path / "entity-worker.db")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    source = repo.append_user_turn(scope, "The workshop uses network scanners.", 6)
    reply = repo.finish_turn(scope, source, "The North River Lab also maintains sensor arrays.", 10)
    model = _EntityProbe(labels)
    worker = ConsolidationWorker(_StoredMemory(repo), model, None, automatic=False, batch_size=4, idle_seconds=1)
    counts = asyncio.run(worker.drain(compact=False))

    assert counts["processed"] == 1 and counts["done"] == 1 and counts["failed"] == 0
    assert model.calls == ["extract"]
    (memory,) = repo.list_memories(scope)
    edges = {(edge.target_kind, edge.target_id, edge.norm_key) for edge in repo.get_task_entity_edges(scope)}
    assert {("memory", memory.memory_id, "network scanner"), ("turn", source.turn_id, "network scanner"),
            ("turn", reply.turn_id, "north river lab")} <= edges
    assert (("memory", memory.memory_id, "inspection equipment") in edges) == isinstance(labels, list)
    assert (("turn", source.turn_id, "inspection equipment") in edges) == isinstance(labels, list)
    assert ("turn", reply.turn_id, "inspection equipment") not in edges


def test_worker_graph_errors_do_not_undo_authoritative_consolidation(tmp_path, monkeypatch, caplog):
    repo = SQLiteRepository(tmp_path / "entity-error.db")
    repo.initialize()
    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    source = repo.append_user_turn(scope, "The workshop uses network scanners.", 6)
    repo.finish_turn(scope, source, "Received.", 2)

    def fail_graph(*args, **kwargs):
        raise RuntimeError("Derived graph unavailable")

    monkeypatch.setattr(repo, "upsert_entity_links", fail_graph)
    model = _EntityProbe(["Inspection Equipment"])
    worker = ConsolidationWorker(_StoredMemory(repo), model, None, automatic=False, batch_size=4, idle_seconds=1)
    counts = asyncio.run(worker.drain(compact=False))
    assert counts["done"] == 1 and counts["failed"] == 0
    assert [memory.value for memory in repo.list_memories(scope)] == ["network scanners"]
    assert "Derived entity index update failed" in caplog.text


def test_candidate_entities_are_optional_and_default_lists_are_independent():
    fields = dict(memory_type="fact", visibility="task", slot_key="site", content="North River Lab",
                  confidence=1, source_turn_id="source", source_turn_seq=1)
    candidate, other = Candidate(**fields), Candidate(**fields)
    assert candidate.entities == other.entities == []
    candidate.entities.append("Laboratory")
    assert other.entities == []
