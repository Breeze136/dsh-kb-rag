# 期刊 route：Nature Communications

> 这是**约束清单**，不是硬编码的投稿参数：具体数值以目标刊当期 author guideline 为准（C2）。
> S0 时把查到的版本日期写进 `00-brief.md` 的 `journal_guideline_date`；G0 会拦住 TBD。

```yaml
journal!: Nature Communications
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

1. 范围宽、篇幅相对宽松，但要求完整性与可复现性。
2. 数据/代码可用性、样本量与误差定义要写清。
3. 主张的边界要明确，避免「广泛适用」式结论。

## 论证密度

可以展开 methods 与对照；但每条 claim 仍要有证据卡。
