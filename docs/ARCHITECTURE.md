# kb-rag 1.7.2 · 项目框架与代码图

> 一句话：**一套 Python 引擎 + 三种交付面（DSH 插件 / MCP server / 各宿主适配器）+ 一个 SQLite 库 + 两个本地模型**。
> 所有检索、嵌入、精排都在本机完成；插件层只负责「把工具暴露给模型、把结果渲染给人看」。

---

## 1. 一页逻辑图

```text
┌──────────────────────────────── 宿主 / Hosts ────────────────────────────────┐
│  DSH Desktop (GUI)          Codex CLI          Claude Code                   │
│  ─ static 插件（npm 包）     ─ 插件 + MCP        ─ 插件 + MCP                │
│  ─ dynamic 插件（粘贴代码）                                                   │
└──────────┬───────────────────────┬───────────────────┬───────────────────────┘
           │ defineTool / 客户端插槽 │ stdio MCP         │ stdio MCP
┌──────────▼───────────────┐  ┌────▼───────────────────▼────────────────────────┐
│ DSH 两半（同一实现两份）   │  │ agents/ 适配层                                  │
│  host.js   工具/命令/任务  │  │ detect → deps → smoke → materialize → install   │
│  client.js 卡片/进度/字体  │  │ codex / claude-code / 纯 MCP                    │
│  npm-package/lib/* 静态版  │  └────┬────────────────────────────────────────────┘
└──────────┬───────────────┘       │
           │ subprocess JSONL       │ stdio JSON-RPC
┌──────────▼───────────────────────▼────────────────────────────────────────────┐
│                         mcp-server/server.py                                  │
│  13 个业务 kb_* 工具 + kb_mcp_status（注册 14）；availability 按依赖隔离；                     │
│  render_terminal / render_app；engine_client 常驻一个 serve 子进程              │
└───────────────────────────────────┬───────────────────────────────────────────┘
                                    │ JSONL（stdin/stdout）
┌───────────────────────────────────▼───────────────────────────────────────────┐
│                              kb_engine.py                                     │
│ ┌──────────────┬───────────────────┬────────────────────┬───────────────────┐ │
│ │ 解析 / 切块   │ 检索               │ 生成 / 渲染         │ 维护              │ │
│ │ PyMuPDF      │ BM25 + 向量 → RRF  │ HTML 模板 / 引用块   │ ingest / dedup    │ │
│ │ 元数据抽取    │ 精排 / 引文链       │ 图 / 答案页          │ clear / models    │ │
│ └──────────────┴───────────────────┴────────────────────┴───────────────────┘ │
└──────────┬────────────────────────┬──────────────────────────────┬────────────┘
           │                        │                              │
     .kb/kb.sqlite            HF 模型缓存                    文件侧车
     docs / chunks / vecs     BAAI/bge-small-zh-v1.5         figures/ answers/
     figures / cache / meta   BAAI/bge-reranker-base         downloads/ .kb-jobs/
```

**读图顺序**：宿主 → 交付面（插件 / MCP / 适配器）→ 引擎 → 存储。
宿主永远不直接读 SQLite；所有读写都经过引擎的 JSON 命令。

---

## 2. 三层职责

| 层 | 代码 | 职责 | 不该做的事 |
|---|---|---|---|
| **交付层** | `plugin/`、`npm-package/lib/`、`mcp-server/`、`agents/` | 把 15 个工具（MCP 面 14）暴露给模型；会话状态；渲染卡片 / 终端 / markdown；各宿主安装 | 不解析 PDF、不算 BM25、不读向量 |
| **引擎层** | `kb_engine.py` | 解析、切块、元数据、嵌入、检索、精排、引文链、图、HTML、入库/维护 | 不关心宿主是谁，不依赖 DSH API |
| **存储层** | `.kb/kb.sqlite` + 文件侧车 + HF 缓存 | 单一事实源；库目录可整体搬家 | —— |

**一条硬边界**：`kb_engine.py` 只在仓库根维护一份真源；`npm-package/kb_engine.py` 是 prepack/测试前置生成的副本（ignored），
生成后与真源**逐字节一致**（`s_static` 会校验）。
插件不内联检索逻辑，MCP 也不另写一套；三种交付面共用同一个引擎。

