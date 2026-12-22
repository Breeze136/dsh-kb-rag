# 技术附录

本附录记录工具面、安装流程、性能实测、设计取舍、输出规范、库结构、限制与文档索引。本附录供查阅，不影响常规使用。

---

## 工具面

| 面 | 用在哪 | 多了什么 |
|---|---|---|
| DSH 插件 | DSH 桌面端 | 15 个工具、`/kb` 命令、工具卡片、入库实时进度、对话内插图；15 份会话技能（13 条规则 + `00-index` + `kb-paper`） |
| MCP server | Codex、Claude Code、任意 MCP 宿主 | 14 个工具（没有 `kb_queue` / `kb_scope`，多一个 `kb_mcp_status`）；终端渲染 |
| 适配器 | Codex / Claude Code | 原生清单、skills、一条命令安装 |

适配器会装原生插件清单、MCP server 和 8 个 skill（路由 + 深度路由 + 下载卸载 + 下载通道 + 人工矫正 +
元数据修复 + 库诊断 + 答案质量），再跑一次 MCP 冒烟（断言 14 个工具）。

引擎是一个 Python 文件 + JSON-lines 协议；仓库与 npm 包里的引擎逐字节一致，DSH 两半的 15 个工具
schema / 描述 / 呈现器逐字段比对。没有第二套检索实现可以漂移。

### 工具表

| 工具 | 作用 |
|---|---|
| `kb_ingest` | 解析、切块、本地嵌入 PDF / 文件夹 / Zotero 导出 |
| `kb_status` | 轮询后台入库任务 |
| `kb_zotero` | 迁移 Zotero 文库（带 PDF 附件；缺文件的跳过） |
| `kb_search` | 混合检索，支持作者 / 年份 / 期刊 / 章节 / 标题过滤 |
| `kb_rag` | 基于文库作答，带编号引用块 |
| `kb_verify` | 核对一句话，四种判定 |
| `kb_figures` | 返回裁好的插图和图注；给老库补图 |
| `kb_library` | 按领域把库摆成目录树 + Excel 索引 + 可搜索目录页 |
| `kb_stats` | 库计数与索引状态 |
| `kb_dedup` | 删除重复文档，保留最早的 id |
| `kb_clear` | 清空文库（需要 `confirm: true`） |
| `kb_fetch` | 按 DOI / arXiv 下载论文（HTTP、出版商、浏览器通道），可顺带入库 |
| `kb_web` | 查 Crossref / OpenAlex / arXiv，找库外文献 |
| `kb_queue` | 后台入库 / 下载队列（仅 DSH） |
| `kb_scope` | 会话级检索范围（仅 DSH） |

MCP 面是同一套去掉 `kb_queue` / `kb_scope`、加上 `kb_mcp_status`（14 个工具）。

---

## 安装细节

**DSH 桌面端（推荐）。** 设置 → 插件 → 添加插件 → 输入 `dsh-kb-rag@1.7.2`（或项目地址）→ 安装 **1.7.2**；会话技能落进 `<DSH_HOME>/skills`
（13 条规则技能、npm 包里的 `00-index`、以及 `kb-paper/` 目录）；重启 DSH；新建会话。完整步骤（依赖、没有系统 Python 的机器、模型镜像）见
[docs/INSTALL.md](INSTALL.md)。

**懒人版。** [docs/INSTALL-PROMPT.md](INSTALL-PROMPT.md) 里的提示词会探测 DSH 运行时、建独立
venv、装插件、下模型、自检，并报告跳过了什么。

**Codex / Claude Code。**

```bash
npx dsh-kb-rag install --agent codex        # 或 claude-code
```

**已经在用 1.6.8？** 卸载旧条目、重启 DSH、装 1.7.2（加性升级）。库结构会自动从 v4 迁到 v6（纯加法），
**不需要重灌**；老库的图用 `kb_figures({all: true})` 补，或下次入库同一批 PDF 时顺带抽。见
[docs/UPGRADE-1.7.0.md](UPGRADE-1.7.0.md)。

安装和批量运行按“能跑完”设计：可选检查失败或卡住就跳过并记录；Python 依赖和插件重试一次；
**模型下载是唯一的 MUST**——直连→镜像重试，绝不许跳。

### 写作流水线

`kb-paper` 写作流水线随插件安装为会话技能（`<DSH_HOME>/skills/kb-paper/`），以 kb-rag 为证据层。
其 Python 依赖——闸门用 `PyYAML>=6.0`、Word 交付用 `python-docx>=1.1`（含传递依赖 `lxml`）——
不在默认安装内（约 4.3 MB 下载 / 11.7 MB 装完）。通过 paper 开关安装：

```bash
npx dsh-kb-rag install --agent codex --with-paper
# 或：install.cmd -WithPaper / scripts/install.sh --with-paper
```

