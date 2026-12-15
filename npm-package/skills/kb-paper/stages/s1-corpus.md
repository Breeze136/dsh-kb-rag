# S1 · 文献底座（corpus）

**目的**：在花大钱做证据卡之前，先把「库里有什么、缺什么」盘清楚。S1 只读，不产生 claim。

## 前置

G0 pass；`00-brief.md` 里有三组检索词。

## 动作

### 1. 只读盘点（SQL，不写库）

```bash
python - <<'PY'
import sqlite3
db = "<workspace>/.kb/kb.sqlite"   # 换成你的工作区
c = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
for row in c.execute("""select id,title,year,journal,doi,chunk_count from docs
                        where lower(title) like '%graphene%'
                        order by year desc"""):
    print(*row, sep=" | ")
PY
```

· `mode=ro` 是硬要求（C1）。把 keyword 换成本次体系词。
· 一次盘点覆盖：体系词、方法词、性质词；再跑一条按年/刊的分布统计（判断这个圈子新不新）。

### 2. 探针检索（只为分层，不为取证）

对每组词各做 1 次 `kb_search`：

```
kb_search(query="<system group, 3–12 words>", depth="quick", top_k=5, quote=true)
kb_search(query="<method group>",  depth="quick", top_k=5)
kb_search(query="<property group>",depth="quick", top_k=5)
```

看的是**命中分布与标题**，不看正文；`verdict=无关/弱相关` 本身就是结论（记进 gaps）。

### 3. 分三层写 `01-corpus.md`

| 层 | 判据 | 用途 |
|---|---|---|
| core | 同一体系同一现象（能直接支撑 claim） | S2 优先取证对象 |
| adjacent | 同方法不同体系 / 同现象不同材料 | 对比与「已知」背景 |
| method | 只借方法/表征/数据处理 | 写 Methods 与误差处理 |

每行字段见 `core/artifact-contract.md §4`。规则：**只写盘出来的，不写记忆里的**。

### 4. 写 `gaps.md`

三类条目，都必须有结论字段：

```yaml
- {kind: 外部文献, doi?: "10.5555/xxxxxxx", why: "核心 claim 缺独立来源", action: "kb_fetch → refs/ → 征得同意再入库"}
- {kind: 库外数据, why: "对照体系的关键参数", action: "手工找 PDF / 走 Zotero"}
- {kind: 检索死路, query: "graphene 成核 晶界", result: "no_hit", conclusion: "库内无该组合，改词或补库"}
```

## 产出

`01-corpus.md`、`gaps.md`

## 退出条件（G1）

三层表可解析；每行有 `doc_id/title`；gaps 每条有 `action` 或 `conclusion`；**检索死路至少穷举到「换组词」这一层**。

## 禁止

- 不在这里做证据卡（会拖长 S1 且让你在没有结构的情况下乱取证）。
- 不因为「库里篇数多」就省略分层——分层决定 S2 的取证顺序。
- 不写「文献表明……」这类没有 locator 的句子。S1 的产物里不该出现任何论断。

## 失败处理

三个词组的探针全部 `no_hit` → 这是重大信号：要么题目不在库覆盖范围（考虑补库/换题），
要么词选错了（换英文/换同义词各一次）。两条都试完仍空 → 停，报给用户（F1）。
