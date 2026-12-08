# MemWeave Roadmap & Next-Milestone Technical Gaps

> **Baseline**: `v0.5.5` (2026-12-08) — **LongMemEval-S 40-Q `37/40 (92.5%)`** (`30-Q: 27/30 = 90.0%`, **10-Q unseen blind holdout `10/10 = 100.0%`**, `+27.5pp` vs Naive-RAG `11–0`, McNemar `p = 0.0010`); **LoCoMo-100 `90/100 (90.0%)`** (clean-DB incremental, `1,687.6 tok`, `11/11` gates PASS, `Maj@3 = 90/100`) & **`88/100 (88.0%)`** (`v0.5.4` end-to-end rebuild, `73.1%` injection hit, `1,657.5 tok`, `644k` bill `-38%`); **0% obsolete leaks**; **693+ SQLite / 743+ dual-backend tests** & **5/5 CI** green across SQLite and PostgreSQL 16 (`pgvector`).

---

## 一、横向对标 GitHub SOTA 项目拆出的 3 个核心算法差距

横向对照 **Hindsight** (`vectorize-io/hindsight`, LongMemEval `91.4%` / LoCoMo `89.6%` @ `4,096 tok` + `reflect()`), **EverMemOS** (`EverMind-AI/EverMemOS`, LoCoMo `~93%` / LongMemEval `~83%`), **SimpleMem** (`aiming-lab/SimpleMem`, `531 tok` 窗口共指压缩), 与 **MemPalace** (`palace-rs` / `MemPalace`, exchange-pair 切分 + 本地零 API 体验)，在**严守 MemWeave 五大护城河**（零 Neo4j、SQLite/PG16 双后端对等、0% 淘汰值污染、逐字 `turn_id` 审计、低预算高性价比）的前提下，确认以下 3 个待攻克的架构级差距：

### Gap 1：上下文感知抽取与跨轮问答连续性（Contextualized Extraction & Exchange-Pair Continuity）
- **当前代码瓶颈**：
  - `src/memweave/core/extractor.py`（`BATCH_PROMPT`）要求“逐轮独立判断”，且 `turns` 向量索引按单轮孤立建索引。
  - 当上轮提问（如 `D2:7`: *"Any fun plans for the summer?"*）、下轮回复（`D2:8`: *"Researching adoption agencies"*，不含 `"summer plans"` 字样），或同会话隔 2 轮存在图注关联（`D17:19` `"Trans Lives Matter"` 与 `D17:21` `"posters were amazing"`）时，回复轮在单轮 FTS/向量检索中易跌至 #50–#95。
  - `src/memweave/core/memory.py` 中 `_diversify_sessions`（`SESSION_FIRST_PASS_LIMIT = 2`）会在同会话已有 2 条高分记忆时把第 3 条高分问句锚点（如 `D2:7`, `rerank=0.663`, `temporal_rank=1`）延后至 Rank 35，导致问句锚点回复优先机制未触发。
- **借鉴方向**：
  - **SimpleMem** 窗口共指消解（$\Phi_{\text{coref}}$）+ **EverMemOS / MemPalace** Exchange-Pair：离线 `extract_batch` 在严格保留单轮 `source_turn_id` 与原话 `source_quote` 审计的前提下，允许参考前 1–2 轮问句上下文补全隐含主题与指代（例如将 `D2:8` 抽成 *"Caroline's summer plans include researching adoption agencies..."*）。
  - 在 `_diversify_sessions` 中对强匹配问句锚点（`endswith("?")`、`rerank >= 0.60`、`fts_rank <= 2`、`dense_rank <= 2`）豁免降权。
  - 评估在可控成本下开启轻量 Exchange-Pair / Episode 辅助索引（复用 `src/memweave/core/episodes.py` 基础）。
- **目标命中错题**：LoCoMo `conv-26:85`、`conv-26:88`、`conv-26:142`、`conv-26:140`、`conv-26:66`（占 LoCoMo 剩余错题近一半）。
- **验收指标**：LoCoMo-100 端到端从零重建突破 **`>= 91/100`**、注入命中 **`>= 75%`**，均题 Chat Token 仍稳守 **`<= 1,750`**，0 淘汰值泄露。

---

### Gap 2：跨会话主题聚类 MemScenes 与意图自适应检索深度（✅ 已于 `v0.5.5` 完成交付）
- **已落地机制**：
  - **Stage 2A（意图自适应检索深度）**：仅对 `needs_multi_session_aggregation` 跨会话计数/对比/时间窗枚举查询动态提升 `retrieval_limit`（`8 → 14`）、`L3_MULTI_SESSION_COMPACT_CAP = 1450`、`L3_MULTI_SCENE_CAP = 480` 与 `MULTI_SESSION_MAX_SCENES = 5`，普通查询零开销。
  - **Stage 2B（跨会话主题聚类 `topic:<slug>` MemScenes）**：零表结构迁移复用 SQLite + PG16 `session_scenes`（自动继承记忆变更标脏与 `inactive_superseded_guard` 0% 淘汰值保护），单次离线综合跨 `>=2` 会话的主题卡片（`MAX_TOPIC_SCENE_TOKENS = 195`），在线仅对计数/枚举与跨会话人物画像问题按需门控注入。
  - **Gap 1 精准正向收益保留**：`_diversify_sessions` 强问句锚点豁免降权 + 精准单句 `answering_question` 语境抽取 + 高精度 Episode 调优（opt-in）。
