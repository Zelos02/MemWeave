"""Run MemWeave v4.6 Phase 2a: isolated conv-26 rebuild, audit, and 50-question eval."""

from __future__ import annotations

import argparse
import asyncio
import base64
from collections import Counter
from contextlib import AsyncExitStack, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from statistics import mean
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from eval import phase4
from eval.benchmark_runtime import BenchmarkStopped, BenchmarkTransport, CaseCheckpoint, MeteredStream, usage_total
from eval.phase2a_rebuild import copy_raw_authority, verify_raw_turn_vectors_unchanged
from eval.qa_v3_3_1 import REJECTED_BEFORE_GENERATION
from eval.v4_0d_live import run_lock
from eval.v4_0e_live import validate_origin
from eval.v4_3_live import public_settings, safe_error
from eval.v4_5_locomo100 import measure
from eval.v4_4_locomo100_meter import FRAMING_MARGIN
from eval.v4_4_locomo100_sample import CACHE_PATHS, load_cohorts, load_manifest
from eval.v4_4_locomo100_strategies import backfill, load_replay
from eval.v4_5_locomo100_protection import BENCHMARKS, SNAPSHOT as LEGACY_SNAPSHOT, atomic_json, sha256
from eval.v4_4_locomo100_stats import _fmt, _pct
from eval.v4_6_phase2a_report import ROUTES, build_statistics, write_report
from memweave.agent.chat import TOOL_TRANSCRIPT_COMPACTED_WARNING
from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.llm import OpenAIChat, OpenAIConsolidation, OpenAIEmbedding, OpenAIReranker, ProviderMetrics


STATE = BENCHMARKS / "v4_6_phase2a_state"
AUTHORITY = STATE / "conv-26_authority"
SNAPSHOT = STATE / "protection-snapshot.json"
AUDIT_FILE = STATE / "consolidation_audit.json"
OUTPUT = Path("eval/v4_6_phase2a_conv26_results.json")
REPORT = Path("eval/v4_6_phase2a_conv26_report.md")
V44_RESULTS = Path("eval/v4_4_locomo100_results.json")
V451_RESULTS = Path("eval/v4_5_1_locomo100_results.json")

CONSOLIDATION_LIMIT = 300_000
TOTAL_LIMIT = 430_000
DEEPSEEK_ROUTES = frozenset(("consolidation", "chat", "judge"))
PARALLEL_QUESTIONS = 4
TRACKED_SOURCES = ("D5:4", "D11:3", "D15:16", "D16:4", "D17:25", "D7:4", "D13:16", "D16:18", "D8:6", "D2:14")


class DisabledCompaction:
    async def complete(self, *args, **kwargs):
        raise ValueError("Session summary compaction is disabled for Phase 2a")


class QueryEmbedding(OpenAIEmbedding):
    _cache_size = 0


class QueryReranker(OpenAIReranker):
    _cache_size = 0


@dataclass
class Phase2aOp:
    phase: str  # "consolidation" | "answer" | "judge"
    target: str
    question: str | None = None
    sequence: int = 0
    replays: list[int] = field(default_factory=list)
    metrics: ProviderMetrics = field(default_factory=ProviderMetrics)


_op: ContextVar[Phase2aOp] = ContextVar("phase2a_op")


@contextmanager
def phase2a_op(phase: str, target: str, question: str | None = None):
    active = Phase2aOp(phase, target, question)
    token = _op.set(active)
    try:
        yield active
    finally:
        _op.reset(token)


class RoutedMetrics(ProviderMetrics):
    def __init__(self):
        pass

    @property
    def calls(self):
        return _op.get().metrics.calls


def _protected_hashes() -> dict[str, str]:
    evaluation = Path("eval")
    paths = {
        *evaluation.glob("v4_4_locomo100*"),
        *evaluation.glob("v4_5_locomo100*"),
        *evaluation.glob("v4_5_1_locomo100*"),
        *evaluation.glob("v4_6_phase1*"),
        *evaluation.glob("locomo100_iter3*"),
        *(path for path in BENCHMARKS.rglob("*") if not path.is_relative_to(STATE)),
    }
    return {path.as_posix(): sha256(path) for path in sorted(paths) if path.is_file()}


def capture_protection() -> dict:
    legacy = json.loads(LEGACY_SNAPSHOT.read_text(encoding="utf-8"))
    legacy_core = {k: v for k, v in legacy.items() if not k.endswith(("-wal", "-shm"))}
    observed = _protected_hashes()
    legacy_matched = sum(observed.get(path) == digest for path, digest in legacy_core.items())
    if not SNAPSHOT.exists():
        if legacy_matched != len(legacy_core):
            raise ValueError(f"Legacy core protection mismatch before Phase 2a: {legacy_matched}/{len(legacy_core)}")
        STATE.mkdir(parents=True, exist_ok=True)
        with SNAPSHOT.open("x", encoding="utf-8") as stream:
            json.dump(observed, stream, indent=2)
            stream.write("\n")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    missing = sorted(expected.keys() - observed.keys())
    changed = sorted(path for path in expected.keys() & observed.keys() if expected[path] != observed[path])
    return {
        "snapshot_path": SNAPSHOT.as_posix(),
        "snapshot_sha256": sha256(SNAPSHOT),
        "legacy_expected": len(legacy_core),
        "legacy_matched": legacy_matched,
        "all_expected": len(expected),
        "all_matched": len(expected) - len(missing) - len(changed),
        "missing": missing,
        "changed": changed,
        "complete": legacy_matched == len(legacy_core) and not missing and not changed,
    }


