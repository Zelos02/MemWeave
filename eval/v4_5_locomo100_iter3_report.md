# MemWeave v4.5-iter3 LoCoMo-100 同库评测

**100 题全量已判分 100/100。** 使用 `conv-26` 和 `conv-41` 的冻结题集与权威库临时副本。本次发送 MemWeave v4.5 请求。各对照列复用冻结 v4.4 逐题结果。

## 零 DeepSeek 本地验证

pytest 通过 579 项，跳过 0 项，失败 0 项。v4.5 首轮装配 100 题均值 1,339.0 Token。98 道同题 v4.4 / v4.5 分别为 1,740.1 / 1,339.7 Token。高置信直答 40/100，低证据免工具 0/100。

| 样本 | 指标 | 有效题数 | v4.4 | v4.5 |
| --- | --- | ---: | ---: | ---: |
| 全量可比题 | 精排前召回 | 75 | 65.7% | 74.7% |
| 全量可比题 | 主证据 R@5 | 75 | 57.9% | 64.2% |
| 全量可比题 | 首轮注入命中 | 75 | 61.0% | 70.6% |
| 19 道旧错题 | 精排前召回 | 19 | 19.7% | 44.7% |
| 19 道旧错题 | 主证据 R@5 | 19 | 19.7% | 31.6% |
| 19 道旧错题 | 首轮注入命中 | 19 | 19.7% | 48.7% |
| 14 道旧缺证据题 | 精排前召回 | 14 | 16.1% | 39.3% |
| 14 道旧缺证据题 | 主证据 R@5 | 14 | 16.1% | 32.1% |
| 14 道旧缺证据题 | 首轮注入命中 | 14 | 16.1% | 51.8% |

用户批准的校准门槛为直答至少 40/100、首轮本地均费不超过 1,350 Token、配对注入召回至少 70.56%。

首轮装配使用本地计数。检索复用冻结的查询向量与已记录的精排响应。全入池的精排前召回包含 v4.5 扩大入池后的候选。

## 25 题金丝雀门禁

**未通过**。已判分 22/25。v4.4 与 v4.5 在已判交集上分别答对 5 和 12 题。已判旧错修复 7/17，已判旧对回归 0/5，净修复 7 题。

配对 Chat 均题 v4.4／v4.5 分别为 3,541.2／2,200.6 Token。原金丝雀实测覆盖不足 25 题，加权成本门槛未满足。本轮金丝雀 Chat 与 Judge 实报 54,768 Token。

加权分层包含全部旧错题、旧工具救场答对题、旧 Cat 2/5 答对题及其余题。两道冻结 MemWeave 缺失判定题在成本外推中归入其余组。金丝雀成本门槛要求同题均费下降至少 20.0%，且加权估算不超过 2,000 Token。

| 门禁 | 状态 |
| --- | --- |
| `all_25_judged` | 待满足 |
| `regressions_at_most_1` | 通过 |
| `projected_full_mean_at_most_2000` | 待满足 |
| `no_consolidation` | 通过 |
| `protected_sha256_match` | 通过 |
| `net_repaired_at_least_6` | 通过 |
| `canary_mean_at_least_20pct_lower` | 通过 |
| `deepseek_within_65000` | 通过 |
| `no_raw_turn_embeddings` | 通过 |
| `sha256_187_of_187` | 通过 |

## 阶段 2 人工放行

原金丝雀门禁未通过，按用户明确授权继续全量。运行复用同签名检查点中的 22 道已判题及可重放的请求回执，新增判分 78 题。原金丝雀待判题为 `conv-41:151`、`conv-41:41`、`conv-41:64`。
开始续跑时 DeepSeek 已实报 54,768 Token，续跑后的累计硬上限为 245,000 Token。原金丝雀判定与实报账单一并保留。

## 全量与未测子集

