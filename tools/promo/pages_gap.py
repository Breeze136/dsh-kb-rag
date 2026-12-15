#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_gap.py — G03 补库闭环：库内无 → kb_web → kb_fetch → 入库 → 再查。

14 秒循环。左侧四步进度，右侧同一块区域按步骤换内容；每步之间有 0.2 s 重叠淡出。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG, text_width

P = T.LIGHT
TOTAL = 14.0
STEPS = [(360, 0.8, 3.0), (450, 3.3, 5.6), (540, 5.8, 8.1), (630, 8.3, 12.6)]
PANEL = (500, 340, 920, 470)


def _stepper(s: SVG, c: dict) -> None:
    with s.group('opacity="0"', motion.fade(0.6, 12.8, TOTAL)):
        s.line(200, 360, 200, 630, P["edge"], 1.6)
    for y, _a, _b in STEPS:
        s.circle(200, y, 6, fill=P["bar"])
    for i, (y, t_in, _t_out) in enumerate(STEPS):
        # 点亮后保持到结尾：步骤是「已经走过」的，不该随内容淡出
        with s.group('opacity="0"', motion.fade(t_in, 12.8, TOTAL)):
            s.rect(180, y - 24, 288, 56, rx=14, fill=P["tint"])
            s.circle(200, y, 14, fill=P["accent"])
            s.text(200, y + 5, "%02d" % (i + 1), kind="mono", weight="semibold",
                   size=12, fill=P["card"], anchor="middle")
            s.text(232, y + 2, c["steps"][i], kind="sans", weight="medium",
                   size=18, fill=P["ink"])
            s.text(232, y + 24, "STEP %d / 4" % (i + 1), kind="mono",
                   weight="regular", size=11, fill=P["muted"], tracking=1.0)


def _panel(s: SVG, c: dict) -> None:
    x, y, w, h = PANEL
    C.card(s, x, y, w, h, 0.8, 12.8, TOTAL)

    # 1) 库内无命中
    with s.group('opacity="0"', motion.fade(0.8, 2.8, TOTAL)):
        C.card_head(s, x, y, c["nohit_tag"], "0.33 s", line_w=w)
        s.text(532, 450, c["nohit"], kind="serif", weight="semibold", size=31,
               fill=P["ink"], max_width=840, outline=True)
        s.text(532, 492, c["nohit_sub"], kind="sans", weight="regular", size=16,
               fill=P["muted"], max_width=840)
        C.chip(s, 532, 522, c["nohit_hint"], size=12, h=30)

    # 2) kb_web 候选
    with s.group('opacity="0"', motion.fade(3.3, 5.3, TOTAL)):
        C.card_head(s, x, y, c["web_tag"], "1.2 s", line_w=w)
        s.text(532, 416, c["web_sub"], kind="sans", weight="regular", size=14,
               fill=P["muted"], max_width=840)
        for i, (title, meta, src) in enumerate(c["candidates"]):
            row = 456 + i * 60
            with s.group('opacity="0"', motion.fade(3.5 + i * 0.22, 5.3, TOTAL)):
                s.text(532, row, title, kind="sans", weight="regular", size=17,
                       fill=P["ink2"], max_width=620)
                s.text(532, row + 20, meta, kind="mono", weight="regular", size=11,
                       fill=P["muted"], max_width=620)
                C.chip(s, 1230, row - 18, src, size=11, h=24)

    # 3) kb_fetch 下载
    with s.group('opacity="0"', motion.fade(5.8, 7.8, TOTAL)):
        C.card_head(s, x, y, c["fetch_tag"], c["fetch_size"], line_w=w)
        s.text(532, 448, c["fetch_size"], kind="serif", weight="bold", size=34,
               fill=P["accent"], max_width=300)
        s.rect(532, 470, 700, 8, rx=4, fill=P["tint3"])
        s.add('<rect x="532" y="470" width="0" height="8" rx="4" fill="%s">%s</rect>'
              % (P["accent"], motion.width(6.0, 7.4, TOTAL, 700)))
        C.chip(s, 532, 504, c["fetch_done"], fill=P["tint"], fg=P["accent"],
               size=12, h=30)
        s.text(532, 576, "0 → %s" % c["fetch_size"], kind="mono", weight="regular",
               size=12, fill=P["muted"])

    # 4) 再查 + 答案
    with s.group('opacity="0"', motion.fade(8.3, 12.6, TOTAL)):
        C.card_head(s, x, y, c["retry_tag"], "0.29 s", line_w=w)
        s.text(532, 422, c["retry"], kind="sans", weight="medium", size=20,
               fill=P["accent_deep"], max_width=840)
        C.section_label(s, 532, 464, "ANSWER")
        w_text = text_width(c["answer"], "serif", "regular", 22, outline=True)
        C.typed(s, 532, 504, c["answer"], 8.8, 10.6, TOTAL,
                kind="serif", weight="regular", size=22, max_width=800)
        with s.group('opacity="0"', motion.fade(10.6, 12.6, TOTAL)):
            cx = 532 + w_text + 14
            s.rect(cx, 480, 40, 31, rx=8, fill=P["tint"])
            s.text(cx + 20, 501, "[1]", kind="mono", weight="semibold", size=16,
                   fill=P["accent"], anchor="middle")


def render_gap_fill(lang: str) -> SVG:
    c = T.COPY["motion_gap"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)
    C.bubble(s, c["query"], 0.5, TOTAL, y=276)
    _stepper(s, c)
    _panel(s, c)
    C.footer(s, c)
    return s
