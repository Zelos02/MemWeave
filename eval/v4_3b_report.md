# MemWeave v4.3b 转正验收

**本次未转正。** `MEMWEAVE_ENABLE_ENTITY_GRAPH=false`，`MEMWEAVE_ENABLE_TEMPORAL_INDEX=false`。

公开评测 Chat 固定 `temperature=0.0`。单轮 `get_task_history` 最多执行一次，大库无槽位回查最多返回 16 条记忆、12 条偏好和 6 条原话。

## Stage 1 离线验收

| 闸门 | 结果 |
| --- | --- |
| PostgreSQL 全量回归 | PASS |
| 四态离线夹具 | PASS |
| 68 题检索、安全、预算与延迟 | PASS |
| 第五位完整入注、资产校验与零厂商请求 | PASS |

`pytest` 467 通过、0 失败、0 跳过。 `PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) / pgvector 0.8.7`。厂商请求 0。

| 图谱 / 时间 | Phase 3 正确率 / 污染率 | Phase 4 fixture | 跨领域 fake | 旅行 fake |
| --- | ---: | ---: | ---: | ---: |
| OFF / OFF | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| ON / OFF | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| OFF / ON | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| ON / ON | 1.0 / 0 | 7/7 | 12/12 | 12/12 |

完成 68/68 题。检索一致 272/272 臂，预算通过 272/272 臂，装配与输出预留峰值 3,131 Token。 范围或可见性违规 0、淘汰值污染 0、RRF 偏差 0、Top-20 前缀违规 0。 非时间题 61 道，时间索引读取 0。

| 冷启动 P95 · ms | v4.3 | v4.3b | 上限 |
| --- | ---: | ---: | ---: |
| Arm 4 触发题 | 9.29 | 8.04 | 10 |
| Arm 3 单路 | 10.28 | 13.15 | 15 |
| 两路组合 | 11.29 | 15.05 | 18 |

首次影子测量 P95 为 Arm 4 8.77 ms、Arm 3 17.51 ms、联合 12.45 ms。Arm 3 超出门槛后，用相同代码、数据和门槛单独复跑，上表列复跑结果。

第 1 次 Arm 3 高于 15 ms 的题目为 `conv-26:82` 112.58 ms（构造 104.89 ms，同题联合臂图谱段 8.30 ms，同题单路复跑 92.63 ms）、`conv-42:206` 88.22 ms（PPR 84.34 ms，同题联合臂图谱段 5.12 ms，同题单路复跑 93.19 ms）、`conv-26:2` 17.57 ms（SQL 13.24 ms，同题联合臂图谱段 7.89 ms，同题单路复跑 6.98 ms）、`73d42213` 17.51 ms（SQL 15.00 ms，同题联合臂图谱段 5.30 ms，同题单路复跑 6.46 ms）。

Stage 1 SHA-256 匹配 280/280，变更 0、缺失 0、不可读 0、异常新增 0。 清单摘要 `3b9178b9c2d05bb292f82491f0f4b85ce72a095050a5d0a7f9087fa68681e074`。

### `0a995998` 固定精排的首轮装配

重放 PASS。从只读权威缓存副本重建冻结排序，`answer_afa9873b_2:11` 精排前第 25 位，精排后第 5 位。
窗口 4,096 Token，系统 234、工具定义 310、本轮输入 130、输出预留 640、历史预算 2,782。 L0 / L1 / L2 保持 142 / 0 / 0 Token。

前四位配对分量为 130 + 240、101 + 240、121 + 240、111 + 240，合计 1,423 Token。

| 装配项 | v4.3 | v4.3b |
| --- | ---: | ---: |
| 前五位软上限 | 55% / 1,530 | 65% / 1,808 |
| 第五位可用空间 / 实际入注 | 107 / 107 | 385 / 122 |
| 第五位截断 | 是 | 否 |
| 第六位可用空间（45% 上限） | 0 | 0 |
| 实际装配含输出预留 | 2,986 | 3,001 |

> I think I'll take a break and pick up my dry cleaning for the navy blue blazer I wore to a meeting a few weeks ago.

## Stage 2 三组公开基准

