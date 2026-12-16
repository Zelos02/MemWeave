<div align="center">

# MemWeave

### 面向 Coding Agent 的本地优先决策记忆与原话溯源引擎

**跨会话找回最新更正 · 按历史时点 `as_of` 还原旧决定 · 沿 `[turn:<uuid>]` 逐字核对出处**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.11.0-2055a0.svg)](pyproject.toml)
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

在 MemWeave 仓库激活 **Python 3.11+** 虚拟环境，执行 `python -m pip install -e .`。默认项目模式使用 SQLite 和 BM25，普通 CPU 即可运行。离线安装见[贡献指南](CONTRIBUTING.md)。

### 1. 让 Codex ↔ Antigravity 共享项目记忆

切换到**业务项目根目录**，确保两端都能在 PATH 中找到 `memweave-mcp`。先预览，确认项目与配置后再执行第二行。

```sh
memweave init .
memweave init . --apply
```

第二行将项目目录固定到 `.codex/config.toml` 和 `.antigravity/mcp.json`，保留其他配置，遇到同名冲突会拒绝写入。按需将 JSON 导入 [Antigravity 的 MCP 设置](integrations/antigravity-plugin/README.md)，然后重载两端。生成的配置含本机路径，请留在本地。

若客户端从项目根目录启动，也可直接粘贴下面的配置。客户端会通过 stdio 运行 `memweave-mcp --project . --agent-id antigravity`。另一端把代理名换成 `codex` 或 `cursor` 即可。

```json
{
  "mcpServers": {
    "memweave": {"command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]}
  }
}
```

两端指向同一实际目录即可共享项目库。MemWeave 自动复用该项目已验证的本地服务，或直接打开 SQLite WAL，无需手动启动服务。试着在 Antigravity 记录一条构建决策，再让 Codex 找回原话。Windows 用户也可双击 [Start MemWeave.cmd](<Start MemWeave.cmd>) 启动 Codex 集成。

## 用 Python 核对一次更正

### 2. 三行嵌入本地记忆

在空目录运行前三行，即可查询独立的演示库。运行[完整示例](tests/test_readme_examples_contract.py)，可以跨会话追踪 **Coral → Jade**。重复运行时，同一事件 ID 会复用已有记录。这里由调用方模拟 `src/build.py` 发生变化，`needs_reverify` 提醒你回查证据，当前决定仍是 Jade。

```python
from memweave import MemWeaveClient
with MemWeaveClient.local("pearl-demo.sqlite3") as client:
    print(client.recall_context(client.default_scope, "pearlmarker")["context_markdown"])

    write = client.default_scope
    read = dict(write, session_id="build")
    decision = dict(memory_type="decision", slot_key="pearl_build",
                    code_anchors={"paths": ["src/build.py"]})
    first = client.ingest_agent_event(
        write, "pearlmarker uses Coral.", **decision, value="Coral",
        source_type="human_confirmed", external_event_id="pearl-coral",
    )
    corrected = client.ingest_agent_event(
        write, "pearlmarker uses Jade.", **decision, value="Jade", expected_version=1,
        source_type="assistant_checkpoint", external_event_id="pearl-jade",
    )
    assert corrected["memory"]["version"] == 2

    packet = client.recall_context(read, "pearlmarker", changed_paths=["src/build.py"])
    current = packet["context_markdown"]
    assert "Jade" in current and "Coral" not in current
    assert packet["needs_reverify"] and "path_changed:src/build.py" in packet["reasons"]
    source = client.get_source_turn(read, packet["citations"][0]["turn_id"])
    assert source["content"] == "pearlmarker uses Jade."
    print(current, source["source_type"], source["code_anchors"], sep="\n")

    past = client.recall_context(
        read, "pearlmarker", query_mode="as_of", as_of=first["memory"]["valid_from"]
    )
    history = past["context_markdown"]
    assert "Coral" in history and "Jade" not in history
    print(history)
```

