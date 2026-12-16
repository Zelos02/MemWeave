# MemWeave v4.3 四路联合转正验收

**65 题联合真机全部完成，转正裁决为 NO_GO。** G3、G4、G5 未达标，`MEMWEAVE_ENABLE_ENTITY_GRAPH` 与 `MEMWEAVE_ENABLE_TEMPORAL_INDEX` 的默认值均为 `false`。

L3 检索前五个席位可用真实剩余空间放宽到 55%，第六位起沿用 45%。单轮只执行一次 `search_turns`，多步请求保留同一套工具定义。

## Stage 1 离线复核

| 闸门 | 结果 |
| --- | --- |
| PG16 双后端回归 | PASS |
| 四态离线夹具 | PASS |
| 68 题召回、安全、预算和延迟 | PASS |
| 保护资产与零外部请求 | PASS |

`pytest` 457 通过、0 失败、0 跳过。 PostgreSQL / pgvector `PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) / pgvector 0.8.7`。 Stage 1 厂商请求 0。

| 开关（图谱 / 时间） | Phase 3 正确率 / 污染率 | Phase 4 fixture | 跨领域 fake | 旅行 fake |
| --- | ---: | ---: | ---: | ---: |
| OFF / OFF | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| ON / OFF | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| OFF / ON | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| ON / ON | 1.0 / 0 | 7/7 | 12/12 | 12/12 |

68 题中完成 68 题，检索与顺序一致 272/272 臂，预算检查 272/272 臂，最终注入逐题无退化 PASS。 非时间题读取 0，跨域或可见性违规 0，淘汰值污染 0，RRF 偏差 0，Top-20 前缀违规 0。 双后端合成双时态与冻结版一致 PASS。

| 冷启动 P95 · ms | v4.1b | v4.3 | 门槛 |
| --- | ---: | ---: | ---: |
| Arm 4 触发题 | 9.46 | 9.29 | 10 |
| Arm 3 单路 | 13.39 | 10.28 | 15 |
| 两路组合 | 16.43 | 11.29 | 18 |

装配与输出预留合计峰值 2,934 Token，最少剩余 1,162 Token。

首轮全量计时的 Arm 4、Arm 3、组合臂 P95 为 5.65 / 33.26 / 9.35 ms，Arm 3 超限。四个长尾样本分布在 SQL、构造与 PPR，原始结果已保留。复测沿用相同代码、68 题范围和计时口径。

## Stage 2 真机对照

全矩阵完成 65/65。公开基准新增整理请求 0。
Judge 使用 `deepseek-flash`，规则版本 `3.2`，temperature=0。

| 套件 | 完成 | v4.3 Judge 或自研通过 | 冻结对照 | 前台 Token | 装配 P95 · ms | TTFT P95 · ms |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| 旧 LongMemEval-S | 6/6 | 4/6 | v3.2 5/6 / v4.0e 3/6 | 23,844 | 1,187.73 | 5,164.00 |
| 自研跨领域 | 12/12 | 12/12 | — | — | — | — |
| 自研旅行 | 12/12 | 12/12 | — | — | — | — |
| 旧 LoCoMo `conv-26` | 20/20 | 15/20 | v3.2 15/20 / Full-Context 17/20 / v4.0d 18/20 | 57,553 | 640.38 | 4,091.41 |
| 未见 `conv-41` | 15/15 | 8/15 | OFF 9/15 / Naive-RAG 9/15 / ON 11/15 | 61,062 | 829.68 | 12,837.28 |

| 冻结性能对照 | 前台 Token | 装配 P95 · ms | TTFT P95 · ms |
| --- | ---: | ---: | ---: |
| 旧 LongMemEval-S / v3.2 | 14,303 | 517.38 | 1,713.73 |
| 旧 LongMemEval-S / v4.0e | 22,673 | 715.24 | 7,733.88 |
| 旧 LoCoMo / v3.2 | 43,616 | 470.08 | 4,089.09 |
| 旧 LoCoMo / v4.0d | 44,539 | 772.81 | 3,207.55 |
| 未见 conv-41 / OFF | 59,157 | 661.99 | 5,504.39 |
| 未见 conv-41 / Naive-RAG | 6,965 | 90.11 | 3,052.63 |
| 未见 conv-41 / ON | 58,406 | 1,384.26 | 6,042.11 |

一致性核验 A2 PASS，承诺 PASS，v1 superseded → v2 active、C2 PASS，承诺 PASS，v1 superseded → v2 active、S2 PASS，承诺 PASS / PASS，v1 superseded → v2 superseded → v3 active。 旅行检查 S10 PASS、E1 PASS、E2 PASS。

旅行首轮装配 21.16 ms，TTFT 2,008.94 ms。

| `conv-41` 冻结对照 | 成对 | v4.3 独赢 | 对照独赢 | 平局 |
| --- | ---: | ---: | ---: | ---: |
| Arm 3 ON | 15 | 0 | 3 | 12 |
| Arm 3 OFF | 15 | 1 | 2 | 12 |
| Naive-RAG | 15 | 1 | 2 | 12 |

### 未达到转正门槛的真机题目

