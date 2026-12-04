"""Compare the live v4.5 checkpoints with the frozen, question-paired v4.4 matrix."""

from collections import Counter
from statistics import mean

from eval.v4_4_locomo100_stats import CATEGORIES, RECALL_METRICS, _error_stage, _fmt, _judge, _latency, _observed_mean, _percentiles, _pct, _rate, _score, mcnemar_exact
from eval.v4_5_locomo100_meter import DEEPSEEK, ROUTES


TREATMENT = "memweave_v45"
STRATEGIES = {
    TREATMENT: "MemWeave v4.5", "memweave_v4": "MemWeave v4.4", "naive_rag": "Naive-RAG",
    "recent_truncate": "Recent-Truncate", "full_context": "Full-Context",
}
COMPARATORS = ("memweave_v4", "naive_rag", "recent_truncate", "full_context")
CATEGORY_COMPARATORS = ("memweave_v4", "full_context")


def _tokens(values):
    return {"n": len(values), "mean": mean(values) if values else None, "total": sum(values) if values else None}


def _summarize(qids, indexed):
    result = {}
    for strategy in STRATEGIES:
        rows = indexed[strategy]
        observed = [rows[qid] for qid in qids if type(rows.get(qid, {}).get("judge_correct")) is bool]
        result[strategy] = {
            "expected": len(qids), "evaluated": len(observed), "judge": _score(observed, "judge_correct", interval=True),
            "rule": _score(observed, "rule_correct"),
            "recall": {field: _observed_mean(observed, field) for field in (*RECALL_METRICS, "pre_rerank_recall")},
            "foreground_tokens": _tokens([row["foreground_tokens"] for row in observed if row.get("foreground_token_source") == "provider"]),
            "assembly_ms": _percentiles(row.get("assembly_ms") for row in observed),
            "ttft_ms": _percentiles(row.get("ttft_ms") for row in observed),
        }
    return result


def _pairs(qids, indexed, comparators=COMPARATORS):
    result = {}
    for comparator in comparators:
        pairs = {key: [] for key in ("both_correct", "left_only", "right_only", "both_incorrect")}
        for qid in qids:
            left = indexed[TREATMENT].get(qid, {}).get("judge_correct")
            right = indexed[comparator].get(qid, {}).get("judge_correct")
            if type(left) is not bool or type(right) is not bool:
                continue
            key = {(True, True): "both_correct", (True, False): "left_only", (False, True): "right_only", (False, False): "both_incorrect"}[left, right]
            pairs[key].append(qid)
        counts = {key: len(ids) for key, ids in pairs.items()}
        n = sum(counts.values())
        result[comparator] = {
            "eligible": len(qids), "paired": n, **counts, "question_ids_by_cell": pairs,
            "mcnemar_exact_two_sided_p": mcnemar_exact(counts["left_only"], counts["right_only"]) if n else None,
            "accuracy_difference": (counts["left_only"] - counts["right_only"]) / n if n else None,
        }
    return result


def _attribute(questions, treatment, disputed):
    errors = []
    for question in questions:
        qid = question["question_id"]
        row = treatment.get(qid, {})
        if row.get("judge_correct") is not False:
            continue
        bucket, reason = _error_stage(question, row, None)
        if qid in disputed:
            bucket, reason = "reference_dispute", "v4.4 人工复核记录了官方标注与参考结论之间的证据缺口"
        hits = set(row.get("injected_source_ids", ()))
        cutoffs = set(row.get("truncated_source_ids", ()))
        stages = {}
        for gold in question["evidence_ids"]:
            if gold not in hits or gold in cutoffs:
                stages[gold] = [
                    {key: event[key] for key in ("stage", "drop_reason", "rank", "layer") if key in event}
                    for event in row["evidence_trace"] if event.get("source_id") == gold
                ]
        errors.append({
            "question_id": qid, "category": question["category"], "bucket": bucket, "reason": reason,
            "question": question["question"], "reference_answer": question["answer"] if question["category"] != 5 else "依冻结规则拒答",
            "hypothesis": row["hypothesis"], "injection_hit_rate": row.get("injection_hit_rate"), "evidence_ids": question["evidence_ids"],
            "missing_or_truncated_evidence_stages": stages, "query_mode": row["query_mode"],
            "direct_answer_reason": row.get("direct_answer_reason"), "tool_call_count": row.get("tool_call_count", 0),
            "frozen_reference_review": disputed.get(qid),
        })
    return {"n_errors": len(errors), "counts": dict(Counter(row["bucket"] for row in errors)), "cases": errors}


