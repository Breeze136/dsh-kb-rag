---
name: kb-download-worker
description: 把论文下载从主 agent 卸载到子代理的协议：主 agent 用 kb_queue add 投递（立即返回）继续干活，子代理用 kb_queue run 排干并入库，回主 agent 用 kb_search 验收；含下载超时的「先答后补」两轮协议（第一轮给答案+下载状态表，第二轮只补增量）
whenToUse: 需要下载 1 篇以上论文（DOI/arXiv）而不想阻塞当前任务；批量补库；深挖模式下"边查边补"；主线任务里临时发现要引用某篇文献；下载超时/卡住/用户催"先给我答案"，或某一篇迟迟不返回
role: tool-use
enabled: true
dsh: true
---

# 下载卸载协议（主 agent 投递 → 子代理排干）

配套：`kb-fetch-browser`（下载通道本身）、`kb-fetch-manual-curation`（过不去时怎么处理）。

> **宿主差异（先看这个）**：`kb_queue` 是 **DSH 面专属**工具，MCP 宿主（Codex / Claude Code /
> 任意 MCP 客户端）**没有这个工具**。MCP 宿主请：① 用 `kb_fetch` **分批**下载（一次 1–3 篇，每批传
> `budget_s` 当死线）；② 用 §6 的「先答后补」两轮协议代替队列——第一轮先交答案 + 下载状态表，
> 第二轮只补增量。下文标 `kb_queue` 的步骤在 MCP 宿主跳过，等价动作都用 `kb_fetch` 逐批跑。

## 0. 为什么这么做

`kb_fetch` 是**同步**的：一篇 6–120 s（浏览器兜底更久）。主 agent 一旦调用就被卡住，
后面的检索、写作全停。正确姿势是**投递到队列就返回**，让另一个执行体去排干。

## 1. 主 agent 的动作（每次只花 0.3 s）

```
kb_queue({action:'add', identifiers:['10.5555/12345678'], note:'第 3 节引用'})
  → {ok:true, added:[...], counts:{pending:1}, queue:'<kb_root>/download-queue.json'}
```

- 发现需要哪篇就投哪篇，**可以反复投**；同一个 DOI 不会重复排队（pending/running/done 会跳过）。
- 投完立刻回到自己的活（kb_search / kb_rag / 写作），不要等。
- 需要看进度：`kb_queue({action:'status'})` → `counts` + 最近 30 条（含 bytes / path / error）；
  running 超过 `KB_QUEUE_STALE_S`（默认 3600 s）仍无完成记录会带 `stale:true` / `stale_running` / `stale_after_s`，疑似僵死（只提示，不自动重置）。

## 2. 子代理的动作（真正的下载者）

```
kb_queue({action:'run', max:5, ingest:true, budget_s:600})
  → {claimed:5, downloaded:3, skipped:1, counts:{done:3, failed:1, skipped:1}, files:[...]}
```

- **一次 ≤5 篇**：每篇浏览器兜底约 2 分钟，批量太大会拖长调用；工具窗口现已覆盖 queue_run 的 30 分钟引擎 deadline，但小批更容易及时验收。
- `ingest:true`：下完直接入库，主 agent 之后 `kb_search` 就能查到。
- `budget_s`：整批下载总预算（秒，0=不限；默认取 `KB_BATCH_BUDGET_S`），超预算会停下并把未尝试条目记 skipped/deferred。
- 排干后如果 `counts.pending > 0` 就再调一次 `run`（每次只吃 max 条）。
- 失败条目已自动进 `.fetch-skips.json`（下次直接 `skipped`）；要重试传 `retry_skipped:true` 给 `kb_fetch`。

### 子代理的启动方式（任选）

| 方式 | 做法 | 适用 |
|---|---|---|
| **Team 队友**（推荐，持久） | `spawn_teammate(name:'dl-worker', prompt:'循环：kb_queue({action:"run",max:5,ingest:true}) 直到 counts.pending==0；每次把结果用 send_message 回报；空闲时等新消息')` | 会话里持续有下载需求 |
| **一次性 subagent** | 主线攒够 3–5 篇后 `subagent(prompt:'调用 kb_queue run max 5 ingest true，把结果表贴回来')` | 偶尔补几篇 |
| **后台 job** | 引擎直连：`queue_run`（等价于 `kb_queue run`），适合脱离会话跑 | 大批量、可离开 |

