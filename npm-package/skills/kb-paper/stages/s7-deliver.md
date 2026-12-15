# S7 · 交付（deliver）

**目的**：把定稿变成目标刊能收的东西，并留一条 6 个月后你自己能复现的痕。

## 前置

G-REF pass + 所有 Major 已处置。

## 动作

### 1. 排版（LaTeX 模板，或 `office` / Word）

- LaTeX 路线：按目标刊模板与 `routes/journal/<刊>.md` 的版面清单；编译两遍；检查 float 位置
  （宽图先加高再加宽）。
- Word 路线：`office-docx` 生成 + `office-export-pdf` 出 PDF，再 `office-render` 抽页看版面
  （不许只看 docx 属性）。没装 office skill 就用你惯用的 Word/LaTeX 流程，验收标准不变。
- 图表：矢量优先（PDF/EPS），位图 ≥600 dpi；字号 ≥7 pt；每张图有独立可读的 caption。

### 2. 声明与元数据（缺一项就不是可投稿状态）

- Data availability（数据在哪、怎么拿、DOI/仓库）
- Code availability（若有）
- Author contributions / Competing interests
- **AI 使用披露**（按目标刊当期要求，A1）
- 参考文献格式按刊统一（内容真伪已在 S6 核过）

### 3. 复现清单（T1，`HANDOFF.md` 四节）

```markdown
## 用了什么
- kb 查询：<query, depth, 时间> × N
- 证据卡：EV-0001…EV-00NN（共 N 张，其中 exp 类 M 张）
- 外部核验：<DOI, 来源, 日期>

## 怎么验证的
- gate：G0/G1/G-EVID/G-STRUCT/G-LANG/G-TERM/G-REF 全 pass，时间戳
- 审计：refs critical 0 / stats critical 0 / review major 3 已处置

## 还剩什么风险
- <逐条：例如「C-016 仅单一来源」「Fig.3 色盲友好性未验证」>

## AI 参与与作者签字
- AI 起草段落：SEC-intro ¶2–4、SEC-results ¶1；作者改写：全部
- 签字：<作者> <日期>
```

### 4. 归档

```
07-deliver/manuscript.tex|docx, manuscript.pdf, figures/, SI/
07-deliver/HANDOFF.md
_archive/<时间戳>/            # 每次交付留一版，不覆盖
```

## 退出条件（G-DELIVER / G-DELIVER-SHA）

成品可打开（PDF 页数与图数对得上）；HANDOFF 四节齐全；`state.yaml` 里 stage=S7 且哈希已刷新。

交付件哈希要登记进 `state.yaml.artifacts`：`gate.py --rehash` 会把 `07-deliver/` 下的
md/html/docx/tex/pdf 一并写进去（`.bak*` 跳过）。登记之后，成品被重生成或手改却没重登，
`G-DELIVER-SHA` 会直接拦住——这是「换了个版本但没人知道」的唯一机器防线。

## 禁止

- 不许在 S7 改科学内容（发现要改 → 回 S5/S3，走最小回退）。
- 不许把 SI 当「删掉的内容收容所」——SI 里每条也要过 E1（很多人在这里漏）。
