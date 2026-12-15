#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo/render.py — 把 SVG 用无头浏览器渲染成 PNG，并拼预览图。

本机用 Microsoft Edge 158 的 headless 模式：窗口等于画布尺寸，device scale
factor 乘 2，得到 2 倍图后再用 Lanczos 下采样，文字边缘才干净。找不到浏览器
时返回 False，让构建脚本保留 SVG 并打印提示（SVG 本身仍是完整产物）。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BROWSERS = [
    os.environ.get("KB_PROMO_BROWSER", ""),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]


def find_browser() -> str | None:
    for cand in BROWSERS:
        if cand and Path(cand).exists():
            return cand
    return None


def _file_url(path: Path) -> str:
    return "file:///" + str(path.resolve()).replace("\\", "/")


def render_png(svg_path: Path, png_path: Path, w: int, h: int,
               scale: int = 2) -> bool:
    exe = find_browser()
    if not exe:
        return False
    svg_path, png_path = Path(svg_path), Path(png_path)
    with tempfile.TemporaryDirectory(prefix="kbrag-promo-") as tmp:
        shot = Path(tmp) / "shot.png"
        profile = Path(tmp) / "profile"
        cmd = [
            exe, "--headless=new", "--disable-gpu", "--no-first-run",
            "--hide-scrollbars", "--disable-extensions",
            "--user-data-dir=%s" % profile,
            "--force-device-scale-factor=%d" % scale,
            "--window-size=%d,%d" % (w, h),
            "--screenshot=%s" % shot,
            _file_url(svg_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=180)
        except (OSError, subprocess.TimeoutExpired) as exc:  # noqa: BLE001
            print("  ! 浏览器渲染失败：%s" % exc)
            return False
        if not shot.exists():
            print("  ! 浏览器没有写出 PNG（exit %s）" % proc.returncode)
            if proc.stderr:
                print("    " + proc.stderr.strip().splitlines()[-1][:300])
            return False
        with Image.open(shot) as im:
            im = im.convert("RGB")
            if im.size != (w * scale, h * scale):
                im = im.resize((w * scale, h * scale), Image.LANCZOS)
            im = im.resize((w, h), Image.LANCZOS)
            png_path.parent.mkdir(parents=True, exist_ok=True)
            im.save(png_path, optimize=True)
    return True


def _label_font(size: int):
    from . import tokens as T
    from .svgkit import font_path
    try:
        return ImageFont.truetype(str(font_path("sans", "regular")), size)
    except SystemExit:
        return ImageFont.load_default()


def contact_sheet(entries, out_path: Path, cols: int = 2, pad: int = 28,
                  label_h: int = 38, bg: str = "#FBF9F4") -> Path:
    """entries: [(png_path, label, thumb_width)]，等比缩略、每行等高。"""
    from . import tokens as T

    zoomed = []
    for path, label, tw in entries:
        with Image.open(path) as im:
            im = im.convert("RGB")
            th = int(round(im.height * tw / im.width))
            zoomed.append((im.resize((tw, th), Image.LANCZOS), label, tw, th))

    rows = [zoomed[i:i + cols] for i in range(0, len(zoomed), cols)]
    col_w = max(e[2] for e in zoomed) + pad * 2
    row_h = [max(e[3] for e in row) + label_h + pad for row in rows]

    sheet = Image.new("RGB", (col_w * cols, sum(row_h) + pad // 2), bg)
    draw = ImageDraw.Draw(sheet)
    font = _label_font(19)
    y = pad // 2
    for row, rh in zip(rows, row_h):
        x = 0
        for im, label, tw, th in row:
            sheet.paste(im, (x + (col_w - tw) // 2, y))
            draw.text((x + (col_w - tw) // 2, y + th + 8), label, font=font,
                      fill=T.LIGHT["ink2"])
            x += col_w
        y += rh
    sheet.save(out_path, optimize=True)
    return out_path


def thumb(png_path: Path, out_path: Path, width: int) -> Path:
    with Image.open(png_path) as im:
        im = im.convert("RGB")
        h = int(round(im.height * width / im.width))
        im.resize((width, h), Image.LANCZOS).save(out_path, optimize=True)
    return out_path


# ------------------------------------------------------------------ 动画帧
def _inline_html(svg_text: str, t: float) -> str:
    body = svg_text
    if body.lstrip().startswith("<?xml"):
        body = body[body.index("?>") + 2:]
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        "<style>html,body{margin:0;padding:0;background:#FBF9F4;overflow:hidden}"
        "svg{display:block}</style></head><body>" + body +
        "<script>try{var s=document.querySelector('svg');"
        "s.pauseAnimations();s.setCurrentTime(%s);}catch(e){}</script>"
        "</body></html>" % t
    )


def render_svg_at(svg_path: Path, png_path: Path, w: int, h: int, t: float,
                  scale: int = 2, profile: Path | None = None) -> bool:
    exe = find_browser()
    if not exe:
        return False
    svg_path, png_path = Path(svg_path), Path(png_path)
    with tempfile.TemporaryDirectory(prefix="kbrag-frame-") as tmp:
        tmp = Path(tmp)
        html = tmp / "frame.html"
        html.write_text(_inline_html(svg_path.read_text(encoding="utf-8"), t),
                        encoding="utf-8")
        shot = tmp / "shot.png"
        profile = profile or (tmp / "profile")
        cmd = [
            exe, "--headless=new", "--disable-gpu", "--no-first-run",
            "--hide-scrollbars", "--disable-extensions",
            "--user-data-dir=%s" % profile,
            "--force-device-scale-factor=%d" % scale,
            "--window-size=%d,%d" % (w, h),
            "--screenshot=%s" % shot,
            html.resolve().as_uri(),
        ]
        try:
            subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if not shot.exists():
            return False
        with Image.open(shot) as im:
            im = im.convert("RGB")
            if im.size != (w, h):
                im = im.resize((w, h), Image.LANCZOS)
            png_path.parent.mkdir(parents=True, exist_ok=True)
            im.save(png_path, optimize=True)
    return True


def render_frames(svg_path: Path, frames_dir: Path, w: int, h: int,
                  total: float, fps: int, scale: int = 2,
                  poster_at: float | None = None,
                  poster_path: Path | None = None) -> int:
    """按 fps 采样整段循环；返回写出的帧数。"""
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    n = int(round(total * fps))
    digits = max(3, len(str(n - 1)))
    profile = frames_dir.parent / "_profile"
    ok = 0
    for i in range(n):
        shot = frames_dir / ("frame_%0*d.png" % (digits, i))
        if render_svg_at(svg_path, shot, w, h, i / fps, scale, profile):
            ok += 1
        if (i + 1) % 25 == 0:
            print("    帧 %d/%d" % (i + 1, n))
    if poster_at is not None and poster_path is not None:
        render_svg_at(svg_path, poster_path, w, h, poster_at, scale, profile)
    return ok


def make_gif(frames_dir: Path, out_gif: Path, fps: int, width: int = 800,
             colors: int = 128, src_fps: int | None = None) -> bool:
    frames = sorted(Path(frames_dir).glob("frame_*.png"))
    if not frames:
        return False
    if src_fps and src_fps != fps:
        # 按 round(i*src_fps/fps) 抽帧：GIF 走 10 fps（100 ms 整），时长不漂
        n = len(frames)
        count = max(1, int(round(n / src_fps * fps)))
        frames = [frames[min(n - 1, int(round(i * src_fps / fps)))]
                  for i in range(count)]
    ims = []
    for path in frames:
        with Image.open(path) as im:
            im = im.convert("RGB")
            h = int(round(im.height * width / im.width))
            ims.append(im.resize((width, h), Image.LANCZOS)
                       .convert("P", palette=Image.ADAPTIVE, colors=colors))
    ims[0].save(out_gif, save_all=True, append_images=ims[1:],
                duration=max(20, int(round(1000 / fps))), loop=0, optimize=True)
    return True


def make_mp4(frames_dir: Path, out_mp4: Path, fps: int) -> bool:
    import shutil
    exe = shutil.which("ffmpeg") or r"C:\dailysoft\ffmpeg\bin\ffmpeg.exe"
    if not Path(exe).exists() and not shutil.which("ffmpeg"):
        return False
    frames = sorted(Path(frames_dir).glob("frame_*.png"))
    if not frames:
        return False
    # 用第一帧的实际文件名推 pattern，避免位数写死
    digits = len(frames[0].stem) - 6
    pattern = str(Path(frames_dir) / (frames[0].stem.rsplit("_", 1)[0]
                                      + "_%0" + str(digits) + "d.png"))
    cmd = [exe, "-y", "-framerate", str(fps), "-i", pattern,
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
           "-movflags", "+faststart", str(out_mp4)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and out_mp4.exists()

