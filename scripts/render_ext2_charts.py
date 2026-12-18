"""Render the two Ext-2a charts directly from a completed test summary.

Offline rendering requires Pillow, fontTools and fonts with Latin and Chinese
coverage. Use --regular and --bold to supply local TTF/OTF/TTC fonts on Linux.
"""
import argparse
import hashlib
import json
import warnings
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

ARMS = {
    "rolling_window": "Rolling-Window", "plain_bm25": "Plain-BM25",
    "plain_vector_rag": "Plain-Vector-RAG", "recency_vector_rag": "Recency-Vector-RAG",
    "memweave_fast": "MemWeave-Fast", "memweave_hybrid": "MemWeave-Hybrid",
}
INK, SECONDARY, LINE = "#102840", "#445F75", "#CEDBE5"
TEAL, ORANGE, BLUE = "#03685F", "#AC411F", "#315DA7"
W, H, DPI = 3360, 2210, 240


def render(data, lang, regular, bold, out, checksum):
    zh = lang == "zh"
    image = Image.new("RGB", (W, H), "#FFFFFF")
    draw = ImageDraw.Draw(image)
    glyphs, fonts, boxes, values = {}, {}, [], {}
    for path in (regular, bold):
        with TTFont(str(path), fontNumber=0) as font:
            glyphs[path] = set(font.getBestCmap())

    def label(x, y, text, size=39, *, weight=False, color=INK, align="center", key=None):
        path = bold if weight else regular
        if missing := {c for c in text if ord(c) not in glyphs[path]}:
            raise ValueError(f"Missing font glyphs {missing}")
        if (path, size) not in fonts:
            fonts[path, size] = ImageFont.truetype(str(path), size)
        font = fonts[path, size]
        a, b, c, d = draw.textbbox((0, 0), text, font=font)
        left = round(x - {"left": 0, "right": c - a, "center": (c - a) / 2}[align])
        top = round(y - (d - b) / 2)
        right, bottom = left + c - a, top + d - b
        if min(left, top, W - right, H - bottom) < 12:
            raise ValueError(f"Clipped label {text}")
        for l, t, r, end, other in boxes:
            if left < r and right > l and top < end and bottom > t:
                raise ValueError(f"Overlapping labels {other} and {text}")
        boxes.append((left, top, right, bottom, text))
        draw.text((left - a, top - b), text, font=font, fill=color)
        if key:
            values[key] = dict(text=text, box=[left, top, right, bottom],
                               pixels=hashlib.sha256(image.crop((left, top, right, bottom)).tobytes()).hexdigest())

    def line(y):
        draw.line((112, y, W - 112, y), fill=LINE, width=3)

    def heading(y, text):
        draw.rectangle((114, y - 25, 126, y + 25), fill=TEAL)
        label(155, y, text, 46, weight=True, align="left")

    def cell(x, y, width, arm, key, bad=False):
        rate = data[arm]["metrics"][key]
        p = rate["yes"] / rate["n"]
        if round(100 * p, 2) != rate["pct"]:
            raise ValueError("Inconsistent percentage")
        scale = (["#F0F4F7", "#FBE5D8", "#F7C69B", "#E47D46", "#BA5127", ORANGE] if bad else
                 ["#F0F4F7", "#DCF3EE", "#B1E4D9", "#78CCBB", "#198476", TEAL])
        index = round(p * 5)
        draw.rounded_rectangle((x - width // 2, y - 47, x + width // 2, y + 47), 12, fill=scale[index])
        label(x, y, f"{rate['yes']}/{rate['n']}", 43, weight=True, color="#FFFFFF" if index >= 4 else INK,
              key=arm + "." + key)

    label(112, 98, "MEMWEAVE    /    EXT-2A     +     v0.12.0", 38, color=TEAL, weight=True, align="left")
    label(W - 112, 98, "5 个项目     64 道题     384 份回执" if zh else "5 projects     64 questions     384 receipts",
          37, color=SECONDARY, align="right")
    label(110, 225, "跨会话代码决策与工程背景检索" if zh else "Retrieving decisions and engineering context",
          77, weight=True, align="left")
    label(115, 330, "每格为命中次数 / 题数。绿色列越高越好，橙色列和延迟越低越好。"
          if zh else "Counts show hits / questions. Higher is better in green. Lower is better for orange outcomes and latency.",
          38, color=SECONDARY, align="left")
    line(405)
    heading(490, "A    同一原话流和 1,800 Token 上限" if zh else "A    Same event stream and 1,800-token limit")
    columns = [("active", "现值", "Current"), ("invariant", "老约束", "Invariant"),
               ("paraphrase", "入槽换词", "Reworded"), ("prose", "自由文本", "Free text"),
               ("exact_history", "历史精确", "As-of exact"), ("obsolete", "旧值污染", "Obsolete"),
               ("future", "未来泄露", "Future leak")]
    label(116, 605, "基线" if zh else "Method", 38, color=SECONDARY, align="left")
    for j, (_, cn, en) in enumerate(columns):
        label(810 + 267 * j, 605, cn if zh else en, 36, color=TEAL if j < 5 else ORANGE, weight=True)
    label(2630, 605, "P95 延迟 (ms)" if zh else "P95 latency (ms)", 37, color=BLUE, weight=True, align="left")
    max_ms = max(a["p95_ms"] for a in data.values())
    for i, (arm, title) in enumerate(ARMS.items()):
        y = 710 + i * 119
        label(116, y, title, 40, weight=True, align="left")
        for j, (key, _, _) in enumerate(columns):
            cell(810 + 267 * j, y, 243, arm, key, j >= 5)
        ms = data[arm]["p95_ms"]
        draw.rectangle((2630, y - 11, 3050, y + 11), fill="#E7EEF7")
        draw.rectangle((2630, y - 11, 2630 + round(420 * ms / max_ms), y + 11), fill=BLUE)
        label(3245, y, f"{ms:.2f}", 40, color=BLUE, weight=True, align="right", key=arm + ".p95_ms")
    line(1415)
    heading(1500, "B    代码锚点与写入原语" if zh else "B    Code anchors and write guarantees")
    detail = [("detected", "失鲜检出", "Detected"), ("reason", "精确原因", "Reasons"),
              ("unknown", "严格未知", "Unknown"), ("stale", "过期写拦截", "Stale write"),
              ("idempotent", "重放幂等", "Idempotent"), ("verbatim", "逐字溯源", "Verbatim"),
              ("false_alarm", "兄弟误报", "False alarm")]
    for j, (_, cn, en) in enumerate(detail):
        label(860 + 365 * j, 1610, cn if zh else en, 36, color=TEAL if j != 6 else ORANGE, weight=True)
    for i, arm in enumerate(list(ARMS)[-2:]):
        y = 1715 + i * 116
        label(116, y, ARMS[arm], 40, weight=True, align="left")
        for j, (key, _, _) in enumerate(detail):
            cell(860 + 365 * j, y, 334, arm, key, j == 6)
    line(1920)
    label(115, 2000, "四条原文基线不支持 B 中的原语。两个预设在浅历史中均返回 commit_moved，严格 UNKNOWN 各失 5 题。"
          if zh else "The four raw-text controls lack the APIs in B. Both presets returned commit_moved on all five shallow histories.",
          36, color=SECONDARY, align="left")
    label(115, 2100, "每组 29 次文本检索计时。离线合成项目，指标衡量交付证据，不代表代码任务通过率。"
          if zh else "Timing covers 29 reads per method. Synthetic offline projects measure delivered evidence, not coding success.",
          36, color=SECONDARY, align="left")
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("summary_sha256", checksum)
    metadata.add_text("measurements", json.dumps(values, separators=(",", ":")), zip=True)
    image.save(out, pnginfo=metadata, dpi=(DPI, DPI))
    with Image.open(out) as final:
        final.load()
        assert all(abs(x - DPI) < .02 for x in final.info["dpi"]) and final.size == (W, H)
    return dict(file=out.name, sha256=hashlib.sha256(out.read_bytes()).hexdigest(), labels=len(boxes),
                measured=len(values), dpi=DPI, dimensions=[W,H], overlap=0, clipped=0, missing_glyphs=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--output", type=Path, default=Path("docs/assets"))
    parser.add_argument("--regular", type=Path, default=Path("C:/Windows/Fonts/msyh.ttc"))
    parser.add_argument("--bold", type=Path, default=Path("C:/Windows/Fonts/msyhbd.ttc"))
    args = parser.parse_args()
    source = args.summary.read_bytes()
    data = json.loads(source)["test"]
    assert set(data) == set(ARMS) and all(v["cases"] == 64 and v["reads"] == 29 for v in data.values())
    args.output.mkdir(exist_ok=True, parents=True)
    checksum = hashlib.sha256(source).hexdigest()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = [render(data, lang, args.regular, args.bold, args.output / f"coding_ext2_{lang}.png", checksum)
                  for lang in ("zh", "en")]
    print(json.dumps(dict(summary_sha256=checksum, charts=result, warnings=0), indent=2))


if __name__ == "__main__":
    main()
