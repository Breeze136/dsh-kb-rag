"""1.7.1 本地调用日志：紧凑 CSV、默认关闭、来源标记、轮转与隐私边界。

全部免模型、免网络；日志目录一律放在 ctx.tmpdir() 下。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import Engine, load_engine                              # noqa: E402

SUITE = {"id": "call-log", "title": "1.7.1 本地调用日志（开关/体积/来源/隐私）",
         "tags": ["fast"], "needs_models": False}

LINE_RE = re.compile(r"^\d+,[dmc],[a-z][a-z0-9_]*,[012],\d+$")


def _rows(log_root: Path):
    v1 = log_root / "v1"
    if not v1.is_dir():
        return []
    rows = []
    for path in sorted(v1.iterdir()):
        if path.suffix != ".csv":
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line:
                rows.append(line)
    return rows


def _v1_files(log_root: Path):
    v1 = log_root / "v1"
    return sorted(v1.iterdir()) if v1.is_dir() else []


def _unit_checks(ctx):
    mod = load_engine("kbe_call_log_unit")
    saved = (mod._CALL_LOG_ENABLED, mod._CALL_LOG_ROOT_DIR,
             mod._CALL_LOG_MAX_BYTES, mod._CALL_LOG_MAX_GROUPS)
    unit = ctx.tmpdir("calllog_unit")
    kb = str(unit / "kb")
    try:
        disabled = unit / "disabled"
        mod._CALL_LOG_ENABLED = False
        mod._CALL_LOG_ROOT_DIR = str(disabled)
        called = []
        resp = mod._invoke_logged("state", {}, lambda req: called.append(req) or {"ok": True})
        ctx.check("关闭时直通 handler，不建日志目录",
                  resp == {"ok": True} and len(called) == 1 and not disabled.exists(),
                  resp)

        default_root = str(mod._default_call_log_root())
        ctx.check("默认目录在用户本地，不在仓库内",
                  "kb-rag" in default_root and "calls" in default_root
                  and not default_root.startswith(str(REPO)), default_root)

        mod._CALL_LOG_ENABLED = True
        mod._CALL_LOG_ROOT_DIR = str(unit / "logs")
        mod._CALL_LOG_MAX_BYTES = 64 * 1024
        mod._CALL_LOG_MAX_GROUPS = 16

        def ok(req):
            return {"ok": True}

        def bad(req):
            return {"ok": False, "error": "business failure"}

        def boom(req):
            raise RuntimeError("boom")

        mod._invoke_logged("state", {"kb_root": kb, "query": "SECRET-QUERY-MARK",
                                     "path": "C:/private/paper.pdf"}, ok)
        mod._invoke_logged("search", {"kb_root": kb}, bad)
        try:
            mod._invoke_logged("rag", {"kb_root": kb}, boom)
        except RuntimeError:
            pass
        rows = _rows(unit / "logs")
        ctx.check("成功/业务失败/异常分别记 0/1/2",
                  [r.split(",")[3] for r in rows] == ["0", "1", "2"], rows)
        ctx.check("每行固定五列：时间,来源,命令,状态,耗时",
                  len(rows) == 3 and all(LINE_RE.match(r) for r in rows)
                  and rows[0].split(",")[1] == "c" and rows[0].split(",")[2] == "state"
                  and abs(int(rows[0].split(",")[0]) - time.time()) < 300, rows[:1])
        joined = "\n".join(rows)
        ctx.check("隐私白名单：不记录 query/路径原文",
                  "SECRET-QUERY-MARK" not in joined and "private" not in joined
                  and kb not in joined, joined[:160])
        files = _v1_files(unit / "logs")
        csvs = [p for p in files if p.suffix == ".csv"]
        ctx.check("文件名按工作区+库根匿名分组（16 位 hex）",
                  len(csvs) == 1
                  and re.fullmatch(r"[0-9a-f]{16}-[0-9a-f]{16}(\.1)?\.csv", csvs[0].name),
                  [p.name for p in files])
        ctx.check("密钥 16 字节、锁文件存在",
                  (unit / "logs" / "v1" / ".key").is_file()
                  and len((unit / "logs" / "v1" / ".key").read_bytes()) == 16
                  and (unit / "logs" / "v1" / ".lock").is_file())

        # 体积：1000 次典型调用应只有约 20 KB，远低于 64 KiB 单文件上限。
        for _ in range(1000):
            mod._invoke_logged("state", {"kb_root": kb}, ok)
        rows_all = _rows(unit / "logs")
        csvs = [p for p in _v1_files(unit / "logs") if p.suffix == ".csv"]
        total = sum(p.stat().st_size for p in csvs)
        ctx.check("1000 次调用约 20 KB，单条平均 <= 40 字节",
                  len(rows_all) == 1003 and all(LINE_RE.match(r) for r in rows_all)
                  and total <= 1003 * 40 and total < 64 * 1024,
                  "%d 行 / %d 字节" % (len(rows_all), total))

        # 轮转：把上限收紧到 120 字节，保证能稳定触发 .1.csv。
        mod._CALL_LOG_ROOT_DIR = str(unit / "rot")
        mod._CALL_LOG_MAX_BYTES = 120
        for _ in range(12):
            mod._invoke_logged("state", {"kb_root": kb}, ok)
        rot_files = [p for p in _v1_files(unit / "rot") if p.suffix == ".csv"]
        rot_rows = _rows(unit / "rot")
        ctx.check("超过上限时轮转并保留 .1.csv",
                  any(p.name.endswith(".1.csv") for p in rot_files)
                  and all(p.stat().st_size <= 120 for p in rot_files),
                  [(p.name, p.stat().st_size) for p in rot_files])
        ctx.check("轮转后无半行/拼行",
                  len(rot_rows) > 0 and all(LINE_RE.match(r) for r in rot_rows),
                  rot_rows[:3])

        # 组数上限：测试收紧到 1，新建第二组时必须淘汰最久未写入的组。
        mod._CALL_LOG_ROOT_DIR = str(unit / "groups")
        mod._CALL_LOG_MAX_BYTES = 64 * 1024
        mod._CALL_LOG_MAX_GROUPS = 1
        mod._invoke_logged("state", {"kb_root": str(unit / "kbA")}, ok)
        first = [p.name for p in _v1_files(unit / "groups") if p.suffix == ".csv"]
        mod._invoke_logged("state", {"kb_root": str(unit / "kbB")}, ok)
        second = [p.name for p in _v1_files(unit / "groups") if p.suffix == ".csv"]
        ctx.check("超过组数上限时淘汰最久未写入组",
                  len(first) == 1 and len(second) == 1 and first != second,
                  (first, second))

        # 日志路径不可写时，业务结果不受影响。
        blocker = unit / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        mod._CALL_LOG_ROOT_DIR = str(blocker / "logs")
        mod._CALL_LOG_MAX_BYTES = 64 * 1024
        resp = mod._invoke_logged("state", {"kb_root": kb}, ok)
        ctx.check("日志目录不可用不影响业务结果", resp == {"ok": True}, resp)
    finally:
        (mod._CALL_LOG_ENABLED, mod._CALL_LOG_ROOT_DIR,
         mod._CALL_LOG_MAX_BYTES, mod._CALL_LOG_MAX_GROUPS) = saved


def _origin_and_protocol_checks(ctx):
    root = ctx.tmpdir("calllog_protocol")
    kb = str(root / "kb")

    off_dir = root / "off_logs"
    with Engine(env_extra={"KB_CALL_LOG": "0", "KB_CALL_LOG_DIR": str(off_dir)}) as eng:
        resp = eng.call("state", {"kb_root": kb, "action": "read"})
    ctx.check("KB_CALL_LOG=0：正常响应且不创建日志",
              resp.get("ok") is True and not off_dir.exists(), resp)

    log_dir = root / "logs"
    origins = []
    for origin, extra in (("c", []), ("d", ["--kb-origin=dsh"]), ("m", ["--kb-origin=mcp"])):
        with Engine(env_extra={"KB_CALL_LOG": "1", "KB_CALL_LOG_DIR": str(log_dir)},
                    argv_extra=extra) as eng:
            resp = eng.call("state", {"kb_root": kb, "action": "read",
                                      "query": "SECRET-QUERY-MARK"})
        origins.append((origin, resp.get("ok")))
    rows = _rows(log_dir)
    ctx.check("来源：CLI=c / DSH=d / MCP=m",
              len(rows) == 3 and [r.split(",")[1] for r in rows] == ["c", "d", "m"]
              and all(ok for _, ok in origins), rows)
    ctx.check("协议日志同样不落查询原文",
              all("SECRET-QUERY-MARK" not in r for r in rows) and kb not in "\n".join(rows))

    err_dir = root / "err_logs"
    with Engine(env_extra={"KB_CALL_LOG": "1", "KB_CALL_LOG_DIR": str(err_dir)}) as eng:
        bad = eng.call("state", {"kb_root": kb, "action": "bogus"})
        raised = False
        try:
            eng.call("state", {"kb_root": {"bad": 1}})
        except RuntimeError:
            raised = True
    err_rows = _rows(err_dir)
    ctx.check("业务失败响应原样返回（ok=false）", bad.get("ok") is False, bad)
    # 合法 kb_root 与非法 kb_root 会落到不同的匿名组文件；组名含随机 key，
    # 按文件名读取时的跨组顺序没有时间语义。这里只核对两条状态各记录一次。
    err_statuses = sorted(r.split(",")[3] for r in err_rows)
    ctx.check("handler 抛异常时协议仍报错且日志状态为 2",
              raised and err_statuses == ["1", "2"], err_rows)

    rel_ws = ctx.tmpdir("calllog_relws")
    with Engine(env_extra={"KB_CALL_LOG": "1", "KB_CALL_LOG_DIR": "relative-calls"},
                cwd=rel_ws) as eng:
        resp = eng.call("state", {"kb_root": kb, "action": "read"})
    ctx.check("KB_CALL_LOG_DIR 相对路径被拒绝，不落 cwd",
              resp.get("ok") is True and not (rel_ws / "relative-calls").exists(), resp)

    blocker = root / "blocker"
    blocker.write_text("x", encoding="utf-8")
    with Engine(env_extra={"KB_CALL_LOG": "1", "KB_CALL_LOG_DIR": str(blocker / "logs")}) as eng:
        resp = eng.call("state", {"kb_root": kb, "action": "read"})
    ctx.check("日志目录不可用不影响引擎调用", resp.get("ok") is True, resp)


def _workspace_checks(ctx):
    root = ctx.tmpdir("calllog_ws")
    kb = str(root / "kb")

    ws_env = ctx.tmpdir("calllog_ws_env")
    (ws_env / ".kb-rag").mkdir(parents=True, exist_ok=True)
    env_log_dir = root / "ws_env_logs"
    (ws_env / ".kb-rag" / "engine.env").write_text(
        "KB_CALL_LOG=1\nKB_CALL_LOG_DIR=%s\n" % env_log_dir, encoding="utf-8")
    env = dict(os.environ)
    env.pop("KB_CALL_LOG", None)
    env.pop("KB_CALL_LOG_DIR", None)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(REPO / "kb_engine.py"), "state",
         json.dumps({"kb_root": kb, "action": "read"})],
        cwd=str(ws_env), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60)
    ctx.check("工作区 engine.env 不能擅自开启/重定向日志",
              proc.returncode == 0 and not env_log_dir.exists(),
              (proc.returncode, (proc.stderr or "")[:160]))

    iso_dir = root / "iso_logs"
    ws_a = ctx.tmpdir("calllog_ws_a")
    ws_b = ctx.tmpdir("calllog_ws_b")
    for ws in (ws_a, ws_b):
        with Engine(env_extra={"KB_CALL_LOG": "1", "KB_CALL_LOG_DIR": str(iso_dir)},
                    cwd=ws) as eng:
            eng.call("state", {"kb_root": kb, "action": "read"})
    csvs = [p for p in _v1_files(iso_dir) if p.suffix == ".csv"]
    ctx.check("同一库从不同工作区调用分不同日志组", len(csvs) == 2,
              [p.name for p in csvs])

    conc_dir = root / "conc_logs"

    def worker(_):
        with Engine(env_extra={"KB_CALL_LOG": "1", "KB_CALL_LOG_DIR": str(conc_dir)}) as eng:
            for _ in range(8):
                eng.call("state", {"kb_root": kb, "action": "read"})

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(worker, range(3)))
    conc_rows = _rows(conc_dir)
    conc_files = [p for p in _v1_files(conc_dir) if p.suffix == ".csv"]
    ctx.check("多进程并发追加：无拼行/半行，文件不超上限",
              len(conc_rows) > 0 and all(LINE_RE.match(r) for r in conc_rows)
              and all(p.stat().st_size <= 64 * 1024 for p in conc_files),
              "%d 行 / %d 文件" % (len(conc_rows), len(conc_files)))


def _source_checks(ctx):
    index = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    blocks = re.findall(r"argv:\s*\[python,\s*ENGINE_PATH[^\]]*\]", index)
    ctx.check("DSH 四处引擎启动（serve/一次性/models_download/root）都带来源标记",
              len(blocks) == 4 and all("ENGINE_ORIGIN_ARG" in b for b in blocks)
              and any('"root"' in b for b in blocks),
              len(blocks))

    spec = importlib.util.spec_from_file_location(
        "kbe_engine_client_call_log_test", REPO / "mcp-server" / "engine_client.py")
    ec = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ec)
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("stop after spawn args")

    original = ec.asyncio.create_subprocess_exec
    ec.asyncio.create_subprocess_exec = fake_exec
    try:
        try:
            asyncio.run(ec.EngineClient().ensure())
        except RuntimeError:
            pass
    finally:
        ec.asyncio.create_subprocess_exec = original
    ctx.check("MCP EngineClient 启动带 --kb-origin=mcp",
              len(calls) == 1 and calls[0][-1] == "--kb-origin=mcp", calls)


def run(ctx):
    _unit_checks(ctx)
    _origin_and_protocol_checks(ctx)
    _workspace_checks(ctx)
    _source_checks(ctx)
