#!/usr/bin/env python3
"""Engine client + result rendering for the kb-rag MCP server.

This module is dependency-free (only stdlib) so it can be tested against the
real kb_engine.py without the `mcp` SDK installed. It spawns the engine's
`serve` daemon and forwards tool calls over its JSON-lines protocol.
"""
import asyncio
import collections
import json
import os
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent / "kb_engine.py"
#: 与 ENGINE 同一个对象，供调用方（server.py 的能力探测）表达"引擎是否存在"。
ENGINE_PATH = ENGINE
ENGINE_ORIGIN_ARG = "--kb-origin=mcp"   # 1.7.1 本地调用日志：来源=mcp
def _resolve_default_kb_root():
    """Resolve through kb_engine's shared config; fall back to legacy defaults if import fails."""
    try:
        root_dir = str(Path(__file__).resolve().parent.parent)
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)
        import kb_engine
        return kb_engine.resolve_kb_root(None, auto_init=True)
    except Exception:
        return os.environ.get("KB_RAG_ROOT") or str(Path.home() / ".kb-rag")


# Kept for callers/tests that import the constant; runtime code should call
# default_kb_root() so a later `root set` is observed without restarting.
DEFAULT_KB_ROOT = _resolve_default_kb_root()


def default_kb_root():
    return _resolve_default_kb_root()
# 默认用当前解释器（MCP 服务由哪个 Python 拉起就用哪个），避免裸 "python" 命中错误解释器；
# 可用 KB_RAG_PYTHON 显式覆盖。
PYTHON = os.environ.get("KB_RAG_PYTHON") or sys.executable

#: stderr 尾部保留的块数与单次读取字节数：8×4KB 上限，足够容纳一个 traceback 的结尾。
_STDERR_CHUNK = 4096
_STDERR_KEEP = 8