- 旧 LoCoMo Judge 未通过 `conv-26:14`（2,467 Token）、`conv-26:4`（2,203 Token）、`conv-26:5`（2,115 Token）、`conv-26:7`（7,191 Token）、`conv-26:85`（5,099 Token）。
- 旧 LongMemEval-S Judge 未通过 `0a995998`（6,788 Token）、`6a1eabeb`（2,531 Token）。
- conv-41 Judge 未通过 `conv-41:29`（2,212 Token）、`conv-41:37`（6,618 Token）、`conv-41:17`（5,082 Token）、`conv-41:50`（6,678 Token）、`conv-41:8`（6,814 Token）、`conv-41:88`（2,163 Token）、`conv-41:63`（7,882 Token）。

旧 LoCoMo 前台超限 9,553 Token，配对 v4.0d 独赢 0、独输 3。`conv-26:7` 实际请求 `search_turns` 2 次，执行 1 次、拦截 1 次，另执行 2 次 `get_task_history`，共 3 次 Chat 请求。`conv-26:1`（4,577 Token）、`conv-26:27`（5,028 Token）也同时调用了原话补查与历史回溯。`conv-41` 前台超限 1,905 Token，配对 OFF 和 Naive-RAG 均为独赢 1、独输 2。

### LongMemEval-S 三个修复观察项

| 题目 | v4.0e → v4.3 前台 Token | `search_turns` 执行（旧 → 新） / 新请求 / 新拦截 | Judge（旧 → 新） | v4.3 来源证据 |
| --- | ---: | ---: | --- | --- |
| `0a995998` | 2,573 → 6,788（降幅 -163.82%） | 0 → 0 / 0 / 0 | FAIL → FAIL | `answer_afa9873b_2:11` 席位 5，注入 是，截断 是，`l3_budget_cap` |
| ↳ 工具 | — | — | — | get_task_history |
| `gpt4_59149c77` | 6,089 → 2,537（降幅 58.33%） | 2 → 0 / 0 / 0 | FAIL → PASS | `answer_d00ba6d0_1:1` 席位 6，注入 是，截断 否 |
| ↳ 工具 | — | — | — | 无 |
| `8a2466db` | 6,766 → 2,549（降幅 62.33%） | 1 → 0 / 0 / 0 | PASS → PASS | `answer_edb03329:1` 席位 1，注入 是，截断 否 |
| ↳ 工具 | — | — | — | 无 |

`0a995998` 的第三件衣物证据在第 5 位部分注入，仍触发 `l3_budget_cap`。模型只答出两件衣物，标准答案为三件。`gpt4_59149c77` 和 `8a2466db` 本轮均直接作答。旧 LongMemEval-S 整组前台超限 5,844 Token，`0862e8bf_abs` 用了 7,071 Token，实际调用一次 `search_turns` 和一次 `get_task_history`。`e47becba` 答对，用了 2,368 Token。`6a1eabeb` 答错，用了 2,531 Token。

### 深度求索预算与保护复核

DeepSeek 的 Chat、Consolidation、Judge 合计实报 240,412 / 280,000 Token，全部请求有回执。公开基准的新增整理为 0，Consolidation 用量来自自研验收。

| 路由 | 请求 / 实报 Token / 无回执 |
| --- | ---: |
| Chat | 96 / 212,094 / 0 |
| Consolidation | 28 / 20,148 / 0 |
| Judge | 41 / 8,170 / 0 |
| Embedding | 95 / 2,594 / 0 |
| Rerank | 65 / 128,425 / 0 |

Stage 1 SHA-256 匹配 266/266，变更 0、缺失 0、不可读 0。 异常新增 0。 清单摘要 `e4d5bb23d92f8680d843f8617fb18d7b2d99ac5b091811e7b12e0a44b0bed2f5`。

终检 SHA-256 匹配 266/266，变更 0、缺失 0、不可读 0。 异常新增 0。 清单摘要 `e4d5bb23d92f8680d843f8617fb18d7b2d99ac5b091811e7b12e0a44b0bed2f5`。

## Stage 3 默认开关裁决

| 闸门 | 硬标准 | 实测结果 |
| --- | --- | --- |
| G1 | Stage 1 四闸全部通过 | PASS，离线 4/4 |
| G2 | 自研真机 24/24，A2/C2/S2 一致性通过 | PASS，跨领域 12/12，旅行 12/12 |
| G3 | 旧 LoCoMo Judge ≥17/20，前台 ≤48,000 Token | FAIL，Judge 15/20，前台 57,553 Token |
| G4 | 旧 LongMemEval-S Judge ≥4/6，前台 ≤18,000 Token | FAIL，Judge 4/6，前台 23,844 Token |
| G5 | 未见 conv-41 Judge ≥11/15，前台 ≤59,157 Token | FAIL，Judge 8/15，前台 61,062 Token |
| G6 | DeepSeek ≤280,000 Token、回执齐全、SHA-256 一致 | PASS，实报 240,412，回执齐全 是，SHA-256 266/266 |

本轮不满足切换条件，默认开关维持 `false`，转正后复验未触发。

厂商实报流水仅在本地保存（`../data/benchmarks/v4_3_live_state/provider_ledger.jsonl`）

## v4.4 产品化建议

- 优先验证第 5 位配对原话的截断位置。用 `0a995998` 核对第三件衣物对应句是否完整进入初次模型请求，同时守住 4,096 Token 窗口和第 6 位起的现有上限。
- 为 `get_task_history` 和整轮工具回查设置可观测的用量限额。在 `0862e8bf_abs`、`conv-26:7` 和 `conv-41:63` 等高用量题上，复核每次回查是否新增证据，并用同题冻结 Judge 验收正确率和前台用量。

[逐题结果与验收证据](v4_3_results.json)
