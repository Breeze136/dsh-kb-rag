# Changelog



> **发布说明**：npm 上的 `dsh-kb-rag` 此前只发过 **1.6.8**。**1.7.2 是当前正式发布版本**，在 1.7.1
> （汇总 1.7.0 功能基线与 1.7.1 补丁）的基础上，加入首次安装/入库体验、统一数据根、模型准备互斥
> 与交接验收修复。内部批次名 `1.7.0` / `1.8.0` / `1.8.1` / `1.9.0` 都从未分别发布；
> 下方 `[1.7.0]` 段是功能基线记录。一次升级到位：`SCHEMA_VERSION` 4 → **6**
> （v5 新增 `figures` 表，v6 为后续纯加法），`PARSER_REV` 始终是 **5**，老库不需要重灌。
> 安装与升级按 [`docs/INSTALL.md`](docs/INSTALL.md)，升级须知见 [`docs/UPGRADE-1.7.2.md`](docs/UPGRADE-1.7.2.md)（更早版本见 [`docs/UPGRADE-1.7.0.md`](docs/UPGRADE-1.7.0.md)）。



## [1.7.2] — 2026-12-22

本版把 `preview-1.7.2` 的首次安装/入库改造，与 12-20 的隐私/客户端修复、以及交接文档列出的
未完成项合并。包版本 **1.7.2**，引擎 `VERSION` **3.8.0**；`SCHEMA_VERSION` 仍为 6，`PARSER_REV` 仍为 5。

- **统一默认数据根（新）**：一台电脑默认只维护一份 `kb.sqlite`。共享配置位于
  `%LOCALAPPDATA%\kb-rag\config.json`（POSIX `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`，可用
  `KB_RAG_CONFIG` 覆盖），内容 `{"version":1,"data_root":"..."}`；库根为 `<data_root>/kb`，
  Hugging Face 缓存为 `<data_root>/models/huggingface/hub`。解析优先级：
  单次 `kb_root` > `KB_RAG_ROOT` > config 的显式 `kb_root` > `<data_root>/kb` > 首次推荐的默认。
  模型缓存保持 `HF_HUB_CACHE` > `HUGGINGFACE_HUB_CACHE` > `HF_HOME/hub` > config 的
  `hf_hub_cache` > data_root 布局。旧工作区的 `.kb` 与 `~/.kb-rag` **不自动扫描/合并**，用
  `kb_root`、`KB_RAG_ROOT` 或配置显式指回即可。新增引擎命令 `root`（`show` / `init` / `ensure` / `set`）。
  推荐默认：Windows 排除系统盘、剩余≥2 GiB 的固定本地盘里选剩余最大的 → `<盘>:\kb-rag-data`；
  无合格盘回退 `%LOCALAPPDATA%\kb-rag\data`；POSIX `~/kb-rag-data`。安装器（`-DataRoot` / `--data-root`
  或交互询问）与 MCP/CLI/DSH 共用同一配置；`/kb status` 显示数据根、库根与模型缓存来源。
  `kb_fetch` / `kb_queue` 的默认下载目录改为 `<kb_root>/downloads`；SQLite 连接默认 `busy_timeout=30s`
  （`KB_SQLITE_TIMEOUT` 可调）。
- **首次使用（来自 preview-1.7.2）**：`/kb setup` 准备独立 Python 环境、依赖、向量与重排模型，并用
  临时 PDF 做入库/混合检索/重排验收；`/kb setup embed|rerank|all` 仅修复模型。Windows 加速安装版
  （`-OfflineDir` / `offline/` 兼容参数；71 个随包 wheel + 双模型；PyMuPDF 及其独占依赖 8 个 wheel
  约 80 MB 在线安装）与安装器失败/幂等/状态账本沿用预览版；加速安装版会忽略 `-NoModels` 并强制验收，
  避免“模型装好却报跳过且入库被拦”。在线安装会先检测已锁定的 8 个包（满足则跳过），缺失时先走清华镜像、
  失败切换官方 PyPI，前台显示下载进度、失败原因与重试状态；下载失败保留已装依赖并在重跑时续装。
  共用依赖 numpy/networkx/pyyaml/packaging 仍保留离线。`scripts/build_offline_bundle.py` 默认不再内置
  PyMuPDF 及其独占依赖的 8 个 wheel（避免再分发其 AGPL/商业双许可 wheel）；如已确认许可，可加
  `--include-pymupdf` 构建旧的 79 wheel 完整离线包。
- **隐私修复：`kb_library` 去掉内置领域分类表**：`DEFAULT_TAXONOMY = {}`；没有
  `<kb_root>/taxonomy.json` 时全部进 `00-uncategorized`。`taxonomy.json` 的 JSON 语法、
  顶层/领域结构、`keywords`/`subdomains` 类型现在会校验，坏项不阻断构建但返回
  `taxonomy_warning`，不再静默回退或把字符串逐字符拆成关键词。ASCII 领域/子领域 slug 统一小写。
- **客户端固定蓝卡片**：`dsh.client.immediately=true`，引用块样式在 `slots` 检查之前注入，选择器放宽为
  `[class*="markdown"]`；检索/入库工具卡片改为固定蓝底/蓝条（不再随深色主题变黑）；相关宣传素材同步脱敏。
- **安装验收门补齐（P2）**：`kb_fetch(ingest=true)`、`kb_queue(action="run", ingest=true)` 与
  `refreshStale` 的入库都经过 `setupBlock(forIngest=true)`；`pending`/`restart` 窗口不再能旁路写库。
- **模型修复恢复（P2）**：完整安装失败后，`/kb setup embed|rerank|all` 成功会清除旧 `setupError`；
  两模型均 ready 且状态仍为 `pending` 时把安装记录晋升为 `verified`（`source=model-repair`）放行入库。
  `runFullSetup` 因 daemon busy 早退也走统一的失败记录。
- **最新源码修复（来自 handoff 的 1.7.2 tgz）**：
  - 入库垃圾闸门：`KB_JUNK_MIN_BYTES`（默认 4096 B）从“解析前直接拒”改为“先解析再判定”。
    小体积 PDF 有可读正文、含图像/矢量内容或加密时都放行（850 B 的短文献不再被误杀）；只有小且
    确无正文，或根本打不开时才记 `rejected`（空壳），扫描件仍是 `no text extracted` 的 `error`。
  - 模型修复状态机加固：`setupError` 绑定 `setup-state.json` 快照，外部写入/取消后旧错误自动失效；
    仅当状态文件仍是本轮启动时的 `pending` 才用临时文件 + rename 晋升为 `verified`（避免旧任务
    覆盖新状态）；模型下载就绪后自动用包内 `verify_install.py` 真实验收（无 `--cache`），通过后
    才放行入库。`models` 只读探测在修复期间也可用（`allowSetupError`）。
  - 数据根初始化统一：DSH 宿主不再自行用 `statfs` 猜盘或写 `config.json`，无配置时调用引擎
    `root ensure`（状态查询走 `root show`），共享数据根只由 Python 引擎初始化。引擎
    `_windows_fixed_drives` 提供盘类型/剩余空间注入缝，`_root_settings` 只在需要时计算推荐根；
    `cmd_fetch` 的默认下载目录按 `resolve_kb_root` 字符串契约拼接。
- **抽图与重建（P2/P3）**：`rebuild=true` 只在该 PDF 的 sha256 确实变化时强制重抽图；抽图被预算或
  `KB_FIG_PER_DOC` 截断后把 `next_page` 与 PDF 指纹写入 `<figures>/<doc_id>/.state.json`，
  后续 `kb_ingest` 漏图补齐 / `kb_figures(force=false)` 自动从断点续抽（每篇上限是总张数上限，
  提高 `max_doc` 可继续）。空标题不再留下 ` - `、超长单词也按总文件名≤150 截断、文件名说明改为第一作者。
- **入库进度**：单文件 / 每篇开始时立刻写 `current`，不再滞后一篇（单文件不再整段显示 0/1 且 current 为空）。
- **准备任务跨会话互斥**：完整安装与模型下载/修复共享同一进程内准备锁；会话 A 执行 `/kb setup embed|rerank|all` 时，会话 B 的 `/kb setup`（或另一个自动模型下载）不会并发写同一 HF 缓存。模型任务完成/失败/取消后释放。
- **冒烟临时目录**：`install.ps1` / `install.sh` 优先在 `<DSH_HOME>/kb-rag/tmp` 建引擎冒烟目录（再回退系统 TEMP）；`verify_install.py` 的验收临时目录依次回退 `%DSH_HOME%/kb-rag/tmp`、`~/.dsh/kb-rag/tmp`、cwd 下 `.kb-rag-verify-tmp`，避免受限会话下 `%TEMP%` 不可写导致可选步骤噪声。
- **旧 Codex PowerShell 安装器**：`scripts/install-codex.ps1` 未传 `-KbRoot` 时读取共享 `config.json` / `KB_RAG_ROOT`，真实安装通过引擎 `root ensure` 写推荐默认（dry-run / doctor 只读不写）。
- **卸载文档**：明确只删专用 venv / 解释器指针 / 本次的模型缓存仓库，保留收件箱 `inbox/` 与 `offline/`，
  不再教用户用全局 `pip uninstall` 或整删 `<DSH_HOME>\kb-rag`。
- **测试**：新增 `s_root_172.py`（数据根、root 命令、MCP/CLI 解析、busy timeout、taxonomy 校验、
  命名、进度、抽图续抽、rebuild 不重抽）；`s_setup_job.mjs` 补 P2-1/P2-2 与 `/kb status` 数据根断言
  （66 断言；假 subprocess 补齐 `root` 与 `verify_install.py` 入口）；新增
  `s_prebuilt_bundle.py`（27 断言：71/79 wheel、8 个在线包、镜像回退、进度/失败原因、缓存续装、
  通知/安装器/宿主/文档口径）；`s_junk.py` 补小体积有效 PDF 正向回归（850 B → `added`，25 断言）；
  `s_call_log.py` 的来源标记覆盖 4 处引擎启动（含 `root`）。全量：快速档 **35 套 / 1254 断言**，
  `--all` **38 套 / 1264 断言**，0 失败。


## [1.7.1] — 2026-12-19

- **异步入库 / 重建稳定性**：零分块批次不再为了查待嵌入行或填充响应字段而冷加载嵌入模型；
  文档/分块与向量在耗时的模型加载、编码、抽图之前分段提交，不再长时间占住 SQLite 写锁；
  后台任务运行中 `clear` 明确拒绝并列出活跃 `job_id`，防止清库后又被后台任务回写。
  对应补充了 `functional` 的轮询窗口、超时中止与并发回归断言。
- **版本与发布材料**：包、宿主清单、安装器与 MCP 兜底统一为 1.7.1；插件启动日志读取包版本；
  当前安装/排障文档统一指向 1.7.1；私有 handoff/评审取证材料移出发布树；npm 包内示例路径改用占位符。
- **客户端清理与内置蓝色引用块**：`plugin/client.js` 与 `npm-package/lib/client.js` 移除残留的
  `localStorage['kb-rag.chatFont']` 开关与标题栏「字」按钮；固定蓝（`#4a8cf7`）引用块卡片 CSS
  仍由客户端始终注入，新用户无需另装样式插件即可获得蓝色卡片，且不再有任何开关入口。
- **基线维护**：`tests/baselines/cites.json` 按当前 248 篇真实库重新标定，旧 316 篇基线保留在
  `previous_baseline`；`call-log` 测试状态改按多重集比较，不再依赖匿名组文件名随机顺序。

### 2026-12-15 可信答案主线（原 1.8.0 开发批次）

- **检索范围过滤**：`kb_search` / `kb_rag` 的 `filters` 新增 `doc_id`（单篇，`docs.id`）与
  `path_prefix`（目录/文件绝对路径前缀）。`path_prefix` 按路径边界匹配，`papers/sub` 不会误伤
  `papers/sub2`；非法 `doc_id` 明确报错而不是静默检索全库。检索 evidence 新增 `doc_id` / `seq`，
  `kb_stats.recent` 也带 `doc_id`，DSH / MCP 渲染面补“索引”行，方便下一轮限定单篇。
- **`kb_verify` 答案级回读审计**：新增 `answer` 模式（与 `claims` 互斥；默认 `depth=section`，
  可选 `block` / `doc`；可选 `refs:{n:{doc_id,seq}}` 硬校验）。按引用块查 `## 参考文献` →
  只在对应篇内定位逐字原句 → 回读 → 输出 `checks` / `integrity` / `format` / `summary` /
  `report_md`。覆盖引用改写/缺席/挂错/拼接、章节或作者年份漂移、推断当实测、否定翻转、
  条件丢失、数字不在原文、无编号数字等规则；不自动在 `kb_rag` 内运行，由交付前 skill 触发。
- **宿主接线**：DSH `kb_verify` schema 去掉 `claims` required，增加 `answer` / `depth` / `refs`；
  MCP `kb_verify` 同步接收并返回 `report_md`；`kb-answer-quality` 技能加“交付后审计”一节。
- **测试**：新增 `s_scope_filters.py` 与 `s_answer_audit.py`；evidence 索引行与过滤参数在 DSH/MCP
  两侧均有静态/行为守卫。



### 2026-12-15 补丁批：安装 / 队列 / 小修

- **本地调用日志（1.7.1，默认关闭）**：`KB_CALL_LOG=1` 时，引擎在每条顶层命令结束时追加一行紧凑 CSV（`时间,来源,命令,状态,耗时`，典型约 25 B）。默认目录为平台用户级目录（Windows `%LOCALAPPDATA%\kb-rag\calls\v1\`、macOS `~/Library/Logs/kb-rag/calls/v1/`、Linux `${XDG_STATE_HOME:-~/.local/state}/kb-rag/calls/v1/`），可用 `KB_CALL_LOG_DIR` 覆盖且只接受本地绝对路径；工作区 `.kb-rag/engine.env` 不能开启或重定向日志。按工作区与库根的匿名摘要分组（blake2s，原始路径不落盘），单文件 64 KiB、保留 `.1.csv`、最多 16 组（约 2 MiB）。只记录完成时间、来源（DSH/MCP/CLI）、命令名、状态（0 成功 / 1 业务失败 / 2 异常）与耗时；查询文本、参数、文档/路径和错误详情一律不记录。日志写入失败或锁竞争静默跳过，不影响业务结果。DSH 与 MCP 通过内部 `--kb-origin` 标记来源。
- **npm 适配器补齐 `mcp<2` vendoring**：宿主 Python 已有 mcp 2.x 时，`npx dsh-kb-rag install
  --agent codex|claude-code` 不再把它当作“mcp 可用”，也不再用 `pip install -r` 降级宿主环境；
  改为把 `mcp>=1.2.0,<2` 装进临时目录供预冒烟使用，物化后复制到插件的 `mcp1/`（`server.py`
  原生优先加载）。`--doctor` 会明确报“宿主 mcp 2.x / 使用插件自带 mcp1/”或给出 `--force`
  重装提示。探针同时看 `FastMCP` 是否可导入，而不只看 `import mcp`。
- **队列与后台任务僵死检测**：`kb_queue status` 对 running 超过 `KB_QUEUE_STALE_S`（默认 3600 s）
  的条目标 `stale:true` / `age_s` 并返回 `stale_running` / `stale_after_s`；`kb_status` 对
  job/progress 长时间无更新（优先看 progress 文件 mtime，避免长任务误判）标 `stale:true`，
  状态仍保持 `running`、不自动删除或改写任务。`kb_queue run` 支持 `budget_s` 透传到整批
  下载，`kb_queue` 工具超时由 300 s 提升到覆盖 `queue_run` 的 30 分钟引擎窗口；`kb_status`
  卡片对 stale 任务显示“疑似僵死”。
- **小修**：`cmd_fetch` 在预算用尽但没有失败项需要浏览器兜底时不再误报
  `browser_channel=skipped_budget`（同时避免 note 出现重复句号）；请求入口统一展开
  `kb_root` / `zotero_db` 的 `~`（并补 `connect` / `_find_zotero_db` 的直接调用路径）；
  引文首作者匹配对 Latin 姓氏改为词边界，避免 `Anderson` 命中 `Andersonx`。
- **测试**：新增 `s_patch_171.py`（路径 / 姓氏 / fetch 状态 / 队列与 job stale / budget 透传）、
  `s_call_log.py`（默认关闭 / 来源 / 体积 / 轮转 / 隐私 / 并发）与
  `s_adapter_171.mjs`（假 mcp 1.x/2.x 包验证探针、vendoring 代码守卫）；测试框架给
  Node suite 注入 `KB_TEST_PYTHON`。



### 2026-12-15 npm 包生成物单源化

- **不再把 prepack 生成物 tracked 进 git**：`npm-package/kb_engine.py`、`npm-package/scripts/`
  下的副本、`requirements*.txt`、`install*.cmd` 继续由 `npm-package/scripts/sync-agents.mjs`
  从仓库真源生成，现统一写入 `.gitignore`；共移出约 1.97 万行重复副本，npm tarball 的文件与
  运行内容不变。
- 测试框架前置会自动执行一次 `sync-agents.mjs`（生成物 ignored，不影响工作树快照）；
  仓库根 `package.json` 增加 `prepare` 钩子，源码/GitHub 方式安装时同样先物化生成物。
- 文档与 skills 中“双份引擎逐字节/改完手动 cp”的说明同步为“单源 + prepack/测试前置生成”；
  `s_static` 新增“生成物不得重新 tracked”守卫。



### 2026-12-15 新用户首轮自动可见并调用 skill

- **新用户装完插件就能看到技能**：DSH「设置 → 插件 → 添加插件」只安装 npm 包，不运行
  `install.ps1` 的技能复制步骤；之前 `<DSH_HOME>/skills` 为空时，模型连 `00-index` 都看不到。
  现在 `lib/index.js` 通过 DSH `skills` 服务把包内 `skills/` 注册为 `kb-rag-bundled` provider
  （rank 600），技能随插件装载立即进入会话技能目录；`<DSH_HOME>/skills` 里用户自己的副本
  （rank 400）仍优先，本地修改不会被覆盖。
- **第一轮就要求模型调用 skill**：新增 `systemPrompt.section`（`plugin:kb-rag:skills`），在模型
  第一次回复前明确要求：任务涉及 kb-rag 时，即使使用者没有提到 skill，也必须先调用
  `skill({name:"00-index"})`。`skill` 工具在当前 scope 不可见时该段自动隐藏；会话已加载过
  00-index 则不重复调用。此前 `skills-present` 放在 `session` 规则里，但 `sessionNotes` 从未
  被宿主调用，属于死代码，本次移除。
- **工具描述纠正**：`skills-router` 不再让模型“读 skills/00-index.md”（插件安装后该相对路径并
  不可用），改为调用 `skill` 工具加载 `00-index`。
- **测试**：`s_plugin_harness` 新增断言覆盖 bundled provider 注册、候选形状 / rank、折叠
  frontmatter 解析、目录型 skill 的 resourceBase，以及首轮系统提示文案。



### 2026-12-14 DSH 0.3 兼容与发布材料修订

- **DSH 0.3 兼容**：`package.json` 与 `npm-package/package.json` 增加
  `engines.dsh: ">=0.2.1-rc.2 <0.4.0"`，`@deepseek-ai/dsh-tools` peer 范围同步到 `<0.4.0`；
  0.3.0 正式版不会再被 `<0.3.0` 拒绝，0.2.1+ 旧桌面仍可安装。
- **Client 主题与类名**：`npm-package/lib/client.js` 的引用块样式改用 DSH 0.3 的
  `--dsw-alias-*` token（`color-mix` 洗色 + 旧 rgba 兜底），Markdown 选择器从
  `[class*="_markdown_"]` 改为 `[class*="_markdown"]`（同时匹配 0.2 的 `_markdown_` 与
  0.3 的 `<hash>_markdown`）；注入的 `<style>` 由 `ctx.effect` 统一清理。
- **无 jobs 组合的降级**：`jobInject` 在缺少 client `jobs` 服务时返回 `{}` 而不是 `undefined`
  （0.3 renderer 直接读 `face.hooks`）；`IngestCard` 自己调用 `props.watchRows` 并在卸载时释放。
- **会话目录**：Host 侧 `workspaceOf` 优先读 `ctx.get("workingDirectory").get(session)`（0.3 的
  提交目录），再回退 `session.header.cwd` 与 `sandboxPolicy.workspaceRoot`。
- **安装器与文档**：`docs/INSTALL.md`、`docs/INSTALL-PROMPT.md` 按 DSH 0.3 改写；
  `desktop` profile 由桌面应用独占管理，安装器对其改为提示在「设置 → 插件 → 添加插件」安装，
  不再调用外部 `dsh plugin --profile desktop`。工具数校验更新为 15/15。
- **技术文档**：`docs/TECHNICAL.md` 的引擎版本 / schema / 工具数更新到实际值；
  `docs/OUTPUT-FORMAT.md` 的引用块 token 与选择器说明同步；README 中英文按事实卡与审阅意见定稿。
- **测试**：`s_static` 增加 DSH 兼容声明断言；`s_client_half` 增加 0.3 主题 token 与
  Markdown 选择器断言；`s_cite_block` 同时接受新旧 Markdown 类名。
- **宣传素材**：`tools/promo/tokens.py` 修正 pipeline / verify 的事实文案；
  `docs/assets/promo/github/pipeline-*`、`verify-*` 已重新生成 SVG + PNG；
  旧的卡片预览图不再用于 README（画面含真实论文标题与旧数据），也不再随包发布。
- **彻底移除 Cursor 适配器与安装入口**：`--agent cursor`、文档中的 Cursor 支持说明与文件落点表全部移除；
  当前适配器只有 `codex` 与 `claude-code`，`files` 策略保留为后续无插件 CLI 宿主的扩展点。

---

### 2026-12-11 本地修复（下载策略器 / 事件驱动 / Science 登录提示）

- `kb_fetch` 下载策略器：严格限速 + 随机抖动（全局/同 host 间隔、burst 长停顿、每小时硬上限、带宽上限）。
  `tools/fetch_policy.mjs` 与引擎 Python 兜底共用 `~/.kb-rag/fetch-policy.json`；`KB_FETCH_POLICY=off` 只留给测试/紧急。
- 浏览器下载改成**事件驱动**：`Browser.downloadWillBegin` / `downloadProgress` 命中完成事件后再解析真实文件，
  修掉 `?download=true` 被 Chromium 当下载时误报 403（大 PDF 下 30 s 才完成，轮询窗口必然错过）。
- Science 系列（DOI 前缀 `10.1126/`）失败时提示先手动登录一次（`www.science.org` → Sign in → 机构登录），
  下载器错误文本与 `kb_fetch` 的 note 都会带这条。
- 测试：新增策略器（Node/Python 同源、等待时间 6000/31000）、下载事件（completed → 落盘文件）回归。
- 策略器记账修正：状态记录**实际请求时刻**（计划 + 等待），避免 Node/Python 跨进程按偏早时间
  计算间隔、把限速悄悄放宽；`new FetchPacer({log})` 把选项当 policy 的构造误用也已修（否则限速静默失效）。
- 人工兜底：`kb_fetch` 遇到 `needs_human` 时返回 `fallback`（持久 profile 路径 + `open_kb_profile.mjs` 一键打开命令 + DOI 链接 + `kb_ingest` 手动路线），并写进 note；Science 系列默认不自动点 Turnstile。
- guidance：新增 `fetch-needs-human` 规则——**任何下载失败**（`status=failed`）都必须把三条兜底操作
  原样告诉用户（先让用户做一次手动验证/登录点击），不要只报"下载失败"；userHints 同步给出可执行的两步。


## [1.7.0] — 2026-12-11（功能基线，未单独发布）

> 1.7.1 并入的 1.7.0 功能基线：新增工具 `kb_library`（按领域分目录树）、`kb_fetch` 的 `browser_channel`
> 结构化字段、技能随包分发（15 份落 `<DSH_HOME>/skills`）、`kb_queue status` 就地纠偏、kb-paper
> 论文流水线可选依赖（`-WithPaper`）；引擎 `VERSION` 3.5.0 → **3.7.6**。
> **库结构**：`SCHEMA_VERSION` 4 → **6**（纯加法），`PARSER_REV` 始终 **5** —— 老库不需要重灌，装完重启即可。
> 升级须知：[docs/UPGRADE-1.7.0.md](docs/UPGRADE-1.7.0.md)（一次升级到位；技能会随包落到 `<DSH_HOME>/skills`）。

### 发布前评审修复（2026-12-10）

本版打包后做了四路独立评审，发布前修掉 2 条 P0 + 7 条 P1（全部有实测证据）：

- **适配器**：`agents/lib/mcpsmoke.mjs` / `scripts/mcp_smoke.py` 的结构集常量 13 → **14**（新增 `kb_library` 后漏改，会让 `npx dsh-kb-rag install --agent …` 的 MCP 冒烟失败）。
- **npm 首页**：包内 `README.md` 的版本口径当时统一为 **1.7.0**（正式发布版本为 1.7.1），工具表 13 → **15**（补 `kb_queue`），安装命令/适配器计数/`kb_fetch.browser_channel`/技能落位补全。
- **脱敏**：随包发布的技能与宿主文档里的真实研究领域/论文/个人路径/设备型号换成石墨烯 CVD 或占位；发版清单的脱敏扫描边界从 `git ls-files` 改成"解包产物全量"。
- **`kb_library`**：落位失败不再静默（进 `skipped` + `failed_place`，且旧副本不被 prune 误删）；`build` 在库不存在/空库覆盖已有目录树时拒绝执行；`mode=copy` 重建幂等；`prune` 字符串语义、catalog 链接 URL 编码、CSV DOI 防公式注入、作者字段消毒等一并修。
- **队列**：`kb_queue` 的 `https://doi.org/…` / `arXiv:…` 标识符先归一化再回填，不再永久卡 `running`。
- **`kb_fetch`**：DSH 侧 daemon deadline 与 `LONG_COMMANDS` 同源（fetch 单独 870 s），浏览器兜底结果能回到卡片；`browser_channel` 按 state 取标题（`failed`/`disabled` 不再写成"未启动"）；`retry_skipped` 参数补齐。
- **MCP**：终端形态的 `kb_figures` 批量不再误报"0 张"并印出 `md` 行；证据面补齐 `paragraph`/`neighbors`；`kb_library` 加 `format`（默认摘要 628 B，原 88 KB）；`min_score=0` 不再被改成 3；`KB_MCP_TOOLS` 白名单保留诊断工具。
- **安装器**：技能 5.5/6 步失败不再"零安装报成功"，并进 `install-summary.json` 账本；`install.sh --no-venv` 写 `python.txt`；`sync-agents.mjs` 新增只读 `--check`；`requirements.txt` 注释改 ASCII（修中文 Windows 上 `pip -r` 的 `UnicodeDecodeError`）。

### 安装器：kb-paper 论文流水线依赖改为可选安装（`-WithPaper` / `--with-paper`）

- 新增 `requirements-paper.txt`（`PyYAML>=6.0` + `python-docx>=1.1`，含传递依赖 `lxml`：约 4.3 MB 下载 / 11.7 MB 装完），**不并入** `requirements.txt` —— 只用检索/问答的用户不该付这个成本。
- 四个入口都支持：`install.cmd -WithPaper`、`scripts/install.sh --with-paper`、`npx dsh-kb-rag-install --with-paper`、`npx dsh-kb-rag install --agent <id> --with-paper`。
- 论文依赖与核心检索依赖**分开算账**：缺了只警告，不改 `Ok`、不改退出码。
- 修正 `-WithDocx` 的"只声明未实现"：现在它是 `-WithPaper` 的旧别名（1.7 里传了什么都不装）。
- 复检按 **import 名**（`yaml` / `docx`）判定，避免"装完仍报缺依赖"。
- 打包面：`npm-package/package.json files[]` 与 `sync-agents.mjs` 同步登记 `requirements-paper.txt`。

### kb-paper：写作流水线随包安装（目录型 skill）

- `docs/skills/kb-paper/` 成为随包的**目录型 skill**（`SKILL.md` + `core/` + `stages/` + `routes/` +
  `templates/` + `scripts/` + `evals/`），安装器写到 `<DSH_HOME>/skills/kb-paper/`；npm 包内整棵树分发。
- 八个阶段（S0 立项 → S7 交付）+ `scripts/gate.py` 闸门 + `evals/gate_selftest.py` 11/11 红队自检；
  用户文档见 `docs/PAPER.md` / `docs/PAPER_CN.md`。
- 示例统一为石墨烯 CVD、作者/期刊/DOI 为占位；写作层不依赖外部 `nature-*`（未安装时按阶段内置清单执行，
  闸门不依赖外部 skill）。
- `tools/sync-skills.mjs` 支持目录型 skill（`<name>/SKILL.md`）与 npm / DSH 落点；PowerShell 与 bash
  两套安装器都递归复制，并逐文件保留本地改动。
- 打包：`npm pack` 143 文件（含 15 份 `skills/`：14 单文件 + `kb-paper/` 目录）。

### 文献目录树：把库里的 PDF 按领域摆成文件夹



> 用户口径（2026-12-10）：「加一个 pdf 管理，自动下载后构建一个文件夹树，按照领域进行 pdf 分类，面向用户」。



下载完之后 PDF 仍散在 `~/.kb-rag/downloads/{landing,unpaywall,arxiv}/<年>/`——检索能命中，

但"我这个方向到底有哪些文献"只能靠脑子记。这一节给的是**看得见的那一层**：



```

<target>/<领域>/<子领域>/<末位作者姓> <年> - <标题>.pdf

<target>/index.csv       Excel/WPS 直接打开（utf-8-sig + 中文列名）

<target>/catalog.html    自包含目录页，可搜索、DOI 可点、PDF 相对路径可点

<target>/README.md       领域分布表 + 重新生成命令 + 分类规则

<target>/.library-state.json  本次构建记录（prune 只删这里记过的路径）

```



### 实现要点



| 决策 | 取值 | 为什么 |

|---|---|---|

