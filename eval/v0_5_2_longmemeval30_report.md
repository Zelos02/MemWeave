# MemWeave v0.5.2 · LongMemEval-S 分层对照报告（Stage 2，30 题）

- Manifest: `eval/v5_0_longmemeval30_manifest.json`（SHA-256 `a758a575b442...`，seed `20260501`）
- Judge: frozen **v3.2**（含 LongMemEval 官方 off-by-one 时态宽容与拒答口径）
- DeepSeek 实报总账单：**5,149,364 / 5,500,000 Token**（未确认请求 `6` 笔，历史资产 SHA-256 `PASS`）

## 一、核心对比（MemWeave v0.5.2 vs Naive-RAG）

| 策略 | 准确率（Wilson 95% CI） | R@5 | 注入命中 | 均题 Chat Token | TTFT P95 ms | 淘汰值泄露 |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **MemWeave v0.5.2** | **24/30 (80.0%, 62.7%–90.5%)** | 95.3% | 97.4% | 2,282.1 | 5,483.4 | **0** |
| Naive-RAG | 18/30 (60.0%, 42.3%–75.4%) | 77.3% | — | 1,113.1 | 2,170.8 | — |

- 同题配对：双对 `15` / **MemWeave 独赢 `9`** / Naive-RAG 独赢 `3` / 双错 `3`，净差 **`+20.0pp`**（McNemar exact `p = 0.1460`）。

## 二、七大任务分层准确率与成本

| 分层任务 | 题数 | MemWeave v0.5.2 | Naive-RAG | 均题 Chat Token | 均题离线 Token |
| :--- | ---: | ---: | ---: | ---: | ---: |
| knowledge-update | 6 | 4/6 (67%) | 4/6 (67%) | 2,022.3 | 159,228.5 |
| multi-session | 6 | 5/6 (83%) | 1/6 (17%) | 2,061.3 | 129,441.3 |
| temporal-reasoning | 6 | 5/6 (83%) | 3/6 (50%) | 2,382.8 | 160,968.7 |
| single-session-user | 4 | 3/4 (75%) | 3/4 (75%) | 1,649.0 | 155,093.8 |
| single-session-assistant | 4 | 3/4 (75%) | 4/4 (100%) | 3,096.0 | 166,372.2 |
| single-session-preference | 2 | 2/2 (100%) | 1/2 (50%) | 1,813.0 | 146,372.5 |
| abstention | 2 | 2/2 (100%) | 2/2 (100%) | 3,529.5 | 162,427.5 |

## 三、单题离线与在线成本拆解

- 均题纯巩固（extract + decide）：**96,939.6 Token**
- 均题 Entity Dossiers：**3,388.6 Token**
- 均题 MemScenes：**53,048.4 Token**
- 均题离线合计：**153,376.5 Token**

