"""Unified 100-question MemWeave v4.7 Phase 1 statistics and Markdown report."""

from __future__ import annotations

from pathlib import Path

from eval.v4_4_locomo100_stats import (
    CATEGORIES,
    _fmt,
    _judge,
    _latency,
    _observed_mean,
    _pct,
    _percentiles,
    _rate,
    _score,
    mcnemar_exact,
)
from eval.v4_5_locomo100_report import _accuracy, _escape, _tokens, _tools

TREATMENT = "memweave_v47"
V46 = "memweave_v46"
V451 = "memweave_v451"
V44 = "memweave_v4"
ARMS = {
    TREATMENT: "MemWeave v4.7",
    V46: "MemWeave v4.6",
    V451: "MemWeave v4.5.1",
    V44: "MemWeave v4.4",
    "naive_rag": "Naive-RAG",
    "recent_truncate": "Recent-Truncate",
    "full_context": "Full-Context",
}
METRICS = ("injection_hit_rate", "primary_recall_at_5", "pre_rerank_recall_at_26")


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
            cell = {
                (True, True): "both_correct",
                (True, False): "fixed",
                (False, True): "regressed",
                (False, False): "both_wrong",
            }[a, b]
            cells[cell].append(qid)
        totals = {k: len(v) for k, v in cells.items()}
        n = sum(totals.values())
        result[name] = {
            "eligible": len(ids),
            "paired": n,
            **totals,
            "question_ids_by_cell": cells,
            "accuracy_difference": (totals["fixed"] - totals["regressed"]) / n if n else None,
            "mcnemar_exact_two_sided_p": mcnemar_exact(totals["fixed"], totals["regressed"]) if n else None,
        }
    return result


def _matched_cost(ids: list[str], arms: dict[str, dict[str, dict]], comparator: str) -> dict:
    t, r = arms[TREATMENT], arms[comparator]
    matched = [
        qid for qid in ids
        if all(
            rows.get(qid, {}).get("foreground_token_source") == "provider"
            and type(rows[qid].get("judge_correct")) is bool
            for rows in (t, r)
        )
    ]
    after = _tokens([t[qid]["foreground_tokens"] for qid in matched])
    before = _tokens([r[qid]["foreground_tokens"] for qid in matched])
    return {
        "n": len(matched),
        "before": before,
        "after": after,
        "reduction": 1 - after["mean"] / before["mean"] if before["mean"] else None,
    }


def _changes(metadata: dict, arms: dict, pairs: dict, comparator: str) -> list[dict]:
    changed = []
    for group in ("fixed", "regressed"):
        for qid in pairs[comparator]["question_ids_by_cell"][group]:
            old, cur = arms[comparator][qid], arms[TREATMENT][qid]
            changed.append({
                "question_id": qid,
                "corpus_id": metadata[qid]["corpus_id"],
                "category": metadata[qid]["category"],
                "change": group,
                "evidence_ids": metadata[qid]["evidence_ids"],
                "dossier_entities": cur.get("dossier_entities", []),
                "baseline_tokens": old.get("foreground_tokens"),
                "treatment_tokens": cur.get("foreground_tokens"),
                "treatment_answer": cur.get("hypothesis", ""),
            })
    return changed


