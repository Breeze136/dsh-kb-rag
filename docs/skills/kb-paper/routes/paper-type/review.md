# 文章类型 route：review

> 决定**结构骨架**与**每节允许的 claim 类型**。期刊 route 决定版面，本文决定骨架。
> 具体篇幅/图表预算写进 `00-brief.md` 的 `length_budget`（G0 拦住 TBD）。

```yaml
paper_type!: review
sections!:
  - {name: abstract,   job: "范围 + 主要结论", claims: [background]}
  - {name: intro,      job: "为什么现在需要这篇综述", claims: [background]}
  - {name: themes,     job: "按主题组织证据与分歧（3–5 节）", claims: [background, comparison]}
  - {name: discussion, job: "证据强度、争议与空白", claims: [mechanism]}
  - {name: outlook,    job: "可检验的下一步", claims: [hypothesis]}
  - {name: conclusion, job: "只回收已证内容", claims: []}
budget!: {source: "00-brief.md"}      # 本文只给结构；数值预算以 brief 为准
```

## 典型失败模式

- 把综述写成文献罗列（没有按问题组织）。
- 把作者推断当成领域共识。
- 引入未在证据卡里的「新数据」。
