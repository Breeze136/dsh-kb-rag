#!/usr/bin/env python3
"""kb-rag MCP 终端渲染层（纯标准库：不引 rich / colorama / wcwidth）。

为什么要有这一层
----------------
MCP 的交付面只有「一段文本」。`kb_search` / `kb_rag` 现有的 markdown 输出是给富渲染
宿主看的（DSH 网页卡片、支持 markdown 的聊天窗）。Codex 这类 TUI / 桌面 app 宿主
没有 markdown 渲染器：长标题、引用链接、`> ` 片段会挤成一片，`[n]` 与 evidence 的
对应关系很难扫读。这一层把**同一份结构化结果**画成终端卡片——框线、分数条、按显示
宽度折行——语义与 docs/OUTPUT-FORMAT.md 保持一致：

  · `[n]` 恒等于 evidence / results 的 1 基下标（与 markdown 一致，不能另起编号）；
  · `❝ 原句` 是唯一可以逐字引用的数字来源，`⚠ 数值分歧` 必须印在来源列表**之前**；
  · 答案正文（如果有）逐字保留，不改写模型文本——这里只换排版，不做内容判断。

三条实现约束（都是被真实故障/终端行为推出来的，改之前先读）
------------------------------------------------------------
1. **折行按「显示宽度」算，不按字符数。** `unicodedata.east_asian_width` 为 W/F 的
   字符占 2 列。按 ``len()`` 折行时中文行会比 ASCII 行宽一倍，右边框立刻锯齿；而按
   列宽折行时若把一个宽字符判给行尾，终端会把它折到下一行、把整张卡片顶歪——所以
   宽字符永远整字符换行，绝不切半（``wrap_width`` 里的 unit 切分就是干这件事）。
2. **cp936 控制台必须降级 ASCII 框线。** Windows 默认控制台编码是 cp936，
   ``print("─")`` 直接抛 UnicodeEncodeError；而渲染故障不能让一次检索调用整体失败，
   所以 ``detect()`` 先探流编码，编不出来就换 ``+-|``（``detect().unicode`` 为 False）。
3. **所有 render_* 都吞异常。** MCP 工具返回字符串：画得难看只是难看，抛异常才是事故。
   每个 render_* 外层兜一层，兜底退化为 JSON / ``str()``。

对外只暴露五个渲染入口 + 两个环境探测：``detect`` / ``resolve_format``。
"""
from __future__ import annotations

import json
import locale
import os
import re
import sys
import unicodedata

#: 默认卡片宽度（契约值）。KB_MCP_WIDTH 超出 [40, 200] 时钳制：40 以下是内容挤成竖条，
#: 200 以上是终端自己会折行、把边框折歪，两头都不比默认更好。
DEFAULT_WIDTH = 100
MIN_WIDTH = 40
MAX_WIDTH = 200

#: format 取值（与 agents/README.md §4 渲染契约一致）。
FORMATS = ("auto", "markdown", "terminal", "json")

#: 分数条格数。8 格是「一眼能比出高低、又不至于占满一行」的折中。
BAR_CELLS = 8

# ------------------------------------------------------------------ 显示宽度


#: 这些码位在终端里不占列（零宽连接符 / BOM），混进宽度计算会让右侧留白错位。
_ZERO_WIDTH = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"}


def char_width(ch):
    """单个字符的终端显示列数：东亚宽字符 2 列，组合符/零宽字符 0 列，其余 1 列。

    歧义宽度（east_asian_width == 'A'）按 1 列算：主流终端（Windows Terminal /
    xterm / iTerm）默认都不把歧义字符当双宽，按 1 列算最多右边差一空格，按 2 列算
    则会整行错位。
    """
    if not ch:
        return 0
    if ch in _ZERO_WIDTH:
        return 0
    o = ord(ch)
    if o < 32 or o == 0x7f:                 # 控制字符：终端里不可见（按理早该被清掉）
        return 0
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(text):
    """字符串的**可见**显示列数（中文按 2 列；ANSI 转义序列按 0 列）。

    减去 ANSI 是必要的：上色发生在折行之后（先排版再上色，色码才不会把宽度算歪），
    但调用方/测试仍可能拿到带色的一行来量宽度——那时 ``len()`` 和「可见宽度」差着
    十几个字节，量出来的数字毫无意义。
    """
    s = str(text if text is not None else "")
    if "\x1b" in s:
        s = _ANSI_RE.sub("", s)
    return sum(char_width(ch) for ch in s)


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def truncate_width(text, limit, ellipsis="…"):
    """按显示宽度截断，超宽时以 ellipsis 收尾（ellipsis 自身宽度也算在 limit 内）。"""
    text = str(text or "")
    if limit <= 0:
        return ""
    if display_width(text) <= limit:
        return text
    if display_width(ellipsis) >= limit:
        return ellipsis[:limit]
    budget = limit - display_width(ellipsis)
    out, used = [], 0
    for ch in text:
        w = char_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out) + ellipsis


#: 不能出现在行首的标点（中文禁则）。出现时把标点粘到前一个折行单位上——
#: 折行点落在「，」之前会让整段读起来像两句话，宽字符卡片里尤其明显。
_NO_LINE_START = set("，。、；：？！）】》」』〉·…％‰,.;:?!)]}%")


def _units(text):
    """把文本切成折行单位：Latin 词整词、宽字符单字、空白单列。

    为什么不能让「词」里混进宽字符：英文专名后面常直接跟中文（`Copper衬底`），
    整词不切会把 12 列当成 6 列；而全按单字切又会让英文长词被切碎（`graphene`
    断成 `graph/ene`）。所以按字符宽度分类切：宽字符自成单位，1 列字符聚成词。
    末尾再按禁则把「不能起行的标点」粘到前一个单位上（见 ``_NO_LINE_START``）。
    """
    out, buf = [], ""
    for ch in text:
        if ch.isspace():
            if buf:
                out.append(buf)
                buf = ""
            out.append(" ")
        elif ch in _NO_LINE_START and out and out[-1] != " ":
            # 标点跟着前一个单位走：这样折行永远断在标点之后，不会出现行首「，」。
            if buf:
                out.append(buf)
                buf = ""
            out[-1] += ch
        elif char_width(ch) >= 2:
            if buf:
                out.append(buf)
                buf = ""
            out.append(ch)
        else:
            buf += ch
    if buf:
        out.append(buf)
    return out


def wrap_width(text, width, initial="", subsequent=""):
    """按显示宽度折行，返回行列表（每行已含前缀，宽度 ≤ width）。

    ``initial`` 用于首行（如 ``"│ "`` 之后的内容缩进），``subsequent`` 用于续行。
    折行优先在空白处断（英文可读性），中文没有空格就按字符断——但绝不把一个宽字符
    拆到两行，那会让终端二次折行、边框错位。
    """
    width = int(width or 0)
    text = str(text or "")
    if width <= 0:
        return [initial + text]
    units = _units(text)
    lines = []
    cur, cur_w = initial, display_width(initial)
    base_w = cur_w                                   # 空行判定用：只有前缀就还算空行
    pending_space = False

    def _close(line):
        lines.append(line.rstrip())

    for unit in units:
        if unit == " ":
            if cur_w > base_w:                       # 行首不留空格
                pending_space = True
            continue
        uw = display_width(unit)
        extra = 1 if pending_space else 0
        if cur_w + uw + extra > width and cur_w > base_w:
            _close(cur)
            cur, cur_w, base_w = subsequent, display_width(subsequent), display_width(subsequent)
            pending_space = False
            extra = 0
        if uw > width - cur_w:
            # 单个单位比剩余空间还宽（超长 DOI / 无空格长串）：按字符硬切，
            # 依旧整字符入行，不切半个宽字符。
            for ch in unit:
                cw = char_width(ch)
                if cur_w + cw > width and cur_w > base_w:
                    _close(cur)
                    cur, cur_w = subsequent, display_width(subsequent)
                    base_w = cur_w
                cur += ch
                cur_w += cw
            pending_space = False
            continue
        if pending_space:
            cur += " "
            cur_w += 1
            pending_space = False
        cur += unit
        cur_w += uw
    if cur_w > base_w or not lines:
        _close(cur)
    return lines


# ------------------------------------------------------------------ 环境探测


def _env_int(raw, default):
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _isatty(stream):
    try:
        return bool(stream.isatty())
    except Exception:                                              # noqa: BLE001
        return False


def _stream_encoding(stream):
    """流编码：优先流自身，其次 locale 默认（Windows 控制台通常是 cp936）。"""
    enc = getattr(stream, "encoding", None)
    if enc:
        return str(enc)
    try:
        return locale.getpreferredencoding(False) or "utf-8"
    except Exception:                                              # noqa: BLE001
        return "utf-8"


