# MemWeave v4.6.0

**分层双时态四路检索上下文管理智能体 · Cross-Session Task Memory & Source Auditing**

[![Version](https://img.shields.io/badge/version-4.6.0-1D4ED8.svg)](pyproject.toml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/v4.6%20%7C%20SQLite%20%2B%20PG16-636%20passed-16A34A.svg)](eval/v4_6_locomo100_report.md)
[![Retrieval](https://img.shields.io/badge/4--Way%20Retrieval-Dense%20%7C%20BM25%20%7C%20Graph%20PPR%20%7C%20Bi--Temporal-6D28D9.svg)](eval/v4_3c_report.md)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

MemWeave 不重训大模型底座，而是以 **SQLite / PostgreSQL 16 单一权威主存** 为核心，通过 **L0–L3 弹性预算内存、双时态软失效版本链、零 Neo4j 四路并行检索（Dense + BM25 + 实体二部图 PPR + 发生时间双时态区间）与 Sleep-Time 异步整理**，为对话智能体提供持续记忆、冲突更正、跨会话续接与逐字 `turn_id` 原话级可审计溯源。

---

## 核心架构

![MemWeave v4 总体架构](docs/assets/architecture.png)

### 核心特性一览
- **四路并行检索引擎（默认全开，零 Neo4j 依赖）**：
  - **Arm 1 · 稠密向量**：`memories` + `turns` 双语义索引（Qdrant / `pgvector`）。
  - **Arm 2 · 词法 BM25**：SQLite FTS5 / PostgreSQL `tsvector`，精准命中专有名词、代码与人名。
  - **Arm 3 · 轻量实体二部图 + 稀疏单步 PPR**：基于 `entity_nodes` / `entity_edges` 覆盖索引与 2 跳活跃集扩散，冷启动 P95 **13.15 ms**。
  - **Arm 4 · 发生时间双时态索引（`temporal_spans`）**：守住 `turns` 的 `append-only` 触发器，以 UTC 整数毫秒统一 SQLite/PG16 区间重叠查询，支持 `April 2022`、`this year`、`4 years ago`、`去年夏天` 等相对/绝对区间换算，严格防“时间穿越”，触发题 P95 **8.04 ms**（Arm 3+4 组合 **15.05 ms**）。
  - **追加式精排池（`30 + 6 + 6`）与对称纯向量预留**：主池最多 30 条，对称保留 Dense 前 6 名纯向量原话与前 4 名纯向量记忆（`memory_pool=60`）；图谱与时间各最多追加 6 条池外候选，交由 Reranker（如 `qwen3-rerank`）统一评分；单源 `fact` 与可见原话分差在 `0.15` 内时优先保留逐字原话以防摘要漂移。
- **强一致双时态版本链、多源 `MERGE` 与 0% 淘汰值污染**：
  - 兼容多值补充走 `MERGE` 双轨整理并写入 `memory_sources` 多源溯源表（旧来源保持活跃）；互斥更新与撤销标记 `superseded` 并闭合 `[valid_from, valid_to)`；显式区分 `current` / `as_of` / `history` 三模式。
  - `current` 模式下对原话通道同样执行 `inactive_superseded_guard`，杜绝被替代的旧原话回流污染。
  - 两阶段 Outbox + `expected_version` 乐观锁 + 单调 `source_turn_seq` 水位，迟到写入返回 `409 / REJECTED_STALE`。
- **L0–L3 严格 100% 弹性预算与白盒审计**：
  - L0 核心状态块（大库相关性门控）、L1 近期原文窗（Prefix Cache 友好）、L2 固定 4 组结构化增量摘要、L3 四路归档与配对原话（`compact` 紧凑归档记忆序列化、Top-6 弹性保护 `900/740` 与回指桥接邻轮原子优先）。
  - 内置 **MemWeave Studio** 控制台，实时可视化注入证据、各路评分、冲突版本链与压缩仪表盘。
- **生产级接入与双后端对等**：
  - **双后端严格对等**：业务层零数据库 SDK 耦合，支持本地 SQLite + 嵌入式 Qdrant 与生产 **PostgreSQL 16 + pgvector / 远程 Qdrant** 平滑切换。
  - **鉴权与租户强隔离**：可选 `MEMWEAVE_API_KEY`（恒定时间 Bearer 校验）与 `MEMWEAVE_ALLOWED_TENANTS` 租户白名单，覆盖 REST API、Streamable HTTP MCP 与 stdio MCP。
  - **Streamable HTTP MCP（`POST /mcp`）+ stdio MCP**：共用 7 个工具，透传 `profile_id`，支持 `memweave_search_turns` 与 `memweave_search_memory(joint=True)` 四路联合检索。
  - **轻量 Python Client SDK**：零新增依赖的同步 `MemWeaveClient` 与异步 `AsyncMemWeaveClient`。

---

## 实测结果总览

### v4.6.0 · LoCoMo-100（最新）

v4.6.0 在离线整理侧新增兼容多值 `MERGE` 双轨整理与 `memory_sources` 多来源溯源，修复英文句点分句、英文否定 `forget` 保护与同语种保持规则（抽取误杀率从 27.5% 降至 <3%）；在在线检索侧新增记忆通道 `memory_pool=60` 与对称 `DENSE_MEMORY_RESERVE=4`、单源 `fact` 原话优先去重、`compact` 模式 L3 归档记忆紧凑序列化（单条节省 64.4 Token）及多点聚合门控（Episode 与 Query Expansion 已完成消融并保持默认关闭）。

在 `conv-26`（先导 50 题）和 `conv-41`（全程未触碰留出 50 题）的冻结 100 题上，v4.6.0 经冻结 Judge 判为正确 **83/100（83.0%，Wilson 95% CI 74.5%–89.1%）**，其中 86 道此前未测题答对 **74/86（86.0%）**，Cat 2 时态 **20/20（100%）**、Cat 5 拒答 **21/21（100%）**。全量均题实报 Chat 降至 **1,607.5 Token**，较 **v4.5.1 再降 14.0%**、较 **v4.4 省 49.5%**、较 **Full-Context 省 52.0%**；全量 TTFT P95 为 **2,829.9 ms**（较 v4.5.1 快 22.4%，较 Full-Context 快 3.8 倍）。

相对 Naive-RAG，全量 100 题与 86 道未测题同题 McNemar 精确双侧检验分别为 **p = 0.0106（+13.0pp）** 与 **p = 0.0414（+11.6pp）**；相对 Full-Context，正确率分别为 **83.0% 对 81.0%**（全量，留出语料 `conv-41` 为 **78.0% 对 74.0%**）与 **86.0% 对 83.7%**（未测 86 题）。[v4.6 正式评测报告](eval/v4_6_locomo100_report.md) · [逐题结果](eval/v4_6_locomo100_results.json)

### v4.5.1 · LoCoMo-100（前代基线）

v4.5.1 优先保留归档主证据和回指所需的桥接邻轮，并为跨会话列举和近况查询保留工具补查。在冻结 100 题上正确 **82/100（82.0%）**、未测 86 题 **74/86（86.0%）**、均题 Chat **1,869.8 Token**、TTFT P95 **3,645 ms**。[v4.5.1 正式评测报告](eval/v4_5_1_locomo100_report.md) · [逐题结果](eval/v4_5_1_locomo100_results.json)

### 历史评测

![MemWeave 公开基准实测对比](docs/assets/benchmarks.png)

### 公开长对话基准与自研真机（默认四路双开 · `temperature=0` 冻结 Judge）

| 评测套件 | MemWeave v4（默认双开） | 关键对照基线 | 前台 Token / 关键亮点 |
| :--- | :---: | :---: | :--- |
| **LoCoMo `conv-26`（20 题 · 4K 窗）** | **18 / 20（90.0%）** | Full-Context 17/20 (85%)<br>Naive-RAG 12/20 (60%)<br>Recent-Truncate 6/20 (30%) | 均题 **3,032 Token**（优于 Mem0 6.8K / Hindsight 8.2K+） |
| **LongMemEval-S（6 题 · >131K 原文）** | **5 / 6（83.3%）** | Full-Context 超 131K 跳过<br>Naive-RAG 3/6 (50%) | 均题 **4,464 Token**，对 >131K 历史压缩 **96.6%** |
| **未见跨语料 `conv-41`（15 题 · 663 轮）** | **12 / 15（80.0%）** | Arm 3 OFF 9/15 (60%)<br>Naive-RAG 9/15 (60%) | 对 OFF **3 胜 0 负**，对 Naive-RAG **4 胜 1 负** |
| **自研真机（跨领域 12 + 旅行 12）** | **24 / 24（100%）** | 前台 Chat Token 较旧写工具降 **53.8%–61.3%** | A2/C2/S2 前台承诺与版本链全通过，首轮装配 **21.16 ms** |
| **56 轮四基线合成长对话（Phase 3）** | **100% 准确 · 0% 污染** | Naive-RAG 60% 准确 / **50% 污染**<br>Recent-Truncate 30% | 前台查询省 **81.1%**，计入后台折算总成本净省 **41.1%** |
| **合成双时态区间集（中英 12 题）** | **12 / 12（双后端）** | Base (Arm 1+2) 0 / 12 | SQLite & PG16 逐题端点/顺序一致，时间穿越 **0** |
| **工程回归与冷启动延迟** | **541 / 541 全绿** | PG 16.16 + pgvector 0.8.7 | Arm 4 **8.04 ms** · Arm 3 **13.15 ms** · 组合 **15.05 ms** |

> 完整分版本验收记录见：`eval/v4_4_report.md`（产品化）、`eval/v4_3c_report.md`（四路转正 59/65）、`eval/v4_2_report.md`（后台整理降本）、`eval/v4_1b_report.md`（双时态延迟收口）、`eval/v4_0e_report.md`（实体图与跨语料）。

---

## 快速启动

需要 Python 3.11+。以下命令以 Windows PowerShell 为例（Linux/macOS 将 `.\.venv\Scripts\python.exe` 换为 `.venv/bin/python`）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m memweave --port 8000
```

启动后访问：
- **MemWeave Studio 白盒控制台**：`http://127.0.0.1:8000/`
- **OpenAPI 交互文档**：`http://127.0.0.1:8000/docs`
- **Streamable HTTP MCP 端点**：`POST http://127.0.0.1:8000/mcp`

默认使用 `MEMWEAVE_MODE=fake`（`FakeLLM` / `FakeEmbedding` / `FakeConsolidator` / `FakeCompactor`），零 API 密钥即可离线体验完整闭环。本地 SQLite 与嵌入式 Qdrant 默认写入 `data/`。

---

## Python Client SDK（3 行接入）

`memweave` 内置轻量同步/异步客户端（复用 `httpx`，零额外依赖），支持 SSE 聊天聚合、记忆检索、乐观锁任务状态更新（`409` 完整保留冲突审计详情）、原话溯源与直连 `/mcp`：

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

异步场景使用对称的 `AsyncMemWeaveClient`（支持 `chat_stream()` 逐帧迭代 SSE 事件与 `mcp_call()` 调用 MCP 工具）。

---

## MCP 接入（Streamable HTTP & stdio）

MemWeave 同时提供 **Streamable HTTP（`POST /mcp`）** 与 **stdio（`python -m memweave.api.mcp_server`）** 两种传输，共用同一套 7 个工具：

| MCP 工具 | 说明 |
| :--- | :--- |
| `memweave_search_memory` | 检索可见记忆（支持 `current`/`as_of`/`history`；设 `joint=True` 一键启用完整四路并行检索） |
| `memweave_search_turns` | 在任务作用域内检索原话（`current` 模式自动启用淘汰值守卫与跨任务隔离） |
| `memweave_get_task_state` | 读取当前任务状态与乐观锁版本号 |
| `memweave_update_task_state` | 按 `expected_version` 与原话依据更新任务槽位（支持透传 `profile_id`） |
| `memweave_get_task_history` | 读取任务完整版本演进审计链 |
| `memweave_get_source_turn` | 按 `turn_id` 读取本任务可见的逐字原话（支持跨会话，拦截跨任务越权） |
| `memweave_ingest_agent_event` | 供外部协作 Agent 写入带原话溯源的事实、决策或状态事件（支持 `profile_id`） |

`POST /mcp` 与 REST 共用同一 FastAPI 生命周期与 `app.state.memory`，无需多进程竞争嵌入式 Qdrant。

---

## 鉴权、租户隔离与场景 Profile

### Bearer 鉴权与租户白名单（`.env`）
```dotenv
# 非空时，/api/v1/* 与 /mcp 强制校验 Authorization: Bearer <token>（恒定时间比较，失败返回 401）
MEMWEAVE_API_KEY=your-secret-token
# 逗号分隔的允许租户列表；非空时拒绝名单外 tenant_id（REST/HTTP MCP 返回 403，stdio 返回工具错误）
MEMWEAVE_ALLOWED_TENANTS=default,team-a
```
两项默认留空，方便本地开发与 Studio 零配置启动；`/healthz` 始终保持免鉴权供探针使用。

### 场景 Profile
内置 `general`（通用）、`academic`（学术科研）和 `coding`（软件研发）三套 Profile，并支持通过 `MEMWEAVE_PROFILE_PATH` 加载自定义 JSON Profile。可在 Studio、REST (`profile_id`) 或 MCP 工具中动态指定，不影响作用域隔离与乐观锁校验。

---

## 连接真实大模型与生产双后端

### 1. 接入真实模型（DeepSeek + 阿里百炼示例）
复制 `.env.example` 为 `.env`，将 `MEMWEAVE_MODE` 设为 `openai` 并填入密钥（**切勿提交 `.env`**）：

```dotenv
MEMWEAVE_MODE=openai
MEMWEAVE_ENABLE_ENTITY_GRAPH=true
MEMWEAVE_ENABLE_TEMPORAL_INDEX=true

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

# 可选重排（全部留空即可关闭）
RERANK_BASE_URL=https://dashscope.aliyuncs.com/compatible-api/v1/reranks
RERANK_API_KEY=<your-bailian-key>
RERANK_MODEL=qwen3-rerank
```

### 2. 切换 PostgreSQL 16 + pgvector 生产后端
```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

在 `.env` 中启用 PostgreSQL 主存与 `pgvector`：
```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
```

---

## 测试与评测复现

```powershell
# 全量单测（配置 MEMWEAVE_TEST_PG_DSN 后同时覆盖 SQLite 和 PG16 + pgvector）
.\.venv\Scripts\python.exe -m pytest -q

# 分阶段离线基准与夹具复测（零外部 API 费用）
.\.venv\Scripts\python.exe -m eval.phase3 --foreground-weight 1.0 --background-weight 0.1
.\.venv\Scripts\python.exe -m eval.phase4 --fixture
.\.venv\Scripts\python.exe -m eval.qa_cross_domain --fake
.\.venv\Scripts\python.exe -m eval.qa_live --fake

# 真机冒烟与自研验收（需在 .env 配置真实 API Key）
.\.venv\Scripts\python.exe -m eval.smoke_live
.\.venv\Scripts\python.exe -m eval.qa_cross_domain
.\.venv\Scripts\python.exe -m eval.qa_live
```

公开长对话基准完整数据需从官方仓库自行下载：
- [LongMemEval 官方仓库](https://github.com/xiaowu0162/LongMemEval)
- [LoCoMo 官方仓库](https://github.com/snap-research/locomo)

---

## 仓库目录与文档导航

```text
MemWeave/
├── src/memweave/
│   ├── agent/        # ChatAgent 多步只读工具循环、Prefix Cache 与工具超窗兜底
│   ├── api/          # FastAPI REST/SSE、Bearer 鉴权、Streamable HTTP & stdio MCP
│   ├── core/         # L0-L3 预算编排、四路检索融合、实体图 PPR、双时态解析与整理器
│   ├── storage/      # SQLite & PostgreSQL 16 + pgvector / Qdrant 适配器与 Schema
│   ├── worker/       # Sleep-Time Outbox 批整理与跨轮 decide_batch 调度
│   ├── web/          # MemWeave Studio 白盒前端控制台
│   └── client.py     # 轻量同步 / 异步 Python Client SDK
├── tests/            # 双后端自动化测试（存储契约、双时态、图谱、鉴权、MCP、SDK）
├── eval/             # Phase 1–4 基准脚本、自研真机套件与完整历史验收报告
└── docs/assets/      # 架构图与公开基准评测可视化图表
```
