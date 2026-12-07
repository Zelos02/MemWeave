<div align="center">

# MemWeave

**分层双时态上下文管理与可溯源记忆智能体 · Cross-Session Task Memory & Source Auditing**

[![Version](https://img.shields.io/badge/version-4.9.1-1D4ED8.svg)](pyproject.toml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-658%20passed-16A34A.svg)](tests/)
[![LoCoMo-100](https://img.shields.io/badge/LoCoMo--100-88%25%20E2E%20%7C%2089%25%20Zero--Rebuild-7C3AED.svg)](eval/v4_9_rebuild3_locomo100_report.md)
[![Holdout conv-41](https://img.shields.io/badge/Holdout%20conv--41-90.0%25%20(%2B16pp%20vs%20Full--Context)-059669.svg)](eval/v4_9_rebuild3_locomo100_report.md)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

*零 Neo4j · SQLite / PostgreSQL 16 双后端严格对等 · 0% 淘汰值污染 · 逐字 `turn_id` 可审计 · 均题 ≤ 1,800 Token*

</div>

---

## 为什么选择 MemWeave？

长周期对话智能体面临三大顽疾：**上下文膨胀导致延迟与成本飙升**、**Naive-RAG 把已过时旧值塞回提示词引发幻觉污染**、以及**跨会话多跳事实被切碎而无法聚合推理**。

MemWeave 不重训大模型底座，而是以 **SQLite / PostgreSQL 16 单一权威主存** 为底座，通过 **L0–L3 弹性预算内存、双时态版本链、零 Neo4j 四路并行检索 + 离线实体站立档案（Grounded Entity Dossiers）+ 会话情景摘要（MemScenes）**，在同模型 `deepseek-flash`（非思考）LoCoMo-100 基准上实现：

- **端到端从零确定性复现 `88/100（88.0%）`**，其中全程未触碰的留出语料 **`conv-41` 达 `45/50（90.0%）`**（较同模型 `Full-Context` 高 **+16.0pp**，McNemar `p = 0.021` 统计显著），未测 86 题 **`90.7%`**，Cat 1 多跳 **`90.5%`**，Cat 2 时态与 Cat 5 拒答双 **`100%`**；
- **零重建检索对比 `89/100（89.0%）`**，未测 86 题 **`91.9%`**，均题 Chat **`1,765 Token`**（较 `Full-Context` 省 **47.3%**），首字延迟 TTFT P95 **`2.45 s`**（较 `Full-Context` 的 `10.73 s` 快 **4.4 倍**）；
- **0.0% 淘汰值污染**与**逐字 `turn_id` 原话级白盒审计**。

---

## 核心架构

![MemWeave v4.9.1 总体架构](docs/assets/architecture.png)

### 五大工程护城河

| 维度 | 核心机制 | 实测表现 |
| :--- | :--- | :--- |
| **1. 零 Neo4j 双后端对等** | 业务层零图数据库耦合，原生支持 **SQLite（WAL + FTS5 + 嵌入式 Qdrant）** 与 **PostgreSQL 16（GIN `tsvector` + `pgvector` / 远程 Qdrant）** 无缝切换 | **658 项**自动化回归全绿，存储契约严格对等 |
| **2. 零在线 LLM 四路检索 + 同批精排** | **Arm 1** 稠密向量（`memories` + `turns` + `scenes` 复用单次 Query Embedding）· **Arm 2** BM25 词法 · **Arm 3** 双实体交集与说话人均衡 PPR · **Arm 4** 双时态区间 `temporal_spans`；主池 `36 + 6 + 6 + 4 scenes` **单次 Rerank 同批打分** | 0 额外在线 LLM / Embedding / Rerank 往返，装配 P95 **701.5 ms**（零重建） |
| **3. 离线确定性巩固 + 原子防误淘汰** | `temperature=0.0` 确定性 `extract_batch` / `decide_batch`；兼容 `fact` 合并上限 `≤220` 字符（超长自动转独立原子槽位 `ADD`），`task_state` / `preference` / 显式替换信号与标量冲突严格 `UPDATE`；`history` 模式自动去重 `MERGE` 累积祖先 | 误拉黑有效原话 `conv-26` **-84%**（19→3）、`conv-41` **-91%**（32→3） |
| **4. 站立实体档案 + 会话情景（默认全开）** | **Grounded Entity Dossiers**（`≤220 tok`/实体）与 **Grounded Session Scenes / MemScenes**（`≤160 tok`/会话，已接入 Qdrant & `pgvector` 双后端稠密索引）；在线采用互补门控（未命中 Dossier 或 `top1 < 0.78` 时最多注入 1 份 Scene） | 每条要点强校验 `memory_ids` / `turn_refs`，变更自动标脏 `dirty=1` |
| **5. 0% 淘汰值污染 & L0–L3 弹性预算** | `current` 模式对记忆、原话、图谱、时态、档案、场景**全通道执行 `inactive_superseded_guard`**；L0 状态块、L1 近期原文窗（Prefix Cache 友好）、L2 增量摘要、L3 归档证据 + 正向 `+2` 独立预算 | 淘汰值污染 **0.0%**，全量均题 Chat **1,765–1,787 Token**（≤1,800 红线） |

---

## 公开基准实测全景

![MemWeave v4.9.1 公开基准实测对比](docs/assets/benchmarks.png)

### 一、LoCoMo-100 全量与留出语料演进（同模型 `deepseek-flash` 非思考 · 冻结 Judge 3.2）

> 冻结 100 题由 `conv-26`（先导 50 题）与 `conv-41`（留出 50 题）组成，其中 86 题为历史未测集。完整报告见 [v4.9.1 端到端从零重建报告](eval/v4_9_rebuild3_locomo100_report.md) · [v4.9 零重建报告](eval/v4_9_zerorebuild_locomo100_report.md) · [v4.7.3 报告](eval/v4_7_3_locomo100_report.md) · [v4.6 报告](eval/v4_6_locomo100_report.md)。

| 策略 / 版本 | 全量 100 题 | 未测 86 题 | `conv-41` 留出 (50) | Cat 1 多跳 | Cat 2 时态 | Cat 5 拒答 | 注入命中 (75) | 均题 Chat Token | TTFT P95 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **MemWeave v4.9.1（端到端从零复现）** | **88/100 (88.0%)** | **78/86 (90.7%)** | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **70.9%** | **1,787.1** | **3.15 s** |
| **MemWeave v4.9（零重建对照）** | **89/100 (89.0%) ★** | **79/86 (91.9%) ★** | 42/50 (84.0%) | 18/21 (85.7%) | 19/20 (95.0%) | **21/21 (100%)** | 65.6% | **1,765.0** | **2.45 s ★** |
| MemWeave v4.7.3（Entity Dossiers） | 87/100 (87.0%) | 77/86 (89.5%) | 41/50 (82.0%) | 17/21 (81.0%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,706.0 | 2.58 s |
| MemWeave v4.6.0（MERGE 双轨） | 83/100 (83.0%) | 74/86 (86.0%) | 39/50 (78.0%) | 14/21 (66.7%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,607.5 | 2.83 s |
| MemWeave v4.5.1（回指桥接） | 82/100 (82.0%) | 74/86 (86.0%) | 41/50 (82.0%) | 13/21 (61.9%) | 19/20 (95.0%) | **21/21 (100%)** | 72.3% | 1,869.8 | 3.65 s |
| Full-Context（同模型全原文） | 81/100 (81.0%) | 72/86 (83.7%) | 37/50 (74.0%) | 15/21 (71.4%) | 18/20 (90.0%) | 20/21 (95.2%) | 98.7% | 3,347.9 | 10.73 s |
| Naive-RAG（纯向量 Top-K） | 70/100 (70.0%) | 64/86 (74.4%) | 33/50 (66.0%) | 5/21 (23.8%) | **20/20 (100%)** | 19/21 (90.5%) | 57.1% | 471.6 | 2.78 s |
| Recent-Truncate（滑窗截断） | 35/99 (35.4%) | 30/85 (35.3%) | 15/50 (30.0%) | 2/21 (9.5%) | 3/20 (15.0%) | 19/20 (95.0%) | 9.7% | 2,711.6 | 1.80 s |

> **端到端可复现性说明**：v4.9.1 从零重建不复用任何历史记忆（仅复用不可变原话向量，SHA-256 100% 校验一致），自动将 `conv-26` / `conv-41` 的误拉黑原话分别压降 **84%**（19→3）与 **91%**（32→3），直接解锁旧库误淘汰题并在留出语料 `conv-41` 上取得 **+16.0pp vs Full-Context（`p = 0.021`）** 的显著领先。

### 二、多套件专项验收汇总

| 评测套件 | MemWeave 实测 | 关键对照基线 | 核心亮点 |
| :--- | :---: | :---: | :--- |
| **LongMemEval-S 冒烟（6 题 · >131K 原文）** | **5 / 6（83.3%）** | Full-Context 超 131K 跳过 · Naive-RAG 3/6 | 均题 **4,464 Token**，对 >131K 历史压缩 **96.6%** |
| **自研真机（跨领域 12 + 旅行 12）** | **24 / 24（100%）** | 前台 Chat Token 降 **53.8%–61.3%** | A2/C2/S2 前台承诺与版本链全通过，首轮装配 **21.16 ms** |
| **56 轮四基线合成长对话（Phase 3）** | **100% 准确 · 0% 污染** | Naive-RAG 60% 准确 / **50% 污染** | 前台省 **81.1%**，计入后台折算总成本净省 **41.1%** |
| **合成双时态区间集（中英 12 题）** | **12 / 12（双后端）** | Base (Arm 1+2) 0 / 12 | SQLite & PG16 逐题端点/顺序一致，时间穿越 **0** |
| **辅助检索微秒/毫秒冷启动延迟** | **P95 15.05 ms** | PG 16.16 + `pgvector` 0.8.7 | Arm 4 **8.04 ms** · Arm 3 **13.15 ms** · 双后端契约全绿 |

---

## 快速启动

需要 **Python 3.11+**。以下命令以 Windows PowerShell 为例（Linux/macOS 请将 `.\.venv\Scripts\python.exe` 替换为 `.venv/bin/python`）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m memweave --port 8000
```

启动后即可访问：
- **MemWeave Studio 白盒控制台**：`http://127.0.0.1:8000/`
- **OpenAPI 交互文档**：`http://127.0.0.1:8000/docs`
- **Streamable HTTP MCP 端点**：`POST http://127.0.0.1:8000/mcp`

默认使用 `MEMWEAVE_MODE=fake`（内置 `FakeLLM` / `FakeEmbedding` / `FakeConsolidator` / `FakeCompactor`，已完整支持离线档案与情景合成），无需任何 API 密钥即可体验完整端到端闭环。本地 SQLite 与嵌入式 Qdrant 默认写入 `data/`。

---

## Python Client SDK（3 行接入）

`memweave` 内置零新增依赖的同步 `MemWeaveClient` 与异步 `AsyncMemWeaveClient`（复用 `httpx`），支持 SSE 聊天聚合、四路检索、乐观锁任务状态更新（`409` 保留完整冲突审计）、原话溯源与直连 `/mcp`：

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "去成都预算 5000，偏好简洁回答。")
    print(reply.text)
    client.consolidate()
    hits = client.search_memories(scope, "目前预算多少？")
    print(hits["memories"])
```

---

## MCP v2 与 Agent 生态接入（Streamable HTTP & stdio 代理桥）

MemWeave 提供 **Streamable HTTP（`POST /mcp`）** 与 **stdio（`memweave-mcp`）** 两种传输，共用同一套 **10 个工具**；同时支持可选环境变量默认 Scope（`MEMWEAVE_DEFAULT_TENANT_ID` / `USER_ID` / `PROJECT_ID` / `TASK_ID` / `SESSION_ID`），让 Coding Agent 可一键召回无需每次手填作用域（显式传参优先覆盖，`MEMWEAVE_ALLOWED_TENANTS` 始终严格校验）：

| MCP 工具 | 说明 |
| :--- | :--- |
| `memweave_recall_context` | **一站式 L0–L3 上下文包**：按 `token_budget` 组装任务状态、活跃记忆、实体档案、互补 MemScene 与逐字 `turn_id` 引用（0% 淘汰值泄露） |
| `memweave_get_entity_dossiers` | 读取活跃校验通过的实体站立档案（自动净化并标脏含失效原话的过期档案） |
| `memweave_search_scenes` | 跨会话检索带 `source_turn_ids` 溯源的语义情景胶囊（MemScenes） |
| `memweave_search_memory` | 检索可见记忆（支持 `current`/`as_of`/`history`；设 `joint=True` 一键启用完整四路并行检索） |
| `memweave_search_turns` | 在任务作用域内检索原话（`current` 模式自动启用淘汰值守卫与跨任务隔离） |
| `memweave_get_task_state` | 读取当前任务状态与乐观锁版本号 |
| `memweave_update_task_state` | 按 `expected_version` 与原话依据更新任务槽位（支持透传 `profile_id`） |
| `memweave_get_task_history` | 读取任务完整版本演进审计链 |
| `memweave_get_source_turn` | 按 `turn_id` 读取本任务可见的逐字原话（支持跨会话，拦截跨任务越权） |
| `memweave_ingest_agent_event` | 供外部协作 Agent 写入带原话溯源的事实、决策或状态事件（支持 `profile_id`） |

> **社区推荐接入方式**：先运行一条 `memweave`（或 `docker compose up -d`）启动本地常驻 HTTP 服务，再将 IDE 插件指向 `http://127.0.0.1:8000/mcp`——多终端、多 IDE、Hooks 与 Web 看板零锁冲突共享同一记忆库，且后台巩固 Worker 全自动刷新 Dossiers / MemScenes。仅支持 `stdio` 的旧客户端可使用 `memweave-mcp` 搭配 `MEMWEAVE_SERVER_URL=http://127.0.0.1:8000` 走无锁转发桥。

### 即插即用插件与框架适配器

- **Claude Code**：[`integrations/claude-code/`](integrations/claude-code/README.md)（`.mcp.json` + 失败静默降级的 `SessionStart`/`Stop` 生命周期 Hooks + `SKILL.md`）
- **Cursor**：[`integrations/cursor/`](integrations/cursor/README.md)（`.cursor/mcp.json` + `.cursor/rules/memweave.mdc`）
- **Antigravity**：[`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md)（`plugin.json` + `mcp.json` + `skills/memweave-memory/SKILL.md`）
- **LangGraph & OpenAI Agents SDK（零重依赖适配器）**：`from memweave.integrations import MemWeaveLangGraphMemory, MemWeaveOpenAIAgentsToolkit`（直接复用 `MemWeaveClient` / `AsyncMemWeaveClient`，不引入额外重型框架依赖）

---

## 生产配置：真实模型、双后端与安全隔离

### 1. 接入真实模型（DeepSeek + 阿里百炼示例）

复制 `.env.example` 为 `.env`，设置 `MEMWEAVE_MODE=openai`（**切勿提交 `.env`**）：

```dotenv
MEMWEAVE_MODE=openai
# v4.9.1 默认全开的核心记忆与检索特性（可按需单项关闭）
MEMWEAVE_ENABLE_ENTITY_GRAPH=true
MEMWEAVE_ENABLE_TEMPORAL_INDEX=true
MEMWEAVE_ENABLE_ENTITY_DOSSIERS=true
MEMWEAVE_ENABLE_SESSION_SCENES=true

# 可选高阶在线扩展（默认关闭以保持低延迟与 <=1,800 Token 预算）
MEMWEAVE_ENABLE_SUFFICIENCY_VERIFIER=false
MEMWEAVE_ENABLE_WEAK_RERANK_QE=false

CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-deepseek-key>
CHAT_MODEL=deepseek-flash
CHAT_THINKING=disabled

CONSOLIDATION_BASE_URL=https://api.deepseek.com
CONSOLIDATION_API_KEY=<your-deepseek-key>
CONSOLIDATION_MODEL=deepseek-flash
CONSOLIDATION_THINKING=disabled

EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_API_KEY=<your-bailian-key>
EMBEDDING_MODEL=text-embedding-v4

# 可选精排（全部留空即可关闭）
RERANK_BASE_URL=https://dashscope.aliyuncs.com/compatible-api/v1/reranks
RERANK_API_KEY=<your-bailian-key>
RERANK_MODEL=qwen3-rerank
```

### 2. 切换 PostgreSQL 16 + `pgvector` 生产后端

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

在 `.env` 中配置：

```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
```

### 3. Bearer 鉴权、租户白名单与场景 Profile

```dotenv
# 非空时，/api/v1/* 与 /mcp 强制恒定时间 Bearer 校验（/healthz 始终免鉴权）
MEMWEAVE_API_KEY=your-secret-token
# 非空时拒绝名单外 tenant_id（REST/HTTP MCP 返回 403，stdio 返回工具错误）
MEMWEAVE_ALLOWED_TENANTS=default,team-a
```

内置 `general`、`academic`、`coding` 三套 Profile，并支持通过 `MEMWEAVE_PROFILE_PATH` 加载自定义 JSON Profile。

---

## 测试与评测复现

```powershell
# 全量单测（配置 MEMWEAVE_TEST_PG_DSN 后同时覆盖 SQLite 和 PG16 + pgvector）
.\.venv\Scripts\python.exe -m pytest -q

# 离线基准与夹具复测（零外部 API 费用）
.\.venv\Scripts\python.exe -m eval.phase3 --foreground-weight 1.0 --background-weight 0.1
.\.venv\Scripts\python.exe -m eval.phase4 --fixture
.\.venv\Scripts\python.exe -m eval.qa_cross_domain --fake
.\.venv\Scripts\python.exe -m eval.qa_live --fake

# 重绘 README 架构图与基准实测图
.\.venv\Scripts\python.exe scripts/render_readme_charts.py
```

公开长对话基准数据来源：
- [LoCoMo 官方仓库](https://github.com/snap-research/locomo)
- [LongMemEval 官方仓库](https://github.com/xiaowu0162/LongMemEval)

---

## 仓库目录导航

```text
MemWeave/
├── src/memweave/
│   ├── agent/        # ChatAgent 只读补查循环、Prefix Cache 与互补式档案/场景注入
│   ├── api/          # FastAPI REST/SSE、Bearer 鉴权、Streamable HTTP & stdio MCP
│   ├── core/         # L0-L3 弹性预算、四路并行检索、双实体 PPR、双时态、实体档案与会话情景
│   ├── storage/      # SQLite & PostgreSQL 16 + pgvector / Qdrant 双后端对等适配器与 Schema
│   ├── worker/       # Sleep-Time Outbox 确定性批整理、原子防误淘汰与自动标脏刷新
│   ├── integrations/ # 零重依赖 LangGraph & OpenAI Agents SDK 框架适配器
│   ├── web/          # MemWeave Studio 白盒前端控制台
│   └── client.py     # 轻量同步 / 异步 Python Client SDK（含 MCP v2 便捷方法）
├── integrations/     # Claude Code / Cursor / Antigravity 即插即用插件、规则与 fail-open Hooks
├── tests/            # 666+ 项双后端自动化测试（存储契约、双时态、图谱、档案、情景、MCP v2、SDK、适配器）
├── eval/             # Phase 1–4 与 v4.4–v4.9.1 全套评测脚本及可审计冻结报告
├── scripts/          # README 架构图与实测图重绘脚本
└── docs/assets/      # 架构图与公开基准可视化图表
```
