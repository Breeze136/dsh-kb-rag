#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/scenes.py — 可复用的视觉单元：K 徽标、线性图标、判定行、答案卡。"""
from __future__ import annotations

from . import tokens as T
from .svgkit import SVG, fmt, glyph_bounds, glyph_path, text_width


# ------------------------------------------------------------------ K 徽标
def k_mark(s: SVG, cx: float, cy: float, ink_h: float, fill: str) -> float:
    b = glyph_bounds("serif", "bold", "K")
    scale = ink_h / (b[3] - b[1])
    tx = cx - scale * (b[0] + b[2]) / 2
    ty = cy + scale * (b[1] + b[3]) / 2
    d = glyph_path("serif", "bold", "K")
    s.add('<path d="%s" transform="translate(%s %s) scale(%s %s)" fill="%s"/>'
          % (d, fmt(tx), fmt(ty), fmt(scale), fmt(-scale), fill))
    return scale * (b[2] - b[0])


def k_plate(s: SVG, x: float, y: float, size: float, fill: str,
            k_fill: str, stroke: str | None = None, ink_ratio: float = 0.52):
    s.rect(x, y, size, size, rx=size * 0.26, fill=fill,
           stroke=stroke or s.p["plate_line"], sw=1.5)
    k_mark(s, x + size / 2, y + size / 2, size * ink_ratio, k_fill)


# ------------------------------------------------------------------ 线性图标
def icon(s: SVG, kind: str, cx: float, cy: float, r: float, color: str,
         plate: str | None = None):
    if plate:
        s.circle(cx, cy, r, fill=plate)
    k = r * 0.42
    sw = max(1.4, r * 0.075)
    if kind == "doc":
        s.rect(cx - k * 0.82, cy - k, k * 1.64, k * 2, rx=k * 0.28,
               stroke=color, sw=sw)
        s.line(cx - k * 0.48, cy - k * 0.42, cx + k * 0.48, cy - k * 0.42, color, sw)
        s.line(cx - k * 0.48, cy - k * 0.02, cx + k * 0.48, cy - k * 0.02, color, sw)
        s.line(cx - k * 0.48, cy + k * 0.38, cx + k * 0.22, cy + k * 0.38, color, sw)
    elif kind == "search":
        s.circle(cx - k * 0.18, cy - k * 0.18, k * 0.62, stroke=color, sw=sw)
        s.line(cx + k * 0.3, cy + k * 0.3, cx + k * 0.92, cy + k * 0.92, color, sw)
        s.circle(cx - k * 0.18, cy - k * 0.18, k * 0.22, fill=color)
    elif kind == "quote":
        s.text(cx, cy + k * 0.62, "\u201c", kind="serif", weight="bold",
               size=k * 2.1, fill=color, anchor="middle", outline=True)
    elif kind == "page":
        s.rect(cx - k * 0.78, cy - k, k * 1.56, k * 2, rx=k * 0.24,
               stroke=color, sw=sw)
        s.line(cx - k * 0.42, cy - k * 0.52, cx + k * 0.42, cy - k * 0.52, color, sw * 1.4)
        for i, w in enumerate((0.78, 0.58, 0.68)):
            s.line(cx - k * 0.42, cy - k * 0.03 + i * k * 0.4,
                   cx - k * 0.42 + k * 0.84 * w, cy - k * 0.03 + i * k * 0.4,
                   color, sw * 1.1)
    else:
        raise ValueError(kind)


# ------------------------------------------------------------------ 判定行
def verdict_row(s: SVG, x: float, y: float, w: float, h: float,
                name: str, meaning: str, color: str):
    p = s.p
    s.rect(x, y, w, h, rx=14, fill=p["card"], stroke=p["line"], sw=1.3)
    s.circle(x + 30, y + h / 2, 7, fill=color)
    s.text(x + 58, y + 38, name, kind="mono", weight="semibold", size=17,
           fill=color)
    s.text(x + 58, y + 76, meaning, kind="sans", weight="regular", size=21,
           fill=p["ink2"], max_width=w - 88)


# ------------------------------------------------------------------ 答案卡（XHS 封面）
def answer_card(s: SVG, x: float, y: float, w: float, h: float,
                c: dict, quote_size: float = 32, label_size: float = 22,
                meta_size: float = 21):
    p = s.p
    s.rect(x, y, w, h, rx=22, fill=p["card"], stroke=p["line"], sw=1.4, shadow=True)

    inner = x + 40
    s.text(inner, y + 60, c["card_label"], kind="mono", weight="medium",
           size=label_size, fill=p["muted"], tracking=1.4)

    line1, line2 = c["quote"]
    w1 = text_width(line1, "serif", "regular", quote_size)
    w2 = text_width(line2, "serif", "regular", quote_size)
    assert w1 <= w - 120 and w2 <= w - 120, (w1, w2, w)

    b1 = y + 138
    b2 = b1 + quote_size * 1.5
    # 第二行整行高亮：这一段就是“答案里的那句话”
    s.rect(inner - 8, b2 - quote_size * 1.06, w2 + 20, quote_size * 1.44,
           rx=10, fill=p["tint"])
    s.text(inner, b1, line1, kind="serif", weight="regular", size=quote_size,
           fill=p["ink"], max_width=w - 120, outline=True)
    s.text(inner, b2, line2, kind="serif", weight="regular", size=quote_size,
           fill=p["ink"], max_width=w - 120, outline=True)
    s.text(inner + w2 + 16, b2 - 4, "[1]", kind="mono", weight="semibold",
           size=quote_size * 0.66, fill=p["accent"])

    s.line(inner, y + h - 118, x + w - 40, y + h - 118, p["edge"], 1.2)
    s.text(inner, y + h - 76, c["meta1"], kind="mono", weight="regular",
           size=meta_size, fill=p["muted"], max_width=w - 80)
    s.text(inner, y + h - 38, c["meta2"], kind="mono", weight="regular",
           size=meta_size, fill=p["accent"], max_width=w - 80)
