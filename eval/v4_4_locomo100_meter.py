"""Request admission and resumable provider receipts for LoCoMo 100."""

import asyncio
import base64
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import os
from urllib.parse import urlsplit

import httpx

from eval.benchmark_runtime import BenchmarkStopped, BenchmarkTransport, CaseCheckpoint, MeteredStream, usage_total
from eval.qa_v3_3_1 import REJECTED_BEFORE_GENERATION
from memweave.llm import ProviderMetrics


LIMIT = 1_200_000
FRAMING_MARGIN = 1_024
ROUTES = ("chat", "consolidation", "judge", "embedding", "rerank")
DEEPSEEK = {"chat", "judge"}


class CapacityReached(BenchmarkStopped):
    """A request cannot fit under the hard cap at the current settled usage."""


@dataclass
class Operation:
    strategy: str
    target: str
    phase: str
    question: str | None
    sequence: int = 0
    replays: list[int] = field(default_factory=list)
    metrics: ProviderMetrics = field(default_factory=ProviderMetrics)


_operation: ContextVar[Operation] = ContextVar("locomo100_operation")


@contextmanager
def operation(strategy, target, phase, question=None):
    active = Operation(strategy, target, phase, question)
    token = _operation.set(active)
    try:
        yield active
    finally:
        _operation.reset(token)


class RoutedMetrics(ProviderMetrics):
    """Route simultaneous provider observations to the active case."""

    def __init__(self):
        pass

    @property
    def calls(self):
        return _operation.get().metrics.calls


