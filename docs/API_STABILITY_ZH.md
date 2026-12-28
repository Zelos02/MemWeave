# MemWeave 1.x API 稳定性

[English](API_STABILITY.md) · [升级指南](UPGRADING_ZH.md) · [English upgrade guide](UPGRADING.md)

## 1. 版本与弃用

本承诺自 `v1.0.0` 起生效。修订号用于契约内的缺陷修复，次版本可增加兼容行为，主版本可引入有说明的破坏性变化。`1.x` 的弃用公告会在变更记录中列出替代接口和迁移方法，至少留出一个完整次版本周期（`1 minor`），并在整个 1.x 系列保留原行为。最早仅允许在 `v2.0.0` 移除。

## 2. 第一层 · Stable

| 公开面 | 客户端可以依赖的行为 |
| --- | --- |
| Python SDK | 20 个导出，每端 33 个公开方法、签名和 `py.typed` |
| REST | 4 条探针及协议路由、18 个版本化端点、权限与错误语义 |
| MCP | 5 个协议版本、11 个工具、4 个资源、6 个模板、3 个提示词 |
| CLI | 3 个入口、2 个版本选项、15 个顶层命令、6 个 PG 一级命令 |
| 持久化 | 2 个 JSON 结构、2 种归档格式、双库向前迁移 |
| 发行 | 默认有序 18 标签、构件内容及发行校验 |

### 2.1 Python SDK

从 `memweave` 导入。公开入口为 `MemWeaveClient`、`AsyncMemWeaveClient`、`Scope`、`MemWeaveAPIError` 和 `__version__`。两端的 `local` 工厂均同步调用，分别使用 `close` 或 `aclose` 关闭。`chat_stream` 返回同步或异步流。快照记录参数名、顺序、种类、默认值和类型注解。

以下为 15 种结果类型。

`ChatReply`, `HealthStatus`, `IndexResult`, `IngestEventResult`, `MCPPromptList`, `MCPPromptResult`, `MCPResourceList`, `MCPResourceResult`, `MCPResourceTemplateList`, `ReadinessStatus`, `RecallContextResult`, `SessionSummaryResult`, `StrategyComparison`, `TaskStateResult`, `TurnList`.

### 2.2 REST

`GET /healthz` 检查进程存活，`GET /readyz` 在不可用时返回 503，`GET /metrics` 按配置的访问策略提供指标，`POST /mcp` 处理 JSON-RPC。下列方法的相对路径均以 `/api/v1/` 为前缀。

| 方法 | 相对路径 |
| --- | --- |
| GET | `profiles`, `tasks/{task_id}/history`, `turns`, `turns/{turn_id}`, `sessions/summary`, `tool-results/{result_id}`, `admin/consolidation-status`, `eval/latest` |
| PATCH | `tasks/{task_id}/state` |
| POST | `chat/stream`, `memories`, `memories/search`, `context/relations`, `context/compare`, `admin/rebuild-vector-index`, `admin/consolidate`, `admin/compact`, `admin/demo` |

启用认证时，使用 `Authorization: Bearer` 携带配置的令牌。凭据缺失或无效返回 401，角色、租户或来源被拒绝返回 403。常见状态包括成功 200、资源不存在 404、冲突 409、请求体过大 413、校验错误 422，以及速率或并发超限 429。响应带有 `Retry-After` 时按其指示等待。重放写请求前先核对写入结果。

### 2.3 MCP

`server/discover` 对应 `2026-07-28`，`initialize` 对应 `2025-11-25`、`2025-06-18`、`2025-03-26` 或 `2024-11-05`。通过 `tools/list` 读取当前作用域的必填参数。已绑定项目可以提供默认作用域字段。

| 工具 | 结果 |
| --- | --- |
| `memweave_search_memory`, `memweave_search_turns`, `memweave_get_source_turn` | 可见记忆、匹配轮次与原始来源 |
| `memweave_get_task_state`, `memweave_update_task_state`, `memweave_get_task_history` | 带版本状态、条件写入与审计轨迹 |
| `memweave_ingest_agent_event`, `memweave_recall_context` | 带来源的事件与带引用的上下文 |
| `memweave_get_entity_dossiers`, `memweave_search_scenes`, `memweave_analyze_context_relations` | 实体摘要、场景与证据关系 |

有有效默认作用域时可只读访问 `memweave://decisions/current`、`memweave://decisions/stale`、`memweave://task/state` 和 `memweave://project/overview`。模板包括上述四条带作用域的路径及两种来源轮次路径。提示词为 `reverify-stale`、`decision-review` 和 `session-handoff`。

### 2.4 CLI

`memweave` 与 `memweave-ai` 均可单独使用 `--version` 或 `-V`，单行输出 `memweave <version>` 并以 0 退出。`memweave-mcp` 通过标准输入输出提供 MCP。

顶层命令

`doctor`, `init`, `setup`, `decisions`, `studio`, `model`, `hook`, `sync`, `import`, `backup`, `restore`, `gc`, `redact`, `projects`, `pg`.

`pg` 分组包含 `status`、`migrate`、`backup`、`restore`、`gc` 和 `redact`。验证命令为嵌套的 `pg backup verify`。`--vacuum` 是 PG 垃圾回收与脱敏的选项。

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功，`sync diff` 有差异也返回成功。钩子可在异常时放行并报告 `unavailable`。 |
| 1 | `sync check` 策略未通过，或 `sync import`、`import` 发生冲突。 |
| 2 | 参数错误、PG 访问被拒、归档损坏或混用 `--version pg`。 |

在支持的命令上使用 `--json`。同时检查退出码和命令对应的 `status`、`counts` 或 `error` 字段。服务选项与维护命令应分开使用。

### 2.5 持久化与发行

`.memweave/decisions.lock.json` 保存 `decisions`，`projects.json` 保存 `projects`，均使用 `schema_version=1`。SQLite 与 PostgreSQL 16 归档均使用 `format_version=1`，`backend` 分别为 `sqlite` 与 `postgres`。归档格式与数据库迁移号互相独立。支持的升级保留旧数据，读取器在写入前拒绝未知的未来格式。

wheel 和 sdist 均包含空标记。从主版本 1 起，`scripts/check_release.py` 要求 Production/Stable 分类器并拒绝 Beta。`scripts/smoke_distribution.py` 默认输出有序的 18 标签 JSON 数组。`--details` 下的扩展检查可继续增加。

## 3. 第二层 · Internal

实现模块 `memweave.core.*`、`memweave.storage.*`、`memweave.api.*`、`cli_*` 和 `*_ops` 可在 1.x 内重组。`/api/studio/*` 与 `/api/import/*` 下的 Studio 和导入路由对公共 OpenAPI 隐藏。守护进程内部写入、`src/memweave/web/*`、调优变量和 `eval/**` 可继续演进。集成请使用上述稳定接口。

## 4. 如何检查变化

CI 将[快照](../tests/fixtures/v1_public_contract.json)与实际接口比较。[契约测试](../tests/test_v1_public_contract.py)与离线及 PG16 恢复测试共同执行。更新快照前须先按兼容规则审查差异。

## 5. 历史测量口径

[变更记录](../CHANGELOG.md)与[基准说明](BENCHMARKS_CODING_EXT2.md)将长对话盲测归于 `v0.9`。`v0.10.0` 的离线上手计时 `19.934 s` 不含依赖下载。`v0.11.0` M1 的 local-embed 与 PG16 各通过 `1,234/1,234` 项测试。`v0.12.0` 的代码基准为 `Ext-2a`。这些测量值仅适用于原版本。
