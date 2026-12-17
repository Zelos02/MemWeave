# 本地检索预设

[中文首页](../README.md) · [English README](../README_EN.md) · [实测与限制](BENCHMARKS_V09.md) · [更新记录](../CHANGELOG.md)

在 `MEMWEAVE_MODE=local` 下，留空 `MEMWEAVE_LOCAL_PRESET` 会沿用原版 SQLite FTS5 BM25。只需要精确查找文件名、工单号或命令时，从这里开始。想召回不同说法的同一件事，再考虑本地向量。需要处理跨会话的版本变化时，可在获得授权后启用整理。

## IDE 项目接入与切换

安装脚本优先安装 `.[local-embed]`，在模型校验通过后推荐 `local-hybrid`。缺少 E5 时交互询问下载许可。未获许可、下载失败或扩展不可用时，默认安装退回 `local-fast`。Windows 可用 `-FastOnly`，Shell 可用 `--fast-only`。独立向导根据本机依赖与缓存推荐档位。`memweave init .` 和 `memweave-mcp --project .` 省略预设时仍用 BM25。

激活虚拟环境后进入目标项目。以下两行预览和应用同一项切换，按需加 `--clients cursor` 或 `--clients codex,antigravity,cursor`。

```sh
memweave setup --project . --preset local-hybrid --replace --json
memweave setup --project . --preset local-hybrid --replace --apply
```

- 默认拒绝冲突。`--replace` 更新指定客户端的整个 `memweave` 项，保留其他 MCP 服务。应用前回读配置，逐文件原子写入，跨文件不保证整体回滚。重载所有客户端，发现不兼容的旧服务时先将其停止。回退时把预设换为 `local-fast`。
- 项目 MCP 按启动参数选档，不加载项目 `.env`。空档和两个离线档不读取 `CHAT_*`。另外五档只从启动进程获取所需的聊天提供方设置。预览 `data_egress` 时可检查 `modules`、`data` 和 `required_env`。配置文件中不要保存密钥。
- 显式切换云端可预览 `memweave setup --project . --mode openai --replace --json`。配置 `CHAT`、`EMBEDDING`、`CONSOLIDATION` 各组的 `_BASE_URL`、`_MODEL`、`_API_KEY` 后，确认外发授权再加 `--apply`。向导只做本机配置检查，无法证明远端可用。`openai` 与 `local` 分库，不自动迁移。`fake` 用于无配置的 Studio 演示。
- 原有 BM25 记录不会因切档自动补齐向量。项目模式切换 E5 和 BGE-M3 时，在启动客户端的环境中为每个项目和模型选择单独的 `MEMWEAVE_PROJECT_HOME`，同项目的客户端使用同一目录。保留原库，按授权范围重建。

## 独立服务的生效配置

在启动服务所用的环境和目录运行 `memweave doctor`。未配置模式时为 `fake`，要使用本地引擎请显式设置 `MEMWEAVE_MODE=local`。七档均限定 SQLite。PostgreSQL + pgvector 用服务端模式。

```sh
memweave doctor --json
memweave doctor --env-file demo.conf --db-path demo.sqlite3
```

- 逐项查看 `settings_sources`、`budgets`、`data_egress` 和 `dependencies`。配置值依次取自进程、指定文件、预设或默认值。诊断不会下载模型或探测端点。缺依赖、缺模型、尚无场景记录时查看 warnings。无效预设或冲突配置会返回非零状态。
- `--db-path` 只指定要检查的 SQLite 文件。缺库不创建，缺表不迁移。为避免生成 WAL 辅助文件，计数只读主文件的已检查点内容，活动 WAL 中的新记录可能尚未计入。PG 只报告是否配置 DSN。
- 从 0.10.0 起，同步和异步 SDK 的 `recall_context` 省略 `token_budget` 或 `limit` 时，与直接调用 MCP 一样由服务端取值。空档为 1,800 token / 8 条，宽档弹性 L3 在有效预算至少 3,200 时可达 4,800 / 30。调用方仍可单独降低任一上限。Codex Hook 同源展开预设，按 Auto 预算装配。MCP 返回 `context_markdown` 和 `citations`，双粒度 Hook 会保留有内容的 `active_facts`、`observations` 和 `evidence`。

## 选择一档

成本指记忆层的聊天模型调用。CPU 推理和磁盘仍会消耗本机资源。下表的延迟描述针对检索路径，应用最终生成回答的时间另计。

