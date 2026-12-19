#!/usr/bin/env python3
# kb_fix_meta.py — 按 DOI 用 Crossref 权威元数据修正已入库文献。
#
# 现在只是引擎命令 `meta_fix` 的薄封装（唯一实现在 kb_engine.py）：
#   · 只填**空**字段（journal / authors / year / title），Zotero 迁进来的权威值不会被覆盖；
#   · 没有 DOI 的文档跳过并记原因；离线（KB_WEB_OFFLINE=1）或单条请求失败都不算错误；
#   · 期刊名在入库时已由引擎离线抽取（XMP / `/Subject` / 首页引证行），本脚本是**补漏**通道。
#
# 用法（在仓库根执行；-h 见参数）:
#   python tools/kb_fix_meta.py 10.5555/12345678             # 按 DOI 精修
#   python tools/kb_fix_meta.py --all                        # 全库：只补 journal 为空的行
#   python tools/kb_fix_meta.py 10.5555/12345678 --dry-run    # 只看会改什么
#   python tools/kb_fix_meta.py --like "some title fragment"  # 按路径/标题子串圈定
#   python tools/kb_fix_meta.py --db D:\your-papers\.kb\kb.sqlite
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(description="用 Crossref 补/修已入库文献的元数据（引擎 meta_fix 的封装）")
    ap.add_argument("dois", nargs="*", help="DOI 列表；省略时按 --all / --like 圈定")
    ap.add_argument("--all", action="store_true", help="全库扫描（默认只处理 journal 为空的行）")
    ap.add_argument("--like", metavar="SUBSTR", help="只处理路径或标题包含该子串的文档")
    ap.add_argument("--db", default=str(Path(".kb") / "kb.sqlite"),
                    help="kb.sqlite 路径（默认 ./.kb/kb.sqlite）")
    ap.add_argument("--dry-run", action="store_true", help="只报会改什么，不写库")
    ap.add_argument("--engine", default=os.environ.get("KB_ENGINE") or str(HERE.parent / "kb_engine.py"),
                    help="kb_engine.py 路径（默认仓库根）")
    args = ap.parse_args()

    engine = Path(args.engine)
    if not engine.exists():
        sys.exit("找不到引擎：%s（可用 --engine 或 KB_ENGINE 指定）" % engine)

    req = {"kb_root": str(Path(args.db).expanduser().resolve().parent), "dry_run": args.dry_run}
    if args.dois:
        req["dois"] = args.dois
        req["only_missing"] = False          # 点名 DOI = 重刷这些条目
    if args.like:
        req["like"] = args.like
    if args.all:
        req["only_missing"] = False

    proc = subprocess.run([sys.executable, str(engine), "meta_fix"],
                          input=json.dumps(req).encode("utf-8"),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        res = json.loads(proc.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except Exception:
        sys.exit("引擎没有返回 JSON（exit=%s）：%s"
                 % (proc.returncode, proc.stderr.decode("utf-8", "replace")[-400:]))
    if not res.get("ok"):
        sys.exit("引擎报错：%s" % res.get("error"))

    for rec in res.get("records") or []:
        print("[%s] 更新 %d 个字段 → %s（%s）"
              % (rec.get("doi"), len(rec.get("changed") or []), rec.get("journal") or "期刊未知",
                 ", ".join(rec.get("changed") or [])))
    for sk in res.get("skipped") or []:
        print("  跳过 %s：%s" % (sk.get("file"), sk.get("reason")))
    print("合计：扫描 %d 篇，更新 %d 篇，跳过 %d 篇%s"
          % (res.get("scanned", 0), res.get("updated", 0), res.get("skipped_n", 0),
             "（dry-run，未写库）" if res.get("dry_run") else ""))
    if res.get("offline"):
        print("提示：当前处于离线模式（KB_WEB_OFFLINE/KB_RAG_OFFLINE=1），一条请求都没发。")


if __name__ == "__main__":
    main()
