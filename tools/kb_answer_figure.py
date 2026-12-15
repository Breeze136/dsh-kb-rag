#!/usr/bin/env python3
"""把真实文献插图（PDF 原图 / 仪器照片 / 截图）内联进 kb-answer HTML，支持单图与多图组图。

为什么需要它：kb-answer 的 `figure` 块只接受 `src`（data: 内联或外链），渲染器自己**不读
本地文件**；而把 base64 塞进工具调用再由模型转述，一张 150 KB 的图就是 20 万字符的 token。
所以正确路径是本地裁图 → 压到内联上限内 → 写信封 JSON → `kb_engine.py answer` 直接渲染
（只渲染、不查库、零 token）。

图注归属：默认把原图注转录成**折叠图注**（鼠标移上去才浮在图底，打印时自动展开）。
  · `--caption-mode text`（默认）：只裁图形本体，原图注转录进 `caption` —— 页面干净，
    图注按需出现；转录上限 520 字符，超长截断加省略号。
  · `--caption-mode auto`：把印在图下的原图注**一起裁进图里**（适合图注含上下标、化学式、
    特殊符号，转录必然失真的情况），此时 `caption` 只写一行溯源。
  · `--caption-mode image`：只裁图，图注完全不管（你自己在 `--caption` 里写）。
  · `--caption-shown`：图注改为常显，不做折叠。

用法
----
    # 单图：自动挑该 PDF 里面积最大的一张，连图注一起裁，直接渲染
    python tools/kb_answer_figure.py paper.pdf --caption "**Fig. 1** p.8" --refs 1 --render

    # 多图组图：每张一个 --spec（pdf|page|bbox），列数与权重由渲染器算
    python tools/kb_answer_figure.py --spec "paper.pdf|3|" --spec "paper.pdf|4|" \
        --spec "paper.pdf|5|60,120,540,520" --cols 3 \
        --caption "**Fig. 2–4** 三组对照" --refs 1 --render

    # 跨 PDF、带权重（2fr 1fr）与自定义角标
    python tools/kb_answer_figure.py --spec "a.pdf|2||X|2.2" --spec "b.pdf|7||Y|1" --render

内联上限是渲染端的硬常量 `_ans_FIGURE_MAX_KB = 200`，**按张算**（base64 前）。超限的那张
不内联，降级成一句「配图未内联」的提示 —— 组图里其余图片不受影响。
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_KB_DEFAULT = 200          # 与 kb_engine._ans_FIGURE_MAX_KB 对齐
CAPTION_RE = re.compile(r"^\s*(fig(?:ure)?\.?|tab(?:le)?\.?|图|表)\s*[\d١-٩０-９IVXivx]", re.I)


# ------------------------------------------------------------------ 引擎定位
def find_engine(explicit: str | None) -> Path | None:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.exists() else None
    here = Path(__file__).resolve()
    for cand in (here.parent.parent / "kb_engine.py",
                 here.parent.parent / "npm-package" / "kb_engine.py"):
        if cand.exists():
            return cand
    for prof in sorted((Path.home() / ".dsh" / "profiles").glob("*/node_modules/dsh-kb-rag/kb_engine.py")):
        return prof
    return None


# ------------------------------------------------------------------ 版面分析
def text_blocks(page):
    """(Rect, text) 列表，只取正文块；坐标与 get_pixmap 的 clip 同一套（左上原点）。"""
    out = []
    for b in page.get_text("blocks"):
        x0, y0, x1, y1, txt, _no, btype = b[:7]
        if btype != 0 or not txt.strip():
            continue
        out.append((page.rect.__class__(x0, y0, x1, y1), " ".join(txt.split())))
    return sorted(out, key=lambda t: t[0].y0)


def caption_blocks(page, rect, max_gap=16.0, max_ext=180.0):
    """图下方紧邻的图注块：第一块必须以 Fig./Table/图 开头，之后按行距连续收。

    注意图注常常**压在内嵌位图的 bbox 里面**（位图 bbox 比图形本体大，图注是矢量文字），
    所以判定用「落在图下半部分以下」而不是「严格在图底边以下」。
    """
    picked, bottom = [], rect.y1
    for r, txt in text_blocks(page):
        if r.y0 < rect.y0 + 0.6 * rect.height:
            continue
        if r.y0 > bottom + max_gap:
            if picked:
                break
            continue
        if not picked and not CAPTION_RE.match(txt):
            continue
        if picked and r.x0 < rect.x0 - 40:          # 收到隔壁栏去了，停
            break
        picked.append((r, txt))
        bottom = max(bottom, r.y1)
        if bottom - rect.y1 > max_ext:
            break
    return picked


def _esc_text(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def truncate_html(html: str, limit: int) -> str:
    """按**可见字符**截断，并在切口处补齐未闭合的标签（不能让 `<sub>` 断在半路）。"""
    out, vis, opened, i = [], 0, [], 0
    while i < len(html) and vis < limit:
        ch = html[i]
        if ch == "<" and ">" in html[i:]:
            j = html.index(">", i) + 1
            tag = html[i:j]
            out.append(tag)
            if tag.startswith("</"):
                if opened:
                    opened.pop()
            else:
                opened.append(tag[1:-1].split()[0])
            i = j
        elif ch == "&" and ";" in html[i:]:
            j = html.index(";", i) + 1
            out.append(html[i:j])
            vis += 1
            i = j
        else:
            out.append(ch)
            vis += 1
            i += 1
    s = "".join(out)
    while opened:
        s += "</%s>" % opened.pop()
    return s + ("…" if i < len(html) else "")


def caption_bounds(page, blocks):
    """图注文字的左右边界（用来把裁切框卡在正文列上，别把页边行号带进来）。"""
    if not blocks:
        return None
    clip = blocks[0][0]
    for r, _t in blocks[1:]:
        clip = clip | r
    lefts, rights = [], []
    for b in page.get_text("dict", clip=clip).get("blocks", []):
        for ln in b.get("lines", []):
            for sp in ln.get("spans", []):
                if not sp["text"].strip() or not any(ch.isalpha() for ch in sp["text"]):
                    continue
                lefts.append(sp["bbox"][0])
                rights.append(sp["bbox"][2])
    return (min(lefts), max(rights)) if lefts else None


def caption_html(page, blocks, limit=520) -> str:
    """把图注块转成带 <sub>/<sup>/<i> 的文本。

    PDF 里的化学式下标（Fe<sub>3</sub>GaTe<sub>2</sub>）是**独立的小字号 span**，
    按纯文本抽出来就变成平排数字 `Fe3GaTe2` —— 读的人会当成正体数字，单位的上标
    （cm<sup>-2</sup>）同理。这里按字号与基线相对位置还原：小字号且基线下移 → <sub>，
    小字号且基线上移 → <sup>；斜体 span 包 <i>（物种名/基因名）。粗体**不转** ——
    图注的 "Fig. 3." 多为粗体，转出来是十几段 <b> 噪声，折叠面板里反而更难读。
    """
    if not blocks:
        return ""
    clip = blocks[0][0]
    for r, _t in blocks[1:]:
        clip = clip | r
    lines = []
    for b in page.get_text("dict", clip=clip).get("blocks", []):
        for ln in b.get("lines", []):
            sps = [sp for sp in ln.get("spans", []) if sp.get("text")]
            if sps:
                lines.append(sps)
    if not lines:
        return ""

    # 页边行号（"20"）常和图注落在同一个 block 里，却在左外侧的号码列上。先算出正文
    # 左边界（含字母的行里最靠左的那个 x），再把贴着边界左侧的 span 丢掉。
    alpha_lefts = [min(sp["bbox"][0] for sp in sps)
                   for sps in lines if any(ch.isalpha() for sp in sps for ch in sp["text"])]
    left_edge = min(alpha_lefts) if alpha_lefts else 0.0

    weight = {}
    for sps in lines:
        for sp in sps:
            n = len(sp["text"].strip())
            if not n:
                continue
            k = round(sp["size"], 1)
            weight[k] = weight.get(k, 0) + n
    if not weight:
        return ""
    body = max(weight.items(), key=lambda kv: kv[1])[0]

    out = []
    for sps in lines:
        base = None
        for sp in sps:
            if abs(round(sp["size"], 1) - body) < 0.3:
                base = sp["origin"][1] if base is None else max(base, sp["origin"][1])
        if base is None:
            base = sps[0]["origin"][1]
        frag = []
        for sp in sps:
            t = sp["text"]
            if not t.strip() or sp["bbox"][0] < left_edge - 1.5:   # 行号/页码
                if frag and t.strip():
                    frag.append(" ")
                continue
            size = round(sp["size"], 1)
            dy = sp["origin"][1] - base
            small = size <= body * 0.86
            kind = "sub" if (small and dy > 0.02 * body) else (
                "sup" if (small and dy < -0.02 * body) else "")
            piece = _esc_text(t)
            if kind:
                piece = "<%s>%s</%s>" % (kind, piece, kind)
            elif sp.get("flags", 0) & 2:                    # 斜体（物种名/基因名）
                piece = "<i>%s</i>" % piece
            # 图注里 "Fig. 3." 常常是粗体，但**不**转成 <b>：折叠面板本身就是小字，
            # 再叠粗体只是噪声（实测一段图注会被切成十几个 <b> 片段）。
            frag.append(piece)
        out.append("".join(frag))
    text = " ".join(out)
    import re as _re
    text = _re.sub(r"\s+", " ", text).strip()
    return truncate_html(text, limit)


def pick_region(doc, page_no, min_w=120, min_h=80):
    """返回 (0 基页码, Rect)。没给页码时挑内嵌位图面积最大的一张。"""
    def largest(pno):
        best = None
        for info in doc[pno].get_image_info():
            rect = doc[pno].rect.__class__(info["bbox"])
            if rect.width < min_w or rect.height < min_h:
                continue
            if best is None or rect.get_area() > best.get_area():
                best = rect
        return best

    if page_no is not None:
        pno = page_no - 1
        return pno, (largest(pno) or doc[pno].rect)
    best = None
    for pno in range(len(doc)):
        rect = largest(pno)
        if rect is not None and (best is None or rect.get_area() > best[1].get_area()):
            best = (pno, rect)
    if best is None:
        raise SystemExit("这个 PDF 里没有可用的内嵌位图；用 --spec 的 bbox 手动给裁切框")
    return best


# ------------------------------------------------------------------ 取图
def render_clip(doc, pno, rect, dpi, pad=6.0):
    from PIL import Image
    pix = doc[pno].get_pixmap(clip=rect + (-pad, -pad, pad, pad), dpi=dpi)
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")


def trim_edges(img, gap_ratio=0.015, keep_ratio=0.06, margin_ratio=0.004,
               protect_bottom=False):
    """剪掉上下两端"多出来的那一点"。

    内嵌位图的 bbox 常比可见图形大一圈：上方带进上一张图的子图角标（半个 `B`），
    下方带进下一张图的角标和它的图注首行。做法是按**行墨量**切带：先用很小的间隙把
    相邻带合并（图内的面板间距、分割线都在这之内），再从上下两端逐层剥掉墨量不到
    最大带 6% 的边角带。剥到只剩一条带、或遇到墨量达标的带就停 —— 绝不从中间切，
    所以多面板图里的细分割线（p.8 那条 ink≈1.3 的带）不会被误伤。
    """
    try:
        import numpy as np
    except ImportError:
        return img
    a = np.asarray(img.convert("L"))
    h, w = a.shape
    if h < 40:
        return img
    ink = (a < 245).mean(axis=1)
    rows = ink > 0.002
    bands, start = [], None
    for i, v in enumerate(rows):
        if v and start is None:
            start = i
        elif not v and start is not None:
            bands.append((start, i - 1))
            start = None
    if start is not None:
        bands.append((start, h - 1))
    if len(bands) <= 1:
        return img

    gap_min = max(2, int(h * gap_ratio))
    merged = [list(bands[0])]
    for s0, e0 in bands[1:]:
        if s0 - merged[-1][1] - 1 <= gap_min:
            merged[-1][1] = e0
        else:
            merged.append([s0, e0])
    if len(merged) <= 1:
        return img

    def weight(b):
        return float(ink[b[0]:b[1] + 1].sum())

    weights = [weight(b) for b in merged]
    strongest = max(weights) or 1.0
    lo, hi = 0, len(merged) - 1
    while lo < hi and weights[lo] < strongest * keep_ratio:
        lo += 1
    # auto 模式把印刷图注一起裁进了图里：图注本身就可能被当成"边角带"，别从底部剥
    while hi > lo and not protect_bottom and weights[hi] < strongest * keep_ratio:
        hi -= 1
    top, bottom = merged[lo][0], merged[hi][1]
    if top == 0 and bottom == h - 1:
        return img
    pad = max(2, int(h * margin_ratio))
    top = max(0, top - pad)
    bottom = min(h - 1, bottom + pad)
    return img.crop((0, top, w, bottom + 1))


def encode_under(img, max_kb):
    """压到 base64 ≤ max_kb*1024*4/3 字符。

    顺序很重要：**先降分辨率、后降质量**。反过来的话（先掉到 q≈52）图里的图注文字会糊成
    一片斑点；同一体积下「小一点但 q=86」的缩略图比「大而脏」的清楚得多。
    """
    from PIL import Image
    limit = int(max_kb * 1024 * 4 / 3)

    def jpeg(im, q):
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=q, optimize=True, progressive=True)
        return buf.getvalue()

    quality, scale = 86, 1.0
    data = jpeg(img, quality)
    while len(data) * 4 / 3 > limit and scale > 0.3 and img.size[0] > 360:
        scale *= 0.85
        img = img.resize((max(1, int(img.size[0] * scale)), max(1, int(img.size[1] * scale))),
                         Image.LANCZOS)
        data = jpeg(img, quality)
    while len(data) * 4 / 3 > limit and quality > 55:
        quality -= 6
        data = jpeg(img, quality)
    if len(data) * 4 / 3 > limit:
        raise SystemExit("压不进 %d KB：换个裁切框，或调小 --dpi" % max_kb)
    return data, img, quality, scale


def build_item(spec, args):
    """一条 --spec → 组图里的一格。spec = pdf|page|bbox|label|w。"""
    parts = (spec.split("|") + [""] * 5)[:5]
    pdf, page, bbox, label, w = (p.strip() for p in parts)
    import pymupdf
    doc = pymupdf.open(pdf)
    if bbox:
        x0, y0, x1, y1 = (float(v) for v in bbox.split(","))
        pno = (int(page) if page else 1) - 1
        rect = doc[pno].rect.__class__(x0, y0, x1, y1)      # 左上原点，与 clip 同一套
    else:
        pno, rect = pick_region(doc, int(page) if page else None)

    picked = caption_blocks(doc[pno], rect)
    crop = rect
    if args.caption_mode == "auto":
        for r, _t in picked:
            crop = crop | r                                  # 把印刷图注一起裁进来
        cb = caption_bounds(doc[pno], picked)                 # 但横向卡到正文列上
        if cb:
            crop = doc[pno].rect.__class__(min(rect.x0, cb[0]), crop.y0,
                                           max(rect.x1, cb[1]), crop.y1)
    img = render_clip(doc, pno, crop, args.dpi)
    if not args.no_trim:
        img = trim_edges(img, protect_bottom=(args.caption_mode == "auto"))
    data, img, q, scale = encode_under(img, args.max_kb)

    caption = ""
    if args.caption_mode == "text" and picked:
        html = caption_html(doc[pno], picked, limit=520)
        caption = html
    item = {"src": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
            "alt": "figure from %s p.%d" % (Path(pdf).name, pno + 1),
            "caption": caption}
    if label:
        item["label"] = label
    if w:
        item["w"] = float(w)
    print("  %s p.%d 裁切=%s 图=%dx%d %d KB(q=%d) 图注块=%d 转录=%s"
          % (Path(pdf).name, pno + 1, tuple(round(v) for v in crop), img.size[0], img.size[1],
             round(len(data) / 1024), q, len(picked), "是" if caption else "否"))
    return item


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):          # Windows 控制台默认 GBK
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                            # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="把 PDF 里的真实插图内联进 kb-answer HTML（支持组图）")
    ap.add_argument("pdf", nargs="?", help="单个 PDF（等价于一条 --spec）")
    ap.add_argument("--spec", action="append", default=[],
                    help="pdf|page|bbox|label|w；可重复，给两条以上即成组图")
    ap.add_argument("--page", type=int, default=None, help="单文件模式：页码（1 基）")
    ap.add_argument("--bbox", default=None, help="单文件模式：x0,y0,x1,y1（pt，左上为原点）")
    ap.add_argument("--dpi", type=int, default=220, help="渲染分辨率，默认 220")
    ap.add_argument("--max-kb", type=int, default=MAX_KB_DEFAULT, help="单图内联上限（KB）")
    ap.add_argument("--template", default="method", help="method | derivation（有 figure 节的模板）")
    ap.add_argument("--caption-mode", choices=("auto", "image", "text"), default="text",
                    help="text=图注转录成折叠图注（默认）｜auto=图注裁进图里｜image=只裁图")
    ap.add_argument("--caption-shown", action="store_true", help="图注常显，不折叠")
    ap.add_argument("--no-trim", action="store_true",
                    help="不自动剪掉上下多出来的边角内容（子图角标/邻图图注残行）")
    ap.add_argument("--caption", default="", help="整块图注（组图的公共说明）")
    ap.add_argument("--alt", default="", help="单图 alt 文本")
    ap.add_argument("--refs", default="", help="图注引注编号，如 1 或 1,2")
    ap.add_argument("--cols", default="", help="组图列数（缺省按张数/权重自动）")
    ap.add_argument("--no-labels", action="store_true", help="组图不自动加 A/B/C 角标")
    ap.add_argument("--query", default="", help="答案标题")
    ap.add_argument("--evidence-json", default=None, help="证据数组 JSON（引注编号要落在范围内）")
    ap.add_argument("--out", default=None, help="信封 JSON 输出路径")
    ap.add_argument("--engine", default=None, help="kb_engine.py 路径")
    ap.add_argument("--render", action="store_true", help="生成信封后立即渲染成 HTML")
    args = ap.parse_args(argv)

    try:
        import pymupdf  # noqa: F401
    except ImportError:
        sys.exit("需要 PyMuPDF：pip install pymupdf")

    specs = list(args.spec)
    if args.pdf:
        specs.insert(0, "|".join([args.pdf, str(args.page or ""), args.bbox or ""]))
    if not specs:
        sys.exit("给一个 PDF（或至少一条 --spec）")

    items = [build_item(s, args) for s in specs]
    refs = [int(x) for x in args.refs.replace(" ", "").split(",") if x.strip().isdigit()]
    if args.evidence_json:
        ev = json.loads(Path(args.evidence_json).read_text(encoding="utf-8"))
    else:
        ev = [{"title": "（示例证据 · 换成调用方的真实 evidence）", "year": None, "doi": None,
               "quote": "figure cropped from source PDF"}]

    if len(items) == 1:
        figure = dict(items[0])
        if args.caption:
            figure["caption"] = args.caption
        if args.alt:
            figure["alt"] = args.alt
        figure["refs"] = refs
        if args.caption_shown:
            figure["caption_always"] = True
    else:
        figure = {"items": items, "caption": args.caption, "refs": refs}
        if args.cols.isdigit():
            figure["cols"] = int(args.cols)
        if args.no_labels:
            figure["labels"] = False
        if args.caption_shown:
            figure["hover"] = False

    payload = {"query": args.query or "真实插图答案",
               "evidence": ev,
               "answer": {"stage": "detail", "template": args.template,
                          "fields": {"figure": figure}}}
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / "kb_answer_figure.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    total = sum(len(it["src"]) for it in items)
    print("共 %d 张 · 信封 %d KB（base64 %d 字符）→ %s"
          % (len(items), round(out.stat().st_size / 1024), total, out))
    if len(items) > 1 and total > 1_200_000:
        print("提示：整份 HTML 会到 %d KB，打开会变慢；把 --max-kb 调小到 60–100 更稳"
              % round(total * 3 / 4 / 1024))

    if args.render:
        engine = find_engine(args.engine)
        if engine is None:
            sys.exit("找不到 kb_engine.py，用 --engine 指定")
        proc = subprocess.run([sys.executable, str(engine), "answer"],
                              input=out.read_bytes(), capture_output=True)
        if proc.returncode != 0:
            sys.exit(proc.stderr.decode("utf-8", "replace") or "渲染失败")
        resp = json.loads(proc.stdout.decode("utf-8"))
        print("HTML →", resp.get("path") or resp.get("url"), "·", round((resp.get("bytes") or 0) / 1024), "KB")
        for w in resp.get("warnings") or []:
            print("警告:", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
