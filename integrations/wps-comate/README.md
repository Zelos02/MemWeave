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

## 方式 B · 上传四文件技能包或直接离线复现

在仓库根目录执行 `python scripts/build_wps_comate_skill.py --verify --json`。核对返回的 SHA-256，将 `dist/memweave-wps-comate-skill.zip` 上传到 WPS Comate EDU「技能管理」。支持 `--output 目标.zip`。默认验证包括独立解压实跑，`--no-verify` 仅供本地调试。包内为 [SKILL.md](SKILL.md)、脚本和两份参考资料，无需安装 MemWeave。

未挂载 MCP 时，在支持 Python 3.11+ 和可写工作目录的执行环境中自动转入 `embedded_fallback`。也可从本目录或解压后的根目录执行下列命令。整个流程只需标准库，不需要网络、服务或密钥。

```sh
python scripts/memweave_skill.py init-demo --scenario all --db demo.db
python scripts/memweave_skill.py recall --task demo-campus_reimbursement_conflict --db demo.db
python scripts/memweave_skill.py recall --task demo-campus_reimbursement_conflict --as-of 2026-01-01T00:01:00Z --db demo.db
python scripts/memweave_skill.py analyze --task demo-project_collab_implicit_conflict --profile project_collab --db demo.db
python scripts/memweave_skill.py analyze --task demo-campus_missing_prerequisite --db demo.db
```

|[合成样本](sample_campus_data.json)|如何判读|
|---|---|
|差旅报销|当前上限 1500，历史曾为 2000。拟报 2200 超限，纯线上与线下盖章冲突。|
|项目协作|上限从 3000 降至 2000，预计开销 2600。另有线下开会与北京出差、公网 API 与纯离线约束两处冲突。|
|办事缺口|只问身份和校区，未确认前不提供确定办事口径。|

每次输出一个 UTF-8 JSON 对象。默认库为 `.memweave_skill.sqlite3`，默认范围依次为 upc-campus、demo-user、jinshan-cup-2026、campus-demo-1。指定 `--tenant`、`--user`、`--project`、`--task` 可切换，init-demo 为每个场景使用独立的 demo- 前缀任务。重复初始化相同样本不追加；如已补录则保留现场，改用全新演示库。清理时只移除自己创建且已关闭的演示库。文件读写权限由运行环境管理。

用 history 查 task_version 和版本链，用 source 加 `--turn-id` 核对全文。ingest 带 `--slot`、`--value` 和 `--expected-version` 写入。成功退出 0，陈旧版本退出 2，保留原话与 REJECTED_STALE 审计，其他错误退出 1。时间需含时区，历史区间含起点不含终点。analyze 的 query 只用于试算；冲突检测限于所列数值与关键词规则。详见[双模操作说明](SKILL.md)。

## 方式 C · 组织专家与云端连接器

按[阿里云香港 ECS 与 Comate Studio 发布手册](deploy/COMATE_STUDIO_GUIDE.md)准备 HTTPS、租户令牌和连接器。粘贴[专家人设及提问](references/expert_persona_and_sop.md)。只在指定组委会范围发布。真实连接优先，离线结果不自动同步。权限拒绝、写入结果未知时先核查，不自动降级重写。
