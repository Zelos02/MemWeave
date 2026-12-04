"""Summarize the frozen LoCoMo-100 matrix and render its Chinese evaluation report."""

import re
from collections import Counter
from itertools import combinations
from math import comb, isfinite, sqrt
from pathlib import Path
from statistics import mean


STRATEGIES = ("memweave_v4", "naive_rag", "recent_truncate", "full_context")
STRATEGY_LABELS = {
    "memweave_v4": "MemWeave v4.4",
    "naive_rag": "Naive-RAG",
    "recent_truncate": "Recent-Truncate",
    "full_context": "Full-Context",
}
CATEGORIES = {1: "多跳", 2: "时态", 3: "推理", 4: "单跳", 5: "拒答"}
RECALL_METRICS = (
    "injection_hit_rate", "primary_recall_at_5", "paired_recall_at_5", "pre_rerank_recall_at_26",
)
ERROR_LABELS = {
    "unretrieved": "未召回足量证据",
    "retrieved_not_injected": "已召回但未完整注入",
    "injected_answer_error": "证据已注入，答案未通过",
    "reference_dispute": "参考答案或判分争议",
    "unresolved": "证据不足，待核验",
}
TURN_ID = re.compile(r"D\d+:\d+")


def wilson95(successes: int, total: int) -> list[float] | None:
    """Return the two-sided 95% Wilson score interval for a binomial proportion."""
    if not 0 <= successes <= total:
        raise ValueError("Invalid Wilson counts")
    if not total:
        return None
    z = 1.959963984540054
    p = successes / total
    denominator = 1 + z**2 / total
    center = (p + z**2 / (2 * total)) / denominator
    radius = z * sqrt(p * (1 - p) / total + z**2 / (4 * total**2)) / denominator
    return [0.0 if successes == 0 else center - radius, 1.0 if successes == total else center + radius]


def mcnemar_exact(left_only: int, right_only: int) -> float:
    """Double the lower exact binomial tail, conditional on the discordant pairs."""
    if left_only < 0 or right_only < 0:
        raise ValueError("Discordant counts must be non-negative")
    discordant = left_only + right_only
    numerator = 2 * sum(comb(discordant, i) for i in range(min(left_only, right_only) + 1))
    return min(numerator, 2**discordant) / 2**discordant


def _observed_number(value, *, upper=None):
    return type(value) in (int, float) and isfinite(value) and 0 <= value and (upper is None or value <= upper)


def _percentiles(values):
    ordered = sorted(value for value in values if _observed_number(value))

    def at(proportion):
        if not ordered:
            return None
        rank = (len(ordered) - 1) * proportion
        low = int(rank)
        high = min(low + 1, len(ordered) - 1)
        return ordered[low] + (rank - low) * (ordered[high] - ordered[low])

    return {"n": len(ordered), "p50": at(0.50), "p95": at(0.95)}


def _score(rows, field, *, interval=False):
    values = [row[field] for row in rows if type(row.get(field)) is bool]
    success = sum(values)
    result = {"correct": success, "n": len(values), "proportion": success / len(values) if values else None}
    if interval:
        result["wilson95"] = wilson95(success, len(values))
    return result


def _observed_mean(rows, field):
    values = [row[field] for row in rows if _observed_number(row.get(field), upper=1)]
    return {"n": len(values), "mean": mean(values) if values else None}


def _rows_by_question(questions, cases):
    indexed = {question["question_id"]: {} for question in questions}
    if len(indexed) != len(questions):
        raise ValueError("Duplicate question ID in the frozen manifest")
    for case in cases:
        question_id = case["question_id"]
        if question_id not in indexed:
            raise ValueError(f"Question outside the frozen manifest: {question_id}")
        if "strategy" in case:
            predictions = {case["strategy"]: case.get("result", case)}
        else:
            predictions = case["results"]
        for arm, prediction in predictions.items():
            if arm not in STRATEGIES or arm in indexed[question_id]:
                raise ValueError(f"Invalid or duplicate strategy for {question_id}: {arm}")
            indexed[question_id][arm] = prediction
    return indexed


