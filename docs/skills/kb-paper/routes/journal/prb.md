# 期刊 route：Physical Review B

> 这是**约束清单**，不是硬编码的投稿参数：具体数值以目标刊当期 author guideline 为准（C2）。
> S0 时把查到的版本日期写进 `00-brief.md` 的 `journal_guideline_date`；G0 会拦住 TBD。

```yaml
journal!: Physical Review B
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

1. 常规长文：方法、对照、误差与讨论都可以展开。
2. 与既有理论/实验的定量比较是审稿重点。
3. 结论要区分 observation / inference / hypothesis。

## 论证密度

intro 建立问题；results 给完整证据；discussion 收束到有边界的机制陈述。
