"""MCP 渲染层（format 分发 / 终端卡片 / 宽度与降级）。

背景：`mcp-server/` 只输出一种文本（markdown）。Codex 这类 TUI/桌面宿主没有 markdown
渲染器，所以要有一层「同一份结果、三种形态」的适配。本套件盯四件事：

  1. **markdown 回归基线**：`format=markdown`（以及 `auto` 在非 TTY 下）必须与现有
     渲染器**逐字相同**——用 `engine_client` 的同一个函数当 oracle，比字符串快照更硬；
  2. **宽度不变量**：`KB_MCP_WIDTH=60` 时任何一行显示宽度 ≤ 60（CJK 按 2 列算）；
  3. **降级**：cp936 控制台、无色环境都不许抛异常，且不夹带控制台编不出来的字符；
  4. **容错**：空结果 / 单命中 / 多命中 / None / 缺字段，渲染函数一律不抛。

文件名同时含 mcp 与 render，所以 `--only mcp` 与 `--only render` 都会选中它；缺 mcp SDK
时只跳过「server 层」那一段（渲染层本身纯标准库，照样跑）。
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MCP = REPO / "mcp-server"

SUITE = {"id": "render", "title": "MCP 渲染层（format 分发/终端卡片/宽度/降级）",
         "tags": ["fast"], "needs_models": False}


# ── 合成样例（题材与占位符按仓库约定：石墨烯 + 10.5555 假 DOI，不用真实文献）──
SEARCH = {
    "ok": True, "depth": "deep", "reranker": "BAAI/bge-reranker-base", "ms": 386,
    "cached": True,
    "conflicts": [{"unit": "°C", "values": ["760", "830"],
                   "sources": ["Author A (2026)", "Author B (2025)"], "spread_pct": 9.2}],
    "evidence": [
        {"title": "Chemical vapour deposition of graphene on copper substrates and "
                  "domain coalescence kinetics",
         "year": 2024, "authors": "Author A; Author B; Author C; Author D",
         "journal": "Carbon", "doi": "10.5555/12345678",
         "section": "Results", "page": [4, 5], "score": 0.98,
         "flags": ["[数值]", "[邻近句推断]"],
         "snippet": "graphene domains nucleate on the copper surface and coalesce into "
                    "a continuous film at a growth rate of about 2 um/min",
         "quote": "This allowed us to use an initial growth temperature of 620 °C, "
                  "well below the transition temperature.",
         "context": "By adding methane to the copper surface the growth rate can be "
                    "increased as can be presumed from the phase diagram.",
         "locator": "Chemical vapour deposition of graphene on copper substr · 2024 · "
                    "§Results · p.4 · seq=12",
         "citations": [
             {"n": 4, "text": "Author C, et al. Carbon 48, 1234 (2010)",
              "lib": {"title": "Synthetic notes on graphene nucleation",
                      "authors": "Author C", "year": 2010, "journal": "Carbon"}},
             {"n": 9, "text": "Author D - growth kinetics model"}]},
        {"title": "Raman thickness mapping of graphene on copper", "year": 2005,
         "authors": "Author E; Author F", "journal": "Carbon",
         "section": "Body", "page": [2, 2], "score": 0.61,
         "snippet": "the 2D band shifts with the number of layers, which makes Raman "
                    "spectroscopy a reliable thickness probe"},
    ],
    "related": [{"title": "Synthetic Raman guide for graphene layers",
                 "authors": "Author G", "year": 2020, "reason": "主题相似"}],
}

STATS = {"docs": 195, "chunks": 4021, "vectors": 4021, "db": "/tmp/kb/kb.sqlite",
         "recent": [{"file": "/tmp/kb/pdfs/graphene-CVD.pdf", "year": 2024, "chunks": 42},
                    {"file": "/tmp/kb/pdfs/graphene-raman.pdf", "year": 2023, "chunks": 31}]}

JOB = {"status": "running", "job_id": "abc123",
       "progress": {"processed": 3, "errors": 0, "chunks": 120}, "note": "请稍后重查"}


def _import_render():
    """加载渲染层（纯标准库，缺 mcp SDK 也能跑）。"""
    if str(MCP) not in sys.path:
        sys.path.insert(0, str(MCP))
    import render_terminal                                   # noqa: PLC0415
    return render_terminal


def _load_server(modname="kb_mcp_server_render_under_test"):
    """按路径加载 server.py（注册期会往 stderr 打日志，别污染测试输出）。"""
    sys.path.insert(0, str(MCP))
    spec = importlib.util.spec_from_file_location(modname, MCP / "server.py")
    mod = importlib.util.module_from_spec(spec)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        spec.loader.exec_module(mod)
    return mod


class _FakeTTY(object):
    """假控制台：只给 detect() 需要的两个属性（encoding / isatty）。"""

    def __init__(self, encoding, tty=True):
        self.encoding = encoding
        self._tty = tty

    def isatty(self):
        return self._tty


def _widths(text, rt):
    return [rt.display_width(line) for line in str(text).splitlines()]


def _max_width(text, rt):
    widths = _widths(text, rt)
    return max(widths) if widths else 0


def run(ctx):
    rt = _import_render()

    # ── ① 显示宽度：CJK 2 列、ANSI 0 列 ────────────────────────────────
    ctx.check("display_width：中文按 2 列", rt.display_width("石墨烯") == 6,
              rt.display_width("石墨烯"))
    ctx.check("display_width：ANSI 转义不占列",
              rt.display_width("\x1b[1;36mab\x1b[0m") == 2,
              rt.display_width("\x1b[1;36mab\x1b[0m"))
    ctx.check("display_width：中英混排", rt.display_width("CVD 铜箔") == 8,
              rt.display_width("CVD 铜箔"))

    # ── ② detect()：默认宽度 100、钳制 40–200、非法值回落 ────────────────
    ctx.check("detect 默认宽度 100", rt.detect(env={}).width == 100, rt.detect(env={}).width)
    ctx.check("detect 下限钳制到 40", rt.detect(width=10, env={}).width == 40)
    ctx.check("detect 上限钳制到 200", rt.detect(width=500, env={}).width == 200)
    ctx.check("detect 非法 KB_MCP_WIDTH 回落默认",
              rt.detect(env={"KB_MCP_WIDTH": "abc"}).width == 100)

    # ── ③ 折行：任意宽度下不超宽，且不把标点甩到行首 ────────────────────
    long_cjk = ("石墨烯在铜箔上成核并长大，随后连成连续薄膜；Raman 2D 峰随层数移动，"
                "因此可用来判断层数，测量误差主要来自衬底信号。") * 2
    bad = []
    for w in (40, 46, 60, 80, 100):
        for line in rt.wrap_width(long_cjk, w, initial="  "):
            if rt.display_width(line) > w:
                bad.append((w, line[:20], rt.display_width(line)))
    ctx.check("wrap_width 任意宽度不超宽", not bad, bad[:2])
    ctx.check("wrap_width 不把「，」甩到行首",
              all(not ln.lstrip().startswith(("，", "。", "、"))
                  for w in (40, 60) for ln in rt.wrap_width(long_cjk, w)),
              [ln[:12] for w in (40, 60) for ln in rt.wrap_width(long_cjk, w)
               if ln.lstrip().startswith("，")][:2])

    # ── ④ 宽度不变量：KB_MCP_WIDTH=60（契约验收口径）────────────────────
    old_env = {k: os.environ.get(k) for k in ("KB_MCP_WIDTH", "KB_MCP_COLOR",
                                              "KB_MCP_UNICODE")}
    os.environ["KB_MCP_WIDTH"] = "60"
    os.environ["KB_MCP_COLOR"] = "0"
    try:
        cases = {
            "搜索·空": rt.render_search_terminal({"hits": []}),
            "搜索·单命中": rt.render_search_terminal(
                {"depth": "quick", "evidence": SEARCH["evidence"][:1]}),
            "搜索·多命中": rt.render_search_terminal(SEARCH),
            "问答·多命中": rt.render_rag_terminal(SEARCH),
            "问答·空": rt.render_rag_terminal({"evidence": []}),
            "统计": rt.render_stats_terminal(STATS),
            "任务状态": rt.render_status_terminal(JOB),
        }
        over = {k: _max_width(v, rt) for k, v in cases.items() if _max_width(v, rt) > 60}
        ctx.check("KB_MCP_WIDTH=60：所有形态任意行显示宽度 ≤ 60", not over, over)
        ctx.check("KB_MCP_WIDTH=60：卡片确实按 60 列画（有行恰好 60）",
                  any(_max_width(v, rt) == 60 for v in cases.values()),
                  {k: _max_width(v, rt) for k, v in cases.items()})
        ctx.check("KB_MCP_COLOR=0：输出不含 ANSI",
                  all("\x1b[" not in v for v in cases.values()))

        # ── ⑤ 语义一致性：编号 / 分数条 / 数值分歧 / 提示行 ────────────────
        multi = cases["搜索·多命中"]
        ctx.check("搜索卡片标题行是「kb_search · depth · 命中 N 块」",
                  "kb_search · deep · 命中 2 块" in multi,
                  multi.splitlines()[0][:60])
        ctx.check("搜索卡片按 [n] 编号且与 evidence 下标一致",
                  "[1] Chemical" in multi and "[2] Raman" in multi)
        ctx.check("搜索卡片带定位行（章节/页码）", "§Results · p.4–5" in multi)
        ctx.check("分数条存在且是 8 格", "█" in multi and "████████" in multi,
                  [l for l in multi.splitlines() if "█" in l][:1])
        ctx.check("数值分歧印在第一条证据之前",
                  multi.index("数值分歧") < multi.index("[1] Chemical"))
        ctx.check("搜索卡片底部提示指向另一档 depth",
                  "depth=quick" in multi
                  and "depth=deep" in cases["搜索·单命中"])
        ctx.check("搜索卡片声明与 markdown 事实集合相同",
                  "format=markdown 相同" in multi)
        ctx.check("问答卡片有「── 证据 ──」脚注区", "── 证据 ──" in cases["问答·多命中"])
        ctx.check("问答卡片引文关联用二级分隔线", "引文关联" in cases["问答·多命中"])
        rag_body = rt.render_rag_terminal(dict(
            SEARCH, answer="铜箔上石墨烯成核[1]。\n\n| 参数 | 值 |\n|---|---|\n| 速率 | 2 |"))
        ctx.check("问答卡片逐字保留答案正文（含 markdown 表格）",
                  "| 参数 | 值 |" in rag_body and "铜箔上石墨烯成核[1]。" in rag_body)
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ── ⑥ 降级：cp936 控制台 / 无色 ──────────────────────────────────────
    gbk = _FakeTTY("cp936")
    utf = _FakeTTY("utf-8")
    ctx.check("cp936 控制台 → 降级 ASCII 框线", rt.detect(env={}, stream=gbk).unicode is False,
              rt.detect(env={}, stream=gbk))
    ctx.check("utf-8 控制台 → 保留 Unicode 框线", rt.detect(env={}, stream=utf).unicode is True,
              rt.detect(env={}, stream=utf))
    ctx.check("KB_MCP_UNICODE=1 可强制 Unicode（MCP 传输本身是 UTF-8）",
              rt.detect(env={"KB_MCP_UNICODE": "1"}, stream=gbk).unicode is True)
    ctx.check("非 TTY 一律不上色",
              rt.detect(env={}, stream=_FakeTTY("utf-8", tty=False)).color is False)

    saved_stdout = sys.stdout
    sys.stdout = gbk
    try:
        os.environ["KB_MCP_WIDTH"] = "60"
        ascii_out = rt.render_search_terminal(SEARCH)
        ascii_rag = rt.render_rag_terminal(SEARCH)
    finally:
        sys.stdout = saved_stdout
        os.environ.pop("KB_MCP_WIDTH", None)
    cb = rt._UNICODE_BOX
    ctx.check("降级后不使用 Unicode 框线",
              not any(ch in ascii_out for ch in (cb["h"], cb["v"], cb["tl"], "█", "░")))
    ctx.check("降级输出可被 cp936 编码（不会在控制台抛 UnicodeEncodeError）",
              all(_encodable(text, "cp936") for text in (ascii_out, ascii_rag)),
              _first_unencodable(ascii_out, "cp936"))
    ctx.check("降级模式仍保留 ASCII 分数条", "#" in ascii_out or "-" in ascii_out)

    # ── ⑦ 容错：None / 缺字段 / 类型不对 ─────────────────────────────────
    weird = [
        None, {}, [], {"hits": []}, {"evidence": None}, {"evidence": [{}]},
        {"depth": 3, "evidence": [{"title": None, "year": "n/a", "page": "p4",
                                   "score": "high", "flags": "x", "snippet": 42}]},
        {"ok": False, "error": "query is required"},
        {"conflicts": "nope", "related": "nope", "evidence": ["x", 1, None]},
    ]
    fns = (rt.render_search_terminal, rt.render_rag_terminal,
           rt.render_stats_terminal, rt.render_status_terminal)
    failures = []
    for fn in fns:
        for data in weird:
            try:
                out = fn(data)
                if not isinstance(out, str) or not out.strip():
                    failures.append((fn.__name__, type(data).__name__, "空输出"))
            except Exception as e:                            # noqa: BLE001
                failures.append((fn.__name__, str(data)[:30], "%s: %s" % (type(e).__name__, e)))
    ctx.check("四个渲染入口对 None/空/脏字段都不抛且有输出", not failures, failures[:3])

    # ── ⑧ server 层：format 参数 / 基线 / 版本（缺 mcp SDK 则跳过）────────
    try:
        import mcp as _mcp_sdk                               # noqa: F401
        from importlib.metadata import version as _dist_version
        if int(_dist_version("mcp").split(".")[0]) >= 2:
            ctx.skip("当前环境是 mcp 2.x（FastMCP → MCPServer）；server.py 按 1.x 编写")
    except ImportError:
        ctx.skip("没装 mcp SDK（pip install 'mcp<2'）")

    server = _load_server()
    pkg_version = json.loads((REPO / "npm-package" / "package.json")
                             .read_text(encoding="utf-8")).get("version")
    ctx.check("serverInfo.version 报插件版本（不是 MCP SDK 版本）",
              server.SERVER_VERSION == pkg_version,
              "%s vs %s" % (server.SERVER_VERSION, pkg_version))
    init_opts = server.mcp._mcp_server.create_initialization_options()
    ctx.check("initialize 结果里的 server_version 就是插件版本",
              init_opts.server_version == pkg_version, init_opts.server_version)

    async def _schemas():
        return await server.mcp.list_tools()

    tools = {t.name: t.model_dump(by_alias=True, exclude_none=True)
             for t in asyncio.run(_schemas())}
    want = ("kb_search", "kb_rag", "kb_stats", "kb_mcp_status")
    missing = [n for n in want
               if "format" not in ((tools.get(n) or {}).get("inputSchema", {})
                                   .get("properties") or {})]
    ctx.check("四个展示工具的 inputSchema 都有 format", not missing, missing)
    ctx.check("format 的 schema 默认值是 auto",
              all((tools[n]["inputSchema"]["properties"]["format"].get("default") == "auto")
                  for n in want if n in tools))
    ctx.check("工具 schema 封口 additionalProperties（未知参数名会报错而不是被静默丢弃）",
              all(t.get("inputSchema", {}).get("additionalProperties") is False
                  for t in tools.values()),
              [n for n, t in tools.items()
               if t.get("inputSchema", {}).get("additionalProperties") is not False])
    ctx.check("13 个引擎工具 + 诊断工具都还注册着（隔离口径未变）",
              len(tools) == 14 and "kb_mcp_status" in tools, len(tools))

    # markdown 基线：用 engine_client 的**原函数**（render_sources / render_stats）当 oracle。
    # 不写期望字符串——只有「同一个函数对同一份响应逐字相等」才排除了排版层被悄悄改动的可能。
    from engine_client import render_sources, render_stats, render_json
    async def _stub(command, payload):
        return dict(SEARCH) if command in ("search", "rag") else dict(STATS)

    real_call = server.engine.call
    server.engine.call = _stub
    try:
        async def _run():
            return {
                "search_md": await server.kb_search("graphene", format="markdown"),
                "search_default": await server.kb_search("graphene"),
                "search_auto": await server.kb_search("graphene", format="auto"),
                "search_term": await server.kb_search("graphene", format="terminal"),
                "search_json": await server.kb_search("graphene", format="json"),
                "rag_md": await server.kb_rag("graphene", format="markdown"),
                "rag_term": await server.kb_rag("graphene", format="terminal"),
                "stats_md": await server.kb_stats(format="markdown"),
                "stats_term": await server.kb_stats(format="terminal"),
                "stats_json": await server.kb_stats(format="json"),
                "status_md": await server.kb_mcp_status(format="markdown"),
                "status_term": await server.kb_mcp_status(format="terminal"),
                "status_json": await server.kb_mcp_status(format="json"),
            }
        got = asyncio.run(_run())
    finally:
        server.engine.call = real_call

    base_md = render_sources(SEARCH)
    base_stats = render_stats(STATS)
    ctx.check("kb_search format=markdown == engine_client.render_sources(resp) 原函数输出",
              got["search_md"] == base_md, "%d vs %d 字符" % (len(got["search_md"]), len(base_md)))
    ctx.check("kb_search 默认（不传 format）与 markdown 逐字相同",
              got["search_default"] == base_md)
    ctx.check("kb_search format=auto 在非 TTY 下等价 markdown",
              got["search_auto"] == base_md)
    ctx.check("kb_rag format=markdown == engine_client.render_sources(resp) 原函数输出",
              got["rag_md"] == base_md)
    ctx.check("kb_stats format=markdown == engine_client.render_stats(resp) 原函数输出",
              got["stats_md"] == base_stats)
    ctx.check("kb_stats format=json 就是结构化结果", got["stats_json"] == render_json(STATS))
    ctx.check("kb_search format=json 可解析且带 evidence",
              isinstance(json.loads(got["search_json"]).get("evidence"), list))
    ctx.check("kb_search format=terminal 是另一套形态（有框线、非 markdown）",
              got["search_term"] != base_md and "kb_search · deep · 命中 2 块"
              in got["search_term"])
    ctx.check("kb_rag format=terminal 带证据脚注区", "── 证据 ──" in got["rag_term"])
    ctx.check("kb_mcp_status format=terminal 带能力缺口区", "能力缺口" in got["status_term"])
    ctx.check("kb_mcp_status 如实报告 mcp-app 面（默认未注册）",
              "mcp-app:" in got["status_md"], [l for l in got["status_md"].splitlines()
                                               if "mcp-app" in l][:1])
    status_json = json.loads(got["status_json"])
    ctx.check("kb_mcp_status format=json 带 app / enabled / kb_root",
              isinstance(status_json.get("app"), dict)
              and isinstance(status_json.get("enabled"), list)
              and isinstance(status_json.get("kb_root"), dict))

    # ── MCP App 默认关：未设 KB_MCP_APP 时**完全不注册资源**，状态里如实显示未启用 ──
    # 重新加载一份 server（清掉进程里的 KB_MCP_APP），避免测试机环境变量把结论带偏。
    saved_app = os.environ.pop("KB_MCP_APP", None)
    try:
        server_off = _load_server("kb_mcp_server_render_app_off")
        off_status = json.loads(asyncio.run(server_off.kb_mcp_status(format="json")))
        off_resources = asyncio.run(server_off.mcp.list_resources())
        off_tools = {t.name: t.model_dump(by_alias=True, exclude_none=True)
                     for t in asyncio.run(server_off.mcp.list_tools())}
    finally:
        if saved_app is not None:
            os.environ["KB_MCP_APP"] = saved_app
    ctx.check("未设 KB_MCP_APP：完全不注册 MCP App 资源", len(off_resources) == 0,
              len(off_resources))
    ctx.check("未设 KB_MCP_APP：kb_rag 不带 _meta.resourceUri",
              (off_tools.get("kb_rag") or {}).get("_meta") in (None, {}),
              (off_tools.get("kb_rag") or {}).get("_meta"))
    app_state = off_status.get("app") or {}
    ctx.check("未设 KB_MCP_APP：状态里 app 是「未启用」状态而不是错误",
              app_state.get("requested") is False and app_state.get("registered") is False
              and bool(app_state.get("reason")), app_state)
    ctx.check("未设 KB_MCP_APP：能力缺口如实写「mcp-app: 未注册（本版本仅终端渲染）」",
              any(str(n).startswith("mcp-app: 未注册（本版本仅终端渲染）")
                  for n in (off_status.get("notes") or [])),
              off_status.get("notes"))

    # Codex 插件的真实路径：适配器在 .mcp.json 里注入 KB_MCP_FORMAT=terminal，模型不传 format。
    # 优先级必须是 显式参数 > KB_MCP_FORMAT > auto 探测，否则注入的 env 永远不生效。
    os.environ["KB_MCP_FORMAT"] = "terminal"
    server.engine.call = _stub
    try:
        async def _env_run():
            return {"auto": await server.kb_search("graphene", format="auto"),
                    "default": await server.kb_search("graphene"),
                    "explicit_md": await server.kb_search("graphene", format="markdown")}
        env_got = asyncio.run(_env_run())
    finally:
        server.engine.call = real_call
        os.environ.pop("KB_MCP_FORMAT", None)
    ctx.check("KB_MCP_FORMAT=terminal 时 format=auto 走终端卡片（Codex 注入路径生效）",
              "kb_search · deep · 命中 2 块" in env_got["auto"], env_got["auto"][:40])
    ctx.check("KB_MCP_FORMAT=terminal 时不传 format 也走终端卡片",
              "kb_search · deep · 命中 2 块" in env_got["default"])
    ctx.check("显式 format=markdown 压过 KB_MCP_FORMAT=terminal",
              env_got["explicit_md"] == base_md)

    async def _bad_format():
        return await server.kb_search("graphene", format="term")

    try:
        asyncio.run(_bad_format())
        err = ""
    except Exception as e:                                    # noqa: BLE001
        err = str(e)
    ctx.check("未知 format 报清晰错误（含可用取值）", "format" in err and "terminal" in err,
              err[:120])

    async def _unknown_param():
        # kb_mcp_status 不碰引擎：用它验证「未知参数名」不会静默通过
        return await server.mcp.call_tool("kb_mcp_status",
                                          {"format": "json", "bogus": 1})

    try:
        asyncio.run(_unknown_param())
        uerr = ""
    except Exception as e:                                    # noqa: BLE001
        uerr = str(e)
    ctx.check("未知参数名报清晰错误（不是静默忽略）",
              "bogus" in uerr and ("Extra inputs" in uerr or "extra" in uerr.lower()),
              uerr[:160])

    # ── ⑨ MCP App（KB_MCP_APP=1）：子进程真 import，确认资源与 _meta ─────
    code = (
        "import sys, json, asyncio;"
        "sys.path.insert(0, %r);"
        "import server;"
        "\n"
        "async def main():\n"
        "    res = await server.mcp.list_resources()\n"
        "    tools = await server.mcp.list_tools()\n"
        "    meta = [t.model_dump(by_alias=True, exclude_none=True).get('_meta')\n"
        "            for t in tools if t.name == 'kb_rag']\n"
        "    print('__APP__' + json.dumps({'state': server.APP_STATE,\n"
        "        'resources': [{'uri': str(r.uri), 'mime': r.mimeType} for r in res],\n"
        "        'meta': meta}))\n"
        "asyncio.run(main())\n" % str(MCP)
    )
    env = dict(os.environ)
    env.update({"KB_MCP_APP": "1", "PYTHONIOENCODING": "utf-8"})
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180, env=env,
                       cwd=str(ctx.sandbox))
    payload = None
    for line in (p.stdout or "").splitlines():
        if line.startswith("__APP__"):
            payload = json.loads(line[len("__APP__"):])
    ctx.check("KB_MCP_APP=1 时服务能启动并注册答案卡片资源",
              payload is not None and len(payload.get("resources") or []) == 1,
              (p.stderr or "")[:200] if payload is None else payload)
    if payload:
        res = (payload.get("resources") or [{}])[0]
        ctx.check("资源 URI / mimeType 符合 MCP Apps 约定",
                  res.get("uri") == "ui://kb-rag/answer.html"
                  and str(res.get("mime") or "").startswith("text/html"),
                  res)
        ctx.check("kb_rag 的 _meta 带 resourceUri（契约 §4）",
                  bool(payload.get("meta")) and
                  (payload["meta"][0] or {}).get("ui/resourceUri") == "ui://kb-rag/answer.html",
                  payload.get("meta"))

    # ── 2026-12-04 批 4：终端面读 result 里的 totals；markdown 兜底 ────────────
    rt = _import_render()
    done = {"ok": True, "job_id": "abc123def456", "status": "done",
            "result": {"ok": True, "totals": {"added": 3, "updated": 1, "skipped": 0,
                                              "duplicates": 2, "errors": 0},
                       "files": [{"file": "a.pdf", "action": "added"}]}}
    term = rt.render_status_terminal(done)
    ctx.check("终端 kb_status(done) 读 result.totals（不再空框）",
              "新增 3" in term and "失败 0" in term, term[:120])
    ctx.check("终端 kb_status(done) 列出最近文件", "a.pdf" in term, term[:160])
    term_err = rt.render_status_terminal({"ok": True, "job_id": "abc123def456",
                                          "status": "error", "error": "pymupdf CLI 超时"})
    ctx.check("终端 kb_status(error) 打出失败原因", "pymupdf" in term_err, term_err[:120])

    if str(MCP) not in sys.path:
        sys.path.insert(0, str(MCP))
    import engine_client                                     # noqa: PLC0415
    ctx.check("markdown 失败信封说「检索失败」而不是「没有片段」",
              "检索失败" in engine_client.render_sources({"ok": False, "error": "未知 mode: Vector"}))
    no_sec = engine_client.render_sources({"ok": True, "results": [{"title": "T", "page": [2, 3]}]})
    ctx.check("markdown 缺 section 但有页码时不崩（p.2–3）", "p.2–3" in no_sec, no_sec[:120])
    srv = _load_server("kb_mcp_server_emit_fallback")

    def _boom(_resp):
        raise KeyError("section")

    ctx.check("_emit 的 markdown 渲染器出错时退回 JSON",
              "渲染失败" in srv._emit("markdown", {"ok": True}, _boom, lambda r: "t"))


def _encodable(text, encoding):
    try:
        str(text).encode(encoding)
        return True
    except Exception:                                         # noqa: BLE001
        return False


def _first_unencodable(text, encoding):
    for ch in str(text):
        try:
            ch.encode(encoding)
        except Exception:                                     # noqa: BLE001
            return "U+%04X" % ord(ch)
    return ""