def _encoding_can_draw_box(enc):
    """编码能不能表示框线/分数条字符？编不出来就只能走 ASCII，否则 print 会抛异常。

    实测（Windows 简体中文）：cp936/GBK 能编出 ``─│┌┐└┘├┤`` 甚至 ``█``，但**编不出**
    ``░``（U+2591）；cp437 连 ``─`` 都没有。这里按「整张卡片的字符集必须全部可编码」
    判定，而不是逐字符替换：半张卡片缺格、条长不再可比，比整卡 ASCII 更难读。
    """
    probe = "─│┌┐└┘├┤█░·⚠❝↳…"
    try:
        probe.encode(enc or "utf-8")
    except (LookupError, UnicodeEncodeError):
        return False
    return True


class RenderOptions(object):
    """一次渲染的环境快照：是否上色、卡片总宽度、是否允许 Unicode 框线。"""

    __slots__ = ("color", "width", "unicode", "encoding")

    def __init__(self, color, width, unicode_, encoding="utf-8"):
        self.color = bool(color)
        self.width = int(width)
        self.unicode = bool(unicode_)
        self.encoding = encoding

    def __repr__(self):
        return "RenderOptions(color=%r, width=%r, unicode=%r)" % (
            self.color, self.width, self.unicode)

    def __eq__(self, other):
        return (isinstance(other, RenderOptions)
                and (self.color, self.width, self.unicode)
                == (other.color, other.width, other.unicode))


def detect(width=None, env=None, stream=None):
    """探测本次渲染的选项。

    顺序：显式 ``width`` 参数 > ``KB_MCP_WIDTH`` > 100，再钳制到 [40, 200]；
    ``KB_MCP_COLOR`` 显式给 0/1 时压过 isatty（宿主可以强制关色）；
    Unicode 框线由流编码决定，编不出来一律降级 ASCII。

    附加一个契约外的逃生口 ``KB_MCP_UNICODE=0|1``：Windows 上进程 locale 是 cp936，
    但 MCP stdio 传输本身是 UTF-8，宿主终端也能画框线——这时设 1 就能拿到 Unicode
    卡片，不必改 locale。默认（不设）仍是「按流编码判定」，行为可预测。
    """
    env = os.environ if env is None else env
    stream = sys.stdout if stream is None else stream
    w = _env_int(width if width is not None else env.get("KB_MCP_WIDTH"), DEFAULT_WIDTH)
    w = max(MIN_WIDTH, min(MAX_WIDTH, w))
    flag = str(env.get("KB_MCP_COLOR") or "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        color = False
    elif flag in ("1", "true", "yes", "on"):
        color = True
    else:
        color = _isatty(stream)
    enc = _stream_encoding(stream)
    uni_flag = str(env.get("KB_MCP_UNICODE") or "").strip().lower()
    if uni_flag in ("0", "false", "no", "off"):
        uni = False
    elif uni_flag in ("1", "true", "yes", "on"):
        uni = True
    else:
        uni = _encoding_can_draw_box(enc)
    return RenderOptions(color=color, width=w, unicode_=uni, encoding=enc)


def resolve_format(requested=None, env=None, stream=None):
    """把 ``format`` 参数解析成实际形态（auto 的语义见 agents/README.md §4）。

    · 显式取值优先：markdown / terminal / json 原样返回（非法值按 auto 处理）；
    · auto：先看 ``KB_MCP_FORMAT``（适配器物化 .mcp.json 时写进去的默认值），再看
      TTY——**非 TTY 一律 markdown**，因为管道/日志里塞 ANSI 只会变成乱码。
    """
    env = os.environ if env is None else env
    stream = sys.stdout if stream is None else stream
    val = str(requested or "").strip().lower()
    if val not in FORMATS:
        val = "auto"
    if val != "auto":
        return val
    env_val = str(env.get("KB_MCP_FORMAT") or "").strip().lower()
    if env_val in FORMATS and env_val != "auto":
        return env_val
    opts = detect(env=env, stream=stream)
    return "terminal" if (opts.color and _isatty(stream)) else "markdown"


# ------------------------------------------------------------------ 文案工具

_STYLES = {
    "title": "\x1b[1;36m",      # 标题行：加粗青
    "dim": "\x1b[2m",           # 定位/提示：暗
    "bold": "\x1b[1m",
    "ok": "\x1b[32m",           # 分数条已填充格
    "warn": "\x1b[33m",         # 数值分歧
    "err": "\x1b[31m",
}
_RESET = "\x1b[0m"

_CTRL = {c: " " for c in range(0, 32)}
_CTRL[0x7f] = " "


#: 装饰性字符（不是内容）：ASCII 降级时一起换掉，否则「降级」只换边框、正文里仍夹着
#: cp936 编不出来的 ❝/⚠，print 到控制台照样抛异常。``para`` 的 ASCII 版是空串：
#: ¶（U+00B6）在 cp936/gbk 里编不出来，而「原文段落：」这几个字已经说明是什么。
_GLYPHS = {
    True: {"quote": "❝", "arrow": "↳", "warn": "⚠", "ellipsis": "…", "times": "×",
           "para": "¶"},
    False: {"quote": ">", "arrow": "->", "warn": "!", "ellipsis": "...", "times": "x",
            "para": ""},
}


def _glyphs(opts):
    return _GLYPHS[bool(opts.unicode)]


def _plain(text):
    """单行化 + 去控制字符：卡片里换行会把框线撕开，制表符会把列宽算错。"""
    return " ".join(str(text if text is not None else "").translate(_CTRL).split())


def _paint(opts, style, text):
    if not opts.color or style not in _STYLES:
        return text
    return _STYLES[style] + text + _RESET


def _authors_short(authors, n=3):
    if not authors:
        return ""
    parts = [p.strip() for p in str(authors).split(";") if p.strip()]
    return "; ".join(parts[:n])


def _fmt_num(value):
    """分数统一两位（0.82 / 4.40）：条长可比时数字也要能扫。"""
    try:
        return "%.2f" % float(value)
    except (TypeError, ValueError):
        return _plain(value)


def _score_fraction(score):
    """分数 → 0..1 的条长比例。

    精排分（bge 余弦，通常 0..1）直接用；RRF 融合分没有绝对量纲（0.03 和 4.4 都正常），
    用 x/(x+1) 单调压缩——只为「同一批结果之间条长可比」，不声明任何绝对含义。
    这也解释了为什么 markdown 只在 reranker 存在时才印 score：这里印条长，但比值同样
    只在同一次检索内可比。
    """
    try:
        s = float(score)
    except (TypeError, ValueError):
        return None
    if s != s or s in (float("inf"), float("-inf")):
        return None
    if s <= 0:
        return 0.0
    if s <= 1.0:
        return s
    return s / (s + 1.0)


def _score_bar(score, opts):
    frac = _score_fraction(score)
    if frac is None:
        return None
    filled = max(0, min(BAR_CELLS, int(round(frac * BAR_CELLS))))
    full = "█" if opts.unicode else "#"
    empty = "░" if opts.unicode else "-"
    bar = full * filled + empty * (BAR_CELLS - filled)
    return bar, "%d/%d" % (filled, BAR_CELLS)


# ------------------------------------------------------------------ 画框


_UNICODE_BOX = {"tl": "┌", "tr": "┐", "bl": "└", "br": "┘", "h": "─", "v": "│",
                "lt": "├", "rt": "┤"}
_ASCII_BOX = {"tl": "+", "tr": "+", "bl": "+", "br": "+", "h": "-", "v": "|",
              "lt": "+", "rt": "+"}


class _Box(object):
    """定宽卡片：所有行的显示宽度严格等于 ``width``，边框才会对齐。"""

    def __init__(self, opts):
        self.opts = opts
        self.ch = _UNICODE_BOX if opts.unicode else _ASCII_BOX
        self.width = max(MIN_WIDTH, int(opts.width))
        self.inner = self.width - 4                     # "│ " + 内容 + " │"

    # 边框行 ------------------------------------------------------------
    def top(self, title=""):
        c = self.ch
        if title:
            # 整行宽度必须**恰好**等于 self.width：宽度差 1 就会让右边框在每一行都歪一列，
            # 所以按「角+横+空格+标题+空格+填充+角」= 5 + 标题宽 + 填充 反算填充。
            t = truncate_width(_plain(title), max(0, self.width - 6))
            fill = max(0, self.width - 5 - display_width(t))
            line = c["tl"] + c["h"] + " " + t + " " + c["h"] * fill + c["tr"]
            return _paint(self.opts, "title", line)
        return _paint(self.opts, "dim", c["tl"] + c["h"] * (self.width - 2) + c["tr"])

    def sep(self):
        c = self.ch
        return _paint(self.opts, "dim", c["lt"] + c["h"] * (self.width - 2) + c["rt"])

    def bottom(self):
        c = self.ch
        return _paint(self.opts, "dim", c["bl"] + c["h"] * (self.width - 2) + c["br"])

    # 内容行 ------------------------------------------------------------
    def row(self, content="", style=None):
        """一行内容。``content`` 可以是 str，也可以是 [(text, style), ...] 分段。"""
        segs = content if isinstance(content, list) else [(content, style)]
        plain = "".join(str(s[0]) for s in segs)
        plain = plain.replace("\n", " ")
        width = display_width(plain)
        if width > self.inner:
            # 上游都折过行；走到这里说明是超长不可分单位，硬截断保证边框不歪。
            plain = truncate_width(plain, self.inner)
            segs = [(plain, segs[0][1] if segs else style)]
            width = display_width(plain)
        pad = " " * max(0, self.inner - width)
        body = "".join(_paint(self.opts, s, t) for t, s in segs)
        c = self.ch
        return c["v"] + " " + body + pad + " " + c["v"]

    def wrapped(self, text, style=None, prefix="", subsequent=None, max_rows=None,
                ellipsis=True):
        """折行 + 逐行出框；超过 ``max_rows`` 时最后一行收成 …。

        折行宽度按**含前缀的总宽**给（``wrap_width(..., initial=prefix, subsequent=sub)``），
        不能先按 inner 折行再补前缀——那会二次缩进、字数越折越少。
        """
        text = _plain(text)
        if not text:
            return []
        sub = prefix if subsequent is None else subsequent
        rows = wrap_width(text, self.inner, initial=prefix, subsequent=sub)
        limit = max_rows or 0
        if limit and len(rows) > limit:
            rows = rows[:limit]
            if ellipsis:
                rows[-1] = truncate_width(rows[-1] + _glyphs(self.opts)["ellipsis"], self.inner,
                                          _glyphs(self.opts)["ellipsis"])
        return [self.row(r, style) for r in rows]


class _Plain(object):
    """与 ``_Box`` 同接口但不画边框。

    kb_rag 的上半部分是模型正文（可能带 markdown 表格/代码块），套框会和它打架；
    下半部分是脚注区，用二级分隔线分段更清楚。接口对齐 ``_Box`` 之后，
    ``_meta_row`` / ``_evidence_rows`` / ``_conflict_rows`` 三种格式可以共用一套代码。
    """

    def __init__(self, opts):
        self.opts = opts
        self.inner = max(MIN_WIDTH, int(opts.width))

    def row(self, content="", style=None):
        segs = content if isinstance(content, list) else [(content, style)]
        plain = "".join(str(s[0]) for s in segs).replace("\n", " ")
        if display_width(plain) > self.inner:
            plain = truncate_width(plain, self.inner)
            segs = [(plain, segs[0][1] if segs else style)]
        return "".join(_paint(self.opts, s, t) for t, s in segs)

    def wrapped(self, text, style=None, prefix="", subsequent=None, max_rows=None,
                ellipsis=True):
        text = _plain(text)
        if not text:
            return []
        sub = prefix if subsequent is None else subsequent
        rows = wrap_width(text, self.inner, initial=prefix, subsequent=sub)
        limit = max_rows or 0
        if limit and len(rows) > limit:
            rows = rows[:limit]
            if ellipsis:
                e = _glyphs(self.opts)["ellipsis"]
                rows[-1] = truncate_width(rows[-1] + e, self.inner, e)
        return [_paint(self.opts, style, r) for r in rows]


# ------------------------------------------------------------------ 数据提取


def _as_dict(result):
    if isinstance(result, dict):
        return result
    if isinstance(result, list):
        return {"results": result}
    return {}


def _items(result):
    """证据条目：evidence（kb_rag）优先，其次 results（kb_search），再其次 hits。"""
    d = _as_dict(result)
    for key in ("evidence", "results", "hits"):
        v = d.get(key)
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)]
    if isinstance(result, list):
        return [x for x in result if isinstance(x, dict)]
    return []