| 预设 | 模型 | 写入整理 | 查询调用 | 主要等待时间与适用场景 |
|---|---|---|---|---|
| `local-fast` | 无 | 无 | 无 | 只查本机词法索引，适合低延迟精确检索 |
| `local-hybrid` | E5 | 无 | 无 | 增加 CPU 编码和向量搜索，适合离线语义检索 |
| `query-pro` | E5 | 无 | 规划、精选 | 需要等待模型响应，适合不做后台整理的多线索查询 |
| `query-pro-bge` | BGE-M3 | 无 | 规划、精选 | 较大本地模型加查询调用，适合短消息多、可用内存充足的任务 |
| `cognitive-offline` | E5 | V2、反思 | 无 | 成本集中在整理时，已整理记录可离线检索 |
| `cognitive-full` | E5 | V2、反思 | 规划、精选 | 整理和查询两阶段都依赖模型，适合跨会话追踪事实变化 |
| `cognitive-compact` | E5 | 紧凑整理、反思 | 规划、精选 | 实验档，适合评估批量整理成本，LoCoMo 非劣效门槛未通过 |

前两档默认 MCP / Auto 预算为 1,800 / 1,250 token。后五档为 4,800 / 2,400 token，支持弹性原话预算和同会话相邻发言。相邻发言需通过权限、时间、失效和人物冲突检查。认知三档还会从派生事实、场景中追溯候选原话。预算是上下文上限，LLM 的指令、提问、规划和回答等另计。

## 安装和第一次启动

在已激活的 Python 3.11+ 虚拟环境中，从仓库根目录运行。空预设和 `local-fast` 只需 `pip install -e .`。其余六档需要可选依赖。

```sh
pip install -e ".[local-embed]"
```

将以下两行放进本地配置，或通过启动进程的环境变量设置。完整示例见 [配置模板](../.env.example)。先用独立的测试库验证，已有配置请只编辑所需项。

```dotenv
MEMWEAVE_MODE=local
MEMWEAVE_LOCAL_PRESET=local-fast
```

用 `python -m memweave --host 127.0.0.1 --port 8000` 启动服务。Codex 用户可参阅 [Windows 启动和项目接入](../integrations/codex/README.md)。预设仅适用于 local 模式。在 fake 或 openai 模式，请留空该项。

## 准备离线缓存

`memweave model status --json` 检查本地依赖和文件摘要。以下准备命令按需选一条。终端下载会请求确认，非交互下载须显式加 `--yes`。`--model-dir` 只从本机导入，支持下方目录树、同一目录中的原始文件名或带前缀的 Release 附件名。`--cache-dir` 可指定目标目录，使用时让启动环境指向同一缓存。

```sh
memweave model download e5
memweave model download bge
memweave model download e5 --model-dir ./models
memweave model download e5 --source huggingface
```

默认 `--source auto` 按文件先尝试 GitHub `models-v1`，不可用时再尝试 Hugging Face 固定提交。`--hf-mirror` 可将备源换成可信 HTTPS 镜像。`--source github-release` 和 `--source huggingface` 各自只用指定来源。摘要错误、非法跳转或证书验证失败直接终止。安装器配 `--wheelhouse` 和 `--model-dir` 可完全离线安装。见[第三方声明和附件校验表](THIRD_PARTY_MODEL_NOTICES.md)。

默认缓存根目录为 `~/.cache/memweave`，也可以设置 `MEMWEAVE_LOCAL_EMBED_CACHE_DIR`。模型准备与运行分开。在可联网的准备机上取下表固定版本的两个文件，将它们复制到目标机对应的模型目录。权重源文件位于仓库的 `onnx/` 子目录，放入本地缓存时与 `tokenizer.json` 同级。

