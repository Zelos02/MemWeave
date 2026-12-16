<div align="center">

# MemWeave

### 面向 Coding Agent 的本地优先决策记忆与原话溯源引擎

**跨会话找回最新更正 · 按历史时点 `as_of` 还原旧决定 · 沿 `[turn:<uuid>]` 逐字核对出处**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.10.0-2055a0.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[核心价值](#为什么是-memweave) · [3 分钟零 Key 起步](#3-分钟零-key-起步) · [Python 实操](#用-python-核对一次更正) · [架构与隐私外发](#核心架构与渐进选型) · [工具生态](#连接你的编程助手) · [基准与真实成本](#历史基准与真实成本账) · [性能与边界](#本地性能与部署边界)

</div>

> 昨天你在设计会话把构建目标从 **`Coral`** 改成了 **`Jade`**。今天打开新会话，编程助手应当只拿回 **`Jade`**，而不是被旧记录污染；当你需要复盘上周为何那样选时，`as_of` 应当精准还原 **`Coral`**，且两次结果都能一键回查当时的原始发言。

![Coral → Jade 决策更正、并发拦截与时空回溯流程](docs/assets/workflow_correction_zh.png)

---

## 为什么是 MemWeave

普通聊天摘要与简单向量 RAG 放在软件工程长周期协作里，最容易踩四个坑。MemWeave 从数据库约束出发，把它们做成可验证的工程原语：

| 工程痛点 | 普通记忆 / 摘要常见失误 | MemWeave 的可验证机制 |
| :--- | :--- | :--- |
| **旧决定污染新会话** | 语义检索把已废弃方案一并召回，助手照着过期约束改代码 | 显式槽位版本链（`ADD / UPDATE / RETRACT`）+ 淘汰源自动屏蔽，`current` 只交付当前有效值 |
| **无法追溯“当时为何这么定”** | 压缩摘要丢掉原话和生效边界，改错后无从复盘 | 原话表 `turns` 只追加不改写，每条引用绑定 `[turn:<uuid>]` 支持 `get_source_turn` 逐字回查，`as_of` 按有效区间硬过滤 |
| **并发与过期静默覆盖** | 多会话/多代理并发写入互相覆盖，旧状态反盖新状态 | `expected_version` 乐观锁 + 来源水位校验，过期写入返回 `REJECTED_STALE` 并完整写入审计表 |
| **开启记忆前不敢确认隐私与成本** | 一装就暗中传数据、下模型、烧 LLM 账单 | 默认纯离线 SQLite FTS5 BM25（¥0 费用、0 外发）；上线前用 `memweave doctor --json` 只读查清生效来源、缓存与外发清单 |

---

## 3 分钟零 Key 起步

在仓库根目录激活干净的 **Python 3.11+** 虚拟环境。基础路径只依赖 CPU 与单文件 SQLite，**无需模型密钥、Docker 或云账号**（离线安装请先备齐本地依赖与构建工具，见 [贡献指南](CONTRIBUTING.md)）：

```sh
python -m pip install -e .
python -B scripts/smoke_local.py --summary
memweave doctor
```

<details>
<summary><strong>查看 <code>smoke_local.py --summary</code> 真实 6 步终端输出（隔离实测约 9.5 秒，0 网络外联）</strong></summary>

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

> 去掉 `--summary` 可输出完整结构化 JSON 供 CI 断言。演示全程在临时隔离目录自行启用 `MEMWEAVE_MODE=local`，不触碰你的 `.env` 或已有数据库。

</details>

> [!NOTE]
> `memweave doctor` 为纯只读诊断（0 外联、0 建库、0 密钥打印）。未显式设置 `MEMWEAVE_MODE` 时默认显示 `fake` 演示模式；启用本地 SQLite 引擎请显式设置 `MEMWEAVE_MODE=local`，加 `--json` 可完整查看 15 项配置来源、预算、数据外发范围与只读库计数。

---

## 用 Python 核对一次更正

在不含个人配置的空目录启动本机回环服务（数据库保留在当前目录）：

```sh
# Bash / zsh
MEMWEAVE_MODE=local MEMWEAVE_SQLITE_PATH=pearl-demo.sqlite3 memweave --host 127.0.0.1 --port 8000
```

```powershell
# PowerShell
$env:MEMWEAVE_MODE = "local"
$env:MEMWEAVE_SQLITE_PATH = "pearl-demo.sqlite3"
memweave --host 127.0.0.1 --port 8000
```

在另一个终端用同一虚拟环境运行下面这段代码（本代码已纳入 [契约测试](tests/test_readme_examples_contract.py)，每次 CI 在断网 SQLite 环境下逐字实跑）：

```python
from uuid import uuid4
from memweave import MemWeaveClient

task = dict(user_id="dev", project_id="pearl", task_id=uuid4().hex, agent_id="codex")
write = dict(task, session_id="design")
read = dict(task, session_id="build")

with MemWeaveClient("http://127.0.0.1:8000") as client:
    first = client.ingest_agent_event(
        write, "pearlmarker uses Coral.", slot_key="pearl_build", value="Coral"
    )
    corrected = client.ingest_agent_event(
        write, "pearlmarker uses Jade.", slot_key="pearl_build", value="Jade",
        expected_version=1,
    )
    assert corrected["memory"]["version"] == 2

    packet = client.recall_context(read, "pearlmarker")
    current = packet["context_markdown"]
    assert "Jade" in current and "Coral" not in current
    ref = packet["citations"][0]["turn_id"]
    source = client.get_source_turn(read, ref)
    assert source["content"] == "pearlmarker uses Jade."
    print(current, source["content"], sep="\n")

    past = client.recall_context(
        read, "pearlmarker", query_mode="as_of", as_of=first["memory"]["valid_from"]
    )
    history = past["context_markdown"]
    assert "Coral" in history and "Jade" not in history
    print(history)
```

> [!IMPORTANT]
> **模式边界**：`local` 模式专注于写入、版本控制与检索，由你的应用或 Coding Agent 自行生成最终回答。`client.chat(...)` 和 `client.consolidate()` 仅供 `fake` / `openai` 服务端模式使用，在 `local` 模式下调用会返回 `503 local_mode_unsupported`。认知档的显式授权整理方式见 [七档预设与整理指南](docs/LOCAL_PRESETS.md)。

---

## 核心架构与渐进选型

### 三层权威主存 · 混合检索 · 硬安全护栏

MemWeave 将**不可变原话、FTS5 词法索引与可选 `sqlite-vec` 向量**收拢在同一个 SQLite 事务内，避免多组件同步漂移；所有检索结果在交付前都经过租户/任务隔离、淘汰源屏蔽、时点硬过滤与有界预算装配。

![MemWeave v0.10.0 本地优先双时态可审计记忆引擎架构](docs/assets/architecture_zh.png)

### 按需求与隐私边界选择检索路径

所有本地增强档位默认关闭（显式 opt-in），且均限定 `MEMWEAVE_MODE=local` + SQLite。从 `v0.10.0` 起，**MCP 服务端、Python 同步/异步 SDK 与 Codex Hook 同源展开 `MEMWEAVE_LOCAL_PRESET`**，省略参数即继承服务端预设上限：

| 你的真实需求 | `MEMWEAVE_LOCAL_PRESET` | 本地模型体积 | 数据外发与费用 |
| :--- | :--- | :---: | :--- |
| **精确查文件名、命令、工单号、报错标识** | 留空 或 `local-fast` | `0 MB` | **100% 本地离线**（SQLite FTS5 BM25，¥0 费用） |
| **换一种说法也要召回历史原话** | `local-hybrid` | `~135 MB` (E5) | 权重缓存就绪后 **100% 本地离线**（词法 + CPU 向量校准融合） |
| **长跨度多会话综合线索 / 双层认知** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **显式授权启用**：规划发问题、精选发候选片段、整理发授权窗口与旧事实 |

> [!TIP]
> **务实选型建议**：如果项目资料能直接放进上下文且前缀稳定可复用缓存，优先把全文作为同场基线；当上下文超窗、需要跨会话精准隔离旧决定或频繁改写前缀时，先从免费离线的空预设 / `local-hybrid` 起步，开启 `query-pro*` / `cognitive-*` 前先跑一次 `memweave doctor --json` 核对 `data_egress`。完整 7 档名称、离线模型缓存与 `V2 ↔ Compact` 区间游标说明见 [七档预设指南](docs/LOCAL_PRESETS.md)（`cognitive-offline` 仅在查询阶段离线）。

![七档预设数据外发边界与三端契约统一矩阵](docs/assets/presets_egress_zh.png)

---

## 连接你的编程助手

MemWeave 通过统一 MCP 协议与专用 Hook 附加到你现有的编程工作流，无需更换主力 IDE 或 Agent：

| 客户端 / 入口 | 集成方式 | 快速指南 |
| :--- | :--- | :--- |
| **Codex** | Windows 一键启动器（[Start MemWeave.cmd](<Start MemWeave.cmd>)）+ 项目隔离库 + Stop 断点续传 Hook + MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | 原生 MCP（HTTP / stdio）接入与项目记忆指令模板 | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | MCP 工具配置与跨会话任务回查规则 | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | 标准化插件包（已同步 `v0.10.0`） | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
| **WPS Comate** | MCP 工具接入配置 | [integrations/wps-comate/README.md](integrations/wps-comate/README.md) |

服务同时暴露 [MemWeave Studio](http://127.0.0.1:8000/)（离线白盒演示台）、[OpenAPI 文档](http://127.0.0.1:8000/docs) 与 `POST /mcp`；命令行 `memweave-mcp` 提供 stdio 传输。两条传输共享 **11 个工具**，兼容 MCP 协议日期版本 `2026-07-28`、`2025-11-25`、`2025-06-18`、`2025-03-26` 与 `2024-11-05`。

<details>
<summary><strong>展开查看全部 11 个 MCP 工具分组速查表</strong></summary>

| 分类 | 工具名称 | 职责 |
| :--- | :--- | :--- |
| **检索与装配** | `memweave_recall_context` | 按预算装配 L0–L3 上下文包（`context_markdown` + `citations`），自动屏蔽淘汰源 |
| | `memweave_search_memory` | 按 `current` / `as_of` / `history` 三种模式检索可见版本记忆 |
| | `memweave_search_turns` | 在同任务跨会话中检索逐字原始发言 |
| | `memweave_search_scenes` | 检索带 `source_turn_ids` 溯源的跨会话主题场景（MemScenes） |
| | `memweave_get_entity_dossiers` | 读取经活跃核验的实体档案，自动过滤过期画像 |
| | `memweave_analyze_context_relations` | 分析任务状态、版本演进链、实体档案、场景与两级冲突澄清 |
| **写入与版本锁** | `memweave_ingest_agent_event` | 逐字记录外部 Agent 事件并同步写入带版本锁的任务事实/决定 |
| | `memweave_get_task_state` | 读取当前任务状态及其乐观锁版本号 |
| | `memweave_update_task_state` | 携带 `expected_version` 与已有 `source_turn_id` 更新指定槽位 |
| **审计与回查** | `memweave_get_source_turn` | 跨会话逐字回查指定 `turn_id` 的原始发言 |
| | `memweave_get_task_history` | 读取任务或指定槽位的完整变更与拒绝审计轨迹 |

</details>

---

## 历史基准与真实成本账

> 以下均为 `v0.9` 系列冻结实验（`v0.10.0` 专注本地工程止血与回归，未重跑云端问答）。各实验组内采用同场阅读器与裁判，历史配置与当前预设有差异；完整方法、统计检验与已知局限见 [v0.9 基准报告](docs/BENCHMARKS_V09.md)。

### 1. LongMemEval-S 未见 50 题（10 万 Token 长历史）

| Base BM25（默认基线） | Offline（零查询 LLM） | Full（E5 双层认知） | QueryOnly-4800（¥0 写入） |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- `QueryOnly-4800` 在 43 道带逐轮强标的题目中召齐 **41/43** 完整证据（齐证与答对分别计数）。

> [!WARNING]
> **V09-Final 双集 100 题总体裁决：`FINAL_FAIL`**
> - 在 50 道 LongMemEval-S + 50 道 MemoryAgentBench 合计 100 题上，事前绑定的 `Full` 得 **59/100**（与 `QueryOnly` 59/100 持平）。`Full` 在 MAB 仅得 **16/50**（未达 35 题门槛，其中 23 道 ReDial 推荐题缺少 `entity2id.json` 名称映射仍保留在分母中），全场 **5 个空答** 超过上限 2。
> - **引文与时点独立分母**：`Full` 百题中有 16 题无引用；已给出的引用 ID **153/153** 全部可见（原库逐字匹配 **124/153**、交付原话层逐字匹配 **122/153**，可见性不等同于内容正确）。最长背景 4,558 个 `as_of` 时点 × 2 入口共 **9,116** 次检查，全轮双入口共 **15,486** 次，所测边界未来泄漏 **0** 次。

### 2. LoCoMo `conv-50` 100 道新题与前缀缓存成本反转

| 严格得分指标 | T0 全文 (23.6k tok) | T1 早期查询 | T4 Full-E5 | T5 BGE（¥0 写入） |
| :--- | :---: | :---: | :---: | :---: |
| **严格答对数 / 100** | `79` | `68` | `72` | **`74`** |
| **阅读输入相对全文** | 基准 | `−94.86%` | `−78.53%` | **`−78.98%`** |

- `T5` 相对 `T0` 的配对差与 95% 区间为 **`−5 [−13, +3] pp`**；单段对话结果不足以推断跨项目通用等效。
- **缓存会反转成本排序**：在百炼平台实测中，全文轨 `T0` 有 **98.87%** 阅读输入命中前缀缓存；按该场用量估算检索 + 回答，百题估费 `T5` 为 **`¥0.885`**、`T0` 为 **`¥0.233`**，前者为 **`3.80×`**（主因 `Listwise Selector` 占三条检索轨 LLM 费 **94.2%** 且缓存命中为 0）。反之，若固定已生成输出且假设输入全部未命中缓存（低复用或频繁改前缀场景），`T5` 估费上界 **`¥1.398`** 低于 `T0` 仅输入下界 **`¥2.358`**，成本排序反转。**阅读输入降幅不能直接等同于账单降幅。**

![分开呈现两次实验的正确数、总体失败与缓存成本反转](docs/assets/benchmarks_zh.png)

---

## 本地性能与部署边界

![本地 SQLite 引擎实测性能、19.9 秒零 Key 起步拆解与双后端边界](docs/assets/performance_zh.png)

| 维度 | 实测结果与明确边界 |
| :--- | :--- |
| **单机热查延迟** | CPU E5 混合检索 + 认知离线档，10k 原话热查 P95：Auto **`52.2 ms`**、MCP **`84.6 ms`**（各预热 10 次、测 80 次）；另一项独立 SQLite 合成库（3,600 活跃槽 / 2,100 历史版本）旧槽筛选 P95 **`43.8 ms`**（预热 8 次、测 60 次）。两项为不同单机负载，**不承诺并发 QPS SLA**。 |
| **3 分钟零 Key 实测** | 全新隔离目录（预置依赖，不含首次联网下载），完成 venv + editable 安装 + `memweave doctor` + 6 步冒烟 + 真实服务 SDK 启停共 **`19.934 s`**（≤ 180 s 门槛，0 外联）。 |
| **后端与安全边界** | `MEMWEAVE_MODE=local` 及 7 档预设限定 **SQLite**；**PostgreSQL 16 + `pgvector`** 通过 `fake` / `openai` 服务端模式使用。默认面向可信本机隔离库，勿暴露未鉴权端口；互不信任的多人共享部署前须补齐身份-作用域绑定与保留/清除策略（见 [SECURITY.md](SECURITY.md)）。 |
| **CI 与本地验收边界** | [公开 GitHub Actions](.github/workflows/ci.yml) 覆盖 Python 3.11–3.13 基础 SQLite/Qdrant、许可证/版本一致性及 Docker PostgreSQL 16 + `pgvector` 对等测试（含 57 项显式 `postgres` 用例）；含 ONNX + `sqlite-vec` 的 `local-embed` 扩展全量矩阵（`1,189` 通过、默认 BM25 `648/648` 逐字节一致）在本地隔离环境执行。 |

---

<div align="center">

[更新记录 (CHANGELOG)](CHANGELOG.md) · [贡献指南 (CONTRIBUTING)](CONTRIBUTING.md) · [安全报告 (SECURITY)](SECURITY.md) · [Apache-2.0 许可证 (LICENSE)](LICENSE)

</div>
