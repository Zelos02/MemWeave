<div align="center">

# MemWeave

### 给 AI 装一块“靠谱的本地硬盘”：写代码不翻旧账，长对话不失忆

**跨 IDE 共享项目决策 · 代码一改自动标 `NEEDS_REVERIFY` · 每条结论直溯原话 `[turn:<uuid>]` · 真库只读白盒控制台 `memweave studio`**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.13.0-2055a0.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/memweave-ai.svg)](https://pypi.org/project/memweave-ai/)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[它解决什么痛点](#它解决哪两件烦心事) · [路线 A：编程助手](#路线-a--给编程助手加项目记忆) · [路线 B：聊天与个人 Agent](#路线-b--给聊天与个人-agent-加长对话记忆) · [档位与隐私](#核心架构与隐私边界) · [支持的助手](#支持的编程助手与-mcp-工具) · [真实基准与成本](#历史基准与真实成本账)

</div>

> **你是不是也被这两件事烦透了？**
>
> 1. **写代码时**：昨天刚跟 AI 定好把构建目标从 **`Coral`** 改成 **`Jade`**，今天新开窗口或从 Antigravity 切到 Codex，它又翻出作废的旧方案乱改；或者 `src/build.py` 早重构了，AI 还在按过时假设写代码。
> 2. **长对话时**：跟聊天助手或自研 Agent 聊了几十上百轮，它要么忘了前面说过什么，要么靠模糊摘要“一本正经胡编”，你根本没法核对“它凭什么这么说”。
>
> **MemWeave 把这两类记忆收进同一个本地数据库（单文件 SQLite，也支持 PostgreSQL 16 + `pgvector`）**：不靠玄学摘要，用数据库版本链管决策，用不可变原话表留证据——装好即离线，API 费用 **¥0**，项目数据 **0 外发**。

| 你想用在哪条赛道？ | 你会立刻得到什么 | 3 分钟直达 |
| :--- | :--- | :--- |
| **路线 A · AI 编程助手**<br>Codex · Antigravity · Cursor · Claude Code | 多 IDE 共享同一份项目决策；改过主意不翻旧账；代码改动自动提示 `NEEDS_REVERIFY` | **[接入我的编程助手 ↓](#路线-a--给编程助手加项目记忆)** |
| **路线 B · 聊天机器人 / 个人 Agent**<br>长对话应用 · Python SDK · 浏览器可视化 | 原话只追加不篡改；离线沉淀实体档案与主题场景；支持 `[turn:<uuid>]` 原话核对与 `as_of` 时光回放 | **[接入我的聊天与 Agent ↓](#路线-b--给聊天与个人-agent-加长对话记忆)** |

![Coral → Jade 决策更正、并发拦截与时空回溯流程](docs/assets/workflow_correction_zh.png)

---

## 它解决哪两件烦心事

普通聊天摘要和简单向量 RAG 一旦碰到**方案改来改去**或**聊到上百轮**，最容易出下面四种事故。MemWeave 把它们做成了数据库级的硬保障：

| 常见翻车现场 | 没装 MemWeave（普通摘要 / 简单 RAG） | 装了 MemWeave（可验证的工程保障） |
| :--- | :--- | :--- |
| **昨天改了方案，今天 AI 还在照旧的干** | 语义检索把已废弃方案一并召回，新会话被旧约束污染 | 显式槽位版本链（`ADD / UPDATE / RETRACT`）+ 淘汰源自动屏蔽，`current` 只交付最新有效值；部分断言过期时按槽位标出冲突 |
| **代码重构了，记忆还停在上周** | 记忆和代码各走各的，文件改名或重写后旧约束仍被当真理 | 决策可锚定 `commit_sha` 与相对路径，文件变动时确定性标出 `NEEDS_REVERIFY` 并保留原话可查（服务端 0 Git 子进程） |
| **聊到第 80 轮，AI 开始张口胡编** | 压缩摘要丢掉原话、说话人与生效时间，出错后死无对证 | 原话表 `turns` 只追加不改写，区分 `human_confirmed` / `assistant_checkpoint` 等来源；每条 `[turn:<uuid>]` 可直溯原话并用 `as_of` 回到任意时点 |
| **多端互相覆盖 + 担心代码偷偷上传** | 多个助手并发写互相盖掉，或者不知道哪一步发了外网 | `expected_version` 乐观锁 + `external_event_id` 事务幂等；安装向导默认推荐纯离线，切换前 `data_egress` 明码列出外发范围 |

---

## 路线 A · 给编程助手加项目记忆

> **首次体验只看「方式 0 / 1 / 2」**：无需克隆源码、无需 API Key、无需另开后台终端。向导默认配好离线语义检索 **`local-hybrid`**（SQLite BM25 + 本地 CPU E5，缓存后 **¥0 API 费、0 外发**）；只想极速精确查文件名/报错码，选 **`local-fast`** 即可。

### 方式 0 · 最省事：把这句话复制发给你的 AI 帮你装

在你要接入记忆的**项目目录**里打开 Codex、Antigravity 或 Cursor，把下面这段话直接发给它：

```text
请帮我给当前项目接入本地离线记忆引擎 MemWeave：
1. 先问我平时用哪些助手（Codex / Antigravity / Cursor）。
2. 请先核对分发名 memweave-ai。使用 Python 3.11+，优先用 uv tool install "memweave-ai[local-embed]"，或在独立虚拟环境中用 pip install "memweave-ai[local-embed]"。无需克隆，不改当前项目依赖，不读写 .env，不配置云端密钥。若包尚不可用，停下来和我确认源码安装方案。
3. 先用 memweave model status 检查 E5。缺少模型时，先征求我对约 135 MB 下载的许可。校验通过选 local-hybrid，否则选 local-fast。
4. 回到当前项目，用 memweave init . 加上选定的 --clients 和 --preset 预览，解释 data_egress 和要写的文件。等我确认后才加 --apply，同名冲突时停下。
5. 在干净临时目录用相同的 local 模式和预设运行 memweave doctor --json，确认 data_egress.offline_only 为 true。告诉我如何重载助手和验证三句提示词，含本机路径的配置不要提交到 Git。
```

### 方式 1 · 自己动手：三条命令免克隆接入

准备好 **Python 3.11+** 和 `uv`，直接在**你的项目目录**里依次跑这 3 行即可上线（离线或源码开发可展开下方折叠）：

```sh
uv tool install "memweave-ai[local-embed]"
memweave model download e5
memweave setup --project .
```

1. **安装 CLI**：PyPI 包名是 **`memweave-ai`**（装完命令与 Python 导入名仍是 `memweave`）。改用 pip 时，在独立虚拟环境用 `pip install "memweave-ai[local-embed]"` 替代第 1 行；如终端找不到命令，跑一次 `uv tool update-shell` 并重开终端。
2. **按需下模型**：第 2 行在终端征得你同意后下载约 **135 MB** 的 E5 并校验 SHA-256。想跳过模型直接用纯关键词检索，可跳过这行或在下一步加 `--preset local-fast`。
3. **先预览再写入**：第 3 行**只预览不改文件**。看清 `data_egress` 与写入路径后，执行 `memweave setup --project . --apply` 即可一键接入 **Codex ↔ Antigravity**（单接 **Cursor** 两行都加 `--clients cursor`）。完成后重载 IDE 并启用 MemWeave。

> **想先免安装临时试一把 MCP？** 直接让客户端在项目目录跑 `uvx --from memweave-ai memweave-mcp --project .`（BM25），或已缓存 E5 时跑 `uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid`（需 IDE 的 `PATH` 能找到 `uvx`）。

<details>
<summary><strong>展开：离线环境 / 从源码目录一键安装（PowerShell / Shell）</strong></summary>

在克隆好的 **MemWeave 源码目录**打开终端，按系统跑一行：

**Windows PowerShell**

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

**macOS / Linux**

```sh
bash scripts/install.sh
```

脚本会在源码目录创建独立 `.venv` 并默认安装 `.[local-embed]`；加 `-FastOnly` 或 `--fast-only` 可跳过向量扩展与模型下载。缺少 E5 时会先询问再尝试 GitHub `models-v1` → Hugging Face 并逐文件校验 SHA-256；拒绝或失败时自动回退 `local-fast`。离线安装可按 [贡献指南](CONTRIBUTING.md) 准备 `wheelhouse/` 并配合 `-ModelDir` / `--model-dir` 使用。非交互模式下 `-Yes` / `--yes` 仅授权模型下载，写入配置需另加 `-Apply` / `--apply`。

</details>

> [!TIP]
> 写入后重载你的编辑器并开启 MemWeave（Antigravity 用户可按需将 `.antigravity/mcp.json` 导入 [Antigravity MCP 设置](integrations/antigravity-plugin/README.md)）。接着用下面 3 句人话立刻亲眼验效！

### 方式 2 · 装完立刻试这 3 句人话（30 秒亲眼看效果）

在同一项目里打开助手，按顺序发这 3 句话（**记下第 1 句返回的生效时间，第 3 句新开一个会话**，或直接切到另一个已接入的助手验证跨端共享）：

1. “请用 MemWeave 记住，演示项目的构建目标是 Coral。把这条决定的生效时间告诉我。” *(会话 1 · 写入 v1)*
2. “把刚才那条构建目标更正为 Jade，保留旧版本。” *(会话 1 · 更正为 v2)*
3. “用 MemWeave 查现在的构建目标，再用 `as_of` 回到第一版生效时。两次分别是什么？请附上原话。” *(新开会话 2 · 跨会话核验)*

**你会亲眼看到**：当前值干干净净返回 **`Jade`**，历史时点精准还原 **`Coral`**，两边都附带原始发言出处。

### 随时切档位、查决策、做配置体检

装完随时可在目标项目根目录跑下面这些高频命令（pip / 源码安装用户请先激活对应虚拟环境；单改 Cursor 加 `--clients cursor`）：

| 你想做什么 | 一行命令 |
| :--- | :--- |
| 在浏览器打开真库只读白盒控制台（决策失鲜 + 回放 + 导出） | `memweave studio` |
| 查看 AI 记了哪些决策 & 代码是否过期 | `memweave decisions --project . --verify` |
| 只读体检配置来源与数据外发 | `memweave doctor` |
| 查看本地模型缓存与依赖状态 | `memweave model status` |
| 下载离线 E5 语义模型（~135 MB） | `memweave model download e5` |
| 切到离线混合检索（BM25 + E5） | `memweave setup --project . --preset local-hybrid --replace --apply` |
| 切回零模型纯 BM25 | `memweave setup --project . --preset local-fast --replace --apply` |
| 预览云端精选查询档（不落盘） | `memweave init . --preset query-pro --replace --json` |
| 显式切换到云端提供方（`openai` 模式） | `memweave setup --project . --mode openai --replace --apply` |
| 下载大一号 BGE-M3 模型（~585 MB） | `memweave model download bge` |

> **决策核验状态一眼看懂**：`OK`（锚点核验通过）· `NEEDS_REVERIFY`（明确标出 `path_changed` / `file_missing` / `commit_moved`）· `UNKNOWN`（缺少 Git/哈希证据，绝不冒充通过）。

<details>
<summary><strong>展开：启动器选择（<code>--launcher</code>）、版本升级、手动 5 行 JSON 配置与安全边界</strong></summary>

- **零手动启服务原理**：两端指向同一个项目目录即共享同一份隔离库。`memweave-mcp --project .` 自动复用同项目已验证的本地守护服务，否则直接以 SQLite WAL 模式打开并随客户端启停。Windows 用户也可直接双击 [Start MemWeave.cmd](<Start MemWeave.cmd>) 启动 Codex 集成。
- **选择启动器**：`--launcher auto` 与 `--launcher pinned` 默认固定当前可执行路径；为防 `uvx` 临时缓存被回收，向导会拒绝把易失路径写死。需要便携 `uvx` 配置时运行 `memweave setup --project . --launcher uvx --replace` 预览确认后再 `--apply`（自检在本机解释器中离线完成，不触发 `uvx` 联网；IDE 运行时需在 `PATH` 中找到 `uvx`）。已有全局命令可用 `--launcher portable`（与 `--portable` 等价）。
- **先预览再替换 & 密钥绝不落盘**：去掉 `--apply` 即可先核对 `data_egress` 与目标文件；已有不同注册默认拒写，`--replace` 仅替换选中的 `memweave` 项，不动同文件其他 MCP 服务。项目 MCP 只从启动进程环境读取所需变量，**绝不读项目 `.env`**；`local` 与 `openai`、E5（384 维）与 BGE-M3（1,024 维）均使用独立库，详见 [七档预设指南](docs/LOCAL_PRESETS.md) 与 [模型来源与校验表](docs/THIRD_PARTY_MODEL_NOTICES.md)。
- **升级方式**：uv 用户跑 `uv tool upgrade memweave-ai`，pip 用户在原虚拟环境跑 `pip install -U "memweave-ai[local-embed]"`；旧源码环境迁移建议新建独立环境后再替换注册。
- **手动初始化与 5 行便携模板**：省略预设的 `memweave init .` / `memweave init . --apply` 始终走纯 BM25 空档；如果客户端从项目根目录启动且能找到全局 `memweave-mcp`，可直接粘贴以下 5 行配置运行 `memweave-mcp --project . --agent-id antigravity`（另一端可把 `antigravity` 换成 `codex` 或 `cursor`）：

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

如果你不是在配 IDE，而是想**在浏览器里亲手玩长对话记忆**，或者给自己的**聊天机器人 / 个人 Agent / 自动化脚本**接一个靠谱、可溯源的记忆底座，直接走下面这三条捷径：

### 1. 浏览器双轨可视化：真库控制台 `memweave studio` 与零配置演示台

- **直连真实项目 / 聊天库（推荐，严格物理只读）**：在项目根目录运行 `memweave studio`（或用 `memweave studio --db-path your.sqlite3` 指定任意库），默认仅监听本机回环 `127.0.0.1:8765` 并自动打开浏览器（支持 `--no-browser`、`--no-verify`、`--port 0`）。
  - **与正在干活的 IDE 零写锁冲突**：内存重放已提交 WAL 前缀，绝不修改数据库、缺库不偷建空库，且内置严格同源/CSP 防跨站偷读；
  - **三大视图一目了然**：① **编程决策与代码失鲜看板**（`NEEDS_REVERIFY`/`OK`/`UNKNOWN` 状态灯、版本演化链与一键复制核验提示词）；② **长对话时光回放与知识档案**（`as_of` 零未来泄露回放、原话流检索、`entity_dossiers` 实体档案与 `session_scenes` 主题场景）；③ **隐私体检与脱敏导出**（`doctor` 外发清单 + 一键下载脱敏 Markdown / JSON 审计报告），顶栏支持中/英切换与可选 3 秒自动刷新。
- **零配置先试玩演示库**：在任意干净目录直接跑一行 `memweave`，打开 [MemWeave Studio](http://127.0.0.1:8000/)（默认 `fake` 演示模式，与真实项目库完全隔离），无需 API Key 即可亲手试玩版本更正、并发拦截与时间线回放。

### 2. 三行 Python 嵌进自己的 Agent（零 HTTP 端口）

在运行脚本的 Python 虚拟环境中安装 `pip install "memweave-ai[local-embed]"`（注意：`uv tool install` 为 CLI 独立建环境，不会给当前项目解释器装 SDK）。

无需另起 FastAPI 服务——复制前 3 行就能在空目录直连本地 SQLite 查记忆；跑完下面整段示例（已在 [契约测试](tests/test_readme_examples_contract.py) 中断网实跑），一次体验 **Coral → Jade 更正、事件幂等重放、`src/build.py` 改动触发 `needs_reverify`、`get_source_turn` 原话核对与 `as_of` 时光回放**：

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

> 离开 `with` 自动释放连接，全程不监听端口。`source_type` 记录调用方声明的来源身份，关键结论随时可凭引用直溯原始发言。

### 3. 共享 HTTP 服务、多轮聊天流式接口与离线验货

需要多进程共享本机服务，或在团队/多用户聊天应用里启用流式 `/chat`、离线认知巩固（Observer / Reflector 生成实体档案与主题场景）及 **PostgreSQL 16 + `pgvector`**？展开下面即可：

<details>
<summary><strong>展开：独立本机 HTTP 服务启动命令 &amp; 30 秒离线六步验货（<code>smoke_local.py --summary</code>）</strong></summary>

**多进程共享独立回环 HTTP 服务**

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

其他进程通过 `MemWeaveClient("http://127.0.0.1:8000")` 连接。`local` 模式下由你的应用自行生成回答，内置聊天与在线整理接口会返回 `503 local_mode_unsupported`；若需要托管聊天与 PostgreSQL 16 + `pgvector`，请显式切换 `openai` 模式，详见 [七档预设指南](docs/LOCAL_PRESETS.md)。

**30 秒离线六步全链路验货（源码目录运行 `python -B scripts/smoke_local.py --summary`，0 外联、0 写用户库）**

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

MemWeave 把**不可变原话表、FTS5 词法索引和可选 `sqlite-vec` 向量**收在同一个 SQLite 事务里，消除多库同步漂移；每次召回交付前都经过租户/任务隔离、淘汰源屏蔽、时点硬过滤与有界预算装配。

![MemWeave 本地优先双时态可审计记忆引擎架构](docs/assets/architecture_zh.png)

### 一眼分清三种模式与七档预设

先选运行模式，再在 `local` 模式下按需挑预设（装完随时能用 `memweave doctor --json` 复核 `data_egress`）：

| 模式 | 从哪里进入 | 数据去哪 & 有没有 API 费 |
| --- | --- | --- |
| `local` | IDE 项目 MCP 或本地嵌入式 SQLite | 空档与离线档 **0 外发、¥0 费用**；显式切到查询或认知档时才向你配置的提供方发对应片段 |
| `fake` | 干净目录直接跑 `memweave` 打开 Studio | 零配置模拟演示，与你的项目库完全隔离 |
| `openai` | 显式选择兼容 OpenAI 的云端服务 | 对话、嵌入、整理走你配置的云端服务并产生费用（可搭 PG16 + `pgvector`，不叠加本地预设） |

| 你的真实需求 | `MEMWEAVE_LOCAL_PRESET` | 本地模型体积 | 隐私与费用一句话 |
| :--- | :--- | :---: | :--- |
| **精确查文件名、命令、工单号、报错码** | 留空 或 `local-fast` | `0 MB` | **100% 本地离线**（SQLite FTS5 BM25，¥0） |
| **换一种说法也要找回历史原话** | `local-hybrid` | `~135 MB` (E5) | **模型缓存后 100% 本地离线**（词法 + CPU 向量融合，¥0） |
| **超长多会话线索综合 / 离线沉淀档案** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **显式授权启用**：按档发送问题、候选片段或授权整理窗口（其中 `cognitive-offline` 检索阶段纯离线） |

![七档预设数据外发边界与三端契约统一矩阵](docs/assets/presets_egress_zh.png)

---

## 支持的编程助手与 MCP 工具

通过标准 MCP 协议（`POST /mcp` 与 `memweave-mcp` stdio 共享 **11 个工具**）和项目 Hook，无需换掉你顺手的编辑器：

| 客户端 / 入口 | 集成方式 | 快速指南 |
| :--- | :--- | :--- |
| **Codex** | Windows 一键启动器（[Start MemWeave.cmd](<Start MemWeave.cmd>)）+ 项目隔离库 + Stop 断点续传 Hook + MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | 原生 MCP（HTTP / stdio）接入与项目记忆指令模板 | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | MCP 工具配置与跨会话任务回查规则 | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | 插件 `v0.13.0` · `memweave init` 项目级 stdio 接入，共享决策与原话 | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
| **WPS Comate** | MCP 工具接入配置 | [integrations/wps-comate/README.md](integrations/wps-comate/README.md) |

服务同时暴露 [MemWeave Studio](http://127.0.0.1:8000/) 与 [OpenAPI 文档](http://127.0.0.1:8000/docs)，兼容 MCP 协议日期版本 `2026-07-28`、`2025-11-25`、`2025-06-18`、`2025-03-26` 与 `2024-11-05`。

<details>
<summary><strong>展开查看全部 11 个 MCP 工具速查表</strong></summary>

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

> 我们不刷榜、不藏短板，所有基准均可溯源复核：代码仓确定性对比基准 **Ext-2a / Ext-2b** 可在本地 ¥0 离线复现；长对话云端问答盲测数据来自 **`v0.9` 系列冻结实验**（`v0.10.0` 至 `v0.13.0` 专注本地工程、离线检索、可视化审计与分发，未重跑云端问答）。

### 1. 代码仓决策演进与防污染对比（Ext-2a / Ext-2b · ¥0 离线可复现）

在 5 个独立多提交真实 Git 沙盒仓库（`Ext-2a` 冻结测试集 64 题，统一 `1,800` Token 预算与同款离线 E5 权重）上，同场对比了截断窗口、纯 BM25、纯向量 RAG、**时间衰减向量 RAG** 与 MemWeave：

| 关键能力（Ext-2a `v0.12.0` 盲测基线） | 窗口 / BM25 / 纯向量 / 时间向量 | MemWeave（Fast / Hybrid） |
| :--- | :--- | :--- |
| **方案推翻 · 旧约束污染率 ↓** | BM25 / 纯向量 / **时间向量全都 `9/9`（100% 污染）** | **`0/9`（0% 污染）**，现值 `9/9` 全中 |
| **`as_of` 历史回溯 & 未来泄露 ↓** | 4 条对照组全部 **`5/5`（100% 未来泄露）**，精确还原 `0/5` | **`5/5` 精确还原，`0/5` 未来泄露** |
| **真实 Git 代码锚点失鲜 `NEEDS_REVERIFY`** | 均不支持 | **`15/15` 检出与精确原因 · 兄弟文件 `0/5` 误报 · 缺证 `0/10` 误判 OK** |
| **并发拦截 · 事务幂等 · 原话逐字溯源** | 原生不支持 | **`5/5` 过期写拦截 · `5/5` 幂等 · `194/194` 引用逐字一致** |

![六组在相同预算下的文本检索、代码锚点及单查延迟](docs/assets/coding_ext2_zh.png)

- **坦诚披露与 `v0.12.1` 补尾进展**：`Ext-2a` 盲测也揪出了 `v0.12.0` 的真实短板——面对无槽位自由文本，同款 E5 纯向量拿了 `5/5`，`v0.12.0` 的 `local-hybrid` 因硬阈值与闲置预算限制仅拿 `1/5`。`v0.12.1` 针对 `local-hybrid` 加入**单调空结果救援 + 闲置预算尾部语义追加**（物理隔离，不影响其他预设）：在外部已消费 **LoCoMo P0 离线回放**中完整覆盖由 `33/93 (35.48%)` 升至 **`36/93 (38.71%)`（`+3` 题 / `+4` 来源）**，**LongMemEval-S `69` 题 0 退化**，`query-pro` / `cognitive-offline` 各 `194/194` 逐字节零漂移；非盲同尺参考 `Ext-2a test` 无槽自由文本升至 `5/5`、换词升至 `3/5`（新建 `Ext-2b` 因题面共享词触发天花板，含纯 BM25 在内全员 `10/10`，仅证实 0 退化与 0 污染）。完整数据与离线复现命令见 [Ext-2a 报告](docs/BENCHMARKS_CODING_EXT2.md) 与 [Ext-2b 报告](docs/BENCHMARKS_CODING_EXT2B.md)。

### 2. LongMemEval-S 未见 50 题（`v0.9` · 10 万 Token 长对话记忆）

| Base BM25（默认基线） | Offline（零查询 LLM） | Full（E5 双层认知） | QueryOnly-4800（¥0 写入） |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- 在 43 道带逐轮强标的题目中，`QueryOnly-4800` 召齐 **41/43** 完整证据（齐证与答对分别计数；双集裁决、引文可见性与时点隔离审计明细见 [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)）。

### 3. LoCoMo `conv-50` 100 道新题：省了 79% Token，为什么账单有时反而更贵？

| 严格得分指标 | T0 全文 (23.6k tok) | T1 早期查询 | T4 Full-E5 | T5 BGE（¥0 写入） |
| :--- | :---: | :---: | :---: | :---: |
| **严格答对数 / 100** | `79` | `68` | `72` | **`74`** |
| **阅读输入相对全文** | 基准 | `−94.86%` | `−78.53%` | **`−78.98%`** |

- `T5` 相对 `T0` 的配对差与 95% 置信区间为 **`−5 [−13, +3] pp`**（单段长对话不足以推断跨项目通用等效）。
- **说句大实话：前缀缓存会反转成本排序**。在百炼平台实测中，全文轨 `T0` 有 **98.87%** 阅读输入命中前缀缓存，百题估费仅 **`¥0.233`**，而带 `Listwise Selector` 的 `T5` 为 **`¥0.885`**（**`3.80×`**，因 `Listwise Selector` 占检索 LLM 费 **94.2%** 且缓存命中为 0）。反过来，在**低缓存复用或前缀频繁变动**场景（按输入全未命中缓存算），`T5` 估费上界 **`¥1.398`** 就低于 `T0` 仅输入下界 **`¥2.358`**。**Token 省了，不等于账单一定更便宜**——这也是为什么 MemWeave 默认先给你 ¥0 纯离线档。

![分开呈现两次实验的正确数、总体失败与缓存成本反转](docs/assets/benchmarks_zh.png)

---

## 本地性能与部署边界

![本地 SQLite 引擎实测性能、19.9 秒零 Key 起步拆解与双后端边界](docs/assets/performance_zh.png)

| 维度 | 实测数字与坦诚边界 |
| :--- | :--- |
| **单机热查延迟** | CPU E5 混合检索 + 认知离线档，10k 原话热查 P95：Auto **`52.2 ms`**、MCP **`84.6 ms`**（预热 10 次、测 80 次）；另一项独立 SQLite 合成库（3,600 活跃槽 / 2,100 历史版本）旧槽筛选 P95 **`43.8 ms`**（预热 8 次、测 60 次）。仅代表单机实测，**不承诺并发 QPS SLA**。 |
| **3 分钟零 Key 实测** | `v0.10.0` 在全新隔离目录（预置依赖，不含首次联网下载）完成 venv + 安装 + `memweave doctor` + 6 步冒烟 + 真实服务 SDK 启停共 **`19.934 s`**（远低于 180 s 门槛，0 外联）。 |
| **后端与安全边界** | `MEMWEAVE_MODE=local` 与 7 档预设限定 **SQLite**；**PostgreSQL 16 + `pgvector`** 通过 `fake` / `openai` 服务端模式使用。默认面向可信本机隔离库，勿暴露未鉴权端口；多人共享部署前须补齐身份-作用域绑定与清除策略（见 [SECURITY.md](SECURITY.md)）。 |
| **CI 与本地验收口径** | [公开 GitHub Actions](.github/workflows/ci.yml) 覆盖 Python 3.11–3.13 基础测试、许可与版本校验及 Docker PostgreSQL 16 + `pgvector` 对等测试。`v0.11.0` M1 本地验收中，`local-embed` 扩展与 Docker PG16 矩阵各通过 `1,234/1,234` 项（含 61 项显式 `postgres` 用例）；默认 BM25 `648/648` 包与基线逐字节一致。 |

---

<div align="center">

[更新记录 (CHANGELOG)](CHANGELOG.md) · [贡献指南 (CONTRIBUTING)](CONTRIBUTING.md) · [安全报告 (SECURITY)](SECURITY.md) · [Apache-2.0 许可证 (LICENSE)](LICENSE)

</div>