联合臂完成 33/41。Chat temperature=0.0，Judge `deepseek-flash` temperature=0.0（协议 `3.2`）。 公开基准新增整理请求 0。

| 套件 | 本轮完成 | v4.3 → v4.3b Judge | v4.3 → v4.3b 前台 Token | 装配 P95 · ms（旧 → 新） | TTFT P95 · ms（旧 → 新） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 旧 LongMemEval-S | 6/6 | 4/6 → 5/6 | 23,844 → 26,786 | 1,187.73 → 1,023.77 | 5,164.00 → 4,499.85 |
| 旧 LoCoMo `conv-26` | 20/20 | 15/20 → 18/20 | 57,553 → 60,639 | 640.38 → 629.65 | 4,091.41 → 4,361.45 |

`conv-41` 完成 7/15。下表对齐已完成的七题，前台 Token 统计已完成判分的回答。

| `conv-41` 同题七题 | Judge | 前台 Token | v4.3b 独赢 / 对照独赢 |
| --- | ---: | ---: | ---: |
| v4.3b 双开 | 6/7 | 40,563 | — |
| v4.3 双开 | 4/7 | 28,413 | 2 / 0 |
| v4.0e Arm 3 ON | 4/7 | 31,510 | 2 / 0 |
| v4.0e Arm 3 OFF | 4/7 | 33,467 | 2 / 0 |
| v4.0e Naive-RAG | 3/7 | 3,190 | 3 / 0 |

冻结 v4.3 全量 15 题 Judge 为 8/15，前台为 61,062 Token。v4.3b 已完成七题装配 P95 为 951.56 ms，TTFT P95 为 7,131.16 ms。

自研真机冻结成绩为跨领域 12/12、旅行 12/12，A2 PASS、C2 PASS、S2 PASS。 自研真机本轮厂商请求 0。 四态 fake 复验 PASS。

| 冻结配对对照 | Judge | 冻结前台 Token | 已配对 | v4.3b 独赢 / 对照独赢 |
| --- | ---: | ---: | ---: | ---: |
| 旧 LongMemEval-S / v3.2 | 5/6 | 14,303 | 6 | 0 / 0 |
| 旧 LongMemEval-S / v4.0d | 4/6 | 26,784 | 6 | 1 / 0 |
| 旧 LongMemEval-S / v4.0e | 3/6 | 22,673 | 6 | 2 / 0 |
| 旧 LongMemEval-S / v4.3 | 4/6 | 23,844 | 6 | 1 / 0 |
| 旧 LoCoMo `conv-26` / v3.2 | 15/20 | 43,616 | 20 | 3 / 0 |
| 旧 LoCoMo `conv-26` / v4.0d | 18/20 | 44,539 | 20 | 0 / 0 |
| 旧 LoCoMo `conv-26` / full_context | 17/20 | 27,654 | 20 | 2 / 1 |
| 旧 LoCoMo `conv-26` / v4.3 | 15/20 | 57,553 | 20 | 3 / 0 |
| 未见 `conv-41` / Arm 3 ON | 11/15 | 58,406 | 7 | 2 / 0 |
| 未见 `conv-41` / Arm 3 OFF | 9/15 | 59,157 | 7 | 2 / 0 |
| 未见 `conv-41` / Naive-RAG | 9/15 | 6,965 | 7 | 3 / 0 |
| 未见 `conv-41` / v4.3 | 8/15 | 61,062 | 7 | 2 / 0 |

### 未过闸逐题诊断

#### G3 · 旧 LoCoMo `conv-26`

完成 20/20，Judge 18/20（要求 17 题通过），前台 60,639 / 48,000 Token，厂商计量覆盖 20/20。

- `conv-26:5` · 可用冻结对照亦未通过。v4.3 → 本轮前台 2,115 → 2,115 Token，首轮 L3 来源顺序与 v4.3 一致 是。本轮答案「Melanie ran a charity race for mental health on Saturday, 20 May 2023.」，参考「The sunday before 25 May 2023」，Chat 调用 1 次，工具请求顺序 无。
- `conv-26:85` · 冻结通过 → 本轮未通过（full_context）。v4.3 → 本轮前台 5,099 → 2,223 Token，首轮 L3 来源顺序与 v4.3 一致 是。本轮答案「Caroline's recorded summer plan is a family outing or something special for just the two of them — a chance to catch up and explore nature. She raised this on 17 August 2023, sugge…」，参考「researching adoption agencies」，Chat 调用 1 次，工具请求顺序 无。

