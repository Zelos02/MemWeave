# 在 Windows 的 Codex 中使用 MemWeave

## 零端口项目接入

使用 Python 3.11+，通过 `uv tool install memweave-ai` 安装后，在项目根目录预览配置。Codex 按需通过 stdio 启动 MCP，无需单独启动 HTTP 服务。

```powershell
memweave init . --clients codex
```

只需 MCP 时，核对预览后运行 `memweave init . --clients codex --apply`。如需同时接入项目规则与自动钩子，改用以下流程。

```powershell
memweave setup --with-automation --project . --clients codex
# 核对文件、钩子与 data_egress 后再写入
memweave setup --with-automation --project . --clients codex --apply
```

重新打开项目，在 Codex 中确认接入的 MCP 和钩子权限。保存一条项目决定，新开会话召回，再按引用核对原话。每个项目只保留一套接入配置。

## Legacy HTTP Server Mode（兼容模式）

已有 HTTP 部署（如 `:8000`）可沿用原配置。以下 Windows 启动器管理独立的回环服务，实际端口以启动器为准。

1. 安装并登录 Codex 桌面应用，准备 Python 3.11+。离线部署需要已有项目 `.venv`，或在项目根目录的 `wheelhouse/` 备好适配本机 Python 的项目依赖及构建工具（含 setuptools ≥77）。本地模式安装使用 pip 的 `--no-index`。
2. 双击仓库根目录的 `Start MemWeave.cmd`。首次无 `.env` 时选 **[1] Local mode**，只写入 `MEMWEAVE_MODE=local`，无需模型 API Key。选 [2] 才需要填写兼容 OpenAI 的服务设置。已有 `.env` 不会被覆盖。
3. 首次进入 **Settings → Hooks** 审查并信任本项目的 `SessionStart`、`UserPromptSubmit`、`Stop`。保存一条进度后新建对话，通过 `memweave_recall_context` 找引用，再用 `memweave_get_source_turn` 按 `turn_id` 核对原话。项目移到别处后，在新目录重跑启动器以更新项目路径。

启用后，Codex 开始或恢复会话时会加载近期项目进度，提交任务时会查找相关记录。完成实质工作后，`Stop` Hook 会保存检查点。计划、普通问答和无变化的状态汇报可以跳过。可通过 MCP 查阅相关证据和原始来源。项目内的记忆会跨聊天保留。 [Codex Hooks](https://learn.chatgpt.com/docs/hooks)

### 先核对预设

在与启动器相同的项目环境运行 `memweave doctor` 或 `memweave doctor --json`，核对模式、预设来源、模型缓存、外发范围和预算。需要检查指定库时加 `--db-path PATH`。诊断只读，不启动服务。未指定模式时，通用 CLI 的默认值为 `fake`。

从 0.10.0 起，local 下 Hook 会和启动器、服务端一样展开 `MEMWEAVE_LOCAL_PRESET`。用户显式配置优先。宽档可自动启用首尾查询，认知档的双粒度上下文会保留事实、观察和原话证据。Auto 默认 1,250 token，宽档 2,400。SDK 省略预算时沿用服务端 MCP 配置。请在开启模型增强前查看 `data_egress` 并确认授权。

### 可选的混合检索

本地模型、校准条件和单项覆盖参见[预设配置](../../docs/LOCAL_PRESETS.md)。切换档位前请停止现有服务。fake 和 openai 可显式选择 SQLite 向量存储，这不会把 OpenAI 推理切换到本地。

默认 local 使用纯词法检索。按[本地预设指南](../../docs/LOCAL_PRESETS.md)准备模型与依赖后，先停止旧服务，再设置 `MEMWEAVE_LOCAL_PRESET=local-hybrid` 并启动。Codex 钩子和 MCP 共用一个 CPU 模型与服务。混合模式支持回填已有原话，清空预设、撤销显式向量配置并重启即可回退。

### 检查安装

从项目目录运行以下任一命令。

```powershell
& '.\Start MemWeave.cmd' -CheckOnly
& '.\Start MemWeave.cmd' -NoOpen
& '.\Start MemWeave.cmd' -Disable
.\.venv\Scripts\python.exe -B integrations\codex\launcher.py status
```

- `-CheckOnly` 只检查依赖、模型配置和 Codex 接线。它不启动服务，也不请求模型。
- `-NoOpen` 安装依赖和项目级配置后退出，适合从已有的 Codex 窗口安装。
- `-Disable` 移除本项目的 Codex 接线并停止本机服务。在已打开的会话里，Hook 和 MCP 也会停止自动启动。双击启动器即可重新接入，已保存的进度仍可使用。
- `status` 查看项目服务状态。尚未批准 Hooks 时，请在桌面端完成上面的批准步骤。多个会话共用一个仅监听本机的服务。

Windows 默认把运行目录放在 `%LOCALAPPDATA%\MemWeave` 下，按项目区分。设置 `MEMWEAVE_CODEX_HOME` 可指定独立位置。三个模式各有自己的数据子目录。local 在 `local/memweave.sqlite3` 保存任务记忆，在 `local/checkpoints.sqlite3` 保存钩子进度。服务只监听 `127.0.0.1`，每次启动生成新的本机鉴权令牌，请勿分享运行目录中的 `server.json`。

本地检索使用原版 SQLite FTS5 BM25。未缓存分词表时使用 UTF-8 字节保守计数，不联网下载。聊天、向量重建和模型巩固接口返回 503。Codex 桌面应用本身的联网需求独立于 MemWeave。

回退前先运行 `.\.venv\Scripts\python.exe -B integrations\codex\launcher.py stop`，再将项目模式恢复成原值并重新启动。环境变量优先于 `.env`。未指定时仍为 `fake`，已有服务配置可以继续使用 `openai`。切换模式不会迁移或删除已有数据。

安装器在项目 `.codex/config.toml` 中维护一段本机路径配置，保留该文件里的其他设置。项目未配置 MCP 启动等待时，安装器设为最多 5 秒，给首次冷启动留出时间。Codex 的会话事件由 `memory_hooks.py` 处理，`launcher.py` 管理本地服务和 MCP 转发。其他工具可继续使用 MemWeave 已有的 HTTP 或 stdio MCP 接口。
