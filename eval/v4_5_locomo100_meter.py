"""Resumable provider receipts under the v4.5 stage and cumulative caps."""

import json

from eval.v4_4_locomo100_meter import CapacityReached, DEEPSEEK, Meter, ROUTES, Transport


CANARY_LIMIT = 80_000
TOTAL_LIMIT = 300_000


class StagedMeter(Meter):
    def __init__(self, root, signature, settings, *, limit, previous_committed=0):
        self.limit = limit
        self.previous_committed = previous_committed
        self.loading = True
        super().__init__(root, signature, settings)
        self.loading = False
        self._check_stage_cap()

    def _apply(self, row):
        super()._apply(row)
        if not self.loading:
            self._check_stage_cap()

    def _check_stage_cap(self):
        if self.previous_committed + self.charged > self.limit:
            self.stop_reason = "Cumulative DeepSeek committed usage exceeds the stage budget"

    async def admit(self, active, route, logical, fingerprint, reserve):
        self.check()
        while self.previous_committed + self.charged + reserve > self.limit:
            if not any(self.started[key]["reserve"] for key in self.inflight):
                entry = {
                    "kind": "blocked", "strategy": active.strategy, "target": active.target,
                    "phase": active.phase, "route": route, "required_reserve": reserve,
                    "remaining": self.limit - self.previous_committed - self.charged,
                }
                if entry not in self.blocked:
                    self.append(entry)
                raise CapacityReached(f"The next request cannot fit under the cumulative {self.limit:,}-token cap")
            await self.changed.wait()
            self.check()
        return await super().admit(active, route, logical, fingerprint, reserve)

    def snapshot(self):
        return {
            **super().snapshot(), "limit": self.limit,
            "prior_attempts_committed_tokens": self.previous_committed,
            "cumulative_committed_tokens": self.previous_committed + self.charged,
            "cumulative_reserved_exposure": self.previous_committed + self.peak,
        }


class SingleStrategyTransport(Transport):
    def route(self, request, payload, active):
        if active.strategy != "memweave_v4" or active.phase not in {"answer", "judge"}:
            raise ValueError("The v4.5 runner permits only MemWeave answering, retrieval, and judging")
        return super().route(request, payload, active)


def prior_ledger(path):
    """Account for settled and unconfirmed requests without reopening prior attempts."""
    starts, receipts = {}, {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
            if not line.endswith("\n"):
                raise ValueError(f"The provider ledger {path.parent.name} has an incomplete record")
            row = json.loads(line)
            if row["kind"] == "start":
                if row["id"] != len(starts) + 1 or row["route"] not in ROUTES:
                    raise ValueError(f"Invalid start record in {path.parent.name}")
                starts[row["id"]] = row
            elif row["kind"] == "end":
                if row["id"] not in starts or row["id"] in receipts:
                    raise ValueError(f"Invalid receipt in {path.parent.name}")
                receipts[row["id"]] = row
            elif row["kind"] != "blocked":
                raise ValueError(f"Unknown ledger record in {path.parent.name}")
    routes = {route: {"requests": 0, "reported_requests": 0, "reported_tokens": 0} for route in ROUTES}
    committed = 0
    for key, start in starts.items():
        receipt = receipts.get(key, {})
        tokens = receipt.get("tokens")
        route = routes[start["route"]]
        route["requests"] += 1
        if tokens is not None:
            route["reported_requests"] += 1
            route["reported_tokens"] += tokens
        if start["route"] in DEEPSEEK:
            committed += 0 if receipt.get("no_charge") else (start["reserve"] if tokens is None else tokens)
    return {"attempt": path.parent.name, "routes": routes, "deepseek_committed_tokens": committed}
