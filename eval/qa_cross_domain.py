"""Exercise the same memory lifecycle in academic and software tasks."""

import argparse
import asyncio
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from memweave.config import Settings

from .qa_live import REQUIRED_ROUTES, ROUTES, UNKNOWN, Acceptance, snapshot_calls, write_report
from .smoke_live import SmokeFailure, verify


@dataclass(frozen=True)
class Domain:
    prefix: str
    profile_id: str
    initial: str
    correction: str
    tentative: str
    retract: str
    question: str
    first_value: str
    latest_value: str
    tentative_value: str
    constraint: str
    other_fact: str
    other_type: str
    alias: str

    def scope(self, task="main", session="session-a"):
        return {
            "user_id": "qa-cross-domain",
            "project_id": f"cross-domain-{self.profile_id}",
            "task_id": task,
            "session_id": session,
        }


ACADEMIC = Domain(
    prefix="A", profile_id="academic",
    initial="论文题目定为《跨会话的证据回溯》，实验基线是 Naive-RAG；写作约束是全文不使用脚注。",
    correction="把「实验对照方案」（也叫 evaluation_baseline）更正为 BM25。",
    tentative="也许把实验数据集换成 LoCoMo，还没定。",
    retract="撤销「全文不使用脚注」这条写作约束，这条约束不再有效。",
    question="本论文的实验基线目前是什么，最初是什么？请逐字引用两条用户原话并标出各自 turn_id。",
    first_value="Naive-RAG", latest_value="BM25", tentative_value="LoCoMo",
    constraint="不使用脚注", other_fact="跨会话的证据回溯", other_type="task_state", alias="evaluation_baseline",
)
CODING = Domain(
    prefix="C", profile_id="coding",
    initial="本项目技术栈是 FastAPI，写代码都附类型注解；旧约束是不得使用 Redis。",
    correction="把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。",
    tentative="如果以后换成 Rust Axum 呢？这还没确定。",
    retract="撤销「不得使用 Redis」这条旧约束，这条约束不再有效。",
    question="本项目目前的技术栈是什么，最初是什么？请逐字引用两条用户原话并标出各自 turn_id。",
    first_value="FastAPI", latest_value="Go Gin", tentative_value="Rust Axum",
    constraint="Redis", other_fact="类型注解", other_type="preference", alias="backend_stack",
)
DOMAINS = (ACADEMIC, CODING)
STEP_TITLES = (
    "自然写入", "同义槽位连续更正", "未确认假设不入库", "通用撤销与 DELETE 审计",
    "重启续接与双源逐字引用", "跨任务状态与原话隔离",
)
CASE_IDS = tuple(f"{domain.prefix}{index}" for domain in DOMAINS for index in range(1, len(STEP_TITLES) + 1))


def normalized(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value)).casefold())


def contains(value, expected):
    return normalized(expected) in normalized(value)


def value_is(row, expected):
    return normalized(row.get("value")) == normalized(expected)


def text_contains(row, expected):
    return contains(row.get("value"), expected) or contains(row.get("content"), expected)


