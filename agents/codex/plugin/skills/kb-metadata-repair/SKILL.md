---
name: kb-metadata-repair
description: 修「期刊未记录 / 年份未记录 / 书被当成论文 / filters.journal 零命中」的元数据决策树：classify（离线）→ meta_fix（Crossref）→ metadata_only → 最后才 rebuild，含 rebuild 会洗掉权威值这个坑
whenToUse: 参考文献出现「期刊未记录」「年份未记录」；书显示成期刊论文；按 journal 过滤零命中；刚换机器/搬过库/老库元数据不全；准备强制重新入库之前
role: tool-use
enabled: true
dsh: true
---

# 元数据修复：先离线，再联网，最后才重灌

**顺序是有代价依据的**：`classify` 只读库里已有分块（秒级、离线、可 dry-run）；`meta_fix` 按 DOI 打 Crossref（要网络、只填空字段）；`rebuild` 会重切块 + 重嵌入（分钟到小时），**而且是这三种里唯一有破坏性的**。

## 0. 先判症状属于哪一类

| 症状 | 大概率原因 | 从哪步开始 |
|---|---|---|
| 期刊列全是「期刊未记录」 | 入库时没抽到（PDF 无 XMP/无引证行）；老库从没补过 | ① classify → ② meta_fix |
| 书显示成「期刊未记录 · 年份未记录」 | 书没有刊名；年份写在版权页第 2–3 页 | ① classify（PDF 不在也能修） |
| 年份有、期刊没有 | DOI 在但 Crossref 没查过 | ② meta_fix |
| 某篇要改的错误值（不是"缺"，是"错"） | `meta_fix` 只填空字段，不会覆盖 | 见「陷阱 2」 |
| 分块/章节/页码本身乱了 | 解析器版本差异 | ⑤ rebuild（先跑完 ①–④） |

## 1. 先看现状（不要凭印象）

```bash
python kb_engine.py stats '{"kb_root":".kb"}' | python -c "import sys,json;d=json.load(sys.stdin);print('docs',d['docs'],'chunks',d['chunks'],'kb_root',d['kb_root'])"

python - <<'PY'
import sqlite3
c = sqlite3.connect('.kb/kb.sqlite')
for r in c.execute("SELECT id, year, journal, doc_type, publisher, doi FROM docs ORDER BY id"):
    print(r)
PY
```

`doc_type` 为 `None` = 还没分类（不是"错"）；`journal` 为 `None` = 离线没抽到，要看第 2 步。

## 2. `classify`：纯离线，按库里已有分块判断书/出版社/年份

```bash
python kb_engine.py classify '{"kb_root":".kb","dry_run":true}'   # 先看会改什么
python kb_engine.py classify '{"kb_root":".kb"}'
python kb_engine.py classify '{"kb_root":".kb","docs":[49,56]}'   # 只修指定文档
python kb_engine.py classify '{"kb_root":".kb","force":true}'     # 覆盖已有 doc_type
```

- **它不读原 PDF**：原文件搬走/删掉时这是唯一能补 `doc_type`/`publisher` 的通道。
- 书判据（保守）：文件名带 `(Z-Library)`/`libgen`、版权页出现 ISBN、或「页跨度 ≥120 且既无刊名也无 DOI」。
- 出版社：品牌名白名单（Springer / Wiley-VCH / McGraw-Hill / 机械工业出版社…）→ 再退版权行 `© YYYY <Xxx> Verlag/Press`。
- 年份：只补 `NULL` 的，取版权页 `© YYYY`。
- 只填空字段；`dry_run` 返回 `records[].changed` 说明会改哪几个键。

## 3. `meta_fix`：Crossref 权威值，只填空字段

```bash
python kb_engine.py meta_fix '{"kb_root":".kb","dry_run":true}'
python kb_engine.py meta_fix '{"kb_root":".kb"}'                      # 默认只处理 journal 为空的行
python kb_engine.py meta_fix '{"kb_root":".kb","dois":["10.5555/12345682"]}'
```

