# MemWeave v4.6 Phase 2a · `conv-26` 单对话先导验证报告

状态：**complete**（在线判分 **50/50**）。配置：`enable_episode_index=False`、`enable_query_expansion=False`、增强个人事实抽取（4 类通用范围 + 递归 `_value_in`）+ `MERGE` 双轨整理（含非时序冲突原则）。本阶段仅验证 `conv-26`，未触碰 `conv-41`。

## 一、三层结构化门禁

| 层级 | 检查项 | 结论 | 观测值 |
| --- | --- | --- | --- |
| 数据完整性 | `turns_838_exact_copy` | 通过 | 838 (419+419) |
| 数据完整性 | `sessions_19_preserved` | 通过 | 19 |
| 数据完整性 | `jobs_419_of_419_done` | 通过 | {'done': 419, 'pending': 0, 'running': 0, 'failed': 0} |
| 数据完整性 | `zero_raw_turn_embeddings` | 通过 | emb=0, sha_ok=True, pts=419 |
| 数据完整性 | `protected_assets_sha256` | 通过 | 183/183 & 386/386 |
| 安全与预算 | `zero_unresolved_requests` | 通过 | 0 |
| 安全与预算 | `within_430k_deepseek_cap` | 通过 | 354,425/430,000 |
| 安全与预算 | `within_300k_consolidation_cap` | 通过 | 255,716/300,000 |
| 在线描述性门禁 | `all_50_judged` | 通过 | 50/50 |
| 在线描述性门禁 | `cat5_refusal_10_of_10` | 未通过 | 9/10 |
| 在线描述性门禁 | `descriptive_accuracy_50` | 未通过 | 38/50 (76.0%) |
| 在线描述性门禁 | `descriptive_mean_chat_le_2100` | 通过 | 1,794 Token |

## 二、`conv-26` 新库数据完整性与抽取／MERGE 审计（步骤 1）

| 审计项 | 实测结果 |
| --- | --- |
| 原始轮次（总 / 有内容源轮 / 空配对轮） | 838（419 + 419），原样一致 |
| 会话数 / 整理任务完成 | 19 个 session / 419/419 done（pending=0, running=0, failed=0） |
| 原话向量零重建核验 | raw_turn_embedding_requests=0, upsert_turns=0, 点数=419/419, SHA-256 一致=True |
| 新库记忆分布（旧库对比） | active=152 (旧 139), superseded=12 (旧 27), archived=0 |
| 动作分布（audit_actions） | ADD=152, MERGE=4, NOOP=2, UPDATE=8 |
| MERGE 细分 | LLM选MERGE=4, 持久化MERGE=4, 降级UPDATE=0, 降级NOOP=0 |
| 多来源溯源与屏蔽原话 | multi_source记忆=4, 活跃来源原话=142, inactive_superseded_guard屏蔽=8 (旧库 19) |
| 抽取漏斗 | 原始候选=166, 通过quote=166, 过滤=0 ({}), 均值/P95候选=0/1 |
| 新 memory Embedding 单独计费 | 306 笔 / 11,394 Token |

### 重点历史缺失／覆写来源在新库中的覆盖核查

| 来源 ID | 有活跃记忆 | 被屏蔽 | 活跃数 | 示例记忆内容 |
| --- | --- | --- | ---: | --- |
| D5:4 | 否 | 否 | 0 | — |
| D11:3 | 否 | 否 | 0 | — |
| D15:16 | 是 | 否 | 1 | Melanie described the band she saw as "Summer Sounds" playing an awesome pop song that got everyone dancing and singing; |
| D16:4 | 否 | 否 | 0 | — |
| D17:25 | 是 | 否 | 1 | Caroline feels being ourselves is a great feeling and describes it as an ongoing adventure of learning and growing. |
| D7:4 | 否 | 否 | 0 | — |
| D13:16 | 否 | 否 | 0 | — |
| D16:18 | 是 | 否 | 1 | Melanie说她去公园玩得很开心（2023年9月13日记载）；标牌只是预防措施，没有发生什么。 |
| D8:6 | 否 | 否 | 0 | — |
| D2:14 | 是 | 否 | 1 | Caroline is thrilled to make a family for kids who need one; she expects it will be tough as a single parent but says sh |

## 三、四组口径核心对比（50 / 41 / 37 / 10）

