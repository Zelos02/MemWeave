"""Run the live provider lifecycle in a temporary, isolated store."""

import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.extractor import cited_numbers
from memweave.llm import ProviderMetrics

PREFIX = "/api/v1"
SCOPE = {"user_id": "smoke-user", "project_id": "travel", "task_id": "chengdu", "session_id": "setup"}
ORIGINAL = "成都行程的初始预算是五千元。"
CORRECTION = "成都行程的总预算已从五千元更正为两千元，以两千元为准。"
QUESTION = "成都行程目前预算和最初预算各是多少？请逐字引用两次预算的整句用户原话，并列出各自的 turn_id。"


class SmokeFailure(RuntimeError):
    """A condition the operator can diagnose without exposing provider credentials."""


def verify(condition, error):
    if not condition:
        raise SmokeFailure(error)


async def timed_request(http, stages, name, method, path, **kwargs):
    started = perf_counter()
    response = await http.request(method, PREFIX + path, **kwargs)
    stages[name] = {"elapsed_ms": round((perf_counter() - started) * 1000, 3)}
    verify(response.is_success, f"{name} HTTP {response.status_code}")
    return response


async def chat(http, stages, name, message, scope=SCOPE):
    response = await timed_request(http, stages, name, "POST", "/chat/stream", json={**scope, "message": message})
    for event in response.text.split("\n\n"):
        if event.startswith("event: done\ndata: "):
            payload = json.loads(event.partition("\ndata: ")[2])
            ttft = payload["telemetry"]["timings_ms"].get("ttft")
            stages[name]["ttft_ms"] = round(ttft, 3) if ttft is not None else None
            return payload
    raise SmokeFailure(f"{name} did not receive a completed chat turn")


async def run_live(settings: Settings, metrics: ProviderMetrics, stages: dict):
    with TemporaryDirectory(prefix="memweave-live-smoke-") as directory:
        base = Path(directory)
        isolated = replace(
            settings, sqlite_path=base / "memory.db", qdrant_path=base / "qdrant",
            postgres_dsn="", qdrant_url="", qdrant_api_key="", vector_backend="qdrant",
            auto_consolidate=False, batch_max_turns=max(2, settings.batch_max_turns),
        )
        app = create_app(isolated, provider_metrics=metrics, allow_explicit_writes=False)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://memweave-smoke",
        ) as http:
            async def drain(name):
                response = await timed_request(http, stages, name, "POST", "/admin/consolidate")
                data = response.json()
                verify(data["failed"] == 0 and data["pending"] == 0 and data["running"] == 0, f"{name} did not drain")

            async def history(name, scope):
                response = await timed_request(http, stages, name, "POST", "/memories/search", json={
                    **scope, "query_mode": "history",
                })
                memories = response.json()["memories"]
                stages[name]["budget_versions"] = [
                    {key: item[key] for key in ("memory_type", "slot_key", "value", "status", "created_by", "source_turn_id")}
                    for item in memories if item["memory_type"] in {"task_state", "fact"}
                ]
                return memories

            def verify_budget(memories, turn, amount, status):
                verify(any(
                    item["memory_type"] == "task_state" and item["slot_key"] == "budget"
                    and item["source_turn_id"] == turn["turn_id"]
                    and item["status"] == status and item["created_by"] == "sleep_worker"
                    and amount in cited_numbers(str(item["value"])) for item in memories
                ), f"Expected {status} background budget {amount} from its own source is missing")

            old = (await chat(http, stages, "write", ORIGINAL))["user_turn"]
            await chat(http, stages, "write_batch_peer", "另外，行程安排的回复请简洁。")
            await drain("write_consolidation")
            verify_budget(await history("initial_state", SCOPE), old, 5000, "active")
            new = (await chat(http, stages, "correct", CORRECTION))["user_turn"]
            await chat(http, stages, "correct_batch_peer", "收到，我们接着安排其他细节。")
            await drain("correction_consolidation")
            fresh = {**SCOPE, "session_id": "blank-followup"}
            memories = await history("state_history", fresh)
            for turn, amount, status in ((old, 5000, "superseded"), (new, 2000, "active")):
                verify_budget(memories, turn, amount, status)
            response = await timed_request(http, stages, "blank_session", "GET", "/turns", params=fresh)
            verify(response.json()["turns"] == [], "Follow-up session is not empty")
            done = await chat(http, stages, "cross_session_answer", QUESTION, fresh)
            answer = done["assistant_turn"]["content"]
            verify({2000, 5000}.issubset(cited_numbers(answer)), "Answer is missing a budget amount")
            for index, turn in enumerate((old, new), start=1):
                verify(turn["turn_id"] in answer and turn["content"].rstrip("。") in answer, "Answer is missing a verbatim quote or its turn_id")
                raw = await timed_request(http, stages, f"source_{index}", "GET", f"/turns/{turn['turn_id']}", params=fresh)
                verify(raw.json()["content"] == turn["content"], "Raw source lookup did not match")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, default=Path(".env"), help="Provider configuration file")
    args = parser.parse_args()
    settings = Settings.from_env(args.env)
    if settings.mode == "fake":
        print("当前为 fake 模式，已跳过真实 API 冒烟。要实测，请在本机 .env 配置三个路由，并设置 MEMWEAVE_MODE=openai。")
        return 0
    metrics, stages = ProviderMetrics(), {}
    started = perf_counter()
    error = None
    try:
        for name, route in (("CHAT", settings.chat), ("CONSOLIDATION", settings.consolidation), ("EMBEDDING", settings.embedding)):
            route.require(name)
        asyncio.run(run_live(settings, metrics, stages))
    except (SmokeFailure, ValueError) as exc:
        error = str(exc)
    except Exception as exc:
        error = type(exc).__name__
    routes = metrics.snapshot()
    if error is None and any(routes[name]["successful_requests"] == 0 for name in ("chat", "consolidation", "embedding")):
        error = "One or more provider routes did not return a successful response"
    print(json.dumps({
        "status": "failed" if error else "passed", "error": error,
        "elapsed_ms": round((perf_counter() - started) * 1000, 3),
        "stages": stages, "routes": routes,
    }, ensure_ascii=False, indent=2))
    return int(error is not None)


if __name__ == "__main__":
    raise SystemExit(main())