| 分类依据 | 元数据 + 正文关键词打分（标题 ×3 / 期刊 ×2 / 正文 ×1） | 离线、确定性、可复现；不加一次模型调用、不联网 |

| 判不出来 | 进 `00-uncategorized`，不猜 | 误分类比不分类更贵：用户会按错的目录去找 |

| 落位方式 | 默认**硬链接**，跨盘/不支持时退复制；可选 `copy` / `symlink` | 同盘零拷贝；删目录树里的文件不影响原库 PDF |

| 目录名 | taxonomy 的 `label`（中文）+ 领域 id（英文，用于路径） | 中文读得懂，英文路径跨平台安全 |

| 用户自定义 | `<kb_root>/taxonomy.json` 深合并覆盖 | 每个实验室的方向不一样，内置表只是起点 |

| 幂等 | 同名冲突加 ` (n)` 后缀；`prune` 只删自己记过的路径 | 反复跑不产生垃圾，也不误删用户文件 |

| 自动重建 | 设 `KB_LIBRARY_DIR` 后，`kb_fetch` / `kb_queue run` 结束时自动重建（毫秒级） | 下载完那一刻目录树就是新的 |



### 交付面



| 面 | 入口 |

|---|---|

| 引擎 | `python kb_engine.py library '{"action":"build"}'`（`plan` / `stats` 只读） |

| DSH 插件 | 工具 `kb_library`（`TOTAL_TOOLS` 14 → **15**） |

| MCP | `kb_library(action, target, mode, min_score, include_non_pdf, prune, kb_root)` |



**结构不变**：`SCHEMA_VERSION`、`PARSER_REV`、`VERSION` 都没动——目录树是库的**投影**，不是结构变更，老库直接可用。



### 新用户装完就"有技能可用"（2026-12-10）



问题：npm 包里 24 个 skill 全在 `agents/*/plugin/skills/`，而 DSH 要的是平铺在 `<DSH_HOME>/skills/*.md`；安装器**一个字都没提 skills**。所以新 DSH 用户装完 catalog 里一条都没有——"技能默认不调用"在他们身上是"根本没有技能"。而绕开这一层的正解（`00-index` 路由表）又在我们私有配置仓库里，同样送不到。



三层一起补：



| 层 | 改动 |

|---|---|

| 打包 | `tools/sync-skills.mjs` 新增第 5 个落点 `npm-package/skills/`（13 份 + 由 front-matter 生成的 `00-index.md`，共 14 份，3.3 KB 索引）；`package.json` 的 `files` 加 `skills`；`npm pack` 实测 102 文件 / 815 KB，14 个 `skills/*.md` 在内 |

| 安装 | `install.ps1` / `install.sh` 新增 **5.5/6 步骤**：把 `skills/*.md` 幂等写入 `<DSH_HOME>/skills`（同哈希跳过；本地改过的默认保留，`-ForceSkills` / `FORCE_SKILLS=1` 才覆盖）；仓库态自动回退到 `docs/skills`。实测：首跑 14 新增，二跑 14 已最新 |

| 触发 | `lib/guidance.js` 加两条规则：`skills-router`（**描述层**，每轮都在 `kb_fetch`/`kb_search` 描述里写"批量下载先 kb_queue、失败看 kb-fetch-browser、该不该 deep 看 kb-depth-router"）+ `skills-present`（会话层一次性提示"技能目录已装，先看 00-index"）。不依赖"技能被想起"，因为工具描述本来就在上下文里 |



顺带修掉一个口径错：`$ExpectTools`/`EXPECT_TOOLS` 三个安装器都还写着 **13**，而实际 DSH 注册 15、MCP 注册 14。已改为 `install.ps1`/`install.sh` = 15、`install-codex.ps1` = 14（后者会拿它做 `--expect-structural` 冒烟，数字错了会误报）。



守卫：`s_first_install.py` 新增 4 条（`files` 含 skills / 包内 14 份 / 两个安装器都有 5.5 步骤与 force 开关），`s_static.py` 的 `sync-skills --check` 现在覆盖 35 个落点（含 npm 副本）。



### 浏览器通道失败改为"第一屏给结论"（2026-12-10）



症状：`kb_fetch` 的浏览器通道根本没起来时，队列里 9 条 `failed` 的文案却是"人机验证未通过：浏览器窗口里需要人工点一次"——用户按提示去找窗口，找不到，反复重试。



修法（三层一起改）：



| 层 | 改动 |

|---|---|

| 引擎 | `kb_fetch` 响应新增结构化 `browser_channel = {state, reason, hint, user_action_required}`；状态覆盖 `not_started`（node/mjs 缺失）、`disabled`（auto 且无 Edge/Chrome）、`failed`（启动或运行崩）、`skipped_budget`、`ok` |

| DSH 卡片 | `renderFetch` 在**第一屏**打 `⚠ 浏览器通道未启动 · <原因>` + `→ <可执行提示>`（装 Node / `KB_BROWSER_PATH` / 手动下载后 `kb_ingest`），不再埋在 `note` 末尾 |

| MCP | `render_fetch` 同样先给结论；`kb_queue run` 把内层 `browser_channel` 透传出来 |

| 队列 | `kb_queue status` 发现历史条目带「人机验证」而本机通道不可用时，就地给出 `browser_channel{affected: N}` + 纠偏说明（实测：本机 9 条命中） |



守卫：`tests/suites/s_mcp.py`（三条渲染断言）+ `tests/suites/s_static.py`（卡片与引擎两侧的源级断言）。



### 只读审查后加固的六条（2026-12-10，全部有实测复现）



| 风险 | 加固 |

|---|---|

| `prune` 删掉唯一副本：源 PDF 移走后，硬链接树里那份是最后一copy，却被删 | 源不在的旧落位**默认保留**（`kept_for_safety` 回显）；只有 `prune:"force"` 才清；`placed==0` 时整轮不清理 |

| `.library-state.json` 里的相对路径可越界（手改 `../x` 就能删 target 外文件） | 每个 rel 过 `_lib_within()`（`resolve` + `commonpath`），越界直接忽略 |

| `taxonomy.json` 的领域/子领域名未过滤（`../escaped`、`C:/Windows/...`、UNC） | 统一过 `_lib_slug()`：分隔符/盘符/UNC/Windows 保留名/`..` 全部回退 |

| 目标同名文件被静默覆盖（与 README「绝不动用户文件」矛盾） | 冲突抛 `FileExistsError` → 改名为 ` (conflict n)` 并记进 `skipped`，绝不覆盖 |

| 空目录清理顺 junction 出 target、删用户自建空目录 | 只清 target 内、非 symlink、且落在本次/上次用过的领域目录下的空目录 |

| `plan`/`stats` 并非只读（`connect()` 会 mkdir + 建库 + 迁移） | 改用 `mode=ro` + `query_only`；库不存在直接报错，不再静默造空库 |

| 短词子串匹配误分类（`led`⊂controlled、`tem`⊂system） | `_lib_hit()`：≤3 字符与缩写走词边界，长词干仍按子串（`graphene`⊃`graphene oxide` 是刻意召回） |

| 入参不校验（`action=bogus` 真落盘、`mode=banana` 进统计） | 三个参数白名单校验；`place_mode` 只回显**实际**使用的落位方式 |



另：`files` / `skipped` 明细各截断（500 / 200）并带 `*_truncated` 标记；state 改成原子写（`.tmp` + `os.replace`）；`index.csv` 对 `= + - @` 开头的单元格加单引号（CSV 公式注入）；`/kb stats` 与 `kb_library` 在引擎有排队任务时改走一次性子进程（不再排在 30 分钟入库后面）。



### 入库垃圾闸门：空壳 PDF / 错误页 / 拦截页不得进库



> 用户实测（2026-12-09）：「第一次入库的时候，不会跳过没有 pdf 的文献标签，导致耽误很久」。

> 实测定位到的不是"没有 PDF 的条目"（Zotero 里那 189 条压根不进候选，成本 0），而是

> **「文件在、正文不在」的假 PDF**：`papers/` 8 个文件里 **2 个**是这种——

> 404 壳（`Access Denied`，211 字符 / 1 页）与 Anubis/Cloudflare 拦截页

> （`Making sure you're not a bot!`，1399 字符 / **2 页**）。两者都有文本层，

> 走不到 `no text extracted` 那条分支，于是被当成正常文献入库：标题直接叫

> `Access Denied`，各带 1–2 个分块进入检索语料，被 top-k 捞到就成了"库内证据"。

> **结构不变**：`SCHEMA_VERSION` 仍 6、`PARSER_REV` 仍 5、`VERSION` 仍 3.7.5

> ——闸门只影响"要不要入库"，不改变已入库文档的解析结果，老库不需要重灌。



### 两道闸门（`KB_JUNK_GATE`，默认开）



| 闸门 | 判据 | 时机 | 实测 |

|---|---|---|---|

| 空壳 | PDF 体积 < `KB_JUNK_MIN_BYTES`（默认 4096 B） | **解析之前** | 404 B 的 `Access Denied` 壳 → `rejected`（1 ms，连读都不读） |

| 错误页 | 正文 ≤ `KB_JUNK_MAX_CHARS`（6000）+ 命中强特征（`not a bot` / `access denied` / `checking your browser` / `人机验证`…）**且** 页数 ≤ 3；或正文 ≤ `KB_JUNK_MIN_CHARS`（400）+ 命中弱特征（`forbidden` / `captcha` / `404`…）**且** 单页 | 解析之后 | Anubis 页（1399 字符 / 2 页）→ `rejected`（17 ms） |



判据刻意保守（误判 = 真文献进不了库）：**不靠"短"单独判**——一页式 Letter、补充材料、

短讯都只有几百字符，必须同时命中错误页特征；长正文里出现 `forbidden` 之类也不拒

（要求命中在前 300 字符、全文 ≤ 6000 字符、页数 ≤ 3，实测拦截页最多排到 2 页、1399 字符）。



### 状态与报告



- 新状态 **`rejected`**：不进 `docs` / `chunks` / `vecs` / `figures`，理由写 `reason`

  （如 `空壳 PDF（404 B < 4096 B，无正文）`、`疑似错误页/拦截页（命中「not a bot」，正文 1399 字符 / 2 页）`）。

- 响应加 `totals.rejected` 与顶层 `rejected` / `rejected_files`（前 20 条，带理由），

  与 `errors`（解析失败）分开——否则用户会把"抓到 404 页"当成解析出错、去反复重试下载。

- `force` 重灌到一篇历史垃圾时，顺手删掉它自己的旧行（`removed: true`）：否则会出现

  "报告说拒绝了、库里那篇还在"，`kb_ingest(rebuild=true)` 清了也不好使。

- 渲染：终端卡片与 npm 卡片在统计行尾追加 `拒绝 N（非正文）`（仅 N>0 时显示，格式不变）。

- `kb_zotero` 响应新增 `library: {docs, with_pdf, no_pdf}`：说清"没有 PDF 的条目根本没进候选，

  不是漏迁"。本机实测 **531 篇文献条目 / 342 有 PDF / 189 没有**——注意旧口径里那个

  "1331 条顶层条目"含 **800 条 annotation**（PDF 高亮注释，不是文献），不能当文献数报。



### 回退与阈值



```bash

KB_INGEST_JUNK=0          # 整条闸门关掉（急着灌库时）

KB_JUNK_MIN_BYTES=2048    # 空壳体积线

KB_JUNK_MIN_CHARS=400     # 弱特征的正文上限

KB_JUNK_MAX_CHARS=6000    # 强特征的全文上限

```



### 测试与夹具调整



- 新增套件 **`s_junk`**（19 断言，无模型依赖）：两条判据的边界（空壳/阈值可调/闸门可关）、

  合成 4 类 PDF 走真 `_ingest_file`（正常 → added、404 壳 → rejected、拦截页 → rejected、

  60 KB 扫描件 → 仍 `no text extracted`、小空白页 → 空壳）、库里不得出现 bot/Denied 标题、

  `totals.rejected` 计数、force 重灌清旧行。

- `s_cite_block` 的图抽取回滚用例：夹具是 1 页小 PDF（<4 KB），会被空壳闸门先拦下，

  与该用例无关 → 用例内显式 `KB_JUNK_GATE=False`。

- `s_unattended` 的"坏 PDF"夹具从 26 B 改成 8 KB 伪 PDF：26 B 现在会走空壳闸门（`rejected`），

  而该用例要验的是**解析失败**那条路（`error` + 不中断批次）。



### 引用格式 v4：参考文献回到「一行一条」+ 上标锚点变硬要求



> 用户实测（2026-12-07）：「这个实际测试感觉文献格式还是不对」「引文对应到回答中的具体词语或者数据 应该在右上角标出角标」。

> 本轮只改**输出形状**与**提示层**：库结构仍是 **v5**、`PARSER_REV` 仍是 **5**、引擎 `VERSION` 仍是 **3.7.1**

> ——`VERSION` 会进 `PARSER_TOKEN`，一动全库判 stale，所以这里刻意不升。老库照旧用，不需要重灌。



### 检索深度不做会话设置（`depth` 只作逐次调用参数）



> 用户实测（2026-12-07）：「补库结果：7 → 13 篇，一条新数据推翻了我上一轮给你的退火温度」→

> 「deep 和 quick 不再局限全局对话，agent 想用哪个就用哪个」。复盘：深度被当成**会话状态**存了四处

> （`/kb deep`、开场询问「检索深度」、`kb_scope({depth})`、`state.json` 的 `depth`），

> 于是同一问题在不同会话/不同轮次用了不同深度，证据集不同——这是「答案前后不一致」的机制来源之一。



- **持久化**：`PERSISTED_KEYS` 去掉 `depth`；`/kb save` 不再写深度；`state.json` 里已有的 `depth` 字段不再被读取。

- **开场询问**：删掉「检索深度」这一题，只问范围（和旧数据版本）。

- **工具**：`kb_scope` 删除 `depth` 参数与执行分支；`kb_search` / `kb_rag` 的 `depth` 缺省固定为 `quick`，

  不再继承会话状态。**参数本身保留**——深度仍是每次调用可选，只是没有持久化开关。

- **命令与 UI**：`/kb quick|deep` 改为提示「在这一次调用里传 depth」；`/kb status` 与客户端胶囊不再显示深度。

- **文档**：`docs/OUTPUT-FORMAT.md`、`docs/DESIGN.md`、`docs/TECHNICAL.md`；新增 skill `kb-depth-router`

  （判据表 / 组合次序 / 成本 / 反模式 / 「这段都用 deep」怎么答）。

- **引擎未改**：`kb_engine.py` 的 `state` 命令仍能读写 depth，但 JS 侧不再写、不再读，与 `VERSION` 无关。



### 参考文献：三行卡片 → 一行标准引用



- **事故形态**：`_ref_entry_md()` 原先拼三行（题目 / `*期刊* · **年份** · 作者 · DOI` / `↳ 上下文`），

  行间靠**行尾两个空格**做 markdown 硬换行 + NBSP 缩进。模型整段照抄时尾随空格会被吃掉，三行并成一行：

  `…chemical vapour deposition on copper Carbon · 2024 · Author A… ↳ However, growing stable graphene…`

  ——题目与刊名之间没有标点、原句挤进引用行，一堵墙。

- **改成**：`[n] 作者. 题目. 刊名, 年份. DOI: …`，**一条一行**、条目之间空行分段；刊名斜体、

  **年份不再加粗**（粗体只留给 `[n]`）。

- **不再贴原句**：原句与 `§章节 · p.页码` 只留在回答正文的引用块里 —— 参考文献回答「引自哪篇」，

  正文引用块回答「这句说了什么」。顺带消掉旧上下文里的 PDF 行号残留（`could be 15 of interest`）。

- **缺项 / 推断标记进方括号**：`〔作者未记录〕〔期刊未记录〕`、`〔原文推断表述〕`，不再把「未记录」

  占位词塞进字段位置。

- **arXiv 预印本**：刊名槽位写「arXiv 预印本」，DOI `10.48550/arXiv.2401.00001` 显示成

  `arXiv:2401.00001` 链到 `arxiv.org/abs`，不再错报「期刊未记录」。

- **题目清洗**：剥掉 `#` / `>` / `1.` 这类 PDF 小标题记号（实测一条题目长成 `# Selective growth of graphene domains on copper…`），

  收掉标点前的多余空格。

- **作者分隔符按写法选**：`Author A, Author B` 用 `, `；`Author A, A.; Author B, B.` 用 `; `

  （条目自带「姓, 缩写」的逗号时，再用逗号分隔就分不清哪几个词是一个人）；中文作者仍用 `；`。



### 提示层：上标锚点写进硬规则



- 调用纪律第 7 条补「**上标锚点是硬要求**」：上标（¹²³…）紧跟在**被支持的那个词或数值后面**，

  不是句号后面；`[n]` 只留给引用块首与参考文献；同一段两句同源就两处各挂一个。

- 第 8 条同步成一形式条目，并明确**不要补「↳ 原文…」行**。

- 收尾自检四条改五条：新增「每个引用块都能在正文里找到上标锚点」。

- `reference-block` 结果规则改成 ①②③④ 四步（锚点 → 引用块 → 参考文献 → 来源说明），

  顺手修掉 `<cite>` 那句的错字（「拄」→「抄」）。



### 同步与验证



- 双引擎逐字节一致（`npm-package/kb_engine.py` ← `node npm-package/scripts/sync-agents.mjs`）；

  skills 真源在 `docs/skills/`，改完跑 `node tools/sync-skills.mjs`。

- `tests/suites/s_cite_block.py` 里 8 条三行断言同步改掉（其中 `_book_md.splitlines()[1]`

  在单行格式下不是失败而是 **IndexError 直接崩**），并补上旧格式**零覆盖**的四处：

  `〔〕` 方括号、`DOI: ` 前缀、arXiv 链接、`_ref_sentence` 补句点。



### 下载超时：先答后补两轮（skill + 提示层）



> 用户口径（2026-12-07）：「文献下载超时问题，超过时间，就先输出回答，给用户说出来哪些下载有问题或者在后台就行。下载完了输出第二轮。」

> 只改**文档与提示层**：引擎、库结构、工具签名全不动 —— `budget_s` 本来就有，这次只是把它写进流程。



- **`kb-download-worker` 新增 §6「超时先答」**：触发阈值（用户给预算 / 单次调用过 90 s / 待下 ≥ 3 篇就别同步跑）→

  第一轮 `kb_queue add` 投递后**用当前库作答**，末尾固定「## 下载状态」四态表（`✓ 已入库` / `⚠ 失败` / `⏳ 后台下载中` / `⏸ 预算内未尝试`）

  → 第二轮先 `kb_queue status` 验收，只写增量（新增哪几篇、是否改变结论、更正），引用编号续号、不重发全文。

- **机制层（按代码核实，不凭印象）**：`kb_fetch(budget_s=…)` 是唯一硬死线（`stopped_reason="budget"` / `deferred` / `deferred_files[]`，

  note 明写「未尝试」而不同「拿不到」）；`cmd_queue_run()` **不转发 `budget_s`**，所以队列只能当后台、不能当死线；

  `run` 认领即写 `running`，进程被工具超时杀掉后该条卡死（`claimed:0`），§6.4 给了恢复脚本。

- **`kb-fetch-browser` §6** 加一条交叉引用：预计 > 90 s 或用户在等 → 走两轮，不要在同步调用里干等。

- **提示层 `UNATTENDED_SKIP` 补第 5 条**：结果里还有在跑的（后台 job / 队列 pending）就先交当前答案 + 标「❣ 后台下载中」，

  下完补一轮增量，不重发第一轮全文（之前只写了「记录 → 继续 → 末尾单列」，没管第二轮）。

- **验证**：`_tmp/qtest/run_test.py` 对恢复脚本做夹具实测（running→pending、引擎 `queue_status` counts 对齐、二次运行 `reset 0`）；

  `s_unattended` 新增一条断言锁住两轮文案（共 64 断言全绿）；`static` 37 断言全绿；

  30 个 skill 落点用 `node tools/sync-skills.mjs` 物化、`--check --repo-only` 一致。



### 首发内容：证据层 + 真实插图与引用块 + 实时进度 + 整理轮



> 四个内部批次合并进 1.7.0，按落地顺序排成下面四节；整理轮放最后，因为它修的是前三批在「只有 DSH」机器上的
> 安装与自举问题。旧的批次标题再降一级（`####`），作为本节的子节；条目正文逐字未改。
> 引擎 `VERSION` 3.5.0 → **3.7.6**，库结构 v4 → **v6**，`PARSER_REV` 始终 **5**；老库打开即自动迁移，不需要重灌。



#### 整理轮：仅 DSH 自举 / 无人值守 / 安装指南 / Codex 收口



> 这一批不开新的检索能力：一是把此前散在 `Unreleased` 里的内容归位（本版四个子节就是那四批），

> 二是把「只有 DSH、没有系统 Python」的机器走通，三是把 Codex 适配收口。

> 库结构仍是 **v5**，`PARSER_REV` 仍是 **5**，引擎 `VERSION` 仍是 **3.7.0**（本轮审计确认无需升）——不改分块、不改 schema，老库不需要重灌。

> 本轮审计与实测的原始记录在本地 `reports/`（按仓库约定不入库）；下面只保留可复述的结论与数字。



##### 新增：仅 DSH 环境自举（没有系统 Python 也能装）



- **安装器先定位基础 Python**：`KB_PYTHON` → PATH（`python` / `py -3` / `python3`）→ **DSH 桌面运行时自带解释器**。

  运行时按三处探测：`%LOCALAPPDATA%\Programs\DSH Desktop\resources\runtime\primary-runtime\dependencies\python\python.exe`、

  `<DSH 安装目录>\resources\runtime\primary-runtime\dependencies\python\python.exe`（由运行中的

  `DeepSeek Harness.exe` 进程路径反推 `<DSH 安装目录>`）、`%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`。

- **在 `<DSH_HOME>/kb-rag/venv` 建专用 venv**（已有旧 `%LOCALAPPDATA%\kb-rag\python` 则复用；不继承 DSH 运行时的 site-packages）：pip 装

  `PyMuPDF numpy faiss-cpu sentence-transformers`，默认 index 失败自动换清华镜像；venv 解释器的绝对路径写进

  `<DSH_HOME>/kb-rag/python.txt`（单行），供插件下次直接复用。

- **插件按同一顺序解析解释器**：`process.env.KB_PYTHON`（存在且非空）→ `python.txt` 首行 →

  `<DSH_HOME>/kb-rag/venv/Scripts/python.exe`（POSIX 为 `bin/python`）→ `subprocess.resolveExecutable("python")` → 裸 `"python"`。

  读文件失败或服务缺失一律**静默降级到下一项**，不阻塞工具注册；依赖探测与 `KB_AUTO_PIP` 自动安装用**同一个**解析结果，

  错误信封给出「只有 DSH」的修复路径（指向 [`docs/INSTALL.md`](docs/INSTALL.md)）。

- **首次模型下载**：用上面那个 venv 跑 `snapshot_download`，`KB_HF_MIRROR_FIRST=1` 或 3 s 探针判断直连不可达时先走

  `hf-mirror.com`；**实测 1,232,404,677 B（约 1.15 GiB）**：`BAAI/bge-small-zh-v1.5` 96,378,296 B（10.8 s）+

  `BAAI/bge-reranker-base` 1,134,374,819 B（93.4 s），两角色同一 fresh HF_HOME 墙钟 **107.7 s**；

  下载器在仓库有 `safetensors` 时跳过 `onnx/`、`openvino/`、`coreml/` 与 `.bin/.onnx/.h5/.msgpack/.ot/.ckpt/.pt/.pth`

  （bge-reranker-base 从 2.25 GB 降到 1.13 GB），没有 `safetensors` 的仓库不跳。

  下载有进度（第一帧 3.5 s 内落盘）、有镜像兜底、失败可诊断；下完 `HF_HOME` 可离线复用

  （同一缓存 `HF_HUB_OFFLINE=1` 实测加载 0.2 s / dim 512 / encode 正常）。

- 隔离环境全链路（DSH 运行时 Python → venv → 空 HF 缓存 → 离线入库/检索）的数字见本节“测试”与 `docs/INSTALL.md`。



##### 新增：`kb_fetch` 的浏览器下载兜底



- **`tools/doi_pdf_browser.mjs`**（真浏览器取 PDF）：纯 HTTP 被 Cloudflare / 403 / 「需真实浏览器」拦下时，引擎起一个

  **持久 profile 的真实 Edge**，过验证横幅 → 点 cookie 同意 → 点红色 PDF 图标 → 从新标签页抓字节。带勾选框的验证用

  真实鼠标事件点（`KB_BROWSER_AUTOCLICK=0` 可关），脚本点不动的留窗口给人点并返回 `needs_human`。

- 引擎按 `tools/doi_pdf_browser.mjs` → `scripts/doi_pdf_browser.mjs` → 同级目录的顺序找它；随 npm 包分发

  （`npm-package/package.json` 的 `files` 已含 `scripts/doi_pdf_browser.mjs`）。按期刊系列的实测矩阵与跳过机制见

  [`docs/skills/kb-fetch-browser.md`](docs/skills/kb-fetch-browser.md)。



##### 新增：关键词网络检索（`kb_web`，第 13 个工具）



- **工具 `kb_web`**：输入 3–12 个关键词，查 **Crossref / OpenAlex / arXiv** 三个公开源，返回匹配文献的标题、作者、年份、期刊、DOI、摘要、被引数与开放获取 PDF 链接；**只做匹配，不下载、不入库**。拿到 DOI 后用

  `kb_fetch({identifiers:[doi], ingest:true})` 补库，再重查。参数：`query` / `limit`（1–20）/ `sources` / `year_min` / `open_access_only` / `format`。

- **引擎命令 `websearch`**：`ok` 只表示调用是否执行（空 query 等参数错才 false）；`web_ok` 表示网络检索是否拿到结果。单源超时/失败只记 `errors`，其它源照常；离线（`KB_WEB_OFFLINE=1` / `KB_RAG_OFFLINE=1`）或全源失败返回 `ok:true + web_ok:false + search_urls`，不抛错。去重按 DOI 小写优先、其次归一标题；进程内 TTL 300 s 缓存（`KB_WEB_CACHE_TTL`）。

- **三面渲染**：DSH 卡片、MCP markdown、终端卡片都输出「网络匹配 · N 条」+ 搜索入口（Scholar / PubMed / arXiv / Crossref / OpenAlex）；无结果与部分来源失败分别有明确文案。

- **guidance**：`scope=both/web` 且库内无命中/弱相关时，下一步用 `kb_web` 找库外文献，再 `kb_fetch` 补库；`web_search` 只用于非文献事实。

- **计数**：业务工具 12 → **13**（manifest / 两半 `TOTAL_TOOLS` / MCP / 安装器 / 冒烟脚本 / agents 适配器 / 文档全部同步）。



##### 新增：三个 skill



- 本轮新增两份说明源并随适配器物化进 `agents/<id>/plugin/skills/`：

  **`kb-fetch-browser`**（浏览器下载的流程、按期刊系列的实测矩阵、该跳过的情形）与

  **`kb-fetch-manual-curation`**（自动化过不去时的人工矫正协议：该跳过还是该问人、怎么问、怎么把答复固化成

  `HOST_RECIPES` 与技能表、怎么验证并回写）。加上 1.7.0 起就有的 **`kb-rag`**（何时查库、引用怎么写、

  `depth` / `format` / 模板的用法），共 **三个 skill**。

- 说明源：`docs/skills/`（`kb-fetch-browser` / `kb-fetch-manual-curation`）与 `agents/<id>/plugin/skills/kb-rag/SKILL.md`。



##### 新增：安装指南 + 懒人提示词



- **`docs/INSTALL.md`**：两条路径——已有 Python 的机器、只有 DSH 的机器；含依赖、模型与镜像、验证命令、排错出口。

- **懒人版**：一段可以直接复制给 DSH（或别的 agent）的提示词，点一次同意就把安装走完；正文见 `docs/INSTALL.md`。



##### 新增：无人值守（过不去的跳过并记录，模型下载除外）



- **安装器 `-Unattended`**（`install.ps1` / `install.sh --unattended`）：不提问 + 可选步骤失败/超时 `[!!] 跳过：原因` + 写

  `<DSH_HOME>/kb-rag/logs/install-<ts>.log` 与 `install-summary.json`（steps / skipped / failed / models_ready）。

  分三档：**MUST** = 模型下载（重试直连→镜像→直连，未 ready 就 exit 1，**绝不许跳**）；**CORE** = venv/依赖/插件安装

  （重试一次，仍失败继续做完再 exit 1）；**SKIP** = 引擎冒烟 / MCP 冒烟 / Node·pnpm / Codex CLI / doctor（记录后跳过，不影响退出码）。

  `-NoModels` 与 `-Unattended` 冲突时忽略后者并告警；`-Unattended` 下模型未就绪还有第二道保险（`!ModelsReady → exit 1`）。

- **引擎批量预算**：`kb_ingest` / `kb_fetch` / `kb_zotero` / `kb_figures` 新增 `budget_s`（秒，0=不限；默认 `KB_BATCH_BUDGET_S`）。

  超预算时剩余条目逐条记 `skipped` + `reason=budget`（`totals.deferred`），响应带 `stopped_reason:"budget"` / `deferred`；

  已处理结果照常逐条 commit（停下=断点，不是回滚）。单条异常继续并带 path/id + error + ms。**模型下载链路上零预算读取点**。

- **Agent 提示层**：新增 `unattended-skip`（批量结果有跳过/失败/超时 → 记录路径或 ID + 原因、继续其余、末尾单列汇总，不整批重跑）、

  `model-must-complete` 与描述层同义句（模型准备不许跳过；失败先镜像重试，仍未就绪就如实报错）。

- **顺手修的 4 个真 bug**：PS 把 JSON 传给原生 python 时双引号被吞（**本版之前 PS 侧模型预下载从未真正成功过**）；

  `.ps1` shim 不能经 `Start-Process` 执行（doctor 曾全线假失败）；venv 失败后仍用基础解释器装依赖（会污染系统 Python）；

  `install.sh` 解析不到引擎版本。