说明：全部 50 题用于 Judge、成本与延迟；未测 41 题用于泛化对照；公共证据交集 37 题用于严格同口径召回指标（50 题中有 38 题含证据字段，其中 `conv-26:37` 为异常复合标注 `D8:6; D9:17`）；10 道 Cat 5 拒答题单独汇报，不与 40 道可回答题混解释抽取收益。50 题样本下 Wilson 区间与 McNemar `p` 仅作统计描述。

### 3.1 全部 50 题（召回列按公共证据交集 37 题统计）

| 策略 | 完成 | Judge 及 Wilson 95% CI | 注入命中 (37) | R@5 (37) | 精排前 R@26 (37) | Chat 均题 / 总 Token | 装配 P50/P95 ms | TTFT P50/P95 ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MemWeave v4.6-Phase2a | 50/50 | 38/50 (76.0%, 62.6%–85.7%) | 63.5% (37) | 60.8% (37) | 62.6% (37) | 1,793.9 / 89,693 | 100.9 / 458.1 (50) | 101.8 / 1,604.5 (50) |
| MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 68.5% (37) | 62.2% (37) | 68.5% (37) | 1,840.0 / 91,998 | 589.0 / 788.6 (50) | 1,689.5 / 3,768.7 (50) |
| MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 64.4% (37) | 52.7% (37) | 63.1% (37) | 3,121.2 / 152,937 | 598.7 / 1,097.8 (49) | 1,718.0 / 4,669.5 (49) |
| Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 58.1% (37) | 58.1% (37) | — | 477.4 / 23,871 | 329.7 / 800.9 (50) | 1,189.6 / 2,759.1 (50) |
| Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 10.8% (37) | 0.0% (37) | — | 2,695.9 / 132,098 | 0.6 / 0.7 (49) | 808.1 / 1,511.6 (49) |
| Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 97.3% (37) | — | — | 2,683.4 / 134,170 | 1.0 / 1.3 (50) | 4,946.5 / 5,568.8 (50) |

### 3.2 未测 41 题 / 可回答 40 题 / Cat 5 拒答 10 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 41 题 | MemWeave v4.6-Phase2a | 41/41 | 30/41 (73.2%, 58.1%–84.3%) | 1,814.9 / 74,411 |
| 未测 41 题 | MemWeave v4.5.1 | 41/41 | 34/41 (82.9%, 68.7%–91.5%) | 1,854.0 / 76,016 |
| 未测 41 题 | MemWeave v4.4 | 41/41 | 33/41 (80.5%, 66.0%–89.8%) | 3,158.1 / 129,483 |
| 未测 41 题 | Naive-RAG | 41/41 | 32/41 (78.0%, 63.3%–88.0%) | 479.3 / 19,651 |
| 未测 41 题 | Recent-Truncate | 40/41 | 15/40 (37.5%, 24.2%–53.0%) | 2,693.4 / 107,737 |
| 未测 41 题 | Full-Context | 41/41 | 36/41 (87.8%, 74.5%–94.7%) | 2,683.6 / 110,027 |
| 可回答 40 题 | MemWeave v4.6-Phase2a | 40/40 | 29/40 (72.5%, 57.2%–83.9%) | 1,806.7 / 72,267 |
| 可回答 40 题 | MemWeave v4.5.1 | 40/40 | 31/40 (77.5%, 62.5%–87.7%) | 1,864.0 / 74,559 |
| 可回答 40 题 | MemWeave v4.4 | 39/40 | 29/39 (74.4%, 58.9%–85.4%) | 3,349.4 / 130,627 |
| 可回答 40 题 | Naive-RAG | 40/40 | 27/40 (67.5%, 52.0%–79.9%) | 473.5 / 18,940 |
| 可回答 40 题 | Recent-Truncate | 40/40 | 11/40 (27.5%, 16.1%–42.8%) | 2,698.0 / 107,919 |
| 可回答 40 题 | Full-Context | 40/40 | 34/40 (85.0%, 70.9%–92.9%) | 2,683.6 / 107,343 |
| Cat 5 拒答 10 题 | MemWeave v4.6-Phase2a | 10/10 | 9/10 (90.0%, 59.6%–98.2%) | 1,742.6 / 17,426 |
| Cat 5 拒答 10 题 | MemWeave v4.5.1 | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 1,743.9 / 17,439 |
| Cat 5 拒答 10 题 | MemWeave v4.4 | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 2,231.0 / 22,310 |
| Cat 5 拒答 10 题 | Naive-RAG | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 493.1 / 4,931 |
| Cat 5 拒答 10 题 | Recent-Truncate | 9/10 | 9/9 (100.0%, 70.1%–100.0%) | 2,686.6 / 24,179 |
| Cat 5 拒答 10 题 | Full-Context | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 2,682.7 / 26,827 |

