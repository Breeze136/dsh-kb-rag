#!/usr/bin/env python3
"""从 PDF 正确切出整图与图注，并自动拆分组图子面板 / 安全半裁。

功能（先做的功能原型，尚未并入 kb_engine 命令与 DSH/MCP 工具面）：
  1. 按图注锚点切出整张图 + 图注：图注支持分栏续块、重叠块，保留完整文字；
     图可以比图注宽（居中图）也可以窄（双栏中的单栏图）。
  2. 从图注解析期望的子面板字母（a, b, c… 或 (a)(b)(c)、a-d 等）；只有解析
     到 >=2 个字母时才自动拆子图，否则只输出整图（宁可不拆也不乱拆）。
  3. 拆子图按可靠性依次尝试：按标注位置 + 连通分量安全切线 → 空白带切线 →
     内容分量归属（不规则版式，邻图内容留白）→ 接缝保底（单张位图里的
     相邻面板，沿边缘强度最大的接缝切，给警告）。字母按字体模板 + 行列
     对齐投票识别，支持深色字 / 浅色字（含彩色亮字）。
  4. --mode half：只在整幅图的空白带里找离中线最近的一条安全切线，找不到
     就拒绝裁切（不回退到会切断内容的中点硬切）。

依赖：PyMuPDF + numpy + Pillow；cv2（opencv-python）用于面板字母识别与
分量归属，缺失时自动退回只做空白带切分。图注里不列子图字母的图不会自动拆。

用法：
    python tools/kb_figure_crop.py paper.pdf
    python tools/kb_figure_crop.py paper.pdf --pages 5 --figure 3 --out crops
    python tools/kb_figure_crop.py paper.pdf --pages 5 --figure 3 --mode panel --panel c
    python tools/kb_figure_crop.py paper.pdf --pages 5 --figure 3 --mode half --half left
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

try:
    import cv2
except Exception:  # noqa: BLE001
    cv2 = None

# ------------------------------------------------------------------ text helpers
_LIG = {0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi", 0xFB04: "ffl",
        0xFB05: "st", 0xFB06: "st"}
_ZW = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\ufeff"), None)
CAP_RE = re.compile(
    r"^\s*(?P<kind>fig(?:ure)?\.?|scheme|table|图|表)\s*(?P<num>S?\d+(?:\.\d+)?|[IVXLCivxlc]+)(?![A-Za-z0-9])",
    re.I,
)


def _clean(s: str) -> str:
    return s.translate(_LIG).translate(_ZW).replace("\n", " ")


@dataclass
class Block:
    rect: pymupdf.Rect
    text: str
    size: float
    bold: bool
    line_count: int
    lines: list


def _weighted_median(pairs):
    if not pairs:
        return 0.0
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2.0:
            return v
    return pairs[-1][0]


def page_blocks(page):
    d = page.get_text("dict")
    out = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        lines, sizes = [], []
        bold = False
        for ln in b.get("lines", []):
            parts = []
            for sp in ln.get("spans", []):
                t = sp.get("text", "")
                if not t:
                    continue
                parts.append(t)
                if t.strip():
                    sizes.append((round(float(sp.get("size", 0.0)), 1), len(t.strip())))
                    if sp.get("flags", 0) & 16 or "bold" in str(sp.get("font", "")).lower():
                        bold = True
            txt = _clean("".join(parts))
            if txt.strip():
                lines.append((pymupdf.Rect(ln["bbox"]), txt))
        if not lines:
            continue
        pieces = []
        for _r, t in lines:
            t = " ".join(t.split())
            if not t:
                continue
            if pieces and pieces[-1].endswith(("-", "\u2010", "\u2011")) and t[:1].islower():
                pieces[-1] = pieces[-1][:-1]
                pieces.append(t)
                continue
            pieces.append(t)
        text = " ".join(pieces)
        out.append(Block(rect=pymupdf.Rect(b["bbox"]), text=text,
                         size=_weighted_median(sizes), bold=bold,
                         line_count=len(lines), lines=lines))
    return out


def caption_match(b: Block):
    m = CAP_RE.match(b.text)
    if not m:
        return None
    rest = b.text[m.end():].lstrip()
    if rest and (rest[0].islower() or rest[0].isdigit()):
        return None
    return m


def label_of(m):
    kind = m.group("kind").lower().rstrip(".")
    if kind.startswith("fig"):
        k = "Fig."
    elif kind.startswith("scheme"):
        k = "Scheme"
    elif kind.startswith("table"):
        k = "Table"
    else:
        k = m.group("kind")
    return "%s %s" % (k, m.group("num"))


def _union(rects):
    r = pymupdf.Rect(rects[0])
    for x in rects[1:]:
        r |= x
    return r


def _h_overlap(a, b):
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 2.0


def build_caption_groups(blocks):
    anchors = []
    for b in blocks:
        m = caption_match(b)
        if m:
            anchors.append((b, m))
    used, groups = set(), []
    for a, m in sorted(anchors, key=lambda t: (t[0].rect.y0, t[0].rect.x0)):
        if id(a) in used:
            continue
        grp = [a]
        used.add(id(a))
        changed = True
        while changed:
            changed = False
            gr = _union([b.rect for b in grp])
            for b in blocks:
                if id(b) in used or caption_match(b):
                    continue
                br = b.rect
                if br.y0 >= gr.y0 - 3 and br.y1 <= gr.y1 + 3 and br.height >= 0.4 * gr.height:
                    hgap = max(br.x0 - gr.x1, gr.x0 - br.x1)
                    if -5 <= hgap <= 60 and br.width >= 0.25 * a.rect.width:
                        grp.append(b)
                        used.add(id(b))
                        changed = True
                        continue
                gap = br.y0 - gr.y1
                if (-1 <= gap <= 5 and br.x0 >= gr.x0 - 6 and br.x1 <= gr.x1 + 8
                        and abs(b.size - a.size) <= 0.8
                        and br.width >= 0.5 * max(1.0, gr.width)
                        and b.text[:1].islower()):
                    grp.append(b)
                    used.add(id(b))
                    changed = True
                    continue
                # caption split into styled/overlapping blocks by the PDF text layer
                ov_y = min(br.y1, gr.y1) - max(br.y0, gr.y0)
                ov_x = min(br.x1, gr.x1) - max(br.x0, gr.x0)
                if (ov_y >= 0.3 * min(br.height, gr.height)
                        and ov_x >= 0.25 * min(br.width, gr.width)
                        and b.size <= a.size * 1.6):
                    grp.append(b)
                    used.add(id(b))
                    changed = True
        groups.append((grp, m))
    return groups


def _reading_order(blocks):
    rest = sorted(blocks, key=lambda b: (b.rect.y0, b.rect.x0))
    rows = []
    for b in rest:
        placed = False
        for row in rows:
            ry = _union([x.rect for x in row])
            if min(ry.y1, b.rect.y1) - max(ry.y0, b.rect.y0) > 0.5 * min(ry.height, b.rect.height):
                row.append(b)
                placed = True
                break
        if not placed:
            rows.append([b])
    out = []
    for row in rows:
        out.extend(sorted(row, key=lambda b: b.rect.x0))
    return out


def group_info(grp):
    rect = _union([b.rect for b in grp])
    if len(grp) > 1:
        ordered = [grp[0]] + _reading_order(grp[1:])
    else:
        ordered = grp
    text = " ".join(b.text for b in ordered)
    return rect, re.sub(r"\s+", " ", text).strip()


@dataclass
class PageStats:
    col_lefts: list = field(default_factory=list)
    col_width: float = 0.0
    body_size: float = 0.0


def page_stats(page, blocks, groups):
    cap_ids = {id(b) for grp, _m in groups for b in grp}
    long = [b for b in blocks if id(b) not in cap_ids and len(b.text) >= 100 and b.line_count >= 2]
    if not long:
        long = [b for b in blocks if id(b) not in cap_ids and len(b.text) >= 60]
    clusters = []
    for x in sorted(b.rect.x0 for b in long):
        if clusters and abs(x - clusters[-1][0]) <= 12:
            clusters[-1][1] += 1
        else:
            clusters.append([x, 1])
    lefts = [round(x, 1) for x, c in clusters if c >= 2] or [round(x, 1) for x, c in clusters]
    widths = sorted(b.rect.width for b in long)
    col_width = widths[len(widths) // 2] if widths else page.rect.width
    body_size = _weighted_median([(b.size, len(b.text)) for b in long]) if long else 10.0
    return PageStats(col_lefts=lefts, col_width=col_width, body_size=body_size)


def is_heading(b, st):
    aligned = not st.col_lefts or any(abs(b.rect.x0 - x) <= 12 for x in st.col_lefts)
    if not aligned:
        return False
    if b.rect.width < 0.30 * st.col_width or len(b.text) > 150 or b.line_count > 2:
        return False
    if b.size >= st.body_size * 1.08:
        return True
    if b.bold and b.size >= st.body_size * 1.0:
        return True
    return False


def is_prose(b, st):
    if len(b.text) < 25:
        return False
    aligned = not st.col_lefts or any(abs(b.rect.x0 - x) <= 12 for x in st.col_lefts)
    if b.line_count >= 2 and b.rect.width >= 0.72 * st.col_width and aligned:
        return True
    if len(b.text) >= 140 and b.rect.width >= 0.5 * st.col_width:
        return True
    if is_heading(b, st):
        return True
    return False


def page_furniture(page, blocks):
    H = page.rect.height
    top = 0.0
    for b in blocks:
        if len(b.text) < 4:
            continue
        if b.rect.y1 <= 0.06 * H or (b.rect.y1 <= 0.10 * H and b.rect.width >= 0.5 * page.rect.width):
            top = max(top, b.rect.y1)
    for d in page.get_drawings():
        r = pymupdf.Rect(d["rect"])
        if r.width >= 0.70 * page.rect.width and r.y1 <= 0.10 * H:
            top = max(top, r.y1)
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"])
        if r.width >= 0.70 * page.rect.width and r.y1 <= 0.10 * H:
            top = max(top, r.y1)
    return top + 1.0 if top else 0.0


# ------------------------------------------------------------------ ink helpers
WHITE = 250


def render_rgb(page, clip, dpi):
    clip = clip & page.rect
    pix = page.get_pixmap(clip=clip, dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return arr.copy()


def ink_bbox(arr):
    mask = arr.min(axis=2) < WHITE
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    if not rows.size:
        return None
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def band_bbox(page, x0, x1, y0, y1, dpi=150):
    clip = pymupdf.Rect(x0, y0, x1, y1) & page.rect
    if clip.width < 4 or clip.height < 4:
        return None
    arr = render_rgb(page, clip, dpi)
    bb = ink_bbox(arr)
    if bb is None:
        return None
    sx = clip.width / arr.shape[1]
    sy = clip.height / arr.shape[0]
    return pymupdf.Rect(clip.x0 + bb[0] * sx, clip.y0 + bb[1] * sy,
                        clip.x0 + bb[2] * sx, clip.y0 + bb[3] * sy)


@dataclass
class Figure:
    page_no: int
    label: str
    caption: str
    caption_rect: pymupdf.Rect
    bbox: pymupdf.Rect
    direction: str
    hint: list | None = None


# ------------------------------------------------------------------ caption hint
def panel_hint(text):
    letters = set()
    for m in re.finditer(r"[\(\[（]([A-Za-z])[\)\]）]", text):
        letters.add(m.group(1).lower())
    for m in re.finditer(r"(?<![A-Za-z])([A-Za-z])\s*(?:[-–—]|\bto\b)\s*([A-Za-z])(?![A-Za-z])", text):
        a, b = m.group(1).lower(), m.group(2).lower()
        if 0 <= ord(b) - ord(a) <= 12:
            letters.update(chr(c) for c in range(ord(a), ord(b) + 1))
    for m in re.finditer(r"(?<![A-Za-z])([A-Za-z])(?:\s*(?:,|and|&)\s*([A-Za-z]))+(?![A-Za-z])", text):
        for ch in re.findall(r"[A-Za-z]", m.group(0)):
            letters.add(ch.lower())
    for m in re.finditer(r"(?:^|[.;|]\s+)([a-l])(?=\s*[,;:]?\s+[A-Z(])", text):
        letters.add(m.group(1))
    letters = {c for c in letters if "a" <= c <= "l"}
    if "a" not in letters:
        return None
    # keep only letters that appear in a contiguous run from a
    out = []
    for c in "abcdefghijkl":
        if c in letters:
            out.append(c)
        else:
            break
    return out or None


# ------------------------------------------------------------------ figure finder
def figure_x_range(page, st, cap_rect):
    """Horizontal extent to search for a figure: captions can be narrower than a centred
    figure (MDPI) and single-column figures exist next to a text column (Nature)."""
    W = page.rect.width
    lefts = st.col_lefts
    if len(lefts) <= 1:
        return 0.0, W
    multi_col = len(lefts) >= 2
    spans_cols = cap_rect.width >= 1.4 * st.col_width
    if not spans_cols:
        # does the caption overlap >= 2 column starts?
        hits = sum(1 for x in lefts if cap_rect.x0 - 20 <= x <= cap_rect.x1 + 5)
        spans_cols = hits >= 2
    if spans_cols:
        lo = min(lefts) - 10.0
        hi = max(lefts) + st.col_width + 10.0
        return max(0.0, lo), min(W, hi)
    # single-column figure: use the column containing the caption
    if multi_col:
        left = min(lefts, key=lambda x: abs(x - cap_rect.x0))
        return max(0.0, left - 8.0), min(W, left + st.col_width + 8.0)
    return 0.0, W


def find_figures(page, page_no):
    blocks = page_blocks(page)
    groups = build_caption_groups(blocks)
    if not groups:
        return []
    st = page_stats(page, blocks, groups)
    top_furn = page_furniture(page, blocks)
    footer_blocks = [b for b in blocks if b.rect.y0 >= 0.94 * page.rect.height]
    bottom_furn = min([b.rect.y0 for b in footer_blocks], default=page.rect.height)
    cap_rects = [(m, group_info(grp)[0]) for grp, m in groups]
    group_ids = {id(b) for grp, _ in groups for b in grp}
    figs = []
    for grp, m in groups:
        kind = m.group("kind").lower()
        if kind.startswith("table") or kind == "表":
            continue
        cap_rect, cap_text = group_info(grp)
        label = label_of(m)
        x0, x1 = figure_x_range(page, st, cap_rect)
        x0, x1 = x0 - 3.0, x1 + 3.0
        above_limit, below_limit = top_furn, bottom_furn
        for b in blocks:
            if id(b) in group_ids:
                continue
            if b.rect.y1 <= cap_rect.y0 + 0.5 and _h_overlap(b.rect, pymupdf.Rect(x0, 0, x1, 1)) and is_prose(b, st):
                above_limit = max(above_limit, b.rect.y1)
            if b.rect.y0 >= cap_rect.y1 - 0.5 and _h_overlap(b.rect, pymupdf.Rect(x0, 0, x1, 1)) and is_prose(b, st):
                below_limit = min(below_limit, b.rect.y0)
        for om, or_ in cap_rects:
            if om is m:
                continue
            if or_.y1 <= cap_rect.y0 + 0.5 and _h_overlap(or_, pymupdf.Rect(x0, 0, x1, 1)):
                above_limit = max(above_limit, or_.y1)
            if or_.y0 >= cap_rect.y1 - 0.5 and _h_overlap(or_, pymupdf.Rect(x0, 0, x1, 1)):
                below_limit = min(below_limit, or_.y0)
        up = band_bbox(page, x0, x1, above_limit + 0.5, cap_rect.y0 - 0.75)
        dn = band_bbox(page, x0, x1, cap_rect.y1 + 0.75, below_limit - 0.5)
        cands = {}
        if up is not None:
            gap = cap_rect.y0 - up.y1
            if gap <= 45 and up.width >= 25 and up.height >= 20:
                cands["above"] = (max(0.0, gap), up)
        if dn is not None:
            gap = dn.y0 - cap_rect.y1
            if gap <= 45 and dn.width >= 25 and dn.height >= 20:
                cands["below"] = (max(0.0, gap), dn)
        if not cands:
            continue
        pref = "below" if kind.startswith("table") else "above"
        other = "below" if pref == "above" else "above"
        if pref in cands and (other not in cands or cands[pref][0] <= cands[other][0] + 6.0):
            direction = pref
        elif other in cands and pref not in cands:
            direction = other
        elif pref in cands and other in cands:
            direction = pref if cands[pref][0] <= cands[other][0] else other
        else:
            direction = next(iter(cands))
        _gap, bbox = cands[direction]
        figs.append(Figure(page_no=page_no, label=label, caption=cap_text,
                           caption_rect=cap_rect, bbox=bbox, direction=direction,
                           hint=panel_hint(cap_text)))
    return figs


# ------------------------------------------------------------------ component ownership
def component_panels(arr, chosen, debug=False):
    """Assign connected content components to labels by their top-left anchor; light
    pixels follow the component they are attached to. Returns dict id -> {box,img,pixels}."""
    if cv2 is None or not chosen:
        return None
    H, W = arr.shape[:2]
    mn = arr.min(axis=2)
    S = (mn < 220).astype(np.uint8)
    L = (mn < WHITE).astype(np.uint8)
    ns, slab, sstats, _ = cv2.connectedComponentsWithStats(S, connectivity=8)
    nl, llab, lstats, _ = cv2.connectedComponentsWithStats(L, connectivity=8)
    if ns <= 1 or nl <= 1:
        return None
    labels = {}
    for ch, cc in chosen.items():
        x, y, w, h = cc["x"], cc["y"], cc["w"], cc["h"]
        sub = slab[y:y + h, x:x + w]
        ids, counts = np.unique(sub[sub > 0], return_counts=True)
        if not len(ids):
            return None
        labels[ch] = {"x": x, "y": y, "comp": int(ids[np.argmax(counts)]),
                      "w": w, "h": h}
    order = sorted(labels)
    label_ids = {ch: i + 1 for i, ch in enumerate(order)}

    def pick(x0, y0, w, h):
        cands = []
        for ch, Lb in labels.items():
            if Lb["x"] > x0 + 0.30 * w + 12 or Lb["y"] > y0 + 0.30 * h + 12:
                continue
            cands.append(((Lb["x"] - x0) ** 2 + (Lb["y"] - y0) ** 2, ch))
        if not cands:
            cands = [((Lb["x"] - x0) ** 2 + (Lb["y"] - y0) ** 2, ch)
                     for ch, Lb in labels.items()]
        return min(cands)[1]

    owner_s = {}
    label_comp_owner = {Lb["comp"]: ch for ch, Lb in labels.items()}
    for i in range(1, ns):
        x, y, w, h, _area = (int(v) for v in sstats[i])
        owner_s[i] = label_comp_owner.get(i) or pick(x, y, w, h)
    owner_s_id = np.zeros(ns, dtype=np.int32)
    for i, lbl in owner_s.items():
        owner_s_id[i] = label_ids[lbl]
    strict_px = S.astype(bool)
    loose_px = L.astype(bool)
    owner_px = np.zeros((H, W), dtype=np.int32)
    owner_px[strict_px] = owner_s_id[slab[strict_px]]
    nlab = len(order) + 1
    codes = llab[strict_px].astype(np.int64) * nlab + owner_px[strict_px]
    counts = np.bincount(codes, minlength=(nl + 1) * nlab).reshape(nl + 1, nlab)
    loose_major = counts.argmax(axis=1)
    loose_only = loose_px & ~strict_px
    owner_px[loose_only] = loose_major[llab[loose_only]]
    # loose-only components with no strict pixels: assign by their own top-left
    for li in range(1, nl):
        if counts[li].sum() > 0:
            continue
        x, y, w, h, _area = (int(v) for v in lstats[li])
        lbl = pick(x, y, w, h)
        ys, xs = np.where(llab == li)
        owner_px[ys, xs] = label_ids[lbl]

    panels = {}
    total = 0
    for ch in order:
        pid = label_ids[ch]
        ys, xs = np.nonzero(owner_px == pid)
        if not len(ys):
            return None
        npx = int(len(ys))
        total += npx
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        sub = arr[y0:y1, x0:x1].copy()
        own = owner_px[y0:y1, x0:x1]
        sub[(own != pid) & (own > 0)] = 255
        panels[ch] = {"box": (x0, y0, x1, y1), "img": trim_rgb(sub, pad_px=3),
                      "pixels": npx, "score": chosen[ch].get("score")}
    if total <= 0:
        return None
    # every panel must own a meaningful share; otherwise this method failed (e.g. a
    # single embedded bitmap covering the whole figure)
    if any(p["pixels"] < 0.03 * total for p in panels.values()):
        return None
    if max(p["pixels"] for p in panels.values()) > 0.70 * total and len(panels) > 1:
        return None
    return panels


def boxes_match_labels(boxes, chosen):
    if not chosen or not boxes:
        return False
    hits = {i: [] for i in range(len(boxes))}
    for ch, c in chosen.items():
        cx, cy = c["x"] + c["w"] / 2.0, c["y"] + c["h"] / 2.0
        inside = [i for i, (x0, y0, x1, y1) in enumerate(boxes)
                  if x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2]
        if len(inside) != 1:
            return False
        hits[inside[0]].append(ch)
    return all(len(v) == 1 for v in hits.values())


def labels_topleft_ok(entries, chosen, lim=0.45):
    for e in entries:
        if e.get("source") != "label":
            continue
        c = chosen.get(e["id"])
        if not c:
            continue
        x0, y0, x1, y1 = e["box"]
        cx = c["x"] + c["w"] / 2.0
        cy = c["y"] + c["h"] / 2.0
        if not (x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2):
            return False
        px = (cx - x0) / max(1.0, x1 - x0)
        py = (cy - y0) / max(1.0, y1 - y0)
        if px > lim or py > lim:
            return False
    return True


def labels_corner_ok(entries, chosen, lim=0.45):
    """Labels may sit in any corner of their panel (e.g. Scientific Reports uses
    bottom-left inside the axes); used for box-based splits where corners don't
    affect the cut."""
    for e in entries:
        if e.get("source") != "label":
            continue
        c = chosen.get(e["id"])
        if not c:
            continue
        x0, y0, x1, y1 = e["box"]
        cx = c["x"] + c["w"] / 2.0
        cy = c["y"] + c["h"] / 2.0
        if not (x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2):
            return False
        px = (cx - x0) / max(1.0, x1 - x0)
        py = (cy - y0) / max(1.0, y1 - y0)
        near_x = px <= lim or px >= 1.0 - lim
        near_y = py <= lim or py >= 1.0 - lim
        if not (near_x and near_y):
            return False
    return True


def soft_cuts_ok(arr, leaves):
    """Reject soft cuts that slice through a large light-coloured component while
    showing no strong visual seam (e.g. a pale arrow between two real panels)."""
    mask = arr.min(axis=2) < WHITE
    rgb = arr.astype(np.int32)
    boxes = [b for b, _labs in leaves]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            # vertical boundary
            for x in (a[2], b[2]):
                if abs(a[2] - b[0]) <= 2 or abs(b[2] - a[0]) <= 2:
                    xb = a[2] if abs(a[2] - b[0]) <= 2 else b[2]
                    y0, y1 = max(a[1], b[1]), min(a[3], b[3])
                    if y1 - y0 <= 5:
                        continue
                    cross = int((mask[y0:y1, xb - 1] & mask[y0:y1, xb]).sum())
                    if cross > 80:
                        edge = float(np.abs(rgb[y0:y1, xb, :] - rgb[y0:y1, xb - 1, :])
                                     .sum(axis=1).mean())
                        if edge < 30.0:
                            return False
                    break
            # horizontal boundary
            if abs(a[3] - b[1]) <= 2 or abs(b[3] - a[1]) <= 2:
                yb = a[3] if abs(a[3] - b[1]) <= 2 else b[3]
                x0, x1 = max(a[0], b[0]), min(a[2], b[2])
                if x1 - x0 > 5:
                    cross = int((mask[yb - 1, x0:x1] & mask[yb, x0:x1]).sum())
                    if cross > 80:
                        edge = float(np.abs(rgb[yb, x0:x1, :] - rgb[yb - 1, x0:x1, :])
                                     .sum(axis=1).mean())
                        if edge < 30.0:
                            return False
    return True


def detect_panel_entries(arr, fig, dpi, debug=False):
    """Return (entries, method, warnings). Entries: {id, source, score, box, img}."""
    expected = fig.hint if fig.hint and len(fig.hint) > 1 else None
    warnings = []
    entries = []
    method = None
    chosen = {}
    if not expected:
        return entries, method, warnings
    chosen = choose_labels(glyph_candidates(arr, expected), expected)
    if len(chosen) != len(expected):
        missing = [c for c in expected if c not in chosen]
        warnings.append("未全部识别面板字母（缺 %s）" % "".join(missing))
    else:
        leaves = label_partition(arr, list(chosen.values()), debug=debug, soft=False)
        cand = []
        if len(leaves) == len(expected) and all(len(labs) == 1 for _b, labs in leaves):
            for box, labs in leaves:
                cand.append({"id": labs[0]["id"], "source": "label",
                             "score": labs[0].get("score"), "box": box, "img": None})
        if cand and labels_topleft_ok(cand, chosen):
            entries = cand
            method = "labels"
        else:
            warnings.append("按面板字母定位切割未成功（得到 %d 块），改用空白带切分" % len(leaves))
    boxes, _info = segment_panels(arr, dpi=dpi, expected=expected, debug=debug, min_gap_pt=0.5)
    boxes = reading_order_boxes(boxes)
    if not entries and expected and len(boxes) == len(expected) and len(chosen) == len(expected) \
            and boxes_match_labels(boxes, chosen):
        mapping = map_boxes_to_labels(boxes, chosen, expected)
        cand = []
        for pi, box in enumerate(boxes):
            ch = mapping[pi]
            cand.append({"id": ch, "source": "label" if ch in chosen else "order",
                         "score": (chosen.get(ch) or {}).get("score"), "box": box,
                         "img": None})
        if labels_corner_ok(cand, chosen):
            entries = cand
            method = "gutter"
    if not entries and expected and len(chosen) == len(expected):
        leaves = label_partition(arr, list(chosen.values()), debug=debug, soft=True)
        cand = []
        if len(leaves) == len(expected) and all(len(labs) == 1 for _b, labs in leaves):
            for box, labs in leaves:
                cand.append({"id": labs[0]["id"], "source": "label",
                             "score": labs[0].get("score"), "box": box, "img": None})
        if cand and labels_topleft_ok(cand, chosen) and soft_cuts_ok(arr, leaves):
            entries = cand
            method = "labels-soft"
            warnings.append("子面板按标注位置切分（部分边界沿接缝近似，请抽查）")
        elif not entries:
            warnings.append("按标注位置切分未通过校验（%d 块 / 期望 %d），改用其他方式" % (
                len(leaves), len(expected)))
    if not entries and expected and len(chosen) == len(expected):
        comp = component_panels(arr, chosen, debug=debug)
        if comp:
            cand = []
            for ch in sorted(comp):
                cand.append({"id": ch, "source": "label",
                             "score": chosen[ch].get("score"),
                             "box": comp[ch]["box"], "img": comp[ch]["img"]})
            if labels_topleft_ok(cand, chosen):
                entries = cand
                method = "components"
                warnings.append("按内容分量归属切分（面板框可能不规则，已把邻图内容留白）")
    if not entries and expected and len(boxes) > 1:
        # Label detection/validation failed: number the boxes strictly in reading order
        # instead of trusting unvalidated label anchors.
        order_letters = [chr(ord("a") + i) for i in range(len(boxes))]
        for ch, box in zip(order_letters, boxes):
            entries.append({"id": ch, "source": "order", "score": None, "box": box,
                            "img": None})
        method = "gutter-partial"
        warnings.append("自动切线只找到 %d 个子图，图注提到 %d 个面板（字母按阅读顺序排）" % (
            len(boxes), len(expected)))
    elif not entries and expected:
        warnings.append("未找到可靠的面板切分，保留整图")
    return entries, method, warnings


# ------------------------------------------------------------------ trimming
def trim_rgb(arr, pad_px=3, thr=WHITE):
    mask = arr.min(axis=2) < thr
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    if not rows.size:
        return arr
    y0, y1 = max(0, int(rows[0]) - pad_px), min(arr.shape[0], int(rows[-1]) + 1 + pad_px)
    x0, x1 = max(0, int(cols[0]) - pad_px), min(arr.shape[1], int(cols[-1]) + 1 + pad_px)
    return arr[y0:y1, x0:x1]


# ------------------------------------------------------------------ split tree
@dataclass
class SplitNode:
    box: tuple
    gap: int = 0
    axis: str = ""
    left: "SplitNode|None" = None
    right: "SplitNode|None" = None
    leaves: int = 1
    collapsed: bool = False


def _clear_runs(has_ink, min_gap):
    runs = []
    start = None
    for i, v in enumerate(has_ink):
        if not v and start is None:
            start = i
        elif v and start is not None:
            if i - start >= min_gap:
                runs.append((start, i))
            start = None
    if start is not None and len(has_ink) - start >= min_gap:
        runs.append((start, len(has_ink)))
    return runs


def segment_panels(arr, dpi=300, expected=None, debug=False, min_gap_pt=2.0):
    mask = arr.min(axis=2) < WHITE
    h, w = mask.shape
    min_gap_px = max(2, int(round(min_gap_pt / 72.0 * dpi)))

    def trim_box(box):
        x0, y0, x1, y1 = box
        sub = mask[y0:y1, x0:x1]
        rs = np.flatnonzero(sub.any(axis=1))
        cs = np.flatnonzero(sub.any(axis=0))
        if not rs.size:
            return None
        return (x0 + int(cs[0]), y0 + int(rs[0]), x0 + int(cs[-1]) + 1, y0 + int(rs[-1]) + 1)

    def ink_count(box):
        x0, y0, x1, y1 = box
        return int(mask[y0:y1, x0:x1].sum())

    def substantive(side, parent, axis):
        px0, py0, px1, py1 = parent
        sx0, sy0, sx1, sy1 = side
        pw, ph = px1 - px0, py1 - py0
        sw, sh = sx1 - sx0, sy1 - sy0
        if sw * sh < 0.08 * pw * ph:
            return False
        if ink_count(side) < 0.04 * ink_count(parent):
            return False
        if axis == "v" and sw < 0.18 * pw:
            return False
        if axis == "h" and sh < 0.18 * ph:
            return False
        if sw < 0.18 * pw or sh < 0.08 * ph:
            return False
        return True

    def build(box):
        box = trim_box(box)
        if box is None:
            return None
        x0, y0, x1, y1 = box
        bw, bh = x1 - x0, y1 - y0
        if bw < 30 or bh < 30:
            return SplitNode(box=box)
        sub = mask[y0:y1, x0:x1]
        hruns = _clear_runs(sub.any(axis=1), min_gap_px)
        vruns = _clear_runs(sub.any(axis=0), min_gap_px)
        cands = []
        for (a, b) in hruns:
            cut = (a + b) // 2
            ta, tb = trim_box((x0, y0, x1, y0 + cut)), trim_box((x0, y0 + cut, x1, y1))
            if ta and tb and (tb[1] - ta[3]) > 0:
                if substantive(ta, box, "h") and substantive(tb, box, "h"):
                    cands.append((b - a, "h", cut, ta, tb))
        for (a, b) in vruns:
            cut = (a + b) // 2
            tl, tr = trim_box((x0, y0, x0 + cut, y1)), trim_box((x0 + cut, y0, x1, y1))
            if tl and tr:
                if substantive(tl, box, "v") and substantive(tr, box, "v"):
                    cands.append((b - a, "v", cut, tl, tr))
        if not cands:
            return SplitNode(box=box)
        cands.sort(key=lambda c: (-c[0], 0 if c[1] == "h" else 1))
        wid, kind, _cut, p1, p2 = cands[0]
        ln, rn = build(p1), build(p2)
        return SplitNode(box=box, gap=wid, axis=kind, left=ln, right=rn,
                         leaves=ln.leaves + rn.leaves)

    root = build((0, 0, w, h))
    if root is None:
        return [], None
    target = None
    if expected and len(expected) > 1:
        target = len(expected)
    total = root.leaves
    if target and total > target:
        nodes = []
        def walk(n):
            if n.left is not None:
                nodes.append(n)
                walk(n.left)
                walk(n.right)
        walk(root)
        nodes.sort(key=lambda n: n.gap)
        hidden = set()
        for n in nodes:
            if total <= target:
                break
            if id(n) in hidden:
                continue
            reduction = n.leaves - 1
            if total - reduction < target:
                continue
            n.collapsed = True
            total -= reduction
            def hide(x):
                if x.left is not None:
                    hidden.add(id(x))
                    hide(x.left)
                    hide(x.right)
            hide(n.left)
            hide(n.right)
        if debug:
            print("  [debug] leaves %d -> pruned to %d (target %d)" % (root.leaves, total, target),
                  file=sys.stderr)
    out = []
    def collect(n):
        if n.collapsed or n.left is None:
            out.append(n.box)
        else:
            collect(n.left)
            collect(n.right)
    collect(root)
    return out, {"tree_leaves": root.leaves, "target": target}


def reading_order_boxes(boxes):
    boxes = sorted(boxes, key=lambda b: (b[1], b[0]))
    rows = []
    for b in boxes:
        placed = False
        for row in rows:
            ry0 = min(x[1] for x in row)
            ry1 = max(x[3] for x in row)
            ov = min(ry1, b[3]) - max(ry0, b[1])
            if ov > 0.5 * min(ry1 - ry0, b[3] - b[1]):
                row.append(b)
                placed = True
                break
        if not placed:
            rows.append([b])
    ordered = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda b: b[0]))
    return ordered


# ------------------------------------------------------------------ panel label detection
_FONT_DIRS = [Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/dejavu"),
              Path("/usr/share/fonts/truetype/liberation"),
              Path("/Library/Fonts"), Path("/System/Library/Fonts")]
_FONT_NAMES = ["arialbd.ttf", "arial.ttf", "timesbd.ttf", "times.ttf", "calibrib.ttf",
               "calibrii.ttf", "segoeuib.ttf", "tahomabd.ttf", "verdana.ttf",
               "DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "LiberationSans-Bold.ttf",
               "LiberationSans-Regular.ttf"]
_FONT_CACHE = None
_TEMPLATE_CACHE = {}


def _font_files():
    global _FONT_CACHE
    if _FONT_CACHE is not None:
        return _FONT_CACHE
    seen, out = set(), []
    for d in _FONT_DIRS:
        if not d.exists():
            continue
        for name in _FONT_NAMES:
            p = d / name
            if p.exists() and name.lower() not in seen:
                seen.add(name.lower())
                out.append(p)
        if out:
            break
    _FONT_CACHE = out
    return out


def _blur3(arr):
    pad = np.pad(arr, 1, mode="edge")
    return (pad[:-2, :-2] + pad[:-2, 1:-1] + pad[:-2, 2:] +
            pad[1:-1, :-2] + pad[1:-1, 1:-1] + pad[1:-1, 2:] +
            pad[2:, :-2] + pad[2:, 1:-1] + pad[2:, 2:]) / 9.0


def _norm_patch(binimg, size=32):
    h, w = binimg.shape
    if h == 0 or w == 0:
        return None
    canvas = np.zeros((size, size), np.float32)
    s = (size - 6) / max(h, w)
    nh, nw = max(1, int(round(h * s))), max(1, int(round(w * s)))
    p = cv2.resize(binimg.astype(np.float32), (nw, nh), interpolation=cv2.INTER_AREA)
    y0, x0 = (size - nh) // 2, (size - nw) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = p
    canvas = _blur3(canvas)
    v = canvas.flatten()
    v = v - v.mean()
    nv = np.linalg.norm(v)
    return v / nv if nv else None


def _templates(ch):
    if ch in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[ch]
    vecs = []
    for p in _font_files():
        try:
            f = ImageFont.truetype(str(p), 160)
        except Exception:  # noqa: BLE001
            continue
        im = Image.new("L", (360, 360), 255)
        ImageDraw.Draw(im).text((80, 80), ch, font=f, fill=0)
        a = np.array(im)
        ys, xs = np.where(a < 128)
        if not len(ys):
            continue
        crop = (a[ys.min():ys.max() + 1, xs.min():xs.max() + 1] < 128).astype(np.uint8)
        v = _norm_patch(crop)
        if v is not None:
            vecs.append(v)
    _TEMPLATE_CACHE[ch] = vecs
    return vecs


def _glyph_candidates_polarity(binary, letters, polarity):
    n, _lab, stats, _cen = cv2.connectedComponentsWithStats(binary.astype(np.uint8), connectivity=8)
    H, W = binary.shape
    comps = [(int(stats[i][0]), int(stats[i][1]), int(stats[i][2]),
              int(stats[i][3]), int(stats[i][4])) for i in range(1, n)]

    def bracketed(x, y, w, h):
        left = right = False
        for (jx, jy, jw, jh, jarea) in comps:
            if jh < 0.95 * h or jh > 2.4 * h:
                continue
            ar = jw / float(jh) if jh else 9
            if not (0.18 <= ar <= 0.36):
                continue
            fill = jarea / float(jw * jh) if jw * jh else 0
            if not (0.30 <= fill <= 0.70):
                continue
            if min(y + h, jy + jh) - max(y, jy) < 0.65 * min(h, jh):
                continue
            gap_l = x - (jx + jw)
            gap_r = jx - (x + w)
            if 0 <= gap_l <= max(4, 0.35 * h):
                left = True
            if 0 <= gap_r <= max(4, 0.35 * h):
                right = True
            if left and right:
                return True
        return False

    out = []
    for i, (x, y, w, h, area) in enumerate(comps):
        if h < max(8, round(0.010 * H)) or h > 0.15 * H:
            continue
        if w < 0.2 * h or w > 1.5 * h:
            continue
        fill = area / float(w * h)
        if not (0.10 <= fill <= 0.92):
            continue
        crop = binary[y:y + h, x:x + w].astype(np.uint8)
        vec = _norm_patch(crop)
        if vec is None:
            continue
        scores = {}
        for ch in letters:
            best = -1.0
            for variant in (ch, ch.upper()):
                for tv in _templates(variant):
                    s = float(np.dot(vec, tv))
                    if s > best:
                        best = s
            scores[ch] = best
        out.append({"x": x, "y": y, "w": w, "h": h, "scores": scores,
                    "bracketed": bracketed(x, y, w, h), "polarity": polarity})
    return out


def glyph_candidates(arr, letters):
    """All letter-like connected components (dark-on-light and light-on-dark)."""
    if cv2 is None or not letters:
        return []
    mn = arr.min(axis=2)
    cands = _glyph_candidates_polarity(mn < 190, letters, "dark")
    cands += _glyph_candidates_polarity(arr.max(axis=2) > 215, letters, "light")
    return cands


def choose_labels(cands, letters, min_score=0.80):
    """Pick one component per expected letter using template score, glyph size and
    panel-lattice alignment (rows/columns). Coordinate ascent over top candidates."""
    if not cands or not letters:
        return {}
    bracketed_letters = set()
    for ch in letters:
        best_b = max((c["scores"].get(ch, -1) for c in cands if c.get("bracketed")), default=-1)
        if best_b >= 0.80:
            bracketed_letters.add(ch)
    bracketed_mode = len(bracketed_letters) == len(letters)

    pools, base_map = {}, {}
    for ch in letters:
        items = []
        for ci, c in enumerate(cands):
            if bracketed_mode and not c.get("bracketed"):
                continue
            corr = c["scores"].get(ch, -1.0)
            if corr >= min_score:
                base = corr + 0.002 * c["h"]
                items.append((ci, base, corr))
                base_map[(ch, ci)] = base
        items.sort(key=lambda t: t[1], reverse=True)
        pools[ch] = items[:8]
        if not pools[ch]:
            return {}

    def lattice_bonus(assign):
        items = [(ch, cands[ci]) for ch, ci in assign.items()]
        if len(items) < 2:
            return 0.0
        med_h = sorted(c["h"] for _ch, c in items)[len(items) // 2]
        tol = max(8.0, 0.45 * med_h)
        bonus = 0.0
        for axis in ("y", "x"):
            vals = sorted((c["y"] + c["h"] / 2.0 if axis == "y" else c["x"] + c["w"] / 2.0)
                          for _ch, c in items)
            groups = []
            for v in vals:
                if groups and v - groups[-1][-1] <= tol:
                    groups[-1].append(v)
                else:
                    groups.append([v])
            for g in groups:
                if len(g) >= 2:
                    bonus += 0.05 * min(len(g) - 1, 2)
        return bonus

    def total(assign):
        return (sum(base_map[(ch, ci)] for ch, ci in assign.items())
                + lattice_bonus(assign))

    assign = {}
    used = set()
    for ch in letters:
        for ci, _b, _c in pools[ch]:
            if ci not in used:
                assign[ch] = ci
                used.add(ci)
                break
    if len(assign) != len(letters):
        return {}
    best_score = total(assign)
    for _round in range(4):
        improved = False
        for ch in letters:
            others = {c for k, c in assign.items() if k != ch}
            best_ci = assign[ch]
            for ci, _b, _c in pools[ch]:
                if ci in others:
                    continue
                trial = dict(assign)
                trial[ch] = ci
                sc = total(trial)
                if sc > best_score + 1e-9:
                    best_score = sc
                    best_ci = ci
                    improved = True
            assign[ch] = best_ci
        if not improved:
            break
    out = {}
    for ch, ci in assign.items():
        c = dict(cands[ci])
        c["id"] = ch
        c["score"] = round(c["scores"].get(ch, 0.0), 3)
        out[ch] = c
    return out


def map_boxes_to_labels(boxes, chosen, letters):
    """Map detected label anchors to boxes (containment); fill gaps in reading order."""
    res = {}
    leftover = []
    items = sorted(chosen.items(), key=lambda kv: (kv[1].get("score") or 0), reverse=True)
    for ch, c in items:
        cx, cy = c["x"] + c["w"] / 2.0, c["y"] + c["h"] / 2.0
        hits = [pi for pi, (x0, y0, x1, y1) in enumerate(boxes)
                if x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2]
        if len(hits) == 1 and hits[0] not in res:
            res[hits[0]] = ch
        else:
            leftover.append(ch)
    used = set(res.values())
    remaining = [c for c in letters if c not in used]
    for pi in range(len(boxes)):
        if pi in res:
            continue
        if remaining:
            res[pi] = remaining.pop(0)
        elif leftover:
            res[pi] = leftover.pop(0)
        else:
            res[pi] = "p%d" % (pi + 1)
    return res


# ------------------------------------------------------------------ label-guided split
def label_partition(arr, labels, debug=False, soft=False):
    """Split a figure into one region per detected panel label (labels are top-left anchors).

    Strict mode only uses boundaries no ink component crosses. Soft mode additionally
    accepts boundaries safe at lower ink thresholds and, as a last resort, the strongest
    color/contrast seam (used when panels inside one bitmap touch each other).
    """
    mask = arr.min(axis=2) < WHITE
    H, W = mask.shape
    thresholds = [250] if not soft else [250, 200, 160]

    def trim(box):
        x0, y0, x1, y1 = box
        ys = np.flatnonzero(mask[y0:y1, x0:x1].any(axis=1))
        xs = np.flatnonzero(mask[y0:y1, x0:x1].any(axis=0))
        if not ys.size:
            return box
        return (x0 + int(xs[0]), y0 + int(ys[0]), x0 + int(xs[-1]) + 1, y0 + int(ys[-1]) + 1)

    def component_safe(sub, thr):
        ncomp, _lab, stats, _cen = cv2.connectedComponentsWithStats(
            (sub < thr).astype(np.uint8), connectivity=8)
        h, w = sub.shape
        dv = np.zeros(w + 1, dtype=np.int32)
        dh = np.zeros(h + 1, dtype=np.int32)
        for i in range(1, ncomp):
            x, y, ww, hh, _area = (int(v) for v in stats[i])
            if ww > 1:
                dv[x + 1] += 1
                dv[x + ww] -= 1
            if hh > 1:
                dh[y + 1] += 1
                dh[y + hh] -= 1
        return np.cumsum(dv), np.cumsum(dh)

    def best_split(region, labs):
        rx0, ry0, rx1, ry1 = region
        sub_gray = arr[ry0:ry1, rx0:rx1].min(axis=2)
        if sub_gray.size == 0 or cv2 is None:
            return None
        h, w = sub_gray.shape
        scan_v = max(12, int(0.05 * w))
        scan_h = max(12, int(0.05 * h))
        safe_cache = {}
        for thr in thresholds:
            safe_cache[thr] = component_safe(sub_gray, thr)
        sub_rgb = arr[ry0:ry1, rx0:rx1].astype(np.int32)
        edge_v = np.abs(sub_rgb[:, 1:, :] - sub_rgb[:, :-1, :]).sum(axis=2).mean(axis=0)
        edge_h = np.abs(sub_rgb[1:, :, :] - sub_rgb[:-1, :, :]).sum(axis=2).mean(axis=1)
        cands = []

        def scan_axis(axis, order_groups, lo, hi, limit):
            # order_groups: list of (k, group1, group2)
            for k, g1, g2 in order_groups:
                if axis == "v":
                    c_min = max(d["x"] + d["w"] for d in g1) + 1
                    c_max = min(d["x"] for d in g2)
                    c_min = max(c_min, rx0 + 1, c_max - limit)
                    c_max = min(c_max, rx1)
                    if c_max < c_min:
                        continue
                    for rank, thr in enumerate(thresholds):
                        sv, _sh = safe_cache[thr]
                        cut = None
                        for c in range(c_max, c_min - 1, -1):
                            if sv[c - rx0] == 0:
                                cut = c
                                break
                        if cut is not None:
                            cands.append({"axis": "v", "cut": cut, "groups": (g1, g2),
                                          "dist": c_max - cut, "quality": (0, rank),
                                          "forced": False})
                            break
                    else:
                        if not soft:
                            continue
                        vals = [(float(edge_v[c - rx0 - 1]), c) for c in range(c_min, c_max + 1)]
                        if not vals:
                            continue
                        peak = max(v for v, _c in vals)
                        med = float(np.median([v for v, _c in vals]))
                        if peak < max(15.0, 1.5 * med):
                            continue
                        # strongest vertical edge inside the feasible band; tie -> nearest label
                        best_c = max(vals, key=lambda t: (t[0], t[1]))[1]
                        cands.append({"axis": "v", "cut": best_c, "groups": (g1, g2),
                                      "dist": c_max - best_c, "quality": (1, 0),
                                      "forced": True})
                else:
                    r_min = max(d["y"] + d["h"] for d in g1) + 1
                    r_max = min(d["y"] for d in g2)
                    r_min = max(r_min, ry0 + 1, r_max - limit)
                    r_max = min(r_max, ry1)
                    if r_max < r_min:
                        continue
                    for rank, thr in enumerate(thresholds):
                        _sv, sh = safe_cache[thr]
                        cut = None
                        for r in range(r_max, r_min - 1, -1):
                            if sh[r - ry0] == 0:
                                cut = r
                                break
                        if cut is not None:
                            cands.append({"axis": "h", "cut": cut, "groups": (g1, g2),
                                          "dist": r_max - cut, "quality": (0, rank),
                                          "forced": False})
                            break
                    else:
                        if not soft:
                            continue
                        vals = [(float(edge_h[r - ry0 - 1]), r) for r in range(r_min, r_max + 1)]
                        if not vals:
                            continue
                        peak = max(v for v, _r in vals)
                        med = float(np.median([v for v, _r in vals]))
                        if peak < max(15.0, 1.5 * med):
                            continue
                        best_r = max(vals, key=lambda t: (t[0], t[1]))[1]
                        cands.append({"axis": "h", "cut": best_r, "groups": (g1, g2),
                                      "dist": r_max - best_r, "quality": (1, 0),
                                      "forced": True})

        order = sorted(labs, key=lambda d: d["x"] + d["w"] / 2.0)
        scan_axis("v", [(k, order[:k], order[k:]) for k in range(1, len(order))],
                  rx0, rx1, scan_v)
        order = sorted(labs, key=lambda d: d["y"] + d["h"] / 2.0)
        scan_axis("h", [(k, order[:k], order[k:]) for k in range(1, len(order))],
                  ry0, ry1, scan_h)
        if not cands:
            return None
        cands.sort(key=lambda c: (c["quality"], c["dist"]))
        if debug:
            for c in cands[:4]:
                print("  [debug] cand %s cut=%d dist=%d q=%s forced=%s" % (
                    c["axis"], c["cut"], c["dist"], c["quality"], c["forced"]),
                    file=sys.stderr)
        return cands[0]

    leaves = []

    def rec(region, labs):
        region = trim(region)
        if len(labs) <= 1:
            leaves.append((region, labs))
            return
        s = best_split(region, labs)
        if s is None:
            if debug:
                print("  [debug] cannot split region %s labels=%s" % (
                    region, [d["id"] for d in labs]), file=sys.stderr)
            leaves.append((region, labs))
            return
        axis, cut = s["axis"], s["cut"]
        g1, g2 = s["groups"]
        if axis == "v":
            r1 = (region[0], region[1], cut, region[3])
            r2 = (cut, region[1], region[2], region[3])
        else:
            r1 = (region[0], region[1], region[2], cut)
            r2 = (region[0], cut, region[2], region[3])
        if debug:
            print("  [debug] split %s axis=%s cut=%d forced=%s -> %s | %s" % (
                region, axis, cut, s["forced"], [d["id"] for d in g1], [d["id"] for d in g2]),
                file=sys.stderr)
        rec(r1, g1)
        rec(r2, g2)

    rec((0, 0, W, H), list(labels))
    return leaves


# ------------------------------------------------------------------ half crop
def half_crop(arr, side, dpi, min_gap_pt=1.0):
    mask = arr.min(axis=2) < WHITE
    h, w = mask.shape
    min_gap = max(3, int(round(min_gap_pt / 72.0 * dpi)))
    if side in ("left", "right"):
        runs = _clear_runs(mask.any(axis=0), min_gap)
        mid = w / 2.0
        candidates = [r for r in runs if 0.15 * w <= (r[0] + r[1]) / 2.0 <= 0.85 * w]
        if not candidates:
            return None
        run = min(candidates, key=lambda r: (abs((r[0] + r[1]) / 2.0 - mid), -(r[1] - r[0])))
        cut = (run[0] + run[1]) // 2
        part = arr[:, :cut] if side == "left" else arr[:, cut:]
        frac = cut / w
    else:
        runs = _clear_runs(mask.any(axis=1), min_gap)
        mid = h / 2.0
        candidates = [r for r in runs if 0.15 * h <= (r[0] + r[1]) / 2.0 <= 0.85 * h]
        if not candidates:
            return None
        run = min(candidates, key=lambda r: (abs((r[0] + r[1]) / 2.0 - mid), -(r[1] - r[0])))
        cut = (run[0] + run[1]) // 2
        part = arr[:cut, :] if side == "top" else arr[cut:, :]
        frac = cut / h
    return trim_rgb(part, pad_px=max(2, dpi // 100)), frac


# ------------------------------------------------------------------ save
def _pt_bbox_from_px(whole_bbox, arr_shape, box):
    # approximate mapping of pixel box back to PDF points (ignores the trim offset,
    # kept only as informational metadata)
    x0, y0, x1, y1 = box
    H, W = arr_shape[:2]
    sx = whole_bbox.width / W
    sy = whole_bbox.height / H
    return [round(whole_bbox.x0 + x0 * sx, 2), round(whole_bbox.y0 + y0 * sy, 2),
            round(whole_bbox.x0 + x1 * sx, 2), round(whole_bbox.y0 + y1 * sy, 2)]


def save_figure(page, fig: Figure, outdir: Path, dpi: int, mode: str, panel: str,
                half: str, want_panels: bool, caption_image: bool, debug=False):
    outdir.mkdir(parents=True, exist_ok=True)
    clip = (fig.bbox + (-1.0, -1.0, 1.0, 1.0)) & page.rect
    arr = render_rgb(page, clip, dpi)
    arr = trim_rgb(arr, pad_px=max(2, dpi // 100))
    H, W = arr.shape[:2]
    tag = fig.label.replace(".", "").replace(" ", "_")
    stem = "p%03d_%s" % (fig.page_no, tag)
    warnings = []

    def save(arr_part, name):
        p = outdir / name
        Image.fromarray(arr_part).save(p)
        return {"path": str(p), "width": int(arr_part.shape[1]), "height": int(arr_part.shape[0])}

    meta = {
        "pdf": str(page.parent.name if False else ""),
        "page": fig.page_no,
        "figure": fig.label,
        "caption": fig.caption,
        "caption_bbox_pt": [round(v, 2) for v in fig.caption_rect],
        "figure_bbox_pt": [round(v, 2) for v in fig.bbox],
        "dpi": dpi,
        "panel_count_expected": len(fig.hint) if fig.hint else None,
        "panels": [],
        "warnings": warnings,
    }
    whole_img = None
    if mode in ("auto", "whole", "panels", "panel", "half"):
        if mode != "panels" and mode != "panel" and mode != "half":
            whole_img = save(arr, stem + "_whole.png")
            meta["image"] = whole_img
    if caption_image:
        cap_clip = (fig.caption_rect + (-1.0, -1.0, 1.0, 1.0)) & page.rect
        cap_arr = render_rgb(page, cap_clip, dpi)
        cap_arr = trim_rgb(cap_arr, pad_px=2)
        meta["caption_image"] = save(cap_arr, stem + "_caption.png")

    entries, split_method, pwarn = [], None, []
    if mode in ("auto", "panels", "panel") or want_panels:
        entries, split_method, pwarn = detect_panel_entries(arr, fig, dpi, debug=debug)
        warnings.extend(pwarn)
        if split_method:
            meta["split_method"] = split_method

    if mode == "half":
        if half not in ("left", "right", "top", "bottom"):
            warnings.append("--half 需要 left/right/top/bottom")
        else:
            res = half_crop(arr, half, dpi)
            if res is None:
                warnings.append("找不到不切断内容的安全切线，未裁切")
            else:
                part, frac = res
                meta["half"] = {"side": half, "cut_fraction": round(frac, 3),
                                "image": save(part, "%s_half_%s.png" % (stem, half))}
                meta["half"]["safe_cut"] = True

    if mode == "panel":
        avail = sorted(e["id"] for e in entries)
        selected = [e for e in entries if e["id"] == panel]
        if not selected:
            warnings.append("未找到面板 %r（可选：%s）" % (panel, ", ".join(avail) or "无"))
        entries = selected
    meta["panel_count"] = len(entries)

    if mode in ("auto", "panels", "panel"):
        for e in sorted(entries, key=lambda x: (len(x["id"]), x["id"])):
            if e.get("img") is not None:
                sub = e["img"]
            else:
                x0, y0, x1, y1 = e["box"]
                sub = trim_rgb(arr[y0:y1, x0:x1], pad_px=max(2, dpi // 100))
            p = save(sub, "%s_panel_%s.png" % (stem, e["id"]))
            box = e["box"]
            meta["panels"].append({
                "id": e["id"], "label_source": e.get("source"),
                "label_score": e.get("score"),
                "image": p,
                "bbox_px": [int(v) for v in box],
                "bbox_pt": _pt_bbox_from_px(fig.bbox, arr.shape, box),
            })
    return meta


# ------------------------------------------------------------------ main
def parse_pages(spec, n_pages):
    if not spec:
        return list(range(1, n_pages + 1))
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return [p for p in out if 1 <= p <= n_pages]


def norm_fig_filter(s):
    if not s:
        return None
    m = re.search(r"([A-Za-z]+)?\s*\.?\s*([0-9]+(?:\.[0-9]+)?)", s)
    if not m:
        return s.strip().lower()
    return m.group(2)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="从 PDF 裁出图与图注，自动拆组图/安全半裁")
    ap.add_argument("pdf")
    ap.add_argument("--pages", default="", help="1 基页码，逗号分隔，如 3,5-6")
    ap.add_argument("--figure", default="", help="按图号过滤，如 3 / Fig. 3")
    ap.add_argument("--mode", choices=("auto", "whole", "panels", "panel", "half"),
                    default="auto")
    ap.add_argument("--panel", default="", help="mode=panel 时要的小图（按图内印刷字母）")
    ap.add_argument("--half", default="", choices=("", "left", "right", "top", "bottom"),
                    help="mode=half 时取哪一半（切线自动吸附到不切断内容的安全空白带）")
    ap.add_argument("--out", default="figcrop_out")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--no-caption-image", action="store_true")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)
    if args.mode == "panel" and not args.panel:
        ap.error("--mode panel 需要 --panel a|b|...")
    if args.mode == "half" and not args.half:
        ap.error("--mode half 需要 --half left|right|top|bottom")

    doc = pymupdf.open(args.pdf)
    pages = parse_pages(args.pages, len(doc))
    flt = norm_fig_filter(args.figure)
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    all_meta = []
    for pno in pages:
        page = doc[pno - 1]
        figs = find_figures(page, pno)
        for fig in figs:
            if flt:
                num = re.sub(r"^[A-Za-z]+\.?\s*", "", fig.label).strip().lower()
                if flt != num:
                    continue
            meta = save_figure(page, fig, outdir, args.dpi, args.mode, args.panel,
                               args.half, args.mode in ("auto", "panels", "panel"),
                               not args.no_caption_image, args.debug)
            meta["pdf"] = str(Path(args.pdf))
            all_meta.append(meta)
            print("p%d %s [%s] hint=%s panels=%d%s" % (
                pno, fig.label, fig.direction,
                "".join(fig.hint) if fig.hint else "-", len(meta.get("panels", [])),
                (" warnings=" + "; ".join(meta["warnings"])) if meta["warnings"] else ""))
    (outdir / "manifest.json").write_text(
        json.dumps(all_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("figures: %d -> %s" % (len(all_meta), outdir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
