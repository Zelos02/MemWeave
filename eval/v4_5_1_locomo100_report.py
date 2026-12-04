"""Render v4.5.1 LoCoMo-100 results against the five frozen comparison arms."""

from collections import Counter

from eval.v4_4_locomo100_stats import CATEGORIES, _fmt, _judge, _latency, _observed_mean, _pct, _percentiles, _rate, _score, mcnemar_exact
from eval.v4_5_locomo100_meter import ROUTES
from eval.v4_5_locomo100_report import _accuracy, _attribute, _escape, _tokens, _tools


TREATMENT = "memweave_v451"
ITER3 = "memweave_iter3"
V44 = "memweave_v4"
ARMS = {
    TREATMENT: "MemWeave v4.5.1", ITER3: "MemWeave v4.5-iter3", V44: "MemWeave v4.4",
    "naive_rag": "Naive-RAG", "recent_truncate": "Recent-Truncate", "full_context": "Full-Context",
}
METRICS = ("injection_hit_rate", "primary_recall_at_5", "pre_rerank_recall_at_26")
EPISODE_STAGES = {"adjacent_turn", "adjacent_assembly", "backreference_assembly"}


def _summary(ids, arms):
    populations = {}
    for name, rows in arms.items():
        judged = [rows[qid] for qid in ids if type(rows.get(qid, {}).get("judge_correct")) is bool]
        populations[name] = {
            "expected": len(ids), "evaluated": len(judged),
            "judge": _score(judged, "judge_correct", interval=True), "rule": _score(judged, "rule_correct"),
            "recall": {metric: _observed_mean(judged, metric) for metric in METRICS},
            "foreground_tokens": _tokens([row["foreground_tokens"] for row in judged if row.get("foreground_token_source") == "provider"]),
            "assembly_ms": _percentiles(row.get("assembly_ms") for row in judged),
            "ttft_ms": _percentiles(row.get("ttft_ms") for row in judged),
        }
    return populations


def _pairs(ids, arms):
    result = {}
    treatment = arms[TREATMENT]
    for name in list(ARMS)[1:]:
        cells = {"both_correct": [], "fixed": [], "regressed": [], "both_wrong": []}
        for qid in ids:
            a, b = treatment.get(qid, {}).get("judge_correct"), arms[name].get(qid, {}).get("judge_correct")
            if type(a) is not bool or type(b) is not bool:
                continue
            cell = {(True, True): "both_correct", (True, False): "fixed", (False, True): "regressed", (False, False): "both_wrong"}[a, b]
            cells[cell].append(qid)
        totals = {label: len(questions) for label, questions in cells.items()}
        n = sum(totals.values())
        result[name] = {
            "eligible": len(ids), "paired": n, **totals, "question_ids_by_cell": cells,
            "accuracy_difference": (totals["fixed"] - totals["regressed"]) / n if n else None,
            "mcnemar_exact_two_sided_p": mcnemar_exact(totals["fixed"], totals["regressed"]) if n else None,
        }
    return result


def _matched_cost(ids, arms, comparator):
    treatment, reference = arms[TREATMENT], arms[comparator]
    matched = [qid for qid in ids if all(rows.get(qid, {}).get("foreground_token_source") == "provider"
                                        and type(rows[qid].get("judge_correct")) is bool for rows in (treatment, reference))]
    after = _tokens([treatment[qid]["foreground_tokens"] for qid in matched])
    before = _tokens([reference[qid]["foreground_tokens"] for qid in matched])
    return {"n": len(matched), "before": before, "after": after,
            "reduction": 1 - after["mean"] / before["mean"] if before["mean"] else None}


def _changes(metadata, arms, pairs, comparator):
    changed = []
    for group in ("fixed", "regressed"):
        for qid in pairs[comparator]["question_ids_by_cell"][group]:
            old, current = arms[comparator][qid], arms[TREATMENT][qid]
            changed.append({
                "question_id": qid, "category": metadata[qid]["category"], "change": group,
                "evidence_ids": metadata[qid]["evidence_ids"], "baseline_injection": old.get("injection_hit_rate"),
                "v451_injection": current.get("injection_hit_rate"), "baseline_answer": old["hypothesis"], "v451_answer": current["hypothesis"],
            })
    return changed