### 3.3 同题配对与 McNemar 精确双侧检验（描述性统计）

| 口径 | v4.6-Phase2a 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全部 50 题 | MemWeave v4.5.1 | 50/50 | 36 | 2–5 | 7 | -6.0pp | 0.453125 |
| 全部 50 题 | MemWeave v4.4 | 49/50 | 34 | 3–5 | 7 | -4.1pp | 0.726562 |
| 全部 50 题 | Naive-RAG | 50/50 | 33 | 5–4 | 8 | +2.0pp | 1 |
| 全部 50 题 | Recent-Truncate | 49/50 | 16 | 21–4 | 8 | +34.7pp | 0.000910521 |
| 全部 50 题 | Full-Context | 50/50 | 35 | 3–9 | 3 | -12.0pp | 0.145996 |
| 未测 41 题 | MemWeave v4.5.1 | 41/41 | 29 | 1–5 | 6 | -9.8pp | 0.21875 |
| 未测 41 题 | MemWeave v4.4 | 41/41 | 28 | 2–5 | 6 | -7.3pp | 0.453125 |
| 未测 41 题 | Naive-RAG | 41/41 | 28 | 2–4 | 7 | -4.9pp | 0.6875 |
| 未测 41 题 | Recent-Truncate | 40/41 | 11 | 18–4 | 7 | +35.0pp | 0.00434351 |
| 未测 41 题 | Full-Context | 41/41 | 28 | 2–8 | 3 | -14.6pp | 0.109375 |
| 可回答 40 题 | MemWeave v4.5.1 | 40/40 | 27 | 2–4 | 7 | -5.0pp | 0.6875 |
| 可回答 40 题 | MemWeave v4.4 | 39/40 | 25 | 3–4 | 7 | -2.6pp | 1 |
| 可回答 40 题 | Naive-RAG | 40/40 | 24 | 5–3 | 8 | +5.0pp | 0.726562 |
| 可回答 40 题 | Recent-Truncate | 40/40 | 8 | 21–3 | 8 | +45.0pp | 0.000277162 |
| 可回答 40 题 | Full-Context | 40/40 | 26 | 3–8 | 3 | -12.5pp | 0.226562 |

### 3.4 五类题型（`conv-26` 50 题）

