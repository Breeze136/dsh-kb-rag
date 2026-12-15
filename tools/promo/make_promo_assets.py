#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_promo_assets.py — 生成 kb-rag 宣传素材（SVG 源 + PNG 导出 + 自检）。

在仓库根目录运行：

    python tools/promo/make_promo_assets.py --set samples --lang both --png
    python tools/promo/make_promo_assets.py --check
    python tools/promo/make_promo_assets.py --sheet

依赖 Pillow + fontTools；PNG 导出需要本机有 Edge/Chrome（无头模式）。
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

try:                                                        # Windows 控制台是 GBK
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                           # noqa: BLE001
    pass

from promo import (pages_chain, pages_evidence, pages_features, pages_gap,
                   pages_github, pages_install, pages_local, pages_motion,
                   pages_speed, pages_tree, pages_vertical, pages_xhs, render,
                   tokens as T)  # noqa: E402

OUT = ROOT / "docs" / "assets" / "promo"
SVG_NS = "{http://www.w3.org/2000/svg}"

ASSETS = {
    "pipeline": dict(channel="github", canvas=(1600, 900),
                     render=pages_github.render_pipeline),
    "verify": dict(channel="github", canvas=(1600, 900),
                   render=pages_github.render_verify),
    "xhs-01-cover": dict(channel="xiaohongshu", canvas=(1080, 1440),
                         render=pages_xhs.render_cover),
    "answer-flow": dict(channel="motion", canvas=(1600, 900), motion=True,
                        duration=10.0, render=pages_motion.render_answer_flow),
    "ingest-demo": dict(channel="motion", canvas=(1600, 900), motion=True,
                        duration=12.0, render=pages_motion.render_ingest_demo),
    "verify-demo": dict(channel="motion", canvas=(1600, 900), motion=True,
                        duration=10.0, render=pages_features.render_verify_demo),
    "figures-demo": dict(channel="motion", canvas=(1600, 900), motion=True,
                         duration=10.0, render=pages_features.render_figures_demo),
    # —— P0（v2）：原句证据 / 引文链 / 补库闭环 / 目录树 ——
    "evidence-quote": dict(channel="motion", canvas=(1600, 900), motion=True,
                           duration=10.0, gif_fps=10, gif_width=800, poster_at=7.6,
                           render=pages_evidence.render_evidence_quote),
    "chain": dict(channel="motion", canvas=(1600, 900), motion=True,
                  duration=12.0, gif_fps=10, gif_width=800, poster_at=9.4,
                  render=pages_chain.render_chain),
    "gap-fill": dict(channel="motion", canvas=(1600, 900), motion=True,
                     duration=14.0, gif_fps=10, gif_width=800, poster_at=10.8,
                     render=pages_gap.render_gap_fill),
    "library-tree": dict(channel="motion", canvas=(1600, 900), motion=True,
                         duration=10.0, gif_fps=10, gif_width=800, poster_at=7.8,
                         render=pages_tree.render_tree),
    # —— 备选（v2）：quick/deep、本地优先、一条命令安装 ——
    "quick-deep": dict(channel="motion", canvas=(1600, 900), motion=True,
                       duration=8.0, gif_fps=10, gif_width=800, poster_at=6.0,
                       render=pages_speed.render_quick_deep),
    "local-first": dict(channel="motion", canvas=(1600, 900), motion=True,
                        duration=6.0, gif_fps=10, gif_width=800, poster_at=4.6,
                        render=pages_local.render_local_first),
    "install-60s": dict(channel="motion", canvas=(1600, 900), motion=True,
                        duration=8.0, gif_fps=10, gif_width=800, poster_at=5.8,
                        render=pages_install.render_install),
    # —— 竖版 3:4（小红书；仅中文）——
    "evidence-vertical": dict(channel="motion", canvas=(1080, 1440), motion=True,
                              duration=10.0, gif_fps=10, gif_width=720, poster_at=7.6,
                              render=pages_vertical.render_evidence_vertical),
    "gap-vertical": dict(channel="motion", canvas=(1080, 1440), motion=True,
                         duration=14.0, gif_fps=10, gif_width=720, poster_at=11.6,
                         render=pages_vertical.render_gap_vertical),
    "tree-vertical": dict(channel="motion", canvas=(1080, 1440), motion=True,
                          duration=10.0, gif_fps=10, gif_width=720, poster_at=7.6,
                          render=pages_vertical.render_tree_vertical),
}
SETS = {
    "samples": ["pipeline", "verify", "xhs-01-cover"],
    "github": ["pipeline", "verify"],
    "xhs": ["xhs-01-cover"],
    "motion": ["answer-flow"],
    "ingest": ["ingest-demo"],
    "features": ["verify-demo", "figures-demo"],
    "evidence": ["evidence-quote"],
    "chain": ["chain"],
    "gap": ["gap-fill"],
    "tree": ["library-tree"],
    "speed": ["quick-deep"],
    "local": ["local-first"],
    "install": ["install-60s"],
    "p0": ["evidence-quote", "chain", "gap-fill", "library-tree"],
    "batch1": ["evidence-quote", "chain", "gap-fill", "library-tree",
               "quick-deep", "local-first", "install-60s"],
    "vertical": ["evidence-vertical", "gap-vertical", "tree-vertical"],
    "vertical-evidence": ["evidence-vertical"],
    "vertical-gap": ["gap-vertical"],
    "vertical-tree": ["tree-vertical"],
}
LANGS = ("zh", "en")