def _summarize(ids, by_question):
    arms = {}
    for strategy in STRATEGIES:
        selected = [by_question[qid][strategy] for qid in ids if strategy in by_question[qid]]
        observed = [row for row in selected if type(row.get("judge_correct")) is bool]
        route_tokens = [
            row["foreground_tokens"] for row in observed
            if row.get("foreground_token_source") == "provider"
            and type(row.get("foreground_tokens")) is int and row["foreground_tokens"] >= 0
        ]
        arm4 = [row["arm4_triggered"] for row in observed if type(row.get("arm4_triggered")) is bool]
        arms[strategy] = {
            "expected": len(ids),
            "evaluated": len(observed),
            "missing_ids": [qid for qid in ids if type(by_question[qid].get(strategy, {}).get("judge_correct")) is not bool],
            "judge": _score(observed, "judge_correct", interval=True),
            "rule": _score(observed, "rule_correct"),
            "recall": {field: _observed_mean(observed, field) for field in RECALL_METRICS},
            "foreground_tokens": {
                "n": len(route_tokens), "mean": mean(route_tokens) if route_tokens else None,
                "total": sum(route_tokens) if route_tokens else None,
            },
            "assembly_ms": _percentiles(row.get("assembly_ms") for row in observed),
            "ttft_ms": _percentiles(row.get("ttft_ms") for row in observed),
            "arm4_triggered": {"count": sum(arm4), "n": len(arm4)},
        }
    return {"expected_questions": len(ids), "strategies": arms}


def _pairs(ids, by_question):
    output = {}
    for left, right in combinations(STRATEGIES, 2):
        grids = {key: [] for key in ("both_correct", "left_only", "right_only", "both_incorrect")}
        for qid in ids:
            left_ok = by_question[qid].get(left, {}).get("judge_correct")
            right_ok = by_question[qid].get(right, {}).get("judge_correct")
            if type(left_ok) is not bool or type(right_ok) is not bool:
                continue
            if left_ok:
                cell = "both_correct" if right_ok else "left_only"
            else:
                cell = "right_only" if right_ok else "both_incorrect"
            grids[cell].append(qid)
        counts = {key: len(items) for key, items in grids.items()}
        paired = sum(counts.values())
        output[f"{left}_vs_{right}"] = {
            "left": left, "right": right, "eligible": len(ids), "paired": paired, **counts,
            "pair_accuracy_difference": (counts["left_only"] - counts["right_only"]) / paired if paired else None,
            "mcnemar_exact_two_sided_p": mcnemar_exact(counts["left_only"], counts["right_only"]) if paired else None,
            "question_ids_by_cell": grids,
        }
    return output


def _error_stage(question, row, review):
    """Use observed evidence stages as diagnosis, with room for adjudicated records."""
    if review is not None:
        bucket, reason = review["bucket"], review["reason"]
        if bucket not in ERROR_LABELS or not isinstance(reason, str) or not reason.strip():
            raise ValueError("An error override requires a known bucket and a documented reason")
        return bucket, reason

    gold = set(question.get("evidence_ids") or ())
    if not gold or row.get("unresolved_evidence_ids") or any(not TURN_ID.fullmatch(ref) for ref in gold):
        return "unresolved", "无完整可对照的官方证据标注"
    injection = row.get("injection_hit_rate")
    if not _observed_number(injection, upper=1):
        return "unresolved", "缺少最终注入指标"
    truncated = gold.intersection(row.get("truncated_source_ids") or ())
    if injection == 1 and not truncated:
        return "injected_answer_error", "标注原话全部进入上下文，冻结 Judge 判为错误"

    shortlist = row.get("post_rerank_shortlist") or ()
    ranked = set(row.get("pre_rerank_source_ids") or row.get("pre_rerank_source_ids_at_26") or ())
    ranked.update(row.get("injected_source_ids") or ())
    for candidate in shortlist:
        ranked.update(candidate[key] for key in ("source_id", "paired_source_id") if candidate.get(key))
    for key in ("primary_source_ids", "paired_source_ids", "top5_source_ids"):
        ranked.update(row.get(key) or ())
    if gold.issubset(ranked) or injection == 1:
        return "retrieved_not_injected", "已截断标注来源" if truncated else "部分或全部标注原话未进入上下文"
    if ranked or _observed_number(row.get("pre_rerank_recall_at_26"), upper=1):
        return "unretrieved", "可观测联合候选缺少部分或全部标注来源"
    return "unresolved", "缺少召回排名明细"