def _tools(rows):
    observed = [row for row in rows if type(row.get("judge_correct")) is bool]
    requested = [row for row in observed if row.get("tool_call_count", 0) > 0]
    direct = [row for row in observed if row.get("direct_answer_reason")]
    tool_free = [row for row in observed if row.get("tool_call_count", 0) == 0]
    groups = {
        "any_direct": direct,
        "confident": [row for row in direct if row["direct_answer_reason"] == "confident"],
        "low_evidence": [row for row in direct if row["direct_answer_reason"] == "low_evidence"],
        "with_calls": requested, "without_calls": tool_free,
    }
    return {
        "n": len(observed), "direct_answer_reasons": dict(Counter(row["direct_answer_reason"] for row in direct)),
        "compact_read_tools_n": sum(type(row.get("compact_read_tools")) is bool for row in observed),
        "compact_read_tools_count": sum(row.get("compact_read_tools") is True for row in observed),
        "with_calls": len(requested), "with_calls_chat_tokens": _tokens([row["foreground_tokens"] for row in requested]),
        "without_calls": len(tool_free), "without_calls_chat_tokens": _tokens([row["foreground_tokens"] for row in tool_free]),
        "tool_round_histogram": dict(Counter(row["tool_rounds"] for row in observed if "tool_rounds" in row)),
        "groups": {name: {"judge": _score(group, "judge_correct"),
                          "chat": _tokens([row["foreground_tokens"] for row in group if row.get("foreground_token_source") == "provider"])}
                   for name, group in groups.items()},
    }


def _cost_comparison(qids, indexed, comparator="memweave_v4"):
    left, right = indexed[TREATMENT], indexed[comparator]
    common = [qid for qid in qids if all(rows.get(qid, {}).get("foreground_token_source") == "provider"
                                         and type(rows[qid].get("judge_correct")) is bool for rows in (left, right))]
    baseline = _tokens([right[qid]["foreground_tokens"] for qid in common])
    v45 = _tokens([left[qid]["foreground_tokens"] for qid in common])
    drop = 1 - v45["mean"] / baseline["mean"] if baseline["mean"] else None
    return {"n": len(common), "question_ids": common, "comparator": comparator,
            "v44" if comparator == "memweave_v4" else "full_context": baseline, "v45": v45, "reduction": drop}


def build_statistics(manifest, cases, frozen):
    questions = manifest["questions"]
    qids = [q["question_id"] for q in questions]
    novel = [q["question_id"] for q in questions if not q["previously_evaluated"]]
    indexed = {arm: {} for arm in STRATEGIES}
    for row in frozen["cases"]:
        indexed[row["strategy"]][row["question_id"]] = row
    indexed[TREATMENT] = {row["question_id"]: row for row in cases}
    if len(indexed[TREATMENT]) != len(cases) or set(indexed[TREATMENT]) - set(qids):
        raise ValueError("Invalid treatment case coverage")
    disputed = {qid: row for qid, row in frozen.get("error_review", {}).items() if row["bucket"] == "reference_dispute"}
    categories = {str(cat): [q["question_id"] for q in questions if q["category"] == cat] for cat in CATEGORIES}
    intersections = {}
    for key, arms in (("frozen_four", COMPARATORS), ("all_five", STRATEGIES)):
        common = [qid for qid in qids if all(type(indexed[arm].get(qid, {}).get("judge_correct")) is bool for arm in arms)]
        common_novel = [qid for qid in common if qid in novel]
        intersections[key] = {
            "question_ids": common, "new_question_ids": common_novel,
            "all": _summarize(common, indexed), "new_only": _summarize(common_novel, indexed),
        }
    return {
        "all": _summarize(qids, indexed), "new_only": _summarize(novel, indexed),
        "intersections": intersections,
        "by_category": {cat: _summarize(ids, indexed) for cat, ids in categories.items()},
        "pairings": {"all": _pairs(qids, indexed), "new_only": _pairs(novel, indexed),
                     "by_category": {cat: _pairs(ids, indexed, CATEGORY_COMPARATORS) for cat, ids in categories.items()}},
        "tools": {arm: _tools(list(indexed[arm].values())) for arm in (TREATMENT, "memweave_v4")},
        "cost_comparison": {"all": _cost_comparison(qids, indexed), "new_only": _cost_comparison(novel, indexed)},
        "cost_comparison_full_context": {
            "all": _cost_comparison(qids, indexed, "full_context"),
            "new_only": _cost_comparison(novel, indexed, "full_context"),
        },
        "evidence_annotations": {**frozen.get("statistics", {}).get("evidence_annotations", {}), "reference_disputes": disputed},
        "error_attribution": _attribute(questions, indexed[TREATMENT], disputed),
    }


