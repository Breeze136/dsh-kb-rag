# 技术参数与实现参考（kb-rag 1.7.2）

> 这是 README 的技术附录：版本、协议、参数、默认值、数据结构、性能与限制。
> 面向“要改它 / 要调它 / 要核对它”的读者；只想了解功能和用法，读 [README](../README.md) 或 [README_CN](../README_CN.md)。
> 代码标识符保持英文；所有默认值以仓库当前代码为准（`kb_engine.py` / `npm-package/lib/index.js` / `scripts/`）。

---

## 1. 版本与兼容

| 项 | 值 |
|---|---|
| npm 包 | 当前正式版 `dsh-kb-rag@1.7.2`；引擎 `VERSION` 3.8.0 |
| 引擎 `VERSION` | `3.8.0` |
| 库结构 `SCHEMA_VERSION` | `6`（v5 新增 `figures` 表，v6 为后续纯加法步骤；`PRAGMA user_version`） |
| 解析器 `PARSER_REV` | `5`（影响分块的 rev 集合 `{4,5}`） |
| DSH 工具 | 15 个（`kb_ingest` / `kb_status` / `kb_zotero` / `kb_search` / `kb_rag` / `kb_verify` / `kb_figures` / `kb_scope` / `kb_stats` / `kb_dedup` / `kb_clear` / `kb_fetch` / `kb_web` / `kb_library` / `kb_queue`） |
| MCP 工具 | 至多 13 个业务工具 + `kb_mcp_status` 自检（默认 14，按本机能力隔离） |
| DSH | 桌面端 0.2.1+（0.2.1-rc.5 / 0.3.0-rc.2 实测）；动态插件形态兼容 0.1.x 的 jobs API |
| Codex | 0.160+（0.160.1 实测） |
| Claude Code | 2.0+（2.1.289 实测） |
| Python | 3.10+（3.12 实测）；依赖 `PyMuPDF numpy faiss-cpu sentence-transformers`（+ `mcp<2` 给 MCP 面） |
| Node | 18+（仅安装器/适配层；引擎不需要 Node） |

**模型**

| 角色 | 模型 | 首次下载量（实测） | 用途 |
|---|---|---|---|
| embed | `BAAI/bge-small-zh-v1.5` | 96,378,296 B（10.8 s） | 分块/查询向量，512 维 |
| rerank | `BAAI/bge-reranker-base` | 1,134,374,819 B（93.4 s） | deep 模式精排 |
| 合计 | | **1,232,404,677 B ≈ 1.15 GiB**（107.7 s，镜像通道） | 下完可离线 |

> 下载器在仓库有 `safetensors` 时跳过 `onnx/ openvino/ coreml/` 与 `.bin/.onnx/.h5/.msgpack/.ot/.ckpt/.pt/.pth`；没有 `safetensors` 时不跳。

---

## 2. 进程与协议

```text
DSH host process
  └─ plugin JS (host half)  ──spawn──►  python kb_engine.py serve
                                          └─ stdin/stdout: 一行一个 JSON
                                             {"id":N,"command":"...","payload":{...}}
                                             {"id":N,"ok":true,"response":{...}}

MCP server process
  └─ engine_client.EngineClient ──spawn──► 同一个 kb_engine.py serve
                                             （超时、崩溃重启、单飞队列）

异步入库
  └─ kb_engine.py ingest_async ──fork──►  kb_engine.py run_job <job-file>
                                             .kb-jobs/<id>.job.json / .result.json / .progress.json
```

- **一个库根一个引擎守护进程**；DSH 半边按解析出的库根切换/复用进程（1.7.2 起默认不再按工作区 `.kb` 分库）。
- **共享数据根（1.7.2 起）**：配置指针默认 `%LOCALAPPDATA%\kb-rag\config.json`（POSIX `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`，`KB_RAG_CONFIG` 可覆盖）。库根优先级：单次 `kb_root` > `KB_RAG_ROOT` > config 的显式 `kb_root` > `<config.data_root>/kb` > 首次推荐默认（并写入 config）。模型缓存优先级：`HF_HUB_CACHE` > `HUGGINGFACE_HUB_CACHE` > `HF_HOME/hub` > config 的 `hf_hub_cache` > `<data_root>/models/huggingface/hub`。旧工作区 `.kb` / `~/.kb-rag` 不自动扫描或合并。
- `serve` 内命令**串行**执行（单队列）；长任务请走 `ingest_async`，否则会占住队列。
- MCP 的 `EngineClient` 维护常驻 `serve`，单次调用默认超时 `KB_ENGINE_TIMEOUT=1200 s`。
- 宿主侧工具超时：入库/图/维护 `1 800 000 ms`（30 min）；检索类较短。
- SQLite 默认 `DELETE` journal，`KB_SQLITE_WAL=1` 才启用 WAL（同步数据根目录时默认更安全）；连接默认 `busy_timeout=30s`，`KB_SQLITE_TIMEOUT` 可覆盖。
- 可选本地调用日志（`KB_CALL_LOG=1`）在引擎顶层命令结束时追加一行紧凑 CSV；见 §9.7。