离开 `with` 时会关闭本地库。示例不监听 HTTP 端口。`source_type` 记录调用方声明的来源，采纳决策前可按引用核对原话。

### 3. 在终端核对项目决策

项目写入决策后，在项目根目录运行两条只读命令。

```sh
memweave decisions --project . --verify
memweave doctor
```

用 `--slot pearl_build` 筛选，或用 `--json` 输出结构化结果。`OK` 表示已完成的检查通过，`NEEDS_REVERIFY` 会列出复核原因，`UNKNOWN` 表示证据不足。`memweave doctor --json` 可查配置来源与外发范围。回到 MemWeave 仓库运行 `python -B scripts/smoke_local.py --summary`，约 30 秒即可离线验货。

<details>
<summary>展开查看临时库的六步冒烟结果</summary>

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

</details>

### 4. 在浏览器里体验 Studio

在干净目录执行 `memweave`，访问 [MemWeave Studio](http://127.0.0.1:8000/)。默认配置使用 `fake` 演示模式，项目库保持独立。

<details>
<summary>多个进程共用本机 HTTP 服务</summary>

在干净目录中按所用终端选择一组命令，只监听本机回环地址。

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

其他进程用 `MemWeaveClient("http://127.0.0.1:8000")` 连接。`local` 模式下由应用生成回答，聊天和整理请求会返回 `503 local_mode_unsupported`。支持的模式见[预设指南](docs/LOCAL_PRESETS.md)。

</details>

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
| **Antigravity** | 插件 `v0.11.0` · `memweave init` 项目级 stdio 接入，共享决策与原话 | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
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

> 以下盲测数据来自 `v0.9` 系列冻结实验。`v0.10.0` 和 `v0.11.0` 均未重跑云端问答。各实验组内采用同一阅读器与裁判，历史配置与当前预设有差异。完整方法、统计区间与已知局限见 [v0.9 基准报告](docs/BENCHMARKS_V09.md)。

### 1. LongMemEval-S 未见 50 题（10 万 Token 长历史）

| Base BM25（默认基线） | Offline（零查询 LLM） | Full（E5 双层认知） | QueryOnly-4800（¥0 写入） |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- `QueryOnly-4800` 在 43 道带逐轮强标的题目中召齐 **41/43** 完整证据（齐证与答对分别计数；完整双集裁决、引文与时点审计明细见 [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)）。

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
| **3 分钟零 Key 实测** | `v0.10.0` 在全新隔离目录（预置依赖，不含首次联网下载），完成 venv + editable 安装 + `memweave doctor` + 6 步冒烟 + 真实服务 SDK 启停共 **`19.934 s`**（≤ 180 s 门槛，0 外联）。 |
| **后端与安全边界** | `MEMWEAVE_MODE=local` 及 7 档预设限定 **SQLite**；**PostgreSQL 16 + `pgvector`** 通过 `fake` / `openai` 服务端模式使用。默认面向可信本机隔离库，勿暴露未鉴权端口；互不信任的多人共享部署前须补齐身份-作用域绑定与保留/清除策略（见 [SECURITY.md](SECURITY.md)）。 |
| **CI 与本地验收边界** | [公开 GitHub Actions](.github/workflows/ci.yml) 覆盖 Python 3.11–3.13 基础 SQLite/Qdrant、许可证与版本校验、Docker PostgreSQL 16 + `pgvector` 对等测试。`v0.11.0` M1 本地验收中，`local-embed` 扩展与 Docker PG16 全量矩阵各通过 `1,234/1,234` 项，均含 61 项显式 `postgres` 用例。默认 BM25 `648/648` 包与基线逐字节一致。 |

---

<div align="center">

[更新记录 (CHANGELOG)](CHANGELOG.md) · [贡献指南 (CONTRIBUTING)](CONTRIBUTING.md) · [安全报告 (SECURITY)](SECURITY.md) · [Apache-2.0 许可证 (LICENSE)](LICENSE)

</div>