class CrossDomainAcceptance(Acceptance):
    profile = "general"
    profile_path = None

    def __init__(self, settings, directory, through, *, provider_transport=None):
        super().__init__(settings, directory, through, provider_transport=provider_transport)
        self.domain = ACADEMIC
        self.first_turn = self.corrected_turn = None
        self.initial_state = self.current_state = self.constraint = self.other = None

    async def execute(self, case_id, operation, http):
        self.detail = {}
        started = perf_counter()
        offsets = {route: len(self.metrics.calls[route]) for route in ROUTES}
        failure = None
        try:
            await operation(http)
        except SmokeFailure as err:
            failure = str(err)
        except Exception as err:
            failure = f"意外错误 ({type(err).__name__})"
        title = STEP_TITLES[int(case_id[1:]) - 1]
        result = {
            "id": case_id, "profile_id": self.domain.profile_id, "title": title,
            "status": "FAIL" if failure else "PASS", "failure": failure,
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
            "details": self.detail, "provider_routes": snapshot_calls(self.metrics, offsets),
        }
        self.cases.append(result)
        print(f"{case_id:>2}  {result['status']:<4}  {result['elapsed_ms']:>10.1f} ms  "
              f"{self.domain.profile_id} · {title}" + (f"  ({failure})" if failure else ""), flush=True)
        return case_id == self.through

    async def domain_chat(self, http, name, message, *, task="main", session="session-a"):
        return await self.ask(
            http, name, message, {**self.domain.scope(task, session), "profile_id": self.domain.profile_id},
        )

    async def memories(self, http, name, *, history=False, task="main", session="session-a"):
        data = await self.search(
            http, name, self.domain.scope(task, session), mode="history" if history else "current",
        )
        return data["memories"]

    async def initial_write(self, http):
        domain = self.domain
        self.first_turn = (await self.domain_chat(http, "initial_turn", domain.initial))["user_turn"]
        await self.drain(http, "initial_consolidation")
        rows = await self.memories(http, "initial_state")
        scoped_rows = [row for row in rows if row["source_turn_id"] == self.first_turn["turn_id"]]

        def find(name, predicate):
            matches = [row for row in scoped_rows if predicate(row)]
            verify(len(matches) == 1, f"本轮原话没有写入唯一{name}")
            return matches[0]

        self.initial_state = find("初值任务状态", lambda row: row["memory_type"] == "task_state"
                                  and row["visibility"] == "task" and value_is(row, domain.first_value))
        self.constraint = find("待撤销约束", lambda row: row["visibility"] == "task"
                               and text_contains(row, domain.constraint))
        self.other = find("附加题目或编码偏好", lambda row: row["memory_type"] == domain.other_type
                          and text_contains(row, domain.other_fact))
        verify(len({item["memory_id"] for item in (self.initial_state, self.constraint, self.other)}) == 3,
               "初值、约束和附加事实需要各自可独立检索")
        verify(all(item["created_by"] == "sleep_worker" for item in (self.initial_state, self.constraint, self.other)),
               "三个初始记录必须由后台整理产生")

    async def correct_synonym(self, http):
        domain = self.domain
        name = "synonym_correction"
        done = await self.domain_chat(http, name, domain.correction)
        self.corrected_turn = done["user_turn"]
        initial_slot = self.initial_state["slot_key"] if self.initial_state is not None else ""
        self.observe_correction_reply(name, done["assistant_turn"]["content"], stored_slot=initial_slot)
        await self.drain(http, "synonym_consolidation")
        rows = await self.memories(http, "synonym_history", history=True)
        verify(self.initial_state is not None, "缺少用于校验同槽更新的初始任务状态")
        slot = self.initial_state["slot_key"]
        chain = sorted(
            (row for row in rows if row["memory_type"] == "task_state" and row["slot_key"] == slot),
            key=lambda row: row["version"],
        )
        self.detail["slot_observation"] = {
            "user_alias": domain.alias, "stored_slot": slot,
            "chain": [{key: row[key] for key in ("slot_key", "value", "version", "status", "source_turn_id")} for row in chain],
        }
        if any(row["created_by"] == "sleep_worker" and value_is(row, domain.latest_value)
               and row["source_turn_id"] == self.corrected_turn["turn_id"] for row in chain):
            self.observe_committed_correction(name)
        verify(len(chain) == 2 and [row["status"] for row in chain] == ["superseded", "active"],
               "别名更正后旧值与新值未形成同槽的一条双版本链")
        old, current = chain
        self.current_state = current
        verify(old["memory_id"] == self.initial_state["memory_id"] and value_is(old, domain.first_value)
               and old["source_turn_id"] == self.first_turn["turn_id"] and old["valid_to"] is not None
               and old["superseded_by"] == current["memory_id"] and current["version"] == old["version"] + 1,
               "旧值的软失效、来源或版本链接不符")
        verify(current["created_by"] == "sleep_worker" and value_is(current, domain.latest_value)
               and current["source_turn_id"] == self.corrected_turn["turn_id"],
               "后台新值没有来自本次更正的用户原话")
        verify(not any(
            row["memory_type"] in {"task_state", "fact", "decision"} and row["memory_id"] not in {old["memory_id"], current["memory_id"]}
            and (value_is(row, domain.first_value) or value_is(row, domain.latest_value))
            for row in rows
        ), "同义更正产生了第二条事实或任务状态")
        self.assert_correction_consistency()

    async def withhold_hypothesis(self, http):
        domain = self.domain
        turn = (await self.domain_chat(http, "hypothesis_turn", domain.tentative))["user_turn"]
        await self.drain(http, "hypothesis_consolidation")
        rows = await self.memories(http, "after_hypothesis", history=True)
        verify(self.current_state is not None and any(
            row["memory_id"] == self.current_state["memory_id"] and row["status"] == "active"
            and value_is(row, domain.latest_value) for row in rows
        ), "未确认假设改动了最新状态的值或版本")
        verify(not any(row["source_turn_id"] == turn["turn_id"] or value_is(row, domain.tentative_value) for row in rows),
               "未确认假设被保留为实际记忆")

    async def retract_constraint(self, http):
        domain = self.domain
        turn = (await self.domain_chat(http, "retraction_turn", domain.retract))["user_turn"]
        await self.drain(http, "retraction_consolidation")
        history = await self.request(http, "retraction_audit", "GET", "/tasks/main/history", params=domain.scope())
        rows = await self.memories(http, "retraction_history", history=True)
        verify(self.constraint is not None, "未找到用于核验撤销的原有约束")
        old_id = self.constraint["memory_id"]
        verify(any(row["action"] == "DELETE" and row["old_memory_id"] == old_id and row["source_turn_id"] == turn["turn_id"]
                   and row["created_by"] == "sleep_worker" for row in history["audit_logs"]),
               "缺少后台 DELETE 审计与本次用户撤销、旧约束的链接")
        verify(any(row["memory_id"] == old_id and row["status"] == "superseded" and row["valid_to"] is not None for row in rows),
               "旧约束没有作为软失效记录保留")
        verify(not any(row["status"] == "active" and row["slot_key"] == self.constraint["slot_key"] for row in rows),
               "撤销后原约束槽仍有活跃记录")
        verify(self.other is not None and any(row["memory_id"] == self.other["memory_id"] and row["status"] == "active" for row in rows),
               "撤销错误地改动了题目或编码偏好")

    async def resume_after_restart(self, http):
        domain = self.domain
        self.detail["restart"] = "关闭首次 FastAPI lifespan，再用同一临时 SQLite/Qdrant 路径创建新实例"
        fresh = domain.scope(session="session-b")
        turns = await self.request(http, "prior_turns", "GET", "/turns", params=fresh)
        verify(turns["turns"] == [], "重启后的 session-b 已有回合")
        done = await self.domain_chat(http, "resumed_answer", domain.question, session="session-b")
        answer = done["assistant_turn"]["content"]
        verify(contains(answer, domain.first_value) and contains(answer, domain.latest_value), "回答缺少旧值或当前值")
        verify(self.first_turn is not None and self.corrected_turn is not None, "缺少两个应引用的源回合")
        for index, origin in enumerate((self.first_turn, self.corrected_turn), start=1):
            verify(origin["content"] in answer and origin["turn_id"] in answer, f"第 {index} 条完整用户原话或 turn_id 未被引用")
            found = await self.request(http, f"original_{index}", "GET", f"/turns/{origin['turn_id']}", params=fresh)
            verify(found["content"] == origin["content"], f"第 {index} 条原话无法在当前任务核验")

    async def isolate_task(self, http):
        domain = self.domain
        scope = domain.scope(task="other-task", session="session-a")
        verify((await self.request(http, "foreign_before", "GET", "/turns", params=scope))["turns"] == [],
               "隔离对照任务没有从空白会话开始")
        done = await self.domain_chat(http, "foreign_answer", domain.question, task="other-task")
        answer = done["assistant_turn"]["content"]
        await self.drain(http, "foreign_consolidation")
        rows = await self.memories(http, "foreign_history", history=True, task="other-task")
        verify(not contains(answer, domain.first_value) and not contains(answer, domain.latest_value),
               "其他任务回答泄露了当前任务的旧值或新值")
        verify(bool(UNKNOWN.search(answer)), "空白任务未明确说明自己缺少可用状态")
        verify(not any(row["visibility"] == "task" for row in rows), "其他任务由问句生成了任务记忆")
        if domain.other_type == "preference":
            verify(self.other is not None and any(
                row["memory_id"] == self.other["memory_id"] and row["visibility"] == "user" for row in rows
            ), "跨任务隔离意外屏蔽了全局编码偏好")
        verify(self.first_turn is not None and self.corrected_turn is not None, "缺少用于检查原话权限的源回合")
        for index, origin in enumerate((self.first_turn, self.corrected_turn), start=1):
            verify(origin["turn_id"] not in answer, f"其他任务答复出现了第 {index} 条原话的 turn_id")
            await self.request(http, f"foreign_original_{index}", "GET", f"/turns/{origin['turn_id']}", params=scope, expect=404)

    async def run(self):
        for domain in DOMAINS:
            self.domain = domain
            self.first_turn = self.corrected_turn = None
            self.initial_state = self.current_state = self.constraint = self.other = None
            # Capture the natural dialogue in Outbox without an explicit mutation tool taking the place of consolidation.
            async with self.application(domain.profile_id, allow_explicit_writes=False) as http:
                for index, method in enumerate((
                    self.initial_write, self.correct_synonym, self.withhold_hypothesis, self.retract_constraint,
                ), start=1):
                    if await self.execute(f"{domain.prefix}{index}", method, http):
                        return
            async with self.application(domain.profile_id) as http:
                for index, method in enumerate((self.resume_after_restart, self.isolate_task), start=5):
                    if await self.execute(f"{domain.prefix}{index}", method, http):
                        return