##### Codex 适配收口



- 界面之外的部分与 DSH 主形态对齐：MCP **13 个 `kb_*` 工具**、三个 skill、插件清单（`.codex-plugin/plugin.json` +

  `.mcp.json` + marketplace）、一键脚本（`install-codex.cmd` / `scripts/install-codex.ps1`）、文档

  （[`docs/CODEX.md`](docs/CODEX.md) / [`agents/codex/README.md`](agents/codex/README.md)），版本串统一到 **1.7.0**。

- 一键脚本仍是不依赖 Node 的六步链（定位 Python → 定位 Codex CLI → 依赖体检 → 物化 → MCP 冒烟 → 市场注册 + 安装 + 校验），

  冒烟断言结构集 **12 个** `kb_*` 工具；`-Doctor` 只读、`-DryRun` 零写入、`-Force` 先备份 `~/.codex/config.toml`。



##### 修复



**模型下载 / 首次安装（引擎 A 组）**



- **不再先撞 20 s 直连**：`mirror=auto` 用自算 deadline 的 TCP+TLS 探针（3 s）判断 `huggingface.co` 可达性，不可达直接走 `hf-mirror.com`，直连留作最后一手；`KB_HF_PROBE=0` 可强制旧顺序。实测探针 3.02 s→不可达、镜像 0.44 s→可达。

- **进度分母不再偏小**：新增 `_model_repo_files()`（镜像优先的 HF 兼容 HTTP API，6 s 上限）+ `_model_download_plan()`；embed `total_bytes=96,378,296` vs `bytes=96,378,336`（差 40 B 是 `refs/main`），percent 不再提前卡 99%。

- **rerank 不再多下 1.1 GB**：仓库有 `safetensors` 时跳过 `onnx/`、`openvino/`、`coreml/` 与 `.bin/.onnx/.h5/.msgpack/.ot/.ckpt/.pt/.pth`；`bge-reranker-base` 从 2,246,834,447 B 降到 1,134,374,819 B，缓存里只剩 `model.safetensors` + tokenizer；没有 `safetensors` 的仓库一个权重都不跳。

- **下载可观测**：第一帧在问清单之前就落盘（`phase=probe`）；字节不变也每 2 s 写心跳（区分“慢”和“死了”）；`snapshot_download` 显式带 `cache_dir`；已就绪直接 `done` 不再联网；被杀进程留下的 `running` 帧 120 s 后标 `progress_stale` / `stalled`；失败信封带 `KB_HF_MIRROR_FIRST=1` / `HF_ENDPOINT` 修复路径；`roles=[]` / 未知角色 / `mirror` 大小写与拼错都有明确口径。



**浏览器下载兜底（B 组）**



- 陈旧 `.browser-results.jsonl` 不再被当本轮成功（要求 `ok` 且文件真实存在）；`arxiv-browser` 归一成 `arxiv`（不再全落 `unknown/`）；`.staging` 结果文件与空目录收尾清理；重试轮共用一段 deadline（不再 N×budget）；重复标识符去重；部分成功不再被成功记录覆盖。



**figures / 引用块 / 缓存（C、D 组）**



- `kb_figures` 单篇 `count` 改为库内总数（不被 `limit` 截断），新增 `returned` / `truncated`；`page` 越界与图号未命中分开报文案，不再诱导 `force` 重抽；`Fig. S3` 与 `Fig 3` 不再坍缩；`page="3-5"` / `page=0` 正确解析或报错；`all=true` 的 `docs_missing_file` 如实计数；多篇模式某篇源文件缺失不再 `break` 吞掉后面的文档；坏 PDF + `force=true` 保留旧索引（复核上一轮修法）。

- 缓存命中改写为「耗时 0 ms（缓存命中）」并真正接线；缓存 key 并入 `COUNT(docs)`（加一篇 0 分块文档即失效）；参考文献上下文截断不再切出假数字（`1020–1080 °C`）；速率 `1–10 °C/min` 不再被当区间加粗；`825 ± 5 °C` 整段加粗。



**插件两半**



- **两套 `ctx.jobs` API 同时适配**：0.2.1-rc.5（桌面/GUI，owner=会话 id、`run(handle)` 给 `updateProgress`）与 0.1.2-rc.1（owner=活 Agent、`run()` 无参）；旧实现只认后者，静态半边在 profile 运行时 `start()` 必抛、进度条永久缺失。

- `answer_file.card` 按字符串判（引擎返回字符串，原判对象导致“结论先行卡”整卡丢失）；`state.json` 持久化默认值回填窗口与动态半边对齐；`/kb setup` 改独立子进程（不再占满守护进程单队列）；提问卡超时默认深度 deep→quick（与会话默认一致，显式选深度仍写 deep）；补 `noHitReason` 与无 DOI 的检索链接。



**安装器 / 适配层**



- **修掉 `-Venv` P0**：旧代码装的是 `mcp-server/requirements.txt`（只有 mcp 一条），所以 pip 退出 0 但 `fitz/numpy/faiss/sentence_transformers` 全缺；现在装根 `requirements.txt` → 逐模块复检 → 缺项补装（每步退出码与 `<DSH_HOME>/kb-rag/logs/pip-*.log`）。

- `--models` 真的下 embed+rerank（引擎 `roles` 默认只有 embed）；物化随插件带 `doi_pdf.mjs` / `doi_pdf_browser.mjs`（否则插件形态 `kb_fetch` 静默退化成 urllib）；导出市场不再写空 `KB_RAG_ROOT`；`-Doctor` 真正只读（不再建 venv / 写 python.txt）；`-SkipDsh` 不再强制解析 profile；物化跳过 0 字节 `.dsh-ops-update-*.lock`；`install.cmd` / `install-codex.cmd` 失败退出码从 0 修为 1；MCP 握手版本串不再写死 1.7.0。



##### 移除：无用代码与工具



> 原则：只有**证明零引用**才删；公共 API、兼容别名与逃生口保留。



- 引擎：AST 扫 520 个顶层符号 + 175 个仓库文件词边界 grep，删 **10 个**零引用符号（45 行样例页生成器、47 行从未生效的 `layout="doc"` CSS、`_ans_rgb`、`_SUB_DIGITS` 等）；保留 `_is_oom`（docstring 标“保留旧名”的兼容别名）。

- 插件：删 `CJK_RE`（全仓唯一引用就是定义处）、动态半边的 `evidenceParams` / `filterSchema` 重复实现。

- 适配层：删 `platformName`、`ui.extraSteps`、`paths.serverPyCandidates` 三处死代码；`agents/lib/mcpsmoke.mjs` 的写死版本串 1.7.0 改为读清单。

- 文档：`docs/promo.html` 死链改指 `docs/index.html`；`npm-package/README.md` 的 Tools (10) → (12) 并补 `kb_verify` 行（上一轮）。



##### 测试



- 新增 `tests/suites/s_engine_audit.py`（83 断言，9.7 s，无模型/无网络）、`s_python_resolve.mjs`（50 断言：两半解析顺序、沙箱拒读降级、which 起点补写即时生效、超时默认 quick）、`s_first_install.py`（46 断言：models 失败信封 / 安装器静态契约 / Unattended 三档 / npm 发行面）、`s_unattended.py`（68 断言：批量预算 / 断点语义 / 模型 MUST / guidance 三规则 / budget_s schema）与 `s_web.py`（100 断言：Crossref/OpenAlex/arXiv 解析/去重/部分失败/离线/search_urls/缓存）。

- **终态全套：25 suite / 1140 断言 / 0 失败 / 0 跳过 / 126.1 s**（`python tests/run.py`）。独立验证做了变异测试：向引擎副本注入 9 处“已修”的旧缺陷，15 条断言全部翻红；向两半插件注入旧缓存逻辑，⑫b 两条翻红；无人值守轮又注入 4 处（删 budget 检查 / 把 MUST 降成 optional / 只改单半边 schema）并全部击落。

- 隔离环境实测：DSH 运行时 Python 建 venv（7.9 s）→ pip 装依赖（446 s，`--no-cache-dir`，全模块可 import）→ fresh `HF_HOME` 首次下载（107.7 s，1,232,404,677 B）→ `HF_HUB_OFFLINE=1` 下入库 21.0 s / 检索 11.3 s 成功；tarball 装进全新 profile 1.4 s。



#### 入库实时进度



> 不改库结构、不改分块、不改检索：`SCHEMA_VERSION` / `PARSER_REV` 都没动，老库不需要重灌。

> 改动面只涉及「进度怎么回到界面」：引擎多一个输出参数、两半宿主多一层进度桥、两半客户端多一个订阅。



##### 新增



- **工具卡片里的实时进度条**（`npm-package/lib/client.js` + `plugin/client.js`，同一实现）：`kb_ingest` /

  `kb_zotero` 的卡片订阅**会话层任务**（`ctx.jobs` 的 `rows[sessionId]`，走插槽 `inject` 的 `hooks.jobs`

  → `props.useJobs`），把宿主那行进度解析成数字后画**确定**进度条：

  `[██████░░░░] 37% · 45/120 篇 · 3.4 篇/分 · 剩 22m · 已用 12m · 当前：xxx.pdf`。

  进度就在工具卡片自身，不再要求用户去会话头部「后台任务」面板找。

- **`live_progress_path`（引擎）**：`cmd_ingest` / `cmd_zotero` 接受宿主指定的进度文件，**同步与异步两条

  路径都写**（同步原地写，异步由子进程经 job payload 继承后写），进度体补上 `total` / `current` /

  `elapsed_ms`，收尾写 `status: "done"`。以前 `progress_path` 只存在于异步入库，小批量（≤ 阈值）期间

  宿主读不到任何数字，卡片只能转圈。

- **进度任务覆盖同步路径**（`npm-package/lib/index.js` + `plugin/host.js`）：每次真实入库（`kb_ingest` /

  `kb_zotero`，`metadata_only` / `dry_run` 除外）先起一个 `kind=kb-ingest|kb-zotero` 的会话层任务，再把

  `live_progress_path` 交给引擎，按 500 ms 把进度推给 `job.updateProgress(line)`；逐篇明细走

  `job.append(..., {channel:'log'})`（模型不可见、不吃 token）。异步入库仍把 `progress_job` 写进结果，

  卡片据此精确对上任务；引擎的 `.kb-jobs/<id>.result.json` 一出现就收尾（completed/failed + totals）。

- **动态半边用 `fs` 服务读进度文件**（`plugin/host.js`）：沙箱没有 node 的 `fs` 模块，改用

  `ctx.get('fs').resolve + readText`（可选查询，不写进 `inject`，缺服务时退回「没有进度条但入库照常」）。

- **客户端惰性探测 `jobs`**：`ctx.get('jobs')` 在每次插槽注入时再问一次（动态沙箱里 `apply()` 可能早于

  服务就绪），拿到就缓存、拿不到就返回 `undefined` —— 四张卡片不会因为可选服务缺失一起消失。



##### 验证



- `tests/suites/s_progress_job.mjs`（新）：假引擎 + 假 jobs + 假 fs，覆盖同步入库进度行 / 异步入库

  `progress_job` + 结果文件收尾 / 动态半边 fs 读文件 / 无 jobs·fs 退化 / `kb_zotero` 同通道，22 条断言。

- `s_client_half.mjs` 扩 8 条：两半卡片都能画出 `37%`、`45/120 篇`、当前文件、速率与 ETA，任务结束时

  按 `progress_job` 显示终态统计，没有任务时退回计时器且**不伪造**百分比。

- `s_functional.py` 扩 4 条真实引擎断言：`live_progress_path` 同步路径写文件且收尾 `done`；异步路径

  子进程继续写同一份文件（`total≥26` 且收尾 `done`）。

- 全套 `python tests/run.py` 通过。



#### 真实插图 + 引用块 / 参考文献



> 这一批是两个对话（真实插图 / 引用块 + 参考文献），开发时记作内部批次「1.8.0」：

> 图那一半把库结构推到 v5，引用块那一半只改输出格式（输出格式 v3），两者互不依赖。

> 下面先是那两个对话，再是按主题归位的七块（原「批 1–5」「首装」「多 agent 适配层」）；

> 条目正文逐字未改，只把内部标题降了级。



##### 对话一 · 真实插图（对话贴图）



> 库结构 v4 → **v5**（`figures` 表，纯加法，老库不重建）；引擎 `VERSION` 3.6.0 → **3.7.0**；包版本 1.7.0 → **1.8.0**。

> 不需要重灌：老库的图由 `kb_figures({all: true})` 补，或下次入库该 PDF 时顺带抽。



###### 新增



- **`figures` 表（库结构 v5）与抽取器**：`kb_engine.py` 找两类候选——内嵌位图（`get_image_info`，

  ≥90×60 pt）与矢量图形聚类（`cluster_drawings`，≥100×80 pt）——按面积从大到小排序、按包含关系

  去重（位图和它自己的矢量聚类会重叠），每页最多 `KB_FIG_PER_PAGE` 张。裁切框各向外放 4 pt 且不出页，

  按 `KB_FIG_DPI` 渲染，长边超过 `KB_FIG_MAX_PX` 用 LANCZOS 缩，剥掉上下无墨的空白带后落盘

  `<库根>/figures/<doc_id>/p012-f1.png`；PNG 超过 `KB_FIG_PNG_MAX`（默认 260 000 字节）转 JPEG q86。

  图注（`Fig.` / `Figure` / `Table` / `Scheme` / `图` / `表` 开头）从图**下方**紧邻的文本块转录，

  没有就找上方，写进 `figures.caption`；`label` 归一成 `Fig 3` / `Table 2` / `图 1`。

- **抽取时机**：`kb_ingest` 入库 PDF 时顺带抽（`KB_FIGURES_INGEST=0` 可关，赶着灌库时用）；

  老库、换机、或入库时关掉的，用新命令 `figures`（工具 `kb_figures`）补，`all=true` 全库补。

  **老库不必记新命令**：增量入库的 `skipped` / `duplicate` 两个分支现在会检查 `figures` 表——

  这篇没有图就顺手抽（有行就只付一条 `COUNT`），所以“重跑一次指向同一批目录的 `kb_ingest`”

  就等于补图；换路径重新入库同一份 PDF（同 sha256）也走 `duplicate` 分支把图补到**原 doc_id**

  上，不会多出一篇重夦文档。实测：老库重跑 → `status=skipped`、本次补 3 张、`totals.figures=3`；

  再跑一次补 0（幂等）；换路径重入库 → `duplicate`、图落回 doc 1。

  单篇有 `KB_FIG_BUDGET_S`（90 s）时间预算与 `KB_FIG_PER_DOC`（60 张）总量上限，超了记

  `truncated`，已抽到的部分照常入库。抽取失败不抛错（配图不该拖垮入库），错误只记在该文件的

  `figures_error` 里。

- **内容变了会重抽**：同一路径的 PDF 换了版本（sha256 变化 → `status=updated`）时会强制重抽图，

  否则库里继续显示旧 PDF 的图（图与正文对不上，比没图更糟）；`rebuild=true` 与元数据刷新都

  **不**重抽（图没变就不白花 0.2–3 s/篇），要按新参数重裁就用 `kb_figures({force: true})`。

- **没图的篇目现场生成**：检索结果里若命中篇目在 `figures` 表里**一行都没有**，evidence 会带

  `figures_hint`：能抽的写 `kb_figures({doc: N}) 可现场生成（单篇 0.2–3 s）`，源 PDF 已不在原路径的

  写「先找回文件再 kb_ingest」；「有图但这页没命中」写「可看全篇 N 张」。三个渲染面都印一行

  `↳ 这篇还没有插图：…`，`guidance.js` 新增 `figures-missing` 规则（只在答案确实需要图时才让模型

  花那 0.2–3 s）。实测：同一 query 里命中 4 条 → 2 条给「可看全篇 23/9 张」、1 条给「源 PDF 已丢失」、

  1 条直接带 2 张图。

- **按需重跑哪一片（不碰全库）**：`kb_figures` 的 `doc` 可以是逗号分隔的多个（`"282,210"`），

  `path` 可以直接给**目录**（该目录下所有库内 PDF），引擎侧也接受 `docs: [id, ...]` 数组；

  一次处理多篇时返回 `mode: "batch"`（逐篇 `docs[]` + `count` 库内总数 + `returned` 本次返回张数），

  渲染面统一印「批量 N 篇 · 库内共 C 张 · 本次返回 R 张」，每篇最多印 2 张，其余用 `doc=<id>` 单取。

  入库侧同理：`kb_ingest({paths: [文件或目录], force: true})` 只强制重灌这几篇，`rebuild: true` 才是全库。

  实测：`doc="282,210"` → batch 2 篇 / 库内 26 张 / 返回 4 张；`path="…/PDF file test"` → 该目录 2 篇。

- **检索结果新增 `figures` 字段**：`kb_search` / `kb_rag` 的每条 evidence 追加

  `figures: [{page, label, caption, path, url, md, w, h, bytes}]`，条数上限 `KB_FIG_LIMIT`（默认 2）。

  `md` 是现成的 `![图注](<绝对路径>)`，模型原样贴进回复，DSH 客户端按路径就地渲染。挑图的打分：

  正文里的 `Fig. N` 命中该图号 +100，证据页码落在图上 +50，都不命中就不挂（宁可不贴，也不把

  无关的图当证据）；没页码也没图号的块只能靠图号，连图号都没有时整字段省略。

- **新工具 `kb_figures`**：`doc`（id 或标题片段）/ `path`（库内 PDF 路径）二选一定位，

  `all=true` 全库补图；`page` / `label` 过滤，`limit` 上限（1–30，默认 8），`force=true` 重抽。

  默认幂等：图已在库里直接返回、不重抽，可反复调。回包带 `matched_by`（`id` / `title` / `path` /

  `all`）与 `extract`（本次实际抽了几张、哪篇被预算截断、哪几条路径已失效不再算错误）。

- **`kb_stats.figures`**：`{files, docs, dir}`——已落盘张数、覆盖篇数、图目录；`files: 0` 表示还没跑过

  `figures`，这时检索结果不会挂图。只统计索引与磁盘，不触发抽取。

- **生命周期**：`clear` 删图文件（响应里 `cleared_figures`），`dedup` 删掉被去重文档的图行与图目录，

  避免 `figures/` 永久累积已删文献的图。

- **引擎命令 `figures`**：`serve` 与 CLI 同一张 dispatch 表，参数与工具一致。



###### 设计取舍



- **图落盘、按路径取图，不把 base64 塞进工具结果**：一张 150 KB 的图 base64 之后是**二十万字符**，

  塞进工具结果等于把一次检索的上下文全烧在图上；客户端按路径惰性取图是零 token，还能缓存、放大、

  另存。代价是图必须与库同机——表里存的是**相对库根**的路径（`figures/<doc_id>/p004-f1.png`），

  库目录整体搬家/同步后仍然可用，绝对路径由引擎在返回时拼。

- **抽取只在入库与 `figures` 命令里做，检索路径只读索引**：`_attach_figures()` 只查 `figures` 表

  （一次检索里同一篇只查一次，命中就拼路径），没有就整字段省略。quick 检索本来在亚秒级，

  90 s 的抽取预算不可能出现在这条路上——**检索因为它变慢就是回归**。

- **只收「有图注」或「足够大的内嵌位图」**：候选过三道闸——面积 >85% 页面的（整页扫描件、通栏

  底色）丢；既没有图注、面积又 <8% 页面的丢；没有图注的**矢量聚类**直接丢。不挡的话实测每页

  多出 2–3 张垃圾图：页眉 logo、装饰横线、公式碎片。宁可少贴一张，也不能让回复里出现一张

  不知从哪裁来的色块。

- **代价（如实记录）**：PNG 超限只**转一次** JPEG、不再迭代降质量，随机噪点这类极端图仍可能偏大

  （实测 900×700 噪点 → 约 476 KB；真实插图的线图、显微照、谱图远小于此）。图注识别有距离阈值

  （默认 26 pt），图注离图更远时认不到，此时只剩「位图足够大」这条兜底，`label` / `caption` 为空，

  检索侧也无法按图号匹配。没有文字层的扫描页抽不到「有图注」的区域，整页扫描图按设计丢弃。



###### 测试



- **合成 fixture（4 页，石墨烯 CVD 题材）**：`Fig. 1` 带图注的位图、页眉小 logo + 无图注矢量图、

  一张无图注的大位图、一张随机噪点位图。`extract_figures` 一轮 **3 张 / 约 0.24 s**：图注转录正确

  （`label: "Fig 1"` + 整句 caption），页眉 logo 与无图注矢量图按预期丢弃，噪点图 PNG 超限后落成

  `.jpg`。第二轮 `added=0, skipped=3`（幂等）；`force=true` 重抽仍是 3 张。

- **`cmd_figures` 四种定位**：`doc=1` → `count=3, matched_by=id, extract.added=0, 3 ms`；

  `doc="graphene"` 走标题片段（`matched_by=title`）、`path=<PDF>` 走路径（`matched_by=path`）、

  `page=4` 只回第 4 页那张；不带任何定位参数 → `ok:false`，报「需要 doc / path / all 三者之一」。

- **`kb_stats` 与生命周期**：`figures` = `{files: 3, docs: 1, dir: <库根>/figures}`；`clear` 之后

  图文件归零（`cleared_figures`），空目录保留；`schema_version` 读到 5。

- **文档侧**：`grep -n "11 个工具\|11 tools\|11 个模型工具" README.md README_CN.md QUICKSTART.md agents/*/README.md`

  无残留（当时工具数 12）；示例全部石墨烯题材，DOI / 作者 / 路径均为占位。





##### 对话二 · 引用块 + 参考文献（输出格式 v3）



> 只改**输出格式与渲染**：不动库结构与分块，老库不需要重灌。编号＝evidence 的 1 基下标，

> 正文引用块 `[n]`、末尾「参考文献」`[n]`、HTML 页上标 `[n]` 三处同源，模型不重排。



###### 新增



- **`reference_block`（引擎）**：`_search_core` 在**写缓存之前**把本次 evidence 拼成「## 参考文献」——

  `**[n]** 题目 · 期刊 · 年份 · 作者 · DOI` 一行，下一行是来源段落的上下文（`context`，缺则

  `quote` / `snippet`），数值 + 单位（含 `1020–1080 °C` 区间）用 `**…**` 加粗，`flags` 含推断标记时

  补「原文推断表述」。三层渲染器原样打印，避免三处各拼一套而漂移。

- **三层渲染同时落地**：DSH 两半（`npm-package/lib/index.js` 的 `pushRefBlock`、`plugin/host.js` 的

  `withRefs`）与 MCP（`engine_client.py` 的 `_push_refs`）都把这块贴到工具结果末尾，quick / deep

  两条返回路径都覆盖。

- **提示层（`guidance.js` → `plugin/host.js` 镜像）**：调用纪律第 7 / 8 条改写为「引用块 +

  `## 参考文献`」，正文句末引注改成**上标数字**（Unicode `¹ ² ³`，不写 `[1]`），新增

  `reference-block` 结果规则（每次检索都提醒，不节流），`DETAIL_QUOTE_RULE`

  与意图自检第 ② 项同步；`answer` 格式速查补一行「`refs` 与参考文献同号」。

- **物理量符号斜体**：上下文里的 `Tc` / `Tg` / `Eg` / `Hc` 等按排版惯例写成变量斜体、角标正体

  （HTML：`<i>T</i><sub>c</sub>`；markdown 只能做到 `*T*c`——聊天没有下标语法，Unicode 也没有下标 c）。

  用白名单而不是通用识别：`It` / `In` / `At` / `We` 与 `Tc` 长得一样，通用规则必然误伤正文。

- **排版令牌（`_ANS_TYPE`）**：引用块的字体/字号/行高/对齐收敛成一张表，`_ans_type_css()`

  渲染成 CSS 变量并排在样式表最后；新增 `tools/kb_type_preview.py` 出样张（改风格只改那张表）。

  原文段落默认走论文正文栈（Times / 宋体）、两端对齐。

- **聊天引用块字体（CSS 注入）**：宿主 markdown 不支持内联 HTML，`client.js` 在 `apply()` 注入

  `[class*="_markdown_"] blockquote` 的窄规则（论文正文栈 + 两端对齐）；标题栏 `kb` 旁的「字」按钮

  可即时开关（写 `localStorage['kb-rag.chatFont']`，默认开）；

  作用于所有 markdown 引用块（CSS 无法按内容挑选），正文/代码/表格不受影响。

- **化学式自动转下标**：参考文献上下文里的 `C2H4` / `CH4` / `CO2` 转成 `C₂H₄` 等，用 Unicode 下标（`_chem_subscripts()`，只命中「元素符号+数字」重复 ≥2 组的 token；`900 °C` / `Fig. 2` / `Cu(111)` 不动）。

- **参考文献条目拆两行**：题目单独一行，`**期刊** · **年份** · 作者 · [DOI](…)` 另起一行

  （行尾两个空格＝markdown 硬换行，模型整段照抄时不丢；HTML 页本来就有 `.ev-t` / `.ev-m` 两层）。

- **引用块就地写出处（`cite`）**：evidence 新增 `cite` = `首作者 · 年份 · 期刊`（`_cite_short()`；缺项省略，无作者写「未署名」），提示层第 7 条据此把引用块格式改为 `> **[n]** ❝ 逐字原句（<cite> · §章节 · p.页码）`。此前引用块只有 `[n]` 与章节，读者必须翻到末尾参考文献才知道 `[n]` 是谁（用户实测反馈：「没在信息中看到哪个是引文带来的」）；标题与全部作者仍只留在参考文献里，不占正文。

- **参考文献的原文行改用 `↳ `（不再是 markdown 引用块）**：插件注入的论文正文字体只作用于 `blockquote`，而题目行 / `**期刊** · **年份**` 行是普通段落 —— 用 `> ` 会让**同一条**参考文献内部出现衬线/无衬线两种字体（用户实测：「参考文献部分字体咋不一样」）；更糟的是 blockquote 的 lazy continuation 会把紧跟其后、没有空行分隔的 `[1]` 整条吞进引用块，从第二条起才恢复。`↳` 保留「这条引自哪段原文」的从属关系，整块字体一致；正文引用块（`> **[n]** ❝ …`）不受影响，仍是论文体。

- **期刊名入库即抽 + Crossref 回填（`meta_fix`，引擎 3.7.0 → 3.7.1）**：`extract_meta()` 以前把 `journal` 初始化为 `None` 后**从未赋值**，于是 `kb_ingest` 建的库这一列恒为 `NULL` —— 参考文献只能写「期刊未记录」、引用标签 `cite` 退化成「作者 · 年份」（`docs/BACKLOG.md` §2.8 记的已知缺口）。现在离线抽三条高置信线索：PDF `/Subject` 的「刊名, doi:…」前缀、XMP 的 `prism:publicationName`、首页/文档头的「刊名 卷, 页 (年). DOI …」引证行（`_journal_from_meta` / `_journal_from_text`，过 `_journal_sane` 闸门）；抓不到再走新增引擎命令 `meta_fix`（Crossref 按 DOI 反查，**只填空字段**、离线/失败记 `skipped`、支持 `dry_run`、改完清响应缓存）。实测本机 6 篇：离线命中 3 篇，`meta_fix` 6.0 s 补齐全部 6 篇；`filters.journal` 与"同期刊"信号不再恒空转。

- **`§` 加中文说明**：检索结果的说明块里多一行「`§` 是节号（U+00A7，读作「节」）：`§Abstract` = 摘要节、`§Methods` = 方法节」——用户实测直接问过「这个神秘符号是什么」，此前只能靠模型临时解释；`docs/OUTPUT-FORMAT.md` 与提示层同步。

- **期刊为空时不许模型猜**：结果说明在存在空期刊来源时补一句「那是元数据没抓到，**不要自己补刊名**」，并指向 `meta_fix` / `tools/kb_fix_meta.py`。

- **强制重灌不再洗掉权威元数据（引擎 3.7.3）**：`rebuild=true` 会重跑 `extract_meta`，而 Crossref 的 `journal`、

  Zotero 的 `doi/journal/publisher` 都不在 PDF 正文里 —— 旧实现无条件写这八个字段，一次强制重灌就把它们抹成 `NULL`

  （实测 2026-12-07：重灌后 `Carbon` / `Example Journal` 等期刊名消失，`meta_fix` 才补回来）。现在与

  `metadata_only` 同一口径：新增 `_keep_nonempty()`，新值为空则保留旧值，新值非空仍可覆盖（重解析与纠错照常生效）。

  单测：`s_cite_block` 的「权威元数据不被空值洗掉」。



- **修一个静默丢数据的 bug：图抽取失败会把整篇入库回滚（引擎 3.7.5）**：`extract_figures()` 的 except 里是

  `db.rollback()` —— 它回滚的是**调用方（入库）尚未提交**的 docs/chunks/vecs。实测现象：`kb_ingest` 返回

  `added=2 / chunks=61 / vectors=61`，但库里一行没有、文件 mtime 也没动（同一连接 `total_changes=85`、

  `SELECT COUNT(*)` 仍是旧值）。现在图抽取用 `SAVEPOINT` 圈住自己的写入，失败只 `ROLLBACK TO` 这一段；

  失败在 savepoint 之前则什么都不回滚。图抽取失败原因本来就会进 `files[].figures_error`（不再静默）。

  回归测试：`s_cite_block` 的「图抽取失败时正文与 chunks 照样落库」——把修复回退后该断言会红（docs=0）。

- **`kb_stats` 不再给「假建议」（引擎 3.7.4）**：整篇不可检索要分两种 —— 「解析把整篇判成参考文献列表」（rebuild 能修）

  与「**记录路径的源文件已搬走**」（rebuild 也修不了，白跑全库）。实测用户库里 2 篇 30/19 块的文档 `MAX(weight)=0`，

  `kb_stats` 却建议「rebuild=true 全量重灌」，而它们的 PDF 早已移出原目录。现在 stats 新增

  `missing_files` / `missing_sample` / `health.blind_docs_missing`，渲染层据此改口径：源文件缺失时明确说

  「把文件找回后用**新路径单独入库**（旧记录可删）」；另加一行独立告警「N 篇文档的记录路径已不存在」

  （这类文档抽不了插图、也修不了）。`docs/skills/kb-library-diagnosis` 补了单篇重灌流程。

