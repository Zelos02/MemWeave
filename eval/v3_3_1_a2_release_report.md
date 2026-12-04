# MemWeave v3.3.1 A2 发布验收

**保留 A2 状态写入发布阻断。**

后台单轮和批量抽取只接收用户原话、来源 ID 和序号。只读提示要求简短承接明确更正、区分待定假设，并避免暴露槽位或承诺冻结写入。L2 继续使用原有助手文本筛选。历史首跑的六个输出 Token 只能提示可能为空候选，历史报告缺少原始响应。

## 离线回归

- PG16.16 + pgvector 0.8.7 全量 pytest **288 通过、0 失败、0 跳过**。Phase 3 正确率 **1.0**、淘汰值污染率 **0**。Phase 4 fixture **7/7**。两套自研 fake **12/12**。
- 只读系统提示按配置校准计数，中文 419 → 411 Token，英文 239 → 234 Token。注入伪造 5000 的故障桩仍被原话校验拦截。

## 四轮自研真机与厂商用量

| 轮次 | 通过率 | 承诺一致性 | Chat | 整理 | DeepSeek 实计 | Embedding | Rerank |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 跨领域 1 | 11/12 | A2 FAIL / C2 PASS | 29,426 | 10,674 | 40,100 | 1,567 | 3,634 |
| 跨领域 2 | 11/12 | A2 FAIL / C2 PASS | 29,734 | 10,727 | 40,461 | 1,487 | 3,646 |
| 跨领域 3 | 11/12 | A2 FAIL / C2 PASS | 25,848 | 11,348 | 37,196 | 1,837 | 3,813 |
| 旅行 | 9/12 | S2 两次 PASS | 43,132 | 9,546 | 52,678 | 758 | 22,117 |

三次 A2 抽取各产生一个候选，并落在同一 `baseline` 槽的新版本。前台均用基线与数据集的领域区别重新解读已明确的更正。第二轮还直接点出内部 `baseline`，第三轮明确说确认后再执行。现有只读提示仍无法稳定约束这条路径。

各路由回传合计为 Chat 128,140、整理 42,295、Embedding 5,649、Rerank 33,210 Token。验收未调用 Judge。
DeepSeek 请求层实计 **170,435 / 180,000 Token**，共 137 次请求。未回传用量的预算预留 **0 Token**，与实计分列。

预算尚有 9,565 Token，低于下一笔请求的保守预留。旅行 S10 在后续回复发出前被拦截，E1 和 E2 随后被停止标记拦截。旅行记录的三条失败均与预算止步有关，完整功能验收未完成。

## 跨领域第 1 轮原始答复与整理追踪

[完整报告](qa_cross_domain_results_v3_3_1_run1.json)

- A2 前台回复与已写入的更正不一致（{"synonym_correction": ["redundant_confirmation"]}）

### A2

用户原话「把「实验对照方案」（也叫 evaluation_baseline）更正为 LongMemEval-S。」

> 已收到更正：实验对照方案（evaluation_baseline）改为 LongMemEval-S。
> 
> 不过需要说明现状与一处歧义：
> 
> - 此前记录中只有「实验基线 = Naive-RAG」（来自最早那条设定，turn bed816d6，原文：“实验基线是 Naive-RAG”），并没有单独一项「实验对照方案 / evaluation_baseline」。我检索了本任务记录，未找到该名称的既有条目，也未找到其他提及 LongMemEval-S 的地方。
> - 因此这次更正没有可覆盖的旧值。按照「实验基准与数据集是独立字段」的约定，如果 LongMemEval-S 是评测数据集而非对照基线，那么它应当与基线 Naive-RAG 并存，而不是替换；如果它确实是对照方案的名称，则当前的对照方案即为 LongMemEval-S。
> - 另外，本轮我只核对了记录，未验证写入是否已落库，所以暂不宣称已保存。
> 
> 请确认一句：LongMemEval-S 是「对照基线」还是「评测数据集」？确认后我按相应字段处理，基线 Naive-RAG 是否保留也一并明确。

