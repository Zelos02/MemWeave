<div align="center">

# MemWeave

**本地优先、原话可审计的分层双时态记忆引擎 · Local-First, Verifiable Cross-Session Memory Engine**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.9.0-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-1%2C152%20passes-16A34A.svg)](tests/)
[![LongMemEval-S Blind](https://img.shields.io/badge/LongMemEval--S%20Blind-88.0%25%20%7C%20%C2%A50%20write-059669.svg)](docs/BENCHMARKS_V09.md)
[![LoCoMo Blind](https://img.shields.io/badge/LoCoMo%20conv--50%20Blind-74%25%20%7C%20--79%25%20tok-7C3AED.svg)](docs/BENCHMARKS_V09.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

*零 Neo4j · 零独立向量服务强依赖 · SQLite (`sqlite-vec`) / PostgreSQL 16 双后端严格对等 · 逐字 `[turn:<uuid>]` 原话溯源 · 严格 `as_of` 时点不泄漏*

[核心特性](#为什么选择-memweave) · [架构与预设](#核心架构与-7-档本地预设) · [v0.9.0 盲测全景](#v090-未见盲测与性能实测) · [快速启动](#快速启动) · [MCP v2 与生态](#mcp-v2-与-agent-生态接入) · [生产部署](#生产配置双后端模型与安全隔离)

</div>

---

## 为什么选择 MemWeave？

长周期对话与编码 Agent 普遍面临三大痛点：**全量上下文导致延迟与账单飙升**、**传统 RAG 把已过期旧状态塞回提示词造成记忆污染**、**以及抽象记忆缺乏逐字原话凭证而难以审计纠错**。

MemWeave 以 **SQLite（FTS5 + 可选 `sqlite-vec`）或 PostgreSQL 16（GIN + `pgvector`）** 作为单一权威主存，将原始对话、双时态事实版本链、会话摘要与全局时间线统一纳入强权限与强时点边界，既能**纯本地零密钥离线运行**，也能按需叠加本地 ONNX 向量、多视角查询规划、Listwise 精选与双层认知整理：

- **可审计的逐字原话溯源**：所有召回事实、观察摘要与冲突告警均强制绑定真实 `source_turn_id` 并支持按 `[turn:<uuid>]` 回查原文，杜绝无根据幻觉引用。
- **严格双时态与零未来泄漏**：`current` 模式自动屏蔽已被覆盖或撤回的旧源原话；`as_of` 历史时点查询严格过滤未来原话、事实版本与观察窗口，跨 9,000+ 历史时点回查实现 **0 未来泄漏**。
- **真正本地优先、单库同事务**：可选 `sqlite-vec` + CPU INT8 ONNX（多语 E5 / BGE-M3）让原话、FTS 与向量同库提交、同事务回滚，无需部署 Neo4j 或外部向量服务器；10k 规模下较 Qdrant Local 提速 **27.3×**。
- **弹性预算与长短对话通吃**：支持按 `token_budget` 弹性填充证据、角色无关的同会话 `±1` 邻句语境窗口与派生层反哺原话层（Fact/Scene-to-Turn Back-Seeding），同时兼顾 10 万 token 长历史与短句多轮闲聊。
- **开箱即用的 Agent 生态**：内置 **11 个 MCP v2 工具**（Streamable HTTP & stdio）、轻量同步/异步 Python SDK、Windows 一键 Codex 启动器、MemWeave Studio 白盒控制台，以及 **Codex / Claude Code / Cursor / Antigravity / WPS Comate / LangGraph / OpenAI Agents SDK** 集成套件。

---

## 核心架构与 7 档本地预设

### 分层记忆与检索管线

![MemWeave v0.9.0 架构图](docs/assets/architecture.png)

### 7 档显式一键预设（`MEMWEAVE_LOCAL_PRESET`）

为保持 100% 向后兼容，**`MEMWEAVE_LOCAL_PRESET` 默认留空**（沿用原版纯离线 SQLite FTS5 BM25）。在 `MEMWEAVE_MODE=local` 下设置以下任意档位即可一键启用对应能力，且仍支持任意单个环境变量覆盖（详细配置与离线模型准备见 [本地预设与回退指南](docs/LOCAL_PRESETS.md)）：

| 预设档位 | 适用定位 | 写入整理费 | 查询 LLM | 本地向量 | 说明 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `local-fast` | 纯离线极速检索 | ¥0 | 无 | 无 | SQLite FTS5 BM25，零模型、零依赖、零外网 |
| `local-hybrid` | 纯离线语义混合检索 | ¥0 | 无 | `e5-small` | 校准 BM25 + E5 混合、日期锚点与时序重排，0 云端 |
| `query-pro` | **零写入费轻量主力** | **¥0** | 有 | `e5-small` | 4,800 预算 + Planner + Listwise + 弹性 L3 + `±1` 邻句（LongMemEval 盲测 **88.0%**） |
| **`query-pro-bge`** | **零写入费强向量冠军** | **¥0** | 有 | **`BAAI/bge-m3`** | 同 `query-pro` 换装 BGE-M3 强向量（LoCoMo `conv-50` 盲测 **74/100**、省 **79%** 输入） |
| `cognitive-offline` | 零查询 LLM 认知记忆 | 有 | **无** | `e5-small` | Observer V2 + Reflector + 派生反哺，检索期零云端调用（LongMemEval 盲测 **82.0%**） |
| **`cognitive-full`** | **轻量 E5 完整双层认知** | 有 | 有 | `e5-small` | 135 MB 小模型完整认知 + 派生反哺（LongMemEval **86.0%**，LoCoMo 多跳打平全文） |
| `cognitive-compact` | 实验性低成本整理档 | 低 (-57%) | 有 | `e5-small` | 紧凑窗口整理（实验项，LoCoMo 未过非劣效门槛，仅限极度成本敏感场景） |

---

## `v0.9.0` 未见盲测与性能实测

以下均为 `v0.9.0` 架构下严格执行**代码锁、匿名盲审、零补跑、实库逐字来源回查与历史时点防泄漏审计**的正式实测结果。完整统计置信区间、漏斗诊断、成本明细与已知局限见 [v0.9.0 基准实测报告](docs/BENCHMARKS_V09.md) 与 [CHANGELOG.md](CHANGELOG.md)。

![MemWeave v0.9.0 双盲测全景对比](docs/assets/benchmarks.png)

### 1. LongMemEval-S 50 题零重叠未见盲测（10 万 Token 级长对话）

> 统一模型 `deepseek-v4.1-flash-1214`（阅读器思考模式 `max_tokens=8192`；其余环节非思考）；50 题来自完全未见、背景零重叠的官方 LongMemEval-S 样本。

| 轨道 | 盲测准确率 | 相对默认基线 | 写入整理费 | 关键审计指标 |
| :--- | :---: | :---: | :---: | :--- |
| `No-Memory`（无记忆下界） | 2.0% (1/50) | — | ¥0 | — |
| `Base-MCP`（原版默认 BM25） | 30.0% (15/50) | 基线 | ¥0 | — |
| `V09-Offline-MCP`（零查询 LLM） | **82.0% (41/50)** | **+52.0 pp** | 有 | 检索期 0 云端 LLM |
| `V09-Full-MCP`（E5 双层认知） | **86.0% (43/50)** | **+56.0 pp** | 有 | 153/153 引用可见 · 9,116 次 `as_of` 0 泄漏 |
| **`V09-QueryOnly-4800-MCP`** | **88.0% (44/50)** | **+58.0 pp** | **¥0** | 强标 41/43 齐证（`S2=0, S3=0`）· 知识更新 9/9 |

### 2. LoCoMo `conv-50` 首次建库 100 题零改码盲测（2.2 万 Token 短句对话）

> 严格零改码，在从未建库的 `conv-50` 排除历史 P0 题后按官方自然分布抽取 100 题（余 99 题继续留存备用），以同场 `Full-Context` 全原文作为绝对锚点。

| 轨道 | 严格得分 | 格式敏感性¹ | Cat 1 多跳 | Cat 5 拒答 | 较全原文省输入 | 写入整理费 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `T0 Full-Context`（22.7k 全文锚点） | 79/100 | 79/100 | 9/16 | 19/22 (86.4%) | 0.0% | ¥0 |
| `T1 R4-QueryPro`（未开弹性/邻句老版） | 68/100 | 69/100 | 5/16 | 20/22 (90.9%) | 94.9% | ¥0 |
| **`T4 U-Full-E5`（135 MB 轻量认知）** | **72/100** | **75/100** | **9/16** | **20/22 (90.9%)** | **78.5%** | 有 |
| **`T5 U-QueryPro-BGE`（零写入强向量）** | **74/100** | **75/100** | 8/16 | **20/22 (90.9%)** | **79.0%** | **¥0** |

> ¹ **格式敏感性说明**：严格得分将“语义正确且 UUID 可见、但模型漏打外层方括号”的回答直接判错；修复方括号后 `T4` 与 `T5` 均达 **75/100（相对全原文留存 94.9%）**。在 `conv-43/47/49` 三段自然分布百题新集上，`U-Full-E5` 拿到 **78/100** 直接追平同场全原文（78/100），`U-QueryPro-BGE` 拿到 **77/100**。
>
> **透明边界提示**：上述结果基于统一小模型与单/三段背景测得，跨项目公开榜单因模型与裁判差异不可直接排序；在 MemoryAgentBench 上，23 道 ReDial 电影推荐题因官方参考答案为外部实体 ID 映射表导致通用 QA 评测全轨 `0/23`，详见 [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)。

### 3. 本地引擎与双后端工程实测

![MemWeave v0.9.0 本地引擎与双后端性能实测](docs/assets/performance.png)

| 工程指标 | 实测表现 | 对照基准 |
| :--- | :---: | :--- |
| **`sqlite-vec` 384 维 E5 Top-20 热查 P95** | 1k **1.35 ms** · 10k **5.16 ms** · 50k **24.72 ms** | 较 Qdrant Local 提速 **11.4× / 27.3× / 27.1×**，Exact Top-20 一致率 **100%** |
| **50k 规模内存与磁盘占用** | 峰值 **131.9 MiB** · 磁盘 **86.1 MiB** | Qdrant Local 514.8 MiB / 200.0 MiB |
| **10k 消息混合检索热查 P95** | 自动钩子 **52.2 ms** · 主动 MCP **84.6 ms** | 含权限、淘汰源守卫与弹性打包 |
| **巨库 `inactive_source_turn_ids`（3,600 活跃事实）** | P95 **43.8 ms**（SQLite / PG16 1,000 批 **0 差异**） | 优化前 31.19 s，提速 **712×** |
| **双环境全量自动化测试** | **1,147+ 项通过**（0 failed） | 覆盖 SQLite 与 Docker PostgreSQL 16.16 |

---

## 快速启动

### 1. 纯本地或一键预设模式（推荐）

需要 **Python 3.11+**。基础安装即支持纯离线 SQLite FTS5 BM25；安装 `.[local-embed]` 后即可在同库启用 CPU ONNX 向量与高阶预设：

```bash
# 基础安装（纯离线 BM25，零模型依赖）
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"

# 可选：启用 sqlite-vec + CPU ONNX 本地向量（支持 E5 / BGE-M3）
.venv/bin/python -m pip install -e ".[local-embed]"
```

最小配置示例（`.env` 或环境变量；不设 `MEMWEAVE_LOCAL_PRESET` 时保持原版 BM25）：

```dotenv
MEMWEAVE_MODE=local
# 可选：local-fast / local-hybrid / query-pro / query-pro-bge / cognitive-offline / cognitive-full / cognitive-compact
MEMWEAVE_LOCAL_PRESET=query-pro

# 仅 query-pro* / cognitive-* 预设需要配置兼容 OpenAI 的轻量模型接口；local-fast / local-hybrid 零密钥纯离线
CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-chat
```

详细依赖、离线模型缓存目录与一键回退步骤见 [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md)。

### 2. Windows 一键接入 Codex

无需 GPU、Docker 或独立向量服务，双击 [`Start MemWeave.cmd`](<Start MemWeave.cmd>) 即可为当前项目注册本地记忆服务与生命周期 Hooks：

1. 首次无 `.env` 时选择 **[1] Local mode**（仅写入 `MEMWEAVE_MODE=local`，纯离线 SQLite BM25）；选 **[2]** 可配置 OpenAI 兼容模型。
2. 在 Codex 项目的 **设置 → Hooks** 审查并信任钩子，随后在跨会话中即可自动恢复进度并通过 `memweave_recall_context` / `memweave_get_source_turn` 核对原话。
3. 常用 PowerShell 管理命令（详见 [Codex 接入说明](integrations/codex/README.md)）：

```powershell
& '.\Start MemWeave.cmd' -CheckOnly  # 仅检查环境与接线
& '.\Start MemWeave.cmd' -NoOpen     # 注册接线但不自动打开 Codex
& '.\Start MemWeave.cmd' -Disable    # 停用服务并移除接线（保留已存记忆）
```

### 3. 启动 MemWeave Studio（离线演示控制台）

一键场景演示使用 `MEMWEAVE_MODE=fake`（零 API 密钥，默认数据位于 `data/`）：

```powershell
# Windows PowerShell
$env:MEMWEAVE_MODE = 'fake'
.\.venv\Scripts\python.exe -m memweave --port 8000
```

```bash
# Linux / macOS
MEMWEAVE_MODE=fake .venv/bin/python -m memweave --port 8000
```

打开 `http://127.0.0.1:8000/` 即可体验版本演化链、L1/L2 冲突白盒卡片、原话一键溯源与只读「现场对比」（`POST /api/v1/context/compare`）。
- **OpenAPI 文档**：`http://127.0.0.1:8000/docs`
- **Streamable HTTP MCP**：`POST http://127.0.0.1:8000/mcp`

---

## Python Client SDK（零新增依赖）

内置同步 `MemWeaveClient` 与异步 `AsyncMemWeaveClient`（仅复用 `httpx`）：

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "去成都预算 5000，偏好简洁回答。")
    print(reply.text)
    client.consolidate()

    # 一站式 L0–L3 受控预算记忆包（零淘汰值污染 + turn_id 溯源）
    packet = client.recall_context(scope, "当前预算和回答风格偏好是什么？", token_budget=1800)
    print(packet["formatted_context"])
```

---

## MCP v2 与 Agent 生态接入

MemWeave 同时提供 **Streamable HTTP（`POST /mcp`）** 与 **stdio（`memweave-mcp`）** 两种传输，共享同一套 **11 个 MCP 工具**；支持 `MEMWEAVE_DEFAULT_*` 默认作用域与 `MEMWEAVE_ALLOWED_TENANTS` 租户白名单校验。

| MCP 工具 | 说明 |
| :--- | :--- |
| `memweave_recall_context` | **一站式 L0–L3 上下文包**：按 `token_budget` 装配活跃状态、观察摘要、互补情景与逐字 `[turn:<uuid>]` 原话 |
| `memweave_analyze_context_relations` | **上下文关联与双层冲突审计**：返回生效状态、版本演化链及 L1 白盒 + 可选 L2 语义冲突澄清建议 |
| `memweave_get_entity_dossiers` | 读取活跃校验通过的实体站立档案（自动净化失效原话并标脏重建） |
| `memweave_search_scenes` | 跨会话检索带 `source_turn_ids` 溯源的情景胶囊与主题时间线 |
| `memweave_search_memory` | 检索可见记忆（支持 `current` / `as_of` / `history` 与多路并行检索） |
| `memweave_search_turns` | 在任务作用域内检索原话（`current` 自动执行淘汰源守卫与跨任务隔离） |
| `memweave_get_task_state` | 读取当前任务状态与乐观锁版本号 |
| `memweave_update_task_state` | 按 `expected_version` 与原话依据执行 CAS 状态更新 |
| `memweave_get_task_history` | 读取任务完整双时态版本演化审计链 |
| `memweave_get_source_turn` | 按 `turn_id` 读取任务内可见逐字原话（支持跨会话，拦截跨任务越权） |
| `memweave_ingest_agent_event` | 供外部协作 Agent 写入带原话溯源的事实、决策或状态事件 |

> **多窗口无锁部署**：先运行 `memweave --port 8000` 启动本地常驻服务，再将各 IDE 接入 `http://127.0.0.1:8000/mcp`；仅支持 `stdio` 的客户端可运行 `memweave-mcp` 并设置 `MEMWEAVE_SERVER_URL=http://127.0.0.1:8000` 走无锁 HTTP 转发桥。

### 即插即用插件与框架适配器

| 生态目标 | 接入资产 | 核心能力 |
| :--- | :--- | :--- |
| **Codex** | [`integrations/codex/`](integrations/codex/README.md) | Windows 一键启动器 `Start MemWeave.cmd` + 项目级生命周期 Hooks + 本地回环令牌 |
| **Claude Code** | [`integrations/claude-code/`](integrations/claude-code/README.md) | HTTP `.mcp.json` + `stdio` 代理 + fail-open `SessionStart`/`Stop` Hooks + `SKILL.md` |
| **Cursor** | [`integrations/cursor/`](integrations/cursor/README.md) | `.cursor/mcp.json` + `.cursor/rules/memweave.mdc` 记忆协作规则 |
| **Antigravity** | [`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md) | `plugin.json` + `mcp.json` + `skills/memweave-memory/SKILL.md` |
| **WPS Comate** | [`integrations/wps-comate/`](integrations/wps-comate/README.md) | `SKILL.md` + HTTP / `stdio` MCP 配置与场景示例 |
| **LangGraph** | `memweave.integrations.MemWeaveLangGraphMemory` | 零重依赖适配器，提供 `before_model` 召回与 `after_model` 写入节点 |
| **OpenAI Agents SDK** | `memweave.integrations.MemWeaveOpenAIAgentsToolkit` | 零重依赖工具封装，复用 `MemWeaveClient` / `AsyncMemWeaveClient` |

---

## 生产配置：双后端、模型与安全隔离

### 1. 接入全功能云端模型模式（`MEMWEAVE_MODE=openai`）

复制 `.env.example` 为 `.env`（**切勿提交 `.env`**）：

```dotenv
MEMWEAVE_MODE=openai
CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-chat
CHAT_THINKING=disabled

CONSOLIDATION_BASE_URL=https://api.deepseek.com
CONSOLIDATION_API_KEY=<your-api-key>
CONSOLIDATION_MODEL=deepseek-chat
CONSOLIDATION_THINKING=disabled

EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_API_KEY=<your-embedding-key>
EMBEDDING_MODEL=text-embedding-v4

# 可选向量存储：qdrant（默认） / sqlite_vec（仅 SQLite） / pgvector（需 PostgreSQL）
MEMWEAVE_VECTOR_BACKEND=qdrant
```

### 2. PostgreSQL 16 + `pgvector` 生产后端

```bash
pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
```

### 3. 鉴权、租户隔离与场景 Profile

```dotenv
# 非空时，/api/v1/* 与 /mcp 强制恒定时间 Bearer 校验（/healthz 免鉴权）
MEMWEAVE_API_KEY=your-secret-token
# 非空时拒绝名单外 tenant_id
MEMWEAVE_ALLOWED_TENANTS=default,team-a
```

内置 `general`、`academic`、`coding`、`campus_service`、`project_collab` 五套场景 Profile，支持通过 `MEMWEAVE_PROFILE_PATH` 加载自定义 JSON Profile。

---

## 测试验证与仓库导航

```bash
# 全量测试（配置 MEMWEAVE_TEST_PG_DSN 后同时运行 SQLite 与 PostgreSQL 16 实库契约）
pytest -q
```

公开评测数据来源：[LongMemEval](https://github.com/xiaowu0162/LongMemEval) · [LoCoMo](https://github.com/snap-research/locomo) · 完整演进历史见 [CHANGELOG.md](CHANGELOG.md)。

```text
MemWeave/
├── src/memweave/
│   ├── agent/        # ChatAgent 只读补查、Prefix Cache 与冲突澄清注入
│   ├── api/          # FastAPI REST/SSE、现场对比、Bearer 鉴权与 Streamable HTTP / stdio MCP v2
│   ├── core/         # 双粒度记忆、Observer/Reflector、多视角 Planner、Listwise、弹性预算、邻句语境与派生反哺
│   ├── storage/      # SQLite (FTS5 + sqlite-vec) & PostgreSQL 16 (GIN + pgvector) 双后端对等实现
│   ├── local_embed.py / local_rerank.py  # 本地 CPU ONNX 离线嵌入与可选精排
│   ├── profiles/     # 5 套内置场景 Profile
│   ├── worker/       # Sleep-Time Outbox 确定性巩固与标脏刷新
│   ├── integrations/ # LangGraph & OpenAI Agents SDK 零重依赖适配器
│   ├── web/          # MemWeave Studio 白盒控制台
│   └── client.py     # 轻量同步 / 异步 Python Client SDK
├── integrations/     # Codex / Claude Code / Cursor / Antigravity / WPS Comate 接入包
├── docs/             # 公开文档（LOCAL_PRESETS.md / BENCHMARKS_V09.md）
├── tests/            # 1,147+ 项 SQLite & PG16 自动化回归与契约测试
└── eval/             # 评测工具与离线对比脚本
```
