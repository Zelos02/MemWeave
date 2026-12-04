# MemWeave v4.5 LoCoMo-100 同库评测

**25 题金丝雀已判分 21/25。** 使用 `conv-26` 和 `conv-41` 的冻结题集与权威库临时副本。本次发送 MemWeave v4.5 请求。各对照列复用冻结 v4.4 逐题结果。

## 零 DeepSeek 本地验证

pytest 通过 562 项，跳过 0 项，失败 0 项。v4.5 首轮装配 100 题均值 1,467.4 Token。98 道同题 v4.4 / v4.5 分别为 1,740.1 / 1,469.3 Token。高置信直答 19/100，低证据免工具 0/100。

| 样本 | 指标 | 有效题数 | v4.4 | v4.5 |
| --- | --- | ---: | ---: | ---: |
| 19 道旧错题 | 精排前召回 | 19 | 19.7% | 44.7% |
| 19 道旧错题 | 主证据 R@5 | 19 | 19.7% | 31.6% |
| 19 道旧错题 | 首轮注入命中 | 19 | 19.7% | 43.4% |
| 14 道旧缺证据题 | 精排前召回 | 14 | 16.1% | 39.3% |
| 14 道旧缺证据题 | 主证据 R@5 | 14 | 16.1% | 32.1% |
| 14 道旧缺证据题 | 首轮注入命中 | 14 | 16.1% | 44.6% |

首轮装配使用本地计数。检索复用冻结的查询向量与已记录的精排响应。全入池的精排前召回包含 v4.5 扩大入池后的候选。

## 25 题金丝雀门禁

**未通过**。已判分 21/25。v4.4 与 v4.5 在已判交集上分别答对 5 和 10 题。已判旧错修复 5/16，已判旧对回归 0/5，净修复 5 题。

配对 Chat 均题 v4.4／v4.5 分别为 3,493.4／3,189.6 Token。未判题为 conv-41:151, conv-41:8, conv-41:41, conv-41:64。将这些题的 Chat 用量按零计入预设加权公式，全量均题成本下界仍为 2,297.1 Token。本轮金丝雀 Chat 与 Judge 实报 71,320 Token。

加权分层包含全部旧错题、旧工具救场答对题、旧 Cat 2/5 答对题及其余题。两道冻结 MemWeave 缺失判定题在成本外推中归入其余组。金丝雀成本门槛要求同题均费下降至少 10%，且加权估算不超过 2,000 Token。

| 门禁 | 状态 |
| --- | --- |
| `all_25_judged` | 待满足 |
| `net_repaired_at_least_7` | 待满足 |
| `regressions_at_most_1` | 通过 |
| `canary_mean_at_least_10pct_lower` | 待满足 |
| `projected_full_mean_at_most_2000` | 待满足 |
| `deepseek_within_80000` | 通过 |
| `no_consolidation` | 通过 |
| `protected_sha256_match` | 通过 |

## 全量与未测子集

