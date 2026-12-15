# 适配器 · kb-rag（证据源契约）

> 只在真正要查库时加载。kb 升级时**只改这一份**；证据卡字段名以本文件为准。

## 0. 铁律

- **只读**：`kb_search` / `kb_rag` / `kb_verify` / `kb_stats` 都是读；`kb_ingest` 会写库 → 必须先征得同意（C1）。
- 真实库 `.kb` 不许被任何脚本写；直连 SQLite 一律 `mode=ro`。
- `kb_quote` 只能来自工具返回，禁止从记忆补写（E1）。

## 1. 三个入口，各管一件事

| 入口 | 用途 | 关键参数 | 成本 |
|---|---|---|---|
| `kb_search` | **探有没有**：这条说法在库里存不存在 | `depth=quick`、`top_k=5`、`quote=true` | 亚秒 |
| `kb_rag` | **取证**：拿原句 + locator + flags | `depth=deep`、`top_k=3`、`quote/context/flags=true` | ~4 s |
| `kb_verify` | **判级**：我要写的这句话库内支持到什么程度 | `claims=[…]`（≤10 条/次）、`top_k=3` | ~1–2 s/条 |

补充：`kb_stats`（库有多大、哪些文档零分块）、`kb_fetch`（按 DOI/arXiv 拉 PDF 到本地）、
`kb_status`（后台入库任务）。

## 2. 检索词怎么造（决定成败的一步）

- 语言跟库内正文走：**英文库用英文术语**，中文库用中文术语；不确定先用用户原话查一次看 `lang_note`。
- 长度 3–12 个词，结构 = `体系/材料 + 方法/工艺 + 性质/表征`。
- 三组词轮换（S0 定义）：`system` / `method` / `property`。**换组 ≠ 改写同一句**；同一 claim 最多 3 次，之后按 F1 停。
- 别用整句问句（BM25 对整句空转）。

## 3. `filters` 用法

```yaml
filters:
  authors: "Author A"     # 认准某组的经典文献
  year: ">=2018"          # 只要新进展（也支持整数精确匹配）
  section: "Methods"      # 只要方法段（找工艺参数时很有效）
  title: "graphene"       # 标题子串
  kind: "pdf"             # pdf | txt | md | docx
```

注意：`journal` 字段只在 Zotero 迁移进来的文档上有值，用它过滤通常零命中。

## 4. 返回字段 → 证据卡字段（逐字对应，不改名）

`kb_rag` 返回 `evidence[]`，每条：

| 引擎字段 | 含义 | 落卡字段 |
|---|---|---|
| `title` | 文献标题（可能被截断到 60 字） | `kb_title` |
| `year` | 出版年 | `kb_year` |
| `section` | 章节（Methods/Results/…） | `kb_section` |
| `para` | `[para_start, para_end]` 全局段落区间 | 写入 `kb_locator` 时保留 |
| `page` | PDF 页码（可能为 null） | 同上 |
| `quote` | 命中句**逐字整句** | `kb_quote`（一字不改） |
| `context` | 含 quote 的连续原文窗口 | `kb_context`（判断是否作者推断） |
| `flags` | `[数值]` / `[推断性措辞]` / `[邻近句推断]` | `kb_flags` |
| `locator` | `标题 · 年份 · §章节 · p.页码 · seq=N` | `kb_locator`（原样抄） |
| `doi` | 有则给 | `kb_doi` |
| `score` | 相关性分 | `kb_score` |
| `neighbors` | 相邻块（很贵，默认关） | 一般不入卡 |

顶层还有：`verdict`（命中/弱相关/存疑/无关）、`no_hit`、`related`、`citations`、`lang_note`、`ms_total`。

## 5. `kb_verify` 四档 → claim 处置

| verdict | 判据 | 落卡 `verify` | claim `status` | 正文允许写法 |
|---|---|---|---|---|
| `matched` | 原句有该数字+单位，且原句/邻句无推断措辞 | `matched` | `supported` | 直接陈述 |
| `author_claim` | 原句或邻句含 presumed/expected/推测/推断 | `author_claim` | `author_claim` | 「作者报道/预期」 |
| `mismatch` | 同单位数值对不上（不是「找不到」） | `mismatch` | `contested` | 并列来源，禁平均 |
| `not_found` | 库内没有这个数 | `not_found` | `needs_evidence` | 不写这个数 |

**数字纪律**：`kb_quote` 是唯一可逐字引用的数字来源；`context` / `neighbors` 只用于判断，不可当引用。
不跨源拼因果（N1）：A 篇的 1050 °C 与 B 篇的 1040 °C 并列写，各挂各的来源。

## 6. 失败与回退（按顺序，每步只换一个变量）

```
no_hit / verdict=无关
  → ① 换同义词（英文↔英文、中文↔中文）
  → ② 换词组（system→method→property）
  → ③ 放宽 filters（去掉 year/section）
  → ④ 降 mode=keyword（短术语更准）
  → ⑤ 仍空 → 写进 gaps.md（「库内无」），交用户决定补库或缩 claim
```

三条硬规矩：同一 query 不许重复问第二次；每次换策略要能说清「上一个实验排除了什么」；
连续 3 次无进展 → 停（F1）。

## 7. 只读 SQL（只用于盘点，不用于取证）

```python
import sqlite3
db = "<workspace>/.kb/kb.sqlite"   # 换成你的工作区路径
c = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
# docs: id, path, title, authors, year, journal, doi, kind, sha256, size, mtime,
#       chunk_count, indexed_at, zotero_key, indexed_with
# chunks: id, doc_id, section, weight, seq, text, para_start, para_end, page_start, page_end
```

可查：清单、按年/刊分布、零分块文档、某文档的章节结构。
不可查：拿 `chunks.text` 直接当证据——取证必须走 `kb_rag`（它带 locator、flags、判定，SQL 不带）。

## 8. 成本与批量

- 一条 claim 一次 deep ≈ 4 s；50 条 ≈ 3–4 分钟，可接受，**不要为省时间跳过 deep**。
- `kb_verify` 一批 ≤10 条 claim（引擎上限），超了分批复用同一批证据。
- `paragraph=true` / `neighbors=true` 只在「必须看完整方法段」时开，贵 3–5 倍。
- 缓存：`cache=memory`（默认）即可；`disk` 会抢 SQLite 写锁，多会话并发时更慢。