def _attribute_errors(questions, by_question, reviews):
    errors = []
    for question in questions:
        qid = question["question_id"]
        row = by_question[qid].get("memweave_v4", {})
        if row.get("judge_correct") is not False:
            continue
        bucket, reason = _error_stage(question, row, reviews.get(qid))
        errors.append({
            "question_id": qid, "corpus_id": question["corpus_id"], "category": question["category"],
            "previously_evaluated": question["previously_evaluated"], "bucket": bucket, "reason": reason,
            "manual_review": qid in reviews, "rule_judge_disagreement": row.get("rule_correct") is True,
            "question": question.get("question"),
            "reference_answer": "依冻结规则拒答" if question["category"] == 5 else question.get("answer"),
            "hypothesis": row.get("hypothesis"), "evidence_ids": question.get("evidence_ids", []),
            "injection_hit_rate": row.get("injection_hit_rate"),
            "pre_rerank_recall_at_26": row.get("pre_rerank_recall_at_26"),
            "truncated_source_ids": row.get("truncated_source_ids", []),
        })
    if set(reviews) - {row["question_id"] for row in errors}:
        raise ValueError("Manual error reviews must refer to judged MemWeave misses")
    counts = Counter(row["bucket"] for row in errors)
    return {
        "n_errors": len(errors),
        "by_category": {str(cat): sum(row["category"] == cat for row in errors) for cat in CATEGORIES},
        "buckets": {
            bucket: {"count": counts[bucket], "proportion": counts[bucket] / len(errors) if errors else None,
                     "representatives": [row["question_id"] for row in errors if row["bucket"] == bucket][:2]}
            for bucket in ERROR_LABELS
        },
        "rule_judge_disagreements": sum(row["rule_judge_disagreement"] for row in errors),
        "manual_reviews": sum(row["manual_review"] for row in errors),
        "cases": errors,
    }


