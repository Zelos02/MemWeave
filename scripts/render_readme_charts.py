"""Render 5 high-DPI bilingual (ZH & EN, 10 PNGs total) charts for MemWeave v1.0.1 README."""

from __future__ import annotations

from pathlib import Path
import warnings

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle
import numpy as np

OUT_DIR = Path(__file__).resolve().parents[1] / "docs/assets"
OUT_DIR.mkdir(parents=True, exist_ok=True)
DPI = 280
CANVAS_SCALE = 0.80  # Tighter logical inches + 280 DPI => +25% visual font size at ~3760px 4K width
FONT_BOOST = 0.55    # Additional mild lift for small labels (auto-fitted against box bounds)

# Executive light palette
BG = "#FFFFFF"
PANEL_BG = "#F8FAFC"
BORDER = "#CBD5E1"
GRID = "#E2E8F0"
DARK_BG = "#0F172A"
TEXT_DARK = "#0F172A"
TEXT_BODY = "#334155"
TEXT_MUTED = "#475569"

BLUE = "#2563EB"
BLUE_DARK = "#1D4ED8"
BLUE_LIGHT = "#DBEAFE"

EMERALD = "#059669"
EMERALD_DARK = "#047857"
EMERALD_LIGHT = "#D1FAE5"

TEAL = "#0D9488"
TEAL_DARK = "#0F766E"
TEAL_LIGHT = "#CCFBF1"

VIOLET = "#7C3AED"
VIOLET_DARK = "#6D28D9"
VIOLET_LIGHT = "#EDE9FE"

AMBER = "#D97706"
AMBER_DARK = "#B45309"
AMBER_LIGHT = "#FEF3C7"

ROSE = "#E11D48"
ROSE_DARK = "#BE123C"
ROSE_LIGHT = "#FFE4E6"

SLATE = "#64748B"
SLATE_LIGHT = "#F1F5F9"


def _set_fonts(lang: str) -> str:
    families = {f.name for f in font_manager.fontManager.ttflist}
    choices = (
        ["Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC", "SimHei"]
        if lang == "zh"
        else ["Segoe UI", "DejaVu Sans", "Arial"]
    )
    selected = next((name for name in choices if name in families), None)
    if not selected:
        raise RuntimeError(f"Install one of {choices} before rendering")
    plt.rcParams["font.sans-serif"] = [selected, "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return selected


def _make_fig(w_in: float, h_in: float):
    """Create a scaled high-DPI figure with automatic box-fit text tracking."""
    fig = plt.figure(figsize=(w_in * CANVAS_SCALE, h_in * CANVAS_SCALE), dpi=DPI, facecolor=BG)
    fig._mw_fit_specs = []
    fig._mw_boxes = []
    return fig


def _box(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fc: str,
    ec: str,
    lw: float = 1.5,
    rad: float = 0.014,
    zorder: int = 2,
) -> FancyBboxPatch:
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle=f"round,pad=0.0,rounding_size={rad}",
        facecolor=fc,
        edgecolor=ec,
        linewidth=lw,
        zorder=zorder,
    )
    ax.add_patch(patch)
    if hasattr(ax.figure, "_mw_boxes"):
        ax.figure._mw_boxes.append((ax, x, y, w, h, zorder))
    return patch


def _pill(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    *,
    fc: str,
    ec: str,
    tc: str,
    fontsize: float = 9.5,
    bold: bool = True,
    zorder: int = 4,
) -> None:
    _box(ax, x, y, w, h, fc=fc, ec=ec, lw=1.1, rad=min(h * 0.42, 0.012), zorder=zorder)
    t = ax.text(
        x + w / 2,
        y + h / 2,
        text,
        ha="center",
        va="center",
        fontsize=fontsize + FONT_BOOST,
        fontweight="bold" if bold else "normal",
        color=tc,
        zorder=zorder + 1,
    )
    if hasattr(ax.figure, "_mw_fit_specs"):
        ax.figure._mw_fit_specs.append((ax, t, x, y, w, h, 0.004, 0.002))


def _arrow(
    ax,
    p1: tuple[float, float],
    p2: tuple[float, float],
    color: str = SLATE,
    lw: float = 2.1,
    zorder: int = 5,
) -> None:
    ax.add_patch(
        FancyArrowPatch(
            p1,
            p2,
            arrowstyle="-|>,head_length=7.5,head_width=4.8",
            color=color,
            linewidth=lw,
            zorder=zorder,
        )
    )


