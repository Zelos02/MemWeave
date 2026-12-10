<div align="center">

# MemWeave

**可溯源的分层双时态记忆引擎 · Grounded Cross-Session Task Memory & Source Auditing**

**简体中文** · [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.6.0-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Local tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-762%20local%20passes-16A34A.svg)](tests/)
[![LoCoMo-100 v0.5.5](https://img.shields.io/badge/LoCoMo--100%20v0.5.5-90%2F100%20%7C%201688%20tok-7C3AED.svg)](eval/v0_5_5_clean_online_locomo100_report.md)
[![LongMemEval-S v0.5.5](https://img.shields.io/badge/LongMemEval--S%20v0.5.5-37%2F40%20%7C%2010%2F10%20holdout-059669.svg)](eval/v0_5_5_longmemeval40_report.md)
[![Track 1 ZH offline fixtures](https://img.shields.io/badge/Track%201%20ZH%20offline-18%2F18%20L1%2BL2-EA580C.svg)](eval/v0_6_0_jinshan_track1_report.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

*零 Neo4j · SQLite / PostgreSQL 16 双后端对等 · 原话核验与 `turn_id` 溯源 · 双层冲突澄清与主动追问*

[核心优势](#为什么选择-memweave) · [系统架构](#核心架构) · [双层冲突澄清与 Studio](#双层级联冲突检测与-studio-白盒体验) · [实测基准全景](#公开基准与中文四维实测全景) · [快速启动](#快速启动) · [MCP v2 与生态接入](#mcp-v2-与-agent-生态接入) · [生产部署](#生产配置真实模型双后端与安全隔离)

</div>

---

## 为什么选择 MemWeave？

长周期对话与编码智能体普遍受困于三大顽疾：**全量上下文导致延迟与成本飙升**、**Naive-RAG 把已过期旧值塞回提示词引发状态污染**、以及**跨会话多跳事实被碎片化切分而无法聚合推理**。

MemWeave 在 **SQLite / PostgreSQL 16 单一权威主存** 之上提供 **L0–L3 弹性预算内存、双时态版本链、零 Neo4j 四路并行检索、实体档案（Grounded Entity Dossiers）和跨会话主题 MemScenes**。`v0.6.0` 新增双层冲突澄清、原话核验和中文场景支持。

- **LongMemEval-S 选定 40 题（`v0.5.5` 历史实测）**：
  - **合并全量 40 题**：**`37/40（92.5%，Wilson 95% CI 80.1%–97.4%）`** vs `Naive-RAG` **`26/40（65.0%）`**，净胜 **`+27.5pp`**（配对 **`11–0` 零负场**，McNemar exact **`p = 0.0010` 显著**），`R@5 = 94.6%`、注入命中 **`95.8%`**、TTFT P95 降至 **`3,151.7 ms`**、**`0` 淘汰值泄露**。
  - **10 题全新未测留出纯盲测（Stage 3，0 重叠）**：**`10/10（100.0%）`**（7 大任务分层全满分，TTFT P95 `2,778.9 ms`，`0` 泄露）；**30 题主测** **`27/30（90.0%）`**，其中 `temporal-reasoning 8/8 (100%)`、`single-session-assistant 5/5 (100%)`、`preference 3/3 (100%)`、`abstention 3/3 (100%)`、`multi-session 7/8 (88%)`、`knowledge-update 7/8 (88%)`。
- **LoCoMo-100（`v0.5.5` 和 `v0.5.4` 历史实测 · 同模型 `deepseek-flash` 非思考 · 冻结 Judge 3.2）**：
  - **`v0.5.5` 干净库增量（`11/11` 门禁全过）**：**`90/100（90.0%）`**（`Maj@3` 铁稳 `90/100`，`0` 抖动），未测 86 题 **`78/86（90.7%）`**，留出语料 `conv-41` **`45/50（90.0%）`**（较 `Full-Context` 高 **`+16.0pp`**），Cat 2 时态 **`20/20（100%）`**、Cat 5 拒答 **`21/21（100%）`**，均题 Chat **`1,687.6 Token`**，TTFT P95 **`2.38 s`**，`0` 泄露。
  - **`v0.5.4` 干净库在线 / 端到端从零重建**：干净库 **`90/100 @ 1,669.9 tok`**（未测 86 题 `79/86 = 91.9%`）；端到端从零重建 **`88/100 @ 73.1% 注入, 1,657.5 tok, 644k 总账单（-38.0%）`**，`0` 泄露。
- **离线巩固成本直降 60.4%（`v0.5.0` 新增）**：通过非替换事实快路径 `ADD`、纯提问轮次跳过、跨短会话批合并、`synthesize_scene_batch` 批量情景综合与 `JSONDecodeError` 自动二分容错，`conv-26` 从零重建离线 Token 从 `308,219` 压降至 **`122,089（-60.4%，291.4 tok/轮）`**，LLM 调用从 `158` 降至 **`45（-71.5%）`**，同时保持 **0 淘汰值泄露**；50 会话级 LongMemEval-S 单题离线成本从 ~260k 降至 ~140k Token。
- **MCP v2 与主流 Agent 开箱即用（`v0.6.0` 升级至 11 个工具 + WPS Comate 套件）**：升级至 **11 个 MCP 工具**（新增 `memweave_analyze_context_relations` 上下文关联与双层冲突审计，以及一站式 `memweave_recall_context`、`memweave_get_entity_dossiers`、`memweave_search_scenes`），支持 `MEMWEAVE_DEFAULT_*` 默认作用域与无锁 `memweave-mcp` HTTP 转发桥；内置 **WPS Comate（[`integrations/wps-comate/`](integrations/wps-comate/README.md)）/ Claude Code / Cursor / Antigravity** 插件及零重依赖 **LangGraph / OpenAI Agents SDK** 适配器。
- **双层级联冲突检测与主动追问（`v0.6.0` 新增）**：新增 **`campus_service`（校园办事咨询）** 和 **`project_collab`（校园项目协作）** 两个中文场景 Profile，配合 L1 白盒规则、可选 L2 语义审核和 Studio 冲突与版本链视图。中文合成用例使用 `fake` 模式离线评测，L1+L2 通过 **18/18**，仅 L1 通过 **16/18**，`Recent-Truncate` 通过 **4/18**。[中文专项报告](eval/v0_6_0_jinshan_track1_report.md)

---

## 核心架构

![MemWeave v0.5.4 总体架构](docs/assets/architecture.png)

### 五大工程护城河

| 维度 | 核心机制 | 实测表现 |
| :--- | :--- | :--- |
| **1. 零 Neo4j 双后端严格对等** | 业务层零图数据库依赖，原生支持 **SQLite（WAL + FTS5 + 嵌入式 Qdrant）** 与 **PostgreSQL 16（GIN `tsvector` + `pgvector` / 远程 Qdrant）** 无缝切换 | `v0.6.0` 本地双后端回归 **762 项通过** |
| **2. 零在线 LLM 四路并行检索 + 同批精排** | **Arm 1** 稠密向量（`memories` + `turns` + `scenes` 复用单次 Query Embedding）· **Arm 2** BM25 词法 · **Arm 3** 双实体交集与说话人均衡 PPR · **Arm 4** 双时态区间 `temporal_spans`；主池 `36 + 6 + 6 + 4 scenes` **单次 Rerank 同批打分** | 0 额外在线 LLM / Embedding / Rerank 往返，装配 P95 **701.5 ms**（零重建） |
| **3. 离线确定性巩固与高性价比批处理** | `temperature=0.0` 确定性 `extract_batch` / `decide_batch`；兼容 `fact` 合并上限 `≤220` 字符 + 快路径 `ADD` + 跨短会话批合并 + 异常自动二分容错；`task_state` / `preference` / 显式替换信号严格 `UPDATE` | `conv-26` 离线 Token **`-60.4%`**、调用 **`-71.5%`**；误拉黑原话降 **84%–91%** |
| **4. 站立实体档案 + 会话情景（默认全开）** | **Grounded Entity Dossiers**（`≤220 tok`/实体）与 **MemScenes**（`batch_sessions=5` 批量综合，`≤160 tok`/会话，已接入 Qdrant & `pgvector` 双后端稠密索引）；在线采用互补门控注入 | 每条要点强校验 `memory_ids` / `turn_refs`，记忆变更自动标脏 `dirty=1` |
| **5. 当前值保护与 L0–L3 弹性预算** | `current` 模式对记忆、原话、图谱、时态、档案和场景执行 `inactive_superseded_guard`，并按层分配状态、近期原文、增量摘要和归档证据的预算 | `v0.5.5` LoCoMo-100 历史实测未观察到旧值泄漏，平均每题 **1,687.6 Chat Token** |

---

## 双层级联冲突检测与 Studio 白盒体验

`v0.6.0` 通过双层级联澄清处理办事咨询和项目协作中的条件冲突、隐性约束和前提缺失。Profile 控制是否启用主动澄清，`general` 默认关闭。原话核验适用于各个 Profile，明确要求引用时可取得可核验的原话和轮次 ID，冲突提示可展开来源链接。

| 层级 | 触发方式与成本 | 检出能力 | 溯源与防幻觉保障 |
| :--- | :--- | :--- | :--- |
| **Tier 1：L1 白盒规则与状态图谱** | 启用主动澄清 Profile 后**默认常驻**（**0 额外 LLM 调用、0 延迟增量**） | 声明式跨槽位互斥（如 `纯线上办理` vs `线下盖章原件`）、数值超限（`拟报销金额 > 预算上限`）、本轮隐式超额支出、历史版本指代歧义（`v1 -> v2`）与缺失必备前置条件（如未说明身份/校区） | 100% 确定性白盒，每条冲突绑定真实 `source_turn_ids`，离线零密钥完全可复现 |
| **Tier 2：L2 语义冲突审核器** | 按需开关（`MEMWEAVE_ENABLE_SEMANTIC_CONFLICT_CHECK=true` 或 Studio 勾选 **`L2 语义审核`**）；**L1 命中硬冲突自动短路跳过** | 捕捉无显式槽位的**隐性跨轮语义矛盾**（如前文“周三全天在北京出差”与本轮“周三下午古镇口实验室线下碰面”、未脱敏数据禁止外传与公开发布冲突） | **严格 `turn_id` 接地门控**：L2 输出若未引用有效历史 `source_turn_id` 直接丢弃，杜绝幻觉乱追问 |

**MemWeave Studio (`v0.6.0`) 交互亮点**：
- **中文任务状态与版本演化链**：自动将内部槽位渲染为中文业务名称，以 `v1 (已替代) → v2 (生效)` 时间线展示条件变迁，点击任意 `原话 #序号` 或 `溯源 <turn_id>` 按钮即可逐字定位原始对话气泡。
- **冲突白盒卡片 + L2 即时切换**：在「上下文冲突与主动澄清」面板实时展示 `L1 白盒规则` / `L2 语义审核` 标签与建议追问，支持界面一键开关 L2 现场对比消融效果。
- **一键校园场景演示 & 双策略现场对比**：支持按当前 Profile 一键回放 **校园办事咨询（`campus_service`）** / **校园项目协作（`project_collab`）** 合成脱敏对话；在「压缩与实测仪表盘」点击 **`现场对比`**（只读 `POST /api/v1/context/compare`，不污染对话历史），即可对当前问题实时双跑 `MemWeave` 与 `Recent-Truncate`。

---

## 公开基准与中文四维实测全景

两组公开基准的准确率来自 `v0.5.5` 历史实测。LongMemEval-S 选定 40 题答对 **37/40（92.5%）**，其中 10 题留出集答对 **10/10**。LoCoMo-100 答对 **90/100（90.0%）**，平均每题 **1,687.6 Chat Token**。[LongMemEval-S 报告](eval/v0_5_5_longmemeval40_report.md) · [LoCoMo-100 报告](eval/v0_5_5_clean_online_locomo100_report.md)

![MemWeave v0.5.4 公开基准实测对比](docs/assets/benchmarks.png)

### 一、LoCoMo-100 全量与留出语料演进（同模型 `deepseek-flash` 非思考 · 冻结 Judge 3.2）

> 冻结 100 题由 `conv-26`（先导 50 题）与 `conv-41`（留出 50 题）组成，其中 86 题为历史未测集。完整可审计报告见 [`v0.5.5` 干净库增量（90/100）](eval/v0_5_5_clean_online_locomo100_report.md) · [`v0.5.4` 干净库在线（90/100）](eval/v0_5_4_clean_online_locomo100_report.md) · [`v0.5.4` 从零重建（88/100 · 73.1% 注入 · 644k 账单）](eval/v0_5_4_rebuild_locomo100_report.md) · [`v0.5.3` 零重建守门](eval/v0_5_3_zerorebuild_locomo100_report.md) · [`v0.5.2` 零重建报告](eval/v0_5_1_zerorebuild_locomo100_report.md) · [`v0.4.9.1` 从零重建报告](eval/v4_9_rebuild3_locomo100_report.md) · [零重建基线报告](eval/v4_9_zerorebuild_locomo100_report.md)。

| 策略 / 里程碑 | 全量 100 题 | 未测 86 题 | `conv-41` 留出 (50) | Cat 1 多跳 | Cat 2 时态 | Cat 5 拒答 | 注入命中 (75) | 均题 Chat Token | TTFT P95 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **MemWeave v0.5.5（干净库增量 · Topic MemScenes）** | **90/100 (90.0%) ★** | 78/86 (90.7%) | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **72.2%** | **1,687.6** | **2.38 s ★** |
| **MemWeave v0.5.4（干净库在线）** | **90/100 (90.0%) ★** | **79/86 (91.9%) ★** | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **72.4%** | **1,669.9** | 2.84 s |
| **MemWeave v0.5.4（端到端从零重建）** | **88/100 (88.0%)** | 77/86 (89.5%) | 44/50 (88.0%) | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **73.1% ★** | **1,657.5 ★** | **2.74 s** |
| MemWeave 零重建（v0.5.3 守门） | 87/100 (87.0%) | 77/86 (89.5%) | 41/50 (82.0%) | 17/21 (81.0%) | **20/20 (100%)** | **21/21 (100%)** | 65.6% | 1,780.5 | 2.69 s |
| MemWeave 零重建（v0.5.2 管线） | 89/100 (89.0%) | **79/86 (91.9%) ★** | 43/50 (86.0%) | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | 65.6% | 1,778.2 | 1.93 s P50¹ |
| MemWeave 端到端从零复现（v0.4.9.1 基线） | 88/100 (88.0%) | 78/86 (90.7%) | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | 70.9% | 1,787.1 | 3.15 s |
| MemWeave 零重建基线（v0.4.9） | 89/100 (89.0%) | **79/86 (91.9%) ★** | 42/50 (84.0%) | 18/21 (85.7%) | 19/20 (95.0%) | **21/21 (100%)** | 65.6% | 1,765.0 | **2.45 s ★** |
| MemWeave Entity Dossiers（v0.4.7.3） | 87/100 (87.0%) | 77/86 (89.5%) | 41/50 (82.0%) | 17/21 (81.0%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,706.0 | 2.58 s |
| MemWeave MERGE 双轨（v0.4.6） | 83/100 (83.0%) | 74/86 (86.0%) | 39/50 (78.0%) | 14/21 (66.7%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,607.5 | 2.83 s |
| MemWeave 回指桥接（v0.4.5.1） | 82/100 (82.0%) | 74/86 (86.0%) | 41/50 (82.0%) | 13/21 (61.9%) | 19/20 (95.0%) | **21/21 (100%)** | 72.3% | 1,869.8 | 3.65 s |
| Full-Context（同模型全原文） | 81/100 (81.0%) | 72/86 (83.7%) | 37/50 (74.0%) | 15/21 (71.4%) | 18/20 (90.0%) | 20/21 (95.2%) | 98.7% | 3,347.9 | 10.73 s |
| Naive-RAG（纯向量 Top-K） | 70/100 (70.0%) | 64/86 (74.4%) | 33/50 (66.0%) | 5/21 (23.8%) | **20/20 (100%)** | 19/21 (90.5%) | 57.1% | 471.6 | 2.78 s |
| Recent-Truncate（滑窗截断） | 35/99 (35.4%) | 30/85 (35.3%) | 15/50 (30.0%) | 2/21 (9.5%) | 3/20 (15.0%) | 19/20 (95.0%) | 9.7% | 2,711.6 | 1.80 s |

> ¹ **`v0.5.4` 关键突破与 `Maj@3` 稳定性验证**：零重建老库（`v0.4.9`–`v0.5.3`）沿用 `v4.6` 历史库导致 7 条金标被旧 `inactive_superseded_guard` 误杀（注入卡在 `65.6%`）；`v0.5.4` 在干净权威库上结合**按题型条件触发的精简只读指令、单事件日期题高置信直答、问句锚点回复优先打包**，将全量推升至 **`90/100`**（`11/11` 门禁全过，失败题补跑冻结 Judge 3.2 `Maj@3` 保持 `90/100` 零抖动）、均题压降至 **`1,669.9 tok`**；全新从零重建则以 **`643,970` DeepSeek Token（较 `v0.4.9.1` 降 38%）**、本地装配 P95 **`734 ms`**、均题 **`1,657.5 tok`** 拿下 **`88/100`** 与全史最高 **`73.1%` 注入命中**（`Maj@3` 铁稳 `88/100`）。

### 二、`v0.5.5` LongMemEval-S 40 题分层对照（含 10 题全新未测留出盲测）与离线效率

> 详见 [`v0.5.5` 40 题增量报告（37/40 · 盲测 10/10）](eval/v0_5_5_longmemeval40_report.md) · [`v0.5.3` 40 题基线（35/40）](eval/v0_5_3_longmemeval40_report.md) · [`v0.5.4` 40 题在线守门（34/40）](eval/v0_5_4_longmemeval40_report.md) · [`v0.5.5` 30 题主测（27/30）](eval/v0_5_5_longmemeval30_report.md) · [`v0.5.5` 10 题盲测（10/10）](eval/v0_5_5_longmemeval_holdout10_report.md)。

| 评测项 | MemWeave v0.5.5 实测 | 对照基线 | 核心结论 |
| :--- | :---: | :---: | :--- |
| **LongMemEval-S 10 题全新留出纯盲测（0 重叠）** | **10/10（100.0%）· TTFT P95 2.78 s** | Naive-RAG `8/10 (80.0%)` · `v0.5.4` `9/10` | 覆盖 **7 个任务分层**，未观察到旧值泄漏 |
| **LongMemEval-S 30 题主测（Stage 1+2）** | **27/30（90.0%）· 配对 9–0** | Naive-RAG `18/30 (60.0%)` · `v0.5.3` `26/30` | 对 Naive-RAG 净胜 **`+30.0pp`（`p = 0.0039`）**，0 泄露 |
| **LongMemEval-S 合并全量 40 题（7 分层）** | **37/40（92.5%）· R@5 94.6%** | Naive-RAG `26/40 (65.0%)` · `v0.5.3` `35/40` | 净胜 **`+27.5pp`**（配对 **`11–0` 零负场，McNemar `p = 0.0010`**），注入命中 **`95.8%`**，**0 泄露** |
| ↳ `temporal` (8) / `multi-session` (8) / `knowledge-update` (8) / `preference` (3) | **8/8 (100%)** / **7/8 (88%)** / **7/8 (88%)** / **3/3 (100%)** | Naive-RAG `5/8` / `2/8` / `6/8` / `1/3` | 跨会话多跳 **`+62pp`** · 偏好 **`+67pp`** · 时态 **`+38pp`**；`assistant 5/5`、`abstention 3/3` 全满分 |
| **`conv-26` 从零离线巩固成本（419 轮）** | **122,089 Token（45 次 LLM）** | 优化前 `308,219 Token`（`158` 次 LLM） | 离线 Token **`-60.4%`**（`291.4 tok/轮`），调用 **`-71.5%`**，0 泄露 |

> **`v0.5.3` 两项零膨胀在线算法**：(1) **句首对齐查询居中 L3 原话裁剪**（取代头尾截断“挖中间”，中英文通用，+0 tok 消除长轮次中段事实被截断）；(2) **冲突最新日期决断规则**（~9 tok 约束冲突时间戳优先取最新日期）。经消融实证，全局打乱 L3 相关性顺序按时间重排会引入低相关旧噪声回归，故保留 Rerank 主次顺序。

### 三、`v0.6.0` 公开题集离线对照

使用已保存的真实回执，对原话核验修复前后的代码逐题重放同一批公开题。LongMemEval-S 40 题和 LoCoMo-100 合计 **140/140** 题的检索请求、候选及排序、注入证据和首轮完整模型请求一致。

| 回执覆盖 | 离线对照结果 |
| :--- | :--- |
| 14 题有完整模型与 Judge 回执（LongMemEval-S 9 题，LoCoMo-100 5 题） | 答案和判定一致 |
| 另有 6 题可重放首轮模型回复和工具调用 | 后续模型请求一致 |
| 其余 120 题 | 核对到首轮完整模型请求 |

此次离线对照新增 API 调用 **0 次**。答案准确率核对覆盖有完整 Judge 回执的 14 题。两组完整题单的准确率来自 `v0.5.5` 历史实测。

### 四、`v0.6.0` 中文长周期四维离线专项（L1 与 L1+L2 消融）

> 使用 `fake` 模式评测 18 个人工合成的校园办事与项目协作用例，窗口上限 `4,096 tok`，包含 20+ 轮干扰对话。[中文专项报告](eval/v0_6_0_jinshan_track1_report.md)

| 策略变体 | 总通过率 | 多轮指代 / 跨会话 | 条件变更同步 | L1 冲突 / 缺口追问 | L2 隐性语义冲突 | 负例误报 | 旧值泄漏 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Recent-Truncate`（滑动窗口基线） | **4/18 (22.2%)** | 0/5 | 3/5 | 0/5 | 0/2 | 0/1 | 0 |
| `MemWeave (L1 白盒常驻 · 零额外调用)` | **16/18 (88.9%)** | **5/5** | **5/5** | **5/5** | 0/2 | **0/1** | **0** |
| **`MemWeave (L1 + L2 级联)`** | **18/18 (100.0%) ★** | **5/5** | **5/5** | **5/5** | **2/2 ★** | **0/1** | **0** |

### 五、多套件专项验收汇总

| 评测套件 | MemWeave 实测 | 关键对照基线 | 核心亮点 |
| :--- | :---: | :---: | :--- |
| **自研真机（跨领域 12 + 旅行 12）** | **24 / 24（100%）** | 前台 Chat Token 降 **53.8%–61.3%** | A2/C2/S2 前台承诺与版本链全通过，首轮装配 **21.16 ms** |
| **56 轮四基线合成长对话（Phase 3）** | **100% 准确 · 0% 污染** | Naive-RAG 60% 准确 / **50% 污染** | 前台省 **81.1%**，计入后台折算总成本净省 **41.1%** |
| **合成双时态区间集（中英 12 题）** | **12 / 12（双后端）** | Base (Arm 1+2) 0 / 12 | SQLite & PG16 逐题端点/顺序一致，时间穿越 **0** |
| **PG16 + `pgvector` 辅助检索冷启动** | **P95 15.05 ms** | PG 16.16 + `pgvector` 0.8.7 | Arm 4 **8.04 ms** · Arm 3 **13.15 ms** · 双后端契约全绿 |

---

## 快速启动

需要 **Python 3.11+**。在项目根目录打开一个专用终端，启动 Studio 的离线演示。**一键场景演示要求 `MEMWEAVE_MODE=fake`**。下面的环境变量覆盖 `.env` 中的同名设置，无需创建或修改 `.env`。

Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:MEMWEAVE_MODE = 'fake'
.\.venv\Scripts\python.exe -m memweave --port 8000
```

Linux / macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
MEMWEAVE_MODE=fake .venv/bin/python -m memweave --port 8000
```

打开 `http://127.0.0.1:8000/`，选择 **校园办事咨询** 或 **校园项目协作**，点击 **一键场景演示**，再发送预填问题。右侧可查看预算版本、冲突和原话，也可打开 **现场对比**。切换 Profile 后按同样步骤运行另一套演示。

- **OpenAPI 交互文档**：`http://127.0.0.1:8000/docs`
- **Streamable HTTP MCP 端点**：`POST http://127.0.0.1:8000/mcp`

离线模型无需外部 API 密钥。默认使用 `data/` 下的 SQLite 和嵌入式 Qdrant。已有记忆库时，可在演示终端通过 `MEMWEAVE_SQLITE_PATH` 和 `MEMWEAVE_QDRANT_PATH` 指向单独的演示数据路径。

---

## Python Client SDK（零新增依赖）

内置同步 `MemWeaveClient` 与异步 `AsyncMemWeaveClient`（仅复用 `httpx`），支持 SSE 聊天聚合、一站式 `recall_context`、实体档案/情景查询、乐观锁状态更新（`409` 完整冲突审计）、原话溯源与 `/mcp` 透传：

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "去成都预算 5000，偏好简洁回答。")
    print(reply.text)
    client.consolidate()

    # 一站式 L0–L3 受控预算记忆包（零淘汰值污染 + turn_id 溯源）
    packet = client.recall_context(scope, "当前预算和回答风格偏好是什么？", token_budget=1600)
    print(packet["formatted_context"])
```

---

## MCP v2 与 Agent 生态接入

MemWeave 同时提供 **Streamable HTTP（`POST /mcp`）** 与 **stdio（`memweave-mcp`）** 两种接入方式，共享同一套 **11 个 MCP 工具**；支持可选环境变量默认 Scope（`MEMWEAVE_DEFAULT_TENANT_ID` / `USER_ID` / `PROJECT_ID` / `TASK_ID` / `SESSION_ID`），显式入参优先覆盖且始终执行 `MEMWEAVE_ALLOWED_TENANTS` 白名单校验。

| MCP 工具 | 说明 |
| :--- | :--- |
| `memweave_recall_context` | **一站式 L0–L3 上下文包**：按 `token_budget` 装配任务状态、活跃记忆、实体档案、互补 MemScene 与逐字 `turn_id` 引用（0% 淘汰值泄露） |
| `memweave_analyze_context_relations` | **上下文关联与双层冲突审计（`v0.6.0`）**：返回生效状态、版本演化链（`version_chains`）、实体档案/跨会话主题及 L1+L2 冲突与缺失前置条件澄清建议 |
| `memweave_get_entity_dossiers` | 读取活跃校验通过的实体站立档案（自动净化并标脏含失效原话的过期档案） |
| `memweave_search_scenes` | 跨会话检索带 `source_turn_ids` 溯源的语义情景胶囊（MemScenes） |
| `memweave_search_memory` | 检索可见记忆（支持 `current`/`as_of`/`history`；设 `joint=True` 启用完整四路并行检索） |
| `memweave_search_turns` | 在任务作用域内检索原话（`current` 模式自动启用淘汰值守卫与跨任务隔离） |
| `memweave_get_task_state` | 读取当前任务状态与乐观锁版本号 |
| `memweave_update_task_state` | 按 `expected_version` 与原话依据更新任务槽位（支持透传 `profile_id`） |
| `memweave_get_task_history` | 读取任务完整版本演进审计链 |
| `memweave_get_source_turn` | 按 `turn_id` 读取本任务可见的逐字原话（支持跨会话，拦截跨任务越权） |
| `memweave_ingest_agent_event` | 供外部协作 Agent 写入带原话溯源的事实、决策或状态事件（支持 `profile_id`） |

> **推荐部署形态（零锁冲突）**：先运行一条 `memweave --port 8000` 启动本地常驻服务，再将各 IDE 插件接入 `http://127.0.0.1:8000/mcp`——多窗口 IDE、生命周期 Hooks 与 Studio 控制台无锁共享同一记忆库，且后台巩固 Worker 自动刷新 Entity Dossiers 与 MemScenes。对于仅支持 `stdio` 的旧客户端，运行 `memweave-mcp` 并设置 `MEMWEAVE_SERVER_URL=http://127.0.0.1:8000` 即可走无锁 HTTP 转发桥。

### 即插即用插件与框架适配器

| 生态目标 | 接入资产 | 核心能力 |
| :--- | :--- | :--- |
| **WPS Comate** | [`integrations/wps-comate/`](integrations/wps-comate/README.md) | 赛题 2 专属 `SKILL.md` + HTTP / 本地 `stdio` 双模式 MCP 配置 + 全脱敏校园测试集 + 评委 3 分钟复现手册 |
| **Claude Code** | [`integrations/claude-code/`](integrations/claude-code/README.md) | `.mcp.json`（HTTP 默认）+ `mcp.stdio-proxy.json` + 失败静默降级（fail-open）的 `SessionStart`/`Stop` Hooks + `SKILL.md` |
| **Cursor** | [`integrations/cursor/`](integrations/cursor/README.md) | `.cursor/mcp.json` + `.cursor/rules/memweave.mdc` 记忆协作规则 |
| **Antigravity** | [`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md) | `plugin.json`（`v0.6.0`）+ `mcp.json` + `skills/memweave-memory/SKILL.md` |
| **LangGraph** | `memweave.integrations.MemWeaveLangGraphMemory` | 零重依赖适配器，提供 `before_model` 召回与 `after_model` 写入节点封装 |
| **OpenAI Agents SDK** | `memweave.integrations.MemWeaveOpenAIAgentsToolkit` | 零重依赖适配器，提供工具定义与统一派发，复用 `MemWeaveClient` / `AsyncMemWeaveClient` |

---

## 生产配置：真实模型、双后端与安全隔离

### 1. 接入真实模型（DeepSeek / OpenAI 兼容网关 + 阿里百炼）

复制 `.env.example` 为 `.env`，设置 `MEMWEAVE_MODE=openai`（**切勿提交 `.env`**）：

```dotenv
MEMWEAVE_MODE=openai
# 默认全开的核心记忆与检索特性（可按需单项关闭）
MEMWEAVE_ENABLE_ENTITY_GRAPH=true
MEMWEAVE_ENABLE_TEMPORAL_INDEX=true
MEMWEAVE_ENABLE_ENTITY_DOSSIERS=true
MEMWEAVE_ENABLE_SESSION_SCENES=true

# 可选高阶在线扩展（默认关闭以保持低延迟与 <=1,800 Token 预算）
MEMWEAVE_ENABLE_SUFFICIENCY_VERIFIER=false
MEMWEAVE_ENABLE_WEAK_RERANK_QE=false
MEMWEAVE_ENABLE_SEMANTIC_CONFLICT_CHECK=false

CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-deepseek-key>
CHAT_MODEL=deepseek-flash
# DeepSeek 设为 disabled；接入第三方标准 OpenAI 兼容中转（如 OpenRouter/AgentRouter）请留空以避免非标字段 400
CHAT_THINKING=disabled

CONSOLIDATION_BASE_URL=https://api.deepseek.com
CONSOLIDATION_API_KEY=<your-deepseek-key>
CONSOLIDATION_MODEL=deepseek-flash
CONSOLIDATION_THINKING=disabled

EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_API_KEY=<your-bailian-key>
EMBEDDING_MODEL=text-embedding-v4

# 可选精排（全部留空即可关闭）
RERANK_BASE_URL=https://dashscope.aliyuncs.com/compatible-api/v1/reranks
RERANK_API_KEY=<your-bailian-key>
RERANK_MODEL=qwen3-rerank
```

### 2. 切换 PostgreSQL 16 + `pgvector` 生产后端

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

在 `.env` 中启用 PostgreSQL 后端：

```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
```

### 3. Bearer 鉴权、租户白名单与场景 Profile

```dotenv
# 非空时，/api/v1/* 与 /mcp 强制恒定时间 Bearer 校验（/healthz 始终免鉴权）
MEMWEAVE_API_KEY=your-secret-token
# 非空时拒绝名单外 tenant_id（REST/HTTP MCP 返回 403，stdio 返回工具错误）
MEMWEAVE_ALLOWED_TENANTS=default,team-a
```

内置 **`general`、`academic`、`coding`、`campus_service`（校园办事咨询）、`project_collab`（校园项目协作）** 五套场景 Profile，并支持通过 `MEMWEAVE_PROFILE_PATH` 加载自定义 JSON Profile。

---

## 测试与评测复现

```powershell
# 全量单测（配置 MEMWEAVE_TEST_PG_DSN 后同时覆盖 SQLite 与 PG16 + pgvector）
.\.venv\Scripts\python.exe -m pytest -q

# 离线基准与夹具复测（零外部 API 费用）
.\.venv\Scripts\python.exe -m eval.v0_6_0_jinshan_track1_eval --report eval/v0_6_0_jinshan_track1_report.md
.\.venv\Scripts\python.exe -m eval.phase3 --foreground-weight 1.0 --background-weight 0.1
.\.venv\Scripts\python.exe -m eval.phase4 --fixture
.\.venv\Scripts\python.exe -m eval.qa_cross_domain --fake
.\.venv\Scripts\python.exe -m eval.qa_live --fake

# 重绘 README 架构图与基准实测图
.\.venv\Scripts\python.exe scripts/render_readme_charts.py
```

公开长对话基准数据来源：
- [LoCoMo 官方仓库](https://github.com/snap-research/locomo)
- [LongMemEval 官方仓库](https://github.com/xiaowu0162/LongMemEval)

---

## 版本说明与仓库目录导航

> MemWeave 采用 `0.x` 语义化版本号。`0.5.x` 聚焦检索算法和公开基准实测，`0.6.x` 聚焦长周期冲突澄清、原话核验、场景 Profile 和多平台接入。`eval/` 保留冻结评测的历史报告与结果。

```text
MemWeave/
├── src/memweave/
│   ├── agent/        # ChatAgent 只读补查循环、Prefix Cache、互补式档案/场景与澄清注入
│   ├── api/          # FastAPI REST/SSE、双策略现场对比、Bearer 鉴权、Streamable HTTP & stdio MCP v2
│   ├── core/         # L0-L3 弹性预算、四路并行检索、双实体 PPR、双时态、实体档案、主题情景与双层冲突澄清
│   ├── profiles/     # 5 套内置场景 Profile（general / academic / coding / campus_service / project_collab）
│   ├── storage/      # SQLite & PostgreSQL 16 + pgvector / Qdrant 双后端对等适配器与 Schema
│   ├── worker/       # Sleep-Time Outbox 确定性批整理、跨短会话批合并、自动二分容错与标脏刷新
│   ├── integrations/ # 零重依赖 LangGraph & OpenAI Agents SDK 框架适配器
│   ├── web/          # MemWeave Studio 白盒前端控制台（冲突澄清、版本演化链、现场双策略对比、实测仪表盘）
│   └── client.py     # 轻量同步 / 异步 Python Client SDK（含 MCP v2 便捷方法）
├── integrations/     # WPS Comate / Claude Code / Cursor / Antigravity 即插即用技能包、插件与 fail-open Hooks
├── tests/            # 700+ 项双后端自动化测试（存储契约、双时态、图谱、档案、情景、双层冲突澄清、MCP v2、SDK、适配器）
├── eval/             # Phase 1–4、冻结公开双基准与中文四维专项评测脚本及可审计报告（SHA-256 校验）
├── scripts/          # README 架构图与实测图重绘脚本
└── docs/assets/      # 架构图与公开基准可视化图表
```
