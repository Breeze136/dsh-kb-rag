#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/motion.py — 手写时间线的 SMIL 片段。

所有时间以秒为单位，duration 是整个循环的长度；动画用 repeatCount="indefinite"
自己循环。导 GIF/MP4 时把同一份 SVG 内联进 HTML，用 svg.pauseAnimations() +
svg.setCurrentTime(t) 逐帧取图，不需要第二套“静态帧”代码。
"""
from __future__ import annotations

from .svgkit import fmt


def _clamp(t: float, total: float) -> float:
    return max(0.0, min(1.0, t / total))


def fade(t_in: float, t_out: float, total: float,
         fade_in: float = 0.35, fade_out: float = 0.5) -> str:
    a = _clamp(t_in, total)
    b = min(0.95, max(a + 1e-4, _clamp(t_in + fade_in, total)))
    c = min(0.96, max(b + 1e-4, _clamp(t_out, total)))
    d = min(0.998, max(c + 1e-4, _clamp(t_out + fade_out, total)))
    return ('<animate attributeName="opacity" values="0;0;1;1;0;0" '
            'keyTimes="0;%s;%s;%s;%s;1" dur="%ss" repeatCount="indefinite"/>'
            % (fmt(a), fmt(b), fmt(c), fmt(d), fmt(total)))


def slide(t_in: float, t_out: float, total: float, dy: float = 14,
          fade_in: float = 0.35, fade_out: float = 0.5) -> str:
    a = _clamp(t_in, total)
    b = min(0.95, max(a + 1e-4, _clamp(t_in + fade_in, total)))
    c = min(0.96, max(b + 1e-4, _clamp(t_out, total)))
    d = min(0.998, max(c + 1e-4, _clamp(t_out + fade_out, total)))
    anim = fade(t_in, t_out, total, fade_in, fade_out)
    anim += ('<animateTransform attributeName="transform" type="translate" '
             'values="0 %s;0 %s;0 0;0 0;0 0;0 0" keyTimes="0;%s;%s;%s;%s;1" '
             'dur="%ss" repeatCount="indefinite"/>'
             % (fmt(dy), fmt(dy), fmt(a), fmt(b), fmt(c), fmt(d), fmt(total)))
    return anim


def width(t0: float, t1: float, total: float, target: float) -> str:
    a = _clamp(t0, total)
    b = min(0.999, max(a + 1e-4, _clamp(t1, total)))
    return ('<animate attributeName="width" values="0;0;%s;%s" '
            'keyTimes="0;%s;%s;1" dur="%ss" repeatCount="indefinite"/>'
            % (fmt(target), fmt(target), fmt(a), fmt(b), fmt(total)))


def hide_at(t_out: float, total: float, fade: float = 0.3) -> str:
    """从 0 秒就可见，到 t_out 附近淡出；用于输入框里的文字/占位符。"""
    c = _clamp(t_out, total)
    d = min(0.999, max(c + 1e-4, _clamp(t_out + fade, total)))
    return ('<animate attributeName="opacity" values="1;1;0;0" '
            'keyTimes="0;%s;%s;1" dur="%ss" repeatCount="indefinite"/>'
            % (fmt(c), fmt(d), fmt(total)))


def blink(period: float = 0.8) -> str:
    return ('<animate attributeName="opacity" values="1;1;0;0" '
            'keyTimes="0;0.45;0.55;1" dur="%ss" repeatCount="indefinite"/>'
            % fmt(period))