- **新增 3 个 skill（`kb-release` / `kb-metadata-repair` / `kb-library-diagnosis`）与 `tools/sync-skills.mjs`**：

  这三个月里反复手做、每次都从头想的流程，现在有载体了——

  `kb-release`（版本对齐 → 双份引擎 → 全量测试 → pack 后 76 文件核对 → 脱敏 → 发布 → 装后三项验证）、

  `kb-metadata-repair`（classify 离线 → meta_fix Crossref → metadata_only → 最后才 rebuild，含"rebuild 会洗掉权威值"这个实测坑）、

  `kb-library-diagnosis`（先对齐`库根:`，再判队列阻塞，禁用 taskkill 的原因）。

  作用域写在 front-matter：通用 skill 默认进 2 个宿主包，`kb-release` 是维护者流程（`hosts: none`，只进 DSH 会话级）；

  `dsh: true` 让"新机器跑一次 `node tools/sync-skills.mjs`"就能复现 `~/.dsh/skills/`。`--check --repo-only` 进 `s_static` 守卫。

- **再补 5 个 skill（维护者/DSH 专用，均 `hosts: none` + `dsh: true`）**：`kb-consistency-sweep`（改一处要同步哪些面：提示层/工具描述/MCP/4 份 README/7 份 docs/manifest/守卫，附可执行 grep）、

  `kb-test-contribution`（SUITE 元信息、ctx API、免模型夹具、五条守卫、EOL-联网-依赖本机三个坑）、

  `dsh-session-forensics`（转录位置与事件类型、父子会话关联、GBK 控制台坑）+ 新工具 `tools/dsh-session-dump.py`、

  `kb-onboarding-only-dsh`（解释器解析顺序、专用 venv、`python.txt`、模型 1.15 GiB 与镜像、`/kb status` 验收）、

  `kb-host-adapter`（host-cli vs files 两种 strategy、adapter.json 三段、dry-run→装→doctor、按条目枚举的适配器要三处齐改）。

  合计 12 个 skill：7 个进宿主包（`kb-rag` 路由 + 6 个通用），5 个维护者/DSH 专用只进会话级。

- **第 9 个 skill `kb-answer-quality`（答案验收契约，进宿主包）**：把"三问"（这句是谁说的 / 数字和原文一致吗 / 这是原文还是你的推断）落成五条硬格式（引用块 `[n] ❝ <cite> §`、正文上标 `¹²`、`## 参考文献` 整段照抄、`source_note` 与 `stats_line` 逐字照抄、`§`=节号且书用出版社）+ 数字纪律（逐字引 `quote`、禁跨文献拼因果、分歧并列、语义不套量纲）+ 推断三层 + quick/deep 粒度 + 8 条交付前自检 + 翻车对照表。

  非 DSH 宿主尤其需要它：`mcp-server/` 的工具 docstring 不承载 guidance.js 的规则 7–9。

- **多工作区隔离：引擎守护进程按工作区根分桶 + 读类命令绕过长队列（引擎 3.7.2）**：以前只有一个

  `daemon` 变量、身份取**会话** cwd，root 一变就 `terminate()` 旧进程 —— 子代理建在仓库里、主会话建在

  父目录 `workspace/` 时，两边交替调用等于每次杀进程再拉起，既慢又会**打断在跑的 ingest**，而且两边

  读写的 `.kb` 不是同一个（实测：仓库 `.kb` 6 篇 vs `Desktop\workspace\.kb` 483 篇，表现为「入库说新增 2、

  `kb_stats` 还是 6」，用户原话「实测经常卡在 kb_stats」）。现在：

  - 守护进程按 `normRoot(工作区)` 分桶（`Map`，最多缓存 3 个空闲的，LRU 只回收空闲且队列已空的；

    正在跑 ingest 的绝不回收），切换工作区不再杀进程；

  - `kb_stats` / `kb_state` 在引擎忙时改走**一次性子进程**（`python kb_engine.py stats '{"kb_root":"…"}'`），

    不再排在 30 min 的入库队列后面；为此引擎 `main()` 新增 argv JSON 支持（宿主不必关闭 stdin 管道）；

  - `kb_stats` 新增回显 `kb_root`（绝对路径），工具卡片同时打印 `数据库:` 与 `库根:`；

  - cwd 取不到时的降级路径会写宿主日志（以前静默退到插件包目录，入库会落进一个谁也找不到的 `.kb`）。

  - 回归守卫：`s_static` 断言两个命令分发表（serve 循环 / 一次性调用）命令集一致 —— 本轮就因给 serve 表

    加 `meta_fix`/`classify` 时挤掉了 `verify`/`figures`，导致 `kb_verify` 报 `unknown command: verify`。

- **书的处理（`doc_type` / `publisher` / `venue`，库结构 v5 → v6）**：书没有刊名，硬套期刊槽位就是「期刊未记录」；书的年份又只写在版权页（第 2–3 页）而不在首页 —— 用户实测截图里两本书就是这样（`期刊未记录 · 年份未记录`）。现在：`docs` 新增 `doc_type`（`book` / `book_chapter` / `article`）与`publisher`，evidence 新增 `venue`（期刊槽位：论文=刊名，书=出版社，无出版社写「图书」）；渲染层（聊天来源行 / 参考文献 / HTML 答案页 / 工具卡片）统一读 `venue`，书不再显示「期刊未记录」。

  - **离线判据**（保守）：文件名带 Z-Library/LibGen 标记、版权页出现 ISBN、或「页跨度 ≥ 120 且既无刊名也无 DOI」；出版社先认品牌名白名单（Springer / Wiley-VCH / McGraw-Hill / 机械工业出版社…），再退版权行 `© YYYY <Xxx> Verlag/Press`。

  - **年份**：`read_first_page()` 多读第 2–3 页进 `_front_text`，书的年份取版权页 `© YYYY`（实测 2017 从缺到有）。

  - **老库（PDF 已搬走）**：新增引擎命令 `classify` —— 只读库里已有分块文本，补 `doc_type`/`publisher`/空着的`journal`/`year`，完全离线；实测 483 篇里标出 12 本书（Springer / Wiley-VCH / McGraw-Hill / Cambridge University Press…），其中两本：`Handbook of Two-Dimensional Materials → book · Example Press · 2016`、`Graphene Growth and Characterisation → book · Example Press · 2017`。

  - **Crossref**：`meta_fix` 现在把 `type` 映射成 `doc_type`、把 `publisher` 落库；书的书名不再被当成刊名写进 `journal`（章节的 container-title 就是书名）。Zotero 迁移同样带上 `publisher` 与 `itemType`。

- **HTML 答案页**：`知识库来源` → **参考文献**（`<section id="refs">`），每条带 `id="ref-<n>"`、

  期刊 · 年份 · 作者、上下文（`.ev-q` + `<span class="hl">` 数值高亮）与推断 chip；`_answer_evidence`

  透传 `quote` / `context` / `flags`（以前只有 `snippet`）。

- **工具调用卡片看得见在查文献**：引擎响应新增 `library_docs`（每次检索一次 `COUNT(*)`）；

  `sourcesMeta`（DSH 两半）投影 `query` / `library_docs` / `n_docs`，`sources[]` 补 `journal` 与 `page`；

  卡片标题改为 `kb-rag 访问文献 · N 篇`，第二行 `检索：<query> · 库内 318 篇 · 本次访问 N 篇`，

  每条来源 `[n] 标题` + **期刊斜体（`styles.journal`）、年份加粗（`styles.strong`）**、首作者/§章节/页码灰字；文本通道的

  元信息行同步追加 `库内 N 篇`（DSH 两半 + MCP）。`kb_verify` 也有了卡片投影（`verifyMeta`：按 claim 的

  `locator` 去重成「核对原文 · N 篇」，标题与 `kb_search` 的区分开，免得把核对说成检索）。

- **本地 PDF 走侧栏**：`sourcesMeta` 的每条来源带文档绝对 `path`（只走 UI 通道，不进模型文本）；

  客户端在宿主注入 `openFile` 时把标题变成按钮，点击调 `openFile(path)` 在右侧文档预览打开，

  DOI 退成标题旁小链接；无本地文件时标题才是 DOI 网页链接。markdown 正文不支持这条路

  （DSH 的链接白名单只有 http/https/mailto），正文里的参考文献条目保留 DOI 与 Zotero 入口。

- **来源声明带数字（`source_note`）**：回答最后一行不再是固定文案，改由引擎按本次检索拼好

  「以上内容全部由 kb-rag 查询本地文献库中 318 篇文献整理：其中主题相关 12 篇，高度相关 3 篇。」

  ——`related_docs` = 最佳块分过地板（0.10）的文档数，`highly_related_docs` = 过 `KB_MIN_RERANK_HIGH`

  （0.65）的文档数；quick 没跑精排就只报主题相关篇数并注明原因（RRF 融合分无绝对含义，不硬拆）。

  三层渲染器（`pushLastLineNote` / `pushSourceNote` / `_push_source_note`）都把这句打在结果最后。

- **耗时拆分（`timing`）**：响应新增 `load_ms` / `recall_ms`（嵌入 + 关键词 + 融合，含嵌入推理）/

  `rerank_ms`（cross-encoder 推理；没跑精排时是 **null** 而不是 0）/ `total_ms`（与顶层 `ms` 同值）。

  卡片元信息写成 `检索 412ms · 精排 280ms`，工具文本与 MCP 追加 `召回 Xms · 精排 Yms`，

  HTML 页脚 `检索 1.2 s · 召回 120 ms · 精排 280 ms · 渲染 9 ms`。

  注：LLM 生成本身不在工具视野内（工具先于生成返回），DSH 自己按轮次显示。

- **来源声明里的 kb-rag 变成仓库链接**：`_source_note()` 输出

  `[kb-rag](https://github.com/Breeze136/dsh-kb-rag)`（常量 `KB_REPO_URL`），聊天里是可点的高亮链接；

  HTML 答案页用 `_ans_note_html()` 把同一条 markdown 转成 `<a>`（只放行 http(s)），两个面都能点。

- **来源声明补检索规模**：`source_note` 凝练成一行

  `检索 1 次 · 扫描 23,680 块 · 精排 1 轮；主题相关 12 篇（高度相关 3 篇），耗时 1.2 s`

  （召回通道与精排候选池留在 `stats` 里给卡片用，不进句子）。

  数据来自响应新增的 `stats`（`channels` / `channel_label` / `scanned` / `pool` / `reranked`）；

  「本轮第 N 次检索」由宿主 `bumpQueryNo(exec)` 计数、随请求 `query_no` 传入，引擎不猜次数；

  缓存命中写 `检索耗时 0 ms（缓存命中）`。



###### 测试



- 新增 `s_cite_block`（fast，无模型）：纯函数（区间合并 / 转义 / 作者收口）、search 与 rag 的

  `reference_block`、无命中不造空标题、HTML 小节与上标同号、三层渲染器与卡片投影的漂移守卫

  —— 62 条断言全过。





##### 数据正确性：缓存身份 / 引用区终止 / 过滤校验 / 失败口径（原 `批 1`，2026-11-29）



> 与下面两块同批未发布。每一条都先写复现脚本（临时库），改完再跑同一脚本；

> 慢用例（refs_real / cites_real）另做了「原始 1.7.0 + 同语料」的 A/B。



###### 修复



- **查询缓存跨库串结果**：`_search_core` 的 cache key 里只有 query/参数/阈值/向量数，

  没有库身份；同一个 serve 进程按 `kb_root` 切库时，两库块数/向量数相等就会命中另一库的

  响应（实测：B 库返回 A 库标题且 `cached=true`）。key 首部并入 `PRAGMA database_list()`

  的库路径与嵌入模型名。

- **响应缓存永不失效**：`_invalidate_caches` 只清语料/BM25/中文占比/质心，没清 `_MEM_CACHE`

  （存的是整个响应，含 title/authors/doi）。实测改标题后同进程检索仍返回旧标题且 `cached=true`。

- **`metadata_only` 把分块级陈旧洗白**：`_refresh_meta_file` 以前无条件把 `indexed_with`

  盖成当前 `PARSER_TOKEN`（实测 rev4→rev5、chunks 一字未变，`stale_docs` 归零）。现在不动

  该列，直到真重潌。

- **References 吞掉其后的 Methods**：`_find_ref_index` 以前把标题之后全部段落标 weight=0。

  现在阶段 1/2 在「文末标题行」处终止；判据是**窄白名单**（Acknowledgements / Author

  contributions / Data availability / Extended Data / Competing interests …）+ 行长 ≤60、

  不带年份/doi/et al/pp./vol.。Methods 本身不认（"Methods in enzymology, vol. 5" 是条目）。

  真库 A/B：条目/命中率与原始 1.7.0 一致（4075 vs 4077）；合成 Nature 版式下 Methods 从

  weight 0 恢复为 1.2。

- **空实词查询击穿整次检索**：`keyword_ranking` 在无实词时把说明字符串放在 `best_term` 槽，

  `make_snippet(text, best_term[i])` 在 i≥len 时 IndexError。现在返回 `([], [None]*n, note)`，

  说明进 note。

- **year 过滤器静默丢弃**：`"2020-2022"` 不匹配正则就 `continue`（整库参与检索，"2020-2022 年的

  工作"会拿到 1998 年文献）。现在支持区间（BETWEEN）、非法值报 ValueError；非字符串 filter

  也没能再抛 AttributeError。

- **depth / mode 非法值静默降级**：`depth="Deep"` 在引擎侧回退到 quick（实际 Top-2、无精排），

  MCP 侧也不校验。现在引擎 `_depth_of` 报错；MCP 新增 `_resolve_depth` / `_resolve_mode`

  （大小写归一，非法值报错）；错误信封不再被 `resp["ok"] = True` 覆写。

- **MCP 失败被渲染成成功**：`render_ingest` / `render_fetch` 不判 `ok`，`paths is required`

  被印成「**入库完成** · 失败 0」、空 identifiers 印成「**下载完成** · 0/0 篇」。

- **`kb_fetch` 入库到第三个库**：`"kb_root": kb_root or None` 不走 `_root()`，引擎当相对

  路径解析 → 落在服务进程 CWD 的 `.kb`。

- **MCP 参数类型过窄**：`year: str` 拒绝整数年份（宿主传 2024 直接 pydantic 报错），

  `depth/mode=None` 也硬失败；改为 `str | int | None` / `str | None`，缺省由 resolver 补齐。



###### 测试



- `s_bm25`：空实词契约改为 `(ranked, best_term, note)`，并断言 `best_term` 是逐行术语表。

- 慢用例基线已陈旧（refs/cites 在**原始 1.7.0** 上也红）：条目基线 16929、实际 4077；

  「解析失败 0」实际 207；文档 89/155 无任何可检索分块——与本批改动无关，已在报告里标注。



##### 答案页安全与鲁棒（原 `批 2`，2026-11-30）



> 每条先用恶意/脏信封复现（能执行、能抛异常、能画错），改后同一脚本复验；新增

> `tests/suites/s_answer_safety.py`（22 条断言）锁死这些行为。



###### 修复（安全）



- **`theme.css` 的 `</style` 转义只挡小写**：`</StYlE><script>…</script><style>` 能冲出

  `<style>` 注入脚本，且 `selfcheck` 返回空。改为 `re.sub(r"</(?=style)", r"<\\/", flags=re.I)`。

- **`_ans_sup(refs)` 整块直通**：`refs:["<img src=x onerror=…>"]` 原样进页面。每个编号

  现在过 `_ans_esc`。

- **`layout` / `template` 直拼 `<body class>`**：能注入事件属性（实测

  `<body class="layout-card" onmouseover="alert(2) tpl-x" onload="alert(1)">`）。

  `layout` 收窄到 `card|doc`，模板名只保留 `[a-z0-9_-]`。

- **`selfcheck` 新增内联脚本白名单**：只允许引擎交互脚本 1 段 +（仅公式页）MathJax head

  的 3 段，其余 `<script>` 一律报“疑似注入”。

- **`selfcheck` 对公式页假报“外部依赖”**：MathJax head 里的 `https://` 被第二段扫描

  咬到自己。现在先剥掉 head 再扫，并把 `url(` / `@import` 改成大小写不敏感。



###### 修复（数值与展示）



- **`_ans_fmt_num` 对 inf / 次正规数抛异常**：`inf → OverflowError`、`5e-324 → ZeroDivisionError`，

  一条脏数字就让整页消失。现在 `±inf/NaN → "—"`，极端值走 `%.0e`。

- **`$2.5\times10^{4}$` 被解析成 2.5**：解析前先跑 `_ans_tex_to_text`（`\times→×`）并拾平

  `10^{4}`；现得 25000。

- **区间值被当成中点**：区间条改看 `is_range/lo/hi`（旧分支靠 `len(nums)>=2`，而 nums 只

  留中点，是死代码）；条内标签、`vstats` 的“最高”也取上界。1020–1080 °C 不再显示成 1050。

- **负值条宽度恒 0**：`vhi > v * 1.02` 对负数恒真。现在用相对阈值，轴也改成包含负区间，

  全负数据集不再画成 0..|max|。

- **图表单序列写法必崩**：`{"values":[4.5,8.7]}` / `{"series":[10,20]}` 会把裸数字直接

  传给 `_ans_chart_series` → `TypeError`，整页丢失。现在先归一成单序列。



###### 修复（类型归一与校验）



- **`dispute` / `qa` / `deriv` 不做类型归一**：单个 dict 或字符串项 → `AttributeError` 丢页。

  三处入口都改走 `_ans_as_list` 并对非 dict 项兑底。

- **`_ans_validate` 自身被打挂**：混合类型 refs（`["1",0]`）的 `sorted` 抛 `TypeError`；

  `summary_refs` 完全漏校。现在排序键退化成 `(类型名, 字符串)`，并校验 `summary_refs`。

- **demo 重构漏拼的 CSS 层**：`.cellbar`（表格格内条宽度恒 0）、`.skip`（每页常驻

  “跳到正文”）、`body.layout-doc`（doc 版式无效）。补 `_ans_CSS_COMPAT`，只含这三类

  与打印颜色保留，不重引整块旧样式。



###### 测试



- 新增 `tests/suites/s_answer_safety.py`：22 条断言（注入×3、数值域×4、区间/负值条×2、

  单序列图×2、块类型×3、校验器×2、CSS 层×3、selfcheck×2）。



##### 插件两半对齐：会话默认值 / 关闭态 / 卡片投影（原 `批 3`，2026-11-30）



> 两半的差异以前只在“描述/参数/输出 schema 的类型”上被测（`s_host_half`），而**行为**

> （默认值、关闭态文案、呈现器输出的字段）全在盲区里。本次把盲区里的 8 条修掉，

> 并把它们加进 `s_host_half`（+14 条断言）。



###### 修复



- **会话默认深度 deep → quick**（#7）：默认调用每次都会跑精排+引文链（+1.9s），

  且与两半工具描述里的“quick（默认）”、`guidance` 的 `DEFAULTS_NOTE`、引擎 `_depth_of`

  全部矛盾。现在四者一致为 quick，要深挖由 agent 显式传 `depth=deep` 或 `/kb deep`。

- **`/kb save` 的默认值静默失效**（#8）：`stateOf()` 在任何工具调用第一步就建状态，

  而 `loadPersistedDefaults()` 是异步的；旧实现只在建状态那一刻合并 `persisted`，

  且没有回填。现在加载完成后 `persistedReady=true` + `backfillAllSessions()`，

  `stateOf` 自身也会补填（`scope/depth/strict/diligence/enabled`）。

- **关闭态被渲染成“入库完成 / 未找到该任务”**（#12）：动态半边 7 个渲染器缺

  `kb_rag_disabled` 分支（静态半边 9 处都有）。现在 `closedBlock()` 统一处理，

  `renderJson / renderIngestAsync / renderMetaRefresh / renderIngest / renderStatus /

  renderFetch / renderSources` 全部先认关闭壳。

- **`answer_file` 路径被丢弃**（#37）：`kb_rag(answer=…)` 落盘成功但用户永远拿不到路径。

  新增 `appendAnswerFile()`（含 bytes/模板/告警数/`card.answer` 结论先行），

  `kb_search` / `kb_rag` 两个展示工具都接上。

- **`presentationMeta` 缺探针字段**（#34）：补 `probe/count/hits/ms/depth/relevance_rule/missing`，

  客户端的意图探针卡片与卡片头部耗时/档位不再恒空。

- **`ingestMeta` 缺首次准备字段**（#38）：补 `setup_required/setup_started/setup_deferred/note/progress_job`，

  “首次准备”卡片与“进度任务 …”行才会出现。

- **`kb_zotero` 没套 `withNotes`**（#39）：与静态半边一致，结果层提示回归。

- **`kb_rag` 的 `cache` 参数被丢弃**（#36）：schema 有、payload 无（`kb_search` 侧一直透传）。



###### 测试



- `s_host_half` 增加：10 个工具的关闭态文案、默认深度 quick、`answer_file` 回显、

  `presentationMeta` 探针字段、`ingestMeta` 首备字段（断言 68 → 82）。



###### 未完成（下一轮）



- 无命中理由的三档口径（#35）：`relevance_rule=missing>=1` 现在被说成“精排分不够”。

- `/kb format` 在动态半边未实现（#11），但 `kb_rag` 描述仍承诺它。

- 两半的 `renderIngest`/`renderSources` 输出文案还有少量差异（未纳入本次范围）。



##### MCP 终端面与 markdown 兜底（原 `批 4`，2026-12-04）



###### 修复



- **终端 `kb_status` 已完结任务只剩空框**（#50）：引擎把结果放在 `result` 里

  （`cmd_status: resp["result"] = data["result"]`），终端面只读顶层 `totals` →

  `status=done` 永远只显示一行 job_id。现在 `totals` 回落读 `result.totals`，

  并把 `result.files` 最近 8 条列出来。

- **终端 `kb_status` 失败任务不显示原因**（#50 另一半）：`status=error` 时只印

  `job_id`，用户无法区分参数错 / 缺依赖 / 解析失败。现在打「失败原因：…」

  （`error` 或 `result.error`）。

- **markdown 面把「参数错」说成「库内无资料」**（#51）：`ok:false`（如

  `未知 mode: Vector`）且无 items 时，旧实现落入空结果分支印「知识库没有返回任何片段」。

  现在先拦失败信封，印「**检索失败**：<原因>」。

- **markdown 渲染器 KeyError**（#57）：`evidence` 项带 `page` 但没有 `section` 时，

  `r["section"]` 直接抛异常。所有下标访问改成 `.get`，定位串退化为 `p.2–3`。

- **markdown 面没有渲染兜底**（#57）：`_emit` 只给 terminal 包了 try/except。

  现在 markdown 也包一层，出错时退回「**渲染失败**（异常）→ 引擎原始返回 JSON」，

  不再把一次成功的检索变成失败调用（与“渲染是展示层”的已有约定一致）。



###### 测试



- `test_mcp_render` 新增 6 条：终端 done 读数/列文件、终端 error 打原因、

  markdown 失败信封、缺 section 不崩、`_emit` 兜底（断言 598 → 604）。



###### 剩余



- 批 5（进程/安装链 12 条）、批 3 尾巴 2 条、慢用例基线三项，统一记在

  [`docs/BACKLOG.md`](docs/BACKLOG.md) §0z.3（含每条的代码位置与验收方法）。



##### 进程与安装链：超时 / 多库 / 安装器退出码 / 体检与卸载（原 `批 5`，2026-12-04）



###### 修复



- **引擎调用没有超时**（#44）：`mcp-server/engine_client.py` 的 `call()` 无限等 readline；

  引擎挂死时只能等宿主 `tool_timeout`（默认 3600s）。新增 `KB_ENGINE_TIMEOUT`（默认 1200s），

  超时后重启引擎并报「kb engine 在 Ns 内没有响应」。实测：假引擎 sleep 5s + 1s 超时 →

  `... 在 1s 内没有响应（KB_ENGINE_TIMEOUT）；已重启引擎子进程 after 1.0s`。

- **多库时文档数读错库**（#56）：`_status_facts()` 取字母序第一个 `*.sqlite`。现在优先

  `kb.sqlite`（引擎固定写这个名字）、否则取最新 mtime，并在 facts 里加 `primary_db`。

  实测：`aaa.sqlite`(7 篇) + `kb.sqlite`(3 篇) → 报 3（旧实现报 7）。

- **`install.cmd` 吞退出码**（#67）：失败也返回 0。现在 `set RC=%ERRORLEVEL%` →

  `endlocal & exit /b %RC%`，并在非 0 时回显 `[exit code N]`。

- **`-Doctor` 不看宿主缓存**（#61）：只查物化源，改了源不刷缓存时误报“全部正常”。

  现在调 `Test-CacheStale` 比对 `~/.codex/plugins/cache`，落后则计入问题项。

- **`-Uninstall` 不 prune 宿主缓存**（#66）：卸完重装旧版本时可能静默跑旧引擎。

  现在额外删 `~/.codex/plugins/cache/dsh-kb-rag`（只删自己的插件目录）。



###### 复核为“已满足”（改前记录与实际不符，不改代码）



- **#40 `serve` 命令表**：`main()` 的 usage 已含 `answer` / `models_download`，dispatch 表也齐全。

- **#68 冒烟退出码**：`mcp_smoke.py` 只有 0/1 两种（`problems` 为空 → 0），不存在审计描述的 exit 3。

- **#67 的姊妹文件 `install-codex.cmd`**：早已有 `endlocal & exit /b %RC%`。



###### 测试



- `s_static` 新增 2 条版本一致性检查（#63/64）：四处清单（npm 包 / DSH 插件 / Codex / Claude）

  必须同号，且 `server.py` 的 `_package_version(fallback=…)` 与它们一致（断言 604 → 606）。



###### 仍未做（见 [`docs/BACKLOG.md`](docs/BACKLOG.md) §0z.3.2）



- #43 prepack 依赖仓库根、#45 async 快速完成、#46 `~` 展开/zotero 回填/姓氏子串、

  #53 引擎看门狗、#58 npm 安装器的 `mcp1/` vendor。



##### 首次安装判定 / 引擎自检 / 首查文案（原 `首装`，2026-11-29）



> 与下方「多 agent 适配层」同批未发布；发布时并入同一个版本号，不需要 schema 迁移。

> 每一条都先在**隔离 HOME**（无 Zotero、无 ~/.kb-rag、fake codex）里复现，再改，再复跑。



###### 修复（外部审计发现）



- **首次安装在无 Zotero 的机器上必报失败**：`scripts/mcp_smoke.py` / `agents/lib/mcpsmoke.mjs`

  原来拿“工具总数 = 11”硬判，而 `availability` 会因缺 Zotero 把 `kb_zotero` 隔离（设计如此）。

  现在分两次探测：`KB_MCP_NO_PROBE=1` 校验**结构集 11**（模板完整性），真实探测只要求核心工具

  （`kb_search` / `kb_rag` / `kb_stats` / `kb_mcp_status`）齐全；隔离项作为 info 打印。

  PS 与 node 两条入口统一为“隔离不是失败”，并都指向 `kb_mcp_status` 复查。

  旧参数 `--expect` 保留（改为可选下限），不破外部调用。

- **安装器从不验证引擎能跑**：两条链都只查 `kb_engine.py` 是否存在，冒烟只做 tools/list。

  现在装完真跑一次 `kb_engine.py stats`（定向到临时 kb_root），失败即 exit 3。

- **首查空库返回原始 JSON**：MCP `render_sources` 与动态半边 `renderSources` 在 `results=[]` 时

  直接吐 JSON，新用户第一次检索拿到的是一坨带 `ok` / `kb_root` / `engine` 的内部字段。

  现在两处都输出「知识库没有返回任何片段」+ 引擎 note + 下一步。

- **模型缺失被报成“库内无相关资料”**：`_search_core` 只把向量失败写进 `note`，响应里的

  `embedding_error` 恒为 `null`。现在把真实原因（模型未下载 / 加载失败 / 索引异维）填进该字段。

- **`kb_mcp_status` 不报模型缓存**：新增「模型缓存」段（markdown + terminal）；顺手修好 terminal

  读不存在的 `cwd_warning` 键、导致“当前目录还有另一个库”告警被吞的问题。

- **`npx dsh-kb-rag-install --help` 报 PowerShell 参数错误并 exit 1**：wrapper 现在自己接管

  `--help` / `-h` / `--version`。

- **prepack 漏同步与 stdout 污染**：`scripts/sync-agents.mjs` 补同步 `scripts/install.ps1`、

  `scripts/install.sh`；人类摘要改走 stderr（`npm pack --json` / `publish --json` 不再被污染）。



###### 新增



- `npx dsh-kb-rag install --agent <id> --models`：可选预下载嵌入/精排模型。默认**不**预下载

  （避免 npx 安装默默拉 ~100 MB），但安装末尾会明说首次检索会自动下载，并给出 `--models` 与

  `HF_ENDPOINT` 两条路径。

- `scripts/mcp_smoke.py` 新增 `--expect-structural` / `--require` / `--no-structural`；

  `agents/lib/mcpsmoke.mjs` 的 `smokeMCP()` 返回值增加 `structuralCount` / `quarantined`。



###### 测试



- 新增 `tests/suites/s_smoke.py`：锁定结构集 / 必需工具常量与隔离日志解析。

- 修 `tests/suites/_nodehelper.mjs`：沙箱复用时先清掉上一轮的 stub junction（否则会拿 stub 冒充

  真包，报 11 条假“两半漂移”）。

- 修 `tests/suites/s_host_half.mjs`：两半 DSL 的表示差异（spec vs JSON Schema、`{type:"json"}` vs `{}`）

  投影后再比，而不是拿不同表示硬比；DSL 实现不一致时显式 SKIP。



##### 多 agent 适配层：Codex 插件 + 一条命令安装 + 终端渲染面（原 `Unreleased`，2026-11-29 – 12-04）