def build_statistics(manifest: dict, cases: list[dict], *, error_overrides: dict | None = None) -> dict:
    """Produce coverage-aware summaries on the same frozen sample across strategies."""
    questions = manifest["questions"]
    if any(type(q["previously_evaluated"]) is not bool or q["category"] not in CATEGORIES for q in questions):
        raise ValueError("Invalid question category or historical-overlap flag")
    by_question = _rows_by_question(questions, cases)
    all_ids = list(by_question)
    novel_ids = [q["question_id"] for q in questions if not q["previously_evaluated"]]
    corpora = tuple(dict.fromkeys(q["corpus_id"] for q in questions))
    by_corpus_ids = {corpus: [q["question_id"] for q in questions if q["corpus_id"] == corpus] for corpus in corpora}
    by_category_ids = {str(cat): [q["question_id"] for q in questions if q["category"] == cat] for cat in CATEGORIES}
    complete_ids = [
        qid for qid, arms in by_question.items()
        if all(type(arms.get(strategy, {}).get("judge_correct")) is bool for strategy in STRATEGIES)
    ]
    all_rows = _summarize(all_ids, by_question)
    full_rows = [
        arms["full_context"] for arms in by_question.values()
        if type(arms.get("full_context", {}).get("judge_correct")) is bool
    ]
    return {
        "methods": {
            "analysis_unit": "same question, paired across strategies, nested in two fixed conversations",
            "judge_interval": "two-sided Wilson score 95%, unadjusted, question-level descriptive interval",
            "paired_test": "exact two-sided McNemar, double lower Binomial(n_discordant, 0.5) tail",
            "p_adjustment": "none; the three primary comparisons and novel subset are reported without multiplicity adjustment",
            "latency_quantiles": "linear interpolation on the observed question-indexed latency values",
            "missing_outcomes": "no imputation; matched statistics require an observed boolean Judge outcome for both arms",
            "token_scope": "vendor Chat usage for judged answers, including exact integer allocation of shared-context batches",
            "recall_scope": "macro-average over questions with annotated and measured recall",
        },
        "evidence_annotations": {
            "unannotated_abstentions": [q["question_id"] for q in questions if q["category"] == 5 and not q["evidence_ids"]],
            "unannotated_answerable": [q["question_id"] for q in questions if q["category"] != 5 and not q["evidence_ids"]],
            "unrecognized_turn_id_shapes": {
                q["question_id"]: [tag for tag in q["evidence_ids"] if not TURN_ID.fullmatch(tag)]
                for q in questions if any(not TURN_ID.fullmatch(tag) for tag in q["evidence_ids"])
            },
        },
        "completion": {
            "expected_questions": len(all_ids), "expected_predictions": len(all_ids) * len(STRATEGIES),
            "judged_predictions": sum(row["evaluated"] for row in all_rows["strategies"].values()),
            "all_four_judged_questions": len(complete_ids), "all_four_judged_question_ids": complete_ids,
            "novel_questions": len(novel_ids), "previously_evaluated_questions": len(all_ids) - len(novel_ids),
        },
        "all": all_rows,
        "new_only": _summarize(novel_ids, by_question),
        "by_corpus": {corpus: _summarize(ids, by_question) for corpus, ids in by_corpus_ids.items()},
        "by_category": {cat: _summarize(ids, by_question) for cat, ids in by_category_ids.items()},
        "common_complete": _summarize(complete_ids, by_question),
        "strategy_diagnostics": {
            "memweave_arm4": all_rows["strategies"]["memweave_v4"]["arm4_triggered"],
            "full_context": {
                "batches_with_judged_answers": len({row["shared_batch_id"] for row in full_rows if row.get("shared_batch_id")}),
                "single_fallbacks_judged": sum(row.get("full_context_fallback") is True for row in full_rows),
            },
        },
        "pairings": {
            "all": _pairs(all_ids, by_question),
            "new_only": _pairs(novel_ids, by_question),
            "by_corpus": {corpus: _pairs(ids, by_question) for corpus, ids in by_corpus_ids.items()},
            "by_category": {cat: _pairs(ids, by_question) for cat, ids in by_category_ids.items()},
        },
        "error_attribution": _attribute_errors(questions, by_question, error_overrides or {}),
    }


def _pct(value):
    return "—" if value is None else f"{value:.1%}"


def _fmt(value, digits=0):
    return "—" if value is None else f"{value:,.{digits}f}"


def _brief(value, width=160):
    text = " ".join(str(value or "—").split()).replace("|", r"\|").replace("`", "’")
    return text if len(text) <= width else text[:width - 1] + "…"


def _judge(row):
    score = row["judge"]
    if not score["n"]:
        return "— (0)"
    low, high = score["wilson95"]
    return f"{score['correct']}/{score['n']} ({_pct(score['proportion'])}, {_pct(low)}–{_pct(high)})"


def _rate(observed):
    return f"{_pct(observed['mean'])} ({observed['n']})" if observed["n"] else "—"


def _latency(observed):
    if not observed["n"]:
        return "—"
    return f"{_fmt(observed['p50'], 1)} / {_fmt(observed['p95'], 1)} ({observed['n']})"