| 题型 | 题数 | MemWeave v4.6-Phase2a | MemWeave v4.5.1 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 10 | 4/10 (40.0%) | 6/10 (60.0%) | 5/10 (50.0%) | 1/10 (10.0%) | 2/10 (20.0%) | 9/10 (90.0%) |
| Cat 2 时态 | 10 | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 2/10 (20.0%) | 8/10 (80.0%) |
| Cat 3 推理 | 10 | 7/10 (70.0%) | 7/10 (70.0%) | 6/9 (66.7%) | 7/10 (70.0%) | 5/10 (50.0%) | 7/10 (70.0%) |
| Cat 4 单跳 | 10 | 8/10 (80.0%) | 8/10 (80.0%) | 8/10 (80.0%) | 9/10 (90.0%) | 2/10 (20.0%) | 10/10 (100.0%) |
| Cat 5 拒答 | 10 | 9/10 (90.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 9/9 (100.0%) | 10/10 (100.0%) |

### 3.5 相对 v4.5.1 的修复与回归明细

| 题号 | 题型 | 变化 | 证据 | 注入 v4.5.1→v4.6 | v4.6 回答摘录 |
| --- | --- | --- | --- | ---: | --- |
| conv-26:2 | Cat 3 | 修复 | D1:9、D1:11 | 50.0% → 100.0% | Counseling or mental health — Caroline said she's "keen on counseling or working in mental health" (recorded 8 May, 2023, source turn 4df9fa |
| conv-26:142 | Cat 4 | 修复 | D17:25 | 0.0% → 100.0% | Melanie and Caroline describe their journey as one of learning, growing and making memories together.  - **Caroline** calls being ourselves |
| conv-26:88 | Cat 4 | 回归 | D2:14 | 100.0% → 100.0% | Caroline is excited that she passed the adoption agency interviews last Friday (recorded 22 October, 2023), calling it a big move toward her |
| conv-26:176 | Cat 5 | 回归 | — | — → — | Caroline felt the meteor shower was amazing — like being part of something huge and awe-inspiring, with a clear, star-filled sky (Melanie, 8 |
| conv-26:30 | Cat 3 | 回归 | — | — → — | Yes — the record supports it. Melanie is a close ally and active participant in Caroline's LGBTQ work: she encouraged Caroline after her sch |
| conv-26:76 | Cat 1 | 回归 | D18:17 | 100.0% → 100.0% | The record doesn’t show a hike by Melanie after the roadtrip. The only hike Melanie mentioned was during a family camping trip on 27 June 20 |
| conv-26:43 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 33.3% → 0.0% | Caroline makes paintings and drawings. Her art expresses her trans experience and helps tell her story, and creating it was important during |

### 3.6 `conv-26` 剩余错题逐题归因

| 题号 | 题型 | 相对 v4.5.1 | 缺失证据 | Chat Token | 参考 | v4.6 回答摘录 |
| --- | --- | --- | --- | ---: | --- | --- |
| conv-26:88 | Cat 4 | 回归 | 全部已注入 | 1251 | creating a family for kids who need one | Caroline is excited that she passed the adoption agency interviews last Friday (recorded 22 October, 2023), calling it a big move toward her |
| conv-26:176 | Cat 5 | 回归 | 全部已注入 | 1798 | in awe of the universe | Caroline felt the meteor shower was amazing — like being part of something huge and awe-inspiring, with a clear, star-filled sky (Melanie, 8 |
| conv-26:69 | Cat 3 | 旧错 | D16:18、D13:16、D7:4 | 1491 | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring and supportive. On 25 May 2023, Melanie said Caroline has “such a caring heart” and that th |
| conv-26:66 | Cat 1 | 旧错 | D16:4、D10:12 | 1225 | Roast marshmallows, tell stories | Melanie enjoys hiking in the mountains and exploring forests with her family, seeing it as a way to connect with nature and each other. |
| conv-26:30 | Cat 3 | 回归 | 全部已注入 | 1880 | Likely no, she does not refer to herself as part of it | Yes — the record supports it. Melanie is a close ally and active participant in Caroline's LGBTQ work: she encouraged Caroline after her sch |
| conv-26:59 | Cat 3 | 旧错 | 全部已注入 | 1865 | Somewhat, but not extremely religious | No — the record doesn't support calling Caroline religious. She describes a hostile encounter with "a group of religious conservatives" on a |
| conv-26:24 | Cat 1 | 旧错 | D5:4 | 1425 | Running, pottery | Melanie destresses by running — she said she's been running longer/farther to destress and clear her mind (turn b892916c, 12 July 2023; turn |
| conv-26:76 | Cat 1 | 回归 | 全部已注入 | 5955 | 19 October 2023 | The record doesn’t show a hike by Melanie after the roadtrip. The only hike Melanie mentioned was during a family camping trip on 27 June 20 |
| conv-26:85 | Cat 4 | 旧错 | D2:8 | 1888 | researching adoption agencies | Caroline's recorded summer plans (as of mid-2023):  - **Family/summer outing:** On 17 August 2023 she suggested a family outing or "somethin |
| conv-26:37 | Cat 1 | 旧错 | 全部已注入 | 1815 | sunset | Melanie's most recent recorded painting is a **sunflower on canvas**, shared in the session on **25 August 2023** (turn 9db99de3). She descr |
| conv-26:43 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 1275 | abstract art | Caroline makes paintings and drawings. Her art expresses her trans experience and helps tell her story, and creating it was important during |
| conv-26:61 | Cat 1 | 旧错 | D11:3 | 1268 | Summer Sounds, Matt Patterson | Melanie saw the band **"Summer Sounds"** live (a pop song of theirs got everyone dancing and singing). No other artists or bands she's seen |

## 四、分路由实报账单与保护资产核验

| 路由 | 请求数 | 有回执 | 实报 Token |
| --- | ---: | ---: | ---: |
| consolidation | 141 | 141 | 255,716 |
| chat | 52 | 52 | 89,693 |
| judge | 50 | 50 | 9,016 |
| memory_embedding | 306 | 306 | 11,394 |
| query_embedding | 50 | 50 | 540 |
| rerank | 50 | 50 | 154,658 |

- DeepSeek 累计结算 `settled_tokens`：**354,425**；已占/未结算预留 `reserved_tokens`：**0**；未确认请求 `unresolved_requests`：**0**；剩余预算：**75,575 / 430,000**；峰值预留：**371,880**。
- 保护资产 SHA-256：初始基线 **183/183**，完整历史清单 **386/386**（complete=True）。
