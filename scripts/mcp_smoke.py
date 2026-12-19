#!/usr/bin/env python3
"""mcp_smoke.py — kb-rag 一键安装器的 MCP 冒烟客户端（纯标准库，零第三方依赖）。

做一件事：在给定的物化插件目录里真起 `mcp/server.py`（stdio），完成
`initialize` → `notifications/initialized` → `tools/list` 三步，然后把结果以**一行 JSON**
打到 stdout，给 PowerShell 安装器（scripts/install-codex.ps1）解析。

为什么不用官方 mcp SDK 写这个客户端：
  * 冒烟要在"依赖装好之前/之后"都能跑——SDK 本身就是待验证的依赖之一，用它验证它自己没意义；
  * 只要 JSON-RPC 的四个字段，标准库 subprocess + json 足够，且不受 SDK 版本 API 漂移影响；
  * 失败原因要能原样回传（server 的 stderr traceback 最后 20 行），装机器上排错靠的就是这个。

**两种判定，别混为一谈**（2026-11-29 起）：

  * **结构集（structural）**：加 `KB_MCP_NO_PROBE=1` 再起一次，此时服务端不做能力探测，
    应当注册出模板里的全部 14 个工具（13 基础 + `kb_library`）。少于 14 = 模板被裁 /
    server 起错版本 → **失败**。
  * **真实探测（probed）**：按本机能力隔离后的工具表。缺 Zotero 时 `kb_zotero` 不注册是
    **设计如此**（`kb_mcp_status` 会解释），只要求核心工具（`--require`）齐全即可。

旧行为（单一 `--expect` 硬判总数）会把"本机没有 Zotero"误报成安装失败——首次安装最
常见的机器就是没有 Zotero。现在 `--expect` 只作为可选的最小数量下限（默认 0 关闭）。

用法：
    python scripts/mcp_smoke.py --server-dir <物化插件目录> [--python <解释器>]
                               [--timeout 60] [--expect-structural 14]
                               [--require kb_search,kb_rag,kb_stats,kb_mcp_status]
                               [--no-structural] [--format markdown] [--kb-root <路径>]

退出码：0 = 冒烟通过；1 = 冒烟失败（JSON 里 error 说明原因）；2 = 参数/路径问题。

输出示例：
    {"ok": true, "serverInfo": {"name": "kb-rag", "version": "1.7.1"}, "toolCount": 14,
     "tools": ["kb_ingest", ...], "expect": 0, "structuralCount": 14, "structuralExpected": 14,
     "quarantined": [{"name": "kb_zotero", "reason": "zotero 不可用 —— 本机未找到 zotero.sqlite；…"}],
     "required": ["kb_search", ...], "requiredMissing": [], "elapsedMs": 2600, "error": null,
     "stderrTail": ""}
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "kb-rag-oneclick", "version": "1.0.0"}

#: 结构集：模板应当注册的全部工具。环境性隔离（缺 Zotero / 缺 Node）**不改变**这个数，
#: 只有模板被裁或 server 起错版本才会少——所以它是"发布物完整性"的判据。
#: 1.7.0 起 = 14（13 基础 + kb_library）；与 `agents/lib/mcpsmoke.mjs` 的
#: `EXPECTED_TOOL_COUNT`、`mcp-server/availability.py` 的 `ALL_TOOLS` 三处必须同值。
EXPECTED_TOOLS = 14
#: 无论本机能力如何都必须注册的工具：少任何一个，插件的核心用途就不成立。
REQUIRED_TOOLS = ("kb_search", "kb_rag", "kb_stats", "kb_mcp_status")
#: 服务端隔离日志：`[kb-rag-mcp] 工具 kb_zotero 已隔离：zotero 不可用 —— …`
_QUAR_RE = re.compile(r"工具\s+(\w+)\s+已隔离[：:]\s*(.+)$")


class Session:
    """最小 MCP stdio 客户端：一次只发一条请求，按 id 收响应。"""

    def __init__(self, argv, cwd, env, timeout):
        self.timeout = timeout
        self.proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.err_lines: list[str] = []
        self._next_id = 0
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump_out(self):
        try:
            for line in self.proc.stdout:                      # type: ignore[union-attr]
                self.lines.put(line)
        except Exception:                                       # pragma: no cover
            pass

    def _pump_err(self):
        try:
            for line in self.proc.stderr:                       # type: ignore[union-attr]
                self.err_lines.append(line.rstrip("\r\n"))
                del self.err_lines[:-40]
        except Exception:                                       # pragma: no cover
            pass

    def send(self, payload):
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def call(self, method, params=None):
        self._next_id += 1
        rid = self._next_id
        body = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        self.send(body)
        deadline = time.time() + self.timeout
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                raise TimeoutError("等待 %s 响应超时（%.0fs）；进程存活=%s"
                                   % (method, self.timeout, self.proc.poll() is None))
            try:
                line = self.lines.get(timeout=min(remain, 1.0))
            except queue.Empty:
                if self.proc.poll() is not None:
                    tail = "\n".join(self.err_lines[-20:])
                    raise RuntimeError("server 提前退出（code=%s）%s"
                                       % (self.proc.returncode, ("\n" + tail) if tail else ""))
                continue
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue                                        # 非 JSON 行（日志）忽略
            if msg.get("id") != rid:
                continue                                        # 通知/别的响应
            if "error" in msg:
                raise RuntimeError("%s 返回错误：%s" % (method, msg["error"]))
            return msg.get("result") or {}

    def notify(self, method, params=None):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        self.send(body)

    def close(self):
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def emit(payload, code):
    # ensure_ascii=True：JSON 行只含 ASCII（中文被转成 \uXXXX）。Windows PowerShell 5.1 读原生进程
    # 的 stdout 常按 OEM 码页解码，非 ASCII 字节日志/错误串会变乱码；ASCII 转义跨编码最稳，
    # ConvertFrom-Json 会把它还原成中文。
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return code


def parse_quarantined(err_lines):
    """从服务端 stderr 里解析隔离结论：[(工具名, 原因)] → [{"name","reason"}]（去重保序）。"""
    out, seen = [], set()
    for line in err_lines or []:
        m = _QUAR_RE.search(line)
        if not m:
            continue
        name, reason = m.group(1), m.group(2).strip()
        if name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "reason": reason})
    return out


def run_session(python_exe, server_py, server_dir, env, timeout, sink=None):
    """起一次服务端，跑完整三步握手，返回工具表与 serverInfo。

    ``sink`` 会在结束时收到 stderr 尾部（异常路径也要能拿到，所以放在 finally）。
    """
    session = None
    try:
        session = Session([python_exe, server_py], server_dir, env, timeout)
        init = session.call("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        })
        session.notify("notifications/initialized")
        listed = session.call("tools/list", {})
        return {
            "tools": [t.get("name", "") for t in (listed.get("tools") or [])],
            "serverInfo": init.get("serverInfo") or {},
            "protocolVersion": init.get("protocolVersion") or "",
            "errLines": list(session.err_lines),
        }
    finally:
        if session is not None:
            if sink is not None:
                sink.extend(session.err_lines[-20:])
            session.close()


def main(argv=None):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--server-dir", required=True,
                    help="物化后的插件目录（内含 mcp/server.py 与 kb_engine.py）")
    ap.add_argument("--python", default="", help="解释器（默认本进程解释器）")
    ap.add_argument("--timeout", type=float, default=60.0, help="单步等待秒数（默认 60）")
    ap.add_argument("--expect-structural", type=int, default=EXPECTED_TOOLS,
                    help="结构集期望值（NO_PROBE 下应注册的工具数，默认 %d）" % EXPECTED_TOOLS)
    ap.add_argument("--require", default=",".join(REQUIRED_TOOLS),
                    help="真实探测下必须有工具（逗号分隔，默认 %s）" % ",".join(REQUIRED_TOOLS))
    ap.add_argument("--no-structural", action="store_true",
                    help="跳过结构集探测（只跑真实探测）")
    ap.add_argument("--expect", type=int, default=0,
                    help="可选：最小工具数下限（默认 0 关闭；旧版用固定总数硬判，会把隔离误报成失败）")
    ap.add_argument("--format", default="markdown", help="注入 KB_MCP_FORMAT（默认 markdown）")
    ap.add_argument("--kb-root", default="", help="注入 KB_RAG_ROOT（默认沿用环境）")
    args = ap.parse_args(argv)

    server_dir = os.path.abspath(os.path.expanduser(args.server_dir))
    server_py = os.path.join(server_dir, "mcp", "server.py")
    if not os.path.isfile(server_py):
        return emit({"ok": False, "error": "找不到 %s（插件没有物化完整？）" % server_py,
                     "toolCount": 0, "tools": []}, 2)
    engine_py = os.path.join(server_dir, "kb_engine.py")
    if not os.path.isfile(engine_py):
        return emit({"ok": False, "error": "找不到 %s（引擎没随插件走）" % engine_py,
                     "toolCount": 0, "tools": []}, 2)

    python_exe = args.python or sys.executable
    base_env = dict(os.environ)
    base_env["KB_MCP_FORMAT"] = args.format
    if args.kb_root:
        base_env["KB_RAG_ROOT"] = args.kb_root
    base_env.setdefault("PYTHONIOENCODING", "utf-8")
    base_env.setdefault("PYTHONUTF8", "1")
    base_env.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    required = [x for x in (args.require or "").replace(",", " ").split() if x]
    expect_min = int(args.expect or 0)
    started = time.time()
    sink: list[str] = []
    probed = {"tools": [], "serverInfo": {}, "protocolVersion": "", "errLines": []}
    structural = None
    problems = []

    try:
        probed = run_session(python_exe, server_py, server_dir, base_env, args.timeout, sink)
        tools = probed["tools"]
        if not tools:
            problems.append("tools/list 为空")
        not_kb = [t for t in tools if not t.startswith("kb_")]
        if not_kb:
            problems.append("出现非 kb_* 工具：%s" % ", ".join(not_kb[:5]))
        missing = [t for t in required if t not in tools]
        if missing:
            problems.append("缺少必需工具：%s" % "、".join(missing))
        if expect_min and len(tools) < expect_min:
            problems.append("工具数 %d < 下限 %d" % (len(tools), expect_min))
        if not args.no_structural:
            senv = dict(base_env)
            senv["KB_MCP_NO_PROBE"] = "1"
            try:
                structural = run_session(python_exe, server_py, server_dir, senv, args.timeout)
            except Exception as exc:                            # noqa: BLE001
                problems.append("结构集探测失败：%s: %s" % (type(exc).__name__, exc))
            else:
                have = len(structural["tools"])
                if have != int(args.expect_structural):
                    problems.append("结构集 %d ≠ 期望 %d（模板被裁过？）"
                                    % (have, int(args.expect_structural)))
    except Exception as exc:                                    # noqa: BLE001
        elapsed = int((time.time() - started) * 1000)
        return emit({
            "ok": False,
            "serverInfo": {},
            "toolCount": 0,
            "tools": [],
            "expect": expect_min,
            "structuralCount": None,
            "structuralExpected": int(args.expect_structural),
            "quarantined": [],
            "required": required,
            "requiredMissing": required,
            "protocolVersion": "",
            "elapsedMs": elapsed,
            "error": "%s: %s" % (type(exc).__name__, exc),
            "stderrTail": "\n".join(sink[-20:]),
        }, 1)

    tools = probed["tools"]
    payload = {
        "ok": not problems,
        "serverInfo": {"name": probed["serverInfo"].get("name", ""),
                       "version": probed["serverInfo"].get("version", "")},
        "toolCount": len(tools),
        "tools": tools,
        "expect": expect_min,
        # 结构集 = 模板完整性；真实探测 = 本机可用工具。两个数不同是正常的（隔离）。
        "structuralCount": len(structural["tools"]) if structural is not None else None,
        "structuralExpected": int(args.expect_structural),
        "quarantined": parse_quarantined(probed["errLines"]),
        "required": required,
        "requiredMissing": [t for t in required if t not in tools],
        "protocolVersion": probed["protocolVersion"],
        "elapsedMs": int((time.time() - started) * 1000),
        "error": "; ".join(problems) if problems else None,
        "stderrTail": "\n".join(probed["errLines"][-10:]) if problems else "",
    }
    return emit(payload, 0 if not problems else 1)


if __name__ == "__main__":
    sys.exit(main())
