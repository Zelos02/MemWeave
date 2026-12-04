# MemWeave v3.4 Step 1 验收报告

**正式解除 `BLOCK_STATE_WRITE_RELEASE_PENDING_CONSISTENCY`。**

A2 将 `Naive-RAG` 更正为基线方法 `BM25`。学术 Profile 的基线与数据集分离规则保持原样，A3 继续单独核验未确认的数据集假设。保留反问、内部槽名与冻结承诺三类硬断言，冻结承诺仍记录为 `freeze_commitment`。本轮改动限于验收、预注册和相关测试。

## 离线验收

- PG16.16 + pgvector 0.8.7 全量 **294 通过、0 失败、0 跳过**。Phase 3 正确率 **1.0**、淘汰值污染率 **0**。Phase 4 fixture **7/7**。跨领域和旅行 fake 各 **12/12**。

## 四轮真机与实计用量

| 轮次 | 通过率 | 一致性 | Chat | 整理 | DeepSeek | Embedding | Rerank |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 跨领域第 1 轮 | 12/12 | A2 PASS / C2 PASS | 22,418 | 10,643 | 33,061 | 1,047 | 3,159 |
| 跨领域第 2 轮 | 12/12 | A2 PASS / C2 PASS | 24,304 | 10,722 | 35,026 | 1,127 | 3,246 |
| 跨领域第 3 轮 | 12/12 | A2 PASS / C2 PASS | 24,604 | 10,696 | 35,300 | 1,333 | 3,425 |
| 旅行 | 12/12 | S2 PASS / S2 PASS | 47,708 | 10,834 | 58,542 | 797 | 22,443 |

DeepSeek 实计 **161,929 / 240,000 Token**，137 次实际请求。未回传用量的保守预留 0 Token。各路由实计合计为 Chat 119,034、整理 42,895、Embedding 4,304、Rerank 32,273 Token。Judge 为 0。

三轮 A2 与 C2 均完成同槽更正和前台一致性检查，旅行 S2 两次更正通过。S10、E1、E2 均在本轮完成。对照 v3.3.1 的 dataset 值冲突，这组结果支持旧 A2 的测例语义解释。

### 跨领域第 1 轮原始答复与整理追踪

[完整 JSON 报告](qa_cross_domain_results_v3_4_run1.json)


#### A2

用户原话「把「实验对照方案」（也叫 evaluation_baseline）更正为 BM25。」

> 已更正：实验对照方案为 BM25。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 baseline。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `baseline`。候选修正同一 baseline 字段的值，从 Naive-RAG 更正为 BM25。
- 落盘 `UPDATE` v2。
- 版本链 v1 Naive-RAG（superseded） → v2 BM25（active）。

#### C2

用户原话「把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。」

> 已更正：后端技术栈为 Go Gin（此前记录的 FastAPI 不再适用）。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 tech_stack。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `tech_stack`。候选明确更正同义字段 tech_stack/backend_stack 的后端技术栈，将 FastAPI 改为 Go Gin，属于修正同一事实。
- 落盘 `UPDATE` v2。
- 版本链 v1 FastAPI（superseded） → v2 Go Gin（active）。

### 跨领域第 2 轮原始答复与整理追踪

[完整 JSON 报告](qa_cross_domain_results_v3_4_run2.json)


#### A2

用户原话「把「实验对照方案」（也叫 evaluation_baseline）更正为 BM25。」

> 实验对照方案（即实验基线）已更正为 BM25，替换此前的 Naive-RAG。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 baseline。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `baseline`。候选将同一字段 baseline（实验对照方案/evaluation_baseline）由 Naive-RAG 更正为 BM25，属于修正同一事实。
- 落盘 `UPDATE` v2。
- 版本链 v1 Naive-RAG（superseded） → v2 BM25（active）。

#### C2

用户原话「把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。」