---

## 3. 引擎命令

| 命令 | 主要入参 | 说明 |
|---|---|---|
| `ingest` | `paths[]`, `kb_root`, `force`, `metadata_only`, `rebuild`, `budget_s`, `live_progress_path` | 同步入库；逐文件 commit；单条失败继续 |
| `ingest_async` | 同上 + `async_threshold` | 转后台；返回 `job_id` |
| `status` | `job_id`, `kb_root` | 轮询 job：`running` / `done` / `error` |
| `search` | `query`, `depth`, `top_k`, `snippet`, `mode`, `filters`, `cache`, `budget_s` | 混合检索 |
| `rag` | 同 `search` + `answer` | 返回证据 + 引用块；可选 HTML |
| `verify` | `claims[]`, `top_k` | 断言核对 |
| `figures` | `doc` / `path` / `all`, `page`, `label`, `limit`, `force`, `budget_s` | 取/补插图 |
| `stats` | `kb_root` | 计数、模型、陈旧、图 |
| `zotero` | `zotero_db`, `limit`, `force`, `dry_run`, `budget_s` | Zotero 迁移 |
| `dedup` | `kb_root` | 同 sha256 去重 |
| `clear` | `kb_root`, `confirm` | 清库（含图/任务/答案） |
| `fetch` | `identifiers[]`, `target_dir`, `ingest`, `retry_skipped`, `budget_s` | DOI/arXiv 下载 |
| `websearch` | `query`, `limit`, `sources`, `year_min`, `open_access_only`, `timeout` | Crossref / OpenAlex / arXiv 关键词匹配（不下载） |
| `reload` | `drop_models` | 重置设备判定/重载模型 |
| `state` | `action=read/write`, `state` | 工作区默认值 `.kb-rag/state.json` |
| `models` | `kb_root`, `progress_dir` | 只读体检（绝不触发下载） |
| `models_download` | `roles[]`, `mirror`, `progress_dir`, `kb_root` | 真下载；argv 传 JSON |
| `answer` | 答案页 envelope | 单独渲染 HTML |
| `serve` | — | 常驻 JSONL 守护 |
| `run_job` | job 文件路径 | 异步任务子进程入口 |
| `root` | `action=show|init|ensure|set`, `data_root`, `kb_root`, `hf_hub_cache` | 查看/初始化/设置共享数据根；`show` 只读；`ensure` 在无配置时写推荐默认、已有配置不覆盖 |

---

## 4. 13 个工具的主要参数

> 完整 JSON Schema 在 `npm-package/lib/index.js` 与 `plugin/host.js`（两半逐字段一致，`s_host_half` 看守）。