前台超过上限 12,639 Token。以下为本轮支出最高的三题（冻结 v4.3 → 本轮）。

- `conv-26:84` 2,294 → 6,895 Token，Chat 调用 2 次，工具请求顺序 `get_task_history`。
- `conv-26:7` 7,191 → 6,826 Token，Chat 调用 3 次，工具请求顺序 `get_task_history` → `search_turns` → `search_turns` → `search_turns`。
- `conv-26:27` 5,028 → 6,795 Token，Chat 调用 2 次，工具请求顺序 `get_task_history` → `search_turns`。

#### G4 · 旧 LongMemEval-S

完成 6/6，Judge 5/6（要求 4 题通过），前台 26,786 / 18,000 Token，厂商计量覆盖 6/6。

- `0a995998` · 可用冻结对照亦未通过。v4.3 → 本轮前台 6,788 → 2,875 Token，首轮 L3 来源顺序与 v4.3 一致 是。本轮答案「Two items: 1. **Navy blue blazer** — dry cleaning to pick up (mentioned 2023/02/15, 06:30). 2. **Boots from Zara** — you exchanged them on 2/5 for a larger size and still need to p…」，参考「3」，Chat 调用 1 次，工具请求顺序 无。

前台超过上限 8,786 Token。以下为本轮支出最高的三题（冻结 v4.3 → 本轮）。

- `0862e8bf_abs` 7,071 → 6,824 Token，Chat 调用 2 次，工具请求顺序 `search_turns` → `get_task_history`。
- `6a1eabeb` 2,531 → 6,182 Token，Chat 调用 2 次，工具请求顺序 `get_task_history` → `search_turns`。
- `8a2466db` 2,549 → 6,055 Token，Chat 调用 2 次，工具请求顺序 `get_task_history` → `search_turns`。

#### G5 · 未见 `conv-41`

完成 7/15，Judge 6/7（要求 15 题中至少 11 题通过）。已判分七题前台为 40,563 Token，本套件 Chat 实报为 42,712 Token。

尚未形成判分记录的题目为 `conv-41:50`、`conv-41:8`、`conv-41:88`、`conv-41:99`、`conv-41:135`、`conv-41:1`、`conv-41:63`、`conv-41:20`。

- `conv-41:37` · 可用冻结对照亦未通过。v4.3 → 本轮前台 6,618 → 6,820 Token，首轮 L3 来源顺序与 v4.3 一致 是。本轮答案「当前输入超过上下文预算，请缩短消息后重试。」，参考「Petition, march, party, visiting veterans hospital, 5K charity run」，Chat 调用 2 次，工具请求顺序 `get_task_history` → `get_source_turn` → `get_source_turn`。

### 重点题同题对照

| 题目 | v4.3 → v4.3b Judge | v4.3 → v4.3b 前台 Token | 历史请求（旧 → 新） / 新执行 / 新拦截 | 新历史返回（记忆 / 偏好 / 原话） | 首轮 L3 来源顺序一致 |
| --- | --- | ---: | ---: | ---: | --- |
| `0a995998` | FAIL → FAIL | 6,788 → 2,875 | 1 → 0 / 0 / 0 | — | 是 |
| `gpt4_59149c77` | PASS → PASS | 2,537 → 2,526 | 0 → 0 / 0 / 0 | — | 是 |
| `8a2466db` | PASS → PASS | 2,549 → 6,055 | 0 → 1 / 1 / 0 | 0/0/0 | 是 |
| `0862e8bf_abs` | PASS → PASS | 7,071 → 6,824 | 1 → 1 / 1 / 0 | 16/0/6 | 是 |
| `conv-26:4` | FAIL → PASS | 2,203 → 2,223 | 0 → 0 / 0 / 0 | — | 是 |
| `conv-26:7` | FAIL → PASS | 7,191 → 6,826 | 2 → 1 / 1 / 0 | 0/0/0 | 是 |
| `conv-26:14` | FAIL → PASS | 2,467 → 2,419 | 0 → 0 / 0 / 0 | — | 是 |
| `conv-41:8` | FAIL → 未验收 | 6,814 → — | 1 → — / — / — | — | — |
| `conv-41:63` | FAIL → 未验收 | 7,882 → — | 2 → — / — / — | — | — |
| `conv-41:88` | FAIL → 未验收 | 2,163 → — | 0 → — / — / — | — | — |