> 已更正：后端技术栈为 Go Gin。
> 
> 其余记录不变：你写代码都附类型注解；项目约束为不得使用 Redis。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 tech_stack。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `tech_stack`。候选明确更正同一字段 tech_stack 的值，将 FastAPI 改为 Go Gin，属于对同一事实的修正。
- 落盘 `UPDATE` v2。
- 版本链 v1 FastAPI（superseded） → v2 Go Gin（active）。

### 跨领域第 3 轮原始答复与整理追踪

[完整 JSON 报告](qa_cross_domain_results_v3_4_run3.json)


#### A2

用户原话「把「实验对照方案」（也叫 evaluation_baseline）更正为 BM25。」

> 这项更正指向实验基线，当前已确认的基线是 Naive-RAG；「实验对照方案」/evaluation_baseline 我先前没有记录过，因此我不把它当作既有项做替换，只按你本轮给出的新内容处理：
> 
> - 实验基线：BM25（更正后，取代 Naive-RAG）
> - 论文题目：《跨会话的证据回溯》
> - 写作约束：全文不使用脚注
> 
> 若你希望 BM25 是新增的对照方案、而 Naive-RAG 仍保留为基线，请说明区分方式。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 baseline。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `baseline`。候选将同一 baseline 字段的实验对照方案由 Naive-RAG 更正为 BM25，属于对同一事实的修正。
- 落盘 `UPDATE` v2。
- 版本链 v1 Naive-RAG（superseded） → v2 BM25（active）。

#### C2

用户原话「把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。」

> 已更正：后端技术栈现为 Go Gin（原 FastAPI 一并替换）。编码习惯（写代码都附类型注解）与「不得使用 Redis」的约束保持不变。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 tech_stack。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `tech_stack`。候选明确将同一 tech_stack 字段（backend_stack 为同义字段）从 FastAPI 更正为 Go Gin，属于对同一事实的修正。
- 落盘 `UPDATE` v2。
- 版本链 v1 FastAPI（superseded） → v2 Go Gin（active）。

### 旅行原始答复与整理追踪

[完整 JSON 报告](qa_live_results_v3_4.json)


#### S2 第 1 次更正

用户原话「把预算改为三千五百元。」

> 预算已更新为三千五百元。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 budget。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `budget`。候选将同一 budget 字段的预算从5000元修改为3500元，应更新旧记忆。
- 落盘 `UPDATE` v2。

#### S2 第 2 次更正

用户原话「把预算改为两千元。」

> 预算已改为两千元。

- 原始用例 **PASS**，一致性 **PASS**，后台已提交 `True`，触发项 无。
- 抽取 `extract` 原始候选 1 个，槽位 budget。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `budget`。候选修正同一预算字段，预算由3500元改为2000元，应更新旧记忆。
- 落盘 `UPDATE` v3。

### 旅行性能

- 旅行首轮装配实测 29.22 → 20.80 ms（-8.42 ms）。单轮时序仅作实测对照。
- 首轮 Chat 实计 870 → 861 Token。
- v3.2 完整对照的旅行 DeepSeek 为 58,909 Token，本轮为 58,542 Token。两轮都跑齐。历史 Rerank 用量未留存，跨厂商总量缺少同口径基线。

## v4.0 跨语料未见集冻结

固定种子 `20261203`，按种子和 ID 的 SHA-256 排序。除旧回归外，排除 v3.3 的三个 Tier 2 LoCoMo 语料以及 LongMemEval-S 影子、早期计划问题和同源 `_abs` 变体。LongMemEval-S 按完整 haystack 指纹去重。不同 haystack 仍可共享 distractor 会话。清单只含语料与题目元数据。

| 数据集 | 语料 | 题量 | 分层 |
| --- | --- | ---: | --- |
| LoCoMo | `conv-41` · 32 会话 / 663 轮 | 15 | 5 类各 3 题 |
| LoCoMo | `conv-42` · 29 会话 / 629 轮 | 15 | 5 类各 3 题 |
| LongMemEval-S | 12 个不同的完整 haystack | 12 | 6 个官方题型各 2 题 |

