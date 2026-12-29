# 更新记录

## [1.0.1] - 2026-12-29

- **契约护航下的 API/MCP 与 PostgreSQL 16 存储层模块化重构（方向 A · Wave 1 + Wave 2）**：依托 `v1.0.0` 已冻结的 `tests/fixtures/v1_public_contract.json` 公共契约快照（Tier 1 全部六大公开面 100% 零改动），在保持 `src/memweave/core/**`（全部 47 份）、`src/memweave/storage/sqlite_store.py` 与其余 11 份既有存储资产及全部既有测试 100% 零字节改动的前提下，将入口层与 PostgreSQL 16 存储层两大单体文件拆分为高内聚、无环单向依赖的同级模块：
  - **Wave 1 · API 与 MCP 层模块化（`src/memweave/api/`、`MANIFEST.in`、`tests/test_api_modularization.py`）**：
    - 将 `mcp_server.py`（`1,652 → 75` 行）拆分为 `mcp_schemas.py`（182 行）、`mcp_recall.py`（457 行）、`mcp_tools.py`（519 行）、`mcp_protocol.py`（228 行）、`mcp_transport.py`（304 行）与精简门面 `mcp_server.py`（完整保留 `memweave-mcp` 入口、`python -m memweave.api.mcp_server` 单实例 `ToolError` 异常明细与全部既有重导出对象身份）；
    - 将 `app.py`（`913 → 270` 行）拆分为 `app_access.py`（135 行）、`app_schemas.py`（208 行）、`app_routes.py`（366 行）与精简组合根 `app.py`（完整保留 `lifespan` 对 11 个 Provider/Worker 的顶层绑定、`self_bounded_routes` 闭包与 4+18 OpenAPI 路由契约）；
    - 新增 `tests/test_api_modularization.py`（16 项结构契约测试：对象身份、单文件 `<= 550` 行守卫、AST 顶层无环图、10 模块独立冷导入、`runpy` 入口 `ToolError` 明细及 `MANIFEST.in` 16 项对齐）。
  - **Wave 2 · PostgreSQL 16 存储层模块化（`src/memweave/storage/`、`MANIFEST.in`、`tests/test_pg_modularization.py`）**：
    - 沿用 `ObserverStorage`/`ProvenanceStorage` 原生 Mixin 范式，将 `pg_store.py`（`2,669 → 292` 行）拆分为三层无环架构：`pg_helpers.py`（236 行，Layer 0）、`pg_turns.py`（436 行）、`pg_memories.py`（511 行）、`pg_entities.py`（552 行）、`pg_temporal_jobs.py`（496 行）、`pg_vector.py`（412 行，`PgVectorStore`）（Layer 1）与组合根门面 `pg_store.py`（Layer 2）；
    - 通过定义在 `PostgresRepository` 类上的动态转发方法（`_now`、`_uuid4`、`_load_memory_row`、`_load_turn_row`）与过滤器可选 `now` 参数，100% 穿透兼容运行时 `pg_store.*` monkeypatch、`object.__new__` 离线构造与延迟投影；
    - 新增 `tests/test_pg_modularization.py`（17 项结构契约测试：33 项辅助与 138 项方法归属、子类 MRO、`<= 600` 行守卫、三层无环依赖、7 模块无 `psycopg` 驱动冷导入及 4 项运行时 monkeypatch 穿透）；`MANIFEST.in` 同步至 150 行（`sdist`/`wheel` 双构件精确 `151/151` 成员，不改动 `build_backend.py` 与 `scripts/check_release.py`）。
  - **M2 版本与发布同步**：同步 6 处版本面（`pyproject.toml`、`src/memweave/__init__.py`、`integrations/antigravity-plugin/plugin.json`、`src/memweave/web/index.html`、`src/memweave/web/studio.js`、`tests/test_readme_examples_contract.py`）与 `.github/workflows/sync-check.yml` 至 `1.0.1` / `v1.0.1`。
