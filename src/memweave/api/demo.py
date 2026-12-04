"""Build an isolated Studio demonstration through normal chat and memory entry points."""

from uuid import uuid4

from memweave.agent.chat import ChatAgent
from memweave.schemas import Scope
from memweave.worker.consolidation import ConsolidationWorker

SCRIPT = {
    1: "去成都旅行，初始预算 5000 元。目标是在周六完成路线体验。",
    3: "项目代号是 BLUE-ORBIT-17。",
    8: "外部工具的路线检索原文。\n" + "记录：列车时刻待核验，重复缓存保留用于审计。\n" * 80,
    12: "计划方案是先到老城区。",
    19: "预算改成 3500。",
    28: "计划方案改为改走东郊路线。",
    42: "预算改成 2000。",
    49: "已完成住宿核对。待办是确认最后一段交通。",
}
REPLAY = {11, 33, 51}


async def run_demo(scope: Scope, chat: ChatAgent, worker: ConsolidationWorker) -> dict:
    identifier = uuid4().hex[:8]
    scope = scope.model_copy(update={"task_id": f"demo-{identifier}", "session_id": f"demo-source-{identifier}"})
    seed = None
    last = None
    for step in range(1, 55):
        if step in REPLAY and seed:
            text = f"读取原话 turn_id={seed}"
        else:
            text = SCRIPT.get(step, f"第 {step} 轮核对。讨论了地图排版与候车安排，等下一轮继续。")
        async for event, data in chat.events(scope, text):
            if step == 8 and event == "user_turn":
                seed = data.turn_id
            if event == "error":
                raise RuntimeError("Chat failed during demo replay")
            if event == "done":
                last = data
        if step % 6 == 0:
            await worker.drain(scope=scope)
    await worker.drain(scope=scope)
    summary = await worker.compactor.compact(scope)
    if last is None or summary is None:
        raise RuntimeError("Demo has no completed chat or summary")
    return {
        "scope": scope,
        "turns": 54,
        "summary": summary,
        "telemetry": last["telemetry"],
        "suggested_question": "目前预算是多少，最初预算是多少？项目代号是什么？请引用原话和 turn_id。",
    }