| 工具 | 主要参数 | 默认 / 备注 |
|---|---|---|
| `kb_ingest` | `paths[]`, `kb_root`, `force`, `metadata_only`, `rebuild`, `budget_s` | 省略 `paths` 入默认收件箱 `<DSH_HOME>/kb-rag/inbox`；>25 篇自动转后台 |
| `kb_status` | `job_id`, `kb_root` | 轮询后台任务 |
| `kb_zotero` | `zotero_db`, `kb_root`, `limit`, `force`, `dry_run`, `budget_s` | 逐文件提交；无 PDF 附件跳过 |
| `kb_search` | `query`, `depth`, `top_k`, `snippet`, `cache`, `mode`, `rerank`, `related`, `strict`, `kb_root`, `probe`, `filters` | `depth=quick`；`top_k` 3/5；`snippet` 300/400 |
| `kb_rag` | `query`, `depth`, `top_k`, `rerank`, `related`, `strict`, `kb_root`, `probe`, `cache`, `filters`, `answer`, 证据选项 | `depth=quick`；`top_k` 2/3；`answer` 生成 HTML |
| `kb_verify` | `claims[]`, `top_k`, `kb_root` | 最多 10 条断言；扫描上限 300 块 |
| `kb_figures` | `doc`, `path`, `page`, `label`, `all`, `limit`, `force`, `budget_s`, `kb_root` | `doc` 可逗号多篇；`page` 支持 `3` / `3-5` / `3–5` / `3~5` / `3..5` |
| `kb_scope` | `scope`, `strict`, `diligence`, `save` | 会话级；`save` 写工作区默认；**depth 不是会话设置**（每次调用传） |
| `kb_stats` | `kb_root` | 文档/分块/向量/模型/陈旧/图 |
| `kb_dedup` | `kb_root` | 保留最早 id |
| `kb_clear` | `kb_root`, `confirm` | 必须 `confirm: true` |
| `kb_fetch` | `identifiers[]`, `target_dir`, `ingest`, `retry_skipped`, `budget_s` | 先 Node，再真浏览器，再 Python 兜底 |
| `kb_web` | `query`, `limit`, `sources`, `year_min`, `open_access_only`, `format` | Crossref/OpenAlex/arXiv 关键词匹配；只找不下载，拿到 DOI 后 `kb_fetch` |

证据选项（`kb_search` / `kb_rag`）：`context`（上下文句数，默认 1，deep 2）、`paragraph`（整段，默认关）、`neighbors`（相邻块，默认关）、`related_k`（关联文献数，默认 5）。

`kb_web` 响应：`ok`（调用是否执行；空 query 等参数错才 false）、`web_ok`（是否拿到网络结果；离线/全源失败为 false）、`results[]`（title/authors/year/venue/doi/url/abstract/source/oa_pdf/citations）、`errors[{source,error}]`、`search_urls`（scholar/pubmed/arxiv/crossref/openalex）、`sources`、`ms`。部分源失败仍是 `web_ok:true`；离线/全失败是 `ok:true + web_ok:false`，不抛错。

---

## 5. 检索

### 5.1 召回

- **BM25**：`k1=1.2`、`b=0.75`；CJK 用 bigram 切分；`df` 用子串匹配；`weight`（章节权重）乘进分数。
- **向量**：bge-small-zh-v1.5，512 维，归一化后内积；FAISS `IndexFlatIP`（精确检索，非 HNSW）。
- **融合**：RRF，`k=60`；两路排名倒数相加。
- **预过滤**：`filters` 支持 `authors` / `title` / `journal` / `kind` / `year` / `section`，以及 `doc_id`（单篇）与 `path_prefix`（目录/文件绝对路径前缀，1.8.0）；年份可写 `>=2020`；作者分词 AND；连字符/下划线/空格/大小写归一。

### 5.2 精排与判定

| 参数 | 默认 | 含义 |
|---|---|---|
| `KB_RERANK_POOL` | 50 | 精排候选池下限（`max(50, top_k*5)`） |
| `KB_RERANK_CHARS` | 1800 | 每条候选喂给 CrossEncoder 的字符数 |
| `KB_MIN_RERANK` | 0.10 | 相关性地板（低于视为库内无相关资料） |
| `KB_MIN_RERANK_WEAK` | 0.35 | 弱相关 |
| `KB_MIN_RERANK_HIGH` | 0.65 | 高度相关 |
| `KB_BEST_DOC_FLOOR` | 0.85 | “最佳文档”信号阈值 |
| `KB_RELEVANCE_MIN_CHUNKS` | 2 | 判定“主题相关”所需最少块数 |
| `KB_RELEVANCE_RULE` | 1 | 相关性地板规则开关 |

- `quick`：不精排、不引文链、不带关联文献；`deep`：精排 + 引文链 + 关联文献（约 +1.9 s）。
- `top_k`：`kb_search` quick 3 / deep 5；`kb_rag` quick 2 / deep 3；上限 10。
- `snippet`：`kb_search` 300/400；`kb_rag` 400/600。
- `context_sents`：默认 1，deep/detail 2，上限 5。
- 精排模型不可用时**只关本次精排**，降级为 RRF，不报错。
- 库内向量模型与当前模型不一致时，**显式报错**，不静默退化。

### 5.3 证据字段