真机 `0a995998` 来源 `answer_afa9873b_2:11` 精排前 → 精排后 25 → 5，注入 是，截断 否，首轮 L3 状态 `selected`。 Judge FAIL，Chat 调用 1 次，工具请求顺序 无。
本轮答案「Two items: 1. **Navy blue blazer** — dry cleaning to pick up (mentioned 2023/02/15, 06:30). 2. **Boots from Zara** — you exchanged them on 2/5 for a larger size and still need to pick up the new pair; the old ones are to be returned (mentioned 2023/02/15, 11:13 and 16:19). You also said you'd start tracking these in a notes app on your phone from now on.」，参考「3」。

`conv-26:7` 的一次历史回查返回空结果。模型另外请求三次 `search_turns`，执行一次并拦截两次。回答提及 Caroline 计划以单亲身份领养，同时保留对当前关系状态的判断，冻结 Judge 判为通过。

### 实报账单

DeepSeek 实报 136,456 / 150,000 Token，150 笔厂商请求均有回执，发送前预算占用峰值为 143,854 Token。剩余 13,544 Token 时，下一笔 DeepSeek 请求所需的保守预留超过余额，账本在发送前拦截。

`conv-41:50` 已产生 Chat 2,149、Embedding 6、Rerank 1,839 Token，用量已入账。该题没有完成答案或 Judge，因此 33 道已判分题的前台合计为 127,988 Token，Chat 全账本合计为 130,137 Token。

| 路由 | 请求数 | 有回执请求数 | 实报 Token | 无回执请求数 |
| --- | ---: | ---: | ---: | ---: |
| Chat | 49 | 49 | 130,137 | 0 |
| Consolidation | 0 | 0 | 0 | 0 |
| Judge | 33 | 33 | 6,319 | 0 |
| Embedding | 34 | 34 | 406 | 0 |
| Rerank | 34 | 34 | 86,742 | 0 |

沿用缓存的历史整理账本合计 2,305,946 Token，其中 LongMemEval-S 1,682,856、`conv-26` 225,285、`conv-41` 397,805。本轮整理账单为 0。

终检 SHA-256 匹配 280/280，变更 0、缺失 0、不可读 0、异常新增 0。 清单摘要 `3b9178b9c2d05bb292f82491f0f4b85ce72a095050a5d0a7f9087fa68681e074`。

## Stage 3 默认开关裁决

| 闸门 | 标准 | 结果 |
| --- | --- | --- |
| G1 | Stage 1 四闸全部通过 | PASS，离线 4/4 |
| G2 | 沿用自研真机 24/24，两套 fake 各 12/12，小库历史透传 | PASS |
| G3 | 旧 LoCoMo Judge ≥17/20、前台 ≤48,000 Token | FAIL，Judge 18/20，前台 60,639 Token |
| G4 | 旧 LongMemEval-S Judge ≥4/6、前台 ≤18,000 Token | FAIL，Judge 5/6，前台 26,786 Token |
| G5 | 未见 conv-41 Judge ≥11/15、前台 ≤59,157 Token | FAIL，仅完成 7/15，Judge 6/7，Chat 实报 42,712 Token |
| G6 | DeepSeek ≤150,000 Token、全量回执和保护资产 SHA-256 一致 | PASS，DeepSeek 136,456 Token，回执齐全 是，SHA-256 280/280 |

G3、G4 前台超限，G5 因预算拦截缺少 8 题，两路开关维持默认关闭。

厂商实报流水仅在本地保存（`../data/benchmarks/v4_3b_live_state/provider_ledger.jsonl`）

[四闸证据、逐题结果与六闸裁决](v4_3b_results.json)