> 本块与下方 `[1.7.0]` 证据层**同批发布**（npm 上 latest 仍是 1.6.8）；发布时把两块的条目并入 1.7.0 即可，

> 不需要 schema 迁移——插件形态与 MCP 渲染都跑在既有索引之上。



###### 新增



- **`agents/` 适配层**（与检索逻辑解耦，只做形态转换）：`adapter.json` 声明宿主能力与命令，

  `agents/lib/` 负责探测 → 依赖 → MCP 冒烟 → 物化 → 市场注册 → 安装 → 校验，

  宿主差异全部落在声明里，后续加 agent 只加目录、不改代码。

- **Codex 插件**（`agents/codex/`，本机 `codex-cli 0.160.1` 实测）：`.codex-plugin/plugin.json`

  （`interface` 图标 / 品牌色 / 分类 / 默认提示词）+ `.mcp.json` + `skills/kb-rag/SKILL.md` +

  `.agents/plugins/marketplace.json`（市场名 `dsh-kb-rag`，插件 id `kb-rag@dsh-kb-rag`）。

- **一条命令安装**：`npx dsh-kb-rag install --agent codex`（另有 `--dry-run` / `--doctor` /

  `--json` / `--uninstall` / `--with-app` / `--python` / `--kb-root`）。

- **插件自包含**：物化时把 `mcp-server/*.py` 与 `kb_engine.py` 一起注入插件目录，`.mcp.json` 只写相对路径

  （`cwd:"."` 解析到 Codex 插件缓存目录），因此卸掉 npm 包也不会让工具失效。

- **MCP 渲染面 `format`**：`kb_search` / `kb_rag` / `kb_stats` / `kb_mcp_status` 新增

  `format=auto|markdown|terminal|json`。优先级 **参数 > `KB_MCP_FORMAT` > auto 探测**；

  `terminal` 是宽度自适应（`KB_MCP_WIDTH`，40–200）的框线卡片，CJK 按 2 列折行，

  控制台编码不支持 Unicode 时降级 ASCII 框线；`markdown` 与 1.7.0 逐字一致。

- **MCP App 卡片（可选，默认关）**：`--with-app` 注入 `KB_MCP_APP=1` 后注册

  `ui://kb-rag/answer.html`（mimeType `text/html;profile=mcp-app`），宿主不支持则静默不注册。

- **Claude Code 适配器（verified）**：`agents/claude-code/` 三件套

  （`.claude-plugin/marketplace.json` + `.claude-plugin/plugin.json` + `.mcp.json`）+

  `skills/` + `commands/kb.md`（`/kb` 斜杠命令），`claude plugin validate --strict` 通过；

  真机验证（Claude Code 2.1.289）：`plugin marketplace add` / `plugin install` → `Status: √ enabled`，

  `claude mcp list` → `plugin:kb-rag:kb-rag … √ Connected`。

  `.mcp.json` 用宿主变量 `${CLAUDE_PLUGIN_ROOT}` 定位 `mcp/server.py`（Claude 不切 cwd，相对路径会 CONNECTION_CLOSED）。

- 文档：`docs/CODEX.md`（安装 / 验证 / 界面适配 / 排错 / 卸载）、`agents/README.md`（适配层契约）。



###### 首次准备：模型下载与入库进度的会话层（DSH 宿主）



- **引擎 `models`**：只读体检（每个角色 ready / partial / 已占字节 / 进行中的下载 / 库内篇数）。

  **不加载模型**——"查一下状态"绝不能变成"开始下 1.1 GB"。

- **引擎 `models_download`**：子进程里 `snapshot_download`，旁路线程每 0.5 s 原子写

  `<progress_dir>/models-<role>.progress.json`（`bytes/total_bytes/percent/phase/attempt/elapsed_ms/error`）；

  直连失败自动转镜像（与 `get_embedder()` 同一条链），进度文件默认落在 `<kb_root>/../.kb-rag/`

  （不放 `.kb-jobs/`：那个目录会被 `kb_clear` 整片清掉）。

- **入库进度补分母**：`progress.json` 从 `{processed,errors,chunks}` 扩到

  `{processed,total,current,errors,chunks,elapsed_ms}`，并**在首篇之前先写一条**（旧行为是首篇处理完才第一次写，

  模型下载/解析慢时轮询方读到的是空文件，看起来像卡死）；新增 `async_threshold`，让调用方指定转后台的篇数。

- **宿主"首次准备"层**：检索侧缺 embed 时**降级为纯关键词并立刻返回**（不再让 `get_embedder()` 在引擎里静默下

  95 MB / 1.1 GB），缺 rerank 时只关本次精排；入库侧先问一次（15 s，超时按"现在下载"），再把下载挂成 DSH 后台任务

  （`job.updateProgress` 一行 `▰▰▰▱▱▱▱▱ 42% · 40/95MB`，明细走 `log` 通道）；后台入库再镜像一份 `kb-ingest` 进度任务

  （能显示"入库 3/12 篇"，停它只停显示）。`jobs` 是**可选**服务（`ctx.get`），拿不到时如实降级，不假装在下载。

- **`kb_status` 认会话层任务 id**（`kb-setup-…` / `kb-ingest-…`）：返回 progress/detail 并指向 `job_output`，

  不再报"job_id 非法"。

- **`/kb setup [embed|rerank|all]`**：手动触发下载；没有后台通道时直接说明原因。

- **提示层**：新增 `setup-wait` 规则（首次准备期间先 `job_output(wait:true)` 再重试，不要立刻重试或反复追问），

  `degraded-vectors` 不再与首次准备重复告警。

- **客户端卡片**：新增进度条组件（确定条 + 不确定条两态）；检索/入库等待态各一条不确定条并指向任务面板；

  入库卡新增"首次准备"分支（下载中 / 用户选稍后）与后台入库的进度任务提示。

- **测试**：新增 `tests/suites/s_models.py`（模型体检 / 半截下载 / 进度文件 / 下载入参，20 条断言，不联网）与

  `tests/suites/s_setup_job.mjs`（假引擎 + 假下载子进程跑通整条链：降级检索 → 起任务 → 进度行 → completed，24 条断言），

  `s_plugin_harness.mjs` 扩 10 条（首次准备渲染、降级提示、`/kb setup`、提示层规则、进度条组件）。

- **演练发现并修掉的三个显示问题**（用真实插件代码 + 脚本注入进度跑出来的）：

  0 字节时进度行写成 `0% · ?/95MB`（`?` 读起来像"未知"），改成 `0% · 直连 · 12s` —— 还没收到首字节时，

  用户更需要知道"在试哪条线路、等了多久"；`fmtSize(0)` 也由 `?` 改为 `0B`。

  下载失败原来只甩一句 `WinError 10054`，补成"…可设 HF_ENDPOINT 后重试 /kb setup"。

  后台入库的结果里 `progress_job` 与旧的 `kb_status` 指引曾并列（两套"然后呢"），有进度任务时只留一个。

- 备注：`plugin/host.js`（旧动态半边）只同步了提示镜像，未移植本层，见 `docs/BACKLOG.md` §0 第 4 条。



###### 插件市场



- **`agents/export-marketplace.mjs`**：把适配器物化成一个**可直接发布**的市场根

  （`.agents/plugins/marketplace.json` + `plugins/kb-rag/**`，含 `mcp/*.py` 与 `kb_engine.py`），

  既能 `codex plugin marketplace add <dir>` 本地试装，也能推到 git 仓库后 `codex plugin marketplace add <owner>/<repo> --ref main`。

  实测坑：清单必须在市场根（`/tmp` 这种目录会报 `marketplace root does not contain a supported manifest`）、

  `file://` 源不被接受、市场名唯一（已装过同名市场要先 `--uninstall` 或改名）。

- DSH 插件市场（`dsh-plugin-registry`）这条路**未受影响**：`npm-package/package.json` 的

  `dsh.bundle` / `dsh.client` 与 `plugin/kbrag.plugin.json` 一字未改，`prepack` 只多了把

  `agents/`+`mcp-server/` 同步进包（包体 +约 600 KB）。



###### 其它宿主（只有 MCP、没有插件体系）



- **`strategy: "files"`（`agents/lib/files.mjs`）**：给后续无插件 CLI 宿主的扩展点（第二种执行策略）——

  `copy-runtime`（自包含运行时）/ `copy-dir`（技能目录）/ `json-merge`（只动自己那一项），

  校验 `json-has` / `file-exists` / `mcp-handshake`，卸载 `json-remove` / `remove-dir`。

  `host-cli` 分支一行未改；`--dry-run` 零写入、`--json` 每步带 target、写前备份 `.bak-kbrag`、

  目标 JSON 解析失败直接拒写（不破坏用户配置）。

- **`agents/print-mcp-config.mjs`**：为 Cherry Studio / ChatWise / LM Studio / Jan / Windsurf /

  Trae / Qoder / Cline 这类宿主打印可直接粘贴的 `mcpServers` 配置（解释器、`server.py`、

  `KB_RAG_ROOT` 一律绝对路径，因为宿主按自己的 cwd 起进程），支持 `--format` / `--with-app` /

  `--write <file>`（合并写入，保留已有 server 项）。实测从任意 cwd 起这份配置：11 工具、`kb_search` 正常。

- `--force`（安装器）：两个宿主都按 `<market>/<plugin>/<version>` 缓存插件，改过

  `agents/<id>/**` 模板后同版本重装不会刷新，需要 `--force` 先卸再装。



###### 变更



- `FastMCP("kb-rag", version=…)`：`serverInfo.version` 由 MCP SDK 版本（1.29.1）改为插件版本，

  与 marketplace / plugin.json 对齐。



###### 新增（Windows 零命令行一键安装）



- **`install-codex.cmd` + `scripts/install-codex.ps1` + `scripts/mcp_smoke.py`**：给不碰终端的

  用户双击一次就装成 Codex 插件，全链路不依赖 Node。六步：定位 Python（≥3.9）→ 定位 Codex CLI

  （≥0.160，缺则 `-InstallCodex`）→ 依赖体检（`mcp`/`fitz`/`numpy`/`faiss`/`sentence_transformers`）

  → 物化自包含插件 → MCP 冒烟（真起 stdio，断言 11 个 `kb_*`）→ 市场注册 + `codex plugin add` + 校验。

  与 `npx dsh-kb-rag install --agent codex` 跑的是同一套物化/冒烟逻辑，只是入口换成 PowerShell。

- 参数面：`-DryRun` / `-Doctor` / `-Force` / `-Uninstall` / `-Python` / `-KbRoot` / `-Venv` /

  `-VenvDir` / `-SkipPip` / `-SkipSmoke` / `-Format` / `-Mirror` / `-HfEndpoint` / `-Codex` /

  `-InstallCodex`。实测（本机 codex-cli 0.160.1 / Python 3.12）：物化 + 冒烟 921 ms，11 工具全注册；

  `-Force` 先备份 `~/.codex/config.toml` 再卸装；`-DryRun` 零写入；市场已登记 / 插件已 installed

  时跳过对应步骤（幂等）。

- **npm 包分发**：`files` 补 `install.cmd` / `install-codex.cmd` / `scripts/install-codex.ps1` /

  `scripts/mcp_smoke.py`；`scripts/sync-agents.mjs`（prepack）把这四个文件一并同步进包，

  漏同步的后果不是报错而是"双击后一闪而过"。`npm pack` 实测包内可见。



###### 修复



- **`figure` 块的真实插图没有宽度约束，按原始像素撑破正文栏**：`figure / figure img /

  figcaption` 的规则只写在不参与 demo 布局拼装的 `_ans_CSS`、`_ans_CSS_BLOCKS` 里，

  1.7.0 的产物 CSS 链是 `_ans_CSS_DEMOALL + … + _ans_CSS_TABLE`，于是 `<img>` 拿到

  `max-width:none` —— 实测一张 1130 px 宽的文献原图塞进 668 px 正文栏，整页出现横向滚动、

  右侧被切掉，图注也失去小字样式。新增 `_ans_CSS_FIGURE` 追加在 CSS 链末尾：宽度跟栏宽、

  高度按比例、细边框圆角、图注左对齐 12.8 px，打印时限制高度；`.vchart` 的 SVG 图不受影响。

- **配图能力没有任何入口文档**：`docs/OUTPUT-FORMAT.md` 新增 8.2.1，写清字段形状、只有

  `method` / `derivation` 有 figure 节、单图 200 KB 内联上限、只收 `data:`（外链记 warnings）、

  组图的列数与权重规则、图注归属（裁进图里 vs 转录进 `caption`）以及本地裁图流程；

  `guidance.js` 的 `BLOCK_SHAPES` 补一条 `figure` 形状说明，避免模型把 base64 塞进工具调用。



###### 新增



- **图注默认折叠，悬停/聚焦展开**：`figcaption` 不再常显。文献图注三四百字，常显把一张图撑成

  半屏小字墙；现在是图右下角一个「图注」角标，鼠标移到图上（或键盘 `Tab` 聚焦）在图底浮出

  半透明面板（`color-mix` + `backdrop-filter`，`max-height:min(52%,320px)` 内部滚动），

  `@media (hover:none)` 的触屏与 `@media print` 一律自动展开——隐藏内容不会变成取不到的内容。

  常显用 `caption_always:true`（组图块级 `hover:false`）；不给 `caption` 就不生成面板。

  图片显示高度同时收紧（单图 `min(64vh,620px)`、组图 `min(48vh,420px)`），保证图底的面板/角标

  在一屏内够得着。折叠面板不占版面，`_ANSWER_KIND_LIMITS["figure"]` 由 300 放宽到 600，

  原图注不再被腰斩。

- **`figure` 支持组图**：`fields.figure` 现在接受数组（等分网格）或

  `{"items": [...], "cols": N, "caption": …, "labels": true}`。列数由渲染器算：1 张单列、

  2–3 张等分、4 张以上 `auto-fit minmax(240px,1fr)`；`cols` 可强制 1–6 列，每张图的 `w`

  变成 `fr` 配比（宽窄并排）；≤1100px 回落两列、≤820px 一律单列（等比缩放，不横向滚动）。

  组图自动加 A/B/C 角标（`label` 可覆盖），块级 `caption` 作公共说明。单图路径的输出逐字节不变。

  **每张图各自**受 200 KB 内联上限约束：超限的那一格降级成提示框，同组其它图照常显示。

- **图注转录丢掉上下标**：PDF 里化学式的下标是独立的小字号 span，按纯文本抽出来变成

  `C2H4`（正体数字），单位的 `cm-2` 也一样。`caption_html` 现在按字号与基线还原

  `<sub>` / `<sup>`，斜体 span 包 `<i>`，并剔除贴在图注左侧号码列上的页边行号（实测

  "…The yellow and pink dashed **20**" 里的 `20` 就是这么混进来的）；粗体不转（图注开头

  "Fig. 3." 是粗体，转出来是十几段 `<b>` 噪声）。渲染端 `_ans__md_inline` 放行一组无属性

  行内标签 `sub/sup/i/em/b/strong`（带属性写法仍转义），否则标签会被当字面文本印出来。

- **答案页左侧栏撤掉，宽度让给正文**：190 px 的 aside（目录 / 已读百分比 / 检索·证据·

  渲染）在短答案里只装三四行字，却把正文挤窄 234 px。现在目录变成标题区之下的一行折叠条

  （`<details class="tocbox">`，点开是一排跳转胶囊，**少于 3 节不生成**），已读进度交给顶部

  细进度条，检索/证据/渲染数字页脚里已有。正文铺满 `.wrap` 到 ~1080 px；段落与列表限宽

  46–48em，表格 / 图 / 流程 / 卡片仍占满栏宽。CSS 落在新块 `_ans_CSS_NAV`。

- **裁切上下多出边角内容**：`get_image_info()` 给的 bbox 常比可见图形大一圈 —— 上方带进

  上一张图的子图角标（半个 `B`），下方带进下一张图的角标与图注首行。新增 `trim_edges`：

  先按「间隙 < 1.5% 图高」合并行墨量带（图内面板间距与分割线都在这之内），再从上下两端

  逐层剥掉墨量不到最大带 6% 的边角带，遇到达标带即停，**不在中间切**（p.8 那条 ink≈1.3

  的细分割线不受影响）。实测 p.4 887→796、p.6 991→909、p.8 1224→1173、p.10 1045→961 像素。

  `--caption-mode auto` 时保护底部（图注是裁进来的），并把横向边界卡到图注正文列，甩掉

  页边行号；`--no-trim` 可关闭。

- **图注开头的图号标粗**：`_ans_fig_cap` 在渲染时把 `Fig. 3.` / `Figure 2A:` / `Fig. 2–4` /

  `图 4` / `表 1` 这一类开头包成 `<b>`，扫读先看图号。只认纯文本开头的图号，已经自己写了

  `**Fig. 3**`（渲染成 `<strong>`）的跳过，不叠两层粗体；`图 4 示意图` 这类不带标点的写法

  只加粗图号，后面的空格与正文保持原样。

- **转录图注不再加「原文图注：」前缀**：图注本身以 `Fig. 3.` 开头，出处已经写在那儿了；

  这句前缀只占掉折叠面板的第一行。要标来源就写在块级 `caption` 或 `refs` 引注里。

- **`tools/kb_answer_figure.py` 重做**：多图 `--spec "pdf|page|bbox|label|w"`（可重复、可跨 PDF）、

  `--cols` / `--no-labels` / `--max-kb` 按张生效；新增 `--caption-mode text|auto|image`

  —— `text`（默认）把原图注**转录成折叠图注**（上限 520 字符），`auto` 把印在图下的原图注

  连同图形一起裁进来（图注常压在内嵌位图 bbox 里，判定按「图下半部分以下的文字块 + 以

  Fig./Table/图 开头」），`image` 只裁图；`--caption-shown` 让图注常显。压缩顺序改成**先降分辨率、后降质量**（同体积下 q=86 的小图比 q=52 的大图

  清楚）。顺手修掉 `--bbox` 坐标二次翻转（输入是左上原点，之前又按 PDF 坐标系翻了一遍，

  裁出来的区域上下颠倒）。

- **`tools/kb_answer_figure.py`**：把 PDF 里的真实插图（内嵌位图或手给 `--bbox` 的裁切框）

  按 `--dpi` 渲染，压到内联上限内，写成 kb-answer 信封并可直接 `--render` 出 HTML。

  把「查库出结论」与「补真实图」拆成两步，base64 不经过模型输出。

- **提示镜像 `--check` 在 Windows 检出下误报"漂移"**（`tools/sync-host-guidance.mjs`）：生成器

  把 `guidance.js` 与镜像块都归一成 LF 后比对，但读 `plugin/host.js` 时没有归一 —— 而

  `core.autocrlf=true` 的检出把整个文件换成 CRLF，于是**内容逐字正确也会永远判漂移**，

  并让 `tests/run.py` 的前置检查整轮失败（fatal）。现在读入先归一成 LF 做匹配与比对、

  写回时按原文件的行尾风格还原；LF 工作区行为不变。实测：命中同一个 HEAD 内容时 `--check`

  通过，写回后 `git status` 干净。



- **npm 包里的 MCP 副本落后于仓库**：`npm-package/mcp-server/server.py` 缺 1.7.0 新增的 `cache` 参数（工具描述里有、实现里没传），`npx` 装出来的 MCP server 因此收不到这个参数而静默走引擎默认。这是 `prepack` 同步该覆盖的场景，本轮跑 `sync-agents.mjs` 时被抓到并补齐；现在 `mcp-server/` 与 `npm-package/mcp-server/` 逐字节一致。

- **依赖探针在装了 mcp 2.x 的机器上把「全部依赖」误报成缺失**（`scripts/install-codex.ps1`）：

  探针把 JSON 打到 stdout，而 `fitz` 1.28 在 import 时会往 stdout 打印弃用警告 → `ConvertFrom-Json`

  抛异常后被 `catch` 成 `@{}` → 五个依赖全报 `缺失（）`，装好的环境也会被引去跑 `pip install`。

  现在结果走临时文件（`--out` 由 python 自己写），并把异常摘要一并带出（`miss:ImportError:...`）。

