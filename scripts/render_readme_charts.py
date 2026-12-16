"""Render high-DPI architecture, benchmark, and performance charts for MemWeave v0.9.0 README."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import numpy as np

OUT_DIR = Path("docs/assets")
OUT_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams["font.sans-serif"] = ["Segoe UI", "DejaVu Sans", "Arial"]
plt.rcParams["axes.unicode_minus"] = False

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


def _box(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fc: str,
    ec: str,
    lw: float = 1.4,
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


def _arrow(ax, p1: tuple[float, float], p2: tuple[float, float], color: str = SLATE, lw: float = 1.6) -> None:
    arr = FancyArrowPatch(
        p1,
        p2,
        arrowstyle="-|>,head_length=6.5,head_width=4.0",
        color=color,
        linewidth=lw,
        zorder=4,
    )
    ax.add_patch(arr)


def render_architecture() -> Path:
    fig = plt.figure(figsize=(16.5, 9.6), dpi=240, facecolor=BG)
    ax = fig.add_axes([0.015, 0.02, 0.97, 0.95], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Header
    ax.text(
        0.5,
        0.968,
        "MemWeave v0.9.0  ·  Local-First Bi-Temporal Memory & Verifiable Retrieval Architecture",
        ha="center",
        va="center",
        fontsize=17,
        fontweight="bold",
        color=TEXT_DARK,
    )
    ax.text(
        0.5,
        0.933,
        "Zero Neo4j  ·  Single-Transaction SQLite (FTS5 + sqlite-vec) / PostgreSQL 16 (GIN + pgvector)  ·  Verbatim [turn:<uuid>] Auditing  ·  Leak-Free as_of",
        ha="center",
        va="center",
        fontsize=10.2,
        color=TEXT_MUTED,
    )

    # Top Strip: Clients & Integrations
    _box(ax, 0.03, 0.815, 0.94, 0.088, fc=SLATE_LIGHT, ec=BORDER, lw=1.2, rad=0.014)
    ax.text(0.048, 0.878, "AGENT & CLIENT ECOSYSTEM", fontsize=9.2, fontweight="bold", color=TEXT_MUTED, va="center")
    clients = [
        ("Codex / Claude Code / Cursor / Antigravity", BLUE_LIGHT, BLUE, 0.048, 0.305),
        ("MCP v2 (11 Tools · Streamable HTTP & stdio)", TEAL_LIGHT, TEAL, 0.368, 0.285),
        ("Python SDK · Studio Console · REST / SSE", VIOLET_LIGHT, VIOLET, 0.668, 0.284),
    ]
    for label, fc, ec, cx, cw in clients:
        _box(ax, cx, 0.826, cw, 0.036, fc=fc, ec=ec, lw=1.1, rad=0.01, zorder=3)
        ax.text(cx + cw / 2, 0.844, label, ha="center", va="center", fontsize=8.8, fontweight="bold", color=TEXT_DARK, zorder=4)

    # Three Core Columns (y: 0.235 -> 0.765)
    # Column 1: Authoritative Bi-Temporal Store
    _box(ax, 0.03, 0.235, 0.295, 0.530, fc=PANEL_BG, ec=BLUE, lw=1.6, rad=0.016)
    ax.text(0.1775, 0.742, "1. Authoritative Store", ha="center", va="center", fontsize=11.6, fontweight="bold", color=BLUE_DARK)
    ax.text(0.1775, 0.712, "SQLite (FTS5 + sqlite-vec)  |  PostgreSQL 16 + pgvector", ha="center", va="center", fontsize=8.3, color=TEXT_MUTED)

    layers = [
        ("Layer A · Bi-Temporal Active Facts", "ADD / UPDATE / RETRACT / SUPERSEDE\nStrict valid_from / valid_to version chains", BLUE_LIGHT, BLUE, 0.565),
        ("Layer B · Cognitive Capsules", "Session Observer V2 + Reflector\nTopic summaries & global_timeline", VIOLET_LIGHT, VIOLET, 0.415),
        ("Layer C · Immutable Raw Turns", "Verbatim text + [turn:<uuid>] + date\nAtomic rollback with FTS & vectors", EMERALD_LIGHT, EMERALD, 0.265),
    ]
    for title, desc, fc, ec, ly in layers:
        _box(ax, 0.048, ly, 0.259, 0.122, fc=fc, ec=ec, lw=1.2, rad=0.012, zorder=3)
        ax.text(0.1775, ly + 0.088, title, ha="center", va="center", fontsize=9.1, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.1775, ly + 0.038, desc, ha="center", va="center", fontsize=8.0, color=TEXT_MUTED, linespacing=1.35, zorder=4)

    # Column 2: Multi-Channel Retrieval & Bridge
    _box(ax, 0.355, 0.235, 0.300, 0.530, fc=PANEL_BG, ec=VIOLET, lw=1.6, rad=0.016)
    ax.text(0.505, 0.742, "2. Retrieval & Context Bridge", ha="center", va="center", fontsize=11.6, fontweight="bold", color=VIOLET)
    ax.text(0.505, 0.712, "Offline-First Core  +  Opt-In Semantic & Cognitive Tiers", ha="center", va="center", fontsize=8.3, color=TEXT_MUTED)

    ret_boxes = [
        ("Lexical + On-Device CPU ONNX Dense", "SQLite FTS5 BM25 + Calibrated E5 / BGE-M3\n27.3x faster than Qdrant Local at 10k turns", BLUE_LIGHT, BLUE, 0.586, 0.092),
        ("Multi-View Planner + Listwise", "1-3 complementary sub-queries (opt-in)\nTop-30 pool selection with snippet context", VIOLET_LIGHT, VIOLET, 0.474, 0.092),
        ("Derived-to-Raw Back-Seeding (U3)", "Bridges Layer A/B hits back to L3 turns\nSolves zero-lexical-overlap paraphrases", AMBER_LIGHT, AMBER, 0.362, 0.092),
        ("Role-Agnostic ±1 Neighbors (U2)", "Same-session context window for human chats\nStrict scope, as_of & speaker-conflict checks", TEAL_LIGHT, TEAL, 0.250, 0.092),
    ]
    for title, desc, fc, ec, ry, bh in ret_boxes:
        _box(ax, 0.373, ry, 0.264, bh, fc=fc, ec=ec, lw=1.15, rad=0.011, zorder=3)
        ax.text(0.505, ry + bh * 0.69, title, ha="center", va="center", fontsize=8.8, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.505, ry + bh * 0.28, desc, ha="center", va="center", fontsize=7.6, color=TEXT_MUTED, linespacing=1.28, zorder=4)

    # Column 3: Hard Invariants & Two-Pass Packing
    _box(ax, 0.685, 0.235, 0.285, 0.530, fc=PANEL_BG, ec=EMERALD, lw=1.6, rad=0.016)
    ax.text(0.8275, 0.742, "3. Verification & Packing", ha="center", va="center", fontsize=11.6, fontweight="bold", color=EMERALD_DARK)
    ax.text(0.8275, 0.712, "Hard Security Boundaries  ·  Token-Budget Driven", ha="center", va="center", fontsize=8.3, color=TEXT_MUTED)

    ver_boxes = [
        ("Hard Authority & Temporal Guards", "can_cite_source + tenant isolation\n712x faster inactive_source_turn_ids (43.8 ms)\nZero future leaks across 9,100+ as_of checks", ROSE_LIGHT, ROSE, 0.548, 0.138),
        ("Two-Pass Priority Packing (U1)", "Pass 1: Primary anchors (max 2 / session)\nPass 2: Elastic backfill & ±1 neighbors\nHard token ceiling (1,800 / 4,800 tok)", EMERALD_LIGHT, EMERALD, 0.390, 0.138),
        ("Grounded Context Packet", "Chronological dates + step tags\n100% verifiable [turn:<uuid>] citations\nOne-click source audit via MCP / SDK", BLUE_LIGHT, BLUE, 0.252, 0.118),
    ]
    for title, desc, fc, ec, vy, vh in ver_boxes:
        _box(ax, 0.703, vy, 0.249, vh, fc=fc, ec=ec, lw=1.2, rad=0.011, zorder=3)
        ax.text(0.8275, vy + vh * 0.77, title, ha="center", va="center", fontsize=8.9, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.8275, vy + vh * 0.34, desc, ha="center", va="center", fontsize=7.7, color=TEXT_MUTED, linespacing=1.32, zorder=4)

    # Flow Arrows
    _arrow(ax, (0.1775, 0.815), (0.1775, 0.768), color=BLUE, lw=1.8)
    _arrow(ax, (0.8275, 0.768), (0.8275, 0.815), color=EMERALD, lw=1.8)
    _arrow(ax, (0.328, 0.500), (0.352, 0.500), color=SLATE, lw=2.0)
    _arrow(ax, (0.658, 0.500), (0.682, 0.500), color=SLATE, lw=2.0)

    # Bottom Strip: 7 Opt-In Presets
    _box(ax, 0.03, 0.045, 0.94, 0.145, fc=PANEL_BG, ec=BORDER, lw=1.3, rad=0.014)
    ax.text(
        0.048,
        0.165,
        "7 OPT-IN LOCAL PRESETS (MEMWEAVE_LOCAL_PRESET · default empty = pure offline BM25)",
        fontsize=9.2,
        fontweight="bold",
        color=TEXT_DARK,
        va="center",
    )
    presets = [
        ("local-fast", "Offline BM25\n0 model · 0 cloud", SLATE_LIGHT, SLATE),
        ("local-hybrid", "Offline E5 Hybrid\n0 cloud calls", BLUE_LIGHT, BLUE),
        ("query-pro", "0-Write E5 Pro\n88% LME blind", EMERALD_LIGHT, EMERALD),
        ("query-pro-bge", "0-Write BGE-M3\n74% conv-50 · -79% tok", TEAL_LIGHT, TEAL),
        ("cognitive-offline", "0-Query LLM\n82% LME blind", AMBER_LIGHT, AMBER),
        ("cognitive-full", "E5 Full Cognitive\n86% LME · 9/16 MH", VIOLET_LIGHT, VIOLET),
        ("cognitive-compact", "Experimental\n-57% write cost", ROSE_LIGHT, ROSE),
    ]
    pw = 0.118
    gap = 0.0145
    start_x = 0.045
    for idx, (name, sub, fc, ec) in enumerate(presets):
        px = start_x + idx * (pw + gap)
        _box(ax, px, 0.062, pw, 0.082, fc=fc, ec=ec, lw=1.15, rad=0.01, zorder=3)
        ax.text(px + pw / 2, 0.121, name, ha="center", va="center", fontsize=8.3, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(px + pw / 2, 0.084, sub, ha="center", va="center", fontsize=7.2, color=TEXT_MUTED, linespacing=1.25, zorder=4)

    out = OUT_DIR / "architecture.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def render_benchmarks() -> Path:
    fig = plt.figure(figsize=(16.5, 11.2), dpi=240, facecolor=BG)
    fig.suptitle(
        "MemWeave v0.9.0  ·  Locked-Code Unseen Blind Benchmarks (LongMemEval-S & LoCoMo)",
        fontsize=17,
        fontweight="bold",
        color=TEXT_DARK,
        y=0.972,
    )
    fig.text(
        0.5,
        0.932,
        "Unified model deepseek-v4.1-flash-1214 (thinking reader max_tokens=8192)  ·  Anonymous blind judge  ·  0 source mismatches  ·  0 future leaks",
        ha="center",
        fontsize=10.2,
        color=TEXT_MUTED,
    )

    gs = fig.add_gridspec(2, 2, left=0.058, right=0.972, top=0.875, bottom=0.075, wspace=0.23, hspace=0.35)

    # ── Panel A: LongMemEval-S 50-Q Zero-Overlap Blind ──────────────────────
    ax1 = fig.add_subplot(gs[0, 0])
    ax1.set_facecolor(BG)
    lme_labels = [
        "No-Memory\n(Lower Bound)",
        "Base-MCP\n(Default BM25)",
        "V09-Offline\n(0 Query LLM)",
        "V09-Full\n(E5 Cognitive)",
        "V09-QueryOnly\n(0 Write LLM)",
    ]
    lme_vals = [2.0, 30.0, 82.0, 86.0, 88.0]
    lme_colors = [SLATE, "#94A3B8", AMBER, VIOLET, EMERALD]
    x1 = np.arange(len(lme_labels))
    bars1 = ax1.bar(x1, lme_vals, width=0.56, color=lme_colors, zorder=3)
    bars1[-1].set_edgecolor("#064E3B")
    bars1[-1].set_linewidth(1.4)

    for idx, bar in enumerate(bars1):
        h = bar.get_height()
        frac = ["1/50", "15/50", "41/50", "43/50", "44/50"][idx]
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            h + 1.8,
            f"{h:.0f}%\n({frac})",
            ha="center",
            va="bottom",
            fontsize=8.3,
            fontweight="bold",
            color=EMERALD_DARK if idx == 4 else TEXT_DARK,
        )

    ax1.set_title("A. LongMemEval-S 50-Q Zero-Overlap Blind (100k-tok Archives)", fontsize=11.4, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax1.set_xticks(x1)
    ax1.set_xticklabels(lme_labels, fontsize=8.4, color=TEXT_DARK)
    ax1.set_ylim(0, 112)
    ax1.set_ylabel("Blind Accuracy (%)", fontsize=9.2, color=TEXT_MUTED)
    ax1.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax1.spines[["top", "right"]].set_visible(False)
    ax1.spines[["left", "bottom"]].set_color(BORDER)
    ax1.annotate(
        "+58 pp vs Base-MCP (p = 1.16e-10)\n41/43 verbatim · 9/9 knowledge-update · ¥0 write",
        xy=(4, 97.5),
        xytext=(0.75, 100.5),
        fontsize=8.0,
        fontweight="bold",
        color=EMERALD_DARK,
        bbox={"boxstyle": "round,pad=0.32", "facecolor": EMERALD_LIGHT, "edgecolor": EMERALD, "linewidth": 0.9},
        arrowprops={"arrowstyle": "->", "color": EMERALD_DARK, "lw": 1.3, "connectionstyle": "arc3,rad=-0.08"},
        zorder=5,
    )

    # ── Panel B: LoCoMo conv-50 First-Time-Indexed 100-Q Blind ──────────────
    ax2 = fig.add_subplot(gs[0, 1])
    ax2.set_facecolor(BG)
    c50_labels = [
        "T1 R4-QueryPro\n(Pre-Elastic)",
        "T4 U-Full-E5\n(135 MB Cognitive)",
        "T5 U-QueryPro-BGE\n(0 Write LLM)",
        "T0 Full-Context\n(22.7k Full Text)",
    ]
    strict_scores = [68, 72, 74, 79]
    sens_scores = [69, 75, 75, 79]
    x2 = np.arange(len(c50_labels))
    w2 = 0.35
    b_s = ax2.bar(x2 - w2 / 2, strict_scores, w2, label="Strict Score (bracket-enforced)", color=[SLATE, VIOLET, TEAL, BLUE], zorder=3)
    b_f = ax2.bar(x2 + w2 / 2, sens_scores, w2, label="Format Sensitivity (UUID visible)", color=["#CBD5E1", VIOLET_LIGHT, TEAL_LIGHT, BLUE_LIGHT], edgecolor=[SLATE, VIOLET, TEAL, BLUE], linewidth=1.1, zorder=3)

    for bar in b_s:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.2, f"{h}%", ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=TEXT_DARK)
    for bar in b_f:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.2, f"{h}%", ha="center", va="bottom", fontsize=8.1, color=TEXT_MUTED, fontweight="bold")

    ax2.set_title("B. LoCoMo conv-50 First-Indexed 100-Q Blind (Zero Code Change)", fontsize=11.4, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax2.set_xticks(x2)
    ax2.set_xticklabels(c50_labels, fontsize=8.4, color=TEXT_DARK)
    ax2.set_ylim(0, 108)
    ax2.set_ylabel("Accuracy (%, Natural Dist.)", fontsize=9.2, color=TEXT_MUTED)
    ax2.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax2.spines[["top", "right"]].set_visible(False)
    ax2.spines[["left", "bottom"]].set_color(BORDER)
    ax2.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=8.2, loc="upper left")
    ax2.annotate(
        "93.7%–94.9% of Full-Context\nat -79.0% input tokens (¥0 write)",
        xy=(2, 79.5),
        xytext=(0.85, 89.5),
        fontsize=8.0,
        fontweight="bold",
        color=TEAL,
        bbox={"boxstyle": "round,pad=0.30", "facecolor": TEAL_LIGHT, "edgecolor": TEAL, "linewidth": 0.9},
        arrowprops={"arrowstyle": "->", "color": TEAL, "lw": 1.3, "connectionstyle": "arc3,rad=0.12"},
        zorder=5,
    )

    # ── Panel C: Accuracy vs Reading Input Compression Pareto ───────────────
    ax3 = fig.add_subplot(gs[1, 0])
    ax3.set_facecolor(BG)
    ax3.axvspan(0, 26, color=EMERALD_LIGHT, alpha=0.25, zorder=0)
    ax3.axvline(26, color=EMERALD, linestyle="--", linewidth=1.1, zorder=1)
    ax3.text(13, 61.5, "75%–95% Input\nToken Savings Zone", ha="center", va="bottom", fontsize=8.2, fontweight="bold", color=EMERALD_DARK)

    # Plot conv-50 (circles) and 3-conv Dev100 (squares)
    pts_c50 = [
        (5.14, 68, "T1 Pre-Elastic (conv-50)", SLATE, (-2, -15)),
        (21.47, 72, "T4 U-Full-E5 (conv-50: 72 / 75*)", VIOLET, (22, -10)),
        (21.02, 74, "T5 U-QueryPro-BGE (conv-50: 74 / 75*)", TEAL, (22, 2)),
        (100.0, 79, "T0 Full-Context (conv-50: 79)", BLUE, (-148, 6)),
    ]
    pts_dev = [
        (22.45, 78, "U-Full-E5 (3-conv: 78 = ties T0)", VIOLET, (18, 6)),
        (20.80, 77, "U-QueryPro-BGE (3-conv: 77)", TEAL, (22, -7)),
        (100.0, 78, "Full-Context (3-conv: 78)", BLUE, (-132, -15)),
    ]
    for px, py, lbl, col, ofs in pts_c50:
        ax3.scatter([px], [py], s=95, color=col, marker="o", edgecolor=TEXT_DARK, linewidth=0.9, zorder=4)
        ax3.annotate(
            lbl, (px, py), xytext=ofs, textcoords="offset points", fontsize=7.6, fontweight="bold", color=TEXT_DARK,
            bbox={"boxstyle": "round,pad=0.15", "facecolor": BG, "edgecolor": "none", "alpha": 0.82}, zorder=5,
        )
    for px, py, lbl, col, ofs in pts_dev:
        ax3.scatter([px], [py], s=85, color=col, marker="s", alpha=0.85, edgecolor=TEXT_DARK, linewidth=0.8, zorder=4)
        ax3.annotate(
            lbl, (px, py), xytext=ofs, textcoords="offset points", fontsize=7.4, color=TEXT_MUTED,
            bbox={"boxstyle": "round,pad=0.15", "facecolor": BG, "edgecolor": "none", "alpha": 0.82}, zorder=5,
        )

    ax3.scatter([], [], s=75, color=TEXT_MUTED, marker="o", label="conv-50 Blind (100 Q)")
    ax3.scatter([], [], s=70, color=TEXT_MUTED, marker="s", label="3-Conv Natural Set (100 Q)")
    ax3.set_title("C. Accuracy vs. Reading Input Share (LoCoMo Pareto Frontier)", fontsize=11.4, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax3.set_xlabel("Reading Input Tokens Relative to Full-Context (%)", fontsize=9.2, color=TEXT_MUTED)
    ax3.set_ylabel("Strict Blind Accuracy (%)", fontsize=9.2, color=TEXT_MUTED)
    ax3.set_xlim(0, 108)
    ax3.set_ylim(60, 84)
    ax3.grid(color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax3.spines[["top", "right"]].set_visible(False)
    ax3.spines[["left", "bottom"]].set_color(BORDER)
    ax3.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=8.0, loc="lower right")

    # ── Panel D: conv-50 Key Capabilities & Recall Funnel ───────────────────
    ax4 = fig.add_subplot(gs[1, 1])
    ax4.set_facecolor(BG)
    cats = ["Cat 1\nMulti-Hop\n(16 Q)", "Cat 2\nTemporal\n(16 Q)", "Cat 5\nAbstention\n(22 Q)", "Cat 1–4\nRecall Rate\n(1 − S1/76)"]
    t1_cat = [5 / 16 * 100, 8 / 16 * 100, 20 / 22 * 100, (76 - 14) / 76 * 100]
    t4_cat = [9 / 16 * 100, 10 / 16 * 100, 20 / 22 * 100, (76 - 11) / 76 * 100]
    t5_cat = [8 / 16 * 100, 11 / 16 * 100, 20 / 22 * 100, (76 - 5) / 76 * 100]
    t0_cat = [9 / 16 * 100, 12 / 16 * 100, 19 / 22 * 100, 100.0]

    x4 = np.arange(len(cats))
    w4 = 0.19
    series = [
        (t1_cat, "T1 Pre-Elastic", "#94A3B8", -1.5 * w4),
        (t4_cat, "T4 U-Full-E5", VIOLET, -0.5 * w4),
        (t5_cat, "T5 U-QueryPro-BGE", TEAL, 0.5 * w4),
        (t0_cat, "T0 Full-Context", BLUE, 1.5 * w4),
    ]
    for vals, lbl, col, shift in series:
        bs = ax4.bar(x4 + shift, vals, w4, label=lbl, color=col, zorder=3)
        for bar in bs:
            h = bar.get_height()
            ax4.text(bar.get_x() + bar.get_width() / 2, h + 1.2, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=TEXT_DARK)

    ax4.set_title("D. conv-50 Category Breakdown & S1 Recall Leap", fontsize=11.4, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax4.set_xticks(x4)
    ax4.set_xticklabels(cats, fontsize=8.4, color=TEXT_DARK)
    ax4.set_ylim(0, 116)
    ax4.set_ylabel("Rate (%)", fontsize=9.2, color=TEXT_MUTED)
    ax4.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax4.spines[["top", "right"]].set_visible(False)
    ax4.spines[["left", "bottom"]].set_color(BORDER)
    ax4.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=7.8, ncol=2, loc="upper left")

    fig.text(
        0.5,
        0.022,
        "*Format sensitivity restores bracket-only citation misses (UUID visible & semantically verified). All runs had 0 blank answers, 0 future leaks, and 100% SQLite/PG16 parity.",
        ha="center",
        fontsize=8.6,
        color=TEXT_MUTED,
    )

    out = OUT_DIR / "benchmarks.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def render_performance() -> Path:
    fig = plt.figure(figsize=(16.5, 6.4), dpi=240, facecolor=BG)
    fig.suptitle(
        "MemWeave v0.9.0  ·  On-Device Vector Engine & Large-Archive Engineering Performance",
        fontsize=16.5,
        fontweight="bold",
        color=TEXT_DARK,
        y=0.962,
    )
    fig.text(
        0.5,
        0.902,
        "Pure CPU execution (no GPU / no external vector server)  ·  100% Exact Top-20 Match vs NumPy  ·  SQLite / PostgreSQL 16 1,000-Batch 0-Diff Parity",
        ha="center",
        fontsize=10.0,
        color=TEXT_MUTED,
    )

    gs = fig.add_gridspec(1, 2, left=0.062, right=0.968, top=0.815, bottom=0.14, wspace=0.23)

    # ── Panel A: sqlite-vec vs Qdrant Local (log scale) ─────────────────────
    ax1 = fig.add_subplot(gs[0, 0])
    ax1.set_facecolor(BG)
    scales = ["1k Turns", "10k Turns", "50k Turns"]
    svec = [1.35, 5.16, 24.72]
    qdrant = [15.48, 140.84, 668.82]
    speedups = ["11.4x", "27.3x", "27.1x"]
    x = np.arange(len(scales))
    w = 0.35

    b1 = ax1.bar(x - w / 2, svec, w, label="sqlite-vec (In-DB Single Transaction)", color=EMERALD, zorder=3)
    b2 = ax1.bar(x + w / 2, qdrant, w, label="Qdrant Local (Embedded)", color="#94A3B8", zorder=3)

    ax1.set_yscale("log")
    ax1.set_ylim(0.6, 2600)
    for idx in range(len(scales)):
        ax1.text(b1[idx].get_x() + w / 2, svec[idx] * 1.18, f"{svec[idx]:.2f} ms", ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=EMERALD_DARK)
        ax1.text(b2[idx].get_x() + w / 2, qdrant[idx] * 1.15, f"{qdrant[idx]:.2f} ms", ha="center", va="bottom", fontsize=8.2, color=TEXT_MUTED, fontweight="bold")
        ax1.annotate(
            f"{speedups[idx]} faster",
            xy=(x[idx] - w / 2, svec[idx] * 1.65),
            xytext=(x[idx], np.sqrt(svec[idx] * qdrant[idx]) * 1.55),
            ha="center",
            fontsize=8.2,
            fontweight="bold",
            color=EMERALD_DARK,
            bbox={"boxstyle": "round,pad=0.25", "facecolor": EMERALD_LIGHT, "edgecolor": EMERALD, "linewidth": 0.8},
            zorder=5,
        )

    ax1.set_title("A. 384-d E5 Top-20 Hot Search P95 Latency (Log Scale, Lower Is Better)", fontsize=11.0, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax1.set_xticks(x)
    ax1.set_xticklabels(scales, fontsize=9.2, color=TEXT_DARK, fontweight="bold")
    ax1.set_ylabel("P95 Latency (ms, log scale)", fontsize=9.2, color=TEXT_MUTED)
    ax1.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax1.spines[["top", "right"]].set_visible(False)
    ax1.spines[["left", "bottom"]].set_color(BORDER)
    ax1.legend(frameon=True, facecolor=PANEL_BG, edgecolor=GRID, fontsize=8.4, loc="upper left")
    ax1.text(
        0.02,
        0.74,
        "50k Footprint:\nRAM 514.8 → 131.9 MiB (-74%)\nDisk 200.0 → 86.1 MiB (-57%)",
        transform=ax1.transAxes,
        ha="left",
        va="top",
        fontsize=7.9,
        fontweight="bold",
        color=TEXT_DARK,
        bbox={"boxstyle": "round,pad=0.32", "facecolor": PANEL_BG, "edgecolor": BORDER, "linewidth": 0.9},
        zorder=6,
    )

    # ── Panel B: 712x Large-Archive Fix & 10k Hot Recall ────────────────────
    ax2 = fig.add_subplot(gs[0, 1])
    ax2.set_facecolor(BG)
    ops = [
        "3,600-Fact _slots_v2\n(Before W1 Fix)",
        "3,600-Fact _slots_v2\n(v0.9.0 MATERIALIZED)",
        "10k Auto Hook\nHybrid Recall P95",
        "10k Active MCP\nHybrid Recall P95",
    ]
    lat = [31190.0, 43.8, 52.2, 84.6]
    cols = [ROSE, EMERALD, BLUE, VIOLET]
    y = np.arange(len(ops))
    bars = ax2.barh(y, lat, height=0.52, color=cols, zorder=3)

    ax2.set_xscale("log")
    ax2.set_xlim(1, 140000)
    ax2.invert_yaxis()
    ax2.axvline(100, color=BLUE, linestyle="--", linewidth=1.0, alpha=0.7, zorder=1)
    ax2.axvline(150, color=VIOLET, linestyle=":", linewidth=1.1, alpha=0.8, zorder=1)
    ax2.text(88, 3.43, "100 ms", fontsize=7.6, color=BLUE, ha="right", va="bottom", fontweight="bold")
    ax2.text(170, 3.43, "150 ms", fontsize=7.6, color=VIOLET, ha="left", va="bottom", fontweight="bold")

    for idx, bar in enumerate(bars):
        w_val = bar.get_width()
        label_txt = f"{w_val / 1000:.2f} s" if w_val >= 1000 else f"{w_val:.1f} ms"
        if idx == 1:
            label_txt += "  (712x speedup!)"
        ax2.text(
            w_val * 1.18,
            bar.get_y() + bar.get_height() / 2,
            label_txt,
            ha="left",
            va="center",
            fontsize=8.6,
            fontweight="bold",
            color=ROSE if idx == 0 else (EMERALD_DARK if idx == 1 else TEXT_DARK),
        )

    ax2.set_title("B. Large-Archive Query Fix & 10k Hybrid Recall P95 (Log Scale)", fontsize=11.0, fontweight="bold", color=TEXT_DARK, loc="left", pad=10)
    ax2.set_yticks(y)
    ax2.set_yticklabels(ops, fontsize=8.8, color=TEXT_DARK, fontweight="bold")
    ax2.set_xlabel("P95 Latency (ms, log scale)", fontsize=9.2, color=TEXT_MUTED)
    ax2.grid(axis="x", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax2.spines[["top", "right"]].set_visible(False)
    ax2.spines[["left", "bottom"]].set_color(BORDER)

    out = OUT_DIR / "performance.png"
    fig.savefig(out, dpi=240, facecolor=BG)
    plt.close(fig)
    return out


def main() -> None:
    paths = [render_architecture(), render_benchmarks(), render_performance()]
    for path in paths:
        print(f"Rendered {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
