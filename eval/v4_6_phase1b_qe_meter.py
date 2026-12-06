"""Restrict Phase 1b provider traffic and durably enforce the cumulative DeepSeek cap."""

import asyncio
import base64
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os

import httpx

from eval.benchmark_runtime import BenchmarkStopped, BenchmarkTransport, CaseCheckpoint, usage_total
from eval.v4_4_locomo100_meter import FRAMING_MARGIN
from memweave.core.query_expansion import parse_expanded_queries
from memweave.llm import OpenAIReranker, ProviderMetrics


LIMIT = 35_000
ROUTES = ("expansion", "chat", "judge", "embedding", "rerank", "consolidation")
DEEPSEEK = frozenset(("expansion", "chat", "judge"))
SHARED_RETRIEVAL = frozenset(("expansion", "embedding", "rerank"))
ROUTE_LIMITS = {"expansion": 1, "embedding": 1, "rerank": 1, "chat": 2, "judge": 1}
DISPATCH_ROUTES = {("A", "answer"): SHARED_RETRIEVAL, ("B", "answer"): {"chat"}, ("B", "judge"): {"judge"}}
STAGE_B_TARGETS = frozenset(("conv-26:24", "conv-26:61", "conv-26:66", "conv-26:142", "conv-26:69",
                             "conv-41:37", "conv-41:47", "conv-26:176", "conv-41:154", "conv-41:156"))


class BudgetBlocked(RuntimeError):
    """The next request could not reserve its upper bound."""


class ReceiptUnavailable(RuntimeError):
    """A dispatched request cannot be repeated without an authoritative receipt."""


@dataclass
class QEOperation:
    stage: str
    target: str
    question: str
    phase: str
    sequences: Counter = field(default_factory=Counter)
    replays: list[int] = field(default_factory=list)
    metrics: ProviderMetrics = field(default_factory=ProviderMetrics)
    expanded_queries: list[str] = field(default_factory=list)


_active: ContextVar[QEOperation | None] = ContextVar("phase1b_qe_operation", default=None)


def qe_active() -> QEOperation:
    active = _active.get()
    if active is None:
        raise ValueError("Phase 1b provider traffic requires an authorized operation")
    return active


@contextmanager
def qe_operation(stage, target, question, *, phase="answer"):
    active = QEOperation(stage, target, question, phase)
    token = _active.set(active)
    try:
        yield active
    finally:
        _active.reset(token)


class QERoutedMetrics(ProviderMetrics):
    def __init__(self):
        pass

    @property
    def calls(self):
        return qe_active().metrics.calls


def _provider_routes(settings):
    reranker = OpenAIReranker(None, settings.rerank)
    routes = {
        "expansion": (httpx.URL(settings.consolidation.base_url.rstrip("/") + "/chat/completions"), settings.consolidation.model),
        "chat": (httpx.URL(settings.chat.base_url.rstrip("/") + "/chat/completions"), settings.chat.model),
        "judge": (httpx.URL(settings.consolidation.base_url.rstrip("/") + "/chat/completions"), settings.consolidation.model),
        "embedding": (httpx.URL(settings.embedding.base_url.rstrip("/") + "/embeddings"), settings.embedding.model),
        "rerank": (reranker.url, settings.rerank.model),
    }
    for name, (url, model) in routes.items():
        host = "api.deepseek.com" if name in DEEPSEEK else "dashscope.aliyuncs.com"
        if (url.scheme != "https" or url.host != host or url.port not in (None, 443) or url.username or url.password
                or url.query or url.fragment or not model):
            raise ValueError(f"Unexpected Phase 1b {name} provider origin or model")
    return routes


