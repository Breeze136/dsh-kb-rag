#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_vertical.py — 小红书 3:4 竖版（1080×1440）三条演示。

与 16:9 的区别不是裁切，而是重新排版：去掉浏览器窗框，改成「标题 → 纵向卡片堆」，
字号整体放大（手机上看），关键结论留在一屏内。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG, fmt, text_width

P = T.LIGHT
W, H = 1080, 1440
M = 72
CARD_W = W - M * 2


def vshell(s: SVG, c: dict) -> None:
    s.text(M, 120, c["eyebrow"], kind="mono", weight="medium", size=20,
           fill=P["accent"], tracking=3)
    s.text(M, 205, c["title"], kind="serif", weight="semibold", size=58,
           fill=P["ink"], max_width=CARD_W, outline=True)
    s.text(M, 262, c["sub"], kind="sans", weight="regular", size=24,
           fill=P["muted"], max_width=CARD_W)


def vfooter(s: SVG, c: dict) -> None:
    s.text(M, 1408, c["foot"], kind="mono", weight="regular", size=16,
           fill=P["muted"])


def vcard(s: SVG, x: int, y: int, w: int, h: int, t_in: float, t_out: float,
          total: float, accent: bool = True) -> None:
    with s.group('opacity="0"', motion.fade(t_in, t_out, total)):
        s.rect(x, y, w, h, rx=24, fill=P["card"], stroke=P["line"], sw=1.4,
               shadow=True)
        if accent:
            s.rect(x, y, 7, h, rx=3.5, fill=P["accent"])


def vlabel(s: SVG, x: int, y: int, text: str, color: str | None = None) -> None:
    s.text(x, y, text, kind="mono", weight="medium", size=16,
           fill=color or P["accent"], tracking=1.4)


# ------------------------------------------------------------------ 1) 原句证据
def render_evidence_vertical(lang: str) -> SVG:
    c = T.COPY["motion_evidence"]["zh"]
    total = 10.0
    s = SVG(W, H, P, "kb-rag · " + c["title"], c["alt"])
    vshell(s, c)

    # 答案卡
    vcard(s, M, 430, CARD_W, 300, 0.4, 9.2, total)
    vlabel(s, M + 36, 482, c["card_tag"])
    with s.group('opacity="0"', motion.fade(0.8, 9.2, total)):
        s.text(M + 36, 534, c["query"], kind="sans", weight="regular", size=22,
               fill=P["muted"], max_width=CARD_W - 72)
    # 答案：拆两行，关键词高亮（逗号留在第一行末，别让第二行以标点开头）
    sep = "，"
    line1 = c["answer_prefix"] + c["answer_hi"] + sep
    line2 = c["answer_suffix"].lstrip("，, ").strip()
    size = 36
    w_pre = text_width(c["answer_prefix"], "serif", "regular", size)
    w_hi = text_width(c["answer_hi"], "serif", "regular", size)
    with s.group('opacity="0"', motion.fade(1.2, 9.2, total)):
        s.add('<rect x="%s" y="%s" width="0" height="48" rx="8" fill="%s">%s</rect>'
              % (fmt(M + 36 + w_pre - 3), fmt(606), P["tint"],
                 motion.width(1.7, 2.3, total, w_hi + 12)))
        s.text(M + 36, 648, line1, kind="serif", weight="regular", size=size,
               fill=P["ink"], max_width=CARD_W - 100, outline=True)
        s.text(M + 36, 700, line2, kind="serif", weight="regular", size=size,
               fill=P["ink"], max_width=CARD_W - 100, outline=True)
    chip_x = M + 36 + max(text_width(line1, "serif", "regular", size),
                          text_width(line2, "serif", "regular", size)) + 18
    with s.group('opacity="0"', motion.fade(2.3, 9.2, total)):
        s.rect(min(chip_x, W - M - 60), 606, 48, 40, rx=10, fill=P["tint"])
        s.text(min(chip_x, W - M - 60) + 24, 633, "[1]", kind="mono",
               weight="semibold", size=20, fill=P["accent"], anchor="middle")

    # 原句卡
    vcard(s, M, 770, CARD_W, 470, 2.9, 9.2, total)
    vlabel(s, M + 36, 822, c["ev_tag"])
    quote_lines = (["Nucleation is dominated by grain boundaries",
                    "and surface defects."]
                   if lang == "zh" else
                   ["Nucleation is dominated by grain boundaries",
                    "and surface defects."])
    C.typed_lines(s, M + 36, 900, quote_lines, 3.3, 5.5, total,
                  line_gap=48, kind="serif", weight="regular", size=32,
                  max_width=CARD_W - 72)
    with s.group('opacity="0"', motion.fade(5.6, 9.2, total)):
        s.text(M + 36, 1020, c["context"], kind="sans", weight="regular",
               size=22, fill=P["muted"], max_width=CARD_W - 72)
    with s.group('opacity="0"', motion.fade(6.2, 9.2, total)):
        s.text(M + 36, 1090, c["locator"], kind="mono", weight="regular",
               size=18, fill=P["accent"], max_width=CARD_W - 72)

    vfooter(s, c)
    return s


