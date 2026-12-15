#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/svgkit.py — 一个够用的 SVG 画布：矩形、文本、箭头、卡片阴影。

文本有两条路：
* outline=True：用 fontTools 把字形抽成 <path>，随 SVG 分发，查看者机器上
  没有对应字体也能保持版式（icon.svg 已经用同一条路处理过 K）。
* outline=False：保留 <text>，只在 README 里内嵌时使用，容器必须留出余量。

度量统一走 Pillow（与 fontTools 用的是同一份字体文件）；outline 模式的宽度用
字体 hmtx 累加，和真正画出来的路径一致。
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import ImageFont
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

from . import tokens as T


# ------------------------------------------------------------------ 字体解析
@lru_cache(maxsize=None)
def font_path(kind: str, weight: str) -> Path:
    env = os.environ.get(T.FONT_ENV[kind])
    if env:
        p = Path(env).expanduser()
        if p.exists():
            return p
    names = [T.MONO_WEIGHT_FILES[weight]] if kind == "mono" else T.FONT_CANDIDATES[kind]
    if kind == "mono" and os.environ.get(T.FONT_ENV[kind]):
        names = [Path(os.environ[T.FONT_ENV[kind]]).name]
    for name in names:
        p = T.FONT_DIR / name
        if p.exists():
            return p
    raise SystemExit(
        "找不到 %s 字体（%s）。装 Noto Serif SC / Noto Sans SC / Source Code Pro，"
        "或用 %s 指向字体文件。" % (kind, names[0], T.FONT_ENV[kind]))


@lru_cache(maxsize=None)
def pil_font(kind: str, weight: str, size: int):
    f = ImageFont.truetype(str(font_path(kind, weight)), int(round(size)))
    if kind != "mono":
        try:
            f.set_variation_by_name(T.PILLOW_WEIGHT_NAME[weight])
        except Exception:                                    # noqa: BLE001
            try:
                f.set_variation_by_axes([T.WEIGHTS[weight]])
            except Exception:                                # noqa: BLE001
                pass
    return f


@lru_cache(maxsize=None)
def ft_font(kind: str, weight: str) -> TTFont:
    f = TTFont(str(font_path(kind, weight)))
    if "fvar" in f:
        f = instantiateVariableFont(f, {"wght": T.WEIGHTS[weight]})
    return f


@lru_cache(maxsize=None)
def _glyph_data(kind: str, weight: str):
    f = ft_font(kind, weight)
    return f.getBestCmap(), f.getGlyphSet(), f["hmtx"].metrics, f["head"].unitsPerEm


@lru_cache(maxsize=None)
def glyph_path(kind: str, weight: str, ch: str):
    cmap, gs, _hmtx, _upem = _glyph_data(kind, weight)
    gname = cmap.get(ord(ch))
    if not gname:
        return None
    pen = SVGPathPen(gs)
    gs[gname].draw(pen)
    d = pen.getCommands()
    return d or None


@lru_cache(maxsize=None)
def glyph_bounds(kind: str, weight: str, ch: str):
    cmap, gs, _hmtx, _upem = _glyph_data(kind, weight)
    gname = cmap.get(ord(ch))
    if not gname:
        return None
    bp = BoundsPen(gs)
    gs[gname].draw(bp)
    return bp.bounds


def text_width(s: str, kind: str, weight: str, size: float,
               tracking: float = 0.0, outline: bool = False) -> float:
    if not s:
        return 0.0
    if not outline:
        w = pil_font(kind, weight, size).getlength(s)
        return w + tracking * max(0, len(s) - 1)
    cmap, _gs, hmtx, upem = _glyph_data(kind, weight)
    scale = size / upem
    x = 0.0
    for i, ch in enumerate(s):
        gname = cmap.get(ord(ch))
        adv = hmtx.get(gname, (upem * 0.5, 0))[0] if gname else upem * 0.5
        x += adv * scale
        if i != len(s) - 1:
            x += tracking
    return x


def outline_run(s: str, kind: str, weight: str, size: float, tracking: float):
    """返回 [(d, x)] 与总宽；坐标是基线为 0 的字形单位路径。"""
    cmap, _gs, hmtx, upem = _glyph_data(kind, weight)
    scale = size / upem
    x = 0.0
    out = []
    for i, ch in enumerate(s):
        if not ch.isspace():
            d = glyph_path(kind, weight, ch)
            if d:
                out.append((d, x))
        gname = cmap.get(ord(ch))
        adv = hmtx.get(gname, (upem * 0.5, 0))[0] if gname else upem * 0.5
        x += adv * scale
        if i != len(s) - 1:
            x += tracking
    return out, x, scale


