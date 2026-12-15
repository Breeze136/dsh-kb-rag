# 文章类型 route：research

> 决定**结构骨架**与**每节允许的 claim 类型**。期刊 route 决定版面，本文决定骨架。
> 具体篇幅/图表预算写进 `00-brief.md` 的 `length_budget`（G0 拦住 TBD）。

```yaml
paper_type!: research
sections!:
  - {name: abstract,   job: "一句话结论 + 支撑 + 意义", claims: [measurement]}
  - {name: intro,      job: "问题值得解 → 现有解释不够 → 我们怎么解", claims: [background, comparison]}
  - {name: results,    job: "现象 → 控制变量 → 边界", claims: [measurement, comparison]}
  - {name: discussion, job: "有边界的机制陈述", claims: [mechanism]}
  - {name: methods,    job: "可复现", claims: [method]}
  - {name: conclusion, job: "只回收已证内容", claims: []}
budget!: {source: "00-brief.md"}      # 本文只给结构；数值预算以 brief 为准
```

## 典型失败模式

- 按实验先后排章节（那是实验记录，不是论文）。
- 在 discussion 里把 inference 写成 observation。
- 为凑结构拆 claim，稀释证据责任。
