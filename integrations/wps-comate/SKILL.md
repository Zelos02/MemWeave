---
name: memweave-campus-context
description: 面向中国石油大学（华东）“金山杯”赛题 2「上下文关联关系分析」的 MemWeave 长周期记忆与冲突澄清技能包。用于校园办事咨询（财务报销、学籍教务、资助医保）与科研/竞赛项目协作，提供多轮指代追踪、条件变更双时态同步、双层冲突检测与主动追问、以及逐字 turn_id 证据溯源。
---

# MemWeave 上下文关联关系分析（WPS Comate 技能）

使用已连接的 `memweave` MCP 服务，在有限上下文窗口内对长周期校园办事与项目协作对话执行**确定性、可溯源、零旧值污染**的记忆召回与冲突澄清。

## 核心工作流（4 步闭环）

1. **有界窗口一键召回（Recall）**
   - 在回答任何跨轮/跨会话问题前，先调用 `memweave_recall_context`（推荐 `token_budget: 1800`），获取严格受控的 L0–L3 上下文包（生效任务状态、活性记忆、实体档案、跨会话主题 MemScenes 与逐字 `turn_id` 引文），自动过滤已被覆盖的旧值（0% 旧值泄漏）。
2. **上下文关联与冲突审计（Analyze Relations & Conflicts）**
   - 调用 `memweave_analyze_context_relations`（校园办事传 `profile_id: "campus_service"`，科研/竞赛协作传 `profile_id: "project_collab"`，复杂隐性冲突可加 `enable_semantic_check: true`）。
   - 检查返回的 `version_chains`（历史条件演化链）与 `clarification.items`（L1 白盒规则 + L2 语义审核结果）：
     - 若检测到**槽位互斥 / 超预算 / 行程冲突 / 离线合规冲突 / 版本指代歧义**，**先明确指出冲突双方并引用对应 `turn_id` 原话**，再向用户发起简明澄清追问，**未获确认前不草率下定论**。
     - 若检测到**缺失关键前置条件**（如尚未说明申请人身份、所在校区或截止日期），先一次性追问 1–2 个关键缺口，再给出精准流程指引。
3. **逐字原话核验（Verbatim Provenance）**
   - 当用户追问“之前原话怎么说的 / 最初条件是什么 / 改过几次”时，调用 `memweave_get_task_history` 与 `memweave_get_source_turn`，逐字引用原始语句并标注 `turn_id`，禁止凭空改写或补造。
4. **权威状态同步更新（Authoritative Write）**
   - 当用户明确变更预算、日期、办理方式、技术方案或约束时：
     - 先调用 `memweave_get_task_state` 读取当前 `version`；
     - 再调用 `memweave_update_task_state`（带乐观锁 `expected_version`）或 `memweave_ingest_agent_event` 落盘，确保旧版本自动标记为 `superseded` 并纳入审计链。

## 数据安全与合规红线

- 严格在 `tenant_id / user_id / project_id / task_id` 四元组隔离边界内检索，绝不跨任务泄露信息。
- 仅处理脱敏或合成演示数据；遇到未脱敏师生个人隐私、涉密材料或未授权校内生产数据时，立即提醒用户脱敏或切换本地离线模式，不得上传公网。
