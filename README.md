<div align="center">

# MemWeave

### 给 AI 装一块靠谱的本地硬盘：写代码不翻旧账，长对话不瞎编

**跨 IDE 共享项目决策 · 代码一改自动标 `NEEDS_REVERIFY` · 每条结论直溯原话 `[turn:<uuid>]` · 真库只读白盒控制台 `memweave studio`**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-1.0.1-2055a0.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/memweave-ai.svg)](https://pypi.org/project/memweave-ai/)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[两个真实痛点](#你一定遇到过这两个瞬间) · [路线 A：编程助手](#路线-a--给编程助手加项目记忆) · [路线 B：聊天与个人 Agent](#路线-b--给聊天与个人-agent-加长对话记忆) · [档位与隐私](#核心架构与隐私边界) · [实测数据与真相](#历史基准与真实成本账) · [v1.0 稳定性契约](docs/API_STABILITY_ZH.md) · [升级指南](docs/UPGRADING_ZH.md)

</div>

---

## 你一定遇到过这两个瞬间

> **场景 1 · 周二改完方案，周三被旧方案背刺**
> 昨天你在 Antigravity 里把构建目标从 **`Coral`** 改成了 **`Jade`**，顺手改了 `src/build.py`。今天切到 Codex 开新会话，助手一搜普通记忆库，把上周作废的 **`Coral`** 又翻出来照着改代码——直到报错你才发现它压根不知道方案早变了。
>
> **场景 2 · 聊到第 80 轮，AI 开始一本正经胡编**
> 你给聊天机器人或个人 Agent 接了摘要记忆。聊了几周后，它自信满满地引用一条“你之前说过”的结论，可你既查不到当时到底谁说的，也没法退回上周看看当时的上下文。

**MemWeave 做的事很朴素**：把记忆从“模糊摘要”变成**可核对的本地账本**（单文件 SQLite，也支持 PostgreSQL 16 + `pgvector`）——用版本链管决策，用只追加原话表留证据，代码一动自动标 `NEEDS_REVERIFY`，装好就能离线跑（**¥0 API 费、数据 0 外发**）。

| 你想用在哪条赛道？ | 一行起步 | 立刻得到 |
| :--- | :--- | :--- |
| **路线 A · AI 编程助手**<br>Codex · Antigravity · Cursor · Claude Code · VS Code · OpenCode · Gemini CLI · WorkBuddy | `uv tool install "memweave-ai[local-embed]"` | **[3 分钟接入编程助手 ↓](#路线-a--给编程助手加项目记忆)**<br>多端共享决策 · Git 活 ADR 同步 · 自动闭环与失鲜提醒 |
| **路线 B · 聊天机器人 / 个人 Agent**<br>长对话应用 · Python SDK · [4 份离线示例](examples/README.md) · Studio | `pip install "memweave-ai[local-embed]"` | **[3 分钟接入聊天与 Agent ↓](#路线-b--给聊天与个人-agent-加长对话记忆)**<br>3 行嵌入 SQLite · 原话防幻觉 · `as_of` 时光回放 |

![Coral → Jade 决策更正、并发拦截与时空回溯流程](docs/assets/workflow_correction_zh.png)

<details>
<summary><strong>📸 展开预览 <code>memweave studio</code> 单仓与多仓工作台实拍（默认只读 · 四页签 · 多仓总览与跨仓搜索 · 支持中/英）</strong></summary>

> 在已接入项目根目录运行一行 `memweave studio` 打开单仓工作台，或运行 `memweave studio --all` / `--projects DIR1 DIR2` 打开严格物理只读的**多仓全局工作台**（纯离线静态前端，仅监听 `127.0.0.1`，与活跃 IDE 零写锁冲突；需要单仓浏览器内复核/更正/撤回时可显式加 `--project . --allow-write`）。

**① 多仓全局总览与故障隔离看板（`v0.15.0` · `memweave studio --all`）**：在一个本地控制台同时巡检多个仓库的活跃决策、`需要复核` 代码失鲜数、`.memweave/decisions.lock.json` 同步差异与单仓缺库容错状态，顶栏一键切换进入任一项目或执行跨仓聚合搜索（严格保持各项目记忆物理隔离）。

![多仓全局工作台总览与故障隔离看板](docs/assets/studio_workspace_zh.png)

**② 编程决策、代码失鲜与 Git 团队清单看板**：红/绿/灰状态灯一眼看清 `需要复核`（精确标出 `path_changed:src/build.py`）、`核验通过` 与 `证据不足`，顶部折叠展示 `.memweave/decisions.lock.json` 团队比对条，支持一键复制核验提示词或受控治理。

![编程决策与代码失鲜看板](docs/assets/studio_decisions_zh.png)

**③ 槽位版本演化链、受控治理与并发拦截抽屉**：`v1 (Coral) → v2 (Jade)` 完整演进、被乐观锁拦下的 `REJECTED_STALE` 审计记录与治理操作抽屉一目了然，点击引用直溯原话。

![版本演化链与并发拦截抽屉](docs/assets/studio_versions_zh.png)

**④ 隐私体检、跨会话搜索与一键脱敏导出**：`data_egress` 零外发明码展示，支持跨会话全局检索与一键下载正向字段白名单脱敏的 Markdown / JSON 审计报告。

![隐私体检与一键脱敏导出](docs/assets/studio_privacy_zh.png)

</details>

---

### 没装 vs 装了：一眼看清差别

| 常见翻车现场 | 普通摘要 / 简单 RAG | MemWeave（数据库级硬保障） |
| :--- | :--- | :--- |
| **改过主意，AI 总翻旧账** | 语义检索把已废弃方案一并召回，污染新会话 | 显式版本链（`ADD / UPDATE / RETRACT`）+ 淘汰源屏蔽，`current` 只给最新有效值 |
| **代码改了，记忆却过时** | 记忆与代码脱节，重构后仍照旧约束写代码 | 决策锚定 `commit_sha` 与相对路径，文件变动确定性标 `NEEDS_REVERIFY`（服务端 0 Git 子进程） |
| **聊久了张口胡编无从查证** | 压缩摘要丢掉原话、说话人与生效时间 | 原话表 `turns` 只追加不改写，区分 `human_confirmed` / `assistant_checkpoint`，`[turn:<uuid>]` 直溯原话、`as_of` 回到过去 |
| **多端互踩 + 怕数据偷传云端** | 多助手并发互相覆盖，外发范围黑盒 | `expected_version` 乐观锁 + `external_event_id` 幂等；默认纯离线，`data_egress` 明码标示外发 |

---

## 路线 A · 给编程助手加项目记忆

> **首次上手只看「方式 0 / 1 / 2」**：免克隆源码、免 API Key、免另开后台终端。向导默认配好离线语义检索 **`local-hybrid`**（BM25 + 本地 CPU E5，缓存后 **¥0 费用、0 外发**），也可随时切回零模型 `local-fast`。

### 方式 0 · 最懒法：把这段话复制发给你的 AI 帮你装

在要接入记忆的**项目目录**里打开 Codex、Antigravity 或 Cursor，直接发给它：

```text
请帮我给当前项目接入本地离线记忆引擎 MemWeave：
1. 先问我平时用哪些助手（Codex / Antigravity / Cursor）。
2. 请先核对分发名 memweave-ai。使用 Python 3.11+，优先用 uv tool install "memweave-ai[local-embed]"，或在独立虚拟环境中用 pip install "memweave-ai[local-embed]"。无需克隆，不改当前项目依赖，不读写 .env，不配置云端密钥。若包尚不可用，停下来和我确认源码安装方案。
3. 先用 memweave model status 检查 E5。缺少模型时，先征求我对约 135 MB 下载的许可。校验通过选 local-hybrid，否则选 local-fast。
4. 回到当前项目，用 memweave init . 加上选定的 --clients 和 --preset 预览，解释 data_egress 和要写的文件。等我确认后才加 --apply，同名冲突时停下。
5. 在干净临时目录用相同的 local 模式和预设运行 memweave doctor --json，确认 data_egress.offline_only 为 true。告诉我如何重载助手和验证三句提示词，含本机路径的配置不要提交到 Git。
```

### 方式 1 · 自己动手：三条命令免克隆上线

准备好 **Python 3.11+** 和 `uv`，直接在**你的项目目录**里依次跑这 3 行（离线或源码开发可展开下方折叠）：

```sh
uv tool install "memweave-ai[local-embed]"
memweave model download e5
memweave setup --project .
```

1. **安装工具**：PyPI 包名是 **`memweave-ai`**（装完命令与 Python 导入仍叫 `memweave`）。改用 pip 时在独立虚拟环境跑 `pip install "memweave-ai[local-embed]"`；找不到命令跑一次 `uv tool update-shell` 并重开终端。
2. **可选下模型**：第 2 行征求同意后下载约 **135 MB** 的 E5 并校验 SHA-256；想跳过模型直接用纯关键词，跳过这行或加 `--preset local-fast`。
3. **先看预览再写入**：第 3 行只预览不改文件。核对 `data_egress` 后跑 `memweave setup --project . --apply` 接入 **Codex ↔ Antigravity**（单接 **Cursor** / **Claude Code** / **WorkBuddy** / **DeepSeek Harness** 只需加 `--clients cursor`、`claude-code`、`workbuddy` 或 `deepseek-harness`；加 `--with-automation` 一步同步生成独立规则文件与免端口 `SessionStart`/`Stop` Hooks），重载 IDE 并启用 MemWeave。

> **免安装临时跑一把？** 让客户端在项目目录执行 `uvx --from memweave-ai memweave-mcp --project .`（BM25），或已缓存 E5 时执行 `uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid`（需 IDE 的 `PATH` 能找到 `uvx`）。

<details>
<summary><strong>展开：离线环境 / 从源码目录一键安装（PowerShell / Shell）</strong></summary>

在克隆好的 **MemWeave 源码目录**打开终端，按系统跑一行：

```powershell
# Windows PowerShell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

```sh
# macOS / Linux
bash scripts/install.sh
```

脚本会在源码目录维护独立 `.venv` 并默认安装 `.[local-embed]`；加 `-FastOnly` 或 `--fast-only` 跳过向量扩展与模型下载。缺少 E5 时先询问再依次尝试 GitHub `models-v1` → Hugging Face 并校验 SHA-256，失败或拒绝自动回退 `local-fast`。离线环境可按 [贡献指南](CONTRIBUTING.md) 准备 `wheelhouse/` 并配合 `-ModelDir` / `--model-dir` 使用。非交互模式下 `-Yes` / `--yes` 仅授权模型下载，写入配置需另加 `-Apply` / `--apply`。

</details>

> [!TIP]
> 重载编辑器并开启 MemWeave（Antigravity 用户可按需将 `.antigravity/mcp.json` 导入 [Antigravity MCP 设置](integrations/antigravity-plugin/README.md)），然后直接发下面 3 句人话验效！

### 方式 2 · 发这 3 句人话，30 秒亲眼看效果

在同一项目里按顺序发给助手（**记下第 1 句返回的生效时间，第 3 句请新开一个会话**，或切到另一个已接入的助手验证跨端共享）：

1. “请用 MemWeave 记住，演示项目的构建目标是 Coral。把这条决定的生效时间告诉我。” *(会话 1 · 写入 v1)*
2. “把刚才那条构建目标更正为 Jade，保留旧版本。” *(会话 1 · 更正为 v2)*
3. “用 MemWeave 查现在的构建目标，再用 `as_of` 回到第一版生效时。两次分别是什么？请附上原话。” *(新开会话 2 · 跨会话核验)*

**你会亲眼看到**：当前值干干净净返回 **`Jade`**，历史时点精准还原 **`Coral`**，两边都带原始发言出处。接着在终端跑一行 `memweave studio`，就能在浏览器里直接看到这两条版本链！

### 日常高频命令速查

| 你想做什么 | 一行命令 |
| :--- | :--- |
| 在浏览器打开真库只读控制台（决策失鲜 + 全局搜索 + Git Diff + 回放导出） | `memweave studio` |
| 在浏览器解锁受控决策治理（确认复核 / 更正 / 撤回，强制 `--project`） | `memweave studio --project . --allow-write` |
| 终端核验活跃决策与代码锚点（`OK` / `NEEDS_REVERIFY` / `UNKNOWN`） | `memweave decisions --project . --verify` |
| 快速查看失鲜决策 / 获取非破坏式 Git 提醒钩子片段 | `memweave hook git-status --stale-only` / `--snippet` |
| 一键接入多端 MCP + 独立规则 + 自动 Hooks（先预览） | `memweave init . --clients claude-code,cursor,workbuddy --with-automation` |
| 导出 DeepSeek Harness (`dsh`) YAML 补丁（绝不篡改全局配置） | `memweave init . --clients deepseek-harness` |
| 既有知识冷启动：离线预览/导入 ADR、`CLAUDE.md`/`AGENTS.md` 或 JSONL（默认只读预览、零密钥回显） | `memweave import docs/adr CLAUDE.md`（确认后加 `--apply`） |
| 团队活 ADR：预览/导出确认决策入 Git（仅 `human_confirmed`，私人原话留本地） | `memweave sync export --markdown`（确认后加 `--apply`） |
| 团队活 ADR：比对/导入同事提交的 Git 决策清单（默认冲突拒覆） | `memweave sync diff` / `memweave sync import --apply` |
| PR / CI 零数据库决策失鲜守门（支持三源变更、Markdown / SARIF 2.1.0 报告与官方 Action） | `memweave sync check --base origin/main --format markdown`（或 `--format sarif`） |
| 只读体检配置来源、缓存与数据外发 | `memweave doctor` |
| 查看本地模型缓存与依赖状态 | `memweave model status` |
| 下载离线 E5（~135 MB）或 BGE-M3（~585 MB） | `memweave model download e5` / `memweave model download bge` |
| 切到离线混合检索（BM25 + E5） | `memweave setup --project . --preset local-hybrid --replace --apply` |
| 切回零模型纯 BM25 | `memweave setup --project . --preset local-fast --replace --apply` |
| 预览云端精选查询档（不落盘） | `memweave init . --preset query-pro --replace --json` |
| 显式切换到云端提供方（`openai` 模式） | `memweave setup --project . --mode openai --replace --apply` |

<details>
<summary><strong>展开：启动器（<code>--launcher</code>）、升级方式、手动 5 行 JSON 与安全边界</strong></summary>

- **零手动启服务原理**：两端指向同一个项目目录即共享同一份隔离库。`memweave-mcp --project .` 自动复用已验证本地守护进程，否则以 SQLite WAL 直接打开并随客户端启停。Windows 用户也可双击 [Start MemWeave.cmd](<Start MemWeave.cmd>) 启动 Codex 集成。
- **选择启动器**：`--launcher auto` 与 `--launcher pinned` 默认固定当前可执行路径；向导拒绝把易失 `uvx` 缓存写死进配置。需要便携 `uvx` 注册时先 `memweave setup --project . --launcher uvx --replace` 预览确认后再 `--apply`（自检在本地离线完成，IDE 需在 `PATH` 找到 `uvx`）；已有全局命令可用 `--launcher portable`（等价 `--portable`）。
- **先预览再替换 & 密钥绝不落盘**：去掉 `--apply` 先核对 `data_egress`；遇同名冲突默认拒写，`--replace` 仅替换选中客户端的 `memweave` 项。项目 MCP 仅从进程环境读所需变量，**绝不读项目 `.env`**；`local` 与 `openai`、E5（384 维）与 BGE-M3（1,024 维）使用独立库，详见 [七档预设指南](docs/LOCAL_PRESETS.md) 与 [模型来源与校验表](docs/THIRD_PARTY_MODEL_NOTICES.md)。
- **升级方式**：`uv tool upgrade memweave-ai` 或在原虚拟环境 `pip install -U "memweave-ai[local-embed]"`；从旧源码迁移建议新建独立环境后再替换注册。
- **手动初始化与 5 行便携模板**：省略预设的 `memweave init .` / `memweave init . --apply` 始终走纯 BM25 空档；若客户端从项目根目录启动且能找到全局 `memweave-mcp`，可直接粘贴下面 5 行配置运行 `memweave-mcp --project . --agent-id antigravity`（另一端可换 `codex` 或 `cursor`）：

```json
{
  "mcpServers": {
    "memweave": {"command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]}
  }
}
```

</details>

---

## 路线 B · 给聊天与个人 Agent 加长对话记忆

想在浏览器里**审计真实聊天/项目记忆**，或者给自己的**聊天机器人 / 个人 Agent / Python 脚本**接一套防幻觉的本地记忆库？直接走这两步：

### 1. 浏览器双轨白盒控制台：`memweave studio` 与零配置演示台

- **看真实库（默认物理只读，可显式解锁受控治理）**：在项目根目录运行 `memweave studio`（或 `memweave studio --db-path your.sqlite3`），仅监听 `127.0.0.1:8765` 并自动打开浏览器（支持 `--no-browser`、`--no-verify`、`--port 0`）。
  - 默认严格只读：内存重放已提交 WAL 前缀，与活跃 IDE **零写锁冲突**、缺库绝不偷建空库，所有写请求直拒 `405`；
  - 4 页签一屏覆盖：**编程决策与代码失鲜**（顶部自动折叠展示 `.memweave/decisions.lock.json` Git 团队清单只读 diff）、**长对话 `as_of` 时光回放 + 实体档案/主题场景**、**跨会话全局全文搜索**（先脱敏再截片、严守 `as_of`）、**`doctor` 隐私体检与一键脱敏 Markdown/JSON 导出**，支持中/英切换与可选 3 秒自动刷新；
  - **显式受控治理（`memweave studio --project . --allow-write`）**：仅面向 `--project`（拒绝 `--db-path`），启用同源内存 CSRF 令牌与六重回环防线，解锁 `NEEDS_REVERIFY` 干净 `HEAD` 一键确认复核、乐观锁更正与兼容 `memweave sync` 的 `RETRACT` 安全撤回。
- **先试玩演示台（零配置）**：在干净目录跑 `memweave` 并打开 [MemWeave Studio](http://127.0.0.1:8000/)（默认 `fake` 演示模式，与真实业务库完全隔离）。

### 2. 三行 Python 嵌进自己的 Agent（零 HTTP 端口）

在脚本所在虚拟环境安装 `pip install "memweave-ai[local-embed]"`（`uv tool install` 仅面向 CLI 独立环境）。复制前 3 行即可直连 SQLite 查记忆；整段示例已在 [契约测试](tests/test_readme_examples_contract.py) 断网实跑，一次走通 **Coral → Jade 更正、事件幂等、`src/build.py` 失鲜、`get_source_turn` 原话核对与 `as_of` 时光回放**：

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

> 离开 `with` 自动释放连接，全程不监听端口。需要多进程共享本机 HTTP 服务、流式 `/chat` 离线巩固或 PostgreSQL 16 + `pgvector`？展开下方即可。

<details>
<summary><strong>展开：独立本机 HTTP 服务启动命令 &amp; 30 秒离线六步验货（<code>smoke_local.py --summary</code>）</strong></summary>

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

其他进程通过 `MemWeaveClient("http://127.0.0.1:8000")` 连接。`local` 模式下内置聊天与整理接口返回 `503 local_mode_unsupported`；托管聊天与 PostgreSQL 16 + `pgvector` 请切换 `openai` 模式，详见 [七档预设指南](docs/LOCAL_PRESETS.md)。

**源码目录 30 秒离线六步全链路验货（`python -B scripts/smoke_local.py --summary`，0 外联、0 写用户库）**

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

</details>

---

## 核心架构与隐私边界

MemWeave 将**不可变原话表、FTS5 词法索引和可选 `sqlite-vec` 向量**收拢在同一个 SQLite 事务内，消除多库漂移；每次召回都经过租户/任务隔离、淘汰源屏蔽、`as_of` 硬边界与有界预算装配。

![MemWeave 本地优先双时态可审计记忆引擎架构](docs/assets/architecture_zh.png)

### 一眼分清三种模式与七档预设

| 模式 | 从哪里进入 | 数据去哪 & 有没有 API 费 |
| --- | --- | --- |
| `local` | IDE 项目 MCP 或本地嵌入式 SQLite | 空档与离线档 **0 外发、¥0 费用**；显式选查询或认知档时才向配置提供方发对应片段 |
| `fake` | 干净目录跑 `memweave` 打开演示台 | 零配置模拟演示，与真实项目库完全隔离 |
| `openai` | 显式配置兼容 OpenAI 的云端服务 | 对话、嵌入、整理走云端服务并产生费用（支持 PG16 + `pgvector`，不叠加本地预设） |

| 你的真实需求 | `MEMWEAVE_LOCAL_PRESET` | 模型体积 | 隐私与费用一句话 |
| :--- | :--- | :---: | :--- |
| **精确查文件名、命令、工单号、报错码** | 留空 或 `local-fast` | `0 MB` | **100% 本地离线**（SQLite FTS5 BM25，¥0） |
| **换一种说法也要找回历史原话** | `local-hybrid` | `~135 MB` (E5) | **模型缓存后 100% 本地离线**（词法 + CPU 向量 + 单调补尾，¥0） |
| **超长多会话综合 / 离线沉淀档案** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **显式授权启用**：按档发问题/候选片段或整理窗口（`cognitive-offline` 检索阶段纯离线） |

![七档预设数据外发边界与三端契约统一矩阵](docs/assets/presets_egress_zh.png)

---

## 支持的编程助手与 MCP 工具

通过标准 MCP（`POST /mcp` 与 `memweave-mcp` stdio 共享 **11 个工具**，并自 `v0.15.1` 起原生提供 **4 个静态只读 Resources、6 个 URI Templates 与 3 个只读 Prompts**，兼容 `2026-07-28` 至 `2024-11-05` 协议日期）和项目 Hook 无缝接入，同时暴露 [MemWeave Studio](http://127.0.0.1:8000/) 与 [OpenAPI 文档](http://127.0.0.1:8000/docs)：

| 客户端 / 入口 | 集成方式 | 快速指南 |
| :--- | :--- | :--- |
| **Codex** | Windows 启动器（[Start MemWeave.cmd](<Start MemWeave.cmd>)）+ 隔离库 + 内置 `memweave hook`（`.codex/hooks.json`）+ MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | `memweave init --clients claude-code --with-automation`：`.mcp.json` + `.claude/settings.local.json` Hooks + `.claude/rules/memweave.md` | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | `.cursor/mcp.json` + 独立 `.cursor/rules/memweave.mdc`（`alwaysApply` 跨会话自动读写） | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | 插件 `v1.0.1` · `memweave init` 项目级 stdio + `.agents/rules/memweave.md` 共享决策与原话 | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
| **VS Code / Copilot** | `memweave init --clients vscode --with-rules`：`.vscode/mcp.json`（`servers`/`stdio`）+ 独立 `.github/instructions/memweave.instructions.md` | — |
| **OpenCode** | `memweave init --clients opencode`：项目根 `opencode.json`（`mcp`/`local`）+ 安全规则片段 | — |
| **Gemini CLI** | `memweave init --clients gemini-cli`：`.gemini/settings.json`（`mcpServers`）+ 安全规则片段 | — |
| **WorkBuddy** | `memweave init --clients workbuddy --with-rules`：`.workbuddy/mcp.json` + `.workbuddy/rules/memweave.md` | — |
| **Windsurf / Cline** | `memweave init --clients windsurf,cline`：仅输出全局配置安全 JSON 片段（绝不越界写家目录） | — |
| **DeepSeek Harness (`dsh`)** | `memweave init --clients deepseek-harness`：仅导出精确 `@deepseek-ai/dsh-mcp-client` YAML 补丁块（绝不越界写 `$DSH_HOME`） | — |
| **WPS Comate** | `memweave init --clients wps-comate`（`~/.wpscomate/agent/mcp.json` 安全片段）+ 全 5 画像双模 `.zip` 技能包（零外联 SQLite 兜底）+ Comate Studio / `local-hybrid` 部署套件 | [integrations/wps-comate/README.md](integrations/wps-comate/README.md) |
| **Python / LangGraph / OpenAI Agents** | 4 份零 Key 断网可运行实战脚本（嵌入对话、LangGraph 节点、OpenAI Agents 工具、多租户 RBAC） | [examples/README.md](examples/README.md) |

<details>
<summary><strong>展开查看全部 11 个 MCP 工具速查表</strong></summary>

| 分类 | 工具名称 | 职责 |
| :--- | :--- | :--- |
| **检索与装配** | `memweave_recall_context` | 按预算装配 L0–L3 上下文包（`context_markdown` + `citations`），自动屏蔽淘汰源 |
| | `memweave_search_memory` | 按 `current` / `as_of` / `history` 检索可见版本记忆 |
| | `memweave_search_turns` | 在同任务跨会话中检索逐字原始发言 |
| | `memweave_search_scenes` | 检索带 `source_turn_ids` 溯源的跨会话主题场景（MemScenes） |
| | `memweave_get_entity_dossiers` | 读取经活跃核验的实体档案，过滤过期画像 |
| | `memweave_analyze_context_relations` | 分析任务状态、版本演化链、档案、场景与两级冲突澄清 |
| **写入与版本锁** | `memweave_ingest_agent_event` | 逐字记录外部 Agent 事件并同步写入带版本锁的任务事实/决定 |
| | `memweave_get_task_state` | 读取当前任务状态及其乐观锁版本号 |
| | `memweave_update_task_state` | 携带 `expected_version` 与 `source_turn_id` 更新指定槽位 |
| **审计与回查** | `memweave_get_source_turn` | 跨会话逐字回查指定 `turn_id` 的原始发言 |
| | `memweave_get_task_history` | 读取任务或指定槽位的完整变更与拒绝审计轨迹 |

**只读 MCP Resources & Prompts（`v0.15.1` · `application/json`）**：

| 类型 | 标识符 / URI | 职责 |
| :--- | :--- | :--- |
| **静态 Resources（4）** | `memweave://decisions/current` · `decisions/stale` · `task/state` · `project/overview` | 项目绑定模式直接读取当前决策、Git 失鲜清单、任务状态与项目总览 |
| **URI Templates（6）** | `memweave://turns/{turn_id}` · `memweave://scopes/{tenant_id}/{user_id}/{project_id}/{task_id}/...` | 按精确作用域或 `turn_id` 只读回查原话与决策（四维作用域锁定 + `read` 角色租户鉴权） |
| **只读 Prompts（3）** | `reverify-stale` · `decision-review` · `session-handoff` | 无状态确定性引导工作流，一键串联 `memweave://` 只读资源与核验/交接步骤 |

</details>

---

## 历史基准与真实成本账

> 我们不刷榜、不藏短板：代码仓确定性对比基准 **Ext-2a / Ext-2b** 可在本地 ¥0 离线复现；长对话云端问答盲测来自 **`v0.9` 系列冻结实验**（`v0.10.0` 至 `v0.16.0` 专注本地工程、离线检索、可视化工作台、自动闭环、Git 团队同步、生产自托管运维、分发扩展、生命周期合规治理、多仓工作区、MCP Resources/Prompts 协议深化、WPS Comate 全场景接入、既有知识预览导入器与 PR/CI 决策失鲜守门交付，未重跑云端问答）。

### 1. 代码仓决策演进与防污染对比（Ext-2a / Ext-2b · ¥0 离线可复现）

在 5 个独立多提交真实 Git 沙盒仓库（`Ext-2a` 冻结测试集 64 题，统一 `1,800` Token 预算与同款离线 E5 权重）上，同场对比截断窗口、纯 BM25、纯向量 RAG、**时间衰减向量 RAG** 与 MemWeave：

| 关键能力（Ext-2a `v0.12.0` 盲测基线） | 窗口 / BM25 / 纯向量 / 时间向量 | MemWeave（Fast / Hybrid） |
| :--- | :--- | :--- |
| **方案推翻 · 旧约束污染率 ↓** | BM25 / 纯向量 / **时间向量全都 `9/9`（100% 污染）** | **`0/9`（0% 污染）**，现值 `9/9` 全中 |
| **`as_of` 历史回溯 & 未来泄露 ↓** | 4 条对照组全部 **`5/5`（100% 未来泄露）**，精确还原 `0/5` | **`5/5` 精确还原，`0/5` 未来泄露** |
| **真实 Git 代码锚点失鲜 `NEEDS_REVERIFY`** | 均不支持 | **`15/15` 检出与精确原因 · 兄弟文件 `0/5` 误报 · 缺证 `0/10` 误判 OK** |
| **并发拦截 · 事务幂等 · 原话逐字溯源** | 原生不支持 | **`5/5` 过期写拦截 · `5/5` 幂等 · `194/194` 引用逐字一致** |

![六组在相同预算下的文本检索、代码锚点及单查延迟](docs/assets/coding_ext2_zh.png)

- **诚实短板与 `v0.12.1` 补尾进展**：`Ext-2a` 盲测也揪出了 `v0.12.0` 的短板——无槽位自由文本上纯向量拿了 `5/5`，`v0.12.0` `local-hybrid` 仅拿 `1/5`。`v0.12.1` 针对 `local-hybrid` 加入**单调空结果救援 + 闲置预算尾部语义追加**（物理隔离不影响其他预设）：在外部已消费 **LoCoMo P0 离线回放**中完整覆盖由 `33/93 (35.48%)` 升至 **`36/93 (38.71%)`（`+3` 题 / `+4` 来源）**，**LongMemEval-S `69` 题 0 退化**，`query-pro` / `cognitive-offline` 各 `194/194` 逐字节零漂移；非盲同尺参考 `Ext-2a test` 无槽自由文本升至 `5/5`、换词升至 `3/5`（新建 `Ext-2b` 因题面共享词触天花板，含纯 BM25 在内全员 `10/10`，仅证实 0 退化与 0 污染）。详见 [Ext-2a 报告](docs/BENCHMARKS_CODING_EXT2.md) 与 [Ext-2b 报告](docs/BENCHMARKS_CODING_EXT2B.md)。

### 2. LongMemEval-S 未见 50 题（`v0.9` · 10 万 Token 长对话记忆）

| Base BM25（默认基线） | Offline（零查询 LLM） | Full（E5 双层认知） | QueryOnly-4800（¥0 写入） |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- 43 道带逐轮强标的题目中，`QueryOnly-4800` 召齐 **41/43** 完整证据（完整双集裁决、统计区间与局限见 [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)）。

### 3. LoCoMo `conv-50` 100 道新题：省了 79% Token，为什么账单有时反而更贵？

| 严格得分指标 | T0 全文 (23.6k tok) | T1 早期查询 | T4 Full-E5 | T5 BGE（¥0 写入） |
| :--- | :---: | :---: | :---: | :---: |
| **严格答对数 / 100** | `79` | `68` | `72` | **`74`** |
| **阅读输入相对全文** | 基准 | `−94.86%` | `−78.53%` | **`−78.98%`** |

- `T5` 相对 `T0` 的配对差与 95% 区间为 **`−5 [−13, +3] pp`**。
- **说句大实话：前缀缓存会反转成本排序**。百炼实测中全文轨 `T0` 有 **98.87%** 阅读输入命中前缀缓存，百题估费 **`¥0.233`**，而带 `Listwise Selector` 的 `T5` 为 **`¥0.885`**（**`3.80×`**，主因 `Listwise Selector` 占检索 LLM 费 **94.2%** 且缓存命中为 0）。反过来，在低复用或前缀频繁变动场景（输入全未命中缓存），`T5` 上界 **`¥1.398`** 低于 `T0` 仅输入下界 **`¥2.358`**。**Token 省了不等于账单一定便宜**——这也是 MemWeave 默认先给你 ¥0 纯离线档的原因。

![分开呈现两次实验的正确数、总体失败与缓存成本反转](docs/assets/benchmarks_zh.png)

---

## 本地性能与部署边界

![本地 SQLite 引擎实测性能、19.9 秒零 Key 起步拆解与双后端边界](docs/assets/performance_zh.png)

| 维度 | 实测数字与坦诚边界 |
| :--- | :--- |
| **单机热查延迟** | CPU E5 混合检索 + 认知离线档，10k 原话热查 P95：Auto **`52.2 ms`**、MCP **`84.6 ms`**；另一项 3,600 活跃槽 / 2,100 历史版本合成库旧槽筛选 P95 **`43.8 ms`**。仅代表单机实测，**不承诺并发 QPS SLA**。 |
| **3 分钟零 Key 实测** | `v0.10.0` 在全新隔离目录（预置依赖，不含首次联网下载）完成 venv + 安装 + `memweave doctor` + 6 步冒烟 + SDK 启停共 **`19.934 s`**（0 外联）。 |
| **后端与安全边界** | `MEMWEAVE_MODE=local` 与 7 档预设限定 **SQLite**；**PostgreSQL 16 + `pgvector`** 通过 `fake` / `openai` 服务端模式使用。支持单密钥 `MEMWEAVE_API_KEY` 或多租户读写分离 `MEMWEAVE_API_TOKENS` / `MEMWEAVE_API_TOKENS_FILE`（`read` / `write` / `admin` + 每 Token 独立 `tenants`，覆盖 REST 与 MCP），切勿在公网暴露未鉴权端口（见 [SECURITY.md](SECURITY.md)）。 |
| **多仓工作区、MCP 扩展与 `v1.0.0` 生产稳定契约（`v0.14.x`–`v1.0.0`）** | 正式发布 **`v1.0.0` Production/Stable** 稳定性契约（冻结 Python SDK 20 导出 + PEP 561 `py.typed`、REST 探针 + 18 个 `/api/v1/*`、MCP 11 Tools/4 Resources/6 Templates/3 Prompts、CLI `--version/-V` + 15 顶层命令 + `pg` 6 一级命令、4 类持久化/归档 `v1` Schema 与 18 标签发行契约；详见 [API_STABILITY_ZH.md](docs/API_STABILITY_ZH.md) 与 [UPGRADING_ZH.md](docs/UPGRADING_ZH.md)），提供 PostgreSQL 16 原生生产运维闭环（`v0.19.0`：独立 `memweave pg` 命名空间覆盖只读 `pg status`、幂等 `pg migrate`、纯 `psycopg` 零外部工具逻辑 `pg backup` / 完全离线 `pg backup verify` / 单事务 `pg restore`（`IDENTITY` 序列重置、`--replace-schema` 保留非 MemWeave 自定义表），以及多租户溯源安全 `pg gc` 与 9 表/5 FTS/4 向量 `pg redact`；内置 schema `USAGE` + `current_schemas` 防 `public` 滑落双防线、维护锁 + worker leader 租约守卫与零 DSN/敏感词回显）、基础包瘦身、SDK 对等补齐与表面层收敛（`v0.18.0`：`qdrant-client` 迁为可选 `memweave-ai[qdrant]` 并新增线程安全零依赖 `InMemoryVectorStore` 离线回退；同步/异步 Python SDK 补齐 `AsyncMemWeaveClient.local()`、MCP Resources/Prompts、完整 `TypedDict` 导出与可选幂等只读 `max_retries`；`:8000` 主服务演示台新增纯内存 Bearer 认证零持久化；Cursor / Antigravity / Claude Code / Codex 四份集成指南全面刷新）、生产级 PostgreSQL 16 基座与主服务 HTTP 安全闭环（`v0.17.0`：`psycopg[binary,pool]` 官方连接池与内置兜底、正式 `schema_migrations` 迁移表、无损表达式部分 HNSW `pgvector` 索引与 `iterative_scan`、多副本 `ConsolidationWorker` advisory 租约守卫、主服务安全响应头/CSP、流式全局 Body 上限 `413` 与自限流回环路由隔离、可配令牌桶限流与重接口并发上限 `429`、显式 `MEMWEAVE_CORS_ORIGINS` 白名单、`/api/v1/eval/latest` 租户收紧与显式只读 `memweave doctor --probe-db`）、PR / CI 零数据库决策失鲜守门（`memweave sync check` + 官方根目录 [action.yml](action.yml) 与只读复用工作流 [.github/workflows/sync-check.yml](.github/workflows/sync-check.yml)，`v0.16.0`）、既有知识离线预览导入器（`memweave import`，`v0.15.5`）、本机多项目注册表与只读体检（`memweave projects`）、多仓物理只读 Studio（`memweave studio --all` / `--projects`）、标准 MCP 只读 Resources / URI Templates / Prompts（`v0.15.1`）及 WPS Comate EDU 全 5 画像双模技能包与 `local-hybrid` 云端叠加部署套件（`v0.15.2`–`v0.15.4`）；SQLite 零依赖在线热备/恢复与合规回收脱敏（`backup` / `restore` / `gc` / `redact`）；真实探表 `/readyz`、零依赖 Prometheus `/metrics`、预构建双架构官方镜像 `ghcr.io/zelos02/memweave`（`linux/amd64` / `linux/arm64` + provenance 证明），以及非 root [Dockerfile](Dockerfile) + PG16/`pgvector` [docker-compose.yml](docker-compose.yml)（详见 [deploy/OPERATIONS.md](deploy/OPERATIONS.md)）。 |
| **CI 与本地验收口径** | [GitHub Actions](.github/workflows/ci.yml) 共 7 项作业 / 9 个执行节点：覆盖 Python 3.11–3.13 基础测试、许可与六端版本校验、3 份前端 JS `node --check`、Windows 离线契约回归（`test-windows`，含 PG 离线运维、`v1.0` 公共契约冻结与离线升级兼容）、零外联本地向量依赖回归（`test-local-embed`）、Docker PostgreSQL 16 + `pgvector` 全量对等与跨版本升级/权限矩阵测试、真实非 root `docker build` 容器冒烟、真实 `docker compose` PG16 + HTTP 安全（`/readyz`/`413`/`429`/RBAC `/metrics`）全栈冒烟及 Tag 自动发布 GHCR 双架构镜像。`v0.11.0` M1 本地验收中，`local-embed` 扩展与 Docker PG16 各通过 `1,234/1,234` 项（含 61 项显式 `postgres` 用例）；`v1.0.0` Docker PG16 全量已扩至 `2,467/2,467` 项；`v1.0.1` 在 `v1.0` 公共契约与双门面护航下完成 API/MCP 与 PG16 存储层模块化拆分（`core/` 47 份与 `sqlite_store.py` 持续零改动），Docker PG16 全量达 `2,500/2,500` 项且同次种子公开确定性 BM25 双路径 `200/200` 逐字节一致。 |

<details>
<summary><strong>展开：多仓工作区、本地维护 &amp; Docker 生产自托管常用命令</strong></summary>

```sh
# 1. 多项目工作区巡检与多仓物理只读 Studio（默认脱敏隐藏宿主绝对路径，--show-paths 可显式查看）
memweave projects add . --name atlas-api
memweave projects status --json
memweave studio --all
memweave studio --projects ../atlas-api ../beacon-web

# 2. SQLite 在线热备、验签与无损演练恢复
memweave backup --project . --output daily.tar.gz --include-lock
memweave backup verify daily.tar.gz
memweave restore daily.tar.gz --project . --dry-run
memweave restore daily.tar.gz --project . --force

# 3. SQLite 离线生命周期回收（默认只读预览，溯源零破坏 + 自动预备份）与合规脱敏（VACUUM 物理清页，默认不留未脱敏副件）
memweave gc --project . --older-than 90d --json
memweave gc --project . --older-than 90d --apply --json
memweave redact --project . --match-file - --apply --json

# 4. PostgreSQL 16 生产运维（v0.19.0：状态诊断、独立迁移、纯 psycopg 逻辑备份/离线验真/恢复、多租户 GC 与合规脱敏）
memweave pg status --json
memweave pg migrate --dry-run --json
memweave pg backup --output pg-nightly.tar.gz --json
memweave pg backup verify pg-nightly.tar.gz --json
memweave pg gc --older-than 90d --tenant team-a --json
memweave pg redact --tenant team-a --match-file - --json

# 5. 团队自托管：先复制并替换 deploy/tokens.example.json 里的占位符 Token，再直接拉取 GHCR 镜像启动（或加 --build 本地构建）
cp deploy/tokens.example.json /path/to/private/tokens.json
MEMWEAVE_PG_PASSWORD="replace-with-strong-password" \
MEMWEAVE_TOKENS_HOST_FILE="/path/to/private/tokens.json" \
docker compose pull && docker compose up -d --no-build
```

完整容器安全配置、单容器 SQLite `docker run` 命令与 PostgreSQL 16 `pg_dump / pg_restore` 演练手册见 [deploy/OPERATIONS.md](deploy/OPERATIONS.md)。

</details>

---

<div align="center">

[更新记录 (CHANGELOG)](CHANGELOG.md) · [贡献指南 (CONTRIBUTING)](CONTRIBUTING.md) · [安全报告 (SECURITY)](SECURITY.md) · [Apache-2.0 许可证 (LICENSE)](LICENSE)

</div>
