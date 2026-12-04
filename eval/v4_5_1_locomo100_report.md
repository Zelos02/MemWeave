# MemWeave v4.5.1 LoCoMo-100 同库评测

**100 题全量已判分 100/100。** LoCoMo 冻结题集来自 `conv-26` 与 `conv-41`，本次只发送 v4.5.1 请求，各对照复用冻结逐题结果。

## 阶段 0 本地复验

pytest 通过 600 项，跳过 0 项，失败 0 项。100 题首轮本地均费 1,383.07 Token，门槛 1,450 Token。75 题配对注入命中率 71.00%，门槛 70.56%。DeepSeek 请求为 0。精排回放使用 99 份回执，本次新增 0 笔。

| 检查 | 状态 |
| --- | --- |
| `conv-41:35` 完整注入 `D18:3` | 通过 |
| `conv-26:76` 完整注入 `D18:15`、`D18:16`、`D18:17` | 通过 |
| `conv-26:85` 完整注入 `D2:8` | 通过 |
| `conv-41:67` 完整注入 `D1:12` | 通过 |
| `conv-41:47` 完整注入 `D1:4` | 通过 |
| `conv-41:5` 完整注入 `D3:15` | 通过 |
| `conv-41:6`、`conv-26:37` 保留精简两工具 | 通过 |

## 阶段 1 靶向金丝雀

**未过线**。完成 20/20，答对 12 题。Chat 与 Judge 实报 39,909 Token。

| 组别 | 全量分层题数 | 判分／目标 | 正确 | 均题 Chat Token | 答对题号 |
| --- | ---: | ---: | ---: | ---: | --- |
| A · iter3 相对 v4.4 的全部回归题 | 9 | 9／9 | 5 | 2,061.6 | `conv-26:30`、`conv-26:88`、`conv-26:140`、`conv-41:35`、`conv-41:39` |
| B · 除 A 组与拒答题外的 iter3 其余错题 | 13 | 4／4 | 1 | 1,706.2 | `conv-26:76` |
| C · iter3 答对的非拒答题 | 57 | 3／3 | 2 | 1,685.0 | `conv-26:134`、`conv-26:52` |
| D · 冻结清单中的全部 Cat 5 拒答题 | 21 | 4／4 | 4 | 1,562.5 | `conv-26:176`、`conv-41:154`、`conv-26:152`、`conv-41:156` |

分层加权外推全量均题 Chat 成本 **1,695.9 Token**。各层权重来自冻结全量分布，靶向样本按固定题号选取。

| 门禁 | 结论 |
| --- | --- |
| `all_20_judged` | 通过 |
| `a_at_least_5_or_a_plus_b_at_least_6` | 通过 |
| `c_3_of_3` | 未通过 |
| `d_4_of_4` | 通过 |
| `projected_chat_mean_at_most_2150` | 通过 |
| `deepseek_within_55000` | 通过 |
| `no_consolidation` | 通过 |
| `no_raw_turn_embeddings` | 通过 |
| `sha256_187_of_187` | 通过 |

## 阶段 2 人工授权

原阶段 1 金丝雀门禁保留为**未过线**。C 组 2/3，用户仅豁免 `c_3_of_3`，授权说明为「人工豁免 C 组唯一未过题 conv-41:47」。

复用原阶段 1 的 20 道已有判分，计划续跑 80 道，实际新增判分 80 道。续跑起点实报 39,909 Token，阶段 1+2 累计硬上限 240,000 Token。原检查点与金丝雀判定已保留。

## 全量与 86 题未测子集