def _metric_table(populations):
    table = [
        "| 样本 | 策略 | 完成 | Judge 正确率及 Wilson 95% CI | 规则正确 | 注入命中 (n) | Primary R@5 (n) | Paired R@5 (n) | 精排前 R@26 (n) | Chat 均题 / 总 Token (n) | 装配 P50/P95 ms (n) | TTFT P50/P95 ms (n) |",
        "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, population in populations:
        for strategy, row in population["strategies"].items():
            rule, recall, tokens = row["rule"], row["recall"], row["foreground_tokens"]
            scores = " | ".join(_rate(recall[field]) for field in RECALL_METRICS)
            usage = (f"{_fmt(tokens['mean'], 1)} / {_fmt(tokens['total'])} ({tokens['n']})"
                     if tokens["n"] else "—")
            ruled = f"{rule['correct']}/{rule['n']} ({_pct(rule['proportion'])})" if rule["n"] else "—"
            table.append(
                f"| {label} | {STRATEGY_LABELS[strategy]} | {row['evaluated']}/{row['expected']} | {_judge(row)} | "
                f"{ruled} | {scores} | {usage} | {_latency(row['assembly_ms'])} | {_latency(row['ttft_ms'])} |"
            )
    return table


def _paired_table(populations):
    table = [
        "| 样本 | 左策略 | 右策略 | 有效配对 | 双对 | 左独赢 | 右独赢 | 双错 | 左减右，百分点 | McNemar 精确双侧 p |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, population in populations:
        for row in population.values():
            difference = row["pair_accuracy_difference"]
            delta = "—" if difference is None else f"{100 * difference:+.1f}"
            p_value = row["mcnemar_exact_two_sided_p"]
            p = f"{p_value:.6g}" if p_value is not None and row["left"] == "memweave_v4" else "—"
            table.append(
                f"| {label} | {STRATEGY_LABELS[row['left']]} | {STRATEGY_LABELS[row['right']]} | "
                f"{row['paired']}/{row['eligible']} | {row['both_correct']} | {row['left_only']} | "
                f"{row['right_only']} | {row['both_incorrect']} | {delta} | {p} |"
            )
    return table


def _category_table(by_category):
    header = " | ".join(STRATEGY_LABELS.values())
    rows = [f"| 题型 | 冻结题数 | {header} |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for cat, population in by_category.items():
        scores = []
        for row in population["strategies"].values():
            judge = row["judge"]
            scores.append(f"{judge['correct']}/{judge['n']} ({_pct(judge['proportion'])})" if judge["n"] else "— (0)")
        rows.append(f"| Cat {cat} {CATEGORIES[int(cat)]} | {population['expected_questions']} | {' | '.join(scores)} |")
    return rows


def _focused_categories(by_category):
    table = ["| 题型 | 对 Naive-RAG | 对 Recent-Truncate | 对 Full-Context |", "| --- | --- | --- | --- |"]
    for cat in (1, 2, 5):
        measures = []
        for right in STRATEGIES[1:]:
            row = by_category[str(cat)][f"memweave_v4_vs_{right}"]
            measures.append(f"{row['left_only']}/{row['right_only']} (n={row['paired']})")
        table.append(f"| Cat {cat} {CATEGORIES[cat]} | {' | '.join(measures)} |")
    return table


def _error_report(errors):
    rows = [
        f"MemWeave 已判错 {errors['n_errors']} 题。按 Cat 1–5 分别为 "
        + "、".join(str(count) for count in errors["by_category"].values())
        + f"。规则与 Judge 有 {errors['rule_judge_disagreements']} 题冲突，人工核对证据后修订 {errors['manual_reviews']} 条归因。",
        "",
        "| 归因 | 题数 | 占全部判错 | 代表题 |",
        "| --- | ---: | ---: | --- |",
    ]
    by_id = {row["question_id"]: row for row in errors["cases"]}
    for bucket, scores in errors["buckets"].items():
        selected = "、".join(f"`{qid}`" for qid in scores["representatives"]) or "—"
        rows.append(f"| {ERROR_LABELS[bucket]} | {scores['count']} | {_pct(scores['proportion'])} | {selected} |")
    rows.extend((
        "",
        "归因使用标注证据的候选位置、注入和截断记录。完整注入后的失败可包含推理、算术、表述或判分问题。"
        "参考答案争议按人工复核标记。该标记只进入归因统计，准确率和配对检验沿用冻结 Judge。"
        "没有可核验证据的题，包括无证据标注的拒答题，保留在待核验行。",
    ))
    for scores in errors["buckets"].values():
        if scores["representatives"]:
            pick = by_id[scores["representatives"][0]]
            rows.extend(("", f"- `{pick['question_id']}` · {_brief(pick['reason'])}。"
                              f"题目「{_brief(pick['question'], 100)}」，模型「{_brief(pick['hypothesis'], 110)}」，"
                              f"参考「{_brief(pick['reference_answer'], 90)}」。"))
    return rows


def _billing_report(results):
    bill = results.get("bill") or results.get("billing") or {}
    routes = bill.get("routes") or {}
    labels = {"chat": "Chat", "consolidation": "整理", "judge": "Judge", "embedding": "Embedding", "rerank": "Rerank"}
    rows = ["| 路由 | 请求 | 有回执 | 实报 Token |", "| --- | ---: | ---: | ---: |"]
    for route, label in labels.items():
        entry = routes.get(route, {})
        rows.append(f"| {label} | {_fmt(entry.get('requests'))} | {_fmt(entry.get('reported_requests'))} | "
                    f"{_fmt(entry.get('reported_tokens'))} |")
    charged = results.get("deepseek_reported_tokens", bill.get("deepseek_reported_tokens"))
    if charged is None and all(routes.get(key, {}).get("reported_tokens") is not None for key in ("chat", "judge")):
        charged = sum(routes[key]["reported_tokens"] for key in ("chat", "judge"))
    limit = bill.get("limit", results.get("deepseek_limit", 700_000))
    exposure = bill.get("peak_reserved_exposure")
    rows.extend(("", f"DeepSeek Chat 和 Judge 实报合计 **{_fmt(charged)} / {_fmt(limit)} Token**。"
                      + (f" 发送前保守预留占用峰值为 {_fmt(exposure)} Token。" if exposure is not None else "")))
    chat = routes.get("chat", {}).get("reported_tokens")
    allocated = sum(
        strategy["foreground_tokens"]["total"] or 0
        for strategy in results["statistics"]["all"]["strategies"].values()
    )
    if chat is not None:
        rows.extend(("", f"已判分题分摊的 Chat Token 为 {_fmt(allocated)}。"
                         f"相对 Chat 实报总额的未分摊差值为 {_fmt(chat - allocated)}。"))
    held = bill.get("unresolved_dispatched_requests", [])
    if held:
        targets = "、".join(f"`{entry['target']}`（{entry['route']}）" for entry in held)
        held_tokens = sum(entry["reserve"] for entry in held if entry["route"] in {"chat", "judge"})
        rows.extend(("", f"{len(held)} 笔已发送请求的用量未获厂商确认，分别为 {targets}。"
                         f"其中 DeepSeek 按全额预留计 {_fmt(held_tokens)} Token。"
                         "这些请求在续跑时保留预算占用，同一请求不重发。"))
    stop = results.get("stop_reason") or bill.get("stop_reason")
    if stop:
        rows.extend(("", f"执行状态说明 · {_brief(stop, 250)}。"))
    if results.get("status") == "partial" and results.get("errors"):
        failure, *remaining = results["errors"]
        rows.extend(("", f"执行记录首项为 `{_brief(failure['strategy'])}/{_brief(failure['target'])}` · "
                         f"{_brief(failure['message'])}。"
                         + (f"其余 {len(remaining)} 项见逐题 JSON。" if remaining else "")))
    backfills = results.get("backfills", {})
    if backfills:
        rows.extend((
            "",
            f"新增原话向量构建 {_fmt(results.get('original_turn_embedding_requests'))} 次。"
            "图谱与时间区间回填在权威库临时副本完成。Embedding 账项来自问题查询。",
            "",
            "| 权威库临时副本 | 已完成整理任务 | 复用原话向量 | 历史整理 Token |",
            "| --- | ---: | ---: | ---: |",
        ))
        for corpus, entry in backfills.items():
            rows.append(f"| `{corpus}` | {_fmt(entry.get('completed_jobs'))} | {_fmt(entry.get('reused_turn_vectors'))} | "
                        f"{_fmt(entry.get('historical_consolidation_tokens'))} |")
    protection = results.get("protection") or results.get("protected_files_sha256") or {}
    if protection:
        historical = protection.get("historical", protection)
        matched = historical.get("matched")
        expected = historical.get("expected", historical.get("snapshot_count", historical.get("total")))
        digest = protection.get("snapshot_sha256", protection.get("manifest_sha256"))
        rows.extend(("", f"保护文件 SHA-256 匹配 **{_fmt(matched)}/{_fmt(expected)}**。"
                          + (f"保护清单摘要 `{digest}`。" if digest else "")))
        production = protection.get("production")
        if production:
            rows.append(f"`src/memweave/` 源码 SHA-256 匹配 **{_fmt(production['matched'])}/{_fmt(production['expected'])}**。")
        updates = protection.get("preexisting_document_updates", [])
        additions = protection.get("preexisting_document_additions", [])
        if updates or additions:
            rows.append(f"本轮起始基线记录了已有的 {len(updates)} 份文档更新和 {len(additions)} 份文档新增。"
                        "这些文件也纳入本轮起止核验。")
    return rows


def render_report(results: dict) -> str:
    """Render a complete or checkpointed report using measured data only."""
    manifest = results["manifest"]
    stats = results["statistics"]
    done = stats["completion"]
    overlapping, novel = done["previously_evaluated_questions"], done["novel_questions"]
    configuration = results.get("configuration") or {}
    rows = [
        "# MemWeave v4.4 · LoCoMo 100 题四策略评测", "",
        f"**已判分 {done['judged_predictions']}/{done['expected_predictions']} 个策略答案，"
        f"四策略齐备 {done['all_four_judged_questions']}/{done['expected_questions']} 题。** "
        f"样本包含 {novel} 道旧评测清单未覆盖的题与 {overlapping} 道重叠题。", "",
        f"每个对话固定抽取 50 道官方原题，种子 `{manifest['seed']}`。"
        "四种答题策略和冻结 Judge 3.2 使用 DeepSeek Flash，温度均为 `0.0`。"
        "MemWeave、Naive-RAG 和 Recent-Truncate 使用 4,096 上下文窗口。Full-Context 每批至多 10 题，共享完整原文，按题分摊 Chat 实报 Token。",
    ]
    if configuration.get("execution_order"):
        rows.extend(("", "执行分为五轮，每轮交错推进两份对话各十题，依次运行 Naive-RAG、Recent-Truncate、"
                         f"Full-Context 和 MemWeave。单题并发上限为 {configuration['parallel_questions']}。"))
    estimate = results.get("budget_estimate") or {}
    if estimate:
        by_strategy = estimate["strategy_chat_plus_judge_estimates"]
        details = "、".join(
            f"{STRATEGY_LABELS[strategy]} {_fmt(by_strategy[strategy])}" for strategy in STRATEGIES if strategy in by_strategy
        )
        rows.extend(("", f"运行前 Chat 与 Judge 合计估算 {_fmt(estimate['estimated_total'])} Token，"
                         f"其中 {details}。"))
        original = configuration.get("original_budget_limit")
        final = configuration.get("deepseek_limit")
        if original and final and original != final:
            rows.append(f"按用户追加授权，DeepSeek 硬上限由 {_fmt(original)} 调整为 {_fmt(final)} Token。")
    rows.extend((
        "",
        "| 对话 | Cat 1 | Cat 2 | Cat 3 | Cat 4 | Cat 5 | 历史重叠 | 未测 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ))
    for corpus, counts in manifest.get("corpora", {}).items():
        numbers = [str(counts["selected_by_category"].get(str(cat), counts["selected_by_category"].get(cat, 0)))
                   for cat in CATEGORIES]
        rows.append(f"| `{corpus}` | {' | '.join(numbers)} | "
                    f"{counts['previously_evaluated_count']} | {counts['new_count']} |")
    digest_note = f"冻结抽样清单正文 SHA-256 为 `{manifest['manifest_sha256']}`。"
    if file_digest := results.get("manifest_file_sha256"):
        digest_note += f" 清单文件 SHA-256 为 `{file_digest}`。"
    rows.extend(("", digest_note, "", "## 全量与分对话", ""))
    rows.extend(_metric_table([
        ("全量", stats["all"]), *[(f"`{key}`", value) for key, value in stats["by_corpus"].items()],
    ]))
    rows.extend((
        "",
        "表内括号 `n` 为对应指标的观测题数。证据指标对有可计算标注的题作宏平均，全文策略的 R@5 缺少排名定义。"
        "百分位对实测毫秒值作线性插值。共享全文批次的装配与首字延迟按题记录同一批次的值。",
    ))
    diagnostics = stats["strategy_diagnostics"]
    arm4 = diagnostics["memweave_arm4"]
    full = diagnostics["full_context"]
    rows.extend(("", f"MemWeave 记录到 Arm 4 时间区间触发 {arm4['count']}/{arm4['n']}。"
                     f" Full-Context 已判分答案来自 {full['batches_with_judged_answers']} 个共享批次，"
                     f"其中 {full['single_fallbacks_judged']} 题由单题补测完成。"
                     "补测题的表内延迟使用最终单题请求的观测值，原批次延迟与费用另有记录。"))
    annotations = stats["evidence_annotations"]
    if annotations["unannotated_answerable"] or annotations["unrecognized_turn_id_shapes"]:
        missing = "、".join(f"`{qid}`" for qid in annotations["unannotated_answerable"])
        unrecognized = "、".join(
            f"`{qid}` 的 `{' / '.join(ids)}`" for qid, ids in annotations["unrecognized_turn_id_shapes"].items()
        )
        rows.extend(("", f"冻结解析保留了原始标注。{missing or '—'} 无证据 ID。"
                         f"{unrecognized or '—'} 在原口径下无法匹配，仍计入召回分母。"
                         f"无正向证据的拒答题共有 {len(annotations['unannotated_abstentions'])} 道。"))
    rows.extend(("", "## 未测子集", ""))
    rows.extend(_metric_table([("未测", stats["new_only"])]))
    if 0 < done["all_four_judged_questions"] < done["expected_questions"]:
        rows.extend(("", "### 四策略共同完成题", ""))
        rows.extend(_metric_table([("同题交集", stats["common_complete"])]))
    rows.extend(("", "## 五类题型", ""))
    rows.extend(_category_table(stats["by_category"]))
    rows.extend(("", "多跳、时态与拒答的同题差异按 MemWeave 独赢／对照独赢列出。", ""))
    rows.extend(_focused_categories(stats["pairings"]["by_category"]))
    rows.extend(("", "## 配对胜负与显著性", ""))
    rows.extend(_paired_table([("全量", stats["pairings"]["all"]), ("未测", stats["pairings"]["new_only"])]))
    rows.extend((
        "",
        "配对分母为两策略都收到冻结 Judge 判定的同一道题。缺失判定保留为空。"
        "McNemar 按不一致对的较小二项尾概率乘二并封顶为 1，表中的 p 值未经多重比较调整。",
        "",
        "Wilson 区间和 McNemar 检验按题计算。题目嵌套在两份固定对话，类别配额也与总体分布不同。"
        "这些统计量描述本次分层样本，跨对话总体推断的独立语料数为两份。未测标签按指定的旧 20 题和旧 15 题清单定义。",
        "",
        "## MemWeave 错题归因",
        "",
    ))
    rows.extend(_error_report(stats["error_attribution"]))
    rows.extend(("", "## 分路由实报账单与保护核验", ""))
    rows.extend(_billing_report(results))
    rows.extend(("", "[冻结样本](v4_4_locomo100_manifest.json) · [逐题结果与统计](v4_4_locomo100_results.json)", ""))
    return "\n".join(rows)


def write_report(results: dict, path: Path) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(render_report(results), encoding="utf-8")
    temporary.replace(path)
