"""Report the paired Phase 1b retrieval gate and any gated live outcomes."""

from collections import Counter
from statistics import mean

from eval.v4_6_phase1_ablation_report import METRICS, case_delta, percent, sources


TARGETS = {
    "conv-26:24": ("D5:4",), "conv-26:61": ("D11:3",), "conv-26:66": ("D16:4",),
    "conv-26:142": ("D17:25",), "conv-26:69": ("D13:16", "D16:18", "D7:4"),
    "conv-41:37": ("D15:1", "D15:11"), "conv-41:47": ("D10:1",),
}
ABSTENTIONS = ("conv-26:176", "conv-41:154", "conv-41:156")
B_IDS = (*TARGETS, *ABSTENTIONS)
LIMIT = 35_000


def percentiles(values):
    values = sorted(value for value in values if value is not None)
    if not values:
        return {"n": 0, "p50": None, "p95": None}
    result = {"n": len(values)}
    for field, p in (("p50", .50), ("p95", .95)):
        rank = p * (len(values) - 1)
        left = int(rank)
        right = min(left + 1, len(values) - 1)
        result[field] = values[left] + (rank - left) * (values[right] - values[left])
    return result


def stage_a(off_rows, on_rows, paired_ids, billed_tokens):
    off = {row["question_id"]: row for row in off_rows}
    on = {row["question_id"]: row for row in on_rows}
    if len(off) != 100 or set(off) != set(on) or len(on_rows) != 100 or len(set(paired_ids)) != 75:
        raise ValueError("Stage A metrics require uniquely paired outcomes for the frozen 100 questions and 75 annotations")
    metrics = {}
    for key in METRICS:
        before, after = (mean(rows[qid][key] for qid in paired_ids) for rows in (off, on))
        metrics[key] = {"n": len(paired_ids), "off": before, "on": after, "delta": after - before}
    targets = []
    for qid, refs in TARGETS.items():
        row = case_delta(qid, off, on, refs)
        row["query_expansion"] = on[qid]["query_expansion"]
        row["expansion_candidate_sources"] = on[qid]["expansion_candidate_sources"]
        row["hit_gold_texts"] = on[qid].get("hit_gold_texts", {})
        targets.append(row)
    changes = {"gains": [], "regressions": []}
    for qid, old in off.items():
        if old["first_turn_injection_hit_rate"] is None:
            continue
        item = case_delta(qid, off, on)
        new = on[qid]
        for label, compare in (("gains", lambda after, before: after > before), ("regressions", lambda after, before: after < before)):
            affected = [key for key in ("first_turn_injection_hit_rate", "untruncated_injection") if compare(new[key], old[key])]
            if affected:
                changes[label].append({**item, "affected_metrics": affected, "in_paired_75": qid in paired_ids})
    injected = metrics["first_turn_injection_hit_rate"]
    if abs(injected["off"] - .71) > 1e-12:
        raise ValueError("The frozen QE OFF first-turn injection baseline differs from 71.00%")
    target_improvements = [row["question_id"] for row in targets if row["metrics"]["untruncated_injection"]["gained_gold"]]
    expansion = [row["query_expansion"] for row in on.values()]
    triggered = [item for item in expansion if item["triggered"]]
    confirmations = [item["provider_tokens"] for item in triggered]
    if sum(confirmations) != billed_tokens:
        raise ValueError("Per-question expansion costs do not reconcile with the provider ledger")
    checks = {"injection_at_least_73_percent": injected["on"] >= .73 - 1e-12 and injected["delta"] >= .02 - 1e-12,
              "at_least_two_target_gains": len(target_improvements) >= 2,
              "expansion_at_most_150_per_question": billed_tokens <= 15_000}
    return {"metrics": metrics, "targets": targets, **changes, "target_improvements": target_improvements,
            "input_tokens": {"off": mean(row["input_tokens"] for row in off.values()), "on": mean(row["input_tokens"] for row in on.values())},
            "expansion": {"triggered": len(triggered), "questions": len(on), "statuses": dict(Counter(item["status"] for item in expansion)),
                          "reported_tokens": billed_tokens, "reported_mean_all_questions": billed_tokens / 100,
                          "reported_mean_triggered": billed_tokens / len(triggered) if triggered else None,
                          "latency_ms": percentiles([item.get("latency_ms") for item in triggered])},
            "gate": {"passed": all(checks.values()), "checks": checks}}