def _locator(item):
    """定位串：页码优先（PDF 物理页），无页码退段号，再退章节——与 markdown 同口径。"""
    section = item.get("section")
    page = item.get("page")
    if isinstance(page, list) and len(page) == 2 and all(isinstance(x, int) for x in page):
        a, b = page
        if section:
            return ("§%s · p.%d" % (section, a)) if a == b else ("§%s · p.%d–%d" % (section, a, b))
        return ("p.%d" % a) if a == b else ("p.%d–%d" % (a, b))
    para = item.get("para")
    if isinstance(para, list) and len(para) == 2 and all(isinstance(x, int) for x in para):
        a, b = para
        if section:
            return ("§%s 第 %d 段" % (section, a)) if a == b else \
                   ("§%s 第 %d–%d 段" % (section, a, b))
    return ("§" + str(section)) if section else ""


def _title_line(item, index):
    title = _plain(item.get("title") or item.get("file") or "(无标题)")
    year = item.get("year")
    head = "[%d] %s" % (index, title)
    if year not in (None, "", 0):
        head += " (%s)" % year
    return head


def _conflict_rows(box, result):
    """数值分歧必须印在条目之前：先看到「有两套数」才不会被引导成合并结论。"""
    conflicts = _as_dict(result).get("conflicts")
    if not isinstance(conflicts, list) or not conflicts:
        return []
    g = _glyphs(box.opts)
    rows = [box.row([(g["warn"] + " 数值分歧", "warn"),
                     ("：同单位多来源不一致，回答里必须并列，不得合并成一个数", "dim")])]
    for c in conflicts[:3]:
        if not isinstance(c, dict):
            continue
        unit = _plain(c.get("unit") or "同单位")
        values = [str(v) for v in (c.get("values") or [])]
        sources = [str(x) for x in (c.get("sources") or [])]
        if values and len(sources) == len(values):
            body = " | ".join("%s（%s）" % (v, s) for v, s in zip(values, sources))
        elif values:
            body = " / ".join(values) + (("（" + "、".join(sources) + "）") if sources else "")
        else:
            body = "、".join(sources)
        spread = c.get("spread_pct")
        tail = (" · 相差 %d%%" % round(spread)) if isinstance(spread, (int, float)) else ""
        rows.extend(box.wrapped("- %s：%s%s" % (unit, body, tail), "warn", prefix="  ",
                                max_rows=3))
    return rows


def _neighbor_page(page):
    """相邻块页码是 [起,止]（PDF 物理页）；单页时不要印成 'p.5–5'（与 markdown 同口径）。"""
    if not isinstance(page, list) or not page:
        return ""
    a = page[0]
    if a in (None, ""):
        return ""
    b = page[1] if len(page) > 1 else a
    return ("p.%s" % a) if (b is None or b == a) else ("p.%s–%s" % (a, b))


def _evidence_rows(box, item, opts):
    """单条证据的附加行：原句（+flags）→ 上下文 → 原文段落 → 相邻段 → 定位。

    字段集合与顺序对齐 markdown 面（``engine_client._evidence_lines`` / DSH 的
    evidenceDetailLines）：terminal 只换排版，**不许静默丢字段**。``paragraph`` 与
    ``neighbors`` 是 deep（引擎默认 detail=true）带的两个最贵字段——旧实现整段丢掉，
    还在卡片底部声明「事实集合与 markdown 相同」，等于把 deep 的原文整段/相邻块在
    Codex / Claude Code 的默认形态下吞掉（评审 P2-2）。这里压缩成有限行数，但一段都不省。

    为什么终端也要印原句：只给 snippet 时模型看不到 presumed / expected 这类措辞标记
    （见 docs/OUTPUT-FORMAT.md §9），半句话证据最容易被读成另一个含义。
    """
    rows = []
    quote = item.get("quote")
    snippet = item.get("snippet")
    flags = item.get("flags")
    g = _glyphs(opts)
    flag_txt = ""
    if isinstance(flags, list):
        flag_txt = " ".join(str(f).strip() for f in flags if str(f).strip())
    if isinstance(quote, str) and quote.strip():
        rows.extend(box.wrapped(g["quote"] + " 原句：" + _plain(quote), "bold", prefix="    ",
                                max_rows=4))
        if flag_txt:
            rows.append(box.row("    " + flag_txt, "warn"))
    elif isinstance(snippet, str) and snippet.strip():
        rows.extend(box.wrapped("> " + _plain(snippet), "dim", prefix="    ", max_rows=4))
    # context 不再要求 quote 存在：引擎允许 quote=false + context>0 的组合（切词/渲染两档
    # 参数独立），旧条件会让这种情况下 context 在终端形态里彻底消失而 markdown 照印。
    ctx = item.get("context")
    if isinstance(ctx, str) and ctx.strip() and _plain(ctx) != _plain(quote):
        rows.extend(box.wrapped(g["arrow"] + " 上下文：" + _plain(ctx), "dim", prefix="    ",
                                max_rows=3))
    para = item.get("paragraph")
    if isinstance(para, str) and para.strip():
        # ¶ 在 cp936/gbk 里不可编码（ASCII 降级时 g["para"] 为空串），标签本身已说明是什么。
        label = ((g["para"] + " ") if g.get("para") else "") + "原文段落："
        rows.extend(box.wrapped(label + _plain(para), "dim", prefix="    ", max_rows=6))
    nbrs = item.get("neighbors") if isinstance(item.get("neighbors"), list) else []
    for nb in nbrs[:2]:
        if not isinstance(nb, dict):
            continue
        where = " ".join(x for x in [
            ("§" + str(nb.get("section"))) if nb.get("section") else "",
            _neighbor_page(nb.get("page"))] if x)
        body = _plain(nb.get("text"))
        if not body and not where:
            continue
        seq = nb.get("seq")
        tail = ("（seq=%s）" % seq) if isinstance(seq, int) else ""
        rows.extend(box.wrapped(
            g["arrow"] + " 相邻段：" + ((where + " — ") if where else "") + body + tail,
            "dim", prefix="    ", max_rows=3))
    loc = item.get("locator")
    if isinstance(loc, str) and loc.strip():
        rows.extend(box.wrapped(g["arrow"] + " 定位：" + _plain(loc), "dim", prefix="    ",
                                max_rows=2))
    id_bits = []
    if isinstance(item.get("doc_id"), int):
        id_bits.append("doc_id=%s" % item["doc_id"])
    if isinstance(item.get("seq"), int):
        id_bits.append("seq=%s" % item["seq"])
    if id_bits:
        rows.extend(box.wrapped(g["arrow"] + " 索引：" + " · ".join(id_bits), "dim",
                                prefix="    ", max_rows=1))
    return rows


