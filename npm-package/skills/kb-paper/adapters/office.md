# 适配器 · office / LaTeX 渲染（S7 用，可选）

> 只规定「交给谁、给什么、回来验什么」。文档格式与工具体系在 `office` skill 里；没装 office 就用
> 你惯用的 Word / LaTeX 流程，验收标准不变。

## 1. 路线选择

| 目标 | 用什么 | 验收 |
|---|---|---|
| 投 Nature 系 / PRL / PRB | 目标刊 LaTeX 模板（`routes/journal/<刊>.md` 里有清单） | 编译两遍无 warning；float 位置正确；图不跨页断裂 |
| 投中文刊 / 学位论文 / 组内送审 | `office-docx` 生成 → `office-export-pdf` → `office-render` 抽页看版面 | PDF 页数/图数对得上；三线表；公式为 Word 原生可编辑 |
| 组会/答辩 | `office-pptx` 或绘图脚本 | 每页一个观点；图不糊；字号 ≥18 pt |
| 文献阅读报告 | `office-docx` + 证据卡 index | 每条结论带 locator |

## 2. 交接物（少一样就要来回）

```
05-polished/ 全文 + SEC-*.md frontmatter 里的 claims_used/numbers/citations
07-deliver/figures/  矢量优先（PDF/EPS），位图 ≥600 dpi
routes/journal/<刊>.md  版面清单（字数/图数/ref 上限/模板名）
00-brief.md  语言轴、篇幅预算
```

## 3. 版面自检（不眼睛平移给人类）

1. `office-render` 逐页出图，检查：宽图是否被压扁、表格是否溢出、图注是否被截断、孤行/寡行；
2. LaTeX：`\listoffigures` 页码与正文一致；`Float too large` 警告必须先解决再加宽图；
3. 图注必须是**自足**的（不读正文也能懂），并且带上样本量 n 与误差棒定义（S6 统计审计的产出）。

## 4. 禁止

- 不许用 Word 的「图片拉伸」改比例（改源头重新出图）；
- 不许把 SI 排成「正文删减包」（SI 每条同样过 E1）；
- 不许在 `07-deliver/` 里改科学内容——发现要改就回 S5/S3。
