#!/usr/bin/env python3
# dsh-session-dump.py — 把 DSH 会话转录转成可读文本（会话取证用）。
#
# 为什么要这个脚本：转录在 ~/.dsh/sessions/<workspace>/session-*/session.v4.jsonl.zstd，
# 是 zstd 压缩的 JSONL；直接 `type` 出来是一坨二进制，grep 也搜不到中文（控制台还是 GBK）。
# 本脚本按事件流解码、把 tool/call 的参数与 tool/result 的返回配对打印，默认写 UTF-8 文件。
#
# 用法:
#   python tools/dsh-session-dump.py --list                      # 列所有会话（id / cwd / 时间 / 大小）
#   python tools/dsh-session-dump.py --workspace . --latest      # 本工作区最近一个会话
#   python tools/dsh-session-dump.py --session session-b6afe460  # 前缀匹配
#   python tools/dsh-session-dump.py --latest --types tool/call,tool/result --clip 800
#   python tools/dsh-session-dump.py --latest --out reports/session.txt   # 默认就写文件
#
# 退出码：0 正常；2 找不到会话/依赖缺失。
import argparse
import json
import os
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
SESSIONS = HOME / "sessions"


def decompress(path):
    try:
        import zstandard  # noqa: WPS433
    except ImportError:
        sys.exit("缺少 zstandard：pip install zstandard（或设置 KB_PYTHON 指向装好它的解释器）")
    with open(path, "rb") as f:
        raw = zstandard.ZstdDecompressor().stream_reader(f).read()
    return raw.decode("utf-8", "replace")


def header_of(path):
    """只解前两行拿会话头（cwd / parentSession / createdAt），不整份解码。"""
    try:
        import zstandard  # noqa: WPS433
        with open(path, "rb") as f:
            reader = zstandard.ZstdDecompressor().stream_reader(f)
            buf = b""
            while len(buf) < 8192:
                chunk = reader.read(4096)
                if not chunk:
                    break
                buf += chunk
            first = buf.split(b"\n", 1)[0]
        return json.loads(first.decode("utf-8", "replace"))
    except Exception:
        return {}


def iter_sessions():
    if not SESSIONS.is_dir():
        return
    for ws_dir in sorted(SESSIONS.iterdir()):
        if not ws_dir.is_dir():
            continue
        for s_dir in sorted(ws_dir.iterdir()):
            f = s_dir / "session.v4.jsonl.zstd"
            if f.is_file():
                st = f.stat()
                yield {"id": s_dir.name, "path": str(f), "mtime": st.st_mtime, "bytes": st.st_size}


def clip(text, n):
    s = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    s = s.replace("\r", "")
    return s if len(s) <= n else s[:n] + " …[cut]"


def text_of(msg):
    """把 message/user 事件里的文本抽出来（跳过系统注入的上下文块）。"""
    def walk(x):
        if isinstance(x, str):
            return x
        if isinstance(x, list):
            return " ".join(walk(i) for i in x)
        if isinstance(x, dict):
            return " ".join(walk(x[k]) for k in ("text", "content", "parts", "value") if k in x)
        return ""
    return walk(msg)


def main():
    ap = argparse.ArgumentParser(description="DSH 会话转录 → 可读文本（tool/call + tool/result 配对）")
    ap.add_argument("--list", action="store_true", help="列出全部会话")
    ap.add_argument("--workspace", default=None, help="按会话头里的 cwd 过滤（如 . 或绝对路径）")
    ap.add_argument("--session", default=None, help="会话 id 前缀")
    ap.add_argument("--latest", action="store_true", help="在过滤结果里取最近一个")
    ap.add_argument("--types", default="tool/call,tool/result,user/message,turn/start,turn/end",
                    help="要输出的事件类型（逗号分隔）")
    ap.add_argument("--clip", type=int, default=1200, help="单条结果截断字符数（默认 1200）")
    ap.add_argument("--out", default=None, help="输出文件（默认 reports/session-<id>.txt）")
    args = ap.parse_args()

    sessions = list(iter_sessions())
    if not sessions:
        sys.exit("找不到会话目录：%s" % SESSIONS)

    if args.list:
        for s in sorted(sessions, key=lambda x: -x["mtime"]):
            h = header_of(s["path"])
            print("%-46s %s %8.1fKB  cwd=%s" % (
                s["id"][:46], time.strftime("%m-%d %H:%M", time.localtime(s["mtime"])),
                s["bytes"] / 1024.0, h.get("cwd", "?")))
        return 0

    picked = sessions
    if args.workspace:
        want = os.path.normcase(os.path.abspath(args.workspace))
        picked = []
        for s in sessions:
            cwd = header_of(s["path"]).get("cwd") or ""
            if cwd and os.path.normcase(os.path.abspath(cwd)) == want:
                picked.append(s)
        if not picked:
            sys.exit("该工作区没有会话：%s" % args.workspace)
    if args.session:
        picked = [s for s in picked if s["id"].startswith(args.session)]
        if not picked:
            sys.exit("没有匹配的会话：%s" % args.session)
    if args.latest or len(picked) > 1:
        picked = [max(picked, key=lambda x: x["mtime"])]
    target = picked[0]

    want = {t.strip() for t in args.types.split(",") if t.strip()}
    raw = decompress(target["path"])
    lines = []
    for ln in raw.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        t = rec.get("type")
        if t not in want:
            continue
        d = rec.get("data") or {}
        seq = rec.get("seq")
        if t == "tool/call":
            name = d.get("name") or ""
            arg = d.get("arguments") or d.get("args") or d.get("input") or ""
            lines.append("--- seq=%s CALL %s" % (seq, name))
            lines.append(clip(arg, min(args.clip, 700)))
        elif t == "tool/result":
            name = d.get("name") or ""
            res = d.get("result") or d.get("output") or d.get("content")
            lines.append("--- seq=%s RESULT %s" % (seq, name))
            lines.append(clip(res, args.clip))
        elif t == "user/message":
            txt = text_of(d)
            if "system-reminder" in txt or "runtime context" in txt.lower():
                continue
            lines.append("### seq=%s USER: %s" % (seq, clip(txt, 500)))
        else:
            lines.append("### seq=%s %s" % (seq, t.upper()))

    out = Path(args.out) if args.out else Path("reports") / ("session-%s.txt" % target["id"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print("会话：%s（cwd=%s）" % (target["id"], header_of(target["path"]).get("cwd", "?")))
    print("输出：%s（%d 行 / %d 字节）" % (out, len(lines), out.stat().st_size))
    return 0


if __name__ == "__main__":
    sys.exit(main())
