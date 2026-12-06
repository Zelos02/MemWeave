# MemWeave v4.7 Phase 1 · Grounded Entity Dossiers LoCoMo-100 全量验证报告

状态：**complete**（在线判分 **100/100**）。配置：复用 v4.6 权威库（零原话重嵌、零原子记忆重跑），增量构建 Grounded Entity Dossiers（单份上限 `<= 180 Token`，在线条件注入上限单份 `200 Token` / 双人对比 `260 Token`，`enable_entity_dossiers=True`，`enable_entity_graph=True`，`enable_temporal_index=True`，`enable_episode_index=False`，`enable_query_expansion=False`）。

## 一、验收门禁汇总

| 门禁项 | 结果 |
| --- | --- |
| all_100_judge_ge_86 | FAIL |
| cat1_cat3_net_gain | PASS |
| cat2_preserved_20_20 | PASS |
| cat5_preserved_21_21 | FAIL |
| conv41_holdout_net_gain_vs_v46 | PASS |
| mean_chat_tokens_le_1800 | PASS |
| ttft_p95_le_3200ms | PASS |
| deepseek_within_260000 | PASS |
| zero_unresolved_requests | PASS |
| protected_sha256_complete | PASS |

总门禁判定：**未全部通过 (FAILED)**。

## 二、全量 100 题与分口径核心对比

### 2.1 全部 100 题（召回列按公共证据交集 75 题统计）