def _categories(metadata: dict, ids: list[str], arms: dict) -> dict:
    out = {}
    for cat in sorted(CATEGORIES):
        qids = [qid for qid in ids if metadata[qid]["category"] == cat]
        out[str(cat)] = {
            "label": CATEGORIES[cat],
            "count": len(qids),
            "arms": {
                name: _score(
                    [rows[qid] for qid in qids if type(rows.get(qid, {}).get("judge_correct")) is bool],
                    "judge_correct",
                )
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
        v46_ok = arms[V46].get(qid, {}).get("judge_correct")
        evs = [ref for ref in metadata[qid]["evidence_ids"] if _valid_single_evidence(ref)]
        inj = set(row.get("injected_source_ids") or ())
        missing = [e for e in evs if e not in inj]
        out.append({
            "question_id": qid,
            "corpus_id": row["corpus_id"],
            "category": row["category"],
            "vs_v46": "回归" if v46_ok is True else "旧错" if v46_ok is False else "无旧判分",
            "dossier_entities": row.get("dossier_entities", []),
            "missing_evidence": missing,
            "foreground_tokens": row.get("foreground_tokens"),
            "reference": row["answer"],
            "hypothesis": row["hypothesis"],
        })
    return out


def _dossier_telemetry(cases: list[dict]) -> dict:
    triggered = [row for row in cases if row.get("dossier_entities")]
    by_cat: dict[str, int] = {}
    for row in triggered:
        key = str(row["category"])
        by_cat[key] = by_cat.get(key, 0) + 1
    dossier_tokens = [row.get("dossier_tokens", 0) for row in triggered]
    return {
        "triggered_questions": len(triggered),
        "total_questions": len(cases),
        "trigger_rate": len(triggered) / len(cases) if cases else 0.0,
        "by_category": by_cat,
        "mean_dossier_tokens_when_triggered": sum(dossier_tokens) / len(dossier_tokens) if dossier_tokens else 0.0,
        "max_dossier_tokens": max(dossier_tokens) if dossier_tokens else 0,
        "stale_purged_count": sum(row.get("dossier_stale_purged", 0) for row in cases),
    }


def build_v47_statistics(manifest: dict, cases: list[dict], v46: dict, v451: dict, v44: dict) -> dict:
    qs = manifest["questions"]
    metadata = {row["question_id"]: row for row in qs}
    arms = {name: {} for name in ARMS}
    for row in v44["cases"]:
        if row["strategy"] in arms:
            arms[row["strategy"]][row["question_id"]] = row
    for row in v451["cases"]:
        arms[V451][row["question_id"]] = row
    for row in v46["cases"]:
        arms[V46][row["question_id"]] = row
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
    pairs_26 = _pairs(conv26_50, arms)
    pairs_41 = _pairs(conv41_50, arms)
    return {
        "cohorts": {
            "all_100": all_100,
            "novel_86": novel_86,
            "common_75": common_75,
            "answerable_80": answerable_80,
            "cat5_20": cat5_20,
            "conv26_50": conv26_50,
            "conv41_50": conv41_50,
            "common_26_37": common_26_37,
            "common_41_38": common_41_38,
        },
        "summary": {
            "all_100": _arm_summary(all_100, arms, recall_ids=common_75),
            "novel_86": _arm_summary(novel_86, arms),
            "answerable_80": _arm_summary(answerable_80, arms, recall_ids=common_75),
            "cat5_20": _arm_summary(cat5_20, arms),
            "conv26_50": _arm_summary(conv26_50, arms, recall_ids=common_26_37),
            "conv41_50": _arm_summary(conv41_50, arms, recall_ids=common_41_38),
        },
        "paired": {"all_100": pairs_100, "novel_86": pairs_86, "conv26_50": pairs_26, "conv41_50": pairs_41},
        "matched_cost": {name: _matched_cost(all_100, arms, name) for name in (V46, V451, V44, "full_context")},
        "categories": _categories(metadata, all_100, arms),
        "dossier_telemetry": _dossier_telemetry(cases),
        "tools": {
            TREATMENT: _tools(cases),
            V46: _tools(list(arms[V46].values())),
            V451: _tools(list(arms[V451].values())),
        },
        "changes_vs_v46": _changes(metadata, arms, pairs_100, V46),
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
            label,
            f"{s['evaluated']}/{s['expected']}",
            _judge(s),
            _rate(r["injection_hit_rate"]),
            _rate(r["primary_recall_at_5"]),
            _rate(r["pre_rerank_recall_at_26"]),
            tok,
            _latency(s["assembly_ms"]),
            _latency(s["ttft_ms"]),
        ])
    return rows


def write_v47_report(result: dict, path: Path) -> None:
    stats = result["statistics"]
    audits = result["dossier_audits"]
    bill = result["bill"]
    prot = result["protection"]
    gates = result["gates"]
    dt = stats["dossier_telemetry"]

    lines = [
        "# MemWeave v4.7 Phase 1 · Grounded Entity Dossiers LoCoMo-100 全量验证报告",
        "",
        f"状态：**{result['status']}**（在线判分 **{result['completed']}/{result['expected']}**）。"
        f"配置：复用 v4.6 权威库（零原话重嵌、零原子记忆重跑），增量构建 Grounded Entity Dossiers"
        f"（单份上限 `<= 180 Token`，在线条件注入上限单份 `200 Token` / 双人对比 `260 Token`，"
        f"`enable_entity_dossiers=True`，`enable_entity_graph=True`，`enable_temporal_index=True`，"
        f"`enable_episode_index=False`，`enable_query_expansion=False`）。",
        "",
        "## 一、验收门禁汇总",
        "",
    ]
    gate_rows = [[k, "PASS" if v else "FAIL"] for k, v in gates["checks"].items()]
    lines.extend(_table(["门禁项", "结果"], gate_rows, ["---", "---"]))
    lines.append(f"\n总门禁判定：**{'全部通过 (PASSED)' if gates['passed'] else '未全部通过 (FAILED)'}**。")

    lines.extend(["", "## 二、全量 100 题与分口径核心对比", "", "### 2.1 全部 100 题（召回列按公共证据交集 75 题统计）", ""])
    headers = [
        "策略", "完成", "Judge 及 Wilson 95% CI", "注入命中 (75)", "R@5 (75)", "精排前 R@26 (75)",
        "Chat 均题 / 总 Token", "装配 P50/P95 ms", "TTFT P50/P95 ms",
    ]
    align = ["---", "---:", "---", "---:", "---:", "---:", "---:", "---:", "---:"]
    lines.extend(_table(headers, _summary_rows(stats["summary"]["all_100"]), align))

    lines.extend(["", "### 2.2 未测 86 题 / 分语料（`conv-26` vs `conv-41` 留出） / 可回答 79 题 / Cat 5 拒答 21 题", ""])
    sub_rows = []
    for label, gkey in (
        ("未测 86 题", "novel_86"),
        ("conv-26 先导 50 题", "conv26_50"),
        ("conv-41 留出 50 题", "conv41_50"),
        ("可回答 79 题", "answerable_80"),
        ("Cat 5 拒答 21 题", "cat5_20"),
    ):
        for akey, alabel in ARMS.items():
            s = stats["summary"][gkey][akey]
            if not s["evaluated"]:
                continue
            ft = s["foreground_tokens"]
            tok = f"{_fmt(ft['mean'], 1)} / {ft['total']:,}" if ft["n"] else "—"
            sub_rows.append([label, alabel, f"{s['evaluated']}/{s['expected']}", _judge(s), tok])
    lines.extend(_table(["口径", "策略", "完成", "Judge 及 Wilson 95% CI", "Chat 均题 / 总 Token"],
                        sub_rows, ["---", "---", "---:", "---", "---:"]))

    lines.extend(["", "### 2.3 五类题型（全量 100 题）", ""])
    active_arms = [k for k in ARMS if stats["summary"]["all_100"][k]["evaluated"]]
    cat_rows = [
        [f"Cat {cid} {entry['label']}", str(entry["count"]), *(_accuracy(entry["arms"][k]) for k in active_arms)]
        for cid, entry in stats["categories"].items()
    ]
    lines.extend(_table(["题型", "题数", *(ARMS[k] for k in active_arms)],
                        cat_rows, ["---", "---:", *("---:" for _ in active_arms)]))

    lines.extend(["", "### 2.4 同题配对与 McNemar 精确双侧检验（v4.7 vs 各基线）", ""])
    pair_rows = []
    for gname, gkey in (
        ("全量 100 题", "all_100"),
        ("未测 86 题", "novel_86"),
        ("conv-26 50 题", "conv26_50"),
        ("conv-41 留出 50 题", "conv41_50"),
    ):
        for comp in list(ARMS)[1:]:
            p = stats["paired"][gkey][comp]
            if not p["paired"]:
                continue
            diff = "—" if p["accuracy_difference"] is None else f"{p['accuracy_difference'] * 100:+.1f}pp"
            pair_rows.append([
                gname, ARMS[comp], f"{p['paired']}/{p['eligible']}", str(p["both_correct"]),
                f"{p['fixed']}–{p['regressed']}", str(p["both_wrong"]), diff, _p_str(p["mcnemar_exact_two_sided_p"]),
            ])
    lines.extend(_table(["口径", "v4.7 对照", "配对", "双对", "胜–负", "双错", "净差", "McNemar p"],
                        pair_rows, ["---", "---", "---:", "---:", "---:", "---:", "---:", "---:"]))

    lines.extend(["", "### 2.5 同题 Chat 成本对比（100 题匹配）", ""])
    cost_rows = []
    for comp in (V46, V451, V44, "full_context"):
        mc = stats["matched_cost"][comp]
        red = "—" if mc["reduction"] is None else f"{mc['reduction'] * 100:+.1f}%"
        cost_rows.append([ARMS[comp], str(mc["n"]), _fmt(mc["before"]["mean"], 1), _fmt(mc["after"]["mean"], 1), red])
    lines.extend(_table(["对照策略", "同题数", "对照均题 Token", "v4.7 均题 Token", "成本降幅"],
                        cost_rows, ["---", "---:", "---:", "---:", "---:"]))

    lines.extend(["", "## 三、阶段 A：零重建离线 Entity Dossiers 审计", ""])
    aud_rows = []
    for cid in ("conv-26", "conv-41"):
        a = audits[cid]
        aud_rows.append([
            cid,
            f"{a['dossier_count']} ({', '.join(a['entity_keys'])})",
            f"{a['mean_tokens']:.1f} / max {a['max_tokens']} (<=180)",
            f"{a['zh_drift_count']}/{a['dossier_count']} ({a['zh_drift_rate']*100:.1f}%)",
            f"{a['provenance_verified']}/{a['total_points']} ({a['provenance_pass_rate']*100:.1f}%)",
            f"turns={a['turns_unchanged']}, mems={a['memories_unchanged']}, vec_sha={a['vectors_sha256_match']}",
            f"{a['offline_tokens']:,}",
        ])
    lines.extend(_table(
        ["语料", "核心实体档案", "Token 均值 / 上限", "中文漂移率", "溯源校验通过率", "零重建核验", "离线 Token"],
        aud_rows,
        ["---", "---", "---:", "---:", "---:", "---", "---:"],
    ))
    lines.append(
        f"\n在线条件注入统计：触发 **{dt['triggered_questions']}/{dt['total_questions']}** 题"
        f"（{dt['trigger_rate']*100:.1f}%），分题型触发 `{dt['by_category']}`，"
        f"触发时档案均长 **{dt['mean_dossier_tokens_when_triggered']:.1f}** Token（最大 **{dt['max_dossier_tokens']}** Token），"
        f"失效拦截 **{dt['stale_purged_count']}** 次。"
    )

    lines.extend(["", "## 四、相对 v4.6 的修复与回归明细（100 题）", ""])
    chg_rows = [
        [
            c["question_id"], c["corpus_id"], f"Cat {c['category']}",
            "修复" if c["change"] == "fixed" else "回归",
            ",".join(c["dossier_entities"]) or "未注入",
            f"{c['baseline_tokens']} → {c['treatment_tokens']}",
            _escape(c["treatment_answer"][:120]),
        ]
        for c in stats["changes_vs_v46"]
    ]
    if chg_rows:
        lines.extend(_table(["题号", "语料", "题型", "变化", "注入档案", "Token v4.6→v4.7", "v4.7 回答摘录"],
                            chg_rows, ["---", "---", "---", "---", "---", "---:", "---"]))
    else:
        lines.append("无变化题。")

    lines.extend(["", "## 五、剩余错题逐题清单（100 题）", ""])
    err_rows = [
        [
            e["question_id"], e["corpus_id"], f"Cat {e['category']}", e["vs_v46"],
            ",".join(e["dossier_entities"]) or "未注入",
            "、".join(e["missing_evidence"]) or "全部已注入",
            str(e["foreground_tokens"]),
            _escape(e["reference"][:50]),
            _escape(e["hypothesis"][:100]),
        ]
        for e in stats["errors"]
    ]
    if err_rows:
        lines.extend(_table(
            ["题号", "语料", "题型", "相对 v4.6", "注入档案", "缺失证据", "Chat Token", "参考", "v4.7 回答摘录"],
            err_rows,
            ["---", "---", "---", "---", "---", "---", "---:", "---", "---"],
        ))

    lines.extend(["", "## 六、DeepSeek 实报账单与保护资产核验", ""])
    lines.append(
        f"- **总计 DeepSeek 结算**：**{bill['settled_tokens']:,}** Token"
        f"（离线档案生成 {bill['routes']['consolidation']['reported_tokens']:,}、"
        f"在线 Chat {bill['routes']['chat']['reported_tokens']:,}、"
        f"Judge {bill['routes']['judge']['reported_tokens']:,}；"
        f"未确认请求 **{len(bill['unresolved_requests'])}**，剩余预算 {bill['remaining_budget']:,} / {bill['limit']:,}）。"
    )
    lines.append(
        f"- **保护资产 SHA-256**：初始基线 **{prot['legacy_matched']}/{prot['legacy_expected']}**，"
        f"完整历史清单（含 v4.4/v4.5/v4.5.1/v4.6 及基准缓存）**{prot['all_matched']}/{prot['all_expected']}**（complete={prot['complete']}）。"
    )
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