## 3. 验收（主 agent 拿到结果后必做）

1. `kb_queue({action:'status'})`：确认 `done` 数 + 每条的 `bytes`/`path`；
2. 对下载成功的 DOI 抽查：`kb_search({query:'<该文关键词>', filters:{title:'<标题片段>'}})` 或 `kb_stats()` 看文档数是否增加；
3. 失败项按 `kb-fetch-manual-curation` 分类处理（403 订阅墙 / 托管验证 / 端点未命中），**不要**让主 agent 反复重试。
4. 若这次验收属于「先答后补」（§6）：只看 `done` 增量与新增文档，**不要**把第一轮答案重写一遍。

## 4. 队列文件与状态

`<kb_root>/download-queue.json`（1.7.2 起默认在共享库根，例如 `<data_root>/kb/download-queue.json`；先看 `/kb status` 或 `python kb_engine.py root show '{}'` 的 `kb_root`，旧的 `~/.kb-rag/download-queue.json` 不再默认）：

```json
{"items":[{"doi":"10.1038/…","status":"done","added":"…","started":"…","finished":"…",
           "bytes":4182652,"path":"…/publisher/2023/xxx__29d5bcfc.pdf","via":"citation_pdf_url",
           "error":null,"note":"第 3 节引用"}],"updated":"…"}
```

状态机：`pending → running → done | failed | skipped`；只有 `pending` 会被 `run` 认领。

## 5. 常见坑

| 现象 | 原因 | 处理 |
|---|---|---|
| `run` 返回 `claimed:0` | 队列里没有 pending（都已 done/failed） | 先 `add`；或看 `status.items` 里的失败原因 |
| `run` 很久不返回 | 命中了出名的慢站（Elsevier/APS）+ 浏览器兜底 | 拆小批（max 2–3）；或先 `KB_FETCH_BROWSER=0` 跑纯 HTTP |
| 下载成功但 `kb_search` 查不到 | `ingest:false` 或入库失败 | 用 `ingest:true` 重跑该批；或 `kb_ingest({paths:[…]})` 手动入库 |
| 同一 DOI 又出现 pending | 之前标 failed 后被重新 add | 正常（会重试一次）；不想要就 `retry_skipped:false` 并留着 failed |

## 6. 超时先答（deadline-first）：第一轮给答案 + 下载状态，第二轮补增量

用户口径（2026-12-07）：**「超过时间就先输出回答，说清哪些下载有问题、哪些在后台；下载完了输出第二轮。」**
本节只管时间轴；批量结果里「跳过/失败」的逐条记录口径走提示层 `UNATTENDED_SKIP`（记录 → 继续 → 末尾单列汇总，**不整批重跑**）。

### 6.1 什么时候算超时

| 信号 | 动作 |
|---|---|
| 用户给了预算（「先给我答案」「X 分钟内」「别等下载」） | 预算 = 用户说的，直接进第一轮 |
| 单次 `kb_fetch` / `kb_queue run` 已过 **90 s** 还没回 | 判超时，进第一轮 |
| 待下 ≥ 3 篇、预计 > 2 min（每篇浏览器兜底约 2 min） | **一开始就别同步跑**：先 `kb_queue add` 投递，再进第一轮 |

90 s 是默认值：用户说「慢慢来 / 必须下完 / 我等得起」时不触发本协议；用户给了具体分钟数按用户的。

### 6.2 第一轮：不等下载，立刻交答案

1. 先投递（0.3 s 返回），把还没下的都塞进队列 —— 这就是后面「⏳ 后台下载中」那一档：
   ```
   kb_queue({action:'add', identifiers:['10.5555/12345679'], note:'§3 引用'})
   ```
2. 用**当前库**写答案：库内 evidence 照 `kb-answer-quality` 给引用块与上标引注；**没下到的文献不进引用块、也不进 `## 参考文献`**。只有题录/摘要级信息时明说：`（原文未取得，仅题录）`。
3. 答案尾部固定一节，状态词汇只用这四个（不自创）：

   ```markdown
   ## 下载状态（4 篇）
   | 文献 | 状态 | 说明 / 下一步 |
   |---|---|---|
   | 10.5555/12345678 | ✓ 已入库 | 4.2 MB · publisher/2023/…__29d5bcfc.pdf |
   | 10.5555/12345679 | ⚠ 失败 | ScienceDirect 403（订阅墙）· 需校园网或手动下 https://doi.org/10.1016/… |
   | 10.5555/12345680 | ⏳ 后台下载中 | 已投递队列，worker 排干中 |
   | 10.5555/12345681 | ⏸ 预算内未尝试 | `reason:"budget"`（没试过，不是拿不到），重跑即继续 |
   ```

