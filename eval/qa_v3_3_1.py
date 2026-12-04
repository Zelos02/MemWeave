"""Run the four v3.3.1 acceptance suites under one measured DeepSeek budget."""

import argparse
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from eval import qa_cross_domain, qa_live
from eval.benchmark_runtime import BenchmarkTransport, MeteredStream, usage_total
from memweave.config import Settings


TOKEN_LIMIT = 180_000
DEEPSEEK_HOST = "api.deepseek.com"
REJECTED_BEFORE_GENERATION = {400, 401, 402, 403, 404, 405, 413, 415, 422, 429}


class DeepSeekBudget:
    def __init__(self, limit=TOKEN_LIMIT):
        self.limit = limit
        self.reported = 0
        self.unreported = 0
        self.reserved = 0
        self.attempts = 0
        self.attempt_errors = Counter()
        self.stop_reason = None

    def transport(self):
        # Each FastAPI lifespan (and CLI event loop) gets its own connection pool.
        return BudgetedTransport(self, httpx.AsyncHTTPTransport())

    def check(self):
        if self.stop_reason:
            raise RuntimeError(self.stop_reason)

    def admit(self, cost):
        if self.reported + self.unreported + self.reserved + cost > self.limit:
            self.stop_reason = "DeepSeek budget cannot reserve the next request"
            self.check()
        self.reserved += cost
        self.attempts += 1

    def snapshot(self):
        return {
            "limit": self.limit, "reported_tokens": self.reported,
            "unreported_reserve": self.unreported, "in_flight_reserve": self.reserved,
            "attempts": self.attempts, "http_errors": dict(self.attempt_errors), "stop_reason": self.stop_reason,
        }


class BudgetedTransport(httpx.AsyncBaseTransport):
    def __init__(self, budget, inner):
        self.budget, self.inner = budget, inner

    async def aclose(self):
        await self.inner.aclose()

    async def handle_async_request(self, request):
        budget = self.budget
        budget.check()
        if request.url.host != DEEPSEEK_HOST:
            return await self.inner.handle_async_request(request)
        if not request.url.path.rstrip("/").endswith("/chat/completions"):
            raise RuntimeError("Unsupported DeepSeek route in the acceptance budget")

        request.headers["accept-encoding"] = "identity"
        payload = json.loads(await request.aread())
        reserve = BenchmarkTransport.reservation(payload)
        budget.admit(reserve)
        settled = False

        def settle(observed=None, *, charged=True):
            nonlocal settled
            if settled:
                return
            settled = True
            budget.reserved -= reserve
            if charged and observed is None:
                budget.unreported += reserve
            if observed is not None:
                budget.reported += observed
            if budget.reported + budget.unreported > budget.limit:
                budget.stop_reason = "DeepSeek reported more usage than the available budget"

        try:
            response = await self.inner.handle_async_request(request)
            if response.is_error:
                budget.attempt_errors[response.status_code] += 1
            if payload.get("stream") and response.is_success and not response.is_closed:
                response.stream = MeteredStream(response.stream, settle)
                return response
            await response.aread()
            try:
                observed = usage_total(response.json())
            except (ValueError, AttributeError):
                observed = None
            settle(observed, charged=response.status_code not in REJECTED_BEFORE_GENERATION)
            if response.status_code == 402:
                budget.stop_reason = "DeepSeek rejected the request for insufficient balance"
            return response
        except BaseException:
            settle()
            raise


def main(argv=None, *, release_id="v3_3_1", token_limit=TOKEN_LIMIT):
    parser = argparse.ArgumentParser(description=f"Run four {release_id} acceptance suites under one DeepSeek budget.")
    parser.add_argument("--env", type=Path, default=Path(".env"))
    parser.add_argument("--output-dir", type=Path, default=Path("eval"))
    args = parser.parse_args(argv)
    settings = Settings.from_env(args.env)
    if settings.mode != "openai" or settings.local_followup or settings.allow_explicit_writes:
        parser.error("The acceptance run requires live mode, default retrieval and read-only foreground tools")
    for name in ("chat", "consolidation"):
        provider = getattr(settings, name)
        provider.require(name.upper())
        if urlsplit(provider.base_url).hostname != DEEPSEEK_HOST:
            parser.error(f"Cannot verify the DeepSeek budget for the configured {name} route")
    settings.embedding.require("EMBEDDING")

    suites = [(qa_cross_domain, args.output_dir / f"qa_cross_domain_results_{release_id}_run{i}.json")
              for i in range(1, 4)]
    suites.append((qa_live, args.output_dir / f"qa_live_results_{release_id}.json"))
    if existing := [path.name for _, path in suites if path.exists()]:
        parser.error(f"Refusing to overwrite acceptance reports: {', '.join(existing)}")

    budget = DeepSeekBudget(token_limit)
    failed = False
    for suite, path in suites:
        start = budget.snapshot()
        if budget.stop_reason:
            report = {"provider_mode": "openai", "run_at": datetime.now(UTC).isoformat(), "complete": False,
                      "passed": 0, "failed": 0, "cases": [], "provider_routes": None,
                      "startup_error": budget.stop_reason, "run_status": "not_run_budget"}
            code = 1
        else:
            print(f"\n=== {path.name} ===", flush=True)
            code = suite.main(["--env", str(args.env), "--output", str(path)], provider_transport=budget.transport)
            report = json.loads(path.read_text(encoding="utf-8"))
        end = budget.snapshot()
        report["deepseek_budget"] = {"start": start, "end": end,
                                     "reported_tokens": end["reported_tokens"] - start["reported_tokens"],
                                     "unreported_reserve": end["unreported_reserve"] - start["unreported_reserve"]}
        qa_live.write_report(path, report)
        failed = failed or bool(code) or not report["complete"]
    print(json.dumps({"deepseek_budget": budget.snapshot()}, ensure_ascii=False), flush=True)
    return int(failed or bool(budget.stop_reason))


if __name__ == "__main__":
    raise SystemExit(main())
