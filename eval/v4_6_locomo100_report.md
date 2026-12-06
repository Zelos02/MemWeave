# MemWeave v4.6 · LoCoMo 100 题全量验证报告

状态：**complete**（在线判分 **100/100**）。配置：`enable_episode_index=False`、`enable_query_expansion=False`、增强个人事实抽取（含同语种保持、英文句点分句与否定 `forget` 保护）+ `MERGE` 双轨整理（含非时序冲突原则）+ 在线检索/L3 紧凑序列化优化（`memory_pool=60`、`DENSE_MEMORY_RESERVE=4`、单源 `fact` 原话优先、`L3 900/740` 紧凑归档记忆、多点聚合门控）。`conv-26` 为先导调优语料，`conv-41` 为全程未触碰的留出泛化验证语料。

## 一、全量 100 题与未测 86 题核心对比

### 1.1 全部 100 题（召回列按公共证据交集 75 题统计）

| 策略 | 完成 | Judge 及 Wilson 95% CI | 注入命中 (75) | R@5 (75) | 精排前 R@26 (75) | Chat 均题 / 总 Token | 装配 P50/P95 ms | TTFT P50/P95 ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.6 | 100/100 | 83/100 (83.0%, 74.5%–89.1%) | 63.0% (75) | 60.6% (75) | 60.4% (75) | 1,607.5 / 160,752 | 479.1 / 876.7 (100) | 1,237.7 / 2,829.9 (100) |
| MemWeave v4.5.1 | 100/100 | 82/100 (82.0%, 73.3%–88.3%) | 72.3% (75) | 64.2% (75) | 66.7% (75) | 1,869.8 / 186,985 | 610.6 / 779.8 (100) | 1,717.8 / 3,645.0 (100) |
| MemWeave v4.5-iter3 | 100/100 | 78/100 (78.0%, 68.9%–85.0%) | 72.6% (75) | 64.2% (75) | 66.7% (75) | 1,927.2 / 192,718 | 601.8 / 754.0 (98) | 1,741.0 / 3,670.9 (98) |
| MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 57.1% (75) | 57.1% (75) | — | 471.6 / 47,155 | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 9.7% (75) | 0.3% (75) | — | 2,711.6 / 268,444 | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 98.7% (75) | — | — | 3,347.9 / 334,790 | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |

