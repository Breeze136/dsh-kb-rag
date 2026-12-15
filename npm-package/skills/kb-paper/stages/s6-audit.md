# S6 · 审计（audit）

**目的**：用四条独立路径打自己。顺序固定：先便宜的、先硬的，最后才花时间模拟审稿。

## 前置

G-TERM pass。

## 四路（按顺序，不要并行——后面的路要看前面的结果）

### 路 1 · 引文核验（最硬，先跑）

把全文引用的文献列成清单，每条必须落到三类来源之一（E3）：

1. **kb 内可定位**：有 `kb_locator`，可在库里回查；
2. **kb 外已多源核验**：有 `verified_at` + 至少两个独立来源（Crossref / 出版商 / DOI 解析）；
3. **本人未发表数据**：`source: exp`，有原始文件位置。

产出 `06-audit/refs.report.md`：

```yaml
---
kind: refs
tool: manual | external
run_at: 2026-12-02T10:00
counts: {critical: 0, major: 2, minor: 5}
---
```

**门槛：`critical: 0`。** 没有这个报告，G-REF 不放行。

### 路 2 · 数字复核（只查「写进正文的数」）

```bash
python <skill-dir>/scripts/gate.py <paper-id> --stage S6 --numbers
```

- `matched` → OK；
- `author_claim` → 检查正文是否已降级为「作者报道」（E4）；
- `mismatch` → 必须在正文并列各来源（N1）；
- `not_found` → 该数不许在正文（回 S2）。

### 路 3 · 统计与一致性

- 正文、图注、表格、SI 四处的同一个数是否一致（最常见的事故源）；
- 样本量 n 与误差棒定义必须出现在图注里；
- 单位、有效数字、术语在四处是否一致；
- 图表编号与正文引用是否一一对应。

### 路 4 · 模拟审稿（最慢，最后跑）

按目标刊虚拟 3 个审稿人，各写最可能的一条 Major 与两条 Minor；如果装了 `nature-reviewer`
一类审稿 skill 可以交给它，没装就按下面的清单人工过：

- 结论是否超出 claim_scope？
- 关键 claim 是否只有单一来源？
- 对照/基线是否公平？
- 机制陈述是否超过 `strength: inference`？
- 图是否自足（不看正文也能懂）？
- 数据/代码可用性声明是否齐全？

对照 S3 预演的三条 Major：**能被预测到的 Major 说明我们早知道，属于可修；没预测到的那条才是真风险。**

## 合并与处置

`06-audit/*.report.md` 统一用契约 §9 的格式；然后写一张处置表：

```yaml
- {level: major, where: "SEC-results:42", issue: "…", decide: fix|waiver, owner: ai|human, target_stage: S2|S3|S5}
```

**回退按最小充分原则**（`core/state-machine.md §4`）：引文问题回 S2、结构问题回 S3、语言问题回 S5。
不许「整篇重来」——那会把已经通过的证据卡一起冲掉。

## 退出条件（G-REF）

`refs.report.md` 的 `counts.critical == 0`；review 里所有 Major 有 `decide` 字段；
stats / consistency 的 critical 为 0。

## 禁止

- 不许用审稿人的「修改建议」直接改正文（那会绕过 S4/S5 的纪律，产生无卡句子）。
- 不许为了让审计通过而修改证据卡里的 `kb_quote`（那是伪造证据，直接违反 E1/E3）。
