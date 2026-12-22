#!/usr/bin/env python3
"""kb-rag MCP server — 本地文献知识库 RAG，通过 Model Context Protocol (stdio) 暴露。

与 DSH 插件共用同一个 kb_engine.py 引擎（常驻守护进程）。工具（1.7.0 起 14 个）：
kb_ingest（支持 async_mode 后台执行）/ kb_zotero / kb_search / kb_verify（写关键数字前
核对 claim）/ kb_rag / kb_figures（取/补真实插图，返回可直接贴进对话的图片 markdown）/
kb_stats / kb_dedup / kb_clear / kb_fetch / kb_web（Crossref / OpenAlex / arXiv 关键词匹配，
只找文献不下载不入库）/ kb_status（轮询后台任务）/ kb_library（1.7.0 新增：把库里 PDF
整理成按领域分类的目录树）/ kb_mcp_status（能力与隔离诊断）。

kb_search / kb_rag 的每条 evidence 可能带 `figures`（0–2 张真实插图）；markdown 面会在该
来源条目末尾印成可直接粘贴的 `![图注](<库内路径>)`（终端面另有一套折行卡片）。

配置为 stdio MCP server 后，Claude Desktop / Cherry Studio / Kimi / DeepSeek /
Zcode 等支持 MCP 的桌面 agent 都可直接调用。运行前先装依赖：pip install -r requirements.txt

并发说明：引擎为单守护进程、JSON-lines 逐行协议 —— EngineClient 用 asyncio.Lock 串行化调用
（一次仅一个引擎请求在途，避免行交错损坏协议）。MCP 宿主（如 Kimi Work）并发触发的工具调用
会在该锁上排队，不会并发冲击引擎。若宿主有执行超时（如 Kimi Work 60s），请分批入库
（建议每次 ≤5 个文件夹/目录），大批量全量入库请换用无超时限制的环境（如 Kimi Code）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

if sys.version_info < (3, 9):                                     # noqa: UP036
    sys.stderr.write("kb-rag MCP server 需要 Python 3.9+（当前 %s）\n" % sys.version.split()[0])
    raise SystemExit(2)

# ── 插件自带运行时优先 ────────────────────────────────────────────────────────
# 宿主解释器装的是 mcp 2.x 时（FastMCP 已改名 MCPServer），本文件顶部的 import 会直接失败。
# 一键安装器检测到这种情况，会把 mcp<2 装到 **插件根下的 mcp1/**（不动用户的系统环境），
# 这里先把它放到 sys.path 最前面。开发态（仓库里的 mcp-server/）没有这个目录，行为不变。
_VENDOR = Path(__file__).resolve().parent.parent / "mcp1"
if _VENDOR.is_dir():
    sys.path.insert(0, str(_VENDOR))

sys.path.insert(0, str(Path(__file__).resolve().parent))

import availability                                               # noqa: E402
import render_app                                                 # noqa: E402
import render_terminal                                            # noqa: E402

from engine_client import (EngineClient, DEFAULT_KB_ROOT, default_kb_root, render_json,
                           render_ingest, render_stats, render_fetch, render_async,
                           render_status, render_web, render_library, ENGINE_PATH)

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    sys.stderr.write(
        "缺少依赖或版本不匹配：装 `mcp<2`（mcp 2.x 已把 FastMCP 改名为 MCPServer，本 server 按 1.x 写）。\n"
        "两种修法：① pip install 'mcp<2'；② 让一键安装器把 mcp<2 装进插件根的 mcp1/（本文件会优先加载它）。\n"
        "见 mcp-server/requirements.txt。\n")
    raise


def _package_version(fallback="1.7.2"):
    """插件版本：serverInfo.version 必须与 marketplace / plugin 的版本对得上。

    候选路径按宿主形态区分（按顺序试，第一个拿到真版本就返回）：
      · ``mcp-server/../package.json`` —— npm 安装后的包根（node_modules/dsh-kb-rag/）；
      · ``mcp-server/../npm-package/package.json`` —— 仓库工作树里的包定义（仓库根的
        package.json 是 ``0.0.0`` 占位，不能当版本号用）；
      · ``mcp-server/../.codex-plugin/plugin.json`` / ``../.claude-plugin/plugin.json`` /
        ``../kbrag.plugin.json`` —— **插件形态**：物化后的插件目录里没有 package.json，
        版本只写在宿主清单里（Codex / Claude Code / DSH 动态插件三套清单同名同义）。
        少了这三个候选，插件里会一直走常量兜底并在 stderr 留一条噪音。
    ``0.0.0`` / 空值视为「读到的不是真版本」，继续试下一个；都失败用常量兜底——
    版本号是标识而不是功能前提，读失败不该让服务起不来。
    """
    base = Path(__file__).resolve().parent
    for rel in ("../package.json", "../npm-package/package.json",
                "../.codex-plugin/plugin.json", "../.claude-plugin/plugin.json",
                "../kbrag.plugin.json"):
        try:
            data = json.loads((base / rel).read_text(encoding="utf-8"))
        except Exception:                                         # noqa: BLE001
            continue
        version = str(data.get("version") or "").strip()
        if version and version != "0.0.0":
            return version
    sys.stderr.write("[kb-rag-mcp] 未读到插件版本，用 %s 兜底\n" % fallback)
    return fallback


SERVER_VERSION = _package_version()
mcp = FastMCP("kb-rag")
# FastMCP 1.x 没有 version 参数：serverInfo.version 默认报的是 **MCP SDK 版本**（实测
# 1.29.1），与插件 1.7.0 差着大版本号 —— 宿主侧一比对就像装错了包。低层 Server 的
# version 字段可写，写进去 serverInfo 就报插件版本；写不进去就退回 SDK 默认（不影响工具）。
try:
    mcp._mcp_server.version = SERVER_VERSION
except Exception as e:                                            # noqa: BLE001
    sys.stderr.write("[kb-rag-mcp] 无法设置 serverInfo.version：%s\n" % e)

# ── MCP App（可选面）───────────────────────────────────────────────────────
# 契约（agents/README.md §4）：KB_MCP_APP=1 时把 kb_rag 的答案卡片注册成
# ui://kb-rag/answer.html 资源，并在 kb_rag 的 _meta 里带 resourceUri。
# 宿主不支持 MCP Apps 时**静默不注册**——宁可少一个面，也不许服务起不来。
APP_URI = "ui://kb-rag/answer.html"
APP_STATE = {"requested": False, "registered": False, "reason": "未请求（KB_MCP_APP 未设 1）"}


def _register_app():
    """尝试注册 MCP App 资源；任何失败都只记录原因，不抛。"""
    if os.environ.get("KB_MCP_APP", "").strip().lower() not in ("1", "true", "yes", "on"):
        return
    APP_STATE["requested"] = True
    try:
        import render_app
        render_app.register(mcp)
        APP_STATE["registered"] = True
        APP_STATE["reason"] = "已注册（KB_MCP_APP=1）"
    except Exception as e:                                        # noqa: BLE001
        APP_STATE["registered"] = False
        APP_STATE["reason"] = "注册失败：%s: %s" % (type(e).__name__, e)
        sys.stderr.write("[kb-rag-mcp] MCP App 未注册：%s\n" % APP_STATE["reason"])


_register_app()

engine = EngineClient()


# ── 功能隔离 ────────────────────────────────────────────────────────────────
# 不可用的能力不注册工具（硬隔离），而不是注册一个必然报错的空壳；被隔离的名字与原因
# 由 kb_mcp_status 报告，所以"工具少了"始终可查。结构性差异见 availability.STRUCTURAL_GAPS。
CAPABILITIES = availability.probe_environment(engine_available=ENGINE_PATH.is_file())
ENABLED_TOOLS, QUARANTINED_TOOLS, CAPABILITY_NOTES = availability.quarantine(CAPABILITIES)


def _tool_meta(name):
    """工具的 _meta：只有 kb_rag 在 MCP App 已注册时带 resourceUri（契约 §4）。"""
    if name == "kb_rag" and APP_STATE.get("registered"):
        # MCP Apps 约定：resourceUri 放在工具 _meta 的 "ui/resourceUri" 键上
        return {"ui/resourceUri": APP_URI}
    return None


def _seal_schema(name):
    """把已注册工具的参数校验改成**拒绝未知字段**（schema 声明 + 运行时校验两层）。

    为什么：MCP SDK 1.x 对未知参数名是静默丢弃的（``Tool.run`` 只把 schema 里的字段喂给
    函数，pydantic 默认 extra=ignore）。于是 ``kb_search(depht="deep")`` 会按默认值跑一遍、
    返回一份看着正常但参数没生效的结果——这比报错难查得多。两层一起做：

      1. ``inputSchema.additionalProperties = false``：会校验 schema 的宿主（含 Codex）
         直接给出「additional properties are not allowed」；
      2. 参数模型 ``extra="forbid"``：不校验 schema 的调用方（脚本、手写 JSON-RPC）也会
         收到 ``Extra inputs are not permitted``，而不是悄悄用默认值。
    """
    try:
        manager = getattr(mcp, "_tool_manager", None)
        tool = manager.get_tool(name) if manager is not None else None
        params = getattr(tool, "parameters", None)
        if isinstance(params, dict):
            params["additionalProperties"] = False
        model = getattr(getattr(tool, "fn_metadata", None), "arg_model", None)
        if model is not None:
            model.model_config = dict(model.model_config, extra="forbid")
            model.model_rebuild(force=True)
    except Exception as e:                                        # noqa: BLE001
        sys.stderr.write("[kb-rag-mcp] 无法封口工具 schema %s：%s\n" % (name, e))


def _register(fn):
    """按隔离结论注册工具：不在 ENABLED_TOOLS 里的直接跳过。

    ``mcp.tool(meta=…)`` 是 1.x 较新版本才有的参数（MCP App 的 resourceUri 挂在工具 _meta
    上）。老 SDK 上它会在**模块导入期**抛 TypeError → 整个服务起不来，所以这里加一层兜底：
    退回不带 meta 的注册（卡片资源仍注册，只是工具 _meta 缺 resourceUri，状态卡如实报告），
    与 ``render_app.register`` 对 resource 的 TypeError 兜底同一个思路。
    """
    if fn.__name__ in ENABLED_TOOLS:
        meta = _tool_meta(fn.__name__)
        if meta:
            try:
                mcp.tool(meta=meta)(fn)
            except TypeError as e:                                # noqa: BLE001
                if "meta" not in str(e):
                    raise
                APP_STATE["tool_meta"] = "unsupported"
                sys.stderr.write(
                    "[kb-rag-mcp] 当前 mcp SDK 的 FastMCP.tool 不支持 meta=（%s）；"
                    "工具 %s 改为无 _meta 注册（卡片资源仍可用）\n" % (e, fn.__name__))
                mcp.tool()(fn)
        else:
            mcp.tool()(fn)
        _seal_schema(fn.__name__)
    else:
        sys.stderr.write("[kb-rag-mcp] 工具 %s 已隔离：%s\n"
                         % (fn.__name__, QUARANTINED_TOOLS.get(fn.__name__, "未启用")))
    return fn


#: format 的合法取值（契约 §4）。写错要**报错**而不是静默按默认跑一遍：
#: 「参数没生效」比「参数报错」难查一个数量级。
_FORMATS = ("auto", "markdown", "terminal", "json")


def _resolve_format(fmt):
    """format 解析，优先级写死：**显式参数 > KB_MCP_FORMAT > auto 探测**。

    auto 的探测放在 render_terminal.resolve_format 里：KB_MCP_FORMAT 也没设时才看
    isatty()（非 TTY → markdown），这样 Codex 插件注入的 KB_MCP_FORMAT=terminal 才真生效。
    """
    value = str(fmt if fmt is not None else "auto").strip().lower()
    if value not in _FORMATS:
        raise ValueError("未知 format：%r（可用：auto / markdown / terminal / json）" % (fmt,))
    return render_terminal.resolve_format(value)


def _resolve_depth(value, default="quick"):
    """depth 枚举校验（None → 默认）：非法值报错而不是静默降级成 quick。

    旧实现把 `depth="Deep"` 交给引擎，引擎静默回退到 quick：调用方以为跑了深度检索，
    实际拿到 Top-2／无精排／无引文链。同文件 `format` 早已严格校验，depth/mode 漏了。
    """
    depth = default if value is None else str(value).strip().lower()
    if depth not in ("quick", "deep"):
        raise ValueError("未知 depth：%r（可用：quick / deep）" % (value,))
    return depth


def _resolve_mode(value, default="hybrid"):
    mode = default if value is None else str(value).strip().lower()
    if mode not in ("keyword", "vector", "hybrid"):
        raise ValueError("未知 mode：%r（可用：keyword / vector / hybrid）" % (value,))
    return mode


#: cache 的合法取值（引擎 1.7.0 起支持的三档）。
_CACHES = ("memory", "disk", "off")


def _resolve_cache(value):
    """cache 枚举校验（None → 不入请求，由引擎按默认 memory 处理）。

    引擎对未知字符串是**静默回退 memory**（kb_engine 的 `_resolve_cache`），调用方以为开了
    disk 缓存、实际没开——与 depth/mode/format 同属「参数没生效比报错难查」那一类，所以
    服务端先严格校验（评审 P3-3）。
    """
    if value is None:
        return None
    cache = str(value).strip().lower()
    if cache not in _CACHES:
        raise ValueError("未知 cache：%r（可用：memory / disk / off）" % (value,))
    return cache


def _emit(mode, resp, markdown_fn, terminal_fn):
    """三个展示面共用一条出口。

    ``markdown`` 必须逐字复用现有渲染器（1.7.0 回归基线，不许在这里加任何前后缀）；
    ``terminal`` 渲染自身出错时退回 markdown —— 渲染是展示层，不能把一次成功的检索
    变成失败调用。
    """
    if mode == "markdown":
        # 渲染是展示层：markdown 渲染器自身出错时不能把一次成功的检索变成异常调用。
        try:
            return markdown_fn(resp)
        except Exception as e:                                    # noqa: BLE001
            sys.stderr.write("[kb-rag-mcp] markdown 渲染失败，退回 JSON：%s\n" % e)
            body = json.dumps(resp, ensure_ascii=False, indent=1, default=str)
            return ("**渲染失败**（%s: %s）——引擎原始返回：\n\n```json\n%s\n```"
                    % (type(e).__name__, e, body[:8000]))
    if mode == "json":
        return render_json(resp)
    try:
        return terminal_fn(resp)
    except Exception as e:                                        # noqa: BLE001
        sys.stderr.write("[kb-rag-mcp] terminal 渲染失败，退回 markdown：%s\n" % e)
        return markdown_fn(resp)


def _root(kb_root):
    return kb_root or default_kb_root()


def _local_doc_count(db_path):
    """直接只读打开 sqlite 取文档数：状态查询不该有副作用（不拉引擎、更不建库）。"""
    import sqlite3
    try:
        uri = "file:%s?mode=ro" % str(db_path).replace("\\", "/")
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            return int(con.execute("select count(*) from docs").fetchone()[0])
        finally:
            con.close()
    except Exception:                                                 # noqa: BLE001
        return None


def _should_async(paths):
    """估算待入库文件数：目录递归扫描、单文件计 1。超过阈值自动转后台，
    避免宿主单次调用超时（Kimi Work 60s 等）导致大批量入库被掐断。
    计数只看扩展名，不做内容读取——轻量、无引擎往返。KB_ASYNC_THRESHOLD 可覆盖（默认 25）。"""
    import os
    try:
        threshold = int(os.environ.get("KB_ASYNC_THRESHOLD", "25"))
    except ValueError:
        threshold = 25
    exts = {".pdf", ".txt", ".md", ".markdown", ".docx"}
    n = 0
    for p in paths or []:
        p = str(p)
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for f in files:
                    if os.path.splitext(f)[1].lower() in exts:
                        n += 1
                        if n > threshold:
                            return True
        else:
            n += 1
    return n > threshold


@_register
async def kb_ingest(paths: list[str] | None = None, kb_root: str = "", force: bool = False,
                    metadata_only: bool = False, rebuild: bool = False,
                    async_mode: bool = False) -> str:
    """把本地文档（PDF/TXT/MD/DOCX）导入知识库并建立索引。支持单个文件或目录（递归扫描）；按章节切分并抽取元数据（标题/作者/年份/DOI）；本地 bge-small 模型生成向量（数据持久化在 kb_root）。已入库且内容未变的文件自动跳过；同一内容（sha256 相同）在其他路径已入库时标记 duplicate 跳过（增量）。
    大批量自动转后台：当待处理文件很多（目录或 ≥KB_ASYNC_THRESHOLD 个文件，默认 25），本工具自动改用后台执行并立即返回 job_id——宿主单次调用超时（如 Kimi Work 60s）不影响入库，随后用 kb_status(job_id=...) 轮询直到 status=done 拿到 totals。文件少时同步执行直接返回结果。显式 async_mode=true 强制后台，false 强制同步。
    metadata_only=true：只刷新元数据（重抽标题/作者/年份/期刊/DOI，不重切块、不重嵌入；实测约 90 ms/篇）——引擎的解析改进不会自动作用于老库，用它让已有文档受益；rebuild=true：按库内现有路径原地重灌全部已入库文档（此时 paths 可省略，本参数已改为可选；不要改成传目录，force 会绕过去重检测而重复入库）。rebuild=true 时本工具**强制后台执行**并直接返回 job_id（全量重灌必然超过宿主单次调用超时），用 kb_status 轮询。两者可组合使用。"""
    payload = {"paths": paths or [], "kb_root": _root(kb_root), "force": force,
               "metadata_only": metadata_only, "rebuild": rebuild}
    # rebuild 会重灌库内全部已入库文档，同步跑必然撞宿主单次调用超时 → 强制后台，
    # 与 DSH 半边 async_if_large 的行为对齐（返回 job_id，用 kb_status 轮询）。
    effective_async = async_mode or rebuild or _should_async(paths)
    if effective_async:
        return render_async(await engine.call("ingest_async", dict(payload, command="ingest")))
    return render_ingest(await engine.call("ingest", payload))


# ── kb_web（1.7.0）：库内没命中时，去开放学术源找**匹配文献** ────────────────
# 为什么是独立工具而不是 kb_search 的参数：模型需要一个语义明确的入口（"去网上找文献"），
# 而不是在库内检索上加一个会让两种结果混在一起的分支。它**只做匹配**：找到 DOI 之后由
# kb_fetch(ingest=true) 补库 —— 下载/入库的重活留在原有链路上，职责不重叠。

_WEB_SOURCES = ("crossref", "openalex", "arxiv")


@_register
async def kb_web(query: str, limit: int = 5, sources: list[str] | None = None,
                 year_min: int | None = None, open_access_only: bool = False,
                 format: str = "auto") -> str:
    """按关键词在开放学术源（Crossref / OpenAlex / arXiv）检索**匹配文献**，返回标题/作者/年份/期刊/DOI/被引数/OA PDF/摘要。库内没命中或结果太弱时用它找库外文献：拿到 DOI 后调 kb_fetch({identifiers:[doi], ingest:true}) 补库再查；非文献事实（新闻/背景/机构信息）用宿主自己的 web 搜索，不要用它替代文献检索。query 与 kb_search 同口径：3–12 个关键词，英文库用英文术语串，引擎按原样检索、不翻译。sources 默认三源都查，单个源失败只记 errors、不影响其它源；open_access_only=true 只保留有 OA PDF 的条目（arXiv 天然满足）；year_min 过滤出版年。本工具**只做匹配，不下载、不入库**；离线（KB_WEB_OFFLINE=1 / KB_RAG_OFFLINE=1）时返回明确错误。
    format 展示形态（默认 auto）：auto=按宿主能力选（非 TTY → markdown）；markdown=与 DSH 卡片同构的清单；terminal=定宽卡片（标题/摘要按显示宽度折行）；json=结构化结果。"""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 必填（3–12 个关键词）")
    try:
        n = int(limit)
    except (TypeError, ValueError):
        raise ValueError("limit 必须是 1–20 的整数（当前 %r）" % (limit,))
    if n < 1 or n > 20:
        raise ValueError("limit 超出范围：%r（可用 1–20）" % (limit,))
    picked = [str(s).strip().lower() for s in (sources or []) if str(s or "").strip()]
    unknown = [s for s in picked if s not in _WEB_SOURCES]
    if unknown:
        raise ValueError("未知 sources：%s（可用：crossref / openalex / arxiv）" % ", ".join(unknown))
    call = {"query": query, "limit": n, "open_access_only": bool(open_access_only)}
    if picked:
        call["sources"] = picked
    if year_min is not None:
        try:
            call["year_min"] = int(year_min)
        except (TypeError, ValueError):
            raise ValueError("year_min 必须是整数年份（当前 %r）" % (year_min,))
    display = _resolve_format(format)
    resp = await engine.call("websearch", call)
    return _emit(display, resp, render_web, render_terminal.render_web_terminal)


@_register
async def kb_status(job_id: str, kb_root: str = "") -> str:
    """查询后台入库任务状态（配合 kb_ingest async_mode=true 使用）。job_id 来自 async 返回。running 时返回已处理进度；done 时返回入库 totals 与最近文件。"""
    return render_status(await engine.call("status", {"job_id": job_id, "kb_root": _root(kb_root)}))


@_register
async def kb_zotero(zotero_db: str = "", kb_root: str = "", limit: int = 0, force: bool = False,
                    dry_run: bool = False, async_mode: bool = False) -> str:
    """把本地 Zotero 文献库中带 PDF 附件的文献批量迁移到知识库。读取 zotero.sqlite（默认自动定位 ~/Zotero 等；找不到时用 zotero_db 显式指定），解析每篇元数据与 PDF 附件路径，逐篇解析入库并生成向量。已入库跳过、重复标记 duplicate（增量）。附件缺失标记 missing 跳过。dry_run=true 只列候选不写入。
    async_mode=true 时整库迁移在后台执行并立即返回 job_id（宿主单次调用超时，如 Kimi Work 60s，下迁移数百篇建议开启），随后用 kb_status(job_id=...) 轮询直到 status=done。dry_run 与 async_mode 不应同时使用。"""
    if async_mode:
        return render_async(await engine.call("ingest_async", {
            "command": "zotero", "zotero_db": zotero_db, "kb_root": _root(kb_root),
            "limit": limit or None, "force": force, "dry_run": dry_run}))
    return render_ingest(await engine.call("zotero", {
        "zotero_db": zotero_db, "kb_root": _root(kb_root), "limit": limit or None,
        "force": force, "dry_run": dry_run}))


@_register
async def kb_search(query: str, depth: str | None = None, top_k: int | None = None,
                    snippet: int | None = None, mode: str | None = None,
                    rerank: bool | None = None, related: bool | None = None,
                    detail: bool | None = None, quote: bool | None = None,
                    context: int | None = None, paragraph: bool | None = None,
                    neighbors: bool | None = None, cache: str | None = None,
                    kb_root: str = "", authors: str = "", title: str = "",
                    journal: str = "", kind: str = "", section: str = "",
                    year: str | int | None = None, doc_id: int | None = None,
                    path_prefix: str = "", format: str = "auto") -> str:
    """在知识库中做混合检索（关键词 BM25 + 向量余弦 RRF 融合），返回最相关片段及精确来源（文件/标题/作者/年份/期刊/DOI/章节）。depth 双模式：quick（默认）=快速检索，查到信息马上给——工具返回后立即作答，一两句话直接给用户要的信息，不展开背景不做延伸分析；deep=深度检索，bge-reranker 精排 + 引文链 + 关联文献（适合领域调研与综述性问题）。query 用**英文术语串**——库内正文以英文为主，中文问句会让 BM25 关键词路空转、只靠向量侧跨语言匹配，命中明显更差；写法为 3–12 个词，结构「材料/体系 + 方法/工艺 + 性质/表征」（如 "graphene CVD copper single crystal nucleation suppression"），不要用整句问句，年份/期刊/作者请放 filters，需要中文文献时用用户原话另发一条中文查询；引擎按原样检索，不会替你翻译。mode 可选 keyword/vector/hybrid（默认 hybrid）。filters 用 authors/title/journal/kind/section/year（year 可用 ">=2020" 形式）做元数据预过滤，doc_id / path_prefix 做范围过滤（只看某一篇或某个文件夹）；journal 由入库时自动抽取（PDF 元数据 / XMP / 引证行），老库可用引擎 `meta_fix` 按 DOI 回填，抓不到的为 NULL。回答用户时必须标注来源：有 DOI 用 [作者, 年份, 期刊](https://doi.org/DOI)，无 DOI 用 [作者, 年份, 文件名]。
    证据升级参数（1.7.0）：quote=命中所在**原句逐字**（默认开，便宜）、context=原句前后各几句、paragraph=原文整段、neighbors=相邻块、detail=一次开齐 paragraph+neighbors（默认 quick 关 / deep 开，最贵）。写数字时只引用 quote 的原句逐字，不要用一句话概括替代；返回里的 flags 有三个可能值（[数值] / [推断性措辞] / [邻近句推断]），后两者表示原句只是作者推断或预期，不能当实测。
    format 展示形态（默认 auto）：auto=按宿主能力选（非 TTY 一律 markdown，避免管道/日志里混进 ANSI）；markdown=现有格式，逐字不变；terminal=宽度自适应的框线卡片（宽度取 KB_MCP_WIDTH，默认 100，钳制 40–200；KB_MCP_COLOR=0 关色；不支持 Unicode 的控制台自动降级 ASCII 框线）——给 Codex 这类没有 markdown 渲染器的 TUI/桌面宿主用；json=结构化结果，便于别的宿主或脚本再渲染。"""
    depth = _resolve_depth(depth, "quick")
    mode = _resolve_mode(mode, "hybrid")
    cache = _resolve_cache(cache)
    filters = {k: v for k, v in [("authors", authors), ("title", title), ("journal", journal),
                                 ("kind", kind), ("section", section), ("year", year),
                                 ("doc_id", doc_id), ("path_prefix", path_prefix)]
               if v is not None and v != ""}
    call = {"query": query, "depth": depth, "mode": mode,
            "kb_root": _root(kb_root), "filters": filters}
    # None 表示未传：不入请求，让引擎按 depth 取模式化缺省（top_k/snippet/rerank/related）
    for key, val in [("top_k", top_k), ("snippet", snippet), ("rerank", rerank), ("related", related),
                     # 证据升级参数（1.7.0）：detail/quote/context/paragraph/neighbors。
                     # 默认值一律由引擎按 depth 决定（quick: false/true/1/…；deep: true/true/2/…），
                     # 服务端不重复定义缺省，避免同一调用出现两套口径。
                     ("detail", detail), ("quote", quote), ("context", context),
                     # 查询缓存档位（1.7.0）：memory（引擎默认，不落盘）/ disk / off。
                     # 多会话并发时 disk 会抢 SQLite 写锁（实测 8 并发 9.7→2.45 QPS），别在服务端设默认。
                     ("cache", cache),
                     ("paragraph", paragraph), ("neighbors", neighbors)]:
        if val is not None:
            call[key] = val
    # format 先校验再打引擎：参数写错时不该白跑一次检索（也避免把错误埋进长耗时里）
    display = _resolve_format(format)
    resp = await engine.call("search", call)
    return _emit(display, resp, render_app.render_search, render_terminal.render_search_terminal)


@_register
async def kb_rag(query: str, depth: str | None = None, top_k: int | None = None,
                 rerank: bool | None = None, related: bool | None = None,
                 detail: bool | None = None, quote: bool | None = None,
                 context: int | None = None, paragraph: bool | None = None,
                 neighbors: bool | None = None, cache: str | None = None,
                 kb_root: str = "", authors: str = "", title: str = "",
                 journal: str = "", kind: str = "", section: str = "",
                 year: str | int | None = None, doc_id: int | None = None,
                 path_prefix: str = "", format: str = "auto") -> str:
    """在知识库中检索证据片段供直接作答：基于 evidence 回答，每个事实标注引用编号 [n]。depth 双模式：deep（默认）=深度检索，精排+引文链+关联文献全开，回答可跨文献综合论述（适合领域调研）；quick=快速检索，仅基于少量证据直接给答案、不展开。filters 用 authors/title/journal/kind/section/year（year 可用 ">=2020" 形式）做元数据预过滤，doc_id / path_prefix 做范围过滤（只看某一篇或某个文件夹）；journal 由入库时自动抽取（PDF 元数据 / XMP / 引证行），老库可用引擎 `meta_fix` 按 DOI 回填，抓不到的为 NULL。引用写成可点击 markdown：[作者, 年份, 期刊](https://doi.org/DOI)；无 DOI 写成 [作者, 年份, 文件名]。资料不足明确说\"根据现有资料无法回答\"；多源冲突分别列出。答案末尾的补充建议按来源分三列（哪列为空就整列省略）：①「库内可查（循引文找到）」——citations 里标 [库内] 的文献，必须写出关系链"《被引文献》(作者, 年份) 被 [证据编号] 的引文 Ref n 引用，已在库内"；②「建议补库（循引文发现）」——citations 未命中条目，注明被 Ref n 引用、尚不在库内；③「相关文献」——related 列表（元数据相似）。每条推荐的理由必须写明属于哪种，引文关联的必须带关系链，不得混列。
    format 展示形态（默认 auto）：auto=按宿主能力选（非 TTY → markdown）；markdown=现有格式，逐字不变；terminal=终端卡片（框线 + 按显示宽度折行；答案正文原样保留，证据折叠成脚注区「── 证据 ──」，引文/关联用二级分隔线）；json=结构化结果。宽度与色深见 kb_search。"""
    depth = _resolve_depth(depth, "deep")
    cache = _resolve_cache(cache)
    filters = {k: v for k, v in [("authors", authors), ("title", title), ("journal", journal),
                                 ("kind", kind), ("section", section), ("year", year),
                                 ("doc_id", doc_id), ("path_prefix", path_prefix)]
               if v is not None and v != ""}
    call = {"query": query, "depth": depth,
            "kb_root": _root(kb_root), "filters": filters}
    for key, val in [("top_k", top_k), ("rerank", rerank), ("related", related),
                     # 证据升级参数（1.7.0）：缺省同样由引擎按 depth 决定（deep 默认 detail=true）
                     ("detail", detail), ("quote", quote), ("context", context),
                     # 查询缓存档位（1.7.0）：memory（引擎默认，不落盘）/ disk / off。
                     # 多会话并发时 disk 会抢 SQLite 写锁（实测 8 并发 9.7→2.45 QPS），别在服务端设默认。
                     ("cache", cache),
                     ("paragraph", paragraph), ("neighbors", neighbors)]:
        if val is not None:
            call[key] = val
    display = _resolve_format(format)
    resp = await engine.call("rag", call)
    return _emit(display, resp, render_app.render_rag, render_terminal.render_rag_terminal)


# ── kb_verify（写关键数字之前的核对闸门）────────────────────────────────────
# 为什么要有它：最常见的误读不是"检索不到"，而是把原文里带推断语的一句当成实测——
# 例如「… a growth temperature of 1050 °C … is expected to be favoured」（expected 这类
# 推断语常藏在后半句）被当成"实测 1050 °C 下生长"，再拼上另一篇的数值凑成一句因果。
# verdict 把这一步显式化：author_claim 就是"不能当实测"。

_VERIFY_TERM_CAVEAT = "ℹ 数字在库内，但原句里没有 claim 的语境词（中文 claim + 英文库时恒为此）——matched 只代表“这个数存在”，不代表这句话被支持"

_VERDICT_TEXT = {
    "matched": "原句支持（可当原文陈述引用）",
    "author_claim": "原文只是推断·不得当实测",
    "mismatch": "同单位数值不符（并列说明，不要取平均）",
    "not_found": "库内无此数",
}


def _flag_text(value):
    """引擎给的机器标签（[数值] / [推断性措辞]）：原样贴回，不翻译。"""
    if not isinstance(value, list):
        return ""
    items = [str(f).strip() for f in value if isinstance(f, str) and str(f).strip()]
    return (" " + " ".join(items)) if items else ""


def _render_verify(resp):
    """把 verdict 翻成中文口径并打印原句/定位/flags（与 DSH 半边的 renderVerify 同口径）。"""
    if not isinstance(resp, dict):
        return str(resp)
    raw = resp.get("claims") if isinstance(resp.get("claims"), list) else []
    # 畸形条目（引擎不该发，但防御性处理）：表头只报**能渲染的**条数，并明说忽略了几条——否则
    # 「3 条 claim」的表头下面只印 1 条，读者会以为另外两条丢了（评审 P3-7）。
    claims = [c for c in raw if isinstance(c, dict)]
    head = "**数字核对 · kb_verify**（%d 条 claim" % len(claims)
    if isinstance(resp.get("ms"), (int, float)):
        head += " · %dms" % resp["ms"]
    lines = [head + "）"]
    if len(claims) != len(raw):
        lines.append("（另有 %d 条畸形 claim 条目已忽略：引擎不应返回这种结构）"
                     % (len(raw) - len(claims)))
    if not claims:
        lines.append("引擎没有返回任何 claim 结论。先用 kb_search 取回原句，再用 claim 的原文措辞重新核对。")
        return "\n".join(lines)
    for i, c in enumerate(claims, 1):
        verdict = str(c.get("verdict") or "not_found")
        label = _VERDICT_TEXT.get(verdict, verdict)
        lines.append("")
        lines.append("%d. %s → **%s**%s" % (i, str(c.get("claim") or "(空 claim)"), label,
                                            _flag_text(c.get("flags"))))
        q = c.get("best_quote")
        if isinstance(q, str) and q.strip():
            lines.append("   ❝ 原句：" + " ".join(q.split())[:500])
        # 上下文决定这句话在说什么程序/条件（相邻句才说清"这个温度是程序终点还是目标温度"）。
        cctx = c.get("context")
        if isinstance(cctx, str) and cctx.strip() and " ".join(cctx.split())[:500] != " ".join(q.split())[:500]:
            lines.append("   ↳ 上下文：" + " ".join(cctx.split())[:300])
        # term_match=false：数字在库内但缺语境词（中文 claim + 英文库恒如此）；
        # matched 只代表“这个数存在”，不代表“这句话被支持”。
        if verdict == "matched" and c.get("term_match") is False:
            lines.append("   " + _VERIFY_TERM_CAVEAT)
        loc = c.get("locator")
        if isinstance(loc, str) and loc.strip():
            lines.append("   ↳ 定位：" + " ".join(loc.split())[:240])
        matches = c.get("matches") if isinstance(c.get("matches"), list) else []
        for m in matches[:2]:
            if not isinstance(m, dict):
                continue
            mq = m.get("quote")
            if not isinstance(mq, str) or not mq.strip():
                continue
            mloc = m.get("locator")
            tail = (" · " + " ".join(str(mloc).split())[:120]) \
                if isinstance(mloc, str) and mloc.strip() else ""
            lines.append("   · 候选：" + " ".join(mq.split())[:200] + _flag_text(m.get("flags")) + tail)
    lines.append("")
    lines.append("用法：matched=可当原文陈述引用（挂 DOI）；author_claim=只能写「作者推断/预期」；"
                 "mismatch=写「库内数值不一致」并列出候选；not_found=写「库内无数据」，不给数字。")
    lines.append("flags：[数值] 原句含数字+单位；[推断性措辞] 原句自身含推断语；[邻近句推断] 原句没有、"
                 "但同窗口相邻句有 —— 后两者都不当实测。")
    return "\n".join(lines)


@_register
async def kb_verify(claims: list[str] | None = None, top_k: int = 3, kb_root: str = "",
                    answer: str = "", depth: str = "section",
                    refs: dict | None = None) -> str:
    """**两种模式，二选一**：① 写关键数字前传 `claims` 逐条核对；② 交付后传 `answer` 审计整份
    markdown（`depth` 默认 section，可选 block/doc；返回 checks / integrity / format / summary /
    report_md；verdict=fail 的条目回原文重抄或降级为推断，改完再跑一次）。

    **写关键数字（温度/配比/时间/尺寸）之前先调用它**：把准备写进答案的每条 claim 逐条在库内核对，
    确认这句话在原文里到底是实测/陈述还是**作者推断**。verdict：matched=原句支持（可当原文陈述引用，挂 DOI）；
    author_claim=命中句只是作者推断/预期（presumed / expected / suggests / 推测 / 推断），**不得当实测**；
    mismatch=同单位数值与 claim 不符（并列说明，不要取平均）；not_found=库内无此数（写「库内无数据」，不给数字）。
    每条返回 best_quote（逐字原句）、locator（一行定位串，如「Author A · 2024 · §Experimental · p.12 · seq=87」）、
    flags（三个可能值：[数值] 原句含数字+单位 / [推断性措辞] 原句自身含 presumed·expected·suggests·推测·推断 /
    [邻近句推断] 原句自身没有推断语但同窗口相邻句有 —— 后两者都不能当实测）与候选 matches。claim 请写成你**打算写的那句话**（含数值与措辞），
    只给一个数判定不准；claims 也可以是单个字符串。"""
    payload = {"kb_root": _root(kb_root)}
    if answer and answer.strip():
        payload["answer"] = answer
        if claims:
            payload["claims"] = claims
        payload["depth"] = depth
        if refs is not None:
            payload["refs"] = refs
        resp = await engine.call("verify", payload)
        report = resp.get("report_md") if isinstance(resp, dict) else None
        if isinstance(report, str) and report.strip():
            return report
        return json.dumps(resp, ensure_ascii=False, indent=2)
    payload["claims"] = claims if isinstance(claims, list) else ([claims] if claims else [])
    payload["top_k"] = top_k
    return _render_verify(await engine.call("verify", payload))


@_register
async def kb_figures(doc: str = "", path: str = "", page: int = 0, label: str = "",
                     limit: int = 8, force: bool = False, all: bool = False,
                     kb_root: str = "", format: str = "auto") -> str:
    """取/补某篇文献的真实插图（PDF 原图裁切），返回可直接贴进对话的图片路径与 markdown。用法：doc=<id 或标题片段> 或 path=<库内 PDF 路径>；只看某页给 page，只看某张给 label（如 "Fig. 3"）。默认幂等：图已在库里就直接返回（不重抽），force=true 才重抽。返回的 figures[i].md 是现成的 `![图注](<路径>)`，**直接粘进回复**即可在对话里显示原图；回答里一般贴与结论直接相关的 1–2 张，不要堆图。入库（kb_ingest）时已自动抽图；老库或换机后没图时用 all=true 全库补（按篇有预算上限，truncated=true 表示还有页没抽完，可再调或加 force=true）。doc 可给逗号分隔的多个（如 "282,210"），path 也可直接给**目录**（该目录下所有库内 PDF）——按需补哪一片就只动那几篇，不会碰全库。"""
    # doc / path / all 三选一，缺省项**不入请求**：引擎按"三者都没有"回一条明确的 error，
    # 而不是拿空字符串去匹配文档（那会静默命中一篇毫不相干的文献）。
    payload = {"kb_root": _root(kb_root), "force": bool(force), "all": bool(all)}
    if str(doc or "").strip():
        payload["doc"] = str(doc).strip()
    if str(path or "").strip():
        payload["path"] = str(path).strip()
    # page/limit 为 0（未传）时不入请求：缺省由引擎给（page 不限页、limit 默认 8 / 上限 30）。
    if page:
        payload["page"] = int(page)
    if str(label or "").strip():
        payload["label"] = str(label).strip()
    if limit:
        payload["limit"] = int(limit)
    display = _resolve_format(format)
    return _emit(display, await engine.call("figures", payload),
                 render_app.render_figures, render_terminal.render_figures_terminal)


@_register
async def kb_stats(kb_root: str = "", format: str = "auto") -> str:
    """查看知识库统计：文档数、分块数、向量数、最近入库列表及数据库位置。检索无命中时先调它确认库里有什么。
    format 展示形态（默认 auto）：auto / markdown（现有格式，逐字不变）/ terminal（终端卡片）/ json（结构化）。"""
    display = _resolve_format(format)
    return _emit(display, await engine.call("stats", {"kb_root": _root(kb_root)}),
                 render_stats, render_terminal.render_stats_terminal)


_LIBRARY_ACTIONS = ("build", "plan", "stats")
_LIBRARY_MODES = ("hardlink", "link", "copy", "symlink")


def _resolve_prune(value):
    """prune 三态：true（默认）/ false / "force"。

    引擎（``cmd_library``）文档化的三态：false 不清理；true 只清自己记录过、且源文件仍在的
    旧落位；``"force"`` 连带清掉"源已不在"的残留（那可能是最后一 copy，所以默认保留）。
    旧 schema 是 bool —— ``prune="force"`` 会被 pydantic 直接拒掉，「强制清理」这条引擎能力
    在 MCP 侧根本没有入口（评审 P3-2）。这里改成 bool | str 并显式解析三态。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off", "none"):
        return False
    if text == "force":
        return "force"
    raise ValueError("未知 prune：%r（可用：true / false / \"force\"）" % (value,))


@_register
async def kb_library(action: str = "build", target: str = "", mode: str = "hardlink",
                     min_score: int | None = None, include_non_pdf: bool = False,
                     prune: bool | str = True, kb_root: str = "",
                     format: str = "auto") -> str:
    """把库里 PDF 整理成面向用户的「按领域分类的文件夹树」：<target>/<领域>/<子领域>/作者 年 - 标题.pdf，同时生成可搜索的 catalog.html、Excel 能打开的 index.csv、README.md。默认硬链接落位（同盘不占空间），跨盘自动退化成复制。action=build 落盘；action=plan 只预览；action=stats 只看领域分布。mode 可选 hardlink（默认）/ copy / symlink。min_score 是归类阈值（默认 3，越大越保守；**传 0 表示尽量归类**，0 不会被当成"没传"）。prune=true（默认）只清理自己记录过且源文件仍在的旧落位；prune=false 不清理；prune="force" 连带清掉"源已不在"的残留。分类只用元数据 + 正文关键词（离线确定性），判不出来进 00-uncategorized。
    format 展示形态（默认 auto）：auto=按宿主能力选（非 TTY → markdown 摘要）；markdown=摘要卡片（篇数 / 领域表 / 目录·目录页·索引表 / 未纳入前 5 条，字段与 DSH 侧卡片同构，600 篇库也只有几 KB）；terminal=定宽终端卡片；json=结构化结果（**含 files 明细**，600 篇库约 80 KB，脚本/调试用）。"""
    act = str(action or "build").strip().lower()
    if act not in _LIBRARY_ACTIONS:
        raise ValueError("未知 action：%r（可用：build / plan / stats）" % (action,))
    how = str(mode or "hardlink").strip().lower()
    if how not in _LIBRARY_MODES:
        raise ValueError("未知 mode：%r（可用：hardlink / link / copy / symlink）" % (mode,))
    # min_score=0 必须原样透传：旧实现 `int(min_score or 3)` 会把显式 0 静默改成 3，
    # 调用方要求的「尽量归类、别留未归类」失效（与 DSH 半边 `min_score !== undefined` 不一致）。
    try:
        score = 3 if min_score is None else int(min_score)
    except (TypeError, ValueError):
        raise ValueError("min_score 必须是整数（当前 %r）" % (min_score,))
    payload = {"action": act, "kb_root": _root(kb_root), "mode": how, "min_score": score,
               "include_non_pdf": bool(include_non_pdf), "prune": _resolve_prune(prune)}
    if str(target or "").strip():
        payload["target"] = str(target).strip()
    display = _resolve_format(format)
    return _emit(display, await engine.call("library", payload),
                 render_library, render_terminal.render_library_terminal)


@_register
async def kb_dedup(kb_root: str = "") -> str:
    """清理知识库中的重复文档：删除 sha256 与早期文档相同的后来入库项（保留最早 id），同步清除其分块/向量/缓存。返回 removed 与当前总数。反复调用安全。"""
    return render_json(await engine.call("dedup", {"kb_root": _root(kb_root)}))


@_register
async def kb_clear(kb_root: str = "", confirm: bool = False) -> str:
    """清空知识库中的全部文献与索引（不可恢复）。必须显式传 confirm=true 才会执行，否则拒绝。"""
    return render_json(await engine.call("clear", {"kb_root": _root(kb_root), "confirm": confirm}))


@_register
async def kb_fetch(identifiers: list[str], target_dir: str = "", ingest: bool = False,
                   kb_root: str = "", budget_s: float | None = None) -> str:
    """按 DOI / arXiv ID 把论文 PDF 下载到本地目录（默认 <kb_root>/downloads，可用 target_dir 覆盖）。按标准元标签与公开 API 解析地址，顺序为：arXiv 直连 → 出版商正式版（落地页 citation_pdf_url；在校园网/机构订阅网络下可直接取得订阅版 PDF，无需额外配置）→ 落地页内常见 pdf 链接 → 开放获取兜底（Unpaywall / Crossref）。只做常规抓取，不绕过付费墙、不访问 Sci-Hub、不伪造凭据。ingest=true 时下载完直接入库（增量按 sha256 自动跳过已入库文件，重复调用安全）。下载后不会自动进 Zotero——需要时在 Zotero 里「文件→添加文件」或拖入该目录 PDF 入库。
    落盘结构：<目标目录>/<来源>/<年份>/<标题>__<内容哈希8>.pdf，并在 <目标目录>/manifest.json 维护索引（同一内容自动去重；旧版平铺文件保留原位，首次建索引时标记为 legacy）。
    budget_s：本批总墙钟上限（秒，0=不限；默认取环境变量 KB_BATCH_BUDGET_S）。超预算时剩余条目逐条记为 skipped、reason=budget（计入 deferred），整批仍算跑完——要无人值守跑长批就传它，别让宿主超时把整批掐断。"""
    # 网络环境与 DSH 半边对齐：宿主会告诉引擎当前是校园网还是家宽，从而给出正确的取用提示。
    # MCP 侧没有宿主可问，改用 KB_RAG_NET_ENV 显式声明（未声明即 unknown，引擎按 unknown 处理）。
    payload = {"identifiers": identifiers, "target_dir": target_dir or None,
               "ingest": bool(ingest), "kb_root": _root(kb_root),
               "network": {"env": os.environ.get("KB_RAG_NET_ENV") or None}}
    if budget_s is not None:
        try:
            payload["budget_s"] = float(budget_s)
        except (TypeError, ValueError):
            raise ValueError("budget_s 必须是数字（秒，0=不限；当前 %r）" % (budget_s,))
    return render_fetch(await engine.call("fetch", payload))


# ── kb_mcp_status：一份事实，三种形态 ──────────────────────────────────────
# markdown 渲染必须与 1.7.0 逐字一致（回归基线），所以**事实收集**与**排版**分开：
# _status_markdown 只负责把 facts 摆成原来的行序，terminal / json 走同一份 facts。
# 唯一新增的内容是 mcp-app 那条能力缺口——它是本次新增的交付面，必须如实报告。


def _app_note():
    """MCP App 面的状态：注册了要说，没注册更要说（契约 §4 要求能力缺口可见）。"""
    if APP_STATE.get("registered"):
        note = ("mcp-app: 已注册 %s（KB_MCP_APP=1；宿主支持 MCP Apps 时用它渲染答案卡片）"
                % APP_URI)
        if APP_STATE.get("tool_meta") == "unsupported":
            # 老 SDK 上工具 _meta 退化了：资源还在，但宿主可能因此不去挂卡片——如实报告，
            # 别让状态卡说"已注册"就完事。
            note += ("；当前 mcp SDK 不支持 tool(meta=…)，kb_rag 的 _meta 缺 resourceUri"
                     "（资源仍可单独打开；升级到较新的 1.x 可恢复）")
        return note
    return ("mcp-app: 未注册（本版本仅终端渲染）—— %s；宿主没有 MCP Apps 面时属正常，"
            "需要答案卡片时在启动环境里设 KB_MCP_APP=1"
            % (APP_STATE.get("reason") or "未请求"))


def _status_facts():
    """收集状态事实（只读：不拉引擎、不建库，与 1.7.0 的副作用口径一致）。"""
    root = Path(default_kb_root())
    dbs = sorted(p.name for p in root.glob("*.sqlite")) if root.is_dir() else []
    kb = {"path": str(root), "exists": root.is_dir(), "dbs": dbs, "warnings": []}
    # #56 优先 kb.sqlite（引擎固定写这个名）；否则取**最近修改**的那个。
    # 旧实现取字母序第一个 ./*.sqlite：目录里留着旧库/备份时，统计到的是无关文件，
    # 而且下面的“两边是否同一个库”判断也跟着错。
    primary = None
    if dbs:
        candidate = root / "kb.sqlite"
        if candidate.is_file():
            primary = candidate
        else:
            try:
                primary = max((root / d for d in dbs), key=lambda p: p.stat().st_mtime)
            except OSError:
                primary = root / dbs[0]
    if primary is not None:
        n = _local_doc_count(primary)
        if n is not None:
            kb["doc_count"] = n
            kb["primary_db"] = primary.name
    # 只报"默认库存在/不存在"是不够的：**存在但和 DSH 用的不是同一个库**才是最常见的坑
    # ——两边都非空，读到的却是完全不同的语料，而且不会有任何报错。
    cwd_db = Path.cwd() / ".kb" / "kb.sqlite"
    try:
        different = (cwd_db.is_file() and primary is not None
                     and cwd_db.resolve() != primary.resolve()) if primary is not None else cwd_db.is_file()
    except OSError:
        different = False
    if different:
        n_cwd = _local_doc_count(cwd_db)
        kb["warnings"].append(
            "当前工作目录下还有一个旧库：%s（%s 文档）。1.7.2 起 DSH/MCP 默认都用共享数据根（上面的路径），"
            "不会自动扫描它；若想继续用旧库，请显式传 kb_root，或设 KB_RAG_ROOT / config.json 的 kb_root。"
            % (cwd_db, "?" if n_cwd is None else n_cwd))
    elif not dbs:
        kb["warnings"].append(
            "默认共享数据根没有库文件：1.7.2 起 DSH/MCP 共用同一份 config.json。"
            "如果你在旧版的工作区 .kb 入库过，请显式传 kb_root，或设 KB_RAG_ROOT / config.json 的 kb_root 指回旧库。")
    return {
        "kind": "mcp_status",
        "python": CAPABILITIES.get("python"),
        "engine": {"name": ENGINE_PATH.name, "exists": bool(CAPABILITIES.get("engine"))},
        "enabled": list(ENABLED_TOOLS),
        "quarantined": dict(QUARANTINED_TOOLS),
        "notes": list(CAPABILITY_NOTES) + [_app_note()],
        "kb_root": kb,
        "structural_gaps": [dict(g) for g in availability.STRUCTURAL_GAPS],
        # 模型缓存：缺模型不会报错，只会让检索静默降级为关键词，所以必须在状态卡里可见。
        "models": availability.model_facts(),
        "app": dict(APP_STATE, uri=APP_URI),
        "server_version": SERVER_VERSION,
    }


def _status_markdown(f):
    """1.7.0 的 markdown 原样复刻（行序、标点、空行都不许动；mcp-app 缺口是唯一新增行）。"""
    lines = ["**kb-rag MCP 服务状态**"]
    lines.append("Python：%s · 引擎：%s（%s）" % (
        f["python"], f["engine"]["name"],
        "存在" if f["engine"]["exists"] else "缺失"))
    lines.append("")
    lines.append("**已启用工具（%d）**" % len(f["enabled"]))
    lines.append(" · ".join(f["enabled"]) or "（无）")
    if f["quarantined"]:
        lines.append("")
        lines.append("**已隔离工具（%d）** —— 不注册，调用时工具不存在" % len(f["quarantined"]))
        for name in sorted(f["quarantined"]):
            lines.append("- %s：%s" % (name, f["quarantined"][name]))
    if f["notes"]:
        lines.append("")
        lines.append("**能力缺口（工具仍可用，但会退化）**")
        for n in f["notes"]:
            lines.append("- " + n)
    if f.get("models"):
        lines.append("")
        lines.append("**模型缓存**")
        for role, label in (("embed", "嵌入"), ("rerank", "精排")):
            m = f["models"].get(role) or {}
            state = "已缓存" if m.get("installed") else ("半截下载" if m.get("partial") else "未下载")
            lines.append("- %s %s：%s" % (label, m.get("name") or "—", state))
        if not all((f["models"].get(r) or {}).get("installed") for r in ("embed", "rerank")):
            lines.append("- 未下载不影响安装：首次检索会自动下载（约 100 MB）；"
                         "慢/离线可设 HF_ENDPOINT 或先跑 kb_engine.py models_download")
    lines.append("")
    lines.append("**知识库路径**")
    kb = f["kb_root"]
    lines.append("- 默认根目录：%s（%s）" % (kb["path"], "存在" if kb["exists"] else "不存在"))
    lines.append("- 库文件：%s" % (", ".join(kb["dbs"]) if kb["dbs"] else "未找到 *.sqlite"))
    if kb.get("doc_count") is not None:
        lines.append("- 默认库文档数：%s" % kb["doc_count"])
    for w in kb.get("warnings") or []:
        lines.append("- ⚠ " + w)
    lines.append("- 覆盖方式：KB_RAG_ROOT 环境变量，或每次调用传 kb_root")
    lines.append("")
    lines.append("**DSH 侧有、MCP 结构性没有的能力（%d 项）**" % len(f["structural_gaps"]))
    for g in f["structural_gaps"]:
        lines.append("- %s —— MCP 侧：%s" % (g["capability"], g["mcp"]))
    return "\n".join(lines)


@_register
async def kb_mcp_status(format: str = "auto") -> str:
    """查看本 MCP 服务的能力与**功能隔离**结果：哪些工具已启用、哪些被隔离及原因、本机环境探测结果、当前知识库路径与库是否存在，以及 DSH 插件侧有而 MCP 结构性没有的能力清单。工具"不见了"或报错难懂时先调它。不查引擎、不写盘。
    format 展示形态（默认 auto）：auto / markdown（现有格式，逐字不变）/ terminal（终端卡片）/ json（结构化事实，含 enabled / quarantined / notes / kb_root / structural_gaps / app）。"""
    display = _resolve_format(format)
    return _emit(display, _status_facts(), _status_markdown,
                 render_terminal.render_status_terminal)


if __name__ == "__main__":
    mcp.run()
