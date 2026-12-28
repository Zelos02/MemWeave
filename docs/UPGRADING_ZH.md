# 升级到 MemWeave v1.0.0

[English](UPGRADING.md) · [API 稳定性](API_STABILITY_ZH.md) · [English stability contract](API_STABILITY.md)

## 1. 兼容范围与准备工作

从 `v0.14` 至 `v0.19` 升级到 `v1.0.0`，受支持接口零破坏性改动。下列目标版本命令待正式发布后使用。保留旧版包或镜像、配置、数据库、锁文件和注册表。在隔离副本上演练恢复后再切换流量，最终备份前停止写入。明文归档应按源库的保护标准保管。

`1.x` 契约覆盖 Python SDK 导入和 `py.typed`、REST 探针与 18 个端点、MCP 客户端配置、CLI 行为、持久化数据及 18 个默认发行标签。弃用功能至少保留一个完整次版本周期（`1 minor`），并贯穿整个 1.x 系列。最早仅允许在 `v2.0.0` 进行破坏性移除。

SQLite 库与 PostgreSQL 16 的 schema 支持向前迁移。`.memweave/decisions.lock.json` 与 `projects.json` 保留 `schema_version=1`，双库备份均为 `format_version=1`。保留现有 MCP 注册和 Docker Compose 配置。如旧版本尚无某项维护命令，先用数据库原生工具备份，再用兼容的维护 CLI 操作副本。

## 2. 个人 SQLite 安装

在项目目录中确认项目与运行模式。有锁文件时在备份命令中添加 `--include-lock`。独立库改用 `--db-path` 指定数据库，并单独保存锁文件。每次使用新的归档文件名。

```sh
memweave backup --project . --output before.tar.gz --json
memweave backup verify before.tar.gz --json
```

验证成功后使用原安装工具。pip 环境执行 `python -m pip install --upgrade "memweave-ai==1.0.0"`。uv tool 环境执行 `uv tool install --force "memweave-ai==1.0.0"`。保留部署所需的可选依赖。重新打开项目，核对数量并查询已知来源。

```sh
memweave --version
memweave doctor --json
memweave decisions --project . --verify --json
memweave projects list --registered-only --json
```

## 3. PostgreSQL 16 与 Docker Compose

使用带 PostgreSQL 扩展的运维安装，通过 `MEMWEAVE_POSTGRES_DSN` 提供已授权连接。`MEMWEAVE_POSTGRES_SCHEMA` 和 `MEMWEAVE_PGVECTOR_DIM` 应与运行服务一致。示例的目标 schema 为 `app_data`，请全程替换为实际名称。先确认数据库，停止写入，并按[运维指南](../deploy/OPERATIONS.md)保留原生转储。

```sh
memweave pg status --schema app_data --json
memweave pg backup --schema app_data --output before-pg.tar.gz --json
memweave pg backup verify before-pg.tar.gz --json
```

离线验真，核对 27 张表的行数，完整恢复须保留向量。将 `MEMWEAVE_IMAGE` 固定到已发布版本，使用 `python -m pip install --upgrade "memweave-ai[postgres]==1.0.0"` 更新运维包。先核对预览，再执行迁移。保留既有数据卷。

```sh
memweave pg migrate --dry-run --schema app_data --json
memweave pg migrate --apply --schema app_data --json
docker compose up -d memweave
memweave pg status --schema app_data --json
```

确认 `GET /readyz` 返回 200，核查状态、迁移、索引及抽样来源轮次。如果目标 schema 不可访问，先更正该 schema 的授权。切勿回退到 `public` 绕过限制。

## 4. 团队锁文件、CI 与 MCP

保留已审核并纳入版本控制的锁文件。执行 `memweave sync diff --json`，即使退出码为 0 也要查看差异。使用 `memweave sync import --json` 预览，解决冲突后再追加 `--apply`。以 `memweave sync check --json` 验证。版本可用后把 sync-check Action 固定到 `uses: Zelos02/MemWeave@v1.0.0`。使用原项目重启 MCP 客户端，检查发现过程、工具和一个只读资源。

## 5. 安全回滚

停止写入，将备份后产生的数据另行导出。恢复原配置并再次验真。SQLite 先预览，新目标可直接恢复。覆盖既有库须加 `--force`，系统会创建安全副本。只有内含锁文件的项目归档才添加 `--restore-lock`。

```sh
memweave backup verify before.tar.gz --json
memweave restore before.tar.gz --project . --dry-run --json
memweave restore before.tar.gz --project . --force --json
```

PostgreSQL 先在全新 schema 演练。确认准确目标和独立安全转储后，才可执行覆盖。`--replace-schema` 会替换已知 MemWeave 表中的数据，重启前核对行数、序列、触发器和向量。

```sh
memweave pg backup verify before-pg.tar.gz --json
memweave pg restore before-pg.tar.gz --schema recovery --dry-run --json
memweave pg restore before-pg.tar.gz --schema recovery --apply --json
memweave pg status --schema recovery --json
memweave pg restore before-pg.tar.gz --schema app_data --dry-run --json
memweave pg restore before-pg.tar.gz --schema app_data --apply --replace-schema --json
memweave pg status --schema app_data --json
```

重新安装原软件包或回退固定镜像，恢复配套的注册表和锁文件。确认就绪状态、决策与来源历史后再开放写入。遇到未知结构或归档版本时保留原件，改用支持该版本的读取器。切勿手工修改版本字段强行通过验证。

## 6. 历史测量口径

[变更记录](../CHANGELOG.md)与[基准说明](BENCHMARKS_CODING_EXT2.md)将长对话盲测归于 `v0.9`。`v0.10.0` 的离线上手计时 `19.934 s` 不含依赖下载。`v0.11.0` M1 的 local-embed 与 PG16 各通过 `1,234/1,234` 项测试。`v0.12.0` 的代码基准为 `Ext-2a`。这些测量值仅适用于原版本。
