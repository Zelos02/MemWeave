"""Summarize paired Phase 1 Episode coverage and the metered Stage 0 run."""

from collections import Counter
from statistics import mean


METRICS = {
    "pre_rerank_recall": "精排前召回", "primary_recall_at_5": "主证据 R@5",
    "first_turn_injection_hit_rate": "首轮注入命中", "untruncated_injection": "未截断注入命中",
}


def case_delta(qid, off, on, tracked=None):
    old, current = off[qid], on[qid]
    gold = set(old["evidence_ids"])
    tracked = set(tracked) if tracked is not None else gold
    differences = {}
    for name in METRICS:
        before = set(old["sources"][name])
        after = set(current["sources"][name])
        differences[name] = {"off": old[name], "on": current[name], "gained_gold": sorted((after - before) & gold),
                             "lost_gold": sorted((before - after) & gold), "off_tracked": sorted(before & tracked),
                             "on_tracked": sorted(after & tracked)}
    return {"question_id": qid, "tracked_sources": sorted(tracked), "metrics": differences,
            "episode_injected_sources": current["episode_injected_sources"],
            "input_tokens": {"off": old["input_tokens"], "on": current["input_tokens"]}}


def summarize(arms, annotated, frozen):
    off, on = [{row["question_id"]: row for row in arms[name]["cases"]} for name in ("off", "on")]
    if len(off) != 100 or off.keys() != on.keys() or len(annotated) != 75 or not set(annotated).issubset(off):
        raise ValueError("Episode OFF and ON must share all 100 frozen questions and 75 paired annotations")
    metrics = {}
    for name in METRICS:
        if any(off[qid][name] is None or on[qid][name] is None for qid in annotated):
            raise ValueError(f"A fixed annotation lacks a paired {name} value")
        before, after = (mean(arm[qid][name] for qid in annotated) for arm in (off, on))
        metrics[name] = {"off": before, "on": after, "delta": after - before, "n": len(annotated)}
    first_turn = {}
    for label, rows in (("off", off), ("on", on)):
        reasons = Counter(row["direct_answer_reason"] for row in rows.values() if row["direct_answer_reason"])
        first_turn[label] = {
            "questions": len(rows), **{field: mean(row[field] for row in rows.values()) for field in ("input_tokens", "l0_tokens", "l3_tokens")},
            "direct_answers": sum(reasons.values()), "direct_answer_reasons": dict(reasons),
            "tools_available": sum(bool(row["tools"]) for row in rows.values()),
            "episode_pools": sum(row["episode_rerank_candidates"] > 0 for row in rows.values()),
            "episode_injections": sum(bool(row["episode_injected_sources"]) for row in rows.values()),
        }
    targets = [case_delta(row["question_id"], off, on, row["source_ids"]) for row in frozen["statistics"]["v46_candidates"]]
    tracked = {row["question_id"] for row in targets}
    supplementary = [case_delta(qid, off, on) for qid in ("conv-26:142", "conv-26:69") if qid not in tracked]
    regressed = []
    for qid, row in off.items():
        if row["first_turn_injection_hit_rate"] is None:
            continue
        after = on[qid]
        reduced = [name for name in ("first_turn_injection_hit_rate", "untruncated_injection") if after[name] < row[name]]
        if reduced:
            regressed.append({**case_delta(qid, off, on), "regressed_metrics": reduced, "in_paired_75": qid in annotated})
    return {"summary": {"metrics": metrics, "first_turn": first_turn}, "target_cases": targets,
            "supplementary_named_cases": supplementary, "regressed_injection_cases": regressed, "paired_75_question_ids": annotated}


def percent(value):
    return f"{100 * value:.2f}%" if value is not None else "—"


def sources(values):
    return "、".join(f"`{value.replace('|', chr(92) + '|')}`" for value in values) or "—"


def _targets(rows):
    out = ["| 题号 | 追踪来源 | 精排前召回 | 主证据 R@5 | 注入命中 | 未截断命中 | 追踪原话未截断注入 OFF → ON | Episode 注入原话 |",
           "| --- | --- | ---: | ---: | ---: | ---: | --- | --- |"]
    for row in rows:
        metrics = row["metrics"]
        transition = " | ".join(f"{percent(metrics[key]['off'])} → {percent(metrics[key]['on'])}" for key in METRICS)
        complete = metrics["untruncated_injection"]
        out.append(f"| `{row['question_id']}` | {sources(row['tracked_sources'])} | {transition} | "
                   f"{sources(complete['off_tracked'])} → {sources(complete['on_tracked'])} | {sources(row['episode_injected_sources'])} |")
    return out


