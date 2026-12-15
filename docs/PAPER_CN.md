# kb-paper：证据驱动的论文流水线

kb-paper 是随 kb-rag 一起安装的写作层：把一篇稿子从立项推进到可投稿的 Word / LaTeX 交付件，同时
保证每条进入正文的论断都能回到某篇文献的某一句、某一页和 DOI。

它不生产文献，也不替代写作能力：**kb-rag 供证据，研究档案供约束，kb-paper 供流程与闸门。**

---

## 为什么需要它

检索返回的是一段 `quote`。写作需要的是中间那层：**这句话能不能进正文、进了正文谁负责**。
kb-paper 把这层显式化：

```
kb 查询 → 证据卡（quote + locator + verify 判决）→ claim-map
        → 论证结构 → 分节起草 → 润色 → 审计 → 交付件 + HANDOFF
```

每个阶段只产出一种文件；阶段出口由脚本 `gate.py` 判定，而不是靠模型自觉。门不过，不许进下一阶段。

---

## 阶段与闸门

| 阶段 | 产出 | 出口门 |
|---|---|---|
| S0 立项 | `00-brief.md`、`profile/research-profile.md` | G0 |
| S1 文献底座 | `01-corpus.md`、`gaps.md` | G1 |
| S2 证据卡 | `02-evidence/EV-*.json`、`claim-map.yaml` | G-EVID |
| S3 论证结构 | `outline.md`、`section-*.md` | G-STRUCT |
| S4 起草 | `04-drafts/SEC-*.md` | G-LANG |
| S5 润色 | `05-polished/SEC-*.md` | G-TERM |
| S6 审计 | `06-audit/*.report.md` | G-REF |
| S7 交付 | `07-deliver/*`、`HANDOFF.md` | G-DELIVER |

规则是编号的（`E1` 无卡不写、`E2` 数值+单位+条件且过 `kb_verify`、`E4` 推断不升格为实测、
`E5` 库内没有就写没有、`C1` 真实库只读、`T1` 交付附复现清单）。见
[constitution.md](skills/kb-paper/core/constitution.md)。

---

## 安装

kb-paper 随 kb-rag 安装到 `<DSH_HOME>/skills/kb-paper/`。需要：

- Python 3.10+（kb-rag 安装器的私有 venv 即可）；
- `PyYAML`：闸门读 `state.yaml` / `claim-map.yaml`；
- `python-docx`：只在 Word 交付时需要。

```bash
npx dsh-kb-rag install --agent codex --with-paper
# 或：install.cmd -WithPaper / scripts/install.sh --with-paper
```

缺 `PyYAML` 时 `gate.py` 退出 2 并给出安装提示；检索与问答不受影响。

---

## 快速开始

在将存放论文项目的目录里：

```bash
# 1) 建骨架：8 个阶段目录、模板、state.yaml
python <skill-dir>/scripts/init_paper_dir.py graphene-cvd --root .

# 2) 填 <paper-id>/00-brief.md 与 profile/research-profile.md
#    目标刊、文章类型、语言、篇幅预算、claim_scope、证据边界

# 3) 过 S0
python <skill-dir>/scripts/gate.py graphene-cvd --stage S0

# 4) 逐阶段推进；每次先读 state.yaml，再只加载当前阶段的文件
python <skill-dir>/scripts/gate.py graphene-cvd --stage S2
python <skill-dir>/scripts/gate.py graphene-cvd --all
```

`<skill-dir>` 是 skill 的 base directory（skill 加载时会给出）。

---

## 一个论文项目长什么样

```
<paper-id>/
├── state.yaml
├── profile/research-profile.md
├── 00-brief.md
├── 01-corpus.md / gaps.md
├── 02-evidence/EV-*.json / index.yaml
├── 03-argument/outline.md / claim-map.yaml / section-*.md
├── 04-drafts/SEC-*.md
├── 05-polished/SEC-*.md
├── 06-audit/*.report.md
├── 07-deliver/manuscript.* / figures/ / HANDOFF.md
└── refs/                 # 外部 PDF 暂存；征得同意才入库
```

---

## 外部写作 skill（可选）

S4 起草、S5 润色、S6 审计可以交给外部写作 skill（例如 `nature-*` 系列或 `research-paper-writing`），
前提是它们已安装。**不是前置条件**：每个阶段文件都带内置清单，闸门不依赖外部 skill。交接契约见
[writing-skills.md](skills/kb-paper/adapters/writing-skills.md)。

---

## 限制

- 没有文字层的 PDF 需要先 OCR 才能入库。
- 证据卡的 `kb_quote` 必须来自 `kb_rag`；流水线从不改写真实库（C1）。
- 期刊 route 是清单，不是硬编码上限：具体数值以目标刊当期 author guideline 为准，并把日期写进
  `00-brief.md`（C2）。
- skill 以 DSH 会话技能目录安装；脚本是普通 Python，可以在任何宿主里手动运行。

---

## 文件

- [SKILL.md](skills/kb-paper/SKILL.md) — 路由器：何时用、第一动作、阶段表、硬性纪律
- [README.md](skills/kb-paper/README.md) — 使用说明
- [core/](skills/kb-paper/core/) — 法则 / 产物契约 / 状态机
- [stages/](skills/kb-paper/stages/) — S0–S7，每阶段一个文件
- [scripts/](skills/kb-paper/scripts/) — `init_paper_dir.py`、`gate.py`
- [evals/gate_selftest.py](skills/kb-paper/evals/gate_selftest.py) — 闸门红队自检（11/11）
