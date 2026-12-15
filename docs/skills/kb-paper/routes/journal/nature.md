# 期刊 route：Nature（旗舰）

> 这是**约束清单**，不是硬编码的投稿参数：具体数值以目标刊当期 author guideline 为准（C2）。
> S0 时把查到的版本日期写进 `00-brief.md` 的 `journal_guideline_date`；G0 会拦住 TBD。

```yaml
journal!: Nature（旗舰）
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

1. 读者面宽：第一段必须让非本领域读者也能读懂「为什么重要」。
2. 主张要有明确的物理/机制推进，而不是只在本方法上更准。
3. 方法通常放 online-only；正文图表数量紧，图必须承担论证。

## 论证密度

intro 短、结论前置；每个 figure 回答一个审稿人会问的问题。