人味封装（同一实现，参数更顺手）：

```bash
python tools/kb_fix_meta.py --all --dry-run
python tools/kb_fix_meta.py --all
python tools/kb_fix_meta.py 10.5555/12345682        # 点名一个 DOI 重刷
python tools/kb_fix_meta.py --like "Topological Structures"
```

要点：

- **只填 `NULL`/空**：Zotero 迁进来的权威值不会被覆盖；所以它不能用来"改错值"。
- 只能按 DOI 查（按标题模糊匹配会张冠李戴）；无 DOI 的条目记 `skipped: no_doi`。
- 离线（`KB_WEB_OFFLINE=1` / `KB_RAG_OFFLINE=1`）或单条失败 → 记 `skipped`，整体仍 `ok`，不是错误。
- 期刊取 Crossref 的 `container-title`（**全名**：`Japanese Journal of Applied Physics`），不是 ISO 缩写。
- 书/章节：Crossref 的 `container-title` 就是**书名**，不会写进 `journal`，而是进 `publisher` + `doc_type`。

## 4. `metadata_only`：重抽元数据但不动分块

PDF 还在、只想让新解析逻辑生效时用它（秒级/篇，不重嵌入）：

```text
kb_ingest(metadata_only=true)            # 会话里让模型调
# 或引擎层：ingest 请求里带 "metadata_only": true
```

## 5. `rebuild`：最后一步，且先读陷阱 1

```bash
cp .kb/kb.sqlite ../_dist/backup-kb-$(date +%H%M%S).sqlite      # 先备份
python kb_engine.py ingest '{"kb_root":".kb","rebuild":true}'
```

## 陷阱（都是实测，逐条记着）

1. **`rebuild` 会重跑 `extract_meta`，可能洗掉权威值。** 引擎 < 3.7.3 时无条件写 `journal/doi/publisher/…`，
   一次强制重灌把 Crossref 补的 `Example Journal A` / `Example Journal B` 变成 `NULL`。3.7.3 起 `_keep_nonempty` 保证
   「新值为空则保留旧值」。**稳妥顺序：meta_fix → rebuild**；反过来就要再跑一次 meta_fix。
2. 想改**错误的**非空值（例如错刊名），`meta_fix` 不会覆盖。做法是手动清空该字段再跑，或直接用 SQL 改，
   改完 `DELETE FROM cache`（引擎的响应缓存会吐旧值）。
3. 书别去 Crossref 找刊名：`doc_type=book/book_chapter` 时书名是 `container-title`，进了 `journal` 就是错的。
4. 改完元数据要**清缓存**（`classify` / `meta_fix` 已自动清；手改 SQL 时要自己清），否则检索结果还是旧的。
5. `kb_stats` 的 `stale_docs > 0` 且 `stale_kind='chunk'` 才是「该整库重灌」；`'meta'` 只需 `metadata_only`。

## 验收（看渲染层，不看字段）

```bash
python kb_engine.py search '{"kb_root":".kb","query":"<任一词>","mode":"keyword","cache":false}' \
  | python -c "import sys,json;d=json.load(sys.stdin);[print(e.get('venue'),'|',e.get('doc_type'),'|',e.get('publisher')) for e in d['evidence'][:5]]"
```

- 论文：`venue` = 刊名；书：`venue` = 出版社（无出版社写「图书」）。
- 参考文献一行应是 `Author A. Handbook of Two-Dimensional Materials. *Example Press*, 2024.` 这种形状（一条一行：`作者. 题目. 刊名, 年份.`）；书**不应该**再出现「期刊未记录」，也不该把书名塞进刊名槽位。

## 边界

- 不编刊名/年份：抓不到就留空（「未记录」比假值好）。
- 不在没有备份时跑 `rebuild`；不在库被别的进程写入时跑（SQLite 会锁）。
- 不改 PDF 文件本身；不改 `journal` 的语义（它只装刊名，出版社进 `publisher`）。
