# 期刊 route：通用（未定刊时的占位）

> 这是**约束清单**，不是硬编码的投稿参数：具体数值以目标刊当期 author guideline 为准（C2）。
> S0 时把查到的版本日期写进 `00-brief.md` 的 `journal_guideline_date`；G0 会拦住 TBD。

```yaml
journal!: 通用（未定刊时的占位）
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

1. 目标刊未定时，先用 `<record>` 占位；S0 必须把真实刊名和 guideline 日期填进 `00-brief.md`。
2. 不同刊的篇幅、图表、ref 上限差异很大，不要拿别的刊的参数套。
3. 数据/代码可用性与 AI 披露按目标刊要求写，缺一项就不是可投稿状态。

## 论证密度

按目标刊读者写：同行默认知道什么、允许多长的 intro、是否需要一句话结论。
