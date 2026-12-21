# 离线记忆示例

在已安装 MemWeave 的 Python 环境中从仓库根目录运行。四个脚本均使用本地 SQLite，无需 API Key、外部服务、LangGraph 或 OpenAI Agents SDK。示例不加载项目环境文件，不启动网络服务。

| 命令 | 观察结果 |
| --- | --- |
| `python examples/01_embedded_chatbot.py` | 将 Coral 更正为 Jade，拒绝过期写入，核对变更路径和逐字出处，再用 `as_of` 回看 Coral。 |
| `python examples/02_langgraph_workflow.py` | 规划节点记录目标和快照要求，执行节点在另一会话中读回最新地点并检查版本。 |
| `python examples/03_openai_agents_memory.py` | 导出 6 个函数工具，直接调用本地处理器写入、召回并回溯归档格式的决定。 |
| `python examples/04_selfhosted_rbac_client.py` | 用进程内 TestClient 和临时令牌验证租户隔离、读写权限、就绪检查和指标访问。 |

默认在临时目录运行，退出时关闭并删除数据库。使用 `--json` 输出结构化结果，第三例的 `tools` 字段包含完整函数定义。用 `--db-path` 指定专用演示库可保留记录。每次运行创建独立任务，重复运行不会覆盖上次的决策。

```sh
python examples/01_embedded_chatbot.py --db-path pearl-demo.sqlite3 --json
```

示例随源码提供，不随 wheel 安装。
