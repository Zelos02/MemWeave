<div align="center">

# MemWeave

### 面向 Coding Agent 的本地优先决策记忆与原话溯源引擎

**跨端共享项目决策 · 代码变动自动标 `NEEDS_REVERIFY` · `as_of` 还原旧决定 · `[turn:<uuid>]` 逐字核对**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.11.1-2055a0.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[核心价值](#为什么是-memweave) · [3 分钟零 Key 起步](#3-分钟零-key-起步) · [架构与隐私外发](#核心架构与渐进选型) · [工具生态](#连接你的编程助手) · [基准与真实成本](#历史基准与真实成本账) · [性能与边界](#本地性能与部署边界)

</div>

> 昨天你在 Antigravity 里把构建目标从 **`Coral`** 改成了 **`Jade`** 并锚定了 `src/build.py`。今天切到 Codex 开新会话，助手应当只拿回 **`Jade`**（如果 `src/build.py` 后来又改过，自动提示 `NEEDS_REVERIFY`）；复盘上周为何那样选时，`as_of` 应当精准还原 **`Coral`**，且两次结果都能一键直溯原始发言。

![Coral → Jade 决策更正、并发拦截与时空回溯流程](docs/assets/workflow_correction_zh.png)

---

## 为什么是 MemWeave

普通聊天摘要与简单向量 RAG 放在软件工程长周期协作里，最容易踩四个坑。MemWeave 从数据库约束出发，把它们做成可验证的工程原语：

| 工程痛点 | 普通记忆 / 摘要常见失误 | MemWeave 的可验证机制 |
| :--- | :--- | :--- |
| **旧决定污染新会话** | 语义检索把已废弃方案一并召回，助手照着过期约束改代码 | 显式槽位版本链（`ADD / UPDATE / RETRACT`）+ 淘汰源自动屏蔽，`current` 只交付当前有效值；部分断言过期时按槽位标出冲突 |
| **代码改了，记忆却过时** | 决策与代码脱节，旧约束在文件重构后仍被当成真理 | 决策可锚定 `commit_sha` 与相对路径，文件变更时确定性标出 `NEEDS_REVERIFY` 并保留原话可查（服务端 0 子进程） |
| **无法追溯“当时谁这么定”** | 压缩摘要丢掉原话、来源身份与生效边界，改错后无从复盘 | 原话表 `turns` 只追加不改写，区分 `human_confirmed` / `assistant_checkpoint` 等来源，`[turn:<uuid>]` 支持 `get_source_turn` 与 `as_of` 回查 |
| **并发覆盖与隐私黑盒** | 多代理并发写互相覆盖，或装完暗中传数据、烧 LLM 账单 | `expected_version` 乐观锁 + `external_event_id` 事务幂等；默认 100% 离线 SQLite BM25，用 `memweave doctor --json` 先查外发再授权 |

---

## 3 分钟零 Key 起步

> **第一次用只看前 3 节（方式 0 / 1 / 2）就够了**：完全不用写代码、不用手动启服务、也不用折腾环境变量 `PATH`。想用 Python 嵌入或终端巡检再往下看「进阶」。

### 方式 0 · 最懒安装法：把这句话复制发给你的 AI 帮你装

在你要接入记忆的**项目文件夹**里打开 Codex、Antigravity 或 Cursor，点击下方代码块右上角 **复制**，直接发给 AI 即可全自动完成安装与校验：

```text
请帮我给当前项目接入本地离线记忆引擎 MemWeave：
1. 先问我平时用哪些助手（Codex / Antigravity / Cursor）。
2. 在可信的 MemWeave 源码目录用独立的 Python 3.11+ 虚拟环境安装，不改当前项目依赖，不读写 `.env`，不配置云端密钥。
3. 回到当前项目，用刚装的 `memweave init .` 加上选定的 `--clients` 预览，告诉我会写哪些文件，等我确认后再加 `--apply`；遇到同名冲突请停下。
4. 用干净临时目录和 local 模式运行 `memweave doctor --json`，确认 `data_egress.offline_only` 为 `true`。
5. 最后告诉我如何重载助手、试用下面三句话，且不要把含本机路径的配置提交到 Git。
```

### 方式 1 · 自己动手：一行命令启动 1-2-3 傻瓜向导

准备好 **Python 3.11+**，在下载/克隆的 **MemWeave 源码目录**打开终端，按系统复制一行运行：

**Windows PowerShell**

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

**macOS / Linux**

```sh
bash scripts/install.sh
```

脚本会自动创建或复用独立的 `.venv`、装好包并直接启动交互式向导 **`memweave setup`**（离线安装先按 [贡献指南](CONTRIBUTING.md) 备好 `wheelhouse/`；装完后请保留该源码目录与 `.venv`）：

1. **选项目目录**：输入要记住决策的业务项目路径（直接回车默认当前目录）。
2. **选 AI 助手**：输 `1` 接入 **Codex ↔ Antigravity** 双端共享，`4` 仅接入 **Cursor**，`5` 三端全接。
3. **预览并自动验货**：核对文件清单后输入 `y` 确认。向导会先在临时目录验证离线配置与真实 MCP 启动，再写入本机绝对可执行路径——**IDE 无需配置 `PATH`，也无需另开终端启服务**。

> [!TIP]
> 写入完成后重载你的编辑器并启用 MemWeave（若使用 Antigravity，按需将 `.antigravity/mcp.json` 导入 [Antigravity MCP 设置](integrations/antigravity-plugin/README.md)）。接着直接用下面的 3 句人话验证是否已连上你的项目库。

### 方式 2 · 装完立刻试这 3 句人话（亲眼看效果）

打开接入好的 AI 助手，在同一项目里按顺序发这 3 句话（**记下第 1 句返回的生效时间，第 3 句请新开一个会话**，或切到另一个已接入的助手测试跨端共享）：

1. “请用 MemWeave 记住，演示项目的构建目标是 Coral。把这条决定的生效时间告诉我。” *(会话 1 · 写入 v1)*
2. “把刚才那条构建目标更正为 Jade，保留旧版本。” *(会话 1 · 更正为 v2)*
3. “用 MemWeave 查现在的构建目标，再用 `as_of` 回到第一版生效时。两次分别是什么？请附上原话。” *(新开会话 2 · 跨会话核验)*

**预期结果**：当前值返回 **`Jade`**，历史时点还原 **`Coral`**，且两边都能附上原始发言记录。如果助手提示找不到工具，先确认它打开的是同一个项目目录，并检查 MCP 设置里 MemWeave 已开启。

---

### 进阶 · 手动命令行接入与便携配置

如果你更习惯手工敲命令，先激活 MemWeave 的 `.venv` 并切到业务项目根目录（第一行只预览，确认无误再执行第二行）：

```sh
memweave init .
memweave init . --apply
```

- **按需指定客户端与自动化**：单接 Cursor 加 `--clients cursor`；脚本或 AI 自动化可先运行 `memweave setup --project . --clients codex,antigravity,cursor --json` 预览，确认后加 `--apply` 或 `--yes`（非交互输入默认只预览，保留已有其他 MCP 服务，遇同名冲突拒绝覆盖；含本机路径的配置勿提交 Git，可加进 `.git/info/exclude`）。
- **便携模式与 5 行模板**：若你的 IDE 已能在全局 `PATH` 中找到 `memweave-mcp`，可加 `--portable` 保留裸命令名；若客户端从项目根目录启动，也可直接粘贴下面 5 行配置运行 `memweave-mcp --project . --agent-id antigravity`（另一端换成 `codex` 或 `cursor`）：

```json
{
  "mcpServers": {
    "memweave": {"command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]}
  }
}
```

> [!NOTE]
> **零手动启服务原理**：只要两端指向同一个实际项目目录，就自动共享同一份隔离项目库。`memweave-mcp --project .` 会优先复用该项目已验证的本地守护服务，否则直接以 SQLite WAL 模式打开同一数据库，随客户端启停。Windows 用户也可直接双击 [Start MemWeave.cmd](<Start MemWeave.cmd>) 启动 Codex 集成。

### 进阶 · 三行嵌入式 Python 本地记忆（零 HTTP 端口）

开发自己的 Agent 或自动化脚本时，无需另开终端起 FastAPI 服务——在空目录运行前 3 行即可直接查询本地库；运行下面这段完整示例（已在 [契约测试](tests/test_readme_examples_contract.py) 中断网实跑），即可一次体验 **Coral → Jade 更正、事件幂等重放、`src/build.py` 改动触发 `needs_reverify`、`get_source_turn` 原话核对与 `as_of` 历史还原**：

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

> 离开 `with` 语句块会自动释放本地连接，全程不监听 HTTP 端口。`source_type` 记录调用方声明的来源角色，采纳决策前可随时沿引用核对原始发言。

### 进阶 · 在终端核对项目决策与配置安全

随时在项目根目录运行两条纯只读命令，一眼看清 AI 记了什么、哪些因代码改动需要重验、以及当前是否会有数据外发：

```sh
memweave decisions --project . --verify
memweave doctor
```

- **决策核验状态**：`OK`（已完成的锚点检查通过）· `NEEDS_REVERIFY`（列出具体变动原因，如 `path_changed` / `file_missing` / `commit_moved`）· `UNKNOWN`（缺少足够 Git/哈希证据，不冒充通过）。支持 `--slot pearl_build` 筛选与 `--json` 输出。
- **配置安检与 30 秒离线验货**：`memweave doctor --json` 逐项展示 15 项配置来源、本地缓存状态与 `data_egress` 外发清单；回到 MemWeave 仓库运行 `python -B scripts/smoke_local.py --summary` 可在独立临时目录 30 秒内完成全链路验货。

<details>
<summary><strong>展开查看 <code>smoke_local.py --summary</code> 六步离线验货输出（0 外联、0 写用户库）</strong></summary>

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

</details>

### 进阶 · 在浏览器里体验 MemWeave Studio

在干净目录运行 `memweave` 并打开 [MemWeave Studio](http://127.0.0.1:8000/) 即可零配置可视化试玩（默认进入 `fake` 演示模式，与你的项目隔离库互不干扰）。

<details>
<summary><strong>进阶：多进程共享独立本机 HTTP 服务</strong></summary>

在干净目录启动仅监听回环地址的本地服务：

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

其他进程通过 `MemWeaveClient("http://127.0.0.1:8000")` 连接。`local` 模式下由应用自行生成回答，聊天与在线整理接口会返回 `503 local_mode_unsupported`；支持的运行模式与整理入口见 [七档预设指南](docs/LOCAL_PRESETS.md)。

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
| **Antigravity** | 插件 `v0.11.1` · `memweave init` 项目级 stdio 接入，共享决策与原话 | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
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

> 以下盲测数据来自 `v0.9` 系列冻结实验。`v0.10.0` 至 `v0.11.1` 均未重跑云端问答。各实验组内采用同一阅读器与裁判，历史配置与当前预设有差异。完整方法、统计区间与已知局限见 [v0.9 基准报告](docs/BENCHMARKS_V09.md)。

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
