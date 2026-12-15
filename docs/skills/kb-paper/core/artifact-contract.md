# 产物契约（artifact contract）· 常驻

> 这是「手工矫正」的操作面：改格式只改这一份，`gate.py` 与所有 stage 都按它对齐。
> 字段带 `!` = 必填；带 `?` = 可选；`kb` 前缀的字段名与 kb-rag 引擎返回字段**逐字一致**，不要改名。
>
> 下面的示例统一用石墨烯 CVD 题材，作者 / 期刊 / DOI 均为占位；真实项目按同样结构填。

---

## 0. 目录

```
<paper-id>/
├── state.yaml
├── profile/research-profile.md
├── 00-brief.md
├── 01-corpus.md          gaps.md
├── 02-evidence/          EV-####.json   index.yaml
├── 03-argument/          outline.md     claim-map.yaml   section-<name>.md
├── 04-drafts/            SEC-<name>.md
├── 05-polished/          SEC-<name>.md
├── 06-audit/             refs|stats|review|consistency .report.md
├── 07-deliver/           manuscript.*   figures/   HANDOFF.md
└── refs/                 # 外部补库 PDF 暂存（C1：未经同意不进 .kb）
```

命名：claim `C-###`、证据卡 `EV-####`、章节 `SEC-<abstract|intro|results|discussion|methods|conclusion|title>`。
编号一旦分配不再复用；删除的 claim 标 `status: dropped` 留痕。

---

## 1. `state.yaml`（阶段机状态，机器读写）

```yaml
paper_id!: graphene-cvd
stage!: S2                     # S0..S7
updated!: 2026-12-01T22:40:00+08:00
target_journal!: generic       # 与 00-brief 同步
language_route!: zh-to-en
artifacts!:                     # 每个产物的 sha256（gate 用它判断「产物过期」）
  00-brief.md: <sha256>
  03-argument/claim-map.yaml: <sha256>
gates!:                         # 最近一次判定
  G0: pass@2026-12-01T22:41
  G-EVID: fail@2026-12-01T23:10   # 原因写进 gate 输出 / 06-audit/gate.log
waivers!:                       # 用户「带着问题往下走」的显式豁免
  - rule: E2
    claim: C-014
    reason: "作者确认该数值来自未发表数据，已补 exp 证据卡"
    at: 2026-12-01T23:20
kb_fingerprint!: {mtime: 1764xxxxx, docs: 248}   # C1 只读校验基线
```

---

## 2. `00-brief.md`（S0 产出，G0 判它）

frontmatter 必填 8 字段（缺一即 G0 fail）：

```yaml
paper_type!: research | letter | review | methods
target_journal!: <刊名；不确定填 TBD>
journal_guideline_date!: YYYY-MM-DD      # C2：缓存的是哪一版约束
language_route!: zh-to-en | en
length_budget!: {words: 4500, figures: 4, tables: 2, refs: 60}
claim_scope!: |                           # 本文只论证什么（一段话，越窄越好）
evidence_boundary!: kb | kb+external | kb+external+exp   # 允许的引用来源范围
author_responsibility!: "每条论断作者签字；AI 起草段落见 HANDOFF"
```

正文建议三节：`一句话卖点` / `不写什么（负面清单）` / `读者假设（同行知道什么、不知道什么）`。

---

## 3. `profile/research-profile.md`（个人研究信息）

```yaml
system!: "graphene on copper by CVD（常压）"
samples?: [{id, batch, date, note}]
process_window?: [{param, range, unit, source}]     # 工艺窗，带来源（exp/lit）
measured_data!:                                     # 已测数据：载体 + 位置 —— 决定 source=exp 证据卡
  - {name: "Raman mapping", carrier: csv, path: "data/raman.csv", date: 2026-11-20}
unknowns!: ["nucleation density 与 pre-treatment 时长的定量关系"]
collaborators?: [{role, who, owns}]
terminology!:                                       # 术语账本：一个概念只许一种写法
  - {zh: "预处理", en: "pre-treatment", first_use: intro, variants_forbidden: ["前处理"]}
taboo!: ["不可承诺的器件性能", "不可写的对比对象"]     # 禁忌
```

---

## 4. `01-corpus.md` + `gaps.md`（S1）

`01-corpus.md` 三层表（只写盘点结论，不写证据）：

| 层 | 判据 | 字段 |
|---|---|---|
| core | 直接同一体系/同一现象 | `doc_id! title! year doi journal chunks 相关性一句话` |
| adjacent | 同方法不同体系 / 同现象不同材料 | 同上 |
| method | 只借方法或表征手段 | 同上 |