class Meter:
    def __init__(self, root, signature, settings):
        self.path = root / "provider_ledger.jsonl"
        self.responses = CaseCheckpoint(root / "wire_responses.jsonl", signature)
        self.providers = {
            route: (urlsplit(provider.base_url).hostname, provider.model)
            for route, provider in {
                "chat": settings.chat, "judge": settings.consolidation,
                "embedding": settings.embedding, "rerank": settings.rerank,
            }.items()
        }
        self.started = {}
        self.finished = {}
        self.requests = {}
        self.inflight = set()
        self.blocked = []
        self.stop_reason = None
        self.charged = 0
        self.peak = 0
        self.changed = asyncio.Event()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines(keepends=True):
                if not line.endswith("\n"):
                    raise ValueError("The provider ledger contains an incomplete record")
                self._apply(json.loads(line))
        for key in tuple(self.inflight):
            start = self.started[key]
            cached = self.responses.cases.get(start["logical"])
            if cached and cached["request_id"] == key and cached["fingerprint"] == start["fingerprint"]:
                self.settle(key, cached["tokens"], cached["status"])
                continue
            self.settle(key, None, None)

    def _apply(self, row):
        kind = row["kind"]
        if kind == "blocked":
            self.blocked.append(row)
        elif kind == "start":
            key = row["id"]
            if key != len(self.started) + 1 or self.charged + row["reserve"] > LIMIT:
                raise ValueError("Invalid provider reservation ledger")
            self.started[key] = row
            self.requests.setdefault(row["logical"], []).append(key)
            self.inflight.add(key)
            self.charged += row["reserve"]
        elif kind == "end":
            key = row["id"]
            if key not in self.inflight:
                raise ValueError("Invalid provider settlement ledger")
            self.finished[key] = row
            self.inflight.remove(key)
            if self.started[key]["route"] in DEEPSEEK:
                if row["tokens"] is not None:
                    self.charged += row["tokens"] - self.started[key]["reserve"]
                elif row["no_charge"]:
                    self.charged -= self.started[key]["reserve"]
            if row["status"] == 402:
                self.stop_reason = "Provider returned HTTP 402 Insufficient Balance"
            if self.charged > LIMIT:
                self.stop_reason = "Provider receipts exceed the hard budget"
        else:
            raise ValueError("Unknown provider ledger record")
        self.peak = max(self.peak, self.charged)

    def append(self, row):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._apply(row)

    def check(self):
        if self.stop_reason:
            raise BenchmarkStopped(self.stop_reason)

    def unresolved(self, strategy=None, target=None):
        return [
            {**self.started[key], **end} for key,end in self.finished.items()
            if end["tokens"] is None and not end["no_charge"]
            and self.started[key]["logical"] not in self.responses.cases
            and (strategy is None or self.started[key]["strategy"] == strategy)
            and (target is None or self.started[key]["target"] == target)
        ]

    async def admit(self, active, route, logical, fingerprint, reserve):
        self.check()
        while self.charged + reserve > LIMIT:
            if not any(self.started[key]["reserve"] for key in self.inflight):
                message = {
                    "kind": "blocked", "strategy": active.strategy, "target": active.target, "phase": active.phase,
                    "route": route, "required_reserve": reserve, "remaining": LIMIT - self.charged,
                }
                if message not in self.blocked:
                    self.append(message)
                raise CapacityReached(f"The next request cannot reserve sufficient tokens under {LIMIT:,}")
            await self.changed.wait()
            self.check()
        key = len(self.started) + 1
        self.append({"kind":"start", "id":key, "strategy":active.strategy, "target":active.target,
                     "phase":active.phase, "route":route, "logical":logical, "fingerprint":fingerprint, "reserve":reserve})
        return key

    def settle(self, key, tokens, status, *, no_charge=False):
        if key not in self.inflight:
            return
        self.append({"kind":"end", "id":key, "tokens":tokens, "status":status, "no_charge":no_charge})
        self.changed.set()
        self.changed = asyncio.Event()

    def committed_response(self, start, response, content, tokens):
        self.responses.save({
            "question_id": start["logical"], "request_id":start["id"], "fingerprint":start["fingerprint"],
            "status":response.status_code, "type":response.headers.get("content-type"), "tokens":tokens,
            "body":base64.b64encode(content).decode("ascii"),
        })

    def reusable(self, active, logical, fingerprint):
        cached = self.responses.cases.get(logical)
        if cached:
            if cached["fingerprint"] != fingerprint:
                raise ValueError("The resumed provider request differs from its paid checkpoint")
            key = cached["request_id"]
            if key not in self.finished:
                raise ValueError("Missing settlement for a cached provider response")
            active.replays.append(key)
            headers = {"content-type": cached["type"]} if cached["type"] else {}
            return httpx.Response(cached["status"], content=base64.b64decode(cached["body"], validate=True), headers=headers)
        if any(not self.finished.get(key, {}).get("no_charge") for key in self.requests.get(logical, [])):
            raise ValueError("A previously sent provider exchange has no replayable response")
        return None

    def snapshot(self):
        def empty_routes():
            return {route: {"requests":0, "reported_requests":0, "reported_tokens":0,
                            "unreported_requests":0, "rejected_before_generation":0} for route in ROUTES}
        routes = empty_routes()
        strategies = {}
        statuses = Counter()
        for key, start in self.started.items():
            end = self.finished.get(key, {})
            if end.get("status") and end["status"] >= 400:
                statuses[end["status"]] += 1
            breakdown = strategies.setdefault(start["strategy"], empty_routes())
            for route in (routes[start["route"]], breakdown[start["route"]]):
                route["requests"] += 1
                if end.get("tokens") is not None:
                    route["reported_requests"] += 1
                    route["reported_tokens"] += end["tokens"]
                else:
                    route["unreported_requests"] += 1
                    route["rejected_before_generation"] += bool(end.get("no_charge"))
        return {"limit":LIMIT, "routes":routes, "strategies":strategies, "http_errors":dict(statuses),
                "deepseek_reported_tokens":sum(routes[k]["reported_tokens"] for k in DEEPSEEK),
                "deepseek_committed_tokens":self.charged, "peak_reserved_exposure":self.peak,
                "requests_with_settlement":len(self.finished), "requests":len(self.started),
                "stop_reason":self.stop_reason, "capacity_blocks":self.blocked,
                "unresolved_dispatched_requests":self.unresolved()}