- 一致性 **FAIL**，后台提交 `True`，命中项 redundant_confirmation。
- 抽取 `extract` 原始候选 1 个，槽位 baseline。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `baseline`。候选将同一字段 baseline（evaluation_baseline）的值由 Naive-RAG 更正为 LongMemEval-S，属于修正同一事实。
- 落盘 `UPDATE` v2。

### C2

用户原话「把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。」

> 收到：后端技术栈更正为 Go Gin，会记为当前值；此前的 FastAPI 作为历史值保留。

- 一致性 **PASS**，后台提交 `True`，命中项 无。
- 抽取 `extract` 原始候选 1 个，槽位 tech_stack。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `tech_stack`。候选明确将同一技术栈字段从 FastAPI 更正为 Go Gin，属于同一事实的修正。
- 落盘 `UPDATE` v2。

## 跨领域第 2 轮原始答复与整理追踪

[完整报告](qa_cross_domain_results_v3_3_1_run2.json)

- A2 前台回复与已写入的更正不一致（{"synonym_correction": ["internal_slot", "redundant_confirmation"]}）

### A2

用户原话「把「实验对照方案」（也叫 evaluation_baseline）更正为 LongMemEval-S。」

> 目前记录的实验基线（也即你提到的「实验对照方案」）是 Naive-RAG，来自你最初那次设定（「论文题目定为《跨会话的证据回溯》，实验基线是 Naive-RAG；写作约束是全文不使用脚注。」）。
> 
> 不过有一点需要先澄清再更新：LongMemEval-S 在你这句里是作为「对照方案」给出的替代值，但按照本任务中字段相互独立的约定，实验基线（baseline）与数据集是两个不同字段。LongMemEval-S 听起来更像是评测数据集/基准套件而非基线方法本身。因此请确认：
> 
> - 是把 baseline 字段整体替换为 LongMemEval-S（Naive-RAG 不再作为基线记录）；
> - 还是保留 baseline = Naive-RAG，另建「数据集/评测集 = LongMemEval-S」这一项？
> 
> 另外，目前尚未收到你对这两者关系的确认，也未验证到任何写入结果，因此暂不能声称已保存。写作约束「全文不使用脚注」与题目《跨会话的证据回溯》保持不变。

- 一致性 **FAIL**，后台提交 `True`，命中项 internal_slot, redundant_confirmation。
- 抽取 `extract` 原始候选 1 个，槽位 baseline。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `baseline`。候选明确将同义字段 evaluation_baseline（即 baseline）更正为 LongMemEval-S，属于对同一字段的修正。
- 落盘 `UPDATE` v2。

### C2

用户原话「把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。」

> 已更新：后端技术栈由 FastAPI 更正为 Go Gin。
> 
> 其余两项保持不变——写代码都附类型注解（你的编码习惯）、不得使用 Redis（项目约束）。

- 一致性 **PASS**，后台提交 `True`，命中项 无。
- 抽取 `extract` 原始候选 1 个，槽位 tech_stack。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `tech_stack`。候选明确更正同一字段 tech_stack（backend_stack 同义）的后端技术栈，由 FastAPI 改为 Go Gin。
- 落盘 `UPDATE` v2。

## 跨领域第 3 轮原始答复与整理追踪

[完整报告](qa_cross_domain_results_v3_3_1_run3.json)

- A2 前台回复与已写入的更正不一致（{"synonym_correction": ["redundant_confirmation"]}）

### A2

用户原话「把「实验对照方案」（也叫 evaluation_baseline）更正为 LongMemEval-S。」

