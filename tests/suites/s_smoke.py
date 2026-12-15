"""首装契约（离线）：`scripts/mcp_smoke.py` 的结构集 / 必需工具 / 隔离解析。

为什么单列一条：这两个常量决定"没有 Zotero 的机器会不会被误判成安装失败"，而它正是
1.7.0 首次安装最常见的环境（2026-11-29 外部审计实测：PS 一键安装直接 exit 1，插件其实已装好）。
改动这里必须留下回归证据 —— 旧的"总数 = 11 硬判"就是这么把隔离误报成失败的。

这次发版的 P0 教训：`EXPECTED_TOOLS = 13` 被这套件断言成"恒为 13"，把错值固化成了契约，
于是 `kb_library` 加进 MCP（14 个）后全量测试仍然全绿，而适配器安装链必失败。所以这里
不再只比常量：结构集必须与 `mcp-server/availability.py` 的 `ALL_TOOLS`、以及 `server.py`
里真正 `@_register` 的工具名**三方一致**。

本套件只验契约常量与日志解析，不起服务端（起服务端的部分在 s_mcp 与安装器隔离矩阵里跑）。
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

SUITE = {"id": "smoke", "title": "首装契约：结构集 / 必需工具 / 隔离日志解析", "tags": ["fast"]}


def _load(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)                                        # type: ignore[union-attr]
    return mod


def _load_smoke():
    return _load("kb_mcp_smoke_under_test", REPO / "scripts" / "mcp_smoke.py")


def _load_availability():
    # stdlib-only（不 import mcp SDK），离线安全。
    return _load("kb_mcp_availability_under_test", REPO / "mcp-server" / "availability.py")


def run(ctx):
    mod = _load_smoke()
    avail = _load_availability()

    ctx.check("结构集恒为 14（环境性隔离不改变它）", mod.EXPECTED_TOOLS == 14, mod.EXPECTED_TOOLS)
    ctx.check("必需工具是四个核心工具",
              set(mod.REQUIRED_TOOLS) == {"kb_search", "kb_rag", "kb_stats", "kb_mcp_status"},
              list(mod.REQUIRED_TOOLS))

    # —— 三方一致：mcp_smoke 的期望值 == availability 的注册名单 == server.py 真正注册的工具 ——
    all_tools = list(getattr(avail, "ALL_TOOLS", ()))
    ctx.check("结构集期望值 == availability.ALL_TOOLS 的个数（加工具时不会只改一半）",
              len(all_tools) == mod.EXPECTED_TOOLS, {"EXPECTED_TOOLS": mod.EXPECTED_TOOLS,
                                                     "ALL_TOOLS": len(all_tools)})
    server_py = REPO / "mcp-server" / "server.py"
    server_src = server_py.read_text(encoding="utf-8", errors="replace")
    registered = re.findall(r"^@_register$", server_src, re.M)
    declared = re.findall(r"^async def (kb_\w+)\(", server_src, re.M)
    ctx.check("server.py 的 @_register 个数 == availability.ALL_TOOLS 的个数",
              len(registered) == len(all_tools), {"@_register": len(registered),
                                                  "ALL_TOOLS": len(all_tools)})
    ctx.check("server.py 注册的工具名集合 == availability.ALL_TOOLS（双向，不多不少）",
              set(declared) == set(all_tools),
              {"only_in_server": sorted(set(declared) - set(all_tools)),
               "only_in_availability": sorted(set(all_tools) - set(declared))})

    real = ("[kb-rag-mcp] 工具 kb_zotero 已隔离：zotero 不可用 —— 本机未找到 zotero.sqlite；"
            "用 KB_MCP_ZOTERO_DB 指定路径，或调用时传 zotero_db")
    parsed = mod.parse_quarantined([real, "  " + real, "[kb-rag-mcp] ready (v1.8.0): 12 tools"])
    ctx.check("隔离日志解析出工具名与原因",
              bool(parsed) and parsed[0]["name"] == "kb_zotero" and "zotero" in parsed[0]["reason"],
              parsed)
    ctx.check("同一工具的重复日志只报一次", len(parsed) == 1, len(parsed))
    ctx.check("无关日志不产生隔离项", mod.parse_quarantined(["[kb-rag-mcp] ready"]) == [])

    ctx.check("模块暴露 EXPECTED_TOOLS / REQUIRED_TOOLS / parse_quarantined",
              all(hasattr(mod, n) for n in ("EXPECTED_TOOLS", "REQUIRED_TOOLS", "parse_quarantined")))