def stem(name: str, lang: str) -> str:
    return "%s-%s" % (name, lang)


def svg_path(name: str, lang: str) -> Path:
    return OUT / ASSETS[name]["channel"] / ("%s.svg" % stem(name, lang))


def png_path(name: str, lang: str) -> Path:
    return OUT / ASSETS[name]["channel"] / ("%s.png" % stem(name, lang))


# ------------------------------------------------------------------ 构建
def _suffix(name: str, lang: str, suffix: str) -> Path:
    return Path(str(svg_path(name, lang).with_suffix("")) + suffix)


def build_motion(name: str, lang: str, w: int, h: int, fps: int,
                 duration: float, gif_fps: int = 10, gif_width: int = 800,
                 poster_at: float | None = None) -> str:
    with tempfile.TemporaryDirectory(prefix="kbrag-motion-") as tmp:
        frames = Path(tmp) / "frames"
        n = render.render_frames(svg_path(name, lang), frames, w, h,
                                 duration, fps, scale=2,
                                 poster_at=poster_at if poster_at is not None
                                 else duration * 0.8,
                                 poster_path=_suffix(name, lang, "-poster.png"))
        gif, mp4 = _suffix(name, lang, ".gif"), _suffix(name, lang, ".mp4")
        gok = render.make_gif(frames, gif, gif_fps, width=gif_width,
                              src_fps=fps)
        mok = render.make_mp4(frames, mp4, fps)
    parts = ["%d 帧" % n]
    if gok and gif.exists():
        parts.append("GIF %.1f MB" % (gif.stat().st_size / 1e6))
    if mok and mp4.exists():
        parts.append("MP4 %.1f MB" % (mp4.stat().st_size / 1e6))
    return "  → " + " · ".join(parts)


def build(names, langs, want_png: bool, fps: int = 12) -> int:
    total = 0
    for name in names:
        spec = ASSETS[name]
        w, h = spec["canvas"]
        for lang in langs:
            svg = spec["render"](lang)
            path = svg_path(name, lang)
            svg.save(path)
            size = path.stat().st_size
            total += 1
            line = "  %-26s %5.1f KB  %dx%d" % (path.name, size / 1024.0, w, h)
            if spec.get("motion"):
                if want_png:
                    line += build_motion(name, lang, w, h, fps,
                                         spec.get("duration", 10.0),
                                         spec.get("gif_fps", 12),
                                         spec.get("gif_width", 800),
                                         spec.get("poster_at"))
            elif want_png:
                ok = render.render_png(path, png_path(name, lang), w, h)
                if ok:
                    kb = png_path(name, lang).stat().st_size / 1024.0
                    line += "  → PNG %5.1f KB" % kb
                else:
                    line += "  → PNG 跳过（没有可用的浏览器）"
            print(line)
    return total