- **mcp 2.x 让 MCP server 起不来，但安装器报「mcp 已装」**：`mcp` 2.x 把 `FastMCP` 改名 `MCPServer`，

  `server.py` 按 1.x 写会 `ModuleNotFoundError`。现在探针检查**主版本**，2.x 单独标成 `miss2`，

  安装器把 `mcp<2` 装进**插件自带运行时 `<plugin>\mcp1\`**（`pip --target`，不动用户的系统环境），

  `mcp-server/server.py` 启动时优先加载这个目录。实测：系统 python 是 mcp 2.1.1 时冒烟仍通过

  （11 个工具，547 ms）。宿主解释器本来就是 1.x 时不装，零额外体积；2.x 时插件多约 60 MB。

- **`codex plugin add` 同版本是 no-op，改完物化目录后运行时不刷新**：codex 把插件整目录拷进

  `~\.codex\plugins\cache\<market>\<plugin>\<version>\` 再运行，同版本重复 add 不会覆盖。

  实测第一版装完，缓存里既没有 `mcp1`、`server.py` 也还是改前的。现在安装器比对缓存副本的

  `mcp/server.py` 哈希与 `mcp1` 有无，落后就自动 `plugin remove` + `plugin add`（只在该刷新时动作，

  幂等复跑仍然是「缓存一致，跳过重装」）。

- **`-Doctor` 实际上会装插件**（与文档写的「只读体检」不符）：现在体检模式不物化、不登记市场、

  不装插件、不跑 pip，只报状态与缺失项，并列出插件自带运行时的有无。实测：未安装时体检返回

  3 项问题且**确实没有把插件装上**；已安装时通过。

- **PowerShell 脚本丢了 UTF-8 BOM 会整份解析失败**：Windows PowerShell 5.1 读无 BOM 的 UTF-8 会按

  ANSI(GBK) 解码，中文注释里的字节拼出引号即 `ParseException`（真机表现为"第 129 行开始报意外标记"）。

  `scripts/install-codex.ps1` 恢复 BOM，并在 `static` 套件加了硬检查。

- **测试夹具不再提交生成物**：删除 `hosthalf/` 与 `tests/pkg/`（共 70 个 tracked 文件，含 6 个 `.dshpurge.bak`）。两者都是某次在仓库根直接跑 node suite 留下的产物，`preparePkg()` 每轮都从 `npm-package/lib/` 现生成、从不读它们；而 `hosthalf/pkg/lib` 停在 1.6.8、缺整层首次准备，`s_host_half` 拿它当静态半边的 oracle，等于用过期快照判「两半逐字段一致」。现在夹具一律在 `tests/_sandbox/<stamp>/statichalf` 现生成，`.gitignore` 补上 `/pkg/`、`/tests/pkg/`、`/hosthalf/`。



###### 文档



- **`docs/UPGRADE-1.7.0.md`**（新）：1.6.8 → 1.7.0 的三条升级须知（不用重灌 / 证据块变长 /

  缓存默认改进程内）、`kb_verify` 与 `conflicts`、两个宿主的 `--force` 重装、回滚、升级后验证命令。

- **`README.md` / `README_CN.md`**：新增「1.7.0 改了什么」（中英各一份，含证据字段表与

  2.45 → 9.68 QPS 的压测数字）；工具表 10 → **11**，补 `kb_verify`；MCP 侧工具数口径订正为 11；

  引擎能力补证据层与进程内缓存；已知限制补三条（两栏 PDF / `conflicts` 近似 / 单位集合）。

- **`QUICKSTART.md`**：标题与安装步骤升到 1.7.0，检索段补 `❝ 原句` / `↳ 定位` / `kb_verify` 三步。

- **`docs/CODEX.md`**：新增「0. 零命令行一键（Windows）」（六步、参数表、回滚），排错表补

  一键脚本踩过的三个真坑（PowerShell 变量名大小写不敏感、`-replace` 是正则、`codex plugin list`

  会把未安装插件也列一行）。

- **口径订正**：首次准备（模型下载 / 入库进度）的文案原写「1.8.0 起」，改为 **1.7.0**。

- **发布前隐私清理**：5 个 tracked 文件里的本机绝对路径（`agents/*/README.md`、

  `docs/CODEX-ONECLICK-PLAN.md` 及其 npm 副本）换成 `<仓库根目录>` / `<repo>` 占位；

  `tests/run.py` 的 static 套件「tracked 文件里没有本机绝对路径」重新通过。



#### 证据层（原句 / 上下文 / 措辞标记 / kb_verify）



> 本批不改库结构（当时仍是 v4）；库结构到 **v5** 是后面「真实插图」那一批的事，两者互不依赖。



##### ⚠️ 升级须知（3 条）



1. **不需要重灌文库**：`SCHEMA_VERSION` 仍是 **4**，`PARSER_REV` 仍是 **5**。`quote` / `context` / `flags` / `paragraph` / `neighbors` / `locator` 全部在检索时从已有块文本现算，没有新列、没有迁移，`kb_stats` 也不会报陈旧。旧 `.kb` 直接可用。

2. **证据块变长**：`snippet` 保留（HTML 答案页、卡片、旧缓存都还在读它），新字段是追加的。3 篇 fixture、同一组查询实测：quick 单条证据 718–900 字符（其中 `snippet` 229–301、`quote` 94–179、`context` 286–302，命中句带 `[数值]` 时再回填一段短相邻正文 ≤240 字符）；`detail=true` 单条 1 004–2 155 字符（`paragraph` 286–943、`neighbors` 109–168）。省 token 的开关：`snippet=100`（下限 100）、`quote=false`、`context=0`。

3. **查询缓存自动失效，两档互不覆盖**：缓存 key 并入 `detail` / `quote` / `context` / `paragraph` / `neighbors` 五档与 `PARSER_TOKEN`（含引擎 `VERSION` 3.5.0 → 3.6.0）。升级后旧行不再命中；先跑的 quick 响应也不会把 deep 请求的 `paragraph` / `neighbors` 吃掉。不用手动 `DELETE FROM cache`。



##### 问题：snippet 是「命中词居中的半句话」



- 原文（某篇文献 §Methods；以下引文用石墨烯占位复述）连着三个句子：`the nucleation density can be substantially decreased as can be presumed from classical nucleation theory` → `This allowed us to use an initial growth temperature of 900 °C` → `the growth of graphene domains with a single orientation is expected to be favoured`；同一段末尾还有 `starting from the soaking temperature (1050 °C for approximately 4 h) down to 900 °C`。

- `make_snippet()` 以命中词为中心取固定字符窗口（quick 默认 300）：起点按 `i - width // 3` 前移、再对齐词边界，所以窗口从句子中间开始、在句子中间结束。`presumed`、`expected`、`1050 °C` 三处只要落在窗口外，返回的就是一句看起来干净的"事实陈述"。

- 后果不是"检索不到"，而是"证据看起来像实测"：900 °C 被读成成核/起生长温度，再与另一篇的"铜箔熔点约 1085 °C"拼成因果链——两篇原文都没有这个结论。



##### 做法：证据单位从"窗口"换成"句子"



- `quote`：整句逐字，不在句中截断。选句按 query 词命中数排序，含"数字+单位"的句子额外加权（数字是误读高发区）；只有无标点的超长行才按 `KB_QUOTE_MAX`（1200 字符）开窗。

- `context`：包含 quote 的**连续原文窗口**，不是前后句拼接。`context_sents` 默认 quick 1 / deep 2，夹在 0–5；该 fixture 上 900 °C 那句 `context=1` 约 300–400 字符、`context=2` 约 600 字符。

- `flags`：三个标签，逐字 `[数值]` / `[推断性措辞]` / `[邻近句推断]`。第三个对应这类误读事故的典型形态——900 °C 那句本身没有 presumed/expected，推断语在下一句，只标原句会漏。

- `paragraph`：命中块的原文整段（该 chunk 全文），超过 `KB_PARAGRAPH_MAX`（2000 字符）按句/词边界截断并以 `…` 结尾。该 fixture 命中块近千字符。

- `neighbors`：同文档 `seq±1` 的正文块（`weight>0`）。显式 `neighbors=true` 时每块按 `KB_NEIGHBOR_MAX`（600 字符）截；quick 下命中句带 `[数值]` 时自动回填一段短相邻正文（`KB_NUM_NEIGHBOR_MAX`，240 字符）——900 °C 的真实含义（1050 °C 保温 → 降温到 900 °C）就写在相邻句/相邻块里。

- `locator`：一行定位串，` · ` 分隔、缺项省略、标题截 60 字，形如 `Nucleation and coalescence of graphene domains grown by chem · 2024 · §Methods · seq=1`。

- 参数与默认：`detail` / `quote` / `context` / `paragraph` / `neighbors`。quick 默认 `quote=true, context=1, paragraph=false, neighbors=false`；`detail=true` 或 `depth=deep` 时 `context=2, paragraph=true, neighbors=true`。响应回显 `detail` 与 `context_sents`，便于确认拿到的是哪一档。



##### 效果：900 °C 这条证据现在长什么样



- `flags` = `["[数值]", "[邻近句推断]"]`；`quote` = `This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm.`；`context`（`context=1`）里已经同时带上 `presumed from classical nucleation theory` 与 `1050 °C … down to 900 °C`。

- 模型能看到的差别是语义层的：这是"程序里用了 900 °C"，不是"900 °C 开始成核"；1050 → 900 的降温区间说明石墨烯在哪一段生长。**前提是文本层可读**，两栏交错的 PDF 见下面「局限」。



##### 新增：verify 命令与 kb_verify 工具



- 引擎新增 `verify` 命令，插件新增 `kb_verify({claims: [...]})`：`claims` 是字符串或字符串数组（一次最多 `KB_VERIFY_MAX_CLAIMS` 10 条），`top_k` 默认 3（1–5），候选扫描 `KB_VERIFY_SCAN_LIMIT` 300 块。每条返回 `claim` / `verdict` / `best_quote` / `context` / `flags` / `locator` / `matches[]`（每条 `quote` / `locator` / `flags` / `num_hit`）。

- 四档 verdict，顺序即优先级：

  - `matched`：原句里有这个数（同单位，误差 ≤0.5%）且原句与同窗口邻近句都不带推断措辞；

  - `author_claim`：命中原句或邻近句带推断措辞——作者表态，不得当实测；

  - `mismatch`：语境词在库内、但这个数找不到（含数字与语境词分处不同句的情形）；

  - `not_found`：语境与数字都没有。

- 实测（fixture，干净文本）：`石墨烯在 900 °C 开始成核` → `author_claim`（`best_quote` 是 `This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm.`——原句自己不带推断语，`expected to be favoured` 在相邻句）；`铜膜的去润湿温度为 1050 °C` → `matched`，选中的就是写 1050 的那句，不是旁边 1020/1080 的长句；`铜膜的去润湿温度为 1200 °C` → `mismatch`（语境在库内、1200 这个数不在）；`石墨烯在 600 °C 开始成核` → `not_found`。

- 「作者推断 ≠ 实测」现在有机器码：`author_claim`。原文写 `initial growth temperature of 900 °C`、下一句 `expected to be favoured`，能得出的结论只有"程序用了 900 °C"。



##### 新增：conflicts —— 同单位、跨来源、对不上的数值



- 判定四道闸，缺一不可：① 单位相同且在可比量白名单里（`℃` / `°C` / `◦C` 统一成 `°C`，`wt.%` → `wt%`；`min` / `h` / `V` 这类同单位不同义的量不参与）；② 区间互不重叠（`1020–1080` 与 `1050` 是同一件事的两种写法，按 `KB_CONFLICT_MIN_REL` 5% 容差并进同一簇，不报）；③ 两个数字**前置的量名短语**（前 70 字符）共享具体实词（≥3 字符、去通用词），共享不到就不报——用整句共享会把同一段的"保温 1050 °C"与"降温终点 900 °C"凑成分歧，那正是本次事故本身；④ 两簇来源必须不同（同篇内部多值是升温程序）。速率（`10 °C/h`）与不确定度（`825 ± 5 °C` 里的 5）都不算独立温度点。

- 字段：`unit` / `values`（字符串数组，区间写成 `"1020–1080"`）/ `sources`（`<标题> (<年份>)`，标题截 50 字）/ `spread_pct`（簇间最大相对间隙，百分比一位小数）；按 `spread_pct` 降序，最多 `KB_CONFLICT_MAX` 5 条。无分歧时字段整个缺省。

- 口径：**提示，不是判决**。它只回答"这些数不能互相替代"，不做量纲以外的语义归属——熔点、生长温度、烧结温度同为 `°C`，是否同一被测量靠第 ③ 道闸的实词相交近似判断，仍可能漏判或误判；看到 `conflicts` 要回读对应原句再决定怎么写。



##### 修复：查询缓存默认改为进程内（压测驱动）



- **症状**：8 个会话并发检索时 p95 从 1.0 s 涨到 7.6 s、吞吐 9.68 → 2.45 QPS。根因不在检索：旧默认把**每次查询的 ~10 KB 响应**写进 `cache` 表并 `commit`，8 个 `serve` 进程抢同一把 SQLite 写锁，每次 miss 还要一次 fsync。

- **改法**：`cache` 三档 —— `memory`（**新默认**，进程内 LRU，默认 256 条，命中 0 ms、**零磁盘写**，`KB_MEM_CACHE_MAX` 可调）/ `disk`（内存 + 落盘，等价旧的 `cache=true`）/ `off`。工具层（DSH 两半 + MCP）新增可选参数 `cache`；`kb_stats` 新增 `query_cache`（entries / max / hit / miss / put / evict / disk_rows）。

- **实测**（318 篇 / 23 680 块，8 并发）：默认档 9.68 QPS、p50 0.71 s、p95 0.99 s；`cache=disk` 仍是 2.45 QPS、p95 7.6 s。差距全部来自写锁，不是检索本身；单会话重复查询用内存缓存同样 0 ms（引擎自报），所以旧的"重复查询变快"没有丢。

- **兼容性**：不传 `cache` 的调用方只改变"是否落盘"，响应结构不变（新增 `cache_layer: "mem"|"disk"|null`）；显式 `cache=true` 保持旧行为。



##### 工具面与调用纪律



- `kb_search` / `kb_rag` 新增 `detail` / `quote` / `context` / `paragraph` / `neighbors` 五个参数，工具描述逐项写明 token 代价（`paragraph` / `neighbors` 最贵，只在核对方法段时开）。

- `lib/guidance.js` 新增四条纪律，拼进工具描述：数字只引 `quote` 原句（禁止跨文献拼接因果）、推断不挂 DOI（`[推断性措辞]` 只能写成"作者表述"）、写关键数字前先 `kb_verify`、详查（`depth=deep` 或 `detail=true`）必带 `❝ 原句` + `↳ 定位`。



##### 兼容性



- `snippet` 字段保留，宽度参数 `snippet` 不变（100–2000，quick 默认 300、deep 600）。

- 响应结构不变：`SCHEMA_VERSION` 仍 4，`chunks` 表无新列，没有迁移。

- 新字段都是追加；不传新参数时，旧读取路径（`snippet` / `para` / `page` / `citations`）与 1.6.8 一致。

- 查询缓存因引擎版本变化自动失效，quick / deep 两档的响应互不覆盖。



##### 局限（如实记录）



- **两栏 PDF 的交错文本层没有修好**：`quote` / `context` 以句子为单位，依赖文本层可读。本机库一份两栏 PDF 的块文本是 `… in allowed us to use an initial growth temperature of principle no as-grown single layer gra- 900°C …`（两栏交错 + 行内断词），句子边界与措辞标记都可能失效——`quote` 会忠实返回这段原文，`[邻近句推断]` 也标不上。需要重灌文本层（版面重排，属 `PARSER_REV` 那条线）或改用干净转写，不在本版；本版只保证"文本层干净时能拦住"。

- `conflicts` 的语义归属是近似的（见上），同一篇内部的不同程序参数也可能进入列表。

- 单位识别按常见写法匹配（`°C` / `℃` / `◦C` / `K` / `wt%` / `mm` 等）；写法不在集合内的块不参与数字判定，也不会亮 `[数值]`。



##### 引擎版本



`VERSION` 3.5.0 → **3.6.0**；`PARSER_REV` 保持 5，`SCHEMA_VERSION` 保持 4。



## [1.6.8] - DSH 0.2 安装修复 + HTML 答案页 + 意图探针 + 缓存/下载可见性



### ⚠️ 升级须知（3 条）



1. **必须重装 npm 包**：`package.json` 的 peer 范围与 `dsh.client.inject` 都改了，`lib/client.js` 也重写了卡片契约。只改版本号不重装，DSH 0.2 仍会拒绝安装或卡片空白。装完重启 DSH 并**新建会话**。

2. **不需要重灌文库**：`PARSER_REV` 仍是 **5**，schema 仍是 **v4**，没有解析或分块口径变化。已有 `.kb` 直接可用。只有 1.6.7 之前入库、且从未 `force` 重灌过的文档，页码锚点与上标引用仍为空——那是 1.6.7 就有的口径，本次不变。

3. **检索结果与 1.6.7 对齐**：本版定位是体验与修复，检索内核冻结。相关性判定收敛到精排分后，中文整句查询与 1.6.7 逐条一致（A/B 验证）；`quick` 仍默认不跑精排。

4. **从 1.6.7 升级 / 从 web 迁移**：DSH 0.2 的插件面板会拿已安装的 1.6.7 清单做兼容检查，直接装 1.6.8 可能被拒并报 1.6.7 不兼容。先在面板卸载 1.6.7，再装 1.6.8。web profile 不再是受支持的安装目标；已有 web 部署请迁到桌面端，再执行 `dsh plugin --profile web remove dsh-kb-rag` 清掉旧副本。



### 修复：DSH 0.2 装不上（P0）



- `peerDependencies` 从 `@deepseek-ai/dsh-tools ^0.1.0-rc.6` 改为 `>=0.2.0-rc.2 <0.3.0`。旧范围在 0.2.x 上被 `evaluatePluginCompatibility` 判为 `incompatible-version`，插件面板直接拒绝安装。

- `dsh.client.inject` 去掉 0.2 已不存在的 `@deepseek-ai/dsh-client-runtime`，改为 `@deepseek-ai/dsh-client-ui-conversation` + `@deepseek-ai/dsh-client-ui-primitives`。

- `lib/client.js` 按真实契约重写：读 `phase`（preparing/start/result）、`kind: "tool-result"` 与 `argsRaw`，保留 0.1.x 的 `block.type` 兼容分支。此前四张卡片恒空，而且 keyed slot 命中会替换通用工具行，`kb_ingest` / `kb_zotero` 连默认行都看不到。



### 新增：HTML 答案页



- `kb_rag(answer=…)` 生成自包含单文件 HTML：十种模板（instant / review / method / compare / numeric / timeline / concept / dispute / derivation / qa），由引擎确定性渲染，不经过 LLM，无外部请求（含公式的页面会从 jsDelivr 取 MathJax）。

- 可视块：三线表（列可标 `num` / `heat` / `bar`）、数值条、趋势折线、KPI 卡、流程链、时间轴（有数值画曲线，没数值排事件）。轴范围、刻度、条长与热力档位由渲染器计算。

- 页脚最后一行显示本次「检索 … · 渲染 …」耗时；渲染耗时先量后写，文件名摘要不含它，同一个问题不会堆重复文件。

- 配色预设 blue / green / ink / warm：`answer` 信封的 `theme` 优先，其次 `.kb-rag/answer-theme.json`（`state.json` 的 `theme` 兜底），页脚有下拉；`accent` / `overrides` / `css` 校验后注入，夜间模式固定蓝。

- KPI 卡支持 `display` 字段原样显示：`90–97` 这类区间不再被数值解析折成中点 `93.5`（那会把范围谎报成实测值）。

- 数值条修复：单值条的宽度以前恒为 0（截图里四条全是空轨），现在从轴起点画到数值；对数轴的条长与刻度按 `log10` 定位；`vstats` 与证据脚的 `DOI`/`score` 之间补分隔符，不再粘成一串。

- KPI 卡改为独立卡片：4 个指标换行时不再出现 3+1 的空白表格格线；4 项在窄屏排 2×2、宽屏排一行 4 列。

- 表格：排序箭头直接写进 `<th>`（以前 JS 只加 `data-sort`，页面看不到可排序的提示）；表头 sticky 与横向滚动补进生成器 CSS，长表滚动时表头不丢。

- 对话内文本卡片覆盖所有块类型（此前 list / cards / table / rank 整块丢失，只剩两三行）。

- 页码锚点、引文链与来源列表在答案页里保持与工具结果一致。



### 新增：意图探针与客户端卡片



- `probe=true`：只回 Top-5 标题级命中（约 0.3 s），agent 先说明库里有什么，再问一次粒度，然后跑 `deep`。0 命中时明确说“库里没有”，不再追问格式。

- 探针卡保留 `scope_note` / `strict_note`；范围与严格模式在“先探后问”路径上不再丢失。

- 等待卡（检索中 + 阶段 + 已等待秒数）、入库卡（新增/更新/跳过、块/向量、耗时）、探针卡、空态与错误态按 0.2 契约渲染。

- `/kb format <模板|auto>` 设会话默认模板；`/kb status` / `/kb save` / `/kb policy` 可用（`policyInventory` 此前漏 import，`/kb policy` 恒失败）。

- 软关闭统一显示“已关闭”，不再把关闭状态渲染成“0 文档 / 没有返回片段 / 入库完成 0/0/0”。



### 修复：缓存与检索可见性



- issue #6：补向量后响应缓存不失效。缓存 key 并入 `COUNT(vecs)`，并新增 `CACHE_SALT`（引擎文件字节的 sha1 前缀）——同版本重建、热修补丁也会让旧缓存自动失效，不必手动 `DELETE FROM cache`。

- 相关性判定收敛到精排分：`missing` 信号只进 note，不再当闸门（中文整句不再被虚词二元组误杀）；`deep` 下精排最高分低于裸地板即 `no_hit`（结果为空 + closest），有块过地板但不足阈值才判弱相关并保留结果；`quick` 不宣称相关性（verdict=null）。

- 精排候选池改为「RRF 前 N ∪ 关键词路前 N ∪ 向量路前 N」；`quick` 默认仍不跑精排，`rerank:true` 可显式开。

- 维度守卫：`meta` 表记录库内嵌入模型与维度，检索前比对，不一致直接报错并给出「指回原模型或 rebuild」的文案，不再静默退成关键词。

- 工作区级引擎配置 `.kb-rag/engine.env`（KEY=VALUE）在启动时并入环境，显式环境变量优先。



### 修复：模型下载



- `HF_HUB_DOWNLOAD_TIMEOUT=600` 提前到 `sentence_transformers` / `huggingface_hub` import 之前，并在 `get_embedder()` 前同步 hub 常量。旧实现写在 import 之后，hub 早已固化为 10 s。

- 镜像回退不再永久改写 `HF_ENDPOINT`：镜像也失败时恢复直连，`reload` 与下次 retry 不受影响。

- `kb_stats.models` 支持本地模型目录、`HF_HUB_CACHE` 优先于 `HF_HOME/hub`，半截下载报 `partial: true` 而不是 `installed: true`；工具侧终于把 `models` 渲染出来。

- 等待卡与错误文案给出换镜像、查代理、预下载的具体命令。



### 修复：其它



- `quick` + `answer` 路径不再在打印 `answer_file` 之前 return（HTML 已生成但路径不回显）。

- 块字段类型归一：`limits` 传字符串不再逐字拆成 `<li>`，`methods` 传字符串/数组/`{items}` 不再抛 `AttributeError` 并丢整页。

- 无 `bottom_line` 且无 `summary` 的模板不再生成只有目录的 `00 结论摘要` 空节。

- `/kb off hard|search` 文案改为“本进程所有会话”（disposer 实际是进程级）。

- 显式 `mode:"keyword"` 不再挂“向量链路不可用”的降级提示；只有“要 hybrid 却被迫退成 keyword”才提示。

- `/kb save` 的默认值在重启后首个会话生效（先回填持久化值，再判断是否已问过）。

- `mcp-server/requirements.txt` 钉 `mcp<2`：mcp 2.x 把 `FastMCP` 改名为 `MCPServer`，按 1.x 写的 `server.py` 会直接 import 失败。

- `plugin/` 动态形态冻结在 1.6.7（npm 包是主路径）。仓库测试在两半版本不一致时跳过一致性对比，并在 BACKLOG 记录 1.6.9 的处置选项（同步生成或废弃）。



### 已知限制（留 1.6.9）



- 同一论文的多个 PDF 副本仍按 sha256 去重，同 DOI 多副本会重复入库。

- Nature 式无标题正文仍可能整篇标成 Front matter；需要版式级标题识别（升 `PARSER_REV` + 全库重灌）。

- Springer Nature 系出版商落地页重定向，`kb_fetch` 自动下载失败时按手动路径处理。



### 引擎版本



`VERSION` 3.4.0 → **3.5.0**；`PARSER_REV` 保持 5。



## [1.6.7] - 会话级状态与 `/kb` 命令 + 相关性地板 + References 判定重做 + 工具注册竞态修复



### ⚠️ 升级须知（4 条破坏性变更，请先读这里）



1. **老库必须重灌**：`PARSER_REV` **4 → 5**（「References 判定重做」改了分块口径）。升级后整库会被标记为**分块陈旧**（`kb_stats` 报 `stale_kind=chunk`），需要 `kb_ingest(rebuild=true)` 重灌；`chunk` 级陈旧时插件**不再提供"只刷新元数据"**这个无效选项（刷元数据不重切块，选了也不生效）。316 篇实测 **219 秒**，期间自动转后台，用 `kb_status(job_id=…)` 轮询。**重灌只改分块边界、不丢结果，但排序会有小幅抖动**（同一批 20 条库内查询实测：17 条 top1 不变、0 条结果变少；同时 2 篇原本"整篇查不到"的文档恢复可检索）。

2. **同样的查询，结果会变**：新增**相关性地板**（库外问题不再返回 Top-3 垃圾，改为 `verdict` / `no_hit` / `closest`）、`filters` 归一化（连字符/下划线/连续空格/大小写）与 `authors` **分词 AND** 匹配。

3. **必须重装 npm 包**：包新增 `exports["./client"]` 与 `dsh.client`（客户端半边：来源卡片 + 会话栏指示条）。只改依赖版本号而不重装，客户端不会生效。

4. **状态作用域变化**：`scope` / `depth` / `strict` / `enabled` / `diligence` 由**全局单份**改为**按会话隔离**。旧实现里第二个会话起不再询问、且某个会话的改动会污染整个进程；升级后每个会话各管各的，工作区默认值（`/kb save`）才跨会话。



### 修复：启动时 `kb_*` 工具一个都不注册（issue #1）

- `inject` 补上 `subprocess`（`npm-package/lib/index.js`、`plugin/host.js`）。原因：cordis 只等待 `inject` 中声明的服务，而 loader 并发激活各 entry（`cordis-plugin-loader` 用 `Promise.allSettled`），本包体积小、往往在 `@deepseek-ai/dsh-subprocess-local` 注册服务之前就执行 `apply()`，此时 `ctx.get("subprocess")` 返回 `undefined`（未注册返回 `undefined` 而不抛错）→ 提前 `return`，10 个工具全部丢失。声明 inject 后 cordis 会 park 本插件直到该服务就绪

- 动态插件侧（`plugin/host.js`）同样受影响：沙箱的 `ctx.get(name)` 是"可选查询"、不要求声明，服务未就绪时同样是静默丢工具；属性访问 `ctx.subprocess` 才必须声明

- 保留 `ctx.get("subprocess") === undefined` 的兜底日志（措辞改为 "despite inject"），便于诊断注入被改坏的场景



### 修复：嵌入/精排不可用时静默降级，用户看不到原因（issue #2）

- `kb_ingest` 新增返回字段 `embedding_error` / `vectors_missing` / `retry_secs`；插件在「N 块 / 0 向量」旁直接给出原因与下一步动作。此前只有 `embedding: null`，用户看到的是一个"成功"却没有任何解释的入库结果

- `kb_stats` 新增 `embedding` / `embedding_error` / `vectors_missing`（只反映本进程已有的加载结果，不主动加载模型），插件渲染 `health.missing_vecs` / `health.orphan_chunks`

- `kb_search`/`kb_rag` 的渲染层此前丢弃引擎的 `note`，降级原因（「向量索引缺失，降级为纯关键词」）到不了用户；现在透传含"降级"的 note。1.6.6 已按 `mode_used` 渲染检索方式，本次补齐原因



### 修复：模型加载失败被永久缓存 + 修好环境后补不回向量（issue #2）

- `get_embedder()` / `get_reranker()` 的失败状态此前在守护进程内永久短路：依赖装好、模型就位后同一进程依然返回 `None`，表现为"修了还是没用"，必须杀掉守护进程或重启 DSH。新增 `KB_MODEL_RETRY_SECS`（默认 120 秒，`0` = 每次重试，负数 = 旧行为）：失败过期后自动重试

- 新增引擎命令 `reload`：清除失败缓存并立刻重试（`drop_models=true` 连已加载模型一起释放；`rerank=true` 顺带探测精排模型）。已登记到 `kb_engine.py` 的两处命令表与 `plugin/kbrag.plugin.json` 的 `engine.commands`

- 增量入库在内容未变时直接 `skipped` 返回、从不补向量，所以"修好环境后重跑 `kb_ingest`"过去补不回来（只能 `rebuild=true` 全量重灌，312 篇约 322 秒）。现在该分支会对已入库文档做一次"只补缺失向量"，并把补出的数量计入 `totals.vectors`；向量齐全时只是一条 SELECT，代价可忽略

### 新增：GPU 感知（设备可见、批大小可配、OOM 有兜底）

- **设备可见**：`kb_stats` / `kb_ingest` 新增 `device` 字段（`requested` = `KB_DEVICE` 取值、`torch` 版本、`cuda_available`、`gpu` 名称、各模型实际 `device`、以及 OOM 回退记录）。此前"装了 CUDA 版 torch、模型却仍跑在 CPU"完全看不出来——与 issue #2 的可见性同源

- **设备可控**：`KB_DEVICE=auto`（默认，不改动 sentence-transformers 的自动选择）/ `cpu` / `cuda` / `mps`。默认路径下装上 CUDA 版 torch 即自动使用 GPU，无需改代码

- **批大小可配**：新增 `KB_EMBED_BATCH`（默认 CPU 32 / GPU 128）与 `KB_RERANK_BATCH`（默认 CPU 16 / GPU 64）。原来两处写死（32 / 16），GPU 上喂不饱算力

- **OOM 不再是死路**：`encode()` / `rerank()` 捕获显存不足 → 清 CUDA 缓存 + 缩到 batch 4 重试；仍 OOM 则把模型回退 CPU 重试，并把"已回退 CPU"记进 `device.note`。否则一次瞬时 OOM 就会变成"整个会话再也用不了向量"（issue #2 的永久缓存坑）

- 引擎 `VERSION` 3.1.0 → 3.2.0（`PARSER_REV` **4 → 5**，见下面「References 判定重做」一节 —— **升级后老库会被标记为分块陈旧，需 `kb_ingest(rebuild=true)` 重灌**，见文首升级须知）；搜索缓存 key 含引擎 token，升级后不会复用旧响应



### 新增：GPU 自动配置与 CPU 兜底增强（探测 / 显存分级 / 折半梯次 / reload 可恢复）



- **真实可用性探测**：`auto` 与显式 `cuda*` / `mps` 不再只信 `torch.cuda.is_available()`，而是先在目标设备上做一次 8×8 矩阵乘并同步（`_gpu_probe`）。原因：**驱动报告有卡 ≠ 能跑内核** —— 驱动与 CUDA runtime 版本不匹配、容器/WSL、显卡处于独占计算模式，这些在 `is_available()==True` 时照样失败；不探就会把失败推迟到模型加载期（代价更大、报错更难懂，三级加载链还会在 GPU 上连撞几次）。探测失败即粘性关闭 GPU 并把原因写进 `device.gpu_disabled_reason`。`KB_GPU_PROBE=0` 可跳过探测（保留"先试一次"的旧行为）。

- **显存分级批大小**：显存 <4 GB → 嵌入 16 / 精排 8，<8 GB → 64 / 32，≥8 GB 保持 128 / 64；显存查不到则沿用历史默认。用于保护共享显存的轻薄本。实测本机 32–256 之间吞吐无差别（167.6 → 164.7 块/s，噪声级，瓶颈在 CPU 侧分词），所以**降批不牺牲速度**。`KB_EMBED_BATCH` / `KB_RERANK_BATCH` 仍然最优先。

- **批大小跟着模型实际所在设备**：运行期回退 CPU 之后不再继续用 GPU 的 128，而是回到 CPU 默认（32 / 16）。

- **折半梯次 + 记忆**：设备类错误不再"一步掉到 batch 4"，而是折半 → 再缩到 4 → 才回退 CPU；**能跑通的批大小会被记住**，同一进程后续调用直接从它开始（此前每次调用都要重新撞一遍 OOM）。

- **体检无副作用**：`kb_stats` / `device_report` 只回答"按当前已知信息能不能用"，不触发探测、也不因此关闭 GPU —— 一次瞬时故障不该被一次只读查询固化下来。

- **`reload` 可恢复**：`reload` 现在重置设备判定（`_CUDA` / `_GPU_OK` / 探测结果 / 显存缓存）、清空批大小记忆与设备说明，并在响应里返回 `device` —— 修好驱动或装上 CUDA 版 torch 后**不必重启 DSH**（与 issue #2"模型失败不再永久缓存"同源）。模型若已落在 CPU，需要 `drop_models=true` 才会重新加载到 GPU。

- **报告补齐**：`device` 新增 `probe` / `vram_gb` / `batch`（含 `env` / `gpu_tier` / `effective` 与 CPU·GPU 默认值）；`kb_stats` 补上此前缺失的 `reranker` 字段（精排模型名过去只在检索响应与 `reload` 响应里可见）。

- 设备类错误识别扩到 `mps` / `rocm` 特征串；刻意**不**加 `hip` / `metal`（会误伤 `chip` / `metallurgy` 这类普通错误文本），保持"非设备故障原样上抛、不被兜底掩盖"的不变量。

- 回归：`tests/suites/s_gpu.py` 19 → **52 条断言**（探测失败/成功、`KB_GPU_PROBE=0`、显存分级、梯次与记忆、回退后批大小、体检无副作用、MPS/ROCm 识别、`reload` 重置）；全量 15 suite / **413 断言**。设备自动配置**不影响检索结果**：同库同查询 top1 与得分与改动前逐位一致。



### 文档：写明 `filters.journal` 的可用范围（BACKLOG §2.8 的 ④，纯文档，无行为变更）

- **问题**：`extract_meta()` 从不给 `journal` 赋值，只有 Zotero 迁移会写入。因此 `kb_ingest` 建起来的库里该列恒为 `NULL`，`filters.journal` 必然零命中——而工具描述此前只写"期刊子串匹配"，等于给了模型一个静默失效的过滤器。

- **改动**：`filterSchema.journal` 的字段说明与 `kb_search` 的 filters 说明（`plugin/host.js` 与 `npm-package/lib/index.js` 两个副本、`mcp-server/server.py` 的 `kb_search`/`kb_rag` docstring）都写明"仅 Zotero 迁移填充，`kb_ingest` 入库的文档为 `NULL`，用它过滤通常零命中，请改用 authors/year/title"；`README.md` / `README_CN.md` / `npm-package/README.md` / `mcp-server/README.md` 与 `docs/DESIGN.md`（§4、§5）同步说明。

- **未做**：字段本身的补全（Crossref 按 DOI 反查权威期刊名）与 §2.6 的 DOI 补全合并评估，仍留在 `docs/BACKLOG.md` §2.8 的 ③。



### 发布前隐私清理（仅注释与文档，无行为变更）

- `kb_engine.py`（及 `npm-package/kb_engine.py` 副本）中说明"PDF `/Author` 可能是排版/制作人员"的三处注释、`CHANGELOG.md` 的实测案例、`docs/BACKLOG.md` §2.8 与 §2.11 的实测记录里含**真实姓名与真实期刊名**（来自实测 PDF 的生产元数据与 Zotero 记录）。按 `AGENTS.md` 的发布约定统一换成中性占位（`Smith, John`、`Author A`、`Carbon`），具体无关命中文献名改为"三篇不同主题的文档"。

- 引擎文件因此哈希变化（`fde65ed6` → `ae1da639`），但**只动了注释**：功能与行为不变，`kb_engine.py` 与 `npm-package/kb_engine.py` 仍逐字节一致。



### 修复：References 判定重做 —— 消除"整篇不可检索"（PARSER_REV 4 → 5）



- **问题**：重灌后 3290 块（13.9%）被判 weight=0，其中 **2 篇文档整篇没有任何可检索分块**（用户既搜不到、也没有任何提示），4 篇 >50% 被吞。根因是"像不像条目编号"这条判据太松：作者单位行（`1,2,3,*`）、正文编号列表、末页图注数字都能触发。

- **条目判据改为按参考文献的版式特征**：① 编号在条目首位且全文递增（`1` / `1.` / `[1]`）② 通常落在文末 ③ **人名一定在首位**（`姓, 首字母` / `首字母. 姓` / 拼音姓名 / `姓 et al.`），其后依次是期刊缩写、年份、卷页。正文编号列表（`1. Introduction…`）在这一条上直接出局。中文文献等非英文版式回落到"逐条证据分"（DOI/卷页/年份）兜底 —— 只用人名判据会丢掉约 250 个引用块的标注。

- **位置口径统一为字符占比**（原为段落序号）：同一篇里两种口径能差一倍，实测 11 篇真参考文献因此被整条漏掉。标题门 0.5、无标题引文链门 0.3。

- **总量上限改为字符占比**（0.6）：段落占比会把"每条参考文献单独成段"的 PDF 误伤（实测 60% 段但仅 29% 字符）。超限即放弃判定，整篇按正文索引。

- **新增整篇兜底**：分块后若没有任何 weight>0 的分块，把最后一节（≥800 字符）按 weight 1.0 写回，section 标记 `<原节> (rescued)` —— 保证"任何文档都不会从检索里消失"。

- **可观测**：`kb_stats` 的 health 新增 `docs_without_retrievable_chunks` + `blind_sample`；插件渲染「⚠ N 篇文档没有任何可检索分块」。升级提示分型：新增 `stale_kind`（chunk / meta）与 `CHUNK_AFFECTING_REVS`，`stale_kind=chunk` 时**不再提供**"只刷新元数据"这个无效选项。

- **实测（同一 316 篇库上 rev4 与重灌后 rev5 逐项对比）**：整篇不可检索 2 → **0**（块口径与字符口径一致）；被吞 >50% 的文档 4 → **3**（字符口径 7 → 4）；weight=0 块占比 13.92% → **14.55%**（可检索分块 20345 → 20110，-1.2%）——被判为参考文献的块略有增加，但**查询级实测库内不丢结果**：20 条库内查询 0 条结果变少、0 条被判无命中，17/20 的 top1 不变。少数查询的 top1 会 ±1 位抖动（分块边界变化会连带改变精排分）：其中一条 top1 换成了原本"整篇查不到"的文档（兑现本节承诺），另一条换成了相关性更弱的文档（正确那篇退到 #2）——重灌是净收益，但不是"排序完全不变"。



### 修复：相关性地板 —— 库外问题不再返回 Top-3 垃圾



- **实测标定**（316 篇真实库，12 个库内问题 vs 8 个库外问题）：裸精排分 库内 min 0.685 / 中位 0.996，库外 max 0.072 / 中位 0.020（空隙极大）；**最高余弦 库内 min 0.691 vs 库外 max 0.688（基本重叠）**。

- 因此：`verdict`（相关/弱相关/无关）+ `no_hit` + `max_score` + `floor` + `closest`（无命中时给"最接近的 5 篇"）。`KB_MIN_RERANK` 默认 0.10、`KB_MIN_RERANK_WEAK` 默认 0.35；**纯向量/纯关键词路不做"无关"判定**（余弦不可分离，硬判就是在刀尖上赌）。

- 候选从二元组改成三元组 `(下标, 加权分, 裸分)`：地板只能按裸分判（加权分被章节权重乘过 1.0–1.5，量纲会错位）。

- 插件两侧渲染：无命中给出理由与"库内最接近的 N 篇"，并明确要求如实说明、不要再反复改写同一句话重试（深挖档改出"补库三步"，见下面「显示层四处误报」一节的第 4 条）。



### 修复：无命中/弱命中不入缓存 + 缓存 key 稳定性



- 缓存写入门槛去掉 `and results`：负结果同样入缓存（索引/元数据变化时 `cmd_ingest` 会清缓存，key 含解析器 token，不会陈旧）。

- 修掉一个真 bug：缓存 key 里原先是运行时的 `_RERANK_NAME`，模型加载前是 `None`、加载后变成模型名 → **某进程第一次 deep 检索写下的缓存行永远命中不了**。改用配置名 `RERANK_KEY_NAME`。

- 地板/精排参数并入 cache key：改了阈值不会复用旧结论。



### 新增：会话级状态 + `/kb` 命令 + 三档关闭 + 深挖模式



- `scope/depth/strict/enabled/diligence` 改为**按会话隔离**（会话键取 `exec.agent.id`，即 SessionId）。旧实现是插件闭包里的单份变量：第二个会话起不再询问、某会话改动污染全 app。

- 状态落 `kb_scope` / `/kb`；工作区默认值存 `<工作区>/.kb-rag/state.json`（引擎新增 `state` 命令代读写，插件不直接碰文件系统）。`/kb save` 才持久化（第一版实现直接持久化，`/kb both` 会污染之后所有新会话）。

- `/kb` 命令（direct UI handler，不进模型）：`status` / `kb|both|web` / `quick|deep` / `strict on|off` / `thorough|normal` / `off [hard|search]` / `on` / `save` / `policy`。

- 三档关闭：**软关闭**（工具在，调用即返回 `kb_rag_disabled`，不拉守护进程）/ **硬关闭**（运行时撤掉 10 个工具注册，无需重启）/ **半关闭**（只撤检索，保留入库与统计）。

- **深挖模式**：用户明确要求"仔细找/慢慢来/别省时间/把相关文献都找齐"时用 `kb_scope(diligence="thorough")` 或 `/kb thorough` —— 解除"≤3 次调用、无命中即停"的省成本纪律，改为「反复检索 → `kb_fetch(ingest=true)` 补库 → 引文关联 → 增量入库 → 再查」的循环；结果层的"叫停类"规则在该模式下自动让位给"下一步补库"的动作指令。配套：`kb_fetch` 新增 `ingest=true`（下载即入库），citations 条目新增 `doi` 字段（可直接据此补库）。

- `userQuestions` 改为**调用时**惰性读取（apply 期一次性捕获会在服务未注册时静默跳过所有询问）；**不写进 `inject`** —— 可选服务未注册会让插件永远 park。



### 修复：动态插件半边（`plugin/host.js`）与静态半边对齐



- 上一节的会话级状态 / `/kb` 命令 / 三档关闭 / 深挖模式此前**只落在 npm 包那一半**：动态插件侧仍是闭包里的单份 `scopePref/scopeDepth/scopeStrict`（第二会话起不再询问、改动污染全 app），没有 `/kb`，也没有 `diligence`。本次把两者对齐：会话级状态（含 `askedAt`/`netAsked`）、工作区默认值 `state.json` 读写、`/kb`（`status`/`kb|both|web`/`quick|deep`/`strict on|off`/`thorough|normal`/`off [hard|search]`/`on`/`save`/`policy`）、软/硬/半关闭与 `/kb on` 重新注册、`kb_scope` 的 `diligence`/`save`、`kb_fetch` 的 `ingest=true`、`presentationMeta`（来源卡片元数据）与 `presentCall`。

- 描述层与结果层改用镜像块：`plugin/host.js` 现在通过内嵌的 `KBG`（`tools/sync-host-guidance.mjs` 从 `npm-package/lib/guidance.js` 生成，`--check` 防漂移）调用 `guidedDescription` 与 `resultNotes`，删掉了宿主侧手写的 `kbResultNotes` 分支。两个半边的 10 个工具现在**逐字段一致**（描述、参数 JSON Schema、输出 schema、`timeoutMs`、呈现器）。

- **修掉一个只在动态半边出现的真 bug**：沙箱对工具 `execute` 的返回值做 lossless-JSON 校验，`undefined` 字段会直接报错 —— `kb_scope` 返回 `strict_note: undefined`（strict 关闭时的默认路径）因此**每次调用都失败**（`Error: … strict_note must be lossless JSON data …`）。现在返回前剔除 `undefined` 字段。静态半边不受此约束，但响应形状保持一致。

- **另一条沙箱约束（对齐时踩到、已加回归）**：动态半边的 `harness.registerTool` 只接受 `harness.defineTool` 返回的**同一个对象**（上面有个不可枚举的 Symbol 标记）—— 照搬静态半边那样 `Object.assign({}, spec, …)` 包一层 `execute` 会丢标记，注册时报 `dynamic tool registration must use a tool returned by harness.defineTool(...)`，后果是 10 个工具全不注册。动态半边改为**原地替换 `execute`**，并在包装函数上记住原始实现，`/kb on` 反复重注册也不会层层套娃。

- 顺手修掉 `kb_rag` 描述里两处引号与静态半边不一致（`"…"` → `「…」`），这是两半唯一的描述差异。

- 新增 node suite `host_half`：以函数体方式加载 `plugin/host.js`、harness 用真实 `sandboxDefineTool`（因此会真正校验 schema / 渲染块 / JSON 可克隆），覆盖 inject 不得含可选服务、10 个工具、描述与结果注入、`/kb` 三档关闭与会话隔离、深挖分档、`commands` 服务缺失兜底，并逐字段比对两半的工具定义。

- **客户端半边同样对齐**：`plugin/client.js` 此前只有"解析结果文本里的链接"这一条路，既读不到宿主刚补上的 `presentationMeta`（结构化 sources/verdict/closest），也没有无命中理由、弱相关提示与会话栏指示条。现在两个客户端半边跑同一套渲染逻辑（结构化 meta 优先 + 文本退回、作者/年份/章节、无命中理由与最接近的几篇、`/kb` 指示条），并声明 `inject: ['slots']`；`client_half` 套件把同一组断言对两个半边各跑一遍，并逐条比对两半的中文文案集合。



### 修复：显示层四处误报（软关闭报「0 文档」/ 开关四档塌成两标签 / 重复绝对路径 / 深挖与「别换词」对撞）



- **软关闭时 `kb_stats` 谎报空库**：软关闭的 wrapper 只回 `{ok, kb_rag_disabled, scope, note}`，没有 `docs/chunks/vectors`，渲染器却直接落到统计行，输出「0 文档 / 0 块 / 0 向量」——用户会以为库被清空了。现在渲染「**kb-rag 已关闭**（范围 kb）—— …当前处于关闭状态…」，并把 `note` 原样带出。两半同步。

- **`/kb status` 的开关四态塌成两标签**：状态卡只判 `st.enabled` 布尔，于是 `on` 与 `off search` 都写"开"、`off` 与 `off hard` 都写"关（软关闭）"——`off hard` 已经把 10 个工具全撤掉，卡片上完全看不出来（同一张卡的 `- 工具注册数：N / 10` 就在下一行，两行互相矛盾）。现在按 `enabled` + 实际注册数**无损推出**档位：`开` / `开（仅检索工具：写库类已卸载）` / `关（软关闭：工具仍在注册表里…）` / `关（硬关闭：工具已卸载，仅 /kb on 可恢复）`。不新增持久化字段，旧 `state.json` 同样适用。

- **每条来源重复打印一行绝对路径**：无 DOI 的证据先印「无 DOI · score … · 文件：`xxx.pdf`」（基名），紧接着又推一行 `C:\…\papers\xxx.pdf`。信息重复，且每篇来源泄露一次本机目录结构（`r.path` 与 `r.file` 引擎都会给）。删掉该行；定位文件用基名 + `kb_stats` 里的库根即可。

- **深挖档下两条指令自相矛盾**：规则层在深挖档会跳过"叫停类"规则、换成"补库循环"（`换术语 / kb_fetch / related`），但**渲染层两种档位都会跑**，曾无条件写「不要再换词反复重试」——用户在深挖档看到的就是同一块输出里既有"去补库"又有"别重试"。现在渲染层读 `__diligence` 分档：深挖档出补库三步，默认档出"如实说明 + 按 scope 转 `web_search`"。

- 顺手消掉"换词"这个词本身的自相矛盾：调用纪律第 1 条要求"每次必须换实质策略（中文→英文术语 / 放宽 filters / 换同义术语）"，第 2 条与无命中规则却说"不要再换词连试／不要再换词重试"；`kb_scope` 的 `diligence_note`（默认档）更是把两者写进同一句——「一次提问最多 3 次检索，**每次换实质策略**；无命中就如实说明，**不要换词穷举**」。统一改为"不要再反复连试／不要再反复重试"。`npm-package/lib/guidance.js` 是唯一源，`plugin/host.js` 的镜像块由 `tools/sync-host-guidance.mjs` 重新生成（`--check` 已通过）；`diligence_note` 那处是两半各一份的活文案，逐字对齐。

- 回归：`s_host_half` 与 `s_plugin_harness` 各 +8 条（渲染层分档、绝对路径不得出现、`kb_stats` 关闭文案、状态卡三档区分、`kb_scope` 默认纪律文案），`s_guidance` +2 条（默认档措辞、纪律文本不再出现"换词"）；两半逐条对齐。全量 15 suite / **380 断言** / 0 失败。



### 修复：filters 归一化



- `title/authors/journal` 两侧同时归一（连字符/下划线/连续空格 → 单空格、小写）。实测现场：`Chemical-vapour deposition of graphene on copper` 用空格写法查过 3 遍（含 2 次零命中）。

- `authors` 改为**分词 AND**：`Smith J` 命中 `Smith, J. A.; Jones, B.`（整串子串匹配在标点/顺序不同时必然零命中，这是 agent 穷举 author filter 的直接原因之一）。



### 修复：GPU 兜底做成硬保证



- **加载期**就撞 CUDA（驱动/内核不匹配、cuDNN/cuBLAS、加载期显存不足）时退回 CPU 再加载一次，并把本进程 GPU 标记为不可用（sticky）—— 旧实现会在同一条路上连撞三次（本地缓存 → 下载 → 镜像）全部失败，最终把模型判成不可用，而 CPU 明明能跑。

- 设备探测每进程最多一次（含失败结果）；CUDA 不可用或已判定不可用时 `device_kwargs` 直接给 `device="cpu"`，不给上游自动选择再去碰 GPU 的机会。

- 运行期兜底从"仅 OOM"扩到整类 CUDA 错（内核不匹配 / device-side assert / 设备丢失）：清缓存缩批 → 移到 CPU → 再失败才抛。非设备故障照常上抛，不被兜底掩盖。

- `KB_DEVICE` 现在对**精排**同样生效（此前精排三处构造都没传 device）；`_move_model_to_cpu()` 兼容 `CrossEncoder`（本身不一定有 `.to()`，退到 `model.model.to()`）；设备说明按链路记账、正常加载成功时清除。

- `device_report()` 新增 `gpu_usable` / `gpu_disabled_reason`（torch 未加载时不主动 import，保持 `kb_stats` 便宜）。



### 新增：npm 包补上客户端半边



- `npm-package/lib/client.js`（按 DSH 客户端 bundle 的 lazy-CJS 形态：`window.__ModuleLoader__.load({ id, factory })`，导出 `apply` / `inject`）+ `package.json` 的 `exports["./client"]` 与 `dsh.client`。

- 内容：`kb_search` / `kb_rag` 的**来源卡片**（可点击 DOI、作者/年份/章节、弱相关提示、无命中时显示理由与最接近的几篇）与会话标题栏指示条。

- 宿主侧配套：`output.presentationMeta` 投影结构化 sources/verdict/closest（`ContentBlockMap` 只有 text/reasoning/image/tool-call/tool-result，没有可自造的通知块类型）。

- 修掉一个真 bug（两个客户端半边都有）：退回路径的正则按「`[1] [标题](链接)`」写，而宿主渲染的是「`1. [标题](链接)`」→ 永远匹配不上、没有 meta 时卡片恒显示"无命中"。



### 变更：精排成本可配、扫描可观测、提示镜像生成



- `KB_RERANK_CHARS`（默认 1800，截到 512 约 3× 快）、`KB_RERANK_POOL`（候选池下限，默认 20）。

- 检索响应新增 `scan`（参与检索的分块数、读取耗时、是否加载了向量、语料缓存是否命中、超阈值提示）：库变大时这是第一个瓶颈，以前完全不可见。纯关键词路不再 JOIN `vecs`（省掉全部向量 BLOB）。

- **语料缓存**：按 (库路径, 是否要向量, `MAX(chunks.id)`, `COUNT(docs)`, WHERE) 记账，同会话里换查询词不再重复读取（实测 167 ms → 0–1 ms）；签名变化（入库/清库/过滤变化）即失效，`KB_CORPUS_CACHE=0` 可关、`KB_CORPUS_CACHE_MAX`（默认 6 万块）限制常驻规模。

- **BM25 提速**：小写文本与平均长度按语料签名缓存，并把"df 一遍 + tf 一遍"合并成一遍 —— 实测 302 ms → 54–125 ms（2.2–3.1×），**8 个查询（含中文）逐位一致**（`_test_bm25_identical.py` 用 git 上一版实现做 A/B）。

- 检索侧阶段成本已实测留档（`docs/BACKLOG.md` §2.9）：当前 20345 块下扫描占 deep 约 12%，精排才是绝对大头；架构级索引化（FTS5 等）明确推迟并写明重新评估的触发条件。

- MCP 侧对齐：`kb_fetch` 增加 `ingest` / `kb_root` 参数（下载即入库），与 DSH 侧一致。

- 新增 `tools/sync-host-guidance.mjs`：动态插件半边（`plugin/host.js`）的提示文本由 `lib/guidance.js` **生成**（`--check` 可检测漂移），根治"两半手抄必然漂移"。

- 提示层结果规则限定到检索类工具（`kb_ingest` / `kb_zotero` 也带 `embedding_error`，但那里的文案由 `renderIngest` 自己给；用检索口径会说成"本次检索已退化"，误导）。



### 修复：缓存一致性审计（提前退出与"缓存永不失效"专项）



一次针对性复查（"乱七八糟的提前退出 + 缓存永远无法命中/失效"），共 6 处：



- **内存语料缓存看不到"只改元数据"的写入**（本次新增缓存引入）：`metadata_only` 刷新后

  `title/authors/year/doi` 变了，但 `MAX(chunks.id)`/`COUNT(docs)`/`MAX(indexed_at)` 全都没变 →

  同一守护进程里的检索继续返回旧元数据（而 `kb_stats` 走另一条查询显示的是新值，"一半新一半旧"）。

  修法两层：① 写库命令（`ingest`/`zotero`/`dedup`/`clear`）结束后显式 `_invalidate_caches()`；

  ② 语料缓存 key 增加**库文件指纹**（主库 + WAL 的 mtime/大小）与 `MAX(indexed_at)` ——

  覆盖跨进程写入（另一个 CLI/后台子进程写同一个库时，进程内钩子根本不会被调用）。

- **缓存条数没有上限**（本次新增缓存引入）：key 含过滤条件，每条又是整库分块副本 ——

  多试几种 filters 就能把守护进程撑到几百 MB。新增 `KB_CORPUS_CACHE_ENTRIES`（默认 2）按插入顺序淘汰；

  BM25 缓存同样受约束。

- **查询响应缓存表无上界**：每个不同查询一行、只在入库/元数据变化时整体清空。新增

  `KB_QUERY_CACHE_MAX`（默认 3000，每 200 次写入修剪一次，保留最近 N 条）。

- **`_REL_CENTROID`（关联文献的文档质心）只在部分写路径清理**：补进 `_invalidate_caches()`，

  所有写库命令走同一条失效路径。

- **`_ingest_file` 的 `duplicate` 分支同样不补向量**：与 `skipped` 分支同理——内容已在别处入库

  不代表那篇的向量是齐的（模型不可用时入的库同样是 0 向量）。现在也补一次，并把数量计入 `totals.vectors`。

- **`cmd_clear` 的 docstring 写在语句之后**（等于没有 docstring）；插件侧

  **`askScopeOnce` 与持久化默认值的读取竞态**：进程重启后的第一次检索会在 `persisted` 还是空对象时

  就判断"没记住偏好"，把已经答过的范围又问一遍 —— 现在先 `await` 读取再决定是否询问。

- 另外给插件的按会话表加了条数上限（100），避免 GUI 长跑后 `sessionStates`/节流表无限增长。



验证：新增 `_test_cache_staleness.py`（同进程写入 + **跨进程**写入两个场景都必须读到新值，且

`scan.corpus_cached` 如实反映是否重读）与 `_test_corpus_cache.py` 的条数上限断言；全量回归 12 组通过。



### 修复：引文关联的回归（全库实测驱动）



References 判定重做后必须复核**引文关联**是否还准 —— 即"文内 `[n]` 编号能否在文末找到对应条目"。

用同一批 316 篇真实 PDF、只解析一次、两套切块各跑一遍（脚本 `_cites_compare.py`）：



| | 改前 | 改后 |

|---|---|---|

| 文末能解析出的条目数 | 16479 | **16929** |

| 文内引用编号（去重） | 15695 | 15813 |

| 能对上的编号数 | 12541 | **12911** |

| **命中率（按编号加权）** | **79.9%** | **81.6%** |

| 逐篇 | — | 改善 25 / 持平 273 / 变差 10 |

| 完全解析不出条目的文档 | 54 篇 | **38 篇**（新增可用 21 / 失效 5） |



四处修复（各有实测依据）：



- **紧贴式条目正则**改为 `(?=[A-Z](?:\.|[a-z]))`：既认 Wiley 的 `1A. Author` / `1Author`，又排除

  `2D materials` / `3D printing` / `4H-SiC`。上一版写成 `[A-Z][a-z]`，把 Wiley 式整表排除

  （某篇综述 237 条只剩 5 条）。

- **巨段文献表通道**（阶段 3b/3c）：整张文献表被 PDF 抽成一两个大段、条目还常在词中换行时，

  行首锚定的链检测完全看不到（某篇 59 条、另一篇 54 条整表丢失）。现在既支持"任意位置的编号 +

  递增链"，也支持"按段判定"（`_ref_para_is_list`，不要求编号严格递增 —— 双栏抽取会让编号交叉）。

- **补充材料编号**：编号接受字母前缀（`S1.` / `[S1]` / `[S1–S3]`），条目与文内引用两侧都支持；

  条目键统一走 `_ref_num_key()`（`S12` → 12），避免 `int()` 直接抛错。

- **位置口径按字符**（此前已改）。



**两条被实测否掉的路线**（已从代码里删除并在注释里留档，避免以后再走一遍）：



- `REF_MAX_CHAR_SHARE`（"参考文献超过 60% 字符就整段作废"）：把综述类大文献表一起丢掉

  （某篇 190 条、某篇 237 条 → 条目归零），命中率被压到 **79.2%**、失效 11 篇。

- 逐段"散文退回"（把 References 区里明显散文的段落退回正文）：依赖"这段没检出条目"，

  而条目样式认不全（`(1)`、`【1】`、作者-年份式都不认）→ 真文献表被误退，

  命中率 **79.8%**、失效 13 篇。正文被吞的代价改由"整篇不可检索兜底"承担。



### 未做 / 待验证（诚实记录）

- **客户端半边需在真实 Web GUI 里确认**：官方没有给出第三方包手写该 bundle 的公开规范（是否接受手写、`require("react")` 的外部化规则）。加载失败不影响核心功能（工具与 markdown 来源链接由宿主渲染）。两个半边（npm bundle 与动态插件函数体）现在都已覆盖同一组渲染断言，但"在 GUI 里真的被 materialize"仍需人工看一眼。

- **十万块级的索引化改造未做**：`_search_core` 仍是 O(库规模) 扫描（已加 `scan` 观测与提示）；方案（FTS5 / 倒排 + 向量分级）记在 `docs/BACKLOG.md`。

（"动态插件半边的会话级状态未对齐"已于本轮修复，见上面的"动态插件半边与静态半边对齐"。）



## [1.6.6] - 元数据刷新通道 + 陈旧数据检测 + 入库进度可见 + 检索语言归 AI 层



### 新增：元数据刷新通道（`kb_ingest`）

- **`metadata_only=true`**：只重跑解析与元数据抽取并 `UPDATE docs`（标题/作者/年份/期刊/DOI），**不重切块、不重嵌入**。实测 312 篇 **28–30 秒（约 90 ms/篇）**。存在的理由：增量入库按 sha256 跳过未变文件，所以引擎的解析改进**不会自动作用于老库**——实测一处抽取改动漏掉了 49 篇的 DOI，直到一次全量重灌（322 秒）才暴露

- **`rebuild=true`**：按库内现有路径**原地重灌全部文档**（引擎自己从库里取路径）。避免由调用方传目录：`force` 会绕过去重检测（`if dup is not None and not force`），传目录会把内容重复的文件当新文献重复入库（实测会多插 31 个重复文件 + 一个 Office 临时锁文件）

- 元数据刷新走**只读首页**的快通道（新增 `read_first_page()`）：标识符/年份/标题的判据全部落在 `page1` 与 PDF 元数据上，因此结果与全量解析一致、成本降到约 1/10（首页无文本层或非 PDF 时自动回退全量解析）



### 新增：DOI 与元数据的抽取改进（`PARSER_REV` 2 → 3）

- **DOI 增加 XMP 来源**：部分出版商 PDF 正文里根本不印 DOI，只写在 XMP 元数据里（实测 Science Advances / RSC / Nature 系）；**16 篇**因此恢复，全库 DOI 覆盖率 **46% → 66%**（191 → 207 篇）

- **不再盲信 PDF 生产元数据**：`/Author` 形如单个「姓, 名」（排版/制作人员）且首页或文件名给出多作者信号时弃用、改走文件名回退；标题里的生产残片（如 `*.indd`）一律拒绝。实测某篇的 `title='manuscript-v3 Review.indd'`、`authors='Smith, John'` 被修正为真实标题与作者，并因此**恢复了「引文 → 库内匹配」**（`[库内]` 标记此前静默失效）



### 新增：陈旧数据检测（schema v3 → v4）与升级提示

- 每条 `docs` 记录写入 `indexed_with`（形如 `<引擎版本>/rev<N>`）；`PARSER_REV` **只在改动会写进库的解析逻辑时 +1**——判定只看 rev、不看引擎版本号，否则每次发版都会把整库标成陈旧，提示变成噪音

- `kb_stats` 新增 `stale_docs` / `stale_sample` / `parser_rev` / `indexed_with`

- DSH 插件在**会话内首次检索时**询问一次（仅当 `stale_docs > 0`）：暂不处理 / **只刷新元数据（秒级）** / 全量重灌（自动转后台）



### 新增：入库进度可见（第 10 个工具 `kb_status`）

- DSH 侧此前是同步调用，30 分钟时限内**没有任何进度输出**；现在**由引擎自己**判断批量大小并转后台（`async_if_large`，阈值 `KB_ASYNC_THRESHOLD` 默认 25），立即返回 `job_id`，用新增的 `kb_status` 轮询：`running` 给出已处理/错误/分块数，`done` 给出 totals 与最近文件，`error`/`not_found` 如实说明

- 计数在引擎侧完成（不在 JS 宿主里引入文件系统访问）；后台任务的 `progress_path` 保证不会二次 fork

- 工具数 **9 → 10**；DSH 与 MCP 两侧现在都有 `kb_status`（此前只有 MCP 有，文档里"用 kb_status 替代 kb_scope"的表述一并订正）



### 改进：检索语言归 AI 层

- 工具描述与 README 明确：**query 用英文术语串**（3–12 词，结构「材料/体系 + 方法/工艺 + 性质/表征」），年份/期刊/作者放 `filters`，需要中文文献时用原话再发一条；**引擎按原样检索、不翻译**

- 引擎新增零成本检测：query 含 CJK 且库内中文占比 < 10% 时，响应附 `lang_note` 说明（BM25 关键词路空转、命中主要由跨语言向量匹配决定），**不改写查询**；渲染层显示该提示



### 实测

- 全库 312 篇：`force` 全量重灌 **322 s**（`updated=312 / errors=0 / duplicates=0`）；`metadata_only` 刷新 **28–30 s**；DOI **46% → 66%**；页码锚点恢复 **99.7%**；`stale_docs` 归零

- 新增功能的回归验证见 `docs/BACKLOG.md` §3



### 真实文档测试与审计修正（发布前抓出并修掉）

- **同一论文的多份 PDF 会各占一个结果位**：两份 PDF 内容不同 → sha256 去重不合并，deep `top_k=3` 里同一篇综述出现两次（用户实际只拿到 2 篇）。检索层现按**归一化 DOI**（大小写不敏感）折叠，保留最高分那条并**从后续候选补齐 Top-K**，返回 `dup_collapsed`，界面提示"已折叠 N 份同论文副本"

- **查询缓存 key 现包含引擎/解析器版本**：否则升级后旧缓存继续吐旧行为（实测：改了结果折叠规则后，缓存仍在返回没有新字段的旧响应）

- **元数据刷新不再抹掉 Zotero 写入的字段**：`metadata_only` 曾用首页抽取结果无条件覆盖 `docs` 行，而 Zotero 迁移写入的 `doi`/`journal` 不在 PDF 首页里（实测 DOI 211→209）。现改为**绝不用空值覆盖非空值**，同时保留"好值替换脏值"（如 `.indd` 标题）

- **作者 junk 过滤扩充**（`PARSER_REV` → 4）：真实库命中 `user`、`Administrator`、`aipuser` 等出版商/系统账号，现按名单 + `*user` 账号模式 + 软件名拒绝，回退文件名解析

- **`kb_ingest(rebuild=true)` 可省略 `paths`**：此前 schema 把 `paths` 标为必填，而 rebuild 的路径由引擎从库内取，调用方必然撞 `missing required property paths`；`kb_scope` 同理改为可只查看（此前 `scope` 必填，"查看"调不通）

- **渲染修正**：失败条目显示原因（`✗ 1.pdf · ValueError: no text extracted`，此前只有文件名）；`metadata_only` 结果单独渲染（此前显示成"入库完成 新增 0…"）；`kb_zotero(dry_run)` 渲染为"Zotero 预演 · 候选 N 篇"（此前同样显示成"入库完成 0/0/0"）；检索头部按实际 `mode_used` 显示（此前 `mode=keyword/vector` 都写"混合检索"）；后台转交提示不再重复两遍；异步 `pending_files` 报真实篇数（此前是"阈值+1"的提前退出值，如 100 篇显示 26）





## [1.6.5] - 并发写锁容错 + zotero 逐文件提交 + 引文链后章节还原



### 并发与后台任务（补上 1.6.2 未覆盖的两处）

- **检索缓存写不再让整次检索失败**：`_search_core` 结尾的 `INSERT OR REPLACE INTO cache` 此前没有锁容错——异步入库子进程持有写锁时，已经算完的检索会以 `database is locked` 整次报错（DSH/MCP 侧表现为工具调用失败）。现按"缓存只是加速"处理：只吞 locked/busy，其他 `OperationalError` 照旧上抛

- **`kb_zotero` 改为逐文件 commit + 进度回写**：原实现整批单事务、且从不写 progress——异步整库迁移既看不到进度，任务被杀还会把已入库文件**全部回滚**（与 `cmd_ingest` 语义不一致），写锁窗口也覆盖整批。现与 `cmd_ingest` 对齐：每篇 `_ingest_file` 后 `db.commit()` + `_prog()`

- **异步启动校验真正生效**：原实现 `Popen` 后**立刻** `poll()`，而 python 即使只是打开不存在的脚本也要数十毫秒才退出，最可能的启动失败（脚本路径/解释器错误）抓不到、留下长期 running 的任务。现改为 `wait(timeout=0.5)`，并在 Popen 前校验引擎脚本存在，失败即清掉 job 文件

- 订正 1.6.2 的两处过宽表述（见该节内注）



### 章节标注

- **引文链结束后还原被打断的章节**：原实现一律重置为 `Front matter`（权重 1.0）。Nature 式论文的正文 refs 与 Methods refs 是**两段离散链**，链后正文因此被标错章节——`filters.section` 精确过滤（如 Methods）会漏召回、hybrid 排序权重偏低、结果里的 §标签也是错的。现进入 References 时暂存 `(section, weight)`，链结束还原（实测：链后段落由 `Front matter/1.0` 变为 `Methods/1.2`）

- **图注块之后的正文同样还原章节**（同类缺陷）：`Fig./Table` 图注原实现处理完后把章节重置为 `Front matter`，Results 中插图之后的所有段落都丢章节与权重；现图注仍独立成 `Figure/Table` 块，但其后的正文回到图注前的章节



### 卫生

- `kb_clear` 清理 `.kb-jobs/` 时连原子写的 `*.json.tmp` 一起清（原先 glob `*.json` 不匹配，进程在 rename 前被杀就会留下清不掉的残留）

- `_apply_ref_spans` 在无页信息时返回 `None` 而非 `[]`，保持"无页 = None"语义（当前调用方都有 `len()` 守卫，属预防性修正）



### 实测

- 新增 16 项回归验证并全部通过：缓存撞锁时检索仍返回结果、无竞争时缓存照常命中、zotero 中途中断后**首篇已落盘且进度已回写 processed=1**、引文链后章节还原为 Methods/1.2、图注独立成块且其后正文还原、子进程立即退出被识别且不留 job、引擎脚本缺失时直接失败、`kb_clear` 连 `.tmp` 一起清



### 文档

- 新增 [`docs/BACKLOG.md`](docs/BACKLOG.md)：本版修复清单、**尚未修复**的问题（后台任务无自动失败终态、页码近似、引擎退出行为待验证、`run_job` 白名单待确认、未审计区域）、回归验证方法与记录约定；README 文档索引已挂链



## [1.6.4] - kb_fetch 描述订正、文档与元数据同步



- **文档与元数据同步到 1.6.3**：`plugin/kbrag.plugin.json` 描述补全新能力（混合检索 + 交叉编码器精排 + 章节/页码级出处 + 快速/深度双模式）；`plugin/host.js`、`plugin/client.js` 头部注释与工具注册日志的版本号 `v1.0.0` → `v1.6.3`；`npm-package/package.json` 的 description 与 keywords 同步（补 `dsh-plugin`、`mcp`）

- **异步作业归属订正**：异步入库（`ingest_async` / `status` / `.kb-jobs/`）**只走 MCP 侧**（`KB_ASYNC_THRESHOLD` 自动转后台 + `kb_status` 轮询）；DSH 插件是同步长任务（`plugin/host.js` 时限 30 分钟，无 job/status 处理）。此前 README 架构图、npm 页与 QUICKSTART 把异步说成通用行为，已按实现订正

- **npm 页（`npm-package/README.md`）补齐 1.6.x 能力**：新增「Engine capabilities」小节（章节感知分块、混合检索、精排、出处、引文关联、快速/深度、增量去重、查询缓存、常驻守护进程 + 异步入库）；工具表补异步作业、出处（含 PDF 页码）与检索深度说明；示例改为石墨烯主题；文档统一英文（中文见 `README_CN.md`）

- **过时文档订正**：`SECURITY.md` 与 `npm-package/SECURITY.md` 工具数 8 → 9；`docs/MIGRATION.md` 当前 schema 由 1.5.0 更新为 1.6.3 / `user_version = 3`（补 `chunks.para_start/para_end`、`page_start/page_end` 两列与 v1/v2/v3 三个迁移块），变更记录拆出 1.6.1 的 v3 行；`QUICKSTART.md` 补检索深度、引文补充与同步/异步入库边界说明；`UNINSTALL.md` 补 `.kb-jobs/` 说明并统一路径占位符；`docs/OUTPUT-FORMAT.md` 第 6 节的"待落地"表述改为已实施状态；`mcp-server/README.md`、`docs/DESIGN.md` 同步到 1.6.3（schema v3 / 检索链路 / 9 工具 / 异步作业 / depth 双模式 / `UNPAYWALL_EMAIL`）



- **`kb_fetch` 行为描述订正**：实现一直是"出版商正式版优先"（先解析落地页 `citation_pdf_url`，**校园网/机构订阅网络下可直接取得订阅版 PDF**，无权限再回退 Unpaywall/Crossref 的开放获取），但工具描述却写成"只下载 OA 文献，不碰付费墙"，与实际行为不符。现统一为完整顺序说明，并保留合规边界：只做常规抓取，不绕过付费墙、不访问 Sci-Hub、不伪造凭据。同步 `plugin/host.js`、`npm-package/lib/index.js`、`mcp-server/server.py` 三处工具描述与 README（中英）、npm/mcp 文档、QUICKSTART

- **`doi_pdf.mjs` 尊重 `UNPAYWALL_EMAIL`**：Node 下载器的 Unpaywall 请求此前硬编码示例邮箱（`researcher@university.edu`），配置项只对 Python 回退路径生效；现与引擎一致读取该环境变量

- **`doi_pdf.mjs` 头部注释订正**：原注释写"优先 OA，其次校园网订阅"，与实际实现顺序相反，已按实际顺序重写（arXiv → 出版商正式版 → 落地页 pdf 链接 → Unpaywall OA → Crossref）



## [1.6.3] - 引文关联深挖 + Nature 角标识别 + 快速/深度双模式 + 真·一键安装



### 引文关联（citation linking）

- **Nature 系上标角标识别**：PDF 文本层会把上标引用压平成 `graphene1,2`，引擎在 `read_document` 按**字体度量**检测（字号 ≤ 行内正文 80% + 基线抬高 ≥ 12%），转写为 `graphene[1,2]` 方括号形式入库；宁缺勿错：跳过作者行（≥3 个上标簇）、指数（锚点以数字结尾）、单位标记（`1*` 等非纯数字簇）

- **References 三级检测**（原两级）：③ 新增**递增条目链**——Nature 无标题 References（标题是图形，正文 refs 1–30 与 Methods refs 31–37 分两段离散出现）与 Science `1. Author` 行首风格；编号从 1 递增或续接上条链、过半条目带年份/et al 信号、链尾在 Acknowledgements/©/图注停止行截止，边界段落自动切分。阶段 ② 修复"文末连续段"被末页公式/坐标轴数字劫持（新增文献列表相似度门槛：过半条目带年份/et al）

- **引文条目锚点修复**：References 长块改按**行边界**切分（`split_refs`）——原 `split_long` 句边界拼接把 2、3 号条目挤到行中间压平 `N.` 行首锚点，长引文列表只能解析第 1 条；`_parse_references` 多风格同时命中时取**编号链最完整**的模式（避免年被拆行的噪声风格劫持）

- **实测**（11 篇各出版商 PDF）：Wiley 综述 0→399 条、Nature Letter 8→37、中文期刊 0→90、Science 0→29，全部只增不减

- **被引文献库内匹配（引文关联深挖）**：`_match_cite_lib` 三规则——① 引文文本中 DOI 精确命中；② 库内标题（归一化 ≥30 字符）整串出现；③ 首作者姓（≥6 字符）+ 括号年份双命中。命中条目带 `lib` 字段（title/authors/year/journal/doi/zotero_key），三层渲染输出「[库内]」标记行（DOI 链接 + 元数据 + 即本证据的 Ref n + Zotero 打开）

- **推荐输出格式（回答层三列制）**：`kb_rag` guidance 硬性要求答案末尾按来源分三列——①「库内可查（循引文找到）」必须带关系链《被引文献》被 [证据编号] 的引文 Ref n 引用；②「建议补库（循引文发现）」注明被 Ref n 引用尚不在库内；③「相关文献」（元数据相似）。不得混列，引文关联的必须带关系链

- **渲染优化**：引文编号 `[n]` → `[Ref n]`（与证据编号消歧）；库内命中合并为单行（标题链接 + 元数据 + 关系 + Zotero 内联）；命中条目（≤5）优先、库外仅展开 3 条 + 一行折叠汇总（Ref 区间压缩如 `5–8`）；`score` 仅精排后显示（RRF 融合分无绝对含义）；snippet 起止按词边界对齐

- 旧库需 `force` 重灌才有角标与全新 References 切分（入库时处理）



### 快速/深度双模式（depth）

- `kb_search` 默认 `quick`（快速检索：混合召回直出、跳过精排/引文扩展/相关文献，亚秒级响应）、`kb_rag` 默认 `deep`（深度检索：重排序 + 引文关联 + 相关文献全链路）——按入口定位自动分流，显式传参永远优先；实测 34ms vs 2.8s

- 会话级深度：`kb_scope` 新增 depth 参数；会话启动询问新增「检索深度」问题（快速检索 / 深度检索，默认推荐深度检索）；选择解析双向显式（快速检索→quick）

- 快速检索 guidance 反长思考：立即作答、一两句内直给、禁止背景铺垫/延伸分析/二次检索；渲染尾注提示 `depth=deep` 升级路径

- 深度检索 guidance：跨文献综合论述 + 三列推荐格式；快速检索渲染压缩（无引文链/相关文献、短 snippet），体积约 57%

- 术语统一（五文件）：快查→快速检索、详细→深度检索（会话询问/工具 description/guidance/渲染标签/尾注）

- MCP `server.py`：`kb_search`/`kb_rag` 签名改 Optional，未传参不再以默认值覆盖引擎模式化缺省；请求剔除 null 值；引擎 `_depth_flag` null 语义兜底



### 真·一键安装

- **新微包 `dsh-kb-rag-install`**（已发布 1.0.0）：裸 `npx dsh-kb-rag-install` 直接可用，根治"包名与 bin 名不一致导致裸命令 E404"的老坑；微包零逻辑（定位依赖转发），安装逻辑仍在主包维护；npm 平铺/嵌套双布局验证通过

- **profile 自动检测**：未指定 `-Profile` 时扫 `~/.dsh/profiles/`（含 cordis.yml/package.json 才算，排除 node_modules 误报）——唯一 profile 直接用；多个时列出（交互可选、非交互走默认目录）

- **模型预下载默认开**：`install.mjs` 默认注入 `--models`（配合直连失败自动切 hf-mirror.com 镜像重试，装完即全就绪），`--no-models` 可跳过（两平台脚本均支持）

- **非交互默认**：`install.mjs` 默认注入 `--yes`（npx 场景不再被 pnpm 确认卡住）；pnpm 全局安装失败自动回退 `corepack enable pnpm`

- **中文用户名安装修复**：Windows PowerShell 5.1 的 `$OutputEncoding` 默认 ASCII，管道送 python 的中文路径变 `?` 报 WinError 123——脚本顶部强制 UTF-8（无 BOM）管道编码

- **安装前内存提示**：装前读物理内存并按阈值提示（≥8GB 正常 / 4–8 偏紧 / <4 可能不足）

- 模型下载失败自动镜像重试（两平台）；Python 缺失提示补 winget/brew/apt

- 文档：QUICKSTART/README 换裸命令为推荐写法；npm README 排错表补 WinError 123 行



### 其他

- `docs/OUTPUT-FORMAT.md`：新增 §2 双模式章节、三列推荐模板、实施记录与局限全面修订（角标/References 三级检测/库内匹配），章节重编号

- 引擎 `kb_engine.py` 运行期 HF 镜像回退真正生效：`HF_ENDPOINT` 在 huggingface_hub import 时固化，同进程后置 `os.environ.setdefault` 是空操作——新增 `_apply_hf_mirror()` 直接 patch `constants.ENDPOINT` + 派生的 URL 模板，embedder/reranker 直连失败自动切镜像重试

- 兼容：`install.mjs` 旧写法 `npx --yes --package dsh-kb-rag -c "dsh-kb-rag-install"` 等价不变



### 文档重写与隐私清理

- **README 双语化重写**：`README.md`（英文）与 `README_CN.md`（中文）两份逐节对应，顶部互链。结构：定位段 → 输出示例 → Positioning（三条取舍 + 「适用范围与预期」callout）→ 三种形态 → 快速开始（`<details>` 折叠 Windows/受限网络/大批量）→ 升级 → 工具参考 → 架构 → 实测数据 → 文档表格 → 配置 → 仓库布局 → 已知限制 → 联系/相关项目；术语与边界表述保持技术文档语气

- **去除装饰性符号**：全仓库清理装饰性图标字符（README 与 docs 的表格图标列、状态标记等），渲染输出中的星形库内命中标记改为纯文本 `[库内]`——同步 `plugin/host.js`、`npm-package/lib/index.js`、`mcp-server/engine_client.py` 三处渲染器与 `kb_engine.py`/`server.py` 的 guidance 文本；`→ ↳ ✓ ✗` 等技术符号保留

- **升级路径修正**：DSH profile 是 pnpm 工作区（含 `pnpm-lock.yaml`，`dsh plugin` 内部即转发 pnpm），原文档让用户在 profile 里跑 `npm install dsh-kb-rag` 会与 pnpm 布局冲突。现统一为 `dsh plugin --profile <name> add dsh-kb-rag[@版本]`（或重跑安装器），`npm install` 仅标注为手动部署场景（npm README 的 Option 3 加醒目警告 + 新增 Upgrading 章节）

- **隐私清理**：`docs/OUTPUT-FORMAT.md` 的示例改为中性占位数据（原示例使用具体真实文献与 Zotero item key）；全部文档/脚本描述中的具体 DOI 与 arXiv ID 统一换成占位符（`10.5555/…`、`arXiv:2401.00001`），作者/期刊改为 `Author A` / `J. Appl. Phys.` 形式；`tools/README.md` 的领域相关示例参数改为中性措辞

- 安装脚本侧修复（审查发现）：HF 缓存目录探测在 sh 下用单连字符 `tr '/' '-'` 导致缓存恒判未命中（应为双连字符 `--`）；未指定 profile 时 `dsh plugin add` 缺 `--profile` 必然失败却仍 `exit 0`（现改为：唯一 profile 自动用 / 多个非交互报错退出 / 无 profile 默认 web / 安装失败 `exit 1`；dry-run 下多 profile 不中断演练）；内存探测的 CIM 非终止错误导致误报"0 GB 内存"（补 `-ErrorAction Stop` + 守卫）；微包嵌套布局兜底路径修正

- 配置表订正：`KB_AUTO_PIP` 仅在 npm 静态包 `lib/index.js` 实现（动态插件 host 只提示不自动装）；补充 `UNPAYWALL_EMAIL`



## [1.6.2] - MCP 超时加固 + 健壮性修复



- **MCP 大批量入库自动转后台（Kimi Work 60s 超时解药落地）**：`kb_ingest` 先轻量估算待处理文件数（目录递归/文件列表），超过 `KB_ASYNC_THRESHOLD`（默认 25）自动改用 async_mode，立即返回 `job_id` + `kb_status` 轮询指引——agent 无需知道 async_mode 存在，传整个文献库文件夹也不会超时；显式 `async_mode=true/false` 可强制

- **`kb_zotero` 支持 async_mode=true**：async 任务分发泛化（job 带 command 字段，`run_async_job` 按命令分发 ingest/zotero），整库迁移可后台执行 + kb_status 轮询

- **异步入库期间并发读不再锁死（高）**：`cmd_ingest` 由整批单事务改为**逐文件 commit**（写锁窗口从"整批"缩到"单文件+嵌入"）；`_migrate` 孤儿向量清理改 500ms 短超时探测、撞锁即跳过（读命令的 connect 不再干等 5s 或抛 database is locked）

  - *1.6.5 订正*：该断言当时过宽——只覆盖 `cmd_ingest` 的连接路径；检索末尾**写缓存**仍无锁容错、`cmd_zotero` 仍是整批单事务（两处均已在本版修复）

- **迁移健壮性**：`_migrate` 的 ALTER 只吞 "duplicate column"，锁冲突等其他 OperationalError 上抛（避免"版本号置新但列缺失"的静默不一致）

- **后台任务卫生**：`cmd_status` 校验 job_id 为 12 位十六进制（阻断目录穿越）；done 后自动清理 job/progress 残留（result 保留可重复读）；超 1h 无进展提示可能卡死；`kb_clear` 一并清空 `.kb-jobs`

- **启动即失败可感知**：`cmd_ingest_async` spawn 后短窗口 poll，子进程启动即退出时立即报错并清理，不再留"永久 running"的幽灵任务

  - *1.6.5 订正*：Popen 后立刻 `poll()` 基本抓不到失败（python 打开不存在的脚本也要数十毫秒才退出），实际只剩 1h stale 提示兜底；已改为 `wait(timeout=0.5)` + 启动前脚本存在性校验

- **原子写**：progress/result 改为临时文件 + rename，轮询不会读到半截 JSON

- **渲染修正**：DSH 宿主（`plugin/host.js` 与 `npm lib`）改用 `files_total` 显示真实文件数（引擎只回最近 20 条后不再误报"共 20 个文件"）；`kb_zotero` dry_run 返回完整候选清单（预览语义，不截断）；MCP `render_status` 展示 error 详情、`result.ok=false` 如实呈现失败而非假"完成"

- 引擎同步进 npm-package 副本



## [1.6.1] - MCP 异步入库 + PDF 页码锚点（schema v3）



- **异步入库（MCP 60s 超时解药）**：`kb_ingest` 支持 `async_mode=true`，fork 独立子进程跑 ingest 并立即返回 `job_id`；新增 `kb_status(job_id)` 轮询进度（`.kb-jobs/` 目录，与 kb.sqlite 同级），宿主超时不影响后台任务

- **PDF 页码锚点（schema v2→v3）**：`chunks` 表新增 `page_start/page_end`（PDF 物理页码，1 基）；`read_document` 建立段落→页码映射（`meta['_paras']`）；检索结果带 `page` 字段，渲染优先 `§章节 · p.N`，可配合 Zotero `?page=N` 一键跳页；段落号降级为辅助（两栏 PDF 段落合并时段号不可靠）；txt/md/docx 与旧数据无页码（NULL）自动降级

- **响应体积压缩**：ingest/zotero 的 `files` 只回最近 20 条 + 新增 `files_total` 真实总数（针对 Kimi Work 等宿主的体积限制）

- **渲染增强**：页码优先定位；证据引文关联前 5 条（"↳ 引文补充"，供补库/深读）

- **解释器修复**：MCP 服务默认用 `sys.executable`（拉起服务的 Python）替代裸 `python`，避免命中错误解释器；`KB_RAG_PYTHON` 仍可覆盖

- **库迁移**：`_migrate()` 自动 v2→v3 ALTER 加页码列；旧数据页码为 NULL，`force` 重入库后恢复（详见 `docs/MIGRATION.md`）

- 文档：`docs/OUTPUT-FORMAT.md` 页码版示例与 `docs/MIGRATION.md` v3 迁移行同步更新



## [1.6.0] - 版本化迁移 + 元数据质量修复 + 段落定位与引文关联



- **库结构版本化迁移**：`PRAGMA user_version` 门控替代临时 ALTER（详见 `docs/MIGRATION.md`）；首次建库一次建全表+索引并写版本号；旧库 v0→v1 自动补齐表/列并回填 `zotero_key`；**v1→v2 新增 `chunks.para_start/para_end`（段落定位，旧行 NULL）**；迁移显式 `commit()`

- **段落定位（隐式元数据）**：`chunk_document`/`fallback_chunks` 记录全局段落号；检索结果带 `para` 字段，默认不渲染，供"这句在文献第几段"追问与点开文献定位（详见 `docs/OUTPUT-FORMAT.md`）

- **References 保留 + 引文关联**：References（weight 0）入库供引文关联（检索按 `weight>0` 排除）；References 检测两级（行首标题 / 文末连续序号段，支持 `n.` `[n]` `nAuthor` 风格）；正文 `[n]` 引用 → 该文献引文条目，检索结果带 `citations` 字段（实测：结构化论文可解析；无标题栏排 PDF 部分解析，见 OUTPUT-FORMAT §6）

- **迁移与健康提示**：连接时迁移日志走 stderr；`kb_stats` 返回 `schema_version` / `migration` / `health`

- **元数据修复**：纯中文标题支持（≥4 汉字）；年份级联（文件名 → ©/Copyright/Vol → 括号 → 裸年份 → creationDate 兜底 + <1990 修正）；文件名命名习惯解析（作者-年份-标题 / Z-Library / (作者1,作者2) / 中文 作者-标题）；短标题偏好 + 封面重复去重

- **发布包隐私**：移除 npm-package 与 tools/ 中的本地绝对路径与硬编码库路径；Unpaywall 邮箱改 `UNPAYWALL_EMAIL` 可配置

- **README 安装命令补全**：明确 `npx` 必须带 `--package dsh-kb-rag`（裸命令 E404）、`npm install` 在 profile 目录执行、新增 Troubleshooting 表

- 可选 `KB_SQLITE_WAL=1` 开启 WAL（默认关闭）



## [1.5.0] - Zotero 集成 + 文件路径显示



- **Zotero 直接打开 PDF**：`kb_zotero` 迁移时存储 Zotero itemKey，搜索结果渲染 `zotero://open-pdf/library/items/{key}` 链接，点击直接跳 Zotero 阅读器

- **文件路径显示**：所有搜索结果底行展示完整文件路径，方便复制后在文件管理器或引用管理器中打开

- 引擎：docs 表新增 `zotero_key` 列（含存量 DB 自动迁移），搜索/关联文献结果带回 `zotero_key` 字段



## [1.4.0] - kb_fetch 下载增强



- **kb_fetch 首选 Node 下载器**（随包分发 `scripts/doi_pdf.mjs`）：Node fetch 的 TLS 指纹更接近浏览器，手动重定向 + 全程 cookie jar 绕过 Nature `cookies_not_supported`；候选源比 Python 版多（Unpaywall / Crossref PDF link / `citation_pdf_url` meta / 页面 pdf 链接模式），Node 不可用或漏项时回退 Python urllib 路径

- **下载顺序改为「出版商正式版优先，OA 兜底」**：先落地页 `citation_pdf_url`（校园网/机构 IP 直接下订阅版 PDF，实测 Nature Materials 付费墙期刊成功），再 Unpaywall/Crossref OA

- **arXiv 直连补全**：裸 ID / `arXiv:ID` / `10.48550/arXiv.ID` / abs URL 四种形式均直达 arxiv.org（原 doi_pdf.mjs 无 arXiv 分支）

- **反爬识别**：Cloudflare "Just a moment" 与 Akamai `bm-verify` 挑战页明确报"需真实浏览器手动下载后入库"（Wiley / science.org / cambridge.org / MDPI 实测 403）；MDPI 令牌跟随尝试保留（部分站点可过）

- **快速失败**：`_download_bytes` 对 `text/html`（付费墙页）立即失败回退，不再整页下载后再判魔数

- **动态插件清单同步**：`plugin/kbrag.plugin.json` 版本号 1.0.0 → 1.4.0，`engine.commands` 补 `fetch`，`tools` 补 `kb_fetch`（此前清单长期未随发版更新）

- 实测（2026-09，校园网）：Nature Comms / Sci Reports / arXiv / Nature Materials(订阅) 均经 citation_pdf_url 或直连成功；Wiley/Science/Cambridge/MDPI 为 JS 反爬，需浏览器手动下载



## [1.3.1] - 安装器体验 + 隐私修正



- **检测环境避免重复下载**：安装器先探测 embed/rerank 模型是否已在 HF 缓存，已缓存则打印"已缓存，跳过下载"；未缓存且未加 `--models` 时提示"首次检索自动下载"并给出镜像指引

- **人类可读提醒**：模型下载前明示体积（embed ~95MB / rerank ~1.1GB）、Ctrl+C 可跳过、HF 镜像地址；未设 `HF_ENDPOINT` 时主动提醒国内镜像

- **隐私修正**：安装脚本与文档中的示例从「研究者领域专属示例」改为中性的「石墨烯化学气相沉积合成」，移除作者研究领域信息

- **编码修复**：install.ps1 恢复 UTF-8 BOM（Windows PowerShell 5.1 无 BOM 会把中文当 GBK 读导致脚本语法报错）

- 文档：安装命令用 `web` 实值 profile（可直接复制，`dsh web` 启动即 `web`）



## [1.3.0] - 一键安装补全



- **npm bin 入口 `dsh-kb-rag-install`**：新增 `install.mjs`（37 行薄分发器，`"bin": {"dsh-kb-rag-install": "./install.mjs"}`），一行装环境：`npx --yes --package dsh-kb-rag -c "dsh-kb-rag-install --profile <name>"`；按平台转发到 `scripts/install.ps1|sh`，Windows 自动把 bash 风格参数翻译成 PowerShell 风格（`--profile`→`-Profile`），用户全程只用一种参数写法；`engines: node>=18`

- **一键安装脚本**：新增 `scripts/install.ps1`（Windows）与 `scripts/install.sh`（macOS/Linux/Git Bash）+ `install.cmd` 双击入口，一条链完成：Python ≥3.9 定位 → pip 依赖安装（`--mirror` 镜像、`--user` 回退、`--with-docx` 可选）→ 引擎 stats 冒烟测试 → Node/pnpm 检查（缺 pnpm 自动 `npm i -g`）→ `dsh plugin --profile <name> add dsh-kb-rag` 安装并激活 → 可选 `--models` 预下载模型（尊重 `HF_ENDPOINT`/`KB_EMBED_MODEL`/`KB_RERANK_MODEL`）；`--dry-run` 全流程演练，幂等可重跑

- **KB_AUTO_PIP=1 可选自动装依赖**：插件启动探测到缺失时默认仍只打印命令（安全默认不变）；设 `KB_AUTO_PIP=1` 后自动执行 `python -m pip install`（固定 argv，不进 shell，尊重 `PIP_INDEX_URL`），装完二次探测确认

- **修复依赖探测缺陷**：裸 `import` 链在首个缺失模块即中断（最多报 1 个）；改用 `importlib.util.find_spec` 一次性给出**完整缺失清单**

- **可操作的工具错误**：依赖缺失且未自动安装时，工具调用直接返回中文修复指引（手动 pip / KB_AUTO_PIP / 安装脚本三条路径），不再让引擎子进程崩出裸 ImportError；首次工具调用先等探测/自动安装结束（一次性门控，后续零开销）

- npm 包随包分发安装入口与脚本（`files` 清单含 `install.mjs` 与 `scripts/install.ps1|sh`），手动 `npm install` 用户可从 `node_modules/dsh-kb-rag/` 一键补环境

- SECURITY.md 更新：spawn 点清单 2→3（新增可选 pip 安装点）、网络节补 KB_AUTO_PIP/PIP_INDEX_URL/安装脚本行为、bin 为显式调用不随安装执行；`package.json` 仍声明零 lifecycle install scripts

- 文档：QUICKSTART 以一键安装为第 0 节首选路径；README（Quick Start / Option 1 / 配置表 KB_AUTO_PIP / 目录结构）与 npm-package README 同步



## [1.2.0] - 标识符阶梯 + 元数据增强 + 图注坐标



- **标识符阶梯**：首页限定 DOI（References 之前截断，避免抓参考文献的 DOI）+ arXiv ID 归一化为可解析 DOI（`10.48550/arXiv.xxxx`）+ 最大字号行提取真实标题

- 元数据本地增强（纯离线）：清理 Word/PowerPoint 前缀、arXiv 头、投稿模板串、文件名式占位标题；回退首页标题启发式；作者占位符清理；年份合理性校验

- 图注坐标关联（保守精确匹配）：命中正文段引用 `Fig. N`（仅同文档、编号完全一致）时附带"↳ 图注坐标: Fig. N — 图注原文"，匹配不到不猜

- 无 DOI 命中附"搜索串"（标题+第一作者+年份，可复制到 Scholar 精确定位）

- 不做：Crossref 联网回填（伤"零上传"承诺 + 错配 DOI 风险）、OCR



## [1.1.0] - 关联文献



- kb_search / kb_rag 新增 related 关联文献列表（同作者/同期刊/年份相近/主题相似，基于元数据 + 文档向量质心余弦，默认开启，可用 related=false 关闭）

- 检索渲染新增"关联文献（可作补充建议）"区块；kb_rag 的补充建议优先引用 related 列表

- 文档质心缓存随入库/去重/清空/Zotero 变更自动失效



## [1.0.7] - 仓库更名 dsh-kb-rag



- GitHub 仓库 Breeze136/kb-rag → Breeze136/dsh-kb-rag（搜索"dsh-kb-rag"时精确匹配同名仓库、提升发现性；旧链接 301 重定向）

- 更新全部内部引用（README/SECURITY/package.json repository 字段）

- 同步更新两个 awesome 列表条目链接



## [1.0.6] - 安装指引现代化 + dsh.so 徽章



- README 安装说明改为以 `dsh plugin --profile <name> add dsh-kb-rag` 一键流程为首选（pnpm 要求注明），补充插件市场（dsh-plugin-registry）与手动三种路径

- 增加 dsh.so 安全徽章（扫描状态 passed）；仓库已被 dsh.so 注册表收录（artifact: kb-rag）



## [1.0.5] - 安全文档入包 + 移除遗留 shell 调用



- 删除 plugin/host.js 中遗留的 `cmd /c start` 打开文件 RPC（唯一变量路径进 shell 的点）

- 新增 SECURITY.md（执行模型/spawn 清单/读写边界/模型下载说明）并随 npm 包分发

- npm-package README 增加 Security 一节



## [1.0.4] - 声明 dsh.bundle，一键安装即激活



- package.json 增加 `dsh.bundle.patch` 声明并随包分发 `cordis.patch.yml`（插入 `kb-rag` 行）

- 用户现在只需 `dsh plugin --profile <name> add dsh-kb-rag` 即可安装并自动激活为 profile layer（无需手改 cordis.patch.yml）

- 增加 `exports` 入口（`./cordis.patch.yml`、`./package.json`）



## [1.0.3] - README 全英文化



- 仓库 README.md 与 npm-package/README.md 全部译为英文（代码与功能不变）



## [1.0.2] - npm 文档补丁



- README 增加 npm 版本/下载量、GitHub release、MIT 徽章

- 新增"设计原则"一节：刻意零 UI（无管理面板/前端状态/客户端依赖，一切经由对话与工具返回完成，检索结果内置 DOI 链接渲染）、垂直学术文献、留在甜区

- 同步更新 awesome 列表两处 PR 的定位描述



## [1.0.1] - npm 静态包补丁



- 静态包启动时自动检测 Python 依赖（pymupdf/faiss-cpu/sentence-transformers/torch），缺失时在宿主日志打印对应 `pip install` 命令（不阻塞加载）

- npm-package/README 增加"其他 Harness 用户安装指引"（部署目录 npm install + cordis 组合加载两步）

- 仓库 README 增加 npm 静态包一节与目录结构更新



## [1.0.0] - 2026-xx-xx（发布版）



初始发布：本地文献知识库 RAG（DSH 插件 + Python 引擎）。



- 8 个工具：kb_ingest / kb_zotero / kb_search / kb_rag / kb_scope / kb_dedup / kb_clear / kb_stats

- 章节结构化切分（内联标题、摘要自动提升、图注块）

- 混合检索（BM25 + bge-small 向量 RRF 融合）+ bge-reranker-base 精排

- 增量入库（sha256）+ 跨路径防重 + 查询缓存

- 引擎守护进程（模型单次加载、崩溃自愈）

- Zotero 迁移（元数据覆盖、missing 跳过、dry-run）

- 范围控制（封闭库/库+全网/仅全网）+ 严格模式（strict）

- 溯源规范：DOI markdown 链接 / 无 DOI 文件名引用

- 客户端来源卡片（可选，随界面能力渲染）

- 实测性能：242 篇 85.9s 入库、40× 增量提速、20k 块热检索亚秒级