def _number(value, decimals=1):
    return f"{value:,.{decimals}f}" if value is not None else "—"


def _text(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def _stage_a(rows, result):
    a = result["stage_a"]
    rows.extend(("## 阶段 A · 100 题检索消融", ""))
    if not a.get("statistics"):
        rows.extend((f"QE ON 已装配 {a['completed']}/100。", ""))
        return
    s = a["statistics"]
    e = s["expansion"]
    rows.extend(("| 75 道可比标注题 | QE OFF | QE ON | 变化（百分点） |", "| --- | ---: | ---: | ---: |"))
    for name, metric in s["metrics"].items():
        rows.append(f"| {METRICS[name]} | {percent(metric['off'])} | {percent(metric['on'])} | {100 * metric['delta']:+.2f} |")
    latency = e["latency_ms"]
    rows.extend(("", f"首轮本地输入均值 {s['input_tokens']['off']:,.2f} → {s['input_tokens']['on']:,.2f} Token。"
                 f"扩写触发 {e['triggered']}/100，实报 {e['reported_tokens']:,} Token，按 100 题均摊 "
                 f"{e['reported_mean_all_questions']:.2f}，按触发题均摊 {_number(e['reported_mean_triggered'], 2)} Token。"
                 f"扩写延迟 P50/P95 为 {_number(latency['p50'])}/{_number(latency['p95'])} ms（{latency['n']} 题）。", "",
                 "| 目标题 | 扩写子查询 | 目标原话 | 精排前目标 OFF → ON | 未截断目标 OFF → ON | 本次新增未截断金证据 |",
                 "| --- | --- | --- | --- | --- | --- |"))
    for row in s["targets"]:
        m = row["metrics"]
        pre, whole = m["pre_rerank_recall"], m["untruncated_injection"]
        queries = row["query_expansion"]["expanded_queries"]
        rows.append(f"| `{row['question_id']}` | {_text(' · '.join(queries)) or '—'} | {sources(row['tracked_sources'])} | "
                    f"{sources(pre['off_tracked'])} → {sources(pre['on_tracked'])} | "
                    f"{sources(whole['off_tracked'])} → {sources(whole['on_tracked'])} | {sources(whole['gained_gold'])} |")
    if any(row.get("hit_gold_texts") for row in s["targets"]):
        rows.extend(("", "<details>", "<summary>七道目标题中命中的黄金原话</summary>", ""))
        for row in s["targets"]:
            hits = row.get("hit_gold_texts", {})
            if not hits:
                continue
            rows.extend((f"**`{row['question_id']}`**", ""))
            gained = set(row["metrics"]["untruncated_injection"]["gained_gold"])
            for ref, content in hits.items():
                mark = "（本次新增未截断注入）" if ref in gained else ""
                rows.extend((f"`{ref}`{mark}", "", *(f"> {line}" for line in content.splitlines()), ""))
        rows.extend(("</details>", ""))
    for group, label in (("gains", "增益"), ("regressions", "退步")):
        rows.extend(("", f"### 首轮注入{label}", ""))
        if not s[group]:
            rows.append(f"有标注题中无{label}。")
        for row in s[group]:
            changes = row["metrics"]["first_turn_injection_hit_rate"]
            untruncated = row["metrics"]["untruncated_injection"]
            gold = list(changes["gained_gold"] if group == "gains" else changes["lost_gold"])
            gold += [source for source in untruncated["gained_gold"] if source not in gold] if group == "gains" else [source for source in untruncated["lost_gold"] if source not in gold]
            scope = "配对 75 题" if row["in_paired_75"] else "配对集外有标注题"
            rows.append(f"- `{row['question_id']}` 首轮 {percent(changes['off'])} → {percent(changes['on'])}，"
                        f"未截断 {percent(untruncated['off'])} → {percent(untruncated['on'])}，{sources(gold)}（{scope}）。")
    rows.extend(("", "| 自动续跑门禁 | 结论 |", "| --- | --- |"))
    rows.extend(f"| `{key}` | {'通过' if value else '未通过'} |" for key, value in s["gate"]["checks"].items())
    rows.append("")


def _stage_b(rows, result):
    b = result["stage_b"]
    rows.extend(("## 阶段 B · 10 题在线验证", ""))
    if b["status"] == "not_started":
        rows.extend(("阶段 B 未启动。", ""))
        return
    rows.extend((f"完成 {b['completed']}/10，语义鸿沟题修复 {b['semantic_repairs']}/7，Cat 5 拒答正确 {b['abstention_correct']}/3。", "",
                 "| 题号 | 冻结 v4.5.1 | v4.6-QE | 扩写 | Chat | Judge | 含扩写 DeepSeek 总计 | 本阶段新增 |",
                 "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |"))
    for row in b["cases"]:
        before, after = ('对' if row[key] else '错' for key in ("baseline_correct", "judge_correct"))
        t = row["tokens"]
        rows.append(f"| `{row['question_id']}` | {before} | {after} | {t['expansion']:,} | {t['chat']:,} | {t['judge']:,} | "
                    f"{t['inclusive_total']:,} | {t['incremental_stage_b']:,} |")
    rows.extend(("", "阶段 B 的扩写、子查询向量和精排复用阶段 A 的输入与回执。按题总计含扩写用量，累计账单只计各笔供应商实报一次。", ""))


def _billing(rows, result):
    rows.extend(("## 实报账单与保护核验", "", "| 路由 | 新请求 | 实报回执 | 实报 Token |",
                 "| --- | ---: | ---: | ---: |"))
    bill = result["bill"]
    for key, r in bill["routes"].items():
        rows.append(f"| {_text(key)} | {r['requests']:,} | {r['reported_requests']:,} | {r['reported_tokens']:,} |")
    rows.extend(("", f"DeepSeek 累计实报 {bill['deepseek_reported_tokens']:,}/{LIMIT:,} Token，"
                 f"计入未确认预留后的累计占用 {bill['deepseek_committed_tokens']:,} Token。"
                 "整理与原话向量重建均为 0。", ""))
    if bill.get("unresolved_dispatched_requests"):
        rows.extend((f"有 {len(bill['unresolved_dispatched_requests'])} 笔已发送请求尚未确认实报。", ""))
    if bill.get("capacity_blocks"):
        rows.extend((f"累计硬预算在发送前拦截 {len(bill['capacity_blocks'])} 笔请求。", ""))
    rows.extend((
                 "| 核验时点 | 初始资产 | v4.5.1 继承清单 | Phase 1 继承清单 | 本轮完整盘点 |",
                 "| --- | ---: | ---: | ---: | ---: |"))
    for key, label in (("before", "运行前"), ("after", "运行后")):
        p = result["protection"][key]
        rows.append(f"| {label} | {p['original_matched']}/{p['original_expected']} | {p['v451_matched']}/{p['v451_expected']} | "
                    f"{p['phase1_matched']}/{p['phase1_expected']} | {p['all_matched']}/{p['all_expected']} |")
    rows.extend(("", f"保护清单 SHA-256 `{result['protection']['after']['inventory_sha256']}`。", ""))


def write_report(result, path):
    pytest = result["pytest"]
    rows = ["# MemWeave v4.6 Phase 1b 查询扩写消融", "",
            f"Episode 关闭，QE OFF 复用上一轮冻结结果。pytest **{pytest['passed']} 通过、{pytest['failed']} 失败、{pytest.get('skipped', 0)} 跳过**。", ""]
    if result.get("error"):
        rows.extend((_text(result["error"]), ""))
    _stage_a(rows, result)
    _stage_b(rows, result)
    _billing(rows, result)
    rows.extend(("[逐题结果与账单](v4_6_phase1b_qe_ablation.json) · [冻结 QE OFF](v4_6_phase1_ablation.json) · "
                 "[冻结 v4.5.1 Judge](v4_5_1_locomo100_results.json)", ""))
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text("\n".join(rows), encoding="utf-8")
    tmp.replace(path)