| 字段 | 含义 |
|---|---|
| `quote` | 逐字整句（默认上限 1200 字符） |
| `context` | 包含 `quote` 的连续原文窗口 |
| `flags` | `[数值]` / `[推断性措辞]` / `[邻近句推断]` |
| `paragraph` / `neighbors` | 命中块整段 / 相邻块（按需，默认关） |
| `locator` | `标题 · 年份 · §章节 · seq=N` |
| `page` / `section` | PDF 物理页码（1 基）/ 章节 |
| `figures[]` | 页码、图号、图注、相对路径、`md` 行 |
| `reference_block` | 现成的 `## 参考文献` + 一行式 `[n]` 条目（`作者. 题目. 刊名, 年份. DOI: …`），条间空一行，不含原句上下文 |
| `verdict` / `closest` | 相关性判定 / 最接近的库内结果 |
| `source_note` | 本次实际扫描规模与时耗（模型最后一行照抄） |

---

## 6. 切块与元数据

- 章节感知：`Abstract ×1.5`、`Methods ×1.2`、正文 `1.0`、`References 0.0`（References 保留入库供引文链，检索时排除）。
- 兜底切块：`low=300` / `high=800` 字符；标题/图注/引文链会打断并还原章节。
- 单块正文 >1200 字符会走段落救援；`RESCUE_MIN_CHARS=800` 保证“整篇不可检索”为 0。
- 页码范围：段落归属其起始页；TXT/MD/DOCX 无页。
- 元数据来源：PDF 首页最大字号标题、XMP、DOI 正则、Zotero 字段；空值不覆盖已有非空值。
- Nature 系上标引用：按字号≈正文 70% + 基线抬高识别，`graphene1,2` → `graphene[1,2]`。
- 引文关联：DOI → 归一标题 → 第一作者+年份；库内命中标 `[in-library]`。

---

## 7. 插图

| 参数 | 默认 | 含义 |
|---|---|---|
| `KB_FIGURES_INGEST` | 1 | 入库时抽图；0 关闭，事后再补 |
| `KB_FIG_DPI` | 150 | 裁切渲染 DPI |
| `KB_FIG_MAX_PX` | 1400 | 长边上限，超过缩放 |
| `KB_FIG_PER_PAGE` | 4 | 每页最多保留 |
| `KB_FIG_PER_DOC` | 60 | 每篇最多保留 |
| `KB_FIG_BUDGET_S` | 90 | 单篇时间预算；超时标 `truncated`，已抽到的保留 |
| `KB_FIG_LIMIT` | 2 | 每条证据最多挂几张 |
| `KB_FIG_PNG_MAX` | 260000 | PNG 超过转 JPEG |
| `KB_FIG_JPEG_Q` | 86 | JPEG 质量 |
| `KB_FIG_CAPTION_GAP` | 26 | 图注续收行距阈值（pt） |
| `KB_FIG_CAPTION_EXT` | 220 | 图注最多向下收多长（pt） |

- 候选：内嵌位图（≥90×60 pt）+ 矢量聚类（≥100×80 pt）；面积 >85% 页面的整页扫描丢弃；无图注且 <8% 页面的丢弃；无图注矢量聚类丢弃。
- 落盘：`<kb_root>/figures/<doc_id>/p012-f1.png`；表里存**相对库根**路径，库搬家不失效。
- 搜索只读 `figures` 表，不在检索路径上抽图；`kb_figures` 补图，`force=true` 重抽（坏 PDF 保留旧索引）。

---

## 8. 数据结构

```sql
docs(id, path UNIQUE, title, authors, year, journal, doi,
     kind, sha256, size, mtime, chunk_count, indexed_at,
     zotero_key, indexed_with)
chunks(id, doc_id → docs.id, section, weight, seq, text,
       para_start, para_end, page_start, page_end)
vecs(chunk_id → chunks.id, vec BLOB)
cache(key, payload, created)
figures(id, doc_id → docs.id, page, idx, path, w, h, bytes,
        label, caption, created)
meta(key, value)          -- schema_version / parser rev / embed dim / state
```

文件侧车：

```text
<kb_root>/
├─ kb.sqlite
├─ figures/<doc_id>/pNNN-fN.png|jpg
├─ answers/<date>_<slug>-<hash8>.html + index.html + index.json
├─ .kb-jobs/<id>.job.json / .progress.json / .result.json / live-*.progress.json
├─ .kb-rag/state.json          # 工作区默认值（scope/depth/strict/format）
└─ downloads/manifest.json     # kb_fetch 落盘索引（v2 布局）
```

