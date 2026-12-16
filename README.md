# MemWeave

**Coding Agent 的本地决策记录。跨会话找回最新更正，按时间还原旧决定，逐字核对出处。**

项目把构建方案从 **Coral 改成 Jade**。下次打开任务，Agent 应该拿到 Jade。查上周的决定，`as_of` 应该只返回 Coral。两次查询都能沿引用回到当时的原话。

**简体中文** · [English](README_EN.md)

[![v0.10.0](https://img.shields.io/badge/version-0.10.0-2055a0.svg)](pyproject.toml)
[![Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

![Coral → Jade 决策更正、并发拦截与时空回溯流程](docs/assets/workflow_correction_zh.png)

## 3 分钟零 Key 起步

在仓库根目录，使用干净的 Python 3.11+ 虚拟环境。基础演示只用 CPU 和 SQLite，无需模型、Docker 或云服务。离线安装先备好依赖与构建工具，见[贡献指南](CONTRIBUTING.md)。

```sh
python -m pip install -e .
python -B scripts/smoke_local.py --summary
memweave doctor
```

- 演示在临时目录写入 v1、按版本更正为 v2，拒绝过期写入，验证四个并发写入只有一个成功。冷重启后，它从新会话找回 Jade、核对 `[turn:…]`，再从初始时点还原 Coral。成功时最后一行显示 `external_requests=0` 与 `guard_violations=0`。去掉 `--summary` 可取得 JSON。
- `memweave doctor` 只读检查当前配置，`--json` 可查看预设来源、预算、模型外发范围与库计数。未设置模式时显示 `fake` 演示模式。上一步的隔离演示自行启用 `local`，不会修改你的配置。

## 用 Python 核对一次更正

在不含个人配置的空目录启动本地服务。以下两种终端命令任选一种，服务仅监听本机。示例数据库会保留在该目录。

```sh
# Bash
MEMWEAVE_MODE=local MEMWEAVE_SQLITE_PATH=pearl-demo.sqlite3 memweave --host 127.0.0.1 --port 8000
```

```powershell
$env:MEMWEAVE_MODE = "local"
$env:MEMWEAVE_SQLITE_PATH = "pearl-demo.sqlite3"
memweave --host 127.0.0.1 --port 8000
```

在另一个终端用同一虚拟环境运行以下代码。每次生成独立任务，两个会话共享这项任务的历史。`expected_version=1` 表示只有当前仍是 v1 才能更正。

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

`local` 负责写入和检索，应用自行生成回答。`client.chat(...)` 和 `client.consolidate()` 仅供 `fake` / `openai` 服务端使用，在 `local` 下会收到 `503 local_mode_unsupported`。认知预设的授权整理入口见[整理说明](docs/LOCAL_PRESETS.md)。

## 选一条检索路径

| 需要什么 | `MEMWEAVE_LOCAL_PRESET` | 数据和成本 |
|---|---|---|
| 精确查找文件名、命令和工单号 | 留空或 `local-fast` | SQLite FTS5 BM25，完全离线 |
| 换一种说法也能找到原话 | `local-hybrid` | 本地 E5 与词法融合，缓存就绪后离线 |
| 跨会话综合线索 | `query-pro*` / `cognitive-*` | 先授权。规划会提交问题，精选会提交候选片段，整理可提交历史窗口和旧事实 |

星号代表系列。[七档选型、覆盖顺序与模型缓存](docs/LOCAL_PRESETS.md)列出实际预设名、E5 约 135 MB 和 BGE-M3 约 585 MB 的准备方式。`cognitive-offline` 仅在查询阶段离线。所有本地预设限定 SQLite。

![MemWeave v0.10.0 本地优先双时态可审计记忆引擎架构](docs/assets/architecture_zh.png)

![七档预设数据外发边界与三端契约统一矩阵](docs/assets/presets_egress_zh.png)

## 连接工具

[Codex](integrations/codex/README.md) · [Claude Code](integrations/claude-code/README.md) · [Cursor](integrations/cursor/README.md) · [Antigravity](integrations/antigravity-plugin/README.md) · [WPS Comate](integrations/wps-comate/README.md)

Windows 用户可从 [Start MemWeave.cmd](<Start MemWeave.cmd>) 启动。服务提供 [Studio](http://127.0.0.1:8000/)、[OpenAPI](http://127.0.0.1:8000/docs) 和 `POST /mcp`。`memweave-mcp` 使用 stdio。两个传输共用 11 个工具，支持协议日期 `2026-07-28`、`2025-11-25`、`2025-06-18`、`2025-03-26`、`2024-11-05`。用 `memweave_recall_context` 查证据，用 `memweave_get_source_turn` 核对引文。

## 历史基准与适用范围

以下是 v0.9 系列冻结实验。v0.10.0 做了本地工程回归，未重跑云端问答。各轨使用同场阅读器与裁判，历史配置和今天的预设有差异。[完整方法、裁决与已知限制](docs/BENCHMARKS_V09.md)

### LongMemEval-S 未见 50 题

| Base BM25 | Offline | Full | QueryOnly-4800 |
|---:|---:|---:|---:|
| 15/50 | 41/50 | 43/50 | 44/50 |

QueryOnly-4800 在 43 道有强标注的题中有 41 道召齐证据（41/43）。齐证与答对分别计数。

### V09-Final 双集 100 题

**FINAL_FAIL**。50 道 LongMemEval-S 加 50 道 MemoryAgentBench。事前绑定的 Full 得 59/100，与 QueryOnly 59/100 持平。Full 在 MAB 仅 16/50，未到 35 题门槛，全场 5 个空答超过上限 2。23 道 ReDial 推荐题缺少 `entity2id.json` 名称映射，仍计入分母。

### 引用和时点审计

- Full 百题中有 16 题没有引用。已给出的引用 ID 有 153/153 可见，其中 124/153 在原库逐字匹配，122/153 在交付原话层逐字匹配。可见性不能证明内容正确。
- 最长背景的 4,558 个 `as_of` 时点 × 2 入口共 9,116 次检查。全轮双入口共 15,486 次，所测边界未来泄漏 0 次。

### LoCoMo 单段 conv-50 的 100 道新题

| 严格得分 | T0 全文 | T1 早期查询 | T4 Full-E5 | T5 BGE |
|---|---:|---:|---:|---:|
| 正确数 | 79 | 68 | 72 | 74 |
| 阅读输入相对全文 | 基准 | −94.86% | −78.53% | −78.98% |

T5 相对 T0 的配对差和 95% 区间为 **−5 [−13, +3] pp**。单段结果不足以推断跨项目等效。

**缓存会改变成本排序。** 百炼全文轨有超过 98% 的阅读输入命中前缀缓存（98.87%）。按该场用量估算检索加回答，T5 百题 ¥0.885，T0 ¥0.233，前者为 **3.80×**。三条检索轨合计的检索 LLM 费中，Listwise Selector 占 94.2%，缓存命中 0。固定输出，若输入全部未命中，T5 估费上界 ¥1.398 低于 T0 仅输入下界 ¥2.358。阅读输入降幅不能直接换算为账单降幅。

![分开呈现两次实验的正确数、总体失败与缓存成本反转](docs/assets/benchmarks_zh.png)

## 运行边界与验收

- 单机 CPU、E5 混合检索、认知离线档，10k 原话热查 P95 为 Auto **52.2 ms**、MCP **84.6 ms**（各预热 10 次、测 80 次）。另一项 SQLite 合成库测试中，3,600 个活跃槽、2,100 个历史版本的旧槽筛选 P95 为 **43.8 ms**（预热 8 次、测 60 次）。两项工作负载不同，未测并发吞吐 SLA。
- `MEMWEAVE_MODE=local` 限定 SQLite。PostgreSQL 16 + `pgvector` 走 `fake` / `openai` 服务端模式。请使用受信任的隔离库，避免把未鉴权端口暴露给其他用户。共享部署前先做身份与作用域绑定，明确保留和清除策略。
- [公开 CI](.github/workflows/ci.yml) 覆盖 Python 3.11–3.13 基础 SQLite/Qdrant 和 Docker PostgreSQL 16 + `pgvector` 对等测试（57 项显式 `postgres` 用例）。含 ONNX 和 `sqlite-vec` 的 `local-embed` 全量矩阵在本地隔离环境执行。

![本地 SQLite 引擎实测性能、19.9 秒零 Key 起步拆解与双后端边界](docs/assets/performance_zh.png)

[更新记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全报告](SECURITY.md) · [Apache-2.0](LICENSE)
