# 语言 route：zh-to-en

> 只管**句法与语域**；术语一致性归 `profile/research-profile.md` 的术语账本，数值归 S5 冻结清单。

```yaml
language!: zh-to-en
tense!: {results: past, methods: past, established_facts: present}
voice!: {policy: "主动为主，被动仅用于方法步骤"}
number_style!: {thousands: none, decimals: "报告有效数字与 ± 一致", units: "SI + 空格"}
hedging!: {observation: "showed/measured", inference: "indicates/suggests", hypothesis: "we propose that…"}
banned!: ["novel（除非真新）", "significantly（无检验时）", "it is well known that…"]
```

## 高频病灶

1. **主语缺失**：中文「通过退火获得畴区」→ 英文补主语与手段（"Annealing at 1050 °C yielded domains of about 10 µm"）。
2. **并列堆叠**：中文四字并列 → 英文拆成因果/对比两级，一段只保留一个主关系。
3. **结论前置但无证据**：中文习惯「结果表明」开头，英文要求先给观察再给「这表明」（对应 E4）。

## 压缩策略

先删「我们很努力」（过程叙述），再删重复限定词，最后才删承重句；每删一句都要在 claim-map 里确认它不承载证据。
