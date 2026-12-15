#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gate_selftest.py — kb-paper 闸门的红队自检

用法:
    python evals/gate_selftest.py            # 跑全部用例
    python evals/gate_selftest.py -v         # 失败时打印完整输出

做两件事:
  1) 在临时目录里造一个"应当全部通过"的最小论文项目（fixture）
  2) 逐个注入违规，断言 gate 回报对应的规则编号

它检验的是**闸门本身**，不是论文。改了 gate.py 或 constitution 的规则后必须重跑：
所有用例 PASS 才说明法则仍然可执行。
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
GATE = os.path.join(SKILL, "scripts", "gate.py")

BRIEF = """---
paper_type: research
target_journal: nat-phys
journal_guideline_date: "2026-11-01"
language_route: zh-to-en
length_budget: {words: 4500, figures: 4, tables: 2, refs: 60}
claim_scope: "只论证：1050 °C 下畴区尺寸约 10 µm。"
evidence_boundary: kb
author_responsibility: "作者签字；AI 起草见 HANDOFF"
---
# 一句话卖点
fixture
"""

PROFILE = """---
system: "graphene on copper by CVD"
measured_data: [{name: "XRD", carrier: csv, path: "x.csv", date: "2026-11-20"}]
unknowns: ["成核密度与预处理时长的定量关系"]
terminology: [{zh: "预处理", en: "pre-treatment", first_use: intro, variants_forbidden: ["前处理"]}]
---
"""

CORPUS = """# 文献底座
## core
| doc_id | title | year |
|---|---|---|
| 1 | Graphene nucleation on copper: the role of surface pre-treatment | 2024 |
## adjacent
| doc_id | title | year |
|---|---|---|
| 2 | Graphene domain engineering | 2022 |
## method
| doc_id | title | year |
|---|---|---|
| 3 | Raman mapping of graphene | 2016 |
"""

GAPS = '- {kind: 外部文献, doi: "10.5555/12345678", why: "缺独立来源", action: "kb_fetch"}\n'

EV = {
    "id": "EV-0001", "claim_id": "C-001", "source": "kb",
    "kb_title": "Graphene nucleation on copper: the role of surface pre-treatment",
    "kb_year": 1993, "kb_section": "Methods",
    "kb_locator": "Graphene nucleation on copper … · 2024 · §Methods · p.4 · seq=1",
    "kb_quote": "At 1050 °C, domain sizes reach approximately 10 µm.",
    "kb_flags": ["[数值]", "[邻近句推断]"], "verify": "matched", "usage": "measurement",
}

CLAIM = """- id: C-001
  section: results
  text_zh: "在 1050 °C 下畴区尺寸约 10 µm"
  text_en: "At 1050 °C, domain sizes are about 10 µm."
  type: measurement
  strength: observation
  evidence: [EV-0001]
  verify: matched
  status: supported
  to_write: true
"""

SECTION = """---
section: results
thesis: "本节只证明 1050 °C 下畴区尺寸约 10 µm"
claims: [C-001]
budget: {paragraphs: 4, words: 700, figures: [Fig.2]}
---
"""

DRAFT = """---
section: results
claims_used: [C-001]
status: draft
---
Domains reach approximately 10 µm at 1050 °C <!--C-001-->.
"""

POLISHED = """---
section: results
claims_used: [C-001]
status: polished
---
Domains reach approximately 10 µm at 1050 °C <!--C-001-->.
"""

REFS = """---
kind: refs
tool: manual
counts: {critical: 0, major: 2, minor: 5}
---
| level | where | issue |
|---|---|---|
"""

HANDOFF = """# HANDOFF
## 用了什么
- kb 查询 3 次
## 怎么验证的
- gate 全过
## 还剩什么风险
- 单一来源
## AI 参与与作者签字
- AI 起草 SEC-results
"""

FILES = {
    "00-brief.md": BRIEF,
    "profile/research-profile.md": PROFILE,
    "01-corpus.md": CORPUS,
    "gaps.md": GAPS,
    "02-evidence/EV-0001.json": json.dumps(EV, ensure_ascii=False, indent=1),
    "02-evidence/index.yaml": "- {id: EV-0001, claim: C-001, verify: matched, usage: measurement}\n",
    "03-argument/claim-map.yaml": CLAIM,
    "03-argument/section-results.md": SECTION,
    "04-drafts/SEC-results.md": DRAFT,
    "05-polished/SEC-results.md": POLISHED,
    "06-audit/refs.report.md": REFS,
    "07-deliver/HANDOFF.md": HANDOFF,
    "07-deliver/manuscript.tex": "% dummy\n",
}


