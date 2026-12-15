#!/usr/bin/env python3
"""MCP App 卡片资源（可选面）：``KB_MCP_APP=1`` 时由 server.py 注册。

契约（agents/README.md §4）：把 ``kb_rag`` 的答案卡片注册成 ``ui://kb-rag/answer.html``
资源，并在工具的 ``_meta`` 里带 ``"ui/resourceUri"``（MCP Apps 约定的键名）。宿主不支持
MCP Apps 时**静默不注册**——这一层是加分项，不许让服务起不来，所以：

  · 资源内容内联在本文件里（不读外部文件、不写用户目录、不联网）；
  · ``register()`` 失败直接抛，由 server.py 捕获并把原因写进 ``kb_mcp_status`` 的能力缺口；
  · 页面自己不依赖任何 CDN：拿不到宿主数据就显示一段说明，而不是白屏。

为什么只做「最小可用」而不是把 markdown 答案整页重排：MCP Apps 的渲染宿主差异很大，
卡片里最稳的内容就是**工具返回的原文**。把原文原样排进一个等宽块，加上标题与来源提示，
在任何宿主里都不会读错；富排版交给终端卡片（``format=terminal``）那条线去做。

本文件还承载 markdown 面的两个入口（1.7.0 起，与 MCP App 注册与否**无关**——
``server.py`` 直接 import 它们，不走资源注册）：

  · ``render_figures``：``kb_figures`` 的 markdown（逐张列出可直接贴进回复的 ``![..](<路径>)``）；
  · ``render_search`` / ``render_rag``：检索 markdown（逐字复用 ``engine_client.render_sources``）
    再在每条来源条目末尾追加真实插图行。没有 figures 时输出与 1.7.0 逐字相同。
"""
from __future__ import annotations

import re

RESOURCE_URI = "ui://kb-rag/answer.html"
#: MCP Apps 约定的 mimeType：普通 HTML 会被当成网页资源，带 profile 才是 App 卡片。
MIME_TYPE = "text/html;profile=mcp-app"

ANSWER_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>kb-rag 答案</title>
<style>
  :root { color-scheme: light dark; --brand:#1f5fa8; --line:#d8dee6; }
  * { box-sizing: border-box; }
  body { margin:0; padding:16px; font:14px/1.55 -apple-system,"Segoe UI",
         "Microsoft YaHei",system-ui,sans-serif; }
  .card { border:1px solid var(--line); border-radius:10px; overflow:hidden; }
  .head { display:flex; align-items:center; gap:8px; padding:10px 14px;
          border-bottom:1px solid var(--line); background:rgba(31,95,168,.06); }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--brand); }
  .title { font-weight:600; }
  .meta { margin-left:auto; opacity:.6; font-size:12px; }
  pre { margin:0; padding:14px; white-space:pre-wrap; word-break:break-word;
        font:13px/1.6 ui-monospace,SFMono-Regular,Consolas,monospace; }
  .empty { padding:24px 14px; text-align:center; opacity:.65; }
  .hint { padding:0 14px 14px; font-size:12px; opacity:.55; }
</style>
</head>
<body>
<div class="card">
  <div class="head"><span class="dot"></span><span class="title">kb-rag · 答案</span>
    <span class="meta" id="meta">等待宿主数据…</span></div>
  <pre id="body" hidden></pre>
  <div class="empty" id="empty">本卡片在支持 MCP Apps 的宿主里显示 kb_rag 的工具返回原文。<br>
    当前没有收到数据：可以直接读工具返回文本，或改用 <code>format=terminal</code> /
    <code>format=markdown</code>。</div>
