#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_features.py — 功能 GIF 演示：kb_verify 核对、kb_figures 插图。

两条都是 10 秒循环，共用“标题 + 会话窗口 + 用户气泡 + 工具卡”的壳；
与 pages_motion 的入库/回答流共用色板、字体和 SMIL 辅助函数。
"""
from __future__ import annotations

import math

from . import motion
from . import tokens as T
from .scenes import k_plate
from .svgkit import SVG, fmt, text_width

P = T.LIGHT
TOTAL = 10.0


# ------------------------------------------------------------------ 壳
def _shell(s: SVG, c: dict):
    s.text(80, 80, c["eyebrow"], kind="mono", weight="medium", size=15,
           fill=P["accent"], tracking=3)
    s.text(80, 132, c["title"], kind="serif", weight="semibold", size=42,
           fill=P["ink"], max_width=1440, outline=True)
    s.text(80, 170, c["sub"], kind="sans", weight="regular", size=20,
           fill=P["muted"], max_width=1440)
    s.rect(140, 210, 1320, 630, rx=20, fill=P["card"], stroke=P["line"],
           sw=1.3, shadow=True)
    for x in (172, 190, 208):
        s.circle(x, 236, 5, fill=P["bar"])
    s.text(232, 242, c["window"], kind="mono", weight="regular", size=14,
           fill=P["muted"])
    s.text(1428, 242, "kb-rag", kind="mono", weight="medium", size=13,
           fill=P["accent"], anchor="end")
    s.line(140, 262, 1460, 262, P["edge"], 1.2)


def _bubble(s: SVG, text: str):
    w = text_width(text, "sans", "regular", 20) + 56
    x = 1420 - w
    with s.group('opacity="0"', motion.slide(0.4, 9.4, TOTAL, dy=10)):
        s.rect(x, 280, w, 52, rx=16, fill=P["tint"])
        s.text(x + 28, 313, text, kind="sans", weight="regular", size=20,
               fill=P["ink2"], max_width=w - 40)


def _assistant(s: SVG, text: str):
    with s.group('opacity="0"', motion.fade(1.2, 9.4, TOTAL)):
        k_plate(s, 180, 346, 32, P["tint"], P["accent"], ink_ratio=0.54)
        s.text(224, 370, text, kind="sans", weight="regular", size=20,
               fill=P["ink2"], max_width=1180)


def _final(s: SVG, text: str, t: float, color: str | None = None):
    with s.group('opacity="0"', motion.fade(t, 9.4, TOTAL)):
        s.circle(188, 795, 4, fill=color or P["accent"])
        s.text(206, 801, text, kind="sans", weight="regular", size=20,
               fill=color or P["ink2"], max_width=1180)


def _footer(s: SVG, c: dict):
    s.text(80, 872, c["foot"], kind="mono", weight="regular", size=13,
           fill=P["muted"])
    s.text(1520, 872, "kb-rag", kind="mono", weight="regular", size=13,
           fill=P["muted"], anchor="end")


# ------------------------------------------------------------------ kb_verify
def _verdict_tile(s: SVG, x: float, y: float, w: float, h: float,
                  name: str, meaning: str, color: str):
    s.rect(x, y, w, h, rx=12, fill=P["card"], stroke=P["line"], sw=1.2)
    s.circle(x + 24, y + h / 2, 5.5, fill=color)
    s.text(x + 44, y + 25, name, kind="mono", weight="semibold", size=16,
           fill=color)
    s.text(x + 44, y + 47, meaning, kind="sans", weight="regular", size=16,
           fill=P["ink2"], max_width=w - 60)


def render_verify_demo(lang: str) -> SVG:
    c = T.COPY["motion_verify"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    _shell(s, c)
    _bubble(s, c["prompt"])
    _assistant(s, c["assistant"])

    with s.group('opacity="0"', motion.fade(1.8, 9.4, TOTAL)):
        s.rect(180, 410, 1240, 360, rx=16, fill=P["card"], stroke=P["line"],
               sw=1.2, shadow=True)
        s.rect(180, 410, 5, 360, rx=2.5, fill=P["accent"])
        s.text(212, 444, c["card_tag"], kind="mono", weight="medium", size=14,
               fill=P["accent"])
        s.text(1388, 444, c["card_status"], kind="mono", weight="regular", size=13,
               fill=P["muted"], anchor="end")
        s.line(212, 460, 1388, 460, P["edge"], 1.2)

        with s.group('opacity="0"', motion.fade(2.0, 9.4, TOTAL)):
            s.text(212, 488, c["claim_label"], kind="mono", weight="medium", size=11,
                   fill=P["muted"], tracking=1.5)
            s.text(212, 522, c["claim"], kind="serif", weight="regular", size=24,
                   fill=P["ink"], max_width=1160, outline=True)

        colors = [P["ok"], P["warn"], P["err"], P["miss"]]
        spots = [(212, 548), (812, 548), (212, 616), (812, 616)]
        for i, ((name, meaning), (x, y)) in enumerate(zip(c["verdicts"], spots)):
            with s.group('opacity="0"', motion.fade(2.4 + i * 0.3, 9.4, TOTAL)):
                _verdict_tile(s, x, y, 580, 58, name, meaning, colors[i])

        # author_claim 被标成结论（只描边，别盖住 tile 里的文字）
        with s.group('opacity="0"', motion.fade(4.6, 9.4, TOTAL)):
            s.rect(812, 548, 580, 58, rx=12, fill="none", stroke=P["warn"], sw=2.2)
            s.text(1372, 568, "← 结论" if lang == "zh" else "← verdict",
                   kind="mono", weight="semibold", size=12, fill=P["warn"],
                   anchor="end")

        with s.group('opacity="0"', motion.fade(4.0, 9.4, TOTAL)):
            s.text(212, 694, c["evidence_label"], kind="mono", weight="medium",
                   size=11, fill=P["accent"], tracking=1.2)
            s.text(212, 720, c["evidence"], kind="serif", weight="regular", size=20,
                   fill=P["ink"], max_width=1160, outline=True)
            s.text(212, 746, c["locator"], kind="mono", weight="regular", size=12,
                   fill=P["muted"], max_width=1160)

    _final(s, c["result"], 5.6, P["warn"])
    _footer(s, c)
    return s


# ------------------------------------------------------------------ kb_figures
def _hex_points(cx: float, cy: float, r: float, rot: float) -> str:
    pts = []
    for k in range(6):
        a = math.radians(60 * k + rot)
        pts.append("%s,%s" % (fmt(cx + r * math.cos(a)), fmt(cy + r * math.sin(a))))
    return " ".join(pts)


def _micrograph(s: SVG, x: float, y: float, w: float, h: float):
    s.rect(x, y, w, h, rx=12, fill=P["tint2"], stroke=P["plate_line"], sw=1.2)
    s.text(x + 16, y + 26, "Fig. 2", kind="mono", weight="medium", size=12,
           fill=P["accent"], tracking=1)
    specs = [
        (0.16, 0.34, 30, 0), (0.32, 0.22, 38, 8), (0.52, 0.34, 46, 0),
        (0.72, 0.22, 34, 12), (0.84, 0.52, 28, 0), (0.44, 0.64, 42, 0),
        (0.22, 0.72, 32, 6), (0.66, 0.70, 36, 10),
    ]
    for i, (fx, fy, r, rot) in enumerate(specs):
        cx, cy = x + fx * w, y + fy * h
        with s.group('opacity="0"', motion.fade(2.4 + i * 0.11, 9.4, TOTAL)):
            s.add('<polygon points="%s" fill="%s" fill-opacity="0.30" '
                  'stroke="%s" stroke-opacity="0.75" stroke-width="1.6"/>'
                  % (_hex_points(cx, cy, r, rot), P["tint3"], P["accent"]))
    with s.group('opacity="0"', motion.fade(3.2, 9.4, TOTAL)):
        s.path("M %s %s C %s %s, %s %s, %s %s" % (
            fmt(x + 0.10 * w), fmt(y + 0.52 * h),
            fmt(x + 0.30 * w), fmt(y + 0.40 * h),
            fmt(x + 0.58 * w), fmt(y + 0.58 * h),
            fmt(x + 0.92 * w), fmt(y + 0.46 * h)),
            stroke=P["accent"], sw=1.1, opacity=0.35)
    with s.group('opacity="0"', motion.fade(3.6, 9.4, TOTAL)):
        s.line(x + w - 128, y + h - 32, x + w - 44, y + h - 32, P["ink2"], 2)
        s.line(x + w - 128, y + h - 38, x + w - 128, y + h - 26, P["ink2"], 1.6)
        s.line(x + w - 44, y + h - 38, x + w - 44, y + h - 26, P["ink2"], 1.6)
        s.text(x + w - 86, y + h - 44, "5 µm", kind="mono", weight="regular",
               size=11, fill=P["muted"], anchor="middle")


def render_figures_demo(lang: str) -> SVG:
    c = T.COPY["motion_figures"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    _shell(s, c)
    _bubble(s, c["prompt"])
    _assistant(s, c["assistant"])

    with s.group('opacity="0"', motion.fade(1.8, 9.4, TOTAL)):
        s.rect(180, 410, 1240, 360, rx=16, fill=P["card"], stroke=P["line"],
               sw=1.2, shadow=True)
        s.rect(180, 410, 5, 360, rx=2.5, fill=P["accent"])
        s.text(212, 444, c["card_tag"], kind="mono", weight="medium", size=14,
               fill=P["accent"])
        s.text(1388, 444, c["card_status"], kind="mono", weight="regular", size=13,
               fill=P["muted"], anchor="end")
        s.line(212, 460, 1388, 460, P["edge"], 1.2)

        # 左：图 + 图注
        with s.group('opacity="0"', motion.fade(2.2, 9.4, TOTAL)):
            _micrograph(s, 212, 444 + 22, 560, 250)
            s.text(212, 744, c["fig_caption"], kind="sans", weight="regular",
                   size=14, fill=P["muted"], max_width=560)

        # 右：元数据 + markdown 行 + 说明
        with s.group('opacity="0"', motion.fade(2.8, 9.4, TOTAL)):
            s.text(812, 486, c["fig_label"], kind="mono", weight="medium", size=12,
                   fill=P["accent"], tracking=1.2)
            s.lines(812, 522, c["fig_title_lines"], 30, kind="serif",
                    weight="regular", size=20, fill=P["ink"], outline=True,
                    max_width=560)
            s.text(812, 584, c["fig_meta"], kind="mono", weight="regular", size=13,
                   fill=P["muted"], max_width=560)

        with s.group('opacity="0"', motion.fade(3.8, 9.4, TOTAL)):
            s.rect(812, 606, 560, 50, rx=10, fill=P["tint"])
            s.text(824, 638, c["md"], kind="mono", weight="regular", size=13,
                   fill=P["accent"], max_width=536)

        with s.group('opacity="0"', motion.fade(4.8, 9.4, TOTAL)):
            s.text(812, 692, c["note"], kind="sans", weight="regular", size=15,
                   fill=P["muted"], max_width=560)

    _final(s, c["result"], 5.8)
    _footer(s, c)
    return s
