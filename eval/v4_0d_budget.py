"""Durable request accounting for the v4.0d paid evaluation."""

import json
import os
from collections import Counter
from urllib.parse import urlsplit

import httpx

from eval.benchmark_runtime import BenchmarkStopped, BenchmarkTransport, MeteredStream, usage_total
from eval.qa_v3_3_1 import DEEPSEEK_HOST, REJECTED_BEFORE_GENERATION

TOKEN_LIMIT = 320_000


class Budget:
    def __init__(self, path, settings):
        self.path = path
        self.hosts = {name: urlsplit(getattr(settings, name).base_url).hostname
                      for name in ("chat", "consolidation", "embedding", "rerank")}
        self.started = {}
        self.finished = {}
        self.stop_reason = None
        self.charged = 0
        if path.is_file():
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if not line.endswith("\n"):
                        raise ValueError("The provider ledger contains an incomplete record")
                    self._apply(json.loads(line))

    def _apply(self, row):
        if "stop" in row:
            self.stop_reason = row["stop"]
            return
        key = row["id"]
        if "route" in row:
            if key != len(self.started) + 1:
                raise ValueError("The provider ledger has an invalid reservation sequence")
            self.started[key] = row
            self.charged += row["reserve"]
        else:
            if key not in self.started or key in self.finished:
                raise ValueError("The provider ledger has an invalid settlement")
            self.finished[key] = row
            reserve = self.started[key]["reserve"]
            if reserve and row["tokens"] is not None:
                self.charged += row["tokens"] - reserve
            elif reserve and row["status"] in REJECTED_BEFORE_GENERATION:
                self.charged -= reserve
            if row["status"] == 402:
                self.stop_reason = "Provider returned HTTP 402 Insufficient Balance"
            if self.charged > TOKEN_LIMIT:
                self.stop_reason = "DeepSeek reported usage beyond the reserved budget"

    def _append(self, row):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._apply(row)

    def check(self):
        if self.stop_reason:
            raise BenchmarkStopped(self.stop_reason)

    def admit(self, stage, route, reserve):
        self.check()
        if self.charged + reserve > TOKEN_LIMIT:
            self._append({"stop": "DeepSeek budget cannot reserve the next request"})
            self.check()
        key = len(self.started) + 1
        self._append({"id": key, "stage": stage, "route": route, "reserve": reserve})
        return key

    def settle(self, key, tokens, status):
        if key not in self.finished:
            self._append({"id": key, "tokens": tokens, "status": status})

    def snapshot(self, stage=None):
        routes = {name: Counter(requests=0, reported_requests=0, reported_tokens=0,
                                unreported_requests=0, unreported_deepseek_reserve=0)
                  for name in ("chat", "consolidation", "judge", "embedding", "rerank")}
        statuses = Counter()
        for key, start in self.started.items():
            if stage is not None and start["stage"] != stage:
                continue
            route = routes[start["route"]]
            route["requests"] += 1
            end = self.finished.get(key) or {"tokens": None, "status": None}
            if end["tokens"] is not None:
                route["reported_requests"] += 1
                route["reported_tokens"] += end["tokens"]
            elif end["status"] not in REJECTED_BEFORE_GENERATION:
                route["unreported_requests"] += 1
                route["unreported_deepseek_reserve"] += start["reserve"]
            if end["status"] and end["status"] >= 400:
                statuses[end["status"]] += 1
        return {"limit": TOKEN_LIMIT, "deepseek_committed_tokens": self.charged,
                "stop_reason": self.stop_reason, "routes": routes, "http_errors": dict(statuses)}

    def transport(self, stage, *, judge=False, inner=None):
        return BudgetedTransport(self, stage, judge, inner or httpx.AsyncHTTPTransport())


class BudgetedTransport(httpx.AsyncBaseTransport):
    def __init__(self, budget, stage, judge, inner):
        self.budget, self.stage, self.judge, self.inner = budget, stage, judge, inner

    async def aclose(self):
        await self.inner.aclose()

    async def handle_async_request(self, request):
        self.budget.check()
        suffix = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        reserve = 0
        payload = {}
        if request.url.host == DEEPSEEK_HOST and suffix == "completions":
            payload = json.loads(await request.aread())
            route = "judge" if self.judge else "chat" if payload.get("stream") else "consolidation"
            reserve = BenchmarkTransport.reservation(payload)
        elif self.judge:
            raise ValueError("Unexpected Judge provider route")
        elif suffix == "embeddings":
            route = "embedding"
        elif suffix in {"rerank", "reranks", "text-rerank"}:
            route = "rerank"
        else:
            raise ValueError("Unexpected provider route")
        if request.url.scheme != "https" or request.url.host != self.budget.hosts[
            "consolidation" if route == "judge" else route
        ]:
            raise ValueError("Unexpected provider origin")
        request.headers["accept-encoding"] = "identity"
        key = self.budget.admit(self.stage, route, reserve)
        status = None

        def settle(tokens=None):
            self.budget.settle(key, tokens, status)

        try:
            response = await self.inner.handle_async_request(request)
            status = response.status_code
            if payload.get("stream") and response.is_success and not response.is_closed:
                response.stream = MeteredStream(response.stream, settle)
            else:
                await response.aread()
                try:
                    tokens = usage_total(response.json())
                except (ValueError, AttributeError):
                    tokens = None
                settle(tokens)
            return response
        except BaseException:
            settle()
            raise
