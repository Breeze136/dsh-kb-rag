# 文章类型 route：letter

> 决定**结构骨架**与**每节允许的 claim 类型**。期刊 route 决定版面，本文决定骨架。
> 具体篇幅/图表预算写进 `00-brief.md` 的 `length_budget`（G0 拦住 TBD）。

```yaml
paper_type!: letter
sections!:
  - {name: abstract,   job: "一句话结论 + 关键支撑", claims: [measurement]}
  - {name: intro,      job: "问题 + 现有解释不够（短）", claims: [background, comparison]}
  - {name: results,    job: "一条最短证据链", claims: [measurement, comparison]}
  - {name: discussion, job: "边界与意义（短）", claims: [mechanism]}
  - {name: methods,    job: "可复现（可放 SI）", claims: [method]}
budget!: {source: "00-brief.md"}      # 本文只给结构；数值预算以 brief 为准
```

## 典型失败模式

- letter 里塞 review 的篇幅 → 先砍 claim 数，不是先删段落。
- 把补充材料当「删掉的内容收容所」。
- 结论超出中心 claim。