class Phase2aMeter:
    def __init__(self, root: Path, signature: str, settings: Settings, *, limit: int = TOTAL_LIMIT):
        self.path = root / "provider_ledger.jsonl"
        self.responses = CaseCheckpoint(root / "wire_responses.jsonl", signature)
        self.limit = limit
        self.providers = {
            "consolidation": (urlsplit(settings.consolidation.base_url).hostname, settings.consolidation.model),
            "chat": (urlsplit(settings.chat.base_url).hostname, settings.chat.model),
            "judge": (urlsplit(settings.consolidation.base_url).hostname, settings.consolidation.model),
            "memory_embedding": (urlsplit(settings.embedding.base_url).hostname, settings.embedding.model),
            "query_embedding": (urlsplit(settings.embedding.base_url).hostname, settings.embedding.model),
            "rerank": (urlsplit(settings.rerank.base_url).hostname, settings.rerank.model),
        }
        self.started, self.finished, self.requests = {}, {}, {}
        self.inflight: set[int] = set()
        self.blocked: list[dict] = []
        self.stop_reason: str | None = None
        self.charged = 0
        self.peak = 0
        self.changed = asyncio.Event()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines(keepends=True):
                if not line.endswith("\n"):
                    raise ValueError("Incomplete ledger record")
                self._apply(json.loads(line))
        for key in tuple(self.inflight):
            start = self.started[key]
            cached = self.responses.cases.get(start["logical"])
            if cached and cached["request_id"] == key and cached["fingerprint"] == start["fingerprint"]:
                self.settle(key, cached["tokens"], cached["status"])
            else:
                self.settle(key, None, None)

    def _apply(self, row: dict) -> None:
        kind = row["kind"]
        if kind == "blocked":
            self.blocked.append(row)
        elif kind == "start":
            key = row["id"]
            if key != len(self.started) + 1 or self.charged + row["reserve"] > TOTAL_LIMIT:
                raise ValueError("Invalid reservation ledger")
            self.started[key] = row
            self.requests.setdefault(row["logical"], []).append(key)
            self.inflight.add(key)
            self.charged += row["reserve"]
        elif kind == "end":
            key = row["id"]
            if key not in self.inflight:
                raise ValueError("Invalid settlement ledger")
            self.finished[key] = row
            self.inflight.remove(key)
            if self.started[key]["route"] in DEEPSEEK_ROUTES:
                if row["tokens"] is not None:
                    self.charged += row["tokens"] - self.started[key]["reserve"]
                elif row["no_charge"]:
                    self.charged -= self.started[key]["reserve"]
            if row["status"] == 402:
                self.stop_reason = "Provider returned HTTP 402 Insufficient Balance"
            if self.charged > TOTAL_LIMIT:
                self.stop_reason = "Provider receipts exceed the hard 430,000 budget"
        else:
            raise ValueError(f"Unknown ledger kind: {kind}")
        self.peak = max(self.peak, self.charged)

    def append(self, row: dict) -> None:
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._apply(row)

    def check(self) -> None:
        if self.stop_reason:
            raise BenchmarkStopped(self.stop_reason)

    def unresolved(self, phase: str | None = None, target: str | None = None) -> list[dict]:
        return [
            {**self.started[k], **end} for k, end in self.finished.items()
            if end["tokens"] is None and not end["no_charge"]
            and self.started[k]["logical"] not in self.responses.cases
            and (phase is None or self.started[k]["phase"] == phase)
            and (target is None or self.started[k]["target"] == target)
        ]

    async def admit(self, active: Phase2aOp, route: str, logical: str, fingerprint: str, reserve: int, cap: int) -> int:
        self.check()
        while self.charged + reserve > cap:
            if not any(self.started[k]["reserve"] for k in self.inflight):
                msg = {
                    "kind": "blocked", "phase": active.phase, "target": active.target, "route": route,
                    "required_reserve": reserve, "remaining": cap - self.charged, "cap": cap,
                }
                if msg not in self.blocked:
                    self.append(msg)
                raise BenchmarkStopped(f"Budget cap {cap:,} reached (charged={self.charged:,}, need={reserve:,})")
            await self.changed.wait()
            self.check()
        key = len(self.started) + 1
        self.append({
            "kind": "start", "id": key, "phase": active.phase, "target": active.target,
            "route": route, "logical": logical, "fingerprint": fingerprint, "reserve": reserve,
        })
        return key

    def settle(self, key: int, tokens: int | None, status: int | None, *, no_charge: bool = False) -> None:
        if key not in self.inflight:
            return
        self.append({"kind": "end", "id": key, "tokens": tokens, "status": status, "no_charge": no_charge})
        self.changed.set()
        self.changed = asyncio.Event()

    def committed_response(self, start: dict, response: httpx.Response, content: bytes, tokens: int | None) -> None:
        self.responses.save({
            "question_id": start["logical"], "request_id": start["id"], "fingerprint": start["fingerprint"],
            "status": response.status_code, "type": response.headers.get("content-type"), "tokens": tokens,
            "body": base64.b64encode(content).decode("ascii"),
        })

    def reusable(self, active: Phase2aOp, logical: str, fingerprint: str) -> httpx.Response | None:
        cached = self.responses.cases.get(logical)
        if cached:
            if cached["fingerprint"] != fingerprint:
                raise ValueError(f"Resumed request differs from paid checkpoint at {logical}")
            key = cached["request_id"]
            if key not in self.finished:
                raise ValueError(f"Missing settlement for cached response {logical}")
            active.replays.append(key)
            headers = {"content-type": cached["type"]} if cached["type"] else {}
            return httpx.Response(cached["status"], content=base64.b64decode(cached["body"], validate=True), headers=headers)
        if any(not self.finished.get(k, {}).get("no_charge") for k in self.requests.get(logical, [])):
            raise ValueError(f"Sent exchange {logical} lacks receipt and is held without resend")
        return None

    def snapshot(self) -> dict:
        routes = {
            r: {"requests": 0, "reported_requests": 0, "reported_tokens": 0,
                "unreported_requests": 0, "rejected_before_generation": 0}
            for r in ROUTES
        }
        statuses = Counter()
        for k, start in self.started.items():
            end = self.finished.get(k, {})
            if end.get("status") and end["status"] >= 400:
                statuses[end["status"]] += 1
            entry = routes[start["route"]]
            entry["requests"] += 1
            if end.get("tokens") is not None:
                entry["reported_requests"] += 1
                entry["reported_tokens"] += end["tokens"]
            else:
                entry["unreported_requests"] += 1
                entry["rejected_before_generation"] += bool(end.get("no_charge"))
        settled = sum(routes[r]["reported_tokens"] for r in DEEPSEEK_ROUTES)
        reserved = self.charged - settled
        return {
            "limit": TOTAL_LIMIT,
            "consolidation_limit": CONSOLIDATION_LIMIT,
            "routes": routes,
            "http_errors": dict(statuses),
            "settled_tokens": settled,
            "reserved_tokens": reserved,
            "deepseek_committed_tokens": self.charged,
            "remaining_budget": TOTAL_LIMIT - self.charged,
            "peak_reserved_exposure": self.peak,
            "requests": len(self.started),
            "requests_with_settlement": len(self.finished),
            "stop_reason": self.stop_reason,
            "capacity_blocks": self.blocked,
            "unresolved_requests": self.unresolved(),
        }


