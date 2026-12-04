# MemWeave v4.4 产品化验收

**v4.4.0 离线验收通过。** REST 与 HTTP MCP 共用 FastAPI 服务、鉴权及存储。实体图与发生时间索引默认双开。新增厂商请求与厂商整理 Token 均为 0。

## 鉴权与租户

- 配置 `MEMWEAVE_API_KEY` 后，`/api/v1/*` 与 `/mcp` 使用恒定时间 Bearer 比较。缺失、错误或重复凭据返回 `401` 和 `WWW-Authenticate: Bearer`。Studio 首页与 `/healthz` 可直接访问。
- `MEMWEAVE_ALLOWED_TENANTS` 接收逗号分隔的租户 ID。请求作用域中的租户须在名单内，REST 和 HTTP MCP 拒绝时返回 `403`，stdio 返回对应工具错误。两个配置留空可按原有方式本地开发。
- Bearer 是部署级凭据。带作用域的数据操作继续按租户、用户、项目和任务授权，后台整理、整理状态与索引重建继续作为部署级操作。

## Streamable HTTP MCP

- `POST /mcp` 通过 FastAPI 生命周期复用 `app.state.memory`。支持初始化、初始化通知、`ping`、工具列举与调用、`server/discover`。请求返回 JSON，通知返回空 `202`。端点无状态，可兼容携带会话头的请求，校验可选协议版本头与请求体上限。对浏览器校验 Origin。 [MCP Streamable HTTP 规范](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
- HTTP 和 stdio 共用七项工具。原 stdio 协议场景通过回归，清单测试增加了新工具。状态更新与事件写入接收 `profile_id`，未知 Profile 返回工具错误。
- `memweave_search_turns` 仅返回本任务可引用原话，`current` 模式应用淘汰来源守卫。`memweave_search_memory(joint=True)` 调用现有联合检索。SQLite 与 PG16 + pgvector 的端到端测试实际命中 FTS、向量、实体图和时间区间，并验证了跨任务原话隔离。

## Python SDK

```python
from memweave import MemWeaveClient, Scope
with MemWeaveClient() as client:
    print(client.chat(Scope(user_id="u", project_id="p", task_id="t", session_id="s"), "继续这个任务").text)
```

`MemWeaveClient` 与 `AsyncMemWeaveClient` 提供对称接口，覆盖健康检查与 Profiles、聊天与逐帧 SSE、记忆检索和写入、任务状态和历史、来源读取、整理与状态查询，以及 `mcp_call`。`ChatReply` 汇总最终文本、轮次、遥测及事件。`MemWeaveAPIError` 保留 HTTP 状态、详情与完整响应，包括 `409` 的乐观锁审计。支持复用调用方持有的 HTTPX 客户端与注入 ASGI/Mock transport。项目元数据与 FastAPI 版本均为 `4.4.0`。离线构建的 wheel 通过隔离安装后的 SDK、MCP 和 Studio 检查。

## 离线验收

| 验收 | 结果 |
| --- | --- |
| PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) / pgvector 0.8.7，全量 pytest | **541 通过，0 失败，0 跳过** |
| 默认双开 Phase 3 | 正确率 1.0，淘汰值污染率 0 |
| 默认双开 Phase 4 fixture | 7/7 |
| 默认双开 fake QA | 跨领域 12/12，旅行 12/12 |
| 外部厂商调用 / 整理 Token | 0 / 0 |
| 保护资产 SHA-256 | **304/304 一致** |

保护清单覆盖此前 295 项和 v4.3c 报告、逐题结果、运行器及账本。清单 SHA-256 为 `2c8ff534da7ca15adb99c86053a51462eb0e7ed9e05a9052ebdf230b70715cda`。守卫允许本机存储连接，验收期间外网连接尝试为 0。