---

## 3. 代码地图

```text
kb-rag/
├─ kb_engine.py                     ★ 核心引擎（单文件，CLI + serve + 后台 job）
│   ├─ SCHEMA / migrate             # docs/chunks/vecs/figures/cache/meta
│   ├─ read/parse/extract_meta      # PyMuPDF 解析、首页元数据、References 判定
│   ├─ chunk_*                      # 章节感知切块、权重、页码、seq
│   ├─ BM25 + vector + RRF          # 检索召回；quick 不精排，deep 精排+引文链
│   ├─ cmd_*                        # ingest/ingest_async/status/search/rag/verify/
│   │                               # figures/stats/zotero/dedup/clear/fetch/reload/
│   │                               # state/models/models_download/answer/serve/run_job
│   ├─ figures                      # 位图/矢量抽取、裁切、落盘、图注
│   └─ 答案页模板                   # review/compare/method/... + reference_block
│
├─ plugin/                          ★ DSH **dynamic** 插件（函数体，粘贴式部署）
│   ├─ host.js                      # 15 工具、/kb 命令、会话状态、jobs、进度桥、fs
│   └─ client.js                    # 工具卡片、进度条、失败态、固定蓝引用块卡片（无开关）
│
├─ npm-package/                     ★ 发布的 dsh-kb-rag@1.7.2（static 插件）
│   ├─ lib/index.js                 # 静态宿主半边（与 plugin/host.js 同构）
│   ├─ lib/client.js                # 静态客户端半边
│   ├─ lib/guidance.js              # 提示层规则源（description/result/session）
│   ├─ kb_engine.py                 # 生成物：prepack 从仓库根引擎复制
│   ├─ mcp-server/ agents/ scripts/ # prepack 同步的生成物
│   └─ package.json                 # dsh.bundle + dsh.client
│
├─ mcp-server/                      ★ MCP 交付面
│   ├─ server.py                    # FastMCP：13 个业务工具 + kb_mcp_status（注册 14）
│   ├─ engine_client.py             # 常驻 serve 子进程 + JSONL 协议 + 超时重启
│   ├─ availability.py              # 缺依赖时隔离工具（并说明原因）
│   ├─ render_terminal.py           # TUI 卡片（框线/宽度/降级）
│   └─ render_app.py                # MCP App 答案卡（ui://kb-rag/answer.html）
│
├─ agents/                          ★ 各宿主适配层
│   ├─ install.mjs                  # detect → deps → smoke → materialize → install
│   ├─ codex/ claude-code/           # 清单 + skill + marketplace/.mcp.json
│   ├─ lib/adapter.mjs              # adapter.json 的能力声明 → 执行计划
│   ├─ lib/materialize.mjs          # 把模板物化成自包含插件目录
│   ├─ lib/hostcli.mjs              # codex/claude/dsh 的 CLI 探测与调用
│   └─ lib/mcpsmoke.mjs             # 真起一次 stdio，断言 14 个工具
│
├─ scripts/                         ★ 安装器（两条链共用一套共享层）
│   ├─ install.ps1                  # DSH 一键（含 -Unattended / venv / 模型 MUST）
│   ├─ lib/kbrag-common.ps1         # Python 解析 / venv / pip / python.txt / 探针 / 账本
│   ├─ install-codex.ps1            # Codex 一键（六步链）
│   ├─ install.sh                   # macOS/Linux
│   └─ mcp_smoke.py                 # 纯标准库 MCP stdio 冒烟
│
├─ tests/                           ★ 质量门
│   ├─ run.py / framework.py / guards.py
│   └─ suites/                      # 35 套（--all 含 3 个 slow）：static/engine/functional/mcp/host/client/web/
│                                   # guidance/unattended/first_install/... + slow
├─ tools/                           # 开发辅助（DOI 下载、引用、图、样张、品牌图）
└─ docs/                            # INSTALL / CODEX / DESIGN / OUTPUT-FORMAT / ...
```

---

## 4. 四个主流程

### 4.1 安装（只有 DSH 也能装）