| 题集 | 策略 | 完成 | Judge 正确率及 Wilson 95% CI | 规则正确率 | 注入命中 (n) | Primary R@5 (n) | 精排前 R@26 (n) | Chat 均题 / 总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 100 题 | MemWeave v4.5 | 100/100 | 78/100 (78.0%, 68.9%–85.0%) | 44/100 (44.0%) | 72.1% (77) | 63.3% (77) | 66.4% (77) | 1,927.2 / 192,718 (100) | 601.8 / 754.0 (98) | 1,741.0 / 3,670.9 (98) |
| 全量 100 题 | MemWeave v4.4 | 98/100 | 79/98 (80.6%, 71.7%–87.2%) | 40/98 (40.8%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,188.0 / 312,423 (98) | 589.9 / 1,121.7 (98) | 1,824.0 / 4,937.5 (98) |
| 全量 100 题 | Naive-RAG | 100/100 | 70/100 (70.0%, 60.4%–78.1%) | 45/100 (45.0%) | 55.9% (77) | 55.9% (77) | — | 471.6 / 47,155 (100) | 348.9 / 914.2 (100) | 1,187.6 / 2,778.7 (100) |
| 全量 100 题 | Recent-Truncate | 99/100 | 35/99 (35.4%, 26.6%–45.2%) | 25/99 (25.3%) | 9.4% (77) | 0.3% (77) | — | 2,711.6 / 268,444 (99) | 0.6 / 0.8 (99) | 808.4 / 1,796.5 (99) |
| 全量 100 题 | Full-Context | 100/100 | 81/100 (81.0%, 72.2%–87.5%) | 51/100 (51.0%) | 98.7% (77) | — | — | 3,347.9 / 334,790 (100) | 1.0 / 1.7 (100) | 4,981.7 / 10,729.2 (100) |
| 未测 86 题 | MemWeave v4.5 | 86/86 | 69/86 (80.2%, 70.6%–87.3%) | 39/86 (45.3%) | 77.6% (65) | 70.3% (65) | 70.0% (65) | 1,935.8 / 166,475 (86) | 599.1 / 748.8 (84) | 1,741.0 / 3,595.5 (84) |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 71/86 (82.6%, 73.2%–89.1%) | 37/86 (43.0%) | 71.5% (65) | 62.2% (65) | 68.8% (65) | 3,196.2 / 274,877 (86) | 593.9 / 1,087.7 (86) | 1,824.0 / 4,943.1 (86) |
| 未测 86 题 | Naive-RAG | 86/86 | 64/86 (74.4%, 64.3%–82.5%) | 42/86 (48.8%) | 59.7% (65) | 59.7% (65) | — | 474.0 / 40,761 (86) | 359.3 / 904.0 (86) | 1,180.2 / 2,616.8 (86) |
| 未测 86 题 | Recent-Truncate | 85/86 | 30/85 (35.3%, 26.0%–45.9%) | 22/85 (25.9%) | 11.2% (65) | 0.4% (65) | — | 2,710.8 / 230,422 (85) | 0.6 / 0.8 (85) | 818.1 / 1,753.8 (85) |
| 未测 86 题 | Full-Context | 86/86 | 72/86 (83.7%, 74.5%–90.0%) | 47/86 (54.7%) | 98.5% (65) | — | — | 3,378.9 / 290,582 (86) | 1.1 / 1.7 (86) | 4,946.5 / 10,729.2 (86) |

证据指标以有标注且可计算的题为分母，精排前召回采用两版共同的 R@26。全文策略没有精排名次。缺失的 Judge 判定保留为空。

v4.5 有 2 题复用原样请求回执。装配和 TTFT 百分位以记录了完整耗时的题为分母。

## 四策略与五策略交集

冻结四策略交集要求 v4.4、Naive-RAG、Recent-Truncate 和 Full-Context 均有 Judge 判定。五策略交集再要求 v4.5 有判定。

| 题集 | 策略 | 完成 | Judge 正确率及 Wilson 95% CI | 规则正确率 | 注入命中 (n) | Primary R@5 (n) | 精排前 R@26 (n) | Chat 均题 / 总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 冻结四策略交集 · 全量 97 题 | MemWeave v4.5 | 97/97 | 76/97 (78.4%, 69.2%–85.4%) | 43/97 (44.3%) | 72.6% (75) | 64.2% (75) | 66.7% (75) | 1,916.1 / 185,859 (97) | 601.1 / 750.3 (95) | 1,738.1 / 3,481.4 (95) |
| 冻结四策略交集 · 全量 97 题 | MemWeave v4.4 | 97/97 | 78/97 (80.4%, 71.4%–87.1%) | 39/97 (40.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,197.7 / 310,178 (97) | 592.7 / 1,122.4 (97) | 1,845.9 / 4,938.0 (97) |
| 冻结四策略交集 · 全量 97 题 | Naive-RAG | 97/97 | 69/97 (71.1%, 61.4%–79.2%) | 45/97 (46.4%) | 57.1% (75) | 57.1% (75) | — | 471.5 / 45,733 (97) | 352.8 / 917.2 (97) | 1,194.6 / 2,791.8 (97) |
| 冻结四策略交集 · 全量 97 题 | Recent-Truncate | 97/97 | 35/97 (36.1%, 27.2%–46.0%) | 25/97 (25.8%) | 9.7% (75) | 0.3% (75) | — | 2,711.3 / 262,992 (97) | 0.6 / 0.8 (97) | 810.1 / 1,812.5 (97) |
| 冻结四策略交集 · 全量 97 题 | Full-Context | 97/97 | 79/97 (81.4%, 72.6%–87.9%) | 51/97 (52.6%) | 98.7% (75) | — | — | 3,354.8 / 325,413 (97) | 1.1 / 1.7 (97) | 4,946.5 / 10,729.2 (97) |
| 冻结四策略交集 · 未测 85 题 | MemWeave v4.5 | 85/85 | 68/85 (80.0%, 70.3%–87.1%) | 38/85 (44.7%) | 77.6% (65) | 70.3% (65) | 70.0% (65) | 1,938.1 / 164,740 (85) | 600.9 / 748.8 (83) | 1,744.0 / 3,614.1 (83) |
| 冻结四策略交集 · 未测 85 题 | MemWeave v4.4 | 85/85 | 70/85 (82.4%, 72.9%–89.0%) | 36/85 (42.4%) | 71.5% (65) | 62.2% (65) | 68.8% (65) | 3,207.4 / 272,632 (85) | 595.1 / 1,088.9 (85) | 1,845.9 / 4,943.6 (85) |
| 冻结四策略交集 · 未测 85 题 | Naive-RAG | 85/85 | 63/85 (74.1%, 63.9%–82.2%) | 42/85 (49.4%) | 59.7% (65) | 59.7% (65) | — | 473.8 / 40,271 (85) | 360.1 / 905.9 (85) | 1,179.8 / 2,620.2 (85) |
| 冻结四策略交集 · 未测 85 题 | Recent-Truncate | 85/85 | 30/85 (35.3%, 26.0%–45.9%) | 22/85 (25.9%) | 11.2% (65) | 0.4% (65) | — | 2,710.8 / 230,422 (85) | 0.6 / 0.8 (85) | 818.1 / 1,753.8 (85) |
| 冻结四策略交集 · 未测 85 题 | Full-Context | 85/85 | 71/85 (83.5%, 74.2%–89.9%) | 47/85 (55.3%) | 98.5% (65) | — | — | 3,387.2 / 287,908 (85) | 1.1 / 1.7 (85) | 4,946.5 / 10,729.2 (85) |
| 五策略交集 · 全量 97 题 | MemWeave v4.5 | 97/97 | 76/97 (78.4%, 69.2%–85.4%) | 43/97 (44.3%) | 72.6% (75) | 64.2% (75) | 66.7% (75) | 1,916.1 / 185,859 (97) | 601.1 / 750.3 (95) | 1,738.1 / 3,481.4 (95) |
| 五策略交集 · 全量 97 题 | MemWeave v4.4 | 97/97 | 78/97 (80.4%, 71.4%–87.1%) | 39/97 (40.2%) | 67.3% (75) | 57.9% (75) | 65.7% (75) | 3,197.7 / 310,178 (97) | 592.7 / 1,122.4 (97) | 1,845.9 / 4,938.0 (97) |
| 五策略交集 · 全量 97 题 | Naive-RAG | 97/97 | 69/97 (71.1%, 61.4%–79.2%) | 45/97 (46.4%) | 57.1% (75) | 57.1% (75) | — | 471.5 / 45,733 (97) | 352.8 / 917.2 (97) | 1,194.6 / 2,791.8 (97) |
| 五策略交集 · 全量 97 题 | Recent-Truncate | 97/97 | 35/97 (36.1%, 27.2%–46.0%) | 25/97 (25.8%) | 9.7% (75) | 0.3% (75) | — | 2,711.3 / 262,992 (97) | 0.6 / 0.8 (97) | 810.1 / 1,812.5 (97) |
| 五策略交集 · 全量 97 题 | Full-Context | 97/97 | 79/97 (81.4%, 72.6%–87.9%) | 51/97 (52.6%) | 98.7% (75) | — | — | 3,354.8 / 325,413 (97) | 1.1 / 1.7 (97) | 4,946.5 / 10,729.2 (97) |
| 五策略交集 · 未测 85 题 | MemWeave v4.5 | 85/85 | 68/85 (80.0%, 70.3%–87.1%) | 38/85 (44.7%) | 77.6% (65) | 70.3% (65) | 70.0% (65) | 1,938.1 / 164,740 (85) | 600.9 / 748.8 (83) | 1,744.0 / 3,614.1 (83) |
| 五策略交集 · 未测 85 题 | MemWeave v4.4 | 85/85 | 70/85 (82.4%, 72.9%–89.0%) | 36/85 (42.4%) | 71.5% (65) | 62.2% (65) | 68.8% (65) | 3,207.4 / 272,632 (85) | 595.1 / 1,088.9 (85) | 1,845.9 / 4,943.6 (85) |
| 五策略交集 · 未测 85 题 | Naive-RAG | 85/85 | 63/85 (74.1%, 63.9%–82.2%) | 42/85 (49.4%) | 59.7% (65) | 59.7% (65) | — | 473.8 / 40,271 (85) | 360.1 / 905.9 (85) | 1,179.8 / 2,620.2 (85) |
| 五策略交集 · 未测 85 题 | Recent-Truncate | 85/85 | 30/85 (35.3%, 26.0%–45.9%) | 22/85 (25.9%) | 11.2% (65) | 0.4% (65) | — | 2,710.8 / 230,422 (85) | 0.6 / 0.8 (85) | 818.1 / 1,753.8 (85) |
| 五策略交集 · 未测 85 题 | Full-Context | 85/85 | 71/85 (83.5%, 74.2%–89.9%) | 47/85 (55.3%) | 98.5% (65) | — | — | 3,387.2 / 287,908 (85) | 1.1 / 1.7 (85) | 4,946.5 / 10,729.2 (85) |

## 同题配对检验

| 题集 | v4.5 对照 | 有效配对 | 双对 | v4.5 独赢 | 对照独赢 | 双错 | 净百分点 | McNemar 精确双侧 p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量 | MemWeave v4.4 | 98/100 | 70 | 7 | 9 | 12 | -2.0 | 0.803619 |
| 全量 | Naive-RAG | 100/100 | 63 | 15 | 7 | 15 | +8.0 | 0.133801 |
| 全量 | Recent-Truncate | 99/100 | 30 | 47 | 5 | 17 | +42.4 | 1.28482e-09 |
| 全量 | Full-Context | 100/100 | 69 | 9 | 12 | 10 | -3.0 | 0.663624 |
| 未测 86 题 | MemWeave v4.4 | 86/86 | 63 | 6 | 8 | 9 | -2.3 | 0.790527 |
| 未测 86 题 | Naive-RAG | 86/86 | 57 | 12 | 7 | 10 | +5.8 | 0.359283 |
| 未测 86 题 | Recent-Truncate | 85/86 | 25 | 43 | 5 | 12 | +44.7 | 1.36805e-08 |
| 未测 86 题 | Full-Context | 86/86 | 61 | 8 | 11 | 6 | -3.5 | 0.647606 |

配对检验使用两策略均获冻结 Judge 判定的题。Wilson 和 McNemar 按题计算，p 值未经多重比较校正。样本覆盖两段固定对话。

### 相对 v4.4 的同题修复与回归

在 98 道都有判分的题中，修复 7、回归 9，净修复 -2。

修复题 `conv-26:2`、`conv-26:134`、`conv-26:52`、`conv-41:47`、`conv-41:3`、`conv-41:67`、`conv-41:45`。

回归题 `conv-26:142`、`conv-26:88`、`conv-26:140`、`conv-26:30`、`conv-26:37`、`conv-41:39`、`conv-41:35`、`conv-41:6`、`conv-41:17`。

## 五类题型

| 题型 | MemWeave v4.5 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 12/21 (57.1%) | 12/20 (60.0%) | 5/21 (23.8%) | 2/21 (9.5%) | 15/21 (71.4%) |
| Cat 2 时态 | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 3/20 (15.0%) | 18/20 (90.0%) |
| Cat 3 推理 | 9/18 (50.0%) | 9/17 (52.9%) | 10/18 (55.6%) | 7/18 (38.9%) | 9/18 (50.0%) |
| Cat 4 单跳 | 16/20 (80.0%) | 17/20 (85.0%) | 16/20 (80.0%) | 4/20 (20.0%) | 19/20 (95.0%) |
| Cat 5 拒答 | 21/21 (100.0%) | 21/21 (100.0%) | 19/21 (90.5%) | 19/20 (95.0%) | 20/21 (95.2%) |

按题型的配对比较。表中独赢顺序为 v4.5／对照，p 值为 McNemar 精确双侧检验。

| 题型 | 对照 | 同题数 | v4.5／对照独赢 | 净百分点 | p |
| --- | --- | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | MemWeave v4.4 | 20/21 | 3／3 | +0.0 | 1 |
| Cat 1 多跳 | Full-Context | 21/21 | 3／6 | -14.3 | 0.507812 |
| Cat 2 时态 | MemWeave v4.4 | 20/20 | 0／0 | +0.0 | 1 |
| Cat 2 时态 | Full-Context | 20/20 | 2／0 | +10.0 | 0.5 |
| Cat 3 推理 | MemWeave v4.4 | 17/18 | 2／3 | -5.9 | 1 |
| Cat 3 推理 | Full-Context | 18/18 | 2／2 | +0.0 | 1 |
| Cat 4 单跳 | MemWeave v4.4 | 20/20 | 2／3 | -5.0 | 1 |
| Cat 4 单跳 | Full-Context | 20/20 | 1／4 | -15.0 | 0.375 |
| Cat 5 拒答 | MemWeave v4.4 | 21/21 | 0／0 | +0.0 | 1 |
| Cat 5 拒答 | Full-Context | 21/21 | 1／0 | +4.8 | 1 |

## 工具使用

| 版本 | 判分题 | 免工具门控合计 | 高置信直答 | 低证据免工具 | 精简两工具 | `tc > 0` | `tc = 0` | `tc > 0` 均题 Chat | `tc = 0` 均题 Chat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.5 | 100 | 40/100 (40.0%) | 40/100 (40.0%) | 0/100 (0.0%) | 39/100 (39.0%) | 12/100 (12.0%) | 88/100 (88.0%) | 3,955.2 | 1,650.6 |
| MemWeave v4.4 | 98 | — | — | — | — | 27/98 (27.6%) | 71/98 (72.4%) | 5,741.0 | 2,217.1 |

| v4.5 组别 | Judge 正确率 | 均题 Chat Token |
| --- | ---: | ---: |
| 全部门控直答 | 31/40 (77.5%) | 1,364.7 |
| 高置信直答 | 31/40 (77.5%) | 1,364.7 |
| 低证据直答 | — | — |
| 实际调用工具 | 7/12 (58.3%) | 3,955.2 |
| 零工具调用 | 71/88 (80.7%) | 1,650.6 |

| 同题实报成本 | 对照 | 配对题数 | 对照均费 | v4.5 均费 | 降幅 |
| --- | --- | ---: | ---: | ---: | ---: |
| 全量交集 | MemWeave v4.4 | 98 | 3,188.0 | 1,914.2 | 40.0% |
| 未测子集交集 | MemWeave v4.4 | 86 | 3,196.2 | 1,935.8 | 39.4% |
| 全量交集 | Full-Context | 100 | 3,347.9 | 1,927.2 | 42.4% |
| 未测子集交集 | Full-Context | 86 | 3,378.9 | 1,935.8 | 42.7% |

实际调用工具组均费降幅 31.1%，零工具调用组均费降幅 25.6%。按各版本的实际调用状态分组计算。

## v4.5 错题归因

| 题号 | Cat | v4.4 对照 | 自动归因 | 缺失或截断证据 | 人工复核 | 参考 | v4.5 回答 |
| --- | ---: | --- | --- | --- | --- | --- | --- |
| `conv-26:142` | 4 | 新回归 | 可观测联合候选缺少部分或全部标注来源 | D17:25 (channel_limit) | 检索与跨会话多值 · Caroline 在 D17:25 直接将旅程描述为持续学习和成长的冒险。该原话在重排前通道排第 43 位被裁，未有对应整理记忆，工具也未补回。模型只从早期的相互鼓励原话概括为支持彼此。 · D17:25 · 冻结原话、权威库副本、turn_channel 和逐题工具 trace | An ongoing adventure of learning and growing. | They describe it as a mutual, supportive partnership. Melanie framed it as joining Caroline's journey and keeping each other motivated: "Let's keep motivating and helping each other out as we journey through life" (turn d8057ac7, 9 June 2023). Caroline said, "It means a lot having you in my corner. Appreciate our friendship!" (turn affd9821, 17 August 2023), and Melanie replied, "You've always been there for me" (turn 5ecc19c0, same date).  Gap: no single joint statement defining their "journey" beyond these friendship/support remarks. |
| `conv-26:88` | 4 | 新回归 | 标注原话全部进入上下文，冻结 Judge 判为错误 | — | 装配证据缺口 · 按来源 ID，D2:14 已完整注入。实际输入是整理记忆，保留单亲领养与接受挑战，但省掉了原话中最重要的为需要的孩子建立家庭。原话在通道第 50 位被裁，模型采用较晚的领养面谈进展。 · D2:14 · 冻结原话、权威库副本的 caroline_single_parent_adoption 与 turn_channel 记录 | creating a family for kids who need one | Caroline is excited about passing the adoption agency interviews, which she described as "a big move towards my goal of having a family" (turn 73b92614, 22 Oct 2023). She also frames adoption as "a way of giving back and showing love and acceptance" (turn 484d92ed). |
| `conv-26:140` | 4 | 新回归 | 标注原话全部进入上下文，冻结 Judge 判为错误 | — | 回答或证据关联 · 完整注入的 D17:19 将诗歌朗读和标语图注放在同一轮。回答确实复述了 Trans Lives Matter，但又以无法确认该标语是否是朗读会海报为由否定答案，官方 Judge 判错。 · D17:19 · 冻结原话含图注、L3 注入记录及逐题回答 | "Trans Lives Matter" | The record doesn't say what the posters at the poetry reading said. The only related evidence is Caroline's mention of attending a poetry reading "last Fri" (relative to 13 October 2023, so 6 October 2023) and a transgender poetry reading where people shared their stories (turn f1aaaece-257a-4662-842e-7cefad0d22f5); the shared image caption there describes a sign reading "trans lives matter," but it isn't identified as a poster at the reading. |
| `conv-26:69` | 3 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D16:18、D13:16、D7:4 (channel_limit) | 检索与跨会话多值 · 三个标注原话分别支持体贴、真诚和有干劲，均无冻结整理记忆且均未注入。回答援引另一条原话概括为关心他人，未汇总三个来源。 · D16:18、D13:16、D7:4 · 冻结原话、权威库副本及逐题注入记录 | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring and supportive. In a 25 May 2023 turn, Melanie told Caroline, "You have such a caring heart" (turn_id d60aec08-9982-4462-a219-2bdb8624cf30). Caroline's own statements—that supportive friends "make everything worth it" and that she wants to help people have someone to talk to—are consistent with that, though they're Caroline's self-description, not Melanie's. |
| `conv-26:66` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D16:4 (channel_limit) | 回答或证据关联 · 已注入 D10:12 的整理记忆，明确包含烤棉花糖和围着营火讲故事。该来源称活动为家庭露营，模型按题干的远足措辞选择了另一段登山经历。补充佐证 D16:4 未进精排。 · D10:12、D16:4 · 权威库副本中活动原话及冻结整理记忆、逐题回答 | Roast marshmallows, tell stories | Melanie hikes with her family in the mountains and explores forests; on a family outing they hiked and enjoyed an amazing view from the top (turn 73f2b88f-ea38-4774-942d-0223770fba76). |
| `conv-26:30` | 3 | 新回归 | 无完整可对照的官方证据标注 | — | 回答或证据关联 · 冻结题目未列标注来源。回答开头写 Yes，随后明确说 Melanie 是支持者而非自我认定的成员，首句与正文极性冲突。 · 冻结题目及逐题回答 | Likely no, she does not refer to herself as part of it | Yes. Melanie is a supportive ally rather than a member herself: she praises Caroline's transgender journey and LGBTQ advocacy (turn 8c87b3ab, 9 June 2023) and backs her work giving voice to the trans community (turn 780361ab). The record shows no statement that Melanie identifies as LGBTQ, so "ally" is the grounded characterization. |
| `conv-26:59` | 3 | 旧错 | v4.4 人工复核记录了官方标注与参考结论之间的证据缺口 | — | 参考答案争议 · 两条标注证据均完整注入。为教堂制作彩窗及与宗教保守人士发生冲突可支持不同解读，无法唯一推出宗教虔诚程度。保留官方判错。 · D12:1、D14:19 · v4.4 人工复核、冻结原话及逐题回答 | Somewhat, but not extremely religious | The record doesn't establish that Caroline is religious. She made stained glass for a local church (turn a94f8755) and values "love, faith and strength" from her grandmother's necklace (turn 719876e2), but she also describes being upset by "religious conservatives" on a hike (turn a668827c). These are not evidence of personal religious belief, so the answer is unavailable. |
| `conv-26:24` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D5:4 (channel_limit) | 检索与跨会话多值 · 跑步解压的原话完整注入。另一会话的陶艺原话把上课比作疗愈，但在重排前通道上限处被裁，权威库没有从该原话生成整理记忆。 · D7:22、D5:4 · 冻结原话、权威库副本及 turn_channel 记录 | Running, pottery | Melanie destresses by running — she says she's "been running farther to de-stress, which has been great for my headspace" (turn b892916c, 12 July 2023). She also carves out daily me-time with reading or playing violin (turn 47acb159, 25 May 2023). |
| `conv-26:76` | 1 | 旧错 | 标注原话全部进入上下文，冻结 Judge 判为错误 | — | 回答或证据关联 · D18:15 的步道图注经前两轮补齐完整注入，D18:17 的“昨天”也完整注入。承接照片的 D18:16 因邻轮预算未进入上下文，回答未把步道照片、回指和 10 月 20 日的记录日连成 10 月 19 日。 · D18:15、D18:16、D18:17 · 冻结原话含图注、backreference_assembly 与 adjacent_assembly 记录 | 19 October 2023 | The record doesn't give a hike date after the roadtrip. The only hike Melanie mentions is the June 2023 camping trip (turn 73f2b88f), which predates the roadtrip weekend described on 20 October 2023 (turn d07320db). The 17 August hike was Caroline's, not Melanie's (turn a668827c). |
| `conv-26:85` | 4 | 旧错 | 标注原话全部进入上下文，冻结 Judge 判为错误 | — | 回答或证据关联 · 五月的直接问答已按相邻顺序完整注入，回答选了八月另一段同样明确提及这个夏天的出游提议。官方参考只接受五月的领养机构计划。属于候选答案选择分歧，原话并未丢失。 · D2:7、D2:8、D12:17 · 五月冻结原话、八月 17 日被引原话及逐题注入记录 | researching adoption agencies | Caroline suggested a family outing or something special "just us two" for this summer, to catch up and explore nature (turn 910fee9e, recorded 17 Aug 2023). That was a tentative suggestion, not a confirmed plan. No other summer plans for Caroline are recorded. |
| `conv-26:37` | 1 | 新回归 | 无完整可对照的官方证据标注 | D8:6; D9:17 | 参考答案争议 · 冻结清单把 D8:6 与 D9:17 合写成一个证据字段，未改变官方计分。七月 D8:6 图注确实是日落，但其原话被非活跃保护过滤；D9:17 排到装配后被预算裁。回答采用了八月至十月更晚的画作，未限定时间的 recently 与只接受七月日落之间存在参考歧义。 · D8:6、D9:17、D13:10、D17:16 · 冻结证据字段、原话日期和图注、inactive_superseded_guard 及 l3_budget_cap 记录 | sunset | Melanie recently painted a horse on a wooden wall (recorded 23 August 2023). She also shared a sunflower painting on canvas (25 August 2023) and an abstract painting with a blue background (13 October 2023). |
| `conv-26:61` | 1 | 旧错 | 部分或全部标注原话未进入上下文 | D11:3 (retrieval_limit) | 检索与跨会话多值 · Summer Sounds 的 D15:16 完整注入，Matt Patterson 的 D11:3 未进精排池，也未被工具补回。两个演出事实在权威库中均无源自该原话的整理记忆。 · D15:16、D11:3 · 冻结原话及权威库副本、重排池与工具注入记录 | Summer Sounds, Matt Patterson | Melanie has mentioned seeing the band **"Summer Sounds"** — she described them playing an awesome pop song that got everyone dancing and singing (turn 264545af, 28 Aug 2023). She also attended a concert for her daughter's birthday the night before 14 Aug 2023, but the artist isn't named in the record (turn 8eca05ca).  Gap: no other named artists/bands are recorded for Melanie. |
| `conv-41:37` | 1 | 无旧判分 | 可观测联合候选缺少部分或全部标注来源 | D15:1 (channel_limit)、D15:11 (deduped_source, retrieval_limit) | 检索与跨会话多值 · 游行、探访退伍军人医院和 5K 慈善跑的证据完整保留。发起请愿的原话停在通道第 30 位，聚会整理记忆停在短名单第 39 位，未汇入回答。v4.4 缺少此题的判分记录。 · D15:1、D15:11、D21:22、D24:1、D29:4 · 冻结原话、权威库副本及 turn_channel / shortlist 记录 | Petition, march, party, visiting veterans hospital, 5K charity run | John participated in a veterans' rights march (recorded 3 July 2023, turn 8592ac28) and set up a neighborhood 5K charity run to help veterans and their families (recorded 9 August 2023, turn 17532452). He also visited a veterans' hospital around early July 2023 (memory sourced from 17 July 2023). |
| `conv-41:50` | 3 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D26:6 (l0_slot_cap)、D2:14、D3:5、D4:6 | v4.6 离线合并候选 · 四条标注原话均未注入。D2:14 的家庭重要性所在槽位，早期三个版本强调家庭时间或支持，活跃版本只保留户外活动偏好。这些信息可兼容，存在实际替换。其余救援、志愿服务和冷静求助证据还需跨会话召回。 · D26:6、D2:14、D3:5、D4:6 · 权威库副本的 john_family_time_preference v1–v4 和逐题 trace | Selfless, family-oriented, passionate, rational | John is described in the record as:  - **Family-oriented**: has a wife and kids; values family support ("Even when times are hard, they always have my back") and balance ("finding that balance and making those moments count"). - **Ambitious about growth**: sees his current role as "a stepping stone for bigger things"; believes in pushing through harder things to keep improving. - **Work**: assistant manager (as of 16 June 2023). - **Physically active**: has done weight training, which he calls "challenging but peaceful, kinda like yoga." - **Values-driven**: respect and support for the military/veterans, helping those in need, and standing up for what he believes in. - **Organized about time**: wants to "organize my time and make sure I'm there for the important things." - **Volunteering**: planning to make a list of organizations matching his beliefs and reach out for more info (a stated plan, not confirmed action).  Gap: no recorded details on his specific age, job history beyond assistant manager, or which organizations he actually contacted. |
| `conv-41:28` | 1 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D15:3 (inactive_superseded_guard)、D12:5 (l0_slot_cap)、D9:8、D1:8 (inactive_superseded_guard) | 检索与跨会话多值 · 回答通过非标注来源找到了退伍军人支持，但漏掉学校与基础设施。冻结活跃政治关注记忆已在同一条目保留这两项，且退伍军人支持另有活跃记忆。需跨槽位合并召回，没有发现现行政治槽位覆盖掉这两个值。 · D15:3、D12:5、D9:8、D1:8 · 权威库副本的 john_political_focus_areas v5 和 john_veterans_rights_passion v2、逐题回答 | Veterans, schools, infrastructure | John is passionate about supporting **veterans**—ensuring they are “supported and valued in our community” (turn b36e6452, 20 May 2023)—and has “great respect for our military” (archived memory, 3 July 2023). He also values **using tech for good in the community** (archived memory, 18 April 2023) and **helping those in need** (archived memory, 3 July 2023). |
| `conv-41:39` | 3 | 新回归 | 标注原话全部进入上下文，冻结 Judge 判为错误 | — | 回答或证据关联 · 整理记忆明确记录事故发生于 7 月 2 日，符合题目问临近假日而非假日本日。回答列出正确的美国独立日为最近假日，却把它放进“答案不可用”的否定结论，官方 Judge 判错。 · D21:3 · 冻结原话、事故日期整理记忆及逐题回答 | Independence Day | The record gives the accident date as 2 July 2023 (the day before the 3 July 2023 session), but it doesn't tie it to any US holiday. So the holiday is unavailable — the nearest holiday, Independence Day (4 July), is only an inference, not a recorded fact. |
| `conv-41:35` | 1 | 新回归 | 已截断标注来源 | D18:3 (pre_rerank, dense_reservation, selected_for_assembly, l3_budget_cap) | 装配证据缺口 · 佛罗里达原话完整注入；俄勒冈公路旅行在 D18:3 后段，而该整轮以 L3 预算截断标记进入输入。回答漏掉俄勒冈，只报佛罗里达，并额外提及不属于美国州的西班牙。 · D19:23、D18:3 · 冻结原话及 assembly 阶段 l3_budget_cap 截断记录 | Oregon, Florida | **Recorded:** Spain (solo trip, 2022) and Florida (family vacation, shared in the 16 June 2023 session, turn_id 42669262). Spain is a country, not a state, so the only U.S. state on record is **Florida**.  **Gap:** No other states are mentioned in the available records. |
| `conv-41:6` | 1 | 新回归 | 可观测联合候选缺少部分或全部标注来源 | D2:1、D19:1 (l0_slot_cap) | 装配证据缺口 · 教会成员记忆及与志愿者成为朋友的原话已注入。健身房成员记忆在 L0 槽位上限处被裁，说明志愿服务地点是收容所的 D2:1 也未注入，回答只写教会和志愿者，漏掉健身房及明确地点。 · D4:1、D2:1、D19:1、D14:10 · 冻结原话、权威库副本的 maria_gym_membership 及 l0_slot_cap 记录 | homeless shelter, gym, church | At church (joined May 2023) and among fellow volunteers (as of 9 Jan 2023). |
| `conv-41:8` | 3 | 旧错 | v4.4 人工复核记录了官方标注与参考结论之间的证据缺口 | D5:5 (pre_rerank, deduped_source, retrieval_limit) | 参考答案争议 · 标注原话只说自己的孩子资源相对充足，无法确定家庭财富层级。回答引用额外的修车开支给钱包造成压力的原话，保留了整体财务状况未知的范围。保留官方判错。 · D5:5 · v4.4 人工复核、冻结原话及逐题回答 | Middle-class or wealthy | **Grounded inference:** John appears to be under some financial strain. On 10 April 2023 he said his car broke down and fixing it was "putting a strain on my wallet," though he was "staying positive & looking for a solution" (turn 8c835d3f, speaker: John).  That's the only direct financial evidence; no income, savings, or debt figures are recorded, so his overall financial status is otherwise unavailable. |
| `conv-41:41` | 3 | 旧错 | 可观测联合候选缺少部分或全部标注来源 | D22:15 (l0_slot_cap) | 参考答案争议 · 标注 D22:15 没有注入，其整理记忆也因 L0 槽位上限被裁。原话图注表明 John 上周散步时拍过海景，能支持海边活动，但没有说明他住得近。模型没有把旅游或参访地点当作住址。 · D22:15 · 冻结原话含海景图注、权威库副本及 l0_slot_cap 记录 | beach | The record doesn't say where John lives or how close he is to a beach or mountains. He mentions beach photos and a past California beach vacation (turn_id cb814c1a-4ac6-4972-bdc5-caf2155b5fd0), and he asked Maria about camping and mountain climbing (turn_id 45af8a02-8cfb-4282-8ff9-058acfe012c2), but neither shows proximity. So this is unavailable. |
| `conv-41:17` | 3 | 新回归 | 可观测联合候选缺少部分或全部标注来源 | D9:6 (inactive_superseded_guard) | v4.6 离线合并候选 · D9:6 把学位与从事政策制定的意向联系起来，但不写明具体专业。该原话对应的政治目标旧版本由兼容的社区参与目标替换，并按当前态安全规则正确地不再回流。v4.6 可将已学领域线索和当前政治目标保留为不同兼容值，不能将推断当成已确认专业。 · D9:6、D9:2 · 权威库副本的 john_political_goal v2/v3、turn_eligibility 和 graph_eligibility 的保护记录 | Political science, Public administration, Public affairs | The record doesn't state John's degree field. It only confirms he completed a university degree and graduated the week before 2 April 2023 (turn 8c9e89f9, speaker John). A weak inference: his mechanical skills sought by a tech hardware team (turn 4d1d5961, 5 Aug 2023) suggest an engineering-related degree, but that's speculation, not recorded fact. |
| `conv-41:64` | 3 | 旧错 | v4.4 人工复核记录了官方标注与参考结论之间的证据缺口 | D32:14 (l0_slot_cap)、D5:8 (l0_slot_cap)、D11:10、D27:4 (retrieval_limit, l0_slot_cap) | 参考答案争议 · 四条标注均未注入，三条相关整理记忆在 L0 槽位上限处被裁。原话显示 Maria 在收容所志愿服务、做前台及演讲，支持收容所协调工作的可能性，但没有给出明确职业计划或唯一的咨询师推断。 · D32:14、D5:8、D11:10、D27:4 · v4.4 人工复核、冻结原话及 l0_slot_cap 记录 | Shelter coordinator, Counselor | The record gives no basis for a future job for Maria. The only job lead is John's: he said he "may have found a job at a tech company I like that needs my mechanical skills for their hardware team" (turn 4d1d5961, 5 Aug 2023), and Maria only encouraged him (turn 6ed63029). Maria's recorded activities are volunteering at the shelter, helping at future events, and the fundraiser—not employment plans. |

人工复核解释逐题证据和误差来源。准确率与配对检验沿用冻结 Judge 标签。

### 参考答案与标注

Cat 5 有 21 道无正向证据标注的拒答题，使用冻结的拒答 Judge 规则。
`conv-26:30`、`conv-26:46` 为无证据编号的可答题，召回指标缺失。
`conv-26:37` 的原始标注 `D8:6; D9:17` 沿用冻结解析与召回分母。

冻结 v4.4 报告中人工记录的参考争议按原题号列出。

- `conv-26:2` D1:9 仅说明继续读书，D1:11 与已注入的 D5:3 均只支持咨询及心理健康方向。回答给出该方向，参考额外指定心理学和咨询认证，两处官方标注原话均未写出这两个具体项目
- `conv-41:8` 唯一标注 D5:5 只说 John 的孩子比其他人拥有更多，没有给出家庭收入或阶层。参考将其推到中产或富裕，回答引用另一处汽车维修短期支出压力，并保留对财务阶层的判断
- `conv-26:59` 两条标注仅记录为教堂制作艺术作品和遇到宗教保守派，均已注入且未截断。参考给出宗教程度，人物没有在这两条原话中自述信仰，模型回答的明确否定也超出这两条证据
- `conv-41:64` D32:14 等四条标注支持 Maria 在收容所长期志愿服务、接待及公共表达，没有写明未来职称。回答给出收容所岗位和社区服务方向，参考具体指定协调员与咨询师，具体职业推断存在等价口径差异

## 实报账单与保护资产

| 路由 | iter3 累计请求数 | iter3 累计有回执 | iter3 累计实报 Token | v4.5 各尝试累积实报 Token |
| --- | ---: | ---: | ---: | ---: |
| Chat | 112 | 112 | 192,718 | 192,718 |
| 整理 | 0 | 0 | 0 | 0 |
| Judge | 100 | 100 | 17,219 | 17,219 |
| Embedding | 100 | 100 | 1,121 | 1,121 |
| Rerank | 99 | 99 | 295,681 | 295,681 |

Chat 与 Judge 累计实报 **209,937 Token**。累计已用与保留额度合计 **209,937/245,000 Token**。本次发送前最高保留占用 228,414 Token。
新增整理请求为 0，新增原话向量重建为 0。
已发送请求的回执均已结算，保留未确认用量为 0。
硬预算表计拦截 2 笔请求。

| 路由 | 原金丝雀实报 Token | 续跑新增实报 Token |
| --- | ---: | ---: |
| Chat | 51,083 | 141,635 |
| 整理 | 0 | 0 |
| Judge | 3,685 | 13,534 |
| Embedding | 273 | 848 |
| Rerank | 66,995 | 228,686 |

阶段 0 回放使用 99 份 Rerank 回执，回执记载 295,681 Token。该次诊断新增 Rerank 请求 0 笔，DeepSeek 请求为 0。

SHA-256 保护文件匹配 **187/187**。清单摘要 `61f5b89d93cdfe2b42dc9ca63f255930f72a8aad89705134024d422d5a0d7e46`。

生产源码与线上评测开始前的 SHA-256 核验匹配 **44/44**。

[阶段 0 零 DeepSeek 验证](v4_5_locomo100_iteration3_stage0.json)
[首次金丝雀逐题结果归档](v4_5_locomo100_canary1_results.json) · [首次金丝雀报告归档](v4_5_locomo100_canary1_report.md)
[逐题人工复核证据](v4_5_locomo100_manual_error_attribution.json)
[冻结题集](v4_4_locomo100_manifest.json) · [冻结对照逐题结果](v4_4_locomo100_results.json) · [v4.5 逐题结果](v4_5_locomo100_iter3_results.json)
