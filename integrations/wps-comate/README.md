# MemWeave × WPS Comate 接入与评委 3 分钟复现指南

> 对标赛事：中国石油大学（华东）2026 年“金山杯”校园 AI 创新大赛 · 赛道一 赛题 2 **「上下文关联关系分析」**（信息化建设处）

本目录提供 **WPS Comate 技能包**（`SKILL.md`）、**MCP 服务配置**（HTTP 与纯本地 `stdio` 双模式）和合成测试数据。可先在 Studio 离线运行两套演示，再按需配置 WPS Comate 接入或真实模型。

---

## 一、评委 3 分钟零门槛复现（离线零密钥模式）

### 1. 启动 MemWeave Studio（内置离线模型，无需配置任何 API Key）

需要 **Python 3.11+**。在项目根目录打开一个专用终端。一键场景演示要求 `MEMWEAVE_MODE=fake`。在启动时显式指定模式即可覆盖 `.env` 中的同名设置，无需创建或修改 `.env`。

Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
$env:MEMWEAVE_MODE = 'fake'
.\.venv\Scripts\python.exe -m memweave --port 8000
```

Linux / macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
MEMWEAVE_MODE=fake .venv/bin/python -m memweave --port 8000
```

浏览器打开 **`http://127.0.0.1:8000`** 即可进入 **MemWeave Studio 中文上下文透视台**。

### 2. 运行两套场景演示

1. 在顶部工具栏选择 **校园办事咨询**，点击 **一键场景演示** 并发送预填问题。预算上限从 2000 元变为 1500 元，预填问题会触发超预算和线上申请与线下盖章要求的冲突。
2. 切换到 **校园项目协作**，再次加载演示并发送预填问题。预算上限从 3000 元变为 2000 元，预填问题还涉及线下会议与出差冲突，以及公网 API 与离线部署约束的冲突。
3. 在右侧 **上下文透视** 查看生效版本、冲突和澄清建议，点击带 `turn_id` 的溯源按钮查看原话。可在 **压缩与实测仪表盘** 查看上下文用量，或打开 **现场对比** 查看两种策略的响应。

---

## 二、接入 WPS Comate 平台

### 方式 A：连接本地运行中的 MemWeave 服务（推荐，支持与 Studio 实时联动）

1. 先运行 `memweave` 启动本地服务（默认监听 `http://127.0.0.1:8000`）。
2. 在 WPS Comate 中导入本目录的：
   - 技能说明：[SKILL.md](./SKILL.md)
   - MCP 配置：[mcp.json](./mcp.json)（连接 `http://127.0.0.1:8000/mcp`）
3. 在 WPS Comate 对话框中直接输入 [sample_campus_data.json](./sample_campus_data.json) 中的任意测试场景，即可触发：
   - `memweave_recall_context`（有界窗口 L0–L3 召回）
   - `memweave_analyze_context_relations`（版本演化链 + 双层冲突与缺口检测）
   - `memweave_get_source_turn`（逐字 `turn_id` 溯源）
   - `memweave_update_task_state`（乐观锁版本同步更新）

### 方式 B：纯本地 Stdio 免常驻服务模式

若不想单独启动 Web 服务，直接在 WPS Comate 中导入 [mcp.stdio.json](./mcp.stdio.json)。WPS Comate 将自动拉起 `memweave-mcp` 子进程，并预置 `MEMWEAVE_PROFILE=campus_service` 与默认隔离作用域。

### 启用真实大模型与 L2 语义冲突审核（可选）

在项目根目录创建 `.env`（参考 `.env.example`）并配置 `CHAT_*`、`CONSOLIDATION_*`、`EMBEDDING_*` 路由即可切换 `MEMWEAVE_MODE=openai`；如需对无显式槽位的隐性语义冲突开启 Tier-2 语义审核，可设置：

```env
MEMWEAVE_ENABLE_SEMANTIC_CONFLICT_CHECK=true
```

---

## 三、开源合规与数据安全声明

1. **合规底线**：本技能包内置的 [sample_campus_data.json](./sample_campus_data.json) 与 Studio 演示剧本均为 **100% 人工合成脱敏数据**，不抓取、不存储任何真实师生敏感信息或未公开校内业务数据。
2. **权限隔离**：所有记忆、版本链与原话检索强制绑定 `(tenant_id, user_id, project_id, task_id)` 四元组边界，跨任务/跨租户严格不可见。
3. **开源依赖披露**：核心运行时基于 FastAPI、Pydantic、SQLite / PostgreSQL + pgvector、Qdrant（均为 MIT / Apache-2.0 / PostgreSQL 许可），代码自主原创开发，无第三方黑盒记忆框架套壳。
