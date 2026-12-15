#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_speed.py — G05 quick / deep 同题两档。

8 秒循环：同一个问题，左边 quick 0.35 s 一句话，右边 deep 1.8 s 精排 + 引文链，
底部收束到同一句结论。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG

P = T.LIGHT
TOTAL = 8.0


def _panel(s: SVG, c: dict, x: int, w: int, tag: str, time_s: str,
           t_in: float, rows: list[str] | None, note: str) -> None:
    C.card(s, x, 330, w, 380, t_in, 7.2, TOTAL)
    with s.group('opacity="0"', motion.fade(t_in + 0.1, 7.2, TOTAL)):
        s.text(x + 32, 366, tag, kind="mono", weight="medium", size=14,
               fill=P["accent"])
        s.text(x + w - 32, 366, time_s, kind="mono", weight="medium", size=16,
               fill=P["accent"], anchor="end")
        s.line(x + 32, 384, x + w - 32, 384, P["edge"], 1.2)
        s.text(x + 32, 424, c["query"], kind="sans", weight="regular", size=16,
               fill=P["muted"], max_width=w - 64)
    if rows:
        for i, row in enumerate(rows):
            with s.group('opacity="0"', motion.fade(2.4 + i * 0.35, 7.2, TOTAL)):
                s.circle(x + 40, 470 + i * 52, 4, fill=P["accent"])
                s.text(x + 56, 475 + i * 52, row, kind="sans", weight="regular",
                       size=17, fill=P["ink2"], max_width=w - 100)
    with s.group('opacity="0"', motion.fade(t_in + 0.5, 7.2, TOTAL)):
        s.text(x + 32, 676, note, kind="mono", weight="regular", size=11,
               fill=P["muted"], max_width=w - 64)


def render_quick_deep(lang: str) -> SVG:
    c = T.COPY["motion_quickdeep"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)

    # 左：quick
    _panel(s, c, 180, 580, c["quick_tag"], c["quick_time"], 0.6, None,
           c["quick_note"])
    with s.group('opacity="0"', motion.fade(1.0, 7.2, TOTAL)):
        lines = ([c["quick_answer"]] if lang == "zh"
                 else ["Pre-treatment lowers nucleation", "density and enlarges domains."])
        s.lines(212, 470, lines, 30, kind="serif", weight="regular", size=22,
                fill=P["ink"], max_width=516, outline=True)
        s.rect(628, 444, 36, 28, rx=8, fill=P["tint"])
        s.text(646, 463, "[1]", kind="mono", weight="semibold", size=14,
               fill=P["accent"], anchor="middle")

    # 右：deep
    _panel(s, c, 820, 640, c["deep_tag"], c["deep_time"], 1.6,
           c["deep_rows"], c["deep_note"])

    # 结论
    with s.group('opacity="0"', motion.fade(5.2, 7.2, TOTAL)):
        s.rect(180, 740, 1240, 50, rx=14, fill=P["tint"])
        s.text(212, 772, c["conclusion"], kind="sans", weight="medium", size=17,
               fill=P["accent_deep"], max_width=1180)

    C.footer(s, c)
    return s
