#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_common.py — 四条 P0 动画共用的壳与部件。

只做“标题 + 会话窗 + 气泡 + 卡片 + 页脚”这一层，具体内容留在各自的 pages_*.py；
这样新增一条动画不用再抄一遍窗口坐标。

约定：
* 画布 1600×900，窗口 140..1460 × 210..840，页脚 y=872。
* 所有时间以秒为单位，`total` 是本条动画的循环长度。
* 逐字写出的时长自适应（F1）：per 由「字数和截止时刻」算，不写死。
"""
from __future__ import annotations

from . import motion
from . import tokens as T
from .svgkit import SVG, fmt, text_width

P = T.LIGHT


# ------------------------------------------------------------------ 壳
def shell(s: SVG, c: dict, win_h: int = 630) -> None:
    s.text(80, 80, c["eyebrow"], kind="mono", weight="medium", size=15,
           fill=P["accent"], tracking=3)
    s.text(80, 132, c["title"], kind="serif", weight="semibold", size=42,
           fill=P["ink"], max_width=1440, outline=True)
    s.text(80, 170, c["sub"], kind="sans", weight="regular", size=20,
           fill=P["muted"], max_width=1440)
    s.rect(140, 210, 1320, win_h, rx=20, fill=P["card"], stroke=P["line"],
           sw=1.3, shadow=True)
    for x in (172, 190, 208):
        s.circle(x, 236, 5, fill=P["bar"])
    s.text(232, 242, c.get("window", "DSH · 会话"), kind="mono",
           weight="regular", size=14, fill=P["muted"])
    s.text(1428, 242, "kb-rag", kind="mono", weight="medium", size=13,
           fill=P["accent"], anchor="end")
    s.line(140, 262, 1460, 262, P["edge"], 1.2)


def footer(s: SVG, c: dict) -> None:
    s.text(80, 872, c["foot"], kind="mono", weight="regular", size=13,
           fill=P["muted"])
    s.text(1520, 872, "kb-rag", kind="mono", weight="regular", size=13,
           fill=P["muted"], anchor="end")


# ------------------------------------------------------------------ 部件
def bubble(s: SVG, text: str, t_in: float, total: float,
           y: int = 286, size: int = 20, right: int = 1420) -> float:
    """右对齐的用户气泡；返回气泡左边界。"""
    w = text_width(text, "sans", "regular", size) + 56
    x = right - w
    with s.group('opacity="0"', motion.slide(t_in, total - 0.5, total, dy=10)):
        s.rect(x, y, w, 52, rx=16, fill=P["tint"])
        s.text(x + 28, y + 33, text, kind="sans", weight="regular", size=size,
               fill=P["ink2"], max_width=w - 40)
    return x


def card(s: SVG, x: int, y: int, w: int, h: int,
         t_in: float, t_out: float, total: float, accent: bool = True) -> None:
    with s.group('opacity="0"', motion.fade(t_in, t_out, total)):
        s.rect(x, y, w, h, rx=16, fill=P["card"], stroke=P["line"], sw=1.2,
               shadow=True)
        if accent:
            s.rect(x, y, 5, h, rx=2.5, fill=P["accent"])


def card_head(s: SVG, x: int, y: int, tag: str, status: str = "",
              line_w: int = 1240) -> None:
    s.text(x + 32, y + 34, tag, kind="mono", weight="medium", size=14,
           fill=P["accent"])
    if status:
        s.text(x + line_w - 32, y + 34, status, kind="mono", weight="regular",
               size=13, fill=P["muted"], anchor="end")
    s.line(x + 32, y + 52, x + line_w - 32, y + 52, P["edge"], 1.2)


def section_label(s: SVG, x: int, y: int, text: str, color: str | None = None) -> None:
    s.text(x, y, text, kind="mono", weight="medium", size=11,
           fill=color or P["muted"], tracking=1.5)


def chip(s: SVG, x: int, y: int, text: str, fill: str | None = None,
         fg: str | None = None, size: int = 12, h: int = 26) -> float:
    w = text_width(text, "mono", "medium", size) + 24
    s.rect(x, y, w, h, rx=8, fill=fill or P["tint"])
    s.text(x + 12, y + h / 2 + size * 0.36, text, kind="mono", weight="medium",
           size=size, fill=fg or P["accent"])
    return w


# ------------------------------------------------------------------ 自适应逐字
def typed(s: SVG, x: float, y: float, text: str, t0: float, t_end: float,
          total: float, kind: str = "serif", weight: str = "regular",
          size: float = 24, fill: str | None = None, max_width=None) -> float:
    """在 [t0, t_end] 内写完一行；返回写完时刻（供后续事件推导）。"""
    n = max(1, len(text))
    per = min(0.05, max(0.006, (t_end - t0) / n))
    s.typed_outline(x, y, text, kind=kind, weight=weight, size=size,
                    fill=fill or P["ink"], t0=t0, per=per, total=total,
                    max_width=max_width)
    return t0 + per * n


def typed_lines(s: SVG, x: float, y: float, lines: list[str], t0: float,
                t_end: float, total: float, line_gap: float = 26,
                kind: str = "serif", weight: str = "regular", size: float = 22,
                fill: str | None = None, max_width=None) -> float:
    """多行依次写完：总时长按字数分给每一行。返回最后一行写完时刻。"""
    total_chars = max(1, sum(len(t) for t in lines))
    t = t0
    for i, text in enumerate(lines):
        share = (t_end - t0) * (len(text) / total_chars)
        t = typed(s, x, y + i * line_gap, text, t, t + share, total,
                  kind=kind, weight=weight, size=size, fill=fill,
                  max_width=max_width)
    return t


# ------------------------------------------------------------------ 位移（点在树上飞）
def move(t0: float, t1: float, total: float, dx: float, dy: float) -> str:
    """从偏移 (dx,dy) 平移到 (0,0)：用于「文件块飞进目录」。

    keyTimes 0→a 保持偏移，a→b 飞到位，b→1 停在目标。
    """
    a = max(0.0, min(0.985, t0 / total))
    b = max(a + 0.005, min(0.999, t1 / total))
    return ('<animateTransform attributeName="transform" type="translate" '
            'values="%s %s;%s %s;0 0;0 0" keyTimes="0;%s;%s;1" '
            'dur="%ss" repeatCount="indefinite"/>'
            % (fmt(dx), fmt(dy), fmt(dx), fmt(dy), fmt(a), fmt(b), fmt(total)))
