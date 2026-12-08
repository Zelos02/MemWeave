# MemWeave v0.5.5 · LongMemEval-S 分层对照报告（Stage 1，10 题）

- Manifest: `eval/v5_0_longmemeval30_manifest.json`（SHA-256 `225097335be5...`，seed `20260503`）
- Judge: frozen **v3.2**（含 LongMemEval 官方 off-by-one 时态宽容与拒答口径）
- DeepSeek 实报总账单：**592,616 / 1,200,000 Token**（未确认请求 `0` 笔，历史资产 SHA-256 `PASS`）

## 一、核心对比（MemWeave v0.5.5 vs Naive-RAG）

| 策略 | 准确率（Wilson 95% CI） | R@5 | 注入命中 | 均题 Chat Token | TTFT P95 ms | 淘汰值泄露 |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **MemWeave v0.5.5** | **10/10 (100.0%, 72.2%–100.0%)** | 92.6% | 92.6% | 2,359.3 | 2,778.9 | **0** |
| Naive-RAG | 8/10 (80.0%, 49.0%–94.3%) | 94.4% | — | 933.3 | 1,468.1 | — |

- 同题配对：双对 `8` / **MemWeave 独赢 `2`** / Naive-RAG 独赢 `0` / 双错 `0`，净差 **`+20.0pp`**（McNemar exact `p = 0.5000`）。

## 二、七大任务分层准确率与成本

| 分层任务 | 题数 | MemWeave v0.5.5 | Naive-RAG | 均题 Chat Token | 均题离线 Token |
| :--- | ---: | ---: | ---: | ---: | ---: |
| knowledge-update | 2 | 2/2 (100%) | 2/2 (100%) | 2,144.0 | 167,358.5 |
| multi-session | 2 | 2/2 (100%) | 1/2 (50%) | 1,913.0 | 166,948.5 |
| temporal-reasoning | 2 | 2/2 (100%) | 2/2 (100%) | 2,130.0 | 183,331.5 |
| single-session-user | 1 | 1/1 (100%) | 1/1 (100%) | 2,419.0 | 161,624.0 |
| single-session-assistant | 1 | 1/1 (100%) | 1/1 (100%) | 3,563.0 | 177,397.0 |
| single-session-preference | 1 | 1/1 (100%) | 0/1 (0%) | 1,908.0 | 172,772.0 |
| abstention | 1 | 1/1 (100%) | 1/1 (100%) | 3,329.0 | 214,393.0 |

## 三、单题离线与在线成本拆解

- 均题纯巩固（extract + decide）：**107,620.1 Token**
- 均题 Entity Dossiers：**2,477.0 Token**
- 均题 MemScenes：**53,398.8 Token**
- 均题离线合计：**176,146.3 Token**

| # | Question ID | 任务类型 | Sessions / Turns | MW | NR | Chat Tok | 巩固 Tok | Dossier Tok | Scene Tok | Act / Sup / Inact | Leak |
| ---: | :--- | :--- | ---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `26bdc477` | knowledge-update | 48/498 | PASS | PASS | 1,937 | 100,042 | 2,658 | 50,854 | 119/7/5 | 0 |
| 2 | `0ea62687` | multi-session | 43/460 | PASS | PASS | 2,143 | 98,416 | 700 | 47,699 | 134/0/0 | 0 |
| 3 | `a3045048` | temporal-reasoning | 53/584 | PASS | PASS | 2,172 | 95,374 | 4,764 | 63,645 | 131/5/5 | 0 |
| 4 | `ec81a493` | single-session-user | 51/495 | PASS | PASS | 2,419 | 97,928 | 720 | 50,636 | 107/15/15 | 0 |
| 5 | `e982271f` | single-session-assistant | 54/589 | PASS | PASS | 3,563 | 104,479 | 1,937 | 58,007 | 135/12/9 | 0 |
| 6 | `afdc33df` | single-session-preference | 46/502 | PASS | FAIL | 1,908 | 108,544 | 2,073 | 50,419 | 137/3/3 | 0 |
| 7 | `gpt4_fe651585_abs` | abstention | 49/492 | PASS | PASS | 3,329 | 148,441 | 2,015 | 51,685 | 130/2/1 | 0 |
| 8 | `603deb26` | knowledge-update | 48/472 | PASS | PASS | 2,351 | 103,654 | 2,822 | 50,017 | 120/10/6 | 0 |
| 9 | `dd2973ad` | multi-session | 49/516 | PASS | FAIL | 1,683 | 106,942 | 3,697 | 52,629 | 134/6/5 | 0 |
| 10 | `gpt4_7a0daae1` | temporal-reasoning | 61/561 | PASS | PASS | 2,088 | 112,381 | 3,384 | 58,397 | 126/5/4 | 0 |
