# MemWeave v0.5.5 · LongMemEval-S 40 题增量评测报告（Stage 2A 意图深度 + Stage 2B 跨会话主题 MemScenes）

- 隔离状态目录：`data/benchmarks/v0_5_5_longmemeval40_state`（从冻结 `v5_0_longmemeval30_state` 与 `v0_5_3_longmemeval_holdout10_state` 只读克隆，0 原始轮次重嵌，0 全量重巩固）
- Judge: frozen **v3.2** | 历史资产 SHA-256：**PASS** | DeepSeek 实报：**592,616 Token**

## 一、30 题主测 + 10 题未知盲测 + 40 题合并汇总

| 子集 | 题数 | MemWeave v0.5.5 (Wilson 95% CI) | Naive-RAG (Wilson 95% CI) | 净差 | 配对胜负 | McNemar p | R@5 | 注入命中 | 均题 Chat Tok | TTFT P95 ms | 均题 Topic Tok | 淘汰值泄露 |
| :--- | ---: | :--- | :--- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 30 题主测 | 30 | **27/30 (90.0%, 74.4%–96.5%)** | 18/30 (60.0%, 42.3%–75.4%) | **+30.0pp** | 9–0 | 0.0039 | 95.3% | 96.8% | 2,401.1 | 3,171.4 | 11,956.2 | **0** |
| **10 题盲测留出集** | 10 | **10/10 (100.0%, 72.2%–100.0%)** | 8/10 (80.0%, 49.0%–94.3%) | **+20.0pp** | 2–0 | 0.5000 | 92.6% | 92.6% | 2,359.3 | 2,778.9 | 12,650.4 | **0** |
| **合并全量 40 题** | 40 | **37/40 (92.5%, 80.1%–97.4%)** | 26/40 (65.0%, 49.5%–77.9%) | **+27.5pp** | **11–0** | **0.0010** | **94.6%** | **95.8%** | 2,390.7 | 3,151.7 | 12,129.7 | **0** |

## 二、40 题七大任务分层准确率汇总

| 分层任务 | 题数 | MemWeave v0.5.5 | Naive-RAG | 净差 | 均题 Chat Token |
| :--- | ---: | ---: | ---: | ---: | ---: |
| knowledge-update | 8 | **7/8 (88%)** | 6/8 (75%) | +12pp | 2,181.6 |
| multi-session | 8 | **7/8 (88%)** | 2/8 (25%) | +62pp | 2,385.6 |
| temporal-reasoning | 8 | **8/8 (100%)** | 5/8 (62%) | +38pp | 2,606.9 |
| single-session-user | 5 | **4/5 (80%)** | 4/5 (80%) | +0pp | 1,825.4 |
| single-session-assistant | 5 | **5/5 (100%)** | 5/5 (100%) | +0pp | 2,618.6 |
| single-session-preference | 3 | **3/3 (100%)** | 1/3 (33%) | +67pp | 1,848.0 |
| abstention | 3 | **3/3 (100%)** | 3/3 (100%) | +0pp | 3,490.0 |

## 三、错题诊断

### `51a45a95` (single-session-user)
- **Question**: Where did I redeem a $5 coupon on coffee creamer?
- **Gold**: `Target`
- **MemWeave** (tok=1211, inj=1.0): You redeemed the $5 coffee creamer coupon last Sunday (2023/05/28), but the record doesn’t say where you redeemed it.

### `gpt4_7fce9456` (multi-session)
- **Question**: How many properties did I view before making an offer on the townhouse in the Brookside neighborhood?
- **Gold**: `I viewed four properties before making an offer on the townhouse in the Brookside neighborhood. The reasons I didn't make an offer on them were: the kitchen of the bungalow needed serious renovation, the property in Cedar Creek was out of my budget, the noise from the highway was a deal-breaker for the 1-bedroom condo, and my offer on the 2-bedroom condo was rejected due to a higher bid.`
- **MemWeave** (tok=2697, inj=0.5): Three properties: the 1-bedroom downtown condo (Feb 10, rejected for highway noise), the 2-bedroom condo with modern appliances and community pool (Feb 15), and the 3-bedroom bungalow in Oakwood (Jan 22, kitchen needing renovation) — before your Feb 25 offer on the Brookside townhouse. (The Cedar Creek property on Feb 1 was a search/budget miss, so it may count as a fourth viewing if you actually 

### `852ce960` (knowledge-update)
- **Question**: What was the amount I was pre-approved for when I got my mortgage from Wells Fargo?
- **Gold**: `$400,000`
- **MemWeave** (tok=1967, inj=1.0): $350,000 — you said on 2023/08/11: "I got pre-approved for $350,000 from Wells Fargo" (turn_id 64139896-7980-4037-bbec-0ff141c6914a).

Note: in a later session (2023/11/30, turn_id 978cd713-b738-4704-ad40-cb2eb0b62334) you recalled "$400,000," but the dated record from the time of your pre-approval says $350,000, so that figure stands.

