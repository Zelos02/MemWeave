# MemWeave v5.0 Track 1B · LongMemEval-S 分层对照报告（Stage 1，10 题）

- Manifest: `eval/v5_0_longmemeval30_manifest.json`（SHA-256 `a758a575b442...`，seed `20260501`）
- Judge: frozen **v3.2**（含 LongMemEval 官方 off-by-one 时态宽容与拒答口径）
- DeepSeek 实报总账单：**1,661,612 / 1,850,000 Token**（未确认请求 `4` 笔，历史资产 SHA-256 `PASS`）

## 一、核心对比（MemWeave v5.0 vs Naive-RAG）

| 策略 | 准确率（Wilson 95% CI） | R@5 | 注入命中 | 均题 Chat Token | TTFT P95 ms | 淘汰值泄露 |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **MemWeave v5.0** | **6/10 (60.0%, 31.3%–83.2%)** | 97.2% | 86.1% | 2,587.5 | 3,657.9 | **0** |
| Naive-RAG | 6/10 (60.0%, 31.3%–83.2%) | 84.3% | — | 1,184.7 | 4,378.9 | — |

- 同题配对：双对 `4` / **MemWeave 独赢 `2`** / Naive-RAG 独赢 `2` / 双错 `2`，净差 **`+0.0pp`**（McNemar exact `p = 1.0000`）。

## 二、七大任务分层准确率与成本

| 分层任务 | 题数 | MemWeave v5.0 | Naive-RAG | 均题 Chat Token | 均题离线 Token |
| :--- | ---: | ---: | ---: | ---: | ---: |
| knowledge-update | 2 | 2/2 (100%) | 2/2 (100%) | 1,845.0 | 182,696.0 |
| multi-session | 2 | 0/2 (0%) | 1/2 (50%) | 1,590.0 | 79,433.0 |
| temporal-reasoning | 2 | 2/2 (100%) | 1/2 (50%) | 3,213.0 | 148,231.5 |
| single-session-user | 1 | 1/1 (100%) | 0/1 (0%) | 1,293.0 | 160,925.0 |
| single-session-assistant | 1 | 1/1 (100%) | 1/1 (100%) | 1,978.0 | 150,708.0 |
| single-session-preference | 1 | 0/1 (0%) | 0/1 (0%) | 1,749.0 | 129,435.0 |
| abstention | 1 | 0/1 (0%) | 1/1 (100%) | 7,559.0 | 142,177.0 |

## 三、单题离线与在线成本拆解

- 均题纯巩固（extract + decide）：**81,679.3 Token**
- 均题 Entity Dossiers：**2,522.2 Token**
- 均题 MemScenes：**56,195.1 Token**
- 均题离线合计：**140,396.6 Token**

| # | Question ID | 任务类型 | Sessions / Turns | MW | NR | Chat Tok | 巩固 Tok | Dossier Tok | Scene Tok | Act / Sup / Inact | Leak |
| ---: | :--- | :--- | ---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `42ec0761` | knowledge-update | 48/521 | PASS | PASS | 1,818 | 98,979 | 2,104 | 101,573 | 119/8/6 | 0 |
| 2 | `2ce6a0f2` | multi-session | 47/480 | FAIL | FAIL | 1,785 | 29,091 | 8,499 | 50,275 | 105/8/6 | 0 |
| 3 | `gpt4_483dd43c` | temporal-reasoning | 52/532 | PASS | PASS | 1,925 | 95,752 | 2,576 | 54,689 | 116/5/1 | 0 |
| 4 | `51a45a95` | single-session-user | 50/529 | PASS | FAIL | 1,293 | 105,679 | 732 | 54,514 | 122/0/0 | 0 |
| 5 | `4baee567` | single-session-assistant | 49/514 | PASS | PASS | 1,978 | 96,764 | 2,799 | 51,145 | 105/10/10 | 0 |
| 6 | `fca70973` | single-session-preference | 45/442 | FAIL | FAIL | 1,749 | 83,984 | 0 | 45,451 | 95/1/1 | 0 |
| 7 | `gpt4_c27434e8_abs` | abstention | 47/482 | FAIL | PASS | 7,559 | 92,978 | 0 | 49,199 | 101/5/5 | 0 |
| 8 | `72e3ee87` | knowledge-update | 51/496 | PASS | PASS | 1,872 | 103,631 | 4,626 | 54,479 | 112/9/9 | 0 |
| 9 | `cc06de0d` | multi-session | 42/462 | FAIL | PASS | 1,395 | 21,280 | 1,243 | 48,478 | 125/7/6 | 0 |
| 10 | `gpt4_18c2b244` | temporal-reasoning | 44/495 | PASS | FAIL | 4,501 | 88,655 | 2,643 | 52,148 | 128/4/4 | 0 |

## 四、MemWeave 错题逐题诊断

### `2ce6a0f2` (multi-session)
- **Question** (2023/03/08 (Wed) 23:27): How many different art-related events did I attend in the past month?
- **Gold**: `4`
- **MemWeave** (mode=`current`, R@5=`0.75`, inj=`0.75`): Three, based on the records:

1. **"Women in Art" exhibition** — attended February 10, 2023, where you were drawn to local artist Rachel Lee's work (turn b37944cf).
2. **Children's Museum "Art Afternoon"** — volunteered February 17, 2023, helping kids create artwork inspired by famous paintings (source turn a4443494).
3. **Lecture "The Evolution of Street Art"** at the Art Gallery — attended March

### `fca70973` (single-session-preference)
- **Question** (2023/08/15 (Tue) 23:59): I am planning another theme park weekend; do you have any suggestions?
- **Gold**: `The user would prefer theme park suggestions that cater to their interest in both thrill rides and special events, utilizing their previous experiences at Disneyland, Knott's Berry Farm, Six Flags Magic Mountain, and Universal Studios Hollywood as a reference point. They would also appreciate recommendations that highlight unique food experiences and nighttime shows. The user might not prefer suggestions that focus solely on one aspect of theme parks, such as only thrill rides or only family-friendly attractions, and may not be interested in parks that lack special events or unique dining options.`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`1.0`): You've already visited Disneyland, Knott's Berry Farm, Six Flags Magic Mountain, and Universal Studios Hollywood (turn 2562e135), so for a repeat weekend I'd suggest timing it around seasonal events rather than the parks themselves — e.g., Disneyland's Halloween Time starting mid-September 2023, or Grinchmas from late November 2023 (turn fd1240e3). Both are grounded in that same August 2023 conver

### `gpt4_c27434e8_abs` (abstention)
- **Question** (2023/05/23 (Tue) 11:26): Which project did I start first, the Ferrari model or the Porsche 991 Turbo S model?
- **Gold**: `The information provided is not enough. You did not mention starting the Porsche 991 Turbo S model.`
- **MemWeave** (mode=`history`, R@5=`None`, inj=`None`): You started the Ferrari model first. You said you began the Ferrari 288 GTO about three weeks before 2023/05/23 (so around early May 2023), while the Japanese Zero was started about a month earlier—but no record mentions a Porsche 991 Turbo S model, so I can't compare against that.

### `cc06de0d` (multi-session)
- **Question** (2023/05/30 (Tue) 23:25): For my daily commute, how much more expensive was the taxi ride compared to the train fare?
- **Gold**: `$6`
- **MemWeave** (mode=`current`, R@5=`1.0`, inj=`0.5`): The record only gives the taxi fare: $12 after missing the train by 5 minutes last Wednesday. It does not state the train fare, so the difference cannot be calculated from the available information.