```text
install.cmd / npx dsh-kb-rag-install / 懒人提示词
   │
   ├─ 定位 DSH 安装目录（注册表 / 运行中进程 / 常见路径）
   ├─ 定位 Python：KB_PYTHON → PATH → DSH 自带 runtime
   ├─ 建 venv：<DSH_HOME>\kb-rag\venv（旧 %LOCALAPPDATA%\kb-rag\python 可复用）
   ├─ pip 装依赖（失败换镜像）→ 写 <DSH_HOME>\kb-rag\python.txt
   ├─ 插件安装：0.3.x 桌面 → 设置 → 插件 → 添加插件；0.2.x CLI → dsh plugin --profile desktop add dsh-kb-rag@1.7.2
   └─ 预下载模型（embed + rerank）→ 校验 ready
          │
          ├─ MUST（模型）：不许跳；直连→镜像→直连；失败 exit 1
          ├─ CORE（依赖/插件）：重试一次；仍失败 exit 1
          └─ SKIP（冒烟/Node/Codex CLI/doctor）：记录后跳过，不影响退出码
```

运行期插件解析解释器的顺序：`KB_PYTHON` → `python.txt` → `<DSH_HOME>/kb-rag/venv` → `which python` → 裸 `python`。
`which`/`bare` 不缓存，所以安装器补写 `python.txt` 后下一次起子进程就生效。

### 4.2 入库（可断点、可跳过、可后台）

```text
paths ──► 扫描扩展名 ──► sha256 ──► 与 docs 比对
                                    ├─ 新文件   → 解析 → 切块 → 嵌入 → figures → INSERT
                                    ├─ 内容变了 → 重解析/重切块/重嵌入 → UPDATE
                                    ├─ 内容没变 → skipped（顺带补缺失的 figures）
                                    └─ 同内容别处 → duplicate（复用 doc_id）
          │
          ├─ 逐文件 commit（部分成功是合法语义）
          ├─ 单条异常：记 path + error + ms，继续
          ├─ 总量 > 阈值（默认 25）→ ingest_async：fork run_job，写 .kb-jobs/
          ├─ budget_s 超预算 → 剩余条目标 skipped/reason=budget（断点，不回滚）
          └─ 进度：live_progress_path（同步+异步都写）+ 卡片进度条
```

### 4.3 检索 / 回答

```text
问题
  │  kb_search / kb_rag（宿主工具）
  ▼
宿主状态：scope（kb/both/web）· depth（quick/deep）· strict · format
  │
  ▼
引擎：query 归一 → BM25（关键词）+ 向量（faiss）→ RRF 融合
  ├─ quick：直接取 Top-K（亚秒级）
  └─ deep ：CrossEncoder 精排 + 引文链 + 关联文献（+~1.9s）
  │
  ▼
evidence：quote（逐字句）/ context（连续窗口）/ flags（数值/推断）
          page · section · DOI · figures · conflicts
  │
  ├─ 库内无命中 / 弱相关 且 scope ∈ {both, web}
  │    └─ kb_web(query) → Crossref / OpenAlex / arXiv 匹配 → DOI
  │         → kb_fetch({identifiers:[doi], ingest:true}) 补库后重查
  ├─ reference_block：## 参考文献 + 一行式 [n] 条目（作者. 题目. 刊名, 年份. DOI）
  └─ answer（可选）：模板渲染自包含 HTML（review/compare/method/...）
  │
  ▼
渲染：DSH 卡片 / MCP markdown|terminal|json / 答案页
  │
  ▼
模型写答案：正文上标 [n] + 文末参考文献（不重排编号）
```

### 4.4 MCP / 各宿主

```text
Codex / Claude Code / 其它 MCP 宿主
   │  stdio JSON-RPC
   ▼
mcp-server/server.py
   │  engine_client（常驻 serve 子进程，JSONL）
   ▼
kb_engine.py
   │
   └─ 工具结果 → render_terminal / render_app / markdown → 宿主
```

- Codex / Claude Code：插件清单 + `.mcp.json` + skill +（Claude 额外 `/kb` 命令）。
- 纯 MCP 宿主：`agents/print-mcp-config.mjs` 打印可粘贴配置。