</div>
<p class="hint">证据编号 [n] 与工具返回的 evidence 下标一一对应；逐字引用数字只取「❝ 原句」。</p>
<script>
(function () {
  "use strict";
  var body = document.getElementById("body");
  var empty = document.getElementById("empty");
  var meta = document.getElementById("meta");
  var got = false;

  function textOf(payload) {
    if (!payload || typeof payload !== "object") return "";
    if (typeof payload.text === "string" && payload.text) return payload.text;
    var sc = payload.structuredContent;
    if (sc && typeof sc === "object") {
      try { return JSON.stringify(sc, null, 2); } catch (e) { /* 循环引用等：落到下面 */ }
    }
    if (Array.isArray(payload.content)) {
      var parts = [];
      for (var i = 0; i < payload.content.length; i++) {
        var c = payload.content[i];
        if (c && typeof c.text === "string") parts.push(c.text);
      }
      if (parts.length) return parts.join("\\n\\n");
    }
    return "";
  }

  function show(payload) {
    var text = textOf(payload);
    if (!text) return false;
    body.textContent = text;
    body.hidden = false;
    empty.hidden = true;
    meta.textContent = "共 " + text.length + " 字符";
    got = true;
    return true;
  }

  // MCP Apps 桥：宿主用 postMessage 把工具结果送进来（JSON-RPC 外形，参数里有
  // content / structuredContent）。这里不假设固定 method 名，任何带结果的消息都试一次。
  window.addEventListener("message", function (ev) {
    var data = ev && ev.data;
    if (!data || typeof data !== "object") return;
    if (show(data.params) || show(data.result) || show(data)) return;
  });

  // 宿主也可能在 openai:set_globals / 自定义事件里给数据；一并接住，接不到就保持提示。
  document.addEventListener("kb-rag:result", function (ev) { show(ev && ev.detail); });

  setTimeout(function () {
    if (!got) meta.textContent = "未收到数据（宿主未提供 MCP Apps 数据通道）";
  }, 1500);
})();
</script>
</body>
</html>
"""


# ── 真实插图（1.7.0）：kb_figures 卡片 + 检索条目里的贴图行 ────────────────────
#
# 为什么这一层也管 markdown：引擎给的是现成的 `![图注](<绝对路径>)`，宿主（DSH 客户端 /
# 支持 markdown 的聊天窗）会自己去取本地图，模型要做的只有「原样复制那一行」。所以渲染层
# 唯一的活是把那几行摆到对的位置：
#   · kb_figures 单篇 → 逐张列出（页码/图号/尺寸 → md → 图注）；all=true → 一行摘要；
#   · kb_search / kb_rag 的每条证据 → 条目末尾追加 2–4 行（引擎每条只挂 0–2 张）。
# 没有 figures 的响应必须与 1.7.0 **逐字相同**（回归基线见 tests/suites/test_mcp_render.py：
# 它拿 engine_client.render_sources 当 oracle 逐字比对）。

_FIG_CAPTION = 240          # kb_figures 卡片里的图注上限（用户主动要看这篇的图）
_FIG_INLINE_CAPTION = 160   # 检索条目里的图注上限：它是附注，不该盖过证据原句
_ENTRY_RE = re.compile(r"^(\d+)\. ")          # 渲染器自己写的来源条目行：「1. 标题 — …」


def _one_line(text, limit):
    """单行化 + 截断：markdown 列表项里出现换行会把整个条目打断。"""
    return " ".join(str(text if text is not None else "").split())[:limit]


def _fig_head(f):
    """一张图的元信息行：``p.2 · Fig 1 · 686×411``（缺哪项省哪项，不猜）。"""
    bits = []
    if f.get("page") not in (None, ""):
        bits.append("p.%s" % f["page"])
    if f.get("label"):
        bits.append(str(f["label"]))
    if f.get("cite"):
        bits.append(str(f["cite"]))
    if f.get("w") and f.get("h"):
        bits.append("%s×%s" % (f["w"], f["h"]))
    head = " · ".join(bits)
    if f.get("missing") is True:
        head += "（文件缺失）"
    return head


def _fig_md(f):
    """现成的图片语法：引擎给的 ``md`` 优先；异常时按 ``url`` / ``path`` 现场重建。"""
    md = f.get("md")
    if isinstance(md, str) and md.strip():
        return md.strip()
    dest = f.get("url") or f.get("path")
    if not isinstance(dest, str) or not dest.strip():
        return ""
    alt = " ".join(x for x in [str(f.get("label") or "").strip(),
                               ("p." + str(f["page"])) if f.get("page") not in (None, "") else ""] if x)
    return "![%s](<%s>)" % (alt, dest.strip())


def figure_lines(entry, caption_limit=_FIG_INLINE_CAPTION):
    """一条 evidence 的「真实插图」行（通常 2–7 行：引擎默认每条挂 0–2 张）；没有 figures 返回空列表。

    quick 档同样要印：这是「对话里放原图」的唯一通道，省掉它这个特性就等于不存在。
    条数不再二次截断 —— 引擎的 KB_FIG_LIMIT（默认 2）已经限过一次，渲染层再砍就是静默丢证据。
    """
    if not isinstance(entry, dict):
        return []
    figs = entry.get("figures")
    if not isinstance(figs, list) or not figs:
        hint = entry.get("figures_hint")
        if isinstance(hint, str) and hint.strip():
            return ["↳ 这篇还没有插图：" + _one_line(hint, 200)]
        return []
    out, shown = ["↳ 真实插图（可直接贴进回复）"], 0
    for f in figs:
        if not isinstance(f, dict):
            continue
        shown += 1
        out.append("  · " + _fig_head(f))
        md = _fig_md(f)
        if md:
            out.append("    " + md)
        cap = _one_line(f.get("caption"), caption_limit)
        if cap:
            out.append("    ↳ 图注：" + cap)
        else:
            out.append("    ↳ 图注：（原文无图注）" + (" " + str(f["cite"]) if f.get("cite") else ""))
    return out if shown else []


def _entries(resp):
    """与 engine_client.render_sources 同一套取条目口径（evidence 优先，其次 results）。"""
    if not isinstance(resp, dict):
        return []
    for key in ("evidence", "results"):
        value = resp.get(key)
        if isinstance(value, list):
            return [x for x in value if isinstance(x, dict)]
    return []


def _inject_figures(markdown, items):
    """把每条 evidence 的插图行插到**它自己那个来源条目**的末尾。

    定位靠渲染器自己写的顶格 ``N. 标题…`` 行（序号从 1 递增）；找不到条目就原样返回，
    所以「没有 figures」的响应逐字不变。条目之间的空行留在插图行之后，列表结构不被打断。
    """
    blocks = [figure_lines(it) for it in items]
    if not any(blocks):
        return markdown
    lines = markdown.split("\n")
    starts = []
    for idx, line in enumerate(lines):
        m = _ENTRY_RE.match(line)
        if m and int(m.group(1)) == len(starts) + 1:
            starts.append(idx)
    if not starts:
        return markdown
    out, pos = [], 0
    for k, start in enumerate(starts):
        nxt = starts[k + 1] if k + 1 < len(starts) else len(lines)
        # 条目内部不含空行（render_sources 的片段/证据行都单行化），所以**遇到空行即条目结束**。
        # 不能用「下一条之前的最后一个非空行」：quick 档在条目之后还有一行收尾提示，那样插图
        # 就会被插到收尾提示之后，看起来像是给整份结果配图。
        end = start + 1
        while end < nxt and lines[end].strip():
            end += 1
        out.extend(lines[pos:end])
        if k < len(blocks) and blocks[k]:
            out.extend(blocks[k])
        out.extend(lines[end:nxt])
        pos = nxt
    out.extend(lines[pos:])
    return "\n".join(out)


def _sources(resp):
    """检索 markdown 的唯一来源：engine_client.render_sources（惰性导入，本模块保持零依赖）。"""
    from engine_client import render_sources
    return render_sources(resp)


def render_search(resp):
    """kb_search 的 markdown：原有渲染器逐字输出 + 每条来源末尾的真实插图行。"""
    return _inject_figures(_sources(resp), _entries(resp))


def render_rag(resp):
    """kb_rag 的 markdown：与 kb_search 共用同一个渲染器（两侧 evidence 结构相同）。"""
    return _inject_figures(_sources(resp), _entries(resp))


def render_figures(resp):
    """kb_figures 的 markdown：单篇逐张列出；all=true 给一行摘要。

    ``ok:false`` 如实显示 error —— 取图失败时说清原因（路径不在库里 / 没匹配到文档），
    比一句「没有图片」有用得多。
    """
    if not isinstance(resp, dict):
        return str(resp)
    if resp.get("ok") is False:
        return "**取图失败**：%s" % _one_line(resp.get("error") or "引擎未给出原因", 300)
    extract = resp.get("extract") if isinstance(resp.get("extract"), dict) else {}

    if resp.get("mode") == "batch":
        docs = resp.get("docs") if isinstance(resp.get("docs"), list) else []
        lines = ["**真实插图 · kb_figures**（批量 %s 篇 · 库内共 %s 张 · 本次返回 %s 张）" % (
            resp.get("targets", len(docs)), resp.get("count", 0),
            resp.get("returned", sum(len(d.get("figures") or []) for d in docs
                                     if isinstance(d, dict))))]
        if extract.get("added") or extract.get("skipped") or extract.get("missing"):
            lines.append("抽取：新增 %s · 已有 %s%s" % (
                extract.get("added", 0), extract.get("skipped", 0),
                (" · 源文件缺失 %s 篇" % extract.get("missing")) if extract.get("missing") else ""))
        for i, item in enumerate(docs, 1):
            if not isinstance(item, dict):
                continue
            doc = item.get("doc") if isinstance(item.get("doc"), dict) else {}
            figs = item.get("figures") if isinstance(item.get("figures"), list) else []
            lines.append("")
            lines.append("%d. doc %s · %s（%s 张）" % (
                i, doc.get("id", ""), _one_line(doc.get("title") or doc.get("file") or "", 80),
                item.get("count", len(figs))))
            for f in figs[:2]:
                if isinstance(f, dict) and isinstance(f.get("md"), str) and f["md"]:
                    lines.append("   " + f["md"])
        lines.append("")
        lines.append("（每篇最多印 2 张；其余用 kb_figures({doc: <id>}) 单独取。）")
        return "\n".join(lines)

    errors = extract.get("errors") if isinstance(extract.get("errors"), list) else []
    if resp.get("mode") == "all":
        lines = ["**全库补图 · kb_figures**：%s 篇 · 有图 %s 篇 · %s 张 · 新增 %s · 跳过 %s · "
                 "缺失 %s · 截断 %s · 错误 %s" % (
                     resp.get("docs", 0), resp.get("docs_with_figures", 0), resp.get("count", 0),
                     extract.get("added", 0), extract.get("skipped", 0),
                     resp.get("docs_missing_file", 0), extract.get("truncated", 0), len(errors))]
        if errors and isinstance(errors[0], dict):
            lines.append("首条错误：%s" % _one_line(errors[0].get("error") or "", 200))
        note = resp.get("note")
        if isinstance(note, str) and note.strip():
            lines.append(_one_line(note, 500))
        return "\n".join(lines)

    doc = resp.get("doc") if isinstance(resp.get("doc"), dict) else {}
    doc_id = doc.get("id")
    lines = ["**真实插图 · kb_figures**（%s · %s）" % (
        "?" if doc_id in (None, "") else doc_id,
        _one_line(doc.get("title") or doc.get("file") or "", 120))]
    head = "抽取：新增 %s · 已有 %s" % (extract.get("added", 0), extract.get("skipped", 0))
    if extract.get("missing"):
        head += " · 源文件缺失 %s 篇" % extract["missing"]
    if extract.get("truncated"):
        head += " · 预算截断 %s 篇" % extract["truncated"]
    lines.append(head)
    figs = [f for f in (resp.get("figures") or []) if isinstance(f, dict)]
    if not figs:
        note = resp.get("note")
        if isinstance(note, str) and note.strip():
            lines.append(_one_line(note, 500))
        return "\n".join(lines)
    for i, f in enumerate(figs, 1):
        lines.append("%d. %s" % (i, _fig_head(f)))
        md = _fig_md(f)
        if md:
            lines.append(md)
        cap = _one_line(f.get("caption"), _FIG_CAPTION)
        if cap:
            lines.append("↳ 图注：" + cap)
        else:
            lines.append("↳ 图注：（原文无图注）" + (" " + str(f["cite"]) if f.get("cite") else ""))
    lines.append("（把 `![...](<路径>)` 那几行原样写进回复即可在对话里显示原图；"
                 "只贴与结论直接相关的 1–2 张。）")
    others = resp.get("other_matches")
    if isinstance(others, list) and len(others) > 1:
        lines.append("同名/相似的其他匹配：" + " | ".join(
            "%s·%s" % (m.get("id"), _one_line(m.get("title") or m.get("file") or "", 60))
            for m in others[:5] if isinstance(m, dict)))
    return "\n".join(lines)


def register(mcp):
    """把答案卡片注册到 FastMCP 实例上；成功返回资源 URI，失败直接抛（由调用方兜底）。"""
    # mime_type 与 meta 都是 FastMCP 1.x 的公开参数（resource 装饰器签名里就有）；
    # 早期版本没有 meta 参数时退回只带 mime_type 的注册方式 —— 资源本身仍然可用。
    def _answer_html() -> str:
        return ANSWER_HTML

    try:
        mcp.resource(RESOURCE_URI, name="kb-rag-answer",
                     title="kb-rag 答案卡片",
                     description="kb_rag 的工具返回原文（MCP Apps 卡片资源）",
                     mime_type=MIME_TYPE,
                     meta={"ui/resourceUri": RESOURCE_URI})(_answer_html)
    except TypeError:
        mcp.resource(RESOURCE_URI, name="kb-rag-answer",
                     title="kb-rag 答案卡片",
                     description="kb_rag 的工具返回原文（MCP Apps 卡片资源）",
                     mime_type=MIME_TYPE)(_answer_html)
    return RESOURCE_URI
