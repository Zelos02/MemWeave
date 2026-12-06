# MemWeave v4.6 Phase 2a · `conv-26` 单对话先导验证报告

状态：**complete**（在线判分 **50/50**）。配置：`enable_episode_index=False`、`enable_query_expansion=False`、增强个人事实抽取（4 类通用范围 + 递归 `_value_in`）+ `MERGE` 双轨整理（含非时序冲突原则）。本阶段仅验证 `conv-26`，未触碰 `conv-41`。

## 一、三层结构化门禁

| 层级 | 检查项 | 结论 | 观测值 |
| --- | --- | --- | --- |
| 数据完整性 | `turns_838_exact_copy` | 通过 | 838 (419+419) |
| 数据完整性 | `sessions_19_preserved` | 通过 | 19 |
| 数据完整性 | `jobs_419_of_419_done` | 通过 | {'done': 419, 'pending': 0, 'running': 0, 'failed': 0} |
| 数据完整性 | `zero_raw_turn_embeddings` | 通过 | emb=0, sha_ok=True, pts=419 |
| 数据完整性 | `protected_assets_sha256` | 通过 | 183/183 & 430/430 |
| 安全与预算 | `zero_unresolved_requests` | 通过 | 0 |
| 安全与预算 | `within_430k_deepseek_cap` | 通过 | 89,321/430,000 |
| 安全与预算 | `within_300k_consolidation_cap` | 通过 | 0/300,000 |
| 在线描述性门禁 | `all_50_judged` | 通过 | 50/50 |
| 在线描述性门禁 | `cat5_refusal_10_of_10` | 通过 | 10/10 |
| 在线描述性门禁 | `descriptive_accuracy_50` | 通过 | 44/50 (88.0%) |
| 在线描述性门禁 | `descriptive_mean_chat_le_2100` | 通过 | 1,609 Token |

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
| 新 memory Embedding 单独计费 | 0 笔 / 0 Token |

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
| MemWeave v4.6-Phase2a | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 60.4% (37) | 58.1% (37) | 58.6% (37) | 1,608.9 / 80,447 | 425.7 / 667.8 (50) | 1,138.7 / 2,741.2 (50) |
| MemWeave v4.5.1 | 50/50 | 41/50 (82.0%, 69.2%–90.2%) | 68.5% (37) | 62.2% (37) | 68.5% (37) | 1,840.0 / 91,998 | 589.0 / 788.6 (50) | 1,689.5 / 3,768.7 (50) |
| MemWeave v4.4 | 49/50 | 39/49 (79.6%, 66.4%–88.5%) | 64.4% (37) | 52.7% (37) | 63.1% (37) | 3,121.2 / 152,937 | 598.7 / 1,097.8 (49) | 1,718.0 / 4,669.5 (49) |
| Naive-RAG | 50/50 | 37/50 (74.0%, 60.4%–84.1%) | 58.1% (37) | 58.1% (37) | — | 477.4 / 23,871 | 329.7 / 800.9 (50) | 1,189.6 / 2,759.1 (50) |
| Recent-Truncate | 49/50 | 20/49 (40.8%, 28.2%–54.8%) | 10.8% (37) | 0.0% (37) | — | 2,695.9 / 132,098 | 0.6 / 0.7 (49) | 808.1 / 1,511.6 (49) |
| Full-Context | 50/50 | 44/50 (88.0%, 76.2%–94.4%) | 97.3% (37) | — | — | 2,683.4 / 134,170 | 1.0 / 1.3 (50) | 4,946.5 / 5,568.8 (50) |

### 3.2 未测 41 题 / 可回答 40 题 / Cat 5 拒答 10 题

