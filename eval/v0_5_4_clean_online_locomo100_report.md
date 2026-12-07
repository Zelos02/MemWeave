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
| MemWeave v4.7 | 100/100 | 90/100 (90.0%, 82.6%–94.5%) | 72.2% (75) | 62.6% (75) | 63.7% (75) | 1,669.9 / 166,987 | 540.8 / 1,014.6 (100) | 1,577.1 / 2,844.5 (100) |
| MemWeave v4.6 | 100/100 | 83/100 (83.0%, 74.5%–89.1%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,607.5 / 160,752 | 479.1 / 876.7 (100) | 1,237.7 / 2,829.9 (100) |
| MemWeave v4.5.1 | 100/100 | 82/100 (82.0%, 73.3%–88.3%) | 72.3% (75) | 64.2% (75) | 66.7% (75) | 1,869.8 / 186,985 | 610.6 / 779.8 (100) | 1,717.8 / 3,645.0 (100) |
| MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 57.1% (75) | 57.1% (75) | — | 471.6 / 47,155 | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 9.7% (75) | 0.3% (75) | — | 2,711.6 / 268,444 | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 98.7% (75) | — | — | 3,347.9 / 334,790 | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |

### 2.2 未测 86 题 / 分语料（`conv-26` vs `conv-41` 留出） / 可回答 79 题 / Cat 5 拒答 21 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 86 题 | MemWeave v4.7 | 86/86 | 79/86 (91.9%, 84.1%–96.0%) | 1,663.0 / 143,019 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,609.0 / 138,370 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,874.4 / 161,199 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 3,196.2 / 274,877 |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 474.0 / 40,761 |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 2,710.8 / 230,422 |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 3,378.9 / 290,582 |
| conv-26 先导 50 题 | MemWeave v4.7 | 50/50 | 45/50 (90.0%, 78.6%–95.7%) | 1,675.6 / 83,782 |
| conv-26 先导 50 题 | MemWeave v4.6 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,608.9 / 80,447 |
| conv-26 先导 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,840.0 / 91,998 |
| conv-26 先导 50 题 | MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 3,121.2 / 152,937 |
| conv-26 先导 50 题 | Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 477.4 / 23,871 |
| conv-26 先导 50 题 | Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 2,695.9 / 132,098 |
| conv-26 先导 50 题 | Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 2,683.4 / 134,170 |
| conv-41 留出 50 题 | MemWeave v4.7 | 50/50 | 45/50 (90.0%, 78.6%–95.7%) | 1,664.1 / 83,205 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 39/50 (78.0%, 64.8%–87.2%) | 1,606.1 / 80,305 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,899.7 / 94,987 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 40/49 (81.6%, 68.6%–90.0%) | 3,254.8 / 159,486 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33/50 (66.0%, 52.2%–77.6%) | 465.7 / 23,284 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15/50 (30.0%, 19.1%–43.8%) | 2,726.9 / 136,346 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 4,012.4 / 200,620 |
| 可回答 79 题 | MemWeave v4.7 | 79/79 | 69/79 (87.3%, 78.2%–93.0%) | 1,645.8 / 130,018 |
| 可回答 79 题 | MemWeave v4.6 | 79/79 | 62/79 (78.5%, 68.2%–86.1%) | 1,580.5 / 124,860 |
| 可回答 79 题 | MemWeave v4.5.1 | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 1,906.3 / 150,595 |
| 可回答 79 题 | MemWeave v4.4 | 77/79 | 58/77 (75.3%, 64.6%–83.6%) | 3,358.1 / 258,576 |
| 可回答 79 题 | Naive-RAG | 79/79 | 51/79 (64.6%, 53.6%–74.2%) | 467.7 / 36,952 |
| 可回答 79 题 | Recent-Truncate | 79/79 | 16/79 (20.3%, 12.9%–30.4%) | 2,713.0 / 214,329 |
| 可回答 79 题 | Full-Context | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 3,339.7 / 263,834 |
| Cat 5 拒答 21 题 | MemWeave v4.7 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,760.4 / 36,969 |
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
| 全量 100 题 | MemWeave v4.6 | 100/100 | 79 | 11–4 | 6 | +7.0pp | 0.118469 |
| 全量 100 题 | MemWeave v4.5.1 | 100/100 | 79 | 11–3 | 7 | +8.0pp | 0.057373 |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 75 | 13–4 | 6 | +9.2pp | 0.0490417 |
| 全量 100 题 | Naive-RAG | 100/100 | 67 | 23–3 | 7 | +20.0pp | 8.79765e-05 |
| 全量 100 题 | Recent-Truncate | 99/100 | 33 | 56–2 | 8 | +54.5pp | 1.18794e-14 |
| 全量 100 题 | Full-Context | 100/100 | 79 | 11–2 | 8 | +9.0pp | 0.0224609 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 70 | 9–4 | 3 | +5.8pp | 0.266846 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 71 | 8–3 | 4 | +5.8pp | 0.226562 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 68 | 11–3 | 4 | +9.3pp | 0.057373 |
| 未测 86 题 | Naive-RAG | 86/86 | 61 | 18–3 | 4 | +17.4pp | 0.00148964 |
| 未测 86 题 | Recent-Truncate | 85/86 | 28 | 50–2 | 5 | +56.5pp | 6.12399e-13 |
| 未测 86 题 | Full-Context | 86/86 | 70 | 9–2 | 5 | +8.1pp | 0.0654297 |
| conv-26 50 题 | MemWeave v4.6 | 50/50 | 42 | 3–2 | 3 | +2.0pp | 1 |
| conv-26 50 题 | MemWeave v4.5.1 | 50/50 | 40 | 5–1 | 4 | +8.0pp | 0.21875 |
| conv-26 50 题 | MemWeave v4.4 | 49/50 | 37 | 7–2 | 3 | +10.2pp | 0.179688 |
| conv-26 50 题 | Naive-RAG | 50/50 | 34 | 11–3 | 2 | +16.0pp | 0.057373 |
| conv-26 50 题 | Recent-Truncate | 49/50 | 18 | 26–2 | 3 | +49.0pp | 3.03239e-06 |
| conv-26 50 题 | Full-Context | 50/50 | 42 | 3–2 | 3 | +2.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 37 | 8–2 | 3 | +12.0pp | 0.109375 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 39 | 6–2 | 3 | +8.0pp | 0.289062 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 38 | 6–2 | 3 | +8.2pp | 0.289062 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33 | 12–0 | 5 | +24.0pp | 0.000488281 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15 | 30–0 | 5 | +60.0pp | 1.86265e-09 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 37 | 8–0 | 5 | +16.0pp | 0.0078125 |

### 2.5 同题 Chat 成本对比（100 题匹配）

| 对照策略 | 同题数 | 对照均题 Token | v4.7 均题 Token | 成本降幅 |
| --- | ---: | ---: | ---: | ---: |
| MemWeave v4.6 | 100 | 1,607.5 | 1,669.9 | -3.9% |
| MemWeave v4.5.1 | 100 | 1,869.8 | 1,669.9 | +10.7% |
| MemWeave v4.4 | 98 | 3,188.0 | 1,668.2 | +47.7% |
| Full-Context | 100 | 3,347.9 | 1,669.9 | +50.1% |

## 三、阶段 A：零重建离线 Entity Dossiers 审计

| 语料 | 核心实体档案 | Token 均值 / 上限 | 中文漂移率 | 溯源校验通过率 | 零重建核验 | 离线 Token |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| conv-26 | 4 (caroline, lgbtq, melanie, oliver) | 172.2 / max 218 (<=180) | 0/4 (0.0%) | 12/12 (100.0%) | turns=True, mems=True, vec_sha=True | 0 |
| conv-41 | 3 (john, maria, max) | 167.0 / max 220 (<=180) | 0/3 (0.0%) | 9/9 (100.0%) | turns=True, mems=True, vec_sha=True | 0 |

在线条件注入统计：触发 **39/100** 题（39.0%），分题型触发 `{'3': 16, '1': 17, '4': 3, '5': 3}`，触发时档案均长 **222.0** Token（最大 **318** Token），失效拦截 **0** 次。

## 四、相对 v4.6 的修复与回归明细（100 题）

| 题号 | 语料 | 题型 | 变化 | 注入档案 | Token v4.6→v4.7 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | ---: | --- |
| conv-26:55 | conv-26 | Cat 1 | 修复 | caroline,melanie | 1670 → 2096 | **Sunsets.** Caroline painted a sunset over the ocean after a beach visit (turn 6caf42cf, 25 Aug 2023), and Melanie pain |
| conv-26:85 | conv-26 | Cat 4 | 修复 | caroline | 1676 → 1845 | Caroline's recorded summer plans (as of mid-2023): she was researching adoption agencies to build a family (25 May 2023) |
| conv-26:43 | conv-26 | Cat 1 | 修复 | caroline | 1592 → 1960 | Caroline makes painting and drawing — including self-portraits, abstract work, flowers, and a sunset piece — plus staine |
| conv-41:37 | conv-41 | Cat 1 | 修复 | john | 1718 → 1993 | John's recorded veterans-related activities:  - **Veterans' rights march** — participated and found it motivating (3 Jul |
| conv-41:47 | conv-41 | Cat 1 | 修复 | john | 1636 → 1922 | John's recorded exercises: kickboxing (17 Dec 2022), taekwondo (22 Dec 2022), yoga — simple stretching and breathing, we |
| conv-41:67 | conv-41 | Cat 4 | 修复 | 未注入 | 1698 → 1264 | The extra funding enabled needed repairs and renovations, making the learning environment safer and more modern for stud |
| conv-41:45 | conv-41 | Cat 3 | 修复 | john | 1551 → 2188 | The record gives no basis for saying John would move abroad. What's recorded points the other way: his life is anchored |
| conv-41:39 | conv-41 | Cat 3 | 修复 | 未注入 | 1582 → 2001 | The accident happened on 2 July 2023 (she said "yesterday" in the 3 July 2023 session, turn d85dc8bb), which falls aroun |
| conv-41:35 | conv-41 | Cat 1 | 修复 | maria | 1817 → 1852 | Florida and California (California mentioned by John as a shared vacation), plus a family road trip to Oregon. |
| conv-41:6 | conv-41 | Cat 1 | 修复 | maria | 1600 → 1828 | Maria has made friends through volunteering (a fellow volunteer, per the 9 January 2023 record), at church (picnics, cam |
| conv-41:90 | conv-41 | Cat 4 | 修复 | 未注入 | 1148 → 1475 | Education reform and infrastructure development. |
| conv-26:142 | conv-26 | Cat 4 | 回归 | melanie,caroline | 1320 → 1544 | They describe it as a close, mutually supportive friendship: Caroline says she's grateful to share her journey with Mela |
| conv-26:88 | conv-26 | Cat 4 | 回归 | 未注入 | 1140 → 1443 | Caroline is excited that she passed the adoption agency interviews last Friday (recorded 22 October, 2023) — a big step |
| conv-41:23 | conv-41 | Cat 1 | 回归 | maria | 1675 → 1858 | Maria has made peach cobbler (recorded 22 December, 2022) and baked cakes (recorded 22 July, 2023), which she later drop |
| conv-41:41 | conv-41 | Cat 3 | 回归 | 未注入 | 1725 → 1931 | John's records show he's near both, so no single answer is clear-cut:  - **Beach:** He shared a photo of his family at t |

## 五、剩余错题逐题清单（100 题）

| 题号 | 语料 | 题型 | 相对 v4.6 | 注入档案 | 缺失证据 | Chat Token | 参考 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | --- | ---: | --- | --- |
| conv-26:142 | conv-26 | Cat 4 | 回归 | melanie,caroline | D17:25 | 1544 | An ongoing adventure of learning and growing. | They describe it as a close, mutually supportive friendship: Caroline says she's grateful to share h |
| conv-26:88 | conv-26 | Cat 4 | 回归 | 未注入 | D2:14 | 1443 | creating a family for kids who need one | Caroline is excited that she passed the adoption agency interviews last Friday (recorded 22 October, |
| conv-26:69 | conv-26 | Cat 3 | 旧错 | melanie,caroline | D16:18、D13:16、D7:4 | 1524 | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring, passionate about helping people, and resilient. In |
| conv-26:66 | conv-26 | Cat 1 | 旧错 | melanie | D16:4 | 1972 | Roast marshmallows, tell stories | Melanie hikes in the mountains and explores forests with her family — she calls it a cool way to con |
| conv-26:59 | conv-26 | Cat 3 | 旧错 | caroline | 全部已注入 | 1900 | Somewhat, but not extremely religious | No — the record gives no indication Caroline is religious. She's a transgender woman who values auth |
| conv-41:50 | conv-41 | Cat 3 | 旧错 | john | D26:6、D2:14、D3:5、D4:6 | 1939 | Selfless, family-oriented, passionate, rational | John is persistent, community-minded, family-motivated, action-oriented, and growth-seeking. He valu |
| conv-41:8 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 1960 | Middle-class or wealthy | John's finances appear strained but not destitute. On 10 April 2023 he said his car breaking down th |
| conv-41:23 | conv-41 | Cat 1 | 回归 | maria | 全部已注入 | 1858 | Banana split sundae, Peach cobbler | Maria has made peach cobbler (recorded 22 December, 2022) and baked cakes (recorded 22 July, 2023), |
| conv-41:41 | conv-41 | Cat 3 | 回归 | 未注入 | 全部已注入 | 1931 | beach | John's records show he's near both, so no single answer is clear-cut:  - **Beach:** He shared a phot |
| conv-41:17 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 2179 | Political science, Public administration, Public a | **Likely mechanical engineering** — a grounded inference, not a stated fact.  The record never names |

## 六、DeepSeek 实报账单与保护资产核验

- **总计 DeepSeek 结算**：**183,177** Token（离线档案生成 0、在线 Chat 166,987、Judge 16,190；未确认请求 **0**，剩余预算 266,823 / 450,000）。
- **保护资产 SHA-256**：初始基线 **183/183**，完整历史清单（含 v4.4/v4.5/v4.5.1/v4.6 及基准缓存）**1907/1907**（complete=True）。
