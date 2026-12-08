# MemWeave v4.7 Phase 1 · Grounded Entity Dossiers LoCoMo-100 全量验证报告

状态：**complete**（在线判分 **100/100**）。配置：复用 v4.6 权威库（零原话重嵌、零原子记忆重跑），增量构建 Grounded Entity Dossiers（单份上限 `<= 180 Token`，在线条件注入上限单份 `200 Token` / 双人对比 `260 Token`，`enable_entity_dossiers=True`，`enable_entity_graph=True`，`enable_temporal_index=True`，`enable_episode_index=False`，`enable_query_expansion=False`）。

## 一、验收门禁汇总

| 门禁项 | 结果 |
| --- | --- |
| all_100_judge_ge_89 | PASS |
| conv41_holdout_ge_42 | PASS |
| cat2_preserved_20_20 | PASS |
| cat5_preserved_21_21 | PASS |
| mean_chat_tokens_le_1800 | PASS |
| ttft_p95_le_3200ms | PASS |
| deepseek_within_budget | PASS |
| zero_obsolete_leaks | PASS |
| zero_raw_turn_reembed | PASS |
| zero_unresolved_requests | PASS |
| protected_sha256_complete | PASS |

总门禁判定：**全部通过 (PASSED)**。

## 二、全量 100 题与分口径核心对比

### 2.1 全部 100 题（召回列按公共证据交集 75 题统计）

