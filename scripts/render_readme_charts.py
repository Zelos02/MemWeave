"""Render high-DPI architecture and benchmark charts for MemWeave v0.5.1 README."""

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
        "MemWeave v0.5.1 · LoCoMo-100 公开长对话基准实测全景",
        fontsize=18,
        fontweight="bold",
        color=TEXT_DARK,
        y=0.974,
    )
    fig.text(
        0.5,
        0.930,
        "同基座 deepseek-flash（非思考, temperature=0）+ 冻结 Judge 3.2 · 0% 淘汰值污染 · 零 Neo4j 双后端对等 · conv-26 先导 + conv-41 留出集",
        ha="center",
        fontsize=10.3,
        color=TEXT_MUTED,
    )

    gs = fig.add_gridspec(2, 2, left=0.055, right=0.97, top=0.872, bottom=0.072, wspace=0.21, hspace=0.33)

    # ── Panel A: All-100 vs Holdout conv-41 ─────────────────────────────────
    ax1 = fig.add_subplot(gs[0, 0])
    ax1.set_facecolor(BG)
    labels = [
        "Recent-\nTruncate",
        "Naive-\nRAG",
        "Full-\nContext",
        "MemWeave\nv0.4.6",
        "MemWeave\nv0.4.7.3",
        "v0.4.9.1\n(从零复现)",
        "v0.4.9\n(零重建)",
    ]
    all_100 = [35.4, 70.0, 81.0, 83.0, 87.0, 88.0, 89.0]
    conv_41 = [30.0, 66.0, 74.0, 78.0, 82.0, 90.0, 84.0]
    x = np.arange(len(labels))
    w = 0.37
    b1 = ax1.bar(x - w / 2, all_100, w, label="全量 100 题 Judge (%)", color=BLUE, edgecolor="none", zorder=3)
    b2 = ax1.bar(x + w / 2, conv_41, w, label="留出集 conv-41 (50 题, %)", color=EMERALD, edgecolor="none", zorder=3)

    b1[5].set_color("#1D4ED8")
    b1[6].set_color("#1E40AF")
    b2[5].set_color("#047857")
    b2[5].set_edgecolor("#064E3B")
    b2[5].set_linewidth(1.2)

    for rect in b1:
        h = rect.get_height()
        ax1.text(
            rect.get_x() + rect.get_width() / 2 - 0.03,
            h + 1.4,
            f"{h:.0f}%",
            ha="center",
            va="bottom",
            fontsize=7.6,
            fontweight="bold",
            color=TEXT_DARK,
        )
    for idx, rect in enumerate(b2):
        h = rect.get_height()
        tag = f"{h:.0f}%★" if idx == 5 else f"{h:.0f}%"
        ax1.text(
            rect.get_x() + rect.get_width() / 2 + 0.04,
            h + 1.4,
            tag,
            ha="center",
            va="bottom",
            fontsize=7.6,
            fontweight="bold",
            color="#047857" if idx == 5 else TEXT_MUTED,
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
        xy=(5 + w / 2 + 0.04, 96.5),
        xytext=(3.05, 108.5),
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
        ("v0.4.6", 1607.5, 83.0, "#3B82F6", 90, (-16, -18)),
        ("v0.4.7.3", 1706.0, 87.0, BLUE, 105, (-54, -2)),
        ("v0.4.9.1 从零\n(88.0%, 3.15s)", 1787.1, 88.0, EMERALD, 155, (14, -15)),
        ("v0.4.9 零重建\n(89.0%, 2.45s)", 1765.0, 89.0, VIOLET, 165, (-118, 8)),
    ]
    for name, tok, acc, color, size, (dx, dy) in points:
        ax2.scatter(tok, acc, s=size, color=color, edgecolors="#FFFFFF", linewidths=1.5, zorder=4)
        ax2.annotate(
            name,
            xy=(tok, acc),
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=8.0,
            fontweight="bold" if color in (EMERALD, VIOLET, ROSE) else "normal",
            color=color if color in (EMERALD, VIOLET, ROSE) else TEXT_DARK,
            zorder=5,
        )

    px = [471.6, 1607.5, 1706.0, 1765.0]
    py = [70.0, 83.0, 87.0, 89.0]
    ax2.plot(px, py, color=VIOLET, linestyle=":", linewidth=1.6, alpha=0.85, zorder=2, label="帕累托前沿")

    ax2.set_title("B. 准确率 × 均题 Chat Token 帕累托前沿（左上角更优）", fontsize=11.8, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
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
    c_v491 = [90.5, 100.0, 61.1, 85.0, 100.0]
    c_v490 = [85.7, 95.0, 77.8, 85.0, 100.0]

    xc = np.arange(len(cats))
    wc = 0.19
    bars_cfg = [
        (xc - 1.5 * wc, c_naive, "Naive-RAG", "#94A3B8", 0.0),
        (xc - 0.5 * wc, c_full, "Full-Context", "#F43F5E", 0.0),
        (xc + 0.5 * wc, c_v491, "v0.4.9.1 从零复现", EMERALD, -0.025),
        (xc + 1.5 * wc, c_v490, "v0.4.9 零重建", BLUE, 0.035),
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

    ax3.set_title("C. 五大题型细分准确率对比（多跳 90.5% · 时态/拒答双 100%）", fontsize=11.8, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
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

    # ── Panel D: TTFT P95 Latency & Reproducibility Callout ─────────────────
    ax4 = fig.add_subplot(gs[1, 1])
    ax4.set_facecolor(BG)
    lat_labels = [
        "Full-Context",
        "MemWeave v0.4.4",
        "MemWeave v0.4.5.1",
        "v0.4.9.1 (从零复现)",
        "MemWeave v0.4.6",
        "MemWeave v0.4.7.3",
        "v0.4.9 (零重建)",
    ]
    lat_vals = [10.73, 4.94, 3.65, 3.15, 2.83, 2.58, 2.45]
    lat_cols = [ROSE, "#94A3B8", "#60A5FA", EMERALD, "#3B82F6", BLUE, VIOLET]
    y_pos = np.arange(len(lat_labels))
    hbars = ax4.barh(y_pos, lat_vals, height=0.56, color=lat_cols, zorder=3)
    ax4.invert_yaxis()
    ax4.axvline(3.20, color=ROSE, linestyle="--", linewidth=1.2, zorder=1)
    ax4.text(
        3.40,
        0.52,
        "延迟门禁 ≤ 3.20s",
        fontsize=8.0,
        color=ROSE,
        fontweight="bold",
        va="center",
        bbox={"boxstyle": "round,pad=0.22", "facecolor": "#FFF1F2", "edgecolor": ROSE, "linewidth": 0.7},
        zorder=5,
    )

    for rect, val in zip(hbars, lat_vals, strict=True):
        ax4.text(
            val + 0.18,
            rect.get_y() + rect.get_height() / 2,
            f"{val:.2f} s",
            va="center",
            ha="left",
            fontsize=8.4,
            fontweight="bold",
            color=TEXT_DARK,
            bbox={"boxstyle": "square,pad=0.14", "facecolor": BG, "edgecolor": "none"},
            zorder=5,
        )

    card = FancyBboxPatch(
        (5.55, 2.75),
        6.15,
        3.75,
        boxstyle="round,pad=0.22,rounding_size=0.25",
        facecolor=PANEL_BG,
        edgecolor=BORDER,
        linewidth=1.1,
        zorder=4,
    )
    ax4.add_patch(card)
    ax4.text(5.85, 3.25, "v0.5.1 核心实测与可复现指标", fontsize=9.1, fontweight="bold", color=TEXT_DARK, zorder=5)
    summary_lines = [
        "• LoCoMo 未测 86 题：90.7% (从零) / 91.9% (零重建)",
        "• LongMemEval-S (10 题)：100.0% vs RAG 60.0% (+40pp)",
        "• 离线巩固优化：conv-26 Token -60.4% · 调用 -71.5%",
        "• 淘汰值污染：0.0% · 注入命中率：LongMemEval 100%",
        "• 全量回归：670+ passed, 0 failed (双后端 CI 全绿)",
    ]
    for i, line in enumerate(summary_lines):
        ax4.text(5.85, 3.85 + i * 0.51, line, fontsize=8.0, color=TEXT_MUTED, zorder=5)

    ax4.set_title("D. 首字延迟 TTFT P95（秒，越低越快，较 Full-Context 快 3.4–4.4×）", fontsize=11.8, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax4.set_yticks(y_pos)
    ax4.set_yticklabels(lat_labels, fontsize=8.6, color=TEXT_DARK)
    ax4.set_xlim(0, 12.2)
    ax4.set_xlabel("TTFT P95（秒）", fontsize=9.3, color=TEXT_MUTED)
    ax4.grid(axis="x", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax4.spines[["top", "right"]].set_visible(False)
    ax4.spines[["left", "bottom"]].set_color(BORDER)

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
    ax.text(0.5, 0.964, "MemWeave v0.5.1 · 分层双时态上下文管理与可溯源记忆架构", ha="center", va="center", fontsize=17.5, fontweight="bold", color=TEXT_DARK)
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
        "MemWeave v0.5.1 · LoCoMo-100 从零 88/100（留出 90.0%）| LongMemEval-S 10/10 (100%, +40pp vs RAG) | 离线巩固 -60.4%",
        ha="center", va="center", fontsize=9.1, fontweight="bold", color=BLUE,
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
