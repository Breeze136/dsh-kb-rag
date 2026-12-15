#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_install.py — G07 一条命令安装：终端 → 四步 → 宿主 connected。

8 秒循环：逐字打出安装命令，四步依次完成，最后给出工具数与「connected」。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG

P = T.LIGHT
TOTAL = 8.0


def render_install(lang: str) -> SVG:
    c = T.COPY["motion_install"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)

    C.card(s, 180, 320, 1240, 420, 0.5, 7.2, TOTAL)
    with s.group('opacity="0"', motion.fade(0.6, 7.2, TOTAL)):
        s.text(212, 362, "TERMINAL", kind="mono", weight="medium", size=11,
               fill=P["muted"], tracking=1.5)
        s.text(212, 402, "›", kind="mono", weight="bold", size=20,
               fill=P["accent"])
    # 逐字打出命令
    C.typed(s, 240, 402, c["cmd"], 0.8, 2.2, TOTAL, kind="mono",
            weight="regular", size=18, fill=P["ink"], max_width=1080)

    # 四步
    for i, (step, state) in enumerate(zip(c["steps"], c["states"])):
        y = 470 + i * 46
        with s.group('opacity="0"', motion.fade(2.2 + i * 0.5, 7.2, TOTAL)):
            s.circle(224, y - 6, 8, fill=P["tint"], stroke=P["accent"], sw=1.4)
            s.text(224, y - 1, "✓", kind="sans", weight="semibold", size=11,
                   fill=P["accent"], anchor="middle")
            s.text(252, y, step, kind="sans", weight="regular", size=18,
                   fill=P["ink2"], max_width=600)
            C.chip(s, 1280, y - 22, state, size=11, h=26)

    # 宿主结果
    with s.group('opacity="0"', motion.fade(4.6, 7.2, TOTAL)):
        s.line(212, 640, 1388, 640, P["edge"], 1.2)
        s.text(212, 688, c["result_head"], kind="mono", weight="regular", size=13,
               fill=P["muted"])
        s.text(212, 730, c["result"], kind="mono", weight="semibold", size=18,
               fill=P["accent"], max_width=800)
        C.chip(s, 1180, 708, c["tools"], size=11, h=28)
    with s.group('opacity="0"', motion.fade(5.4, 7.2, TOTAL)):
        s.text(212, 790, c["note"], kind="sans", weight="regular", size=13,
               fill=P["muted"], max_width=1100)

    C.footer(s, c)
    return s
