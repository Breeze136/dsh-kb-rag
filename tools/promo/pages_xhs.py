#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_xhs.py — 小红书 3:4 封面（1080×1440）。"""
from __future__ import annotations

from . import tokens as T
from .scenes import answer_card, k_plate
from .svgkit import SVG, text_width

P = T.LIGHT


def render_cover(lang: str) -> SVG:
    c = T.COPY["xhs_cover"][lang]
    s = SVG(1080, 1440, P, "kb-rag · " + "".join(c["title"]), c["alt"])

    # 顶部：K + 字标 + 徽标
    k_plate(s, 80, 84, 72, P["tint"], P["accent"], ink_ratio=0.54)
    s.text(168, 140, c["wordmark"], kind="serif", weight="bold", size=46,
           fill=P["ink"], outline=True)

    badge = c["badge"]
    bw = text_width(badge, "sans", "medium", 20) + 40
    s.rect(1000 - bw, 96, bw, 44, rx=22, fill=P["tint"])
    s.text(1000 - bw + 20, 125, badge, kind="sans", weight="medium", size=20,
           fill=P["accent"])

    # 眉题 + 大标题
    s.text(80, 232, c["eyebrow"], kind="mono", weight="medium", size=24,
           fill=P["accent"], tracking=2)
    for i, line in enumerate(c["title"]):
        s.text(80, 352 + i * 140, line, kind="serif", weight="bold", size=112,
               fill=P["ink"], max_width=920, outline=True)

    # 副标题
    for i, line in enumerate(c["sub"]):
        s.text(80, 596 + i * 52, line, kind="sans", weight="regular", size=40,
               fill=P["ink2"], max_width=920)

    # 答案卡
    answer_card(s, 80, 740, 920, 372, c)

    # 三个标签
    x = 80.0
    for tag in c["tags"]:
        x += s.chip(x, 1160, tag, kind="sans", weight="medium", size=26,
                    padx=24, h=56, fill=P["tint"], fg=P["ink2"]) + 14

    # 页脚：本机实测数字
    s.text(80, 1310, c["foot"], kind="sans", weight="regular", size=23,
           fill=P["muted"], max_width=720)
    s.text(1000, 1358, c["note"], kind="sans", weight="regular", size=18,
           fill=P["miss"], anchor="end")
    return s
