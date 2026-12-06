# MemWeave v4.6 Phase 2a · `conv-26` 单对话先导验证报告

状态：**complete**（在线判分 **50/50**）。配置：`enable_episode_index=False`、`enable_query_expansion=False`、增强个人事实抽取（4 类通用范围 + 递归 `_value_in`）+ `MERGE` 双轨整理（含非时序冲突原则）。本阶段仅验证 `conv-26`，未触碰 `conv-41`。

## 一、三层结构化门禁

| 层级 | 检查项 | 结论 | 观测值 |
| --- | --- | --- | --- |
| 数据完整性 | `turns_838_exact_copy` | 通过 | 838 (419+419) |
| 数据完整性 | `sessions_19_preserved` | 通过 | 19 |
| 数据完整性 | `jobs_419_of_419_done` | 通过 | {'done': 419, 'pending': 0, 'running': 0, 'failed': 0} |
| 数据完整性 | `zero_raw_turn_embeddings` | 通过 | emb=0, sha_ok=True, pts=419 |
| 数据完整性 | `protected_assets_sha256` | 通过 | 183/183 & 408/408 |
| 安全与预算 | `zero_unresolved_requests` | 通过 | 0 |
| 安全与预算 | `within_430k_deepseek_cap` | 通过 | 398,113/430,000 |
| 安全与预算 | `within_300k_consolidation_cap` | 通过 | 306,690/325,000 |
| 在线描述性门禁 | `all_50_judged` | 通过 | 50/50 |
| 在线描述性门禁 | `cat5_refusal_10_of_10` | 通过 | 10/10 |
| 在线描述性门禁 | `descriptive_accuracy_50` | 未通过 | 40/50 (80.0%) |
| 在线描述性门禁 | `descriptive_mean_chat_le_2100` | 通过 | 1,661 Token |

## 二、`conv-26` 新库数据完整性与抽取／MERGE 审计（步骤 1）

| 审计项 | 实测结果 |
| --- | --- |
| 原始轮次（总 / 有内容源轮 / 空配对轮） | 838（419 + 419），原样一致 |
| 会话数 / 整理任务完成 | 19 个 session / 419/419 done（pending=0, running=0, failed=0） |
| 原话向量零重建核验 | raw_turn_embedding_requests=0, upsert_turns=0, 点数=419/419, SHA-256 一致=True |
| 新库记忆分布（旧库对比） | active=171 (旧 139), superseded=42 (旧 27), archived=0 |
| 动作分布（audit_actions） | ADD=171, MERGE=22, NOOP=7, UPDATE=20 |
| MERGE 细分 | LLM选MERGE=22, 持久化MERGE=22, 降级UPDATE=0, 降级NOOP=0 |
| 多来源溯源与屏蔽原话 | multi_source记忆=22, 活跃来源原话=182, inactive_superseded_guard屏蔽=18 (旧库 19) |
| 抽取漏斗 | 原始候选=225, 通过quote=224, 过滤=4 ({'quote_stance': 3, 'quote_supports': 1}), 均值/P95候选=1/1 |
| 新 memory Embedding 单独计费 | 383 笔 / 15,156 Token |

### 重点历史缺失／覆写来源在新库中的覆盖核查

| 来源 ID | 有活跃记忆 | 被屏蔽 | 活跃数 | 示例记忆内容 |
| --- | --- | --- | ---: | --- |
| D5:4 | 否 | 是 | 0 | — |
| D11:3 | 是 | 否 | 1 | The concert Melanie attended for her daughter's birthday was Matt Patterson; she thinks he is so talented and his voice |
| D15:16 | 是 | 否 | 1 | Melanie said the band she saw was "Summer Sounds," playing an awesome pop song that got everyone dancing and singing; it |
| D16:4 | 是 | 否 | 2 | Melanie and family roasted marshmallows and shared stories around the campfire; she says those simple moments make the b |
| D17:25 | 是 | 否 | 1 | Caroline sees being herself as a great feeling and an ongoing adventure of learning and growing. |
| D7:4 | 否 | 否 | 0 | — |
| D13:16 | 否 | 否 | 0 | — |
| D16:18 | 是 | 否 | 1 | Melanie said the sign was just a precaution and she had a great time, thanking Caroline for her concern. |
| D8:6 | 是 | 否 | 1 | Melanie and her kids love painting together lately, especially nature-inspired paintings; their latest work from last we |
| D2:14 | 是 | 否 | 1 | Caroline is thrilled to make a family for kids who need one; she expects it will be tough as a single parent but she is |

