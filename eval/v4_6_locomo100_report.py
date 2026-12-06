"""Unified 100-question MemWeave v4.6 statistics and Markdown report."""

from __future__ import annotations

from pathlib import Path

from eval.v4_4_locomo100_stats import (
    CATEGORIES, _fmt, _judge, _latency, _observed_mean, _pct, _percentiles, _rate, _score, mcnemar_exact,
)
from eval.v4_5_locomo100_report import _accuracy, _escape, _tokens, _tools

TREATMENT = "memweave_v46"
V451 = "memweave_v451"
V45_ITER3 = "memweave_v45_iter3"
V44 = "memweave_v4"
ARMS = {
    TREATMENT: "MemWeave v4.6",
    V451: "MemWeave v4.5.1",
    V45_ITER3: "MemWeave v4.5-iter3",
    V44: "MemWeave v4.4",
    "naive_rag": "Naive-RAG",
    "recent_truncate": "Recent-Truncate",
    "full_context": "Full-Context",
}
METRICS = ("injection_hit_rate", "primary_recall_at_5", "pre_rerank_recall_at_26")
ROUTES = ("consolidation", "chat", "judge", "memory_embedding", "query_embedding", "rerank")


def _valid_single_evidence(ref: str) -> bool:
    return bool(ref.startswith("D") and ";" not in ref and ref.split(":")[-1].isdigit())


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
                "question_id": qid, "corpus_id": metadata[qid]["corpus_id"],
                "category": metadata[qid]["category"], "change": group,
                "evidence_ids": metadata[qid]["evidence_ids"],
                "baseline_injection": old.get("injection_hit_rate"),
                "treatment_injection": cur.get("injection_hit_rate"),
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
        evs = [ref for ref in metadata[qid]["evidence_ids"] if _valid_single_evidence(ref)]
        inj = set(row.get("injected_source_ids") or ())
        missing = [e for e in evs if e not in inj]
        out.append({
            "question_id": qid, "corpus_id": row["corpus_id"], "category": row["category"],
            "vs_v451": "回归" if v451_ok is True else "旧错" if v451_ok is False else "无旧判分",
            "missing_evidence": missing, "foreground_tokens": row.get("foreground_tokens"),
            "reference": row["answer"], "hypothesis": row["hypothesis"],
        })
    return out


