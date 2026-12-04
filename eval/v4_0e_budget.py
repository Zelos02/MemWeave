"""Apply the v4.0e budget to new provider attempts only."""

from eval.qa_v3_3_1 import REJECTED_BEFORE_GENERATION
from eval.v4_0d_budget import Budget as PreviousBudget

TOKEN_LIMIT = 360_000


class Budget(PreviousBudget):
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
            return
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

    def admit(self, stage, route, reserve):
        self.check()
        if self.charged + reserve > TOKEN_LIMIT:
            self._append({"stop": "DeepSeek budget cannot reserve the next request"})
            self.check()
        key = len(self.started) + 1
        self._append({"id": key, "stage": stage, "route": route, "reserve": reserve})
        return key

    def snapshot(self, stage=None):
        return {**super().snapshot(stage), "limit": TOKEN_LIMIT}
