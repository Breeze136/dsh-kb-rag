"""kb-paper 写作流水线 skill：随包分发、目录型落点、闸门自检与脱敏。

这一层守四件事：
  ① **随包**：`docs/skills/kb-paper/` 是目录型 skill（SKILL.md + core/stages/routes/scripts），
     sync-skills 把它整棵树复制到 npm 包；安装器能把它写进 `<DSH_HOME>/skills/kb-paper/`；
  ② **能跑**：`evals/gate_selftest.py` 11/11；`init_paper_dir.py` 能建骨架；空模板过不了 S0；
  ③ **作用域**：D​SH-only（`hosts: none` + `dsh: true`），不污染三家宿主的包；
  ④ **脱敏**：没有个人路径 / 真实 DOI / 本领域外示例 / `TODO(user)`。

不需要模型；闸门只读本地 YAML。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "docs" / "skills" / "kb-paper"

SUITE = {"id": "kb-paper", "title": "kb-paper 写作流水线（分发 / 闸门 / 脱敏）",
         "tags": ["fast"], "needs_models": False}

REQUIRED = [
    "SKILL.md", "manifest.yaml", "README.md",
    "core/constitution.md", "core/artifact-contract.md", "core/state-machine.md",
    "stages/s0-intake.md", "stages/s2-evidence.md", "stages/s7-deliver.md",
    "routes/journal/generic.md", "routes/paper-type/research.md",
    "routes/language/zh-to-en.md", "adapters/kb-rag.md",
    "templates/00-brief.md", "templates/claim-map.yaml", "templates/EV-card.json",
    "scripts/gate.py", "scripts/init_paper_dir.py", "evals/gate_selftest.py",
]

BAD_LITERALS = ["C:\\Users", "/home/", "Desktop\\", "Bi" + "FeO3", "B" + "FO", "TODO(user)"]
BAD_DOI = re.compile(r"10\.(?!5555|0000)\d{4,9}/")


def _run(args, cwd=None, timeout=180):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=cwd, env=env, timeout=timeout)


def run(ctx):
    # ① 目录与关键文件
    missing = [rel for rel in REQUIRED if not (SKILL / rel).is_file()]
    ctx.check("kb-paper 目录型 skill 的关键文件齐全（%d 个）" % len(REQUIRED), not missing, missing)
    if missing:
        return

    # ② front-matter 作用域：DSH-only
    head = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    ctx.check("SKILL.md 声明 dsh: true（会写 <DSH_HOME>/skills/kb-paper/）",
              re.search(r"^dsh:\s*true\s*$", head, re.M) is not None, "")
    ctx.check("SKILL.md 声明 hosts: none（不进三家宿主包）",
              re.search(r"^hosts:\s*none\s*$", head, re.M) is not None, "")
    man = (SKILL / "manifest.yaml").read_text(encoding="utf-8")
    ctx.check("manifest.yaml name=kb-paper / status=stable",
              "name: kb-paper" in man and "status: stable" in man, man[:80])

    # ③ 脱敏：个人路径 / 真实 DOI / 本领域外示例 / TODO(user)
    hits = []
    for p in SKILL.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in (".md", ".py", ".yaml", ".yml", ".json", ".txt"):
            continue
        t = p.read_text(encoding="utf-8", errors="replace")
        for lit in BAD_LITERALS:
            if lit in t:
                hits.append("%s: %s" % (p.relative_to(SKILL), lit))
        if BAD_DOI.search(t):
            hits.append("%s: real DOI" % p.relative_to(SKILL))
    ctx.check("kb-paper 无个人路径 / 真实 DOI / 本领域外示例 / TODO(user)", not hits, hits[:6])

    # ④ 闸门红队自检：11/11（含 E1/E2/E4/E5/G-TERM/G-REF/G-DELIVER）
    r = _run([str(SKILL / "evals" / "gate_selftest.py")], cwd=str(SKILL), timeout=180)
    ok = r.returncode == 0 and "11/11" in (r.stdout or "")
    ctx.check("gate_selftest.py 11/11 通过", ok, ((r.stdout or "") + (r.stderr or ""))[-400:])

    # ⑤ 初始化 + 空模板必然被 G0 拦住
    tmp = ctx.tmpdir("kb-paper")
    r = _run([str(SKILL / "scripts" / "init_paper_dir.py"), "graphene-demo", "--root", str(tmp)], cwd=str(tmp))
    paper = tmp / "graphene-demo"
    ok = (r.returncode == 0 and (paper / "state.yaml").is_file()
          and (paper / "02-evidence").is_dir() and (paper / "03-argument").is_dir()
          and (paper / "00-brief.md").is_file())
    ctx.check("init_paper_dir.py 建出 8 阶段骨架 + state.yaml", ok,
              (r.stdout or "") + (r.stderr or "")[-200:])

    r = _run([str(SKILL / "scripts" / "gate.py"), "graphene-demo", "--stage", "S0"], cwd=str(tmp))
    ctx.check("空模板过不了 S0（G0 拦住 TBD）", r.returncode == 1 and "G0" in (r.stdout or ""),
              ((r.stdout or "") + (r.stderr or ""))[-300:])

    # ⑥ 分发面：npm 包里是整棵树；00-index 含 kb-paper
    npm_skill = REPO / "npm-package" / "skills" / "kb-paper"
    ctx.check("npm-package/skills/kb-paper 是整棵树（SKILL.md + scripts/gate.py）",
              (npm_skill / "SKILL.md").is_file() and (npm_skill / "scripts" / "gate.py").is_file(), "")
    idx = REPO / "npm-package" / "skills" / "00-index.md"
    ctx.check("00-index 路由表含 kb-paper",
              idx.is_file() and "kb-paper" in idx.read_text(encoding="utf-8", errors="replace"), "")

    # ⑦ 安装器支持目录型 skill（两套安装器都要有递归复制分支）
    ps1 = (REPO / "scripts" / "install.ps1").read_text(encoding="utf-8", errors="replace")
    sh = (REPO / "scripts" / "install.sh").read_text(encoding="utf-8", errors="replace")
    ctx.check("install.ps1 有目录型 skill 递归复制分支",
              "$srcDirs" in ps1 and "SKILL.md" in ps1 and "TrimStart([char[]]" in ps1, "")
    ctx.check("install.sh 有目录型 skill 递归复制分支",
              "_base=$(basename" in sh and "${_d}SKILL.md" in sh, "")
