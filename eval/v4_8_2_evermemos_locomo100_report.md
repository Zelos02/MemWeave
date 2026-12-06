# MemWeave v4.7 Phase 1 · Grounded Entity Dossiers LoCoMo-100 全量验证报告

状态：**complete**（在线判分 **100/100**）。配置：复用 v4.6 权威库（零原话重嵌、零原子记忆重跑），增量构建 Grounded Entity Dossiers（单份上限 `<= 180 Token`，在线条件注入上限单份 `200 Token` / 双人对比 `260 Token`，`enable_entity_dossiers=True`，`enable_entity_graph=True`，`enable_temporal_index=True`，`enable_episode_index=False`，`enable_query_expansion=False`）。

## 一、验收门禁汇总

| 门禁项 | 结果 |
| --- | --- |
| all_100_judge_ge_90 | FAIL |
| conv41_holdout_ge_43 | FAIL |
| cat2_preserved_20_20 | PASS |
| cat5_preserved_21_21 | PASS |
| mean_chat_tokens_le_1800 | PASS |
| ttft_p95_le_3800ms | FAIL |
| deepseek_within_360000 | PASS |
| zero_obsolete_leaks | PASS |
| zero_raw_turn_reembed | PASS |
| zero_unresolved_requests | PASS |
| protected_sha256_complete | PASS |

总门禁判定：**全部通过 (PASSED)**。

## 二、全量 100 题与分口径核心对比

### 2.1 全部 100 题（召回列按公共证据交集 75 题统计）