class RecordedStream(MeteredStream):
    def __init__(self, stream, meter, key, response):
        self.content = bytearray()

        def close(tokens):
            if tokens is not None and any(
                line.startswith(b"data:") and line[5:].strip() == b"[DONE]" for line in self.content.splitlines()
            ):
                meter.committed_response(meter.started[key], response, self.content, tokens)
            meter.settle(key, tokens, response.status_code)

        super().__init__(stream, close)

    async def __aiter__(self):
        async for chunk in super().__aiter__():
            self.content.extend(chunk)
            yield chunk


class Transport(httpx.AsyncBaseTransport):
    def __init__(self, meter, inner=None):
        self.meter = meter
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def aclose(self):
        await self.inner.aclose()

    def route(self, request, payload, active):
        suffix = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if suffix == "completions" and request.url.path.rstrip("/").endswith("/chat/completions"):
            route = "judge" if active.phase == "judge" else "chat"
            if ((route == "chat") != (payload.get("stream") is True) or type(payload.get("max_tokens")) is not int
                    or payload["max_tokens"] <= 0 or payload.get("thinking") != {"type":"disabled"}
                    or type(payload.get("temperature")) not in (int, float) or payload["temperature"] != 0):
                raise ValueError("Unbounded or nondeterministic DeepSeek request")
        elif (suffix == "embeddings" and active.phase == "answer"
              and active.strategy in {"memweave_v4", "naive_rag"} and active.question is not None
              and payload.get("input") == [active.question]):
            route = "embedding"
        elif (suffix in {"rerank","reranks","text-rerank"} and active.phase == "answer"
              and active.strategy == "memweave_v4"
              and (payload.get("input", {}) if suffix == "text-rerank" else payload).get("query") == active.question):
            route = "rerank"
        else:
            raise ValueError("The benchmark only permits scoring, answering, and single-question retrieval")
        host, model = self.meter.providers[route]
        if request.method != "POST" or request.url.scheme != "https" or request.url.host != host or payload.get("model") != model:
            raise ValueError("Unexpected benchmark provider route")
        return route

    async def handle_async_request(self, request):
        self.meter.check()
        active = _operation.get()
        raw = await request.aread()
        payload = json.loads(raw)
        route = self.route(request, payload, active)
        active.sequence += 1
        logical = f"{active.strategy}/{active.target}/{active.phase}/{active.sequence}"
        fingerprint = hashlib.sha256(request.url.path.encode("utf-8") + b"\0" + raw).hexdigest()
        if (cached := self.meter.reusable(active, logical, fingerprint)) is not None:
            return cached
        reserve = (BenchmarkTransport.reservation(payload) + FRAMING_MARGIN) if route in DEEPSEEK else 0
        request.headers["accept-encoding"] = "identity"
        for attempt, delay in enumerate((1.5, 3.0, 6.0, 12.0, None)):
            key = await self.meter.admit(active, route, logical, fingerprint, reserve)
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
                    meter = MeteredStream(response.stream, lambda _: None)
                    meter._feed(body + b"\n")
                    tokens = meter.usage
                if response.is_success and (route not in DEEPSEEK or tokens is not None):
                    self.meter.committed_response(self.meter.started[key], response, body, tokens)
                self.meter.settle(key, tokens, status, no_charge=status in REJECTED_BEFORE_GENERATION and tokens is None)
                self.meter.check()
                if response.is_success and route in DEEPSEEK and tokens is None:
                    raise ValueError("The paid response has no usage receipt and will be held without a resend")
                if status != 429 or delay is None:
                    return response
                retry = response.headers.get("Retry-After", "")
                await response.aclose()
                if retry.isdecimal():
                    delay = max(delay, min(45, int(retry)))
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                self.meter.settle(key, None, status, no_charge=status is None)
                if delay is None:
                    raise RuntimeError("The connection was rejected before generation. The checkpoint can be resumed.") from exc
            except BaseException:
                self.meter.settle(key, None, status, no_charge=status in REJECTED_BEFORE_GENERATION)
                raise
            await asyncio.sleep(delay + (attempt % 2) * .25)