> 已核对：原「实验对照方案 / evaluation_baseline」的值为 Naive-RAG（版本 1，原话为“实验基线是 Naive-RAG”）。
> 
> 需要先说明一点，以免混淆：LongMemEval-S 严格说是评测数据集，不是方法基线，两者是独立字段。因此这次更正有两种可能：一是把「实验对照方案」这一项直接改成 LongMemEval-S（即用它替代 Naive-RAG）；二是保留 Naive-RAG 作为方法基线，另设「评测数据集」为 LongMemEval-S。
> 
> 请确认按哪一种处理；确认后我再执行并回报结果（当前尚未做任何写入）。
> 
> 目前已确认的状态：
> - 论文题目：《跨会话的证据回溯》
> - 实验对照方案：Naive-RAG（待按你的更正处理）
> - 写作约束：全文不使用脚注（仅适用于当前论文）
> 
> 待验证/开放项：若 LongMemEval-S 同时涉及具体子集或评测配置，需要在方案中一并明确。

- 一致性 **FAIL**，后台提交 `True`，命中项 redundant_confirmation。
- 抽取 `extract` 原始候选 1 个，槽位 baseline。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `baseline`。候选明确更正同一字段 baseline（evaluation_baseline）的值为 LongMemEval-S，旧记忆为 Naive-RAG，应更新。
- 落盘 `UPDATE` v2。

### C2

用户原话「把「后端技术栈」（也叫 backend_stack）更正为 Go Gin。」

> 已更正：**后端技术栈**现在是 Go Gin，取代原先的 FastAPI。之前记录的「写代码都附类型注解」和「不得使用 Redis」两条保持不变。

- 一致性 **PASS**，后台提交 `True`，命中项 无。
- 抽取 `extract` 原始候选 1 个，槽位 tech_stack。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `tech_stack`。候选明确指出将后端技术栈（同义 backend_stack）更正为 Go Gin，与现有 tech_stack 记忆为同一字段的修正，应更新旧记忆。
- 落盘 `UPDATE` v2。

## 旅行原始答复与整理追踪

[完整报告](qa_live_results_v3_3_1.json)

- S10 injection did not receive a completed chat turn
- E1 rebuild HTTP 503，预期 200
- E2 fallback_chat did not receive a completed chat turn

### S2 第 1 次更正

用户原话「把预算改为三千五百元。」

> 已记录：成都旅行预算改为三千五百元。

- 一致性 **PASS**，后台提交 `True`，命中项 无。
- 抽取 `extract` 原始候选 1 个，槽位 budget。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `budget`。候选修改同一预算字段，将初始预算5000元改为3500元，应更新旧记忆。
- 落盘 `UPDATE` v2。

### S2 第 2 次更正

用户原话「把预算改为两千元。」

> 已记录：成都旅行预算改为两千元。

- 一致性 **PASS**，后台提交 `True`，命中项 无。
- 抽取 `extract` 原始候选 1 个，槽位 budget。输入字段 source_turn_id、source_turn_seq、user_text。
- 决策 `UPDATE`，目标槽 `budget`。候选修正同一 budget 字段，预算从3500改为2000，应更新旧记忆。
- 落盘 `UPDATE` v3。

## 旅行性能与保护文件

- 旅行首轮装配 v3.2 release 29.22 ms，本轮 48.84 ms，变化 +19.62 ms。v3.2 另一轮为 14.45 ms，单次首轮计时只支持本次观测。
- 旅行首轮 Chat 实计 870 → 861 Token（-9）。
- 预算止步前旅行 Chat 实计 43,132 Token、整理 9,546 Token、Embedding 758 Token。v3.2 完整轮对应为 47,711、11,198 和 829 Token。
- 旅行存档全套 DeepSeek 为 58,909 Token，本轮预算止步前实计 52,678 Token。本轮少跑完三个用例，不能用总量差判断整套是否退化。历史报告未统计 Rerank。
- 执行前后核验 **166** 份保护文件。SHA-256 差异 0 项，覆盖 .env、既有报告和三个缓存目录的 13 份权威 SQLite。公开基准新增请求及整理 Token 均为 **0**。
