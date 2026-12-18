"""Raw-text controls and the two shipped local presets. No scoring in the rankers."""

import math
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from functools import partial

from memweave.client import MemWeaveAPIError, MemWeaveClient
from memweave.core.anchor_verify import verify_anchors
from memweave.schemas import RepoState
from memweave.storage.lexical import english_words

from .corpus import KINDS, digest
from .scoring import CITATION, TEXT, anchor_scores, occurrences, retrieval


def recency(cos, age):
    return cos + 0.04 * 2 ** (-age / 24)


def cosine(a, b):
    return math.fsum(x * y for x, y in zip(a, b, strict=True)) / (math.hypot(*a) * math.hypot(*b))


class Raw:
    def __init__(self, arm, embed, conn, count, budget):
        self.arm, self.embed, self.conn, self.count, self.budget = arm, embed, conn, count, budget
        self.rows = {}
        self.conn.execute("CREATE VIRTUAL TABLE docs USING fts5(task UNINDEXED, body, tokenize='porter unicode61')")

    def add(self, task, key, body):
        seq = len(self.rows) + 1
        tid = str(uuid.uuid5(uuid.NAMESPACE_OID, key))
        vector = self.embed.encode([body])[0] if "vector" in self.arm else None
        self.rows[seq] = dict(task=task, event=key, body=body, vector=vector, tid=tid)
        self.conn.execute("INSERT INTO docs(rowid,task,body) VALUES (?,?,?)", (seq, task, body))

    def read(self, task, query):
        scope = [k for k, row in self.rows.items() if row["task"] == task]
        if self.arm == "plain_bm25":
            words = dict.fromkeys(english_words(query))
            expr = " OR ".join(f'"{word}"' for word in words)
            rank = self.conn.execute(
                "SELECT rowid,bm25(docs) FROM docs WHERE docs MATCH ? AND task=? ORDER BY 2,rowid DESC",
                (expr, task)).fetchall() if expr else []
            ranked = [(i, score, None, None) for i, score in rank]
        elif self.arm == "rolling_window":
            ranked = [(i, None, None, age) for age, i in enumerate(reversed(scope))]
        else:
            vec = self.embed.encode([query], is_query=True)[0]
            ranked = []
            for age, i in enumerate(reversed(scope)):
                sim = cosine(vec, self.rows[i]["vector"])
                score = recency(sim, age) if self.arm == "recency_vector_rag" else sim
                ranked.append((i, score, sim, age))
            ranked.sort(key=lambda x: (-x[1], -x[0]))
        context = ""
        selected = []
        for i, _, _, _ in ranked:
            row = self.rows[i]
            line = f"- {row['body']} [turn:{row['tid']}]"
            candidate = context + ("\n" if context else "") + line
            if self.count(candidate) > self.budget:
                break
            context = candidate
            selected.append(row["event"])
        return dict(context_markdown=context, token_count=self.count(context), selected=selected,
                    ranking=[dict(id=self.rows[i]["event"], score=score, cosine=sim, age=age)
                             for i, score, sim, age in ranked])


def scope(scene, task, session="review"):
    return dict(user_id="fixture", project_id=scene["name"], task_id=task, session_id=session,
                agent_id="engineer")


def ingest(client, scene):
    index, times, writes = {}, {}, []
    for event in scene["events"]:
        r = client.ingest_agent_event(
            scope(scene, "main", event["session"]), event["text"], slot_key=event["slot"],
            memory_type="decision" if event["slot"] else "fact", expected_version=event["version"],
            external_event_id=event["id"], source_type="user_input")
        turn, mem = r["source_turn"], r["memory"]
        assert turn["content"] == event["text"] and turn["turn_id"] not in index
        assert mem["version"] == event["version"] + 1 and mem["slot_key"] == event["slot"]
        assert r["audit"]["action"] == ("UPDATE" if event["version"] else "ADD")
        index[turn["turn_id"]] = event
        times[event["id"]] = mem["valid_from"]
        writes.append(dict(event=event["id"], turn=turn["turn_id"], version=mem["version"],
                           valid_from=mem["valid_from"], action=r["audit"]["action"]))
    return index, times, writes


def read_case(q, scene, reader, index, count, budget):
    start = time.perf_counter_ns()
    packet = reader(q["query"])
    ns = time.perf_counter_ns() - start
    text = packet["context_markdown"]
    tokens = count(text)
    if tokens > budget or tokens != packet["token_count"]:
        raise ValueError("Token budget or encoding mismatch")
    scores, mentions = retrieval(q, text)
    row = dict(packet=packet, tokens=tokens, ns=ns, scores=scores, mentions=mentions)
    if index is not None:
        client, sources = index
        matches = []
        for tid in CITATION.findall(text):
            turn = client.get_source_turn(scope(scene, "main"), tid)
            event = sources[tid]
            exact = turn["turn_id"] == tid and turn["content"].encode() == event["text"].encode()
            matches.append(dict(match=exact, event=event["id"], turn=turn))
        row["sources"] = matches
        scores["verbatim"] = bool(matches) and len(matches) == text.count("[turn:") and all(
            m["match"] for m in matches)
    return row