4. 一句话承诺（照抄）：`下载完成后补第二轮：只写新增文献，以及它是否改变上面的结论。`

### 6.3 第二轮：下载完 / worker 回报后，只写增量

1. **先验收再写**：`kb_queue({action:'status'})` 看 `done` 增量 → 对完成的 DOI `kb_search`（或 `kb_stats` 文档数）确认入库；`ingest:false` 的那批补 `kb_ingest({paths:[…]})`。
2. **不重发第一轮全文**，固定形状：

   ```markdown
   ## 补充（第 2 轮）：2 篇已入库
   - **10.1038/…（新增）**：> **[4]** ❝ 原句（<cite> · §Results · p.5）—— 对第一轮影响：加强 / 无影响。
   - **更正**：第一轮「X」改为「Y」，依据 [4]。
   - **仍缺**：10.1016/… 403 订阅墙，按 `kb-fetch-manual-curation` 归入需人工；直链 https://doi.org/… ，不再重试。
   ```

3. 引用编号**续第一轮最大号**（[n] 不重排），参考文献块只补新增条目。
4. 失败项收口成最终判定（订阅墙 / 风控 `needs_human` / 端点未命中 / 预算未尝试），并写清「下次重跑会不会继续」。

### 6.4 把死线钉在机制上（2026-12-07 按代码核实）

| 手段 | 真实行为 | 结论 |
|---|---|---|
| `kb_fetch({identifiers:[…], budget_s:60, ingest:true})` | 到点停：剩余条目 `status:"skipped"` + `reason:"budget"`，响应给 `stopped_reason:"budget"`、`deferred`、`deferred_files[]`、`budget_elapsed_s`、`budget_s`；note 明写「未尝试」而非「拿不到」（`cmd_fetch`） | **同步下载要硬死线只用这个** |
| `kb_queue({action:'add'})` | 0.3 s 返回，进 `pending` | 第一轮之前先投递 |
| `kb_queue({action:'run', max:5, ingest:true, budget_s:600})` | 子代理/后台 job 排干；`budget_s` 会透传给整批 fetch，超预算停止并记 skipped/deferred | 队列仍有硬死线可用；小批跑完即验收 |
| `kb_ingest` 大批量 | 自动转后台并返回 `job_id` | `kb_status({job_id})` 轮询；第一轮就写「入库在后台」 |

**后遗症：队列卡在 `running`。** `run` 认领时立刻写 `running`、只认领 `pending`；进程被工具超时杀掉后该条会停在 `running`，之后 `run` 报 `claimed:0` 而队列明明有货。`kb_queue status` 会给超时条目打 `stale` 并返回 `stale_running`（阈值 `KB_QUEUE_STALE_S`，默认 3600 s；仅提示、不会自动重置）。确认没有下载进程在跑后，再做手工恢复：

```bash
python - <<'PY'
import json, os, pathlib
root = os.environ.get("KB_RAG_ROOT") or "<实际 kb_root>"  # 从 `python kb_engine.py root show '{}'` 或共享 config.json 取
p = pathlib.Path(root) / "download-queue.json"
d = json.loads(p.read_text("utf-8")); n = 0
for it in d["items"]:
    if it.get("status") == "running":
        it["status"] = "pending"; it["error"] = "reset: previous run killed by timeout"; n += 1
if n: p.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8")
print("reset", n)
PY
```

验证：`counts.running == 0` 且 pending 回到原数；再 `run` 一次应 `claimed > 0`。

### 6.5 禁止

- 为等下载 block 主线：不 sleep、不反复轮询 `status`、不空转（投递完就去写第一轮）。
- 把 `pending` / `failed` 的文献塞进引用块或参考文献，冒充「已读」。
- 把「预算停下（没试过）」说成「拿不到」—— 两者恢复路径不同（重跑 vs 转人工）。
- 对同一 DOI 第三次重试：第二次失败就按 `kb-fetch-manual-curation` 转人工/跳过。
- 第二轮重发第一轮全文：用户已经读过，只给增量与更正。
