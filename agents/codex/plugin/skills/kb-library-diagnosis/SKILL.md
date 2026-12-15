---
name: kb-library-diagnosis
description: 诊断「入库报新增 N 但 kb_stats 没变 / kb_stats 一直转圈 / 两个会话库内容不同 / 入库成功却搜不到」：先对齐库根，再判队列阻塞，最后才动数据；含禁用 taskkill 的原因
whenToUse: 入库与统计数字对不上；kb_stats 长时间无响应；两个会话/子代理看到的库内容不同；刚搬过库或换过工作区；准备重建/迁移知识库之前
role: tool-use
enabled: true
dsh: true
---

# 库根与队列：先诊断，再动数据

两个高频误判：
① 看到「数字不对」就去重建库 —— 其实两次调用落在**不同的 `.kb`**；
② 看到「卡住」就杀进程 —— 引擎是 DSH `subprocess-local` 托管的子进程，`taskkill /F` 会让 host 直接
fatal load failure（实测报错：`Windows Job runner exited with exit code 1 before proving its managed range empty`）。

## 1. 先问引擎：它自认为在读写哪个库

```bash
python kb_engine.py stats '{"kb_root":".kb"}'
```

看三个字段：

- `kb_root` —— 解析后的**绝对**库根（引擎 3.7.2+ 才有；DSH 卡片上显示为 `库根:`）
- `db` —— `.kb/kb.sqlite` 的绝对路径
- `docs` / `chunks` / `vectors` —— 数字

**同一个问题、两个会话拿到的 `kb_root` 不同 = 库根分歧，不是入库失败。** 这是最常见的一类。
DSH 里对应的是 `kb_stats` 卡片的两行：`数据库:` 与 `库根:`；把两次调用的这两行并排看即可判定。

## 2. 判是不是同一个物理库（Windows 的 junction / 硬链）

```bash
ls -li "<工作区A>/.kb/kb.sqlite" "<工作区B>/.kb/kb.sqlite"
```

- **inode 相同** → 同一个物理文件（很可能是 junction，例如 `workspace\.kb` → `<paper-project>\.kb`）。
  此时"两个库"其实是同一个，数字不同只能是时间点/会话不同。
- inode 不同 → 真的是两个库，按第 1 步的 `kb_root` 决定"分库还是共库"。

顺带确认目录级链接：

```bash
cmd //c dir /AL "<workspace>" | findstr /i "kb"
```

## 3. 判是不是队列被长命令占住