def _accuracy(score):
    return f"{score['correct']}/{score['n']} ({_pct(score['proportion'])})" if score["n"] else "—"


def _metrics_table(statistics, *, canary=False, intersections=False):
    lines = [
        "| 题集 | 策略 | 完成 | Judge 正确率及 Wilson 95% CI | 规则正确率 | 注入命中 (n) | Primary R@5 (n) | 精排前 R@26 (n) | Chat 均题 / 总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |",
        "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    populations = [("全量 100 题", "all", statistics), ("未测 86 题", "new_only", statistics)]
    if intersections:
        populations = [
            (f"{label} · {cohort}", key, population)
            for name, label in (("frozen_four", "冻结四策略交集"), ("all_five", "五策略交集"))
            if (population := statistics.get("intersections", {}).get(name))
            for key, cohort in (("all", f"全量 {len(population['question_ids'])} 题"),
                                ("new_only", f"未测 {len(population['new_question_ids'])} 题"))
        ]
    for label, key, population in populations:
        for strategy, row in population[key].items():
            scope = label
            if canary and not intersections:
                scope = ("已判金丝雀" if key == "all" else "已判金丝雀中的未测题") if strategy == TREATMENT else f"冻结{label}"
            rates = [_rate(row["recall"][field]) for field in ("injection_hit_rate", "primary_recall_at_5", "pre_rerank_recall_at_26")]
            tokens = row["foreground_tokens"]
            usage = f"{_fmt(tokens['mean'], 1)} / {_fmt(tokens['total'])} ({tokens['n']})" if tokens["n"] else "—"
            coverage = row["evaluated"] if canary and strategy == TREATMENT and not intersections else row["expected"]
            rule = _accuracy(row["rule"]) if "rule" in row else "—"
            lines.append(f"| {scope} | {STRATEGIES[strategy]} | {row['evaluated']}/{coverage} | {_judge(row)} | {rule} | {' | '.join(rates)} | {usage} | "
                         f"{_latency(row['assembly_ms'])} | {_latency(row['ttft_ms'])} |")
    return lines


def _pair_table(statistics, *, canary=False):
    lines = [
        "| 题集 | v4.5 对照 | 有效配对 | 双对 | v4.5 独赢 | 对照独赢 | 双错 | 净百分点 | McNemar 精确双侧 p |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, key in (("全量", "all"), ("未测 86 题", "new_only")):
        if canary:
            label = "已判金丝雀" if key == "all" else "已判金丝雀中的未测题"
        for comparator, row in statistics["pairings"][key].items():
            p, delta = row["mcnemar_exact_two_sided_p"], row["accuracy_difference"]
            display_p = f"{p:.6g}" if p is not None else "—"
            display_delta = f"{100 * delta:+.1f}" if delta is not None else "—"
            lines.append(f"| {label} | {STRATEGIES[comparator]} | {row['paired']}/{row['eligible']} | {row['both_correct']} | "
                         f"{row['left_only']} | {row['right_only']} | {row['both_incorrect']} | {display_delta} | {display_p} |")
    return lines


def _category_table(statistics):
    lines = [f"| 题型 | {' | '.join(STRATEGIES.values())} |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for cat, rows in statistics["by_category"].items():
        scores = [row["judge"] for row in rows.values()]
        parts = [_accuracy(score) for score in scores]
        lines.append(f"| Cat {cat} {CATEGORIES[int(cat)]} | {' | '.join(parts)} |")
    return lines


def _category_pairs(statistics):
    categories = statistics["pairings"].get("by_category", {})
    if not categories:
        return []
    lines = ["按题型的配对比较。表中独赢顺序为 v4.5／对照，p 值为 McNemar 精确双侧检验。", "",
             "| 题型 | 对照 | 同题数 | v4.5／对照独赢 | 净百分点 | p |",
             "| --- | --- | ---: | ---: | ---: | ---: |"]
    for cat, pairs in categories.items():
        for comparator, row in pairs.items():
            p, delta = row["mcnemar_exact_two_sided_p"], row["accuracy_difference"]
            p_value = f"{p:.6g}" if p is not None else "—"
            difference = f"{100 * delta:+.1f}" if delta is not None else "—"
            lines.append(f"| Cat {cat} {CATEGORIES[int(cat)]} | {STRATEGIES[comparator]} | {row['paired']}/{row['eligible']} | "
                         f"{row['left_only']}／{row['right_only']} | {difference} | {p_value} |")
    return lines


def _tool_table(statistics):
    lines = [
        "| 版本 | 判分题 | 免工具门控合计 | 高置信直答 | 低证据免工具 | 精简两工具 | `tc > 0` | `tc = 0` | `tc > 0` 均题 Chat | `tc = 0` 均题 Chat |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm, row in statistics["tools"].items():
        n = row["n"]
        reasons = row["direct_answer_reasons"]
        calls = f"{row['with_calls']}/{n} ({_pct(row['with_calls'] / n)})" if n else "—"
        no_calls = row.get("without_calls", n - row["with_calls"])
        not_called = f"{no_calls}/{n} ({_pct(no_calls / n)})" if n else "—"
        gate = [f"{reasons.get(reason, 0)}/{n} ({_pct(reasons.get(reason, 0) / n)})" if n and arm == TREATMENT else "—"
                for reason in ("confident", "low_evidence")]
        gated = f"{sum(reasons.values())}/{n} ({_pct(sum(reasons.values()) / n)})" if n and arm == TREATMENT else "—"
        compact_count, compact_n = row.get("compact_read_tools_count", 0), row.get("compact_read_tools_n", 0)
        compact = f"{compact_count}/{compact_n} ({_pct(compact_count / compact_n)})" if compact_n else "—"
        lines.append(f"| {STRATEGIES[arm]} | {n} | {gated} | {' | '.join(gate)} | {compact} | {calls} | {not_called} | "
                     f"{_fmt(row['with_calls_chat_tokens']['mean'], 1)} | {_fmt(row['without_calls_chat_tokens']['mean'], 1)} |")
    groups = statistics["tools"][TREATMENT].get("groups", {})
    if groups:
        lines.extend(("", "| v4.5 组别 | Judge 正确率 | 均题 Chat Token |", "| --- | ---: | ---: |"))
        labels = {"any_direct": "全部门控直答", "confident": "高置信直答", "low_evidence": "低证据直答",
                  "with_calls": "实际调用工具", "without_calls": "零工具调用"}
        for name, group in groups.items():
            lines.append(f"| {labels[name]} | {_accuracy(group['judge'])} | {_fmt(group['chat']['mean'], 1)} |")
    comparisons = [
        (arm, baseline_key, statistics[key])
        for key, arm, baseline_key in (("cost_comparison", "memweave_v4", "v44"),
                                        ("cost_comparison_full_context", "full_context", "full_context"))
        if statistics.get(key)
    ]
    if comparisons:
        lines.extend(("", "| 同题实报成本 | 对照 | 配对题数 | 对照均费 | v4.5 均费 | 降幅 |",
                      "| --- | --- | ---: | ---: | ---: | ---: |"))
        for arm, baseline_key, costs in comparisons:
            for key, label in (("all", "全量交集"), ("new_only", "未测子集交集")):
                row = costs[key]
                lines.append(f"| {label} | {STRATEGIES[arm]} | {row['n']} | {_fmt(row[baseline_key]['mean'], 1)} | "
                             f"{_fmt(row['v45']['mean'], 1)} | {_pct(row['reduction'])} |")
    baseline = statistics["tools"]["memweave_v4"]
    treatment = statistics["tools"][TREATMENT]
    reductions = []
    for key, label in (("with_calls_chat_tokens", "实际调用工具"), ("without_calls_chat_tokens", "零工具调用")):
        before, after = baseline[key]["mean"], treatment[key]["mean"]
        if before and after is not None:
            reductions.append(f"{label}组均费降幅 {_pct(1 - after / before)}")
    if reductions:
        lines.extend(("", "，".join(reductions) + "。按各版本的实际调用状态分组计算。"))
    return lines


def _escape(text):
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _error_table(statistics, manual):
    errors = statistics["error_attribution"]["cases"]
    if not errors:
        return ["当前已判分题没有错误。"]
    lines = [
        "| 题号 | Cat | v4.4 对照 | 自动归因 | 缺失或截断证据 | 人工复核 | 参考 | v4.5 回答 |",
        "| --- | ---: | --- | --- | --- | --- | --- | --- |",
    ]
    pair = statistics["pairings"]["all"]["memweave_v4"]["question_ids_by_cell"]
    regressed, already_wrong = set(pair["right_only"]), set(pair["both_incorrect"])
    categories = {"reference_dispute": "参考答案争议", "answer": "回答或证据关联", "retrieval": "检索与跨会话多值",
                  "assembly": "装配证据缺口", "merge_candidate": "v4.6 离线合并候选"}
    for row in errors:
        stage = []
        for source, events in row["missing_or_truncated_evidence_stages"].items():
            labels = list(dict.fromkeys(event.get("drop_reason") or event["stage"] for event in events))
            stage.append(f"{source} ({', '.join(labels)})" if labels else source)
        review = manual.get(row["question_id"], {})
        notes = [categories.get(review.get("bucket")), review.get("reason"),
                 "、".join(review.get("source_ids", ())), review.get("provenance")]
        if review.get("merge_candidate") and review.get("bucket") != "merge_candidate":
            notes.append("v4.6 多值槽位合并候选")
        reviewed = " · ".join(_escape(note) for note in notes if note) or "—"
        prior = "新回归" if row["question_id"] in regressed else "旧错" if row["question_id"] in already_wrong else "无旧判分"
        lines.append(f"| `{row['question_id']}` | {row['category']} | {prior} | {_escape(row['reason'])} | {_escape('、'.join(stage)) or '—'} | {reviewed} | "
                     f"{_escape(row['reference_answer'])} | {_escape(row['hypothesis'])} |")
    if manual:
        lines.extend(("", "人工复核解释逐题证据和误差来源。准确率与配对检验沿用冻结 Judge 标签。"))
    return lines


def _repair_regressions(statistics):
    pair = statistics["pairings"]["all"]["memweave_v4"]
    cells = pair["question_ids_by_cell"]
    return [
        "### 相对 v4.4 的同题修复与回归", "",
        f"在 {pair['paired']} 道都有判分的题中，修复 {pair['left_only']}、回归 {pair['right_only']}，"
        f"净修复 {pair['left_only'] - pair['right_only']:+d}。", "",
        "修复题 " + ("、".join(f"`{qid}`" for qid in cells["left_only"]) or "无") + "。", "",
        "回归题 " + ("、".join(f"`{qid}`" for qid in cells["right_only"]) or "无") + "。", "",
    ]


def _reference_notes(statistics):
    annotations = statistics.get("evidence_annotations", {})
    missing = annotations.get("unannotated_answerable", ())
    shapes = annotations.get("unrecognized_turn_id_shapes", {})
    refusals = annotations.get("unannotated_abstentions", ())
    disputed = annotations.get("reference_disputes", {})
    if not (missing or shapes or refusals or disputed):
        return []
    notes = ["### 参考答案与标注", ""]
    if refusals:
        notes.append(f"Cat 5 有 {len(refusals)} 道无正向证据标注的拒答题，使用冻结的拒答 Judge 规则。")
    if missing:
        qids = "、".join(f"`{qid}`" for qid in missing)
        notes.append(f"{qids} 为无证据编号的可答题，召回指标缺失。")
    for qid, tags in shapes.items():
        values = "、".join(f"`{_escape(tag)}`" for tag in tags)
        notes.append(f"`{qid}` 的原始标注 {values} 沿用冻结解析与召回分母。")
    if disputed:
        notes.extend(("", "冻结 v4.4 报告中人工记录的参考争议按原题号列出。", ""))
        for qid, review in disputed.items():
            notes.append(f"- `{qid}` {_escape(review['reason'])}")
    return notes


def _manual_override(result):
    override = result.get("manual_stage2_override", {})
    if not override.get("approved"):
        return []
    reused = len(override["reused_question_ids"])
    pending = "、".join(f"`{qid}`" for qid in override["pending_canary_question_ids"])
    prior_tokens = override["prior_deepseek_tokens"]
    cap = override["cumulative_deepseek_limit"]
    completed_new = result["completed"] - reused
    return [
        "## 阶段 2 人工放行", "",
        f"原金丝雀门禁未通过，按用户明确授权继续全量。运行复用同签名检查点中的 {reused} 道已判题及可重放的请求回执，"
        f"新增判分 {completed_new} 题。原金丝雀待判题为 {pending}。",
        f"开始续跑时 DeepSeek 已实报 {prior_tokens:,} Token，续跑后的累计硬上限为 {cap:,} Token。原金丝雀判定与实报账单一并保留。", "",
    ]


def _bill_table(result):
    bill = result["bill"]
    prior_attempts = result["prior_attempts"]
    override = result.get("manual_stage2_override", {})
    labels = {"chat": "Chat", "judge": "Judge", "embedding": "Embedding", "rerank": "Rerank", "consolidation": "整理"}
    scope = "iter3 累计" if override.get("approved") else "本次"
    lines = [
        f"| 路由 | {scope}请求数 | {scope}有回执 | {scope}实报 Token | v4.5 各尝试累积实报 Token |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    totals = {}
    for route in ROUTES:
        actual = bill["routes"][route]
        total = actual["reported_tokens"] + sum(prior["routes"][route]["reported_tokens"] for prior in prior_attempts)
        totals[route] = total
        lines.append(f"| {labels[route]} | {_fmt(actual['requests'])} | {_fmt(actual['reported_requests'])} | "
                     f"{_fmt(actual['reported_tokens'])} | {_fmt(total)} |")
    deepseek = sum(totals[route] for route in DEEPSEEK)
    lines.extend(("", f"Chat 与 Judge 累计实报 **{deepseek:,} Token**。累计已用与保留额度合计 "
                  f"**{bill['cumulative_committed_tokens']:,}/{bill['limit']:,} Token**。"
                  f"本次发送前最高保留占用 {bill['cumulative_reserved_exposure']:,} Token。",
                  f"新增整理请求为 {bill['routes']['consolidation']['requests']}，新增原话向量重建为 "
                  f"{result['original_turn_embedding_requests']}。"))
    if bill["unresolved_dispatched_requests"]:
        targets = "、".join(f"`{row['target']}` ({row['route']})" for row in bill["unresolved_dispatched_requests"])
        lines.append(f"仍无用量确认的发送记录 {targets}。DeepSeek 请求按全额预留占用硬预算。")
    else:
        lines.append("已发送请求的回执均已结算，保留未确认用量为 0。")
    if bill["capacity_blocks"]:
        lines.append(f"硬预算表计拦截 {len(bill['capacity_blocks'])} 笔请求。")
    if bill["stop_reason"]:
        lines.append(_escape(bill["stop_reason"]))
    if override.get("approved"):
        before = result["canary"]["gate"]["bill"]["routes"]
        lines.extend(("", "| 路由 | 原金丝雀实报 Token | 续跑新增实报 Token |",
                      "| --- | ---: | ---: |"))
        for route in ROUTES:
            original = before[route]["reported_tokens"]
            additional = bill["routes"][route]["reported_tokens"] - original
            lines.append(f"| {labels[route]} | {original:,} | {additional:,} |")
    stage0 = result["stage0"] or {}
    rerank = stage0.get("rerank") or {}
    if rerank:
        count = rerank.get("fixture_requests", 0)
        usage = rerank.get("reported_usage", {}).get("total_tokens")
        new_count = rerank.get("new_in_this_invocation", 0)
        lines.extend(("", f"阶段 0 回放使用 {count} 份 Rerank 回执，回执记载 {_fmt(usage)} Token。"
                      f"该次诊断新增 Rerank 请求 {new_count} 笔，DeepSeek 请求为 0。"))
    return lines


def _stage0_report(receipt):
    if not receipt or not receipt.get("summary"):
        return []
    tests, summary = receipt["pytest"], receipt["summary"]
    counts = summary["first_turn_input_tokens"]
    tool = summary["direct_answer"]
    labels = {"pre_rerank_recall": "精排前召回", "pre_rerank_recall_at_26": "精排前 R@26",
              "primary_recall_at_5": "主证据 R@5", "injection_hit_rate": "首轮注入命中"}
    rows = ["## 零 DeepSeek 本地验证", "",
            f"pytest 通过 {tests['passed']} 项，跳过 {tests['skipped']} 项，失败 {tests['failed']} 项。"
            f"v4.5 首轮装配 100 题均值 {_fmt(counts['v4_5_all_mean'], 1)} Token。"
            f"98 道同题 v4.4 / v4.5 分别为 {_fmt(counts['v4_4_paired_mean'], 1)} / {_fmt(counts['v4_5_paired_mean'], 1)} Token。"
            f"高置信直答 {tool.get('confident', 0)}/100，低证据免工具 {tool.get('low_evidence', 0)}/100。", "",
            "| 样本 | 指标 | 有效题数 | v4.4 | v4.5 |", "| --- | --- | ---: | ---: | ---: |"]
    for name, label in (("all_paired", "全量可比题"), ("old_19_misses", "19 道旧错题"), ("old_14_evidence_misses", "14 道旧缺证据题")):
        for metric in summary["retrieval"].get(name, ()):
            rows.append(f"| {label} | {labels.get(metric['metric'], metric['metric'])} | {metric['n']} | {_pct(metric['v4_4'])} | {_pct(metric['v4_5'])} |")
    calibration = receipt.get("calibration", {})
    if calibration:
        rows.extend(("", f"用户批准的校准门槛为直答至少 {calibration['minimum_direct']}/100、"
                     f"首轮本地均费不超过 {calibration['maximum_local_input_tokens']:,} Token、"
                     f"配对注入召回至少 {calibration['minimum_paired_injection_percent']:.2f}%。"))
    rows.extend(("", "首轮装配使用本地计数。检索复用冻结的查询向量与已记录的精排响应。"
                 "全入池的精排前召回包含 v4.5 扩大入池后的候选。", ""))
    return rows


def _post_canary_review(review):
    if not review:
        return []
    iteration = review["iteration"]
    return [
        "## 金丝雀复核与阶段 2 状态", "",
        f"当前门禁关闭。累计 DeepSeek 硬上限内剩余 {review['deepseek_remaining']:,} Token。"
        "按预设加权口径，原金丝雀即使补齐四题也无法达到成本门槛。修订版完成了本地复验，线上正确率与实报用量仍以首次金丝雀为准。", "",
        "| 21 道同题延迟 | v4.4 P50/P95 ms | v4.5 P50/P95 ms |",
        "| --- | ---: | ---: |",
        *[f"| {label} | {_latency(rows['v4_4'])} | {_latency(rows['v4_5'])} |" for label, rows in review["latency"].items()], "",
        *[f"- `{item['question_id']}` {item['finding']}" for item in review["manual_evidence"]], "",
        "## 本地修订版复验", "",
        f"全量测试通过 {iteration['pytest_passed']} 项。100 题首轮均值 {iteration['first_input_mean']:,.1f} 本地 Token。"
        f"14 道旧缺证据题的首轮注入召回为 {100 * iteration['old_evidence_miss_injection']:.1f}%。"
        "高融合原话问句提升至第 4 位后，`conv-26:85` 的邻轮 `D2:8` 已完整注入。", "",
        f"{iteration['matched_replay_n']} 道首轮请求精确匹配的工具题中，无槽位历史结果的限额将已关闭工具的续答输入"
        f"从 {iteration['uncapped_mean']:,.1f} 降至 {iteration['capped_mean']:,.1f} 本地 Token。"
        "已注入的黄金证据全部保留。续答使用明确的结束指令，并拦截工具标记文本。复验新增 DeepSeek 请求为 0。", "",
        f"[修订版阶段 0 回执]({iteration['stage0_file']}) · [工具续答回放]({iteration['tool_replay_file']})", "",
    ]


def write_report(result, path):
    stats = result["statistics"]
    gate = result["canary"]["gate"]
    protection = result["protection"]
    canary = result["phase"] == "canary"
    stage = "25 题金丝雀" if canary else "100 题全量"
    configuration = result.get("configuration", {})
    iteration = configuration.get("iteration")
    cost_drop = configuration.get("minimum_canary_cost_drop", 0.10)
    treatment_name = f"MemWeave v4.5-{iteration}" if iteration else "MemWeave v4.5"
    result_name = result.get("result_name", "v4_5_locomo100_results.json")
    production = result.get("production_protection", protection.get("production", {}))
    manual = result.get("manual_error_attribution") or {}
    replayed = sum(bool(row.get("wire_replays")) for row in result.get("cases", ()))
    projection = (f"按四个抽样层加权得到全量均题估算 {_fmt(gate['projected_full_mean_chat_tokens'], 1)} Token。"
                  if gate["projected_full_mean_chat_tokens"] is not None else "原金丝雀实测覆盖不足 25 题，加权成本门槛未满足。")
    if canary and gate["completed"] < 25:
        sample = result["canary"]
        paid = {row["question_id"]: row["foreground_tokens"] for row in result["cases"]}
        counts = sample["population_by_stratum"]
        floor = sum(counts[group] * sum(paid.get(qid, 0) for qid in ids) / len(ids)
                    for group, ids in sample["sample_by_stratum"].items()) / sum(counts.values())
        pending = [qid for qid in sample["question_ids"] if qid not in paid]
        projection = (
            f"未判题为 {', '.join(pending)}。将这些题的 Chat 用量按零计入预设加权公式，"
            f"全量均题成本下界仍为 {floor:,.1f} Token。"
        )
    lines = [
        f"# {treatment_name} LoCoMo-100 同库评测", "",
        f"**{stage}已判分 {result['completed']}/{result['expected']}。** 使用 `conv-26` 和 `conv-41` 的冻结题集与权威库临时副本。"
        "本次发送 MemWeave v4.5 请求。各对照列复用冻结 v4.4 逐题结果。", "",
        *_stage0_report(result["stage0"]),
        "## 25 题金丝雀门禁", "",
        f"**{'通过' if gate['passed'] else '未通过'}**。已判分 {gate['completed']}/25。"
        f"v4.4 与 v4.5 在已判交集上分别答对 {gate['old_correct']} 和 {gate['new_correct']} 题。"
        f"已判旧错修复 {len(gate['repaired_ids'])}/{gate['completed'] - gate['old_correct']}，"
        f"已判旧对回归 {len(gate['regressed_ids'])}/{gate['old_correct']}，净修复 {gate['net_repairs']} 题。", "",
        f"配对 Chat 均题 v4.4／v4.5 分别为 {_fmt(gate['v44_mean_chat_tokens'], 1)}／{_fmt(gate['v45_mean_chat_tokens'], 1)} Token。"
        f"{projection}"
        f"本轮金丝雀 Chat 与 Judge 实报 {gate['bill']['deepseek_reported_tokens']:,} Token。", "",
        "加权分层包含全部旧错题、旧工具救场答对题、旧 Cat 2/5 答对题及其余题。"
        f"两道冻结 MemWeave 缺失判定题在成本外推中归入其余组。金丝雀成本门槛要求同题均费下降至少 {_pct(cost_drop)}，且加权估算不超过 2,000 Token。", "",
        "| 门禁 | 状态 |", "| --- | --- |",
        *[f"| `{rule}` | {'通过' if passed else '待满足'} |" for rule, passed in gate["checks"].items()], "",
        *_manual_override(result),
        "## 全量与未测子集", "", *_metrics_table(stats, canary=canary), "",
        "证据指标以有标注且可计算的题为分母，精排前召回采用两版共同的 R@26。全文策略没有精排名次。"
        "缺失的 Judge 判定保留为空。"
        + ("v4.5 各表的观测对象是已判分的金丝雀题。" if result["phase"] == "canary" else ""), "",
        *([f"v4.5 有 {replayed} 题复用原样请求回执。装配和 TTFT 百分位以记录了完整耗时的题为分母。", ""] if replayed else []),
        *(["## 四策略与五策略交集", "",
           "冻结四策略交集要求 v4.4、Naive-RAG、Recent-Truncate 和 Full-Context 均有 Judge 判定。五策略交集再要求 v4.5 有判定。", "",
           *_metrics_table(stats, intersections=True), ""] if stats.get("intersections") and not canary else []),
        "## 同题配对检验", "", *_pair_table(stats, canary=canary), "",
        "配对检验使用两策略均获冻结 Judge 判定的题。Wilson 和 McNemar 按题计算，p 值未经多重比较校正。样本覆盖两段固定对话。", "",
        *(_repair_regressions(stats) if not canary else []),
        "## 五类题型", "", *_category_table(stats), "",
        *_category_pairs(stats), "",
        "## 工具使用", "", *_tool_table(stats), "",
        "## v4.5 错题归因", "", *_error_table(stats, manual), "", *_reference_notes(stats), "",
        "## 实报账单与保护资产", "", *_bill_table(result), "",
        f"SHA-256 保护文件匹配 **{protection['matched']}/{protection['expected']}**。"
        f"清单摘要 `{protection['snapshot_sha256']}`。", "",
        *([f"生产源码与线上评测开始前的 SHA-256 核验匹配 **{production['matched']}/{production['expected']}**。", ""] if production else []),
        *_post_canary_review(result.get("post_canary_review")),
        f"[冻结题集](v4_4_locomo100_manifest.json) · [冻结对照逐题结果](v4_4_locomo100_results.json) · [v4.5 逐题结果]({result_name})", "",
    ]
    if result["stage0"]:
        receipt_name = result["stage0"]["path"].rsplit("/", 1)[-1]
        lines.insert(-2, f"[阶段 0 零 DeepSeek 验证]({receipt_name})")
    if result.get("canary1_archive"):
        lines.insert(-2, "[首次金丝雀逐题结果归档](v4_5_locomo100_canary1_results.json) · [首次金丝雀报告归档](v4_5_locomo100_canary1_report.md)")
    if result.get("manual_error_attribution_path"):
        evidence_name = result["manual_error_attribution_path"].rsplit("/", 1)[-1]
        lines.insert(-2, f"[逐题人工复核证据]({evidence_name})")
    temporary = path.with_suffix(".md.tmp")
    temporary.write_text("\n".join(lines), encoding="utf-8")
    temporary.replace(path)