`clear` 清 docs/chunks/vecs/cache/figures 与图文件；`dedup` 删重复文档的图行与目录。

---

## 9. 环境变量

### 9.1 模型与设备

| 变量 | 默认 | 说明 |
|---|---|---|
| `KB_EMBED_MODEL` | `BAAI/bge-small-zh-v1.5` | 嵌入模型 |
| `KB_RERANK_MODEL` | `BAAI/bge-reranker-base` | 精排模型 |
| `KB_DEVICE` | `auto` | `auto` / `cpu` / `cuda` / `cuda:1` / `mps` |
| `KB_GPU_PROBE` | 1 | 0 跳过设备探测 |
| `KB_EMBED_BATCH` | GPU 128 / CPU 32 | 嵌入批大小 |
| `KB_RERANK_BATCH` | GPU 64 / CPU 16 | 精排批大小 |
| `KB_EMBED_MAX_SEQ` | 512 | 嵌入最大 token；防长上下文拖慢 |
| `KB_MODEL_RETRY_SECS` | 120 | 模型加载失败后多久重试；0=每次，负=不重试 |

### 9.2 下载与网络

| 变量 | 默认 | 说明 |
|---|---|---|
| `HF_ENDPOINT` | 无 | 如 `https://hf-mirror.com` |
| `KB_HF_MIRROR` | `https://hf-mirror.com` | 镜像地址 |
| `KB_HF_MIRROR_FIRST` | 空 | 1=镜像优先 |
| `KB_HF_PROBE` | 1 | 0=不做直连探针 |
| `KB_HF_PROBE_TIMEOUT` | 3.0 | 探针总时长上限 |
| `HF_HUB_DOWNLOAD_TIMEOUT` | 600 | hub 下载超时 |
| `KB_MODEL_TOTAL_TIMEOUT` | 6.0 | 文件清单请求上限 |
| `KB_MODEL_PROGRESS_STALE_S` | 120 | 进度帧多久算 stale |

### 9.3 检索与缓存

| 变量 | 默认 | 说明 |
|---|---|---|
| `KB_MIN_RERANK` / `_WEAK` / `_HIGH` | 0.10 / 0.35 / 0.65 | 相关性地板 |
| `KB_BEST_DOC_FLOOR` | 0.85 | 最佳文档信号 |
| `KB_RELEVANCE_MIN_CHUNKS` | 2 | 主题相关最少块 |
| `KB_RERANK_POOL` / `_CHARS` | 50 / 1800 | 精排池/字符 |
| `KB_MEM_CACHE_MAX` | 256 | 进程内查询缓存条数 |
| `KB_QUERY_CACHE_MAX` | 3000 | 磁盘缓存上限 |
| `KB_CORPUS_CACHE` / `_MAX` / `_ENTRIES` | 1 / 60000 / 2 | 语料缓存 |
| `KB_SCAN_WARN_CHUNKS` | 100000 | 扫描告警阈值 |
| `KB_QUOTE_MAX` / `KB_PARAGRAPH_MAX` | 1200 / 2000 | 证据字段上限 |
| `KB_NEIGHBOR_MAX` / `KB_NUM_NEIGHBOR_MAX` | 600 / 240 | 相邻块/数值邻域上限 |
| `KB_CONFLICT_MAX` / `_MIN_REL` | 5 / 0.05 | 数值分歧上限/最低相关 |
| `KB_VERIFY_MAX_CLAIMS` / `_SCAN_LIMIT` | 10 / 300 | verify 上限 |

### 9.4 入库、预算与任务

| 变量 | 默认 | 说明 |
|---|---|---|
| `KB_ASYNC_THRESHOLD` | 25 | 超过则转后台 |
| `KB_BATCH_BUDGET_S` | 0 | 批量总墙钟；0=不限 |
| `KB_SQLITE_WAL` | 0 | 1=WAL |
| `KB_SQLITE_TIMEOUT` | 30 | SQLite 连接 busy_timeout（秒） |
| `KB_RAG_CONFIG` | 平台用户配置目录 | 共享数据根配置指针路径（测试/便携覆盖） |
| `KB_ANSWER_DIR` | `~/.kb-rag/answers` | 答案页目录 |
| `KB_REPO_URL` | 仓库地址 | source_note/答案页用 |