| 策略 | 完成 | Judge 及 Wilson 95% CI | 注入命中 (75) | R@5 (75) | 精排前 R@26 (75) | Chat 均题 / 总 Token | 装配 P50/P95 ms | TTFT P50/P95 ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.7 | 100/100 | 85/100 (85.0%, 76.7%–90.7%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,725.1 / 172,513 | 444.8 / 935.3 (100) | 1,212.4 / 2,788.4 (100) |
| MemWeave v4.6 | 100/100 | 83/100 (83.0%, 74.5%–89.1%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,607.5 / 160,752 | 479.1 / 876.7 (100) | 1,237.7 / 2,829.9 (100) |
| MemWeave v4.5.1 | 100/100 | 82/100 (82.0%, 73.3%–88.3%) | 72.3% (75) | 64.2% (75) | 66.7% (75) | 1,869.8 / 186,985 | 610.6 / 779.8 (100) | 1,717.8 / 3,645.0 (100) |
| MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 57.1% (75) | 57.1% (75) | — | 471.6 / 47,155 | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 9.7% (75) | 0.3% (75) | — | 2,711.6 / 268,444 | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 98.7% (75) | — | — | 3,347.9 / 334,790 | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |

### 2.2 未测 86 题 / 分语料（`conv-26` vs `conv-41` 留出） / 可回答 79 题 / Cat 5 拒答 21 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 86 题 | MemWeave v4.7 | 86/86 | 76/86 (88.4%, 79.9%–93.6%) | 1,724.3 / 148,291 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,609.0 / 138,370 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,874.4 / 161,199 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 3,196.2 / 274,877 |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 474.0 / 40,761 |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 2,710.8 / 230,422 |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 3,378.9 / 290,582 |
| conv-26 先导 50 题 | MemWeave v4.7 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,719.5 / 85,973 |
| conv-26 先导 50 题 | MemWeave v4.6 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,608.9 / 80,447 |
| conv-26 先导 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,840.0 / 91,998 |
| conv-26 先导 50 题 | MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 3,121.2 / 152,937 |
| conv-26 先导 50 题 | Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 477.4 / 23,871 |
| conv-26 先导 50 题 | Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 2,695.9 / 132,098 |
| conv-26 先导 50 题 | Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 2,683.4 / 134,170 |
| conv-41 留出 50 题 | MemWeave v4.7 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,730.8 / 86,540 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 39/50 (78.0%, 64.8%–87.2%) | 1,606.1 / 80,305 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,899.7 / 94,987 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 40/49 (81.6%, 68.6%–90.0%) | 3,254.8 / 159,486 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33/50 (66.0%, 52.2%–77.6%) | 465.7 / 23,284 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15/50 (30.0%, 19.1%–43.8%) | 2,726.9 / 136,346 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 4,012.4 / 200,620 |
| 可回答 79 题 | MemWeave v4.7 | 79/79 | 65/79 (82.3%, 72.4%–89.1%) | 1,720.6 / 135,929 |
| 可回答 79 题 | MemWeave v4.6 | 79/79 | 62/79 (78.5%, 68.2%–86.1%) | 1,580.5 / 124,860 |
| 可回答 79 题 | MemWeave v4.5.1 | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 1,906.3 / 150,595 |
| 可回答 79 题 | MemWeave v4.4 | 77/79 | 58/77 (75.3%, 64.6%–83.6%) | 3,358.1 / 258,576 |
| 可回答 79 题 | Naive-RAG | 79/79 | 51/79 (64.6%, 53.6%–74.2%) | 467.7 / 36,952 |
| 可回答 79 题 | Recent-Truncate | 79/79 | 16/79 (20.3%, 12.9%–30.4%) | 2,713.0 / 214,329 |
| 可回答 79 题 | Full-Context | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 3,339.7 / 263,834 |
| Cat 5 拒答 21 题 | MemWeave v4.7 | 21/21 | 20/21 (95.2%, 77.3%–99.2%) | 1,742.1 / 36,584 |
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
| Cat 3 推理 | 18 | 12/18 (66.7%) | 11/18 (61.1%) | 11/18 (61.1%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 20 | 16/20 (80.0%) | 17/20 (85.0%) | 18/20 (90.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 21 | 20/21 (95.2%) | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

### 2.4 同题配对与 McNemar 精确双侧检验（v4.7 vs 各基线）

| 口径 | v4.7 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 100 题 | MemWeave v4.6 | 100/100 | 81 | 4–2 | 13 | +2.0pp | 0.6875 |
| 全量 100 题 | MemWeave v4.5.1 | 100/100 | 76 | 9–6 | 9 | +3.0pp | 0.607239 |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 73 | 11–6 | 8 | +5.1pp | 0.332306 |
| 全量 100 题 | Naive-RAG | 100/100 | 66 | 19–4 | 11 | +15.0pp | 0.00259948 |
| 全量 100 题 | Recent-Truncate | 99/100 | 34 | 50–1 | 14 | +49.5pp | 4.61853e-14 |
| 全量 100 题 | Full-Context | 100/100 | 74 | 11–7 | 8 | +4.0pp | 0.480682 |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 72 | 4–2 | 8 | +2.3pp | 0.6875 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 68 | 8–6 | 4 | +2.3pp | 0.790527 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 66 | 10–5 | 5 | +5.8pp | 0.301758 |
| 未测 86 题 | Naive-RAG | 86/86 | 60 | 16–4 | 6 | +14.0pp | 0.0118179 |
| 未测 86 题 | Recent-Truncate | 85/86 | 29 | 46–1 | 9 | +52.9pp | 6.82121e-13 |
| 未测 86 题 | Full-Context | 86/86 | 66 | 10–6 | 4 | +4.7pp | 0.454498 |
| conv-26 50 题 | MemWeave v4.6 | 50/50 | 43 | 1–1 | 5 | +0.0pp | 1 |
| conv-26 50 题 | MemWeave v4.5.1 | 50/50 | 39 | 5–2 | 4 | +6.0pp | 0.453125 |
| conv-26 50 题 | MemWeave v4.4 | 49/50 | 37 | 6–2 | 4 | +8.2pp | 0.289062 |
| conv-26 50 题 | Naive-RAG | 50/50 | 35 | 9–2 | 4 | +14.0pp | 0.0654297 |
| conv-26 50 题 | Recent-Truncate | 49/50 | 20 | 23–0 | 6 | +46.9pp | 2.38419e-07 |
| conv-26 50 题 | Full-Context | 50/50 | 41 | 3–3 | 3 | +0.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 38 | 3–1 | 8 | +4.0pp | 0.625 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 37 | 4–4 | 5 | +0.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 36 | 5–4 | 4 | +2.0pp | 1 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 31 | 10–2 | 7 | +16.0pp | 0.0385742 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 14 | 27–1 | 8 | +52.0pp | 2.16067e-07 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 33 | 8–4 | 5 | +8.0pp | 0.387695 |

### 2.5 同题 Chat 成本对比（100 题匹配）

| 对照策略 | 同题数 | 对照均题 Token | v4.7 均题 Token | 成本降幅 |
| --- | ---: | ---: | ---: | ---: |
| MemWeave v4.6 | 100 | 1,607.5 | 1,725.1 | -7.3% |
| MemWeave v4.5.1 | 100 | 1,869.8 | 1,725.1 | +7.7% |
| MemWeave v4.4 | 98 | 3,188.0 | 1,727.7 | +45.8% |
| Full-Context | 100 | 3,347.9 | 1,725.1 | +48.5% |

## 三、阶段 A：零重建离线 Entity Dossiers 审计

| 语料 | 核心实体档案 | Token 均值 / 上限 | 中文漂移率 | 溯源校验通过率 | 零重建核验 | 离线 Token |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| conv-26 | 3 (caroline, lgbtq, melanie) | 176.0 / max 177 (<=180) | 0/3 (0.0%) | 16/16 (100.0%) | turns=True, mems=True, vec_sha=True | 12,801 |
| conv-41 | 3 (john, maria, max) | 173.7 / max 178 (<=180) | 0/3 (0.0%) | 13/13 (100.0%) | turns=True, mems=True, vec_sha=True | 15,984 |

在线条件注入统计：触发 **38/100** 题（38.0%），分题型触发 `{'3': 15, '1': 17, '4': 3, '5': 3}`，触发时档案均长 **183.0** Token（最大 **250** Token），失效拦截 **0** 次。

## 四、相对 v4.6 的修复与回归明细（100 题）

| 题号 | 语料 | 题型 | 变化 | 注入档案 | Token v4.6→v4.7 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | ---: | --- |
| conv-26:43 | conv-26 | Cat 1 | 修复 | caroline | 1592 → 1853 | Caroline makes painting and drawing — including self-portraits, a sunset, a tree with a bright sun, an abstract painting |
| conv-41:47 | conv-41 | Cat 1 | 修复 | john | 1636 → 1856 | John's recorded exercises: kickboxing (17 Dec 2022), taekwondo (22 Dec 2022), yoga — daily routine by 7 Apr 2023 and sti |
| conv-41:39 | conv-41 | Cat 3 | 修复 | 未注入 | 1582 → 1558 | The accident happened the day before 3 July 2023 — that's around **Independence Day (4th of July)**. |
| conv-41:35 | conv-41 | Cat 1 | 修复 | maria | 1817 → 1856 | **Florida and Oregon** (plus a solo trip to **Spain**, outside the U.S.).  - Florida: vacation photo with family, "color |
| conv-26:140 | conv-26 | Cat 4 | 回归 | 未注入 | 1180 → 1108 | The record only says the posters were "full of pride and strength" (Caroline, 13 October 2023). It doesn't quote what th |
| conv-41:184 | conv-41 | Cat 5 | 回归 | 未注入 | 1709 → 1721 | The record doesn't cover Maria's views on art galleries for younger generations. What's on record is a similar generatio |

## 五、剩余错题逐题清单（100 题）

| 题号 | 语料 | 题型 | 相对 v4.6 | 注入档案 | 缺失证据 | Chat Token | 参考 | v4.7 回答摘录 |
| --- | --- | --- | --- | --- | --- | ---: | --- | --- |
| conv-26:140 | conv-26 | Cat 4 | 回归 | 未注入 | 全部已注入 | 1108 | "Trans Lives Matter" | The record only says the posters were "full of pride and strength" (Caroline, 13 October 2023). It d |
| conv-26:69 | conv-26 | Cat 3 | 旧错 | melanie,caroline | D13:16、D7:4 | 1467 | Thoughtful, authentic, driven | Caring and kind — Melanie said Caroline has “such a caring heart” (turn d60aec08, 25 May 2023). |
| conv-26:66 | conv-26 | Cat 1 | 旧错 | melanie | D16:4 | 1816 | Roast marshmallows, tell stories | Melanie hikes with her family in the mountains and explores forests, which she sees as a way to conn |
| conv-26:59 | conv-26 | Cat 3 | 旧错 | caroline | 全部已注入 | 1757 | Somewhat, but not extremely religious | No clear basis to call her religious. The record shows she made a stained glass window for a local c |
| conv-26:55 | conv-26 | Cat 1 | 旧错 | caroline,melanie | D14:5、D8:6 | 1894 | Sunsets | **Abstract paintings** — Melanie painted an abstract work (turn 9c2a448a, 13 Oct 2023), and Caroline |
| conv-26:85 | conv-26 | Cat 4 | 旧错 | caroline | D2:8 | 1873 | researching adoption agencies | Caroline's recorded summer plan (from 17 August 2023, turn 910fee9e) was a suggestion to Melanie: a |
| conv-41:37 | conv-41 | Cat 1 | 旧错 | john | D15:1、D15:11 | 1917 | Petition, march, party, visiting veterans hospital | John has taken part in these veterans-related events:  - **Veterans' rights march** — recorded 3 Jul |
| conv-41:184 | conv-41 | Cat 5 | 回归 | 未注入 | 全部已注入 | 1721 | To remember and appreciate those who served | The record doesn't cover Maria's views on art galleries for younger generations. What's on record is |
| conv-41:50 | conv-41 | Cat 3 | 旧错 | john | D26:6、D2:14、D3:5、D4:6 | 1345 | Selfless, family-oriented, passionate, rational | John is described as a family man—his family is his rock and always cheers him on—and as community-m |
| conv-41:67 | conv-41 | Cat 4 | 旧错 | 未注入 | D1:12 | 1674 | Enabled needed repairs and renovations, making the | The record doesn't say. The photo John shared (turn 866792da, 7 April 2023) was captioned as a heart |
| conv-41:45 | conv-41 | Cat 3 | 旧错 | john | D24:3、D7:2 | 1790 | No, he has goals specifically in the U.S. like joi | No clear basis in the record. John's recorded interests are local and national — community meetings, |
| conv-41:6 | conv-41 | Cat 1 | 旧错 | maria | D4:1、D2:1、D19:1、D14:10 | 1816 | homeless shelter, gym, church | Maria has made friends through her church community — church friends at picnics (17 July 2023), hike |
| conv-41:8 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 1890 | Middle-class or wealthy | John's finances appear strained but not destitute. On 10 April 2023 he said his car breaking down th |
| conv-41:17 | conv-41 | Cat 3 | 旧错 | john | 全部已注入 | 1985 | Political science, Public administration, Public a | John's degree field isn't stated in the record. The only related facts: he graduated in April 2023 ( |
| conv-41:90 | conv-41 | Cat 4 | 旧错 | 未注入 | D12:5 | 1182 | education reform and infrastructure development | John’s recent blog research and writing focused on politics and government, including policies and h |

## 六、DeepSeek 实报账单与保护资产核验

- **总计 DeepSeek 结算**：**226,527** Token（离线档案生成 28,785、在线 Chat 179,294、Judge 18,448；未确认请求 **0**，剩余预算 33,473 / 260,000）。
- **保护资产 SHA-256**：初始基线 **183/183**，完整历史清单（含 v4.4/v4.5/v4.5.1/v4.6 及基准缓存）**471/471**（complete=True）。