---

## 5. 数据模型

**共享数据根（1.7.2 起）**：DSH / MCP / CLI 默认读同一份 `%LOCALAPPDATA%\kb-rag\config.json`（POSIX `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`；`KB_RAG_CONFIG` 可覆盖），库根为 `<data_root>/kb`，模型缓存为 `<data_root>/models/huggingface/hub`。解析优先级：单次 `kb_root` > `KB_RAG_ROOT` > config.kb_root > `<data_root>/kb`；旧工作区 `.kb` 与 `~/.kb-rag` 不自动扫描。引擎命令 `root show|init|ensure|set` 管理指针；`connect()` 默认带 30 s SQLite busy timeout（`KB_SQLITE_TIMEOUT`）。

```text
docs (1) ──< chunks (1) ── vecs (1:1)
  │
  └──< figures

cache(key, payload, created)      # 查询缓存（进程内 LRU 为主，disk 可选）
meta(key, value)                  # schema_version / parser rev / embed dim / state
```

| 表 | 关键列 | 用途 |
|---|---|---|
| `docs` | path, title, authors, year, journal, doi, sha256, chunk_count, indexed_with | 一篇文献一行；sha256 做增量/去重 |
| `chunks` | doc_id, section, weight, seq, text, para/page start/end | 章节感知分块；页码用于引用与图匹配 |
| `vecs` | chunk_id, vec(BLOB) | 向量；缺向量会在检索时降级并报告 |
| `figures` | doc_id, page, idx, path(相对库根), label, caption | 真实插图；库搬家不失效 |
| `cache` | key, payload | 可选磁盘查询缓存 |
| `meta` | key, value | 版本/模型维度/工作区默认值 |

**文件侧车**：`<kb_root>/figures/`（裁出的图，含 `<doc_id>/.state.json` 抽图续抽状态）、`<kb_root>/downloads/`（PDF 落盘与 manifest，1.7.2 起默认）、`<库根>/../.kb-rag/state.json`（会话默认值）、`<kb_root>/.kb-jobs/`（异步任务）；`answers/` 仍由 `KB_ANSWER_DIR`（默认 `~/.kb-rag/answers`）管理。

**可选本地调用日志**（`KB_CALL_LOG=1`）：位于用户级目录，不在库内、不写 SQLite；记录顶层引擎命令的时间/来源/命令/状态/耗时，按工作区与库根匿名分组，单文件 64 KiB、保留 1 个 `.1.csv`。见 [TECHNICAL.md](TECHNICAL.md) §9.7。

---

## 6. 15 个工具 → 引擎命令

| 工具 | 引擎命令 / 层 | 说明 |
|---|---|---|
| `kb_ingest` | `ingest` / `ingest_async` | 入库；`metadata_only` / `rebuild` / `budget_s` |
| `kb_status` | `status` | 异步任务轮询（running → totals） |
| `kb_zotero` | `zotero` | Zotero 库迁移（逐文件提交） |
| `kb_search` | `search` | 混合检索；quick/deep |
| `kb_rag` | `rag`（+ `answer`） | 证据供模型作答；可选 HTML 答案页 |
| `kb_verify` | `verify` | 断言核对：matched / author_claim / mismatch / not_found |
| `kb_figures` | `figures` | 取/补插图；`all=true` 全库补 |
| `kb_scope` | 宿主状态 + `state` | 范围/深度/严格/格式；持久化到 state.json |
| `kb_stats` | `stats` | 文档/分块/向量/模型/陈旧 |
| `kb_dedup` | `dedup` | 同 sha256 去重 |
| `kb_clear` | `clear` | 清库（需 confirm） |
| `kb_fetch` | `fetch` | DOI/arXiv 下载；Node→浏览器→Python 兜底 |
| `kb_web` | `websearch` | 关键词网络检索（Crossref/OpenAlex/arXiv）；只找不下载 |

MCP 面额外有 `kb_mcp_status`（自检：启用了哪些工具、哪些被隔离、当前库在哪），不占 13 个业务工具名额（DSH 面另有 kb_queue / kb_scope）。

