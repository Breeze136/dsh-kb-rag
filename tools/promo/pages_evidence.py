#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_evidence.py — G01 原句证据：答案里的数字 → 原句 + 章节页码。

10 秒循环。与 answer-flow 的分工：那条讲「答案怎么来」，这条讲「数字怎么核」。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG, fmt, text_width

P = T.LIGHT
TOTAL = 10.0


def render_evidence_quote(lang: str) -> SVG:
    c = T.COPY["motion_evidence"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)
    C.bubble(s, c["query"], 0.5, TOTAL)

    # 答案卡
    C.card(s, 180, 366, 1240, 168, 1.2, 9.2, TOTAL)
    with s.group('opacity="0"', motion.fade(1.3, 9.2, TOTAL)):
        C.card_head(s, 180, 366, c["card_tag"], c["card_time"])

    # 答案句：整句淡入，关键词高亮扫过（不逐字写，避免与高亮时刻耦合）
    x0, y0, size = 212, 472, 27
    prefix, hi, suffix = c["answer_prefix"], c["answer_hi"], c["answer_suffix"]
    full = prefix + hi + suffix
    w_pre = text_width(prefix, "serif", "regular", size)
    w_hi = text_width(hi, "serif", "regular", size)
    w_all = text_width(full, "serif", "regular", size)
    with s.group('opacity="0"', motion.fade(1.9, 9.2, TOTAL)):
        s.add('<rect x="%s" y="%s" width="0" height="38" rx="6" fill="%s">%s</rect>'
              % (fmt(x0 + w_pre - 2), fmt(y0 - 30), P["tint"],
                 motion.width(2.0, 2.6, TOTAL, w_hi + 10)))
    with s.group('opacity="0"', motion.fade(1.5, 9.2, TOTAL)):
        s.text(x0, y0, full, kind="serif", weight="regular", size=size,
               fill=P["ink"], max_width=1120, outline=True)
    # [1] 与连线
    chip_x = x0 + w_all + 14
    with s.group('opacity="0"', motion.fade(2.6, 9.2, TOTAL)):
        s.rect(chip_x, y0 - 28, 40, 31, rx=8, fill=P["tint"])
        s.text(chip_x + 20, y0 - 7, "[1]", kind="mono", weight="semibold",
               size=16, fill=P["accent"], anchor="middle")
        s.line(chip_x + 20, y0 + 10, chip_x + 20, 548, P["accent"], 1.2,
               dash="3 5", opacity=0.55)

    # 证据面板
    C.card(s, 180, 556, 1240, 250, 2.9, 9.2, TOTAL)
    with s.group('opacity="0"', motion.fade(3.0, 9.2, TOTAL)):
        C.card_head(s, 180, 556, c["ev_tag"], "")
    C.typed(s, 212, 646, QUOTE[lang], 3.6, 5.6, TOTAL,
            kind="serif", weight="regular", size=22, max_width=1170)
    with s.group('opacity="0"', motion.fade(5.6, 9.2, TOTAL)):
        s.text(212, 700, c["context"], kind="sans", weight="regular", size=15,
               fill=P["muted"], max_width=1170)
    with s.group('opacity="0"', motion.fade(6.2, 9.2, TOTAL)):
        s.text(212, 748, c["locator"], kind="mono", weight="regular", size=12,
               fill=P["accent"], max_width=1170)
    C.footer(s, c)
    return s


# 原句用英文（与 answer-flow / verify-demo 的占位句一致）
QUOTE = {
    "zh": "Nucleation is dominated by grain boundaries and surface defects.",
    "en": "Nucleation is dominated by grain boundaries and surface defects.",
}
