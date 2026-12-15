#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""init_paper_dir.py — 建一个论文项目骨架（kb-paper skill）

用法:
    python init_paper_dir.py <paper-id> [--root .] [--kb .kb] [--force]

做四件事:
  1) 建 8 个阶段目录 + refs/
  2) 从 templates/ 复制空表
  3) 写 state.yaml（stage=S0，kb 指纹基线，C1 用）
  4) 打印下一步命令

只读 .kb：用 mode=ro 取 docs 数与 mtime，绝不写。
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
TPL = os.path.join(SKILL, "templates")

DIRS = [
    "profile",
    "02-evidence",
    "03-argument",
    "04-drafts",
    "05-polished",
    "06-audit",
    "07-deliver/figures",
    "refs",
]

FILES = [
    ("00-brief.md", "00-brief.md"),
    ("profile/research-profile.md", "research-profile.md"),
    ("01-corpus.md", "01-corpus.md"),
    ("gaps.md", None),
    ("02-evidence/index.yaml", None),
    ("03-argument/claim-map.yaml", "claim-map.yaml"),
    ("03-argument/outline.md", None),
    ("06-audit/refs.report.md", "audit-report.md"),
]


def kb_fingerprint(kb_dir):
    db = os.path.join(kb_dir, "kb.sqlite")
    if not os.path.exists(db):
        return {"mtime": None, "docs": None, "note": "kb 不存在"}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
        docs = con.execute("select count(*) from docs").fetchone()[0]
        con.close()
    except Exception as e:  # noqa: BLE001
        docs = None
    return {"mtime": round(os.path.getmtime(db), 3), "docs": docs}


STUB = {
    "gaps.md": "# 库外缺口 / 检索死路（S1）\n\n```yaml\n- {kind: 外部文献, doi?: \"\", why: \"\", action: \"\"}\n```\n",
    "02-evidence/index.yaml": "# 证据卡索引（S2）：S3/S4 只读这一页\n- {id: EV-0001, claim: C-001, kb_locator: \"\", verify: n/a, usage: background, short: \"\"}\n",
    "03-argument/outline.md": "# 论证大纲（S3）\n\n## 一句话主线\n- 主张：\n- 最强反证：\n- 我们为什么不成立：\n\n## 节序\n1. \n\n## 预演反驳（交给 S6）\n1. \n2. \n3. \n",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paper_id")
    ap.add_argument("--root", default=".")
    ap.add_argument("--kb", default=None, help="知识库目录（默认 <root>/.kb）")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    root = os.path.abspath(a.root)
    paper = os.path.join(root, a.paper_id)
    kb = os.path.abspath(a.kb or os.path.join(root, ".kb"))

    if os.path.exists(paper) and os.listdir(paper) and not a.force:
        print("已存在且非空：%s\n要覆盖请加 --force（会保留已有文件不删）" % paper)
        return 1
    for d in DIRS:
        os.makedirs(os.path.join(paper, d), exist_ok=True)

    for rel, tpl in FILES:
        dst = os.path.join(paper, rel)
        if os.path.exists(dst):
            continue
        src = os.path.join(TPL, tpl) if tpl else None
        if src and os.path.exists(src):
            shutil.copyfile(src, dst)
        elif rel in STUB:
            with io.open(dst, "w", encoding="utf-8", newline="\n") as f:
                f.write(STUB[rel])

    state = os.path.join(paper, "state.yaml")
    if not os.path.exists(state):
        fp = kb_fingerprint(kb)
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with io.open(state, "w", encoding="utf-8", newline="\n") as f:
            f.write(
                "paper_id: %s\nstage: S0\nupdated: \"%s\"\n"
                "target_journal: TBD\nlanguage_route: zh-to-en\n"
                "artifacts: {}\ngates: {}\nwaivers: []\nhistory: []\n"
                "kb_fingerprint: {mtime: %s, docs: %s}\n"
                % (a.paper_id, now, fp["mtime"], fp["docs"])
            )

    print("建好了：%s" % paper)
    print("  目录：%s" % ", ".join(d.split("/")[0] for d in DIRS))
    print("  kb 指纹：%s" % json.dumps(kb_fingerprint(kb), ensure_ascii=False))
    print("\n下一步：")
    print("  1) 填 %s -> 00-brief.md 与 profile/research-profile.md" % a.paper_id)
    print("  2) python %s %s --stage S0" % (os.path.join(HERE, "gate.py"), a.paper_id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