def _comparisons(statistics, budget):
    summary = statistics["summary"]
    rows = ["## 75 道冻结标注题", "", "| 指标 | Episode OFF | Episode ON | 净变化（百分点） |", "| --- | ---: | ---: | ---: |"]
    for key, metric in summary["metrics"].items():
        rows.append(f"| {METRICS[key]} | {percent(metric['off'])} | {percent(metric['on'])} | {100 * metric['delta']:+.2f} |")
    rows.extend(("", "通过上一轮已冻结的 75 道可配对、有证据标注的题计算题均召回。R@5 以五个排名项为限，Episode 以完成净化的块内原话编号计分。"
                 "未截断命中沿用冻结口径，以实际注入记录扣除截断原话。", "", "## 100 道题首轮装配", "",
                 "| 模式 | 本地均题输入 Token | L0 均耗 | L3 均耗 | 免工具直答 | 可调用工具 | Episode 入池 | Episode 注入 |",
                 "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"))
    for label, item in summary["first_turn"].items():
        rows.append(f"| Episode {label.upper()} | {item['input_tokens']:,.2f} | {item['l0_tokens']:,.2f} | {item['l3_tokens']:,.2f} | "
                    f"{item['direct_answers']}/100 | {item['tools_available']}/100 | {item['episode_pools']}/100 | {item['episode_injections']}/100 |")
    on = summary["first_turn"]["on"]["input_tokens"]
    rows.extend(("", f"Episode ON 首轮均题本地 Token {'满足' if on <= budget else '超过'} {budget:,} Token 上限。", "",
                 "## v4.5.1 冻结的十道候选错题", "", *_targets(statistics["target_cases"]), ""))
    if statistics["supplementary_named_cases"]:
        rows.extend(("### 任务书另外点名的错题", "", *_targets(statistics["supplementary_named_cases"]), ""))
    regressions = statistics["regressed_injection_cases"]
    rows.extend(("## 注入退步", ""))
    if not regressions:
        rows.append("100 道题中，有标注题的首轮注入与未截断注入均未出现退步。")
    else:
        rows.extend((f"有 {len(regressions)} 题的首轮注入命中或未截断注入命中下降。", "",
                     "| 题号 | 计入配对 75 题 | 注入 OFF → ON | 未截断 OFF → ON | 降低的指标与损失证据 |",
                     "| --- | --- | ---: | ---: | --- |"))
        for row in regressions:
            first = row["metrics"]["first_turn_injection_hit_rate"]
            whole = row["metrics"]["untruncated_injection"]
            detail = " · ".join(f"{METRICS[name]} {sources(row['metrics'][name]['lost_gold'])}" for name in row["regressed_metrics"])
            rows.append(f"| `{row['question_id']}` | {'是' if row['in_paired_75'] else '否'} | {percent(first['off'])} → {percent(first['on'])} | "
                        f"{percent(whole['off'])} → {percent(whole['on'])} | {detail} |")
    rows.append("")
    return rows


def _billing(bill, arms):
    rows = ["## 实报账单与历史回执", "", "| 新增供应商路由 | 请求 | 实报回执 | 实报 Token | 输入条目 |",
            "| --- | ---: | ---: | ---: | ---: |"]
    for name, label in (("episode_embedding", "Episode Embedding"), ("rerank", "Rerank")):
        data = bill["routes"][name]
        rows.append(f"| {label} | {data['requests']:,} | {data['reported_requests']:,} | {data['reported_tokens']:,} | {data['input_items']:,} |")
    rows += ["", f"DeepSeek Chat {bill['deepseek_chat_requests']}，Judge {bill['deepseek_judge_requests']}，"
             f"新增整理 {bill['consolidation_requests']}，新增原话向量重建 {bill['new_raw_turn_embeddings']}。"]
    for label, result in arms.items():
        if not result:
            continue
        reused = result["historical_rerank_receipts"]
        rows.append(f"Episode {label.upper()} 本地复用了 {result['recorded_query_vectors_used']} 份查询向量与 "
                    f"{reused['fixture_requests']} 份历史 Rerank 回执，历史 Rerank 实报 "
                    f"{reused['reported_usage'].get('total_tokens', 0):,} Token。")
    if pending := bill["unconfirmed_requests"]:
        rows.append(f"有 {len(pending)} 笔请求的供应商用量待核验，详见账本。")
    return rows + [""]


def write_report(result, path):
    tests = result["pytest"]
    statuses = ["## 保护资产 SHA-256", "", "| 时点 | 初始保护 | 上轮保护全集 | v4.5.1 产物与状态 | 本轮完整盘点 |",
                "| --- | ---: | ---: | ---: | ---: |"]
    for stage, label in (("before", "运行前"), ("after", "运行后")):
        proof = result["protection"][stage]
        statuses.append(f"| {label} | {proof['original_matched']}/{proof['original_expected']} | {proof['prior_matched']}/{proof['prior_expected']} | "
                        f"{proof['v451_matched']}/{proof['v451_expected']} | {proof['all_matched']}/{proof['all_expected']} |")
    statuses.extend(("", f"本轮保护盘点摘要 `{proof['inventory_sha256']}`。旧资料与状态按源文件字节核验。", ""))
    rows = ["# MemWeave v4.6 Phase 1 Episode 独立消融", "",
            f"评测状态 **{'完整' if result['status'] == 'complete' else '未完成'}**。两份冻结 LoCoMo 对话分别复制到临时目录进行 Episode OFF／ON。"
            "本地探针测量首轮检索、装配与工具可用性。", "",
            f"全量 pytest 通过 {tests['passed']} 项，失败 {tests['failed']} 项，跳过 {tests.get('skipped', 0)} 项。"
            "冻结库未重做离线整理，MERGE／UPDATE 契约由独立合成测试覆盖。", ""]
    if result.get("error"):
        rows.extend((result["error"], ""))
    if statistics := result["statistics"]:
        rows.extend(_comparisons(statistics, result["input_token_reference"]))
    rows.extend((*_billing(result["bill"], result["arms"]), *statuses,
                 "[逐题消融结果](v4_6_phase1_ablation.json) · [冻结 v4.5.1 基线](v4_5_1_locomo100_results.json)", ""))
    temporary = path.with_suffix(".md.tmp")
    temporary.write_text("\n".join(rows), encoding="utf-8")
    temporary.replace(path)