| 模型与磁盘用量 | 固定权重 | 固定分词器 |
|---|---|---|
| E5，384 维，约 135 MB | [INT8 ONNX](https://huggingface.co/intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3/onnx/model_qint8_avx512_vnni.onnx) | [tokenizer.json](https://huggingface.co/intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3/tokenizer.json) |
| BGE-M3，1,024 维，约 585 MB | [Xenova INT8 ONNX](https://huggingface.co/Xenova/bge-m3/resolve/4de13258303883538bd53b696b452bf8099f0858/onnx/model_int8.onnx) | [tokenizer.json](https://huggingface.co/Xenova/bge-m3/resolve/4de13258303883538bd53b696b452bf8099f0858/tokenizer.json) |

```text
<cache>/
  intfloat/multilingual-e5-small/
    model_qint8_avx512_vnni.onnx
    tokenizer.json
  BAAI/bge-m3/
    model_int8.onnx
    tokenizer.json
```

只需准备所选模型。运行时只读本地文件，使用 CPU 推理，缺文件或 SHA-256 不符会报错。固定摘要及模型标识见 [local_embed.py](../src/memweave/local_embed.py)。可在服务启动前验证当前向量档。以下命令只加载本机模型，不访问对话库。

```python
from memweave.config import Settings
from memweave.local_embed import LocalONNXEmbedding

cfg = Settings.from_env()
assert cfg.mode == "local" and cfg.local_embed
encoder = LocalONNXEmbedding(cfg.local_embed_model, cfg.local_embed_cache_dir)
print(cfg.local_preset, encoder.dimension)
```

**换模型时保留原库。** E5 和 BGE-M3 的向量维度、池化方式、指纹不同。先停服务并备份，给目标模型指定独立的 `MEMWEAVE_SQLITE_PATH`，从有权使用的原话重新建索引。对尚无向量索引的词法库副本，可在启动向量档后使用 `POST /api/v1/admin/rebuild-vector-index`，按本机配置附鉴权头。遇到模型指纹冲突时，请切回原模型或换用干净副本。单纯复制带旧向量的库再改模型名无法完成迁移。

## 控制数据外发

- 空预设、`local-fast` 和 `local-hybrid` 在默认配置下不请求聊天服务。两个命名离线档会在解析时去除 `CHAT_*`。
- 查询档需要在本机安全配置 `CHAT_BASE_URL`、`CHAT_MODEL` 和 `CHAT_API_KEY`。使用支持聊天补全和结构化 JSON 输出的 HTTPS 接口。规划器接收问题，精选器会接收问题及授权候选片段。原话保存在本地不代表查询过程完全离线。
- 认知档的 Observer 会提交获授权的原话窗口与相关旧事实，Reflector 会处理事实与摘要。`cognitive-offline` 的离线承诺只覆盖查询阶段。请先确认数据外发权限。
- 本地服务选择认知档后会初始化整理组件。应用需要针对已授权作用域显式调用整理，单纯切换预设不会自动对存量库发起付费整理。以下是应用已持有本地记忆服务对象 `memory` 和 `scope` 时的调用顺序。运行这两步可能产生费用。

```python
async def organize(memory, scope):
    observations = await memory.observer.consolidate(scope)
    reflection = await memory.reflector.consolidate(scope)
    return observations, reflection
```

## V2 与 Compact 互切

0.10.0 的 Observer 在原审计表中记录每个已提交片段的字符半开区间。切档只补未覆盖区间，锁内拒绝正长度重叠的并发提交。旧 `observer/v1` 仅记录起点，按每段 8,000 字符保守读取。旧 Compact 宽窗的实际终点无法从起点推断，升级后首次整理可能重复处理部分文本。无需迁表或清空历史。使用新游标后请避免与只能识别旧格式的整理进程混用。

## 独立服务的覆盖参数和回退

进程环境变量优先于本地配置文件，显式单项值优先于预设。旧版模板中的 `MEMWEAVE_LOCAL_EMBED=0` 等设置也会覆盖预设。升级时应检查并移除不再需要的显式值。

例如，保留 E5 查询档的弹性预算和规划，关闭邻句扩展并缩小 MCP 包。

```dotenv
MEMWEAVE_MODE=local
MEMWEAVE_LOCAL_PRESET=query-pro
MEMWEAVE_SESSION_NEIGHBORS=false
MEMWEAVE_CONTEXT_BUDGET=3200
```

精选要求 E5 的 `MEMWEAVE_LOCAL_FUSION_V2` 或 BGE-M3 的 `MEMWEAVE_LOCAL_CALIBRATED`，两者都须启用本地向量并关闭额外重排和自适应跳转。显式关闭所需前置条件后，预设附带的精选也会关闭。强制打开不兼容的组合会报错。

仅使用预设时，将 `MEMWEAVE_LOCAL_PRESET=` 留空并重启即可回退。若还设置过单项覆盖，先移除这些覆盖和显式的 `MEMWEAVE_VECTOR_BACKEND=sqlite_vec`，保持 `MEMWEAVE_MODE=local`。切换过库路径时也要恢复原路径。回退不要求删除数据库、配置文件或模型缓存。