# ------------------------------------------------------------------ 2) 补库闭环
def render_gap_vertical(lang: str) -> SVG:
    c = T.COPY["motion_gap"]["zh"]
    total = 14.0
    s = SVG(W, H, P, "kb-rag · " + c["title"], c["alt"])
    vshell(s, c)

    # 四步：横向芯片
    steps = [(0.8, 3.1), (3.3, 5.6), (5.8, 8.1), (8.3, 12.6)]
    for i, (t_in, _t_out) in enumerate(steps):
        x = M + i * 234
        with s.group('opacity="0"', motion.fade(t_in, 12.8, total)):
            s.rect(x, 400, 216, 66, rx=16, fill=P["tint"])
            s.circle(x + 34, 433, 13, fill=P["accent"])
            s.text(x + 34, 439, "%02d" % (i + 1), kind="mono", weight="semibold",
                   size=14, fill=P["card"], anchor="middle")
            s.text(x + 58, 441, c["steps"][i], kind="sans", weight="medium",
                   size=20, fill=P["ink"], max_width=150)

    # 详情卡
    vcard(s, M, 510, CARD_W, 560, 0.8, 12.8, total)
    x = M + 36
    # 1) 无命中
    with s.group('opacity="0"', motion.fade(0.8, 2.8, total)):
        vlabel(s, x, 566, c["nohit_tag"])
        s.text(x, 660, c["nohit"], kind="serif", weight="semibold", size=44,
               fill=P["ink"], max_width=CARD_W - 72, outline=True)
        s.text(x, 716, c["nohit_sub"], kind="sans", weight="regular", size=24,
               fill=P["muted"], max_width=CARD_W - 72)
        C.chip(s, x, 756, c["nohit_hint"], size=16, h=38)
        s.text(x, 900, "没有命中时不编造：先补库，再回答。", kind="sans",
               weight="regular", size=20, fill=P["muted"], max_width=CARD_W - 72)
    # 2) 库外候选
    with s.group('opacity="0"', motion.fade(3.3, 5.3, total)):
        vlabel(s, x, 566, c["web_tag"])
        s.text(x, 616, c["web_sub"], kind="sans", weight="regular", size=22,
               fill=P["muted"], max_width=CARD_W - 72)
        for i, (title, meta, src) in enumerate(c["candidates"]):
            y = 690 + i * 110
            with s.group('opacity="0"', motion.fade(3.5 + i * 0.22, 5.3, total)):
                s.text(x, y, title, kind="sans", weight="regular", size=26,
                       fill=P["ink2"], max_width=CARD_W - 120)
                s.text(x, y + 32, meta, kind="mono", weight="regular", size=16,
                       fill=P["muted"], max_width=CARD_W - 120)
                C.chip(s, W - M - 160, y - 30, src, size=13, h=30)
    # 3) 下载
    with s.group('opacity="0"', motion.fade(5.8, 7.8, total)):
        vlabel(s, x, 566, c["fetch_tag"])
        s.text(x, 690, c["fetch_size"], kind="serif", weight="bold", size=72,
               fill=P["accent"], max_width=400, outline=True)
        s.rect(x, 730, CARD_W - 72, 10, rx=5, fill=P["tint3"])
        s.add('<rect x="%s" y="730" width="0" height="10" rx="5" fill="%s">%s</rect>'
              % (fmt(x), P["accent"], motion.width(6.0, 7.4, total, CARD_W - 72)))
        C.chip(s, x, 780, c["fetch_done"], size=16, h=38)
        s.text(x, 860, "0 → %s" % c["fetch_size"], kind="mono",
               weight="regular", size=16, fill=P["muted"])
        s.text(x, 920, "下载后按内容哈希落位，再入库。", kind="sans",
               weight="regular", size=20, fill=P["muted"], max_width=CARD_W - 72)
    # 4) 再查
    with s.group('opacity="0"', motion.fade(8.3, 12.6, total)):
        vlabel(s, x, 566, c["retry_tag"])
        s.text(x, 650, c["retry"], kind="sans", weight="medium", size=30,
               fill=P["accent_deep"], max_width=CARD_W - 72)
        C.typed_lines(s, x, 740, [c["answer"]], 8.9, 10.8, total,
                      line_gap=48, kind="serif", weight="regular", size=28,
                      max_width=CARD_W - 72)
        with s.group('opacity="0"', motion.fade(10.8, 12.6, total)):
            s.line(x, 900, W - M - 36, 900, P["edge"], 1.2)
            s.text(x, 944, "Author G · 2024 · Carbon · §Abstract", kind="mono",
                   weight="regular", size=18, fill=P["muted"], max_width=560)
            C.chip(s, W - M - 210, 918, "已入库 · [1]", size=14, h=32)

    vfooter(s, c)
    return s


