# MemWeave × WPS Comate EDU

中国石油大学（华东）2026 年“金山杯”校园 AI 创新大赛 · 赛道一赛题 2「上下文关联关系分析」。评委可从方式 B 直接体验。全部样本均为人工合成，演示时请勿输入真实师生信息、票据、密钥、宿主路径或未公开材料。

## 方式 A · 桌面端接入

在已安装 MemWeave 的项目根目录选择一条命令预览。交互式 setup 的选项为 [14] WPS Comate。

```sh
memweave init . --clients wps-comate
memweave init . --clients comate --launcher portable --preset local-fast --with-rules --json
memweave setup --clients wps-comate --apply --json
```

仅选手动客户端时，即使加 `--apply` 也只显示片段。先备份个人配置，手动把 clients.wps-comate.config 内的 mcpServers.memweave 合并到 `~/.wpscomate/agent/mcp.json`，保留其他服务。规则片段单独按需粘贴。重载客户端后确认服务可见。

- **项目 stdio** 适合已有项目。auto 或 pinned 可能显示可执行文件和项目占位符，须在本机替换。portable 要求能找到 memweave-mcp 且从项目根目录启动。uvx 可能下载依赖，离线演示使用已装好的本地命令。项目绑定范围沿用服务返回值，不能强行改成样本四元组。
- **独立 stdio** 可参考 [mcp.stdio.json](mcp.stdio.json)，它使用 fake 模式、合成默认范围和独立数据库。请在可写的独立演示目录启动。
- **本地 HTTP 联动** 在空白演示目录设置 MEMWEAVE_MODE 为 fake，然后运行 `memweave --host 127.0.0.1 --port 8000`。打开 [MemWeave Studio](http://127.0.0.1:8000/)，选择校园办事或校园项目协作并加载一键演示。将 [mcp.json](mcp.json) 中的回环 /mcp 地址导入桌面端，使用与 Studio 相同的租户、用户、项目和任务。不要同时启用两个同名服务。该回环配置仅供本机，不能用于云端连接器。

### 日常办公与本地 E5

为日常工作另建私有目录和 SQLite 库，使用与赛题演示不同的四元组。独立 stdio 启动配置示例如下。请先安装含 `local-embed` 的版本并按[本地预设说明](../../docs/LOCAL_PRESETS.md)准备已校验的 E5 缓存。把这些值写入独立启动器的环境，使用自己的日常作用域，勿沿用演示模板的 fake 设置。

```ini
MEMWEAVE_MODE=local
MEMWEAVE_PROFILE=general
MEMWEAVE_LOCAL_PRESET=local-hybrid
MEMWEAVE_LOCAL_EMBED_CACHE_DIR=./model-cache
MEMWEAVE_LOCAL_EMBED_THREADS=2
MEMWEAVE_SQLITE_PATH=./daily.db
```

从该目录运行 `memweave model status --model e5 --cache-dir ./model-cache --json` 核对缓存，再由客户端启动 `memweave-mcp`。CPU E5 用于语义检索。项目代理模式沿用项目配置，需要时通过 `memweave init . --clients wps-comate --preset local-hybrid` 预览，不要假定它继承独立服务的画像。保留演示库，禁止把离线脚本库当作服务端数据库。

## 方式 B · 上传四文件技能包或直接离线复现

在仓库根目录执行 `python scripts/build_wps_comate_skill.py --verify --json`。核对返回的 SHA-256，将 `dist/memweave-wps-comate-skill.zip` 上传到 WPS Comate EDU「技能管理」。支持 `--output 目标.zip`。默认验证包括独立解压实跑，`--no-verify` 仅供本地调试。包内为 [SKILL.md](SKILL.md)、脚本和两份参考资料，无需安装 MemWeave。

未挂载 MCP 时，在支持 Python 3.11+ 和可写工作目录的执行环境中自动转入 `embedded_fallback`。也可从本目录或解压后的根目录执行下列命令。整个流程只需标准库，不需要网络、服务或密钥。

```sh
python scripts/memweave_skill.py init-demo --scenario all --db demo.db
python scripts/memweave_skill.py recall --task demo-campus_reimbursement_conflict --db demo.db
python scripts/memweave_skill.py recall --task demo-campus_reimbursement_conflict --as-of 2026-01-01T00:01:00Z --db demo.db
python scripts/memweave_skill.py analyze --task demo-project_collab_implicit_conflict --profile project_collab --db demo.db
python scripts/memweave_skill.py analyze --task demo-campus_missing_prerequisite --profile campus_service --db demo.db
```

默认 `all` 只演示前三场。`all-extended` 在其后追加论文和研发两场，亦可把场景名换成对应 id。五场与五个画像分别计数，通用办公由独立的自由槽位示例覆盖。

```sh
python scripts/memweave_skill.py init-demo --scenario all-extended --db demo.db
python scripts/memweave_skill.py analyze --profile academic --task demo-academic_paper_evolution --db demo.db
python scripts/memweave_skill.py analyze --profile coding --task demo-coding_decision_evolution --db demo.db
python scripts/memweave_skill.py recall --task demo-coding_decision_evolution --as-of 2026-01-01T00:00:00Z --db demo.db
python scripts/memweave_skill.py ingest --task memo --slot approval_stage --value 初审 --content "公文进入初审。" --expected-version 0 --db office.db
python scripts/memweave_skill.py analyze --profile general --task memo --db office.db
```

|[合成样本](sample_campus_data.json)|如何判读|
|---|---|
|差旅报销|当前上限 1500，历史曾为 2000。拟报 2200 超限，纯线上与线下盖章冲突。|
|项目协作|上限从 3000 降至 2000，预计开销 2600。另有线下开会与北京出差、公网 API 与纯离线约束两处冲突。|
|办事缺口|只问身份和校区，未确认前不提供确定办事口径。|
|论文实验|`academic_paper_evolution` 的基线从 Naive-RAG 更新到 BM25。|
|软件研发|`coding_decision_evolution` 从 FastAPI 转为 Go Gin，外部接口仍须兼容。|

每次输出一个 UTF-8 JSON 对象。默认库为 `.memweave_skill.sqlite3`，默认范围依次为 upc-campus、demo-user、jinshan-cup-2026、campus-demo-1。指定 `--tenant`、`--user`、`--project`、`--task` 可切换，init-demo 为每个场景使用独立的 demo- 前缀任务。重复初始化相同样本不追加；如已补录则保留现场，改用全新演示库。清理时只移除自己创建且已关闭的演示库。文件读写权限由运行环境管理。

用 history 查 task_version 和版本链，用 source 加 `--turn-id` 核对全文。ingest 带 `--slot`、`--value` 和 `--expected-version` 写入。成功退出 0，陈旧版本退出 2，保留原话与 REJECTED_STALE 审计，其他错误退出 1。时间需含时区，历史区间含起点不含终点。analyze 的 query 只用于试算；冲突检测限于所列数值与关键词规则。详见[双模操作说明](SKILL.md)。

## 方式 C · 组织专家与云端连接器

默认单文件使用已发布镜像，提供零构建的 `local-fast` 体验（本地 BM25）。需要语义检索时，在香港 ECS 叠加 [local-hybrid 配置](deploy/docker-compose.comate.hybrid.yml)，派生镜像只增补本地推理依赖，CPU E5 只放在服务器。评委端两种方式均无需安装模型。

按[阿里云香港 ECS 与 Comate Studio 发布手册](deploy/COMATE_STUDIO_GUIDE.md)准备 HTTPS、租户令牌和连接器。粘贴[专家人设及提问](references/expert_persona_and_sop.md)。只在指定组委会范围发布。真实连接优先，离线结果不自动同步。权限拒绝、写入结果未知时先核查，不自动降级重写。