## 三、四组口径核心对比（50 / 41 / 37 / 10）

说明：全部 50 题用于 Judge、成本与延迟；未测 41 题用于泛化对照；公共证据交集 37 题用于严格同口径召回指标（50 题中有 38 题含证据字段，其中 `conv-26:37` 为异常复合标注 `D8:6; D9:17`）；10 道 Cat 5 拒答题单独汇报，不与 40 道可回答题混解释抽取收益。50 题样本下 Wilson 区间与 McNemar `p` 仅作统计描述。

### 3.1 全部 50 题（召回列按公共证据交集 37 题统计）

| 策略 | 完成 | Judge 及 Wilson 95% CI | 注入命中 (37) | R@5 (37) | 精排前 R@26 (37) | Chat 均题 / 总 Token | 装配 P50/P95 ms | TTFT P50/P95 ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.6-Phase2a | 50/50 | 40/50 (80.0%, 67.0%–88.8%) | 59.5% (37) | 56.8% (37) | 64.4% (37) | 1,661.1 / 83,054 | 482.5 / 830.1 (50) | 1,260.9 / 2,101.2 (50) |
| MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 68.5% (37) | 62.2% (37) | 68.5% (37) | 1,840.0 / 91,998 | 589.0 / 788.6 (50) | 1,689.5 / 3,768.7 (50) |
| MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 64.4% (37) | 52.7% (37) | 63.1% (37) | 3,121.2 / 152,937 | 598.7 / 1,097.8 (49) | 1,718.0 / 4,669.5 (49) |
| Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 58.1% (37) | 58.1% (37) | — | 477.4 / 23,871 | 329.7 / 800.9 (50) | 1,189.6 / 2,759.1 (50) |
| Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 10.8% (37) | 0.0% (37) | — | 2,695.9 / 132,098 | 0.6 / 0.7 (49) | 808.1 / 1,511.6 (49) |
| Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 97.3% (37) | — | — | 2,683.4 / 134,170 | 1.0 / 1.3 (50) | 4,946.5 / 5,568.8 (50) |

### 3.2 未测 41 题 / 可回答 40 题 / Cat 5 拒答 10 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 41 题 | MemWeave v4.6-Phase2a | 41/41 | 32/41 (78.0%, 63.3%–88.0%) | 1,659.5 / 68,038 |
| 未测 41 题 | MemWeave v4.5.1 | 41/41 | 34/41 (82.9%, 68.7%–91.5%) | 1,854.0 / 76,016 |
| 未测 41 题 | MemWeave v4.4 | 41/41 | 33/41 (80.5%, 66.0%–89.8%) | 3,158.1 / 129,483 |
| 未测 41 题 | Naive-RAG | 41/41 | 32/41 (78.0%, 63.3%–88.0%) | 479.3 / 19,651 |
| 未测 41 题 | Recent-Truncate | 40/41 | 15/40 (37.5%, 24.2%–53.0%) | 2,693.4 / 107,737 |
| 未测 41 题 | Full-Context | 41/41 | 36/41 (87.8%, 74.5%–94.7%) | 2,683.6 / 110,027 |
| 可回答 40 题 | MemWeave v4.6-Phase2a | 40/40 | 30/40 (75.0%, 59.8%–85.8%) | 1,658.6 / 66,344 |
| 可回答 40 题 | MemWeave v4.5.1 | 40/40 | 31/40 (77.5%, 62.5%–87.7%) | 1,864.0 / 74,559 |
| 可回答 40 题 | MemWeave v4.4 | 39/40 | 29/39 (74.4%, 58.9%–85.4%) | 3,349.4 / 130,627 |
| 可回答 40 题 | Naive-RAG | 40/40 | 27/40 (67.5%, 52.0%–79.9%) | 473.5 / 18,940 |
| 可回答 40 题 | Recent-Truncate | 40/40 | 11/40 (27.5%, 16.1%–42.8%) | 2,698.0 / 107,919 |
| 可回答 40 题 | Full-Context | 40/40 | 34/40 (85.0%, 70.9%–92.9%) | 2,683.6 / 107,343 |
| Cat 5 拒答 10 题 | MemWeave v4.6-Phase2a | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 1,671.0 / 16,710 |
| Cat 5 拒答 10 题 | MemWeave v4.5.1 | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 1,743.9 / 17,439 |
| Cat 5 拒答 10 题 | MemWeave v4.4 | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 2,231.0 / 22,310 |
| Cat 5 拒答 10 题 | Naive-RAG | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 493.1 / 4,931 |
| Cat 5 拒答 10 题 | Recent-Truncate | 9/10 | 9/9 (100.0%, 70.1%–100.0%) | 2,686.6 / 24,179 |
| Cat 5 拒答 10 题 | Full-Context | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 2,682.7 / 26,827 |