class QEMeter:
    def __init__(self, root, signature, settings, *, stage_a_targets, stage_b_targets,
                 stage_b_allowed=False, limit=LIMIT):
        if type(limit) is not int or not 0 < limit <= LIMIT:
            raise ValueError("Invalid Phase 1b DeepSeek limit")
        self.targets = {"A": dict(stage_a_targets), "B": dict(stage_b_targets)}
        if (not self.targets["B"].keys() <= STAGE_B_TARGETS
                or any(self.targets["A"].get(qid) != question for qid, question in self.targets["B"].items())):
            raise ValueError("Stage B questions must match their frozen Stage A entries")
        self.stage_b_allowed, self.limit = stage_b_allowed, limit
        self.routes = _provider_routes(settings)
        self.path = root / "provider_ledger.jsonl"
        self.responses = CaseCheckpoint(root / "wire_responses.jsonl", signature)
        self.started, self.finished, self.requests = {}, {}, {}
        self.blocked, self.replayed = [], Counter()
        self.inflight = set()
        self.charged = self.peak = 0
        self.stop_reason = None
        self.changed = asyncio.Event()
        if self.path.exists():
            for line in self.path.read_bytes().splitlines(keepends=True):
                if not line.endswith(b"\n"):
                    raise ValueError("The Phase 1b provider ledger contains an incomplete record")
                self._apply(json.loads(line))
        for key in sorted(self.inflight):
            start = self.started[key]
            cached = self.responses.cases.get(start["logical"], {})
            if self._matches_wire(start, cached):
                self.settle(key, cached["tokens"], cached["status"])
            else:
                self.settle(key, None, None)

    def authorize_stage_b(self):
        self.stage_b_allowed = True

    def validate_operation(self, active):
        if not active.question or self.targets.get(active.stage, {}).get(active.target) != active.question:
            raise ValueError("Phase 1b request question differs from the frozen stage target")
        if active.stage == "B" and not self.stage_b_allowed:
            raise ValueError("Stage B provider traffic requires the Stage A gate")
        if active.phase != "answer" and (active.stage, active.phase) != ("B", "judge"):
            raise ValueError("Stage A permits retrieval and expansion only")

    def _apply(self, row):
        kind = row["kind"]
        if kind == "start":
            key, route, reserve = row["id"], row["route"], row["reserve"]
            allowed = DISPATCH_ROUTES.get((row["stage"], row["phase"]), ())
            if (key != len(self.started) + 1 or row["logical"] in self.requests or route not in ROUTE_LIMITS
                    or type(reserve) is not int or (reserve <= 0 if route in DEEPSEEK else reserve != 0)
                    or row["target"] not in self.targets.get(row["stage"], {}) or route not in allowed
                    or self.charged + reserve > self.limit):
                raise ValueError("Invalid Phase 1b provider reservation ledger")
            self.started[key], self.requests[row["logical"]] = row, key
            self.inflight.add(key)
            self.charged += reserve
        elif kind == "end":
            key, tokens = row["id"], row["tokens"]
            if key not in self.inflight or (tokens is not None and (type(tokens) is not int or tokens < 0)):
                raise ValueError("Invalid Phase 1b provider settlement ledger")
            self.finished[key] = row
            self.inflight.remove(key)
            start = self.started[key]
            if start["route"] in DEEPSEEK and tokens is not None:
                self.charged += tokens - start["reserve"]
                if tokens > start["reserve"]:
                    self.stop_reason = "DeepSeek usage exceeded the conservative reservation"
            if row["status"] == 402:
                self.stop_reason = "Provider returned HTTP 402 Insufficient Balance"
            if self.charged > self.limit:
                self.stop_reason = "DeepSeek receipts exceeded the Phase 1b hard cap"
        elif kind == "blocked":
            self.blocked.append(row)
        else:
            raise ValueError("Unexpected Phase 1b ledger record")
        self.peak = max(self.peak, self.charged)

    def _append(self, row):
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._apply(row)

    def check(self):
        if self.stop_reason:
            raise BenchmarkStopped(self.stop_reason)

    async def admit(self, active, route, logical, fingerprint, reserve, *, input_items):
        self.check()
        while self.charged + reserve > self.limit:
            if not any(self.started[key]["reserve"] for key in self.inflight):
                row = {"kind": "blocked", "stage": active.stage, "target": active.target, "phase": active.phase,
                       "route": route, "required_reserve": reserve, "remaining": self.limit - self.charged}
                if row not in self.blocked:
                    self._append(row)
                raise BudgetBlocked(f"The Phase 1b {self.limit:,}-token cap cannot reserve this request")
            await self.changed.wait()
            self.check()
        if logical in self.requests:
            raise ReceiptUnavailable("The Phase 1b operation already dispatched this request")
        key = len(self.started) + 1
        self._append({"kind": "start", "id": key, "stage": active.stage, "target": active.target, "phase": active.phase,
                      "route": route, "logical": logical, "fingerprint": fingerprint, "reserve": reserve,
                      "input_items": input_items})
        return key

    def settle(self, key, tokens, status):
        if key not in self.inflight:
            return
        self._append({"kind": "end", "id": key, "tokens": tokens, "status": status})
        self.changed.set()
        self.changed = asyncio.Event()

    def save_response(self, key, response, content, tokens):
        start = self.started[key]
        self.responses.save({
            "question_id": start["logical"], "request_id": key, "fingerprint": start["fingerprint"],
            "status": response.status_code, "type": response.headers.get("content-type"), "tokens": tokens,
            "body": base64.b64encode(content).decode("ascii"),
        })

    @staticmethod
    def _matches_wire(start, row):
        return (row.get("request_id") == start["id"] and row.get("fingerprint") == start["fingerprint"]
                and type(row.get("tokens")) is int and row["tokens"] >= 0 and type(row.get("status")) is int)

    def reusable(self, active, logical, fingerprint):
        key = self.requests.get(logical)
        if key is None:
            return None
        start, end = self.started[key], self.finished.get(key, {})
        if start["fingerprint"] != fingerprint:
            raise ValueError("The resumed Phase 1b request differs from its frozen provider request")
        cached = self.responses.cases.get(logical, {})
        if (not self._matches_wire(start, cached) or end.get("tokens") != cached["tokens"]
                or end.get("status") != cached["status"]):
            raise ReceiptUnavailable("A dispatched Phase 1b request lacks an authoritative replayable receipt")
        active.replays.append(key)
        self.replayed[start["route"]] += 1
        headers = {"content-type": cached["type"]} if cached["type"] else None
        return httpx.Response(cached["status"], content=base64.b64decode(cached["body"], validate=True), headers=headers)

    def unresolved(self, *, target=None):
        return [start for key, start in self.started.items() if self.finished.get(key, {}).get("tokens") is None
                and (target is None or start["target"] == target)]

    def snapshot(self):
        routes = {}
        for route in ROUTES:
            sent = [key for key, start in self.started.items() if start["route"] == route]
            reported = [self.finished[key]["tokens"] for key in sent if self.finished.get(key, {}).get("tokens") is not None]
            held = [key for key in sent if self.finished.get(key, {}).get("tokens") is None]
            routes[route] = {"requests": len(sent), "reported_requests": len(reported), "reported_tokens": sum(reported),
                             "unreported_requests": len(held), "held_reservation_tokens": sum(self.started[key]["reserve"] for key in held),
                             "replayed_requests": self.replayed[route]}
        return {"limit": self.limit, "routes": routes, "requests": len(self.started), "requests_with_settlement": len(self.finished),
                "deepseek_reported_tokens": sum(routes[name]["reported_tokens"] for name in DEEPSEEK),
                "deepseek_committed_tokens": self.charged, "peak_reserved_exposure": self.peak,
                "unresolved_dispatched_requests": self.unresolved(), "capacity_blocks": list(self.blocked), "stop_reason": self.stop_reason}


