"""Compute structured conv-26 Phase 2a statistics (50/41/37/10) and render report."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from eval.v4_4_locomo100_stats import (
    CATEGORIES, _fmt, _judge, _latency, _observed_mean, _pct, _percentiles, _rate, _score, mcnemar_exact,
)
from eval.v4_5_locomo100_report import _accuracy, _escape, _tokens, _tools


TREATMENT = "memweave_v46_p2a"
V451 = "memweave_v451"
V44 = "memweave_v4"
ARMS = {
    TREATMENT: "MemWeave v4.6-Phase2a",
    V451: "MemWeave v4.5.1",
    V44: "MemWeave v4.4",
    "naive_rag": "Naive-RAG",
    "recent_truncate": "Recent-Truncate",
    "full_context": "Full-Context",
}
METRICS = ("injection_hit_rate", "primary_recall_at_5", "pre_rerank_recall_at_26")
ROUTES = ("consolidation", "chat", "judge", "memory_embedding", "query_embedding", "rerank")


def _valid_single_evidence(ref: str) -> bool:
    return bool(ref.startswith("D") and ";" not in ref and ref.split(":")[-1].isdigit())


def conv26_cohorts(manifest: dict, v44: dict) -> dict[str, list[str]]:
    qs = [row for row in manifest["questions"] if row["corpus_id"] == "conv-26"]
    all_50 = [row["question_id"] for row in qs]
    novel_41 = [row["question_id"] for row in qs if not row["previously_evaluated"]]
    cat5_10 = [row["question_id"] for row in qs if row["category"] == 5]
    answerable_40 = [row["question_id"] for row in qs if row["category"] != 5]
    v44_mw = {row["question_id"]: row for row in v44["cases"] if row["strategy"] == "memweave_v4" and row["corpus_id"] == "conv-26"}
    common_37 = [
        row["question_id"] for row in qs
        if row["evidence_ids"] and v44_mw.get(row["question_id"], {}).get("injection_hit_rate") is not None
    ]
    with_evidence_38 = [row["question_id"] for row in qs if row["evidence_ids"]]
    malformed = [
        {"question_id": row["question_id"], "evidence_ids": row["evidence_ids"]}
        for row in qs if any(not _valid_single_evidence(ref) for ref in row["evidence_ids"])
    ]
    return {
        "all_50": all_50,
        "novel_41": novel_41,
        "common_37": common_37,
        "with_evidence_38": with_evidence_38,
        "cat5_10": cat5_10,
        "answerable_40": answerable_40,
        "malformed_evidence": malformed,
    }


def _arm_summary(ids: list[str], arms: dict[str, dict[str, dict]], recall_ids: list[str] | None = None) -> dict:
    out = {}
    for name, rows in arms.items():
        judged = [rows[qid] for qid in ids if type(rows.get(qid, {}).get("judge_correct")) is bool]
        r_rows = [rows[qid] for qid in (recall_ids if recall_ids is not None else ids) if qid in rows]
        out[name] = {
            "expected": len(ids),
            "evaluated": len(judged),
            "judge": _score(judged, "judge_correct", interval=True),
            "rule": _score(judged, "rule_correct"),
            "recall": {metric: _observed_mean(r_rows, metric) for metric in METRICS},
            "foreground_tokens": _tokens([
                row["foreground_tokens"] for row in judged if row.get("foreground_token_source") == "provider"
            ]),
            "assembly_ms": _percentiles(row.get("assembly_ms") for row in judged),
            "ttft_ms": _percentiles(row.get("ttft_ms") for row in judged),
        }
    return out


def _pairs(ids: list[str], arms: dict[str, dict[str, dict]]) -> dict:
    result = {}
    treatment = arms[TREATMENT]
    for name in list(ARMS)[1:]:
        cells = {"both_correct": [], "fixed": [], "regressed": [], "both_wrong": []}
        for qid in ids:
            a = treatment.get(qid, {}).get("judge_correct")
            b = arms[name].get(qid, {}).get("judge_correct")
            if type(a) is not bool or type(b) is not bool:
                continue
            cell = {(True, True): "both_correct", (True, False): "fixed",
                    (False, True): "regressed", (False, False): "both_wrong"}[a, b]
            cells[cell].append(qid)
        totals = {k: len(v) for k, v in cells.items()}
        n = sum(totals.values())
        result[name] = {
            "eligible": len(ids), "paired": n, **totals, "question_ids_by_cell": cells,
            "accuracy_difference": (totals["fixed"] - totals["regressed"]) / n if n else None,
            "mcnemar_exact_two_sided_p": mcnemar_exact(totals["fixed"], totals["regressed"]) if n else None,
        }
    return result


def _matched_cost(ids: list[str], arms: dict[str, dict[str, dict]], comparator: str) -> dict:
    t, r = arms[TREATMENT], arms[comparator]
    matched = [
        qid for qid in ids
        if all(rows.get(qid, {}).get("foreground_token_source") == "provider"
               and type(rows[qid].get("judge_correct")) is bool for rows in (t, r))
    ]
    after = _tokens([t[qid]["foreground_tokens"] for qid in matched])
    before = _tokens([r[qid]["foreground_tokens"] for qid in matched])
    return {
        "n": len(matched), "before": before, "after": after,
        "reduction": 1 - after["mean"] / before["mean"] if before["mean"] else None,
    }


def _changes(metadata: dict, arms: dict, pairs: dict, comparator: str) -> list[dict]:
    changed = []
    for group in ("fixed", "regressed"):
        for qid in pairs[comparator]["question_ids_by_cell"][group]:
            old, cur = arms[comparator][qid], arms[TREATMENT][qid]
            changed.append({
                "question_id": qid, "category": metadata[qid]["category"], "change": group,
                "evidence_ids": metadata[qid]["evidence_ids"],
                "baseline_injection": old.get("injection_hit_rate"),
                "treatment_injection": cur.get("injection_hit_rate"),
                "baseline_answer": old.get("hypothesis", ""),
                "treatment_answer": cur.get("hypothesis", ""),
            })
    return changed


def _categories(metadata: dict, ids: list[str], arms: dict) -> dict:
    out = {}
    for cat in sorted(CATEGORIES):
        qids = [qid for qid in ids if metadata[qid]["category"] == cat]
        out[str(cat)] = {
            "label": CATEGORIES[cat], "count": len(qids),
            "arms": {
                name: _score([rows[qid] for qid in qids if type(rows.get(qid, {}).get("judge_correct")) is bool], "judge_correct")
                for name, rows in arms.items()
            },
        }
    return out


def _errors(metadata: dict, cases: list[dict], arms: dict) -> list[dict]:
    out = []
    for row in cases:
        if row.get("judge_correct") is not False:
            continue
        qid = row["question_id"]
        v451_ok = arms[V451].get(qid, {}).get("judge_correct")
        v44_ok = arms[V44].get(qid, {}).get("judge_correct")
        evs = [ref for ref in metadata[qid]["evidence_ids"] if _valid_single_evidence(ref)]
        inj = set(row.get("injected_source_ids") or ())
        missing = [e for e in evs if e not in inj]
        out.append({
            "question_id": qid, "category": row["category"],
            "vs_v451": "回归" if v451_ok is True else "旧错" if v451_ok is False else "无旧判分",
            "vs_v44": "回归" if v44_ok is True else "旧错" if v44_ok is False else "无旧判分",
            "evidence_ids": metadata[qid]["evidence_ids"],
            "missing_evidence": missing,
            "injection_hit_rate": row.get("injection_hit_rate"),
            "foreground_tokens": row.get("foreground_tokens"),
            "tool_calls": row.get("tool_calls", []),
            "direct_answer_reason": row.get("direct_answer_reason"),
            "reference": row["answer"],
            "hypothesis": row["hypothesis"],
        })
    return out


def build_statistics(manifest: dict, cases: list[dict], v44: dict, v451: dict) -> dict:
    metadata = {row["question_id"]: row for row in manifest["questions"] if row["corpus_id"] == "conv-26"}
    cohorts = conv26_cohorts(manifest, v44)
    arms = {name: {} for name in ARMS}
    for row in v44["cases"]:
        if row["corpus_id"] == "conv-26" and row["strategy"] in arms:
            arms[row["strategy"]][row["question_id"]] = row
    for row in v451["cases"]:
        if row["corpus_id"] == "conv-26":
            arms[V451][row["question_id"]] = row
    arms[TREATMENT] = {row["question_id"]: row for row in cases}

    all_50, novel_41, common_37, cat5_10, answerable_40 = (
        cohorts["all_50"], cohorts["novel_41"], cohorts["common_37"], cohorts["cat5_10"], cohorts["answerable_40"],
    )
    pairs_50 = _pairs(all_50, arms)
    pairs_41 = _pairs(novel_41, arms)
    pairs_40 = _pairs(answerable_40, arms)
    return {
        "cohorts": cohorts,
        "summary": {
            "all_50": _arm_summary(all_50, arms, recall_ids=common_37),
            "novel_41": _arm_summary(novel_41, arms),
            "common_37": _arm_summary(common_37, arms, recall_ids=common_37),
            "answerable_40": _arm_summary(answerable_40, arms, recall_ids=common_37),
            "cat5_10": _arm_summary(cat5_10, arms),
        },
        "paired": {"all_50": pairs_50, "novel_41": pairs_41, "answerable_40": pairs_40},
        "matched_cost": {
            name: _matched_cost(all_50, arms, name) for name in (V451, V44, "full_context")
        },
        "categories": _categories(metadata, all_50, arms),
        "tools": {
            TREATMENT: _tools(cases),
            V451: _tools(list(arms[V451].values())),
            V44: _tools(list(arms[V44].values())),
        },
        "changes_vs_v451": _changes(metadata, arms, pairs_50, V451),
        "changes_vs_v44": _changes(metadata, arms, pairs_50, V44),
        "errors": _errors(metadata, cases, arms),
    }


def _table(headers: list[str], rows: list[list[str]], align: list[str]) -> list[str]:
    return [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(align) + " |",
        *("| " + " | ".join(row) + " |" for row in rows),
    ]


def _p_str(val: float | None) -> str:
    return "—" if val is None else f"{val:.6g}"


def _summary_rows(stats_group: dict) -> list[list[str]]:
    rows = []
    for key, label in ARMS.items():
        s = stats_group[key]
        r = s["recall"]
        ft = s["foreground_tokens"]
        tok = f"{_fmt(ft['mean'], 1)} / {ft['total']:,}" if ft["n"] else "—"
        rows.append([
            label, f"{s['evaluated']}/{s['expected']}", _judge(s),
            _rate(r["injection_hit_rate"]), _rate(r["primary_recall_at_5"]), _rate(r["pre_rerank_recall_at_26"]),
            tok, _latency(s["assembly_ms"]), _latency(s["ttft_ms"]),
        ])
    return rows


def write_report(result: dict, path: Path) -> None:
    stats = result["statistics"]
    audit = result["consolidation_audit"]
    gates = result["gates"]
    bill = result["bill"]
    prot = result["protection"]
    lines = [
        "# MemWeave v4.6 Phase 2a · `conv-26` 单对话先导验证报告",
        "",
        f"状态：**{result['status']}**（在线判分 **{result['completed']}/{result['expected']}**）。"
        f"配置：`enable_episode_index=False`、`enable_query_expansion=False`、增强个人事实抽取（4 类通用范围 + 递归 `_value_in`）+ `MERGE` 双轨整理（含非时序冲突原则）。"
        f"本阶段仅验证 `conv-26`，未触碰 `conv-41`。",
        "",
        "## 一、三层结构化门禁",
        "",
    ]
    gate_rows = []
    for tier, items in gates.items():
        for name, detail in items.items():
            ok = detail if isinstance(detail, bool) else detail.get("passed")
            obs = "" if isinstance(detail, bool) else str(detail.get("observed", ""))
            gate_rows.append([tier, f"`{name}`", "通过" if ok else "未通过", obs])
    lines.extend(_table(["层级", "检查项", "结论", "观测值"], gate_rows, ["---", "---", "---", "---"]))

    lines.extend([
        "",
        "## 二、`conv-26` 新库数据完整性与抽取／MERGE 审计（步骤 1）",
        "",
    ])
    c = audit["copy_report"]
    m = audit["memories"]
    mg = audit["merge_breakdown"]
    ex = audit["extraction"]
    vec = audit["raw_turn_vector_check"]
    audit_rows = [
        ["原始轮次（总 / 有内容源轮 / 空配对轮）", f"{c['copied_turns']}（{c['source_users']} + {c['source_assistants']}），原样一致"],
        ["会话数 / 整理任务完成", f"{c['copied_sessions']} 个 session / {audit['jobs']['done']}/419 done（pending={audit['jobs']['pending']}, running={audit['jobs']['running']}, failed={audit['jobs']['failed']}）"],
        ["原话向量零重建核验", f"raw_turn_embedding_requests={audit['raw_turn_embedding_requests']}, upsert_turns={audit['raw_turn_upsert_calls']}, 点数={vec['point_count_after']}/{vec['point_count_before']}, SHA-256 一致={vec['sha256_match']}"],
        ["新库记忆分布（旧库对比）", f"active={m['active']} (旧 {m['old_active']}), superseded={m['superseded']} (旧 {m['old_superseded']}), archived={m['archived']}"],
        ["动作分布（audit_actions）", ", ".join(f"{k}={v}" for k, v in sorted(audit["audit_actions"].items()))],
        ["MERGE 细分", f"LLM选MERGE={mg['llm_selected_merge']}, 持久化MERGE={mg['persisted_merge']}, 降级UPDATE={mg['downgraded_to_update']}, 降级NOOP={mg['downgraded_to_noop']}"],
        ["多来源溯源与屏蔽原话", f"multi_source记忆={audit['memory_sources_multi_source_count']}, 活跃来源原话={audit['active_source_turn_count']}, inactive_superseded_guard屏蔽={audit['inactive_superseded_turn_count']} (旧库 {audit['old_inactive_superseded_turn_count']})"],
        ["抽取漏斗", f"原始候选={ex['raw_candidates']}, 通过quote={ex['passed_quote']}, 过滤={ex['filtered_total']} ({ex['filter_reasons']}), 均值/P95候选={_fmt(ex['candidates_per_turn_mean'])}/{_fmt(ex['candidates_per_turn_p95'])}"],
        ["新 memory Embedding 单独计费", f"{bill['routes']['memory_embedding']['requests']} 笔 / {bill['routes']['memory_embedding']['reported_tokens']:,} Token"],
    ]
    lines.extend(_table(["审计项", "实测结果"], audit_rows, ["---", "---"]))

    lines.extend(["", "### 重点历史缺失／覆写来源在新库中的覆盖核查", ""])
    cov_rows = [
        [sid, "是" if info["has_active_memory"] else "否",
         "是" if info["in_inactive_guard"] else "否",
         str(info["active_memory_count"]),
         _escape((info["sample_contents"][0] if info["sample_contents"] else "—")[:120])]
        for sid, info in audit["tracked_sources"].items()
    ]
    lines.extend(_table(["来源 ID", "有活跃记忆", "被屏蔽", "活跃数", "示例记忆内容"], cov_rows, ["---", "---", "---", "---:", "---"]))

    lines.extend([
        "",
        "## 三、四组口径核心对比（50 / 41 / 37 / 10）",
        "",
        "说明：全部 50 题用于 Judge、成本与延迟；未测 41 题用于泛化对照；公共证据交集 37 题用于严格同口径召回指标（50 题中有 38 题含证据字段，其中 `conv-26:37` 为异常复合标注 `D8:6; D9:17`）；10 道 Cat 5 拒答题单独汇报，不与 40 道可回答题混解释抽取收益。50 题样本下 Wilson 区间与 McNemar `p` 仅作统计描述。",
        "",
        "### 3.1 全部 50 题（召回列按公共证据交集 37 题统计）",
        "",
    ])
    headers = ["策略", "完成", "Judge 及 Wilson 95% CI", "注入命中 (37)", "R@5 (37)", "精排前 R@26 (37)", "Chat 均题 / 总 Token", "装配 P50/P95 ms", "TTFT P50/P95 ms"]
    align = ["---", "---:", "---", "---:", "---:", "---:", "---:", "---:", "---:"]
    lines.extend(_table(headers, _summary_rows(stats["summary"]["all_50"]), align))

    lines.extend(["", "### 3.2 未测 41 题 / 可回答 40 题 / Cat 5 拒答 10 题", ""])
    sub_rows = []
    for label, gkey in (("未测 41 题", "novel_41"), ("可回答 40 题", "answerable_40"), ("Cat 5 拒答 10 题", "cat5_10")):
        for akey, alabel in ARMS.items():
            s = stats["summary"][gkey][akey]
            ft = s["foreground_tokens"]
            tok = f"{_fmt(ft['mean'], 1)} / {ft['total']:,}" if ft["n"] else "—"
            sub_rows.append([label, alabel, f"{s['evaluated']}/{s['expected']}", _judge(s), tok])
    lines.extend(_table(["口径", "策略", "完成", "Judge 及 Wilson 95% CI", "Chat 均题 / 总 Token"], sub_rows, ["---", "---", "---:", "---", "---:"]))

    lines.extend(["", "### 3.3 同题配对与 McNemar 精确双侧检验（描述性统计）", ""])
    pair_rows = []
    for gname, gkey in (("全部 50 题", "all_50"), ("未测 41 题", "novel_41"), ("可回答 40 题", "answerable_40")):
        for comp in list(ARMS)[1:]:
            p = stats["paired"][gkey][comp]
            diff = "—" if p["accuracy_difference"] is None else f"{p['accuracy_difference']*100:+.1f}pp"
            pair_rows.append([gname, ARMS[comp], f"{p['paired']}/{p['eligible']}", str(p["both_correct"]),
                              f"{p['fixed']}–{p['regressed']}", str(p["both_wrong"]), diff, _p_str(p["mcnemar_exact_two_sided_p"])])
    lines.extend(_table(["口径", "v4.6-Phase2a 对照", "配对", "双对", "胜–负", "双错", "净差", "McNemar p"],
                        pair_rows, ["---", "---", "---:", "---:", "---:", "---:", "---:", "---:"]))

    lines.extend(["", "### 3.4 五类题型（`conv-26` 50 题）", ""])
    cat_rows = []
    for cid, entry in stats["categories"].items():
        cat_rows.append([f"Cat {cid} {entry['label']}", str(entry["count"]),
                         *(_accuracy(entry["arms"][k]) for k in ARMS)])
    lines.extend(_table(["题型", "题数", *ARMS.values()], cat_rows, ["---", "---:", *("---:" for _ in ARMS)]))

    lines.extend(["", "### 3.5 相对 v4.5.1 的修复与回归明细", ""])
    chg_rows = [
        [c["question_id"], f"Cat {c['category']}", "修复" if c["change"] == "fixed" else "回归",
         "、".join(c["evidence_ids"]) or "—",
         f"{_pct(c['baseline_injection'])} → {_pct(c['treatment_injection'])}",
         _escape(c["treatment_answer"][:140])]
        for c in stats["changes_vs_v451"]
    ]
    if chg_rows:
        lines.extend(_table(["题号", "题型", "变化", "证据", "注入 v4.5.1→v4.6", "v4.6 回答摘录"], chg_rows, ["---", "---", "---", "---", "---:", "---"]))
    else:
        lines.append("相对 v4.5.1 无变化题。")

    lines.extend(["", "### 3.6 `conv-26` 剩余错题逐题归因", ""])
    err_rows = [
        [e["question_id"], f"Cat {e['category']}", e["vs_v451"], "、".join(e["missing_evidence"]) or "全部已注入",
         str(e["foreground_tokens"]), _escape(e["reference"][:60]), _escape(e["hypothesis"][:140])]
        for e in stats["errors"]
    ]
    if err_rows:
        lines.extend(_table(["题号", "题型", "相对 v4.5.1", "缺失证据", "Chat Token", "参考", "v4.6 回答摘录"],
                            err_rows, ["---", "---", "---", "---", "---:", "---", "---"]))
    else:
        lines.append("无错题。")

    lines.extend(["", "## 四、分路由实报账单与保护资产核验", ""])
    bill_rows = [
        [route, str(bill["routes"][route]["requests"]), str(bill["routes"][route]["reported_requests"]),
         f"{bill['routes'][route]['reported_tokens']:,}"]
        for route in ROUTES
    ]
    lines.extend(_table(["路由", "请求数", "有回执", "实报 Token"], bill_rows, ["---", "---:", "---:", "---:"]))
    lines.extend([
        "",
        f"- DeepSeek 累计结算 `settled_tokens`：**{bill['settled_tokens']:,}**；"
        f"已占/未结算预留 `reserved_tokens`：**{bill['reserved_tokens']:,}**；"
        f"未确认请求 `unresolved_requests`：**{len(bill['unresolved_requests'])}**；"
        f"剩余预算：**{bill['remaining_budget']:,} / {bill['limit']:,}**；峰值预留：**{bill['peak_reserved_exposure']:,}**。",
        f"- 保护资产 SHA-256：初始基线 **{prot['legacy_matched']}/{prot['legacy_expected']}**，完整历史清单 **{prot['all_matched']}/{prot['all_expected']}**（complete={prot['complete']}）。",
        "",
    ])
    path.write_text("\n".join(lines), encoding="utf-8")
