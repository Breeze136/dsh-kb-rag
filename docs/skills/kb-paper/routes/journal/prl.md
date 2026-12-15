# 期刊 route：Physical Review Letters

> 这是**约束清单**，不是硬编码的投稿参数：具体数值以目标刊当期 author guideline 为准（C2）。
> S0 时把查到的版本日期写进 `00-brief.md` 的 `journal_guideline_date`；G0 会拦住 TBD。

```yaml
journal!: Physical Review Letters
guideline_date!: TBD          # S0 填：你查的是哪一版
structure!:
  order: <record>             # 节序，例如 Abstract–Intro–Results–Discussion–Methods
  abstract: {words: <record>, format: <record>}
  length: {words: <record>, figures: <record>, tables: <record>, refs: <record>, si_allowed: <record>}
  methods_position: <record>  # 正文内 / 末尾 / online-only
figures!:
  width_mm: <record>; font_pt: <record>; vector: <record>; panel_labels: <record>
references!:
  style: <record>
declarations!:
  data_availability: <record>; code_availability: <record>; ai_disclosure: <record>; reporting_summary: <record>
```

## 本刊写作层要注意的

1. 一个中心结果，短篇幅；细节放 Supplemental Material。
2. 对广义物理读者可读：第一段不要堆本领域缩写。
3. 新颖性要写清「相对已有工作新增了什么」。

## 论证密度

results 只保留支撑中心结果的最短证据链；其余进 SI。