class EngineClient:
    """Async client for the resident kb_engine.py daemon (JSON-lines protocol)."""

    def __init__(self, engine_path=None, python=None):
        self.engine_path = str(engine_path or ENGINE)
        self.python = python or PYTHON
        self.proc = None
        self.lock = asyncio.Lock()
        # 引擎调用超时（#44）：旧实现无限等 —— 引擎挂死/死循环时，调用方只能等宿主的
        # tool_timeout（默认 3600s），期间没有任何可读错误。默认 1200s 是安全网，
        # 不是性能阀；大库入库可用 KB_ENGINE_TIMEOUT 显式放宽。
        try:
            self.timeout = float(os.environ.get("KB_ENGINE_TIMEOUT", "1200") or 1200)
        except ValueError:
            self.timeout = 1200.0
        self.seq = 0
        self._buf = b""
        # 引擎 stderr 的尾部。之前是 DEVNULL —— 缺依赖时引擎会在启动瞬间死掉，
        # 调用方只看到"exited unexpectedly"，没有任何可自诊断的信息。
        self._stderr_tail = collections.deque(maxlen=_STDERR_KEEP)
        self._stderr_task = None

    async def _drain_stderr(self, proc):
        """持续读走子进程 stderr（必须读，否则管道写满会把引擎阻塞住），只留尾部。"""
        try:
            while True:
                chunk = await proc.stderr.read(_STDERR_CHUNK)
                if not chunk:
                    return
                self._stderr_tail.append(chunk)
        except Exception:                                         # noqa: BLE001
            return

    def stderr_tail(self, limit=2000):
        """stderr 尾部的可读文本（最多 limit 字符）；没有内容时返回空串。"""
        data = b"".join(self._stderr_tail)
        if not data:
            return ""
        return data.decode("utf-8", errors="replace").strip()[-limit:]

    async def ensure(self):
        if self.proc is not None and self.proc.returncode is None:
            return
        self.proc = await asyncio.create_subprocess_exec(
            self.python, self.engine_path, "serve", ENGINE_ORIGIN_ARG,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._stderr_tail.clear()
        self._stderr_task = asyncio.ensure_future(self._drain_stderr(self.proc))

    def _death_reason(self):
        """引擎异常退出时的原因串：附 stderr 尾部，缺依赖这类问题能直接看出来。"""
        tail = self.stderr_tail()
        if not tail:
            return ""
        return "；引擎 stderr 尾部：%s" % tail

    async def _restart(self):
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        if self.proc is not None:
            try:
                self.proc.kill()
            except Exception:
                pass
            try:
                await self.proc.wait()
            except Exception:
                pass
            self.proc = None

    async def _readline(self):
        """Read one newline-delimited line with NO 64KB cap (engine responses can be large)."""
        while b"\n" not in self._buf:
            chunk = await self.proc.stdout.read(65536)
            if not chunk:
                line, self._buf = self._buf, b""
                return line
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line

    async def call(self, command, payload):
        async with self.lock:
            await self.ensure()
            self.seq += 1
            rid = self.seq
            req = json.dumps({"id": rid, "command": command, "payload": payload},
                             ensure_ascii=True)
            try:
                self.proc.stdin.write((req + "\n").encode("utf-8"))
                await self.proc.stdin.drain()
            except Exception as e:
                await self._restart()
                raise RuntimeError("kb engine daemon write failed: %s" % e) from e
            while True:
                try:
                    line = await asyncio.wait_for(self._readline(), timeout=self.timeout)
                except asyncio.TimeoutError:
                    await self._restart()
                    raise RuntimeError(
                        "kb engine 在 %.0fs 内没有响应（KB_ENGINE_TIMEOUT）；已重启引擎子进程"
                        % self.timeout) from None
                except Exception as e:
                    reason = self._death_reason()
                    await self._restart()
                    raise RuntimeError("kb engine daemon read failed: %s%s" % (e, reason)) from e
                if not line:
                    reason = self._death_reason()
                    await self._restart()
                    raise RuntimeError("kb engine daemon exited unexpectedly" + reason)
                try:
                    msg = json.loads(line.decode("utf-8"))
                except json.JSONDecodeError:
                    continue
                if msg.get("id") != rid:
                    continue
                if msg.get("ok") is not True:
                    raise RuntimeError("kb engine error: %s" % str(msg.get("error"))[:500])
                return msg.get("response", {})


def _authors_short(authors, n=3):
    if not authors:
        return None
    parts = [p.strip() for p in str(authors).split(";") if p.strip()]
    return "; ".join(parts[:n]) or None


def render_json(resp):
    return json.dumps(resp, ensure_ascii=False, default=str, indent=2)


def render_async(resp):
    """async_mode 提交结果：job_id + 轮询指引。"""
    if not isinstance(resp, dict):
        return str(resp)
    if resp.get("ok") is False:
        return "**后台入库启动失败**：%s" % resp.get("error")
    lines = ["**后台入库已启动**"]
    if resp.get("job_id"):
        lines.append("job_id：%s" % resp["job_id"])
    if resp.get("note"):
        lines.append(str(resp["note"]))
    lines.append("下一步：调用 kb_status(job_id=\"%s\") 轮询，直到 status=done 返回 totals。" % resp.get("job_id", ""))
    return "\n".join(lines)


def render_status(resp):
    """kb_status 结果：running 显进度 / done 复用入库汇总。"""
    if not isinstance(resp, dict):
        return str(resp)
    if resp.get("ok") is False:
        return "**查询失败**：%s" % resp.get("error")
    st = resp.get("status")
    if st == "error":
        lines = ["**后台任务失败** · job_id=%s" % resp.get("job_id")]
        if resp.get("error"):
            lines.append(str(resp["error"]))
        if resp.get("note"):
            lines.append(str(resp["note"]))
        return "\n".join(l for l in lines if l)
    if st == "done":
        result = resp.get("result")
        if isinstance(result, dict) and result.get("ok") is False:
            # cmd_ingest 入参错误（如空 paths）等：result.ok=False 不是成功，如实呈现失败原因
            lines = ["**后台任务未成功** · job_id=%s" % resp.get("job_id")]
            if result.get("error"):
                lines.append(str(result["error"]))
            if resp.get("error"):
                lines.append(str(resp["error"]))
            return "\n".join(l for l in lines if l)
        head = "**后台入库完成** · job_id=%s" % resp.get("job_id")
        if isinstance(result, dict):
            body = render_ingest(result)
            return head + "\n" + body if body else head
        return head
    if st == "running":
        prog = resp.get("progress") or {}
        lines = ["**后台入库运行中** · job_id=%s" % resp.get("job_id")]
        if "processed" in prog:
            lines.append("已处理 %s 个文件 · 错误 %s · 已生成 %s 块" % (
                prog.get("processed"), prog.get("errors", 0), prog.get("chunks", 0)))
        lines.append(str(resp.get("note") or "请稍后重查"))
        return "\n".join(lines)
    lines = ["**任务状态：%s**" % st]
    if resp.get("note"):
        lines.append(str(resp["note"]))
    return "\n".join(lines)


def render_ingest(resp):
    """Compact rolling view for ingest/zotero: one summary line + recent tail."""
    if not isinstance(resp, dict):
        return str(resp)
    # 失败信封先拦：引擎回 {"ok": false, "error": "paths is required…"} 时，旧实现照旧印
    # “**入库完成** · 新增 0 / 失败 0”，沉默地把失败包装成成功（2026-11-29 审计 #47）。
    # kb_zotero 复用同一渲染器，所以文案用中性的“未完成”。
    if resp.get("ok") is False:
        return "**未完成**：%s" % (resp.get("error") or "引擎未给出原因")
    totals = resp.get("totals") or {}
    files = resp.get("files") or []
    lines = []
    lines.append("**入库完成** · 新增 %s / 更新 %s / 跳过 %s / 重复 %s / 失败 %s" % (
        totals.get("added", 0), totals.get("updated", 0), totals.get("skipped", 0),
        totals.get("duplicates", 0), totals.get("errors", 0)))
    total_ms = resp.get("ms", 0) or 0
    timing = "%.1fs" % (total_ms / 1000) if total_ms >= 1000 else "%dms" % total_ms
    extra = []
    if resp.get("embedding"):
        extra.append(str(resp["embedding"]))
    if isinstance(totals.get("chunks"), int):
        extra.append("%d 块 / %d 向量" % (totals["chunks"], totals.get("vectors", 0)))
    lines.append("总耗时 %s%s" % (timing, (" · " + " · ".join(extra)) if extra else ""))
    if files:
        lines.append("")
        lines.append("**最近入库（滚动）**")
        tail = list(reversed(files[-8:]))
        icon = {"added": "✓", "skipped": "·", "duplicate": "≈", "error": "✗", "missing": "✗"}
        for f in tail:
            name = str(f.get("path") or "").replace("\\", "/").split("/")[-1]
            st = f.get("status", "·")
            ms = f.get("ms", 0) or 0
            lines.append("%s %s · %dms" % (icon.get(st, "·"), name, ms))
        if len(files) > len(tail):
            total_n = resp.get("files_total") or len(files)  # 截断后仍显示真实总数
            lines.append("（共 %d 个文件，仅显示最近 %d 条；完整统计见 kb_stats）" % (total_n, len(tail)))
    if resp.get("note"):
        lines.append(str(resp["note"]))
    return "\n".join(lines)


#: 引擎 ``browser_channel`` 的六种 state 里，四种要在首屏说清区别：
#: not_needed / ok 不告警；其余四种各有各的实话（P3-5）。
_BROWSER_STATE_TITLES = {
    "not_started": "浏览器通道未启动",
    "failed": "浏览器通道启动/运行失败",
    "disabled": "浏览器兜底已关闭",
    "skipped_budget": "浏览器兜底跳过",
}


def _browser_warning_title(bc):
    """``browser_channel.state`` → 首屏告警标题（不告警时返回 None）。

    为什么按 state 取文案：引擎有六种 state，旧实现只要 ``user_action_required`` 为真就
    统一印「浏览器通道未启动」——但 ``failed`` 是**启动过又崩了**、``disabled`` 是**主动/
    环境关闭**，把它们说成"未启动"会把用户引去排查错误的方向（评审 P3-5）。六态口径：
    ``not_started`` / ``failed`` / ``disabled`` / ``skipped_budget`` 各说各的；
    ``not_needed`` / ``ok`` 不制造假警报。DSH 半边（``npm-package/lib/index.js`` 的
    ``renderFetch``）用同一套标题，两面文案不许漂移。
    """
    if not isinstance(bc, dict):
        return None
    state = str(bc.get("state") or "").strip().lower()
    title = _BROWSER_STATE_TITLES.get(state)
    if title:
        return title
    if state in ("ok", "not_needed"):
        return None
    # 未知 state（新引擎/旧渲染器）：只有确实需要人动手时才提示，标题用中性说法。
    return "浏览器通道不可用" if bc.get("user_action_required") is True else None


def render_fetch(resp):
    """Compact kb_fetch view: downloaded/total + per-file status + Zotero reminder."""
    if not isinstance(resp, dict):
        return str(resp)
    # 失败信封先拦：identifiers=[] 等参数错曾被印成“**下载完成** · 0 / 0 篇”。
    if resp.get("ok") is False:
        return "**下载未完成**：%s" % (resp.get("error") or "引擎未给出原因")
    lines = []
    # 浏览器通道异常时先给结论：不是"这次没过验证"，也别让用户去找一个不存在的窗口。
    # 标题按 state 区分（见 _browser_warning_title），与 DSH 半边同口径。
    _bc = resp.get("browser_channel")
    title = _browser_warning_title(_bc)
    if title:
        lines.append("⚠ **%s** · %s" % (title, _bc.get("reason") or "原因未记录"))
        if _bc.get("hint"):
            lines.append("→ %s" % _bc["hint"])
        lines.append("")
    lines.append("**下载完成** · %s / %s 篇" % (resp.get("downloaded", 0), resp.get("total", 0)))
    if resp.get("target"):
        lines.append("保存到：%s" % resp["target"])
    for f in resp.get("files") or []:
        icon = "✓" if f.get("status") == "downloaded" else "✗"
        name = str(f.get("path") or "").replace("\\", "/").split("/")[-1] if f.get("path") else str(f.get("id") or "")
        lines.append("%s %s%s" % (icon, name, (" · " + str(f["error"])[:90]) if f.get("error") else ""))
    if resp.get("note"):
        lines.append("")
        lines.append(str(resp["note"]))
    # ingest=true 时引擎会回传入库结果；旧版本只读 downloaded/target/files/note，
    # 入库到底成了几篇完全不可见 —— 调用方以为只是下载，实际库已经变了。
    ing = resp.get("ingest")
    if isinstance(ing, dict):
        lines.append("")
        lines.append("**下载后已入库**")
        lines.append(render_ingest(ing))
    elif ing:
        lines.append("")
        lines.append("**下载后入库结果**：%s" % str(ing)[:500])
    return "\n".join(lines)


def render_stats(resp):
    """Compact kb_stats view: totals + recent tail, not the full recent list."""
    if not isinstance(resp, dict):
        return str(resp)
    lines = []
    lines.append("**知识库统计** · %s 文档 / %s 块 / %s 向量" % (
        resp.get("docs", 0), resp.get("chunks", 0), resp.get("vectors", 0)))
    if resp.get("db"):
        lines.append("数据库：%s" % resp["db"])
    recent = resp.get("recent") or []
    if recent:
        lines.append("")
        lines.append("**最近入库**")
        for r in recent[:10]:
            name = str(r.get("file") or "").replace("\\", "/").split("/")[-1]
            lines.append("- %s · %s · %s 块" % (name, r.get("year") or "-", r.get("chunks") or 0))
        if len(recent) > 10:
            lines.append("（共 %d 条，仅显示最近 10 条）" % len(recent))
    return "\n".join(lines)


def render_library(resp):
    """kb_library 的 markdown 摘要（字段与 DSH 卡片 ``renderLibrary`` 同构）。

    为什么不直接把引擎响应 JSON 吐出来：600 篇的库单次结果 88 KB、`files` 已截断到 500 条
    仍这么大（评审 P2-3），模型要吞一整面 JSON。这里只印**判断"这次生成得怎么样"所需的
    字段**：篇数 / 领域表 / 目录·目录页·索引表 / 未纳入前 5 条 / 落位方式 / 耗时；
    逐条落位路径留给 ``format=json``（或生成出来的 index.csv）。

    ``ok:false`` 必须返回人话（评审 P2-4）：引擎把参数错/库不存在包在 ``ok:false`` 里，
    旧实现当成功结果原样输出 JSON，调用方会把错误当数据。
    """
    if not isinstance(resp, dict):
        return str(resp)
    if resp.get("ok") is False:
        return "**目录树构建失败**：%s" % (resp.get("error") or "引擎未给出原因")
    action = str(resp.get("action") or "build").strip().lower()
    domains = resp.get("domains") if isinstance(resp.get("domains"), dict) else {}
    keys = list(domains)
    unc = resp.get("uncategorized") or 0
    docs = resp.get("docs") or 0
    lines = []
    if action in ("plan", "stats"):
        lines.append("**文献目录预览** · %s 篇 · %d 个领域 · 未归类 %s"
                     % (docs, len(keys), unc))
    else:
        head = "**文献目录已生成** · 落位 %s 篇 · %d 个领域 · 未归类 %s" % (
            resp.get("placed", docs), len(keys), unc)
        place = resp.get("place_mode")
        if isinstance(place, dict) and place:
            head += " · 落位 " + json.dumps(place, ensure_ascii=False, sort_keys=True)
        if isinstance(resp.get("ms"), (int, float)):
            head += " · %d ms" % resp["ms"]
        lines.append(head)
        if resp.get("target"):
            lines.append("- 目录：%s" % resp["target"])
        if resp.get("catalog_html"):
            lines.append("- 目录页：%s" % resp["catalog_html"])
        if resp.get("index_csv"):
            lines.append("- 索引表：%s" % resp["index_csv"])
        pruned = resp.get("pruned") if isinstance(resp.get("pruned"), list) else []
        if pruned:
            lines.append("- 清理上次残留：%d 个" % len(pruned))
    # 领域表：篇数 + 子领域计数（与 README/index.csv 同口径）。600 篇库也就十几行。
    rows = []
    for key in keys:
        info = domains.get(key) if isinstance(domains.get(key), dict) else {}
        subs = info.get("subdomains") if isinstance(info.get("subdomains"), dict) else {}
        sub_txt = "、".join("%s(%s)" % (k, v) for k, v in subs.items())
        rows.append("| %s | %s | %s |" % (info.get("label") or key, info.get("count", 0),
                                          sub_txt))
    if rows:
        lines.extend(["", "| 领域 | 篇数 | 子领域 |", "|---|---:|---|"] + rows)
    # 未纳入：用 skipped_total（引擎可能截断列表），UI 只给前 5 条 —— 防止 600 篇库里
    # "非 PDF / 源文件不存在"的长清单再把结果撑爆。
    skipped = resp.get("skipped") if isinstance(resp.get("skipped"), list) else []
    total_skipped = resp.get("skipped_total")
    if not isinstance(total_skipped, int):
        total_skipped = len(skipped)
    if skipped:
        lines.extend(["", "**未纳入 %d 个**（前 5 个）：" % total_skipped])
        for s in skipped[:5]:
            if not isinstance(s, dict):
                continue
            name = str(s.get("path") or "").replace("\\", "/").split("/")[-1]
            lines.append("- %s · %s" % (name, s.get("reason") or ""))
    if resp.get("prune_skipped"):
        lines.extend(["", str(resp["prune_skipped"])])
    if resp.get("note"):
        lines.extend(["", str(resp["note"])])
    if action not in ("plan", "stats"):
        lines.extend(["", "（逐条落位路径用 format=json；目录里的 index.csv / catalog.html "
                          "可直接打开查看。）"])
    return "\n".join(lines)


def _ref_nums(ns):
    """[4,5,6,9] -> '4–6, 9'（引文汇总行用）。"""
    nums = sorted(int(n) for n in ns if n is not None)
    parts, start, prev = [], None, None
    for x in nums:
        if start is None:
            start = prev = x
        elif x == prev + 1:
            prev = x
        else:
            parts.append(str(start) if start == prev else "%d–%d" % (start, prev))
            start = prev = x
    if start is not None:
        parts.append(str(start) if start == prev else "%d–%d" % (start, prev))
    return ", ".join(parts)


# ---------------------------------------------------------------- 证据层（1.7.0）
#
# 为什么 MCP 侧也必须印这些：误读的根因是"证据是半句话"——只给 snippet 时模型看不到
# 原句里的 presumed / expected，也看不到相邻段里的程序/条件上下文，
# 于是把程序终点读成目标条件。DSH 半边（npm-package/lib/index.js 的 renderSources）已经印了
# 原句/上下文/整段/相邻块/定位 + 数值分歧；MCP 是独立交付面，口径必须一致。


def _one_line(text, limit):
    """单行化 + 截断：证据行都是单行输出，原文里的换行会把 markdown 列表打断。"""
    return " ".join(str(text or "").split())[:limit]


def _flag_text(flags):
    """引擎给的是机器标签（[数值] / [推断性措辞] / [邻近句推断]）：原样贴回，不翻译、不筛选。"""
    if not isinstance(flags, list):
        return ""
    items = [str(f).strip() for f in flags if isinstance(f, str) and str(f).strip()]
    return (" " + " ".join(items)) if items else ""


def _neighbor_page(p):
    """相邻块页码是 [起,止]（PDF 物理页）；单页时不要印成 'p.5–5'。"""
    if not isinstance(p, list) or not p:
        return ""
    a = p[0]
    if a is None or a == "":
        return ""
    b = p[1] if len(p) > 1 else a
    return "p.%s" % a if (b is None or b == a) else "p.%s–%s" % (a, b)


def _evidence_lines(r):
    """每条来源的证据升级行，顺序与 DSH 半边 evidenceDetailLines 一致。

    字段可能全部缺省（老引擎）：缺省即不打印，保持向后兼容。
    """
    out = []
    if not isinstance(r, dict):
        return out
    quote = r.get("quote") if isinstance(r.get("quote"), str) else ""
    quote = quote.strip()
    if quote:
        # flags 贴在原句同一行尾：「作者推断」与「实测数字」因此一眼可分
        out.append("❝ 原句：" + _one_line(quote, 600) + _flag_text(r.get("flags")))
    ctx = r.get("context") if isinstance(r.get("context"), str) else ""
    ctx = ctx.strip()
    # context 通常包含 quote 本身：与 quote 相同（或等价）时不再重复占 token
    if ctx and _one_line(ctx, 600) != _one_line(quote, 600):
        out.append("↳ 上下文：" + _one_line(ctx, 400))
    para = r.get("paragraph") if isinstance(r.get("paragraph"), str) else ""
    if para.strip():
        out.append("¶ 原文段落：" + _one_line(para, 700))
    nbrs = r.get("neighbors") if isinstance(r.get("neighbors"), list) else []
    for nb in nbrs[:2]:
        if not isinstance(nb, dict):
            continue
        where = " ".join(x for x in [
            ("§" + str(nb.get("section"))) if nb.get("section") else "",
            _neighbor_page(nb.get("page"))] if x)
        body = _one_line(nb.get("text"), 240) if nb.get("text") else ""
        if not body and not where:
            continue
        seq = nb.get("seq")
        out.append("↳ 相邻段：" + ((where + " — ") if where else "") + body
                   + (("（seq=%s）" % seq) if isinstance(seq, int) else ""))
    loc = r.get("locator") if isinstance(r.get("locator"), str) else ""
    if loc.strip():
        out.append("↳ 定位：" + _one_line(loc, 240))
    id_bits = []
    if isinstance(r.get("doc_id"), int):
        id_bits.append("doc_id=%s" % r["doc_id"])
    if isinstance(r.get("seq"), int):
        id_bits.append("seq=%s" % r["seq"])
    if id_bits:
        out.append("↳ 索引：" + " · ".join(id_bits))
    return out


def _conflict_lines(resp):
    """顶层数值分歧（同单位多来源不一致）：印在来源列表**之前**。

    模型自上而下读，先看到"这里有两套数"才不会把两篇的数拼成一句结论。
    """
    out = []
    conflicts = resp.get("conflicts") if isinstance(resp, dict) else None
    if not isinstance(conflicts, list) or not conflicts:
        return out
    out.append("⚠ 数值分歧（同单位多来源不一致，回答中必须并列说明，不得合并成一个数）")
    for c in conflicts[:3]:
        if not isinstance(c, dict):
            continue
        unit = str(c.get("unit") or "同单位").strip() or "同单位"
        values = [str(v) for v in (c.get("values") or [])]
        sources = [str(x) for x in (c.get("sources") or [])]
        if values and len(sources) == len(values):
            # 一一对应：852–934（Majumder 2025）| 957（RSC Adv 2020）
            body = " | ".join("%s（%s）" % (v, src) for v, src in zip(values, sources))
        elif values:
            body = " / ".join(values) + (("（" + "、".join(sources) + "）") if sources else "")
        else:
            body = "、".join(sources)
        spread = c.get("spread_pct")
        tail = (" · 相差 %d%%" % round(spread)) if isinstance(spread, (int, float)) else ""
        out.append("- %s：%s%s" % (unit, body, tail))
    return out


def _push_refs(lines, resp):
    """参考文献块（引擎已按 evidence 下标拼好）贴到工具结果末尾。

    编号＝evidence 序号，与正文引用块 [n] 同源：MCP 侧不重排、不重拼，避免三个渲染面各写
    一套格式而漂移（历史上「两半边漂移」已经吃过一次亏）。
    """
    block = resp.get("reference_block") if isinstance(resp, dict) else None
    if isinstance(block, str) and block.strip():
        lines.append("")
        lines.append(block.strip())
    return lines


def _push_source_note(lines, resp):
    """来源声明：引擎按本次检索拼好的 `source_note`，回答最后一行照抄。

    数字（库内多少篇 / 命中多少 / 多少高度相关）由引擎算 —— 让模型自己数，等于给它一次
    编数字的机会。
    """
    note = resp.get("source_note") if isinstance(resp, dict) else None
    if isinstance(note, str) and note.strip():
        lines.append("")
        lines.append("**回答最后一行必须逐字写**：" + note.strip()
                     + "（有超出库内证据的推断时，在句末加「推断部分为模型补充」）")
    return lines


def render_sources(resp):
    """Render search/rag results as markdown (port of the DSH renderSources)."""
    if not isinstance(resp, dict):
        return str(resp)
    # 失败信封先拦：引擎回 {"ok": false, "error": "未知 mode…"} 且没有 items 时，
    # 旧实现会印“知识库没有返回任何片段”——把“参数错”说成“库内无资料”，
    # 用户于是去补充库，而不是去改参数（2026-11-29 审计 #51）。
    if resp.get("ok") is False:
        return "**检索失败**：%s" % (resp.get("error") or "引擎未给出原因")
    items = resp.get("evidence") or resp.get("results") or []
    if not items:
        # 空结果 = 配置问题（库空 / 过滤过严），不是“库内无资料”的判定结论。
        # 这里必须给人话：直接把 resp 原样 JSON 吐给模型时，首装后第一次检索
        # （库还是空的）拿到的就是一坨带 ok/kb_root/engine 内部字段的 JSON。
        lines = ["**知识库没有返回任何片段**"]
        note = resp.get("note")
        if isinstance(note, str) and note.strip():
            lines.append(note)
            if "kb_ingest" not in note:
                lines.append("先用 kb_ingest 入库，或放宽 filters / 换英文术语串重试。")
        else:
            lines.append("先用 kb_ingest 入库，或放宽 filters / 换英文术语串重试；"
                         "kb_stats 可以确认库里有多少篇。")
        return "\n".join(lines)
    lines = []
    lines.append("**知识库来源 Top-%d**" % len(items))
    # 语言提示（引擎零成本检测）：query 含 CJK 且库内中文占比极低时给出改写建议，
    # 引擎按原样检索、不翻译，所以这条只提示、不改变结果。
    if isinstance(resp.get("lang_note"), str) and resp["lang_note"]:
        lines.append("提示：" + resp["lang_note"])
    # 查询/详细双模式：quick 压缩输出（无引文链/关联文献、短片段），deep 全量
    depth = resp.get("depth")
    quick = depth == "quick"
    # score 仅在精排后显示（bge 余弦相似度可校准；RRF 融合分无绝对含义，显示反而误导）
    score_note = " · score %s" if resp.get("reranker") else ""
    meta = []
    if quick:
        meta.append("快速检索")
    elif depth == "deep":
        meta.append("深度检索（deep）")
    if resp.get("reranker"):
        meta.append("精排 " + str(resp["reranker"]).split(" ")[0])
    if resp.get("cached") is True:
        meta.append("缓存命中")
    if isinstance(resp.get("ms"), (int, float)):
        meta.append("%dms" % resp["ms"])
    if resp.get("strict") is True:
        meta.append("严格模式")
    # 库规模：让读工具结果的人一眼看到"这次真的在查这个库"，而不是只有一个标题列表。
    if isinstance(resp.get("library_docs"), int):
        meta.append("库内 %d 篇" % resp["library_docs"])
    # 耗时拆分：召回（嵌入）与精排（模型推理）分开报，用户能判断慢在哪一段。
    _tim = resp.get("timing") if isinstance(resp.get("timing"), dict) else {}
    if isinstance(_tim.get("recall_ms"), int):
        meta.append("召回 %dms" % _tim["recall_ms"])
    if isinstance(_tim.get("rerank_ms"), int):
        meta.append("精排 %dms" % _tim["rerank_ms"])
    if meta:
        lines.append(" · ".join(meta))
    # 数值分歧放在来源列表**之前**：先让模型看到"有两套数"，再读各条来源。
    conflicts = _conflict_lines(resp)
    if conflicts:
        lines.append("")
        lines.extend(conflicts)
    for i, r in enumerate(items, 1):
        title = str(r.get("title") or r.get("file") or "")
        doi = r.get("doi") if isinstance(r.get("doi"), str) and r["doi"] else None
        t = "[%s](https://doi.org/%s)" % (title, doi) if doi else title
        loc = None
        # 页码是"快速定位"的首选锚点（PDF 物理页，可 Zotero ?page=N 跳页）；段落号降级辅助。
        # 每一项都走 .get：引擎的 evidence 并不保证带 section（例如只命中页码的块），
        # 旧实现 r["section"] 直接 KeyError，整个 markdown 渲染器抛异常（审计 #57）。
        page = r.get("page")
        sec = r.get("section")
        if isinstance(page, list) and len(page) == 2 and all(isinstance(x, int) for x in page):
            a, b = page
            span = ("p.%d" % a) if a == b else ("p.%d–%d" % (a, b))
            loc = ("§%s · %s" % (sec, span)) if sec else span
        else:
            para = r.get("para")
            if isinstance(para, list) and len(para) == 2 and all(isinstance(x, int) for x in para):
                a, b = para
                span = ("第 %d 段" % a) if a == b else ("第 %d–%d 段" % (a, b))
                loc = ("§%s %s" % (sec, span)) if sec else span
            elif sec:
                loc = "§" + str(sec)
        rest = [x for x in [_authors_short(r.get("authors")), r.get("year"),
                             r.get("journal"), loc] if x]
        lines.append("")
        lines.append("%d. %s%s" % (i, t, (" — " + " · ".join(map(str, rest))) if rest else ""))
        if r.get("snippet"):
            lines.append("> " + str(r["snippet"])[:200 if quick else 280].replace("\n", " "))
        # 证据升级行必须放在 quick 的 continue **之前**：quick 档也能显式传 detail=true，
        # 而"半句话证据"正是数字被读错的根因。
        lines.extend(_evidence_lines(r))
        if quick:
            # 快速检索：不带图注/引文链/搜索串，只留来源与片段；无 DOI 时补文件名供引用
            if not doi and r.get("file"):
                lines.append("无 DOI · 文件：%s" % r["file"])
            continue
        if isinstance(r.get("figure"), str) and r["figure"]:
            lines.append("↳ 图注坐标: " + str(r["figure"])[:220])
        # 引文关联：本证据的参考文献条目；库内命中（[库内]）优先展示，未命中折叠到汇总行
        cites = r.get("citations")
        if isinstance(cites, list) and cites:
            hits = [c for c in cites if isinstance(c.get("lib"), dict)]
            others = [c for c in cites if not isinstance(c.get("lib"), dict)]
            lines.append("↳ 引文补充（本证据的参考文献；[库内]=已在库内，可检索引用）" if hits
                         else "↳ 引文补充（本证据的参考文献，供补库/深读）")
            for c in hits[:5] + others[:3]:
                lines.append("  · [Ref %s] %s" % (c.get("n"), str(c.get("text") or "")[:150]))
                lib = c.get("lib")
                if isinstance(lib, dict):
                    lt = str(lib.get("title") or "")
                    ldoi = lib.get("doi") if isinstance(lib.get("doi"), str) and lib.get("doi") else None
                    if ldoi:
                        lt = "[%s](https://doi.org/%s)" % (lt, ldoi)
                    lmeta = " · ".join(str(x) for x in [
                        _authors_short(lib.get("authors")), lib.get("year"),
                        lib.get("journal")] if x)
                    tail = "（即本证据的 Ref %s，可检索引用）" % c.get("n")
                    if lib.get("zotero_key"):
                        tail += " · [Zotero 打开](zotero://open-pdf/library/items/%s)" % lib["zotero_key"]
                    lines.append("    [库内] %s%s%s" % (
                        lt, ("（%s）" % lmeta) if lmeta else "", tail))
            rest = hits[5:] + others[3:]
            if rest:
                lines.append("  ↳ 另有 %d 条引文未展开（Ref %s），补库时可按编号定位" % (
                    len(rest), _ref_nums([c.get("n") for c in rest])))
        if doi:
            lines.append("[DOI %s](https://doi.org/%s)%s" % (
                doi, doi, score_note % r.get("score") if score_note else ""))
        else:
            lines.append("无 DOI%s · 文件：%s" % (
                score_note % r.get("score") if score_note else "", r.get("file") or ""))
            if isinstance(r.get("search"), str) and r["search"]:
                lines.append("↳ 搜索串（Scholar 可复制）: " + str(r["search"])[:200])
    if quick:
        lines.append("")
        lines.append("（快速检索：直接输出查到的信息即可，一两句作答，不展开分析；需深度调研时用 depth=deep 重查）")
        return "\n".join(_push_source_note(_push_refs(lines, resp), resp))
    related = resp.get("related") or []
    if related:
        lines.append("")
        lines.append("**关联文献（可作补充建议）**")
        for r in related:
            title = str(r.get("title") or r.get("file") or "")
            doi = r.get("doi") if isinstance(r.get("doi"), str) and r["doi"] else None
            t = "[%s](https://doi.org/%s)" % (title, doi) if doi else title
            rest = [x for x in [_authors_short(r.get("authors"), 2), r.get("year"), r.get("journal")] if x]
            lines.append("- %s%s（%s）" % (
                t, (" — " + " · ".join(map(str, rest))) if rest else "",
                r.get("reason") or "内容相关"))
    return "\n".join(_push_source_note(_push_refs(lines, resp), resp))


# ---------------------------------------------------------------- kb_web（1.7.0）
#
# 网络匹配清单：**只服务"要不要补库"这个判断**，不下载、不入库。与 DSH 半边的 renderWeb 同构
# （同一份措辞、同样的 180 字摘要与搜索入口），否则同一次调用在两个交付面上会读起来像两件事。

_WEB_ENTRY_ORDER = (("scholar", "Scholar"), ("pubmed", "PubMed"), ("arxiv", "arXiv"),
                    ("crossref", "Crossref"), ("openalex", "OpenAlex"))


def _web_entries(urls):
    """搜索入口一行（有链接就做成 markdown 链接，没有就只写名字）。"""
    src = urls if isinstance(urls, dict) else {}
    parts = []
    for key, label in _WEB_ENTRY_ORDER:
        href = src.get(key)
        parts.append("[%s](%s)" % (label, href) if isinstance(href, str) and href else label)
    return "搜索入口：" + " / ".join(parts)


def _web_authors(item):
    authors = item.get("authors") if isinstance(item.get("authors"), list) else []
    names = [a for a in authors if isinstance(a, str) and a]
    return "; ".join(names[:3])


def _web_errors(errors):
    return "、".join("%s（%s）" % (str(e.get("source") or "?"),
                                  str(e.get("error") or "失败")[:80])
                    for e in errors if isinstance(e, dict))


def render_web(resp):
    """kb_web 的 markdown 视图（与 DSH renderWeb 同构，契约 §10.4）。"""
    if not isinstance(resp, dict):
        return str(resp)
    items = resp.get("results") if isinstance(resp.get("results"), list) else []
    errors = resp.get("errors") if isinstance(resp.get("errors"), list) else []
    if resp.get("ok") is False:
        lines = ["**网络检索失败**：%s" % str(resp.get("error") or "引擎未给出原因")[:200]]
        for e in errors:
            if isinstance(e, dict):
                lines.append("· %s：%s" % (str(e.get("source") or "?"), str(e.get("error") or "失败")[:160]))
        lines.append("")
        lines.append(_web_entries(resp.get("search_urls")))
        return "\n".join(lines)
    head = "**网络匹配 · %d 条**" % len(items)
    if isinstance(resp.get("ms"), (int, float)):
        head += " · %dms" % resp["ms"]
    sources = resp.get("sources") if isinstance(resp.get("sources"), list) else []
    if sources:
        head += " · 源 " + "/".join(str(s) for s in sources)
    lines = [head]
    if not items:
        lines.append("")
        query = resp.get("query") if isinstance(resp.get("query"), str) else ""
        lines.append("网络检索没有匹配到文献" + ("（query：%s）" % query[:80] if query else "")
                     + "。换 2–3 个更宽的英文术语重试，或用下面的搜索入口人工确认。")
    for i, r in enumerate(items, 1):
        if not isinstance(r, dict):
            continue
        doi = r.get("doi") if isinstance(r.get("doi"), str) and r["doi"] else None
        title = str(r.get("title") or "(无标题)")[:200]
        meta = [x for x in [_web_authors(r), r.get("year"), r.get("venue")] if x]
        lines.append("")
        lines.append("%d. %s%s" % (i, "[%s](https://doi.org/%s)" % (title, doi) if doi else title,
                                   (" — " + " · ".join(str(m) for m in meta)) if meta else ""))
        bits = []
        if doi:
            bits.append("DOI " + doi)
        if isinstance(r.get("citations"), int):
            bits.append("被引 %d" % r["citations"])
        if isinstance(r.get("source"), str) and r["source"]:
            bits.append("源 " + r["source"])
        if isinstance(r.get("oa_pdf"), str) and r["oa_pdf"]:
            bits.append("OA PDF：[PDF](%s)" % r["oa_pdf"])
        if bits:
            lines.append("   " + " · ".join(bits))
        abstract = " ".join(str(r.get("abstract") or "").split())
        if abstract:
            lines.append("   摘要：" + abstract[:180])
    if errors:
        lines.append("")
        lines.append("部分来源失败：" + _web_errors(errors))
    lines.append("")
    lines.append(_web_entries(resp.get("search_urls")))
    if items:
        lines.append("")
        lines.append("下一步：把要引用的条目用 kb_fetch({identifiers:[<DOI>], ingest:true}) 补进库，"
                     "再 kb_search 引用原文；本工具只做匹配，不下载、不入库。")
    return "\n".join(lines)