---

## 7. 提示层与渲染面

```text
npm-package/lib/guidance.js   ← 唯一的规则源（描述/结果/会话三个注入点）
        │  node tools/sync-host-guidance.mjs
        ▼
plugin/host.js 的镜像块（逐字一致，s_static / --check 看守）
        │
        ├─ description：并进工具描述（每轮模型都读到）
        ├─ result     ：命中条件时并进工具结果（含 tellUser）
        └─ session    ：每会话一次的开场/引导/模型 MUST 提醒
```

渲染分三面：
- **DSH 客户端** `client.js`：工具卡片、进度条、失败态，以及内置的固定蓝聊天引用块卡片样式（无开关、不读写 localStorage）。
- **MCP 终端** `render_terminal.py`：无 markdown 宿主的框线卡片。
- **答案页** 引擎模板：自包含 HTML（无模型二次调用）。

---

## 8. 测试与质量门

```text
tests/run.py
  ├─ 35 suite / 1254 断言（fast 约 180 s；--all 38 suite / 1264 断言）
  ├─ static：py_compile / node --check / 双引擎同哈希 / 五处版本位 / 隐私路径
  ├─ guards：跑前跑后 worktree 快照（tracked + 未忽略未跟踪）、真实库指纹
  ├─ engine/functional/search/models/...：真引擎、临时库
  ├─ host_half/client_half/guidance/...：两半逐字段一致、渲染分支
  ├─ unattended/first_install：预算/跳过/模型 MUST/安装器契约
  └─ slow（--all）：refs_real / cites_real / fetch（真实库 / 联网）
```

关键不变量：
- `npm-package/` 下的引擎与脚本副本由真源生成且 ignored；生成后与真源逐字节一致。
- 两半（`plugin/*` 与 `npm-package/lib/*`）的 15 工具 schema/描述/呈现器逐字段一致。
- 提示镜像不漂移；版本五处一致；测试不改仓库、不碰真实库。

---

## 9. 关键文件索引

| 想改什么 | 先看 |
|---|---|
| 检索/排序/切块/元数据 | `kb_engine.py`（`_search_core` / `chunk_*` / `extract_meta`） |
| 新增/修改工具 | `npm-package/lib/index.js` + `plugin/host.js`（两半同改），再补 `s_host_half` |
| 提示/纪律/无人值守 | `npm-package/lib/guidance.js` → `node tools/sync-host-guidance.mjs` |
| 卡片/进度/失败态 | `npm-package/lib/client.js` + `plugin/client.js`（两份同构） |
| MCP 工具/渲染 | `mcp-server/server.py` + `engine_client.py` + `render_*.py` |
| Codex / Claude Code | `agents/<id>/adapter.json` + `agents/lib/materialize.mjs` |
| 安装器 | `scripts/install.ps1` + `scripts/lib/kbrag-common.ps1` |
| 测试 | `tests/run.py` + `tests/suites/s_*.py|mjs` |

---

## 10. Mermaid 版（GitHub 可直接渲染）

```mermaid
flowchart TB
  subgraph H[宿主]
    DSH[DSH Desktop]
    CODEX[Codex CLI]
    CLAUDE[Claude Code]
    MCPHOST[任意 MCP 宿主]
  end

  subgraph P[交付层]
    DYN[plugin/host.js + client.js<br/>dynamic 插件]
    STAT[npm-package/lib/*<br/>static 插件]
    AG[agents/ 适配层]
    MCP[mcp-server/server.py]
  end

  subgraph E[引擎层]
    ENG[kb_engine.py<br/>parse · chunk · embed · BM25+vector · rerank · figures · answer]
  end

  subgraph S[存储]
    DB[(.kb/kb.sqlite)]
    HF[(HF 模型缓存)]
    FS[figures/ answers/ downloads/ .kb-jobs/]
  end

  DSH --> DYN
  DSH --> STAT
  CODEX --> AG
  CLAUDE --> AG
  MCPHOST --> AG
  AG --> MCP
  DYN --> ENG
  STAT --> ENG
  MCP --> ENG
  ENG --> DB
  ENG --> HF
  ENG --> FS
```