| 题集 | 策略 | Judge 正确率及 Wilson 95% CI | 注入命中 (n) | Primary R@5 (n) | 精排前 R@26 (n) | Chat 均题 / 总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 已判金丝雀 | MemWeave v4.5 | 10/21 (47.6%, 28.3%–67.6%) | 61.3% (20) | 45.0% (20) | 42.5% (20) | 3,189.6 / 66,981 (21) | 607.8 / 972.8 (21) | 3,355.8 / 4,975.0 (21) |
| 冻结全量 | MemWeave v4.4 | 79/98 (80.6%, 71.7%–87.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 (98) | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| 冻结全量 | Naive-RAG | 70/100 (70.0%, 60.4%–78.1%) | 55.9% (77) | 55.9% (77) | — | 471.6 / 47,155 (100) | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| 冻结全量 | Recent-Truncate | 35/99 (35.4%, 26.6%–45.2%) | 9.4% (77) | 0.3% (77) | — | 2,711.6 / 268,444 (99) | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| 冻结全量 | Full-Context | 81/100 (81.0%, 72.2%–87.5%) | 98.7% (77) | — | — | 3,347.9 / 334,790 (100) | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |
| 已判金丝雀中的未测题 | MemWeave v4.5 | 9/17 (52.9%, 31.0%–73.8%) | 67.2% (16) | 50.0% (16) | 43.8% (16) | 3,262.1 / 55,456 (17) | 607.8 / 974.5 (17) | 3,355.8 / 5,408.6 (17) |
| 冻结未测 86 题 | MemWeave v4.4 | 71/86 (82.6%, 73.2%–89.1%) | 71.5% (65) | 62.2% (65) | 68.8% (65) | 3,196.2 / 274,877 (86) | 593.9 / 1,087.7 (86) | 1,824.0 / 4,943.1 (86) |
| 冻结未测 86 题 | Naive-RAG | 64/86 (74.4%, 64.3%–82.5%) | 59.7% (65) | 59.7% (65) | — | 474.0 / 40,761 (86) | 359.3 / 904.0 (86) | 1,180.2 / 2,616.8 (86) |
| 冻结未测 86 题 | Recent-Truncate | 30/85 (35.3%, 26.0%–45.9%) | 11.2% (65) | 0.4% (65) | — | 2,710.8 / 230,422 (85) | 0.6 / 0.8 (85) | 818.1 / 1,753.8 (85) |
| 冻结未测 86 题 | Full-Context | 72/86 (83.7%, 74.5%–90.0%) | 98.5% (65) | — | — | 3,378.9 / 290,582 (86) | 1.1 / 1.7 (86) | 4,946.5 / 10,729.2 (86) |

证据指标以有标注且可计算的题为分母，精排前召回采用两版共同的 R@26。全文策略没有精排名次。缺失的 Judge 判定保留为空。v4.5 各表的观测对象是已判分的金丝雀题。

## 同题配对检验

| 题集 | v4.5 对照 | 有效配对 | 双对 | v4.5 独赢 | 对照独赢 | 双错 | 净百分点 | McNemar 精确双侧 p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 已判金丝雀 | MemWeave v4.4 | 21/100 | 5 | 5 | 0 | 11 | +23.8 | 0.0625 |
| 已判金丝雀 | Naive-RAG | 21/100 | 8 | 2 | 2 | 9 | +0.0 | 1 |
| 已判金丝雀 | Full-Context | 21/100 | 9 | 1 | 5 | 6 | -19.0 | 0.21875 |
| 已判金丝雀中的未测题 | MemWeave v4.4 | 17/86 | 4 | 5 | 0 | 8 | +29.4 | 0.0625 |
| 已判金丝雀中的未测题 | Naive-RAG | 17/86 | 7 | 2 | 2 | 6 | +0.0 | 1 |
| 已判金丝雀中的未测题 | Full-Context | 17/86 | 8 | 1 | 4 | 4 | -17.6 | 0.375 |

配对检验使用两策略均获冻结 Judge 判定的题。Wilson 和 McNemar 按题计算，p 值未经多重比较校正。样本覆盖两段固定对话。

## 五类题型

| 题型 | MemWeave v4.5 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 3/9 (33.3%) | 12/20 (60.0%) | 5/21 (23.8%) | 2/21 (9.5%) | 15/21 (71.4%) |
| Cat 2 时态 | 1/1 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 3/20 (15.0%) | 18/20 (90.0%) |
| Cat 3 推理 | 2/6 (33.3%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 3/4 (75.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 1/1 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

## 工具使用

| 版本 | 判分题 | 免工具门控合计 | 高置信直答 | 低证据免工具 | `tc > 0` | `tc > 0` 均题 Chat | `tc = 0` 均题 Chat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.5 | 21 | 4/21 (19.0%) | 4/21 (19.0%) | 0/21 (0.0%) | 12/21 (57.1%) | 4,273.9 | 1,743.8 |
| MemWeave v4.4 | 98 | — | — | — | 27/98 (27.6%) | 5,741.0 | 2,217.1 |

## v4.5 错题归因

| 题号 | Cat | 归因 | 缺失或截断证据 | 参考 | v4.5 回答 |
| --- | ---: | --- | --- | --- | --- |
| `conv-26:2` | 3 | v4.4 人工复核记录了官方标注与参考结论之间的证据缺口 | D1:11 | Psychology, counseling certification | <｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="search_turns"> <｜｜DSML｜｜ parameter name="query" string="true">Caroline education career options counseling mental health</｜｜DSML｜｜ parameter> </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls> |
| `conv-26:69` | 3 | 可观测联合候选缺少部分或全部标注来源 | D16:18、D13:16、D7:4 (channel_limit) | Thoughtful, authentic, driven | Melanie has explicitly called Caroline "caring" — "You have such a caring heart" (turn d60aec08, 25 May 2023). Beyond that, the record shows no other traits Melanie attributes to Caroline, so any fuller personality profile isn't available. |
| `conv-26:66` | 1 | 可观测联合候选缺少部分或全部标注来源 | D16:4 (channel_limit) | Roast marshmallows, tell stories | On a family hike (27 June 2023), Melanie explored nature and enjoyed the view from the top; the two younger kids loved nature (turn_id 73f2b88f-ea38-4774-942d-0223770fba76). No other hike activities are recorded. |
| `conv-26:59` | 3 | v4.4 人工复核记录了官方标注与参考结论之间的证据缺口 | — | Somewhat, but not extremely religious | The record gives no clear basis to call Caroline religious. She made stained glass for a local church (turn a94f8755) and values "love, faith and strength" from her grandmother's necklace (turn 719876e2), but she also describes being upset by "religious conservatives" on a hike (turn a668827c). So her own religious affiliation is unavailable. |
| `conv-26:24` | 1 | 可观测联合候选缺少部分或全部标注来源 | D5:4 (channel_limit) | Running, pottery | Melanie destresses mainly by running — she says she's "been running farther to de-stress, which has been great for my headspace" (turn b892916c, 12 July 2023). She also carves out daily me-time with reading or playing violin (turn 47acb159, 25 May 2023), and painting serves as a relaxing creative outlet (memory sourced from 8 May 2023). |
| `conv-26:76` | 1 | 标注原话全部进入上下文，冻结 Judge 判为错误 | — | 19 October 2023 | The record doesn't give a hike date after the roadtrip. Melanie's hike was during her family camping trip, described on 27 June 2023 (turn 73f2b88f), which predates the roadtrip weekend mentioned on 20 October 2023 (turn d07320db). The 17 August 2023 hike reference (turn 77c1e524) is Caroline's hike, not Melanie's. So the answer is unavailable. |
| `conv-26:85` | 4 | 可观测联合候选缺少部分或全部标注来源 | D2:8 (l0_slot_cap) | researching adoption agencies | Caroline suggested a summer plan on 17 August 2023: either a family outing or something special "just us two" to catch up and explore nature (turn 910fee9e). It was a tentative suggestion, not a confirmed plan. No other summer plans are recorded. |
| `conv-26:61` | 1 | 部分或全部标注原话未进入上下文 | D11:3 (retrieval_limit) | Summer Sounds, Matt Patterson | Melanie mentioned seeing **"Summer Sounds"** — a band playing a pop song that got everyone dancing (turn 264545af, 28 Aug 2023). She also shared a photo from "last night" of people watching a band (turn f39a67f4, 14 Aug 2023), but the band's name isn't given. No other artists/bands are named in the record. |
| `conv-41:47` | 1 | 可观测联合候选缺少部分或全部标注来源 | D10:1 | Weight training, Circuit training, Kickboxing, yoga | John has done **weight training** (recorded 22 July 2023) and **kickboxing** (17 December 2022, turn e80acd22). He's also involved in **taekwondo**, and his studio offers yoga, kickboxing, and circuit training — though the record doesn't confirm he personally does yoga or circuit training. |
| `conv-41:50` | 3 | 可观测联合候选缺少部分或全部标注来源 | D26:6 (l0_slot_cap)、D2:14、D3:5、D4:6 | Selfless, family-oriented, passionate, rational | John's recorded attributes:  - **Family**: has a wife and kids; values family support — "Even when times are hard, they always have my back." - **Growth**: sees challenges as "a stepping stone for bigger things"; "We've got the right attitude to take on the harder things in life." - **Weight training**: has done it; describes it as "challenging but peaceful, kinda like yoga." - **Work**: assistant manager (as of 16 June 2023). - **Values**: respect and support for the military/veterans' rights; standing up for beliefs; helping those in need; balance — "It's all about finding that balance and making those moments count." - **Time**: likes to organize his time to be there for important things. - **Current goal**: making a list of volunteering organizations that suit his beliefs and reaching out for more info.  Note: the "pushing boundaries" quote is from Maria, not John. |
| `conv-41:28` | 1 | 可观测联合候选缺少部分或全部标注来源 | D15:3 (inactive_superseded_guard)、D12:5 (l0_slot_cap)、D9:8、D1:8 (inactive_superseded_guard) | Veterans, schools, infrastructure | **Causes John feels passionate about supporting:**  - **Veterans** — "I'm really passionate about making sure veterans are supported and valued in our community" (turn b36e6452, 20 May 2023); also "a great respect for our military and wanted to show my support" (3 July 2023). - **Helping those in need** — "Helping those in need is important to me too" (3 July 2023). - **Tech for good** — "passionate about using tech for good in our community" (18 April 2023). - **Community/volunteering generally** — he describes helping out and seeing everyone come together as his "true calling" (16 August 2023).  Grounded inference: veterans' support is the most consistently repeated and most recent theme, so it's the strongest starting point for the volunteer list he wanted to build. |

## 实报账单与保护资产

| 路由 | 本次请求数 | 本次有回执 | 本次实报 Token | v4.5 各尝试累积实报 Token |
| --- | ---: | ---: | ---: | ---: |
| Chat | 34 | 34 | 67,856 | 67,856 |
| 整理 | 0 | 0 | 0 | 0 |
| Judge | 21 | 21 | 3,464 | 3,464 |
| Embedding | 24 | 24 | 273 | 273 |
| Rerank | 23 | 23 | 66,995 | 66,995 |

Chat 与 Judge 累计实报 **71,320 Token**。累计已用与保留额度合计 **71,320/80,000 Token**。本次发送前最高保留占用 79,812 Token。
新增整理请求为 0，新增原话向量重建为 0。
硬预算表计拦截 3 笔请求。
阶段 0 另记录 99 个用于复现的 Rerank 请求回执，实报 295,681 Token，DeepSeek 请求为 0。

SHA-256 保护文件匹配 **187/187**。清单摘要 `61f5b89d93cdfe2b42dc9ca63f255930f72a8aad89705134024d422d5a0d7e46`。

## 金丝雀复核与阶段 2 状态

当前门禁关闭。累计 DeepSeek 硬上限内剩余 8,680 Token。按预设加权口径，原金丝雀即使补齐四题也无法达到成本门槛。修订版完成了本地复验，线上正确率与实报用量仍以首次金丝雀为准。

| 21 道同题延迟 | v4.4 P50/P95 ms | v4.5 P50/P95 ms |
| --- | ---: | ---: |
| 装配 | 666.8 / 1,185.3 (21) | 607.8 / 972.8 (21) |
| TTFT | 1,929.8 / 4,803.3 (21) | 3,355.8 / 4,975.0 (21) |

- `conv-26:66` 已注入的 D10:12 同时包含烤棉花糖和围篝火讲故事。回答将露营记录与问句中的徒步场景割裂，漏掉两个活动。
- `conv-26:76` 已注入 D18:17 的“昨天”，其距离两轮的 D18:15 才能把代词指向徒步路线。此题仍缺跨轮指代证据。
- `conv-26:61` 已注入 D15:16，回答给出 Summer Sounds。缺少 D11:3 的 Matt Patterson，跨会话列表仍缺一项。
- `conv-41:47` 已注入四个标注来源中的三个，D10:1 缺失。
- `conv-26:2` 第二次模型响应在工具已关闭时产生了 DSML 工具标记。修订版拦截此类标记并在缺乏可用文本时报告证据缺口。

## 本地修订版复验

全量测试通过 573 项。100 题首轮均值 1,467.9 本地 Token。14 道旧缺证据题的首轮注入召回为 51.8%。高融合原话问句提升至第 4 位后，`conv-26:85` 的邻轮 `D2:8` 已完整注入。

11 道首轮请求精确匹配的工具题中，无槽位历史结果的限额将已关闭工具的续答输入从 1,912.5 降至 1,716.5 本地 Token。已注入的黄金证据全部保留。续答使用明确的结束指令，并拦截工具标记文本。复验新增 DeepSeek 请求为 0。

[修订版阶段 0 回执](v4_5_locomo100_iteration2_stage0.json) · [工具续答回放](v4_5_locomo100_iteration2_tool_replay.json)

[阶段 0 零 DeepSeek 验证](v4_5_locomo100_stage0.json)
[冻结题集](v4_4_locomo100_manifest.json) · [冻结对照逐题结果](v4_4_locomo100_results.json) · [v4.5 逐题结果](v4_5_locomo100_results.json)