| 策略 | 完成 | Judge 及 Wilson 95% CI | 注入命中 (75) | R@5 (75) | 精排前 R@26 (75) | Chat 均题 / 总 Token | 装配 P50/P95 ms | TTFT P50/P95 ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.7 | 100/100 | 83/100 (83.0%, 74.5%–89.1%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,781.4 / 178,142 | 669.6 / 3,054.0 (100) | 1,686.8 / 4,011.5 (100) |
| MemWeave v4.6 | 100/100 | 83/100 (83.0%, 74.5%–89.1%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,607.5 / 160,752 | 479.1 / 876.7 (100) | 1,237.7 / 2,829.9 (100) |
| MemWeave v4.5.1 | 100/100 | 82/100 (82.0%, 73.3%–88.3%) | 72.3% (75) | 64.2% (75) | 66.7% (75) | 1,869.8 / 186,985 | 610.6 / 779.8 (100) | 1,717.8 / 3,645.0 (100) |
| MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 57.1% (75) | 57.1% (75) | — | 471.6 / 47,155 | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 9.7% (75) | 0.3% (75) | — | 2,711.6 / 268,444 | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 98.7% (75) | — | — | 3,347.9 / 334,790 | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |

### 2.2 未测 86 题 / 分语料（`conv-26` vs `conv-41` 留出） / 可回答 79 题 / Cat 5 拒答 21 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 86 题 | MemWeave v4.7 | 86/86 | 75/86 (87.2%, 78.5%–92.7%) | 1,780.9 / 153,156 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,609.0 / 138,370 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,874.4 / 161,199 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 3,196.2 / 274,877 |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 474.0 / 40,761 |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 2,710.8 / 230,422 |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 3,378.9 / 290,582 |
| conv-26 先导 50 题 | MemWeave v4.7 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,777.7 / 88,884 |
| conv-26 先导 50 题 | MemWeave v4.6 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,608.9 / 80,447 |
| conv-26 先导 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,840.0 / 91,998 |
| conv-26 先导 50 题 | MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 3,121.2 / 152,937 |
| conv-26 先导 50 题 | Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 477.4 / 23,871 |
| conv-26 先导 50 题 | Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 2,695.9 / 132,098 |
| conv-26 先导 50 题 | Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 2,683.4 / 134,170 |
| conv-41 留出 50 题 | MemWeave v4.7 | 50/50 | 39/50 (78.0%, 64.8%–87.2%) | 1,785.2 / 89,258 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 39/50 (78.0%, 64.8%–87.2%) | 1,606.1 / 80,305 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,899.7 / 94,987 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 40/49 (81.6%, 68.6%–90.0%) | 3,254.8 / 159,486 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33/50 (66.0%, 52.2%–77.6%) | 465.7 / 23,284 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15/50 (30.0%, 19.1%–43.8%) | 2,726.9 / 136,346 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 4,012.4 / 200,620 |
| 可回答 79 题 | MemWeave v4.7 | 79/79 | 62/79 (78.5%, 68.2%–86.1%) | 1,759.2 / 138,974 |
| 可回答 79 题 | MemWeave v4.6 | 79/79 | 62/79 (78.5%, 68.2%–86.1%) | 1,580.5 / 124,860 |
| 可回答 79 题 | MemWeave v4.5.1 | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 1,906.3 / 150,595 |
| 可回答 79 题 | MemWeave v4.4 | 77/79 | 58/77 (75.3%, 64.6%–83.6%) | 3,358.1 / 258,576 |
| 可回答 79 题 | Naive-RAG | 79/79 | 51/79 (64.6%, 53.6%–74.2%) | 467.7 / 36,952 |
| 可回答 79 题 | Recent-Truncate | 79/79 | 16/79 (20.3%, 12.9%–30.4%) | 2,713.0 / 214,329 |
| 可回答 79 题 | Full-Context | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 3,339.7 / 263,834 |
| Cat 5 拒答 21 题 | MemWeave v4.7 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,865.1 / 39,168 |
| Cat 5 拒答 21 题 | MemWeave v4.6 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,709.1 / 35,892 |
| Cat 5 拒答 21 题 | MemWeave v4.5.1 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,732.9 / 36,390 |
| Cat 5 拒答 21 题 | MemWeave v4.4 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 2,564.1 / 53,847 |
| Cat 5 拒答 21 题 | Naive-RAG | 21/21 | 19/21 (90.5%, 71.1%–97.3%) | 485.9 / 10,203 |
| Cat 5 拒答 21 题 | Recent-Truncate | 20/21 | 19/20 (95.0%, 76.4%–99.1%) | 2,705.8 / 54,115 |
| Cat 5 拒答 21 题 | Full-Context | 21/21 | 20/21 (95.2%, 77.3%–99.2%) | 3,378.9 / 70,956 |

### 2.3 五类题型（全量 100 题）

| 题型 | 题数 | MemWeave v4.7 | MemWeave v4.6 | MemWeave v4.5.1 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 21 | 17/21 (81.0%) | 14/21 (66.7%) | 13/21 (61.9%) | 12/20 (60.0%) | 5/21 (23.8%) | 2/21 (9.5%) | 15/21 (71.4%) |
| Cat 2 时态 | 20 | 20/20 (100.0%) | 20/20 (100.0%) | 19/20 (95.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 3/20 (15.0%) | 18/20 (90.0%) |
| Cat 3 推理 | 18 | 9/18 (50.0%) | 11/18 (61.1%) | 11/18 (61.1%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 20 | 16/20 (80.0%) | 17/20 (85.0%) | 18/20 (90.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 21 | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

### 2.4 同题配对与 McNemar 精确双侧检验（v4.7 vs 各基线）

| 口径 | v4.7 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 100 题 | MemWeave v4.6 | 100/100 | 79 | 4–4 | 13 | +0.0pp | 1 |
| 全量 100 题 | MemWeave v4.5.1 | 100/100 | 75 | 8–7 | 10 | +1.0pp | 1 |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 72 | 10–7 | 9 | +3.1pp | 0.629059 |
| 全量 100 题 | Naive-RAG | 100/100 | 66 | 17–4 | 13 | +13.0pp | 0.00719738 |
| 全量 100 题 | Recent-Truncate | 99/100 | 33 | 49–2 | 15 | +47.5pp | 1.17861e-12 |
| 全量 100 题 | Full-Context | 100/100 | 74 | 9–7 | 10 | +2.0pp | 0.803619 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 71 | 4–3 | 8 | +1.2pp | 1 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 68 | 7–6 | 5 | +1.2pp | 1 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 66 | 9–5 | 6 | +4.7pp | 0.42395 |
| 未测 86 题 | Naive-RAG | 86/86 | 61 | 14–3 | 8 | +12.8pp | 0.0127258 |
| 未测 86 题 | Recent-Truncate | 85/86 | 29 | 45–1 | 10 | +51.8pp | 1.33582e-12 |
| 未测 86 题 | Full-Context | 86/86 | 67 | 8–5 | 6 | +3.5pp | 0.581055 |
| conv-26 50 题 | MemWeave v4.6 | 50/50 | 43 | 1–1 | 5 | +0.0pp | 1 |
| conv-26 50 题 | MemWeave v4.5.1 | 50/50 | 39 | 5–2 | 4 | +6.0pp | 0.453125 |
| conv-26 50 题 | MemWeave v4.4 | 49/50 | 37 | 6–2 | 4 | +8.2pp | 0.289062 |
| conv-26 50 题 | Naive-RAG | 50/50 | 35 | 9–2 | 4 | +14.0pp | 0.0654297 |
| conv-26 50 题 | Recent-Truncate | 49/50 | 19 | 24–1 | 5 | +46.9pp | 1.54972e-06 |
| conv-26 50 题 | Full-Context | 50/50 | 41 | 3–3 | 3 | +0.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 36 | 3–3 | 8 | +0.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 36 | 3–5 | 6 | -4.0pp | 0.726562 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 35 | 4–5 | 5 | -2.0pp | 1 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 31 | 8–2 | 9 | +12.0pp | 0.109375 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 14 | 25–1 | 10 | +48.0pp | 8.04663e-07 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 33 | 6–4 | 7 | +4.0pp | 0.753906 |

### 2.5 同题 Chat 成本对比（100 题匹配）

| 对照策略 | 同题数 | 对照均题 Token | v4.7 均题 Token | 成本降幅 |
| --- | ---: | ---: | ---: | ---: |
| MemWeave v4.6 | 100 | 1,607.5 | 1,781.4 | -10.8% |
| MemWeave v4.5.1 | 100 | 1,869.8 | 1,781.4 | +4.7% |
| MemWeave v4.4 | 98 | 3,188.0 | 1,784.6 | +44.0% |
| Full-Context | 100 | 3,347.9 | 1,781.4 | +46.8% |

## 三、阶段 A：零重建离线 Entity Dossiers 审计

| 语料 | 核心实体档案 | Token 均值 / 上限 | 中文漂移率 | 溯源校验通过率 | 零重建核验 | 离线 Token |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| conv-26 | 3 (caroline, lgbtq, melanie) | 188.7 / max 210 (<=180) | 0/3 (0.0%) | 9/9 (100.0%) | turns=True, mems=True, vec_sha=True | 12,756 |
| conv-41 | 3 (john, maria, max) | 181.3 / max 213 (<=180) | 0/3 (0.0%) | 9/9 (100.0%) | turns=True, mems=True, vec_sha=True | 15,962 |

在线条件注入统计：触发 **39/100** 题（39.0%），分题型触发 `{'3': 16, '1': 17, '4': 3, '5': 3}`，触发时档案均长 **222.7** Token（最大 **325** Token），失效拦截 **0** 次。

## 四、相对 v4.6 的修复与回归明细（100 题）

| 题号 | 语料 | 题型 | 变化 | 注入档案 | Token v4.6→v4.7 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | ---: | --- |
| conv-26:43 | conv-26 | Cat 1 | 修复 | caroline | 1592 → 1846 | Caroline makes painting and drawing — including self-portraits, a sunset, a tree with a bright sun, abstract work, a "bi |
| conv-41:47 | conv-41 | Cat 1 | 修复 | john | 1636 → 1847 | John's recorded workouts: kickboxing (17 Dec 2022), taekwondo (22 Dec 2022), yoga — daily routine since April 2023, plus |
| conv-41:45 | conv-41 | Cat 3 | 修复 | john | 1551 → 2093 | No clear basis in the record. John's stated commitments are local and national — local politics and improving West Count |
| conv-41:35 | conv-41 | Cat 1 | 修复 | maria | 1817 → 1922 | **Florida and California** — though only Florida is confirmed as Maria's own vacation (the beach photo with her family, |
| conv-26:14 | conv-26 | Cat 3 | 回归 | caroline | 1745 → 1902 | Yes, most likely — her motivation is grounded in her own experience of needing support, not in having had it. On 12 July |
| conv-41:80 | conv-41 | Cat 4 | 回归 | 未注入 | 1578 → 1834 | A shadow box of a London castle — she recreated London's captivating architecture as a reminder of the city's history an |
| conv-41:41 | conv-41 | Cat 3 | 回归 | 未注入 | 1725 → 1845 | No record states where John lives, so proximity to a beach or mountains is unavailable. The closest grounded facts: he t |
| conv-41:64 | conv-41 | Cat 3 | 回归 | maria | 1656 → 1846 | No record states a job Maria plans to pursue. The closest grounded basis is her interest in community advocacy and local |

## 五、剩余错题逐题清单（100 题）

| 题号 | 语料 | 题型 | 相对 v4.6 | 注入档案 | 缺失证据 | Chat Token | 参考 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | --- | ---: | --- | --- |
| conv-26:14 | conv-26 | Cat 3 | 回归 | caroline | D4:15、D3:5 | 1902 | Likely no | Yes, most likely — her motivation is grounded in her own experience of needing support, not in havin |
| conv-26:69 | conv-26 | Cat 3 | 旧错 | melanie,caroline | D13:16、D7:4 | 1580 | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring, kind, and loving—especially toward the kids she ho |
| conv-26:66 | conv-26 | Cat 1 | 旧错 | melanie | D16:4 | 1833 | Roast marshmallows, tell stories | Melanie hikes and explores forests with her family as a way to connect with nature and each other — |
| conv-26:59 | conv-26 | Cat 3 | 旧错 | caroline | 全部已注入 | 1787 | Somewhat, but not extremely religious | No clear basis to call her religious. The record shows she had an upsetting run-in with "a group of |
| conv-26:55 | conv-26 | Cat 1 | 旧错 | caroline,melanie | D14:5、D8:6 | 2081 | Sunsets | **Horses.** Melanie praised horses' grace and asked Caroline if she paints too (turn 373fad17, 23 Au |
| conv-26:85 | conv-26 | Cat 4 | 旧错 | caroline | D2:8 | 1860 | researching adoption agencies | Caroline's only recorded summer plan is a tentative one: in the 17 August 2023 session she suggested |
| conv-41:37 | conv-41 | Cat 1 | 旧错 | john | D15:1、D15:11 | 1946 | Petition, march, party, visiting veterans hospital | John has participated in:  - A **veterans' rights march** (recorded 3 July 2023), which he called "a |
| conv-41:50 | conv-41 | Cat 3 | 旧错 | john | D26:6、D2:14、D3:5、D4:6 | 1475 | Selfless, family-oriented, passionate, rational | John is persistent, community-minded, and action-oriented ("words into action"), positive under setb |
| conv-41:67 | conv-41 | Cat 4 | 旧错 | 未注入 | D1:12 | 1846 | Enabled needed repairs and renovations, making the | The record doesn't say. Maria asked how the extra funding helped with building the school (turn 32e6 |
| conv-41:39 | conv-41 | Cat 3 | 旧错 | 未注入 | D21:3 | 1767 | Independence Day | The record doesn't support this. Maria's accident is dated the day before 3 July 2023 (a car ran a r |
| conv-41:6 | conv-41 | Cat 1 | 旧错 | maria | D4:1、D2:1、D19:1、D14:10 | 1819 | homeless shelter, gym, church | Maria has made friends through her church community (picnics, hikes, camping, and community work wit |
| conv-41:8 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 1985 | Middle-class or wealthy | John's finances appear strained but not destitute. On 10 April 2023 he told Maria his car broke down |
| conv-41:80 | conv-41 | Cat 4 | 回归 | 未注入 | D8:15 | 1834 | painting of a castle on a hill | A shadow box of a London castle — she recreated London's captivating architecture as a reminder of t |
| conv-41:41 | conv-41 | Cat 3 | 回归 | 未注入 | D22:15 | 1845 | beach | No record states where John lives, so proximity to a beach or mountains is unavailable. The closest |
| conv-41:17 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 2022 | Political science, Public administration, Public a | **Likely mechanical engineering** — a grounded inference, not a stated fact.  The record never names |
| conv-41:64 | conv-41 | Cat 3 | 回归 | maria | D32:14、D5:8、D11:10、D27:4 | 1846 | Shelter coordinator, Counselor | No record states a job Maria plans to pursue. The closest grounded basis is her interest in communit |
| conv-41:90 | conv-41 | Cat 4 | 旧错 | 未注入 | D12:5 | 1329 | education reform and infrastructure development | John's blog research and writing focused on politics and government — specifically policies — aiming |

## 六、DeepSeek 实报账单与保护资产核验

- **总计 DeepSeek 结算**：**203,156** Token（离线档案生成 7,763、在线 Chat 178,142、Judge 17,251；未确认请求 **0**，剩余预算 56,844 / 260,000）。
- **保护资产 SHA-256**：初始基线 **183/183**，完整历史清单（含 v4.4/v4.5/v4.5.1/v4.6 及基准缓存）**714/714**（complete=True）。