| # | Question ID | 任务类型 | Sessions / Turns | MW | NR | Chat Tok | 巩固 Tok | Dossier Tok | Scene Tok | Act / Sup / Inact | Leak |
| ---: | :--- | :--- | ---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `42ec0761` | knowledge-update | 48/521 | PASS | PASS | 1,928 | 98,979 | 2,104 | 101,573 | 119/8/6 | 0 |
| 2 | `2ce6a0f2` | multi-session | 47/480 | PASS | FAIL | 2,037 | 29,091 | 8,499 | 50,275 | 105/8/6 | 0 |
| 3 | `gpt4_483dd43c` | temporal-reasoning | 52/532 | PASS | PASS | 1,832 | 95,752 | 2,576 | 54,689 | 116/5/1 | 0 |
| 4 | `51a45a95` | single-session-user | 50/529 | PASS | FAIL | 1,211 | 105,679 | 732 | 54,514 | 122/0/0 | 0 |
| 5 | `4baee567` | single-session-assistant | 49/514 | PASS | PASS | 4,325 | 96,764 | 2,799 | 51,145 | 105/10/10 | 0 |
| 6 | `fca70973` | single-session-preference | 45/442 | PASS | FAIL | 1,836 | 83,984 | 0 | 45,451 | 95/1/1 | 0 |
| 7 | `gpt4_c27434e8_abs` | abstention | 47/482 | PASS | PASS | 5,388 | 92,978 | 0 | 49,199 | 101/5/5 | 0 |
| 8 | `72e3ee87` | knowledge-update | 51/496 | PASS | PASS | 1,819 | 103,631 | 4,626 | 54,479 | 112/9/9 | 0 |
| 9 | `cc06de0d` | multi-session | 42/462 | PASS | PASS | 2,073 | 21,280 | 1,243 | 48,478 | 125/7/6 | 0 |
| 10 | `gpt4_18c2b244` | temporal-reasoning | 44/495 | PASS | FAIL | 4,551 | 88,655 | 2,643 | 52,148 | 128/4/4 | 0 |
| 11 | `ba61f0b9` | knowledge-update | 45/454 | FAIL | FAIL | 2,097 | 96,672 | 5,425 | 49,203 | 130/6/6 | 0 |
| 12 | `gpt4_15e38248` | multi-session | 46/470 | PASS | FAIL | 2,036 | 98,602 | 7,734 | 48,288 | 133/10/7 | 0 |
| 13 | `gpt4_78cf46a3` | temporal-reasoning | 49/505 | PASS | FAIL | 2,018 | 105,080 | 2,026 | 51,583 | 139/2/2 | 0 |
| 14 | `76d63226` | single-session-user | 48/489 | PASS | PASS | 1,825 | 87,752 | 2,158 | 52,185 | 119/3/1 | 0 |
| 15 | `a40e080f` | single-session-assistant | 48/529 | PASS | PASS | 4,365 | 118,681 | 4,619 | 55,726 | 139/3/3 | 0 |
| 16 | `38146c39` | single-session-preference | 46/538 | PASS | PASS | 1,790 | 107,115 | 2,006 | 54,189 | 149/13/9 | 0 |
| 17 | `2133c1b5_abs` | abstention | 50/476 | PASS | PASS | 1,671 | 129,535 | 3,372 | 49,771 | 134/13/12 | 0 |
| 18 | `71315a70` | knowledge-update | 53/514 | PASS | PASS | 2,203 | 101,330 | 1,952 | 52,392 | 139/12/12 | 0 |
| 19 | `gpt4_7fce9456` | multi-session | 44/497 | FAIL | FAIL | 2,134 | 88,441 | 3,240 | 50,126 | 124/3/3 | 0 |
| 20 | `gpt4_4ef30696` | temporal-reasoning | 49/520 | PASS | PASS | 2,036 | 93,183 | 2,938 | 53,438 | 138/2/1 | 0 |
| 21 | `577d4d32` | single-session-user | 46/487 | FAIL | PASS | 1,817 | 111,122 | 736 | 50,090 | 153/2/2 | 0 |
| 22 | `e9327a54` | single-session-assistant | 50/533 | PASS | PASS | 1,943 | 117,426 | 8,869 | 53,007 | 122/9/7 | 0 |
| 23 | `4d6b87c8` | knowledge-update | 52/516 | PASS | PASS | 2,121 | 94,344 | 1,988 | 52,793 | 121/8/5 | 0 |
| 24 | `e831120c` | multi-session | 47/481 | PASS | FAIL | 2,092 | 98,877 | 1,420 | 49,054 | 109/13/10 | 0 |
| 25 | `gpt4_d31cdae3` | temporal-reasoning | 50/480 | PASS | FAIL | 1,939 | 112,284 | 10,764 | 53,367 | 121/24/20 | 0 |
| 26 | `95bcc1c8` | single-session-user | 46/487 | PASS | PASS | 1,743 | 100,491 | 3,308 | 51,608 | 139/10/7 | 0 |
| 27 | `8464fc84` | single-session-assistant | 45/484 | FAIL | PASS | 1,751 | 104,784 | 1,924 | 49,745 | 140/7/5 | 0 |
| 28 | `852ce960` | knowledge-update | 39/396 | FAIL | FAIL | 1,966 | 91,957 | 1,692 | 40,231 | 89/2/2 | 0 |
| 29 | `d6062bb9` | multi-session | 50/532 | PASS | FAIL | 1,996 | 106,408 | 5,552 | 60,040 | 130/6/5 | 0 |
| 30 | `6e984301` | temporal-reasoning | 50/513 | FAIL | PASS | 1,921 | 127,310 | 4,712 | 52,664 | 140/13/8 | 0 |