- **已验收成绩**：LongMemEval-S 40-Q 突破 **`37/40 (92.5%)`**（`multi-session 7/8`，10 题盲测 **`10/10 = 100.0%`**，超越 Hindsight 公开 `91.4%`），LoCoMo-100 稳守 **`90/100 @ 1,687.6 tok`**（`11/11` 门禁全过，`Maj@3 = 90/100`），**0 淘汰值泄露**。

---

### Gap 3：高复杂度题自适应轻量反思与时间线算术核验（Adaptive Reflect & Sufficiency Loop）
- **当前代码瓶颈**：
  - `src/memweave/core/sufficiency.py` 与 `src/memweave/core/query_expansion.py` 已有完整实现，但为保障低延迟和零在线 LLM 成本默认关闭。
  - 在「时间差算术计算」（如 `6e984301`：`2023/02/11` 开课到 `2023/03/04` 买工具是 3 周，却被 `2023/04/01` 提问日干扰答成 7 周）和「同类实体跨日期更新」（`852ce960`、`conv-41:148`）上，单轮直出缺乏二次核对与显式算术分解。
- **借鉴方向**：
  - **Hindsight `reflect()`** + **EverMemOS 充分性补查**：提供 `MEMWEAVE_ADAPTIVE_REFLECT=true` 模式，仅在路由识别到「时间间隔算术 / 多会话计数 / 低置信召回」时触发最多 1 轮轻量补查或显式时间线核对，普通查询保持零额外 LLM 延迟。
- **目标命中错题**：LongMemEval-S `6e984301`、`852ce960` + LoCoMo `conv-41:148`。
- **验收指标**：LongMemEval-S `temporal-reasoning` 与 `knowledge-update` 保持/冲刺 **`100%`**，普通题 TTFT P95 无劣化。

---

## 二、工程体验与生态破圈里程碑（`v0.6.x` DX Track）

对标 MemPalace 等零门槛本地记忆工具，在不牺牲 MemWeave 生产级双后端与溯源安全的前提下补齐 3 项开箱体验：

1. **内置零 API 本地 ONNX Embedding Provider**：新增可选依赖 `pip install memweave[local-embed]`（基于 `fastembed` / ONNX Runtime），实现无外部 Embedding API Key 即可本地纯离线启动。
2. **一等公民零巩固极速模式（`raw-only` / `MEMWEAVE_DISABLE_CONSOLIDATION=true`）**：无需后台 LLM 即可做本地逐字 `turn_id` 检索、BM25 + 稠密混合召回与原话审计，后续可随时开启 Sleep-Time 巩固无缝升级。
3. **`memweave import` 历史对话导入 CLI**：支持一键导入 Claude Code / ChatGPT / Cursor / Markdown / Slack 导出记录，按会话与 Exchange-Pair 自动切分写入权威库。

---

## 三、已证伪路径备忘（Do Not Repeat）

以下方案已在受控消融实验中被数据证伪，后续开发请勿重复踩坑：

1. **全局按时间重排 L3 归档证据（`sort_archival_chronologically`）**：打乱 Rerank 相关性锚点，把低相关旧噪声推至前排，导致 LongMemEval-S 出现 3 题回归。
2. **盲目拉宽 `CHANNEL_LIMIT` / `RERANK_LIMIT`（如 `28→42 / 36→44`）**：未能将 rank 50+ 证据送进前排，反而引入噪声并诱发 `conv-26:35` 多调用一次冗余工具（`+2,512 tok`）。
3. **放宽 `DIRECT_INSTRUCTIONS` 中的未记录拒答保护**：虽可多过个别 Cat 3 推断题，但立刻击穿 Cat 5 拒答红线（`21/21 → 20/21`，`conv-41:154` 产生幻觉）。
4. **向紧凑 L3（`900 tok` 上限）中每条归档记忆追加额外元数据字段（如每条 `+4 tok` `turn_seq`）**：累计占用 `25–30 tok` 会将紧凑预算边缘的实体档案或相邻证据挤出（直接导致 `conv-41:35` 丢失 Oregon、`conv-41:47` 丢失 dossier 运动项）。
5. **从 `DIRECT_INSTRUCTIONS["en"]` 删除 `"for straightforward inferences. Give a consistent conclusion."`**：直接导致 LoCoMo Cat 3 推理题回归（`89 → 86`）。
6. **无条件前置会话多样性截断（`_head_with_session_diversity(max_per_session=3)`）或后置 `strict_round_robin`**：在单会话多证据题上造成明显召回下滑。
7. **全量无差别 `window=2 prev_context` 塞入 `extract_batch`（将前 2 轮完整陈述附加到每条轮次）**：离线巩固成本暴涨 `+72%`（`conv-26` `122k → 210k`）、活跃记忆过度膨胀（`205 → 236`），并诱发跨说话人实体串味（`conv-26:30` 把 Caroline 的 Pride/LGBTQ 活动混入 Melanie 档案，`conv-26` 跌至 `42/50`）；仅应使用剥离陈述与时间头的精准 `answering_question`（单句问句）。
8. **在多会话聚合题中将 `_diversify_sessions` 收紧为 `MULTI_SESSION_FIRST_PASS_LIMIT = 1` + `cutoff = 0.20`**：强行单会话限 1 轮会打散同会话内相互支撑的 2 轮证据，导致 LongMemEval-S 30 题从 `25/30` 骤降至 `21/30`；应保留默认 `SESSION_FIRST_PASS_LIMIT = 2, SESSION_RERANK_KEEP = 4` 并通过 `retrieval_limit=14` + `topic:*` 主题卡自然扩展覆盖面。
