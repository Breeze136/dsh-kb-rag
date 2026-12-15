#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_chain.py — G02 引文链：种子文献 → 它引用 / 引用它 → 关联文献。

12 秒循环。左右两条分支 + 底部关联统计；第 8 秒点亮一张被引卡并给出下一步。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG

P = T.LIGHT
TOTAL = 12.0


def _mini(s: SVG, x: int, y: int, title: str, meta: str,
          t_in: float, total: float = TOTAL) -> None:
    with s.group('opacity="0"', motion.fade(t_in, 11.4, total)):
        s.rect(x, y, 420, 64, rx=12, fill=P["card"], stroke=P["line"], sw=1.1)
        s.text(x + 20, y + 26, title, kind="sans", weight="regular", size=17,
               fill=P["ink2"], max_width=380)
        s.text(x + 20, y + 48, meta, kind="mono", weight="regular", size=11,
               fill=P["muted"], max_width=380)


def render_chain(lang: str) -> SVG:
    c = T.COPY["motion_chain"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)
    C.bubble(s, c["query"], 0.5, TOTAL)

    # 种子文献
    C.card(s, 450, 330, 700, 116, 0.9, 11.4, TOTAL)
    with s.group('opacity="0"', motion.fade(1.0, 11.4, TOTAL)):
        C.card_head(s, 450, 330, c["seed_tag"], "")
        s.text(482, 412, c["seed_title"], kind="serif", weight="regular",
               size=24, fill=P["ink"], max_width=640, outline=True)
        s.text(482, 436, c["seed_meta"], kind="mono", weight="regular", size=12,
               fill=P["muted"], max_width=640)

    # 两条分支
    with s.group('opacity="0"', motion.fade(1.8, 11.4, TOTAL)):
        s.path("M 800 446 C 760 476, 520 470, 392 488", stroke=P["accent"], sw=1.4,
               opacity=0.55)
        s.path("M 800 446 C 840 476, 1080 470, 1208 488", stroke=P["accent"],
               sw=1.4, opacity=0.55)

    # 左：它引用
    with s.group('opacity="0"', motion.fade(2.8, 11.4, TOTAL)):
        s.text(180, 500, c["left_head"], kind="mono", weight="medium", size=12,
               fill=P["accent"], tracking=1.2)
    for i, (title, meta) in enumerate(c["left"]):
        _mini(s, 180, 518 + i * 74, title, meta, 3.0 + i * 0.25)

    # 右：引用它
    with s.group('opacity="0"', motion.fade(4.6, 11.4, TOTAL)):
        s.text(1000, 500, c["right_head"], kind="mono", weight="medium", size=12,
               fill=P["accent"], tracking=1.2)
    for i, (title, meta) in enumerate(c["right"]):
        _mini(s, 1000, 518 + i * 74, title, meta, 4.8 + i * 0.25)

    # 关联文献
    with s.group('opacity="0"', motion.fade(6.4, 11.4, TOTAL)):
        s.rect(180, 742, 1240, 54, rx=14, fill=P["tint"])
        s.text(212, 776, c["related"], kind="sans", weight="regular", size=17,
               fill=P["accent_deep"], max_width=1180)
        C.chip(s, 1180, 754, "kb_search · deep", size=11, h=28)

    # 点亮第一张被引卡 + 下一步
    with s.group('opacity="0"', motion.fade(7.6, 11.4, TOTAL)):
        s.rect(1000, 518, 420, 64, rx=12, fill="none", stroke=P["accent"], sw=2.2)
        C.chip(s, 1000, 670, c["cta"], size=12, h=30)

    C.footer(s, c)
    return s
