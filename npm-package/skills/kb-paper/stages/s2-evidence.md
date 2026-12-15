# S2 · 证据卡（evidence）

**目的**：把「打算写的话」变成「有原句、有位置、有判决」的卡片。全流程最贵的一步，也是唯一不能省的一步。

## 前置

G1 pass；`01-corpus.md` 有分层；`gaps.md` 有结论。

## 输入

`00-brief.md` 的 `claim_scope` + 三组检索词；`01-corpus.md` 的 core 层清单。

---

## 动作

### 1. 先写 claim 候选，再去查（顺序不能反）

从用户口述与项目材料里抽出**论断级句子**（默认一句一 claim），落成 `claim-map.yaml` 的骨架：

```yaml
- {id: C-001, section: intro,  type: background, strength: observation, to_write: true, evidence: [], status: needs_evidence}
- {id: C-014, section: results, type: measurement, strength: observation, to_write: true, evidence: [], status: needs_evidence}
```

规则：**claim 是「读者会追问『凭什么』的那句话」**，不是「本节要讨论 X」这种主题句。
粒度默认到「一句可判真伪的论断」；细到单个数据点会让成本 ×3–5，除非期刊要求，否则不必。

### 2. 逐条取证（每次一条，不许批量糊）

```
kb_rag(query="<与 claim 对齐的 3–12 个术语>", depth="deep", top_k=3,
       quote=true, context=2, filters={...}, rerank=true)
```

- 词取自三组（system / method / property），**换组重查 ≠ 改写同一句**；同一 claim 最多试 3 次，之后按 F1 停。
- `filters` 只在真的需要时加：`authors`（认准某组）、`year: ">=2018"`（要新进展）、`section`（只要 Methods）。
- 看返回的 `evidence[]`：`kb_quote` 是唯一允许逐字引用的字段；`kb_context` 决定它是不是作者推断；
  `kb_flags` 决定 E4 怎么降级；`kb_locator` 原样抄，**不许重排格式**（审计与 gate 都靠它）。

### 3. 落卡 `02-evidence/EV-####.json`

字段见 `core/artifact-contract.md §5`。三条硬规则：

1. `kb_quote` **逐字**，包括原文的 `presumed / expected` 与破折号；不许改写、不许截断成半句。
2. `usage` 决定它能不能进正文：`measurement`（可直接支撑数值）/ `background` / `comparison` / `method`。
3. 一条 claim 允许多张卡（不同来源）；一张卡只服务一条 claim（跨 claim 复用要复制，不共享——避免改一处坏两处）。

### 4. 判级 `kb_verify`（每批 ≤10 条）

```
kb_verify(claims=[
  "在 1050 °C 下，预处理把成核密度降低 1–2 个数量级",
  "石墨烯在铜箔上的成核优先发生在晶界与表面缺陷处",
  ...
], top_k=3)
```

四档处置（写死在流程里）：

| verdict | 含义 | claim.status | 正文允许的写法（E4） |
|---|---|---|---|
| `matched` | 原句有该数字+单位，且无推断措辞 | `supported` | 可直接陈述 |
| `author_claim` | 原句/邻句带 presumed/expected/推测 | `author_claim` | 「作者报道/预期」 |
| `mismatch` | 语境在库内但数对不上 | `contested` | 并列各来源，禁平均 |
| `not_found` | 库内没有这个数 | `needs_evidence` | **不写这个数**，或标缺口 |

### 5. 冲突与缺口

- 同一 claim 出现两个不同数值 → 两张卡都留，`status: contested`，`note` 写清各自来源与条件差异。
- 库内确实没有 → 两种出路：走 `gaps.md` 补库（`kb_fetch` 落 `refs/`，征得同意才入库），
  或把 claim 改成能证的形式（缩小范围）。**不许把 unknown 写成 known。**

### 6. 产出索引

`02-evidence/index.yaml` 一页表（`id/claim/kb_locator/verify/usage/short`），供 S3/S4 快速引用，避免反复读全部卡。

## 产出

`02-evidence/EV-*.json`、`index.yaml`、`03-argument/claim-map.yaml`（S2 完成版）

## 退出条件（G-EVID）

`to_write: true` 的 claim 全部 `evidence` 非空；`type: measurement` 的全部有 `verify` 判决
（`not_found` 也算判决，但该 claim 必须 `status: needs_evidence` 且不进正文）。

## 成本控制

- 一条 claim 一次 deep 调用 ≈ 4 s；50 条 claim ≈ 3–4 分钟，可接受。
- **不要**对同一 claim 反复换措辞重查（调用纪律：最多 3 次，每次换实质策略）。
- `paragraph=true` / `neighbors=true` 只在「必须看完整方法段」时开（贵 3–5 倍）。

## 禁止

- 禁止从摘要/记忆里补原句（`kb_quote` 必须来自工具返回）。
- 禁止把 `author_claim` 写成实测（E4），禁止跨源拼因果（N1）。
- 禁止改写 `kb_locator`（它是唯一能让人回去核对的东西）。