def _figure_md(f):
    """现成的图片语法：引擎给的 ``md`` 优先；缺失时按 ``url`` / ``path`` 现场重建。

    与 markdown 面 ``render_app._fig_md`` 同口径。终端画不出图，但**这一行是同一份东西**
    ——复制进回复照样显示原图；工具描述与卡片提示都要求「把 md 那一行原样写进回复」，
    所以这一行必须真的出现在卡片里（评审 P1-2）。
    """
    if not isinstance(f, dict):
        return ""
    md = f.get("md")
    if isinstance(md, str) and md.strip():
        return md.strip()
    dest = f.get("url") or f.get("path")
    if not isinstance(dest, str) or not dest.strip():
        return ""
    alt = " ".join(x for x in [
        str(f.get("label") or "").strip(),
        ("p." + str(f["page"])) if f.get("page") not in (None, "") else ""] if x)
    return "![%s](<%s>)" % (alt, dest.strip())


def _figure_rows(box, item, opts):
    """证据条目里的真实插图行：页码/图号/尺寸 + 那一行可直接复制的 md。

    终端画不出图，但**md 那一行是同一份东西**——复制进回复照样显示原图。所以 format=terminal
    的宿主也必须看到它，否则这条通道上「对话贴图」就等于不存在。条数由引擎的 KB_FIG_LIMIT
    （默认 2）决定，这里不二次截断。
    """
    rows = []
    figs = item.get("figures") if isinstance(item.get("figures"), list) else []
    g = _glyphs(opts)
    shown = 0
    for f in figs:
        if not isinstance(f, dict):
            continue
        if shown == 0:
            # 用 wrapped 而不是 row：窄卡（KB_MCP_WIDTH=40）时整句会超宽，row 会直接截成
            # 「真实插图（md 行可直接贴进回复…」——标题截断读不出意思，折行还能读全。
            rows.extend(box.wrapped("真实插图（md 行可直接贴进回复）", "dim",
                                    prefix="    " + g["arrow"] + " ", subsequent="      ",
                                    max_rows=2))
        shown += 1
        rows.append(box.row("    · " + _figure_head(f, opts), "dim"))
        md = _figure_md(f)
        if md:
            rows.extend(box.wrapped(_plain(md), "dim", prefix="      ", max_rows=3))
    return rows


def _meta_row(box, item):
    """标题下方的定位/作者/期刊行（一行，必要时折行）。"""
    parts = []
    loc = _locator(item)
    if loc:
        parts.append(loc)
    authors = _authors_short(item.get("authors"))
    if authors:
        parts.append(authors)
    for key in ("journal", "kind"):
        v = item.get(key)
        if v:
            parts.append(_plain(v))
    doi = item.get("doi")
    if doi:
        parts.append("DOI " + _plain(doi))
    if not parts:
        return []
    return box.wrapped(" · ".join(parts), "dim", prefix="    ")


# ------------------------------------------------------------------ 搜索卡片


