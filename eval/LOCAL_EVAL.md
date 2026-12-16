# 离线检索与原话覆盖评测

从仓库根目录运行。L1 使用 FakeEmbedding，L2 使用本地向量模型和精排模型。两组都用 cl100k_base 计数，调用实际的 ChatAgent 组装只读请求，由确定性探针记录收到的消息。探针不读取标准答案。程序显式构造 Settings，不加载项目的 `.env`，不启动巩固、在线作答或 Judge。

## 从干净检出开始

这套脚本用于 P0 检索覆盖率回放。v0.9.0 的准确率表和适用边界见[基准报告](../docs/BENCHMARKS_V09.md)。仓库仅提供[清单](fixtures/local_p0_manifest.json)、程序和测试夹具，不附原始数据、模型、预测缓存或旧版源码。

使用 Python 3.12 的虚拟环境，运行 `python -m pip install -e .`。使用 L2 时改为 `python -m pip install -e ".[local-eval]"` 并选择与硬件匹配的 PyTorch 版本。准备工作可在另一台机器完成。评测需要本地缓存的 cl100k_base 词表，以及与清单 SHA-256 一致且有权使用的 `longmemeval_s_cleaned.json` 和 `locomo10.json`。下面的 PowerShell 示例假设两个文件位于默认数据目录 `data/benchmarks`，分词缓存位于 `data/tokenizer`。

### 生成快照并运行 L1

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
$env:TIKTOKEN_CACHE_DIR = (Resolve-Path 'data/tokenizer').Path
$run = "data/local-eval-$(Get-Date -Format yyyyMMdd-HHmmss)"
$manifest = 'eval/fixtures/local_p0_manifest.json'
python -m eval.local_corpus --manifest $manifest --output "$run/raw" --jobs 2
if ($LASTEXITCODE) { throw '快照构建未完成' }
$common = @('--manifest', $manifest, '--raw', "$run/raw")
python -m eval.local_retrieval @common --output "$run/l1"
```

任务清单包含 140 道历史题、40 道追加题和 14 道补测题。只跑 26 道诊断题时追加 `--cohort diagnostic`。也可指定 `history`、`public` 或 `additional`，重复参数可合并组别。输出目录必须是新目录。

### 用真实本地模型运行 L2

L2 使用完整的 Transformers 模型目录，和服务端的量化 ONNX 缓存不同。历史回放使用 BAAI/bge-m3 的 `5617a9f61b028005a4858fdac845db406aefb181` 版本以及 BAAI/bge-reranker-v2-m3 的 `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e` 版本。模型加载禁用远程代码。向量采用归一化 CLS，重排取单个 logit 的 sigmoid 分数。

```powershell
$models = @('--encoder', 'data/models/bge-m3', '--reranker', 'data/models/bge-reranker-v2-m3',
            '--cache', "$run/predictions.sqlite", '--device', 'cpu', '--batch-size', '16', '--length', '512')
python -m eval.local_retrieval @common @models --output "$run/l2"
```

若有兼容 GPU 可将 `cpu` 改为 `cuda`。同一组对照固定清单、快照、模型参数和脚本版本，分别将 `PYTHONPATH` 指向基线和候选源码的 `src`，将两轮输出写到 `$run/old` 和 `$run/new`。然后运行 `python -m eval.local_compare "$run/old" "$run/new" "$run/compare.json"`。比较程序会拒绝不同题目、快照、预算、探针版本或模型配置的结果。

## 读结果

每次运行的 `config.json` 保存模型、代码和输入指纹。`cases.json` 记录逐题来源、估计输入量和计算状态。`receipts/` 保存实际请求与检索轨迹。只比较带 `complete.json` 的完整运行。清单包含原 140 题、新增 40 题和补测 14 题。26 道诊断题是新增 40 题的子集。无正向标注的题保留在请求成本统计中，不计入来源覆盖率。

| 字段 | 定义 |
|---|---|
| lexical40 | 独立词法前 40 条，按归档范围查询，尚未经过路由的时间过滤 |
| ranked5、candidates | 排名前 5 和候选列表的来源，含配对原话 |
| first_visible、last_visible | 首轮或末轮请求中有可见内容的对应来源 |
| first_full、last_full | 请求内同一来源的内容包含完整原话正文，剥离回放日期与说话人头部后逐字匹配 |
| questions、sources | 前者要求该题的所有标注都满足条件，后者累计命中标注单元，按原数据分别为轮次或会话 |
| tokens、first_tokens | 每题累计及首轮的平均输入估计，包含工具定义。默认窗口 16,384，预留输出 1,024 |

合并标注字段按原样保留，并在 `unresolved` 列明。会话级标注下，一条完整原话即可命中对应会话。保留全文也可能缺少推理所需的其他信息，裁剪片段也可能保留全部关键事实。需要结合逐题证据审阅。

计算探针只从请求中识别少量带明确数字日期的英文起止事件。识别不到的操作数留空，其他计算也以空计划测试补查路径。普通问答只捕获首轮。这里无法直接估计真实答案正确率、引用准确率或拒答率。
