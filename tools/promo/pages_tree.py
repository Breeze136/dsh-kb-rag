#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_tree.py — G04 目录树：未归类文件块飞进领域目录，右侧长出索引与目录页。

10 秒循环。左侧一堆文件块、中间四个领域、右侧 index.csv + catalog.html。
"""
from __future__ import annotations

from . import motion
from . import pages_common as C
from . import tokens as T
from .svgkit import SVG

P = T.LIGHT
TOTAL = 10.0
ROWS = (390, 462, 534, 606)


def _folder(s: SVG, x: float, y: float, name: str, count: str,
            t_in: float) -> None:
    with s.group('opacity="0"', motion.fade(t_in, 9.2, TOTAL)):
        s.rect(x, y, 380, 56, rx=12, fill=P["card"], stroke=P["line"], sw=1.1)
        s.rect(x + 16, y + 19, 26, 18, rx=3, fill=P["tint2"], stroke=P["accent"],
               sw=1.2)
        s.line(x + 16, y + 25, x + 42, y + 25, P["accent"], 1.2)
        s.text(x + 56, y + 36, name, kind="sans", weight="regular", size=18,
               fill=P["ink2"], max_width=250)
        s.text(x + 356, y + 36, count, kind="mono", weight="medium", size=12,
               fill=P["muted"], anchor="end")


def render_tree(lang: str) -> SVG:
    c = T.COPY["motion_tree"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])
    C.shell(s, c)

    # 左：未归类
    C.card(s, 180, 320, 360, 300, 0.8, 9.2, TOTAL, accent=False)
    with s.group('opacity="0"', motion.fade(0.9, 9.2, TOTAL)):
        s.text(204, 350, c["pile_head"], kind="mono", weight="medium", size=12,
               fill=P["muted"], tracking=1.0)
        for i in range(12):
            sx = 204 + (i % 5) * 40
            sy = 384 + (i // 5) * 44
            s.rect(sx, sy, 22, 22, rx=4, fill=P["tint3"], stroke=P["plate_line"],
                   sw=0.8)
        s.text(204, 592, c["pile_count"], kind="sans", weight="regular", size=14,
               fill=P["muted"])

    # 中：领域目录
    with s.group('opacity="0"', motion.fade(1.2, 9.2, TOTAL)):
        s.text(620, 350, c["tree_head"], kind="mono", weight="medium", size=12,
               fill=P["accent"], tracking=1.0)
    for i, (name, count) in enumerate(c["domains"]):
        _folder(s, 620, ROWS[i], name, count, 1.4 + i * 0.12)

    # 飞行的文件块（基准位置在目标点，用 translate 从源点飞入）
    for i in range(12):
        sx = 204 + (i % 5) * 40 + 11
        sy = 384 + (i // 5) * 44 + 11
        row = i // 3
        dx = 940
        dy = ROWS[row] + 28
        with s.group('opacity="0"', motion.fade(1.8, 4.8, TOTAL)
                     + C.move(2.0 + i * 0.06, 3.3 + i * 0.06, TOTAL,
                              sx - dx, sy - dy)):
            s.rect(dx - 5, dy - 5, 10, 10, rx=2, fill=P["accent"], opacity=0.75)

    # 右：index.csv
    C.card(s, 1060, 320, 360, 300, 4.2, 9.2, TOTAL, accent=False)
    with s.group('opacity="0"', motion.fade(4.4, 9.2, TOTAL)):
        s.text(1084, 350, c["index_head"], kind="mono", weight="medium", size=13,
               fill=P["accent"])
    with s.group('opacity="0"', motion.fade(4.8, 9.2, TOTAL)):
        s.rect(1076, 374, 328, 32, rx=6, fill=P["tint"])
    for i, row in enumerate(c["index_rows"]):
        with s.group('opacity="0"', motion.fade(4.9 + i * 0.18, 9.2, TOTAL)):
            s.text(1088, 396 + i * 50, row, kind="mono", weight="regular",
                   size=11, fill=P["ink2"] if i == 0 else P["muted"],
                   max_width=310)

    # 右：catalog 缩略
    C.card(s, 1060, 640, 360, 130, 6.0, 9.2, TOTAL, accent=False)
    with s.group('opacity="0"', motion.fade(6.1, 9.2, TOTAL)):
        s.text(1084, 668, c["catalog_head"], kind="mono", weight="medium",
               size=12, fill=P["accent"])
        for i in range(8):
            tx = 1084 + (i % 4) * 80
            ty = 682 + (i // 4) * 40
            s.rect(tx, ty, 64, 30, rx=4, fill=P["tint2"], stroke=P["plate_line"],
                   sw=0.8)

    # 底部统计
    with s.group('opacity="0"', motion.fade(7.6, 9.2, TOTAL)):
        s.rect(180, 760, 1240, 50, rx=14, fill=P["tint"])
        s.text(212, 792, c["stats"], kind="sans", weight="medium", size=17,
               fill=P["accent_deep"], max_width=1180)

    C.footer(s, c)
    return s