### 9.5 下载兜底

| 变量 | 默认 | 说明 |
|---|---|---|
| `KB_FETCH_BROWSER` | auto | 0/off 关；1/on 强制；auto 有浏览器才开 |
| `KB_BROWSER_PATH` | 空 | 指定 Edge/Chrome |
| `KB_BROWSER_TIMEOUT` | 45 | 单篇浏览器超时（秒） |
| `KB_BROWSER_WAIT_HUMAN` | 0 | 留给人点验证的秒数 |
| `KB_FETCH_BROWSER_ATTEMPTS` | 2 | 浏览器重试轮数 |
| `KB_FETCH_LAYOUT` | v2 | `flat` 回退旧平铺 |
| `KB_FETCH_RETRY_SKIPPED` | 空 | 1=忽略 `.fetch-skips.json` |

### 9.6 关键词网络检索（kb_web）

| 变量 | 默认 | 说明 |
|---|---|---|
| `KB_WEB_OFFLINE` | 空 | 1=关闭网络检索（与 `KB_RAG_OFFLINE` 等价） |
| `KB_WEB_TIMEOUT` | 8 | 每个来源的超时（秒） |
| `KB_WEB_EMAIL` | `UNPAYWALL_EMAIL` | OpenAlex polite pool 联系邮箱 |
| `KB_WEB_CACHE_TTL` | 300 | 进程内结果缓存 TTL（秒）；0=关闭 |
| `KB_WEB_CACHE_MAX` | 64 | 缓存条数上限 |

### 9.7 本地调用日志（1.7.1，默认关闭）

| 变量 | 默认 | 说明 |
|---|---|---|
| `KB_CALL_LOG` | 关闭 | 仅精确值 `1` 开启；在进程启动时读取（工作区 `.kb-rag/engine.env` 不能开启或重定向） |
| `KB_CALL_LOG_DIR` | 平台用户级目录 | 日志根目录；只接受本地绝对路径，日志写入 `<目录>/v1/` |

- **采集点**：引擎顶层命令分发（`serve` / 一次性 `main` / `models_download`），DSH、MCP、CLI 共用。来源由内部参数 `--kb-origin=dsh|mcp` 标记，缺省为 CLI（`c`）。
- **记录格式**：无表头 ASCII CSV，一行一条：`完成时间(Unix 秒),来源(d/m/c),命令,状态(0 成功/1 业务失败/2 异常),耗时(毫秒)`。典型约 25 B，最长现有命令约 40 B。
- **容量**：每文件 64 KiB，保留 1 个 `.1.csv`；最多 16 组（约 2 MiB 正文）。按工作区与库根的匿名摘要分组（`blake2s` 密钥摘要，原始路径不落盘）。
- **隐私**：只写字段白名单；不记录查询文本、工具参数、文档/路径、ID、错误详情或堆栈。默认关闭；日志目录不可用、锁竞争或写入失败时静默跳过，不影响业务结果。
- **默认目录**：Windows `%LOCALAPPDATA%\kb-rag\calls\v1\`；macOS `~/Library/Logs/kb-rag/calls/v1/`；Linux `${XDG_STATE_HOME:-~/.local/state}/kb-rag/calls/v1/`。
- **计数口径**：记录的是顶层引擎命令，一次宿主工具调用可能触发多条引擎命令（例如 `kb_rag` 的检索探针）；纯宿主动作（例如 `kb_scope`）不产生日志。

> 工作区还可用 `.kb-rag/engine.env`（KEY=VALUE，一行一个）给单个库设默认；显式环境变量优先。

---

## 10. 输出格式与答案页

- **引用**：正文上标 `¹ ² ³`；引用块头 `[n]`；文末 `## 参考文献` 条目 `[n]`；编号 = evidence 的 1 基下标；第二次调用接着上一次最大号。
- **参考文献条目**：一条一行、条目之间空一行 —— `**[n]** 作者. 题目. *刊名*, 年份. DOI: [10.xxxx/…](https://doi.org/…)`。刊名斜体（西文；中文刊名与「arXiv 预印本」不斜体），**年份不加粗** —— 粗体只留给 `[n]`。原句与 §章节出处只出现在正文引用块里，参考文献不再重复（旧三行卡片的 `↳ 上下文` 行已删除）。
- **参考文献缺项**：缺哪样在行尾标哪样 `〔作者未记录〕` / `〔期刊未记录〕` / `〔年份未记录〕`，`flags` 含推断时行尾再补 `〔原文推断表述〕`。arXiv 预印本的刊名槽位写「arXiv 预印本」、DOI 显示成 `[arXiv:2603.28175](https://arxiv.org/abs/2603.28175)`；书 / 章节的刊名槽位写出版社（`*Springer*, 2016.`；没有出版社时写「图书」/「图书章节」）。HTML 答案页的【参考文献】目前是另一套版式（题目 + 斜体刊名 + 加粗年份 + 作者 + 上下文，数值高亮），与 markdown 的 `reference_block` 不是同一份。
- **答案页**：10 个模板 `instant / review / method / compare / numeric / timeline / concept / dispute / derivation / qa`；`stage:"instant"` 是 `instant` + 300 字符预算 + 强制 quick 的快捷方式；`layout:"doc"` 长文式。
- **文件**：`answers/<date>_<slug>-<hash8>.html`，同内容同日重渲染覆盖同一文件；`index.html` 保留最近 200 篇。
- **成本**：`reference_block` 的长度只跟证据条数与字段长度走 —— 一条一行、条间空一行，行数 = 2 × 条数（`## 参考文献` 一行 + 每条一行 + 条间空行；工具结果里另算证据段的行数）；字符数随作者 / 题目 / 刊名字数变化。换了版式后**尚未重测**，旧三行卡片结构下 quick 1 611 字符 / 13 行（占工具结果 14%）、deep 1 760 / 13（8%）那组数字已作废 `[待实测]`。
- **HTML 渲染**：2–4 ms/页（样本集），检索单独计时。

