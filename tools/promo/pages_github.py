#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_github.py — GitHub README / Release 用的横版页面（1600×900）。

字号按“1600 宽、README 里显示 1000 宽”设计：正文 18px → 显示约 11px，
和现有 fig-b / explainer 的观感一致。
"""
from __future__ import annotations

from . import tokens as T
from .scenes import icon, verdict_row
from .svgkit import SVG, text_width

P = T.LIGHT


def _title_block(s: SVG, c: dict):
    s.text(80, 96, c["eyebrow"], kind="mono", weight="medium", size=16,
           fill=P["accent"], tracking=3)
    s.text(80, 176, c["title"], kind="serif", weight="semibold", size=56,
           fill=P["ink"], max_width=1440, outline=True)
    s.text(80, 228, c["sub"], kind="sans", weight="regular", size=26,
           fill=P["ink2"], max_width=1440)


# ------------------------------------------------------------------ 流程
def render_pipeline(lang: str) -> SVG:
    c = T.COPY["pipeline"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    _title_block(s, c)

    w, h, y = 336.0, 440.0, 300.0
    gap = (1440 - 4 * w) / 3
    xs = [80 + i * (w + gap) for i in range(4)]
    for i, (x, stage) in enumerate(zip(xs, c["stages"])):
        focus = stage.get("focus", False)
        s.rect(x, y, w, h, rx=16, fill=P["card"],
               stroke=P["accent"] if focus else P["line"],
               sw=1.6 if focus else 1.2, shadow=True)
        if focus:
            s.line(x + 22, y + 2.5, x + w - 22, y + 2.5, P["accent"], 3)

        s.rect(x + 24, y + 26, 38, 30, rx=8,
               fill=P["accent"] if focus else P["tint"])
        s.text(x + 43, y + 47, stage["num"], kind="mono", weight="semibold",
               size=15, fill=P["card"] if focus else P["accent"], anchor="middle")
        s.text(x + 74, y + 47, stage["tag"], kind="mono", weight="medium",
               size=14, fill=P["accent"] if focus else P["muted"], tracking=2.5)
        icon(s, stage["icon"], x + w - 52, y + 44, 21, P["accent"], plate=P["tint"])

        s.text(x + 24, y + 122, stage["title"], kind="serif", weight="semibold",
               size=30, fill=P["ink"], outline=True)
        s.line(x + 24, y + 146, x + w - 24, y + 146, P["edge"], 1.2)

        top = y + 196
        for j, (txt, kind) in enumerate(stage["items"]):
            by = top + j * 40
            if kind == "mono":
                s.text(x + 24, by, txt, kind="mono", weight="regular", size=15,
                       fill=P["accent"], max_width=w - 48)
            else:
                s.circle(x + 28, by - 6, 2.8, fill=P["bar"])
                s.text(x + 42, by, txt, kind="sans", weight="regular", size=19.5,
                       fill=P["ink2"], max_width=w - 66)

        s.text(x + 24, y + h - 26, stage["note"], kind="sans", weight="regular",
               size=15, fill=P["muted"])

        if i < 3:
            s.arrow(x + w + 6, y + h / 2, x + w + gap - 6, y + h / 2)

    s.line(80, 796, 1520, 796, P["edge"], 1.2)
    s.text(80, 834, c["foot1"], kind="sans", weight="regular", size=17,
           fill=P["muted"], max_width=1440)
    s.circle(86, 864, 3.2, fill=P["accent"])
    s.text(98, 869, c["foot2"], kind="sans", weight="regular", size=17,
           fill=P["ink2"], max_width=1400)
    return s


# ------------------------------------------------------------------ 证据核对
def render_verify(lang: str) -> SVG:
    c = T.COPY["verify"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    _title_block(s, c)

    cx, cy, cw, ch = 80.0, 300.0, 620.0, 250.0
    s.rect(cx, cy, cw, ch, rx=16, fill=P["card"], stroke=P["line"], sw=1.2, shadow=True)
    s.text(cx + 24, cy + 38, c["claim_label"], kind="mono", weight="medium",
           size=14.5, fill=P["muted"], tracking=2)
    for i, line in enumerate(c["claim_lines"]):
        s.text(cx + 24, cy + 98 + i * 46, line, kind="serif", weight="semibold",
               size=28, fill=P["ink"], max_width=cw - 48, outline=True)
    s.text(cx + 24, cy + ch - 30, c["claim_meta"], kind="mono", weight="regular",
           size=15, fill=P["muted"], max_width=cw - 48)

    s.arrow(cx + cw + 4, cy + 54, 792, cy + 54)

    s.text(800, 288, "VERDICT", kind="mono", weight="medium", size=14,
           fill=P["muted"], tracking=2.5)
    colors = [P["ok"], P["warn"], P["err"], P["miss"]]
    for i, ((name, meaning), color) in enumerate(zip(c["verdicts"], colors)):
        verdict_row(s, 800, 304 + i * 114, 720, 100, name, meaning, color)

    ex, ey, ew, eh = 80.0, 580.0, 620.0, 220.0
    s.rect(ex, ey, ew, eh, rx=16, fill=P["card"], stroke=P["line"], sw=1.2, shadow=True)
    s.text(ex + 24, ey + 38, c["evidence_label"], kind="mono", weight="medium",
           size=13, fill=P["accent"], tracking=1.4, max_width=ew - 48)
    for i, line in enumerate(c["evidence_lines"]):
        s.text(ex + 24, ey + 94 + i * 38, line, kind="serif", weight="regular",
               size=25, fill=P["ink"], max_width=ew - 48, outline=True)
    s.text(ex + 24, ey + eh - 30, c["evidence_meta"], kind="mono", weight="regular",
           size=13, fill=P["muted"], max_width=ew - 48)

    s.line(80, 840, 1520, 840, P["edge"], 1.2)
    head, _, rest = c["foot"].partition(" · ")
    s.text(80, 874, head, kind="mono", weight="semibold", size=16, fill=P["accent"])
    hw = text_width(head, "mono", "semibold", 16)
    s.text(80 + hw + 12, 874, rest, kind="sans", weight="regular", size=16,
           fill=P["muted"], max_width=1440 - hw - 12)
    s.text(1520, 874, c["note"], kind="sans", weight="regular", size=14,
           fill=P["miss"], anchor="end")
    return s
