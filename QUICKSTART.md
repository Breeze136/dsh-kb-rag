# 在 DSH 中导入第一篇 PDF

以下流程适用于 **1.7.2 正式版**。`/kb setup` 会准备独立的 Python 环境、依赖和两个模型，并用临时 PDF 完成入库、混合检索与重排验收。

## 数据放哪里（1.7.2 起，默认一台电脑一个库）

新用户默认只维护一个数据根：库在 `<data_root>\kb\`，两个模型在 `<data_root>\models\huggingface\hub\`。Windows 推荐剩余空间最大的非系统固定盘（例如 `D:\kb-rag-data`，无合格盘则用 `%LOCALAPPDATA%\kb-rag\data`）；安装脚本首次运行会显示推荐值并可输入自己的路径。配置指针写在 `%LOCALAPPDATA%\kb-rag\config.json`；DSH、MCP、CLI 读同一份。

- 查看实际路径与来源：DSH 会话里输入 **`/kb status`**，或命令行 `python kb_engine.py root show '{}'`。
- 改数据根：重新运行安装脚本带 `-DataRoot <路径>`（bash `--data-root`），或 `python kb_engine.py root set '{"data_root":"D:\\kb-rag-data"}'`；也可用 `config.json` 的显式 `kb_root` / `hf_hub_cache`。
- 保留旧工作区 `.kb`：旧库**不会自动扫描或合并**。要让它继续做默认库，设置环境变量 `KB_RAG_ROOT=<旧.kb路径>`，或在 `config.json` 写 `"kb_root":"<旧.kb路径>"`；单次调用也可传 `kb_root`。旧 `~/.kb-rag` 同理（也可把它目录中的 kb.sqlite 所在路径显式指回）。
- 下载与新库默认都跟着数据根走：`downloads/` 在库根下；模型缓存优先尊重你已设置的 `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME`。

## 第一步 · 装好插件和检索环境

1. 在 **设置 → 插件** 中确认已安装并启用对应版本的 `dsh-kb-rag`。完全退出并重开 DSH，打开新会话。需要 DSH 桌面 0.2.1 或兼容的更新版本。
2. 输入 **`/kb setup`**。首次运行会准备独立的 Python 环境、依赖、向量模型和重排模型。两个模型约 1.2 GB，另需下载 Python 依赖。请保持 DSH 打开。
3. 在会话头部的 **后台任务** 中查看当前阶段、包名、已用时间和模型下载量。等待临时 PDF 的入库、混合检索和重排验收通过。测试库会自动清理。可以留在本会话里继续。
4. 先导入一篇有文字层的 PDF，问一个能在原文中核对的问题，例如“这篇文章里，石墨烯在铜箔上的生长温度是多少？请给出原文和页码”。确认引用无误后再同步整个文献库。

**已拿到 Windows 加速安装版（`dsh-kb-rag-1.7.2-win-x64-py312.zip`）**时，可以先把整个 ZIP 解压到短路径，双击 `install.cmd`。它需要 64 位 Windows 和 CPython 3.12 x64；包内已带两个模型和 71 个 wheel（PyTorch、NumPy、FAISS、sentence-transformers、Pillow 等）。安装器先本地装好这些依赖，再检查 PyMuPDF 系 8 个锁定 wheel：已满足锁定版本就跳过；缺失时优先清华镜像、失败切换官方 PyPI 下载安装（约 80 MB，前台显示下载进度、失败原因和重试状态）。若目标机完全离线，请把在线锁中的 8 个匹配 wheel 放到同一目录，并把 `KB_PYMUPDF_WHEEL_DIR` 设为该目录。插件仍需在 DSH 中启用。等脚本验收通过后完全退出并重开 DSH，在新会话执行 `/kb status`，即可从第 4 步开始。

**中断或失败**时，重新执行原来的安装方式即可复用缓存。安装过程中被拦截的入库请求不会自动重放。请在验收通过后重新发起。若没有后台任务功能，请使用随包脚本。更多信息见 [安装说明](docs/INSTALL.md)。

### 用 Codex 而不是 DSH？

一条命令，不用手改 `config.toml`：

```bash
npx dsh-kb-rag install --agent codex     # 依赖 → 冒烟 → 插件落盘 → 市场注册 → 校验
npx dsh-kb-rag install --agent codex --doctor
```

装完 Codex 里就有 14 个 `kb_*` 工具和 `/kb` 同款技能说明。详见 [docs/CODEX.md](docs/CODEX.md)。

### 从 DSH web 迁过来

web profile 不再是受支持的安装目标。装 DSH 桌面端，按上面装插件；旧知识库（`.kb`）留在原处不动，但 1.7.2 起默认不自动用它。请设 `KB_RAG_ROOT` / 配置显式 `kb_root`，或调用时传 `kb_root` 指回旧路径。把 web profile 里的旧副本删掉：

```bash
dsh plugin --profile web remove dsh-kb-rag
```

完整迁移说明：[docs/MIGRATION-1.6.8.md](docs/MIGRATION-1.6.8.md)。

### 升级

升级完成后，重启 DSH，在新会话执行 `/kb status`。不要在同一 profile 里执行 `npm install dsh-kb-rag`：npm 与 pnpm 的目录布局会打架。

从 1.7.1 升到 1.7.2：schema 仍是 v6，不需要重灌；但**旧工作区 `.kb` / 旧 `~/.kb-rag` 与旧模型缓存不会自动沿用**——升级前先按 [docs/UPGRADE-1.7.2.md](docs/UPGRADE-1.7.2.md) 设置 `KB_RAG_ROOT` / `config.json` 的 `kb_root` 与模型缓存，再运行 `/kb setup` 验收。从 1.6.8/1.7.0 直接升：库结构 v4 → **v6**（v5 新增 `figures` 表，v6 为后续纯加法，打开旧库时自动迁移，**不需要重灌**）；`PARSER_REV` 仍是 5，引擎 `VERSION` 是 3.8.0（换了 `indexed_with` 的只会提示陈旧，`kb_ingest` 重跑即回填）。老库的插图用 `kb_figures({all: true})` 补一次，或下次入库同一批 PDF 时顺手抽。细节见 [docs/UPGRADE-1.7.0.md](docs/UPGRADE-1.7.0.md)。

### 手工部署（不装插件）

1. 放引擎与下载器：把 `kb_engine.py` 和 `scripts/doi_pdf.mjs` **一起**放进工作区（引擎只在 `kb_engine.py` 同级的 `scripts/`、`tools/` 或同级目录里找 `doi_pdf.mjs`）。
2. 为什么必须成对：漏掉 `doi_pdf.mjs` **不会报错**，只会静默退化成内置 Python 兜底——裸 arXiv ID 直接失败、文件名丢标题、反爬处理与候选源都变弱。装 DSH 插件或用 Codex 一键装（`npx dsh-kb-rag install --agent codex`）的话不用管这一步，物化时会自动带上。

## 第 2 步 · 建库

- **文件/文件夹**：说“把 `papers/` 入库” → `kb_ingest(paths=[...])`。内容未变的文件自动跳过；同一内容（sha256 相同）在其他路径已入库的标记 duplicate。
- **Zotero**：说“同步 Zotero” → `kb_zotero()`，自动定位 `zotero.sqlite`，带 PDF 附件的条目逐篇入库。先看会迁哪些：`kb_zotero(dry_run=true)`。附件本体缺失的条目标 `missing` 跳过。
- **按标识符补库**：`kb_fetch` 按 DOI / arXiv ID 下载 PDF，优先出版商正式版（校园网/机构订阅网络可直接下订阅版），失败回退开放获取；下载后拖进 Zotero 或直接 `kb_ingest`。
  - **跳过机制**：确认拿不到的条目（付费墙无 OA / 被反爬拦）会记进 `<下载目录>/.fetch-skips.json`，
    下次直接标 `skipped` 不再白花几分钟；换网络/登录后想重试，传 `retry_skipped: true`（或设 `KB_FETCH_RETRY_SKIPPED=1`）。
  - **浏览器兜底**：纯 HTTP 被 Cloudflare/403 拦时，会自动开一个真实 Edge（持久 profile）过验证并取 PDF；
    带勾选框的验证由脚本用真实鼠标事件点（`KB_BROWSER_AUTOCLICK=0` 可关），脚本点不动的会留窗口给人点（`needs_human`）。
- **大批量**：待处理文件超过 25 个时自动转后台，返回 `job_id`，用 `kb_status` 轮询到 `done`。宿主超时不会中断。

## 第 3 步 · 检索与问答

1. 首次检索会问一次**查询范围**（封闭库 / 库+全网 / 仅全网）与**检索深度**（快速 / 深度）。随时可用 `kb_scope` 或 `/kb` 改。
2. 提问：“石墨烯是怎么用化学气相沉积合成的？” → `kb_rag`。默认 `quick`，只基于少量证据直接回答；要精排、引文关联与相关文献，传 `depth: "deep"` 或先 `/kb deep`。
3. 找片段：“搜 graphene CVD on copper” → `kb_search`，默认 `quick`，亚秒级；`deep` 走完整链路。
4. 命中带页码时渲染为「§章节 · p.N」，Zotero 来源的 PDF 可直接跳页。
5. 证据下方 `↳ 引文补充`：参考文献里已在库内的条目标 `[库内]`，库外的给出补库线索。
6. 证据块自带 `❝ 原句`（整句逐字）与 `↳ 定位`（`标题 · 年份 · §章节 · seq=N`）。`[数值]` / `[推断性措辞]` / `[邻近句推断]` 三个标记提醒你这句话能不能当实测引用——**数字只从原句里抄**。
7. 正文里的文献引注是**引用块**：`> **[n]** ❝ 逐字原句（§章节 · p.页码）`，句末用上标 `¹ ² ³`；回答末尾自动带 `## 参考文献`（一条一行：作者. 题目. *刊名*, 年份. DOI；条目之间空一行，原句上下文只留在引用块里）。编号与工具返回的 evidence 下标一一对应。
8. 要把数字写进结论前，先 `kb_verify(claims=[...])`：`matched` 才是原句里有这个数，`author_claim` 说明是作者表态，`mismatch` / `not_found` 表示库里没有。
9. 想要一份能发出去的成品：说“做个对比表 / 出一份报告” → `kb_rag(answer={...})` 生成自包含 HTML，页脚有检索与渲染耗时。