def _v46_candidates(errors, treatment, prior_reviews):
    candidates = []
    for error in errors:
        if error["frozen_reference_review"] or error["bucket"] == "tool_markup_in_answer":
            continue
        qid = error["question_id"]
        row = treatment[qid]
        review = prior_reviews.get(qid, {})
        evidence = [ref for ref in error["evidence_ids"] if ref.startswith("D") and ref.split(":")[-1].isdigit() and ";" not in ref]
        trace = row["evidence_trace"]
        by_turn = {event.get("turn_id"): event["source_id"] for event in trace if event.get("source_id") and event.get("turn_id")}
        episode = [event for event in trace if event.get("source_id") in evidence and event.get("stage") in EPISODE_STAGES
                   and event.get("paired_turn_id")]
        guarded = [event for event in trace if event.get("source_id") in evidence
                   and event.get("drop_reason") == "inactive_superseded_guard"]
        absent = set(evidence) - set(row.get("injected_source_ids", ()))
        absent.update(set(evidence) & set(row.get("truncated_source_ids", ())))
        types, notes, events = [], [], []
        refs = set(evidence)
        if episode:
            types.append("Episode 候选")
            notes.append("标注原话存在有锚点的邻轮或回指记录，适合对照整段事件上下文")
            events.extend(episode)
            refs.update(by_turn.get(event["paired_turn_id"]) for event in episode if event["paired_turn_id"] in by_turn)
        if review.get("merge_candidate") and guarded:
            types.append("多值槽位合并候选")
            notes.append(f"旧版人工复核的可共存信息线索，与本次旧值守卫轨迹对应。{review['reason']}")
            events.extend(guarded)
            refs.update(review.get("source_ids", ()))
        elif review.get("merge_candidate"):
            types.append("多值槽位待复核候选")
            notes.append(f"旧版人工复核曾记录可共存信息线索，本次尚无对应守卫轨迹。{review['reason']}")
            refs.update(review.get("source_ids", ()))
        elif error["category"] == 1 and len({ref.split(":", 1)[0] for ref in evidence}) > 1 and absent:
            types.append("跨会话多值聚合候选")
            notes.append("证据跨多段会话，部分标注未完整注入，需复核各值能否从事件上下文共同取回")
        if not types:
            continue
        for source in sorted(absent):
            events.extend({"source_id": source, **event} for event in error["missing_or_truncated_evidence_stages"][source])
        observations = list(dict.fromkeys(
            (event["source_id"], event.get("stage"), event.get("disposition"), event.get("drop_reason"), by_turn.get(event.get("paired_turn_id")))
            for event in events
        ))
        candidates.append({"question_id": qid, "types": types, "source_ids": sorted(refs), "notes": notes,
                           "absent_or_truncated_source_ids": sorted(absent),
                           "trace": [dict(zip(("source_id", "stage", "disposition", "drop_reason", "anchor_source_id"), event, strict=True))
                                     for event in observations],
                           "prior_provenance": review.get("provenance") if review.get("merge_candidate") else None})
    return candidates