def anchor_case(client, scene, q, probe):
    ref, state = probe["anchor"], probe["state"]
    sc = scope(scene, "git-" + q["sub"])
    payload = {"commit_sha": ref["commit_sha"]}
    if "rel_path" in ref:
        payload["paths"] = [ref["rel_path"]]
    write = client.ingest_agent_event(sc, q["query"], memory_type="decision", slot_key=scene["anchor_slot"],
                                      code_anchors=payload, external_event_id=q["id"])
    # The convenience SDK only exposes three state fields. Use its real MCP call
    # to preserve per-commit and incomplete comparisons, and verify the stored anchor.
    packet = client.mcp_call("memweave_search_memory", {**sc, "query": "", **state})
    assert not packet["isError"]
    memory, = packet["structuredContent"]["memories"]
    persisted, = memory["code_anchors"]
    assert all(persisted[k] == v for k, v in ref.items())
    reply = verify_anchors([persisted], RepoState(**state))
    assert all(memory[k] == v for k, v in reply.items())
    return dict(write=write, packet=packet, probe=probe, reply=reply, scores=anchor_scores(q, reply))


def counts(db, slot):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return [conn.execute("SELECT count(*) FROM turns").fetchone()[0],
                conn.execute("SELECT count(*) FROM memory_audit_logs").fetchone()[0],
                conn.execute("SELECT max(version) FROM memories WHERE slot_key=?", (slot,)).fetchone()[0]]


def transaction(scene, client, db, raw, budget):
    tx = scene["transaction"]
    topic, slot = tx["topic"], tx["slot"]
    lines = [f"{topic} selects {v}." for v in tx["values"]]
    tasks = ("writer", "other")
    details, scores = {}, {}
    if client:
        a, b = [scope(scene, t) for t in tasks]
        write = partial(client.ingest_agent_event, memory_type="decision", slot_key=slot)
        first = write(a, lines[0], external_event_id="seed")
        writers = [dict(a, agent_id=agent) for agent in ("alice", "bob")]

        def version(s):
            mem, = client.search_memories(s, "", slot_key=slot)["memories"]
            return mem["version"]

        seen = [version(s) for s in writers]
        accepted = write(writers[0], lines[1], external_event_id="accepted", expected_version=seen[0])
        try:
            stale = write(writers[1], lines[2], external_event_id="late", expected_version=seen[1])
        except MemWeaveAPIError as exc:
            stale = exc.body["result"]["structuredContent"]
            if stale.get("audit", {}).get("action") != "REJECTED_STALE":
                raise
        scores["stale"] = (seen == [1, 1] and stale["audit"]["action"] == "REJECTED_STALE"
                           and version(a) == 2)
        before = counts(db, slot)
        replay = write(writers[0], lines[1], external_event_id="accepted", expected_version=seen[0])
        after = counts(db, slot)
        scores["idempotent"] = (before == after and before[-1] == 2 and replay.get("idempotent_replay") is True
                                and accepted["source_turn"] == replay["source_turn"]
                                and accepted["memory"]["version"] == replay["memory"]["version"] == version(a)
                                and accepted["audit"]["audit_id"] == replay["audit"]["audit_id"])
        other = write(b, lines[3], external_event_id="accepted")
        details.update(first=first, seen=seen, accepted=accepted, stale=stale, replay=replay,
                       before=before, after=after, other=other)
        packets = [client.recall_context(scope(scene, t, "fresh"), topic, token_budget=budget) for t in tasks]
    else:
        # Identical attempts, including duplicate and stale submissions. These
        # controls have no compare-and-set or event deduplication semantics.
        for n, i in enumerate((0, 1, 2, 1, 3)):
            raw.add(tasks[int(i == 3)], scene["name"] + "-tx-" + str(n), lines[i])
        packets = [raw.read(t, topic) for t in tasks]
        details.update(unsupported=["stale", "idempotent"], attempts=[lines[i] for i in (0, 1, 2, 1, 3)])
    left, right = [p["context_markdown"] for p in packets]
    values = tx["values"]
    scores["isolated"] = bool(occurrences(left, values[1]) and occurrences(right, values[3])
                              and not occurrences(left, values[3])
                              and not any(occurrences(right, v) for v in values[:3]))
    return dict(scores=scores, packets=packets, **details)


@contextmanager
def system(arm, db, embed, count, budget):
    if arm.startswith("memweave_"):
        options = {"local_hybrid_tail_backfill": False} if arm == "memweave_hybrid_v012" else {}
        with MemWeaveClient.local(db, local_preset="local-" + arm.split("_")[1], **options) as client:
            yield client, None
    else:
        with closing(sqlite3.connect(":memory:")) as conn:
            yield None, Raw(arm, embed, conn, count, budget)


def run_arm(arm, scene, db, probes, embed, count, budget, save):
    stream = digest(scene["events"])
    with system(arm, db, embed, count, budget) as (client, raw):
        if client:
            original, times, writes = ingest(client, scene)
            index = (client, original)
        else:
            index, writes = None, []
            for e in scene["events"]:
                raw.add("main", e["id"], e["text"])
        for q in scene["questions"]:
            if q["kind"] in TEXT:
                if client:
                    mode = (dict(query_mode="as_of", as_of=times[q["source"]])
                            if q["sub"] == "history" else dict(query_mode="current"))
                    read = partial(client.recall_context, scope(scene, "main"), token_budget=budget, **mode)
                else:
                    read = partial(raw.read, "main")
                row = read_case(q, scene, read, index, count, budget)
            elif q["kind"] == KINDS[6]:
                row = transaction(scene, client, db, raw, budget)
            elif client:
                row = anchor_case(client, scene, q, probes[q["sub"]])
            else:
                row = dict(scores={}, unsupported=["anchor_verification"])
            save(dict(arm=arm, project=scene["name"], stream=stream, **q, **row))
        return writes