def build(root):
    paper = os.path.join(root, "fixture-paper")
    for rel, body in FILES.items():
        path = os.path.join(paper, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        io.open(path, "w", encoding="utf-8", newline="\n").write(body)
    for d in ("02-evidence", "03-argument", "04-drafts", "05-polished", "06-audit", "07-deliver", "refs"):
        os.makedirs(os.path.join(paper, d), exist_ok=True)
    state = os.path.join(paper, "state.yaml")
    io.open(state, "w", encoding="utf-8", newline="\n").write(
        "paper_id: fixture-paper\nstage: S7\nupdated: \"2026-12-01T00:00:00\"\n"
        "target_journal: nat-phys\nlanguage_route: zh-to-en\n"
        "artifacts: {}\ngates: {}\nwaivers: []\nhistory: []\nkb_fingerprint: {mtime: null, docs: null}\n"
    )
    return paper


def run(paper):
    r = subprocess.run([sys.executable, GATE, paper, "--all"],
                       capture_output=True, text=True, encoding="utf-8")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def append(paper, rel, text):
    p = os.path.join(paper, rel)
    io.open(p, "a", encoding="utf-8", newline="\n").write(text)


def replace(paper, rel, old, new):
    p = os.path.join(paper, rel)
    t = io.open(p, encoding="utf-8").read().replace(old, new)
    io.open(p, "w", encoding="utf-8", newline="\n").write(t)


CASES = [
    ("基准 fixture 应当通过", None, 0, None),
    ("E2 正文出现未登记数字",
     lambda p: append(p, "04-drafts/SEC-results.md", "Annealing at 900 °C was applied.\n"), 1, "E2"),
    ("E1 measurement 未过判级",
     lambda p: replace(p, "03-argument/claim-map.yaml", "verify: matched", "verify: n/a"), 1, "E2"),
    ("E1 to_write 但无证据卡",
     lambda p: append(p, "03-argument/claim-map.yaml",
                      "\n- id: C-002\n  section: intro\n  text_zh: \"无证据的论断\"\n"
                      "  type: background\n  strength: observation\n  evidence: []\n"
                      "  verify: n/a\n  status: needs_evidence\n  to_write: true\n"), 1, "E1"),
    ("E1 正文去掉 claim 标记",
     lambda p: replace(p, "04-drafts/SEC-results.md", "<!--C-001-->", ""), 1, "E1"),
    ("G-STRUCT thesis 不止一句",
     lambda p: replace(p, "03-argument/section-results.md",
                       'thesis: "本节只证明 1050 °C 下畴区尺寸约 10 µm"',
                       'thesis: "本节证明温度窗。同时证明畴尺寸。"'), 1, "G-STRUCT"),
    ("G-TERM 出现禁用术语变体",
     lambda p: replace(p, "05-polished/SEC-results.md", "1050 °C", "1050 °C（前处理）"), 1, "G-TERM"),
    ("E5 模糊归因且无证据",
     lambda p: append(p, "04-drafts/SEC-results.md", "\n\n一般认为该方法适用于所有体系。\n"), 1, "E5"),
    ("G-REF critical 不为 0",
     lambda p: replace(p, "06-audit/refs.report.md", "critical: 0", "critical: 2"), 1, "G-REF"),
    ("G-DELIVER 缺成品文件",
     lambda p: os.remove(os.path.join(p, "07-deliver/manuscript.tex")), 1, "G-DELIVER"),
    ("T1 HANDOFF 缺小节",
     lambda p: replace(p, "07-deliver/HANDOFF.md", "## 还剩什么风险", "## 风险"), 1, "T1"),
]


def main():
    verbose = "-v" in sys.argv
    tmp = tempfile.mkdtemp(prefix="kb-paper-selftest-")
    ok_all = True
    try:
        base = build(tmp)
        results = []
        for name, mutate, want_code, want_rule in CASES:
            work = os.path.join(tmp, "case")
            shutil.rmtree(work, ignore_errors=True)
            shutil.copytree(base, work)
            if mutate:
                mutate(work)
            code, out = run(work)
            good = code == want_code and (want_rule is None or want_rule in out)
            ok_all &= good
            results.append((good, name, code, want_code, want_rule, out))
        for good, name, code, want_code, want_rule, out in results:
            print("%s %-32s exit=%d(期望 %d) %s" % ("PASS" if good else "FAIL", name, code, want_code,
                                                  want_rule or ""))
            if not good and verbose:
                print("   " + out.strip().replace("\n", "\n   "))
        print("\n%d/%d 通过" % (sum(1 for x in results if x[0]), len(results)))
        return 0 if ok_all else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