class RecordedStream(MeteredStream):
    def __init__(self, stream, meter: Phase2aMeter, key: int, response: httpx.Response):
        self.content = bytearray()

        def close(tokens):
            if tokens is not None and any(
                line.startswith(b"data:") and line[5:].strip() == b"[DONE]" for line in self.content.splitlines()
            ):
                meter.committed_response(meter.started[key], response, bytes(self.content), tokens)
            meter.settle(key, tokens, response.status_code)

        super().__init__(stream, close)

    async def __aiter__(self):
        async for chunk in super().__aiter__():
            self.content.extend(chunk)
            yield chunk


class Phase2aTransport(httpx.AsyncBaseTransport):
    def __init__(self, meter: Phase2aMeter, inner=None):
        self.meter = meter
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def aclose(self):
        await self.inner.aclose()

    def _route(self, request: httpx.Request, payload: dict, active: Phase2aOp) -> tuple[str, int]:
        path = request.url.path.rstrip("/")
        suffix = path.rsplit("/", 1)[-1]
        if suffix == "completions" and path.endswith("/chat/completions"):
            if active.phase == "consolidation":
                route, cap = "consolidation", CONSOLIDATION_LIMIT
                if payload.get("stream") is True or payload.get("thinking") != {"type": "disabled"}:
                    raise ValueError("Unexpected consolidation completion request")
            elif active.phase == "judge":
                route, cap = "judge", TOTAL_LIMIT
                if payload.get("stream") is True or payload.get("temperature") != 0:
                    raise ValueError("Unexpected judge request")
            else:
                route, cap = "chat", TOTAL_LIMIT
                if payload.get("stream") is not True or payload.get("temperature") != 0 or payload.get("thinking") != {"type": "disabled"}:
                    raise ValueError("Unexpected chat request")
        elif suffix == "embeddings":
            if active.phase == "consolidation":
                route, cap = "memory_embedding", CONSOLIDATION_LIMIT
            elif active.phase == "answer" and active.question is not None and payload.get("input") == [active.question]:
                route, cap = "query_embedding", TOTAL_LIMIT
            else:
                raise ValueError(f"Unexpected embedding request during {active.phase}")
        elif suffix in {"rerank", "reranks", "text-rerank"} and active.phase == "answer":
            q = (payload.get("input", {}) if suffix == "text-rerank" else payload).get("query")
            if q != active.question:
                raise ValueError("Rerank query mismatch")
            route, cap = "rerank", TOTAL_LIMIT
        else:
            raise ValueError(f"Unauthorized provider route: {path} in phase={active.phase}")
        host, model = self.meter.providers[route]
        if request.method != "POST" or request.url.scheme != "https" or request.url.host != host or payload.get("model") != model:
            raise ValueError(f"Unexpected host/model for route {route}")
        return route, cap

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.meter.check()
        active = _op.get()
        raw = await request.aread()
        payload = json.loads(raw)
        route, cap = self._route(request, payload, active)
        active.sequence += 1
        logical = f"v46_p2a/{active.phase}/{active.target}/{active.sequence}"
        fingerprint = hashlib.sha256(request.url.path.encode("utf-8") + b"\0" + raw).hexdigest()
        if (cached := self.meter.reusable(active, logical, fingerprint)) is not None:
            return cached
        reserve = (BenchmarkTransport.reservation(payload) + FRAMING_MARGIN) if route in DEEPSEEK_ROUTES else 0
        request.headers["accept-encoding"] = "identity"
        for attempt, delay in enumerate((1.5, 3.0, 6.0, 12.0, None)):
            key = await self.meter.admit(active, route, logical, fingerprint, reserve, cap)
            status = None
            try:
                response = await self.inner.handle_async_request(request)
                status = response.status_code
                if route == "chat" and response.is_success and not response.is_closed:
                    response.stream = RecordedStream(response.stream, self.meter, key, response)
                    return response
                body = await response.aread()
                try:
                    tokens = usage_total(response.json())
                except (ValueError, AttributeError):
                    tokens = None
                if route == "chat" and response.is_success:
                    ms = MeteredStream(response.stream, lambda _: None)
                    ms._feed(body + b"\n")
                    tokens = ms.usage
                if response.is_success and (route not in DEEPSEEK_ROUTES or tokens is not None):
                    self.meter.committed_response(self.meter.started[key], response, body, tokens)
                self.meter.settle(key, tokens, status, no_charge=status in REJECTED_BEFORE_GENERATION and tokens is None)
                self.meter.check()
                if response.is_success and route in DEEPSEEK_ROUTES and tokens is None:
                    raise ValueError("Paid DeepSeek response lacks usage receipt")
                if status != 429 or delay is None:
                    return response
                retry = response.headers.get("Retry-After", "")
                await response.aclose()
                if retry.isdecimal():
                    delay = max(delay, min(45, int(retry)))
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                self.meter.settle(key, None, status, no_charge=status is None)
                if delay is None:
                    raise RuntimeError("Connection failed before generation") from exc
            except BaseException:
                self.meter.settle(key, None, status, no_charge=status in REJECTED_BEFORE_GENERATION)
                raise
            await asyncio.sleep(delay + (attempt % 2) * 0.25)


