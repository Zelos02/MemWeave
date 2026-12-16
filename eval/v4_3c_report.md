# MemWeave v4.3c 转正验收

**两路开关已转正。** `MEMWEAVE_ENABLE_ENTITY_GRAPH=true`，`MEMWEAVE_ENABLE_TEMPORAL_INDEX=true`。

| 闸门 | 硬标准 | 实测 | 结果 |
| --- | --- | --- | --- |
| G1 | 本轮 PG16 全量和四态离线回归通过，沿用 v4.3b 合格延迟 | 离线 3/3，PG 通过 470 项 | PASS |
| G2 | v4.3 双开真机 24/24，本轮四态 fake 各 12/12 | 自研跨领域与旅行各 12/12，关键题 A2 / C2 / S2 均 PASS | PASS |
| G3 | 旧 LoCoMo ≥17/20，前台 ≤70,000 Token | 18/20，60,639 Token | PASS |
| G4 | 旧 LongMemEval-S ≥4/6，前台 ≤30,000 Token | 5/6，26,786 Token | PASS |
| G5 | conv-41 完成 15/15，Judge ≥11/15，前台 ≤72,000 Token，:37 无超窗错误 | 已完成 15/15，Judge 12/15，前台 61,557 Token | PASS |
| G6 | 本轮 DeepSeek ≤80,000 Token，厂商回执齐全，保护资产 SHA-256 一致 | 实报 29,584 Token，SHA-256 295/295 | PASS |

## 65 题合并总览

完成 65/65，通过 59/65。 公开基准按冻结 Judge，独立的自研题按各自验收规则计数。

| 套件 | 结果来源 | 完成 | 通过 | 前台 Chat Token |
| --- | --- | ---: | ---: | ---: |
| 旧 LoCoMo · conv-26 | v4.3b | 20/20 | 18/20 | 60,639 |
| 旧 LongMemEval-S | v4.3b | 6/6 | 5/6 | 26,786 |
| 未见 LoCoMo · conv-41 | v4.3b + v4.3c | 15/15 | 12/15 | 61,557 |
| 自研跨领域 | v4.3 | 12/12 | 12/12 | 23,214 |
| 自研旅行 | v4.3 | 12/12 | 12/12 | 46,421 |

v4.3b 的 32 道公开题由 20 道旧 LoCoMo、6 道旧 LongMemEval-S 和 6 道已通过的 conv-41 组成。 自研沿用 v4.3 双开真机结果，A2、C2、S2 均通过。

## 离线与默认配置复验

`pytest` 470 通过、0 失败、0 跳过，环境 `PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) / pgvector 0.8.7`。 Stage 1 厂商请求 0。

| 图谱 / 时间 | Phase 3 正确率 / 污染率 | Phase 4 fixture | 跨领域 fake | 旅行 fake |
| --- | ---: | ---: | ---: | ---: |
| OFF / OFF | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| ON / OFF | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| OFF / ON | 1.0 / 0 | 7/7 | 12/12 | 12/12 |
| ON / ON | 1.0 / 0 | 7/7 | 12/12 | 12/12 |

G1 沿用 v4.3b 同代码复跑通过的冷启动记录。

| 冷启动 | v4.3b P95（ms） | 上限（ms） |
| --- | ---: | ---: |
| Arm 4 触发题 | 8.04 | 10 |
| Arm 3 单路 | 13.15 | 15 |
| Arm 3 + Arm 4 | 15.05 | 18 |

新默认双开全量复验 PASS。PG16 `pytest` 470 通过、0 失败、0 跳过。 Phase 3 1.0 / 0，Phase 4 7/7，跨领域 fake 12/12，旅行 fake 12/12。

保护资产 SHA-256 295/295，清单摘要 `56e18ced353e2784cca7107e0c0aac09c61320e0c655de4fbaa26774c4c5cbdc`。

### `conv-41:37` 超窗修复

v4.3b 在 2 次 Chat 调用后中断，输出「当前输入超过上下文预算，请缩短消息后重试。」，前台 6,820 Token。

v4.3c 超窗报错 0 次，冻结 Judge PASS，前台 2,343 Token。Chat 调用 1 次，工具请求 无。

回答列出争取退伍军人权益的游行、探访退伍军人医院、5 公里慈善跑三类活动。参考答案另含请愿和聚会，按冻结 3.2 协议判为通过。

参考答案「Petition, march, party, visiting veterans hospital, 5K charity run」

已注入参考来源 `D21:22`、`D24:1`、`D29:4`。

本题真机走单步直答，压缩计数为 0。离线 4,096 窗口的并行工具复现覆盖带提示占位和最短 JSON 两个分支，均保持调用与响应 ID 一一配对并生成最终答复。

## conv-41 合并与配对

完整度 15/15，Judge 12/15，前台 61,557 Token。 v4.3c 与复用的 v4.3b 均双开，Chat 与冻结 Judge 温度均为 0.0，使用相同权威缓存。

前台用量由复用六题的 33,743 与本轮已判分题的 27,814 Token 组成。 本轮可用于 G5 的前台额度为 38,257 Token。

