# MemWeave `v0.6.0` — 金山杯赛题 2「上下文关联关系分析」中文四维专项评测报告

- **评测模式**：确定性离线夹具（100% 合成脱敏校园办事 & 项目协作数据，受限窗口 `max_tokens = 4,096`，可零密钥一键复现）
- **评测规模**：18 个专项用例，覆盖赛题 2 全部四个核心赛点（多轮指代与跨会话追踪、条件变更同步与零旧值泄漏、双层冲突澄清与误报控制、有限窗口 Token 效率）

## 一、三组策略总览对比（受限窗口 `4,096 tok`）

| 策略变体 | 总通过率 | 维度1: 多轮指代/跨会话 | 维度2: 条件变更同步 | 维度3A: L1 冲突/缺口追问 | 维度3B: L2 隐性语义冲突 | 负例误报 | 旧值泄漏 | 平均 Prompt Tokens | L2 审核调用/Tokens |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Recent-Truncate`（滑动窗口基线） | **4/18 (22.2%)** | 0/5 | 3/5 | 0/5 | 0/2 | 0/1 | 0 | 1662.2 | 0 / 0 |
| `MemWeave (L1 白盒常驻)` | **16/18 (88.9%)** | 5/5 | 5/5 | 5/5 | 0/2 | 0/1 | **0** | 2242.2 | 0 / 0 |
| `MemWeave (L1 + L2 级联)` | **18/18 (100.0%)** | 5/5 | 5/5 | 5/5 | **2/2** | **0/1** | **0** | 2272.4 | 14 次 / 8416 tok |

## 二、核心结论（含 L1 vs L1+L2 消融分析）

1. **有限窗口长跨度增益**：在 `4,096 tok` 严格窗口与 20+ 轮干扰对话压力下，普通滑动窗口 `Recent-Truncate` 丢失早期条件与跨会话设定（仅 **4/18**），而 `MemWeave` 通过 L0 任务状态 + 双时态版本链 + 混合检索实现 **D1 多轮指代 5/5** 与 **D2 条件变更同步 5/5（0 旧值泄漏）**。
2. **L1 白盒门控（默认零延迟）**：无需额外 LLM 调用即可 100% 检出超预算、线上线下互斥、版本指代歧义与缺失前置条件（**5/5**），负例误报率 **0/1**。
3. **L1 + L2 级联消融收益**：开启可选 L2 语义冲突审核开关后，L1 已命中的硬冲突直接短路跳过（避免重复调用），仅对残余轮次触发审核，将跨轮隐性地点/合规语义冲突检出率从 **0/2** 提升至 **2/2**，总通过率达到 **18/18 (100.0%)**，且保持 **0 误报** 与 **0 旧值泄漏**。
4. **与国际公开长记忆双基准互证（`v0.5.5` 冻结 Judge 3.2 实测）**：
   - **LongMemEval-S 40-Q**：**`37/40 (92.5%)`** vs Naive-RAG `26/40 (65.0%)`（`+27.5pp`，配对 `11-0`，`p = 0.0010`，`0` 旧值泄漏，10-Q 盲测 `10/10`）。
   - **LoCoMo-100 Clean-DB 增量评测**：**`90/100 (90.0%)`**，平均对话仅 **`1,687.6 tok`**，TTFT P95 **`2.38s`**，`0` 旧值泄漏。

## 三、逐用例核验明细（`MemWeave L1+L2`）

| 用例 | 维度 | 通过 | 触发澄清 | 检出类型 | L2 触发 | Prompt Tokens |
| :--- | :--- | :---: | :---: | :--- | :---: | :---: |
| `D1-01` | `multi_turn_coreference` | PASS | 否 | `-` | 是 | 3448 |
| `D1-02` | `multi_turn_coreference` | PASS | 否 | `-` | 是 | 2515 |
| `D1-03` | `multi_turn_coreference` | PASS | 否 | `-` | 是 | 2504 |
| `D1-04` | `multi_turn_coreference` | PASS | 否 | `-` | 是 | 1792 |
| `D1-05` | `multi_turn_coreference` | PASS | 否 | `-` | 是 | 2355 |
| `D2-01` | `condition_update_sync` | PASS | 否 | `-` | 是 | 1800 |
| `D2-02` | `condition_update_sync` | PASS | 否 | `-` | 是 | 3972 |
| `D2-03` | `condition_update_sync` | PASS | 否 | `-` | 是 | 1207 |
| `D2-04` | `condition_update_sync` | PASS | 否 | `-` | 是 | 1699 |
| `D2-05` | `condition_update_sync` | PASS | 否 | `-` | 是 | 1205 |
| `D3-01` | `conflict_clarification_l1` | PASS | 是 | `slot_conflict` | 否 | 1948 |
| `D3-02` | `conflict_clarification_l1` | PASS | 是 | `slot_conflict` | 否 | 2338 |
| `D3-03` | `conflict_clarification_l1` | PASS | 是 | `value_conflict` | 否 | 2900 |
| `D3-04` | `conflict_clarification_l1` | PASS | 是 | `version_ambiguity` | 是 | 3952 |
| `D3-05` | `conflict_clarification_l1` | PASS | 是 | `missing_prerequisite, missing_prerequisite` | 否 | 1381 |
| `D3-06` | `conflict_negative_control` | PASS | 否 | `-` | 是 | 1687 |
| `D3-07` | `conflict_clarification_l2_implicit` | PASS | 是 | `semantic_conflict` | 是 | 2105 |
| `D3-08` | `conflict_clarification_l2_implicit` | PASS | 是 | `semantic_conflict` | 是 | 2096 |

## 四、复现命令

```bash
python -m eval.v0_6_0_jinshan_track1_eval --report eval/v0_6_0_jinshan_track1_report.md
```
