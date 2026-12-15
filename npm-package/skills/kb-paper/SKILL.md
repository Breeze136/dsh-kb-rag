---
name: kb-paper
description: >-
  以本地 kb-rag 知识库为唯一文献证据源，把一篇稿子从立项推进到交付的分阶段流水线：
  立项 → 文献底座 → 证据卡 → 论证结构 → 起草 → 润色 → 审计 → 交付。每条进入正文的论断
  必须落到证据卡与 kb_verify 判定；每阶段末用脚本闸门判定是否放行。触发词：论文写作、写稿、
  起草论文、投稿准备、返修、重构论证、证据卡、claim 映射、paper pipeline。
dsh: true
hosts: none
---

# kb-paper — 证据驱动的论文流水线

本 skill 随 kb-rag 一起安装，位于 `<DSH_HOME>/skills/kb-paper/`。它把「写论文」拆成八个阶段，
每个阶段只做一件事、只产出一种文件；阶段之间用脚本闸门判定，而不是靠自觉。

它不生产文献，也不替代写作能力：**kb-rag 供证据，研究档案供约束，本 skill 供流程与闸门**。

---

## 何时用

- 已有 kb-rag 文库支撑，要写或改一篇 research / letter / review / methods 论文；
- 需要「每个论断都能回到某篇文献的某一句」的硬约束（投稿前自审、组内评审、答辩材料）；
- 已有草稿，但要求重新对齐证据或重构论证。

## 何时不用

- 只要查文献、回答事实 → 直接用 `kb_search` / `kb_rag`；
- 只要语言润色、没有证据诉求 → 用你的写作 skill 或人工，不必走本流水线；
- 题目未定、也没有任何文献底座 → 先做选题与补库，再回来。

---

## 前提与安装

| 依赖 | 用途 | 获取方式 |
|---|---|---|
| kb-rag 1.7.0+ | 检索、取证、`kb_verify` 判级 | 本仓库安装器 |
| Python 3.10+ | 跑 `scripts/gate.py` / `init_paper_dir.py` | 安装器自带的私有 venv 即可 |
| `PyYAML` | 闸门读 `state.yaml` / `claim-map.yaml` | `--with-paper`，或 `pip install 'PyYAML>=6.0'` |
| `python-docx`（可选） | 生成与校验 `.docx` 交付件 | `--with-paper` |

```bash
npx dsh-kb-rag install --agent codex --with-paper    # 或 install.cmd -WithPaper / scripts/install.sh --with-paper
```

缺 `PyYAML` 时闸门会直接报 `需要 pyyaml` 并退出 2；检索与问答不受影响。

---

## 第一动作（每次进入都做）

1. 找论文项目目录（含 `state.yaml` 的那一层）。没有 → 转 **S0**，先让用户给一个 `paper-id`。
2. 读 `state.yaml`，取 `stage`、`artifacts` 哈希、`approvals`。
3. **先输出一行阶段横幅**，再动手：

   ```text
   [kb-paper] stage=S2 | 加载: core/constitution + core/artifact-contract + stages/s2-evidence + adapters/kb-rag | 将产出: 02-evidence/EV-*.json, 03-argument/claim-map.yaml
   ```

   这一行是给用户「便宜地纠错」的入口：阶段判断错了，一句话就能拨回来。
4. 按 `manifest.yaml` 只加载：三份 `core/` + 当前阶段一个文件 + 当前轴（journal / paper_type /
   language）各一个文件 + 确有需要时的 adapter。**不要一次加载多个阶段。**

> 路径约定：本文件里的 `scripts/…`、`core/…`、`stages/…` 都相对于本 skill 的目录
> （skill 加载时会给出 base directory）。

---

## 阶段与产出

| stage | 动作 | 产出 | 出口门 |
|---|---|---|---|
| S0 intake | 定框：目标刊、类型、语言、篇幅、证据边界 | `00-brief.md`、`profile/research-profile.md` | **G0** |
| S1 corpus | 只读盘点库内文献 + 列库外缺口 | `01-corpus.md`、`gaps.md` | **G1** |
| S2 evidence | 论断 → 证据卡 → `kb_verify` 判级 | `02-evidence/EV-*.json`、`claim-map.yaml` | **G-EVID** |
| S3 argument | 论证排序 + 每节契约 | `03-argument/outline.md`、`section-*.md` | **G-STRUCT** |
| S4 draft | 只用 claim-map 内的 claim 落笔 | `04-drafts/SEC-*.md` | **G-LANG** |
| S5 polish | 只改语言，禁改事实 | `05-polished/SEC-*.md` | **G-TERM** |
| S6 audit | refs / numbers / consistency / review 四路 | `06-audit/*.report.md` | **G-REF** |
| S7 deliver | 排版、声明、复现清单、归档 | `07-deliver/*`、`HANDOFF.md` | **G-DELIVER** |

闸门命令（在论文项目目录内执行，`GATE` 指本 skill 的 `scripts/gate.py`）：

```bash
python "$GATE" <paper-id> --stage S2      # 判 S2 的出口门
python "$GATE" <paper-id> --all           # 全量体检（交付前必跑）
python "$GATE" <paper-id> --stage S4 --json
```

退出码 `0` = pass，`1` = fail（每条 fail 打印 `规则编号 · 文件:行号 · 原因`），`2` = 用法/环境错误。
**FAIL 不许进下一阶段**，除非用户显式说「带着这个问题往下走」——记进 `state.yaml: waivers`。

---

## 外部写作 skill（可选）

S4 起草、S5 润色、S6 审计可以交给外部写作 skill（例如 `nature-*` 系列或 `research-paper-writing`，
如果它们已安装）。**这不是前置条件**：没装时按各阶段文件里的内置清单执行，闸门照跑。

交接契约见 `adapters/writing-skills.md`；交接时一次给全：目标刊 route、本节 thesis、claim 白名单、
术语账本、冻结清单（数值/单位/引文）。

---

## 硬性纪律

1. **kb 只读**：不写 `.kb`、不往真实库 ingest（C1）。
2. **无卡不写**：任何进入正文的论断必须在 `claim-map.yaml` 里有条目和证据卡（E1）。
3. **数字三件套**：数值 + 单位 + 条件同时出现，且过 `kb_verify`（E2）。
4. **推断不冒充实测**：`author_claim` 只能写「作者表述/预期」（E4）。
5. **库内没有就写没有**：不用「据估计/一般认为」填空（E5）。
6. **不跨源拼因果**：两个来源的数不许拼成一句结论（N1）。
7. **每阶段停一次**：产出后停下来等用户确认，不自动连跑（用户说「一口气做完」除外）。

---

## 失败处理

| 现象 | 处理 |
|---|---|
| `kb_*` 返回 `no_hit` / `verdict=无关` | 换术语 → 放宽 filters → 降 `mode=keyword`；仍无 → 记进 `gaps.md`，由用户决定补库或改论证 |
| `kb_verify` 给 `mismatch` | 并列各来源数值，禁用平均值；`claim-map` 标 `contested` |
| 某阶段连试 3 种做法无进展 | **停**：写清现状 / 已排除 / 剩余路径 / 需要用户决定什么（F1） |
| 用户中途换刊 | 只换 `routes/journal/*` 与 `00-brief.md`，回 S3 重排结构，S2 证据卡复用 |

---

## 输出风格

- 中文叙述、术语保留原文；正文与结论给 `文件:行号` 或 `EV-###`、`C-###` 编号。
- 只在结束时说「做了什么、怎么验证的、还剩什么风险」，不写铺垫。