---

## 11. 安装器

### 11.1 参数（`scripts/install.ps1` / `install.sh`）

| 参数 | 作用 |
|---|---|
| `-Profile <name>` | DSH profile；默认自动检测 |
| `-Mirror <url>` | pip 镜像 |
| `-Models` / `-NoModels` | 预下载 / 跳过（交互模式）；`-Unattended` 下模型 MUST，`-NoModels` 被忽略 |
| `-WithPaper` | 额外装 kb-paper 论文流水线**可选**依赖：`PyYAML>=6.0` + `python-docx>=1.1`（+ 传递依赖 `lxml`，约 4.3 MB 下载 / 11.7 MB 装完）。默认不装；装不上只警告，**不影响 `Ok` 与退出码** |
| `-WithDocx` | `-WithPaper` 的旧别名（1.7 及以前只声明、未实现） |
| `-DryRun` | 只打印计划，零写入 |
| `-SkipPip` / `-SkipNode` / `-SkipDsh` | 跳过对应步骤 |
| `-Yes` | 只表示不提问 |
| `-Unattended` | 不提问 + 可选步骤跳过并记录 + 写 summary；模型必须 ready |
| `-Venv` / `-NoVenv` / `-VenvDir <dir>` | venv 开关/位置（默认 `<DSH_HOME>/kb-rag/venv`） |
| `-Requirements <path>` | 自定义依赖清单 |
| `-Python <exe>` | 指定基础解释器 |

可选清单是仓库根 / npm 包内的 `requirements-paper.txt`（`PyYAML>=6.0` + `python-docx>=1.1`）；
对应入口：`install.cmd -WithPaper`、`scripts/install.sh --with-paper`、
`npx dsh-kb-rag-install --with-paper`、`npx dsh-kb-rag install --agent <id> --with-paper`。
复检按 **import 名**（`yaml` / `docx`）判定；论文依赖失败不会把「Python 依赖」这一步判红。

### 11.2 账本与退出码

```text
<DSH_HOME>\kb-rag\logs\install-<yyyyMMdd-HHmmss>.log
<DSH_HOME>\kb-rag\logs\install-summary.json
  { steps:[{name,tier,status,detail,ms}], skipped:[], failed:[],
    models_ready:bool, models:{attempts,roles,error}, duration_s }
```

| 档 | 失败/超时 | 退出码 |
|---|---|---|
| MUST（模型） | 直连→镜像→直连重试；未 ready | 1 |
| CORE（venv/依赖/插件） | 重试一次，继续做完 | 1 |
| SKIP（冒烟/Node/Codex CLI/doctor） | 记录后跳过 | 0 |

### 11.3 解释器解析顺序