| 题集 | 策略 | 完成 | Judge 正确率及 Wilson 95% CI | 规则正确率 | 注入命中 (n) | 主证据 R@5 (n) | 精排前 R@26 (n) | Chat 均题／总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 100 题 | MemWeave v4.5.1 | 100/100 | 82/100 (82.0%, 73.3%–88.3%) | 48/100 (48.0%) | 71.9% (77) | 63.3% (77) | 66.4% (77) | 1,869.8／186,985 (100) | 610.6 / 779.8 (100) | 1,717.8 / 3,645.0 (100) |
| 全量 100 题 | MemWeave v4.5-iter3 | 100/100 | 78/100 (78.0%, 68.9%–85.0%) | 44/100 (44.0%) | 72.1% (77) | 63.3% (77) | 66.4% (77) | 1,927.2／192,718 (100) | 601.8 / 754.0 (98) | 1,741.0 / 3,670.9 (98) |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 40/98 (40.8%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0／312,423 (98) | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| 全量 100 题 | Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 45/100 (45.0%) | 55.9% (77) | 55.9% (77) | — | 471.6／47,155 (100) | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| 全量 100 题 | Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 25/99 (25.3%) | 9.4% (77) | 0.3% (77) | — | 2,711.6／268,444 (99) | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| 全量 100 题 | Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 51/100 (51.0%) | 98.7% (77) | — | — | 3,347.9／334,790 (100) | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 44/86 (51.2%) | 77.3% (65) | 70.3% (65) | 70.0% (65) | 1,874.4／161,199 (86) | 610.6 / 779.9 (86) | 1,687.7 / 3,655.9 (86) |
| 未测 86 题 | MemWeave v4.5-iter3 | 86/86 | 69/86 (80.2%, 70.6%–87.3%) | 39/86 (45.3%) | 77.6% (65) | 70.3% (65) | 70.0% (65) | 1,935.8／166,475 (86) | 599.1 / 748.8 (84) | 1,741.0 / 3,595.5 (84) |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 37/86 (43.0%) | 71.5% (65) | 62.2% (65) | 68.8% (65) | 3,196.2／274,877 (86) | 593.9 / 1,087.7 (86) | 1,824.0 / 4,943.1 (86) |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 42/86 (48.8%) | 59.7% (65) | 59.7% (65) | — | 474.0／40,761 (86) | 359.3 / 904.0 (86) | 1,180.2 / 2,616.8 (86) |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 22/85 (25.9%) | 11.2% (65) | 0.4% (65) | — | 2,710.8／230,422 (85) | 0.6 / 0.8 (85) | 818.1 / 1,753.8 (85) |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 47/86 (54.7%) | 98.5% (65) | — | — | 3,378.9／290,582 (86) | 1.1 / 1.7 (86) | 4,946.5 / 10,729.2 (86) |

召回指标以有证据标注且可计算的题为分母，延迟百分位以本次完整计时的题为分母。

## 同题 McNemar 检验

| 题集 | v4.5.1 对照 | Judge 配对题数 | 双对 | v4.5.1 独赢 | 对照独赢 | 双错 | 净百分点 | McNemar 双侧精确 p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 | MemWeave v4.5-iter3 | 100/100 | 75 | 7 | 3 | 15 | +4.0 | 0.34375 |
| 全量 | MemWeave v4.4 | 98/100 | 74 | 7 | 5 | 12 | +2.0 | 0.774414 |
| 全量 | Naive-RAG | 100/100 | 66 | 16 | 4 | 14 | +12.0 | 0.0118179 |
| 全量 | Recent-Truncate | 99/100 | 33 | 48 | 2 | 16 | +46.5 | 2.26663e-12 |
| 全量 | Full-Context | 100/100 | 72 | 10 | 9 | 9 | +1.0 | 1 |
| 未测 | MemWeave v4.5-iter3 | 86/86 | 67 | 7 | 2 | 10 | +5.8 | 0.179688 |
| 未测 | MemWeave v4.4 | 86/86 | 67 | 7 | 4 | 8 | +3.5 | 0.548828 |
| 未测 | Naive-RAG | 86/86 | 60 | 14 | 4 | 8 | +11.6 | 0.0308838 |
| 未测 | Recent-Truncate | 85/86 | 28 | 45 | 2 | 10 | +50.6 | 1.60441e-11 |
| 未测 | Full-Context | 86/86 | 64 | 10 | 8 | 4 | +2.3 | 0.814529 |

配对只使用双方均有冻结 Judge 判定的同题记录。p 值未经多重比较校正。

## 五类题型

| 题型 | MemWeave v4.5.1 | MemWeave v4.5-iter3 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 13/21 (61.9%) | 12/21 (57.1%) | 12/20 (60.0%) | 5/21 (23.8%) | 2/21 (9.5%) | 15/21 (71.4%) |
| Cat 2 时态 | 19/20 (95.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 3/20 (15.0%) | 18/20 (90.0%) |
| Cat 3 推理 | 11/18 (61.1%) | 9/18 (50.0%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 18/20 (90.0%) | 16/20 (80.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

## 工具门控与成本

| 版本 | 判分题 | 高置信直答 | 低证据免工具 | 直答 Judge 正确率 | 精简两工具 | 调用工具 | 零工具调用 | 有／无调用均题 Chat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.5.1 | 100 | 28/100 | 0/100 | 25/28 (89.3%) | 51/100 | 6/100 (6.0%) | 94/100 (94.0%) | 3,994.8／1,734.2 |
| MemWeave v4.5-iter3 | 100 | 40/100 | 0/100 | 31/40 (77.5%) | 39/100 | 12/100 (12.0%) | 88/100 (88.0%) | 3,955.2／1,650.6 |
| MemWeave v4.4 | 98 | — | — | — | — | 27/98 (27.6%) | 71/98 (72.4%) | 5,741.0／2,217.1 |

| 同题成本 | 对照 | 题数 | 对照均费 | v4.5.1 均费 | 降幅 |
| --- | --- | ---: | ---: | ---: | ---: |
| 全量交集 | MemWeave v4.5-iter3 | 100 | 1,927.2 | 1,869.8 | 3.0% |
| 全量交集 | MemWeave v4.4 | 98 | 3,188.0 | 1,870.0 | 41.3% |
| 全量交集 | Full-Context | 100 | 3,347.9 | 1,869.8 | 44.1% |
| 未测子集交集 | MemWeave v4.5-iter3 | 86 | 1,935.8 | 1,874.4 | 3.2% |
| 未测子集交集 | MemWeave v4.4 | 86 | 3,196.2 | 1,874.4 | 41.4% |
| 未测子集交集 | Full-Context | 86 | 3,378.9 | 1,874.4 | 44.5% |

## 相对 v4.4 的修复与回归

双方有 Judge 判定的 98 题中，修复 7 题，回归 5 题，净变化 +2 题。

| 题号 | Cat | 变化 | 证据编号 | 注入命中 v4.4／v4.5.1 | v4.4 回答 | v4.5.1 回答 |
| --- | ---: | --- | --- | ---: | --- | --- |
| `conv-26:134` | 4 | 修复 | D17:7 | 0.0%／100.0% | The record doesn't contain Caroline's answer to that question. Melanie asked her for tips on getting started with adoption at 10:31 am on 13 October 2023 ("Got any tips for getting started on it?"), but no reply from Caroline is recorded, so her advice is unavailable.  What is on record is Caroline's own path: she researched adoption agencies (25 May 2023), chose one because "they help LGBTQ+ folks with adoption," and passed the agency interviews on Friday 20 October 2023. | Caroline advises researching and finding an adoption agency or lawyer, gathering documents like references, financial info and medical checks, and preparing emotionally for a potentially hard wait—noting it’s worth it in the end (turn_id 42eef154-e159-411b-b98e-ac9edfee8e68). |
| `conv-26:76` | 1 | 修复 | D18:17 | 100.0%／100.0% | The record doesn't give a hike date for Melanie after the roadtrip. The only hike she mentions is from a camping trip discussed on 27 June 2023 ("we... even went on a hike"), which predates the roadtrip weekend described on 20 October 2023. The hike mentioned on 17 August 2023 was Caroline's, not Melanie's. So the answer is unavailable. | The day before that conversation — so 19 October 2023. Melanie said: "Yup, we just did it yesterday! The kids loved it and it was a nice way to relax after the road trip." (turn 1ab8b934, recorded 6:55 pm on 20 October, 2023). |
| `conv-26:52` | 1 | 修复 | D13:4、D7:18 | 50.0%／100.0% | Melanie's pets are named Luna and Oliver. | Luna and Oliver — and a later cat, Bailey (added by 23 August, 2023). |
| `conv-41:3` | 1 | 修复 | D3:5、D2:1 | 50.0%／50.0% | John has volunteered as a mentor for a local school (recorded 13 August, 2023). Maria has volunteered at a homeless shelter — including at the front desk and donating her old car to it (recorded 22 December, 2022 onward).  So the record shows no shared volunteering type: their activities differ (school mentoring vs. homeless shelter). | **Both have volunteered at a homeless shelter** — Maria has been volunteering at a homeless shelter (turn 9a48860b, 25 February 2023) and donated her old car to the shelter she volunteers at (turn 4fe45115, 22 December 2022). John's recorded volunteering is as a mentor for a local school (turn 727e777d, 13 August 2023), so the shelter is the shared type only if John's shelter involvement is counted — the record shows Maria at the shelter, not John. |
| `conv-41:67` | 4 | 修复 | D1:12 | 0.0%／100.0% | The record doesn't say. John shared the photo on 17 December 2022, describing it as "a school last year, after they got the funding," and the image caption shows "a group of men working on a building" — suggesting construction or renovation work. Maria then asked, "How did the extra funding help with building the school?" but no answer from John is recorded, so the specific impact of the funding is unavailable. | The extra funding enabled needed repairs and renovations, making the learning environment safer and more modern for students (John, turn 3c99227e / fbd07e67, recorded 11:01 am on 17 December, 2022). |
| `conv-41:45` | 3 | 修复 | D24:3、D7:2 | 0.0%／0.0% | No recorded basis — the records don't say whether John would consider moving to another country. What's on file points the other way: he's focused on "improving my old area, West County" and on chatting with local leaders and organizations to gather ideas for his next move (recorded 17 December, 2022). So the answer is unavailable; a grounded inference is that his stated plans are local, not international. | No clear basis in the record. John's stated motivations point the other way: he feels "drawn to serving my country in this way" (6 March, 2023) and wants to improve "my old area, West County," plus he's considering a rescue dog and local political outreach — all locally anchored. Nothing records an interest in emigrating, so this is unavailable rather than a firm no. |
| `conv-41:41` | 3 | 修复 | D22:15 | 0.0%／0.0% | The record doesn't say where John lives, so whether he's close to a beach or mountains is unavailable.  What is recorded: John has beach memories — a family beach photo shared on 25 May 2023 ("Here's a pic of my fam at the beach") and a California vacation with "a gorgeous sunset and an awesome night strolling the shore" (16 June 2023) — and he enjoys outdoor family time like hikes and picnics. Those suggest he'd likely welcome either, but they don't establish proximity. | **Likely the beach — but the record only supports proximity to the ocean, not the mountains.**  - John shared "a pic of my fam at the beach" — a photo of a couple walking into the ocean at sunset (turn 81996856, 25 May 2023), which suggests easy beach access. - Mountains appear only as a trip destination, not home terrain: Maria asks about a "mountaineering trip" and whether he "reach[ed] the summit" (turn a66cbccc, 12 June 2023), and John's photo shows him "sitting on a mountain with a view of a lake" (turn c60bbf1d, 4 May 2023) — consistent with travel rather than residence. - His stated outdoor preferences are general: "hikes, hanging out at the park, having picnics" (archived memory, 13 August 2023).  No record states where John lives, so "close to a beach" is an inference from the family beach photo, not a confirmed fact. |
| `conv-26:142` | 4 | 回归 | D17:25 | 0.0%／0.0% | They describe it as a shared, mutually supportive journey. Melanie (9 June 2023): "Thanks, Caroline, for letting me join your journey. I'm so proud to be part of the difference you're making. Let's keep motivating and helping each other out as we journey through life." Caroline (15 July 2023): "Really glad to have you as a friend to share my journey." Melanie again (13 October 2023): "Life's about learning and exploring. Glad we can be on this trip together."  So the record frames it as friendship, mutual encouragement, and learning side by side — not a romantic partnership. | They describe it as a shared journey of mutual support and encouragement: Melanie says she's proud to be part of Caroline's journey and suggests they "keep motivating and helping each other out as we journey through life" (turn d8057ac7, 9 June 2023). Both also call each other valued, supportive friends (turns 525bb003 and 5ecc19c0, 15 July and 17 August 2023; turn affd9821, 17 August 2023). |
| `conv-26:37` | 1 | 回归 | D8:6; D9:17 | 0.0%／0.0% | Melanie's most recent recorded painting is a sunset with a pink sky, done the week before 13 October 2023 — she said it was "inspired by the sunsets. The colors make me feel calm," and that she wanted "peaceful blue streaks to show tranquility" (turn 27d6eec4, turn 0e6dd264).  Earlier recorded works: a sunflower painting on canvas (25 August 2023), a horse painted on a wooden wall (23 August 2023), and an abstract painting on a blue background (shared 13 October 2023). | Melanie recently painted a horse, on a wooden wall (recorded 23 August, 2023). She also shared a sunflower painting on canvas in late August 2023, and an abstract painting on a blue background (October 2023). |
| `conv-41:51` | 2 | 回归 | D27:4 | 100.0%／100.0% | Maria said on 3 August 2023 that she started volunteering at the shelter "about a year ago" — so roughly mid-2023, around August 2022. She began after seeing a family struggling on the streets, which made her want to help. | <｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="get_task_history"> <｜｜DSML｜｜ parameter name="slot_key" string="true">maria_shelter_volunteering</｜｜DSML｜｜ parameter> <｜｜DSML｜｜ parameter name="include_sources" string="false">true</｜｜DSML｜｜ parameter> </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls> |
| `conv-41:6` | 1 | 回归 | D4:1、D2:1、D19:1、D14:10 | 50.0%／50.0% | Maria has made friends in a few settings:  - **At church** — she joined a nearby church on 5 May 2023 to feel closer to a community and her faith, and she regularly does things with church friends (camping in June 2023, community work in August 2023, hiking and a picnic in July 2023). - **Through volunteering** — on 9 January 2023 she told John she had become friends with a fellow volunteer: "I'm now friends with one of my fellow volunteers! We both love helping others." - **At the gym** — she mentioned having dinner with "some friends from the gym" on 7 July 2023.  Given how much she values quality connections, continuing to build friendships through church and volunteering seems like the most natural fit for her. | Maria has made friends at her church (she joined a nearby church on 5 May 2023 and later had a picnic and went hiking with church friends) and among her fellow volunteers (she became friends with one in January 2023). She also mentions friends from the gym (7 July 2023). |
| `conv-41:17` | 3 | 回归 | D9:6 | 100.0%／0.0% | The record doesn't say what field John's degree is in. It only confirms he completed a university degree (graduating the week before 2 April 2023) — Maria congratulated him: "Congrats on finishing your degree, John!" (turn 32729818), and John shared a photo of "a certificate of completion of a university degree" (turn b0145b4f).  The closest hint is John's own remark on 2 April 2023: "I'm considering going into policymaking because of my degree and my passion for making a positive impact" (turn 8673d48f) — suggesting a degree relevant to policy or public affairs, but that's an inference, not a recorded fact. | **Likely mechanical engineering** (or a closely related mechanical/hardware field).  Grounded basis: John shared a certificate of completion of a university degree on 2 April 2023 (turn b0145b4f), and later said he may have found a job at a tech company that "needs my mechanical skills for their hardware team" (turn 4d1d5961, 5 August 2023). The specific degree title isn't recorded, so this is an inference from his stated skills, not a confirmed fact. |

## 相对 v4.5-iter3 的修复与回归

双方有 Judge 判定的 100 题中，修复 7 题，回归 3 题，净变化 +4 题。

| 题号 | Cat | 变化 | 证据编号 | 注入命中 v4.5-iter3／v4.5.1 | v4.5-iter3 回答 | v4.5.1 回答 |
| --- | ---: | --- | --- | ---: | --- | --- |
| `conv-26:88` | 4 | 修复 | D2:14 | 100.0%／100.0% | Caroline is excited about passing the adoption agency interviews, which she described as "a big move towards my goal of having a family" (turn 73b92614, 22 Oct 2023). She also frames adoption as "a way of giving back and showing love and acceptance" (turn 484d92ed). | Caroline is excited about passing the adoption agency interviews (as she told Melanie on 22 October, 2023) and about moving toward her goal of having a family. She has also said adoption is a way of giving back and showing love and acceptance. |
| `conv-26:140` | 4 | 修复 | D17:19 | 100.0%／100.0% | The record doesn't say what the posters at the poetry reading said. The only related evidence is Caroline's mention of attending a poetry reading "last Fri" (relative to 13 October 2023, so 6 October 2023) and a transgender poetry reading where people shared their stories (turn f1aaaece-257a-4662-842e-7cefad0d22f5); the shared image caption there describes a sign reading "trans lives matter," but it isn't identified as a poster at the reading. | The record doesn't say what the posters at the poetry reading said. Caroline described the event (13 October 2023 session) as a transgender poetry reading — a safe, empowering space for self-expression — and shared an image caption of a sign reading "trans lives matter" (turn f1aaaece). That caption is the only sign text recorded, and it isn't tied to a poster at the reading itself, so the posters' wording is unavailable. |
| `conv-26:30` | 3 | 修复 | — | —／— | Yes. Melanie is a supportive ally rather than a member herself: she praises Caroline's transgender journey and LGBTQ advocacy (turn 8c87b3ab, 9 June 2023) and backs her work giving voice to the trans community (turn 780361ab). The record shows no statement that Melanie identifies as LGBTQ, so "ally" is the grounded characterization. | Yes. Melanie is recorded as a supportive ally of Caroline, who is transgender, and she speaks of "our group, 'Connected LGBTQ Activists'" — though that line is Caroline's (turn 21d543b9, 20 July 2023). Melanie's own recorded words express pride and support for Caroline's trans advocacy (turn 8c87b3ab, 9 June 2023) and interest in Caroline's transition story (turn b3ca2c73, 25 August 2023), but no record states Melanie's own LGBTQ identity. So: a strong ally, with membership itself not explicitly confirmed. |
| `conv-26:76` | 1 | 修复 | D18:17 | 100.0%／100.0% | The record doesn't give a hike date after the roadtrip. The only hike Melanie mentions is the June 2023 camping trip (turn 73f2b88f), which predates the roadtrip weekend described on 20 October 2023 (turn d07320db). The 17 August hike was Caroline's, not Melanie's (turn a668827c). | The day before that conversation — so 19 October 2023. Melanie said: "Yup, we just did it yesterday! The kids loved it and it was a nice way to relax after the road trip." (turn 1ab8b934, recorded 6:55 pm on 20 October, 2023). |
| `conv-41:39` | 3 | 修复 | D21:3 | 100.0%／100.0% | The record gives the accident date as 2 July 2023 (the day before the 3 July 2023 session), but it doesn't tie it to any US holiday. So the holiday is unavailable — the nearest holiday, Independence Day (4 July), is only an inference, not a recorded fact. | Maria's car accident was on 2 July 2023 — just before Independence Day (4 July). |
| `conv-41:35` | 1 | 修复 | D19:23、D18:3 | 100.0%／100.0% | **Recorded:** Spain (solo trip, 2022) and Florida (family vacation, shared in the 16 June 2023 session, turn_id 42669262). Spain is a country, not a state, so the only U.S. state on record is **Florida**.  **Gap:** No other states are mentioned in the available records. | **Florida and Oregon** (plus a solo trip to **Spain** in 2022, which is a country, not a state).  - **Florida** — Maria shared a sunset photo from a family vacation there (turn 42669262, 16 June 2023). - **Oregon** — a family road trip when she was younger (turn a66cbccc, 12 June 2023).  No other U.S. states are recorded. |
| `conv-41:41` | 3 | 修复 | D22:15 | 0.0%／0.0% | The record doesn't say where John lives or how close he is to a beach or mountains. He mentions beach photos and a past California beach vacation (turn_id cb814c1a-4ac6-4972-bdc5-caf2155b5fd0), and he asked Maria about camping and mountain climbing (turn_id 45af8a02-8cfb-4282-8ff9-058acfe012c2), but neither shows proximity. So this is unavailable. | **Likely the beach — but the record only supports proximity to the ocean, not the mountains.**  - John shared "a pic of my fam at the beach" — a photo of a couple walking into the ocean at sunset (turn 81996856, 25 May 2023), which suggests easy beach access. - Mountains appear only as a trip destination, not home terrain: Maria asks about a "mountaineering trip" and whether he "reach[ed] the summit" (turn a66cbccc, 12 June 2023), and John's photo shows him "sitting on a mountain with a view of a lake" (turn c60bbf1d, 4 May 2023) — consistent with travel rather than residence. - His stated outdoor preferences are general: "hikes, hanging out at the park, having picnics" (archived memory, 13 August 2023).  No record states where John lives, so "close to a beach" is an inference from the family beach photo, not a confirmed fact. |
| `conv-26:2` | 3 | 回归 | D1:9、D1:11 | 50.0%／50.0% | Counseling and mental health — Caroline said she's "still thinking that counseling and mental health is the way to go" to use her story to help others (turn ee9b29da, 3 July 2023), and as of 12 July 2023 she was still looking into counseling/mental health jobs (turn 2e9d5114). Her stated plan is to "continue my edu and check out career options," so the record supports counseling/mental health as the likely field, but no specific major or program is recorded. | Counseling and mental health — Caroline said she's "still thinking that counseling and mental health is the way to go" (turn ee9b29da, recorded 1:36 pm on 3 July, 2023) and was still looking into counseling/mental health jobs as of 12 July, 2023 (turn 2e9d5114). Her stated aim of helping people "have someone to talk to" fits that path. |
| `conv-41:47` | 1 | 回归 | D25:17、D25:13、D10:1、D1:4 | 75.0%／75.0% | John has done weight training and kickboxing; his studio also offers yoga and circuit training (turn e80acd22, 17 Dec 2022; archived memory from 22 Jul 2023). | John has done weight training (recorded 22 July, 2023), kickboxing (17 December, 2022), and taekwondo (22 December, 2022). His studio also offers yoga, kickboxing, and circuit training, and he mentioned trying different workout regimes and being interested in rock climbing (16 June, 2023). |
| `conv-41:51` | 2 | 回归 | D27:4 | 100.0%／100.0% | Maria started volunteering at the shelter about a year before 3 August 2023 — so roughly mid-2022 — after seeing a family struggling on the streets. | <｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="get_task_history"> <｜｜DSML｜｜ parameter name="slot_key" string="true">maria_shelter_volunteering</｜｜DSML｜｜ parameter> <｜｜DSML｜｜ parameter name="include_sources" string="false">true</｜｜DSML｜｜ parameter> </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls> |

## 现存错题

| 题号 | Cat | 相对 v4.4 | 归因 | 缺失或截断证据 | 参考 | v4.5.1 回答 |
| --- | ---: | --- | --- | --- | --- | --- |
| `conv-26:142` | 4 | 回归 | 可观测联合候选缺少部分或全部标注来源 | D17:25 (channel_limit) | An ongoing adventure of learning and growing. | They describe it as a shared journey of mutual support and encouragement: Melanie says she's proud to be part of Caroline's journey and suggests they "keep motivating and helping each other out as we journey through life" (turn d8057ac7, 9 June 2023). Both also call each other valued, supportive friends (turns 525bb003 and 5ecc19c0, 15 July and 17 August 2023; turn affd9821, 17 August 2023). |
| `conv-26:69` | 3 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D16:18、D13:16、D7:4 (channel_limit) | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring, dedicated, and supportive. In the 25 May 2023 session, Melanie told Caroline, “You have such a caring heart” (turn_id d60aec08-9982-4462-a219-2bdb8624cf30), and on 27 June 2023 she called Caroline’s work “impressive” and “inspiring” for her dedication to helping others (turn_id 804bea36-11ec-4df2-812d-a03970df414c). |
| `conv-26:66` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D16:4 (channel_limit) | Roast marshmallows, tell stories | Melanie explores nature and enjoys the view from the top on family hikes (turn 73f2b88f-ea38-4774-942d-0223770fba76). |
| `conv-26:24` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D5:4 (channel_limit) | Running, pottery | Melanie destresses by running — she said she's been running farther to de-stress, which has been great for her headspace (turn 02c0aa10, 12 July 2023). She also mentioned running, reading, or playing her violin as daily me-time (turn 47acb159, 25 May 2023). |
| `conv-26:85` | 4 | 旧错 | 全部标注来源已进入上下文，来源统计未区分摘要和逐字原话。本次回答仍被 Judge 判错 | — | researching adoption agencies | Caroline's summer plan on record is a family outing or something special for just the two of them — a chance to catch up and explore nature (turn 910fee9e, 17 August 2023). That's the only summer-specific plan recorded for her; no other summer details are available. |
| `conv-26:61` | 1 | 旧错 | 部分或全部标注原话未进入上下文 | D11:3 (retrieval_limit) | Summer Sounds, Matt Patterson | Melanie has mentioned seeing the band **"Summer Sounds"** — she described them playing an awesome pop song that got everyone dancing and singing (turn 264545af, recorded 28 August 2023). She also said she loves live music (memory `melanie_live_music_love`).  No other specific artists or bands she's seen are recorded. |
| `conv-41:37` | 1 | 无 v4.4 判分 | 可观测联合候选缺少部分或全部标注来源 | D15:1 (channel_limit)、D15:11 (deduped_source, retrieval_limit) | Petition, march, party, visiting veterans hospital, 5K charity run | John has participated in:  - **A veterans' rights march** — he described it as "awesome" and said it reminded him of veterans' sacrifices (turn 8592ac28, recorded 3 July 2023). - **A 5K charity run** he set up in his neighborhood to help veterans and their families, which raised funds (turn 17532452, recorded 9 August 2023).  He also **visited a veteran's hospital** the week before 17 July 2023, meeting people there and feeling moved to give back — a visit rather than an organized event, but part of the same involvement. |
| `conv-41:47` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D10:1 | Weight training, Circuit training, Kickboxing, yoga | John has done weight training (recorded 22 July, 2023), kickboxing (17 December, 2022), and taekwondo (22 December, 2022). His studio also offers yoga, kickboxing, and circuit training, and he mentioned trying different workout regimes and being interested in rock climbing (16 June, 2023). |
| `conv-41:51` | 2 | 回归 | 最终回答输出了 DSML 工具调用标记，未产出所问答案 | — | Around August 2022 | <｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="get_task_history"> <｜｜DSML｜｜ parameter name="slot_key" string="true">maria_shelter_volunteering</｜｜DSML｜｜ parameter> <｜｜DSML｜｜ parameter name="include_sources" string="false">true</｜｜DSML｜｜ parameter> </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls> |
| `conv-41:50` | 3 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D26:6 (l0_slot_cap)、D2:14、D3:5、D4:6 | Selfless, family-oriented, passionate, rational | John is described in the records as:  - **Family-oriented**: he has a wife and kids, and values that "even when times are hard, they always have my back." - **Ambitious**: sees his current role as "a stepping stone for bigger things"; he works as an assistant manager (as of 16 June, 2023). - **Values-driven**: stands up for what he believes in, respects the military and wants to show support for veterans, and says helping those in need is important to him. - **Growth-minded**: "We've got the right attitude to take on the harder things in life." - **Balanced/organized**: wants to organize his time, be there for the important things, and find "that balance and make those moments count." - **Physically active**: has done weight training, which he calls "challenging but peaceful, kinda like yoga." - **Reflective about loss**: spoke warmly of a deceased family member who "taught us a lot about love and loyalty" (3 June, 2023).  In short: a family-first, ambitious, principled, and balance-seeking person. |
| `conv-41:28` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D15:3 (inactive_superseded_guard)、D12:5 (l0_slot_cap)、D9:8、D1:8 (inactive_superseded_guard) | Veterans, schools, infrastructure | John's recorded passions:  - **Veterans** — "I'm really passionate about making sure veterans are supported and valued in our community" (turn b36e6452, 20 May 2023); also "I've always had a great respect for our military and wanted to show my support" (3 July 2023). - **Using tech for good** in his community (18 April 2023). - **Helping those in need** (3 July 2023). - **Volunteering generally** — he cares about it and wants a shortlist of organizations matching his beliefs to contact for more info.  Grounded inference: veterans' support is his strongest and most repeated commitment, so it's the best anchor for any list of causes to pursue. |
| `conv-41:6` | 1 | 回归 | 可观测联合候选缺少部分或全部标注来源 | D2:1、D19:1 (l0_slot_cap) | homeless shelter, gym, church | Maria has made friends at her church (she joined a nearby church on 5 May 2023 and later had a picnic and went hiking with church friends) and among her fellow volunteers (she became friends with one in January 2023). She also mentions friends from the gym (7 July 2023). |
| `conv-41:17` | 3 | 回归 | 可观测联合候选缺少部分或全部标注来源 | D9:6 (inactive_superseded_guard) | Political science, Public administration, Public affairs | **Likely mechanical engineering** (or a closely related mechanical/hardware field).  Grounded basis: John shared a certificate of completion of a university degree on 2 April 2023 (turn b0145b4f), and later said he may have found a job at a tech company that "needs my mechanical skills for their hardware team" (turn 4d1d5961, 5 August 2023). The specific degree title isn't recorded, so this is an inference from his stated skills, not a confirmed fact. |

### 参考答案争议

这些题计入冻结 Judge 正确率。来源列列出所用的冻结复核版本。

| 题号 | 既有复核来源 | 标注或相关原话 | 争议说明 | 本轮回答 |
| --- | --- | --- | --- | --- |
| `conv-26:2` | v4.4 | D1:9、D1:11 | D1:9 仅说明继续读书，D1:11 与已注入的 D5:3 均只支持咨询及心理健康方向。回答给出该方向，参考额外指定心理学和咨询认证，两处官方标注原话均未写出这两个具体项目 | Counseling and mental health — Caroline said she's "still thinking that counseling and mental health is the way to go" (turn ee9b29da, recorded 1:36 pm on 3 July, 2023) and was still looking into counseling/mental health jobs as of 12 July, 2023 (turn 2e9d5114). Her stated aim of helping people "have someone to talk to" fits that path. |
| `conv-26:59` | v4.5-iter3 | D12:1、D14:19 | 两条标注证据均完整注入。为教堂制作彩窗及与宗教保守人士发生冲突可支持不同解读，无法唯一推出宗教虔诚程度。保留官方判错。 | No clear basis to call Caroline religious. The record shows her discomfort with a group of religious conservatives she met while hiking (turn a668827c, 17 August 2023) and her stained-glass piece made for a local church depicting her journey as a transgender woman (turn a94f8755, 25 August 2023) — that's church-related art, not a stated faith. Her recorded values center on LGBTQ acceptance, equality and community rather than religion. So: not established as religious; at most, she has a connection to a church through her artwork. |
| `conv-26:37` | v4.5-iter3 | D8:6、D9:17、D13:10、D17:16 | 冻结清单把 D8:6 与 D9:17 合写成一个证据字段，未改变官方计分。七月 D8:6 图注确实是日落，但其原话被非活跃保护过滤；D9:17 排到装配后被预算裁。回答采用了八月至十月更晚的画作，未限定时间的 recently 与只接受七月日落之间存在参考歧义。 | Melanie recently painted a horse, on a wooden wall (recorded 23 August, 2023). She also shared a sunflower painting on canvas in late August 2023, and an abstract painting on a blue background (October 2023). |
| `conv-41:8` | v4.5-iter3 | D5:5 | 标注原话只说自己的孩子资源相对充足，无法确定家庭财富层级。回答引用额外的修车开支给钱包造成压力的原话，保留了整体财务状况未知的范围。保留官方判错。 | John's finances appear strained but not destitute. On 10 April 2023 he told Maria his car broke down the previous Friday on the way to work, and that fixing it was "putting a strain on my wallet" — though he was "staying positive & looking for a solution" (turn 8c835d3f). That's the only concrete financial record; no income, savings, or debt figures are available. |
| `conv-41:64` | v4.5-iter3 | D32:14、D5:8、D11:10、D27:4 | 四条标注均未注入，三条相关整理记忆在 L0 槽位上限处被裁。原话显示 Maria 在收容所志愿服务、做前台及演讲，支持收容所协调工作的可能性，但没有给出明确职业计划或唯一的咨询师推断。 | The record doesn't say what job Maria might pursue. It only shows her volunteering at a shelter and helping with a fundraiser (e.g., turn_id 465c0467-5ba1-4648-8fea-455a1f3a68c4), so any specific future job would be speculation. |

## v4.6 Episode 与多值候选

候选依据为本轮逐题 trace、标注原话和注明出处的旧版人工复核。逐题评测结果保留完整事件记录。

| 题号 | 候选方向 | 来源编号 | 可追溯观察 |
| --- | --- | --- | --- |
| `conv-26:66` | 跨会话多值聚合候选 | D10:12、D16:4 | 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D16:4 (turn_channel/channel_limit) · 未完整注入 D16:4 |
| `conv-26:24` | 跨会话多值聚合候选 | D5:4、D7:22 | 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D5:4 (turn_channel/channel_limit) · 未完整注入 D5:4 |
| `conv-26:85` | Episode 候选 | D2:7、D2:8 | 标注原话存在有锚点的邻轮或回指记录，适合对照整段事件上下文 · D2:8 (adjacent_turn/observed，锚点 D2:7) · D2:8 (adjacent_assembly/selected，锚点 D2:7) |
| `conv-26:61` | 跨会话多值聚合候选 | D11:3、D15:16 | 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D11:3 (shortlist/retrieval_limit) · 未完整注入 D11:3 |
| `conv-41:37` | 跨会话多值聚合候选 | D15:1、D15:11、D21:22、D24:1、D29:4 | 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D15:1 (turn_channel/channel_limit) · D15:11 (reranked_pool/deduped_source) · D15:11 (shortlist/retrieval_limit) · 未完整注入 D15:1、D15:11 |
| `conv-41:47` | Episode 候选、跨会话多值聚合候选 | D10:1、D1:4、D1:5、D25:13、D25:17 | 标注原话存在有锚点的邻轮或回指记录，适合对照整段事件上下文 · 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D1:4 (adjacent_turn/observed，锚点 D1:5) · D1:4 (adjacent_assembly/selected，锚点 D1:5) · 未完整注入 D10:1 |
| `conv-41:50` | 多值槽位待复核候选 | D26:6、D2:14、D3:5、D4:6 | 旧版人工复核曾记录可共存信息线索，本次尚无对应守卫轨迹。四条标注原话均未注入。D2:14 的家庭重要性所在槽位，早期三个版本强调家庭时间或支持，活跃版本只保留户外活动偏好。这些信息可兼容，存在实际替换。其余救援、志愿服务和冷静求助证据还需跨会话召回。 · D26:6 (assembly/l0_slot_cap) · 未完整注入 D26:6、D2:14、D3:5、D4:6 · 权威库副本的 john_family_time_preference v1–v4 和逐题 trace |
| `conv-41:28` | 跨会话多值聚合候选 | D12:5、D15:3、D1:8、D9:8 | 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D12:5 (assembly/l0_slot_cap) · D15:3 (turn_eligibility/inactive_superseded_guard) · D15:3 (graph_eligibility/inactive_superseded_guard) · D1:8 (turn_eligibility/inactive_superseded_guard) · D1:8 (graph_eligibility/inactive_superseded_guard) · 未完整注入 D12:5、D15:3、D1:8、D9:8 |
| `conv-41:6` | 跨会话多值聚合候选 | D14:10、D19:1、D2:1、D4:1 | 证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回 · D19:1 (assembly/l0_slot_cap) · 未完整注入 D19:1、D2:1 |
| `conv-41:17` | 多值槽位合并候选 | D9:2、D9:6 | 旧版人工复核的可共存信息线索，与本次旧值守卫轨迹对应。D9:6 把学位与从事政策制定的意向联系起来，但不写明具体专业。该原话对应的政治目标旧版本由兼容的社区参与目标替换，并按当前态安全规则正确地不再回流。v4.6 可将已学领域线索和当前政治目标保留为不同兼容值，不能将推断当成已确认专业。 · D9:6 (turn_eligibility/omitted/inactive_superseded_guard) · D9:6 (graph_eligibility/omitted/inactive_superseded_guard) · D9:6 (turn_eligibility/inactive_superseded_guard) · D9:6 (graph_eligibility/inactive_superseded_guard) · 未完整注入 D9:6 · 权威库副本的 john_political_goal v2/v3、turn_eligibility 和 graph_eligibility 的保护记录 |

## 分路由实报账单与保护核验

| 路由 | 请求 | 有回执 | 实报 Token |
| --- | ---: | ---: | ---: |
| Chat | 106 | 106 | 186,985 |
| 整理 | 0 | 0 | 0 |
| Judge | 100 | 100 | 17,419 |
| Embedding | 100 | 100 | 1,121 |
| Rerank | 99 | 99 | 295,681 |

| 路由 | 阶段 1 实报 Token | 阶段 2 新增实报 Token |
| --- | ---: | ---: |
| Chat | 36,684 | 150,301 |
| 整理 | 0 | 0 |
| Judge | 3,225 | 14,194 |
| Embedding | 207 | 914 |
| Rerank | 59,586 | 236,095 |

DeepSeek 累计实报 **204,404 Token**，累计已用与保留额度 **204,404/240,000 Token**，发送前最高保留占用 219,377 Token。新增原话向量重建 0 次。

原始保护资产 SHA-256 匹配 **187/187**，增补历史产物及状态匹配 **155/155**。清单 SHA-256 `82d81a12f3c4aad7cddf02a8b6cc2e70b05c145ea1647a040a93d664e8ee764b`。
保护资产合计 SHA-256 匹配 **342/342**。
生产源码与续跑前的 SHA-256 核验匹配 **44/44**。源码快照 SHA-256 `18786b993bd8da9e79931a66207a569ee779e7013d658b0c14b2e937c7c91653`。

[逐题评测结果](v4_5_1_locomo100_results.json) · [金丝雀冻结清单](v4_5_1_locomo100_canary_manifest.json) · [阶段 0 回执](v4_5_1_locomo100_stage0.json) · [冻结 v4.5-iter3](v4_5_locomo100_results.json) · [冻结 v4.4 与对照](v4_4_locomo100_results.json)