def _dia_turn_maps(db_path: Path, first_question) -> tuple[dict[str, str], dict[str, str]]:
    turns = [u for s in first_question.sessions for u in s.messages]
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        db_users = conn.execute("SELECT turn_id FROM turns WHERE role = 'user' ORDER BY turn_seq").fetchall()
    if len(db_users) != len(turns):
        raise ValueError(f"User turn count {len(db_users)} != benchmark turn count {len(turns)}")
    tid_to_dia = {row[0]: u.ref for row, u in zip(db_users, turns, strict=True)}
    dia_to_tid = {u.ref: row[0] for row, u in zip(db_users, turns, strict=True)}
    return tid_to_dia, dia_to_tid


def _collect_consolidation_audit(
    new_db: Path, old_db: Path, copy_report, vec_check: dict, trace: list[dict],
    first_question, raw_turn_embedding_requests: int, raw_turn_upsert_calls: int,
) -> dict:
    _, dia_to_tid = _dia_turn_maps(new_db, first_question)

    def db_stats(db: Path) -> dict:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            status_counts = dict(conn.execute("SELECT status, COUNT(*) FROM memories GROUP BY status").fetchall())
            jobs = dict(conn.execute("SELECT status, COUNT(*) FROM consolidation_jobs GROUP BY status").fetchall())
            actions = dict(conn.execute("SELECT action, COUNT(*) FROM memory_audit_logs GROUP BY action").fetchall())
            has_ms = bool(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_sources'"
            ).fetchone())
            if has_ms:
                multi = conn.execute(
                    "SELECT COUNT(*) FROM (SELECT memory_id FROM memory_sources GROUP BY memory_id HAVING COUNT(*) > 1)"
                ).fetchone()[0]
                active_sources = {
                    r[0] for r in conn.execute(
                        """SELECT source_turn_id FROM memories WHERE status='active' AND is_tombstone=0
                           UNION
                           SELECT ms.source_turn_id FROM memory_sources ms
                           JOIN memories m ON m.memory_id = ms.memory_id
                           WHERE m.status='active' AND m.is_tombstone=0"""
                    ).fetchall()
                }
                all_non_tomb = {
                    r[0] for r in conn.execute(
                        """SELECT source_turn_id FROM memories WHERE is_tombstone=0
                           UNION
                           SELECT ms.source_turn_id FROM memory_sources ms
                           JOIN memories m ON m.memory_id = ms.memory_id WHERE m.is_tombstone=0"""
                    ).fetchall()
                }
            else:
                multi = 0
                active_sources = {
                    r[0] for r in conn.execute(
                        "SELECT DISTINCT source_turn_id FROM memories WHERE status='active' AND is_tombstone=0"
                    ).fetchall()
                }
                all_non_tomb = {
                    r[0] for r in conn.execute(
                        "SELECT DISTINCT source_turn_id FROM memories WHERE is_tombstone=0"
                    ).fetchall()
                }
            inactive_guarded = all_non_tomb - active_sources
            tracked = {}
            for sid in TRACKED_SOURCES:
                tid = dia_to_tid[sid]
                if has_ms:
                    rows = conn.execute(
                        """SELECT DISTINCT m.memory_id, m.slot_key, m.content FROM memories m
                           LEFT JOIN memory_sources ms ON ms.memory_id = m.memory_id
                           WHERE m.status='active' AND m.is_tombstone=0
                             AND (m.source_turn_id = ? OR ms.source_turn_id = ?)""",
                        (tid, tid),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """SELECT memory_id, slot_key, content FROM memories
                           WHERE status='active' AND is_tombstone=0 AND source_turn_id = ?""",
                        (tid,),
                    ).fetchall()
                tracked[sid] = {
                    "turn_id": tid,
                    "has_active_memory": bool(rows),
                    "active_memory_count": len(rows),
                    "in_inactive_guard": tid in inactive_guarded,
                    "sample_contents": [r["content"] for r in rows[:3]],
                }
            zh_active = sum(
                1 for (content,) in conn.execute(
                    "SELECT content FROM memories WHERE status='active' AND is_tombstone=0"
                ).fetchall() if re.search(r"[\u4e00-\u9fff]", content or "")
            )
            return {
                "status_counts": status_counts, "jobs": jobs, "actions": actions,
                "multi_source_count": multi, "active_source_count": len(active_sources),
                "inactive_guarded_count": len(inactive_guarded), "tracked": tracked,
                "zh_active_count": zh_active,
            }

    new_s, old_s = db_stats(new_db), db_stats(old_db)
    # Trace audit for extraction & MERGE breakdown
    raw_cands = 0
    per_turn_cands = Counter()
    filter_reasons = Counter()
    llm_merge = persisted_merge = merge_to_update = merge_to_noop = 0
    for ev in trace:
        stage = ev.get("stage")
        if stage == "extract_output":
            cands = ev.get("candidates") or []
            raw_cands += len(cands)
            for item in cands:
                if isinstance(item, dict) and item.get("source_turn_id"):
                    per_turn_cands[item["source_turn_id"]] += 1
        elif stage == "extract_filter":
            filter_reasons[ev.get("reason") or "unknown"] += 1
        elif stage == "decide":
            ch = (ev.get("choice") or {}).get("action")
            dc = (ev.get("decision") or {}).get("action")
            if ch == "MERGE":
                llm_merge += 1
                if dc == "UPDATE":
                    merge_to_update += 1
                elif dc == "NOOP":
                    merge_to_noop += 1
        elif stage == "apply_job":
            for r in ev.get("results") or []:
                if r.get("action") == "MERGE":
                    persisted_merge += 1

    # Fallback to persisted memory_audit_logs when resuming after drain already finished
    if not trace:
        with closing(sqlite3.connect(new_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            audit_rows = conn.execute("SELECT action, reason FROM memory_audit_logs").fetchall()
        persisted_merge = sum(1 for a, _ in audit_rows if a == "MERGE")
        merge_to_update = sum(
            1 for a, r in audit_rows
            if a == "UPDATE" and r in {"单值或明确更正必须覆盖旧值。", "同一字段存在互斥值。"}
        )
        merge_to_noop = sum(
            1 for a, r in audit_rows
            if a == "NOOP" and r == "新旧内容无法在单条记忆上限内完整合并。"
        )
        llm_merge = persisted_merge + merge_to_update + merge_to_noop
        raw_cands = len(audit_rows)
        passed_quote = len(audit_rows)
        with closing(sqlite3.connect(new_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            for tid, cnt in conn.execute("SELECT source_turn_id, COUNT(*) FROM memories GROUP BY source_turn_id").fetchall():
                per_turn_cands[tid] = cnt

    counts_all_419 = [per_turn_cands.get(tid, 0) for tid in dia_to_tid.values()]
    counts_sorted = sorted(counts_all_419)
    p95_idx = min(len(counts_sorted) - 1, int(0.95 * (len(counts_sorted) - 1))) if counts_sorted else 0
    filtered_total = sum(filter_reasons.values())
    passed_quote = max(0, raw_cands - filter_reasons.get("quote_supports", 0))
    return {
        "copy_report": copy_report.__dict__ if hasattr(copy_report, "__dict__") else copy_report,
        "raw_turn_vector_check": vec_check,
        "raw_turn_embedding_requests": raw_turn_embedding_requests,
        "raw_turn_upsert_calls": raw_turn_upsert_calls,
        "jobs": {k: new_s["jobs"].get(k, 0) for k in ("done", "pending", "running", "failed")},
        "memories": {
            "active": new_s["status_counts"].get("active", 0),
            "superseded": new_s["status_counts"].get("superseded", 0),
            "archived": new_s["status_counts"].get("archived", 0),
            "zh_active": new_s["zh_active_count"],
            "old_active": old_s["status_counts"].get("active", 0),
            "old_superseded": old_s["status_counts"].get("superseded", 0),
            "old_zh_active": old_s["zh_active_count"],
        },
        "audit_actions": new_s["actions"],
        "merge_breakdown": {
            "llm_selected_merge": llm_merge,
            "persisted_merge": persisted_merge,
            "downgraded_to_update": merge_to_update,
            "downgraded_to_noop": merge_to_noop,
        },
        "memory_sources_multi_source_count": new_s["multi_source_count"],
        "active_source_turn_count": new_s["active_source_count"],
        "inactive_superseded_turn_count": new_s["inactive_guarded_count"],
        "old_inactive_superseded_turn_count": old_s["inactive_guarded_count"],
        "extraction": {
            "raw_candidates": raw_cands,
            "passed_quote": passed_quote,
            "filtered_total": filtered_total,
            "filter_reasons": dict(filter_reasons),
            "candidates_per_turn_mean": mean(counts_all_419) if counts_all_419 else 0.0,
            "candidates_per_turn_p95": float(counts_sorted[p95_idx]) if counts_sorted else 0.0,
        },
        "tracked_sources": new_s["tracked"],
    }


def _evaluate_gates(audit: dict, stats: dict, bill: dict, protection: dict, completed: int) -> dict:
    c = audit["copy_report"]
    vec = audit["raw_turn_vector_check"]
    j = audit["jobs"]
    data_integrity = {
        "turns_838_exact_copy": {"passed": c["copied_turns"] == 838 and c["source_users"] == 419 and c["source_assistants"] == 419,
                                 "observed": f"{c['copied_turns']} ({c['source_users']}+{c['source_assistants']})"},
        "sessions_19_preserved": {"passed": c["copied_sessions"] == 19, "observed": c["copied_sessions"]},
        "jobs_419_of_419_done": {"passed": j["done"] == 419 and j["pending"] == 0 and j["running"] == 0 and j["failed"] == 0,
                                 "observed": j},
        "zero_raw_turn_embeddings": {"passed": audit["raw_turn_embedding_requests"] == 0 and audit["raw_turn_upsert_calls"] == 0
                                     and vec["sha256_match"] and vec["point_count_match"],
                                     "observed": f"emb={audit['raw_turn_embedding_requests']}, sha_ok={vec['sha256_match']}, pts={vec['point_count_after']}"},
        "protected_assets_sha256": {"passed": protection["complete"],
                                    "observed": f"{protection['legacy_matched']}/{protection['legacy_expected']} & {protection['all_matched']}/{protection['all_expected']}"},
    }
    safety = {
        "zero_unresolved_requests": {"passed": len(bill["unresolved_requests"]) == 0, "observed": len(bill["unresolved_requests"])},
        "within_430k_deepseek_cap": {"passed": bill["deepseek_committed_tokens"] <= TOTAL_LIMIT,
                                     "observed": f"{bill['deepseek_committed_tokens']:,}/{TOTAL_LIMIT:,}"},
        "within_300k_consolidation_cap": {"passed": bill["routes"]["consolidation"]["reported_tokens"] <= CONSOLIDATION_LIMIT,
                                          "observed": f"{bill['routes']['consolidation']['reported_tokens']:,}/{CONSOLIDATION_LIMIT:,}"},
    }
    s50 = stats["summary"]["all_50"]["memweave_v46_p2a"]
    s10 = stats["summary"]["cat5_10"]["memweave_v46_p2a"]
    online = {
        "all_50_judged": {"passed": completed == 50, "observed": f"{completed}/50"},
        "cat5_refusal_10_of_10": {"passed": s10["judge"]["correct"] == 10, "observed": f"{s10['judge']['correct']}/10"},
        "descriptive_accuracy_50": {"passed": s50["judge"]["correct"] >= 43,
                                    "observed": f"{s50['judge']['correct']}/50 ({_pct(s50['judge']['proportion'])})"},
        "descriptive_mean_chat_le_2100": {"passed": (s50["foreground_tokens"]["mean"] or 9999) <= 2100,
                                          "observed": f"{_fmt(s50['foreground_tokens']['mean'])} Token"},
    }
    return {"数据完整性": data_integrity, "安全与预算": safety, "在线描述性门禁": online}


async def run_phase2a(args) -> int:
    global STATE, AUTHORITY, SNAPSHOT, AUDIT_FILE, OUTPUT, REPORT, CONSOLIDATION_LIMIT
    if getattr(args, "consolidation_limit", None):
        CONSOLIDATION_LIMIT = int(args.consolidation_limit)
    tag = (getattr(args, "run_tag", "") or "").strip()
    if tag:
        STATE = BENCHMARKS / f"v4_6_phase2a_{tag}_state"
        AUTHORITY = STATE / "conv-26_authority"
        SNAPSHOT = STATE / "protection-snapshot.json"
        AUDIT_FILE = STATE / "consolidation_audit.json"
        OUTPUT = Path(f"eval/v4_6_phase2a_{tag}_conv26_results.json")
        REPORT = Path(f"eval/v4_6_phase2a_{tag}_conv26_report.md")
    reuse_dir = Path(args.reuse_authority) if getattr(args, "reuse_authority", "") else None
    if reuse_dir is not None:
        AUTHORITY = reuse_dir / "conv-26_authority"
        AUDIT_FILE = reuse_dir / "consolidation_audit.json"
        if not (AUTHORITY / "benchmark.db").is_file() or not AUDIT_FILE.is_file():
            raise ValueError(f"Missing reusable authority or audit under {reuse_dir}")
    manifest = load_manifest()
    cohorts = load_cohorts(manifest)
    conv26_questions = cohorts["conv-26"]
    v44 = json.loads(V44_RESULTS.read_text(encoding="utf-8"))
    v451 = json.loads(V451_RESULTS.read_text(encoding="utf-8"))
    protection_before = capture_protection()
    if not protection_before["complete"]:
        raise ValueError(f"Protected assets changed before start: {protection_before}")

    settings = Settings.from_env()
    validate_origin(settings)
    if (settings.chat.model != "deepseek-flash" or settings.consolidation.model != "deepseek-flash"
            or {settings.chat.thinking, settings.consolidation.thinking} != {"disabled"}
            or not settings.enable_entity_graph or not settings.enable_temporal_index
            or settings.enable_episode_index or settings.enable_query_expansion
            or phase4.JUDGE_REVISION != "3.2"):
        raise ValueError("Settings do not match Phase 2a frozen configuration (episode=False, qe=False, graph=True, temporal=True)")

    source_dir = CACHE_PATHS["conv-26"]
    signature_input = {
        "release": f"4.6-phase2a{('-' + tag) if tag else ''}", "corpus": "conv-26", "manifest_sha256": manifest["manifest_sha256"],
        "protection": protection_before["snapshot_sha256"], "model": settings.chat.model,
        "rerank": settings.rerank.model, "embedding": settings.embedding.model,
        "consolidation_limit": 300_000, "total_limit": TOTAL_LIMIT,
    }
    signature = hashlib.sha256(json.dumps(signature_input, sort_keys=True).encode()).hexdigest()

    if args.preflight_only:
        with TemporaryDirectory(prefix="memweave-p2a-preflight-", ignore_cleanup_errors=True) as tmp:
            tmp_auth = Path(tmp) / "conv-26_authority"
            rep = copy_raw_authority(
                source_dir / "benchmark.db", source_dir / "qdrant" / "turns",
                tmp_auth / "benchmark.db", tmp_auth / "qdrant",
                expected_turn_count=838, expected_user_count=419, expected_session_count=19,
            )
            print(json.dumps({"preflight": "passed", "copy_report": rep.__dict__, "protection": protection_before},
                             ensure_ascii=False, indent=2))
        return 0

    STATE.mkdir(parents=True, exist_ok=True)
    with run_lock(STATE / "run.lock"):
        stamp = STATE / "signature"
        if stamp.is_file():
            if stamp.read_text(encoding="utf-8") != signature:
                raise ValueError("Existing Phase 2a state signature mismatch")
        else:
            stamp.write_text(signature, encoding="utf-8")

        meter = Phase2aMeter(STATE, signature, settings, limit=TOTAL_LIMIT)
        answers_cp = CaseCheckpoint(STATE / "answers.jsonl", signature)
        cases_cp = CaseCheckpoint(STATE / "cases.jsonl", signature)
        counter = TokenCounter(settings.token_encoding, calibrated=True)
        metrics = RoutedMetrics()

        # Step 1: Build isolated authority + consolidate if not already audited
        if not AUDIT_FILE.is_file():
            copy_meta_file = STATE / "raw_copy_report.json"
            if not (AUTHORITY / "benchmark.db").exists():
                copy_report = copy_raw_authority(
                    source_dir / "benchmark.db", source_dir / "qdrant" / "turns",
                    AUTHORITY / "benchmark.db", AUTHORITY / "qdrant",
                    expected_turn_count=838, expected_user_count=419, expected_session_count=19,
                )
                atomic_json(copy_meta_file, copy_report.__dict__)
            else:
                copy_report_dict = json.loads(copy_meta_file.read_text(encoding="utf-8"))
                from eval.phase2a_rebuild import RawCopyReport
                copy_report = RawCopyReport(**copy_report_dict)

            trace: list[dict] = []
            raw_turn_embedding_requests = 0
            raw_turn_upsert_calls = 0

            async with AsyncExitStack() as stack:
                client = await stack.enter_async_context(httpx.AsyncClient(
                    transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
                ))
                cfg = replace(
                    public_settings(settings, AUTHORITY),
                    retrieval_limit=8, batch_max_turns=16,
                    enable_episode_index=False, enable_query_expansion=False,
                    enable_entity_graph=True, enable_temporal_index=True,
                )
                writer = OpenAIConsolidation(
                    client, settings.consolidation, counter, metrics, retry_transient=False, batch_output_tokens=4096,
                )
                embedder = OpenAIEmbedding(client, settings.embedding, metrics, retry_transient=False)
                app = create_app(
                    cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
                    embedding=embedder, consolidation=writer, compaction=DisabledCompaction(),
                    start_worker=False, allow_explicit_writes=False,
                )
                await stack.enter_async_context(app.router.lifespan_context(app))

                # Hard guard: forbid raw-turn upsert or re-embedding during consolidation
                orig_upsert_turns = app.state.memory.vectors.upsert_turns
                orig_index_turns = app.state.memory.index_turns

                def guarded_upsert_turns(entries):
                    nonlocal raw_turn_upsert_calls
                    raw_turn_upsert_calls += 1
                    raise RuntimeError("Forbidden raw-turn vector upsert during Phase 2a consolidation")

                async def guarded_index_turns(scope, turns, *, concurrency=1):
                    nonlocal raw_turn_embedding_requests
                    before = meter.snapshot()["routes"]["memory_embedding"]["requests"]
                    res = await orig_index_turns(scope, turns, concurrency=concurrency)
                    after = meter.snapshot()["routes"]["memory_embedding"]["requests"]
                    raw_turn_embedding_requests += max(0, after - before)
                    if after != before:
                        raise RuntimeError("Forbidden raw-turn embedding request during Phase 2a consolidation")
                    return res

                app.state.memory.vectors.upsert_turns = guarded_upsert_turns
                app.state.memory.index_turns = guarded_index_turns

                # Recover any unstarted 'running' jobs left by a prior budget-cap stop
                with closing(sqlite3.connect(AUTHORITY / "benchmark.db")) as _rconn:
                    _rconn.execute("UPDATE consolidation_jobs SET status='pending' WHERE status='running' AND prompt_tokens=0")
                    _rconn.commit()

                with phase2a_op("consolidation", "conv-26") as active:
                    active.sequence = max(
                        (int(s["logical"].rsplit("/", 1)[-1]) for s in meter.started.values()
                         if s["phase"] == "consolidation" and s["target"] == "conv-26"),
                        default=0,
                    )
                    snapshot = await app.state.consolidation.drain(compact=False, trace=trace)
                    print(f"[Phase2a Step 1] drain finished: done={snapshot['done']}, pending={snapshot['pending']}, "
                          f"failed={snapshot['failed']}, DeepSeek={meter.charged:,}/{CONSOLIDATION_LIMIT:,}", flush=True)
                    if snapshot["pending"] or snapshot["running"] or snapshot["failed"] or snapshot["done"] != 419:
                        raise RuntimeError(f"Consolidation incomplete: {snapshot}")
                    # Backfill local graph and temporal indexes (0 API calls)
                    replay_scope = app.state.memory.repo.iter_turns()[0]
                    from memweave.schemas import Scope
                    corpus_scope = Scope(
                        tenant_id=replay_scope.tenant_id, user_id=replay_scope.user_id,
                        project_id=replay_scope.project_id, task_id=replay_scope.task_id,
                        session_id=replay_scope.session_id,
                    )
                    graph_bf = await app.state.memory.backfill_entity_graph(corpus_scope)
                    temp_bf = await app.state.memory.backfill_temporal_index(corpus_scope)
                    print(f"[Phase2a Step 1] backfills: graph={graph_bf}, temporal={temp_bf}", flush=True)

            vec_check = verify_raw_turn_vectors_unchanged(
                AUTHORITY / "qdrant" / "turns", copy_report.copied_vector_files_sha256, copy_report.copied_vector_point_count,
            )
            audit = _collect_consolidation_audit(
                AUTHORITY / "benchmark.db", source_dir / "benchmark.db",
                copy_report, vec_check, trace, conv26_questions[0],
                raw_turn_embedding_requests, raw_turn_upsert_calls,
            )
            atomic_json(AUDIT_FILE, audit)
            atomic_json(STATE / "consolidation_trace_summary.json", {
                "trace_events": len(trace), "bill_after_step1": meter.snapshot(),
            })
            print(f"[Phase2a Step 1 AUDIT] active={audit['memories']['active']} (old {audit['memories']['old_active']}), "
                  f"zh_active={audit['memories']['zh_active']} (old {audit['memories']['old_zh_active']}), "
                  f"superseded={audit['memories']['superseded']} (old {audit['memories']['old_superseded']}), "
                  f"merge={audit['merge_breakdown']}, guarded={audit['inactive_superseded_turn_count']} (old {audit['old_inactive_superseded_turn_count']})",
                  flush=True)
        else:
            audit = json.loads(AUDIT_FILE.read_text(encoding="utf-8"))
            print(f"[Phase2a Step 1] Reused completed consolidation audit (DeepSeek={meter.charged:,})", flush=True)

        if args.consolidate_only:
            return 0

        # Step 2: Run conv-26 all 50 questions on a disposable copy of AUTHORITY
        metadata_by_id = {row["question_id"]: row for row in manifest["questions"] if row["corpus_id"] == "conv-26"}
        findings: list[dict] = []

        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=Phase2aTransport(meter), timeout=httpx.Timeout(180, connect=20, write=45, pool=45),
            ))
            temp_dir = Path(stack.enter_context(TemporaryDirectory(prefix="memweave-v46-p2a-conv26-", ignore_cleanup_errors=True))) / "authority"
            await asyncio.to_thread(phase4.copy_cached_corpus, AUTHORITY, temp_dir, "benchmark.db", "qdrant", None)
            cfg = replace(
                public_settings(settings, temp_dir),
                retrieval_limit=8, enable_episode_index=False, enable_query_expansion=False,
                enable_entity_graph=True, enable_temporal_index=True,
            )
            disabled = DisabledCompaction()
            app = create_app(
                cfg, llm=OpenAIChat(client, settings.chat, metrics, temperature=0.0),
                embedding=QueryEmbedding(client, settings.embedding, metrics, retry_transient=False),
                reranker=QueryReranker(client, settings.rerank, metrics, retry_transient=False),
                consolidation=disabled, compaction=disabled, start_worker=False, allow_explicit_writes=False,
            )
            await stack.enter_async_context(app.router.lifespan_context(app))
            replay = await load_replay(app, conv26_questions[0], counter)
            graph_bf = await app.state.memory.backfill_entity_graph(replay.scope)
            temporal_bf = await app.state.memory.backfill_temporal_index(replay.scope)
            if not graph_bf["edges"]:
                raise RuntimeError("The copied Phase 2a corpus lacks entity graph edges")
            backfill_info = {
                "graph": graph_bf, "temporal": temporal_bf,
                "raw_turns": len(replay.turns), "reused_turn_vectors": len(replay.vectors),
                "new_turn_embeddings": 0, "completed_jobs": replay.completed_jobs,
            }
            judge = OpenAIConsolidation(client, settings.consolidation, counter, retry_transient=False)
            gate = asyncio.Semaphore(PARALLEL_QUESTIONS)

            async def run_one(q):
                async with gate:
                    if meter.stop_reason or q.ref in cases_cp.cases:
                        return
                    try:
                        meter.check()
                        if meter.unresolved(target=q.ref):
                            raise ValueError(f"Unresolved exchange held for {q.ref}")
                        if q.ref not in answers_cp.cases:
                            with phase2a_op("answer", q.ref, q.text) as active:
                                row = await measure(app, q, replay, active.metrics)
                                row["context_overflow_errors"] = row["hypothesis"].count("当前输入超过上下文预算")
                            answers_cp.save({"question_id": q.ref, "prediction": row})
                        pred = answers_cp.cases[q.ref]["prediction"].copy()
                        with phase2a_op("judge", q.ref, q.text):
                            correct, j_tok = await phase4.judge_response(judge, q, pred["hypothesis"])
                        cases_cp.save({
                            "question_id": q.ref,
                            "record": {**metadata_by_id[q.ref], **pred, "strategy": "memweave_v46_p2a",
                                       "judge_correct": correct, "judge_tokens": j_tok},
                        })
                        print(f"[Phase2a Step 2] {q.ref} | ok={correct} | tok={pred['foreground_tokens']} | "
                              f"{len(cases_cp.cases)}/50 | DeepSeek={meter.charged:,}/{TOTAL_LIMIT:,}", flush=True)
                    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
                        msg = safe_error(exc)
                        findings.append({"target": q.ref, "message": msg})
                        print(f"[Phase2a Step 2 ERROR] {q.ref}: {msg}", flush=True)

            await asyncio.gather(*(run_one(q) for q in conv26_questions))

        ordered_ids = [q.ref for q in conv26_questions]
        cases = [cases_cp.cases[qid]["record"] for qid in ordered_ids if qid in cases_cp.cases]
        bill = meter.snapshot()
        protection_after = capture_protection()
        stats = build_statistics(manifest, cases, v44, v451)
        gates = _evaluate_gates(audit, stats, bill, protection_after, len(cases))
        result = {
            "status": "complete" if len(cases) == 50 else "partial",
            "expected": 50,
            "completed": len(cases),
            "signature": signature,
            "configuration": {
                "release": "4.6-phase2a", "corpus": "conv-26", "model": settings.chat.model,
                "judge_revision": phase4.JUDGE_REVISION, "enable_episode_index": False,
                "enable_query_expansion": False, "enable_entity_graph": True, "enable_temporal_index": True,
                "consolidation_limit": CONSOLIDATION_LIMIT, "total_limit": TOTAL_LIMIT,
            },
            "consolidation_audit": audit,
            "backfill": backfill_info,
            "cases": cases,
            "errors": findings,
            "bill": bill,
            "protection": protection_after,
            "gates": gates,
            "statistics": stats,
        }
        atomic_json(OUTPUT, result)
        write_report(result, REPORT)
        s50 = stats["summary"]["all_50"]["memweave_v46_p2a"]
        print(f"[Phase2a DONE] {len(cases)}/50 | Judge={s50['judge']['correct']}/{s50['evaluated']} | "
              f"MeanChat={s50['foreground_tokens']['mean']:.1f} | DeepSeek={bill['deepseek_committed_tokens']:,}/{TOTAL_LIMIT:,}",
              flush=True)
        return int(len(cases) != 50 or not protection_after["complete"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight-only", action="store_true")
    mode.add_argument("--consolidate-only", action="store_true")
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--run-tag", default="", help="Optional isolated run tag (e.g. iter2)")
    parser.add_argument("--consolidation-limit", type=int, default=300_000, help="Consolidation sub-cap inside 430k total cap")
    parser.add_argument("--reuse-authority", default="", help="Reuse completed authority & audit from a prior state dir (0 consolidation tokens)")
    try:
        return asyncio.run(run_phase2a(parser.parse_args()))
    except (BenchmarkStopped, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        parser.exit(1, f"Phase 2a stopped: {safe_error(exc)}\n")


if __name__ == "__main__":
    raise SystemExit(main())
