"""Build an isolated Studio demonstration through normal chat and memory entry points."""

from typing import Literal
from uuid import uuid4

from memweave.agent.chat import ChatAgent
from memweave.profiles import GENERAL, Profile
from memweave.schemas import Scope
from memweave.worker.consolidation import ConsolidationWorker

DemoScenario = Literal["general", "campus_service", "project_collab"]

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

CAMPUS_SERVICE_TURNS = [
    "办理事项是差旅报销，申请人身份是研究生，所在校区是古镇口校区。",
    "经费来源是导师科研经费，经费预算上限是 2000 元。",
    "本次是去济南参加学术论坛的往返高铁票与住宿费报销，均为模拟合成数据。",
    "刚刚和学院财务秘书核对，单次差旅报销经费预算上限改为 1500 元。",
    "办理方式是纯线上办理，我希望全程不用跑线下窗口。",
    "学院补充通知：材料要求是必须线下盖章并交纸质原件发票签字。",
    "截止时间是 2026年12月20日 17:00 前完成系统提交。",
    "目前已整理好电子车票和住宿水单，准备核对最终报销金额。",
]

PROJECT_COLLAB_TURNS = [
    "项目名称是智启石大上下文助手，项目目标是完成校园长周期对话上下文关联分析原型。",
    "项目预算上限是 3000 元，核心约束是纯离线本地部署、严禁上传未脱敏师生数据。",
    "当前里程碑是完成冲突检测与主动追问模块，核心交付物是可运行原型与 WPS Comate 技能包。",
    "组内复盘后，项目预算上限改为 2000 元，优先保障本地算力与测试开销。",
    "会议方式定为周三下午在古镇口校区会议室线下讨论答辩脚本。",
    "成员行程是核心研发成员周三全天在北京出差参加技术交流。",
    "截止时间是 2027年3月21日，当前正在排查排期与预算约束。",
]


async def run_demo(
    scope: Scope,
    chat: ChatAgent,
    worker: ConsolidationWorker,
    *,
    scenario: DemoScenario = "general",
    profile: Profile | None = None,
) -> dict:
    identifier = uuid4().hex[:8]
    active_profile = profile or GENERAL
    if scenario == "campus_service":
        turns_script = CAMPUS_SERVICE_TURNS
        demo_scope = scope.model_copy(update={
            "task_id": f"campus-demo-{identifier}",
            "session_id": f"campus-s1-{identifier}",
        })
        last = None
        for idx, text in enumerate(turns_script, 1):
            async for event, data in chat.events(demo_scope, text, profile=active_profile):
                if event == "error":
                    raise RuntimeError("Chat failed during campus_service demo replay")
                if event == "done":
                    last = data
            if idx % 3 == 0:
                await worker.drain(scope=demo_scope, profile=active_profile)
        await worker.drain(scope=demo_scope, profile=active_profile)
        summary = await worker.compactor.compact(demo_scope)
        if last is None:
            raise RuntimeError("Campus demo has no completed chat")
        return {
            "scope": demo_scope,
            "scenario": scenario,
            "profile_id": active_profile.id,
            "turns": len(turns_script),
            "summary": summary,
            "telemetry": last["telemetry"],
            "suggested_question": "拟报销金额是 2200 元，请问现在可以按原流程纯线上提交吗？如有冲突请指出原话和 turn_id。",
        }

    if scenario == "project_collab":
        turns_script = PROJECT_COLLAB_TURNS
        demo_scope = scope.model_copy(update={
            "task_id": f"collab-demo-{identifier}",
            "session_id": f"collab-s1-{identifier}",
        })
        last = None
        for idx, text in enumerate(turns_script, 1):
            async for event, data in chat.events(demo_scope, text, profile=active_profile):
                if event == "error":
                    raise RuntimeError("Chat failed during project_collab demo replay")
                if event == "done":
                    last = data
            if idx % 3 == 0:
                await worker.drain(scope=demo_scope, profile=active_profile)
        await worker.drain(scope=demo_scope, profile=active_profile)
        summary = await worker.compactor.compact(demo_scope)
        if last is None:
            raise RuntimeError("Project collab demo has no completed chat")
        return {
            "scope": demo_scope,
            "scenario": scenario,
            "profile_id": active_profile.id,
            "turns": len(turns_script),
            "summary": summary,
            "telemetry": last["telemetry"],
            "suggested_question": "预计开销是 2600 元，我们周三下午按原计划线下讨论并接公网API可以吗？请检查所有冲突并引用原话。",
        }

    scope = scope.model_copy(update={"task_id": f"demo-{identifier}", "session_id": f"demo-source-{identifier}"})
    seed = None
    last = None
    for step in range(1, 55):
        if step in REPLAY and seed:
            text = f"读取原话 turn_id={seed}"
        else:
            text = SCRIPT.get(step, f"第 {step} 轮核对。讨论了地图排版与候车安排，等下一轮继续。")
        async for event, data in chat.events(scope, text, profile=active_profile):
            if step == 8 and event == "user_turn":
                seed = data.turn_id
            if event == "error":
                raise RuntimeError("Chat failed during demo replay")
            if event == "done":
                last = data
        if step % 6 == 0:
            await worker.drain(scope=scope, profile=active_profile)
    await worker.drain(scope=scope, profile=active_profile)
    summary = await worker.compactor.compact(scope)
    if last is None or summary is None:
        raise RuntimeError("Demo has no completed chat or summary")
    return {
        "scope": scope,
        "scenario": "general",
        "profile_id": active_profile.id,
        "turns": 54,
        "summary": summary,
        "telemetry": last["telemetry"],
        "suggested_question": "目前预算是多少，最初预算是多少？项目代号是什么？请引用原话和 turn_id。",
    }
