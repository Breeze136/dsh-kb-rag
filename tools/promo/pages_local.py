#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_local.py — G06 本地优先：断网仍可检索，0 上传 / 0 API 费用。

6 秒循环：网络状态从在线切到离线，检索照常命中，底部给出三个数字。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG

P = T.LIGHT
TOTAL = 6.0


def _badge(s: SVG, c: dict) -> None:
    # 在线
    with s.group('opacity="0"', motion.fade(0.5, 1.4, TOTAL)):
        s.rect(760, 300, 80, 40, rx=20, fill=P["tint"])
        s.circle(784, 320, 5, fill=P["ok"])
        s.text(798, 326, c["online"], kind="sans", weight="medium", size=14,
               fill=P["accent"])
    # 离线
    with s.group('opacity="0"', motion.fade(1.4, 5.4, TOTAL)):
        s.rect(760, 300, 80, 40, rx=20, fill=P["card"], stroke=P["line"], sw=1.2)
        s.circle(784, 320, 5, fill=P["err"])
        s.text(798, 326, c["offline"], kind="sans", weight="medium", size=14,
               fill=P["err"])
        s.line(770, 334, 830, 306, P["err"], 1.6, opacity=0.7)


def _hits(s: SVG, c: dict) -> None:
    for i, (title, meta) in enumerate(((c["hit1"], c["hit1_meta"]),
                                       (c["hit2"], c["hit2_meta"]))):
        y = 500 + i * 62
        with s.group('opacity="0"', motion.fade(2.2 + i * 0.4, 5.4, TOTAL)):
            s.rect(300, y - 26, 1000, 54, rx=12, fill=P["card"], stroke=P["line"],
                   sw=1.1)
            s.text(324, y + 2, title, kind="sans", weight="regular", size=17,
                   fill=P["ink2"], max_width=700)
            s.text(324, y + 22, meta, kind="mono", weight="regular", size=11,
                   fill=P["muted"], max_width=700)
            C.chip(s, 1190, y - 16, "kb_search", size=11, h=24)


def render_local_first(lang: str) -> SVG:
    c = T.COPY["motion_local"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)
    _badge(s, c)

    # 查询条
    with s.group('opacity="0"', motion.fade(1.2, 5.4, TOTAL)):
        s.rect(300, 380, 1000, 54, rx=14, fill=P["card"], stroke=P["line"], sw=1.2)
        s.text(324, 414, c["query"], kind="sans", weight="regular", size=18,
               fill=P["ink2"], max_width=940)
        s.text(1276, 414, "kb_search", kind="mono", weight="medium", size=12,
               fill=P["accent"], anchor="end")
    with s.group('opacity="0"', motion.fade(1.4, 5.4, TOTAL)):
        s.rect(300, 444, 1000, 4, rx=2, fill=P["tint3"])
        s.add('<rect x="300" y="444" width="0" height="4" rx="2" fill="%s">%s</rect>'
              % (P["accent"], motion.width(1.5, 2.2, TOTAL, 1000)))

    _hits(s, c)

    # 三个数字
    for i, text in enumerate(c["kpis"]):
        x = 300 + i * 340
        with s.group('opacity="0"', motion.fade(3.2 + i * 0.15, 5.4, TOTAL)):
            s.rect(x, 632, 310, 84, rx=14, fill=P["tint"])
            s.text(x + 24, 682, text, kind="serif", weight="semibold", size=24,
                   fill=P["accent_deep"], max_width=270, outline=True)
    with s.group('opacity="0"', motion.fade(4.0, 5.4, TOTAL)):
        s.text(300, 758, c["note"], kind="sans", weight="regular", size=14,
               fill=P["muted"], max_width=1000)

    C.footer(s, c)
    return s