# ------------------------------------------------------------------ 工具
def fmt(v: float) -> str:
    v = round(float(v), 2)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.2f" % v).rstrip("0").rstrip(".")


def _attrs(items) -> str:
    out = []
    for k, v in items:
        if v is None:
            continue
        out.append('%s="%s"' % (k, fmt(v) if isinstance(v, (int, float)) else v))
    return (" " + " ".join(out)) if out else ""


class SVG:
    def __init__(self, w: int, h: int, palette: dict, title: str, desc: str,
                 border: bool = True):
        self.w, self.h = w, h
        self.p = palette
        self.title = title
        self.desc = desc
        self.body = []
        self.border = border

    # -------------------------------------------------------------- 基本图元
    def add(self, s: str):
        self.body.append(s)

    def rect(self, x, y, w, h, fill=None, stroke=None, sw=1.5, rx=0,
             opacity=None, shadow=False, extra=""):
        filt = ' filter="url(#cardShadow)"' if shadow else ""
        self.add("<rect" + _attrs([
            ("x", x), ("y", y), ("width", w), ("height", h), ("rx", rx),
            ("fill", fill), ("stroke", stroke), ("stroke-width", sw if stroke else None),
            ("opacity", opacity),
        ]) + filt + extra + "/>")

    def circle(self, cx, cy, r, fill=None, stroke=None, sw=1.5, opacity=None):
        self.add("<circle" + _attrs([
            ("cx", cx), ("cy", cy), ("r", r), ("fill", fill), ("stroke", stroke),
            ("stroke-width", sw if stroke else None), ("opacity", opacity),
        ]) + "/>")

    def line(self, x1, y1, x2, y2, stroke, sw=1.5, marker=None, opacity=None,
             dash=None):
        self.add("<line" + _attrs([
            ("x1", x1), ("y1", y1), ("x2", x2), ("y2", y2),
            ("stroke", stroke), ("stroke-width", sw), ("opacity", opacity),
            ("stroke-dasharray", dash),
            ("marker-end", "url(#arrow)" if marker else None),
        ]) + ' stroke-linecap="round"/>')

    def path(self, d, fill=None, stroke=None, sw=1.5, opacity=None, transform=None):
        self.add("<path" + _attrs([
            ("d", d), ("fill", fill or "none"), ("stroke", stroke),
            ("stroke-width", sw if stroke else None), ("opacity", opacity),
            ("transform", transform),
        ]) + ' stroke-linecap="round" stroke-linejoin="round"/>')

    def arrow(self, x1, y1, x2, y2, color=None, sw=1.6):
        self.line(x1, y1, x2, y2, color or self.p["accent"], sw, marker=True)

    # -------------------------------------------------------------- 文本
    def text(self, x, y, s, kind="sans", weight="regular", size=18,
             fill=None, tracking=0.0, anchor="start", outline=False,
             max_width=None, opacity=None) -> float:
        if not s:
            return 0.0
        fill = fill or self.p["ink"]
        width = text_width(s, kind, weight, size, tracking, outline)
        if max_width is not None and width > max_width + 0.75:
            raise ValueError("文本超宽：%r 需要 %.1fpx，容器只有 %.1fpx（%s/%s/%s）"
                             % (s, width, max_width, kind, weight, size))
        if anchor == "middle":
            x -= width / 2
        elif anchor == "end":
            x -= width
        if outline:
            items, _w, scale = outline_run(s, kind, weight, size, tracking)
            for d, gx in items:
                self.add('<path d="%s" transform="translate(%s %s) scale(%s %s)" fill="%s"/>'
                         % (d, fmt(x + gx), fmt(y), fmt(scale), fmt(-scale), fill))
        else:
            self.add("<text" + _attrs([
                ("x", x), ("y", y), ("font-family", T.FONT_FAMILY[kind]),
                ("font-size", size), ("font-weight", T.WEIGHTS[weight]),
                ("fill", fill), ("letter-spacing", tracking if tracking else None),
                ("opacity", opacity),
            ]) + ">" + escape(s) + "</text>")
        return width

    def lines(self, x, y, lines, line_height, **kw):
        for i, line in enumerate(lines):
            self.text(x, y + i * line_height, line, **kw)

    def chip(self, x, y, s, kind="sans", weight="medium", size=26,
             padx=22, h=52, rx=14, fill=None, fg=None, outline=False):
        w = text_width(s, kind, weight, size, 0, outline) + padx * 2
        self.rect(x, y, w, h, rx=rx, fill=fill or self.p["tint"])
        self.text(x + padx, y + h / 2 + size * 0.36, s, kind=kind, weight=weight,
                  size=size, fill=fg or self.p["accent"], outline=outline)
        return w

    # -------------------------------------------------------------- 分组与动效
    @contextmanager
    def group(self, attrs: str = "", anim: str = ""):
        """包一个 <g>；anim 里的 SMIL 片段会插在组尾。"""
        self.add("<g%s>" % ((" " + attrs) if attrs else ""))
        try:
            yield
        finally:
            if anim:
                self.add(anim)
            self.add("</g>")

    def typed_outline(self, x, y, s, kind="serif", weight="regular", size=26,
                      fill=None, tracking=0.0, t0=0.0, per=0.05, total=10.0,
                      fade=0.05, max_width=None, anchor="start") -> float:
        """逐字显形的轮廓文本：每个字一个 <g>，各自延迟出现。"""
        fill = fill or self.p["ink"]
        cmap, _gs, hmtx, upem = _glyph_data(kind, weight)
        scale = size / upem
        width = text_width(s, kind, weight, size, tracking, outline=True)
        if max_width is not None and width > max_width + 0.75:
            raise ValueError("文本超宽：%r 需要 %.1fpx，容器只有 %.1fpx"
                             % (s, width, max_width))
        if anchor == "middle":
            x -= width / 2
        elif anchor == "end":
            x -= width
        cx = 0.0
        for i, ch in enumerate(s):
            if not ch.isspace():
                d = glyph_path(kind, weight, ch)
                if d:
                    ti = min(total - fade - 0.02, t0 + i * per)
                    a = max(0.0, ti / total)
                    b = min(0.96, max(a + 1e-4, (ti + fade) / total))
                    anim = ('<animate attributeName="opacity" values="0;0;1;1;0;0" '
                            'keyTimes="0;%s;%s;0.96;0.999;1" dur="%ss" repeatCount="indefinite"/>'
                            % (fmt(a), fmt(b), fmt(total)))
                    self.add('<g opacity="0"><path d="%s" transform="translate(%s %s) '
                             'scale(%s %s)" fill="%s"/>%s</g>'
                             % (d, fmt(x + cx), fmt(y), fmt(scale), fmt(-scale), fill, anim))
            gname = cmap.get(ord(ch))
            adv = hmtx.get(gname, (upem * 0.5, 0))[0] if gname else upem * 0.5
            cx += adv * scale
            if i != len(s) - 1:
                cx += tracking
        return width

    # -------------------------------------------------------------- 输出
    def to_svg(self) -> str:
        head = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
            'viewBox="0 0 %d %d" role="img" aria-labelledby="t d">\n' % (self.w, self.h, self.w, self.h)
        )
        meta = "<title id=\"t\">%s</title>\n<desc id=\"d\">%s</desc>\n" % (
            escape(self.title), escape(self.desc))
        defs = (
            "<defs>\n"
            '  <filter id="cardShadow" x="-30%%" y="-30%%" width="160%%" height="180%%">'
            '<feDropShadow dx="0" dy="10" stdDeviation="16" flood-color="%s" '
            'flood-opacity="0.14"/></filter>\n'
            '  <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
            'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="%s"/></marker>\n'
            "</defs>\n" % (self.p["shadow"], self.p["accent"])
        )
        bg = '<rect width="%d" height="%d" fill="%s"/>\n' % (self.w, self.h, self.p["bg"])
        edge = ""
        if self.border:
            edge = ('<rect x="0.5" y="0.5" width="%s" height="%s" fill="none" '
                    'stroke="%s" stroke-width="1"/>\n'
                    % (fmt(self.w - 1), fmt(self.h - 1), self.p["edge"]))
        body = "\n".join(self.body) + "\n"
        return head + meta + defs + bg + edge + body + "</svg>\n"

    def save(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_svg(), encoding="utf-8", newline="\n")
        return path
