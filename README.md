<div align="center">

# MemWeave

**零 Neo4j · 单文件 SQLite · 逐字原话可审计的本地优先 Agent 记忆引擎**

*写入零模型费也能打 **88.0%** 长对话盲测 · 省 **79%** 阅读输入 · 历史时点 **0** 未来泄漏*

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.9.0-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-1%2C152%20passes-16A34A.svg)](tests/)
[![LongMemEval-S Blind](https://img.shields.io/badge/LongMemEval--S%20Blind-88.0%25%20%7C%20%C2%A50%20write-059669.svg)](docs/BENCHMARKS_V09.md)
[![LoCoMo Blind](https://img.shields.io/badge/LoCoMo%20conv--50%20Blind-74%25%20%7C%20--79%25%20tok-7C3AED.svg)](docs/BENCHMARKS_V09.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

[10 秒看懂亮点](#10-秒看懂-memweave-强在哪) · [架构与 7 档预设](#架构与场景选型7-档一键预设) · [v0.9.0 盲测实绩](#v090-未见盲测实绩) · [本地性能](#本地引擎与双后端性能) · [3 分钟上手](#3-分钟快速上手) · [MCP 与生态接入](#mcp-v2-与主流-agent-生态)

</div>

---

## 10 秒看懂 MemWeave 强在哪

给 Agent 加长期记忆时，开发者最常踩四个坑：**全量塞上下文太贵太慢、普通 RAG 把过期旧话翻出来污染状态、抽象摘要框架丢了原话无法核对、或者为了跑记忆还得折腾 Neo4j / 独立向量库**。

MemWeave 用一套**单库本地优先、原话强接地**的架构把这四个坑一次填平：

- **💰 零写入模型费，也能打出准一线盲测分数**：不必每轮对话都烧 LLM 抽取建图。`query-pro` / `query-pro-bge` 写入期 **0 次 LLM 调用（¥0 写入费）**，在 10 万 token 未见长对话盲测（LongMemEval-S）中拿下 **88.0%**，在全新短对话盲测（LoCoMo `conv-50`）中拿下 **74/100（格式敏感性 75/100，紧咬 79/100 全原文，同时省掉 79% 阅读输入）**。
- **🔍 逐字 `[turn:<uuid>]` 可审计，严格双时态零泄漏**：每条召回事实、观察摘要与冲突提示都强制绑定真实 `turn_id`，随时可一键回查原话；`current` 自动屏蔽已被覆盖或撤回的旧源，`as_of` 经 **9,116 次**历史时点回查实现 **0 未来泄漏**。
- **⚡ 单文件 SQLite 搞定原话 + 全文 + 向量，性能反超独立嵌入式向量库**：可选 `sqlite-vec` + CPU ONNX 让原话、FTS5 与向量在**同一数据库单事务内原子提交/回滚**，无需 Neo4j、Docker 或独立向量服务；10k 向量热查仅 **5.16 ms**（比 Qdrant Local 快 **27.3×**、50k 内存省 **74%**），团队上生产还可一条 DSN 无缝切换 **PostgreSQL 16 + `pgvector`**。
- **🎛️ 7 档一键预设，从零密钥离线到完整双层认知按需切换**：默认开箱即纯本地 SQLite BM25（零模型、零外网），只需设置一行 `MEMWEAVE_LOCAL_PRESET=...` 即可按预算和延迟需求平滑升级，同时长短对话通吃。

### 一眼对比：MemWeave vs 常见记忆方案

| 对比维度 | 全量塞上下文 | 普通向量 RAG | 重图库 / 写入抽取型框架 | **MemWeave v0.9.0** |
| :--- | :---: | :---: | :---: | :---: |
| **本地部署复杂度** | 无需存储 | 需向量库 | 常需 Neo4j / 独立向量服务 | **单文件 SQLite（可选无缝切 PG16）** |
| **写入期 LLM 账单** | ¥0 | ¥0 | 高（每轮/每批抽图或摘要） | **可选 ¥0 写入（`query-pro*`），按需开认知整理** |
| **过期旧值污染防护** | 容易前后矛盾 | ❌ 经常翻出旧值 | 依赖抽取质量 | **✅ 强双时态版本链 + 淘汰源自动屏蔽** |
| **原话逐字可核验** | 有但太长 | 碎片无版本 | 摘要常丢精确原话 | **✅ 强制绑定 `[turn:<uuid>]` 逐字回查** |
| **历史时点 `as_of` 严谨度** | 无 | 无 | 部分支持 | **✅ 9,116 次历史回查 0 未来泄漏** |
| **Token 成本压缩** | 0%（全量买单） | 高但易漏多跳 | 高 | **✅ 省 78%–79% 输入，同时留存 94%–95% 全文准确度** |

---

## 架构与场景选型（7 档一键预设）

![MemWeave v0.9.0 中文架构图](docs/assets/architecture_zh.png)

### 你该选哪一档预设？（`MEMWEAVE_LOCAL_PRESET`）

默认留空即原版纯离线 SQLite FTS5 BM25（100% 向后兼容）。在 `MEMWEAVE_MODE=local` 下按你的场景选一档即可，任意单项环境变量仍可覆盖预设（完整安装、离线缓存与回退步骤见 [七档预设指南](docs/LOCAL_PRESETS.md)）：

| 你的使用场景 | 推荐预设 | 写入费 | 查询 LLM | 本地向量 | 核心表现 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **断网纯离线 / 零密钥极速起步** | `local-fast` | ¥0 | 无 | 无 | 纯 SQLite FTS5 BM25，零模型依赖 |
| **断网纯离线 + 需要语义召回** | `local-hybrid` | ¥0 | 无 | `e5-small` | 校准 BM25 + E5 混合、日期与时序保护，0 云端 |
| **长对话 / 代码库跨会话主力（零写入费）** | **`query-pro`** | **¥0** | 有 | `e5-small` | 4,800 预算 + 规划/精选 + 弹性 L3 + `±1` 邻句，LongMemEval 盲测 **88.0%** |
| **短句聊天 / 语义改写强召回（零写入费）** | **`query-pro-bge`** | **¥0** | 有 | **`BAAI/bge-m3`** | LoCoMo `conv-50` 盲测 **74/100**（敏感性 75/100）、省 **79%** 输入、漏召回仅 `5/78` |
| **高频查询、要求 <100ms 零查询 LLM** | `cognitive-offline` | 有 | **无** | `e5-small` | Observer V2 + Reflector + 派生反哺，LongMemEval 盲测 **82.0%** |
| **135 MB 轻量 CPU + 复杂多跳与状态更新** | **`cognitive-full`** | 有 | 有 | `e5-small` | LongMemEval **86.0%**，LoCoMo `conv-50` 多跳 **9/16** 打平全原文 |
| **极度成本敏感的后台整理实验** | `cognitive-compact` | 低 (-57%) | 有 | `e5-small` | 紧凑整理窗（实验档，LoCoMo 未通过非劣效门槛） |

---

## `v0.9.0` 未见盲测实绩

> 所有分数均来自**锁定代码、匿名盲审、零补跑、实库来源全量回查**的正式实测，完整统计置信区间、漏斗诊断、成本账本与边界说明见 [v0.9.0 基准实测报告](docs/BENCHMARKS_V09.md) 与 [CHANGELOG.md](CHANGELOG.md)。

![MemWeave v0.9.0 中文盲测全景图](docs/assets/benchmarks_zh.png)

### 1. LongMemEval-S 50 题零重叠未见盲测（10 万 Token 长历史）

| 轨道 | 盲测准确率 | 相对默认基线 | 写入整理费 | 审计核验 |
| :--- | :---: | :---: | :---: | :--- |
| `No-Memory`（无记忆下界） | 2.0% (1/50) | — | ¥0 | — |
| `Base-MCP`（原版默认 BM25） | 30.0% (15/50) | 基线 | ¥0 | — |
| `V09-Offline-MCP`（零查询 LLM） | **82.0% (41/50)** | **+52.0 pp** | 有 | 检索期 0 云端调用 |
| `V09-Full-MCP`（E5 双层认知） | **86.0% (43/50)** | **+56.0 pp** | 有 | 153/153 引用可见 · 9,116 次 `as_of` 0 泄漏 |
| **`V09-QueryOnly-4800-MCP`** | **88.0% (44/50)** | **+58.0 pp** | **¥0** | 强标 41/43 齐证（`S2=0, S3=0`）· 知识更新 9/9 |

### 2. LoCoMo `conv-50` 首次建库 100 题零改码盲测（2.2 万 Token 短句对话）

| 轨道 | 严格得分 | 格式敏感性¹ | Cat 1 多跳 | Cat 5 拒答 | 较全文省输入 | 写入整理费 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `T0 Full-Context`（22.7k 全文锚点） | 79/100 | 79/100 | 9/16 | 19/22 (86.4%) | 0.0% | ¥0 |
| `T1 R4-QueryPro`（未开弹性/邻句老版） | 68/100 | 69/100 | 5/16 | 20/22 (90.9%) | 94.9% | ¥0 |
| **`T4 U-Full-E5`（135 MB 轻量认知）** | **72/100** | **75/100** | **9/16** | **20/22 (90.9%)** | **78.5%** | 有 |
| **`T5 U-QueryPro-BGE`（零写入强向量）** | **74/100** | **75/100** | 8/16 | **20/22 (90.9%)** | **79.0%** | **¥0** |

> ¹ 严格分对“语义正确且 UUID 可见、但漏写外层方括号”的回答直接判错；修复括号后 `T4`/`T5` 均达 **75/100（全原文留存 94.9%）**。在 `conv-43/47/49` 三段自然分布百题新集上，`U-Full-E5` 以 **78/100** 直接追平同场全原文（78/100），`U-QueryPro-BGE` 达 **77/100**。
>
> **诚实边界**：同场 `Full-Context` 是核心公平锚点（跨项目公开榜单因模型/裁判不同不可直接排名）；MemoryAgentBench 中 23 道 ReDial 推荐题要求输出原文不存在的外部电影 ID，导致通用 QA 全轨 `0/23`，详见 [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)。

---

## 本地引擎与双后端性能

![MemWeave v0.9.0 中文性能实测图](docs/assets/performance_zh.png)

| 工程指标 | 实测表现 | 对照基准 |
| :--- | :---: | :--- |
| **`sqlite-vec` 384 维 E5 Top-20 热查 P95** | 1k **1.35 ms** · 10k **5.16 ms** · 50k **24.72 ms** | 较 Qdrant Local 快 **11.4× / 27.3× / 27.1×**，Exact Top-20 **100%** 一致 |
| **50k 规模内存与磁盘占用** | 峰值 **131.9 MiB** · 磁盘 **86.1 MiB** | Qdrant Local 514.8 MiB / 200.0 MiB（内存省 **74%**） |
| **10k 消息混合检索热查 P95** | 自动钩子 **52.2 ms** · 主动 MCP **84.6 ms** | 含权限校验、淘汰源守卫与弹性打包 |
| **3,600 活跃事实旧槽校验 P95** | **43.8 ms**（SQLite / PG16 1,000 批 **0 差异**） | 修复前 31.19 s，提速 **712×** |
| **双后端全量自动化测试** | **1,152 项通过**（0 failed，0 skipped） | 覆盖 SQLite 与 Docker PostgreSQL 16.16 |

---

## 3 分钟快速上手

### 方式 1：本地模式 + 一键预设（推荐）

需要 **Python 3.11+**。基础安装即可纯离线跑 BM25；装上 `.[local-embed]` 即可同库跑 CPU ONNX 向量与高阶预设：

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"

# 可选：启用 sqlite-vec + CPU ONNX（E5 / BGE-M3）
.venv/bin/python -m pip install -e ".[local-embed]"
```

在 `.env` 或环境变量中配置（不设 `MEMWEAVE_LOCAL_PRESET` 时保持纯离线 BM25）：

```dotenv
MEMWEAVE_MODE=local
# 可选：local-fast / local-hybrid / query-pro / query-pro-bge / cognitive-offline / cognitive-full / cognitive-compact
MEMWEAVE_LOCAL_PRESET=query-pro

# 仅 query-pro* / cognitive-* 需要兼容 OpenAI 的轻量模型；local-fast / local-hybrid 零密钥纯离线
CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-chat
```

详细模型缓存与一键回退指引见 [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md)。

### 方式 2：Windows 一键接入 Codex

无需 GPU、Docker 或向量服务，双击 [`Start MemWeave.cmd`](<Start MemWeave.cmd>) 即可自动完成本地服务与 Hooks 注册（详见 [Codex 接入说明](integrations/codex/README.md)）：

```powershell
& '.\Start MemWeave.cmd' -CheckOnly  # 自检环境与接线
& '.\Start MemWeave.cmd' -NoOpen     # 仅注册不自动拉起 Codex
& '.\Start MemWeave.cmd' -Disable    # 停用服务并解除接线（保留已存记忆）
```

### 方式 3：启动 MemWeave Studio（离线白盒演示台）

```powershell
# Windows PowerShell（Linux/macOS 使用 MEMWEAVE_MODE=fake .venv/bin/python -m memweave --port 8000）
$env:MEMWEAVE_MODE = 'fake'
.\.venv\Scripts\python.exe -m memweave --port 8000
```

打开 `http://127.0.0.1:8000/` 体验版本演化链、L1/L2 冲突白盒卡片、原话一键溯源与只读「现场对比」。
- **OpenAPI 文档**：`http://127.0.0.1:8000/docs` · **HTTP MCP**：`POST http://127.0.0.1:8000/mcp`

### Python Client SDK（零新增重依赖）

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "去成都预算 5000，偏好简洁回答。")
    client.consolidate()

    # 一站式 L0–L3 受控预算记忆包（零淘汰值污染 + [turn:<uuid>] 溯源）
    packet = client.recall_context(scope, "当前预算和回答风格偏好是什么？", token_budget=1800)
    print(packet["formatted_context"])
```

---

## MCP v2 与主流 Agent 生态

同时支持 **Streamable HTTP（`POST /mcp`）** 与 **stdio（`memweave-mcp`）**，共享 **11 个 MCP 工具**，支持 `MEMWEAVE_DEFAULT_*` 默认作用域与 `MEMWEAVE_ALLOWED_TENANTS` 白名单。

| MCP 工具 | 核心用途 |
| :--- | :--- |
| `memweave_recall_context` | **一站式 L0–L3 上下文包**：按 `token_budget` 装配活跃状态、观察摘要与逐字 `[turn:<uuid>]` 原话 |
| `memweave_get_source_turn` | 按 `turn_id` 读取任务内可见逐字原话（支持跨会话，拦截跨任务越权） |
| `memweave_analyze_context_relations` | 上下文关联与 L1 白盒 + 可选 L2 语义冲突/缺口澄清审计 |
| `memweave_search_memory` / `memweave_search_turns` | 按 `current` / `as_of` / `history` 检索可见记忆或原话 |
| `memweave_get_entity_dossiers` / `memweave_search_scenes` | 读取活性校验通过的实体档案、情景胶囊与全局时间线 |
| `memweave_get_task_state` / `memweave_update_task_state` / `memweave_get_task_history` | 任务状态读取、乐观锁 CAS 更新与双时态演进链查询 |
| `memweave_ingest_agent_event` | 供外部协作 Agent 写入带原话溯源的事实、决策或状态事件 |

| 生态目标 | 接入资产 | 说明 |
| :--- | :--- | :--- |
| **Codex** | [`integrations/codex/`](integrations/codex/README.md) | Windows 一键启动器 + 项目 Hooks + 回环令牌 |
| **Claude Code** | [`integrations/claude-code/`](integrations/claude-code/README.md) | HTTP `.mcp.json` + `stdio` 代理 + fail-open Hooks + `SKILL.md` |
| **Cursor** | [`integrations/cursor/`](integrations/cursor/README.md) | `.cursor/mcp.json` + `.cursor/rules/memweave.mdc` |
| **Antigravity** | [`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md) | `plugin.json` (`v0.9.0`) + `mcp.json` + `SKILL.md` |
| **WPS Comate** | [`integrations/wps-comate/`](integrations/wps-comate/README.md) | `SKILL.md` + HTTP / `stdio` 配置与场景示例 |
| **LangGraph / OpenAI Agents SDK** | `memweave.integrations` | 零重依赖框架适配器 |

---

## 生产部署与测试

### 切换 PostgreSQL 16 + `pgvector` 与安全隔离

```bash
pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
MEMWEAVE_API_KEY=your-secret-token          # 非空时 /api/v1/* 与 /mcp 强制 Bearer 鉴权
MEMWEAVE_ALLOWED_TENANTS=default,team-a     # 非空时拒绝名单外 tenant_id
```

```bash
# 全量回归测试（配置 MEMWEAVE_TEST_PG_DSN 后同时跑 SQLite 与 PG16 双后端契约）
pytest -q
```

公开数据来源：[LongMemEval](https://github.com/xiaowu0162/LongMemEval) · [LoCoMo](https://github.com/snap-research/locomo) · 完整更新记录：[CHANGELOG.md](CHANGELOG.md)