### 1.2 未测 86 题 / 分语料（`conv-26` 先导 50 题 vs `conv-41` 留出 50 题） / 可回答 80 题 / Cat 5 拒答 20 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 86 题 | MemWeave v4.6 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,609.0 / 138,370 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 74/86 (86.0%, 77.2%–91.8%) | 1,874.4 / 161,199 |
| 未测 86 题 | MemWeave v4.5-iter3 | 86/86 | 69/86 (80.2%, 70.6%–87.3%) | 1,935.8 / 166,475 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 3,196.2 / 274,877 |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 474.0 / 40,761 |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 2,710.8 / 230,422 |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 3,378.9 / 290,582 |
| conv-26 先导 50 题 | MemWeave v4.6 | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 1,608.9 / 80,447 |
| conv-26 先导 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,840.0 / 91,998 |
| conv-26 先导 50 题 | MemWeave v4.5-iter3 | 50/50 | 38/50 (76.0%, 62.6%–85.7%) | 2,040.3 / 102,016 |
| conv-26 先导 50 题 | MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 3,121.2 / 152,937 |
| conv-26 先导 50 题 | Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 477.4 / 23,871 |
| conv-26 先导 50 题 | Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 2,695.9 / 132,098 |
| conv-26 先导 50 题 | Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 2,683.4 / 134,170 |
| conv-41 留出 50 题 | MemWeave v4.6 | 50/50 | 39/50 (78.0%, 64.8%–87.2%) | 1,606.1 / 80,305 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 1,899.7 / 94,987 |
| conv-41 留出 50 题 | MemWeave v4.5-iter3 | 50/50 | 40/50 (80.0%, 67.0%–88.8%) | 1,814.0 / 90,702 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 40/49 (81.6%, 68.6%–90.0%) | 3,254.8 / 159,486 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 33/50 (66.0%, 52.2%–77.6%) | 465.7 / 23,284 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15/50 (30.0%, 19.1%–43.8%) | 2,726.9 / 136,346 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 4,012.4 / 200,620 |
| 可回答 80 题 | MemWeave v4.6 | 79/79 | 62/79 (78.5%, 68.2%–86.1%) | 1,580.5 / 124,860 |
| 可回答 80 题 | MemWeave v4.5.1 | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 1,906.3 / 150,595 |
| 可回答 80 题 | MemWeave v4.5-iter3 | 79/79 | 57/79 (72.2%, 61.4%–80.8%) | 1,965.3 / 155,257 |
| 可回答 80 题 | MemWeave v4.4 | 77/79 | 58/77 (75.3%, 64.6%–83.6%) | 3,358.1 / 258,576 |
| 可回答 80 题 | Naive-RAG | 79/79 | 51/79 (64.6%, 53.6%–74.2%) | 467.7 / 36,952 |
| 可回答 80 题 | Recent-Truncate | 79/79 | 16/79 (20.3%, 12.9%–30.4%) | 2,713.0 / 214,329 |
| 可回答 80 题 | Full-Context | 79/79 | 61/79 (77.2%, 66.8%–85.1%) | 3,339.7 / 263,834 |
| Cat 5 拒答 20 题 | MemWeave v4.6 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,709.1 / 35,892 |
| Cat 5 拒答 20 题 | MemWeave v4.5.1 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,732.9 / 36,390 |
| Cat 5 拒答 20 题 | MemWeave v4.5-iter3 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 1,783.9 / 37,461 |
| Cat 5 拒答 20 题 | MemWeave v4.4 | 21/21 | 21/21 (100.0%, 84.5%–100.0%) | 2,564.1 / 53,847 |
| Cat 5 拒答 20 题 | Naive-RAG | 21/21 | 19/21 (90.5%, 71.1%–97.3%) | 485.9 / 10,203 |
| Cat 5 拒答 20 题 | Recent-Truncate | 20/21 | 19/20 (95.0%, 76.4%–99.1%) | 2,705.8 / 54,115 |
| Cat 5 拒答 20 题 | Full-Context | 21/21 | 20/21 (95.2%, 77.3%–99.2%) | 3,378.9 / 70,956 |

### 1.3 同题配对与 McNemar 精确双侧检验

| 口径 | v4.6 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 100 题 | MemWeave v4.5.1 | 100/100 | 75 | 8–7 | 10 | +1.0pp | 1 |
| 全量 100 题 | MemWeave v4.5-iter3 | 100/100 | 72 | 11–6 | 11 | +5.0pp | 0.332306 |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 72 | 10–7 | 9 | +3.1pp | 0.629059 |
| 全量 100 题 | Naive-RAG | 100/100 | 65 | 18–5 | 12 | +13.0pp | 0.010622 |
| 全量 100 题 | Recent-Truncate | 99/100 | 35 | 47–0 | 17 | +47.5pp | 1.42109e-14 |
| 全量 100 题 | Full-Context | 100/100 | 75 | 8–6 | 11 | +2.0pp | 0.790527 |
| 未测 86 题 | MemWeave v4.5.1 | 86/86 | 67 | 7–7 | 5 | +0.0pp | 1 |
| 未测 86 题 | MemWeave v4.5-iter3 | 86/86 | 63 | 11–6 | 6 | +5.8pp | 0.332306 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 65 | 9–6 | 6 | +3.5pp | 0.607239 |
| 未测 86 题 | Naive-RAG | 86/86 | 59 | 15–5 | 7 | +11.6pp | 0.0413895 |
| 未测 86 题 | Recent-Truncate | 85/86 | 30 | 43–0 | 12 | +50.6pp | 2.27374e-13 |
| 未测 86 题 | Full-Context | 86/86 | 67 | 7–5 | 7 | +2.3pp | 0.774414 |
| conv-41 留出 50 题 | MemWeave v4.5.1 | 50/50 | 36 | 3–5 | 6 | -4.0pp | 0.726562 |
| conv-41 留出 50 题 | MemWeave v4.5-iter3 | 50/50 | 36 | 3–4 | 7 | -2.0pp | 1 |
| conv-41 留出 50 题 | MemWeave v4.4 | 49/50 | 35 | 4–5 | 5 | -2.0pp | 1 |
| conv-41 留出 50 题 | Naive-RAG | 50/50 | 29 | 10–4 | 7 | +12.0pp | 0.179565 |
| conv-41 留出 50 题 | Recent-Truncate | 50/50 | 15 | 24–0 | 11 | +48.0pp | 1.19209e-07 |
| conv-41 留出 50 题 | Full-Context | 50/50 | 34 | 5–3 | 8 | +4.0pp | 0.726562 |

