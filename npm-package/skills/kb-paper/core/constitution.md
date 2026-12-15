# 约束框架（constitution）· 常驻

> 每条都写成**可判定**形式：编号 + 规则 + 违反时的表现 + 谁来查（gate / audit / human）。
> 引用时只写编号（`E2`、`N1`），不重述内容。默认词表已内置到 `scripts/gate.py`；换学科时可改。

---

## E · 证据法则

**E1 无卡不写。**
任何进入正文的论断，必须在 `03-argument/claim-map.yaml` 里有一条 claim，且该 claim 至少挂 1 张证据卡。
· 违反表现：正文出现 claim-map 里没有的句子级结论；或 claim 的 `evidence: []` 却 `status: supported`。
· 谁查：gate（结构比对） + human（语义）。

**E2 数字三件套：数值 + 单位 + 条件，且过判决。**
`type: measurement` 的 claim，数字必须来自 `kb_verify` 的 `matched` / `author_claim`，或 `source: exp` 的本人数据。
`mismatch` 必须并列各来源数值，禁取平均、禁跨源拼接（见 N1）。
· 违反表现：正文有数字但 claim 无 `verify` 字段；或 `verify=not_found` 仍写进正文。
· 谁查：gate（正则扫数字 → 反查 claim）。

**E3 引文三源制。**
参考文献只允许三类来源：① kb 内可定位（有 `locator`）；② kb 外但已多源核验（有 `verified_at` + 至少两个来源）；
③ 本人未发表数据（`source: exp`，须给原始文件位置）。禁止「标题看着像」的引用。
· 违反表现：`.bib` 里有条目在 claim-map 中找不到出处类型。
· 谁查：S6 引文审计 + gate（refs 报告的 critical 计数）。

**E4 推断分层，不许升格。**
`kb_verify` 判 `author_claim`，或 `flags` 含 `[推断性措辞]` / `[邻近句推断]` 的原句，
只能写成「作者报道/预期/认为」，不得写成「实测表明/证明/测得」。
· 违反表现：claim-map 里 `verify: author_claim` 的 claim，正文用了断言性动词。
· 谁查：audit（人工读）+ gate（`author_claim` 卡不得标 `usage: measurement`）；强断言动词表见文末。

**E5 缺证据要说缺。**
库内无数据就写「库内无数据/文献未报告」，不许用「据估计/一般认为/大量研究表明」填空。
· 违反表现：出现模糊归因词且该段无任何证据引用。
· 谁查：gate（逐段扫模糊词表） + audit。

## N · 数值纪律

**N1 不跨源拼因果。**
A 篇的数字与 B 篇的数字并列时各自挂各自来源，不许拼成一句因果结论。
· 违反表现：一条 claim 的证据卡来自 ≥2 个 source，且正文写成一个因果句。
· 谁查：audit。

## C · 协作与安全边界

**C1 真实知识库只读。**
`.kb/kb.sqlite` 只许 SELECT；标定/试验一律用副本；补库前取得用户同意，新 PDF 先落 `<paper-id>/refs/`。
· 违反表现：`.kb` 目录 mtime 变化、`gaps.md` 里出现未经同意的 ingest。
· 谁查：gate（`kb_fingerprint` 与当前 mtime 比对）。

**C2 期刊硬约束优先于任何模板。**
字数、图数、ref 上限、数据可用性声明、AI 使用披露，以目标刊**当期** author guideline 为准；
`routes/journal/*` 只是清单，冲突时以期刊为准，并在 `00-brief.md` 记录 `journal_guideline_date`。

## T · 可追溯

**T1 每次交付附复现清单。**
列出：用到的 kb 查询（词 + depth + 时间）、证据卡编号、外部核验记录、生成脚本与其命令。
· 违反表现：`07-deliver/HANDOFF.md` 缺任一节。
· 谁查：gate（HANDOFF 四节齐全性）。

## A · 作者责任

**A1 AI 参与按刊披露，责任不转移。**
正文的每个论断由作者负责签字；`HANDOFF.md` 里保留「哪些段由 AI 起草、作者改过哪些」的表。

## F · 停止条件

**F1 同一问题换 3 种做法仍无进展就停。**
停下来写：现状（带数据）/ 已排除的假设及证据 / 剩余 2–3 条路 / 需要人决定什么。
禁止用「我再试试」代替答复。

---

## 判定速查（`gate.py` 实现的部分）

| 编号 | gate 实现 | 说明 |
|---|---|---|
| E1 | ✅ | claim ↔ 证据卡双向引用；draft 的 `<!--C-###-->` 标记 ⊆ 本节白名单 |
| E2 | ✅ | 正则扫 `数值+单位`，反查 claim-map 的 `verify` 字段 |
| E3 | ⚠️ 部分 | 只校验 refs 报告的 `counts.critical == 0`；条目真伪交给 S6 审计 |
| E4 | ⚠️ 部分 | `author_claim` 卡不得标 `usage: measurement`；动词强度人工审 |
| E5 | ✅ | 模糊归因词表命中且该段无 `EV-` / claim 标记 |
| N1 | ❌ | 人工 / S6 审计 |
| C1 | ✅ | `.kb` mtime 与 `state.yaml` 记录值比对 |
| C2 | ⚠️ 部分 | brief 的 8 个字段齐全且非 TBD |
| T1 | ✅ | HANDOFF 四节存在性 |
| A1 | ⚠️ 部分 | 起草归属表存在性 |
| F1 | ❌ | 人工 |

## 默认词表

- **强断言动词（E4 粗筛，人工复核）**：证明、表明、证实、说明、揭示了；demonstrates、proves、confirms、
  establishes、shows that。
- **模糊归因词（E5，gate 内置）**：一般认为、大量研究表明、众所周知、据估计、通常认为、研究表明；
  it is well known、generally believed、it is estimated、studies have shown。
- **单位正则（E2，gate 内置）**：`°C` `℃` `K` `nm` `µm` `μm` `um` `Å` `eV` `meV` `GPa` `MPa` `kPa` `Pa`
  `Oe` `emu` `%` `h` `min` `s` `T` `mT` `kV` `V` `MHz` `GHz` `kHz` `Hz` `cm` `mm`。