def build_100_statistics(manifest: dict, cases: list[dict], v44: dict, v45_iter3: dict | None, v451: dict) -> dict:
    qs = manifest["questions"]
    metadata = {row["question_id"]: row for row in qs}
    arms = {name: {} for name in ARMS}
    for row in v44["cases"]:
        if row["strategy"] in arms:
            arms[row["strategy"]][row["question_id"]] = row
    if v45_iter3:
        for row in v45_iter3.get("cases", []):
            arms[V45_ITER3][row["question_id"]] = row
    for row in v451["cases"]:
        arms[V451][row["question_id"]] = row
    arms[TREATMENT] = {row["question_id"]: row for row in cases}

    all_100 = [row["question_id"] for row in qs]
    novel_86 = [row["question_id"] for row in qs if not row["previously_evaluated"]]
    answerable_80 = [row["question_id"] for row in qs if row["category"] != 5]
    cat5_20 = [row["question_id"] for row in qs if row["category"] == 5]
    conv26_50 = [row["question_id"] for row in qs if row["corpus_id"] == "conv-26"]
    conv41_50 = [row["question_id"] for row in qs if row["corpus_id"] == "conv-41"]
    common_75 = [
        row["question_id"] for row in qs
        if row["evidence_ids"] and arms[V44].get(row["question_id"], {}).get("injection_hit_rate") is not None
    ]
    common_26_37 = [qid for qid in common_75 if metadata[qid]["corpus_id"] == "conv-26"]
    common_41_38 = [qid for qid in common_75 if metadata[qid]["corpus_id"] == "conv-41"]

    pairs_100 = _pairs(all_100, arms)
    pairs_86 = _pairs(novel_86, arms)
    pairs_41 = _pairs(conv41_50, arms)
    return {
        "cohorts": {
            "all_100": all_100, "novel_86": novel_86, "common_75": common_75,
            "answerable_80": answerable_80, "cat5_20": cat5_20,
            "conv26_50": conv26_50, "conv41_50": conv41_50,
            "common_26_37": common_26_37, "common_41_38": common_41_38,
        },
        "summary": {
            "all_100": _arm_summary(all_100, arms, recall_ids=common_75),
            "novel_86": _arm_summary(novel_86, arms),
            "answerable_80": _arm_summary(answerable_80, arms, recall_ids=common_75),
            "cat5_20": _arm_summary(cat5_20, arms),
            "conv26_50": _arm_summary(conv26_50, arms, recall_ids=common_26_37),
            "conv41_50": _arm_summary(conv41_50, arms, recall_ids=common_41_38),
        },
        "paired": {"all_100": pairs_100, "novel_86": pairs_86, "conv41_50": pairs_41},
        "matched_cost": {
            name: _matched_cost(all_100, arms, name) for name in (V451, V44, "full_context")
        },
        "categories": _categories(metadata, all_100, arms),
        "tools": {
            TREATMENT: _tools(cases),
            V451: _tools(list(arms[V451].values())),
            V44: _tools(list(arms[V44].values())),
        },
        "changes_vs_v451": _changes(metadata, arms, pairs_100, V451),
        "changes_vs_v44": _changes(metadata, arms, pairs_100, V44),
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
        if not s["evaluated"]:
            continue
        r = s["recall"]
        ft = s["foreground_tokens"]
        tok = f"{_fmt(ft['mean'], 1)} / {ft['total']:,}" if ft["n"] else "—"
        rows.append([
            label, f"{s['evaluated']}/{s['expected']}", _judge(s),
            _rate(r["injection_hit_rate"]), _rate(r["primary_recall_at_5"]), _rate(r["pre_rerank_recall_at_26"]),
            tok, _latency(s["assembly_ms"]), _latency(s["ttft_ms"]),
        ])
    return rows


def write_100_report(result: dict, path: Path) -> None:
    stats = result["statistics"]
    audits = result["consolidation_audits"]
    bills = result["bills"]
    prot = result["protection"]

    lines = [
        "# MemWeave v4.6 · LoCoMo 100 题全量验证报告",
        "",
        f"状态：**{result['status']}**（在线判分 **{result['completed']}/{result['expected']}**）。"
        f"配置：`enable_episode_index=False`、`enable_query_expansion=False`、增强个人事实抽取（含同语种保持、英文句点分句与否定 `forget` 保护）+ `MERGE` 双轨整理（含非时序冲突原则）+ 在线检索/L3 紧凑序列化优化（`memory_pool=60`、`DENSE_MEMORY_RESERVE=4`、单源 `fact` 原话优先、`L3 900/740` 紧凑归档记忆、多点聚合门控）。"
        f"`conv-26` 为先导调优语料，`conv-41` 为全程未触碰的留出泛化验证语料。",
        "",
        "## 一、全量 100 题与未测 86 题核心对比",
        "",
        "### 1.1 全部 100 题（召回列按公共证据交集 75 题统计）",
        "",
    ]
    headers = ["策略", "完成", "Judge 及 Wilson 95% CI", "注入命中 (75)", "R@5 (75)", "精排前 R@26 (75)", "Chat 均题 / 总 Token", "装配 P50/P95 ms", "TTFT P50/P95 ms"]
    align = ["---", "---:", "---", "---:", "---:", "---:", "---:", "---:", "---:"]
    lines.extend(_table(headers, _summary_rows(stats["summary"]["all_100"]), align))

    lines.extend(["", "### 1.2 未测 86 题 / 分语料（`conv-26` 先导 50 题 vs `conv-41` 留出 50 题） / 可回答 80 题 / Cat 5 拒答 20 题", ""])
    sub_rows = []
    for label, gkey in (
        ("未测 86 题", "novel_86"),
        ("conv-26 先导 50 题", "conv26_50"),
        ("conv-41 留出 50 题", "conv41_50"),
        ("可回答 80 题", "answerable_80"),
        ("Cat 5 拒答 20 题", "cat5_20"),
    ):
        for akey, alabel in ARMS.items():
            s = stats["summary"][gkey][akey]
            if not s["evaluated"]:
                continue
            ft = s["foreground_tokens"]
            tok = f"{_fmt(ft['mean'], 1)} / {ft['total']:,}" if ft["n"] else "—"
            sub_rows.append([label, alabel, f"{s['evaluated']}/{s['expected']}", _judge(s), tok])
    lines.extend(_table(["口径", "策略", "完成", "Judge 及 Wilson 95% CI", "Chat 均题 / 总 Token"], sub_rows, ["---", "---", "---:", "---", "---:"]))

    lines.extend(["", "### 1.3 同题配对与 McNemar 精确双侧检验", ""])
    pair_rows = []
    for gname, gkey in (("全量 100 题", "all_100"), ("未测 86 题", "novel_86"), ("conv-41 留出 50 题", "conv41_50")):
        for comp in list(ARMS)[1:]:
            p = stats["paired"][gkey][comp]
            if not p["paired"]:
                continue
            diff = "—" if p["accuracy_difference"] is None else f"{p['accuracy_difference']*100:+.1f}pp"
            pair_rows.append([gname, ARMS[comp], f"{p['paired']}/{p['eligible']}", str(p["both_correct"]),
                              f"{p['fixed']}–{p['regressed']}", str(p["both_wrong"]), diff, _p_str(p["mcnemar_exact_two_sided_p"])])
    lines.extend(_table(["口径", "v4.6 对照", "配对", "双对", "胜–负", "双错", "净差", "McNemar p"],
                        pair_rows, ["---", "---", "---:", "---:", "---:", "---:", "---:", "---:"]))

    lines.extend(["", "### 1.4 同题 Chat 成本对比（100 题匹配）", ""])
    cost_rows = []
    for comp in (V451, V44, "full_context"):
        mc = stats["matched_cost"][comp]
        red = "—" if mc["reduction"] is None else f"{mc['reduction']*100:+.1f}%"
        cost_rows.append([ARMS[comp], str(mc["n"]), _fmt(mc["before"]["mean"], 1), _fmt(mc["after"]["mean"], 1), red])
    lines.extend(_table(["对照策略", "同题数", "对照均题 Token", "v4.6 均题 Token", "成本降幅"], cost_rows, ["---", "---:", "---:", "---:", "---:"]))

    lines.extend(["", "### 1.5 五类题型（全量 100 题）", ""])
    active_arms = [k for k in ARMS if stats["summary"]["all_100"][k]["evaluated"]]
    cat_rows = []
    for cid, entry in stats["categories"].items():
        cat_rows.append([f"Cat {cid} {entry['label']}", str(entry["count"]),
                         *(_accuracy(entry["arms"][k]) for k in active_arms)])
    lines.extend(_table(["题型", "题数", *(ARMS[k] for k in active_arms)], cat_rows, ["---", "---:", *("---:" for _ in active_arms)]))

    lines.extend(["", "## 二、双语料离线巩固与 MERGE 审计（零原话向量重建）", ""])
    aud_rows = []
    for cid in ("conv-26", "conv-41"):
        a = audits[cid]
        c = a["copy_report"]
        m = a["memories"]
        mg = a["merge_breakdown"]
        ex = a["extraction"]
        vec = a["raw_turn_vector_check"]
        aud_rows.append([
            cid,
            f"{c['copied_turns']} ({c['source_users']}+{c['source_assistants']}) / {c['copied_sessions']} sess",
            f"{a['jobs']['done']}/{c['source_users']} (fail={a['jobs']['failed']})",
            f"emb={a['raw_turn_embedding_requests']}, sha={vec['sha256_match']}, pts={vec['point_count_after']}",
            f"act={m['active']}(旧{m['old_active']}), zh={m.get('zh_active','?')}, sup={m['superseded']}(旧{m['old_superseded']})",
            f"MERGE={mg['persisted_merge']}/{mg['llm_selected_merge']} (multi={a['memory_sources_multi_source_count']})",
            f"raw={ex['raw_candidates']}, filt={ex['filtered_total']}",
        ])
    lines.extend(_table(["语料", "轮次 / 会话", "任务完成", "零重嵌核验", "记忆分布", "MERGE 持久化", "抽取漏斗"],
                        aud_rows, ["---", "---", "---", "---", "---", "---", "---"]))

    lines.extend(["", "## 三、相对 v4.5.1 的修复与回归明细（100 题）", ""])
    chg_rows = [
        [c["question_id"], c["corpus_id"], f"Cat {c['category']}", "修复" if c["change"] == "fixed" else "回归",
         "、".join(c["evidence_ids"]) or "—",
         f"{_pct(c['baseline_injection'])} → {_pct(c['treatment_injection'])}",
         _escape(c["treatment_answer"][:120])]
        for c in stats["changes_vs_v451"]
    ]
    if chg_rows:
        lines.extend(_table(["题号", "语料", "题型", "变化", "证据", "注入 v4.5.1→v4.6", "v4.6 回答摘录"],
                            chg_rows, ["---", "---", "---", "---", "---", "---:", "---"]))

    lines.extend(["", "## 四、剩余错题逐题清单（100 题）", ""])
    err_rows = [
        [e["question_id"], e["corpus_id"], f"Cat {e['category']}", e["vs_v451"],
         "、".join(e["missing_evidence"]) or "全部已注入", str(e["foreground_tokens"]),
         _escape(e["reference"][:50]), _escape(e["hypothesis"][:110])]
        for e in stats["errors"]
    ]
    if err_rows:
        lines.extend(_table(["题号", "语料", "题型", "相对 v4.5.1", "缺失证据", "Chat Token", "参考", "v4.6 回答摘录"],
                            err_rows, ["---", "---", "---", "---", "---", "---:", "---", "---"]))

    lines.extend(["", "## 五、分语料实报账单与保护资产核验", ""])
    for cid, b in bills.items():
        lines.append(
            f"- **{cid}**：DeepSeek 结算 **{b['settled_tokens']:,}** Token（巩固 {b['routes']['consolidation']['reported_tokens']:,}、"
            f"Chat {b['routes']['chat']['reported_tokens']:,}、Judge {b['routes']['judge']['reported_tokens']:,}；"
            f"未确认请求 **{len(b['unresolved_requests'])}**，剩余预算 {b['remaining_budget']:,} / {b['limit']:,}）。"
        )
    lines.append(
        f"- **保护资产 SHA-256（`conv-41` 阶段核验）**：初始基线 **{prot['legacy_matched']}/{prot['legacy_expected']}**，"
        f"完整历史清单 **{prot['all_matched']}/{prot['all_expected']}**（complete={prot['complete']}）。"
    )
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