def _auto_fit_all_text(fig) -> tuple[int, int]:
    """Ensure every text stays cleanly inside its containing box & figure canvas (0 overflow)."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bbox = fig.bbox
    fitted = 0
    checked = 0

    # 1) Mild global boost for small non-pill texts on layout axes (0..1 coords)
    pill_texts = {spec[1] for spec in getattr(fig, "_mw_fit_specs", [])}
    for ax in fig.axes:
        is_layout = ax.get_xlim() == (0.0, 1.0) and ax.get_ylim() == (0.0, 1.0)
        for t in ax.texts:
            if t in pill_texts or not t.get_text().strip():
                continue
            fs = t.get_fontsize()
            if is_layout and fs <= 11.5:
                t.set_fontsize(fs + FONT_BOOST)
            elif not is_layout and fs <= 11.0:
                t.set_fontsize(fs + 0.5)

    # 2) Fit every explicit pill text strictly inside its pill bounds
    for ax, t, x, y, w, h, pad_x, pad_y in getattr(fig, "_mw_fit_specs", []):
        checked += 1
        p0 = ax.transData.transform((x + pad_x, y + pad_y))
        p1 = ax.transData.transform((x + w - pad_x, y + h - pad_y))
        max_w = max(p1[0] - p0[0], 10.0)
        max_h = max(p1[1] - p0[1], 8.0)
        while t.get_fontsize() > 6.5:
            bb = t.get_window_extent(renderer=renderer)
            if bb.width <= max_w and bb.height <= max_h:
                break
            t.set_fontsize(t.get_fontsize() - 0.25)
            fitted += 1

    # 3) Fit every layout text inside its smallest enclosing box & figure margins
    boxes_by_ax: dict = {}
    for ax, x, y, w, h, z in getattr(fig, "_mw_boxes", []):
        boxes_by_ax.setdefault(ax, []).append((x, y, w, h, w * h))

    for ax in fig.axes:
        if not (ax.get_xlim() == (0.0, 1.0) and ax.get_ylim() == (0.0, 1.0)):
            continue
        ax_boxes = boxes_by_ax.get(ax, [])
        for t in ax.texts:
            if t in pill_texts or not t.get_text().strip():
                continue
            checked += 1
            tx, ty = t.get_position()
            # Find smallest enclosing box whose bounds contain anchor point
            enclosing = [b for b in ax_boxes if b[0] <= tx <= b[0] + b[2] and b[1] <= ty <= b[1] + b[3]]
            if enclosing:
                bx, by, bw, bh, _ = min(enclosing, key=lambda b: b[4])
                # Skip tiny decorative accent strips
                if bh >= 0.030 and bw >= 0.08:
                    p0 = ax.transData.transform((bx + 0.005, by + 0.003))
                    p1 = ax.transData.transform((bx + bw - 0.005, by + bh - 0.003))
                    while t.get_fontsize() > 6.8:
                        bb = t.get_window_extent(renderer=renderer)
                        if bb.x0 >= p0[0] and bb.x1 <= p1[0] and bb.y0 >= p0[1] and bb.y1 <= p1[1]:
                            break
                        t.set_fontsize(t.get_fontsize() - 0.25)
                        fitted += 1
            # Always enforce canvas boundary margin (>= 12px)
            while t.get_fontsize() > 6.8:
                bb = t.get_window_extent(renderer=renderer)
                if bb.x0 >= 12 and bb.x1 <= fig_bbox.width - 12 and bb.y0 >= 10 and bb.y1 <= fig_bbox.height - 10:
                    break
                t.set_fontsize(t.get_fontsize() - 0.25)
                fitted += 1

    return checked, fitted


def _save(fig, name: str, lang: str, font: str) -> Path:
    path = OUT_DIR / f"{name}_{lang}.png"
    checked, fitted = _auto_fit_all_text(fig)
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        fig.savefig(path, dpi=DPI, facecolor=BG, metadata={"Software": "MemWeave v1.0.1 README charts"})
    plt.close(fig)
    print(f"[ok] {path.name:<34} font={font}  size={path.stat().st_size // 1024} KB  checked={checked} auto_fit={fitted}")
    return path


def _header(ax, title: str, subtitle: str, tag: str, *, y_title: float = 0.954, y_sub: float = 0.910) -> None:
    _box(ax, 0.018, 0.986, 0.964, 0.008, fc=TEAL, ec=TEAL, lw=0, rad=0.003, zorder=3)
    _pill(ax, 0.022, y_title - 0.015, 0.122, 0.032, tag, fc=TEAL_LIGHT, ec=TEAL, tc=TEAL_DARK, fontsize=9.6)
    ax.text(
        0.500,
        y_title,
        title,
        ha="center",
        va="center",
        fontsize=19.2,
        fontweight="bold",
        color=TEXT_DARK,
        zorder=4,
    )
    ax.text(
        0.50,
        y_sub,
        subtitle,
        ha="center",
        va="center",
        fontsize=11.6,
        color=TEXT_MUTED,
        zorder=4,
    )


# ---------------------------------------------------------------------------
# 1. Workflow: Coral -> Jade decision correction, concurrency & as_of audit
# ---------------------------------------------------------------------------
def render_workflow_correction(lang: str) -> Path:
    font = _set_fonts(lang)
    zh = lang == "zh"

    fig = _make_fig(16.8, 9.4)
    ax = fig.add_axes([0.010, 0.014, 0.980, 0.972], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    _header(
        ax,
        "决策更正全生命周期：Coral → Jade、并发拦截与时空回溯"
        if zh
        else "Decision Correction Lifecycle: Coral → Jade, Concurrency & as_of",
        "一条零密钥、断网可复验的 Coding Agent 记忆闭环（对应 scripts/smoke_local.py --summary 六步实测）"
        if zh
        else "A zero-key, offline-verifiable coding agent memory loop (verified live in scripts/smoke_local.py --summary)",
        "v1.0.1 · 01",
        y_title=0.950,
        y_sub=0.903,
    )

    # Top timeline track bar
    _box(ax, 0.022, 0.782, 0.956, 0.096, fc=SLATE_LIGHT, ec=BORDER, lw=1.3, rad=0.014)
    ax.text(
        0.042,
        0.860,
        "权威状态槽演进  slot_key = pearl_build" if zh else "AUTHORITATIVE SLOT EVOLUTION  slot_key = pearl_build",
        fontsize=10.5,
        fontweight="bold",
        color=TEXT_MUTED,
        va="center",
    )
    ax.text(
        0.958,
        0.860,
        "原话表 turns 只追加不改写 · 版本变更原子落库"
        if zh
        else "Append-only turns · atomic version transitions in SQLite",
        fontsize=9.8,
        color=TEXT_MUTED,
        ha="right",
        va="center",
    )

    # Slot evolution pills inside top bar
    _pill(
        ax,
        0.042,
        0.795,
        0.215,
        0.034,
        "v1  Coral  (t1 · 随后 superseded)" if zh else "v1  Coral  (t1 · later superseded)",
        fc=AMBER_LIGHT,
        ec=AMBER,
        tc=AMBER_DARK,
        fontsize=9.6,
    )
    _arrow(ax, (0.264, 0.812), (0.342, 0.812), color=BLUE, lw=2.2)
    ax.text(0.303, 0.824, "expected_version=1", ha="center", va="bottom", fontsize=8.3, fontweight="bold", color=BLUE_DARK)

    _pill(
        ax,
        0.349,
        0.795,
        0.210,
        0.034,
        "v2  Jade  (t2 · 当前 active)" if zh else "v2  Jade  (t2 · current active)",
        fc=EMERALD_LIGHT,
        ec=EMERALD,
        tc=EMERALD_DARK,
        fontsize=9.6,
    )
    _arrow(ax, (0.566, 0.812), (0.630, 0.812), color=ROSE, lw=2.0)
    _pill(
        ax,
        0.636,
        0.795,
        0.155,
        0.034,
        "过期/并发冲突 → 拦截" if zh else "Stale / race → blocked",
        fc=ROSE_LIGHT,
        ec=ROSE,
        tc=ROSE_DARK,
        fontsize=9.4,
    )
    _arrow(ax, (0.798, 0.812), (0.835, 0.812), color=VIOLET, lw=2.0)
    _pill(
        ax,
        0.841,
        0.795,
        0.118,
        0.034,
        "冷重启后仍可查" if zh else "Survives restart",
        fc=VIOLET_LIGHT,
        ec=VIOLET,
        tc=VIOLET_DARK,
        fontsize=9.4,
    )

    # 4 Main Step Cards (y: 0.165 -> 0.755)
    cards = (
        [
            (
                "STEP 1",
                "写入与版本更正",
                "Session A · 同任务两次写入",
                BLUE,
                BLUE_LIGHT,
                BLUE_DARK,
                [
                    ("1. 写入初始决定 v1", "ingest_agent_event\nslot_key='pearl_build' → Coral", PANEL_BG, BORDER),
                    ("2. 带版本锁更正 v2", "expected_version=1\n更新为 Jade，v1 标 superseded", BLUE_LIGHT, BLUE),
                    ("3. 原话不可变留档", "两条发言均写入 turns 表\n各自绑定唯一 [turn:<uuid>]", PANEL_BG, BORDER),
                ],
                "关键保障：旧决策不静默覆盖，变更链完整可查",
            ),
            (
                "STEP 2",
                "过期拦截与冷重启",
                "Session B · 并发压测 + 进程重启",
                ROSE,
                ROSE_LIGHT,
                ROSE_DARK,
                [
                    ("1. 过期写直接拒绝", "携带 expected_version=1 写入\n返回 REJECTED_STALE + 审计留痕", ROSE_LIGHT, ROSE),
                    ("2. 四路并发竞争仅 1 胜出", "4 线程同时竞争新槽 expected = 0\nrace_winners = 1 · 其余拒写", PANEL_BG, BORDER),
                    ("3. 停止并冷重启服务", "销毁内存并拉起新服务进程\ncold_restart = true · 状态零丢失", AMBER_LIGHT, AMBER),
                ],
                "关键保障：stale_rejections = 4，拒绝也落审计表",
            ),
            (
                "STEP 3",
                "跨会话找回当前值",
                "Session C · query_mode = current",
                EMERALD,
                EMERALD_LIGHT,
                EMERALD_DARK,
                [
                    ("1. 新会话召回上下文", "recall_context(read, 'pearlmarker')\n返回 context_markdown + citations", PANEL_BG, BORDER),
                    ("2. 淘汰源自动屏蔽", "仅见 Jade，旧 Coral 不混入\n跨任务/跨租户数据 0 泄漏", EMERALD_LIGHT, EMERALD),
                    ("3. 逐字回查出处原话", "get_source_turn(turn_id)\n精准取回“pearlmarker uses Jade.”", PANEL_BG, BORDER),
                ],
                "关键保障：source_errors = 0，原话与引文逐字一致",
            ),
            (
                "STEP 4",
                "按时点还原历史",
                "Session C · query_mode = as_of",
                VIOLET,
                VIOLET_LIGHT,
                VIOLET_DARK,
                [
                    ("1. 指定历史时刻 t1", "recall_context(..., query_mode='as_of',\n  as_of=first['memory']['valid_from'])", PANEL_BG, BORDER),
                    ("2. 时点硬过滤零泄漏", "精确还原当时有效的 v1 Coral\n未来时刻的 Jade 完全不可见", VIOLET_LIGHT, VIOLET),
                    ("3. 同样支持原话直溯", "历史快照同样返回有效来源 ID\n回答“当时为何这样定”", PANEL_BG, BORDER),
                ],
                "关键保障：as_of = true，历史审计 0 未来泄漏",
            ),
        ]
        if zh
        else [
            (
                "STEP 1",
                "Write & Correct",
                "Session A · two writes on one task",
                BLUE,
                BLUE_LIGHT,
                BLUE_DARK,
                [
                    ("1. Record initial v1", "ingest_agent_event\nslot_key='pearl_build' → Coral", PANEL_BG, BORDER),
                    ("2. Optimistic update v2", "expected_version=1\nUpdates to Jade; v1 superseded", BLUE_LIGHT, BLUE),
                    ("3. Immutable raw turns", "Both messages stay append-only;\neach bound to [turn:<uuid>]", PANEL_BG, BORDER),
                ],
                "Guarantee: corrections chain cleanly, never silent",
            ),
            (
                "STEP 2",
                "Stale Guard & Restart",
                "Session B · race test + cold restart",
                ROSE,
                ROSE_LIGHT,
                ROSE_DARK,
                [
                    ("1. Reject stale write", "Stale write with expected_version=1\nREJECTED_STALE logged to audit", ROSE_LIGHT, ROSE),
                    ("2. 4-way write race", "4 threads compete on expected=0\nrace_winners = 1 · 3 rejected", PANEL_BG, BORDER),
                    ("3. Cold process restart", "Stop and respawn local server\ncold_restart = true · durable DB", AMBER_LIGHT, AMBER),
                ],
                "Guarantee: stale_rejections = 4, rejections audited",
            ),
            (
                "STEP 3",
                "Current Recall & Audit",
                "Session C · query_mode = current",
                EMERALD,
                EMERALD_LIGHT,
                EMERALD_DARK,
                [
                    ("1. Recall in new session", "recall_context(read, 'pearlmarker')\nReturns context_markdown + citations", PANEL_BG, BORDER),
                    ("2. Obsolete source guard", "Returns Jade only; Coral filtered\nCross-task & tenant scope isolated", EMERALD_LIGHT, EMERALD),
                    ("3. Verify verbatim turn", "get_source_turn(turn_id)\nReads “pearlmarker uses Jade.”", PANEL_BG, BORDER),
                ],
                "Guarantee: source_errors = 0, exact turn audit",
            ),
            (
                "STEP 4",
                "Point-in-Time as_of",
                "Session C · query_mode = as_of",
                VIOLET,
                VIOLET_LIGHT,
                VIOLET_DARK,
                [
                    ("1. Query timestamp t1", "recall_context(..., query_mode='as_of',\n  as_of=first['memory']['valid_from'])", PANEL_BG, BORDER),
                    ("2. Hard time boundary", "Restores v1 Coral active at t1\nFuture v2 Jade never leaks back", VIOLET_LIGHT, VIOLET),
                    ("3. Verbatim proof", "Historical packet keeps turn refs\nto inspect why v1 was chosen", PANEL_BG, BORDER),
                ],
                "Guarantee: as_of = true, zero future leakage",
            ),
        ]
    )

    card_w = 0.223
    gap = 0.021
    start_x = 0.022
    for idx, (step_tag, heading, sub, accent, light, dark, subcards, footer) in enumerate(cards):
        cx = start_x + idx * (card_w + gap)
        _box(ax, cx, 0.165, card_w, 0.590, fc=BG, ec=accent, lw=1.8, rad=0.015, zorder=2)
        # Card top band
        _box(ax, cx + 0.008, 0.676, card_w - 0.016, 0.068, fc=light, ec=light, lw=0, rad=0.010, zorder=3)
        _pill(ax, cx + 0.014, 0.714, 0.056, 0.024, step_tag, fc=accent, ec=accent, tc="#FFFFFF", fontsize=8.4, zorder=4)
        ax.text(cx + 0.078, 0.726, heading, ha="left", va="center", fontsize=12.2, fontweight="bold", color=dark, zorder=4)
        ax.text(cx + 0.014, 0.692, sub, ha="left", va="center", fontsize=9.2, color=TEXT_MUTED, zorder=4)

        # 3 sub-blocks inside each card
        sub_y = [0.530, 0.386, 0.242]
        for (stitle, sbody, sfc, sec), sy in zip(subcards, sub_y):
            _box(ax, cx + 0.012, sy, card_w - 0.024, 0.122, fc=sfc, ec=sec, lw=1.1, rad=0.010, zorder=3)
            ax.text(cx + 0.022, sy + 0.095, stitle, ha="left", va="center", fontsize=10.0, fontweight="bold", color=TEXT_DARK, zorder=4)
            ax.text(cx + 0.022, sy + 0.043, sbody, ha="left", va="center", fontsize=8.9, color=TEXT_BODY, linespacing=1.35, zorder=4)

        # Card footer
        ax.text(
            cx + card_w / 2,
            0.197,
            footer,
            ha="center",
            va="center",
            fontsize=8.9,
            fontweight="bold",
            color=dark,
            zorder=4,
        )

        # Connector arrow to next card
        if idx < 3:
            _arrow(ax, (cx + card_w + 0.003, 0.460), (cx + card_w + gap - 0.003, 0.460), color=SLATE, lw=2.2)

    # Bottom Dark Verification Banner
    _box(ax, 0.022, 0.032, 0.956, 0.100, fc=DARK_BG, ec=DARK_BG, lw=1.2, rad=0.014, zorder=2)
    ax.text(
        0.042,
        0.098,
        "一键 3 分钟离线复验：$  python -B scripts/smoke_local.py --summary"
        if zh
        else "3-MINUTE ZERO-KEY VERIFICATION:  $  python -B scripts/smoke_local.py --summary",
        ha="left",
        va="center",
        fontsize=11.6,
        fontweight="bold",
        color="#6EE7B7",
        zorder=4,
    )
    ax.text(
        0.958,
        0.098,
        "全流程 9.5 秒完成 · 零网络访问 · 零外部模型依赖"
        if zh
        else "Runs in ~9.5 s in an isolated checkout · zero network · zero API keys",
        ha="right",
        va="center",
        fontsize=10.0,
        color="#CBD5E1",
        zorder=4,
    )

    badges = [
        ("external_requests = 0", "#065F46", "#34D399"),
        ("guard_violations = 0", "#065F46", "#34D399"),
        ("cold_restart = true", "#1E3A8A", "#93C5FD"),
        ("race_winners = 1", "#1E3A8A", "#93C5FD"),
        ("source_errors = 0", "#4C1D95", "#C4B5FD"),
        ("lock_files = 0 · qdrant_files = 0", "#334155", "#E2E8F0"),
    ]
    bx = 0.042
    widths = [0.144, 0.144, 0.132, 0.122, 0.128, 0.196]
    for (btxt, bfc, btc), bw in zip(badges, widths):
        _pill(ax, bx, 0.044, bw, 0.034, btxt, fc=bfc, ec=btc, tc=btc, fontsize=9.0, zorder=4)
        bx += bw + 0.010

    return _save(fig, "workflow_correction", lang, font)


# ---------------------------------------------------------------------------
# 2. Architecture: v0.10.0 local-first bi-temporal auditable engine
# ---------------------------------------------------------------------------
def render_architecture(lang: str) -> Path:
    font = _set_fonts(lang)
    zh = lang == "zh"

    fig = _make_fig(16.8, 10.6)
    ax = fig.add_axes([0.010, 0.014, 0.980, 0.972], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    _header(
        ax,
        "MemWeave v1.0.1 · 本地优先双时态可审计记忆引擎架构"
        if zh
        else "MemWeave v1.0.1 · Local-First Bi-Temporal Auditable Architecture",
        "单事务 SQLite（FTS5 + sqlite-vec）· PG16 + pgvector 生产运维 CLI · 原话 [turn:<uuid>] 直溯 · v1.0 稳定性契约冻结"
        if zh
        else "Single-Tx SQLite (FTS5 + sqlite-vec) · PG16 + pgvector ops CLI · Verbatim [turn:<uuid>] · Frozen v1.0 stability contract",
        "v1.0.1 · 02",
        y_title=0.954,
        y_sub=0.913,
    )

    # Top Strip: Clients & Integrations
    _box(ax, 0.022, 0.806, 0.956, 0.084, fc=SLATE_LIGHT, ec=BORDER, lw=1.3, rad=0.014)
    ax.text(
        0.040,
        0.869,
        "CODING AGENT 与开发者接入层（v1.0 公开稳定性契约 · 三端预设同源展开）"
        if zh
        else "CODING AGENT & DEVELOPER LAYER (FROZEN v1.0 CONTRACT · UNIFIED PRESETS)",
        fontsize=10.5,
        fontweight="bold",
        color=TEXT_MUTED,
        va="center",
    )
    clients = (
        [
            ("Codex · Claude Code · Cursor · Antigravity · Comate", BLUE_LIGHT, BLUE, 0.036, 0.312),
            ("MCP · 11 Tools · 4 Res · 3 Prompts", TEAL_LIGHT, TEAL, 0.360, 0.218),
            ("SDK (py.typed) · 多仓 Studio", VIOLET_LIGHT, VIOLET, 0.590, 0.178),
            ("hook · sync · pg · doctor", EMERALD_LIGHT, EMERALD, 0.780, 0.184),
        ]
        if zh
        else [
            ("Codex · Claude Code · Cursor · Antigravity · Comate", BLUE_LIGHT, BLUE, 0.036, 0.312),
            ("MCP · 11 Tools · 4 Res · 3 Prompts", TEAL_LIGHT, TEAL, 0.360, 0.218),
            ("SDK (py.typed) · Studio", VIOLET_LIGHT, VIOLET, 0.590, 0.178),
            ("hook · sync · pg · doctor", EMERALD_LIGHT, EMERALD, 0.780, 0.184),
        ]
    )
    for label, fc, ec, cx, cw in clients:
        _box(ax, cx, 0.818, cw, 0.036, fc=fc, ec=ec, lw=1.25, rad=0.009, zorder=3)
        ax.text(cx + cw / 2, 0.836, label, ha="center", va="center", fontsize=9.8, fontweight="bold", color=TEXT_DARK, zorder=4)

    # Three Core Columns (y: 0.220 -> 0.768)
    # Column 1: Authoritative Store
    _box(ax, 0.022, 0.220, 0.300, 0.548, fc=PANEL_BG, ec=BLUE, lw=1.8, rad=0.016)
    ax.text(
        0.172,
        0.742,
        "1. 单一权威主存" if zh else "1. Authoritative Store",
        ha="center",
        va="center",
        fontsize=14.0,
        fontweight="bold",
        color=BLUE_DARK,
    )
    ax.text(
        0.172,
        0.710,
        "local：SQLite 单事务｜服务端：PG16 + HNSW / memweave pg"
        if zh
        else "local: SQLite single-tx | server: PG16 + HNSW / memweave pg",
        ha="center",
        va="center",
        fontsize=9.3,
        color=TEXT_MUTED,
    )
    layers = (
        [
            (
                "Layer A · 版本化决策槽",
                "ADD / UPDATE / RETRACT 版本链\nexpected_version 乐观锁 + REJECTED_STALE 审计",
                BLUE_LIGHT,
                BLUE,
                0.548,
            ),
            (
                "Layer B · 认知情景与区间游标",
                "Observer V2 / Compact + Reflector 归并\nobserver/v2 半开区间防切档漏段（兼容 v1）",
                VIOLET_LIGHT,
                VIOLET,
                0.392,
            ),
            (
                "Layer C · 不可变逐字原话",
                "追加写入原始 turns + [turn:<uuid>]\n原话、FTS5 与 sqlite-vec 同事务提交/回滚",
                EMERALD_LIGHT,
                EMERALD,
                0.236,
            ),
        ]
        if zh
        else [
            (
                "Layer A · Versioned Decision Slots",
                "ADD / UPDATE / RETRACT version chains\nexpected_version lock + REJECTED_STALE audit",
                BLUE_LIGHT,
                BLUE,
                0.548,
            ),
            (
                "Layer B · Scenes & Interval Cursors",
                "Observer V2 / Compact + Reflector merge\nobserver/v2 half-open intervals (v1-compatible)",
                VIOLET_LIGHT,
                VIOLET,
                0.392,
            ),
            (
                "Layer C · Immutable Verbatim Turns",
                "Append-only turns + [turn:<uuid>] refs\nTurns, FTS5 & sqlite-vec share one SQLite tx",
                EMERALD_LIGHT,
                EMERALD,
                0.236,
            ),
        ]
    )
    for title, desc, fc, ec, ly in layers:
        _box(ax, 0.038, ly, 0.268, 0.136, fc=fc, ec=ec, lw=1.3, rad=0.012, zorder=3)
        ax.text(0.172, ly + 0.098, title, ha="center", va="center", fontsize=11.0, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.172, ly + 0.043, desc, ha="center", va="center", fontsize=9.1, color=TEXT_BODY, linespacing=1.35, zorder=4)

    # Column 2: Retrieval & Context Bridge
    _box(ax, 0.350, 0.220, 0.300, 0.548, fc=PANEL_BG, ec=VIOLET, lw=1.8, rad=0.016)
    ax.text(
        0.500,
        0.742,
        "2. 渐进式混合检索" if zh else "2. Progressive Hybrid Retrieval",
        ha="center",
        va="center",
        fontsize=14.0,
        fontweight="bold",
        color=VIOLET_DARK,
    )
    ax.text(
        0.500,
        0.710,
        "默认纯离线 BM25 · 按需显式开启语义与增强"
        if zh
        else "Offline BM25 default · opt-in semantic & model assist",
        ha="center",
        va="center",
        fontsize=9.3,
        color=TEXT_MUTED,
    )
    ret_boxes = (
        [
            ("独立词法 + CPU ONNX 向量", "SQLite FTS5 + E5 (135 MB) / BGE-M3 (585 MB)\n离线 SHA-256 校验权重，精确标识符不丢失", BLUE_LIGHT, BLUE, 0.586, 0.098),
            ("多视角规划 + Listwise 精选", "仅授权启用 · 1–3 子查询 + Top-30 候选精选\n先用 doctor 查明外发内容与缓存成本", VIOLET_LIGHT, VIOLET, 0.469, 0.098),
            ("派生层反哺原话池（U3）", "Layer A/B 事实与场景命中直连回原话候选\n避免摘要脱离原文", AMBER_LIGHT, AMBER, 0.353, 0.098),
            ("同会话 ±1 邻句窗口（U2）", "仅限同会话前后各一条，补齐上下文\n入包前经范围、时点与失效重查", TEAL_LIGHT, TEAL, 0.236, 0.098),
        ]
        if zh
        else [
            ("Lexical + CPU ONNX Vectors", "SQLite FTS5 + E5 (135 MB) / BGE-M3 (585 MB)\nSHA-256 checked weights; exact IDs preserved", BLUE_LIGHT, BLUE, 0.586, 0.098),
            ("Planner + Listwise Selector", "Opt-in only · 1–3 sub-queries + Top-30 rank\nReview egress & cache cost via doctor first", VIOLET_LIGHT, VIOLET, 0.469, 0.098),
            ("Derived Back-Seeding (U3)", "Layer A/B hits nominate underlying raw turns\nBridges summaries back to verbatim sources", AMBER_LIGHT, AMBER, 0.353, 0.098),
            ("Same-Session ±1 Window (U2)", "Adds immediate neighbor turns in same session\nRe-checked for scope, time & validity", TEAL_LIGHT, TEAL, 0.236, 0.098),
        ]
    )
    for title, desc, fc, ec, ry, bh in ret_boxes:
        _box(ax, 0.366, ry, 0.268, bh, fc=fc, ec=ec, lw=1.25, rad=0.011, zorder=3)
        ax.text(0.500, ry + bh * 0.72, title, ha="center", va="center", fontsize=10.5, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.500, ry + bh * 0.29, desc, ha="center", va="center", fontsize=8.8, color=TEXT_BODY, linespacing=1.30, zorder=4)

    # Column 3: Hard Guards & Bounded Packing
    _box(ax, 0.678, 0.220, 0.300, 0.548, fc=PANEL_BG, ec=EMERALD, lw=1.8, rad=0.016)
    ax.text(
        0.828,
        0.742,
        "3. 硬安全护栏与有界交付" if zh else "3. Hard Guards & Bounded Delivery",
        ha="center",
        va="center",
        fontsize=14.0,
        fontweight="bold",
        color=EMERALD_DARK,
    )
    ax.text(
        0.828,
        0.710,
        "权限、版本、时点三重校验后再组装上下文"
        if zh
        else "Scope, version & time checked before packing",
        ha="center",
        va="center",
        fontsize=9.3,
        color=TEXT_MUTED,
    )
    guard_boxes = (
        [
            ("淘汰源屏蔽 & 四元组隔离", "tenant / user / project / task 严格隔离\n已取代旧值不混入 current 结果", EMERALD_LIGHT, EMERALD, 0.586, 0.098),
            ("as_of 历史时点硬过滤", "按 valid_from ≤ t < valid_to 过滤记忆与原话\n历史审计 15,486 次边界检查 0 未来泄漏", TEAL_LIGHT, TEAL, 0.469, 0.098),
            ("弹性 L1→L3 预算装配", "默认 1,800 tok / 宽档 4,800 tok（≥3,200 启 L3）\n会话多样性防单会话刷屏", BLUE_LIGHT, BLUE, 0.353, 0.098),
            ("可核验输出契约", "统一交付 context_markdown + citations\n每条引用支持 get_source_turn 逐字回查", AMBER_LIGHT, AMBER, 0.236, 0.098),
        ]
        if zh
        else [
            ("Obsolete Guard & Scope Check", "Strict tenant / user / project / task checks\nSuperseded records stay out of current recall", EMERALD_LIGHT, EMERALD, 0.586, 0.098),
            ("Hard as_of Time Filter", "Filters memories & turns by valid_from ≤ t < valid_to\n15,486 tested boundary checks · 0 future leaks", TEAL_LIGHT, TEAL, 0.469, 0.098),
            ("Elastic L1→L3 Budget Pack", "1,800 default / 4,800 wide (L3 at ≥3,200)\nSession diversity prevents single-thread flood", BLUE_LIGHT, BLUE, 0.353, 0.098),
            ("Auditable Output Contract", "Delivers context_markdown + citations\nEvery citation verifies via get_source_turn", AMBER_LIGHT, AMBER, 0.236, 0.098),
        ]
    )
    for title, desc, fc, ec, gy, bh in guard_boxes:
        _box(ax, 0.694, gy, 0.268, bh, fc=fc, ec=ec, lw=1.25, rad=0.011, zorder=3)
        ax.text(0.828, gy + bh * 0.72, title, ha="center", va="center", fontsize=10.5, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.828, gy + bh * 0.29, desc, ha="center", va="center", fontsize=8.8, color=TEXT_BODY, linespacing=1.30, zorder=4)

    # Arrows between columns & top strip
    _arrow(ax, (0.326, 0.495), (0.346, 0.495), color=BLUE_DARK, lw=2.4)
    _arrow(ax, (0.654, 0.495), (0.674, 0.495), color=VIOLET_DARK, lw=2.4)
    _arrow(ax, (0.172, 0.802), (0.172, 0.772), color=SLATE, lw=2.0)
    _arrow(ax, (0.500, 0.802), (0.500, 0.772), color=SLATE, lw=2.0)
    _arrow(ax, (0.828, 0.772), (0.828, 0.802), color=EMERALD_DARK, lw=2.0)

    # Bottom Strip: 3 Progressive Tiers + doctor
    _box(ax, 0.022, 0.028, 0.956, 0.162, fc=DARK_BG, ec=DARK_BG, lw=1.2, rad=0.015)
    ax.text(
        0.042,
        0.162,
        "按需渐进的三档选型路径（全部显式 opt-in · 默认留空 = 纯离线 SQLite BM25 · 运行前先用 memweave doctor 核对外发）"
        if zh
        else "THREE PROGRESSIVE ENTRY TIERS (OPT-IN · EMPTY DEFAULT = OFFLINE SQLITE BM25 · CHECK EGRESS WITH memweave doctor)",
        ha="left",
        va="center",
        fontsize=10.3,
        fontweight="bold",
        color="#93C5FD",
        zorder=4,
    )
    tiers = (
        [
            ("01 离线精确", "留空 / local-fast", "SQLite FTS5 BM25 · 0 MB 模型 · 0 外发\n适合文件名、工单号、命令与零密钥起步", "#065F46", "#6EE7B7"),
            ("02 离线语义", "local-hybrid", "本地 CPU E5 (135 MB) + 词法校准融合\n缓存就绪后 100% 离线，召回改写表述", "#1E3A8A", "#93C5FD"),
            ("03 按需授权增强", "query-pro* / cognitive-*", "宽预算 4,800 + 规划/精选/可选整理\n先确认外发数据与缓存成本再启用", "#581C87", "#DDD6FE"),
        ]
        if zh
        else [
            ("01 Offline Exact", "empty / local-fast", "SQLite FTS5 BM25 · 0 MB model · 0 egress\nBest for paths, ticket IDs, commands & zero-key", "#065F46", "#6EE7B7"),
            ("02 Offline Semantic", "local-hybrid", "Local CPU E5 (135 MB) + calibrated BM25\n100% offline once cached; matches rephrases", "#1E3A8A", "#93C5FD"),
            ("03 Authorized Assist", "query-pro* / cognitive-*", "4,800 budget + planner / selector / opt. consolidation\nVerify data egress & cache cost before enabling", "#581C87", "#DDD6FE"),
        ]
    )
    tw = 0.296
    tx = 0.042
    for tname, tpreset, tdesc, tfc, tec in tiers:
        _box(ax, tx, 0.044, tw, 0.098, fc=tfc, ec=tec, lw=1.2, rad=0.011, zorder=3)
        ax.text(tx + 0.014, 0.118, tname, ha="left", va="center", fontsize=11.0, fontweight="bold", color="#FFFFFF", zorder=4)
        ax.text(tx + tw - 0.014, 0.118, tpreset, ha="right", va="center", fontsize=9.6, fontweight="bold", color=tec, zorder=4)
        ax.text(tx + 0.014, 0.074, tdesc, ha="left", va="center", fontsize=9.0, color="#E2E8F0", linespacing=1.35, zorder=4)
        tx += tw + 0.015

    return _save(fig, "architecture", lang, font)


# ---------------------------------------------------------------------------
# 3. Presets, Data Egress Privacy Matrix & Unified 3-Surface Contract
# ---------------------------------------------------------------------------
def render_presets_egress(lang: str) -> Path:
    font = _set_fonts(lang)
    zh = lang == "zh"

    fig = _make_fig(16.8, 10.4)
    ax = fig.add_axes([0.010, 0.014, 0.980, 0.972], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    _header(
        ax,
        "七档预设数据外发边界与三端契约统一矩阵"
        if zh
        else "Preset Data-Egress Privacy Matrix & Unified 3-Surface Contract",
        "开启模型增强前一眼看清哪些数据留在本地、哪些可能外发；Server / Python SDK / Codex Hook 100% 同源展开"
        if zh
        else "See exactly what stays local vs. what leaves your host; Server, Python SDK and Codex Hook expand presets identically",
        "v1.0.1 · 03",
        y_title=0.954,
        y_sub=0.913,
    )

    # Upper Panel: Matrix Table (y: 0.340 -> 0.875)
    _box(ax, 0.022, 0.340, 0.956, 0.538, fc=PANEL_BG, ec=BORDER, lw=1.4, rad=0.015)

    # Column x positions and widths
    cols = (
        [
            ("预设名 (MEMWEAVE_LOCAL_PRESET)", 0.036, 0.215, "left"),
            ("本地向量模型", 0.258, 0.145, "center"),
            ("默认预算 (MCP / Hook)", 0.410, 0.145, "center"),
            ("查询期外发数据", 0.562, 0.160, "center"),
            ("整理期外发数据", 0.729, 0.140, "center"),
            ("隐私与离线级别", 0.876, 0.090, "center"),
        ]
        if zh
        else [
            ("Preset (MEMWEAVE_LOCAL_PRESET)", 0.036, 0.215, "left"),
            ("Local Vector Model", 0.258, 0.145, "center"),
            ("Budget (MCP / Hook)", 0.410, 0.145, "center"),
            ("Query-Time Egress", 0.562, 0.160, "center"),
            ("Consolidation Egress", 0.729, 0.140, "center"),
            ("Offline Level", 0.876, 0.090, "center"),
        ]
    )

    # Header bar
    _box(ax, 0.032, 0.822, 0.936, 0.042, fc=DARK_BG, ec=DARK_BG, lw=0, rad=0.008, zorder=3)
    for cname, cx, cw, align in cols:
        tx = cx + 0.008 if align == "left" else cx + cw / 2
        ax.text(tx, 0.843, cname, ha=align, va="center", fontsize=9.8, fontweight="bold", color="#FFFFFF", zorder=4)

    rows = (
        [
            ("(留空默认) · BM25", "无（0 MB）", "1,800 / 1,250", ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("100% 离线", EMERALD_LIGHT, EMERALD, EMERALD_DARK)),
            ("local-fast", "无（0 MB）", "1,800 / 1,250", ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("100% 离线", EMERALD_LIGHT, EMERALD, EMERALD_DARK)),
            ("local-hybrid", "E5-small (135 MB)", "1,800 / 1,250", ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("缓存后离线", TEAL_LIGHT, TEAL, TEAL_DARK)),
            ("query-pro", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("问题 + 候选片段", AMBER_LIGHT, AMBER, AMBER_DARK), ("无（¥0 写入）", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("仅查外发", BLUE_LIGHT, BLUE, BLUE_DARK)),
            ("query-pro-bge", "BGE-M3 (585 MB)", "4,800 / 2,400 · L3", ("问题 + 候选片段", AMBER_LIGHT, AMBER, AMBER_DARK), ("无（¥0 写入）", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("仅查外发", BLUE_LIGHT, BLUE, BLUE_DARK)),
            ("cognitive-offline", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("无外发", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("授权窗口 + 旧事实", ROSE_LIGHT, ROSE, ROSE_DARK), ("查询离线", TEAL_LIGHT, TEAL, TEAL_DARK)),
            ("cognitive-full", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("问题 + 候选片段", AMBER_LIGHT, AMBER, AMBER_DARK), ("授权窗口 + 旧事实", ROSE_LIGHT, ROSE, ROSE_DARK), ("双向授权", VIOLET_LIGHT, VIOLET, VIOLET_DARK)),
            ("cognitive-compact (实验)", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("问题 + 候选片段", AMBER_LIGHT, AMBER, AMBER_DARK), ("20k 紧凑窗 + 事实", ROSE_LIGHT, ROSE, ROSE_DARK), ("实验档", SLATE_LIGHT, SLATE, TEXT_MUTED)),
        ]
        if zh
        else [
            ("(empty default) · BM25", "None (0 MB)", "1,800 / 1,250", ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("100% Offline", EMERALD_LIGHT, EMERALD, EMERALD_DARK)),
            ("local-fast", "None (0 MB)", "1,800 / 1,250", ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("100% Offline", EMERALD_LIGHT, EMERALD, EMERALD_DARK)),
            ("local-hybrid", "E5-small (135 MB)", "1,800 / 1,250", ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("Offline Cached", TEAL_LIGHT, TEAL, TEAL_DARK)),
            ("query-pro", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("Query + excerpts", AMBER_LIGHT, AMBER, AMBER_DARK), ("None (¥0 write)", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("Query Egress", BLUE_LIGHT, BLUE, BLUE_DARK)),
            ("query-pro-bge", "BGE-M3 (585 MB)", "4,800 / 2,400 · L3", ("Query + excerpts", AMBER_LIGHT, AMBER, AMBER_DARK), ("None (¥0 write)", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("Query Egress", BLUE_LIGHT, BLUE, BLUE_DARK)),
            ("cognitive-offline", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("None", EMERALD_LIGHT, EMERALD, EMERALD_DARK), ("Windows + facts", ROSE_LIGHT, ROSE, ROSE_DARK), ("Query Offline", TEAL_LIGHT, TEAL, TEAL_DARK)),
            ("cognitive-full", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("Query + excerpts", AMBER_LIGHT, AMBER, AMBER_DARK), ("Windows + facts", ROSE_LIGHT, ROSE, ROSE_DARK), ("Both Opt-In", VIOLET_LIGHT, VIOLET, VIOLET_DARK)),
            ("cognitive-compact (exp)", "E5-small (135 MB)", "4,800 / 2,400 · L3", ("Query + excerpts", AMBER_LIGHT, AMBER, AMBER_DARK), ("20k win + facts", ROSE_LIGHT, ROSE, ROSE_DARK), ("Experimental", SLATE_LIGHT, SLATE, TEXT_MUTED)),
        ]
    )

    row_h = 0.056
    for i, (pname, model, budget, q_eg, c_eg, level) in enumerate(rows):
        ry = 0.760 - i * row_h
        bg = BG if i % 2 == 0 else "#F1F5F9"
        _box(ax, 0.032, ry, 0.936, row_h - 0.008, fc=bg, ec=GRID, lw=0.8, rad=0.006, zorder=2)
        cy = ry + (row_h - 0.008) / 2
        ax.text(0.044, cy, pname, ha="left", va="center", fontsize=10.0, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.258 + 0.145 / 2, cy, model, ha="center", va="center", fontsize=9.4, color=TEXT_BODY, zorder=4)
        ax.text(0.410 + 0.145 / 2, cy, budget, ha="center", va="center", fontsize=9.4, fontweight="bold", color=BLUE_DARK if "4,800" in budget else TEXT_MUTED, zorder=4)
        for (txt, pfc, pec, ptc), (_, col_x, col_w, _) in zip((q_eg, c_eg, level), cols[3:]):
            _pill(ax, col_x + 0.004, ry + 0.008, col_w - 0.008, row_h - 0.024, txt, fc=pfc, ec=pec, tc=ptc, fontsize=8.8, zorder=4)

    # Lower Left Card: 3-Surface Preset Contract Unity
    _box(ax, 0.022, 0.036, 0.468, 0.278, fc=BG, ec=BLUE, lw=1.7, rad=0.015)
    _box(ax, 0.032, 0.258, 0.448, 0.044, fc=BLUE_LIGHT, ec=BLUE_LIGHT, lw=0, rad=0.009, zorder=3)
    ax.text(
        0.046,
        0.280,
        "v1.0.1 三端预设契约统一（公共 API 冻结 · 16/16 离线矩阵）"
        if zh
        else "v1.0.1 Unified 3-Surface Contract (Frozen API · 16/16 Offline Matrix)",
        ha="left",
        va="center",
        fontsize=11.0,
        fontweight="bold",
        color=BLUE_DARK,
        zorder=4,
    )
    surfaces = (
        [
            ("原始 MCP 服务端", "由 expand_local_preset() 展开配置；宽档默认 4,800 / 30 启弹性 L3", BLUE),
            ("Python 同步 & 异步 SDK", "recall_context 省略 budget/limit 时不再硬传 1,800/8，自动继承服务端预设", TEAL),
            ("Codex 自动 Hook", "与服务端同源展开预设，自动启用首尾查询与双粒度 (facts / observations / evidence)", VIOLET),
        ]
        if zh
        else [
            ("Raw MCP Server", "Expands via expand_local_preset(); wide tiers unlock 4,800 / 30 elastic L3", BLUE),
            ("Python Sync & Async SDK", "Omitting budget/limit inherits server preset instead of clamping to 1,800/8", TEAL),
            ("Codex Auto Hook", "Shares exact preset expansion: enables head-tail query & dual-granularity", VIOLET),
        ]
    )
    for idx, (st, sd, sc) in enumerate(surfaces):
        sy = 0.186 - idx * 0.068
        _box(ax, 0.036, sy, 0.440, 0.056, fc=PANEL_BG, ec=sc, lw=1.1, rad=0.009, zorder=3)
        ax.text(0.050, sy + 0.038, st, ha="left", va="center", fontsize=10.0, fontweight="bold", color=TEXT_DARK, zorder=4)
        ax.text(0.050, sy + 0.015, sd, ha="left", va="center", fontsize=8.8, color=TEXT_BODY, zorder=4)

    # Lower Right Card: memweave doctor Read-Only Privacy Inspection
    _box(ax, 0.510, 0.036, 0.468, 0.278, fc=DARK_BG, ec=TEAL, lw=1.7, rad=0.015)
    ax.text(
        0.530,
        0.284,
        "memweave doctor --json · 上线前只读隐私安检"
        if zh
        else "memweave doctor --json · Read-Only Pre-Flight Audit",
        ha="left",
        va="center",
        fontsize=11.4,
        fontweight="bold",
        color="#6EE7B7",
        zorder=4,
    )
    ax.text(
        0.530,
        0.252,
        "全程 0 网络请求 · 0 文件写入 · 0 数据库创建 · 0 密钥/DSN 泄露"
        if zh
        else "0 network calls · 0 file writes · 0 DB creation · 0 secret/DSN leaks",
        ha="left",
        va="center",
        fontsize=9.3,
        color="#CBD5E1",
        zorder=4,
    )
    doc_items = (
        [
            ("settings_sources", "逐项标明 15 项开关生效值与来源（env / env_file / preset / default）"),
            ("data_egress", "显式列出外发模块与数据范围，给出 offline_only 布尔结论"),
            ("dependencies", "只读检查本地依赖与 ONNX 权重 SHA-256 缓存，绝不触发下载"),
            ("storage (?mode=ro)", "SQLite 只读不建 WAL；PG 支持显式 doctor --probe-db 只读探活"),
        ]
        if zh
        else [
            ("settings_sources", "Traces 15 effective settings to env / env_file / preset / default"),
            ("data_egress", "Lists every outbound module & payload scope + offline_only flag"),
            ("dependencies", "Checks local packages & ONNX SHA-256 caches; never downloads"),
            ("storage (?mode=ro)", "SQLite immutable read-only; PG via opt-in doctor --probe-db"),
        ]
    )
    for idx, (dk, dv) in enumerate(doc_items):
        dy = 0.194 - idx * 0.048
        _pill(ax, 0.528, dy, 0.138, 0.034, dk, fc="#1E293B", ec="#34D399", tc="#6EE7B7", fontsize=8.4, zorder=4)
        ax.text(0.676, dy + 0.017, dv, ha="left", va="center", fontsize=8.5, color="#E2E8F0", zorder=4)

    return _save(fig, "presets_egress", lang, font)


# ---------------------------------------------------------------------------
# 4. Benchmarks & Cache Cost Reversal (Strict Denominator Discipline)
# ---------------------------------------------------------------------------
def render_benchmarks(lang: str) -> Path:
    font = _set_fonts(lang)
    zh = lang == "zh"

    fig = _make_fig(16.8, 10.6)
    bg_ax = fig.add_axes([0.010, 0.014, 0.980, 0.972], facecolor=BG)
    bg_ax.set_xlim(0, 1)
    bg_ax.set_ylim(0, 1)
    bg_ax.axis("off")

    _header(
        ax=bg_ax,
        title="历史盲测精度、双集裁决与前缀缓存成本反转"
        if zh
        else "Historical Blind Accuracy, Joint Verdict & Prefix-Cache Cost Reversal",
        subtitle="冻结自 v0.9 评测（v0.10–v1.0.1 连续 18 版核心零漂移，未重跑云端问答）· 所有分母严格拆清，阅读输入折减 ≠ 账单折扣"
        if zh
        else "Frozen v0.9 evaluations (18 releases v0.10–v1.0.1 zero core drift; cloud QA not rerun) · Strict denominators; input drop ≠ bill cut",
        tag="v0.9 · 04",
        y_title=0.954,
        y_sub=0.913,
    )

    # Panel A frame (Top-Left): LongMemEval-S 50 questions + V09-Final FINAL_FAIL banner
    _box(bg_ax, 0.022, 0.455, 0.466, 0.425, fc=PANEL_BG, ec=BORDER, lw=1.4, rad=0.015)
    bg_ax.text(
        0.042,
        0.854,
        "A. LongMemEval-S 未见 50 题（10 万 Token 长历史）"
        if zh
        else "A. LongMemEval-S · 50 Unseen Questions (100k-Token History)",
        ha="left",
        va="center",
        fontsize=12.4,
        fontweight="bold",
        color=TEXT_DARK,
    )
    bg_ax.text(
        0.042,
        0.824,
        "QueryOnly-4800 零写入费达 44/50（43 道强标中 41/43 召齐证据）"
        if zh
        else "QueryOnly-4800 hits 44/50 with ¥0 write cost (41/43 labeled evidence delivered)",
        ha="left",
        va="center",
        fontsize=9.5,
        color=TEXT_MUTED,
    )

    ax_a = fig.add_axes([0.070, 0.602, 0.395, 0.192], facecolor=PANEL_BG)
    lme_labels = ["Base BM25", "Offline\n(¥0 query)", "Full\n(E5 dual)", "QueryOnly\n4800 (¥0 write)"] if not zh else ["Base BM25\n默认基线", "Offline\n零查询 LLM", "Full\nE5 双层认知", "QueryOnly\n4800 零写入"]
    lme_vals = [15, 41, 43, 44]
    lme_colors = [SLATE, BLUE, VIOLET, EMERALD]
    x_a = np.arange(len(lme_labels))
    bars_a = ax_a.bar(x_a, lme_vals, width=0.52, color=lme_colors, edgecolor="none", zorder=3)
    ax_a.set_ylim(0, 56)
    ax_a.set_ylabel("答对数 / 50" if zh else "Correct / 50", fontsize=10.0, fontweight="bold", color=TEXT_DARK)
    ax_a.set_xticks(x_a)
    ax_a.set_xticklabels(lme_labels, fontsize=9.6, fontweight="bold", color=TEXT_DARK)
    ax_a.grid(axis="y", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    for spine in ("top", "right"):
        ax_a.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax_a.spines[spine].set_color(BORDER)
    for bar, val in zip(bars_a, lme_vals):
        ax_a.text(
            bar.get_x() + bar.get_width() / 2,
            val + 1.4,
            f"{val}/50\n({val * 2}%)",
            ha="center",
            va="bottom",
            fontsize=9.6,
            fontweight="bold",
            color=TEXT_DARK,
        )

    # Honest FINAL_FAIL callout inside Panel A
    _box(bg_ax, 0.036, 0.468, 0.438, 0.064, fc=ROSE_LIGHT, ec=ROSE, lw=1.3, rad=0.010, zorder=3)
    _pill(bg_ax, 0.044, 0.484, 0.118, 0.032, "V09-Final: FINAL_FAIL", fc=ROSE, ec=ROSE, tc="#FFFFFF", fontsize=8.4, zorder=4)
    bg_ax.text(
        0.172,
        0.500,
        "双集 100 题 Full 59/100（持平 QueryOnly）· MAB 仅 16/50（门槛 35，\n含 23 道 ReDial 缺 entity2id.json）· 空答 5 题（上限 2）"
        if zh
        else "Joint 100q Full 59/100 (= QueryOnly) · MAB 16/50 (< 35 gate;\n23 ReDial lacked entity2id.json) · 5 empty answers (> 2 limit)",
        ha="left",
        va="center",
        fontsize=8.6,
        color=ROSE_DARK,
        linespacing=1.32,
        zorder=4,
    )

    # Panel B frame (Top-Right): LoCoMo conv-50 100 new questions
    _box(bg_ax, 0.512, 0.455, 0.466, 0.425, fc=PANEL_BG, ec=BORDER, lw=1.4, rad=0.015)
    bg_ax.text(
        0.532,
        0.854,
        "B. LoCoMo conv-50 100 道新题（严格答对与输入折减）"
        if zh
        else "B. LoCoMo conv-50 · 100 New Questions (Strict Correct & Input Drop)",
        ha="left",
        va="center",
        fontsize=12.4,
        fontweight="bold",
        color=TEXT_DARK,
    )
    bg_ax.text(
        0.532,
        0.824,
        "T5 BGE 严格答对 74/100，阅读输入较 T0 减少 78.98%（单段对话，非跨项目等效）"
        if zh
        else "T5 BGE scores 74/100 strict with −78.98% reader input vs T0 (single conversation)",
        ha="left",
        va="center",
        fontsize=9.5,
        color=TEXT_MUTED,
    )

    ax_b = fig.add_axes([0.560, 0.602, 0.395, 0.192], facecolor=PANEL_BG)
    loc_labels = ["T0 全文\n(23.6k tok)", "T1 早期\nQueryPro", "T4 Full-E5\n双层认知", "T5 BGE\n零写入强向量"] if zh else ["T0 Full\n(23.6k tok)", "T1 Early\nQueryPro", "T4 Full-E5\nCognitive", "T5 BGE\n¥0 Write"]
    loc_vals = [79, 68, 72, 74]
    loc_deltas = ["基准" if zh else "Baseline", "−94.86%", "−78.53%", "−78.98%"]
    loc_colors = [DARK_BG, SLATE, VIOLET, TEAL]
    x_b = np.arange(len(loc_labels))
    bars_b = ax_b.bar(x_b, loc_vals, width=0.52, color=loc_colors, edgecolor="none", zorder=3)
    ax_b.set_ylim(0, 102)
    ax_b.set_ylabel("严格答对 / 100" if zh else "Strict correct / 100", fontsize=10.0, fontweight="bold", color=TEXT_DARK)
    ax_b.set_xticks(x_b)
    ax_b.set_xticklabels(loc_labels, fontsize=9.5, fontweight="bold", color=TEXT_DARK)
    ax_b.grid(axis="y", color=GRID, linestyle="--", linewidth=0.9, zorder=0)
    for spine in ("top", "right"):
        ax_b.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax_b.spines[spine].set_color(BORDER)
    for bar, val, delta in zip(bars_b, loc_vals, loc_deltas):
        ax_b.text(
            bar.get_x() + bar.get_width() / 2,
            val + 2.0,
            f"{val}/100\n({delta})",
            ha="center",
            va="bottom",
            fontsize=9.3,
            fontweight="bold",
            color=TEXT_DARK,
        )

    _box(bg_ax, 0.526, 0.468, 0.438, 0.064, fc=TEAL_LIGHT, ec=TEAL, lw=1.2, rad=0.010, zorder=3)
    bg_ax.text(
        0.542,
        0.500,
        "配对统计：T5 − T0 = −5 pp，95% 区间 [−13, +3] pp · T4 − T5 = −2 pp [−9, +5] pp\n"
        "说明：仅通过点估计内部参考线，尚不构成跨项目统计非劣效结论"
        if zh
        else "Paired stats: T5 − T0 = −5 pp, 95% CI [−13, +3] pp · T4 − T5 = −2 pp [−9, +5] pp\n"
        "Note: passed internal point reference on one thread; not a universal equivalence proof",
        ha="left",
        va="center",
        fontsize=8.7,
        color=TEAL_DARK,
        linespacing=1.35,
        zorder=4,
    )

    # Panel C frame (Bottom Full-Width): Prefix Cache Cost Reversal
    _box(bg_ax, 0.022, 0.088, 0.956, 0.342, fc=PANEL_BG, ec=AMBER, lw=1.6, rad=0.015)
    bg_ax.text(
        0.042,
        0.402,
        "C. 为什么减少 79% 输入仍可能多花钱？LoCoMo conv-50 百题真实成本账（检索 + 回答，不含裁判）"
        if zh
        else "C. Why −79% Reader Input Can Still Cost More: LoCoMo conv-50 Cost per 100 Questions (Excl. Judge)",
        ha="left",
        va="center",
        fontsize=12.2,
        fontweight="bold",
        color=TEXT_DARK,
    )

    # Sub-chart C1: Observed Bailian 98.87% Cache Hit
    _box(bg_ax, 0.036, 0.106, 0.452, 0.270, fc=BG, ec=ROSE, lw=1.2, rad=0.012, zorder=3)
    bg_ax.text(
        0.052,
        0.350,
        "情景 1 · 观测前缀缓存（T0 命中率 98.87%）"
        if zh
        else "Scenario 1 · Observed Prefix Cache (98.87% T0 Hit)",
        ha="left",
        va="center",
        fontsize=10.8,
        fontweight="bold",
        color=ROSE_DARK,
        zorder=4,
    )
    _pill(bg_ax, 0.354, 0.335, 0.122, 0.030, "T5 = 3.80× T0", fc=ROSE_LIGHT, ec=ROSE, tc=ROSE_DARK, fontsize=9.6, zorder=4)

    ax_c1 = fig.add_axes([0.115, 0.214, 0.340, 0.106], facecolor=BG)
    y_c = np.arange(2)
    c1_vals = [0.233, 0.885]
    ax_c1.barh(y_c, c1_vals, height=0.52, color=[EMERALD, ROSE], zorder=3)
    ax_c1.set_yticks(y_c)
    ax_c1.set_yticklabels(["T0 全文" if zh else "T0 Full", "T5 BGE"], fontsize=10.2, fontweight="bold", color=TEXT_DARK)
    ax_c1.set_xlim(0, 1.18)
    ax_c1.set_xlabel("百题估费 (¥)" if zh else "Est. cost / 100q (¥)", fontsize=8.8, fontweight="bold", color=TEXT_MUTED, labelpad=2)
    ax_c1.invert_yaxis()
    ax_c1.grid(axis="x", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    for spine in ("top", "right"):
        ax_c1.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax_c1.spines[spine].set_color(BORDER)
    ax_c1.text(0.233 + 0.03, 0, "¥0.233", va="center", fontsize=10.4, fontweight="bold", color=EMERALD_DARK)
    ax_c1.text(0.885 + 0.03, 1, "¥0.885 (3.80×)", va="center", fontsize=10.4, fontweight="bold", color=ROSE_DARK)
    bg_ax.text(
        0.052,
        0.124,
        "主因：Listwise Selector 占检索轨 LLM 费 94.2%，且精选缓存命中为 0"
        if zh
        else "Driver: Listwise Selector took 94.2% of retrieval LLM spend with 0 cache hits",
        ha="left",
        va="center",
        fontsize=8.9,
        color=TEXT_BODY,
        zorder=4,
    )

    # Sub-chart C2: All-Miss Counterfactual Bounds
    _box(bg_ax, 0.512, 0.106, 0.452, 0.270, fc=BG, ec=EMERALD, lw=1.2, rad=0.012, zorder=3)
    bg_ax.text(
        0.528,
        0.350,
        "情景 2 · 输入未命中缓存（低复用 / 频繁改前缀）"
        if zh
        else "Scenario 2 · All-Miss Cache (Low Reuse)",
        ha="left",
        va="center",
        fontsize=10.6,
        fontweight="bold",
        color=EMERALD_DARK,
        zorder=4,
    )
    _pill(
        bg_ax,
        0.830,
        0.335,
        0.124,
        0.030,
        "方向反转 · 更省费" if zh else "Ranking Reverses",
        fc=EMERALD_LIGHT,
        ec=EMERALD,
        tc=EMERALD_DARK,
        fontsize=9.1,
        zorder=4,
    )

    ax_c2 = fig.add_axes([0.592, 0.214, 0.340, 0.106], facecolor=BG)
    c2_vals = [2.358, 1.398]
    ax_c2.barh(y_c, c2_vals, height=0.52, color=[SLATE, EMERALD], zorder=3)
    ax_c2.set_yticks(y_c)
    ax_c2.set_yticklabels(["T0 仅输入" if zh else "T0 Input", "T5 上界" if zh else "T5 Upper"], fontsize=10.0, fontweight="bold", color=TEXT_DARK)
    ax_c2.set_xlim(0, 3.15)
    ax_c2.set_xlabel("百题估费边界 (¥)" if zh else "Cost bound / 100q (¥)", fontsize=8.8, fontweight="bold", color=TEXT_MUTED, labelpad=2)
    ax_c2.invert_yaxis()
    ax_c2.grid(axis="x", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    for spine in ("top", "right"):
        ax_c2.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax_c2.spines[spine].set_color(BORDER)
    ax_c2.text(2.358 + 0.06, 0, "≥ ¥2.358", va="center", fontsize=10.4, fontweight="bold", color=TEXT_DARK)
    ax_c2.text(1.398 + 0.06, 1, "≤ ¥1.398", va="center", fontsize=10.4, fontweight="bold", color=EMERALD_DARK)
    bg_ax.text(
        0.528,
        0.124,
        "固定已生成输出复算：T5 估费上界低于全文仅输入下界；可稳定缓存时先测全文"
        if zh
        else "Fixed-output bounds: T5 upper < T0 input floor; test full text when cacheable",
        ha="left",
        va="center",
        fontsize=8.9,
        color=TEXT_BODY,
        zorder=4,
    )

    # Bottom Audit Denominator Strip (separate from 50q LME row!)
    _box(bg_ax, 0.022, 0.022, 0.956, 0.048, fc=DARK_BG, ec=DARK_BG, lw=0, rad=0.010)
    bg_ax.text(
        0.500,
        0.046,
        "独立引文与时点审计（V09-Final）：Full 百题中 16 题无引用，已给 ID 153/153 可见（原库逐字匹配 124/153，原话层 122/153）· 最长背景 4,558 时点 × 2 入口 = 9,116 次（全轮 15,486 次）0 未来泄漏"
        if zh
        else "Separate Audit (V09-Final): Full had 16/100 uncited answers; supplied IDs 153/153 visible (124/153 DB verbatim, 122/153 raw layer) · Longest history 4,558×2 = 9,116 checks (15,486 total), 0 future leaks",
        ha="center",
        va="center",
        fontsize=9.2,
        color="#E2E8F0",
        zorder=4,
    )

    return _save(fig, "benchmarks", lang, font)


# ---------------------------------------------------------------------------
# 5. Performance, 19.93s Zero-Key Onboarding Breakdown & Backend Boundaries
# ---------------------------------------------------------------------------
def render_performance(lang: str) -> Path:
    font = _set_fonts(lang)
    zh = lang == "zh"

    fig = _make_fig(16.8, 10.2)
    bg_ax = fig.add_axes([0.010, 0.014, 0.980, 0.972], facecolor=BG)
    bg_ax.set_xlim(0, 1)
    bg_ax.set_ylim(0, 1)
    bg_ax.axis("off")

    _header(
        ax=bg_ax,
        title="本地 SQLite 单库实测性能、19.9 秒零 Key 起步与后端边界"
        if zh
        else "Local SQLite Engine Benchmarks, 19.9 s Zero-Key Timing & Boundaries",
        subtitle="所有计时均为单机本地实测（非高并发 QPS SLA）· 明确区分 SQLite local 模式与 PostgreSQL 16 + pgvector 服务端模式"
        if zh
        else "Single-host local measurements (not a concurrent QPS SLA) · Clear split between SQLite local mode and PG16 + pgvector server mode",
        tag="v1.0.1 · 05",
        y_title=0.952,
        y_sub=0.909,
    )

    # Panel A (Top-Left): sqlite-vec vs Qdrant Local Latency + 50k Memory/Disk badge
    _box(bg_ax, 0.022, 0.415, 0.466, 0.460, fc=PANEL_BG, ec=BORDER, lw=1.4, rad=0.015)
    bg_ax.text(
        0.042,
        0.848,
        "A. sqlite-vec vs Qdrant Local（384 维 E5 Top-20 热查 P95）"
        if zh
        else "A. sqlite-vec vs Qdrant Local (384d E5 Top-20 Warm P95)",
        ha="left",
        va="center",
        fontsize=12.0,
        fontweight="bold",
        color=TEXT_DARK,
    )
    bg_ax.text(
        0.042,
        0.818,
        "同机排除编码耗时实测 · Exact Top-20 100% 一致 · 对数刻度展示"
        if zh
        else "Same-host query-only timing (excl. encoding) · 100% exact Top-20 parity · Log scale",
        ha="left",
        va="center",
        fontsize=9.3,
        color=TEXT_MUTED,
    )

    ax_a = fig.add_axes([0.072, 0.530, 0.392, 0.255], facecolor=PANEL_BG)
    scales = ["1k", "10k", "50k"]
    sv_ms = [1.35, 5.16, 24.72]
    qd_ms = [15.4, 140.84, 668.82]
    ratios = ["11.4×", "27.3×", "27.1×"]
    x_s = np.arange(len(scales))
    w = 0.34
    b1 = ax_a.bar(x_s - w / 2, sv_ms, width=w, color=EMERALD, label="sqlite-vec (单库)" if zh else "sqlite-vec (embedded)", zorder=3)
    b2 = ax_a.bar(x_s + w / 2, qd_ms, width=w, color=SLATE, label="Qdrant Local", zorder=3)
    ax_a.set_yscale("log")
    ax_a.set_ylim(0.6, 2200)
    ax_a.set_ylabel("P95 延迟 (ms, log)" if zh else "P95 latency (ms, log)", fontsize=9.8, fontweight="bold", color=TEXT_DARK)
    ax_a.set_xticks(x_s)
    ax_a.set_xticklabels(scales, fontsize=10.5, fontweight="bold", color=TEXT_DARK)
    ax_a.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    ax_a.legend(loc="upper left", frameon=True, facecolor=BG, edgecolor=BORDER, fontsize=9.2)
    for spine in ("top", "right"):
        ax_a.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax_a.spines[spine].set_color(BORDER)
    for bar, v in zip(b1, sv_ms):
        ax_a.text(bar.get_x() + bar.get_width() / 2, v * 1.18, f"{v:.2f}", ha="center", va="bottom", fontsize=9.1, fontweight="bold", color=EMERALD_DARK)
    for bar, v, r in zip(b2, qd_ms, ratios):
        ax_a.text(bar.get_x() + bar.get_width() / 2, v * 1.18, f"{v:.1f}\n({r})", ha="center", va="bottom", fontsize=8.8, fontweight="bold", color=TEXT_MUTED)

    # 50k resource footprint pill strip inside Panel A
    _box(bg_ax, 0.036, 0.430, 0.438, 0.056, fc=EMERALD_LIGHT, ec=EMERALD, lw=1.2, rad=0.010, zorder=3)
    bg_ax.text(
        0.255,
        0.458,
        "50k 规模占用：峰值内存 131.9 vs 514.8 MiB（省 74%） · 磁盘 86.1 vs 200.0 MiB"
        if zh
        else "50k footprint: 131.9 vs 514.8 MiB peak RAM (−74%) · 86.1 vs 200.0 MiB disk",
        ha="center",
        va="center",
        fontsize=9.2,
        fontweight="bold",
        color=EMERALD_DARK,
        zorder=4,
    )

    # Panel B (Top-Right): Single-host End-to-End Warm P95 & Prior-Slot Selection
    _box(bg_ax, 0.512, 0.415, 0.466, 0.460, fc=PANEL_BG, ec=BORDER, lw=1.4, rad=0.015)
    bg_ax.text(
        0.532,
        0.848,
        "B. 单机热查 P95 与 SQLite 旧槽筛选（两组独立工作负载）"
        if zh
        else "B. Single-Host Warm P95 & Prior-Slot Selection (2 Separate Tests)",
        ha="left",
        va="center",
        fontsize=12.0,
        fontweight="bold",
        color=TEXT_DARK,
    )
    bg_ax.text(
        0.532,
        0.818,
        "仅测本地单机 SQLite 热查路径，不含云端规划/精选与阅读器耗时"
        if zh
        else "Local SQLite warm paths on one CPU host; excludes cloud planner/selector & reader",
        ha="left",
        va="center",
        fontsize=9.3,
        color=TEXT_MUTED,
    )

    ax_b = fig.add_axes([0.662, 0.556, 0.288, 0.228], facecolor=PANEL_BG)
    p_labels = (
        [
            "10k 混合检索 · Auto\n（预热 10 / 测 80）",
            "10k 混合检索 · MCP\n（预热 10 / 测 80）",
            "3,600 活跃槽旧槽筛选\n（预热 8 / 测 60）",
        ]
        if zh
        else [
            "10k Hybrid · Auto\n(10 warm / 80 runs)",
            "10k Hybrid · MCP\n(10 warm / 80 runs)",
            "3,600-Slot Selection\n(8 warm / 60 runs)",
        ]
    )
    p_vals = [52.2, 84.6, 43.8]
    p_colors = [TEAL, BLUE, VIOLET]
    y_p = np.arange(len(p_labels))
    ax_b.barh(y_p, p_vals, height=0.52, color=p_colors, edgecolor="none", zorder=3)
    ax_b.set_yticks(y_p)
    ax_b.set_yticklabels(p_labels, fontsize=9.3, fontweight="bold", color=TEXT_DARK)
    ax_b.set_xlim(0, 112)
    ax_b.set_xlabel("P95 延迟 (ms)" if zh else "P95 latency (ms)", fontsize=9.8, fontweight="bold", color=TEXT_DARK)
    ax_b.invert_yaxis()
    ax_b.grid(axis="x", color=GRID, linestyle="--", linewidth=0.8, zorder=0)
    for spine in ("top", "right"):
        ax_b.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax_b.spines[spine].set_color(BORDER)
    for idx, (val, col) in enumerate(zip(p_vals, p_colors)):
        ax_b.text(val + 2.5, idx, f"{val:.1f} ms", va="center", ha="left", fontsize=10.5, fontweight="bold", color=col)

    _box(bg_ax, 0.526, 0.430, 0.438, 0.056, fc=BLUE_LIGHT, ec=BLUE, lw=1.2, rad=0.010, zorder=3)
    bg_ax.text(
        0.745,
        0.458,
        "双环境全量验证：PG16 2,500/2,500 (0 跳过) · BM25 Ext-2a 200/200 逐字节一致"
        if zh
        else "Verified suites: PG16 2,500/2,500 (0 skipped) · BM25 Ext-2a 200/200 byte-identical",
        ha="center",
        va="center",
        fontsize=9.0,
        fontweight="bold",
        color=BLUE_DARK,
        zorder=4,
    )

    # Panel C (Bottom Strip): 19.93s Zero-Key Onboarding Timing Breakdown
    _box(bg_ax, 0.022, 0.145, 0.956, 0.242, fc=PANEL_BG, ec=TEAL, lw=1.6, rad=0.015)
    bg_ax.text(
        0.042,
        0.358,
        "C. v0.10.0 陌生开发者 3 分钟零 Key 隔离实测拆解（墙钟总耗时 19.934 秒 ≤ 180 秒门槛）"
        if zh
        else "C. v0.10.0 Zero-Key Isolated Onboarding Breakdown (Total Wall Clock 19.934 s ≤ 180 s Gate)",
        ha="left",
        va="center",
        fontsize=12.0,
        fontweight="bold",
        color=TEXT_DARK,
    )
    bg_ax.text(
        0.958,
        0.358,
        "预置运行依赖，不含首次联网下载 · 0 外联"
        if zh
        else "Pre-staged wheels, excl. first download · 0 egress",
        ha="right",
        va="center",
        fontsize=9.4,
        color=TEXT_MUTED,
    )

    segments = (
        [
            ("隔离环境", 0.203, SLATE),
            ("Editable 安装", 6.607, BLUE),
            ("doctor 诊断", 1.143, VIOLET),
            ("6 步冒烟演示 (smoke_local --summary)", 9.510, EMERALD),
            ("SDK 与真实服务启停", 2.472, AMBER),
        ]
        if zh
        else [
            ("Venv", 0.203, SLATE),
            ("Editable install", 6.607, BLUE),
            ("doctor", 1.143, VIOLET),
            ("6-step smoke demo (smoke_local --summary)", 9.510, EMERALD),
            ("SDK + server lifecycle", 2.472, AMBER),
        ]
    )
    total_s = sum(s[1] for s in segments)
    bar_x0, bar_w, bar_y, bar_h = 0.042, 0.916, 0.264, 0.056
    cur_x = bar_x0
    for idx, (name, sec, col) in enumerate(segments):
        seg_w = max(bar_w * (sec / total_s), 0.012)
        if idx == len(segments) - 1:
            seg_w = (bar_x0 + bar_w) - cur_x
        bg_ax.add_patch(Rectangle((cur_x, bar_y), seg_w, bar_h, facecolor=col, edgecolor="#FFFFFF", linewidth=1.2, zorder=3))
        if seg_w > 0.085:
            bg_ax.text(
                cur_x + seg_w / 2,
                bar_y + bar_h / 2,
                f"{sec:.2f} s",
                ha="center",
                va="center",
                fontsize=10.2,
                fontweight="bold",
                color="#FFFFFF",
                zorder=4,
            )
        cur_x += seg_w

    # Clean legend cards under stacked bar with exact 0.916 span [0.042, 0.958]
    leg_x = 0.042
    leg_gap = 0.012
    leg_widths = [0.134, 0.162, 0.146, 0.270, 0.156]
    for (name, sec, col), lw_box in zip(segments, leg_widths):
        _box(bg_ax, leg_x, 0.168, lw_box, 0.068, fc=BG, ec=col, lw=1.2, rad=0.009, zorder=3)
        bg_ax.text(leg_x + 0.012, 0.214, name, ha="left", va="center", fontsize=9.0, fontweight="bold", color=TEXT_DARK, zorder=4)
        bg_ax.text(leg_x + 0.012, 0.184, f"{sec:.3f} s  ({sec / total_s * 100:.1f}%)", ha="left", va="center", fontsize=8.9, fontweight="bold", color=col, zorder=4)
        leg_x += lw_box + leg_gap

    # Bottom Honest Backend & CI Boundary Banner (explicit SQLite vs PG16!)
    _box(bg_ax, 0.022, 0.024, 0.956, 0.094, fc=DARK_BG, ec=DARK_BG, lw=0, rad=0.014)
    bg_ax.text(
        0.042,
        0.088,
        "部署与验收边界（SQLite local vs PostgreSQL 16 服务端）"
        if zh
        else "DEPLOYMENT & VERIFICATION BOUNDARIES (SQLITE LOCAL VS POSTGRESQL 16 SERVER)",
        ha="left",
        va="center",
        fontsize=10.4,
        fontweight="bold",
        color="#FCD34D",
        zorder=4,
    )
    bg_ax.text(
        0.042,
        0.052,
        "• MEMWEAVE_MODE=local 与七档预设限定 SQLite 单库（以上为单机热查而非并发 QPS SLA）；\n"
        "• PG16 + pgvector 走服务端模式（v1.0.1：9 节点跨平台 CI 覆盖 Py3.11–3.13 / Windows / local-embed / PG16 2,500 项与 Docker 冒烟，18 连发零漂移）。"
        if zh
        else "• MEMWEAVE_MODE=local & 7 presets use SQLite (single-host warm latency, not a QPS SLA);\n"
        "• PG16 + pgvector runs in server mode (v1.0.1: 9-job CI across Py3.11–3.13, Windows, local-embed, PG16 2,500 tests & Docker smoke; 18 releases zero drift).",
        ha="left",
        va="center",
        fontsize=8.9,
        color="#E2E8F0",
        linespacing=1.35,
        zorder=4,
    )

    return _save(fig, "performance", lang, font)


def main() -> None:
    for lang in ("zh", "en"):
        render_workflow_correction(lang)
        render_architecture(lang)
        render_presets_egress(lang)
        render_benchmarks(lang)
        render_performance(lang)


if __name__ == "__main__":
    main()