# ------------------------------------------------------------------ 自检
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def check_svg(path: Path, expected, palette: dict, min_text: float = 11.0):
    errs = []
    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        return ["XML 解析失败：%s" % exc]
    root = tree.getroot()
    if root.tag != SVG_NS + "svg":
        errs.append("根元素不是 svg")
    w, h = _num(root.get("width")), _num(root.get("height"))
    if (w, h) != (float(expected[0]), float(expected[1])):
        errs.append("尺寸 %s×%s，应为 %d×%d" % (w, h, expected[0], expected[1]))
    vb = (root.get("viewBox") or "").replace(",", " ").split()
    if len(vb) != 4 or [float(x) for x in vb] != [0, 0, float(expected[0]), float(expected[1])]:
        errs.append("viewBox 不是 0 0 %d %d" % expected)
    title = root.find(SVG_NS + "title")
    desc = root.find(SVG_NS + "desc")
    if title is None or not (title.text or "").strip():
        errs.append("缺少 <title>")
    if desc is None or not (desc.text or "").strip():
        errs.append("缺少 <desc>")

    allowed = {v.lower() for v in palette.values() if isinstance(v, str) and v.startswith("#")}
    for el in root.iter():
        tag = el.tag
        if tag in (SVG_NS + "script", SVG_NS + "foreignObject", SVG_NS + "image"):
            errs.append("出现不允许的元素 %s" % tag.split("}")[-1])
        for k, v in el.attrib.items():
            lk = k.split("}")[-1]
            if lk in ("href", "src"):
                if v and not v.startswith("#"):
                    errs.append("外链引用 %s=%s" % (lk, v[:60]))
            if lk in ("fill", "stroke", "stop-color", "flood-color"):
                if v in ("none", "currentColor"):
                    continue
                if not v.lower().startswith("#"):
                    errs.append("非法颜色 %s=%s" % (lk, v))
                elif v.lower() not in allowed:
                    errs.append("色板外颜色 %s" % v)
            if "url(" in v and not v.startswith("url(#"):
                errs.append("外链 url()：%s" % v[:60])
            if lk == "style" and any(b in v.lower() for b in ("http", "@import", "@font-face")):
                errs.append("style 里出现外链/字体声明")
        if tag == SVG_NS + "text":
            fs = _num(el.get("font-size"))
            if fs is None or fs < min_text:
                errs.append("字号过小：%r（%s）" % (fs, (el.text or "")[:20]))
    raw = path.read_text(encoding="utf-8")
    for bad in ("<script", "foreignObject", "@font-face", "@import", "url(http"):
        if bad in raw:
            errs.append("原文包含 %r" % bad)
    # 公开素材的脱敏边界：只允许占位 DOI；不出现本机绝对路径。
    import re
    for m in re.finditer(r"10\.(?!5555/|0000/)\d{4,9}/", raw):
        errs.append("真实 DOI 形态：%s" % m.group(0))
    for bad in ("C:\\Users", "C:/Users", "/home/", "/Users/"):
        if bad in raw:
            errs.append("本机路径 %r" % bad)
    return errs


def check_png(path: Path, expected, limit_kb: float):
    errs = []
    if not path.exists():
        return ["缺 PNG：%s" % path.name]
    from PIL import Image
    with Image.open(path) as im:
        if im.size != (expected[0], expected[1]):
            errs.append("PNG 尺寸 %s，应为 %s" % (im.size, expected))
    kb = path.stat().st_size / 1024.0
    if kb > limit_kb:
        errs.append("PNG %.1f KB 超过 %.0f KB" % (kb, limit_kb))
    return errs