### 1.4 同题 Chat 成本对比（100 题匹配）

| 对照策略 | 同题数 | 对照均题 Token | v4.6 均题 Token | 成本降幅 |
| --- | ---: | ---: | ---: | ---: |
| MemWeave v4.5.1 | 100 | 1,869.8 | 1,607.5 | +14.0% |
| MemWeave v4.4 | 98 | 3,188.0 | 1,611.3 | +49.5% |
| Full-Context | 100 | 3,347.9 | 1,607.5 | +52.0% |

### 1.5 五类题型（全量 100 题）

| 题型 | 题数 | MemWeave v4.6 | MemWeave v4.5.1 | MemWeave v4.5-iter3 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 21 | 14/21 (66.7%) | 13/21 (61.9%) | 12/21 (57.1%) | 12/20 (60.0%) | 5/21 (23.8%) | 2/21 (9.5%) | 15/21 (71.4%) |
| Cat 2 时态 | 20 | 20/20 (100.0%) | 19/20 (95.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 3/20 (15.0%) | 18/20 (90.0%) |
| Cat 3 推理 | 18 | 11/18 (61.1%) | 11/18 (61.1%) | 9/18 (50.0%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 20 | 17/20 (85.0%) | 18/20 (90.0%) | 16/20 (80.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 21 | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

## 二、双语料离线巩固与 MERGE 审计（零原话向量重建）

| 语料 | 轮次 / 会话 | 任务完成 | 零重嵌核验 | 记忆分布 | MERGE 持久化 | 抽取漏斗 |
| --- | --- | --- | --- | --- | --- | --- |
| conv-26 | 838 (419+419) / 19 sess | 419/419 (fail=0) | emb=0, sha=True, pts=419 | act=171(旧139), zh=17, sup=42(旧27) | MERGE=22/22 (multi=22) | raw=225, filt=4 |
| conv-41 | 1326 (663+663) / 32 sess | 663/663 (fail=0) | emb=0, sha=True, pts=663 | act=265(旧237), zh=7, sup=39(旧42) | MERGE=16/17 (multi=16) | raw=317, filt=10 |

## 三、相对 v4.5.1 的修复与回归明细（100 题）

| 题号 | 语料 | 题型 | 变化 | 证据 | 注入 v4.5.1→v4.6 | v4.6 回答摘录 |
| --- | --- | --- | --- | --- | ---: | --- |
| conv-26:2 | conv-26 | Cat 3 | 修复 | D1:9、D1:11 | 50.0% → 50.0% | Caroline's recorded interests point toward **counseling / mental health** (turn 4df9fadb, 8 May 2023) and working with * |
| conv-26:142 | conv-26 | Cat 4 | 修复 | D17:25 | 0.0% → 0.0% | Melanie describes life as being about learning and exploring, and says she’s glad she and Caroline can be on this trip t |
| conv-26:24 | conv-26 | Cat 1 | 修复 | D7:22、D5:4 | 50.0% → 0.0% | Melanie destresses by running — she said on 12 July 2023 that running longer is "a great way to destress and clear my mi |
| conv-26:37 | conv-26 | Cat 1 | 修复 | D8:6; D9:17 | 0.0% → 0.0% | Melanie's most recent recorded painting is a sunset painting she shared on 13 October 2023, which she had painted the we |
| conv-26:61 | conv-26 | Cat 1 | 修复 | D15:16、D11:3 | 50.0% → 100.0% | Melanie has mentioned two acts she saw:  - **Matt Patterson** — the concert she attended for her daughter's birthday; sh |
| conv-41:51 | conv-41 | Cat 2 | 修复 | D27:4 | 100.0% → 100.0% | Maria started volunteering at the homeless shelter about a year before 3 August 2023 — so around 2022. She said she reac |
| conv-41:28 | conv-41 | Cat 1 | 修复 | D15:3、D12:5、D9:8、D1:8 | 0.0% → 25.0% | John's recorded passions center on:  - **Veterans and their rights** — he's said he's "always been passionate about vete |
| conv-41:64 | conv-41 | Cat 3 | 修复 | D32:14、D5:8、D11:10、D27:4 | 0.0% → 0.0% | No record states a specific job Maria plans to pursue. The closest basis is her stated interests — chatting to people, v |
| conv-26:55 | conv-26 | Cat 1 | 回归 | D14:5、D8:6 | 0.0% → 0.0% | **Flowers.** Caroline painted a flower bouquet (turn 07ee984c, 25 Aug 2023), and drawing flowers is one of her favorites |
| conv-26:43 | conv-26 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 33.3% → 0.0% | Caroline makes painting and drawing — including self-portraits, a tree with a bright sun for an art show, and stained gl |
| conv-41:67 | conv-41 | Cat 4 | 回归 | D1:12 | 100.0% → 0.0% | The record doesn't say how the extra funding helped that school. The photo John shared (turn 866792da, 7 April 2023) was |
| conv-41:45 | conv-41 | Cat 3 | 回归 | D24:3、D7:2 | 0.0% → 0.0% | No relevant record. Nothing in the stored facts or turns addresses John's willingness to relocate abroad; his recorded i |
| conv-41:39 | conv-41 | Cat 3 | 回归 | D21:3 | 100.0% → 0.0% | The record doesn't specify a US holiday. It only says the accident happened the day before 3 July 2023 — i.e., 2 July 20 |
| conv-41:35 | conv-41 | Cat 1 | 回归 | D19:23、D18:3 | 100.0% → 100.0% | **Florida, California (with John), Spain, and Oregon** — with a caveat on two of them.  - **Florida** — Maria has a vaca |
| conv-41:90 | conv-41 | Cat 4 | 回归 | D12:5 | 100.0% → 0.0% | John’s blog research and writing focused on politics and government, including policies and his ideas for raising awaren |

## 四、剩余错题逐题清单（100 题）

| 题号 | 语料 | 题型 | 相对 v4.5.1 | 缺失证据 | Chat Token | 参考 | v4.6 回答摘录 |
| --- | --- | --- | --- | --- | ---: | --- | --- |
| conv-26:69 | conv-26 | Cat 3 | 旧错 | D13:16、D7:4 | 1274 | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring and kind-hearted, based on her comment that Caroline has "suc |
| conv-26:66 | conv-26 | Cat 1 | 旧错 | D16:4 | 1624 | Roast marshmallows, tell stories | Melanie hikes and explores forests with her family, which she sees as a way to connect with nature and bond wi |
| conv-26:59 | conv-26 | Cat 3 | 旧错 | 全部已注入 | 1588 | Somewhat, but not extremely religious | No clear basis to call Caroline religious. The record shows she made a stained glass window "for a local churc |
| conv-26:55 | conv-26 | Cat 1 | 回归 | D14:5、D8:6 | 1670 | Sunsets | **Flowers.** Caroline painted a flower bouquet (turn 07ee984c, 25 Aug 2023), and drawing flowers is one of her |
| conv-26:85 | conv-26 | Cat 4 | 旧错 | D2:8 | 1676 | researching adoption agencies | Caroline suggested a summer plan in her 17 August 2023 session: a family outing, or something special just for |
| conv-26:43 | conv-26 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 1592 | abstract art | Caroline makes painting and drawing — including self-portraits, a tree with a bright sun for an art show, and |
| conv-41:37 | conv-41 | Cat 1 | 旧错 | D15:1、D15:11 | 1718 | Petition, march, party, visiting veterans hospital | John has participated in:  - **A veterans' rights march** — recorded 3 July 2023 (turn 8592ac28), where he sai |
| conv-41:47 | conv-41 | Cat 1 | 旧错 | D25:13、D10:1 | 1636 | Weight training, Circuit training, Kickboxing, yog | John has done weight training, kickboxing, taekwondo, and yoga — the latter being part of his daily routine (t |
| conv-41:50 | conv-41 | Cat 3 | 旧错 | D26:6、D2:14、D3:5、D4:6 | 1176 | Selfless, family-oriented, passionate, rational | John is described as family-oriented (family is his "rock"), positive and solution-focused in hard times, comm |
| conv-41:67 | conv-41 | Cat 4 | 回归 | D1:12 | 1698 | Enabled needed repairs and renovations, making the | The record doesn't say how the extra funding helped that school. The photo John shared (turn 866792da, 7 April |
| conv-41:45 | conv-41 | Cat 3 | 回归 | D24:3、D7:2 | 1551 | No, he has goals specifically in the U.S. like joi | No relevant record. Nothing in the stored facts or turns addresses John's willingness to relocate abroad; his |
| conv-41:39 | conv-41 | Cat 3 | 回归 | D21:3 | 1582 | Independence Day | The record doesn't specify a US holiday. It only says the accident happened the day before 3 July 2023 — i.e., |
| conv-41:35 | conv-41 | Cat 1 | 回归 | 全部已注入 | 1817 | Oregon, Florida | **Florida, California (with John), Spain, and Oregon** — with a caveat on two of them.  - **Florida** — Maria |
| conv-41:6 | conv-41 | Cat 1 | 旧错 | D4:1、D2:1、D19:1、D14:10 | 1600 | homeless shelter, gym, church | Maria has made friends through her church community — she's done picnics, camping, hiking, and community work |
| conv-41:8 | conv-41 | Cat 3 | 旧错 | 全部已注入 | 1715 | Middle-class or wealthy | John's finances appear strained but not destitute. On 10 April 2023 he told Maria his car broke down the previ |
| conv-41:17 | conv-41 | Cat 3 | 旧错 | 全部已注入 | 1805 | Political science, Public administration, Public a | John's degree field isn't stated in the record. The only related facts: he graduated (certificate photo, 2 Apr |
| conv-41:90 | conv-41 | Cat 4 | 回归 | D12:5 | 1148 | education reform and infrastructure development | John’s blog research and writing focused on politics and government, including policies and his ideas for rais |

## 五、分语料实报账单与保护资产核验

- **conv-26 (iter3 online reuse)**：DeepSeek 结算 **89,321** Token（巩固 0、Chat 80,447、Judge 8,874；未确认请求 **0**，剩余预算 340,679 / 430,000）。
- **conv-41 (rebuild + online)**：DeepSeek 结算 **517,717** Token（巩固 428,441、Chat 80,305、Judge 8,971；未确认请求 **0**，剩余预算 162,283 / 680,000）。
- **保护资产 SHA-256（`conv-41` 阶段核验）**：初始基线 **183/183**，完整历史清单 **445/445**（complete=True）。