缺 `PyYAML` 时闸门退出 2 并给出安装提示；检索与问答不受影响。

---

## 测试与性能

Windows、CPU 推理、248 篇文献 / 20,760 个分块的实测：

| | |
|---|---|
| `quick` 暖态查询 | **0.33–0.38 秒** |
| `deep` 暖态查询 | **1.4–1.9 秒** |
| 目录未变的增量重跑 | **2.17 秒**（约 40 倍加速） |
| 首次模型下载 | **107.7 秒 / 1.15 GiB**（镜像） |
| 测试 | **35 套 / 1254 条断言 / 约 180 秒**（快速档；`--all` 为 38 套 / 1264 条断言） |

完整表格、设备策略和分阶段数字见 [docs/TECHNICAL.md](TECHNICAL.md#12-实测性能)。
设备故障退 CPU，不中断整批；有可用 CUDA 就用。

---

## 关键设计

### 证据是句子，不是字符窗口

固定字符窗口可能从句中开始、到句中结束，读起来仍然像一句干净的事实陈述。kb-rag 返回整句、连续上下文
和推断标记，把“实测值”“作者推断”“邻句推断”分开——`kb_verify` 能成立，靠的就是这一层。

### 插图是路径，不是字节

一张 150 KB 的图 base64 之后约 20 万字符，等于把一次检索的上下文全烧掉。kb-rag 在入库时裁图，存到
`<库根>/figures/<doc_id>/`，结果里只给相对路径和一行现成的 markdown。客户端按需读盘，模型只贴路径。

### 两段式检索，因为大多数问题很便宜

`quick` 不跑精排和引文链，“这句话在哪篇提过”半秒内返回；`deep` 为跨文献比较多付约 1.9 秒。默认
`quick`，会话默认和单次 `depth` 都能切换。

### 小模型、本地跑、惰性加载

嵌入用 `bge-small-zh-v1.5`（512 维），精排用 `bge-reranker-base`，只在 `deep` 用。引擎是常驻守护进程：
模型只加载一次，崩了会重启；缺精排模型只关掉本次精排。

### 增量按内容，不按时间戳

每个文件用 SHA-256 标识。没变就跳过；同一内容出现在别的目录标 `duplicate` 并复用原 doc_id；内容变了才
重新解析、重新嵌入。加了十篇论文再跑入库，只动这十篇。

### 一套引擎，三种交付面

DSH 插件、MCP server 和各宿主适配器都只是同一套引擎的薄壳，不另写检索。

---

## 输出格式

命中以逐字句（`quote`）返回，外面包着连续上下文（`context`），并标注 `[数值]` / `[推断性措辞]` /
`[邻近句推断]`。模型被要求从证据里抄数字、写正文；参考文献块由引擎生成，模型不重排。

简化示例：

```text
**知识库来源 Top-2**
深度检索（deep） · 精排 BAAI/bge-reranker-base

1. Graphene nucleation on copper: the role of surface treatment
   Author A; Author B · 2024 · Carbon · §Results · p.4
   DOI: 10.5555/12345678
> nucleation is dominated by grain boundaries and surface defects ...

## 参考文献

**[1]** Author A; Author B. Graphene nucleation on copper: the role of surface treatment. *Carbon*, 2024. DOI: [10.5555/12345678](https://doi.org/10.5555/12345678)
```

正文那句会挂上标 `¹`；引用块首和参考文献条目是同一个 `[1]`。元数据在参考文献里，不在正文里——一条一行、
条目之间空一行（markdown 里唯一可靠的换行是空行分段：靠行尾两个空格续行的旧三行结构，模型整段照抄时
尾随空格几乎总被吃掉，三行就并成一堵墙）。原句与 §章节只留在正文引用块。上面的作者、期刊、DOI 是占位
数据，格式是真的。完整规范见 [docs/OUTPUT-FORMAT.md](OUTPUT-FORMAT.md)。

---

## 库结构与升级

- `SCHEMA_VERSION`：v4 → **v6**（v5 新增 `figures` 表；v6 是后续纯加法）。
- `PARSER_REV`：**5**。
- 老库不需要重灌；老库的图用 `kb_figures({all: true})` 补，或下次入库同一批 PDF 时顺带抽。
- 迁移历史：[docs/MIGRATION.md](MIGRATION.md)。

---

## 限制

- **不支持扫描版 PDF。** 没有文字层就没有索引；先做 OCR。
- **页码锚点只适用于 PDF。** TXT/MD/DOCX 只能定位到章节。
- **引用关联需要重新入库。** 上标识别与 References 切分发生在解析期。
- **元数据取决于 PDF。** Zotero 字段优先；缺失时从封面页推断。
- **批量预算只在条目之间检查**，单条内部没有硬超时；模型下载没有总时长上限（可断点续传）。
- **1.7.0 的界面文案是中文**；英文界面在计划中。

更多见 [docs/TECHNICAL.md](TECHNICAL.md#14-已知限制) 与 [docs/BACKLOG.md](BACKLOG.md)。

---

## 目录树命令与环境变量

```bash
python kb_engine.py library '{"kb_root": "<库根>", "target": "<库目录>"}'
```

- **不内置任何领域分类表或关键词**：库根没有 `taxonomy.json` 时不做自动归类，全部文献进
  `00-uncategorized`；分类表是 opt-in 的，领域名、关键词、子领域由用户自己提供；
- 提供了分类表时才按关键词打分（不调模型）：标题 / 期刊 / 正文（标题 ×3、期刊 ×2、正文 ×1），
  低于阈值的进 `00-uncategorized`，绝不硬塞；
- 默认硬链接：同盘不占额外空间，删目录树里的文件不会动原库 PDF；跨盘自动退成复制；
- 库根放自己的 `taxonomy.json` 才会按你的方向自动分类（不提供就不猜）；
- 设一次 `KB_LIBRARY_DIR=<库目录>`，以后每次 `kb_fetch` / 队列排干结束都会自动重建；
- `budget_s`（或 `KB_BATCH_BUDGET_S`）给一批设总墙钟，没跑完的条目带原因返回，模型下载不受预算影响。

---

## 文档索引

| 文档 | 内容 |
|---|---|
| [docs/INSTALL.md](INSTALL.md) | 安装指南：依赖、只有 DSH 的机器、模型与镜像、懒人提示词 |
| [docs/INSTALL-PROMPT.md](INSTALL-PROMPT.md) | 懒人提示词单独一页 |
| [docs/PAPER.md](PAPER.md) / [docs/PAPER_CN.md](PAPER_CN.md) | kb-paper 写作流水线：阶段、闸门、安装、快速开始 |
| [docs/ARCHITECTURE.md](ARCHITECTURE.md) | 一页架构：分层、代码地图、四条主流程、数据模型、工具映射 |
| [docs/TECHNICAL.md](TECHNICAL.md) | 技术附录：版本、命令、工具参数、检索参数、环境变量、性能、限制 |
| [docs/DESIGN.md](DESIGN.md) | 存储模型、切分、检索流水线、引擎协议 |
| [docs/OUTPUT-FORMAT.md](OUTPUT-FORMAT.md) | 输出与引用规范 |
| [docs/CODEX.md](CODEX.md) / [docs/AGENTS.md](AGENTS.md) | Codex / Claude Code / 纯 MCP 安装与行为 |
| [docs/UPGRADE-1.7.0.md](UPGRADE-1.7.0.md) | 从 1.6.8 升级（库结构 v4 → v6、插图、输出格式 v3、进度、kb_library、技能、可选论文依赖） |
| [docs/MIGRATION.md](MIGRATION.md) | 库结构迁移，v1 到 v6 |
| [docs/TROUBLESHOOTING.md](TROUBLESHOOTING.md) | 按现象查处理，以及提问前要带的材料 |
| [mcp-server/README.md](../mcp-server/README.md) | MCP 配置、工具映射、超时 |
| [CHANGELOG.md](../CHANGELOG.md) | 版本历史 |
| [SECURITY.md](../SECURITY.md) / [UNINSTALL.md](../UNINSTALL.md) | 执行模型 / 卸载 |

---

## 搜索用词

kb-rag 是一个**本地、离线优先的文献 RAG**，面向 **Zotero 文库与 PDF 文件夹**，以 **DSH 插件 / MCP
server** 交付；答案带页码、DOI、引文溯源和真实插图，还能核对“作者实测 vs 转引”。

如果你在找「本地文献知识库」「Zotero 本地检索」「和 PDF 对话但不上传」「论文问答带引用」「文献综述工具」
「MCP 文献服务器」「DeepSeek Harness 插件」，这个项目就是。

**中文**：本地文献知识库、文献 RAG、Zotero 本地检索、PDF 论文问答、论文引用溯源、页码级引用、DOI
引用、文献综述工具、离线 RAG、私有知识库、MCP 文献服务器、DeepSeek Harness 插件、论文插图提取、
引文核对、研究生文献管理、本地嵌入、重排序、SQLite 向量检索。

**English**: local literature RAG, private RAG, offline RAG, chat with PDFs, Zotero AI search, PDF
knowledge base, paper question answering, citation-grounded answers, page-level citations, DOI
citations, literature review tool, research assistant, MCP server for papers, DeepSeek Harness
plugin, Codex MCP, Claude Code MCP, local embeddings, bge-small, bge-reranker, SQLite
vector search, figure extraction, citation verification, academic research tool.