| 口径 | 策略 | 完成 | Judge 及 Wilson 95% CI | Chat 均题 / 总 Token |
| --- | --- | ---: | --- | ---: |
| 未测 41 题 | MemWeave v4.6-Phase2a | 41/41 | 36/41 (87.8%, 74.5%–94.7%) | 1,617.9 / 66,332 |
| 未测 41 题 | MemWeave v4.5.1 | 41/41 | 34/41 (82.9%, 68.7%–91.5%) | 1,854.0 / 76,016 |
| 未测 41 题 | MemWeave v4.4 | 41/41 | 33/41 (80.5%, 66.0%–89.8%) | 3,158.1 / 129,483 |
| 未测 41 题 | Naive-RAG | 41/41 | 32/41 (78.0%, 63.3%–88.0%) | 479.3 / 19,651 |
| 未测 41 题 | Recent-Truncate | 40/41 | 15/40 (37.5%, 24.2%–53.0%) | 2,693.4 / 107,737 |
| 未测 41 题 | Full-Context | 41/41 | 36/41 (87.8%, 74.5%–94.7%) | 2,683.6 / 110,027 |
| 可回答 40 题 | MemWeave v4.6-Phase2a | 40/40 | 34/40 (85.0%, 70.9%–92.9%) | 1,545.3 / 61,811 |
| 可回答 40 题 | MemWeave v4.5.1 | 40/40 | 31/40 (77.5%, 62.5%–87.7%) | 1,864.0 / 74,559 |
| 可回答 40 题 | MemWeave v4.4 | 39/40 | 29/39 (74.4%, 58.9%–85.4%) | 3,349.4 / 130,627 |
| 可回答 40 题 | Naive-RAG | 40/40 | 27/40 (67.5%, 52.0%–79.9%) | 473.5 / 18,940 |
| 可回答 40 题 | Recent-Truncate | 40/40 | 11/40 (27.5%, 16.1%–42.8%) | 2,698.0 / 107,919 |
| 可回答 40 题 | Full-Context | 40/40 | 34/40 (85.0%, 70.9%–92.9%) | 2,683.6 / 107,343 |
| Cat 5 拒答 10 题 | MemWeave v4.6-Phase2a | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 1,863.6 / 18,636 |
| Cat 5 拒答 10 题 | MemWeave v4.5.1 | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 1,743.9 / 17,439 |
| Cat 5 拒答 10 题 | MemWeave v4.4 | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 2,231.0 / 22,310 |
| Cat 5 拒答 10 题 | Naive-RAG | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 493.1 / 4,931 |
| Cat 5 拒答 10 题 | Recent-Truncate | 9/10 | 9/9 (100.0%, 70.1%–100.0%) | 2,686.6 / 24,179 |
| Cat 5 拒答 10 题 | Full-Context | 10/10 | 10/10 (100.0%, 72.2%–100.0%) | 2,682.7 / 26,827 |

### 3.3 同题配对与 McNemar 精确双侧检验（描述性统计）

| 口径 | v4.6-Phase2a 对照 | 配对 | 双对 | 胜–负 | 双错 | 净差 | McNemar p |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全部 50 题 | MemWeave v4.5.1 | 50/50 | 39 | 5–2 | 4 | +6.0pp | 0.453125 |
| 全部 50 题 | MemWeave v4.4 | 49/50 | 37 | 6–2 | 4 | +8.2pp | 0.289062 |
| 全部 50 题 | Naive-RAG | 50/50 | 36 | 8–1 | 5 | +14.0pp | 0.0390625 |
| 全部 50 题 | Recent-Truncate | 49/50 | 20 | 23–0 | 6 | +46.9pp | 2.38419e-07 |
| 全部 50 题 | Full-Context | 50/50 | 41 | 3–3 | 3 | +0.0pp | 1 |
| 未测 41 题 | MemWeave v4.5.1 | 41/41 | 32 | 4–2 | 3 | +4.9pp | 0.6875 |
| 未测 41 题 | MemWeave v4.4 | 41/41 | 31 | 5–2 | 3 | +7.3pp | 0.453125 |
| 未测 41 题 | Naive-RAG | 41/41 | 31 | 5–1 | 4 | +9.8pp | 0.21875 |
| 未测 41 题 | Recent-Truncate | 40/41 | 15 | 20–0 | 5 | +50.0pp | 1.90735e-06 |
| 未测 41 题 | Full-Context | 41/41 | 34 | 2–2 | 3 | +0.0pp | 1 |
| 可回答 40 题 | MemWeave v4.5.1 | 40/40 | 29 | 5–2 | 4 | +7.5pp | 0.453125 |
| 可回答 40 题 | MemWeave v4.4 | 39/40 | 27 | 6–2 | 4 | +10.3pp | 0.289062 |
| 可回答 40 题 | Naive-RAG | 40/40 | 26 | 8–1 | 5 | +17.5pp | 0.0390625 |
| 可回答 40 题 | Recent-Truncate | 40/40 | 11 | 23–0 | 6 | +57.5pp | 2.38419e-07 |
| 可回答 40 题 | Full-Context | 40/40 | 31 | 3–3 | 3 | +0.0pp | 1 |

### 3.4 五类题型（`conv-26` 50 题）

| 题型 | 题数 | MemWeave v4.6-Phase2a | MemWeave v4.5.1 | MemWeave v4.4 | Naive-RAG | Recent-Truncate | Full-Context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cat 1 多跳 | 10 | 7/10 (70.0%) | 6/10 (60.0%) | 5/10 (50.0%) | 1/10 (10.0%) | 2/10 (20.0%) | 9/10 (90.0%) |
| Cat 2 时态 | 10 | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 2/10 (20.0%) | 8/10 (80.0%) |
| Cat 3 推理 | 10 | 8/10 (80.0%) | 7/10 (70.0%) | 6/9 (66.7%) | 7/10 (70.0%) | 5/10 (50.0%) | 7/10 (70.0%) |
| Cat 4 单跳 | 10 | 9/10 (90.0%) | 8/10 (80.0%) | 8/10 (80.0%) | 9/10 (90.0%) | 2/10 (20.0%) | 10/10 (100.0%) |
| Cat 5 拒答 | 10 | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 10/10 (100.0%) | 9/9 (100.0%) | 10/10 (100.0%) |