| 策略 | 完成 | Judge 及 Wilson 95% CI | 注入命中 (75) | R@5 (75) | 精排前 R@26 (75) | Chat 均题 / 总 Token | 装配 P50/P95 ms | TTFT P50/P95 ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.7 | 100/100 | 90/100 (90.0%, 82.6%–94.5%) | 72.2% (75) | 62.6% (75) | 63.7% (75) | 1,687.6 / 168,763 | 521.3 / 756.9 (100) | 1,483.0 / 2,380.7 (100) |
| MemWeave v4.6 | 100/100 | 83/100 (83.0%, 74.5%–89.1%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,607.5 / 160,752 | 479.1 / 876.7 (100) | 1,237.7 / 2,829.9 (100) |
| MemWeave v4.5.1 | 100/100 | 82/100 (82.0%, 73.3%–88.3%) | 72.3% (75) | 64.2% (75) | 66.7% (75) | 1,869.8 / 186,985 | 610.6 / 779.8 (100) | 1,717.8 / 3,645.0 (100) |
| MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 57.1% (75) | 57.1% (75) | — | 471.6 / 47,155 | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 9.7% (75) | 0.3% (75) | — | 2,711.6 / 268,444 | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 98.7% (75) | — | — | 3,347.9 / 334,790 | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |

### 2.2 未测 86 题 / 分语料（`conv-26` vs `conv-41` 留出） / 可回答 79 题 / Cat 5 拒答 21 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 86 题 | MemWeave v4.7 | 86/86 | 78/86 (90.7%, 82.7%–95.2%) | 1,679.6 / 144,444 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,609.0 / 138,370 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,874.4 / 161,199 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 3,196.2 / 274,877 |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 474.0 / 40,761 |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 2,710.8 / 230,422 |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 3,378.9 / 290,582 |
| conv-26 先导 50 题 | MemWeave v4.7 | 50/50 | 45/50 (90.0%, 78.6%–95.7%) | 1,687.3 / 84,363 |
| conv-26 先导 50 题 | MemWeave v4.6 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,608.9 / 80,447 |
| conv-26 先导 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,840.0 / 91,998 |
| conv-26 先导 50 题 | MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 3,121.2 / 152,937 |
| conv-26 先导 50 题 | Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 477.4 / 23,871 |
| conv-26 先导 50 题 | Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 2,695.9 / 132,098 |
| conv-26 先导 50 题 | Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 2,683.4 / 134,170 |
| conv-41 留出 50 题 | MemWeave v4.7 | 50/50 | 45/50 (90.0%, 78.6%–95.7%) | 1,688.0 / 84,400 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 39/50 (78.0%, 64.8%–87.2%) | 1,606.1 / 80,305 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,899.7 / 94,987 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 40/49 (81.6%, 68.6%–90.0%) | 3,254.8 / 159,486 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33/50 (66.0%, 52.2%–77.6%) | 465.7 / 23,284 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15/50 (30.0%, 19.1%–43.8%) | 2,726.9 / 136,346 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 4,012.4 / 200,620 |
| 可回答 79 题 | MemWeave v4.7 | 79/79 | 69/79 (87.3%, 78.2%–93.0%) | 1,665.0 / 131,538 |
| 可回答 79 题 | MemWeave v4.6 | 79/79 | 62/79 (78.5%, 68.2%–86.1%) | 1,580.5 / 124,860 |
| 可回答 79 题 | MemWeave v4.5.1 | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 1,906.3 / 150,595 |
| 可回答 79 题 | MemWeave v4.4 | 77/79 | 58/77 (75.3%, 64.6%–83.6%) | 3,358.1 / 258,576 |
| 可回答 79 题 | Naive-RAG | 79/79 | 51/79 (64.6%, 53.6%–74.2%) | 467.7 / 36,952 |
| 可回答 79 题 | Recent-Truncate | 79/79 | 16/79 (20.3%, 12.9%–30.4%) | 2,713.0 / 214,329 |
| 可回答 79 题 | Full-Context | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 3,339.7 / 263,834 |
| Cat 5 拒答 21 题 | MemWeave v4.7 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,772.6 / 37,225 |
| Cat 5 拒答 21 题 | MemWeave v4.6 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,709.1 / 35,892 |
| Cat 5 拒答 21 题 | MemWeave v4.5.1 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,732.9 / 36,390 |
| Cat 5 拒答 21 题 | MemWeave v4.4 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 2,564.1 / 53,847 |
| Cat 5 拒答 21 题 | Naive-RAG | 21/21 | 19/21 (90.5%, 71.1%–97.3%) | 485.9 / 10,203 |
| Cat 5 拒答 21 题 | Recent-Truncate | 20/21 | 19/20 (95.0%, 76.4%–99.1%) | 2,705.8 / 54,115 |
| Cat 5 拒答 21 题 | Full-Context | 21/21 | 20/21 (95.2%, 77.3%–99.2%) | 3,378.9 / 70,956 |

### 2.3 五类题型（全量 100 题）

| 题型 | 题数 | MemWeave v4.7 | MemWeave v4.6 | MemWeave v4.5.1 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 21 | 19/21 (90.5%) | 14/21 (66.7%) | 13/21 (61.9%) | 12/20 (60.0%) | 5/21 (23.8%) | 2/21 (9.5%) | 15/21 (71.4%) |
| Cat 2 时态 | 20 | 20/20 (100.0%) | 20/20 (100.0%) | 19/20 (95.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 3/20 (15.0%) | 18/20 (90.0%) |
| Cat 3 推理 | 18 | 12/18 (66.7%) | 11/18 (61.1%) | 11/18 (61.1%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 20 | 18/20 (90.0%) | 17/20 (85.0%) | 18/20 (90.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 21 | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

### 2.4 同题配对与 McNemar 精确双侧检验（v4.7 vs 各基线）

| 口径 | v4.7 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 100 题 | MemWeave v4.6 | 100/100 | 78 | 12–5 | 5 | +7.0pp | 0.143463 |
| 全量 100 题 | MemWeave v4.5.1 | 100/100 | 79 | 11–3 | 7 | +8.0pp | 0.057373 |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 76 | 12–3 | 7 | +9.2pp | 0.0351562 |
| 全量 100 题 | Naive-RAG | 100/100 | 67 | 23–3 | 7 | +20.0pp | 8.79765e-05 |
| 全量 100 题 | Recent-Truncate | 99/100 | 32 | 57–3 | 7 | +54.5pp | 6.25385e-14 |
| 全量 100 题 | Full-Context | 100/100 | 78 | 12–3 | 7 | +9.0pp | 0.0351562 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 69 | 9–5 | 3 | +4.7pp | 0.42395 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 71 | 7–3 | 5 | +4.7pp | 0.34375 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 68 | 10–3 | 5 | +8.1pp | 0.0922852 |
| 未测 86 题 | Naive-RAG | 86/86 | 61 | 17–3 | 5 | +16.3pp | 0.00257683 |
| 未测 86 题 | Recent-Truncate | 85/86 | 27 | 50–3 | 5 | +55.3pp | 5.51958e-12 |
| 未测 86 题 | Full-Context | 86/86 | 69 | 9–3 | 5 | +7.0pp | 0.145996 |
| conv-26 50 题 | MemWeave v4.6 | 50/50 | 42 | 3–2 | 3 | +2.0pp | 1 |
| conv-26 50 题 | MemWeave v4.5.1 | 50/50 | 40 | 5–1 | 4 | +8.0pp | 0.21875 |
| conv-26 50 题 | MemWeave v4.4 | 49/50 | 37 | 7–2 | 3 | +10.2pp | 0.179688 |
| conv-26 50 题 | Naive-RAG | 50/50 | 34 | 11–3 | 2 | +16.0pp | 0.057373 |
| conv-26 50 题 | Recent-Truncate | 49/50 | 18 | 26–2 | 3 | +49.0pp | 3.03239e-06 |
| conv-26 50 题 | Full-Context | 50/50 | 42 | 3–2 | 3 | +2.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 36 | 9–3 | 2 | +12.0pp | 0.145996 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 39 | 6–2 | 3 | +8.0pp | 0.289062 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 39 | 5–1 | 4 | +8.2pp | 0.21875 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33 | 12–0 | 5 | +24.0pp | 0.000488281 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 14 | 31–1 | 4 | +60.0pp | 1.53668e-08 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 36 | 9–1 | 4 | +16.0pp | 0.0214844 |

### 2.5 同题 Chat 成本对比（100 题匹配）

| 对照策略 | 同题数 | 对照均题 Token | v4.7 均题 Token | 成本降幅 |
| --- | ---: | ---: | ---: | ---: |
| MemWeave v4.6 | 100 | 1,607.5 | 1,687.6 | -5.0% |
| MemWeave v4.5.1 | 100 | 1,869.8 | 1,687.6 | +9.7% |
| MemWeave v4.4 | 98 | 3,188.0 | 1,686.4 | +47.1% |
| Full-Context | 100 | 3,347.9 | 1,687.6 | +49.6% |

## 三、阶段 A：零重建离线 Entity Dossiers 审计

| 语料 | 核心实体档案 | Token 均值 / 上限 | 中文漂移率 | 溯源校验通过率 | 零重建核验 | 离线 Token |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| conv-26 | 4 (caroline, lgbtq, melanie, oliver) | 172.2 / max 218 (<=180) | 0/4 (0.0%) | 12/12 (100.0%) | turns=True, mems=True, vec_sha=True | 0 |
| conv-41 | 3 (john, maria, max) | 167.0 / max 220 (<=180) | 0/3 (0.0%) | 9/9 (100.0%) | turns=True, mems=True, vec_sha=True | 0 |

在线条件注入统计：触发 **39/100** 题（39.0%），分题型触发 `{'3': 16, '1': 17, '4': 3, '5': 3}`，触发时档案均长 **222.0** Token（最大 **318** Token），失效拦截 **0** 次。

## 四、相对 v4.6 的修复与回归明细（100 题）

| 题号 | 语料 | 题型 | 变化 | 注入档案 | Token v4.6→v4.7 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | ---: | --- |
| conv-26:55 | conv-26 | Cat 1 | 修复 | caroline,melanie | 1670 → 2095 | Sunset scenes — Caroline painted a sunset over the ocean (turn 6caf42cf, 25 Aug 2023), and Melanie painted a sunset pain |
| conv-26:85 | conv-26 | Cat 4 | 修复 | caroline | 1676 → 1921 | Caroline's recorded summer plans (as of mid-2023): she was researching adoption agencies — "it's been a dream to have a |
| conv-26:43 | conv-26 | Cat 1 | 修复 | caroline | 1592 → 1934 | Caroline makes painting and drawing — including self-portraits, abstract work, flowers, and a painting called "Embracing |
| conv-41:37 | conv-41 | Cat 1 | 修复 | john | 1718 → 2005 | John's recorded veterans-related activities:  - **Veterans' rights march** — participated and found it motivating (3 Jul |
| conv-41:47 | conv-41 | Cat 1 | 修复 | john | 1636 → 1938 | John's recorded exercises: kickboxing (17 Dec 2022), taekwondo (22 Dec 2022), yoga — simple stretching and breathing, we |
| conv-41:67 | conv-41 | Cat 4 | 修复 | 未注入 | 1698 → 1287 | The extra funding enabled needed repairs and renovations, making the learning environment safer and more modern for stud |
| conv-41:45 | conv-41 | Cat 3 | 修复 | john | 1551 → 2186 | The record provides no basis for saying John would move abroad. What's recorded points the other way: his life is rooted |
| conv-41:39 | conv-41 | Cat 3 | 修复 | 未注入 | 1582 → 2021 | July 4th (Independence Day) — the accident happened "yesterday" relative to the 3 July 2023 session (turn d85dc8bb), i.e |
| conv-41:35 | conv-41 | Cat 1 | 修复 | maria | 1817 → 1878 | Florida and California (California was John's vacation memory, not Maria's); Maria also took a solo trip to Spain and a |
| conv-41:6 | conv-41 | Cat 1 | 修复 | maria | 1600 → 1841 | Maria has made friends through volunteering (a fellow volunteer, 9 Jan 2023), at church (picnics, hiking, camping, commu |
| conv-41:17 | conv-41 | Cat 3 | 修复 | john | 1805 → 2138 | John's degree field isn't recorded. The only related facts: he graduated last week as of 2 April 2023 (turn 8c9e89f9), a |
| conv-41:90 | conv-41 | Cat 4 | 修复 | 未注入 | 1148 → 1491 | Education reform and infrastructure development. |
| conv-26:142 | conv-26 | Cat 4 | 回归 | melanie,caroline | 1320 → 1556 | Melanie says Caroline has always been there for her and makes life's struggles more bearable, and Caroline says she's re |
| conv-26:88 | conv-26 | Cat 4 | 回归 | 未注入 | 1140 → 1466 | Caroline was excited about passing the adoption agency interviews last Friday (as of the 22 October 2023 session), calli |
| conv-41:23 | conv-41 | Cat 1 | 回归 | maria | 1675 → 1969 | Maria has made peach cobbler (recorded 22 December, 2022, turn ce698cf2-e1c1-4ee1-9b27-4ca2ada1c6c0) and baked cakes (22 |
| conv-41:41 | conv-41 | Cat 3 | 回归 | 未注入 | 1725 → 1953 | **Both, apparently — he's within reach of each.**  - **Beach:** John shared a photo of his family at the beach (25 May, |
| conv-41:64 | conv-41 | Cat 3 | 回归 | maria | 1656 → 2043 | No recorded job or career plan for Maria exists in the record, so a specific future job is unavailable. The only related |

## 五、剩余错题逐题清单（100 题）

| 题号 | 语料 | 题型 | 相对 v4.6 | 注入档案 | 缺失证据 | Chat Token | 参考 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | --- | ---: | --- | --- |
| conv-26:142 | conv-26 | Cat 4 | 回归 | melanie,caroline | D17:25 | 1556 | An ongoing adventure of learning and growing. | Melanie says Caroline has always been there for her and makes life's struggles more bearable, and Ca |
| conv-26:88 | conv-26 | Cat 4 | 回归 | 未注入 | D2:14 | 1466 | creating a family for kids who need one | Caroline was excited about passing the adoption agency interviews last Friday (as of the 22 October |
| conv-26:69 | conv-26 | Cat 3 | 旧错 | melanie,caroline | D16:18、D13:16、D7:4 | 1626 | Thoughtful, authentic, driven | Melanie has called Caroline caring and strong: she said Caroline has "such a caring heart" (turn d60 |
| conv-26:66 | conv-26 | Cat 1 | 旧错 | melanie | D16:4 | 1972 | Roast marshmallows, tell stories | Melanie hikes in the mountains and explores forests with her family — she describes it as a cool way |
| conv-26:59 | conv-26 | Cat 3 | 旧错 | caroline | 全部已注入 | 1886 | Somewhat, but not extremely religious | No — the record gives no indication Caroline is religious. She's a transgender woman who values auth |
| conv-41:50 | conv-41 | Cat 3 | 旧错 | john | D26:6、D2:14、D3:5、D4:6 | 2162 | Selfless, family-oriented, passionate, rational | John is persistent, community-minded, family-motivated, action-oriented, and growth-seeking. He valu |
| conv-41:8 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 1966 | Middle-class or wealthy | John's finances appear strained: in the 10 April 2023 session he said his car broke down the previou |
| conv-41:23 | conv-41 | Cat 1 | 回归 | maria | 全部已注入 | 1969 | Banana split sundae, Peach cobbler | Maria has made peach cobbler (recorded 22 December, 2022, turn ce698cf2-e1c1-4ee1-9b27-4ca2ada1c6c0) |
| conv-41:41 | conv-41 | Cat 3 | 回归 | 未注入 | 全部已注入 | 1953 | beach | **Both, apparently — he's within reach of each.**  - **Beach:** John shared a photo of his family at |
| conv-41:64 | conv-41 | Cat 3 | 回归 | maria | D32:14、D5:8、D11:10、D27:4 | 2043 | Shelter coordinator, Counselor | No recorded job or career plan for Maria exists in the record, so a specific future job is unavailab |

## 六、DeepSeek 实报账单与保护资产核验

- **总计 DeepSeek 结算**：**200,306** Token（离线档案生成 15,389、在线 Chat 168,763、Judge 16,154；未确认请求 **0**，剩余预算 119,694 / 320,000）。
- **保护资产 SHA-256**：初始基线 **183/183**，完整历史清单（含 v4.4/v4.5/v4.5.1/v4.6 及基准缓存）**2911/2911**（complete=True）。