`gaps.md`：库外需要补的条目（`doi? 标题? 为什么需要 补库方式(kb_fetch|手工|Zotero)`），
以及**判定不进正文**的检索死路（`query → no_hit，结论：库内无`）。

---

## 5. `02-evidence/EV-####.json`（证据卡，**唯一允许逐字引用原句的地方**）

```jsonc
{
  "id!": "EV-0007",
  "claim_id!": "C-014",
  "source!": "kb | external | exp",
  // source=kb：下面 5 个字段直接抄 kb-rag evidence 条目，不改字
  "kb_title?": "Graphene nucleation on copper: the role of surface pre-treatment",
  "kb_year?": 2024,
  "kb_section?": "Methods",
  "kb_locator!": "Graphene nucleation on copper … · 2024 · §Methods · p.4 · seq=87",
  "kb_quote!": "Pre-treatment lowers the nucleation density by one to two orders of magnitude.",
  "kb_context?": "…（前后句窗口，用来判断「是不是作者推断」）",
  "kb_flags?": ["[数值]", "[推断性措辞]"],
  "kb_doi?": "10.5555/12345678",
  "kb_score?": 0.87,
  // source=external：必须有核验痕迹（E3）
  "ext_refs?": [{"source": "crossref", "url": "…", "checked_at": "2026-12-01"}],
  // source=exp：本人数据
  "exp_file?": "data/raman/2026-11-20_map.csv",
  "exp_note?": "样品 G-3，532 nm，10 mW",
  // 判决与用法
  "verify!": "matched | author_claim | mismatch | not_found | n/a",
  "usage!": "measurement | background | comparison | method",
  "quote_max_len?": 1200
}
```

`index.yaml`（一页索引，S3/S4 只读这个，不读全部卡）：

```yaml
- {id: EV-0007, claim: C-014, kb_locator: "…", verify: matched, usage: measurement,
   short: "pre-treatment 把成核密度压低 1–2 个数量级"}
```

---

## 6. `03-argument/claim-map.yaml`（全流程的脊柱）

```yaml
- id!: C-014
  section!: results
  text_zh!: "在 1050 °C 下，预处理把石墨烯成核密度降低约 1–2 个数量级"
  text_en?: "At 1050 °C, pre-treatment lowers graphene nucleation density by about 1–2 orders of magnitude."
  type!: measurement | mechanism | comparison | method | background
  strength!: observation | inference | hypothesis      # 决定能用什么动词（E4）
  evidence!: [EV-0007, EV-0011]                        # 空数组 = 无卡，E1 fail
  verify!: matched | author_claim | mismatch | not_found | n/a
  status!: supported | author_claim | needs_evidence | contested | dropped
  to_write!: true                                      # 本文要不要写它
  gate?: pass | blocked
  note?: "与 C-021 冲突，见 N1"
  updated!: 2026-12-01
```

---

## 7. `03-argument/section-<name>.md`（每节契约，G-STRUCT 判它）

```yaml
section!: results
thesis!: "本节只证明：预处理是成核密度的主控变量"     # 一句话，多句即失败
claims!: [C-014, C-015, C-016]                       # 本节可用的 claim，白名单
budget!: {paragraphs: 6, words: 900, figures: [Fig.2]}
evidence_gaps!: ["C-016 缺 exp 卡"]
reader_must_learn!: ["他们现在会怀疑什么", "本节结束时应该信什么"]
```

---

## 8. `04-drafts|05-polished/SEC-<name>.md`

frontmatter 必填：

```yaml
section!: intro
claims_used!: [C-001, C-002]         # 正文里出现的每个论断都要对得上
numbers!: ["1050 °C", "10 µm"]       # 机器抽出来的数字集合，gate 做集合差
citations!: ["EV-0007", "EV-0012"]   # 引文 → 证据卡
terminology_check!: pass
status!: draft | polished | audited
```

正文纪律：每个论断句末用 `<!--C-014-->` 注释标 claim 号（HTML 注释不影响排版，gate 用它做比对）。
若你的 LaTeX 流程不接受注释，可改成 `\kbclaim{C-014}` 宏，并在模板里定义。

---

## 9. `06-audit/*.report.md`

```yaml
kind!: refs | stats | review | consistency
tool!: manual | external        # 用了哪个工具/哪次人工审计
run_at!: 2026-12-02T10:00
counts!: {critical: 0, major: 3, minor: 7}
items!:
  - {level: major, where: "SEC-results:42", issue: "…", fix: "…", owner: ai|human, done: false}
```

---

## 10. `07-deliver/HANDOFF.md`

四节齐全（T1）：`用了什么（kb 查询与证据卡清单）` / `怎么验证的（gate + 审计摘要）` / `还剩什么风险` /
`AI 参与与作者签字（A1）`。