# ------------------------------------------------------------------ 3) 目录树
def render_tree_vertical(lang: str) -> SVG:
    c = T.COPY["motion_tree"]["zh"]
    total = 10.0
    s = SVG(W, H, P, "kb-rag · " + c["title"], c["alt"])
    vshell(s, c)

    # 未归类
    vcard(s, M, 430, CARD_W, 230, 0.6, 9.2, total, accent=False)
    vlabel(s, M + 36, 480, c["pile_head"], P["muted"])
    for i in range(10):
        sx = M + 36 + (i % 5) * 66
        sy = 520 + (i // 5) * 66
        s.rect(sx, sy, 36, 36, rx=6, fill=P["tint3"], stroke=P["plate_line"],
               sw=1.0)
    s.text(M + CARD_W - 36, 610, c["pile_count"], kind="sans",
           weight="regular", size=22, fill=P["muted"], anchor="end")

    # 领域行
    vlabel(s, M, 706, c["tree_head"])
    rows = [760, 850, 940, 1030]
    for i, (name, count) in enumerate(c["domains"]):
        y = rows[i]
        with s.group('opacity="0"', motion.fade(1.3 + i * 0.12, 9.2, total)):
            s.rect(M, y, CARD_W, 76, rx=16, fill=P["card"], stroke=P["line"],
                   sw=1.2)
            s.rect(M + 24, y + 26, 34, 24, rx=4, fill=P["tint2"],
                   stroke=P["accent"], sw=1.4)
            s.line(M + 24, y + 34, M + 58, y + 34, P["accent"], 1.4)
            s.text(M + 78, y + 50, name, kind="sans", weight="regular", size=26,
                   fill=P["ink2"], max_width=520)
            s.text(M + CARD_W - 32, y + 50, count, kind="mono",
                   weight="medium", size=20, fill=P["muted"], anchor="end")

    # 飞行的块
    for i in range(10):
        sx = M + 36 + (i % 5) * 66 + 18
        sy = 520 + (i // 5) * 66 + 18
        row = i // 3 if i < 9 else 3
        dx = M + CARD_W - 120
        dy = rows[row] + 38
        with s.group('opacity="0"', motion.fade(1.6, 4.6, total)
                     + C.move(1.9 + i * 0.05, 3.2 + i * 0.05, total,
                              sx - dx, sy - dy)):
            s.rect(dx - 7, dy - 7, 14, 14, rx=3, fill=P["accent"], opacity=0.75)

    # index + catalog
    with s.group('opacity="0"', motion.fade(4.4, 9.2, total)):
        s.rect(M, 1150, 440, 190, rx=18, fill=P["card"], stroke=P["line"], sw=1.2)
        vlabel(s, M + 24, 1192, c["index_head"])
        for i, row in enumerate(c["index_rows"][:2]):
            s.text(M + 24, 1234 + i * 40, row, kind="mono", weight="regular",
                   size=15, fill=P["ink2"] if i == 0 else P["muted"],
                   max_width=400)
    with s.group('opacity="0"', motion.fade(6.0, 9.2, total)):
        s.rect(W - M - 440, 1150, 440, 190, rx=18, fill=P["card"],
               stroke=P["line"], sw=1.2)
        vlabel(s, W - M - 416, 1192, c["catalog_head"])
        for i in range(6):
            tx = W - M - 416 + (i % 3) * 108
            ty = 1214 + (i // 3) * 54
            s.rect(tx, ty, 92, 40, rx=6, fill=P["tint2"], stroke=P["plate_line"],
                   sw=1.0)

    with s.group('opacity="0"', motion.fade(7.6, 9.2, total)):
        s.text(M, 1360, c["stats"], kind="sans", weight="medium", size=22,
               fill=P["accent_deep"], max_width=CARD_W)

    vfooter(s, c)
    return s
