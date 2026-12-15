# kb-paper 使用说明

kb-paper 是 kb-rag 自带的**论文流水线 skill**：以本地 kb-rag 文库为唯一文献证据源，把一篇稿子从立项
推进到可投稿的 Word / LaTeX 交付件。它不是「帮你写论文」的按钮，而是一套**证据约束**：每条进入正文的
论断都必须能落到证据卡、原句、页码和 `kb_verify` 判定。

---

## 1. 它解决什么

检索返回的是一段 `quote`。写作需要的是「这句话能不能进正文、进了正文谁负责」——中间缺一层。kb-paper
补的就是这一层：

```
kb 查询 → 证据卡（quote + locator + verify 判决）→ claim-map（论断表）
        → 论证结构 → 分节起草 → 润色 → 审计 → 交付件 + HANDOFF
```

每个阶段只做一件事，阶段末由 `scripts/gate.py` 判定；FAIL 不放行。交付时附一份 `HANDOFF.md`，
记录用了哪些查询、哪些证据卡、跑过哪些闸门、还剩哪些风险、哪些段落由 AI 起草。

---

## 2. 安装与依赖

kb-paper 随 kb-rag 安装到 `<DSH_HOME>/skills/kb-paper/`。需要：

| 依赖 | 用途 | 安装 |
|---|---|---|
| Python 3.10+ | 跑闸门与初始化脚本 | kb-rag 安装器的私有 venv |
| `PyYAML` | 读 `state.yaml` / `claim-map.yaml` | `--with-paper`，或 `pip install 'PyYAML>=6.0'` |
| `python-docx`（可选） | Word 交付件 | `--with-paper` |

```bash
npx dsh-kb-rag install --agent codex --with-paper
# 或 install.cmd -WithPaper / scripts/install.sh --with-paper
```

缺 `PyYAML` 时 `gate.py` 报 `需要 pyyaml` 并退出 2；检索与问答不受影响。

---

## 3. 快速开始

在论文项目根目录（下面会生成 `<paper-id>/`）：

```bash
# 1) 建骨架（8 个阶段目录、模板、state.yaml）
python <skill-dir>/scripts/init_paper_dir.py graphene-cvd --root .

# 2) 填 <paper-id>/00-brief.md 与 profile/research-profile.md
#    目标刊、类型、语言、篇幅、claim_scope、证据边界；不确定的先写 TBD

# 3) 过 S0 门
python <skill-dir>/scripts/gate.py graphene-cvd --stage S0

# 4) 按阶段推进；每次进入先读 state.yaml，再只加载当前阶段的文件
python <skill-dir>/scripts/gate.py graphene-cvd --stage S2
python <skill-dir>/scripts/gate.py graphene-cvd --all
```

`<skill-dir>` 是本 skill 的目录（skill 加载时会给出 base directory）。

---

## 4. 阶段与产出

| 阶段 | 只做一件事 | 产出 | 出口门 |
|---|---|---|---|
| S0 intake | 定框 | `00-brief.md`、`profile/research-profile.md` | G0 |
| S1 corpus | 盘点库内 + 列缺口 | `01-corpus.md`、`gaps.md` | G1 |
| S2 evidence | 论断 → 证据卡 | `02-evidence/EV-*.json`、`claim-map.yaml` | G-EVID |
| S3 argument | 排论证 + 每节契约 | `outline.md`、`section-*.md` | G-STRUCT |
| S4 draft | 只用白名单 claim 落笔 | `04-drafts/SEC-*.md` | G-LANG |
| S5 polish | 只改语言 | `05-polished/SEC-*.md` | G-TERM |
| S6 audit | 四路自审 | `06-audit/*.report.md` | G-REF |
| S7 deliver | 排版、声明、归档 | `07-deliver/*`、`HANDOFF.md` | G-DELIVER |

完整定义见 `core/state-machine.md`；法则见 `core/constitution.md`；产物 schema 见
`core/artifact-contract.md`。

---

## 5. 目录

```
kb-paper/
├── SKILL.md                 # 路由器（本文件是给用户看的说明）
├── manifest.yaml            # 按条件加载哪一块
├── core/                    # 常驻：法则 / 产物契约 / 状态机
├── stages/                  # S0–S7 各一个文件，按需加载
├── routes/                  # journal / paper-type / language 三个轴
├── adapters/                # kb-rag（必需）、writing-skills（可选）、office（可选）
├── templates/               # 空表，复制到论文项目里再填
├── scripts/                 # init_paper_dir.py / gate.py
└── evals/gate_selftest.py   # 闸门红队自检
```

---

## 6. 外部写作 skill（可选）

S4 起草、S5 润色、S6 审计可以交给外部写作 skill（例如 `nature-*` 系列或 `research-paper-writing`）。
**没装也能跑**：各阶段文件里带内置清单，闸门不依赖外部 skill。交接契约见
`adapters/writing-skills.md`。

---

## 7. 限制

- 只认 PDF 文字层；扫描版文献需要先 OCR。
- 证据卡的 `kb_quote` 必须来自 `kb_rag` 返回，不能从记忆补写；库内没有就写「库内无数据」。
- 期刊版面参数不内置硬编码：`routes/journal/*.md` 是清单，具体数值以目标刊当期 author guideline 为准，
  并把日期写进 `00-brief.md`（C2）。
- 该 skill 面向 DSH 会话技能目录安装；脚本本身是普通 Python，可在任何宿主里手动运行。