def render_search_terminal(result):
    """kb_search 的终端卡片：标题行 + 逐条命中（[n] 标题 / 定位 / 分数条 / 片段）。

    与 markdown 的对应关系：``**知识库来源 Top-N**`` → 标题行；``n. [标题](DOI) — 作者…``
    → ``[n] 标题 (年份)`` + 定位行；``> snippet`` → 缩进片段；尾注升级路径 → 底部提示行。
    """
    opts = detect()
    try:
        return _render_search(result, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _render_search(result, opts):
    d = _as_dict(result)
    items = _items(result)
    depth = _plain(d.get("depth") or "quick")
    box = _Box(opts)
    lines = [box.top("kb_search · %s · 命中 %d 块" % (depth, len(items)))]

    # 与 markdown 同源的元信息（精排/缓存/耗时/严格模式）：只报事实，不重复标题里的 depth
    meta = []
    if d.get("reranker"):
        meta.append("精排 " + str(d["reranker"]).split(" ")[0])
    if d.get("cached") is True:
        meta.append("缓存命中")
    if isinstance(d.get("ms"), (int, float)):
        meta.append("%dms" % d["ms"])
    if d.get("strict") is True:
        meta.append("严格模式")
    if meta:
        lines.append(box.row(" · ".join(meta), "dim"))

    if d.get("ok") is False:
        lines.append(box.sep())
        lines.extend(box.wrapped("检索失败：" + _plain(d.get("error") or "引擎未给出原因"),
                                 "err", prefix=""))
        lines.append(box.bottom())
        return "\n".join(lines)

    lang_note = d.get("lang_note")
    if isinstance(lang_note, str) and lang_note.strip():
        lines.append(box.sep())
        lines.extend(box.wrapped("提示：" + _plain(lang_note), "warn", max_rows=3))

    if not items:
        lines.append(box.sep())
        lines.extend(box.wrapped("未命中任何证据块。先 kb_stats 确认库里有什么，"
                                 "再放宽 filters / 换英文术语串重试。", "dim", max_rows=3))
        lines.append(box.bottom())
        return "\n".join(lines)

    for c_row in _conflict_rows(box, d):
        lines.append(c_row)

    for i, item in enumerate(items, 1):
        lines.append(box.sep())
        lines.extend(box.wrapped(_title_line(item, i), "bold", subsequent="    "))
        lines.extend(_meta_row(box, item))
        score = item.get("score")
        bar = _score_bar(score, opts) if d.get("reranker") else None
        if bar:
            bar_txt, ratio = bar
            lines.append(box.row([("    " + bar_txt, "ok"), ("  " + _fmt_num(score), "dim")]))
        lines.extend(_evidence_rows(box, item, opts))
        lines.extend(_figure_rows(box, item, opts))

    lines.append(box.sep())
    # 尾注给的是「另一档怎么走」而不是固定文案：deep 卡片里再劝用户"用 depth=deep"毫无意义。
    # 这里**不**再写「事实集合与 format=markdown 相同」那种大话：图注坐标、搜索串、参考文献块/
    # 来源说明只由 markdown 面输出，把话说死是假陈述（评审 P2-2）。只声明逐字段核对过的那部分。
    detail = ("本卡片只换排版：原句/上下文/原文段落/相邻段/定位与 format=markdown 相同；"
              "图注坐标、搜索串与参考文献块只在该形态输出。")
    if depth == "quick":
        hint = ("提示：quick 只给单点答案；需要背景、跨文献综合或引文链时用 depth=deep 重查。"
                + detail)
    else:
        hint = "提示：deep 已开精排与引文链；需要单点快答时用 depth=quick。" + detail
    lines.extend(box.wrapped(hint, "dim", max_rows=4))
    lines.append(box.bottom())
    return "\n".join(lines)


# ------------------------------------------------------------------ 问答卡片


def _body_text(result):
    """答案正文：优先 answer / body / text（有就逐字保留），没有返回空串。

    为什么正文**不折行、不套框**：模型文本可能带 markdown 表格、代码块、超长 DOI，
    按列宽重排会把结构和链接一起改坏。这里只负责「证据面」的排版。
    """
    d = _as_dict(result)
    for key in ("answer", "body", "text", "answer_markdown"):
        v = d.get(key)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _rule(title, opts, char="h"):
    """整行分隔线：``── 证据 ──``，右侧补满，宽度与卡片一致。"""
    glyph = ("─" if opts.unicode else "-") if char == "h" else \
            ("·" if opts.unicode else ".")
    width = max(MIN_WIDTH, int(opts.width))
    head = "%s %s " % (glyph * 2, title)
    fill = width - display_width(head) - display_width(glyph * 2)
    line = head + glyph * max(0, fill) + glyph * 2
    if display_width(line) > width:
        line = truncate_width(line, width, "")
    return _paint(opts, "title", line)


def render_rag_terminal(result):
    """kb_rag 的终端形态：答案正文原样 + 证据折叠成脚注区 + 引文/关联二级分区。

    契约要求「答案正文不改写模型文本」：有正文就逐字放最上面；引擎只回证据（MCP 的
    kb_rag 由调用方模型作答）时，给出作答指引与完整证据面——不伪造答案。
    """
    opts = detect()
    try:
        return _render_rag(result, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _render_rag(result, opts):
    d = _as_dict(result)
    items = _items(result)
    depth = _plain(d.get("depth") or "deep")
    plane = _Plain(opts)                      # 正文/脚注区不套框（见 _Plain 的注释）
    g = _glyphs(opts)
    out = [_rule("kb_rag · %s · 证据 %d 块" % (depth, len(items)), opts)]

    if d.get("ok") is False:
        out.append("")
        out.extend(plane.wrapped("检索失败：" + _plain(d.get("error") or "引擎未给出原因"),
                                 "err", max_rows=3))
        return "\n".join(out)

    body = _body_text(d)
    if body:
        out.append("")
        out.append(body.rstrip("\n"))
    else:
        guidance = d.get("guidance")
        if isinstance(guidance, str) and guidance.strip():
            out.append("")
            out.append(_rule("作答指引（本卡片不含答案正文，答案由调用方模型生成）", opts, "d"))
            out.extend(plane.wrapped(guidance, "dim", max_rows=6))
        else:
            out.append("")
            out.extend(plane.wrapped(
                "（本卡片不含答案正文：kb_rag 返回的是证据，作答由调用方模型完成）",
                "dim", max_rows=2))

    meta = []
    if d.get("reranker"):
        meta.append("精排 " + str(d["reranker"]).split(" ")[0])
    if isinstance(d.get("ms"), (int, float)):
        meta.append("%dms" % d["ms"])
    if d.get("cached") is True:
        meta.append("缓存命中")
    if meta:
        out.append("")
        out.extend(plane.wrapped(" · ".join(meta), "dim"))

    conflicts = _conflict_rows(plane, d)
    if conflicts:
        out.extend(conflicts)

    out.append("")
    out.append(_rule("证据", opts))
    if not items:
        out.extend(plane.wrapped("没有证据条目。先 kb_stats 确认库里有什么，或放宽 filters 重试。",
                                 "dim", max_rows=3))
    for i, item in enumerate(items, 1):
        out.append("")
        out.extend(plane.wrapped(_title_line(item, i), "bold", subsequent="    "))
        out.extend(_meta_row(plane, item))
        out.extend(_evidence_rows(plane, item, opts))
        out.extend(_figure_rows(plane, item, opts))

    # 引文关联（二级分隔线）：[n] 与证据编号对齐，库内命中标 [库内]
    cite_rows = []
    for i, item in enumerate(items, 1):
        cites = item.get("citations")
        if not isinstance(cites, list) or not cites:
            continue
        hits = [c for c in cites if isinstance(c, dict) and isinstance(c.get("lib"), dict)]
        others = [c for c in cites if isinstance(c, dict) and not isinstance(c.get("lib"), dict)]
        for c in (hits[:5] + others[:3]):
            lib = c.get("lib")
            txt = c.get("text") or ""
            if isinstance(lib, dict):
                tag = " [库内] " + _plain(lib.get("title") or "")
                meta_bits = [str(x) for x in [_authors_short(lib.get("authors")), lib.get("year"),
                                              lib.get("journal")] if x]
                if meta_bits:
                    tag += "（%s）" % " · ".join(meta_bits)
            else:
                tag = " " + _plain(txt)[:220]
            cite_rows.extend(plane.wrapped("[%d] Ref %s%s" % (i, c.get("n"), tag), "dim",
                                           subsequent="    ", max_rows=2))
        spread = len(cites) - (len(hits[:5]) + len(others[:3]))
        if spread > 0:
            cite_rows.append(plane.row("[%d] %s另有 %d 条引文未展开" % (i, g["ellipsis"], spread),
                                       "dim"))
    if cite_rows:
        out.append("")
        out.append(_rule("引文关联", opts, "d"))
        out.extend(cite_rows)

    related = d.get("related")
    if isinstance(related, list) and related:
        out.append("")
        out.append(_rule("补充建议 · 相关文献", opts, "d"))
        for r in related[:10]:
            if not isinstance(r, dict):
                continue
            title = _plain(r.get("title") or r.get("file") or "(无标题)")
            bits = [str(x) for x in [_authors_short(r.get("authors"), 2), r.get("year"),
                                     r.get("journal")] if x]
            tail = (" · " + " · ".join(bits)) if bits else ""
            reason = _plain(r.get("reason") or "内容相关")
            out.extend(plane.wrapped("- %s%s（%s）" % (title, tail, reason), "dim",
                                     subsequent="  ", max_rows=2))

    out.append("")
    out.extend(plane.wrapped("提示：证据编号 [n] 与 format=markdown 一一对应；逐字引用数字只取"
                             "「%s 原句」，标 [推断性措辞] / [邻近句推断] 的不得当实测。" % g["quote"],
                             "dim", max_rows=3))
    return "\n".join(out)


# ------------------------------------------------------------------ 简版卡片


def render_stats_terminal(result):
    """kb_stats 的简版卡片：总数 + 最近入库。字段缺失一律跳过，不猜。"""
    opts = detect()
    try:
        return _render_stats(result, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _render_stats(result, opts):
    d = _as_dict(result)
    box = _Box(opts)
    lines = [box.top("kb_stats · 知识库统计")]
    if d.get("ok") is False:
        lines.extend(box.wrapped("查询失败：" + _plain(d.get("error") or "引擎未给出原因"), "err"))
        lines.append(box.bottom())
        return "\n".join(lines)
    lines.extend(box.wrapped("文档 %s · 块 %s · 向量 %s" % (
        d.get("docs", 0), d.get("chunks", 0), d.get("vectors", 0)), "bold", max_rows=2))
    if d.get("db"):
        lines.extend(box.wrapped("数据库：" + _plain(d["db"]), "dim", prefix=""))
    recent = d.get("recent")
    if isinstance(recent, list) and recent:
        lines.append(box.sep())
        lines.append(box.row("最近入库", "dim"))
        for r in recent[:10]:
            if not isinstance(r, dict):
                continue
            name = _plain(str(r.get("file") or "").replace("\\", "/").split("/")[-1] or "(未命名)")
            extra = " · ".join(str(x) for x in [r.get("year") or "-",
                                                "%s 块" % (r.get("chunks") or 0)])
            lines.extend(box.wrapped("- %s · %s" % (name, extra), "dim", subsequent="  ",
                                     max_rows=2))
        if len(recent) > 10:
            lines.append(box.row("（共 %d 条，仅显示最近 10 条）" % len(recent), "dim"))
    lines.append(box.bottom())
    return "\n".join(lines)


# ------------------------------------------------------------------ 插图卡片


def _figure_head(item, opts):
    """一张图的元信息行：``p.2 · Fig 1 · 686×411 · 195 KB``（缺项就省，不猜）。

    ``×`` 走 ``_glyphs``：ASCII 降级时换成 ``x``，否则 cp437 一类控制台会在 print 时抛
    UnicodeEncodeError（见文件头约束 2）。
    """
    g = _glyphs(opts)
    bits = []
    if item.get("page") not in (None, ""):
        bits.append("p.%s" % item["page"])
    if item.get("label"):
        bits.append(_plain(item["label"]))
    if item.get("w") and item.get("h"):
        bits.append("%s%s%s" % (item["w"], g["times"], item["h"]))
    if item.get("bytes"):
        try:
            bits.append("%d KB" % round(float(item["bytes"]) / 1024.0))
        except (TypeError, ValueError):
            pass
    head = " · ".join(bits)
    if item.get("missing") is True:
        head += "（文件缺失）"
    return head


def render_figures_terminal(result):
    """kb_figures 的终端卡片：单篇逐张列 / 批量逐篇列 / all=true 给摘要。

    与 markdown 面（``render_app.render_figures``）同一份事实：这里只换成按显示宽度折行的
    卡片，方便没有 markdown 渲染器的 TUI 宿主扫读。**三种 mode 都要认**：
    ``all``（全库补图）/ ``batch``（doc="1,2"、path=<目录> 等多篇）/ 单篇。旧实现漏了
    batch，多篇结果会落到单篇分支，把「2 篇 3 张」印成「0 张 / 这篇没有可用的插图」
    （评审 P1-1）——把有图说成没图是最忌讳的静默错结论。
    """
    opts = detect()
    try:
        return _render_figures(result, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _figure_tip(box):
    return box.wrapped("提示：把 md 那一行（`![..](<路径>)`）原样写进回复即可显示原图；"
                       "只贴与结论直接相关的 1–2 张。", "dim", max_rows=3)


def _render_figures(result, opts):
    d = _as_dict(result)
    g = _glyphs(opts)
    box = _Box(opts)
    if d.get("ok") is False:
        lines = [box.top("kb_figures · 取图失败")]
        lines.extend(box.wrapped("失败原因：" + _plain(d.get("error") or "引擎未给出原因"), "err"))
        lines.append(box.bottom())
        return "\n".join(lines)
    ex = d.get("extract") if isinstance(d.get("extract"), dict) else {}
    errors = ex.get("errors") if isinstance(ex.get("errors"), list) else []
    if d.get("mode") == "all":
        lines = [box.top("kb_figures · 全库补图")]
        lines.extend(box.wrapped("%s 篇 · 有图 %s 篇 · %s 张" % (
            d.get("docs", 0), d.get("docs_with_figures", 0), d.get("count", 0)),
            "bold", max_rows=2))
        lines.extend(box.wrapped("新增 %s · 跳过 %s · 源文件缺失 %s 篇 · 预算截断 %s 篇 · "
                                 "错误 %s 条" % (
                                     ex.get("added", 0), ex.get("skipped", 0),
                                     d.get("docs_missing_file", 0), ex.get("truncated", 0),
                                     len(errors)), "dim", max_rows=3))
        if errors and isinstance(errors[0], dict):
            lines.extend(box.wrapped("首条错误：" + _plain(errors[0].get("error") or ""), "err",
                                     max_rows=3))
        if d.get("note"):
            lines.extend(box.wrapped(_plain(d["note"]), "dim", max_rows=4))
        lines.append(box.bottom())
        return "\n".join(lines)

    if d.get("mode") == "batch":
        return _render_figures_batch(d, ex, errors, box, opts)

    doc = d.get("doc") if isinstance(d.get("doc"), dict) else {}
    figs = [f for f in (d.get("figures") or []) if isinstance(f, dict)]
    doc_id = doc.get("id")
    lines = [box.top("kb_figures · %d 张%s" % (
        len(figs), (" · doc #%s" % doc_id) if doc_id not in (None, "") else ""))]
    title = _plain(doc.get("title") or doc.get("file") or "")
    if title:
        lines.extend(box.wrapped(title, "bold", max_rows=2))
    fname = _plain(doc.get("file") or "")
    if fname and fname != title:
        lines.extend(box.wrapped(fname, "dim", max_rows=1))
    head = "抽取：新增 %s · 已有 %s" % (ex.get("added", 0), ex.get("skipped", 0))
    if ex.get("missing"):
        head += " · 源文件缺失 %s 篇" % ex["missing"]
    if ex.get("truncated"):
        head += " · 预算截断 %s 篇" % ex["truncated"]
    lines.extend(box.wrapped(head, "dim", max_rows=2))
    if not figs:
        lines.append(box.sep())
        lines.extend(box.wrapped(_plain(d.get("note") or "这篇没有可用的插图。"), "dim",
                                 max_rows=4))
        lines.append(box.bottom())
        return "\n".join(lines)
    for i, f in enumerate(figs, 1):
        lines.append(box.sep())
        lines.append(box.row("%d. %s" % (i, _figure_head(f, opts)), "bold"))
        path = _plain(f.get("path") or f.get("url") or "")
        if path:
            lines.extend(box.wrapped(path, "dim", prefix="    ", max_rows=2))
        # 贴图唯一通道：引擎给的现成 md 那一行必须真的印出来（旧实现只印裸路径，
        # 卡片底部却让用户去粘「md 那一行」——那条通道在终端宿主上等于不存在）。
        md = _figure_md(f)
        if md:
            lines.extend(box.wrapped(_plain(md), "dim", prefix="    md：",
                                     subsequent="        ", max_rows=3))
        cap = _plain(f.get("caption") or "")
        if cap:
            lines.extend(box.wrapped(g["arrow"] + " 图注：" + cap, "dim", prefix="    ",
                                     max_rows=3))
    if d.get("note"):
        lines.append(box.sep())
        lines.extend(box.wrapped(_plain(d["note"]), "dim", max_rows=4))
    others = d.get("other_matches")
    if isinstance(others, list) and len(others) > 1:
        names = " | ".join("%s·%s" % (m.get("id"), _plain(m.get("title") or m.get("file")
                                                           or "")[:40])
                           for m in others[:5] if isinstance(m, dict))
        lines.append(box.sep())
        lines.extend(box.wrapped("同名/相似的其他匹配：" + names, "dim", max_rows=3))
    lines.append(box.sep())
    lines.extend(_figure_tip(box))
    lines.append(box.bottom())
    return "\n".join(lines)


def _render_figures_batch(d, ex, errors, box, opts):
    """批量（``doc="1,2"`` / ``path=<目录>`` / 多选择子）逐篇列图。

    引擎对「一次处理多篇」回 ``mode="batch"``，结构是 ``docs: [{doc, figures, count}]``
    + 汇总 ``targets/count/returned``；这里照 markdown 面的 batch 分支迁移，并补上每张图
    的 ``md`` 行（贴图通道）。每篇最多印 2 张 md（与 markdown 面同口径），其余给一句指引。
    """
    g = _glyphs(opts)
    docs = [x for x in (d.get("docs") or []) if isinstance(x, dict)]
    targets = d.get("targets", len(docs))
    lines = [box.top("kb_figures · 批量 %s 篇 · %s 张" % (targets, d.get("returned", 0)))]
    lines.extend(box.wrapped("批量 %s 篇 · 库内共 %s 张 · 本次返回 %s 张" % (
        targets, d.get("count", 0), d.get("returned", 0)), "bold", max_rows=2))
    head = "抽取：新增 %s · 已有 %s" % (ex.get("added", 0), ex.get("skipped", 0))
    if ex.get("missing"):
        head += " · 源文件缺失 %s 篇" % ex["missing"]
    if ex.get("truncated"):
        head += " · 预算截断 %s 篇" % ex["truncated"]
    lines.extend(box.wrapped(head, "dim", max_rows=2))
    if errors and isinstance(errors[0], dict):
        lines.extend(box.wrapped("首条错误：" + _plain(errors[0].get("error") or ""), "err",
                                 max_rows=3))
    if d.get("note"):
        lines.extend(box.wrapped(_plain(d["note"]), "dim", max_rows=4))
    if not docs:
        lines.append(box.sep())
        lines.extend(box.wrapped("批量结果里没有任何文档（选择子没匹配到库内 PDF？）", "dim",
                                 max_rows=3))
        lines.append(box.bottom())
        return "\n".join(lines)
    for i, item in enumerate(docs, 1):
        doc = item.get("doc") if isinstance(item.get("doc"), dict) else {}
        figs = [f for f in (item.get("figures") or []) if isinstance(f, dict)]
        doc_id = doc.get("id", "")
        lines.append(box.sep())
        lines.extend(box.wrapped("%d. doc %s · %s（%s 张）" % (
            i, doc_id, _plain(doc.get("title") or doc.get("file") or ""),
            item.get("count", len(figs))), "bold", subsequent="    ", max_rows=2))
        if item.get("deferred") is True:
            # 预算跳过 ≠ 这篇没图：引擎连试都没试（deferred=True），不能报成"没有可用的插图"。
            lines.extend(box.wrapped("本次预算内没处理到这篇（deferred），重跑或调大 budget_s。",
                                     "warn", prefix="    ", max_rows=2))
            continue
        if not figs:
            lines.extend(box.wrapped("这篇没有可用的插图。", "dim", prefix="    ", max_rows=2))
            continue
        for f in figs[:2]:
            lines.append(box.row("    · " + _figure_head(f, opts), "dim"))
            md = _figure_md(f)
            if md:
                lines.extend(box.wrapped(_plain(md), "dim", prefix="      ", max_rows=3))
        if len(figs) > 2:
            lines.extend(box.wrapped("…这篇还有 %d 张未印（kb_figures({doc: %s}) 单独取）" % (
                len(figs) - 2, doc_id), "dim", prefix="    ", max_rows=2))
    lines.append(box.sep())
    lines.extend(_figure_tip(box))
    lines.append(box.bottom())
    return "\n".join(lines)


# ------------------------------------------------------------------ 文献目录卡片


def render_library_terminal(result):
    """kb_library 的终端卡片：摘要 + 领域表 + 未纳入前 5 条。

    与 markdown 面（``engine_client.render_library``）同一份事实；**不打印 ``files`` 明细**
    ——600 篇库上那是 500 条记录（引擎已截断）≈ 86 KB，正是 README「MCP 返回体过大」那条
    已知限制踩过的坑。逐条路径让调用方用 ``format=json`` 或看生成出来的 index.csv。
    """
    opts = detect()
    try:
        return _render_library(result, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _place_mode_text(value):
    """落位方式：引擎给 {how: count}（如 {"hardlink": 42, "copy": 3}），缺项不猜。"""
    if not isinstance(value, dict) or not value:
        return ""
    try:
        return "/".join("%s×%s" % (str(k), int(v)) for k, v in sorted(value.items()))
    except (TypeError, ValueError):
        return "/".join("%s=%s" % (str(k), str(v)) for k, v in sorted(value.items()))


def _render_library(d, opts):
    box = _Box(opts)
    if d.get("ok") is False:
        lines = [box.top("kb_library · 目录树构建失败")]
        lines.extend(box.wrapped("失败原因：" + _plain(d.get("error") or "引擎未给出原因"), "err",
                                 max_rows=4))
        lines.append(box.bottom())
        return "\n".join(lines)
    action = str(d.get("action") or "build").strip().lower()
    domains = d.get("domains") if isinstance(d.get("domains"), dict) else {}
    unc = d.get("uncategorized") or 0
    docs = d.get("docs") or 0
    keys = list(domains)
    if action in ("plan", "stats"):
        title = "kb_library · 文献目录预览"
        head = "预览：%s 篇 · %d 个领域 · 未归类 %s" % (docs, len(keys), unc)
    else:
        title = "kb_library · 文献目录已生成"
        head = "已生成：落位 %s 篇 · %d 个领域 · 未归类 %s" % (
            d.get("placed", docs), len(keys), unc)
    lines = [box.top(title)]
    lines.extend(box.wrapped(head, "bold", max_rows=2))
    for label, key in (("目录", "target"), ("目录页", "catalog_html"), ("索引表", "index_csv")):
        val = d.get(key)
        if isinstance(val, str) and val.strip():
            lines.extend(box.wrapped("%s：%s" % (label, _plain(val)), "dim", max_rows=2))
    meta = []
    pm = _place_mode_text(d.get("place_mode"))
    if pm:
        meta.append("落位 " + pm)
    if isinstance(d.get("ms"), (int, float)):
        meta.append("%dms" % d["ms"])
    pruned = d.get("pruned") if isinstance(d.get("pruned"), list) else []
    if pruned:
        meta.append("清理上次残留 %d 个" % len(pruned))
    if meta:
        lines.append(box.row(" · ".join(meta), "dim"))
    if domains:
        lines.append(box.sep())
        lines.append(box.row("领域分布", "dim"))
        ordered = sorted(domains, key=lambda k: (-((domains.get(k) or {}).get("count") or 0),
                                                 str(k)))
        for key in ordered[:15]:
            info = domains.get(key) if isinstance(domains.get(key), dict) else {}
            subs = info.get("subdomains") if isinstance(info.get("subdomains"), dict) else {}
            sub_txt = "、".join("%s(%s)" % (str(k), v) for k, v in subs.items())
            row = "- %s · %s 篇%s" % (_plain(info.get("label") or key), info.get("count", 0),
                                     (" · " + _plain(sub_txt)) if sub_txt else "")
            lines.extend(box.wrapped(row, "dim", subsequent="  ", max_rows=2))
        if len(ordered) > 15:
            lines.append(box.row("…另有 %d 个领域（format=markdown 或 index.csv 看完整表）"
                                 % (len(ordered) - 15), "dim"))
    skipped = d.get("skipped") if isinstance(d.get("skipped"), list) else []
    if skipped:
        total = d.get("skipped_total")
        if not isinstance(total, int):
            total = len(skipped)
        lines.append(box.sep())
        lines.append(box.row("未纳入 %d 个（前 5 个）" % total, "warn"))
        for s in skipped[:5]:
            if not isinstance(s, dict):
                continue
            name = _plain(str(s.get("path") or "").replace("\\", "/").split("/")[-1])
            lines.extend(box.wrapped("- %s · %s" % (name, _plain(s.get("reason") or "")),
                                     "dim", subsequent="  ", max_rows=2))
    if d.get("prune_skipped"):
        lines.append(box.sep())
        lines.extend(box.wrapped(_plain(d["prune_skipped"]), "dim", max_rows=3))
    if d.get("note"):
        lines.extend(box.wrapped(_plain(d["note"]), "dim", max_rows=3))
    lines.append(box.sep())
    lines.extend(box.wrapped("说明：本卡片只给摘要；逐条落位路径用 format=json，"
                             "或直接看目录里的 index.csv / catalog.html。", "dim", max_rows=3))
    lines.append(box.bottom())
    return "\n".join(lines)


def render_status_terminal(result):
    """kb_status / kb_mcp_status 的简版卡片。

    两种输入都吃：后台任务状态（status=running/done/error）与 kb_mcp_status 的事实字典
    （``kind == "mcp_status"``）。字段缺失不报错，只少印几行。
    """
    opts = detect()
    try:
        d = _as_dict(result)
        if d.get("kind") == "mcp_status":
            return _render_mcp_status(d, opts)
        return _render_job_status(d, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _render_job_status(d, opts):
    box = _Box(opts)
    state = _plain(d.get("status") or "unknown")
    job = d.get("job_id")
    title = "kb_status · %s" % state + ((" · job_id=%s" % job) if job else "")
    lines = [box.top(title)]
    if d.get("ok") is False:
        lines.extend(box.wrapped("查询失败：" + _plain(d.get("error") or "未知原因"), "err"))
        lines.append(box.bottom())
        return "\n".join(lines)
    prog = d.get("progress")
    if isinstance(prog, dict) and prog:
        lines.extend(box.wrapped("已处理 %s 个文件 · 错误 %s · 已生成 %s 块" % (
            prog.get("processed"), prog.get("errors", 0), prog.get("chunks", 0)), "bold",
            max_rows=2))
    totals = d.get("totals")
    # #50 已完结任务的结果在 result 里（cmd_status: resp["result"] = data["result"]），
    # 顶层只有 job_id/status。旧实现只读顶层 totals → done 任务永远是一个只有 job_id 的空框。
    result = d.get("result") if isinstance(d.get("result"), dict) else {}
    if not isinstance(totals, dict) or not totals:
        totals = result.get("totals")
    if isinstance(totals, dict) and totals:
        # 拒绝 = 入库垃圾闸门（空壳 PDF / 错误页 / 拦截页）；与「失败」分开报，
        # 否则用户会把"抓下来的是 404 页"当成解析出错，去反复重试下载。
        rej = int(totals.get("rejected") or 0)
        lines.extend(box.wrapped("新增 %s / 更新 %s / 跳过 %s / 重复 %s / 失败 %s%s" % (
            totals.get("added", 0), totals.get("updated", 0), totals.get("skipped", 0),
            totals.get("duplicates", 0), totals.get("errors", 0),
            (" / 拒绝 %d（非正文）" % rej) if rej else ""), "bold", max_rows=2))
    # 失败任务必须把原因打出来：status=error 时只有 job_id 的话，用户无法判断是参数错、
    # 缺依赖还是解析失败（与 markdown 面 render_status 的口径保持一致）。
    err = d.get("error") or result.get("error")
    if err:
        lines.extend(box.wrapped("失败原因：" + str(err), "err", max_rows=3))
    files = result.get("files") or d.get("files") or []
    if isinstance(files, list) and files:
        lines.extend(box.wrapped("最近文件（%d 条）：" % len(files), "dim", max_rows=1))
        for f in files[:8]:
            if isinstance(f, dict):
                name = f.get("file") or f.get("name") or ""
                action = f.get("action") or f.get("status") or ""
                lines.extend(box.wrapped("· %s%s" % (_plain(str(name)[-70:]),
                                                     (" — " + _plain(str(action))) if action else ""),
                                         "", max_rows=1))
            else:
                lines.extend(box.wrapped("· " + _plain(str(f)[-70:]), "", max_rows=1))
    if d.get("note"):
        lines.extend(box.wrapped(_plain(d["note"]), "dim", max_rows=3))
    lines.append(box.bottom())
    return "\n".join(lines)


def _render_mcp_status(d, opts):
    """kb_mcp_status 的终端卡片：工具/隔离/缺口/知识库路径/结构性差异。"""
    box = _Box(opts)
    lines = [box.top("kb_mcp_status · 服务能力与隔离")]
    eng = d.get("engine") or {}
    lines.extend(box.wrapped("Python %s · 引擎 %s（%s）" % (
        _plain(d.get("python")), _plain(eng.get("name")),
        "存在" if eng.get("exists") else "缺失"), "bold", max_rows=2))
    enabled = [str(x) for x in (d.get("enabled") or [])]
    lines.append(box.row("已启用工具（%d）" % len(enabled), "dim"))
    lines.extend(box.wrapped(" · ".join(enabled) or "（无）", subsequent="  ", max_rows=4))
    quarantined = d.get("quarantined") or {}
    if isinstance(quarantined, dict) and quarantined:
        lines.append(box.sep())
        lines.append(box.row("已隔离工具（%d）—— 不注册，调用时不存在" % len(quarantined), "warn"))
        for name in sorted(quarantined):
            lines.extend(box.wrapped("- %s：%s" % (name, _plain(quarantined[name])), "dim",
                                     subsequent="  ", max_rows=2))
    notes = [str(n) for n in (d.get("notes") or [])]
    if notes:
        lines.append(box.sep())
        lines.append(box.row("能力缺口（工具仍可用，但会退化）", "warn"))
        for n in notes:
            lines.extend(box.wrapped("- " + _plain(n), "dim", subsequent="  ", max_rows=3))
    models = d.get("models") or {}
    if isinstance(models, dict) and models:
        lines.append(box.sep())
        lines.append(box.row("模型缓存", "dim"))
        for role, label in (("embed", "嵌入"), ("rerank", "精排")):
            m = models.get(role) or {}
            state = "已缓存" if m.get("installed") else ("半截下载" if m.get("partial") else "未下载")
            lines.extend(box.wrapped("- %s %s：%s" % (label, _plain(m.get("name")), state),
                                     "dim", subsequent="  ", max_rows=2))
        if not all((models.get(r) or {}).get("installed") for r in ("embed", "rerank")):
            lines.extend(box.wrapped("- 首次检索会自动下载（约 100 MB）；慢/离线可设 HF_ENDPOINT",
                                     "warn", subsequent="  ", max_rows=2))
    kb = d.get("kb_root") or {}
    lines.append(box.sep())
    lines.append(box.row("知识库路径", "dim"))
    lines.extend(box.wrapped("- 默认根目录：%s（%s）" % (
        _plain(kb.get("path")), "存在" if kb.get("exists") else "不存在"), subsequent="  ",
        max_rows=2))
    dbs = [str(x) for x in (kb.get("dbs") or [])]
    lines.extend(box.wrapped("- 库文件：%s" % (", ".join(dbs) if dbs else "未找到 *.sqlite"),
                             subsequent="  ", max_rows=2))
    if kb.get("doc_count") is not None:
        lines.append(box.row("- 默认库文档数：%s" % kb["doc_count"], "dim"))
    for warning in (kb.get("warnings") or []):
        # 生产侧写的是 warnings 列表（server.py:_status_facts）；旧代码读不存在的
        # cwd_warning 键，把“当前目录还有另一个库”这条最关键告警整条吞掉了。
        lines.extend(box.wrapped("- " + _glyphs(opts)["warn"] + " " + _plain(warning),
                                 "warn", subsequent="  ", max_rows=4))
    lines.extend(box.wrapped("- 覆盖方式：root set / config.json / KB_RAG_ROOT 环境变量，或每次调用传 kb_root",
                             "dim", subsequent="  ", max_rows=2))
    gaps = d.get("structural_gaps") or []
    if gaps:
        lines.append(box.sep())
        lines.append(box.row("DSH 侧有、MCP 结构性没有的能力（%d 项）" % len(gaps), "dim"))
        for g in gaps[:12]:
            if not isinstance(g, dict):
                continue
            lines.extend(box.wrapped("- %s —— MCP 侧：%s" % (
                _plain(g.get("capability")), _plain(g.get("mcp"))), "dim", subsequent="  ",
                max_rows=3))
    lines.append(box.bottom())
    return "\n".join(lines)


# ------------------------------------------------------------------ 兜底


def _fallback(result):
    """渲染自身出错时的兜底：结构化结果原样给出，绝不返回空串或抛异常。"""
    try:
        return json.dumps(result, ensure_ascii=False, default=str, indent=2)
    except Exception:                                              # noqa: BLE001
        return str(result)


# ------------------------------------------------------------------ 网络匹配卡片（1.7.0）
#
# kb_web 的终端形态：与 markdown 面（engine_client.render_web）同一条信息 —— 标题/作者/年份/期刊、
# DOI/被引/OA PDF、180 字摘要、搜索入口、部分源失败 —— 只是换成定宽卡片。
# 为什么需要单独一套：Crossref 返回的标题经常 150+ 字符、DOI 又长，markdown 一行在 TUI 里会糊成一团；
# 卡片按显示宽度折行，摘要与搜索入口才读得下去（与 kb_search 的 terminal 面同一套 _Box）。

_WEB_ENTRY_ORDER_T = (("scholar", "Scholar"), ("pubmed", "PubMed"), ("arxiv", "arXiv"),
                      ("crossref", "Crossref"), ("openalex", "OpenAlex"))


def _web_entry_line(d):
    src = d.get("search_urls") if isinstance(d.get("search_urls"), dict) else {}
    parts = []
    for key, label in _WEB_ENTRY_ORDER_T:
        href = src.get(key)
        parts.append("%s <%s>" % (label, href) if isinstance(href, str) and href else label)
    return "搜索入口：" + " / ".join(parts)


def _web_authors(item, limit=3):
    authors = item.get("authors") if isinstance(item.get("authors"), list) else []
    names = [a for a in authors if isinstance(a, str) and a]
    return "; ".join(names[:limit])


def render_web_terminal(result):
    """kb_web 的终端卡片：标题行 + 逐条匹配 + 搜索入口/失败来源。"""
    opts = detect()
    try:
        return _render_web(result, opts)
    except Exception:                                              # noqa: BLE001
        return _fallback(result)


def _render_web(result, opts):
    d = _as_dict(result)
    items = d.get("results") if isinstance(d.get("results"), list) else []
    errors = d.get("errors") if isinstance(d.get("errors"), list) else []
    box = _Box(opts)
    lines = [box.top("kb_web · 网络匹配 %d 条" % len(items))]

    if d.get("ok") is False:
        lines.append(box.sep())
        lines.extend(box.wrapped("网络检索失败：" + _plain(d.get("error") or "引擎未给出原因"),
                                 "err", prefix="", max_rows=3))
        for e in errors:
            if isinstance(e, dict):
                lines.extend(box.wrapped("· %s：%s" % (e.get("source") or "?",
                                                       _plain(e.get("error") or "失败")[:160]),
                                         "dim", prefix="", max_rows=2))
        lines.append(box.sep())
        lines.extend(box.wrapped(_web_entry_line(d), "dim", max_rows=2))
        lines.append(box.bottom())
        return "\n".join(lines)

    meta = []
    if isinstance(d.get("ms"), (int, float)):
        meta.append("%dms" % d["ms"])
    sources = d.get("sources") if isinstance(d.get("sources"), list) else []
    if sources:
        meta.append("源 " + "/".join(str(s) for s in sources))
    if meta:
        lines.append(box.row(" · ".join(meta), "dim"))

    if not items:
        lines.append(box.sep())
        query = d.get("query") if isinstance(d.get("query"), str) else ""
        lines.extend(box.wrapped("网络检索没有匹配到文献"
                                 + ("（query：%s）" % query[:80] if query else "")
                                 + "。换 2–3 个更宽的英文术语重试，或用下面的搜索入口人工确认。",
                                 "dim", max_rows=3))
    for i, r in enumerate(items, 1):
        if not isinstance(r, dict):
            continue
        doi = r.get("doi") if isinstance(r.get("doi"), str) and r["doi"] else None
        title = _plain(r.get("title") or "(无标题)")
        lines.append(box.sep())
        lines.extend(box.wrapped("%d. %s" % (i, title), "bold", subsequent="    ", max_rows=3))
        rest = [x for x in [_web_authors(r), r.get("year"), r.get("venue")] if x]
        if rest:
            lines.extend(box.wrapped("    " + " · ".join(str(x) for x in rest), "dim", max_rows=2))
        bits = []
        if doi:
            bits.append("DOI " + doi)
        if isinstance(r.get("citations"), int):
            bits.append("被引 %d" % r["citations"])
        if isinstance(r.get("source"), str) and r["source"]:
            bits.append("源 " + r["source"])
        if isinstance(r.get("oa_pdf"), str) and r["oa_pdf"]:
            bits.append("OA PDF " + r["oa_pdf"])
        for b in bits:
            lines.extend(box.wrapped("    " + b, "ok" if b.startswith("OA PDF") else "dim",
                                     subsequent="    ", max_rows=2))
        abstract = " ".join(str(r.get("abstract") or "").split())
        if abstract:
            clipped = abstract[:180] + ("…" if len(abstract) > 180 else "")
            lines.extend(box.wrapped("    摘要：" + clipped, "dim", subsequent="      ", max_rows=4))

    if errors:
        lines.append(box.sep())
        lines.extend(box.wrapped("部分来源失败：" + "、".join(
            "%s（%s）" % (e.get("source") or "?", _plain(e.get("error") or "失败")[:80])
            for e in errors if isinstance(e, dict)), "warn", max_rows=3))
    lines.append(box.sep())
    lines.extend(box.wrapped(_web_entry_line(d), "dim", max_rows=2))
    if items:
        lines.extend(box.wrapped("下一步：把要引用的条目用 kb_fetch({identifiers:[<DOI>], ingest:true}) "
                                 "补进库，再 kb_search 引用原文；本工具只做匹配，不下载、不入库。",
                                 "dim", max_rows=3))
    lines.append(box.bottom())
    return "\n".join(lines)