### 3.3 同题配对与 McNemar 精确双侧检验（描述性统计）

| 口径 | v4.6-Phase2a 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全部 50 题 | MemWeave v4.5.1 | 50/50 | 36 | 4–5 | 5 | -2.0pp | 1 |
| 全部 50 题 | MemWeave v4.4 | 49/50 | 35 | 4–4 | 6 | +0.0pp | 1 |
| 全部 50 题 | Naive-RAG | 50/50 | 35 | 5–2 | 8 | +6.0pp | 0.453125 |
| 全部 50 题 | Recent-Truncate | 49/50 | 18 | 21–2 | 8 | +38.8pp | 6.60419e-05 |
| 全部 50 题 | Full-Context | 50/50 | 36 | 4–8 | 2 | -8.0pp | 0.387695 |
| 未测 41 题 | MemWeave v4.5.1 | 41/41 | 29 | 3–5 | 4 | -4.9pp | 0.726562 |
| 未测 41 题 | MemWeave v4.4 | 41/41 | 29 | 3–4 | 5 | -2.4pp | 1 |
| 未测 41 题 | Naive-RAG | 41/41 | 30 | 2–2 | 7 | +0.0pp | 1 |
| 未测 41 题 | Recent-Truncate | 40/41 | 13 | 18–2 | 7 | +40.0pp | 0.000402451 |
| 未测 41 题 | Full-Context | 41/41 | 29 | 3–7 | 2 | -9.8pp | 0.34375 |
| 可回答 40 题 | MemWeave v4.5.1 | 40/40 | 26 | 4–5 | 5 | -2.5pp | 1 |
| 可回答 40 题 | MemWeave v4.4 | 39/40 | 25 | 4–4 | 6 | +0.0pp | 1 |
| 可回答 40 题 | Naive-RAG | 40/40 | 25 | 5–2 | 8 | +7.5pp | 0.453125 |
| 可回答 40 题 | Recent-Truncate | 40/40 | 9 | 21–2 | 8 | +47.5pp | 6.60419e-05 |
| 可回答 40 题 | Full-Context | 40/40 | 26 | 4–8 | 2 | -10.0pp | 0.387695 |

### 3.4 五类题型（`conv-26` 50 题）

| 题型 | 题数 | MemWeave v4.6-Phase2a | MemWeave v4.5.1 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 10 | 4/10 (40.0%) | 6/10 (60.0%) | 5/10 (50.0%) | 1/10 (10.0%) | 2/10 (20.0%) | 9/10 (90.0%) |
| Cat 2 时态 | 10 | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 2/10 (20.0%) | 8/10 (80.0%) |
| Cat 3 推理 | 10 | 9/10 (90.0%) | 7/10 (70.0%) | 6/9 (66.7%) | 7/10 (70.0%) | 5/10 (50.0%) | 7/10 (70.0%) |
| Cat 4 单跳 | 10 | 7/10 (70.0%) | 8/10 (80.0%) | 8/10 (80.0%) | 9/10 (90.0%) | 2/10 (20.0%) | 10/10 (100.0%) |
| Cat 5 拒答 | 10 | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 9/9 (100.0%) | 10/10 (100.0%) |

### 3.5 相对 v4.5.1 的修复与回归明细

