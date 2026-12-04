"""Measure occurrence-only evidence recovery on both offline repositories."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from eval.phase4_diagnose import LexicalMemoryService
from memweave.core.router import route_query
from memweave.schemas import Scope
from memweave.storage.sqlite_store import SQLiteRepository

# The date-only prompts and their supporting passages use different surface forms.
CASES = (
    ("en-month", "What happened in April 2022?", "2022/04/15", "Bicycle workshop opened.", "2023/05/08"),
    ("en-year-offset", "What happened in 2019?", "2023/05/08", "Four years ago a lighthouse reopened.", "2023/05/10"),
    ("en-this-year", "What happened this year?", "2023/01/08", "New trail markers installed.", "2023/11/15"),
    ("en-weekday", "What happened last Saturday?", "2023/05/06", "Ferry service resumed.", "2023/05/08"),
    ("en-range", "What happened between April 2022 and May 2022?", "2022/05/19", "Astronomy club formed.", "2023/05/08"),
    ("en-season", "What happened for the summer?", "2023/07/11", "Museum reopened.", "2023/11/15"),
    ("zh-month", "2024年3月发生了什么？", "2024/03/10", "陶瓷展览开幕。", "2024/09/11"),
    ("zh-season", "去年夏天发生了什么？", "2023/07/18", "露营地建成。", "2024/09/11"),
    ("zh-week-offset", "两周前发生了什么？", "2024/03/20", "Two weeks ago the observatory reopened.", "2024/03/20"),
    ("zh-yesterday", "昨天发生了什么？", "2024/01/03", "Ice rink opened on 2024-03-19.", "2024/03/20"),
    ("zh-range", "2021年3月到2021年5月发生了什么？", "2021/04/02", "图书馆开始营业。", "2024/09/11"),
    ("zh-last-month", "上个月发生了什么？", "2024/08/12", "木工教室启用。", "2024/09/11"),
)


async def measure(repo) -> dict:
    cases = []
    services = {arm: LexicalMemoryService(repo, None, None, enable_temporal_index=(arm == "arm4"))
                for arm in ("base", "arm4")}
    for case_id, query, recorded, evidence, anchor in CASES:
        scope = Scope(user_id="temporal-synthetic", project_id="v41", task_id=case_id, session_id="evidence")
        gold = repo.append_user_turn(scope, f"[Recorded session date: {recorded}; original speaker: A]\n{evidence}", 10)
        repo.append_user_turn(scope, f"[Recorded session date: {anchor}; original speaker: B]\nUnrelated memo.", 5)
        await services["arm4"].backfill_temporal_index(scope)
        route = route_query(query)
        result = {"case_id": case_id, "query": query, "source_recorded_date": recorded,
                  "source_text": evidence, "latest_recorded_date": anchor, "arms": {}}
        for arm, service in services.items():
            trace = []
            await service.search_joint(scope, query, mode=route.mode, as_of=route.as_of, before_seq=None,
                                       exclude_turn_ids=set(), limit=8, has_memories=False, has_history=True,
                                       temporal_query=route.temporal_query, trace=trace)
            pool = [event for event in trace if event.stage == "pre_rerank"]
            gold_event = next((event for event in pool if event.turn_id == gold.turn_id), None)
            summary = next((event for event in trace if event.stage == "temporal_summary"), None)
            result["arms"][arm] = {
                "hit": gold_event is not None, "rank": gold_event.rank if gold_event else None,
                "pool_size": len(pool), "start_ms": summary.temporal_query_start_ms if summary else None,
                "end_ms": summary.temporal_query_end_ms if summary else None,
                "anchor_ms": summary.temporal_anchor_ms if summary else None,
            }
        cases.append(result)
    hits = {arm: sum(row["arms"][arm]["hit"] for row in cases) for arm in services}
    return {"cases": cases, "count": len(cases), "hits": hits, "strict_gain": hits["arm4"] > hits["base"]}


async def run(dsn: str) -> dict:
    import psycopg
    from psycopg import sql

    from memweave.storage.pg_store import PostgresRepository

    schema = f"memweave_temporal_synthetic_{uuid4().hex}"
    with TemporaryDirectory(prefix="memweave-v41-synthetic-") as directory:
        sqlite = SQLiteRepository(Path(directory) / "synthetic.db")
        postgres = PostgresRepository(dsn, schema=schema)
        try:
            sqlite.initialize()
            postgres.initialize()
            sqlite_result = await measure(sqlite)
            postgres_result = await measure(postgres)
        finally:
            sqlite.close()
            postgres.close()
            with psycopg.connect(dsn) as connection:
                connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    return {"provider_requests": 0, "sqlite": sqlite_result, "postgresql": postgres_result,
            "identical_cases": sqlite_result == postgres_result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    dsn = os.environ.get("MEMWEAVE_TEST_PG_DSN")
    if not dsn:
        parser.error("MEMWEAVE_TEST_PG_DSN is required")
    result = asyncio.run(run(dsn))
    if options.output:
        with options.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    print({key: result[key]["hits"] for key in ("sqlite", "postgresql")}, result["identical_cases"])


if __name__ == "__main__":
    main()
