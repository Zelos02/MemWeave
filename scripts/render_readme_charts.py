"""Render high-DPI, large-font bilingual (ZH & EN) charts for MemWeave v0.9.0 README."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import numpy as np

OUT_DIR = Path("docs/assets")
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Executive light palette
BG = "#FFFFFF"
PANEL_BG = "#F8FAFC"
BORDER = "#CBD5E1"
GRID = "#E2E8F0"
TEXT_DARK = "#0F172A"
TEXT_MUTED = "#475569"
BLUE = "#2563EB"
BLUE_DARK = "#1D4ED8"
BLUE_LIGHT = "#DBEAFE"
EMERALD = "#059669"
EMERALD_DARK = "#047857"
EMERALD_LIGHT = "#D1FAE5"
VIOLET = "#7C3AED"
VIOLET_LIGHT = "#EDE9FE"
AMBER = "#D97706"
AMBER_LIGHT = "#FEF3C7"
SLATE = "#64748B"
SLATE_LIGHT = "#F1F5F9"
ROSE = "#E11D48"
ROSE_LIGHT = "#FFE4E6"
TEAL = "#0D9488"
TEAL_LIGHT = "#CCFBF1"


def _set_fonts(lang: str) -> None:
    if lang == "zh":
        plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Segoe UI", "DejaVu Sans"]
    else:
        plt.rcParams["font.sans-serif"] = ["Segoe UI", "DejaVu Sans", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False


def _box(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fc: str,
    ec: str,
    lw: float = 1.6,
    rad: float = 0.015,
    zorder: int = 2,
) -> FancyBboxPatch:
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle=f"round,pad=0.006,rounding_size={rad}",
        facecolor=fc,
        edgecolor=ec,
        linewidth=lw,
        zorder=zorder,
    )
    ax.add_patch(patch)
    return patch


def _arrow(ax, p1: tuple[float, float], p2: tuple[float, float], color: str = SLATE, lw: float = 2.2) -> None:
    arr = FancyArrowPatch(
        p1,
        p2,
        arrowstyle="-|>,head_length=8.0,head_width=5.0",
        color=color,
        linewidth=lw,
        zorder=4,
    )
    ax.add_patch(arr)


def render_architecture(lang: str) -> Path:
    _set_fonts(lang)
    zh = lang == "zh"

    fig = plt.figure(figsize=(16.5, 10.8), dpi=240, facecolor=BG)
    ax = fig.add_axes([0.012, 0.015, 0.976, 0.965], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Header
    ax.text(
        0.5,
        0.968,
        "MemWeave v0.9.0 · 本地优先双时态可审计记忆架构"
        if zh
        else "MemWeave v0.9.0 · Local-First Bi-Temporal Memory Architecture",
        ha="center",
        va="center",
        fontsize=21.5,
        fontweight="bold",
        color=TEXT_DARK,
    )
    ax.text(
        0.5,
        0.930,
        "零 Neo4j · 单事务 SQLite (FTS5 + sqlite-vec) / PG16 · 逐字 [turn:<uuid>] 溯源 · 零未来泄漏"
        if zh
        else "Zero Neo4j · Single-Tx SQLite (FTS5 + sqlite-vec) / PG16 · Verbatim [turn:<uuid>] · Leak-Free as_of",
        ha="center",
        va="center",
        fontsize=12.5,
        color=TEXT_MUTED,
    )

    # Top Strip: Clients & Integrations
    _box(ax, 0.024, 0.810, 0.952, 0.092, fc=SLATE_LIGHT, ec=BORDER, lw=1.4, rad=0.014)
    ax.text(
        0.042,
        0.878,
        "AGENT 与开发者接入层" if zh else "AGENT & DEVELOPER ECOSYSTEM",
        fontsize=11.0,
        fontweight="bold",
        color=TEXT_MUTED,
        va="center",
    )
    clients = (
        [
            ("Codex / Claude Code / Cursor / Antigravity", BLUE_LIGHT, BLUE, 0.040, 0.320),
            ("MCP v2（11 工具 · HTTP & stdio）", TEAL_LIGHT, TEAL, 0.378, 0.285),
            ("Python SDK · Studio 控制台 · REST/SSE", VIOLET_LIGHT, VIOLET, 0.681, 0.279),
        ]
        if zh
        else [
            ("Codex / Claude Code / Cursor / Antigravity", BLUE_LIGHT, BLUE, 0.040, 0.320),
            ("MCP v2 (11 Tools · HTTP & stdio)", TEAL_LIGHT, TEAL, 0.378, 0.285),
            ("Python SDK · Studio Console · REST/SSE", VIOLET_LIGHT, VIOLET, 0.681, 0.279),
        ]
    )
    for label, fc, ec, cx, cw in clients:
        _box(ax, cx, 0.822, cw, 0.039, fc=fc, ec=ec, lw=1.3, rad=0.01, zorder=3)
        ax.text(cx + cw / 2, 0.8415, label, ha="center", va="center", fontsize=10.6, fontweight="bold", color=TEXT_DARK, zorder=4)

    # Three Core Columns (y: 0.235 -> 0.765)
    # Column 1
    _box(ax, 0.024, 0.232, 0.296, 0.530, fc=PANEL_BG, ec=BLUE, lw=1.8, rad=0.016)
    ax.text(
        0.172,
        0.738,
        "1. 单一权威主存" if zh else "1. Authoritative Store",
        ha="center",
        va="center",
        fontsize=14.2,
        fontweight="bold",
        color=BLUE_DARK,
    )
    ax.text(
        0.172,
        0.705,
        "SQLite + sqlite-vec  |  PG16 + pgvector",
        ha="center",
        va="center",
        fontsize=10.0,
        color=TEXT_MUTED,
    )

    layers = (
        [
            ("Layer A · 双时态活跃事实", "ADD / UPDATE / RETRACT 版本链\n严格追踪 valid_from / valid_to", BLUE_LIGHT, BLUE, 0.556),
            ("Layer B · 认知情景与时间线", "Observer V2 观察 + Reflector 归并\n跨会话主题与全局时间线", VIOLET_LIGHT, VIOLET, 0.404),
            ("Layer C · 不可变逐字原话", "原始对话 + [turn:<uuid>] + 日期\n原话、FTS 与向量同事务回滚", EMERALD_LIGHT, EMERALD, 0.252),
        ]
        if zh
        else [
            ("Layer A · Bi-Temporal Facts", "ADD / UPDATE / RETRACT chains\nStrict valid_from / valid_to", BLUE_LIGHT, BLUE, 0.556),
            ("Layer B · Cognitive Capsules", "Observer V2 + Reflector merge\nTopic scenes & global timeline", VIOLET_LIGHT, VIOLET, 0.404),
            ("Layer C · Immutable Turns", "Verbatim text + [turn:<uuid>]\nAtomic rollback w/ FTS & vec", EMERALD_LIGHT, EMERALD, 0.252),
        ]
    )
    for title, desc, fc, ec, ly in layers:
        _box(ax, 0.042, ly, 0.260, 0.125, fc=fc, ec=ec, lw=1.35, rad=0.012, zorder=3)
        ax.text(0.172, ly + 0.090, title, ha="center", va="center", fontsize=11.3, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.172, ly + 0.038, desc, ha="center", va="center", fontsize=9.8, color=TEXT_MUTED, linespacing=1.35, zorder=4)

    # Column 2
    _box(ax, 0.350, 0.232, 0.304, 0.530, fc=PANEL_BG, ec=VIOLET, lw=1.8, rad=0.016)
    ax.text(
        0.502,
        0.738,
        "2. 混合检索与语境桥接" if zh else "2. Hybrid Retrieval & Bridge",
        ha="center",
        va="center",
        fontsize=14.2,
        fontweight="bold",
        color=VIOLET,
    )
    ax.text(
        0.502,
        0.705,
        "默认纯离线 · 按需叠加语义与认知" if zh else "Offline-First · Opt-In Semantic & Cognitive",
        ha="center",
        va="center",
        fontsize=10.0,
        color=TEXT_MUTED,
    )

    ret_boxes = (
        [
            ("词法 + CPU ONNX 校准向量", "FTS5 + E5/BGE-M3（快 Qdrant 27.3×）", BLUE_LIGHT, BLUE, 0.586, 0.092),
            ("多视角规划 + Listwise 精选", "1–3 互补子查询 · Top-30 候选优选", VIOLET_LIGHT, VIOLET, 0.474, 0.092),
            ("派生层反哺原话池（U3）", "Layer A/B 概念命中直连回 L3 原文", AMBER_LIGHT, AMBER, 0.362, 0.092),
            ("同会话 ±1 邻句语境（U2）", "不限角色补齐前后文 · 过冲突校验", TEAL_LIGHT, TEAL, 0.250, 0.092),
        ]
        if zh
        else [
            ("BM25 + CPU ONNX Vectors", "FTS5 + E5/BGE-M3 (27.3x vs Qdrant)", BLUE_LIGHT, BLUE, 0.586, 0.092),
            ("Planner + Listwise Selector", "1-3 sub-queries · Top-30 pool", VIOLET_LIGHT, VIOLET, 0.474, 0.092),
            ("Derived Back-Seeding (U3)", "Layer A/B hits bridge back to L3", AMBER_LIGHT, AMBER, 0.362, 0.092),
            ("Role-Agnostic ±1 Window (U2)", "Same-session context · conflict-safe", TEAL_LIGHT, TEAL, 0.250, 0.092),
        ]
    )
    for title, desc, fc, ec, ry, bh in ret_boxes:
        _box(ax, 0.368, ry, 0.268, bh, fc=fc, ec=ec, lw=1.3, rad=0.011, zorder=3)
        ax.text(0.502, ry + bh * 0.67, title, ha="center", va="center", fontsize=11.0, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.502, ry + bh * 0.27, desc, ha="center", va="center", fontsize=9.5, color=TEXT_MUTED, zorder=4)

    # Column 3
    _box(ax, 0.684, 0.232, 0.292, 0.530, fc=PANEL_BG, ec=EMERALD, lw=1.8, rad=0.016)
    ax.text(
        0.830,
        0.738,
        "3. 硬安全校验与打包" if zh else "3. Guards & Priority Pack",
        ha="center",
        va="center",
        fontsize=14.2,
        fontweight="bold",
        color=EMERALD_DARK,
    )
    ax.text(
        0.830,
        0.705,
        "零未来泄漏 · 严格 Token 预算" if zh else "Leak-Free · Strict Token Ceiling",
        ha="center",
        va="center",
        fontsize=10.0,
        color=TEXT_MUTED,
    )

    ver_boxes = (
        [
            ("权限与双时态硬门禁", "淘汰源屏蔽提速 712×（43.8 ms）\n9,116 次历史回查 0 未来泄漏", ROSE_LIGHT, ROSE, 0.556, 0.125),
            ("两级优先弹性打包（U1）", "Pass 1 守跨会话主位（≤2/会话）\nPass 2 按预算（4,800）弹性补满", EMERALD_LIGHT, EMERALD, 0.404, 0.125),
            ("可审计上下文交付包", "日期 + 步序标签 · 100% 原话可见\n一键 [turn:<uuid>] 回查原句", BLUE_LIGHT, BLUE, 0.252, 0.125),
        ]
        if zh
        else [
            ("Authority & Temporal Guards", "712x faster stale filter (43.8 ms)\n0 future leaks in 9,116 as_of checks", ROSE_LIGHT, ROSE, 0.556, 0.125),
            ("Two-Pass Priority Pack (U1)", "Pass 1: cross-session (≤2/session)\nPass 2: elastic fill ≤ 4,800 tok", EMERALD_LIGHT, EMERALD, 0.404, 0.125),
            ("Grounded Context Packet", "Dates + step tags · 100% visible IDs\nOne-click [turn:<uuid>] audit", BLUE_LIGHT, BLUE, 0.252, 0.125),
        ]
    )
    for title, desc, fc, ec, vy, vh in ver_boxes:
        _box(ax, 0.702, vy, 0.256, vh, fc=fc, ec=ec, lw=1.35, rad=0.011, zorder=3)
        ax.text(0.830, vy + vh * 0.73, title, ha="center", va="center", fontsize=11.2, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.830, vy + vh * 0.30, desc, ha="center", va="center", fontsize=9.6, color=TEXT_MUTED, linespacing=1.35, zorder=4)

    # Arrows
    _arrow(ax, (0.172, 0.808), (0.172, 0.766), color=BLUE, lw=2.2)
    _arrow(ax, (0.830, 0.766), (0.830, 0.808), color=EMERALD, lw=2.2)
    _arrow(ax, (0.324, 0.496), (0.347, 0.496), color=SLATE, lw=2.4)
    _arrow(ax, (0.658, 0.496), (0.681, 0.496), color=SLATE, lw=2.4)

    # Bottom Strip: 7 Presets
    _box(ax, 0.024, 0.032, 0.952, 0.162, fc=PANEL_BG, ec=BORDER, lw=1.4, rad=0.014)
    ax.text(
        0.042,
        0.166,
        "7 档一键本地预设（MEMWEAVE_LOCAL_PRESET · 默认留空 = 纯离线 BM25）"
        if zh
        else "7 OPT-IN LOCAL PRESETS (MEMWEAVE_LOCAL_PRESET · default empty = pure offline BM25)",
        fontsize=11.2,
        fontweight="bold",
        color=TEXT_DARK,
        va="center",
    )
    presets = (
        [
            ("local-fast", "纯离线 BM25\n0 模型 · 0 费", SLATE_LIGHT, SLATE),
            ("local-hybrid", "纯离线 E5\n0 云端调用", BLUE_LIGHT, BLUE),
            ("query-pro", "¥0 写入主力\n88% LME", EMERALD_LIGHT, EMERALD),
            ("query-pro-bge", "¥0 写入 BGE\n74% conv-50", TEAL_LIGHT, TEAL),
            ("cognitive-offline", "0 查询 LLM\n82% LME", AMBER_LIGHT, AMBER),
            ("cognitive-full", "E5 完整认知\n86% LME", VIOLET_LIGHT, VIOLET),
            ("cognitive-compact", "实验降本档\n写入 -57%", ROSE_LIGHT, ROSE),
        ]
        if zh
        else [
            ("local-fast", "Offline BM25\n0 model · 0 cost", SLATE_LIGHT, SLATE),
            ("local-hybrid", "Offline E5\n0 cloud calls", BLUE_LIGHT, BLUE),
            ("query-pro", "0-Write E5\n88% LME", EMERALD_LIGHT, EMERALD),
            ("query-pro-bge", "0-Write BGE\n74% conv-50", TEAL_LIGHT, TEAL),
            ("cognitive-offline", "0-Query LLM\n82% LME", AMBER_LIGHT, AMBER),
            ("cognitive-full", "E5 Full Cog\n86% LME", VIOLET_LIGHT, VIOLET),
            ("cognitive-compact", "Experimental\n-57% write", ROSE_LIGHT, ROSE),
        ]
    )
    pw = 0.121
    gap = 0.0135
    start_x = 0.039
    for idx, (name, sub, fc, ec) in enumerate(presets):
        px = start_x + idx * (pw + gap)
        _box(ax, px, 0.050, pw, 0.092, fc=fc, ec=ec, lw=1.3, rad=0.01, zorder=3)
        ax.text(px + pw / 2, 0.116, name, ha="center", va="center", fontsize=9.8, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(px + pw / 2, 0.074, sub, ha="center", va="center", fontsize=9.1, color=TEXT_MUTED, linespacing=1.28, zorder=4)

    out = OUT_DIR / f"architecture_{lang}.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def render_benchmarks(lang: str) -> Path:
    _set_fonts(lang)
    zh = lang == "zh"

    fig = plt.figure(figsize=(16.8, 12.2), dpi=240, facecolor=BG)
    fig.suptitle(
        "MemWeave v0.9.0 · 锁定代码未见盲测全景（LongMemEval-S & LoCoMo）"
        if zh
        else "MemWeave v0.9.0 · Locked-Code Unseen Blind Benchmarks",
        fontsize=21,
        fontweight="bold",
        color=TEXT_DARK,
        y=0.972,
    )
    fig.text(
        0.5,
        0.931,
        "统一模型 deepseek-v4.1-flash-1214（思考阅读器 max_tokens=8192）· 匿名盲审 · 0 来源错配 · 0 未来泄漏"
        if zh
        else "Unified model deepseek-v4.1-flash-1214 (thinking reader max_tokens=8192) · Blind judge · 0 source mismatches · 0 future leaks",
        ha="center",
        fontsize=12.2,
        color=TEXT_MUTED,
    )

    gs = fig.add_gridspec(2, 2, left=0.068, right=0.972, top=0.875, bottom=0.082, wspace=0.22, hspace=0.38)

    # ── Panel A: LongMemEval-S 50-Q Zero-Overlap Blind ──────────────────────
    ax1 = fig.add_subplot(gs[0, 0])
    ax1.set_facecolor(BG)
    lme_labels = (
        ["无记忆\n下界", "默认 BM25\n(Base)", "零查询 LLM\n(Offline)", "E5 认知\n(Full)", "¥0 写入主力\n(QueryOnly)"]
        if zh
        else ["No-Mem\nLower", "Default\nBM25", "0-Query\nOffline", "E5 Full\nCognitive", "0-Write\nQueryOnly"]
    )
    lme_vals = [2.0, 30.0, 82.0, 86.0, 88.0]
    lme_colors = [SLATE, "#94A3B8", AMBER, VIOLET, EMERALD]
    x1 = np.arange(len(lme_labels))
    bars1 = ax1.bar(x1, lme_vals, width=0.58, color=lme_colors, zorder=3)
    bars1[-1].set_edgecolor("#064E3B")
    bars1[-1].set_linewidth(1.8)

    for idx, bar in enumerate(bars1):
        h = bar.get_height()
        frac = ["1/50", "15/50", "41/50", "43/50", "44/50"][idx]
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            h + 2.0,
            f"{h:.0f}%\n({frac})",
            ha="center",
            va="bottom",
            fontsize=10.8,
            fontweight="bold",
            color=EMERALD_DARK if idx == 4 else TEXT_DARK,
        )

    ax1.set_title(
        "A. LongMemEval-S 50 题未见盲测（10 万 Token 长历史）"
        if zh
        else "A. LongMemEval-S 50-Q Blind (100k-tok Archives)",
        fontsize=14.0,
        fontweight="bold",
        color=TEXT_DARK,
        loc="left",
        pad=12,
    )
    ax1.set_xticks(x1)
    ax1.set_xticklabels(lme_labels, fontsize=10.8, fontweight="bold", color=TEXT_DARK)
    ax1.set_ylim(0, 120)
    ax1.set_ylabel("盲测准确率 (%)" if zh else "Blind Accuracy (%)", fontsize=11.5, fontweight="bold", color=TEXT_MUTED)
    ax1.tick_params(axis="y", labelsize=10.8)
    ax1.grid(axis="y", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    ax1.spines[["top", "right"]].set_visible(False)
    ax1.spines[["left", "bottom"]].set_color(BORDER)
    ax1.annotate(
        "较默认 +58 pp (p = 1.16e-10)\n¥0 写入费 · 知识更新 9/9 满分"
        if zh
        else "+58 pp vs Base (p = 1.16e-10)\n¥0 write cost · 9/9 updates",
        xy=(4, 102),
        xytext=(0.15, 103),
        fontsize=10.2,
        fontweight="bold",
        color=EMERALD_DARK,
        bbox={"boxstyle": "round,pad=0.35", "facecolor": EMERALD_LIGHT, "edgecolor": EMERALD, "linewidth": 1.1},
        arrowprops={"arrowstyle": "->", "color": EMERALD_DARK, "lw": 1.6, "connectionstyle": "arc3,rad=-0.06"},
        zorder=5,
    )

    # ── Panel B: LoCoMo conv-50 First-Time-Indexed 100-Q Blind ──────────────
    ax2 = fig.add_subplot(gs[0, 1])
    ax2.set_facecolor(BG)
    c50_labels = (
        ["升级前老版\n(T1)", "E5 轻量认知\n(T4)", "¥0 写入 BGE\n(T5)", "全原文上限\n(T0 22.7k)"]
        if zh
        else ["Pre-Elastic\n(T1)", "E5 Cognitive\n(T4)", "0-Write BGE\n(T5)", "Full-Context\n(T0 22.7k)"]
    )
    strict_scores = [68, 72, 74, 79]
    sens_scores = [69, 75, 75, 79]
    x2 = np.arange(len(c50_labels))
    w2 = 0.36
    b_s = ax2.bar(
        x2 - w2 / 2,
        strict_scores,
        w2,
        label="严格主分（强制引用括号）" if zh else "Strict Score (bracket-enforced)",
        color=[SLATE, VIOLET, TEAL, BLUE],
        zorder=3,
    )
    b_f = ax2.bar(
        x2 + w2 / 2,
        sens_scores,
        w2,
        label="格式敏感性（UUID 可见）" if zh else "Format Sensitivity (UUID visible)",
        color=["#CBD5E1", VIOLET_LIGHT, TEAL_LIGHT, BLUE_LIGHT],
        edgecolor=[SLATE, VIOLET, TEAL, BLUE],
        linewidth=1.4,
        zorder=3,
    )

    for bar in b_s:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h}%", ha="center", va="bottom", fontsize=11.0, fontweight="bold", color=TEXT_DARK)
    for bar in b_f:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h}%", ha="center", va="bottom", fontsize=10.6, color=TEXT_MUTED, fontweight="bold")

    ax2.set_title(
        "B. LoCoMo conv-50 首次建库 100 题盲测（零改码）"
        if zh
        else "B. LoCoMo conv-50 First-Indexed 100-Q Blind",
        fontsize=14.0,
        fontweight="bold",
        color=TEXT_DARK,
        loc="left",
        pad=12,
    )
    ax2.set_xticks(x2)
    ax2.set_xticklabels(c50_labels, fontsize=10.8, fontweight="bold", color=TEXT_DARK)
    ax2.set_ylim(0, 118)
    ax2.set_ylabel("自然分布准确率 (%)" if zh else "Accuracy (%, Natural)", fontsize=11.5, fontweight="bold", color=TEXT_MUTED)
    ax2.tick_params(axis="y", labelsize=10.8)
    ax2.grid(axis="y", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    ax2.spines[["top", "right"]].set_visible(False)
    ax2.spines[["left", "bottom"]].set_color(BORDER)
    ax2.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=9.8, loc="upper left")
    ax2.annotate(
        "留存全原文 93.7%–94.9%\n省 79.0% 输入 · ¥0 写入费"
        if zh
        else "93.7%–94.9% of Full-Context\n-79.0% input · ¥0 write cost",
        xy=(2.0, 81.5),
        xytext=(1.15, 95.5),
        fontsize=10.0,
        fontweight="bold",
        color=TEAL,
        bbox={"boxstyle": "round,pad=0.33", "facecolor": TEAL_LIGHT, "edgecolor": TEAL, "linewidth": 1.1},
        arrowprops={"arrowstyle": "->", "color": TEAL, "lw": 1.6, "connectionstyle": "arc3,rad=0.10"},
        zorder=5,
    )

    # ── Panel C: Accuracy vs Reading Input Compression Pareto ───────────────
    ax3 = fig.add_subplot(gs[1, 0])
    ax3.set_facecolor(BG)
    ax3.axvspan(0, 26, color=EMERALD_LIGHT, alpha=0.28, zorder=0)
    ax3.axvline(26, color=EMERALD, linestyle="--", linewidth=1.4, zorder=1)
    ax3.text(
        13,
        61.3,
        "省 75%–95%\n阅读输入区" if zh else "75%–95% Input\nSavings Zone",
        ha="center",
        va="bottom",
        fontsize=10.2,
        fontweight="bold",
        color=EMERALD_DARK,
    )

    pts_c50 = [
        (5.14, 68, "T1 老版 (68)" if zh else "T1 Old (68)", SLATE, (6, -16)),
        (21.47, 72, "T4 E5 认知 (72 / 75*)" if zh else "T4 E5 Cog (72 / 75*)", VIOLET, (22, -10)),
        (21.02, 74, "T5 BGE 零写 (74 / 75*)" if zh else "T5 BGE 0-Write (74 / 75*)", TEAL, (22, 2)),
        (100.0, 79, "T0 全原文 (79)" if zh else "T0 Full-Context (79)", BLUE, (-118, 7)),
    ]
    pts_dev = [
        (22.45, 78, "三段 E5 认知 (78=平全文)" if zh else "3-Conv E5 (78 = ties T0)", VIOLET, (18, 7)),
        (20.80, 77, "三段 BGE (77)" if zh else "3-Conv BGE (77)", TEAL, (24, -8)),
        (100.0, 78, "三段全原文 (78)" if zh else "3-Conv Full (78)", BLUE, (-115, -18)),
    ]
    for px, py, lbl, col, ofs in pts_c50:
        ax3.scatter([px], [py], s=140, color=col, marker="o", edgecolor=TEXT_DARK, linewidth=1.1, zorder=4)
        ax3.annotate(
            lbl,
            (px, py),
            xytext=ofs,
            textcoords="offset points",
            fontsize=9.8,
            fontweight="bold",
            color=TEXT_DARK,
            bbox={"boxstyle": "round,pad=0.16", "facecolor": BG, "edgecolor": "none", "alpha": 0.86},
            zorder=5,
        )
    for px, py, lbl, col, ofs in pts_dev:
        ax3.scatter([px], [py], s=120, color=col, marker="s", alpha=0.88, edgecolor=TEXT_DARK, linewidth=1.0, zorder=4)
        ax3.annotate(
            lbl,
            (px, py),
            xytext=ofs,
            textcoords="offset points",
            fontsize=9.4,
            fontweight="bold",
            color=TEXT_MUTED,
            bbox={"boxstyle": "round,pad=0.16", "facecolor": BG, "edgecolor": "none", "alpha": 0.86},
            zorder=5,
        )

    ax3.scatter([], [], s=95, color=TEXT_MUTED, marker="o", label="conv-50 盲测 (100 题)" if zh else "conv-50 Blind (100 Q)")
    ax3.scatter([], [], s=90, color=TEXT_MUTED, marker="s", label="三段自然分布 (100 题)" if zh else "3-Conv Natural (100 Q)")
    ax3.set_title(
        "C. 准确率 vs 阅读输入占比（LoCoMo 帕累托前沿）"
        if zh
        else "C. Accuracy vs. Reading Input Share (Pareto)",
        fontsize=14.0,
        fontweight="bold",
        color=TEXT_DARK,
        loc="left",
        pad=12,
    )
    ax3.set_xlabel("相对全原文的阅读输入占比 (%)" if zh else "Reading Input Share vs Full-Context (%)", fontsize=11.5, fontweight="bold", color=TEXT_MUTED)
    ax3.set_ylabel("严格盲测准确率 (%)" if zh else "Strict Blind Accuracy (%)", fontsize=11.5, fontweight="bold", color=TEXT_MUTED)
    ax3.set_xlim(0, 108)
    ax3.set_ylim(60, 84.5)
    ax3.tick_params(labelsize=10.8)
    ax3.grid(color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    ax3.spines[["top", "right"]].set_visible(False)
    ax3.spines[["left", "bottom"]].set_color(BORDER)
    ax3.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=9.8, loc="lower right")

    # ── Panel D: conv-50 Key Capabilities & Recall Funnel ───────────────────
    ax4 = fig.add_subplot(gs[1, 1])
    ax4.set_facecolor(BG)
    cats = (
        ["Cat 1\n多跳推理", "Cat 2\n时态推理", "Cat 5\n对抗拒答", "Cat 1–4\n原话召回率"]
        if zh
        else ["Cat 1\nMulti-Hop", "Cat 2\nTemporal", "Cat 5\nAbstention", "Cat 1–4\nRecall Rate"]
    )
    t1_cat = [5 / 16 * 100, 8 / 16 * 100, 20 / 22 * 100, (76 - 14) / 76 * 100]
    t4_cat = [9 / 16 * 100, 10 / 16 * 100, 20 / 22 * 100, (76 - 11) / 76 * 100]
    t5_cat = [8 / 16 * 100, 11 / 16 * 100, 20 / 22 * 100, (76 - 5) / 76 * 100]
    t0_cat = [9 / 16 * 100, 12 / 16 * 100, 19 / 22 * 100, 100.0]

    x4 = np.arange(len(cats))
    w4 = 0.20
    series = (
        [
            (t1_cat, "T1 老版", "#94A3B8", -1.5 * w4),
            (t4_cat, "T4 E5 认知", VIOLET, -0.5 * w4),
            (t5_cat, "T5 BGE 零写", TEAL, 0.5 * w4),
            (t0_cat, "T0 全原文", BLUE, 1.5 * w4),
        ]
        if zh
        else [
            (t1_cat, "T1 Pre-Elastic", "#94A3B8", -1.5 * w4),
            (t4_cat, "T4 E5 Cog", VIOLET, -0.5 * w4),
            (t5_cat, "T5 BGE 0-Write", TEAL, 0.5 * w4),
            (t0_cat, "T0 Full-Context", BLUE, 1.5 * w4),
        ]
    )
    for vals, lbl, col, shift in series:
        bs = ax4.bar(x4 + shift, vals, w4, label=lbl, color=col, zorder=3)
        for bar in bs:
            h = bar.get_height()
            ax4.text(bar.get_x() + bar.get_width() / 2, h + 1.5, f"{h:.0f}%", ha="center", va="bottom", fontsize=9.2, fontweight="bold", color=TEXT_DARK)

    ax4.set_title(
        "D. conv-50 核心分项与 S1 原话召回跃升"
        if zh
        else "D. conv-50 Key Breakdown & S1 Recall Leap",
        fontsize=14.0,
        fontweight="bold",
        color=TEXT_DARK,
        loc="left",
        pad=12,
    )
    ax4.set_xticks(x4)
    ax4.set_xticklabels(cats, fontsize=10.8, fontweight="bold", color=TEXT_DARK)
    ax4.set_ylim(0, 122)
    ax4.set_ylabel("比率 (%)" if zh else "Rate (%)", fontsize=11.5, fontweight="bold", color=TEXT_MUTED)
    ax4.tick_params(axis="y", labelsize=10.8)
    ax4.grid(axis="y", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    ax4.spines[["top", "right"]].set_visible(False)
    ax4.spines[["left", "bottom"]].set_color(BORDER)
    ax4.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=9.6, ncol=2, loc="upper left")

    fig.text(
        0.5,
        0.022,
        "*格式敏感性仅统计语义正确且 UUID 可见、仅漏外层括号的回答。全部实验 0 空答、0 未来泄漏、SQLite/PG16 严格对等。"
        if zh
        else "*Format sensitivity restores bracket-only citation misses (UUID visible & semantically verified). All runs had 0 blanks, 0 future leaks, and 100% SQLite/PG16 parity.",
        ha="center",
        fontsize=10.4,
        color=TEXT_MUTED,
    )

    out = OUT_DIR / f"benchmarks_{lang}.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def render_performance(lang: str) -> Path:
    _set_fonts(lang)
    zh = lang == "zh"

    fig = plt.figure(figsize=(16.8, 7.2), dpi=240, facecolor=BG)
    fig.suptitle(
        "MemWeave v0.9.0 · 本地向量引擎与大库查询性能实测"
        if zh
        else "MemWeave v0.9.0 · On-Device Vector Engine & Large-Archive Speed",
        fontsize=20.5,
        fontweight="bold",
        color=TEXT_DARK,
        y=0.962,
    )
    fig.text(
        0.5,
        0.896,
        "纯 CPU 离线运行（零 GPU / 零独立向量服务）· Exact Top-20 一致率 100% · SQLite / PG16 1,000 批 0 差异"
        if zh
        else "Pure CPU offline execution (no GPU / no vector server) · 100% Exact Top-20 Match · SQLite / PG16 1,000-Batch 0-Diff",
        ha="center",
        fontsize=12.0,
        color=TEXT_MUTED,
    )

    gs = fig.add_gridspec(1, 2, left=0.068, right=0.968, top=0.805, bottom=0.145, wspace=0.25)

    # ── Panel A: sqlite-vec vs Qdrant Local ─────────────────────────────────
    ax1 = fig.add_subplot(gs[0, 0])
    ax1.set_facecolor(BG)
    scales = ["1k 消息", "10k 消息", "50k 消息"] if zh else ["1k Turns", "10k Turns", "50k Turns"]
    svec = [1.35, 5.16, 24.72]
    qdrant = [15.48, 140.84, 668.82]
    speedups = ["快 11.4×", "快 27.3×", "快 27.1×"] if zh else ["11.4x faster", "27.3x faster", "27.1x faster"]
    x = np.arange(len(scales))
    w = 0.36

    b1 = ax1.bar(x - w / 2, svec, w, label="sqlite-vec（同库单事务）" if zh else "sqlite-vec (In-DB Single-Tx)", color=EMERALD, zorder=3)
    b2 = ax1.bar(x + w / 2, qdrant, w, label="Qdrant Local（嵌入式）" if zh else "Qdrant Local (Embedded)", color="#94A3B8", zorder=3)

    ax1.set_yscale("log")
    ax1.set_ylim(0.6, 3200)
    for idx in range(len(scales)):
        ax1.text(b1[idx].get_x() + w / 2, svec[idx] * 1.22, f"{svec[idx]:.2f} ms", ha="center", va="bottom", fontsize=10.6, fontweight="bold", color=EMERALD_DARK)
        ax1.text(b2[idx].get_x() + w / 2, qdrant[idx] * 1.18, f"{qdrant[idx]:.2f} ms", ha="center", va="bottom", fontsize=10.4, color=TEXT_MUTED, fontweight="bold")
        ax1.annotate(
            speedups[idx],
            xy=(x[idx] - w / 2, svec[idx] * 1.65),
            xytext=(x[idx], np.sqrt(svec[idx] * qdrant[idx]) * 1.60),
            ha="center",
            fontsize=10.2,
            fontweight="bold",
            color=EMERALD_DARK,
            bbox={"boxstyle": "round,pad=0.28", "facecolor": EMERALD_LIGHT, "edgecolor": EMERALD, "linewidth": 1.0},
            zorder=5,
        )

    ax1.set_title(
        "A. 384 维 E5 Top-20 热查 P95（对数轴，越低越快）"
        if zh
        else "A. 384-d E5 Top-20 Hot P95 (Log Scale, Lower Better)",
        fontsize=13.4,
        fontweight="bold",
        color=TEXT_DARK,
        loc="left",
        pad=12,
    )
    ax1.set_xticks(x)
    ax1.set_xticklabels(scales, fontsize=11.4, color=TEXT_DARK, fontweight="bold")
    ax1.set_ylabel("P95 延迟 (ms，对数轴)" if zh else "P95 Latency (ms, log)", fontsize=11.4, fontweight="bold", color=TEXT_MUTED)
    ax1.tick_params(axis="y", labelsize=10.8)
    ax1.grid(axis="y", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    ax1.spines[["top", "right"]].set_visible(False)
    ax1.spines[["left", "bottom"]].set_color(BORDER)
    ax1.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=10.0, loc="upper left")
    ax1.text(
        0.02,
        0.72,
        "50k 资源占用直降：\n内存 514.8 → 131.9 MiB (-74%)\n磁盘 200.0 → 86.1 MiB (-57%)"
        if zh
        else "50k Footprint Cut:\nRAM 514.8 → 131.9 MiB (-74%)\nDisk 200.0 → 86.1 MiB (-57%)",
        transform=ax1.transAxes,
        ha="left",
        va="top",
        fontsize=9.6,
        fontweight="bold",
        color=TEXT_DARK,
        bbox={"boxstyle": "round,pad=0.35", "facecolor": PANEL_BG, "edgecolor": BORDER, "linewidth": 1.1},
        zorder=6,
    )

    # ── Panel B: 712x Large-Archive Fix & 10k Hot Recall ────────────────────
    ax2 = fig.add_subplot(gs[0, 1])
    ax2.set_facecolor(BG)
    ops = (
        [
            "3,600 事实旧槽校验\n（W1 修复前）",
            "3,600 事实旧槽校验\n（v0.9.0 物化优化）",
            "10k 自动钩子\n混合检索 P95",
            "10k 主动 MCP\n混合检索 P95",
        ]
        if zh
        else [
            "3,600-Fact _slots_v2\n(Before W1 Fix)",
            "3,600-Fact _slots_v2\n(v0.9.0 MATERIALIZED)",
            "10k Auto Hook\nHybrid Recall P95",
            "10k Active MCP\nHybrid Recall P95",
        ]
    )
    lat = [31190.0, 43.8, 52.2, 84.6]
    cols = [ROSE, EMERALD, BLUE, VIOLET]
    y = np.arange(len(ops))
    bars = ax2.barh(y, lat, height=0.54, color=cols, zorder=3)

    ax2.set_xscale("log")
    ax2.set_xlim(1, 220000)
    ax2.invert_yaxis()
    ax2.axvline(100, color=BLUE, linestyle="--", linewidth=1.2, alpha=0.75, zorder=1)
    ax2.axvline(150, color=VIOLET, linestyle=":", linewidth=1.3, alpha=0.85, zorder=1)
    ax2.text(85, 3.44, "100 ms", fontsize=9.6, color=BLUE, ha="right", va="bottom", fontweight="bold")
    ax2.text(175, 3.44, "150 ms", fontsize=9.6, color=VIOLET, ha="left", va="bottom", fontweight="bold")

    for idx, bar in enumerate(bars):
        w_val = bar.get_width()
        label_txt = f"{w_val / 1000:.2f} s" if w_val >= 1000 else f"{w_val:.1f} ms"
        if idx == 1:
            label_txt += "  (提速 712×!)" if zh else "  (712x faster!)"
        ax2.text(
            w_val * 1.22,
            bar.get_y() + bar.get_height() / 2,
            label_txt,
            ha="left",
            va="center",
            fontsize=10.8,
            fontweight="bold",
            color=ROSE if idx == 0 else (EMERALD_DARK if idx == 1 else TEXT_DARK),
        )

    ax2.set_title(
        "B. 巨库查询提速 712× 与 10k 混合检索 P95"
        if zh
        else "B. 712x Large-Archive Fix & 10k Hybrid Recall P95",
        fontsize=13.4,
        fontweight="bold",
        color=TEXT_DARK,
        loc="left",
        pad=12,
    )
    ax2.set_yticks(y)
    ax2.set_yticklabels(ops, fontsize=10.8, color=TEXT_DARK, fontweight="bold")
    ax2.set_xlabel("P95 延迟 (ms，对数轴)" if zh else "P95 Latency (ms, log)", fontsize=11.4, fontweight="bold", color=TEXT_MUTED)
    ax2.tick_params(axis="x", labelsize=10.8)
    ax2.grid(axis="x", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    ax2.spines[["top", "right"]].set_visible(False)
    ax2.spines[["left", "bottom"]].set_color(BORDER)

    out = OUT_DIR / f"performance_{lang}.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def main() -> None:
    for lang in ("zh", "en"):
        for path in (render_architecture(lang), render_benchmarks(lang), render_performance(lang)):
            print(f"Rendered {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