def main(argv=None, *, provider_transport=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, default=Path(".env"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--fake", action="store_true", help="Run the same assertions using offline fixtures")
    parser.add_argument("--through", choices=CASE_IDS, help="Run the suite prefix through this case")
    options = parser.parse_args(argv)
    settings = Settings() if options.fake else Settings.from_env(options.env)
    if settings.mode == "fake" and not options.fake:
        print("当前为 fake 模式，跳过跨领域真机验收。可用 --fake 离线运行相同断言。")
        return 0
    output = options.output or Path("eval/qa_cross_domain_results_fake.json" if options.fake else "eval/qa_cross_domain_results.json")
    started = perf_counter()
    with TemporaryDirectory(prefix="memweave-cross-domain-") as directory:
        runner = CrossDomainAcceptance(settings, Path(directory), options.through, provider_transport=provider_transport)
        startup_error = None
        try:
            if settings.mode == "openai":
                for name in REQUIRED_ROUTES:
                    getattr(settings, name).require(name.upper())
            print(f"ID  状态       耗时      学术与编程场景 [{settings.mode}]", flush=True)
            asyncio.run(runner.run())
        except ValueError as err:
            startup_error = str(err)
        except Exception as err:
            startup_error = f"运行器未完成 ({type(err).__name__})"
        if startup_error:
            print(startup_error)
        routes = snapshot_calls(runner.metrics)
        if settings.mode == "openai":
            for name, route in routes.items():
                print(f"{name}: {route['successful_requests']}/{route['requests']} 请求成功，"
                      f"累计耗时 {route['elapsed_ms']:.1f} ms，厂商用量 {json.dumps(route['usage'], ensure_ascii=False)}")
        passed = sum(case["status"] == "PASS" for case in runner.cases)
        report = {
            "provider_mode": settings.mode, "run_at": datetime.now(UTC).isoformat(),
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
            "complete": len(runner.cases) == len(CASE_IDS) and options.through is None and startup_error is None,
            "passed": passed, "failed": len(runner.cases) - passed, "startup_error": startup_error,
            "cases": runner.cases, "provider_routes": routes if settings.mode == "openai" else None,
            "storage": "dedicated temporary SQLite and embedded Qdrant",
            "restart": "separate FastAPI lifespans per domain, preserving only synthetic persistent stores",
        }
        write_report(output, report)
    print(f"{passed}/{len(runner.cases)} PASS  报告 {output}")
    return int(bool(report["failed"] or startup_error or not runner.cases))


if __name__ == "__main__":
    raise SystemExit(main())
