# 文章类型 route：methods

> 决定**结构骨架**与**每节允许的 claim 类型**。期刊 route 决定版面，本文决定骨架。
> 具体篇幅/图表预算写进 `00-brief.md` 的 `length_budget`（G0 拦住 TBD）。

```yaml
paper_type!: methods
sections!:
  - {name: abstract,   job: "方法 + 验证结果 + 适用范围", claims: [method, measurement]}
  - {name: intro,      job: "现有方法不够在哪", claims: [background, comparison]}
  - {name: method,     job: "可复现的步骤与参数", claims: [method]}
  - {name: validation, job: "对照/基准/误差", claims: [measurement, comparison]}
  - {name: discussion, job: "适用边界与失效条件", claims: [mechanism]}
  - {name: conclusion, job: "只回收已证内容", claims: []}
budget!: {source: "00-brief.md"}      # 本文只给结构；数值预算以 brief 为准
```

## 典型失败模式

- 只讲方法不讲验证。
- 省略失败条件/适用范围。
- 与已有方法的对比不公平（条件不一致）。