def _structured_user_input(payload):
    messages = payload.get("messages")
    if (not isinstance(messages, list) or len(messages) != 2 or not all(isinstance(item, dict) for item in messages)
            or [item.get("role") for item in messages] != ["system", "user"]):
        return None
    try:
        value = json.loads(messages[-1].get("content"))
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _bounded_deepseek(payload, *, stream, limit):
    return (payload.get("stream") is stream and type(payload.get("max_tokens")) is int and 0 < payload["max_tokens"] <= limit
            and type(payload.get("temperature")) in (int, float) and payload["temperature"] == 0
            and payload.get("thinking") == {"type": "disabled"})


def _reported_tokens(response, body, route):
    try:
        if route == "chat" and response.is_success:
            data = [line[5:].strip() for line in body.splitlines() if line.startswith(b"data:")]
            if not data or data[-1] != b"[DONE]":
                return None
            observed = [usage_total(json.loads(line)) for line in data[:-1]]
            return next((value for value in reversed(observed) if value is not None), None)
        return usage_total(json.loads(body))
    except (ValueError, TypeError, AttributeError):
        return None


class QETransport(httpx.AsyncBaseTransport):
    def __init__(self, meter, inner=None):
        self.meter, self.inner = meter, inner

    async def aclose(self):
        if self.inner is not None:
            await self.inner.aclose()

    def _route(self, request, payload, active):
        if request.method != "POST" or not isinstance(payload, dict):
            raise ValueError("Unexpected Phase 1b provider request")
        route = next((name for name, (url, model) in self.meter.routes.items()
                      if name in {"embedding", "rerank"} and request.url == url and payload.get("model") == model), None)
        if route == "embedding":
            if (active.phase != "answer" or not active.expanded_queries or payload.get("input") != active.expanded_queries
                    or payload.get("encoding_format") != "float"):
                raise ValueError("Only the generated Phase 1b subqueries may be embedded")
            return route, len(active.expanded_queries)
        if route == "rerank":
            query_body, options = payload.get("input", payload), payload.get("parameters", payload)
            documents = query_body.get("documents") if isinstance(query_body, dict) else None
            if (active.phase != "answer" or not active.expanded_queries or not isinstance(documents, list)
                    or not 2 <= len(documents) <= 48 or not all(isinstance(doc, str) for doc in documents)
                    or query_body.get("query") != active.question or not isinstance(options, dict)
                    or options.get("top_n") != len(documents)):
                raise ValueError("Phase 1b Rerank requires the original question and bounded expansion pool")
            return route, len(documents)

        if active.phase == "judge":
            route = "judge"
        elif payload.get("stream") is True:
            route = "chat"
        else:
            route = "expansion"
        url, model = self.meter.routes[route]
        if request.url != url or payload.get("model") != model:
            raise ValueError("Unexpected Phase 1b DeepSeek endpoint or model")
        if route == "expansion":
            if (not _bounded_deepseek(payload, stream=False, limit=96) or payload["max_tokens"] != 96
                    or payload.get("response_format") != {"type": "json_object"} or payload.get("tools")
                    or _structured_user_input(payload) != {"query": active.question}):
                raise ValueError("Expansion requires the signed question and a 96-token JSON completion")
        elif route == "chat":
            messages = payload.get("messages")
            if (active.stage != "B" or not _bounded_deepseek(payload, stream=True, limit=640)
                    or payload.get("stream_options") != {"include_usage": True} or not isinstance(messages, list)
                    or not any(isinstance(message, dict) and message.get("role") == "user"
                               and isinstance(message.get("content"), str) and active.question in message["content"]
                               for message in messages)):
                raise ValueError("Only receipted Stage B chat for its frozen question is allowed")
        else:
            user = _structured_user_input(payload)
            if (active.stage != "B" or not _bounded_deepseek(payload, stream=False, limit=2048) or payload.get("tools")
                    or user is None or user.get("dataset") != "locomo" or user.get("question") != active.question
                    or not isinstance(user.get("response"), str)
                    or not payload["messages"][0].get("content", "").startswith("You grade a memory benchmark.")):
                raise ValueError("Only the frozen Stage B question may be judged")
        return route, 1

    async def handle_async_request(self, request):
        self.meter.check()
        active = qe_active()
        self.meter.validate_operation(active)
        raw = await request.aread()
        payload = json.loads(raw)
        route, input_items = self._route(request, payload, active)
        active.sequences[route] += 1
        sequence = active.sequences[route]
        if sequence > ROUTE_LIMITS[route]:
            raise ValueError("Phase 1b exceeded the per-question request limit")
        logical = f"qe/{active.target}/{route}/{sequence}"
        fingerprint = sha256(str(request.url).encode() + b"\0" + raw).hexdigest()
        response = self.meter.reusable(active, logical, fingerprint)
        if response is None:
            if self.inner is None or (active.stage == "B" and route in SHARED_RETRIEVAL):
                raise ReceiptUnavailable("This Phase 1b provider operation requires an existing receipt")
            reserve = BenchmarkTransport.reservation(payload) + FRAMING_MARGIN if route in DEEPSEEK else 0
            key = await self.meter.admit(active, route, logical, fingerprint, reserve, input_items=input_items)
            status = None
            try:
                request.headers["accept-encoding"] = "identity"
                response = await self.inner.handle_async_request(request)
                status = response.status_code
                body = await response.aread()
                tokens = _reported_tokens(response, body, route)
                if tokens is not None:
                    self.meter.save_response(key, response, body, tokens)
                self.meter.settle(key, tokens, status)
                self.meter.check()
                if tokens is None:
                    raise ReceiptUnavailable("No provider usage receipt; preserving the reservation without a resend")
            except BaseException:
                self.meter.settle(key, None, status)
                raise
        if route == "expansion" and response.is_success:
            try:
                content = response.json()["choices"][0]["message"]["content"]
                active.expanded_queries = parse_expanded_queries(content, active.question) if isinstance(content, str) else []
            except (KeyError, IndexError, TypeError, ValueError):
                active.expanded_queries = []
        return response