def build_statistics(manifest, cases, v44, iter3):
    metadata = {q["question_id"]: q for q in manifest["questions"]}
    ids = list(metadata)
    novel = [qid for qid, row in metadata.items() if not row["previously_evaluated"]]
    arms = {name: {} for name in ARMS}
    for row in v44["cases"]:
        arms[row["strategy"]][row["question_id"]] = row
    arms[ITER3] = {row["question_id"]: row for row in iter3["cases"]}
    arms[TREATMENT] = {row["question_id"]: row for row in cases}
    if len(arms[TREATMENT]) != len(cases) or set(arms[TREATMENT]) - set(ids):
        raise ValueError("Invalid v4.5.1 case coverage")
    full_pairs = _pairs(ids, arms)
    disputed = {qid: {**review, "baseline": "v4.4"} for qid, review in v44.get("error_review", {}).items()
                if review["bucket"] == "reference_dispute"}
    disputed.update({qid: {**review, "baseline": "v4.5-iter3"} for qid, review in iter3.get("manual_error_attribution", {}).items()
                     if review["bucket"] == "reference_dispute"})
    errors = _attribute(manifest["questions"], arms[TREATMENT], disputed)
    for row in errors["cases"]:
        if review := row["frozen_reference_review"]:
            row["reason"] = f"{review['baseline']} 人工复核记录了参考答案争议"
        elif "<｜｜DSML｜｜" in row["hypothesis"]:
            row["bucket"] = "tool_markup_in_answer"
            row["reason"] = "最终回答输出了 DSML 工具调用标记，未产出所问答案"
        elif row["bucket"] == "injected_answer_error":
            row["reason"] = "全部标注来源已进入上下文，来源统计未区分摘要和逐字原话。本次回答仍被 Judge 判错"
    errors["counts"] = dict(Counter(row["bucket"] for row in errors["cases"]))
    return {
        "all": _summary(ids, arms), "new_only": _summary(novel, arms),
        "by_category": {str(cat): _summary([qid for qid, row in metadata.items() if row["category"] == cat], arms) for cat in CATEGORIES},
        "pairings": {"all": full_pairs, "new_only": _pairs(novel, arms)},
        "tools": {name: _tools(list(arms[name].values())) for name in (TREATMENT, ITER3, V44)},
        "matched_cost": {subset: {comparator: _matched_cost(chosen, arms, comparator) for comparator in (ITER3, V44, "full_context")}
                         for subset, chosen in (("all", ids), ("new_only", novel))},
        "v44_changes": _changes(metadata, arms, full_pairs, V44),
        "iter3_changes": _changes(metadata, arms, full_pairs, ITER3),
        "error_attribution": errors,
        "v46_candidates": _v46_candidates(errors["cases"], arms[TREATMENT], iter3.get("manual_error_attribution", {})),
        "reference_annotations": v44.get("statistics", {}).get("evidence_annotations", {}),
    }