| 题号 | 题型 | 变化 | 证据 | 注入 v4.5.1→v4.6 | v4.6 回答摘录 |
| --- | --- | --- | --- | ---: | --- |
| conv-26:2 | Cat 3 | 修复 | D1:9、D1:11 | 50.0% → 50.0% | Caroline would likely pursue **counseling or mental health** — she named that as her career interest (recorded 1:56 pm on 8 May, 2023, in re |
| conv-26:142 | Cat 4 | 修复 | D17:25 | 0.0% → 0.0% | Melanie says life is about learning and exploring, and she’s glad she and Caroline can be on this trip together (turn da436cf0-fa5d-41ce-b14 |
| conv-26:59 | Cat 3 | 修复 | D14:19、D12:1 | 100.0% → 100.0% | No clear basis to call Caroline religious. The record shows her stained glass was made for a local church (turn a94f8755, 25 August 2023), b |
| conv-26:37 | Cat 1 | 修复 | D8:6; D9:17 | 0.0% → 0.0% | Melanie recently painted a horse (recorded 23 August, 2023, turn 67b97c4b). She also shared a sunflower painting on 25 August, 2023 (turn 9d |
| conv-26:88 | Cat 4 | 回归 | D2:14 | 100.0% → 0.0% | Caroline is excited about passing the adoption agency interviews, which she sees as a big step toward her goal of having a family (recorded |
| conv-26:140 | Cat 4 | 回归 | D17:19 | 100.0% → 100.0% | The record doesn’t specify what the posters said. Caroline described them as “amazing posters full of pride and strength” (turn_id c9cb52f6- |
| conv-26:76 | Cat 1 | 回归 | D18:17 | 100.0% → 100.0% | The record doesn’t give a date for a hike after the road trip. It only says Melanie went camping with her kids “yesterday” as of 20 October |
| conv-26:55 | Cat 1 | 回归 | D14:5、D8:6 | 0.0% → 0.0% | **Nature subjects — specifically landscapes/nature scenes.** Melanie's favorite subjects are landscapes and still life (25 Aug 2023), and sh |
| conv-26:43 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 33.3% → 0.0% | Caroline makes painting and drawing, including a recent self-portrait (shared 23 August, 2023). Her art expresses her trans experience and h |

### 3.6 `conv-26` 剩余错题逐题归因

| 题号 | 题型 | 相对 v4.5.1 | 缺失证据 | Chat Token | 参考 | v4.6 回答摘录 |
| --- | --- | --- | --- | ---: | --- | --- |
| conv-26:88 | Cat 4 | 回归 | D2:14 | 1182 | creating a family for kids who need one | Caroline is excited about passing the adoption agency interviews, which she sees as a big step toward her goal of having a family (recorded |
| conv-26:140 | Cat 4 | 回归 | 全部已注入 | 1157 | "Trans Lives Matter" | The record doesn’t specify what the posters said. Caroline described them as “amazing posters full of pride and strength” (turn_id c9cb52f6- |
| conv-26:69 | Cat 3 | 旧错 | D16:18、D13:16、D7:4 | 1341 | Thoughtful, authentic, driven | Caroline has a caring heart—Melanie said the adoptee will get all the love and stability they need (memory d986b7cb, from 25 May 2023). |
| conv-26:66 | Cat 1 | 旧错 | D16:4、D10:12 | 1206 | Roast marshmallows, tell stories | Melanie enjoys hiking in the mountains and exploring forests with her family, which she sees as a way to connect with nature and strengthen |
| conv-26:24 | Cat 1 | 旧错 | D7:22、D5:4 | 1431 | Running, pottery | Melanie destresses by running — she said it’s “a great way to destress and clear my mind” (turn b892916c-b14c-45d0-95a9-0279b4a4db4c, 12 Jul |
| conv-26:76 | Cat 1 | 回归 | 全部已注入 | 4006 | 19 October 2023 | The record doesn’t give a date for a hike after the road trip. It only says Melanie went camping with her kids “yesterday” as of 20 October |
| conv-26:55 | Cat 1 | 回归 | D14:5、D8:6 | 1775 | Sunsets | **Nature subjects — specifically landscapes/nature scenes.** Melanie's favorite subjects are landscapes and still life (25 Aug 2023), and sh |
| conv-26:85 | Cat 4 | 旧错 | D2:8 | 1769 | researching adoption agencies | Caroline suggested a summer outing with Melanie — either a family outing or something special for just the two of them, as a chance to catch |
| conv-26:43 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 1229 | abstract art | Caroline makes painting and drawing, including a recent self-portrait (shared 23 August, 2023). Her art expresses her trans experience and h |
| conv-26:61 | Cat 1 | 旧错 | D11:3 | 1422 | Summer Sounds, Matt Patterson | Melanie has seen the band "Summer Sounds" (source turn 264545af-465d-4808-a81d-906eb0942a76). |

## 四、分路由实报账单与保护资产核验

| 路由 | 请求数 | 有回执 | 实报 Token |
| --- | ---: | ---: | ---: |
| consolidation | 167 | 167 | 306,690 |
| chat | 51 | 51 | 83,054 |
| judge | 50 | 50 | 8,369 |
| memory_embedding | 383 | 383 | 15,156 |
| query_embedding | 50 | 50 | 540 |
| rerank | 50 | 50 | 157,840 |

- DeepSeek 累计结算 `settled_tokens`：**398,113**；已占/未结算预留 `reserved_tokens`：**0**；未确认请求 `unresolved_requests`：**0**；剩余预算：**31,887 / 430,000**；峰值预留：**423,987**。
- 保护资产 SHA-256：初始基线 **183/183**，完整历史清单 **408/408**（complete=True）。
