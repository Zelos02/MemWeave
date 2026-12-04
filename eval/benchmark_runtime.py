"""Durable benchmark checkpoints and a request budget scoped to model calls."""

import asyncio
import json
import os
import random
from collections import Counter
from pathlib import Path

import httpx


class BenchmarkStopped(asyncio.CancelledError):
    """A deliberate stop that must escape worker-level retry and rollback logic."""


class CaseCheckpoint:
    def __init__(self, path: Path | None, signature: str):
        self.path, self.signature, self.cases = path, signature, {}
        if path is None or not path.exists():
            return
        with path.open("r+b") as source:
            valid_bytes = 0
            while line := source.readline():
                if not line.endswith(b"\n"):
                    source.truncate(valid_bytes)
                    break
                case = json.loads(line)
                if case.pop("checkpoint_signature", None) != signature:
                    raise ValueError(f"Benchmark options changed for {path.name}; use a separate checkpoint")
                self.cases[case["question_id"]] = case
                valid_bytes += len(line)

    def save(self, case: dict) -> None:
        question_id = case["question_id"]
        if question_id in self.cases:
            return
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            entry = {**case, "checkpoint_signature": self.signature}
            with self.path.open("ab") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
        self.cases[question_id] = case


def usage_total(payload: dict) -> int | None:
    usage = payload.get("usage") or {}
    total = usage.get("total_tokens")
    if type(total) is int and total >= 0:
        return total
    counts = [usage.get(key) for key in ("prompt_tokens", "completion_tokens")]
    if all(type(value) is int and value >= 0 for value in counts):
        return sum(counts)
    return None


class MeteredStream(httpx.AsyncByteStream):
    def __init__(self, inner, settle):
        self.inner, self.settle, self.usage, self.buffer = inner, settle, None, b""

    def _feed(self, chunk):
        lines = (self.buffer + chunk).split(b"\n")
        self.buffer = lines.pop()
        for line in lines:
            if line.startswith(b"data:"):
                payload = line[5:].strip()
                if payload.startswith(b"{"):
                    try:
                        observed = usage_total(json.loads(payload))
                    except (ValueError, AttributeError):
                        continue
                    if observed is not None:
                        self.usage = observed

    async def __aiter__(self):
        async for chunk in self.inner:
            self._feed(chunk)
            yield chunk
        self._feed(b"\n")

    async def aclose(self):
        try:
            await self.inner.aclose()
        finally:
            self.settle(self.usage)


class BenchmarkTransport(httpx.AsyncHTTPTransport):
    def __init__(self, max_tokens: int | None = None):
        super().__init__()
        self.limit = max_tokens
        self.reported = self.unreported = self.reserved = 0
        self.stop_reason = None
        self.attempt_errors = Counter()

    def check(self):
        if self.stop_reason:
            raise BenchmarkStopped(self.stop_reason)

    def can_reserve(self, payload: dict) -> bool:
        return self.limit is None or (
            self.reported + self.unreported + self.reserved + self.reservation(payload) <= self.limit
        )

    @staticmethod
    def reservation(payload: dict) -> int:
        # UTF-8 bytes bound text-token counts conservatively, with room for
        # chat framing and for the entire requested generation.
        messages = payload.get("messages", [])
        encoded = json.dumps([messages, payload.get("tools", [])], ensure_ascii=False).encode("utf-8")
        return len(encoded) + 32 * len(messages) + int(payload.get("max_tokens", 2048)) + 256

    async def handle_async_request(self, request):
        self.check()
        model_request = request.url.path.rstrip("/").endswith("/chat/completions")
        if model_request:
            request.headers["accept-encoding"] = "identity"
        payload = json.loads(await request.aread()) if model_request else {}
        reserve = self.reservation(payload) if model_request else 0
        if self.limit is not None and self.reported + self.unreported + self.reserved + reserve > self.limit:
            self.stop_reason = f"Provider token budget cannot reserve the next request ({self.limit} token limit)"
            self.check()
        self.reserved += reserve
        settled = False

        def settle(observed=None, *, charged=True):
            nonlocal settled
            if settled:
                return
            settled = True
            self.reserved -= reserve
            if reserve and charged:
                if observed is None:
                    self.unreported += reserve
                else:
                    self.reported += observed

        try:
            for delay in (2, 4, 8, 16, None):
                self.check()
                response = await super().handle_async_request(request)
                code = response.status_code
                if code >= 400:
                    self.attempt_errors[code] += 1
                if code == 402:
                    self.stop_reason = "Provider returned HTTP 402 Insufficient Balance"
                    await response.aclose()
                    settle(charged=False)
                    self.check()
                if code not in {429, 502, 503} or delay is None:
                    break
                retry_after = response.headers.get("retry-after", "")
                await response.aclose()
                backoff = max(delay, min(int(retry_after), 60)) if retry_after.isdecimal() else delay
                await asyncio.sleep(backoff + random.uniform(0, 0.5))
            if not reserve or not response.is_success:
                settle(charged=False)
                return response
            if payload.get("stream") and not response.is_closed:
                response.stream = MeteredStream(response.stream, settle)
            else:
                await response.aread()
                try:
                    observed = usage_total(response.json())
                except (ValueError, AttributeError):
                    observed = None
                settle(observed)
            return response
        except BaseException:
            settle()
            raise

    def snapshot(self):
        return {"limit": self.limit, "reported_model_tokens": self.reported,
                "unreported_token_reserve": self.unreported, "stopped_reason": self.stop_reason,
                "http_error_attempts": dict(self.attempt_errors)}