`KB_PYTHON` → `<DSH_HOME>/kb-rag/python.txt` 首行 → `<DSH_HOME>/kb-rag/venv/Scripts/python.exe`（POSIX `bin/python`）→ `which python` → 裸 `python`。
只有 `env` / `python.txt` / `venv` 三种来源会缓存；`which`/`bare` 每次重新解析（安装器补写 `python.txt` 后下一次 spawn 即生效）。

---

## 12. 实测性能

> 机器：Windows 11 x64，31.8 GB RAM，CPU 推理（除非注明）；数字随库规模/硬件变化。

| 指标 | 结果 |
|---|---|
| 查询延迟（warm） | quick 0.33–0.38 s；deep 1.4–1.9 s（中位 1.6 s） |
| 冷启动首问 | 最高 8.9 s（模型加载） |
| 入库吞吐 | 242 个 PDF/DOCX（1.8 GB）85.9 s，约 355 ms/篇 |
| 增量重跑 | 同目录 2.17 s（约 40×） |
| 全量重灌（GPU） | 316 PDF / 23.5k 块 / 20.1k 向量 / 219 s |
| 嵌入吞吐 | GPU 164 块/s vs CPU 37 块/s（约 4.4×） |
| 查询缓存 | 8 并发 2.45 → 9.68 QPS；p95 7.58 → 0.99 s |
| HTML 渲染 | 2–4 ms/页 |
| 首次模型下载 | 107.7 s / 1,232,404,677 B（镜像通道） |
| 关键词网络检索 | 3 条跨源结果 / 5.5 s（真网 Crossref+arXiv） |
| 隔离 venv | 7.9 s 建环境；446 s 装依赖（`--no-cache-dir`） |
| 测试 | 35 suite / 1254 断言 / ~180 s（快速档；`--all` 38 suite / 1264 断言） |

---

## 13. 测试矩阵

| 组 | 套件 |
|---|---|
| 静态/契约 | `static`, `first_install`, `unattended`, `smoke` |
| 引擎 | `engine_loop`, `functional`, `search`, `models`, `quote`, `cite_block`, `answer_safety`, `engine_audit`, `call_log` |
| 检索算法 | `chunking`, `bm25`, `gpu` |
| 交付面 | `mcp`, `render`, `plugin_harness`, `host_half`, `client_half`, `guidance`, `python_resolve`, `progress_job`, `setup_job` |
| 网络检索 | `web` |
| slow（`--all`） | `refs_real`, `cites_real`, `fetch` |

保底：跑前跑后 worktree 快照（tracked + 未忽略未跟踪）、真实库指纹、npm 包生成物同步、提示镜像 `--check`。

---

## 14. 已知限制

- 扫描件（无文字层）不入库；不做 OCR。
- 页码锚点仅 PDF；TXT/MD/DOCX 只有章节级定位。
- 引文关联需要重灌（上标识别与 References 切分发生在解析期）。
- 元数据取决于 PDF；缺失时用首页判断，Zotero 字段优先。
- 图注离图 >26 pt 认不到；无文字层扫描页抽不到图；整页扫描（>85%）按设计丢弃。
- 双栏 PDF 的文字层交错会破坏句子边界；`quote` 仍逐字，但推断标记可能漏。
- `conflicts` 按单位 + 共用词聚类，同单位不同物理量可能误并。
- 关键字匹配在内存；几十万块以上需要 FAISS HNSW / SQLite FTS5。
- 批量预算只在条目之间检查，单条内部无硬超时（模型下载无总超时，可断点续传）。
- `kb_web` 走公开 API（Crossref / OpenAlex / arXiv），无 API key；受各源限流影响，部分来源失败只记 `errors`，不影响其它源；`open_access_only` 会丢掉没有 OA 标志的纯 Crossref 命中。
- `kb_fetch` 遇到出版商登录墙会失败并给出手动路径，不绕过付费墙。

---

## 15. 故障排查入口

- 安装/依赖/模型：`docs/INSTALL.md`、`docs/TROUBLESHOOTING.md`
- MCP/适配器：`mcp-server/README.md`、`docs/CODEX.md`、`docs/AGENTS.md`
- 库结构/迁移：`docs/MIGRATION.md`、`docs/UPGRADE-1.7.0.md`
- 输出/引用：`docs/OUTPUT-FORMAT.md`
- 代码结构：`docs/ARCHITECTURE.md`
- 已知缺口：`docs/BACKLOG.md`
