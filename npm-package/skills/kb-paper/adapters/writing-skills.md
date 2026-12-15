# 适配器 · 写作类 skill（可选交接）

> 你是编排者，不是笔法持有者。**外部写作 skill 是可选的**：装了可以交接，没装就按各阶段的内置清单执行，
> 闸门不依赖它们。这里只规定：什么时候交、交什么、回来怎么验。

## 1. 可选交接矩阵

| 阶段 | 可交给（若已安装） | 必须随稿给的（缺一项就会越界） | 回来必须自查 |
|---|---|---|---|
| S4 起草 | `nature-writing` / `research-paper-writing` 等 | ① 目标刊 route ② 本节 thesis ③ claim 白名单 + 每条一句证据 ④ 术语账本 ⑤ 冻结清单 | `<!--C-###-->` 集合 ⊆ 白名单；数字/引文集合无净增 |
| S5 润色 | `nature-polishing` 等 | ① 语言轴 ② 期刊轴 ③ 术语账本 ④ 冻结清单（数值/单位/引文） | G-TERM 三条 |
| S6 引文 | `nature-ref-verifier` 等 | 全文 refs + `02-evidence/index.yaml`（让它能拿 locator 对齐库内原文） | critical=0 |
| S6 统计 | `nature-statistics` 等 | 正文 + 图注 + 数据表 + 实验单元/重复数说明 | 图注与正文同数一致 |
| S6 审稿 | `nature-reviewer` 等 | 全文 + 期刊 route + S3 预演的三条 Major | 每条 Major 有 `decide` |
| S6 一致性 | `nature-shared` 等 | 全文（含 SI） | 术语/数值/声称漂移清单 |
| 返修 | `nature-response` 等 | 审稿意见 + `claim-map` 变更表 + 标红规则 | 每条意见一条回复；新增 claim 走 E1 |
| 出图 | `nature-figure` / 绘图脚本 | 每个 core claim → 一张图；期刊图规格 | 图注信息量、色盲友好、字号 ≥7 pt |

**缺失时的替代**：没有对应 skill 就按 `stages/s5-polish.md` 的内置清单、`stages/s6-audit.md` 的四路清单
人工执行；结果写进同一份 `06-audit/*.report.md`，格式不变。

## 2. 交接时的「禁改清单」（每次都要写，不能默认对方知道）

```yaml
frozen:
  numbers: [...]        # 一个字符不许变
  units: [...]          # 不许换算
  citations: [...]      # 不许增删移位
  terms: [...]          # 术语账本里的唯一写法
  claims: [...]         # 只许用这些 claim 造句，新 claim 一律回 S2
```

## 3. 回传协议的三个动作

1. **清点**：对方改了什么？抽 5 句对原文（不想抽就交给 gate 做集合差）。
2. **回填**：若出现新论断 → 不是删掉，就是回 S2 补卡（二选一，没有第三条）。
3. **记账**：写进 `state.yaml: history`（`{from: S5, to: S2, why: "润色引入新数据", at: …}`）。

## 4. 已知冲突与取舍（写死，避免每次现场决定）

| 冲突 | 取谁 | 理由 |
|---|---|---|
| 外部写作 skill 的结构模板 vs 目标刊 route | 期刊 route 优先；外部模板只借「段落一意 / claim-evidence 对照」这类通则 | 骨架必须对齐真实期刊 |
| 润色 skill 想压缩 vs S3 的 claim 白名单 | 白名单优先；压缩只能删冗余，不能删承重句 | 删掉承重句 = 论证断裂 |
| 引文工具想改字段 vs 证据卡里的 `kb_quote` | 证据卡优先（那是原文）；引文工具只修书目字段 | 改 `kb_quote` 等于伪造证据 |
| 审稿建议加实验 vs 本文 claim_scope | scope 优先；加实验记为「未来工作」 | 否则永远投不出去 |

## 5. 版本漂移

外部 skill 是社区仓库，随时会改。每月跑一次冒烟：确认交接矩阵里用到的名字还在、`SKILL.md` 的
description 与本文档记录一致；不一致就更新本文件，而不是临时在现场猜。