def _metrics(stats, canary):
    rows = ["| 题集 | 策略 | 完成 | Judge 正确率及 Wilson 95% CI | 规则正确率 | 注入命中 (n) | 主证据 R@5 (n) | 精排前 R@26 (n) | Chat 均题／总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |",
            "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for subset, label in (("all", "全量 100 题"), ("new_only", "未测 86 题")):
        for name, row in stats[subset].items():
            scope = label if not canary else (("已判金丝雀" if subset == "all" else "已判金丝雀中的未测题") if name == TREATMENT else f"冻结{label}")
            usage = row["foreground_tokens"]
            cost = f"{_fmt(usage['mean'], 1)}／{_fmt(usage['total'])} ({usage['n']})" if usage["n"] else "—"
            recalls = " | ".join(_rate(row["recall"][metric]) for metric in METRICS)
            coverage = row["evaluated"] if canary and name == TREATMENT else row["expected"]
            rows.append(f"| {scope} | {ARMS[name]} | {row['evaluated']}/{coverage} | {_judge(row)} | {_accuracy(row['rule'])} | "
                        f"{recalls} | {cost} | {_latency(row['assembly_ms'])} | {_latency(row['ttft_ms'])} |")
    return rows


def _pair_table(stats, canary):
    rows = ["| 题集 | v4.5.1 对照 | Judge 配对题数 | 双对 | v4.5.1 独赢 | 对照独赢 | 双错 | 净百分点 | McNemar 双侧精确 p |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for subset, label in (("all", "全量"), ("new_only", "未测")):
        for name, row in stats["pairings"][subset].items():
            p, difference = row["mcnemar_exact_two_sided_p"], row["accuracy_difference"]
            p_text = f"{p:.6g}" if p is not None else "—"
            delta = f"{100 * difference:+.1f}" if difference is not None else "—"
            scope = f"已判金丝雀 · {label}" if canary else label
            denominator = row["paired"] if canary else row["eligible"]
            rows.append(f"| {scope} | {ARMS[name]} | {row['paired']}/{denominator} | {row['both_correct']} | {row['fixed']} | "
                        f"{row['regressed']} | {row['both_wrong']} | {delta} | {p_text} |")
    return rows


def _category_table(stats):
    rows = [f"| 题型 | {' | '.join(ARMS.values())} |", "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for cat, arms in stats["by_category"].items():
        scores = " | ".join(_accuracy(row["judge"]) for row in arms.values())
        rows.append(f"| Cat {cat} {CATEGORIES[int(cat)]} | {scores} |")
    return rows


def _tool_table(stats):
    rows = ["| 版本 | 判分题 | 高置信直答 | 低证据免工具 | 直答 Judge 正确率 | 精简两工具 | 调用工具 | 零工具调用 | 有／无调用均题 Chat |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name, row in stats["tools"].items():
        n = row["n"]
        reasons = row["direct_answer_reasons"]
        counts = [f"{reasons.get(reason, 0)}/{n}" if n and name != V44 else "—" for reason in ("confident", "low_evidence")]
        compact_n = row["compact_read_tools_n"]
        compact = f"{row['compact_read_tools_count']}/{compact_n}" if compact_n else "—"
        calls = f"{row['with_calls']}/{n} ({_pct(row['with_calls'] / n)})" if n else "—"
        free = f"{row['without_calls']}/{n} ({_pct(row['without_calls'] / n)})" if n else "—"
        rows.append(f"| {ARMS[name]} | {n} | {' | '.join(counts)} | {_accuracy(row['groups']['any_direct']['judge'])} | {compact} | "
                    f"{calls} | {free} | {_fmt(row['with_calls_chat_tokens']['mean'], 1)}／{_fmt(row['without_calls_chat_tokens']['mean'], 1)} |")
    rows.extend(("", "| 同题成本 | 对照 | 题数 | 对照均费 | v4.5.1 均费 | 降幅 |", "| --- | --- | ---: | ---: | ---: | ---: |"))
    for subset, label in (("all", "全量交集"), ("new_only", "未测子集交集")):
        for name, row in stats["matched_cost"][subset].items():
            rows.append(f"| {label} | {ARMS[name]} | {row['n']} | {_fmt(row['before']['mean'], 1)} | {_fmt(row['after']['mean'], 1)} | {_pct(row['reduction'])} |")
    return rows


def _change_table(stats, comparator):
    pairs = stats["pairings"]["all"][comparator]
    label, key = ("v4.4", "v44_changes") if comparator == V44 else ("v4.5-iter3", "iter3_changes")
    rows = [f"双方有 Judge 判定的 {pairs['paired']} 题中，修复 {pairs['fixed']} 题，回归 {pairs['regressed']} 题，"
            f"净变化 {pairs['fixed'] - pairs['regressed']:+d} 题。", "",
            f"| 题号 | Cat | 变化 | 证据编号 | 注入命中 {label}／v4.5.1 | {label} 回答 | v4.5.1 回答 |",
            "| --- | ---: | --- | --- | ---: | --- | --- |"]
    for row in stats[key]:
        change = "修复" if row["change"] == "fixed" else "回归"
        ids = _escape("、".join(row["evidence_ids"])) or "—"
        rows.append(f"| `{row['question_id']}` | {row['category']} | {change} | {ids} | "
                    f"{_pct(row['baseline_injection'])}／{_pct(row['v451_injection'])} | {_escape(row['baseline_answer'])} | {_escape(row['v451_answer'])} |")
    return rows


def _error_table(stats):
    errors = [row for row in stats["error_attribution"]["cases"] if not row["frozen_reference_review"]]
    if not errors:
        return ["当前无可列入本节的错题，参考争议见下节。"] if stats["error_attribution"]["cases"] else ["已获 Judge 判分的题中没有错误。"]
    cells = stats["pairings"]["all"][V44]["question_ids_by_cell"]
    regressed, already_wrong = set(cells["regressed"]), set(cells["both_wrong"])
    rows = ["| 题号 | Cat | 相对 v4.4 | 归因 | 缺失或截断证据 | 参考 | v4.5.1 回答 |",
            "| --- | ---: | --- | --- | --- | --- | --- |"]
    for row in errors:
        stages = []
        for source, events in row["missing_or_truncated_evidence_stages"].items():
            labels = list(dict.fromkeys(event.get("drop_reason") or event["stage"] for event in events))
            stages.append(f"{source} ({', '.join(labels)})" if labels else source)
        qid = row["question_id"]
        comparison = "回归" if qid in regressed else "旧错" if qid in already_wrong else "无 v4.4 判分"
        rows.append(f"| `{qid}` | {row['category']} | {comparison} | {_escape(row['reason'])} | {_escape('、'.join(stages)) or '—'} | "
                    f"{_escape(row['reference_answer'])} | {_escape(row['hypothesis'])} |")
    return rows


def _reference_disputes(stats):
    disputed = [row for row in stats["error_attribution"]["cases"] if row["frozen_reference_review"]]
    if not disputed:
        return ["本次已判错题中，无既有人工标记的参考争议。"]
    rows = ["这些题计入冻结 Judge 正确率。来源列列出所用的冻结复核版本。", "",
            "| 题号 | 既有复核来源 | 标注或相关原话 | 争议说明 | 本轮回答 |",
            "| --- | --- | --- | --- | --- |"]
    for row in disputed:
        review = row["frozen_reference_review"]
        sources = review.get("source_ids") or row["evidence_ids"]
        rows.append(f"| `{row['question_id']}` | {_escape(review['baseline'])} | {_escape('、'.join(sources)) or '—'} | "
                    f"{_escape(review['reason'])} | {_escape(row['hypothesis'])} |")
    return rows


def _candidate_table(stats):
    candidates = stats.get("v46_candidates", ())
    if not candidates:
        return []
    rows = ["## v4.6 Episode 与多值候选", "",
            "候选依据为本轮逐题 trace、标注原话和注明出处的旧版人工复核。逐题评测结果保留完整事件记录。", "",
            "| 题号 | 候选方向 | 来源编号 | 可追溯观察 |",
            "| --- | --- | --- | --- |"]
    for candidate in candidates:
        trace = []
        for event in candidate["trace"]:
            detail = "/".join(value for value in (event["stage"], event["disposition"], event["drop_reason"]) if value)
            anchor = f"，锚点 {event['anchor_source_id']}" if event["anchor_source_id"] else ""
            trace.append(f"{event['source_id']} ({detail}{anchor})" if detail or anchor else event["source_id"])
        missing = candidate["absent_or_truncated_source_ids"]
        notes = [*candidate["notes"], " · ".join(trace), f"未完整注入 {'、'.join(missing)}" if missing else "",
                 candidate["prior_provenance"]]
        rows.append(f"| `{candidate['question_id']}` | {'、'.join(candidate['types'])} | "
                    f"{_escape('、'.join(candidate['source_ids'])) or '—'} | {' · '.join(_escape(note) for note in notes if note)} |")
    rows.append("")
    return rows


def _stage0(stage):
    summary, tests = stage["summary"], stage["pytest"]
    injection, = [item for item in summary["retrieval"]["all_paired"] if item["metric"] == "injection_hit_rate"]
    rerank = stage.get("rerank") or {}
    checks = stage["checks"]
    restored_neighbors = (
        ("conv-26:85", "D2:8", "conv_26_85_d2_8_fully_injected"),
        ("conv-41:67", "D1:12", "conv_41_67_d1_12_fully_injected"),
        ("conv-41:47", "D1:4", "conv_41_47_d1_4_fully_injected"),
        ("conv-41:5", "D3:15", "conv_41_5_d3_15_fully_injected"),
    )
    return [
        "## 阶段 0 本地复验", "",
        f"pytest 通过 {tests['passed']} 项，跳过 {tests.get('skipped', 0)} 项，失败 {tests['failed']} 项。"
        f"100 题首轮本地均费 {_fmt(summary['first_turn_input_tokens']['v4_5_all_mean'], 2)} Token，门槛 1,450 Token。"
        f"75 题配对注入命中率 {100 * injection['v4_5']:.2f}%，门槛 70.56%。DeepSeek 请求为 0。"
        f"精排回放使用 {rerank.get('fixture_requests', 0)} 份回执，本次新增 {rerank.get('new_in_this_invocation', 0)} 笔。", "",
        "| 检查 | 状态 |", "| --- | --- |",
        f"| `conv-41:35` 完整注入 `D18:3` | {'通过' if checks['oregon_source_fully_injected'] else '未通过'} |",
        f"| `conv-26:76` 完整注入 `D18:15`、`D18:16`、`D18:17` | {'通过' if checks['all_three_backreference_turns_injected'] else '未通过'} |",
        *[f"| `{qid}` 完整注入 `{source}` | {'通过' if checks[key] else '未通过'} |" for qid, source, key in restored_neighbors],
        f"| `conv-41:6`、`conv-26:37` 保留精简两工具 | {'通过' if checks['aggregation_and_recency_keep_two_tools'] else '未通过'} |", "",
    ]


def _canary(result):
    selection = result["canary"]
    gate = selection["gate"]
    rows = ["## 阶段 1 靶向金丝雀", "", f"**{'过线' if gate['passed'] else '未过线'}**。"
            f"完成 {gate['completed']}/20，答对 {gate['correct']} 题。"
            f"Chat 与 Judge 实报 {gate['bill']['deepseek_reported_tokens']:,} Token。", "",
            "| 组别 | 全量分层题数 | 判分／目标 | 正确 | 均题 Chat Token | 答对题号 |",
            "| --- | ---: | ---: | ---: | ---: | --- |"]
    for key, group in gate["groups"].items():
        ids = "、".join(f"`{qid}`" for qid in group["correct_question_ids"]) or "—"
        rows.append(f"| {key} · {selection['stratum_descriptions'][key]} | {group['population']} | {group['judged']}／{group['expected']} | "
                    f"{group['correct']} | {_fmt(group['mean_chat_tokens'], 1)} | {ids} |")
    forecast = gate["projected_full_mean_chat_tokens"]
    if forecast is not None:
        cost_status = f"分层加权外推全量均题 Chat 成本 **{forecast:,.1f} Token**。"
    else:
        cost_status = f"判分未覆盖全部目标题，未形成完整成本外推。仅以已判题费用计算的下界为 **{gate['observed_cost_floor']:,.1f} Token**。"
    rows.extend(("", cost_status + "各层权重来自冻结全量分布，靶向样本按固定题号选取。", "",
                 "| 门禁 | 结论 |", "| --- | --- |"))
    rows.extend(f"| `{name}` | {'通过' if passed else '未通过'} |" for name, passed in gate["checks"].items())
    return rows


def _release_override(result):
    override = result.get("release_override") or {}
    if not override.get("approved"):
        return []
    gate = result["canary"]["gate"]
    c_group = gate["groups"]["C"]
    reason = _escape(override.get("reason", "用户授权继续全量"))
    reused = len(override.get("reused_question_ids", ()))
    remaining = len(override.get("remaining_question_ids", ()))
    newly_judged = override.get("new_judged_questions", max(0, result["completed"] - reused))
    cap = override["cumulative_deepseek_limit"]
    return ["## 阶段 2 人工授权", "",
            f"原阶段 1 金丝雀门禁保留为**未过线**。C 组 {c_group['correct']}/{c_group['expected']}，"
            f"用户仅豁免 `{override['waived_gate']}`，授权说明为「{reason}」。", "",
            f"复用原阶段 1 的 {reused} 道已有判分，计划续跑 {remaining} 道，实际新增判分 {newly_judged} 道。"
            f"续跑起点实报 {override['prior_deepseek_tokens']:,} Token，阶段 1+2 累计硬上限 {cap:,} Token。"
            + ("原检查点与金丝雀判定已保留。" if override.get("original_checkpoints_preserved") else ""), ""]


def _billing(result):
    bill, protection = result["bill"], result["protection"]
    labels = {"chat": "Chat", "judge": "Judge", "embedding": "Embedding", "rerank": "Rerank", "consolidation": "整理"}
    rows = ["| 路由 | 请求 | 有回执 | 实报 Token |", "| --- | ---: | ---: | ---: |"]
    for route in ROUTES:
        row = bill["routes"][route]
        rows.append(f"| {labels[route]} | {row['requests']:,} | {row['reported_requests']:,} | {row['reported_tokens']:,} |")
    if (result.get("release_override") or {}).get("approved"):
        previous = result["canary"]["gate"]["bill"]["routes"]
        rows.extend(("", "| 路由 | 阶段 1 实报 Token | 阶段 2 新增实报 Token |", "| --- | ---: | ---: |"))
        for route in ROUTES:
            first = previous[route]["reported_tokens"]
            after = bill["routes"][route]["reported_tokens"] - first
            rows.append(f"| {labels[route]} | {first:,} | {after:,} |")
    rows.extend(("", f"DeepSeek 累计实报 **{bill['deepseek_reported_tokens']:,} Token**，累计已用与保留额度 "
                 f"**{bill['cumulative_committed_tokens']:,}/{bill['limit']:,} Token**，发送前最高保留占用 "
                 f"{bill['cumulative_reserved_exposure']:,} Token。新增原话向量重建 {result['original_turn_embedding_requests']} 次。", "",
                 f"原始保护资产 SHA-256 匹配 **{protection['matched']}/{protection['expected']}**，"
                 f"增补历史产物及状态匹配 **{protection['archive_matched']}/{protection['archive_expected']}**。"
                 f"清单 SHA-256 `{protection['snapshot_sha256']}`。"))
    if "all_matched" in protection and "all_expected" in protection:
        rows.append(f"保护资产合计 SHA-256 匹配 **{protection['all_matched']}/{protection['all_expected']}**。")
    if source := result.get("source_protection"):
        source_digest = source.get("snapshot_sha256")
        digest_note = f"源码快照 SHA-256 `{source_digest}`。" if source_digest else ""
        rows.append(f"生产源码与续跑前的 SHA-256 核验匹配 **{source['matched']}/{source['expected']}**。{digest_note}")
    if bill["capacity_blocks"]:
        rows.append(f"硬预算在发送前拦截 {len(bill['capacity_blocks'])} 笔请求。")
    if bill["unresolved_dispatched_requests"]:
        rows.append(f"{len(bill['unresolved_dispatched_requests'])} 笔已发送请求尚未获实报，DeepSeek 占用保留额度。")
    if bill["stop_reason"]:
        rows.append(_escape(bill["stop_reason"]))
    return rows


def write_report(result, path):
    stats = result["statistics"]
    canary = result["phase"] == "canary"
    phase = "20 题靶向金丝雀" if canary else "100 题全量"
    rows = [
        "# MemWeave v4.5.1 LoCoMo-100 同库评测", "",
        f"**{phase}已判分 {result['completed']}/{result['expected']}。** LoCoMo 冻结题集来自 `conv-26` 与 `conv-41`，"
        "本次只发送 v4.5.1 请求，各对照复用冻结逐题结果。", "",
        *_stage0(result["stage0"]), *_canary(result), "",
        *(["金丝雀门禁未过，阶段 2 未启动。", ""] if canary and not result["canary"]["gate"]["passed"] and not (result.get("release_override") or {}).get("approved") else []),
        *_release_override(result),
        "## 全量与 86 题未测子集", "", *_metrics(stats, canary), "",
        "召回指标以有证据标注且可计算的题为分母，延迟百分位以本次完整计时的题为分母。", "",
        "## 同题 McNemar 检验", "", *_pair_table(stats, canary), "",
        "配对只使用双方均有冻结 Judge 判定的同题记录。p 值未经多重比较校正。", "",
        "## 五类题型", "", *_category_table(stats), "",
        "## 工具门控与成本", "", *_tool_table(stats), "",
        "## 相对 v4.4 的修复与回归", "", *_change_table(stats, V44), "",
        "## 相对 v4.5-iter3 的修复与回归", "", *_change_table(stats, ITER3), "",
        "## 现存错题", "", *_error_table(stats), "",
        "### 参考答案争议", "", *_reference_disputes(stats), "",
        *_candidate_table(stats),
        "## 分路由实报账单与保护核验", "", *_billing(result), "",
        "[逐题评测结果](v4_5_1_locomo100_results.json) · [金丝雀冻结清单](v4_5_1_locomo100_canary_manifest.json) · "
        "[阶段 0 回执](v4_5_1_locomo100_stage0.json) · [冻结 v4.5-iter3](v4_5_locomo100_results.json) · "
        "[冻结 v4.4 与对照](v4_4_locomo100_results.json)", "",
    ]
    temporary = path.with_suffix(".md.tmp")
    temporary.write_text("\n".join(rows), encoding="utf-8")
    temporary.replace(path)