### 3.5 相对 v4.5.1 的修复与回归明细

| 题号 | 题型 | 变化 | 证据 | 注入 v4.5.1→v4.6 | v4.6 回答摘录 |
| --- | --- | --- | --- | ---: | --- |
| conv-26:2 | Cat 3 | 修复 | D1:9、D1:11 | 50.0% → 50.0% | Caroline's recorded interests point toward **counseling / mental health** (turn 4df9fadb, 8 May 2023) and working with **trans people**, sup |
| conv-26:142 | Cat 4 | 修复 | D17:25 | 0.0% → 0.0% | Melanie describes life as being about learning and exploring, and says she’s glad she and Caroline can be on this trip together (turn da436c |
| conv-26:24 | Cat 1 | 修复 | D7:22、D5:4 | 50.0% → 0.0% | Melanie destresses by running — she said on 12 July 2023 that running longer is "a great way to destress and clear my mind," and it's been g |
| conv-26:37 | Cat 1 | 修复 | D8:6; D9:17 | 0.0% → 0.0% | Melanie's most recent recorded painting is a sunset painting she shared on 13 October 2023, which she had painted the week before (around ea |
| conv-26:61 | Cat 1 | 修复 | D15:16、D11:3 | 50.0% → 100.0% | Melanie has mentioned two acts she saw:  - **Matt Patterson** — the concert she attended for her daughter's birthday; she called him "so tal |
| conv-26:55 | Cat 1 | 回归 | D14:5、D8:6 | 0.0% → 0.0% | **Flowers.** Caroline painted a flower bouquet (turn 07ee984c, 25 Aug 2023), and drawing flowers is one of her favorites; Melanie's painting |
| conv-26:43 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 33.3% → 0.0% | Caroline makes painting and drawing — including self-portraits, a tree with a bright sun for an art show, and stained glass work — often cen |

### 3.6 `conv-26` 剩余错题逐题归因

| 题号 | 题型 | 相对 v4.5.1 | 缺失证据 | Chat Token | 参考 | v4.6 回答摘录 |
| --- | --- | --- | --- | ---: | --- | --- |
| conv-26:69 | Cat 3 | 旧错 | D13:16、D7:4 | 1274 | Thoughtful, authentic, driven | Melanie would likely describe Caroline as caring and kind-hearted, based on her comment that Caroline has "such a caring heart" and will giv |
| conv-26:66 | Cat 1 | 旧错 | D16:4 | 1624 | Roast marshmallows, tell stories | Melanie hikes and explores forests with her family, which she sees as a way to connect with nature and bond with each other (turn bcc703e6, |
| conv-26:59 | Cat 3 | 旧错 | 全部已注入 | 1588 | Somewhat, but not extremely religious | No clear basis to call Caroline religious. The record shows she made a stained glass window "for a local church" depicting her journey as a |
| conv-26:55 | Cat 1 | 回归 | D14:5、D8:6 | 1670 | Sunsets | **Flowers.** Caroline painted a flower bouquet (turn 07ee984c, 25 Aug 2023), and drawing flowers is one of her favorites; Melanie's painting |
| conv-26:85 | Cat 4 | 旧错 | D2:8 | 1676 | researching adoption agencies | Caroline suggested a summer plan in her 17 August 2023 session: a family outing, or something special just for the two of them — a chance to |
| conv-26:43 | Cat 1 | 回归 | D11:12、D11:8、D9:14 | 1592 | abstract art | Caroline makes painting and drawing — including self-portraits, a tree with a bright sun for an art show, and stained glass work — often cen |

## 四、分路由实报账单与保护资产核验

| 路由 | 请求数 | 有回执 | 实报 Token |
| --- | ---: | ---: | ---: |
| consolidation | 0 | 0 | 0 |
| chat | 51 | 51 | 80,447 |
| judge | 50 | 50 | 8,874 |
| memory_embedding | 0 | 0 | 0 |
| query_embedding | 50 | 50 | 540 |
| rerank | 50 | 50 | 160,437 |

- DeepSeek 累计结算 `settled_tokens`：**89,321**；已占/未结算预留 `reserved_tokens`：**0**；未确认请求 `unresolved_requests`：**0**；剩余预算：**340,679 / 430,000**；峰值预留：**109,907**。
- 保护资产 SHA-256：初始基线 **183/183**，完整历史清单 **430/430**（complete=True）。
