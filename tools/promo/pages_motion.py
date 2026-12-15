#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/pages_motion.py — 手搓时间线的动画：一次检索 → 证据 → 答案。

画布 1600×900，10 秒循环。时间线（秒）：
0.3 问题气泡滑入 → 1.0 检索卡出现、进度条走完 → 2.9 检索卡淡出
→ 3.0 结果卡出现、三条来源逐条进入 → 4.1 答案句逐字写出
→ 4.7 高亮扫过 → 5.2 [1] 出现 → 5.4 第一条来源高亮 → 6.2 核对行
→ 9.5 整段淡出，循环。
"""
from __future__ import annotations

from . import motion
from . import tokens as T
from .scenes import k_plate
from .svgkit import SVG, fmt, text_width

P = T.LIGHT
TOTAL = 10.0
TOTAL_INGEST = 12.0


def render_answer_flow(lang: str) -> SVG:
    c = T.COPY["motion"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])

    # ---------------------------------------------------------------- 标题
    s.text(80, 88, c["eyebrow"], kind="mono", weight="medium", size=15,
           fill=P["accent"], tracking=3)
    s.text(80, 144, c["title"], kind="serif", weight="semibold", size=42,
           fill=P["ink"], max_width=1440, outline=True)
    s.text(80, 182, c["sub"], kind="sans", weight="regular", size=20,
           fill=P["muted"], max_width=1440)

    # ---------------------------------------------------------------- 窗口
    s.rect(140, 220, 1320, 620, rx=20, fill=P["card"], stroke=P["line"],
           sw=1.3, shadow=True)
    for x in (172, 190, 208):
        s.circle(x, 246, 5, fill=P["bar"])
    s.text(232, 252, c["window"], kind="mono", weight="regular", size=14,
           fill=P["muted"])
    s.text(1428, 252, "kb-rag", kind="mono", weight="medium", size=13,
           fill=P["accent"], anchor="end")
    s.line(140, 272, 1460, 272, P["edge"], 1.2)

    # ---------------------------------------------------------------- 问题
    with s.group('opacity="0"', motion.slide(0.3, 9.5, TOTAL, dy=14)):
        s.rect(820, 300, 600, 56, rx=18, fill=P["tint"])
        s.text(846, 334, c["query"], kind="sans", weight="regular", size=22,
               fill=P["ink2"], max_width=550)

    # ---------------------------------------------------------------- 检索中
    with s.group('opacity="0"', motion.fade(1.0, 2.9, TOTAL)):
        s.rect(180, 384, 1240, 136, rx=16, fill=P["tint"], stroke=P["accent"],
               sw=1.2, shadow=True)
        s.rect(180, 384, 5, 136, rx=2.5, fill=P["accent"])
        s.text(212, 420, c["progress_tag"], kind="mono", weight="medium", size=14,
               fill=P["accent"])
        s.text(212, 452, c["progress_query"], kind="sans", weight="regular", size=20,
               fill=P["ink2"], max_width=1080)
        s.rect(212, 476, 1060, 6, rx=3, fill=P["tint3"])
        s.add('<rect x="212" y="476" width="0" height="6" rx="3" fill="%s">%s</rect>'
              % (P["accent"], motion.width(1.2, 2.8, TOTAL, 900)))
        s.text(212, 508, c["progress_status"], kind="mono", weight="regular", size=13,
               fill=P["muted"])

    # ---------------------------------------------------------------- 结果卡
    with s.group('opacity="0"', motion.fade(3.0, 9.5, TOTAL)):
        s.rect(180, 384, 1240, 440, rx=16, fill=P["card"], stroke=P["line"],
               sw=1.2, shadow=True)
        s.rect(180, 384, 5, 440, rx=2.5, fill=P["accent"])
        s.text(212, 420, c["card_tag"], kind="mono", weight="medium", size=14,
               fill=P["accent"])
        s.text(1388, 420, c["card_time"], kind="mono", weight="regular", size=13,
               fill=P["muted"], anchor="end")
        s.line(212, 438, 1388, 438, P["edge"], 1.2)

        # 答案：先画高亮条（之后从 0 展开），再逐字写出
        full = c["answer_prefix"] + c["answer_hi"] + c["answer_suffix"]
        size = 27.0
        prefix_w = text_width(c["answer_prefix"], "serif", "regular", size)
        hi_w = text_width(c["answer_hi"], "serif", "regular", size)
        total_w = text_width(full, "serif", "regular", size)
        hy = 508.0
        s.add('<rect x="%s" y="%s" width="0" height="36" rx="6" fill="%s">%s</rect>'
              % (prefix_w + 208, hy - 25, P["tint"],
                 motion.width(4.7, 5.2, TOTAL, hi_w + 8)))
        with s.group('opacity="0"', motion.fade(4.0, 9.5, TOTAL)):
            s.text(212, 466, c["answer_label"], kind="mono", weight="medium", size=12,
                   fill=P["muted"], tracking=1.5)
        s.typed_outline(212, hy, full, kind="serif", weight="regular", size=size,
                        fill=P["ink"], t0=4.1, per=0.05, total=TOTAL, max_width=1120)

        # 打字时的光标：停在句尾闪，句子写完后退场
        with s.group('opacity="0"', motion.fade(4.1, 5.05, TOTAL)):
            s.add('<rect x="%s" y="%s" width="2.5" height="32" fill="%s">%s</rect>'
                  % (fmt(212 + total_w + 2), fmt(hy - 28), P["accent"],
                     motion.blink(0.7)))

        with s.group('opacity="0"', motion.fade(5.2, 9.5, TOTAL)):
            px = 212 + total_w + 12
            s.rect(px, hy - 30, 40, 30, rx=8, fill=P["tint"])
            s.text(px + 20, hy - 9, "[1]", kind="mono", weight="semibold", size=17,
                   fill=P["accent"], anchor="middle")

        # 来源
        s.text(212, 546, c["sources_head"], kind="mono", weight="medium", size=12,
               fill=P["muted"], tracking=1.5)
        for i, (num, title, meta) in enumerate(c["sources"]):
            top = 560 + i * 64
            with s.group('opacity="0"', motion.fade(3.2 + i * 0.2, 9.5, TOTAL)):
                if i == 0:
                    with s.group('opacity="0"', motion.fade(5.4, 9.5, TOTAL)):
                        s.rect(196, top - 2, 1160, 58, rx=10, fill=P["tint"])
                s.text(212, top + 24, num, kind="mono", weight="semibold", size=16,
                       fill=P["accent"])
                s.text(252, top + 24, title, kind="serif", weight="regular", size=20,
                       fill=P["accent"], max_width=980)
                s.text(252, top + 44, meta, kind="sans", weight="regular", size=14,
                       fill=P["muted"], max_width=950)
                s.text(1388, top + 24, "DOI", kind="mono", weight="medium", size=12,
                       fill=P["accent"], anchor="end")
                s.line(212, top + 60, 1388, top + 60, P["edge"], 1.0)

        # 核对行
        with s.group('opacity="0"', motion.fade(6.2, 9.5, TOTAL)):
            s.line(212, 768, 1388, 768, P["edge"], 1.2)
            s.circle(220, 792, 4, fill=P["ok"])
            s.text(236, 797, c["verify_tag"], kind="mono", weight="semibold", size=14,
                   fill=P["accent"])
            s.text(236 + text_width(c["verify_tag"], "mono", "semibold", 14) + 12, 797,
                   c["verify_text"], kind="sans", weight="regular", size=14,
                   fill=P["muted"], max_width=900)

    # ---------------------------------------------------------------- 页脚
    s.text(80, 872, c["foot"], kind="mono", weight="regular", size=13,
           fill=P["muted"])
    s.text(1520, 872, "kb-rag", kind="mono", weight="regular", size=13,
           fill=P["muted"], anchor="end")
    return s


def render_ingest_demo(lang: str) -> SVG:
    """入库演示：在输入框里打出提示词 → 发送 → 进度卡 → 统计。"""
    TOTAL = TOTAL_INGEST                     # 这条时间线是 12 秒
    c = T.COPY["motion_ingest"][lang]
    s = SVG(1600, 900, P, "kb-rag · " + c["title"], c["alt"])

    # ---------------------------------------------------------------- 标题
    s.text(80, 80, c["eyebrow"], kind="mono", weight="medium", size=15,
           fill=P["accent"], tracking=3)
    s.text(80, 132, c["title"], kind="serif", weight="semibold", size=42,
           fill=P["ink"], max_width=1440, outline=True)
    s.text(80, 170, c["sub"], kind="sans", weight="regular", size=20,
           fill=P["muted"], max_width=1440)

    # ---------------------------------------------------------------- 窗口
    s.rect(140, 210, 1320, 640, rx=20, fill=P["card"], stroke=P["line"],
           sw=1.3, shadow=True)
    for x in (172, 190, 208):
        s.circle(x, 236, 5, fill=P["bar"])
    s.text(232, 242, c["window"], kind="mono", weight="regular", size=14,
           fill=P["muted"])
    s.text(1428, 242, "kb-rag", kind="mono", weight="medium", size=13,
           fill=P["accent"], anchor="end")
    s.line(140, 262, 1460, 262, P["edge"], 1.2)

    # ---------------------------------------------------------------- 输入框
    s.rect(180, 780, 1240, 56, rx=14, fill=P["card"], stroke=P["line"], sw=1.3)
    with s.group('opacity="1"', motion.hide_at(0.4, TOTAL, 0.15)):
        s.text(212, 816, c["placeholder"], kind="sans", weight="regular", size=20,
               fill=P["muted"])

    prompt_w = text_width(c["prompt"], "sans", "regular", 20, outline=True)
    with s.group('opacity="1"', motion.hide_at(2.45, TOTAL, 0.25)):
        s.typed_outline(212, 816, c["prompt"], kind="sans", weight="regular",
                        size=20, fill=P["ink"], t0=0.5, per=0.04, total=TOTAL,
                        max_width=1160)
    with s.group('opacity="0"', motion.fade(0.45, 2.3, TOTAL)):
        s.add('<rect x="%s" y="%s" width="2.5" height="28" fill="%s">%s</rect>'
              % (fmt(212 + prompt_w + 4), fmt(788), P["accent"],
                 motion.blink(0.7)))

    with s.group('opacity="0"', motion.fade(2.7, 11.3, TOTAL)):
        s.text(212, 816, c["placeholder"], kind="sans", weight="regular", size=20,
               fill=P["muted"])
    s.text(1388, 814, c["send_hint"], kind="mono", weight="regular", size=12,
           fill=P["muted"], anchor="end")

    # ---------------------------------------------------------------- 用户消息
    with s.group('opacity="0"', motion.slide(2.5, 11.3, TOTAL, dy=12)):
        s.rect(520, 286, 900, 64, rx=18, fill=P["tint"])
        s.text(548, 328, c["prompt"], kind="sans", weight="regular", size=20,
               fill=P["ink2"], max_width=840, outline=True)

    # ---------------------------------------------------------------- 助手一句
    with s.group('opacity="0"', motion.fade(2.9, 11.3, TOTAL)):
        k_plate(s, 180, 368, 32, P["tint"], P["accent"], ink_ratio=0.54)
        s.text(224, 391, c["assistant1"], kind="sans", weight="regular", size=20,
               fill=P["ink2"], max_width=1180)

    # ---------------------------------------------------------------- 入库卡
    with s.group('opacity="0"', motion.fade(3.2, 11.3, TOTAL)):
        s.rect(180, 440, 1240, 320, rx=16, fill=P["card"], stroke=P["line"],
               sw=1.2, shadow=True)
        s.rect(180, 440, 5, 320, rx=2.5, fill=P["accent"])
        s.text(212, 474, c["card_tag"], kind="mono", weight="medium", size=14,
               fill=P["accent"])

        w_run = text_width(c["status_running"], "sans", "medium", 14)
        with s.group('opacity="0"', motion.fade(3.2, 7.3, TOTAL)):
            s.circle(1388 - w_run - 12, 469, 4, fill=P["accent"])
            s.text(1388, 474, c["status_running"], kind="sans", weight="medium",
                   size=14, fill=P["accent"], anchor="end")
        w_done = text_width(c["status_done"], "sans", "medium", 14)
        with s.group('opacity="0"', motion.fade(7.3, 11.3, TOTAL)):
            s.circle(1388 - w_done - 12, 469, 4, fill=P["ok"])
            s.text(1388, 474, c["status_done"], kind="sans", weight="medium",
                   size=14, fill=P["ok"], anchor="end")
        s.line(212, 492, 1388, 492, P["edge"], 1.2)

        for i, (stage, count) in enumerate(
                ((c["stage1"], c["counts"][0]), (c["stage2"], c["counts"][1]),
                 (c["stage3"], c["counts"][2]))):
            t_in = (3.6, 5.2, 7.2)[i]
            t_out = (5.2, 7.2, 11.3)[i]
            with s.group('opacity="0"', motion.fade(t_in, t_out, TOTAL)):
                s.text(212, 526, stage, kind="sans", weight="regular", size=18,
                       fill=P["ink2"])
                s.text(1388, 526, count, kind="mono", weight="regular", size=13,
                       fill=P["muted"], anchor="end")

        s.rect(212, 542, 1152, 6, rx=3, fill=P["tint3"])
        s.add('<rect x="212" y="542" width="0" height="6" rx="3" fill="%s">%s</rect>'
              % (P["accent"], motion.width(3.6, 7.2, TOTAL, 1152)))

        for i, (t_in, t_out) in enumerate(((3.6, 5.2), (5.2, 7.2), (7.2, 11.3))):
            with s.group('opacity="0"', motion.fade(t_in, t_out, TOTAL)):
                s.text(212, 578, c["files"][i], kind="mono", weight="regular",
                       size=13, fill=P["muted"], max_width=1160)

        s.line(212, 604, 1388, 604, P["edge"], 1.0)
        for snap, t_in, t_out in ((c["stats1"], 5.2, 7.2), (c["stats2"], 7.2, 11.3)):
            with s.group('opacity="0"', motion.fade(t_in, t_out, TOTAL)):
                for j, (label, value) in enumerate(snap):
                    x = 212 + j * 318
                    color = P["ink"]
                    if label in ("跳过重复", "duplicates"):
                        color = P["warn"]
                    elif label in ("坏文件", "broken"):
                        color = P["err"]
                    s.text(x, 632, label, kind="sans", weight="regular", size=13,
                           fill=P["muted"])
                    s.text(x, 678, value, kind="serif", weight="bold", size=34,
                           fill=color, outline=True)

        with s.group('opacity="0"', motion.fade(7.4, 11.3, TOTAL)):
            s.text(212, 730, c["summary"], kind="sans", weight="regular", size=14,
                   fill=P["muted"], max_width=1160)

    s.text(80, 882, c["foot"], kind="mono", weight="regular", size=13,
           fill=P["muted"])
    s.text(1520, 882, "kb-rag", kind="mono", weight="regular", size=13,
           fill=P["muted"], anchor="end")
    return s