## 四、MemWeave 错题逐题诊断

### `ba61f0b9` (knowledge-update)
- **Question** (2023/08/03 (Thu) 06:02): How many women are on the team led by my former manager Rachel?
- **Gold**: `6`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`1.0`): Five women out of ten — Rachel described the team as half women (turn ce8ed3d5, 2023/01/18). A later record from 2023/07/20 also cites 6 women out of 10 (turn bfbdcb82), so the two accounts conflict; the earlier, more detailed discussion supports 5.

### `gpt4_7fce9456` (multi-session)
- **Question** (2023/03/08 (Wed) 23:58): How many properties did I view before making an offer on the townhouse in the Brookside neighborhood?
- **Gold**: `I viewed four properties before making an offer on the townhouse in the Brookside neighborhood. The reasons I didn't make an offer on them were: the kitchen of the bungalow needed serious renovation, the property in Cedar Creek was out of my budget, the noise from the highway was a deal-breaker for the 1-bedroom condo, and my offer on the 2-bedroom condo was rejected due to a higher bid.`
- **MemWeave** (mode=`current`, R@5=`0.3333333333333333`, inj=`0.6666666666666666`): The record doesn't give a total count of properties you viewed before the Brookside offer. It only mentions two specific viewings: a 3-bedroom bungalow in Oakwood on January 22nd and a property in Cedar Creek on February 1st that was out of budget. So the exact number is unavailable.

### `577d4d32` (single-session-user)
- **Question** (2023/05/30 (Tue) 23:54): What time do I stop checking work emails and messages?
- **Gold**: `7 pm`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`1.0`): No specific cutoff time is recorded. The closest relevant record is from 2023/05/29, when you mentioned wanting to unwind in the evening and not think about work during personal time (turn_id=13a2ae08-6302-456a-bf4d-eefb67c3138e), but no exact time for stopping work emails and messages was stated.

### `8464fc84` (single-session-assistant)
- **Question** (2023/05/30 (Tue) 23:01): I'm planning to visit the Vatican again and I was wondering if you could remind me of the name of that famous deli near the Vatican that serves the best cured meats and cheeses?
- **Gold**: `Roscioli`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`1.0`): No record of a deli name near the Vatican — the earlier Rome/Vatican turns (2023/05/26) only mention restaurants and souvenir shops generally, with no deli named. So that name isn't available in what I have.

### `852ce960` (knowledge-update)
- **Question** (2023/12/18 (Mon) 04:17): What was the amount I was pre-approved for when I got my mortgage from Wells Fargo?
- **Gold**: `$400,000`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`1.0`): $350,000 — you stated on 2023/08/11 that you were pre-approved for $350,000 from Wells Fargo for your $325,000 house purchase (turn_id 64139896-7980-4037-bbec-0ff141c6914a).

Note: in a later session (2023/11/30) you recalled it as $400,000 (turn_id 978cd713-b738-4704-ad40-cb2eb0b62334), which conflicts with the original figure.

### `6e984301` (temporal-reasoning)
- **Question** (2023/04/01 (Sat) 18:55): How many weeks have I been taking sculpting classes when I invested in my own set of sculpting tools?
- **Gold**: `3`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`1.0`): About 7 weeks. You started classes on 2023/02/11 (turn 7537f187) and said you'd been taking them "about 6 weeks" as of that same date (turn bd2adae3), then got your own tools on 2023/03/04 (turn 71c7f472) — roughly 7 weeks after starting.

