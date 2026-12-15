# S0 · 立项（intake）

**目的**：把「我要写一篇关于 X 的论文」变成 8 个可判定的字段。S0 不检索、不写句子。

## 前置

无（这是入口）。需要用户给一个 `paper-id`（默认：`<体系>-<年份>`，如 `graphene-cvd-2026`）。

## 输入

1. 用户口述：题目、要投哪、想证明什么、有什么数据。
2. 项目既有材料（按需读，别全读）：研究笔记、实验设计、工艺参数、表征数据所在目录。
   不要假定文件名；先问用户项目目录在哪，再只读与本次 claim_scope 相关的文件。
3. kb 现状：`kb_stats`（多少篇、年份跨度、有没有这个体系的文献）。

## 动作

1. **定轴**：`paper_type`（research / letter / review / methods）、`target_journal`、
   `language_route`（默认 `zh-to-en`）、`length_budget`（字数/图数/表数/ref 上限）。
   刊不确定就填 `TBD` —— G0 会拦住你，这是故意的。
2. **写 evidence_boundary**：本次只允许 `kb` 内的文献，还是允许 `kb + external`？
   走 external 意味着每条外部引用要做多源核验（成本翻倍）。
3. **生成检索词三组**（后面 S1/S2 直接用，写进 brief）：

   ```yaml
   queries:
     system:   ["graphene", "CVD graphene", "graphene on copper"]
     method:   ["pre-treatment", "annealing", "electropolishing"]
     property: ["nucleation density", "domain size", "Raman"]
   ```

   · 中文库用中文术语，英文库用英文术语；每组 3–12 个词，禁整句问句。
   · 三组是为了让 S2 能「换组重查」而不是「改写同一句」。

4. **写负面清单**：本文不写什么（不做机理断言 / 不与他人数据直接比较 / 不承诺器件性能…）。
   这一节最省事也最值钱。
5. **抽 profile**（`profile/research-profile.md`）：按 `templates/research-profile.md` 填；
   拿不准的一律填 `unknowns`，不要猜。
6. 跑 `python <skill-dir>/scripts/gate.py <paper-id> --stage S0`。

## 产出

`00-brief.md`、`profile/research-profile.md`、`state.yaml`（stage 由后续动作推进）

## 退出条件（G0）

brief 8 字段齐全非 TBD；profile 的 `system / measured_data / unknowns / terminology` 四段存在。

## 禁止

- 不在 S0 写任何正文句子（哪怕「就写个摘要试试」——摘要属于 S4，现在写必然超边界）。
- 不因为「用户没想好」就替他填 target_journal。填 TBD 比填错便宜。

## 失败处理

用户说不出 claim_scope（「我就想写点东西」）→ 停，回到选题层：让他先给 3 条「我这篇要证明的话」，
否则后面每一步都会跑偏（F1）。