| 冻结 v4.0e 对照 | 全集 Judge | 前台 Token | 已配对 | 本轮组合独赢 / 对照独赢 |
| --- | ---: | ---: | ---: | ---: |
| Arm 3 ON | 11/15 | 58,406 | 15 | 3 / 2 |
| Arm 3 OFF | 9/15 | 59,157 | 15 | 3 / 0 |
| Naive-RAG | 9/15 | 6,965 | 15 | 4 / 1 |

| 题目 | 组合来源 | 组合 Judge | 组合 Chat Token | 冻结 ON | 冻结 OFF | 冻结 Naive-RAG |
| --- | --- | --- | ---: | --- | --- | --- |
| `conv-41:170` | v4.3b | PASS | 11,196 | PASS | PASS | PASS |
| `conv-41:176` | v4.3b | PASS | 4,901 | PASS | FAIL | PASS |
| `conv-41:167` | v4.3b | PASS | 4,920 | PASS | PASS | PASS |
| `conv-41:29` | v4.3b | PASS | 5,601 | FAIL | PASS | FAIL |
| `conv-41:37` | v4.3c | PASS | 2,343 | FAIL | FAIL | FAIL |
| `conv-41:30` | v4.3b | PASS | 2,196 | PASS | PASS | FAIL |
| `conv-41:17` | v4.3b | PASS | 4,929 | FAIL | FAIL | FAIL |
| `conv-41:50` | v4.3c | FAIL | 2,360 | FAIL | FAIL | FAIL |
| `conv-41:8` | v4.3c | FAIL | 4,555 | PASS | FAIL | FAIL |
| `conv-41:88` | v4.3c | PASS | 2,126 | PASS | PASS | PASS |
| `conv-41:99` | v4.3c | PASS | 2,288 | PASS | PASS | PASS |
| `conv-41:135` | v4.3c | PASS | 2,201 | PASS | PASS | PASS |
| `conv-41:1` | v4.3c | PASS | 2,216 | PASS | PASS | PASS |
| `conv-41:63` | v4.3c | FAIL | 7,426 | PASS | FAIL | PASS |
| `conv-41:20` | v4.3c | PASS | 2,299 | PASS | PASS | PASS |

## 本轮与冻结账单

本轮完成 9/9 道增量题。DeepSeek 实报 29,584 / 80,000 Token，厂商回执 39/39，公开整理请求 0。

| 本轮路由 | 请求 | 有回执请求 | 实报 Token |
| --- | ---: | ---: | ---: |
| Chat | 12 | 12 | 27,814 |
| Judge | 9 | 9 | 1,770 |
| 整理 | 0 | 0 | 0 |
| Embedding | 9 | 9 | 98 |
| Rerank | 9 | 9 | 19,790 |

v4.3b 复用的 32 题包含 Chat 121,168、Judge 6,220 Token。 v4.3b 当轮账本来自当时全部请求，单独记录 Chat 130,137、Judge 6,319、整理 0、Embedding 406、Rerank 86,742 Token。

v4.3 复用的 24 道自研真机历史账本为 Chat 69,635、整理 20,148、Judge 0、Embedding 2,106、Rerank 25,902 Token。

`conv-41` 权威缓存已有整理计量 397,805 Token。

## 公开项目 Token 标杆

- Mem0 托管版单次检索的平均上下文为 LoCoMo 6,956、LongMemEval 6,787 Token。该发布使用一检索一回答，采用托管版优化。[Mem0 评测协议与结果](https://mem0.ai/blog/mem0-the-token-efficient-memory-algorithm)
- Zep 的多域检索组给出上下文中位数，LoCoMo 5,760、LongMemEval 4,408 Token。数字对应 Zep 发布的服务配置。[Zep 评测方法与结果](https://www.getzep.com/research/memory-benchmarks/)
- Hindsight 文档中的 8,192 是 Recall 示例的返回上限。其 AMB 原始结果中的平均上下文为 LoCoMo 36,235.4、LongMemEval-S 43,624.5、BEAM 10M 27,342.0 Token。[Recall 接口](https://hindsight.ai/oss/developer/api/main-methods) · [LoCoMo 原始结果](https://github.com/hindsightai/agent-memory-benchmark/blob/main/outputs/locomo/locomo-hindsight/rag/locomo10.json.gz) · [LongMemEval-S 原始结果](https://github.com/hindsightai/agent-memory-benchmark/blob/main/outputs/longmemeval/hindsight/rag/s.json.gz) · [BEAM 10M 原始结果](https://github.com/hindsightai/agent-memory-benchmark/blob/main/outputs/beam/hindsight/single-query/10m.json.gz)

v4.3c 按题累加所有 Chat 提示和生成的厂商实报 Token，单列 Judge、整理、Embedding 和 Rerank。上述公开值来自不同题集、模型、聚合统计与请求边界，只供阈值校准时参考。

本轮厂商回执流水仅在本地保存（`../data/benchmarks/v4_3c_live_state/provider_ledger.jsonl`）

[验收 JSON 与逐题原始证据](v4_3c_results.json)