症状：`kb_stats` 一直转圈，但没有任何报错；同时别处正在跑 `kb_ingest` / `kb_figures` / `kb_queue run`（`kb_queue` 是 DSH 面工具；MCP 宿主只会有 `kb_fetch` / `kb_ingest` 这类长命令）。

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"name='DeepSeek Harness.exe'\" | Where-Object { \$_.CommandLine -like '*kb_engine.py serve*' } | ForEach-Object { '{0} parent={1} started={2}' -f \$_.ProcessId, \$_.ParentProcessId, \$_.CreationDate }"
```

判读：

- 引擎 3.7.2+：`kb_stats` / `kb_state` 在引擎忙时走**一次性子进程**，不会再排队 —— 还转圈就说明不是队列问题（看第 1/2 步）。
- 引擎 < 3.7.2：同一 daemon 的请求串行，`ingest`/`figures`/`queue_run` 的 deadline 是 1800 s，`kb_stats` 只能等。
- **多个 daemon 是正常的**（按工作区根分桶，最多缓存 3 个空闲的）；但如果数量只增不减、且都 idle，才考虑重启 DSH。

## 4. 判是不是写进别处（"入库成功却搜不到"）

```bash
# 库里的文档数 / 最近入库时间
python - <<'PY'
import sqlite3, time
c = sqlite3.connect('.kb/kb.sqlite'); c.row_factory = sqlite3.Row
print('docs:', c.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
for r in c.execute("SELECT id,title,indexed_at FROM docs ORDER BY id DESC LIMIT 5"):
    print(r["id"], time.strftime('%m-%d %H:%M', time.localtime(r["indexed_at"] or 0)), (r["title"] or "")[:50])
PY
```

- `indexed_at` 没变化 → 那次入库写的是**别的库**（回到第 1/2 步）。
- `indexed_at` 变了但搜不到 → 看 `vectors`：0 或远小于 `chunks` 说明嵌入没跑（模型没就绪 / 显存不够 / 换过模型），
  `kb_stats` 的 `health` 与 `models` 会指出是哪一条。

## 4b 整篇查不到：`MAX(weight)=0`（不是 `chunk_count=0`）

`kb_stats` 报「N 篇文档没有任何可检索分块」时，先分清两种，**处理方式完全不同**：

| 判据 | 含义 | 修法 |
|---|---|---|
| 分块在、但 `MAX(weight)=0` | 整篇被解析规则判成参考文献列表 → 权重 0 → 检索里等于不存在 | 该篇重新解析 |
| `kb_stats.missing_files > 0`，且该篇出现在 `missing_sample` 里 | **记录路径的源文件已经不在了** → rebuild 也修不了 | 找回文件 → 用**新路径单独入库**（sha256 未变时普通 ingest 会判 duplicate 跳过，所以先删旧记录） |

定位（分块数 vs 最大权重）：

```text
SELECT d.id, d.path, COUNT(ch.id) AS n, MAX(ch.weight) AS w
FROM docs d LEFT JOIN chunks ch ON ch.doc_id = d.id
GROUP BY d.id;   -- w 为 NULL 或 0 的，就是"查不到"的那批
```

**单篇重灌（2 篇 vs 483 篇，别用全库 rebuild）**：

```bash
cp .kb/kb.sqlite ../_dist/backup-kb-$(date +%Y%m%d-%H%M%S).sqlite
# 1) 删旧记录：分块 / 向量 / 插图一起清（不依赖 SQLite 的 FK 级联是否打开）
#    DELETE FROM vecs WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)
#    DELETE FROM figures WHERE doc_id=? ; DELETE FROM chunks WHERE doc_id=? ; DELETE FROM docs WHERE id=?
# 2) 用新路径入库（这两个文件的 sha256 没变，所以必须 force，否则判 duplicate 跳过）
echo '{"kb_root":".kb","paths":["<新路径1>.pdf","<新路径2>.pdf"],"force":true}' | python kb_engine.py ingest
```

坑 0（2026-12-07 复现）：`kb_ingest` 报 `added=N` 但库里没变 —— 若**figure 抽取**在同一事务里跑了，它会把整篇的写入回滚（同一连接 `total_changes` 有值、`SELECT` 仍是旧行数）。验证/绕开：`KB_FIGURES_INGEST=0` 重跑同一条 ingest，会正常落库；图可以事后再用 `figures` 命令补。
坑：`kb_ingest(rebuild=true)` 是**按记录路径**重灌全库 —— 文件搬走的那些只会记 error。
所以「2 篇零可检索分块」永远不要用全库重建去碰。引擎 3.7.4 起，`kb_stats` 渲染层会区分这两种情况：
源文件缺失时不再推「全量重灌」，而是让你按新路径单独入库。

## 5. 处置（按判定选一条，不要全上）

| 判定 | 处置 | 不要做 |
|---|---|---|
| 两次 `kb_root` 不同 | 决定分库还是共库；共库就**显式传 `kb_root`**（绝对路径），或把会话 workspace 指到同一目录 | 不要为了"对齐"去重建库 |
| 同一 inode、数字不同 | 看时间点差异；必要时再问一次 stats | 不要复制/改 junction |
| 引擎 < 3.7.2 且被队列占住 | 升级插件后**重启 DSH** | 不要 `taskkill`（见 §6） |
| daemon 数量异常 | **重启 DSH**；重启后确认只剩当前工作区的 | 不要 kill 单个 PID |
| 写进了别的库 | 备份该库 → 用正确 `kb_root` 重导 → 确认向量 | 不要直接删 `.kb` |

## 6. 为什么不能 taskkill 引擎

引擎是 DSH `subprocess-local` 服务托管的子进程。强制终止会让 job runner 失去受管范围，host 判定
`fatal load failure` 并整体退出（实测：`taskkill /F` 两个引擎 PID 后同一秒写出 crash log，DSH 以退出码 1 重开）。
正确做法只有一个：**重启 DSH**。

## 7. 动数据前的固定动作

```bash
mkdir -p ../_dist && cp .kb/kb.sqlite "../_dist/backup-kb-$(date +%Y%m%d-%H%M%S).sqlite"
```

- 备份后再 `rebuild` / `meta_fix` / 手动 SQL；备份文件留在 `_dist/`（不入库）。
- `rebuild` 前先读 `kb-metadata-repair` 的陷阱 1（会把权威元数据洗成 NULL，引擎 < 3.7.3）。

## 验收

同一问题在两个会话里各问一次 `kb_stats`：

- `库根:` 相同；
- `docs` 相同（或差值为刚才那次入库的篇数）；
- 没有再出现"新增 N 但数字没变"。

## 边界

- 这是**诊断**流程：不改库内容、不删文件、不动 junction。
- 不判断"该不该共库"——那是用户的取舍，把两个 `kb_root` 摆出来让他选。
- 不为了"让数字对上"去重建：重建代价是分钟到小时，且默认有破坏性。