- **验收口径**：Wave 1（`V101-A1-M1 retry-3`）与 Wave 2（`V101-A2-M1` 首轮 17/17 一次通过）均完成四阶段离线验收——最终合并态 Probe 1–3 `292/292`（`123`/`98`/`71`）+ Probe 4（Python 3.12.15 仓外离线实装、`pip check`、默认 18 标签原字节一致、`--details` `62/62`、`sdist`/`wheel` 各 `151/151` 成员）；独立 Docker PG16 + `pgvector` 全量回归 **`2,500/2,500`**（0 跳过），`local-embed` 扩展 `2,371/2,500`（129 项未设 PG DSN 预期跳过），基础环境 `2,352/2,500`（148 项均为既有可选依赖与未设 PG DSN 预期跳过，三套完整参数化节点多重集严格一致）；`1,183/1,183` 项保护资产零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致，两轮四类安全扫描均为 `0/0/0/0`，临时目录与容器残留 `0 / 0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [1.0.0] - 2026-12-28

- **正式生产稳定版发布：稳定性契约与公共 API 冻结（Milestone 4 收官 · 方向 C）**：在保持 `src/memweave/core/**`（全部 47 份）、`src/memweave/storage/**`（全部 13 份）、`src/memweave/api/**`（全部 8 份）以及全部既有 154 份测试文件 100% 零字节改动（连续 **16 个版本** `v0.13.2`–`v1.0.0` 零核心检索漂移）的前提下，正式冻结 MemWeave `1.x` 公共稳定性契约并将 PyPI 成熟度升格为 **`Development Status :: 5 - Production/Stable`**：
  - **两层稳定性契约与机器可校验冻结快照（`tests/fixtures/v1_public_contract.json`、`tests/test_v1_public_contract.py`、`docs/API_STABILITY.md`、`docs/API_STABILITY_ZH.md`）**：
    - 冻结 **Stable 六大公开面**：① **Python Public SDK**（`memweave.__all__` 精确 20 个导出符号、同步/异步客户端各 33 个公开方法签名与对等性、PEP 561 `src/memweave/py.typed` 标记）；② **HTTP 探针与公共 REST API**（4 条探针/协议路由与 18 个 `/api/v1/*` 公开端点，确保 `/api/studio/*`、`/api/import/*` 与内部写入路由绝不泄漏至 OpenAPI）；③ **MCP 协议表面**（5 个协议版本、11 个 `memweave_*` Tools、4 个静态只读 Resources、6 个 URI Templates、3 个 Prompts）；④ **CLI 表面**（3 个 `console_scripts`、`-V`/`--version`、15 个顶层命令与 `memweave pg` 6 个一级子命令 + `pg backup verify` 嵌套命令及退出码契约）；⑤ **持久化与归档 Schema**（`.memweave/decisions.lock.json` 与全局 `projects.json` `schema_version=1`，SQLite/PostgreSQL 逻辑归档 `format_version=1`，双库向前迁移兼容）；⑥ **发行门禁契约**（`scripts/smoke_distribution.py` 默认 18 标签原字节不变）；
    - 明确界定 **Internal 非契约边界**（`memweave.core.*`、`memweave.storage.*`、`memweave.api.*`、内部 `cli_*`/`*_ops` 模块、`/api/studio/*`、`/api/import/*`、前端静态资产与 `eval/**`），为 `1.x` 内部重构演进保留完整合法空间；确立 **SemVer 1.x 弃用政策**（废弃特性至少保留 1 个完整 minor 周期，仅允许在 `v2.0.0` 移除）。
  - **`v1.0.0` 标配补齐与发布门禁强化（`src/memweave/__main__.py`、`src/memweave/py.typed`、`pyproject.toml`、`MANIFEST.in`、`build_backend.py`、`scripts/check_release.py`、`scripts/smoke_distribution.py`）**：
    - 新增 `memweave --version` / `-V`（与 `memweave-ai` 共享，精确输出 `memweave {__version__}`、退出码 `0`、零写盘零外联，并严防 `--ver` 前缀缩写抢占或与维护子命令混用）；
    - 新增 PEP 561 空标记文件 `src/memweave/py.typed` 并精确接入 `pyproject.toml`、`MANIFEST.in`（`135 → 136` 行，`sdist`/`wheel` 双构件精确 `137/137` 成员）与 `build_backend.py` 白名单；
    - `scripts/check_release.py` 新增 `major >= 1` 强制 `Development Status :: 5 - Production/Stable` 且禁止 `4 - Beta` 的发布闸门；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 `62/62`（追加 `py.typed`、`memweave --version`、`memweave-ai --version`）。
  - **离线与 PostgreSQL 16 跨版本升级兼容回归及双语升级指南（`tests/test_v1_upgrade_compat_offline.py`、`tests/test_v1_upgrade_compat_pg.py`、`docs/UPGRADING.md`、`docs/UPGRADING_ZH.md`、`.github/workflows/ci.yml`）**：
    - 实测 SQLite `v8 → v9` 迁移与读写无损、`.memweave/decisions.lock.json` 与 `projects.json` `schema_version=1` 往返及 `schema_version=2` 拒绝、`v0.18.0`/`v0.19.0` 标记的 SQLite/PG16 `format_version=1` 归档离线验真与全表恢复（含 PG 27 表 67 行、干净/脏场景、4 类向量、3 条 `IDENTITY` 序列续写、重复 `pg migrate` 幂等、受限角色防 `public` 回落隔离及 `format_version=2` / 未知 `schema_version=3` 拒绝）；
    - `test-windows`（`Windows offline contracts`）追加 `tests/test_v1_public_contract.py` 与 `tests/test_v1_upgrade_compat_offline.py`；`.github/workflows/sync-check.yml` 同步指向 `v1.0.0`；`.gitignore` 显式放行 4 份双语文档且绝不污染 `MANIFEST.in`。
- **验收口径**：M1 `retry-2` 分支 A 全部四阶段离线验收一次全绿——Probe 1–3 `502/502`（`49`/`74`/`379`）+ 无可选依赖契约补验 `9/9` + Probe 4 `13/13`（Python 3.12.15 仓外离线实装、`pip check`、默认 18 标签原字节一致、`--details` `62/62`、`sdist`/`wheel` 各 `137/137` 成员）；独立 Docker PG16 + `pgvector` 全量回归 **`2,467/2,467`**（0 跳过），`local-embed` 扩展 `2,338/2,467`（129 项未设 PG DSN 预期跳过），基础环境 `2,319/2,467`（148 项均为既有可选依赖与未设 PG DSN 预期跳过，三套完整参数化节点多重集严格一致）；`961/961` 项保护资产（含 `core/**` 47 份、`storage/**` 13 份、`api/**` 8 份与既有测试 154 份）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致，两轮四类安全扫描均为 `0/0/0/0`，24 处临时目录与容器残留 `0 / 0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.19.0] - 2026-12-27

- **PostgreSQL 16 生产运维闭环（Milestone 4 第三站 · 方向 B）**：在保持 `src/memweave/core/**`（全部 47 份）、`src/memweave/storage/**`（全部 13 份，含 `sqlite_store.py`、`pg_store.py`、`pg_pool.py`、`schema*.sql`）、既有 SQLite 运维模块（`lifecycle_ops.py`、`backup_ops.py`、`cli_lifecycle.py`、`cli_backup.py`）、`doctor.py`（`doctor --probe-db` 7 字段契约）与全部 152 份既有测试 100% 零字节改动（连续 **15 个版本**零核心检索漂移）的前提下，补齐 PostgreSQL 16 + `pgvector` 原生生产运维 CLI：
  - **独立运维命名空间 `memweave pg <status|migrate|backup|restore|gc|redact>` 与安全连接边界（`src/memweave/cli_pg.py`、`src/memweave/pg_ops.py`、`src/memweave/__main__.py`）**：
    - 凭证仅通过 `MEMWEAVE_POSTGRES_DSN` / `MEMWEAVE_POSTGRES_SCHEMA` / `MEMWEAVE_PGVECTOR_DIM` 或 `--env-file`（环境变量优先）读取，显式禁止命令行 `--dsn` 与 `--host`/`--port` 混用，防止口令或敏感匹配词进入进程列表或回显；所有错误输出固定安全常量诊断（退出码 `2`，零 DSN / 零敏感词 / 零堆栈回显）；
    - **纵深防 `search_path` 滑落双防线**：所有目标 schema 访问先校验 `USAGE` 权限与 `current_schemas(false)` 首项绑定，全部 27 张表（含迁移 DDL、FTS 回填、HNSW 建索引、序列重置与 `VACUUM ANALYZE`）均采用经引用的显式双段限定关系名 `"schema"."table"`，彻底杜绝受限角色静默滑落到 `public`；
    - **双重数据库锁硬守卫**：所有写运维（`migrate`/`restore`/`gc`/`redact` `--apply`）使用独立连接依次抢占 schema 维护锁与 `ConsolidationWorker` 领导者 advisory 租约（若在线 worker 活跃则拒绝写入），事务内采用 `LOCK TABLE ... IN ACCESS EXCLUSIVE MODE NOWAIT`，短暂禁启 append-only 触发器并后验触发器启用态与逐表行数；
    - **`memweave pg status` 与 `memweave pg migrate`**：`status` 在 `REPEATABLE READ READ ONLY` 事务中零写入报告可达性、`pgvector` 版本、27 表完整性与行数、迁移差集、2 个 append-only 触发器状态、4 张向量表 HNSW 索引与 `MEMWEAVE_PGVECTOR_DIM` 对齐态、`consolidation_jobs` 四态计数与非阻塞 worker 租约活跃态；`migrate` 默认 `--dry-run`，`--apply` 幂等完成 schema 与 HNSW 初始化（适配独立 InitContainer / 发布前流水线）。
  - **纯 `psycopg` 零外部依赖逻辑归档、离线验真与单事务恢复（`src/memweave/pg_backup_ops.py`）**：
    - `memweave pg backup` 在单事务 `REPEATABLE READ READ ONLY` 中流式导出 27 张表（或 `--exclude-vectors` 23 张表，自动跳过 4 处 `GENERATED ALWAYS` 存储列并保留高精度 JSONB 数值与 UTC 时间戳），封装为严格 USTAR `.tar.gz`（原子发布、`0o600`、`manifest.json` 逐表 SHA-256 与可选 `--include-lock`），不依赖本机或容器安装 `pg_dump` / `pg_restore`；
    - `memweave pg backup verify ARCHIVE` 完全离线零数据库连接（亦无需安装 `psycopg`），按 512 字节物理头白名单解析并拒绝 PAX 扩展头、路径穿越、symlink、重复 JSON 键、`NaN` 与任何内容/行数篡改；
    - `memweave pg restore` 默认 `--dry-run` 只读预览；`--apply` 单事务完成拓扑导入（`OVERRIDING SYSTEM VALUE` 保留 3 条 `IDENTITY` 序列原值并精准 `setval` 重置确保续写无冲突）、自动重建 FTS 与 HNSW、`--replace-schema` 仅清空 MemWeave 已知表（`TRUNCATE ... RESTRICT` 完好保留同 schema 内非 MemWeave 自定义业务表），并支持 `--restore-lock`。
  - **多租户 PG 生命周期回收与合规脱敏（`src/memweave/pg_lifecycle_ops.py`）**：
    - `memweave pg gc` 支持 `--tenant` / `--user` / `--project-id` / `--task` / `--session` 五维隔离与完整传递闭包引用保护（与 SQLite `gc` 100% 语义对齐），默认 `--dry-run`；`--apply` 强制显式二选一 `--backup-out FILE` 或 `--no-backup`（绝不向 cwd 隐式写大文件），内建 `ctid + xmin` 快照防并发隐蔽漂移，支持事务外 `--vacuum`（`VACUUM ANALYZE`）；
    - `memweave pg redact` 复用有界防 ReDoS 正则引擎与 JSON 键保护，覆盖 9 张可编辑表并按未限定作用域拦截 7 处不可编辑字段，默认 `--dry-run`、`--apply` 默认不建明文备份（仅显式 `--backup-out` 时生成），同步刷新 5 处 PG FTS 源列并显式删除 4 张向量表对应旧向量，支持 `--project` 只读检查 `.memweave/decisions.lock.json` 与隐藏敏感标签。
  - **文档、CI 与发行同步（`.github/workflows/ci.yml`、`MANIFEST.in`、`scripts/smoke_distribution.py`、`deploy/OPERATIONS.md`）**：
    - `test-windows` 追加 `tests/test_pg_ops_offline.py`，`test-postgres` 全量覆盖新增 PG16 运维与最小权限矩阵测试；
    - `MANIFEST.in` 增至 135 行（`sdist`/`wheel` 双构件各 136 成员）；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 59 项（新增 `pg CLI help & DSN redaction` 与 `pg backup offline verify`）；`.github/workflows/sync-check.yml` 同步指向 `v0.19.0`。
- **验收口径**：M1 `retry-2` 分支 A 全部四阶段正式验收一次全绿——仓外最终候选 `72/72`（含三组最小权限与防 `search_path` 滑落实证）、Probe 1–3 `439/439`（`91`/`96`/`252`）+ Probe 4 `13/13`（仓外 Python 3.12.15 无 `qdrant-client`/无 `psycopg` 离线实装与 `pip check`、默认 18 标签原字节一致、`--details` `59/59`、`sdist`/`wheel` 各 136 成员）；独立 Docker PG16 + `pgvector` 全量回归 **`2,447/2,447`**（0 跳过），`local-embed` 扩展 `2,320/2,447`（127 项未设 PG DSN 预期跳过），基础环境 `2,301/2,447`（146 项均为既有可选依赖与未设 PG DSN 预期跳过，三套参数化节点多重集严格一致）；`929/929` 项保护资产（含 `core/**` 47 份、`storage/**` 13 份与既有测试 152 份）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,858` 字节）逐字节一致，两轮四类安全扫描均为 `0/0/0/0`，临时目录与容器残留 `0 / 0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.18.0] - 2026-12-27

- **表面层收敛、基础包瘦身、Python SDK 补齐与跨平台 CI（Milestone 4 次站 · 方向 S）**：在保持 `src/memweave/core/**`（全部 47 份）、`sqlite_store.py`、`pg_store.py`、`pg_pool.py` 与全部核心检索/存储契约零字节改动（连续 **14 个版本**零核心检索漂移）的前提下，完成依赖瘦身、开发者表面层统一与跨平台 CI 补齐：
  - **基础依赖瘦身：`qdrant-client` 迁为可选 extra + 零依赖内存向量回退（`pyproject.toml`、`src/memweave/storage/memory_vector_store.py`、`qdrant_store.py`、`config.py`、`api/app.py`）**：
    - **升级迁移提示**：`qdrant-client>=1.13,<2` 从默认基础依赖移出至可选依赖 `memweave-ai[qdrant]`（并保留在 `dev` extra 中），默认安装不再拉取 `qdrant-client`、`grpcio`、`protobuf`、`h2` 等重型传递依赖；显式使用 `vector_backend="qdrant"` 搭配 `openai` 模式的部署请安装 `pip install "memweave-ai[qdrant]"`（缺包时立即给出明确安装提示）；
    - 新增线程安全零依赖 `InMemoryVectorStore`（完整实现全部 22 项向量存储协议方法与防溢出余弦归一、作用域可见性过滤），`fake` 离线演示/测试模式在未安装 `qdrant-client` 时自动零感回退至 `InMemoryVectorStore`，`local` 模式与 `postgres` 模式全程零 Qdrant 依赖；`MANIFEST.in` 增至 131 行（`sdist`/`wheel` 双构件各 132 成员）。
  - **Python 同步/异步 SDK 能力补齐与安全重试（`src/memweave/client.py`、`src/memweave/__init__.py`）**：
    - `AsyncMemWeaveClient` 新增嵌入式 `.local(db_path)` 上下文管理器（对称覆盖 SQLite 连接生命周期、Windows 句柄释放与零残留异步任务）；
    - `MemWeaveClient` 与 `AsyncMemWeaveClient` 同步补齐全部 15 个常用 REST 与 MCP 方法（含健康/就绪检查、原话检索、会话摘要、策略对比、工具调用、MCP Resources / Templates / Prompts 读写）并导出完整 `TypedDict` 返回结构；
    - 新增可选 `max_retries`（默认 `0` 零破坏），开启后仅对幂等只读 GET 与只读 MCP 读操作在 `429`/`502`/`503`/`504` 及瞬时传输异常时执行有界退避重试（尊重 `Retry-After` 上限 5 秒），全部 8 类写操作严格永不自动重试。
  - **`:8000` 主服务演示台纯内存 Bearer 认证与 4 份集成文档刷新（`src/memweave/web/index.html`、`studio.js`、`styles.css`、`integrations/{cursor,antigravity-plugin,claude-code,codex}/README.md`）**：
    - 主服务 `:8000` 网页界面新增纯内存闭包 Bearer 令牌配置与清除交互（严格不写入 `localStorage`/`sessionStorage`/Cookie/URL），覆盖普通 `fetch` 与 SSE 流式双路径并处理 `401` 引导，保持零内联事件与严格 CSP；
    - 全面刷新 Cursor、Antigravity、Claude Code 与 Codex 四份集成指南，对齐当前 `memweave init`/`setup`/`hook`/`sync` 入口，保留全部既有测试引用的脚本资产零破坏。
  - **跨平台 CI 与六端版本一致性守卫（`.github/workflows/ci.yml`、`scripts/smoke_distribution.py`）**：
    - `lint-and-metadata` 新增 3 份前端 JS 的 `node --check` 语法检查，并将版本一致性守卫扩至全部 6 处版本面（`pyproject.toml`、`memweave.__version__`、分发元数据、`plugin.json`、`index.html`、`studio.js`）；
    - 新增 `test-windows`（`windows-latest` 离线契约回归）与 `test-local-embed`（真实 `onnxruntime` + `sqlite-vec` + `tokenizers` + `numpy` 零外联离线契约回归，断言零跳过），CI 矩阵扩至 7 项作业 / 9 个执行节点；
    - `scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 57 项（新增 `Async SDK local & MCP resources` 与 `Fake mode without qdrant-client`）；`.github/workflows/sync-check.yml` 同步指向 `v0.18.0`。
- **验收口径**：M1 `retry-5` 全部 16 个正式关口一次串行全绿——Probe 1–3 `296/296`（`18`/`173`/`105`）+ Probe 4 `13/13`（Python 3.12.15 仓外无 `qdrant-client` 真实离线实装 + `pip check`、`InMemoryVectorStore` 自动回退、9/9 `sys.path` 零越界、默认 18 标签原字节一致、`--details` `57/57`、`sdist`/`wheel` 各 132 成员）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,375/2,375`，基础环境 `2,356/2,375`（19 项均为可选依赖既有名单，0 新增跳过，三套参数化节点多重集严格一致）；`904/904` 项保护资产（含 `core/**` 47 份、`sqlite_store.py`、`pg_store.py`、`pg_pool.py`）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,858` 字节）逐字节一致，安全首扫与仓外解压二扫均为 `0/0/0/0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.17.0] - 2026-12-26

- **生产级 PostgreSQL 基座与主服务 HTTP 安全闭环（Milestone 4 首站 · 方向 P）**：在保持 `src/memweave/core/**`（全部 47 份）、`src/memweave/storage/sqlite_store.py` 与全部既有测试零字节改动（连续 **13 个版本**零核心检索漂移）的前提下，补齐团队自托管生产部署的核心数据库与 HTTP 边界能力：
  - **PostgreSQL 连接池、正式迁移表与无损 `pgvector` HNSW 索引（`src/memweave/storage/pg_pool.py`、`pg_store.py`、`schema_pg.sql`、`pyproject.toml`）**：
    - `pyproject.toml` 的 `postgres` extra 升级为 `psycopg[binary,pool]>=3.2,<4`；`PGConnectionPool` 默认接入官方 `psycopg_pool.ConnectionPool`（实测稳定复用 `pg_backend_pid()`）并在缺少 `psycopg_pool` 的老环境自动无缝降级至内置零依赖有界线程安全连接池，支持 `MEMWEAVE_PG_POOL_MIN`（默认 `1`）、`MEMWEAVE_PG_POOL_MAX`（默认 `8`）、`MEMWEAVE_PG_POOL_TIMEOUT`（默认 `10.0` 秒）与优雅 `close()`；
    - 新增正式版本化迁移表 `schema_migrations`（受 `schema/migrate` advisory lock 保护），兼容既有未建迁移表旧库按序幂等升级（登记 `v1`、`v2`），二次启动 O(1) 跳过 `_backfill_turns_fts` 反连接全表扫描；
    - 保留 4 张向量表（`memory_vectors`、`turn_vectors`、`episode_vectors`、`session_scene_vectors`）无维度 `embedding vector` 列零破坏兼容，新增可选 `MEMWEAVE_PGVECTOR_DIM`（`1..2000`）自动维护表达式部分 HNSW 索引（`USING hnsw ((embedding::vector(D)) vector_cosine_ops) WHERE vector_dims(embedding) = D`）；命中索引维度时移除 `CASE WHEN` 阻断并按需启用 `pgvector >= 0.8` 事务级 `hnsw.iterative_scan = relaxed_order`（实测 `EXPLAIN` 命中 `Index Scan using turn_vectors_hnsw_d8`），未配置/维度不符/超 2000 维自动平滑回退精确扫描。
  - **多副本 `ConsolidationWorker` 单活合并守卫（`src/memweave/worker/consolidation.py`、`pg_store.py`）**：PG 仓库提供 schema 级独立连接 `pg_try_advisory_lock` 领导者租约；仅持锁 Leader 副本执行启动 `recover_jobs()` 与后台自动合并，彻底杜绝多副本重启踩踏在线 `running` 任务；Leader 断开后 PostgreSQL 自动释放锁、Standby 备副本定时接管并先恢复再继续执行。
  - **主服务 HTTP 安全加固与鉴权对齐（`src/memweave/api/http_security.py`、`api/app.py`、`sync_write.py`、`observability.py`）**：
    - 默认全局输出安全响应头（`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`）与 `/`、`/studio/*` 严格 CSP；
    - 新增默认开启的流式有界全局 Body 上限 `MEMWEAVE_MAX_BODY_BYTES`（默认 `2 MiB`，超限流式早拒 `413` + `body_too_large`）；在 `app.py` 引入按实际挂载登记的 `self_bounded_routes` 机制，确保本机 `local` 模式实际挂载的 3 个自带流式上限回环路由（`import_write` `4 MiB`/`409`、`sync_write` `LIMIT*4`/`409`、`studio_write` `MAX_BODY*2`/`413`）保留既有契约与合法 2～4 MiB 批量导入，未挂载态下仍 100% 受全局 `413` 拦死；
    - 新增零破坏可配令牌桶限流 `MEMWEAVE_RATE_LIMIT_RPM`（默认 `0`，正数启用按 `principal.id` / IP 有界 LRU 分桶 `429` + `Retry-After`，豁免 `/healthz`/`/readyz`）、重接口并发上限 `MEMWEAVE_MAX_CONCURRENT_REQUESTS`（默认 `0`，覆盖 `/api/v1/chat/stream` 与 `/api/v1/context/compare`）与严格白名单 `MEMWEAVE_CORS_ORIGINS`（拒 `*`/路径，支持 `OPTIONS` 预检及 Bearer `/mcp` 协同）；Prometheus 扩展低基数拒绝原因 `rate_limited`、`concurrency_limited`、`body_too_large`；
    - 修复 `GET /api/v1/eval/latest` 在启用鉴权时要求 `"*"` 租户（单租户只读 Token 返 `403` + `tenant_denied`）；对齐 `sync_write.receive()` 与 `import_write.receive()` 的 `legacy_api_key` 主体校验。
  - **PG 探活升级、生产编排与 CI 全栈冒烟（`doctor.py`、`__main__.py`、`observability.py`、`docker-compose.yml`、`.github/workflows/ci.yml`）**：
    - `probe_database` 对 PG 同样验证核心表 `SELECT 1 FROM turns LIMIT 1`（缺表时 `/readyz` 诚实返 `503`）；
    - `memweave doctor` 默认 100% 维持离线零外联与零驱动导入，新增显式 `--probe-db`（3 秒超时、只读事务探测连通性、`pgvector` 版本、`schema_version` 与核心表计数，常量错误码零 DSN/口令回显）；
    - `docker-compose.yml` 与 `deploy/.env.docker.example` 补充生产安全与 PG 连接池调优参数；`.github/workflows/ci.yml` 新增真实 PG16 + `pgvector` + non-root `memweave` 的 `docker-compose-pg-smoke` 全栈冒烟任务（实测 `/readyz`、安全头/CSP、`413`、`429` + `Retry-After` 与 RBAC `/metrics`）；
    - `MANIFEST.in` 增至 130 行（`sdist`/`wheel` 双构件各 131 成员）；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 55 项；`.github/workflows/sync-check.yml` 同步指向 `v0.17.0`。
- **验收口径**：M1 `retry-2` 四道强制探针全绿（Probe 1–3：`79`/`86`/`277` + Probe 4 `13/13`，默认 18 标签原字节一致、`--details` `55/55`、`sdist`/`wheel` 各 131 成员）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,357/2,357`，基础环境 `2,338/2,357`（19 项均为可选依赖既有名单，0 新增跳过）；`889/889` 项保护资产（含 `core/**` 47 份与 `sqlite_store.py`）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致，安全首扫与仓外解压二扫均为 `0/0/0/0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.16.0] - 2026-12-26

- **PR / CI 自动决策失鲜守门与官方 GitHub Action（方向 M · Milestone 3 圆满收官）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）、`sync_ledger.py`、`sync_files.py`、`sync_write.py`、`git_probe.py`、`api/**`、`web/**`、既有 4 份 workflow 与全部 20 张既有截图零字节改动前提下，补齐纯只读、零数据库的 PR/CI 决策失鲜守门 CLI 与官方双形态 GitHub Action：
  - **三源协同零数据库失鲜检查引擎（`src/memweave/sync_check.py`、`memweave sync check`）**：复用 `sync_ledger.parse()` 与 `sync_files.read()` 强校验 `.memweave/decisions.lock.json` 的 schema、槽位排序、digest、路径锚点安全与零密钥/零私网/零宿主路径泄露；支持三种变更核验源——`--base [--head]` 安全只读三点 merge-base PR diff（无论锚点是否带 `commit_sha` 均精准检出 `NEEDS_REVERIFY` 与目标提交缺失文件 `file_missing:*`，严格防 `-` 选项注入与恶意 `filter.*`/`include.*` 配置）、默认工作区与 `commit_sha` 核验（浅克隆缺基提交诚实标 `UNKNOWN`）及 `--changed-file` / `--changed-files-file`（含 stdin `-`）显式清单注入；支持 `--fail-on none|stale|unknown`（默认 `stale` 返退出码 `1`，锁文件损坏/含密钥/路径越界恒返 `2`）、`--check-markdown`（核验 `.memweave/DECISIONS.md` 只读视图漂移）与 `--allow-missing`；
  - **四种纯 stdout 零写盘报告格式**：`--format text|json|markdown|sarif`（默认 `text`，保留 `--json` 快捷参数），Python 进程全程 100% 物理零写盘、零敏感原文与宿主路径回显；`markdown` 严格防 HTML/Markdown 注入适配 `$GITHUB_STEP_SUMMARY` 与 PR 评论；`sarif` 零第三方依赖输出合法 **SARIF 2.1.0**（5 条规范规则，精准定位至受影响仓库相对路径第 1 行，可直接对接 GitHub Code Scanning）；
  - **官方 GitHub Action 双交付（`action.yml` + `.github/workflows/sync-check.yml`）**：根目录 Composite Action（支持 `uses: Zelos02/MemWeave@v0.16.0`）与最小权限 `permissions: { contents: read }` Reusable Workflow（`workflow_call`，分离检出官方 `Zelos02/MemWeave@v0.16.0` 与被检项目 `project-src/` 并关闭凭据持久化，杜绝恶意 Fork PR 劫持本地 `action.yml`）；全员零 `${{ inputs.* }}` / `${{ github.event.* }}` 脚本注入、以 `--isolated --only-binary=:all:` 在 `sys.prefix` 外侧安装、自动写入 `$GITHUB_STEP_SUMMARY` 并暴露结构化 `outputs`（`status`/`exit-code`/`stale-count`/`unknown-count`/`ok-count`/`markdown-drift`/`sarif-file`/`json-file`）；
  - **发行同步**：`MANIFEST.in` 增至 128 行（`sdist`/`wheel` 双构件各 129 成员，严禁混入 `action.yml` 与 `.github/`）；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 53 项（新增 `sync check --help & lockfile guard` 与 `sync check PR diff & SARIF`）。
- **验收口径**：M1 首次串行 0 retry 全通——Probe 1–3 `430/430`（`56`/`197`/`177`）+ Probe 4 全通（默认 18 标签原字节一致、`--details` `53/53`、`sdist`/`wheel` 各 129 成员）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,284/2,284`，基础环境 `2,265/2,284`（19 项均为可选依赖既有名单，0 新增跳过）；`803/803` 项保护资产（含 `core/**` 47 份与 `storage/**` 11 份）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,862` 字节）逐字节一致，安全首扫与解压二扫均为 `0/0/0/0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.15.5] - 2026-12-25

- **既有知识预览导入器（方向 K · `memweave import`）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）、`src/memweave/web/**`（7 份）、`src/memweave/profiles/**`（5 份 JSON）、`integrations/**`、`deploy/**` 与全部 20 张既有截图零字节改动前提下，新增纯离线确定性冷启动导入链路（`src/memweave/import_parse.py`、`src/memweave/import_write.py`、`src/memweave/cli_import.py`）：
  - **三类确定性离线输入源（0 LLM、零第三方依赖）**：支持单文件或递归目录扫描，提供 `--format auto|adr|markdown|jsonl`：ADR Markdown（一文一决策 `adr.<slug>`，提取标题 + `Decision` 节，自动识别并跳过 `Deprecated`/`Superseded`/`Rejected` 非活跃项）、项目规则/分节 Markdown（`CLAUDE.md` / `AGENTS.md` / 通用 `.md` 按 H2/H3 标题节确定性切分 `doc.<stem>.<heading-slug>`，跳过 fenced code block、支持标量 frontmatter 与 `<!-- memweave:slot=... -->` 显式覆盖）及严格 JSONL（支持 `decision`、`fact`、`preference`、`task_state` 四类记忆、显式 `code_anchors` 与 UTC `recorded_at`）；
  - **同源严格脱敏守卫与默认只读预览**：默认 `--dry-run` 仅用 `studio_readonly.snapshot()` 只读预览（库不存在时不建库），复用 `sync_ledger` 同源严格守卫（密钥/凭证/本机路径/私网/URL/用户名/512 字限，零敏感原文与宿主绝对路径回显），批内重复 `(memory_type, slot_key)` 整组阻塞（`duplicate_slot`），并检查符号链接/重解析点、`.env*`/`.git` 拒读与单文件 `1 MiB` / 总量 `8 MiB` / `256` 文件 / `512` 候选上限；显式 `--apply` 遇 `blocked` 默认 fail-closed 拒写（退出码 `2`），须显式传 `--skip-blocked` 才放行其余 `ready` 条目；
  - **幂等写入、冲突策略与 `memweave sync` 互通**：显式 `--apply` 落 `source_type="human_confirmed"`（`agent_id="import"`）、确定性 `external_event_id`（`import-<sha256>`），仓内源文件自动附加项目相对路径 `code_anchors`（仓外零绝对路径锚点）；`decision` / `fact` / `task_state` 走 `visibility="task"`，`preference` 自动对齐 `visibility="user"`（规避跨作用域回放冲突）；提供 `--on-conflict fail|skip|overwrite`（默认 `fail` 退出码 `1`，`overwrite` 走乐观锁 `expected_version` 演进版本并支持撤回墓碑续写）；导入的 `decision` 可直接被 `memweave sync export` 导出入 `.memweave/decisions.lock.json`；
  - **离线直写 + 运行中本机服务原子回环协同**：提交前复核输入文件指纹防 TOCTOU（`file_changed`）；离线在 `runtime_mutex` 下嵌入式原子落库并同步 FTS5/本地向量；检测到已验证运行中的本机项目服务时走受限 `127.0.0.1` 隐藏端点 `POST /api/v1/import/memories`（强制 `admin` 角色、`tenant_denied`、精确 `project_id`/`profile`/四维作用域与并发 `guards` 校验，未验证 `server.json` 一律 fail-closed）；`__main__.py` 顶部延迟分发保持 `memweave doctor --json` 首次导入只读审计零破坏；
  - **发行同步**：`MANIFEST.in` 增至 127 行（`sdist`/`wheel` 双构件各 128 成员）；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 51 项（新增 `import --help & dry-run preview` 与 `import --apply idempotent & sync parity`）。
- **验收口径**：M1 四道强制探针 `528/528`（Probe 1–3：`42`/`313`/`173`）+ Probe 4 `12/12`（默认 18 标签原字节一致，`--details` `51/51`，`sdist`/`wheel` 各 128 成员）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,228/2,228`，基础环境 `2,209/2,228`（19 项均为可选依赖既有名单，0 新增跳过）；`796/796` 项保护资产（含 `core/**` 47 份与 `storage/**` 11 份）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致，安全扫描与解压二扫均为 `0/0/0/0`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.15.4] - 2026-12-24

- **WPS Comate EDU 真机审核合规与实时 MCP 写槽位打磨**：基于 WPS Comate EDU 桌面端云端技能审核扫描与真实 `local-hybrid`（CPU E5）MCP 跨会话实测反馈，零改动 `src/memweave/core/**`、`storage/**`、`api/**`、`profiles/**` 与全部 CLI，完成四项真机打磨并固化回归测试：
  - **零 SQL 字符串拼接静态合规（`integrations/wps-comate/scripts/memweave_skill.py`）**：将离线兜底脚本中的全部 5 处 SQL（`SCHEMA` 建表与不可变触发器、`PRAGMA application_id`、`SELECT` 预定义查询表、`UPDATE` 与 `INSERT ON CONFLICT`）全部改写为 100% 纯静态字面量常量 + `?` 参数化占位符，彻底消除 WPS Comate 技能审核拦截项 `SQL_INJECTION_STRING_FORMAT`；
  - **技能触发描述精准合规与 MCP 写槽位最佳实践（`integrations/wps-comate/SKILL.md`）**：将 frontmatter `description` 优化至 `176` 字符 / `20` 词（同时满足 WPS Comate `>= 10–20` 词触发下限与 `<= 200` 字符调度上限，零拦截、零告警）；明确同一 `slot_key` 保持一致 `memory_type`（优先 `task_state` / `decision`）、优先使用内置画像标准槽位键（如 `budget_limit`、`baseline`、`tech_stack`）以及按目标槽位当前版本填 `expected_version`（新建为 `0`），减少大模型实测中的重复活跃项与无谓 `REJECTED_STALE`；
  - **桌面端双栏助理人设与防回归测试（`expert_persona_and_sop.md`、`tests/test_wps_comate_skill.py`）**：操作卡新增适配 WPS Comate EDU「数字员工 → 助理人设」的「我是谁 / 行为规范」双栏模板；单测新增 AST 静态断言（严禁 SQL f-string 与动态 `.execute()` 参数）及 `SKILL.md` 描述 `20+` 词且 `<= 200` 字符双契约守卫。

## [0.15.3] - 2026-12-24

- **WPS Comate 全场景 5 画像泛化与香港 ECS `local-hybrid` 部署套件（方向 W2）**：在保持 `src/memweave/**` 全量源码（含 `core/**` 47 份、`storage/**` 11 份、`web/**` 7 份、`api/**`、`profiles/**` 与全部 CLI）、根 `Dockerfile`/`docker-compose*.yml`/`deploy/**`、`MANIFEST.in`（124 行、双构件 125 成员）与 `scripts/smoke_distribution.py` 零字节改动前提下，完成单技能包「一核多景」泛化与云端 CPU E5 语义检索叠加部署：
  - **全 5 套官方画像零外联兜底引擎（`integrations/wps-comate/scripts/memweave_skill.py`）**：`PROFILES` 扩至全部 5 套官方画像（`general`、`academic`、`coding`、`campus_service`、`project_collab`），逐字段 5/5 严格对齐 `src/memweave/profiles/*.json`；保持纯 Python 3.11+ 标准库、零第三方依赖与零网络/子进程导入；`init-demo --scenario all` 保持原有 3 套赛题核心场景零退化，新增 `academic_paper_evolution`（`Naive-RAG → BM25`）与 `coding_decision_evolution`（`FastAPI → Go Gin`）及 `--scenario all-extended`（5 场全跑）与 `general` 自由槽位演进回溯；
  - **「一核多景」双模操作指引与确定性打包验签**：升级 `SKILL.md`、`references/expert_persona_and_sop.md` 与 `integrations/wps-comate/README.md`（按对话主题自适应路由 5 套画像，并补充日常全场景 `local-hybrid` 接入指引）；`scripts/build_wps_comate_skill.py --verify` 保持精确 4 成员确定性 `.zip`（`20,671` 字节，远低于 80 MB 限额），仓外解压同时实跑 `all`（3 场）+ `all-extended`（5 场）+ `general` 自由槽位核验；
  - **阿里云香港 ECS `local-hybrid`（CPU E5）可叠加部署层（`integrations/wps-comate/deploy/`）**：新增薄派生非 root 镜像 `Dockerfile.comate-hybrid`（基于 `ghcr.io/zelos02/memweave` 仅追加 `local-embed` 4 项依赖并保持 `USER memweave` UID `10001`）与叠加配置 `docker-compose.comate.hybrid.yml`（启用 `MEMWEAVE_LOCAL_PRESET=local-hybrid` + 只读挂载 `/models:ro` 存放约 135 MB 离线 E5 INT8 权重），同步更新 `.env.comate.example` 与 `COMATE_STUDIO_GUIDE.md`（评委侧 0 安装模型，模型驻留香港 2核2G ECS）。
- **验收口径**：M1 首次串行零停机全通——Probe 1–2 `260/260`（`130`/`130`）+ Probe 3 `32/32`（默认 18 标签原字节一致、`--details` `49/49`、`sdist`/`wheel` 各 125 成员、4 成员 `.zip` 双构建逐字节一致、基础与叠加 Compose 解析退出码 0）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,186/2,186`，基础环境 `2,167/2,186`（19 项均为可选依赖既有名单，0 新增跳过）；`790/790` 项保护资产零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.15.2] - 2026-12-24

- **WPS Comate EDU 深度接入与赛题 2 交付套件（方向 W）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）、`src/memweave/web/**`（7 份）、`src/memweave/api/**`、根 `Dockerfile`/`docker-compose*.yml`/`deploy/**`、`MANIFEST.in`（124 行、双构件 125 成员）与全部 20 张既有截图零字节改动前提下，补齐 WPS Comate EDU 桌面端与 Comate Studio 云端平台的一等接入与零部署离线兜底套件：
  - **CLI 一等生态接入（`cli_init.py` / `cli_setup.py`）**：`memweave init` 与 `memweave setup` 新增 **`wps-comate`**（别名 `comate`，交互式菜单 `[14]`），严格采用 `snippet_only` 模式输出 `~/.wpscomate/agent/mcp.json` 安全片段与 `--with-rules` 指引片段，支持 `auto|pinned|portable|uvx` 四种启动器与 `local`/`openai` 模式矩阵，传 `--apply` 亦绝不越界写家目录或项目文件；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 49 项同步覆盖 `wps-comate`。
  - **职责解耦双模技能包与纯标准库离线兜底账本（`integrations/wps-comate/`）**：升级 `SKILL.md`（优先联动 11 个 MCP Tools 与 `v0.15.1` 4 静态 Resources / 6 URI Templates / 3 Prompts；无 MCP/连接器时自动标注 `embedded_fallback` 降级执行随包脚本）；新增纯 Python 3.11+ 标准库零第三方依赖、零网络外联的 `integrations/wps-comate/scripts/memweave_skill.py`（SQLite 双时态账本、不可变触发器、只读事务、四元组隔离、路径与重解析点守卫，提供 `init-demo` / `ingest` / `recall` / `analyze` / `history` / `source` 六大确定性 JSON 子命令，完整覆盖 0% 旧值泄露、`as_of` 零未来泄露、乐观锁 `REJECTED_STALE` 审计、4 类确定性冲突、缺口追问与逐字 `turn_id` 溯源）；新增 `references/expert_persona_and_sop.md` 并全面升级 `integrations/wps-comate/README.md`，同时 100% 兼容既有 `v0.6.0` 资源校验测试。
  - **确定性 4 文件 `.zip` 打包与自检工具（`scripts/build_wps_comate_skill.py`）**：独立于 PyPI 发行包之外，产出跨次逐字节 SHA-256 一致的 Comate Studio 官方三件套 `.zip`（`SKILL.md` + `scripts/memweave_skill.py` + `references/sample_campus_data.json` + `references/expert_persona_and_sop.md`，体积 `16,659` 字节，远低于 80 MB 限额），内置路径防穿越、敏感模式扫描与仓外独立进程解压实跑自检。
  - **独立云端部署与 Comate Studio 发布套件（`integrations/wps-comate/deploy/`）**：提供 `docker-compose.comate.yml`（非 root 只读 `ghcr.io/zelos02/memweave` + `caddy:2.8-alpine` 自动 HTTPS 反代）、`Caddyfile.example`（显式 `403` 阻断公网 `/metrics`）、`tokens.comate.example.json`（三角色占位符熔断 + `upc-campus` 租户收窄）、`.env.comate.example` 与 `COMATE_STUDIO_GUIDE.md`（覆盖香港 ECS 时机、`模板 → 凭证 → 连接器 → 组织专家` 发布与 10 分钟 1080P 录屏分镜）。
- **验收口径**：M1 四道强制探针 `425/425`（Probe 1–3：`168`/`145`/`112`）+ Probe 4 `15/15`（默认 18 标签原字节一致，`--details` `49/49`，`sdist`/`wheel` 各 125 成员，技能包 `.zip` 4 成员双构建逐字节一致）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,181/2,181`，基础环境 `2,162/2,181`（19 项均为可选依赖既有名单，0 新增跳过）；`784/784` 项保护资产零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.15.1] - 2026-12-24

- **MCP 协议深化：只读 Resources 与 Prompts（方向 Q）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）、`src/memweave/web/**`（7 份）、11 个既有 MCP Tools 及全部 20 张既有截图零退化的前提下，补齐 MCP 原生 `resources` 与 `prompts` 协议能力（覆盖 stdio、项目代理 `ProjectProxy` 与 Streamable HTTP `POST /mcp`，兼容 `2026-07-28` 及 `2025-11-25`～`2024-11-05` 协议日期）：
  - **统一能力声明与 5 项只读分发方法**：`initialize` 与 `server/discover` 统一声明 `{"tools": {}, "resources": {}, "prompts": {}}`；新增 `resources/list`、`resources/templates/list`、`resources/read`、`prompts/list` 与 `prompts/get`，全部严格只读（零数据库写入），`MCPStdio` 支持 `resources/read` 并发与取消保护；Prometheus `/metrics` 保持原有 7 个低基数指标家族不变。
  - **4 个静态只读 Resources + 6 个 URI Templates（`src/memweave/api/mcp_resources.py`）**：
    - 绑定完整默认作用域时列出 4 个 `application/json` 静态资源：`memweave://decisions/current`、`memweave://decisions/stale`、`memweave://task/state`、`memweave://project/overview`（未绑定默认作用域时 `resources/list` 返回空列表）；
    - 始终暴露 6 个作用域与原话模板：`memweave://turns/{turn_id}` 与 `memweave://scopes/{tenant_id}/{user_id}/{project_id}/{task_id}/{decisions/current|decisions/stale|task/state|project/overview|turns/{turn_id}}`（不暴露跨仓 URI，严守项目物理隔离）；
    - 严格 URI 安全解码与白名单校验（覆盖 48 组恶意 URI 矩阵防路径遍历/空字节/双编码/控制字符注入）；`ProjectStdio` 与 `ProjectProxy` 均执行四维作用域锁定并自动注入经 `RepoState` 校验的 Git 状态，精准检出真实 `NEEDS_REVERIFY`；远程独立 HTTP 在无 `RepoState` 时如实返回 `repo_verified: false` 与 `unverified_count`；HTTP 端允许 `read` 角色访问并强制租户授权交集，越权返回 HTTP `403` + JSON-RPC `-32003` + `tenant_denied` 指标；内置来源剥离、递归脱敏与响应容量保护。
  - **3 个无状态确定性只读 Prompts**：新增 `reverify-stale`、`decision-review` 与 `session-handoff` 三个标准化提示工作流，零数据库写入、输出可直接串联 `memweave://` 只读资源与核验/审阅/交接步骤。
  - **发行同步**：`MANIFEST.in` 增至 124 行（`sdist`/`wheel` 双构件各 125 成员）；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 49 项（新增 `MCP resources & templates` 与 `MCP prompts`）。
- **验收口径**：M1 四道强制探针 `463/463`（Probe 1–3：`122`/`121`/`220`，含 48 项恶意 URI 安全矩阵与 `ProjectStdio`/`ProjectProxy` 真实 Git 失鲜对拍）+ Probe 4 `12/12`（默认 18 标签原字节一致，`--details` `49/49`）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,150/2,150`，基础环境 `2,131/2,150`（19 项均为可选依赖既有名单，0 新增跳过）；`core/**`（47 份）与 `storage/**`（11 份）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（单侧实测 `2,590,860` 字节）逐字节一致。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.15.0] - 2026-12-21

- **跨项目全局工作区与多仓 Studio（方向 I 收官 `J → H → I` 路线图）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）、既有业务 API/MCP 与 18 张既有截图零字节改动前提下，将 MemWeave 从单项目记忆引擎升级为多项目开发者工作台（严格维持各项目记忆物理隔离，绝不跨仓注入上下文）：
  - **本机私有项目注册表与批量只读体检（`memweave projects`）**：新增 `src/memweave/workspace_registry.py` 与延迟导入 CLI `src/memweave/cli_projects.py`（支持 `projects add/remove/list/status`）。私有注册表存放在本机数据目录 `<LOCALAPPDATA>/MemWeave/projects.json`（或 `~/.local/share/MemWeave/projects.json`，支持 `MEMWEAVE_WORKSPACE_HOME` 独立隔离，绝不写入 Git 仓），采用 `runtime_mutex` 互斥锁与原子落盘；`memweave init --apply` / `setup --apply` 在成功落盘后自动 fail-open 顺手登记（预览模式与所有只读命令严格零写盘）；`projects list/status` 同时只读发现未登记的历史 `project-*` 库，并逐仓容错统计活跃决策、真实 Git `NEEDS_REVERIFY` 失鲜数、`.memweave/decisions.lock.json` 同步漂移数与最近活跃时间，默认脱敏隐藏宿主绝对路径（`--show-paths` 可显式显示）；`remove` 仅移注册表绝不删数据库。
  - **多仓物理只读 Studio（`memweave studio --all` / `--projects DIR1 DIR2`）**：新增 `create_workspace_app` 及工作区端点 `GET /api/studio/workspace/overview`、`GET /api/studio/workspace/search` 与受冻结白名单 `workspace_project=<project_id>` 路由保护的单仓透传视图。硬性禁止 `--all`/`--projects` 搭配 `--allow-write`（启动即拒退出码 `2`），全站非 `GET`/`HEAD` 返 `405`，拒绝任何任意文件路径参数与宿主绝对路径泄露，单仓缺库/损坏安全降级返 `503` 不拖垮其余项目。前端 `console.html/css/js` 升级为单仓零退化 + 多仓全局总览看板（全局 KPI + 逐仓状态卡片 + 顶栏项目切换器 + 跨仓聚合只读搜索带项目徽章与纯文本 `<mark>` 高亮，零 `innerHTML`、零外部 CDN，支持中/英切换）；单仓 `memweave studio --project DIR --allow-write` 100% 向后兼容。
  - **发行与视觉同步**：`MANIFEST.in` 增至 123 行（双构件 124 成员）；`scripts/smoke_distribution.py` 默认 18 标签原字节契约不变，`--details` 扩至 47 项（新增 `projects registry & status` 与 `studio multi-project read-only`）；新增 2 张多仓 Studio 全局总览中/英 Retina 截图（`docs/assets/studio_workspace_zh.png`、`studio_workspace_en.png`），原有 18 张截图保持零改动。
- **验收口径**：M1 四道强制探针 `545/545`（Probe 1–3）+ Probe 4 `12/12`（默认 18 标签原字节一致，`--details` `47/47`），真实无头 Chrome `159.0.8154.108` 多仓三视口（`1280/768/360`）14 项布局测量 0 溢出、跨仓搜索 3 仓命中、95 次响应 0 报错/0 外联，单仓 `--allow-write` 回归全绿；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,063/2,063`，基础环境 `2,044/2,063`（19 项均为可选依赖既有名单，0 新增跳过）；`core/**`（47 份）与 `storage/**`（11 份）等 162 项保护资产零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（本轮实测 `2,590,860` 字节）逐字节一致。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.14.2] - 2026-12-21

- **记忆生命周期治理与合规脱敏（方向 H）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）、`src/memweave/web/**`（7 份）、`src/memweave/api/**` 与全部 18 张既有截图零字节改动前提下，新增离线 SQLite 专用维护层（`src/memweave/lifecycle_ops.py` 与延迟导入 CLI `src/memweave/cli_lifecycle.py`），复用 `backup_ops` 停服守卫与跨进程 `runtime_mutex` 互斥锁：
  - **溯源零破坏垃圾回收（`memweave gc`）**：默认只读 `--dry-run`（活跃 WAL 零写入），须显式传 `--apply` 落盘；支持 `--older-than <Nd>` / `--before <UTC>` / `--task` / `--session` 与 `--vacuum-only`；**永不删除任何 `memories`、`memory_sources`、`memory_audit_logs`、`memory_code_anchors`、`core_blocks` 行**，并严格保护一切被记忆、审计、`human_confirmed`、未完成任务、会话摘要、工具归档或保留 `episodes` 引用的原始 `turns`，100% 守住决策版本链与 `as_of` 回放；仅清理超期无引用闲聊/日志 `turns`、已完成 `consolidation_jobs`、过期无引用 `episodes`、孤立图节点与空壳 `session_scenes` 并同步 FTS5/`mw_vec_*` 索引；`--apply` 默认先生成 `<db>.pre-gc.<ts>.tar.gz` 安全备份（支持 `--backup-out` 或 `--no-backup`），提交前原样恢复 append-only 双触发器并核验 `PRAGMA foreign_key_check` / `integrity_check` 与 `VACUUM` 空间回收。
  - **合规优先物理页零残留脱敏（`memweave redact`）**：默认只读预览，支持 `--turn-id`、`--match`、`--match-file`（支持 `-` 从 stdin 读入避免密钥留痕于命令行历史）与受限有界复杂度 `--regex`（拒非法/可空/高复杂度模式）；覆盖全 9 张含文本表（JSON 字段递归脱敏并严格保真 `json_valid` 约束）与全部 5 张 FTS5 索引（含无正文 `turns_stem_fts` `delete-all` 全量重建），同步删除受影响 `mw_vec_*` 向量行（缺 `sqlite-vec` 扩展遇向量库自动 fail-closed 拒写）；事务内保护 `PRAGMA data_version` 并在 `NORMAL` 锁下先映射 `-shm` 再升/降 `EXCLUSIVE` 锁，确保 `VACUUM` + `wal_checkpoint(TRUNCATE)` 后库文件与伴随文件均无孤立 `-shm` 且原始字节扫描原秘密 0 残留；**输出与错误诊断全程零密钥回显**，`--apply` 默认不落盘未脱敏副本（如需留底显式传 `--backup-out`）；在 `--project` 模式下只读扫描 `.memweave/decisions.lock.json`（绝不静默改写 Git 账本），命中即发零回显告警并提示重跑 `memweave sync export` 及核查 Git 历史/轮换密钥。
  - **发行与运维同步**：`__main__.py` 延迟导入守住 `memweave doctor --json` 首次导入 `READ_ONLY` 审计；`MANIFEST.in` 增至 121 行（双构件 122 成员）；`scripts/smoke_distribution.py` 默认 18 标签契约不变，`--details` 扩至 45 项（新增 `gc dry-run & apply` 与 `redact zero-residue`）；[deploy/OPERATIONS.md](deploy/OPERATIONS.md) 补充离线生命周期维护、合规边界与 PostgreSQL 等价说明。
- **验收口径**：M1 四道强制探针 `507/507`（Probe 1–3）+ Probe 4 `12/12`（默认 18 标签原字节契约不变，`--details` `45/45`）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `2,023/2,023`，基础环境 `2,004/2,023`（19 项均为可选依赖既有名单，0 新增跳过）；`core/**`（47 份）与 `storage/**`（11 份）等 166 项保护资产零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（本轮实测 `2,590,858` 字节）逐字节一致。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.14.1] - 2026-12-21

- **分发触达与生态扩展（方向 J）**：在保持 `src/memweave/core/**`（47 份）、`src/memweave/storage/**`（11 份）与 `docker-compose.postgres.yml` 零字节改动的前提下，补齐官方容器镜像自动分发、五款新兴主流编码客户端接入与四份断网可运行实战示例：
  - **GHCR 官方双架构预构建镜像自动发布（`.github/workflows/publish-container.yml`）**：Tag 推送（`vX.Y.Z`）先经 `verify-image` 验证版本一致性、非 root UID `10001`、只读根文件系统、`/readyz` 与 RBAC `/metrics` 权限矩阵，通过后由 `publish-ghcr` 自动构建并推送 `linux/amd64,linux/arm64` 双架构镜像至 `ghcr.io/zelos02/memweave`（附 OCI 标签与 `actions/attest-build-provenance` 构建溯源证明，仅使用原生 `GITHUB_TOKEN`、零自定义密钥）；`docker-compose.yml` 同步支持默认拉取预构建镜像（`MEMWEAVE_IMAGE` 可覆盖）与本地 `build: .` 双模式，并更新 `deploy/.env.docker.example` 与 `deploy/OPERATIONS.md`。
  - **5 款新主流客户端一等接入（最小写入面原则）**：`memweave init` / `memweave setup` 新增 **`vscode`**（别名 `copilot`，写入 `.vscode/mcp.json` `"servers"` 与 `"type": "stdio"`；`--with-rules` 写入带 `applyTo: "**"` 与托管标记的独立 `.github/instructions/memweave.instructions.md`，绝不碰 `.github/copilot-instructions.md`）、**`opencode`**（写入 `opencode.json` `"mcp"` 与数组型 `command`、严格校验布尔 `enabled is True`）、**`gemini-cli`**（别名 `gemini`，写入 `.gemini/settings.json` `"mcpServers"`），以及严格 `snippet_only` 的 **`windsurf`** 与 **`cline`**（绝不越界写家目录；除 `vscode` 外 4 端 `--with-rules` 均输出安全片段保护已有 `AGENTS.md` / `GEMINI.md`）；交互式 `setup` 原有编号 `1`～`8` 保持不变，新增 `9`～`13`。
  - **4 份零 Key 断网可运行实战示例（`examples/`）**：新增 [examples/README.md](examples/README.md) 与 `01_embedded_chatbot.py`、`02_langgraph_workflow.py`、`03_openai_agents_memory.py`、`04_selfhosted_rbac_client.py`（均默认在临时目录零残留离线运行，支持 `--json` 与 `--db-path`，不打进 PyPI wheel，纳入 `tests/test_examples_runnable.py` 自动化回归）。
- **验收口径**：M1 四道强制探针 `457/457`（Probe 1–3）+ Probe 4 `12/12`（默认 18 标签契约不变，`--details` 43/43 新增 `ecosystem clients preview`，sdist/wheel 120 成员均不含 `examples/` 与 `.github/`）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `1,951/1,951`，基础环境 `1,932/1,951`（19 项均为可选依赖既有名单，0 新增跳过）；`core/**`（47 份）与 `storage/**`（11 份）零漂移，同次种子公开确定性夹具 BM25 双路径 `200/200`（本轮实测 `2,590,864` 字节）逐字节一致。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.14.0] - 2026-12-20

- **生产自托管与运维套件（方向 G 收官 `E → A → G` 路线图）**：在保持 `src/memweave/core/**`（47 份）与 `src/memweave/storage/**`（11 份）零字节改动前提下，补齐单机本地与团队生产自托管所需的四大核心能力：
  - **SQLite 零依赖在线热备与演练恢复（`memweave backup` / `memweave restore`）**：采用只读事务固定 WAL 快照点 + 分页 `sqlite3.Connection.backup()`，产出单文件 `.tar.gz`（`manifest.json` + `memweave.db` + 可选 `--include-lock`），内置 `PRAGMA quick_check` / `integrity_check`、物理 USTAR 头部白名单解析（防隐藏 PAX/GNU 路径注入与压缩炸弹）、`backup verify`、`restore --dry-run`、活跃服务与异常 `server.json` Fail-closed 拒写、统一跨进程 `runtime_mutex`、`--force` 覆盖前 `.pre-restore` 自动保底快照、旧 `-wal`/`-shm` 伴随文件隔离清理与异常自动回滚；`__main__.py` 延迟导入确保 `memweave doctor --json` 首次导入只读审计守卫零破坏。
  - **多租户读写分离 Token 鉴权（覆盖 REST + MCP）**：新增无状态配置化三角色 `read` / `write` / `admin` 与每把 Token 独立 `tenants` 白名单，支持 `MEMWEAVE_API_TOKENS` 与 `MEMWEAVE_API_TOKENS_FILE`（支持 Docker/K8s Projected Secret 只读挂载与 `samestat` 防 TOCTOU），常量时间比对并按请求挂载 `request.state.auth_principal`（64 路并发零串号）；占位符示例密钥启动自动熔断不可认证；`read` Token 调用 MCP 写工具（`memweave_update_task_state` / `memweave_ingest_agent_event`）在 handler 执行前即 `403` 拦截；100% 向后兼容既有 `MEMWEAVE_API_KEY` 与 `MEMWEAVE_ALLOWED_TENANTS`（取交集）。
  - **真实探库 `/readyz` 与零依赖 Prometheus `/metrics`**：保留 `/healthz` 存活契约不变；新增免鉴权 `/readyz` 对 SQLite / PG16 执行真实只读探库（正常 `200`、断连/关闭返回 `503`，零 DSN/路径/堆栈泄露）；新增纯标准库零第三方依赖 `/metrics`（`text/plain; version=0.0.4`，含 7 族低基数指标），启用鉴权时默认仅限 `admin` Token 访问（匿名 `401`、`read`/`write` 返回 `403`），支持 `MEMWEAVE_METRICS_PUBLIC=true` 显式放开内网免密抓取。
  - **多阶段非 root 容器化与生产运维指南**：新增多阶段非 root `Dockerfile`（基于 `python:3.13-slim`、UID/GID `10001`、纯 Python `/readyz` `HEALTHCHECK`）、`.dockerignore`、根目录生产 `docker-compose.yml`（`memweave` + PG16/`pgvector` 双服务、`read_only`、`cap_drop: [ALL]`、`no-new-privileges`、只读挂载令牌文件、默认仅绑定 `127.0.0.1`、保留原 `docker-compose.postgres.yml` 零改动），以及 `deploy/init-postgres.sql`（独立最小权限非超级用户 `memweave` 并清空远端 `postgres` 密码）、`deploy/tokens.example.json`、`deploy/.env.docker.example` 与 [deploy/OPERATIONS.md](deploy/OPERATIONS.md)（含 PG16 `pg_dump` / `pg_restore` 演练命令）。
- **CI 现代化与 Studio v2 视觉同步**：升级全部 GitHub Actions 工作流至 Node 24 原生官方版本（`checkout@v6`、`setup-python@v6`、`upload-artifact@v6`、`download-artifact@v7`），并在 CI 新增真实 `docker build` + 非 root UID + `/readyz` + RBAC `/metrics` 容器冒烟任务；同步刷新 6 张 Studio v2 Retina 截图以反映四页签、Git 团队清单比对与受控治理抽屉。
- **验收口径**：M1 四道强制探针 `620/620`（覆盖 23 个模块 `493` 个独立节点，含活跃 WAL 并发热备、`64` 路双后端并发零串号、PG16 `/readyz` `200`/`503` 与 `docker compose config` 实测）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `1,873/1,873`，基础环境 `1,854/1,873`（19 项均为可选依赖既有名单，0 新增跳过）；`core/**`（47 份）、`storage/**`（11 份）与 `docker-compose.postgres.yml` 零字节改动，同次种子公开确定性夹具 BM25 双路径 `200/200`（本轮实测 `2,590,862` 字节）逐字节一致；`sdist`/`wheel` 120 成员仓外 Python 3.12 离线实装冒烟通过（默认 18 标签契约不变，`--details` 42 项）。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.13.3] - 2026-12-20

- **`memweave studio` v2 安全可控本地决策工作台**：默认 100% 保持物理只读（内存 WAL 前缀重放、零写锁、不触碰 `-shm`、所有非 `GET`/`HEAD` 请求返 `405`），通过显式 `memweave studio --project . --allow-write` 解锁浏览器受控决策治理闭环（严禁搭配 `--db-path`，启动即拒退出码 `2`）：
  - **六重本地 Web 安全防线**：仅绑定数字回环端口；显式 `--allow-write` 时于进程内存生成 256-bit CSPRNG 令牌（严禁进入 URL Query / Cookie / 本地存储 / HTML），经严格同源 `GET /api/studio/session` 下发至前端内存闭包；所有写接口强制校验回环 `Host`、唯一 `Origin`、`Sec-Fetch-Site: same-origin`、`X-MemWeave-Studio-Token` 恒定时间比对、`application/json` 媒体类型、64 KiB 流式上限与严格 JSON 解码；权威写入复用 `sync_write` 模式（兼容活跃服务本机认证转发 / 异常 `server.json` Fail-closed 拒写 / 无服务嵌入式原子写）。
  - **三项受控治理闭环（全走 `expected_version` 乐观锁与 `human_confirmed` 溯源）**：
    - `NEEDS_REVERIFY` 一键「确认复核」（`POST /api/studio/decisions/reverify`）：现场核验干净 Git `HEAD` 与跟踪索引（主动拒跑仓库自定义 `filter.*`/`include.*`，文件缺失或工作区有未提交脏改时 `409` 阻断并引导先提交或更正/撤回）；
    - 槽位「更正」（`POST /api/studio/decisions/update`）：编辑正文与可选安全相对路径锚点，旧版本完整留在演化链与 `as_of` 中，版本漂移返 `409`；
    - 槽位「撤回」（`POST /api/studio/decisions/retract`）：抽屉二次确认写入合法 `human_confirmed` `DELETE` 墓碑（事务内二次校验 `sync_ledger._withdrawal()`，与 `memweave sync export` 端到端无缝互通，未确认来源槽位返 `409 confirmation_required` 绝不伪造来源）。
  - **两大只读增强与 UI/测试打磨**：新增第 4 顶栏页签「全局搜索」（`GET /api/studio/search`，跨会话聚合检索决策/记忆/原话，严守 `as_of` 零未来泄露与先脱敏再截片，纯文本节点 `<mark>` 高亮零 `innerHTML`）；在「决策」页顶部集成可展开的 Git 团队清单只读 diff 状态条（`GET /api/studio/sync-diff`，复用 `sync_ledger` 展示 6 类状态与一键复制 CLI 命令，绝不写盘）；修复窄屏视口下长任务标识下拉框截断问题；根治 `tests/test_memory_write_grounding.py` 随机 `uuid4()` 偶发命中 `"5000"` 的误报隐患。
- **验收口径**：四道强制探针 `400/400`（覆盖 `390` 个独立节点，含真实无头 Chrome `159.0.8154.108` 在 1280/768/360 三视口 0 溢出与端到端写入实操）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `1,773/1,773`，基础环境 `1,754/1,773`（19 项均为可选依赖既有名单，0 意外跳过）；`src/memweave/core/**`（47 份）与 `src/memweave/storage/**`（11 份）零字节改动，同次种子公开确定性夹具 BM25 双路径 `200/200`（本轮实测 `2,590,860` 字节）逐字节一致；`sdist`/`wheel` 116 成员仓外 Python 3.12 实装冒烟通过（默认 18 标签契约不变，`--details` 38 项）。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.13.2] - 2026-12-20

- **团队「活 ADR」随 Git 同步（`memweave sync`）**：新增 `memweave sync export`、`memweave sync diff` 与 `memweave sync import`，让团队把确认过的架构决策随 Git 仓库共享评审，同时把个人原话、临时 `assistant_checkpoint`、密钥与私有路径严格留在本地：
  - **确定性导出（`sync export`）**：默认预览、加 `--apply` 原子写出 `.memweave/decisions.lock.json`（按 `slot_key` 升序、零随机 UUID/本机路径/用户名，跨机器导出逐字节一致），可选 `--markdown` 同步生成只读人类审阅视图 `.memweave/DECISIONS.md`（绝不回读，防双源分叉）；仅准入 `slot_key != NULL` 且 `source_type="human_confirmed"` 的活跃决策与合法撤回墓碑（墓碑不留旧正文）；命中密钥/私人路径/内部域名/路径逃逸**硬拒导（Fail-closed）**且 0 写入、0 明文回显。
  - **幂等导入与冲突裁决（`sync import`）**：默认预览、加 `--apply` 才落库，严格校验 `schema_version`、`decision_digest` 防篡改、重复键与路径安全；重复导入 100% 幂等（0 重复原话/版本）；遇本地分叉冲突默认 `--strategy fail` 原子中止（0 半截写入），支持显式 `--strategy keep-local`（跳过冲突仅导无冲突项）或 `--strategy prefer-git`（走 `expected_version` 乐观锁写入新版本或受控撤回，旧本地版本完整保留在历史链与 `as_of` 中）。
  - **只读比对与 `SessionStart` 漂移联动**：`memweave sync diff` 全程内存 WAL 只读快照（缺库零建库、零写锁）；`memweave hook session-start` 在项目存在 `.memweave/decisions.lock.json` 且存在未同步新增或冲突时，只读追加紧凑提示（`SYNC_AVAILABLE` / `SYNC_CONFLICT`，含新克隆无库场景零建库提示，锁文件损坏全链路 fail-open）。
- **验收口径**：四道强制探针 `276/276`；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `1,678/1,678`，基础环境 `1,659/1,678`（0 意外跳过）；`src/memweave/core/**` 与 `src/memweave/storage/**` 全部零字节改动，同次种子公开确定性夹具 BM25 双路径 `200/200`（`2,590,858` 字节）逐字节一致；`sdist`/`wheel` 115 成员仓外实装冒烟通过。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.13.1] - 2026-12-19

- **内置生命周期 Hook 引擎（`memweave hook`）**：新增 `memweave hook session-start`、`memweave hook stop` 与 `memweave hook git-status`（支持 `--stale-only` 与 `--snippet`），免克隆源码、免另开 HTTP 端口，直接与 MCP / `memweave studio` 共用 `project_scope()` 本地账本：
  - `session-start` 缺库绝不建库，复用只读内存 WAL 快照（与活跃 IDE 零写锁冲突、不触碰 `-shm`），自动将活跃决策与真实 Git `NEEDS_REVERIFY` 失鲜警告置顶注入，异常全链路 fail-open；
  - `stop` 坚持严格结构化零噪音，仅解析回复末尾合法 `memweave-checkpoint` 块，标为 `assistant_checkpoint` 并按确定性 `external_event_id` 幂等落盘，内置 NFKC 密钥与私有路径拦截守卫；
  - `git-status` 严格只读核验代码锚点，加 `--snippet` 输出非破坏式 `.git/hooks/post-commit` / `post-checkout` 提醒片段，绝不自动覆盖用户 Git 钩子。
- **多 Harness 一等接入矩阵**：在原有 `codex` / `antigravity` / `cursor` / `generic` 基础上新增 **`claude-code`**（项目根 `.mcp.json`）、**`workbuddy`**（`.workbuddy/mcp.json`）与 **`deepseek-harness`**（别名 `dsh`，严格 `snippet_only` 输出 `@deepseek-ai/dsh-mcp-client` YAML 补丁块，绝不越界写入 `$DSH_HOME`）。
- **自动记忆闭环安装（`--with-rules` / `--with-hooks` / `--with-automation`）**：
  - `memweave init` 默认保持纯 MCP 零破坏，显式启用新开关后可预览并原子写入独立规则文件（`.cursor/rules/memweave.mdc`、`.claude/rules/memweave.md`、`.workbuddy/rules/memweave.md`、`.agents/rules/memweave.md`）与非破坏式 JSON Hook 合并（`.claude/settings.local.json`、`.codex/hooks.json`），交互式 `memweave setup` 默认推荐勾选；
  - 规则模板按客户端能力分层：仅启用 `Stop` Hook 的端引导末尾附 `memweave-checkpoint`，纯 MCP 端引导直接调用 `memweave_ingest_agent_event`；无托管标记的用户手写规则绝不覆盖，亦不覆写已有 `CLAUDE.md` / `AGENTS.md`。
- **验收口径**：四道强制探针 `206/206`（含 Windows 含空格中文路径空 PATH 真实子进程 Hook 实测）；扩展环境与 Docker PG16 + `pgvector` 全量回归各 `1,608/1,608`，基础环境 `1,589/1,608`（0 意外跳过）；58 份核心检索与存储文件逐字节零改动，公开确定性夹具 BM25 双路径 `200/200`（`2,590,860` 字节）逐字节一致；`sdist`/`wheel` 111 成员仓外实装详细冒烟 `32/32`。`v0.9` 云端盲测与 `v0.10.0` 计时保留原版本归属。

## [0.13.0] - 2026-12-19

- **真库双轨只读可视化控制台（`memweave studio`）**：新增 `memweave studio [--project DIR | --db-path PATH]` 命令（默认回环 `127.0.0.1:8765`，支持 `--port 0`、`--no-browser`、`--no-verify`），无需外部 CDN 或 Node 构建即可在浏览器直观审计真实项目库与聊天记忆库；保留原有无参 `memweave` 零配置演示台 100% 兼容。
- **双轨三视图与一键衔接 IDE**：
  - **编程决策与代码失鲜看板**：展示活跃决策、真实 Git `NEEDS_REVERIFY`/`OK`/`UNKNOWN` 状态灯、精确失鲜原因、槽位版本演化链（含 `REJECTED_STALE` 审计）、原话直溯侧栏与「一键复制核验提示词」；
  - **长对话记忆与时光回放**：自动发现真实任务与会话，提供 `as_of` 历史时点回放（零未来泄露）、原话流检索，以及 `entity_dossiers` 实体档案与 `session_scenes` 跨会话主题场景（老库缺附表自动优雅降级）；
  - **隐私体检与脱敏导出**：内置 `doctor` 外发清单与缓存状态，支持一键下载正向字段白名单脱敏的 Markdown / JSON 审计报告；顶栏支持中/英切换与可选 3 秒轻量自动刷新。
- **物理只读与本地 Web 安全**：在内存中重放已提交 WAL 前缀（避免触碰 `-shm` 共享读标记，与活跃 IDE 写入零锁冲突，缺库绝不偷建空库）；仅允许数字回环绑定、严格端口 `Host` 校验防 DNS Rebinding、同源 `Origin` 与 `Sec-Fetch-Site` 防跨站读取、全 `GET` 拒写（405）、严格 CSP 与零 `innerHTML` 渲染。
- **验收口径**：真实 Chrome 双视口（1440×1000 / 390×844）交互 31/31 通过、0 报错/0 外联；三套全量 pytest（扩展与 Docker PG16.16/`pgvector` 0.8.7 各 `1,531/1,531`，基础 `1,512/1,531` 零意外跳过）；默认 BM25 `648/648` 逐字节一致；`sdist`/`wheel` 109 成员仓外实装冒烟 `29/29`。核心检索算法零改动，`v0.9` 盲测与 `v0.10.0` 计时保留原版本归属。

## [0.12.1] - 2026-12-18

- **默认 `local-hybrid` 单调空结果救援与闲置预算尾部语义追加**：新增显式开关 `MEMWEAVE_LOCAL_HYBRID_TAIL_BACKFILL`（仅 `local-hybrid` 默认开启，可单变量关闭，其余七档与空预设 BM25 100% 物理隔离零漂移）。常规检索即将返回空上下文时按有界 E5 阈值救援，有闲置预算时在原有前排证据之后严格尾部追加高分语义原话，继续守住淘汰源屏蔽、`as_of` 零未来泄露与原话逐字溯源。
- **公开代码仓确定性对比基准（Ext-2a & Ext-2b）**：新增离线 100% 可复现的多提交真实 Git 沙盒评测套件 `eval/coding_ext2/` 与公开报告 [Ext-2a 报告](docs/BENCHMARKS_CODING_EXT2.md)、[Ext-2b 报告](docs/BENCHMARKS_CODING_EXT2B.md)。
- **防退化与实测口径**：在历史已消费 P0 离线回放中，LoCoMo 完整覆盖从 `33/93 (35.48%)` 升至 `36/93 (38.71%)`（`+3` 题 / `+4` 来源），LongMemEval-S `69` 题零退化，`query-pro` 与 `cognitive-offline` 各 `194/194` 装配逐字节一致，默认 BM25 `648/648` 逐字节一致。`Ext-2b` 因题面共享词触发天花板（含纯 BM25 在内全员 10/10，证实 0 退化、0 污染与 15/15 代码失鲜）；非盲同尺参考 `Ext-2a test` 无槽自由文本从 `1/5` 升至 `5/5`。`v0.9` 盲测与 `v0.10.0` `19.934 s` 计时均保留原版本归属。

## [0.12.0] - 2026-12-17

- 分发名改为 `memweave-ai`，保留 Python 导入名 `memweave` 和原有两个命令，新增 `memweave-ai` 命令别名。提供 [PyPI 说明页](docs/PYPI_README.md)、免克隆安装和升级指引。旧源码环境迁移建议使用独立环境，确认新入口后再替换项目注册。
- `init` 和 `setup` 支持 `--launcher auto|pinned|portable|uvx`。默认拒绝固定易失缓存路径，保留 `--portable`。uvx 配置按预设选择依赖，向导在本机解释器中进行自检，不启动 uvx 下载软件包。
- 发布构建从逐文件清单隔离取材，校验 sdist、wheel、运行时资源、元数据与仓外安装。新增支持 TestPyPI 和 PyPI 独立环境的 OIDC 工作流，实际发布需维护者授权。
- 本版验证分发和启动流程。盲测数据归属 `v0.9`，`19.934 s` 安装计时归属 `v0.10.0`，`v0.11.x` 各轮验收数字沿用原版本记录。

## [0.11.2] - 2026-12-17

- 安装向导默认安装 `.[local-embed]`，经确认准备约 135 MB 的 E5，优先推荐离线 `local-hybrid`。拒绝、准备失败或扩展缺失时回退 `local-fast`。支持 `-FastOnly` / `--fast-only` 与本机目录导入。
- 项目 MCP、`init` 和 `setup` 支持显式模式与七档预设。`--replace` 精准更新选中的 MemWeave 注册，预览列出数据外发范围。项目进程按档位读取必要变量，拒绝复用不兼容的守护进程。空预设沿用 SQLite BM25。
- 新增 `memweave model status` 和 `memweave model download e5|bge`，通过固定 SHA-256 校验后写入缓存。运行时只读取本机文件。见[模型来源与校验表](docs/THIRD_PARTY_MODEL_NOTICES.md)。

## [0.11.1] - 2026-12-16

- `memweave init` 默认固定当前 Python 环境的可执行文件和项目路径，支持 Cursor。使用 `--portable` 可保留裸命令。预览与应用回执均隐藏本机路径，同名配置冲突时拒绝覆盖。
- 新增 `memweave setup`，支持交互选择和非交互 JSON 预览。确认后先在临时项目中运行只读诊断与 MCP 握手，再逐文件写入。自检不向业务库写入示例记录。
- PowerShell 和 Shell 安装脚本在源码目录管理独立虚拟环境，支持本地 wheelhouse。双语上手指南新增代装提示、单行安装与跨会话更正示例，保留手动接线、Python、CLI 和 Studio 路线。

## [0.11.0] - 2026-12-16

- **决策溯源**。SQLite 和 PostgreSQL 16 新增 `turn_provenance`、`memory_code_anchors` 两张附表及索引，保留原表结构。`source_type` 标明来源，存量记录缺少来源时返回 `unknown`，Codex 检查点标为 `assistant_checkpoint`。可选的 `event_time` 记录事件发生时间。同一任务内重复提交相同 `external_event_id` 时，事务内复用首次写入结果。原话中只有部分断言过期时，按槽位标注冲突。
- **代码核验**。客户端 `git_probe` 只读采集提交和工作区变更。服务端根据传入的状态与锚点确定 `needs_reverify` 及原因，不启动 Git 子进程。核验结果区分 `OK`、`NEEDS_REVERIFY` 和 `UNKNOWN`，证据不足时保留原决定并标为未知。
- **Codex ↔ Antigravity**。`project_runtime` 统一项目标识与本地库位置。`memweave-mcp --project <dir>` 自动复用同项目、同模式的健康本机服务，也可直接连接项目 SQLite WAL 库。`memweave init` 默认预览，`--apply` 按文件原子合并配置，遇到同名冲突时拒绝写入。
- **嵌入与命令行**。三行 Python 即可通过 `MemWeaveClient.local(...)` 在进程内使用 SQLite，退出 `with` 时释放资源。`memweave decisions [--project DIR | --db-path PATH] [--slot SLOT] [--verify] [--json]` 只读列出活跃决策。`--verify` 需要项目目录，默认使用当前目录。
- **本地验收**。M1 的 `local-embed` 扩展与 Docker PostgreSQL 16 + `pgvector` 全量矩阵各通过 `1,234/1,234` 项。空预设 SQLite BM25 的 `648/648` 包与基线逐字节一致。`v0.11.0` 未重跑云端问答，历史盲测归属 `v0.9`，`19.934 s` 的零密钥上手计时归属 `v0.10.0`。

## [0.10.0] - 2026-12-16

- 根许可证为 Apache-2.0，新增贡献和安全报告说明。Python 分发包、运行时与插件同步版本，CI 校验许可证和版本。
- 同步和异步 SDK 不再主动填入未指定的召回预算与条数。Codex Hook 在 local 模式展开与服务端相同的预设，保留显式覆盖。依赖旧 SDK 限额的调用方可显式传入 `token_budget=1800, limit=8`。
- Observer 用半开区间记录已提交的字符，V2 和 Compact 互切时只处理缺口。读取旧二元游标时按 8,000 字符保守估计，旧宽窗可能需要重查部分文本。无表结构迁移。
- 新增只读 `memweave doctor --json` 和 `python -B scripts/smoke_local.py --summary`，保留原启动参数与默认 JSON。双语 SDK 示例直接纳入测试。
- 本轮保留空预设 SQLite BM25 路径，未新增云端评测。首页区分历史子集分数、双集裁决、引文可见性与缓存成本。

## v0.9.0 · 2026-12-16

本版汇总 v0.6.0 之后的本地检索、认知记忆和开发工具改进。若已使用本地模式并希望继续使用原版 BM25，请保持 `MEMWEAVE_LOCAL_PRESET` 为空。新安装的默认运行模式仍是 `fake`。

### 本地存储与检索

- SQLite 原话和来源权限仍由主库管理。可选 `sqlite-vec` 和 ONNX Runtime CPU 嵌入支持 E5 与 BGE-M3。模型文件按 SHA-256 校验，索引检查模型指纹和维度。
- 加入混合召回、日期与时序展示、证据窗口、同会话配对和来源核验。精确标识符检索保留词法路径。
- SQLite 与 PostgreSQL 16.16 的来源可见性和历史版本逻辑通过双后端对照。批量核验和候选筛选降低了旧槽检索耗时。在 3,600 条活跃记忆的本地压测里，P95 为 43.83 ms，相对历史 31.19 s 参考值约快 712 倍。

### 认知记忆

- Observer V2 提取会话要点与带来源的事实。Reflector 合并同义事实并生成跨会话主题与全局时间线。历史查询按版本有效期和原话时间过滤。
- Planner 从问题生成多视角查询，Listwise 在授权候选中精选。宽预算档在首轮限制会话占用后弹性回填 L3，可取同会话前后各一条原话。认知档还能沿派生证据找回原话。
- 提供七个显式选择的本地预设，覆盖两档离线检索、两档免写入整理的查询方案和三档认知方案。新增 `query-pro-bge`，保留单变量覆盖。`cognitive-compact` 仍为实验档。

### 接入与交付

- 增加 [Codex 项目接入](integrations/codex/README.md)、Windows 启动器、项目记忆检查点和本机服务复用检测。模型与检索开关参与复用判断。
- Python 包、API、MCP 与 Studio 版本同步为 0.9.0。新增[预设选型与离线缓存指南](docs/LOCAL_PRESETS.md)、[基准及限制](docs/BENCHMARKS_V09.md)和[本地检索回放说明](eval/LOCAL_EVAL.md)。

### 升级提示

- 已使用早期非空预设的用户，请核对弹性预算、邻句和反哺开关。旧配置文件显式设置的值仍然优先。使用 `query-pro*` 或认知档前，请确认允许发送的内容与模型费用。
- 切换向量模型前请备份并使用独立索引副本。回退到空预设时应同时撤销手工覆盖，无需删除已有记录。
- 历史双数据集终审未通过整体门槛。单段 LoCoMo 结果只说明该次背景下的表现。详细的未过线项目、配对区间和计费范围见[评测报告](docs/BENCHMARKS_V09.md)。
