"""Render high-DPI architecture and benchmark charts for MemWeave v0.5.4 README."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import numpy as np

OUT_DIR = Path("docs/assets")
OUT_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "Segoe UI", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

# Refined executive palette
BG = "#FFFFFF"
PANEL_BG = "#F8FAFC"
BORDER = "#CBD5E1"
GRID = "#E2E8F0"
TEXT_DARK = "#0F172A"
TEXT_MUTED = "#475569"
BLUE = "#2563EB"
BLUE_LIGHT = "#DBEAFE"
EMERALD = "#059669"
EMERALD_LIGHT = "#D1FAE5"
VIOLET = "#7C3AED"
VIOLET_LIGHT = "#EDE9FE"
AMBER = "#D97706"
AMBER_LIGHT = "#FEF3C7"
SLATE = "#64748B"
ROSE = "#E11D48"


def render_benchmarks() -> Path:
    fig = plt.figure(figsize=(16.5, 11.2), dpi=240, facecolor=BG)
    fig.suptitle(
        "MemWeave v0.5.4 · LoCoMo-100（100 题）与 LongMemEval-S（40 题）公开基准实测全景",
        fontsize=17.5,
        fontweight="bold",
        color=TEXT_DARK,
        y=0.974,
    )
    fig.text(
        0.5,
        0.930,
        "同基座 deepseek-flash（非思考, temperature=0）+ 冻结 Judge 3.2 · 0% 淘汰值泄露 · 零 Neo4j SQLite / PG16 双后端严格对等",
        ha="center",
        fontsize=10.3,
        color=TEXT_MUTED,
    )

    gs = fig.add_gridspec(2, 2, left=0.055, right=0.97, top=0.872, bottom=0.072, wspace=0.22, hspace=0.34)

    # ── Panel A: All-100 vs Holdout conv-41 ─────────────────────────────────
    ax1 = fig.add_subplot(gs[0, 0])
    ax1.set_facecolor(BG)
    labels = [
        "Recent-\nTruncate",
        "Naive-\nRAG",
        "Full-\nContext",
        "MemWeave\nv0.4.7.3",
        "v0.4.9.1\n(从零基线)",
        "v0.5.4\n(从零重建)",
        "v0.5.4\n(干净库)",
    ]
    all_100 = [35.4, 70.0, 81.0, 87.0, 88.0, 88.0, 90.0]
    conv_41 = [30.0, 66.0, 74.0, 82.0, 90.0, 88.0, 90.0]
    x = np.arange(len(labels))
    w = 0.37
    b1 = ax1.bar(x - w / 2, all_100, w, label="全量 100 题 Judge (%)", color=BLUE, edgecolor="none", zorder=3)
    b2 = ax1.bar(x + w / 2, conv_41, w, label="留出集 conv-41 (50 题, %)", color=EMERALD, edgecolor="none", zorder=3)

    b1[5].set_color("#1D4ED8")
    b1[6].set_color("#1E40AF")
    b1[6].set_edgecolor("#172554")
    b1[6].set_linewidth(1.2)
    b2[6].set_color("#047857")
    b2[6].set_edgecolor("#064E3B")
    b2[6].set_linewidth(1.2)

    for idx, rect in enumerate(b1):
        h = rect.get_height()
        tag = f"{h:.0f}%★" if idx == 6 else f"{h:.0f}%"
        ax1.text(
            rect.get_x() + rect.get_width() / 2 - 0.03,
            h + 1.4,
            tag,
            ha="center",
            va="bottom",
            fontsize=7.6,
            fontweight="bold",
            color="#1E40AF" if idx == 6 else TEXT_DARK,
        )
    for idx, rect in enumerate(b2):
        h = rect.get_height()
        tag = f"{h:.0f}%★" if idx == 6 else f"{h:.0f}%"
        ax1.text(
            rect.get_x() + rect.get_width() / 2 + 0.04,
            h + 1.4,
            tag,
            ha="center",
            va="bottom",
            fontsize=7.6,
            fontweight="bold",
            color="#047857" if idx == 6 else TEXT_MUTED,
        )

    ax1.set_title("A. 全量 100 题与留出集 conv-41 准确率演进", fontsize=11.8, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.3, color=TEXT_DARK)
    ax1.set_ylim(0, 118)
    ax1.set_yticks([0, 20, 40, 60, 80, 100])
    ax1.set_ylabel("Judge 正确率 (%)", fontsize=9.3, color=TEXT_MUTED)
    ax1.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax1.spines[["top", "right"]].set_visible(False)
    ax1.spines[["left", "bottom"]].set_color(BORDER)
    ax1.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=8.3, loc="upper left")
    ax1.annotate(
        "+16.0pp vs Full-Context (McNemar p = 0.021)",
        xy=(6 + w / 2 + 0.04, 96.5),
        xytext=(3.2, 108.5),
        fontsize=8.0,
        fontweight="bold",
        color="#047857",
        bbox={"boxstyle": "round,pad=0.28", "facecolor": EMERALD_LIGHT, "edgecolor": EMERALD, "linewidth": 0.8},
        arrowprops={"arrowstyle": "->", "color": "#047857", "lw": 1.2, "connectionstyle": "arc3,rad=-0.12"},
        zorder=5,
    )

    # ── Panel B: Accuracy vs Mean Chat Tokens Pareto Frontier ───────────────
    ax2 = fig.add_subplot(gs[0, 1])
    ax2.set_facecolor(BG)
    ax2.axvspan(0, 1800, color=EMERALD_LIGHT, alpha=0.22, zorder=0)
    ax2.axvline(1800, color=EMERALD, linestyle="--", linewidth=1.3, zorder=1)
    ax2.text(
        1760,
        40,
        "均题预算线\n≤ 1,800 tok",
        ha="right",
        va="bottom",
        fontsize=8.2,
        color="#047857",
        fontweight="bold",
        bbox={"boxstyle": "round,pad=0.22", "facecolor": "#FFFFFF", "edgecolor": "none", "alpha": 0.85},
    )

    points = [
        ("Recent-Truncate", 2711.6, 35.4, SLATE, 70, (-28, 10)),
        ("Naive-RAG", 471.6, 70.0, SLATE, 85, (10, -14)),
        ("Full-Context\n(TTFT 10.7s)", 3347.9, 81.0, ROSE, 130, (-16, -28)),
        ("v0.4.4", 3188.0, 80.6, "#94A3B8", 70, (-28, 9)),
        ("v0.4.5.1", 1869.8, 82.0, "#60A5FA", 75, (10, -12)),
        ("v0.4.6", 1607.5, 83.0, "#3B82F6", 85, (-8, -20)),
        ("v0.4.7.3", 1706.0, 87.0, BLUE, 95, (26, -13)),
        ("v0.5.2 (89%, 1778)", 1778.2, 89.0, "#6366F1", 110, (12, -4)),
        ("v0.5.4 从零\n(88.0%, 1,658 tok)", 1657.5, 88.0, EMERALD, 150, (-126, -14)),
        ("v0.5.4 干净库\n(90.0%, 1,670 tok) ★", 1669.9, 90.0, VIOLET, 185, (-136, 9)),
    ]
    for name, tok, acc, color, size, (dx, dy) in points:
        ax2.scatter(tok, acc, s=size, color=color, edgecolors="#FFFFFF", linewidths=1.5, zorder=4)
        ax2.annotate(
            name,
            xy=(tok, acc),
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=7.9,
            fontweight="bold" if color in (EMERALD, VIOLET, ROSE) else "normal",
            color=color if color in (EMERALD, VIOLET, ROSE) else TEXT_DARK,
            zorder=5,
        )

    px = [471.6, 1607.5, 1657.5, 1669.9]
    py = [70.0, 83.0, 88.0, 90.0]
    ax2.plot(px, py, color=VIOLET, linestyle=":", linewidth=1.6, alpha=0.85, zorder=2, label="帕累托前沿")

    ax2.set_title("B. LoCoMo-100 准确率 × 均题 Chat Token 帕累托前沿（左上角更优）", fontsize=11.4, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax2.set_xlabel("均题实报 Chat Token（越低越省）", fontsize=9.3, color=TEXT_MUTED)
    ax2.set_ylabel("全量 100 题 Judge 正确率 (%)", fontsize=9.3, color=TEXT_MUTED)
    ax2.set_xlim(250, 3680)
    ax2.set_ylim(30, 97)
    ax2.grid(color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax2.spines[["top", "right"]].set_visible(False)
    ax2.spines[["left", "bottom"]].set_color(BORDER)

    # ── Panel C: Category Breakdown (5 Categories) ──────────────────────────
    ax3 = fig.add_subplot(gs[1, 0])
    ax3.set_facecolor(BG)
    cats = ["Cat 1\n多跳 (21)", "Cat 2\n时态 (20)", "Cat 3\n推理 (18)", "Cat 4\n单跳 (20)", "Cat 5\n拒答 (21)"]
    c_naive = [23.8, 100.0, 55.6, 80.0, 90.5]
    c_full = [71.4, 90.0, 50.0, 95.0, 95.2]
    c_v054_rb = [90.5, 100.0, 66.7, 80.0, 100.0]
    c_v054_cl = [90.5, 100.0, 66.7, 90.0, 100.0]

    xc = np.arange(len(cats))
    wc = 0.19
    bars_cfg = [
        (xc - 1.5 * wc, c_naive, "Naive-RAG", "#94A3B8", 0.0),
        (xc - 0.5 * wc, c_full, "Full-Context", "#F43F5E", 0.0),
        (xc + 0.5 * wc, c_v054_rb, "v0.5.4 从零重建", EMERALD, -0.025),
        (xc + 1.5 * wc, c_v054_cl, "v0.5.4 干净库(90%)", BLUE, 0.035),
    ]
    for pos, vals, lbl, col, x_nudge in bars_cfg:
        bars = ax3.bar(pos, vals, wc, label=lbl, color=col, zorder=3)
        for rect in bars:
            h = rect.get_height()
            if col in (EMERALD, BLUE):
                ax3.text(
                    rect.get_x() + rect.get_width() / 2 + x_nudge,
                    h + 1.6,
                    f"{h:.0f}",
                    ha="center",
                    va="bottom",
                    fontsize=7.1,
                    fontweight="bold",
                    color=col,
                )

    ax3.set_title("C. LoCoMo-100 五大题型细分（多跳 90.5% · 时态/拒答双 100%）", fontsize=11.4, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax3.set_xticks(xc)
    ax3.set_xticklabels(cats, fontsize=8.6, color=TEXT_DARK)
    ax3.set_ylim(0, 126)
    ax3.set_yticks([0, 20, 40, 60, 80, 100])
    ax3.set_ylabel("正确率 (%)", fontsize=9.3, color=TEXT_MUTED)
    ax3.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax3.spines[["top", "right"]].set_visible(False)
    ax3.spines[["left", "bottom"]].set_color(BORDER)
    ax3.legend(
        frameon=True,
        facecolor=PANEL_BG,
        edgecolor=GRID,
        fontsize=8.0,
        ncol=4,
        loc="upper center",
        bbox_to_anchor=(0.5, 0.99),
        columnspacing=1.0,
        handlelength=1.4,
    )

    # ── Panel D: LongMemEval-S 40-Q Stratified Comparison (30 Online + 10 Unseen Holdout) ─
    ax4 = fig.add_subplot(gs[1, 1])
    ax4.set_facecolor(BG)
    lme_labels = [
        "总计 (40 题)",
        "temporal-reason (8)",
        "multi-session (8)",
        "single-pref (3)",
        "knowledge-upd (8)",
        "single-asst (5)",
        "single-user (5)",
        "abstention (3)",
    ]
    lme_mw = [87.5, 100.0, 75.0, 100.0, 87.5, 100.0, 80.0, 66.7]
    lme_nr = [65.0, 62.5, 25.0, 33.3, 75.0, 100.0, 80.0, 100.0]
    y_pos = np.arange(len(lme_labels))
    bh = 0.36

    bars_mw = ax4.barh(y_pos - bh / 2, lme_mw, height=bh, label="MemWeave v0.5.3 (35/40 · 10题留出90%)", color=BLUE, zorder=3)
    bars_nr = ax4.barh(y_pos + bh / 2, lme_nr, height=bh, label="Naive-RAG (26/40)", color="#94A3B8", zorder=3)
    bars_mw[0].set_color("#1D4ED8")
    bars_mw[1].set_color(EMERALD)
    bars_mw[2].set_color(EMERALD)
    bars_mw[3].set_color(EMERALD)
    ax4.invert_yaxis()

    for idx, (rm, rn, vm, vn) in enumerate(zip(bars_mw, bars_nr, lme_mw, lme_nr, strict=True)):
        delta = vm - vn
        suffix = f" (+{delta:.1f}pp)" if idx == 0 else (f" (+{delta:.0f}pp)" if delta > 0.5 else "")
        ax4.text(
            vm + 1.5,
            rm.get_y() + rm.get_height() / 2,
            f"{vm:.1f}%{suffix}" if idx == 0 else f"{vm:.0f}%{suffix}",
            va="center",
            ha="left",
            fontsize=7.5,
            fontweight="bold",
            color="#047857" if delta > 0.5 else TEXT_DARK,
            zorder=5,
        )
        ax4.text(
            vn + 1.5,
            rn.get_y() + rn.get_height() / 2,
            f"{vn:.1f}%" if idx == 0 else f"{vn:.0f}%",
            va="center",
            ha="left",
            fontsize=7.3,
            color=TEXT_MUTED,
            zorder=5,
        )

    ax4.axhline(0.5, color=BORDER, linestyle="-", linewidth=0.9, zorder=2)
    ax4.set_title("D. LongMemEval-S 40 题七分层对照（+22.5pp · 配对 10–1 · p=0.012）", fontsize=11.1, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax4.set_yticks(y_pos)
    ax4.set_yticklabels(lme_labels, fontsize=8.3, color=TEXT_DARK)
    ax4.set_ylim(len(lme_labels) - 0.35, -1.55)
    ax4.set_xlim(0, 134)
    ax4.set_xticks([0, 20, 40, 60, 80, 100])
    ax4.set_xlabel("端到端 Judge 正确率 (%) · R@5 94.6% · 注入 96.2% · 0 淘汰值泄露", fontsize=8.7, color=TEXT_MUTED)
    ax4.grid(axis="x", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax4.spines[["top", "right"]].set_visible(False)
    ax4.spines[["left", "bottom"]].set_color(BORDER)
    ax4.legend(
        frameon=True,
        facecolor=PANEL_BG,
        edgecolor=GRID,
        fontsize=7.8,
        ncol=2,
        loc="upper center",
        bbox_to_anchor=(0.5, 0.99),
        columnspacing=1.0,
        handlelength=1.4,
    )

    out = OUT_DIR / "benchmarks.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def _container(ax, x, y, w, h, title, *, fc, ec, title_color=TEXT_DARK):
    """Outer section box with a dedicated top header band so inner boxes never touch the title."""
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.008,rounding_size=0.016",
        facecolor=fc,
        edgecolor=ec,
        linewidth=1.6,
        zorder=2,
    )
    ax.add_patch(patch)
    ax.text(
        x + 0.014,
        y + h - 0.014,
        title,
        fontsize=9.8,
        fontweight="bold",
        color=title_color,
        va="top",
        ha="left",
        zorder=4,
    )


def _box(ax, x, y, w, h, title, lines, *, fc, ec, title_color=TEXT_DARK, title_size=8.8, body_size=7.4):
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.008,rounding_size=0.014",
        facecolor=fc,
        edgecolor=ec,
        linewidth=1.4,
        zorder=3,
    )
    ax.add_patch(patch)
    ax.text(x + 0.012, y + h - 0.014, title, fontsize=title_size, fontweight="bold", color=title_color, va="top", ha="left", zorder=4)
    if lines:
        body = "\n".join(lines)
        ax.text(x + 0.012, y + h - 0.048, body, fontsize=body_size, color=TEXT_MUTED, va="top", ha="left", linespacing=1.42, zorder=4)


def _arrow(ax, x1, y1, x2, y2, *, color=SLATE, style="-|>", lw=1.8):
    arr = FancyArrowPatch(
        (x1, y1),
        (x2, y2),
        arrowstyle=style,
        mutation_scale=13,
        linewidth=lw,
        color=color,
        zorder=5,
    )
    ax.add_patch(arr)


def render_architecture() -> Path:
    fig, ax = plt.subplots(figsize=(16.5, 9.6), dpi=240, facecolor=BG)
    ax.set_facecolor(BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Header
    ax.text(0.5, 0.964, "MemWeave v0.5.4 · 分层双时态上下文管理与可溯源记忆架构", ha="center", va="center", fontsize=17.5, fontweight="bold", color=TEXT_DARK)
    ax.text(0.5, 0.924, "零 Neo4j · SQLite / PostgreSQL 16 双后端严格对等 · 0% 淘汰值污染 · 逐字 turn_id 可审计 · 均题 ≤ 1,800 Token", ha="center", va="center", fontsize=10.2, color=TEXT_MUTED)

    # ── Left: Access & Control Plane ────────────────────────────────────────
    _container(ax, 0.018, 0.115, 0.188, 0.770, "接入与控制平面", fc=PANEL_BG, ec=BORDER)
    _box(ax, 0.030, 0.695, 0.164, 0.130, "MemWeave Studio", ["白盒证据与评分面板", "冲突版本链可视化", "L0–L3 预算仪表盘"], fc="#FFFFFF", ec=BLUE, title_color=BLUE)
    _box(ax, 0.030, 0.525, 0.164, 0.138, "REST / SSE + SDK", ["POST /api/v1/chat", "同步 / 异步 Python SDK", "零依赖 httpx 聚合"], fc="#FFFFFF", ec=BLUE, title_color=BLUE)
    _box(ax, 0.030, 0.355, 0.164, 0.138, "MCP v2 (10 工具 + 插件)", ["Streamable HTTP /mcp", "stdio 无锁桥 + 默认 Scope", "Claude/Cursor/Antigravity"], fc="#FFFFFF", ec=AMBER, title_color=AMBER)
    _box(ax, 0.030, 0.145, 0.164, 0.175, "安全与多场景隔离", ["Bearer 鉴权 + 租户白名单", "general / academic / coding", "支持自定义 JSON Profile", "/healthz 探针免鉴权"], fc="#FFFFFF", ec=SLATE, title_color=TEXT_DARK)

    # ── Top-Center: Online Retrieval & L0–L3 Context Engine ─────────────────
    _container(
        ax, 0.232, 0.460, 0.512, 0.425,
        "在线读路径 · 零在线 LLM 四路并行检索 + 同批精排 + L0–L3 弹性编排",
        fc="#F8FAFF", ec=BLUE, title_color=BLUE,
    )
    _box(
        ax, 0.246, 0.680, 0.232, 0.148,
        "四路并行粗排（复用 1 次向量）",
        ["Arm 1 Dense: memories + turns + scenes", "Arm 2 BM25: FTS5 / PG tsvector", "Arm 3 双实体交集与均衡 PPR", "Arm 4 双时态区间 (current/as_of/history)"],
        fc="#FFFFFF", ec=BLUE, title_color=BLUE,
    )
    _box(
        ax, 0.502, 0.680, 0.228, 0.148,
        "单次同批精排 + 净化守卫",
        ["主池 36 + 图谱 6 + 时态 6 + 场景 4", "0 额外 Rerank / Embedding 往返", "inactive_superseded_guard (0% 污染)", "history 模式 MERGE 祖先自动去重"],
        fc="#FFFFFF", ec=VIOLET, title_color=VIOLET,
    )
    _box(
        ax, 0.246, 0.480, 0.484, 0.155,
        "L0–L3 弹性预算装配与只读补查循环（均题 ≤ 1,800 Token）",
        [
            "L0 核心状态块（大库门控） · L1 近期原文窗（Prefix Cache 友好） · L2 增量摘要",
            "L3 归档主证据 + 回指 / 正向 +2 独立预算 + 实体档案 (≤220 tok) + 互补情景 (≤165 tok)",
            "高置信直接作答（免冗余工具） · 低置信最多 1 轮只读补查 · 逐字引用附 turn_id",
        ],
        fc=EMERALD_LIGHT, ec=EMERALD, title_color="#065F46", body_size=7.3,
    )

    # ── Bottom-Center: Sleep-Time Deterministic Consolidation ───────────────
    _container(
        ax, 0.232, 0.115, 0.512, 0.315,
        "离线写路径 · Sleep-Time 确定性巩固与可溯源记忆综合（temperature = 0.0）",
        fc="#FFFDF7", ec=AMBER, title_color=AMBER,
    )
    _box(
        ax, 0.246, 0.138, 0.232, 0.235,
        "Outbox 批整理与原子防误淘汰",
        ["两阶段 Outbox + CAS 乐观锁 (409 防乱序)", "extract/decide 批处理 + 异常自动二分容错", "fact 快路径 ADD + 跨短会话批合并", "离线巩固 Token -60.4% · 调用 -71.5%", "conv-26/41 误拉黑原话降 84%–91%"],
        fc="#FFFFFF", ec=AMBER, title_color=AMBER,
    )
    _box(
        ax, 0.502, 0.138, 0.228, 0.235,
        "离线实体档案 + 会话情景综合",
        ["Grounded Entity Dossiers (≤220 tok/实体)", "MemScenes 批量综合 (batch_sessions=5)", "逐条强制校验 memory_ids / turn_refs 溯源", "记忆变更自动标脏 dirty=1 + 在线二次净化", "MemScene 同步写入双后端稠密向量索引"],
        fc="#FFFFFF", ec=VIOLET, title_color=VIOLET,
    )

    # ── Right: Dual-Backend Authoritative Storage ───────────────────────────
    _container(ax, 0.770, 0.115, 0.212, 0.770, "双后端权威存储（零 Neo4j）", fc=PANEL_BG, ec=EMERALD, title_color="#065F46")
    _box(ax, 0.782, 0.695, 0.188, 0.130, "本地单机后端", ["SQLite (WAL + FTS5)", "append-only 不可变触发器", "嵌入式 Qdrant 多集合"], fc="#FFFFFF", ec=EMERALD, title_color="#047857")
    _box(ax, 0.782, 0.530, 0.188, 0.132, "生产分布式后端", ["PostgreSQL 16 (GIN + CAS)", "pgvector 原生向量检索", "或远程 Qdrant 集群"], fc="#FFFFFF", ec=EMERALD, title_color="#047857")
    _box(
        ax, 0.782, 0.145, 0.188, 0.352,
        "单一权威数据模型",
        [
            "• turns（只追加逐字原话）",
            "• memories + memory_sources",
            "  双时态 [valid_from, valid_to)",
            "• entity_nodes / entity_edges",
            "• temporal_spans (UTC ms)",
            "• entity_dossiers (dirty 追踪)",
            "• session_scenes + FTS + 向量",
            "• consolidation_jobs + audit",
        ],
        fc="#FFFFFF", ec=BORDER, title_color=TEXT_DARK,
    )

    # Connecting arrows with clean breathing room
    _arrow(ax, 0.206, 0.68, 0.232, 0.68, color=BLUE)
    _arrow(ax, 0.206, 0.26, 0.232, 0.26, color=AMBER)
    _arrow(ax, 0.478, 0.754, 0.502, 0.754, color=BLUE)
    _arrow(ax, 0.616, 0.680, 0.616, 0.635, color=VIOLET)
    _arrow(ax, 0.478, 0.255, 0.502, 0.255, color=AMBER)
    _arrow(ax, 0.744, 0.68, 0.770, 0.68, color=EMERALD, style="<|-|>")
    _arrow(ax, 0.744, 0.26, 0.770, 0.26, color=EMERALD, style="-|>")

    # Footer bar
    ax.text(
        0.5, 0.052,
        "MemWeave v0.5.4 · LoCoMo-100 90/100（1,670 tok · 73.1% 从零注入）| LongMemEval-S 40 题 87.5%（10 题留出 90%）| 离线巩固 -60.4%",
        ha="center", va="center", fontsize=8.9, fontweight="bold", color=BLUE,
        bbox={"boxstyle": "round,pad=0.45", "facecolor": BLUE_LIGHT, "edgecolor": BLUE, "linewidth": 1.0},
    )

    out = OUT_DIR / "architecture.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


if __name__ == "__main__":
    p1 = render_architecture()
    p2 = render_benchmarks()
    print(f"Rendered: {p1} ({p1.stat().st_size:,} bytes), {p2} ({p2.stat().st_size:,} bytes)")