## 第 4 步 · 常用操作

| 需求 | 说法 |
|---|---|
| 切换范围 | “切到知识库+全网”（`kb_scope`） |
| 严格模式 | “严格只按库内回答” |
| 检索深度 | “用快速检索” / “用深度检索”，或 `/kb quick` / `/kb deep` |
| 答案模板 | `/kb format compare`（或 review / numeric / timeline …） |
| 大库入库 | 超过 25 个待处理文件自动转后台，`kb_status` 轮询 |
| 增量同步 | 重复 `kb_ingest` / `kb_zotero`，自动跳过 |
| 清理重复 | “去重”（`kb_dedup`） |
| 清空重建 | “清空知识库”（`kb_clear`，需确认） |
| 看清单 | “看看库里有什么”（`kb_stats`，含模型缓存状态） |
| 看插图 | `kb_figures({doc: <id>})`；返回的 `md` 直接贴进回复，`all: true` 全库补图 |

## 第 5 步 · 常见坑

- **装完工具不出现**：工具在会话创建时注入 → 重启 DSH 并开**新**会话。
- **新会话里 `/kb` 不显示**：命令列表还没刷新，先随便发一条消息，再输入 `/kb`；工具调用本身不受影响。
- **插件未生效**。检查版本和启用状态，完全退出并重开 DSH 后，在新会话输入 `/kb status`。
- **卡片上没有进度条**：当前会话的 agent preset 必须挂 `jobs` 服务（桌面端默认挂）；没挂时退回「已等待 Ns」计时器，入库本身照常，只是会话头部也看不到后台任务。
- **首次检索慢（约 10–15 秒）**：模型加载；守护进程只加载一次，之后热态 `quick` 0.3 s 左右、`deep` 1.5 s 左右。看 `kb_stats` 的 `models` 判断是没下载还是没加载。
- **下载被封（Cloudflare / 403 / “需真实浏览器”）**：反爬是**会话级**的。在浏览器里正常打开一次该期刊站点（需要时过一下验证/登录），把该站的 Cookie 导出成 Netscape cookies.txt（或 JSON 数组），设 `KB_FETCH_COOKIE_FILE=<文件>`；也可以直接 `KB_FETCH_COOKIE="cf_clearance=…; AWSALB=…"`。引擎启动的 Node 下载器会把这份会话带上（`KB_FETCH_DEBUG=1` 可看到每次请求的 cookie 条数/Referer）。
- **模型下载卡住（最常见）**：设 `HF_ENDPOINT=https://hf-mirror.com` 与 `KB_HF_MIRROR_FIRST=1`，或按安装段的命令预下载；`HF_HUB_DOWNLOAD_TIMEOUT` 默认 600 秒。
- **工具报缺少 Python 依赖**。输入 `/kb setup`。若手工设置了 `KB_PYTHON`，检查它是否覆盖了安装器选择的解释器。
- **旧数据没有页码**：页码锚点是 schema v3 起的字段，旧行降级到章节；`kb_ingest(force=true)` 重入库后恢复。
- **Zotero 报 missing**：附件本体缺失，正常跳过，不联网下载。
- **工具输出不是卡片**：部分界面不渲染自定义卡片，不影响功能；用答复里的 DOI 链接与文件名。

按具体报错查处理：[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。提问前带上 DSH 版本、插件版本、系统、完整报错和 `kb_stats` 输出；不要贴 `.npmrc` 或 token。