def check(names, langs) -> int:
    bad = 0
    for name in names:
        spec = ASSETS[name]
        w, h = spec["canvas"]
        min_text = 18.0 if spec["channel"] == "xiaohongshu" else 11.0
        for lang in langs:
            sp = svg_path(name, lang)
            problems = []
            if not sp.exists():
                problems.append("缺 SVG：%s" % sp.name)
            else:
                problems += check_svg(sp, (w, h), T.LIGHT, min_text)
                kb = sp.stat().st_size / 1024.0
                limit = 700 if spec.get("motion") else 400
                if kb > limit:
                    problems.append("SVG %.1f KB 超过 %d KB" % (kb, limit))
            if spec.get("motion"):
                for suffix, limit_mb in ((".gif", 12.0), (".mp4", 12.0),
                                         ("-poster.png", 2.0)):
                    asset = _suffix(name, lang, suffix)
                    if not asset.exists():
                        problems.append("缺 %s" % asset.name)
                    elif asset.stat().st_size > limit_mb * 1e6:
                        problems.append("%s %.1f MB 超限" % (asset.name,
                                                             asset.stat().st_size / 1e6))
            else:
                problems += check_png(png_path(name, lang), (w, h),
                                      1600 if spec["channel"] == "xiaohongshu" else 900)
            if problems:
                bad += 1
                print("✗ %s-%s" % (name, lang))
                for p in problems:
                    print("    - " + p)
            else:
                print("✓ %-24s %dx%d" % ("%s-%s" % (name, lang), w, h))
    return 1 if bad else 0


# ------------------------------------------------------------------ 预览
def sheet() -> int:
    prev = OUT / "_preview"
    prev.mkdir(parents=True, exist_ok=True)
    gh = []
    for name in ("pipeline", "verify"):
        for lang in LANGS:
            p = png_path(name, lang)
            if p.exists():
                gh.append((p, "%s-%s" % (name, lang), 760))
    if gh:
        render.contact_sheet(gh, prev / "contact-github.png", cols=2)
        print("  %s" % (prev / "contact-github.png"))
    xhs = []
    for lang in LANGS:
        p = png_path("xhs-01-cover", lang)
        if p.exists():
            xhs.append((p, "xhs-01-cover-%s" % lang, 380))
            render.thumb(p, prev / ("phone-xhs-01-cover-%s.png" % lang), 360)
    if xhs:
        render.contact_sheet(xhs, prev / "contact-xhs.png", cols=2)
        print("  %s" % (prev / "contact-xhs.png"))
    return 0


# ------------------------------------------------------------------ CLI
def main() -> int:
    ap = argparse.ArgumentParser(description="生成 kb-rag 宣传素材")
    ap.add_argument("--set", dest="which", default="samples",
                    choices=sorted(SETS) + ["all"])
    ap.add_argument("--lang", default="both", choices=["both", "zh", "en"])
    ap.add_argument("--no-png", action="store_true", help="只写 SVG，不渲染 PNG")
    ap.add_argument("--check", action="store_true", help="只校验已有产物")
    ap.add_argument("--sheet", action="store_true", help="重拼预览图")
    ap.add_argument("--fps", type=int, default=12, help="动画导出帧率（默认 12）")
    args = ap.parse_args()

    names = list(ASSETS) if args.which == "all" else SETS[args.which]
    langs = LANGS if args.lang == "both" else (args.lang,)

    if args.check:
        return check(names, langs)
    if args.sheet:
        return sheet()

    print("浏览器：%s" % (render.find_browser() or "未找到（只输出 SVG）"))
    n = build(names, langs, not args.no_png, args.fps)
    print("写出 %d 个 SVG 到 %s" % (n, OUT))
    if not args.no_png:
        sheet()
    return check(names, langs)


if __name__ == "__main__":
    sys.exit(main())