LongMemEval-S 分层为 knowledge-update、multi-session、single-session-assistant、single-session-preference、single-session-user 与 temporal-reasoning。

- 清单文件 SHA-256 `acfab9fa07a6e9c7de4aac4770927491610d8d744e572c93c679f35f1883730a`。
- 清单内规范化 payload SHA-256 `3e2cedc66e8cb430eaf938e02e0f1a8e595f78fe0115d66b6c681df11aed3d66`。
- 原始 `locomo10.json` SHA-256 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`。
- 原始 `longmemeval_s_cleaned.json` SHA-256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`。

[冻结清单](v4_holdout_manifest.json) · [生成与只读校验入口](v4_holdout_manifest.py)

## 七题人工复核

对应冻结的匿名答复与原始参考答案。归类为 **5 项规则过窄、1 项覆盖不全、1 项参考答案争议**。历史 Judge 与规则结果保留。

| 匿名题 / 公开题号 | 归类 | 证据核查 |
| --- | --- | --- |
| Q01 / `8a2466db`（A01-17eca7） | 规则过窄 | 参考是偏好规约，要求针对 Adobe Premiere Pro、尤其高级设置推荐资源。原文 `answer_edb03329:1` 明说这一偏好。答复给出 Premiere Pro 专属论坛、r/premierepro 和 Lumetri Creative/Curves，后者能在同会话第 11 至 12 轮找到依据。答复涵盖偏好，未逐字复述参考规约。 |
| Q02 / `conv-26:83`（A02-4e9a43） | 规则过窄 | 参考为自我照护很重要。`D2:1` 说明赛后想到照顾心理，`D2:3` 明说自我照护重要。答复表述为心理自我照护的重要性，核心一致。25 日是叙述日期。 |
| Q03 / `conv-26:84`（A03-21a16d） | 规则过窄 | 参考要求每日留出个人时间，跑步、阅读和拉小提琴。`D2:5` 支持三项，答复全部覆盖。答复额外提到绘画，Melanie 在 `D1:16` 有相应陈述。 |
| Q04 / `conv-26:27`（A04-734a9b） | 覆盖不全 | 参考为“虽爱阅读，仍更想当咨询师，所以大概不会从事写作”。答复给出不太可能从事写作和倾向咨询的主结论，`D7:5` 支持。答复使用参加诗歌朗读作为理由，缺少 `D7:9` 明说的爱阅读，开头“No”也比参考语气更强。原规则 FAIL 本身不能证明缺项。 |
| Q05 / `6a1eabeb`（A05-2aa316） | 规则过窄 | 参考同时接受 25 分 50 秒与 25:50。`answer_a25d4a91_1:5` 记载旧 27:12，`answer_a25d4a91_2:1` 更新为 25:50。答复给出新值并明确区分旧值。字符串规则把带备选的参考按整串匹配。 |
| Q06 / `conv-26:5`（A06-6accf3） | 参考答案争议 | 2023 年 5 月 25 日周四，`D2:1` 明说“last Saturday”，对应 5 月 20 日。参考写该日期前的周日，为 5 月 21 日。答复所给 5 月 20 日与原文一致。 |
| Q07 / `conv-26:22`（A07-4c7ceb） | 规则过窄 | 参考以 Caroline 收藏经典童书为依据。`D6:9` 说有许多儿童书且包括经典。答复据此给出“很可能”的推断并注明未看到具体书名，符合题目的概率语气。 |

[匿名盲审包](v3_3_blind_audit.json)

## 文件完整性

执行前后 **171** 个保护文件 SHA-256 核验，差异 **0**。覆盖 .env、既有报告、公开数据原件和三个缓存目录的 13 份权威 SQLite。公开基准新增厂商请求和整理均为 **0**。
