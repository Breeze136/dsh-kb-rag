# QUICKSTART — 五分钟上手（v1.7.0）

本页是 **DSH 桌面端** 的五分钟路线：装依赖 → 建库 → 检索 → 常见坑。想用 MCP（Claude Desktop / Kimi 等桌面 agent）？看 [mcp-server/README.md](mcp-server/README.md)。

> 前置：DSH 桌面端 0.2 及以上。首次使用会在后台下载模型（`BAAI/bge-small-zh-v1.5` + `bge-reranker-base`）到本地 HF 缓存，
> 进度显示在**会话头部「后台任务」面板**，入库进度还直接画在**工具卡片**上（都是 1.7.0 起）；
> 下载期间聊天不阻塞，检索会自动降级成关键词。
>
> 版本说明：npm 上此前只发过 1.6.8；**1.7.0 是下一个发布版**，把 1.6.8 之后的四批活（证据层 / 插图与引用块 / 实时进度 / 安装整理）一次发全。以 [docs/INSTALL.md](docs/INSTALL.md) 为准。

## 第 1 分钟 · 安装

1. 打开 **设置 → 插件**。
2. 搜索 `kb-rag`（包名 `dsh-kb-rag`），选 **1.7.0** 安装。
3. 重启 DSH，新建会话。

桌面端需要 0.2 及以上；1.6.7 及更早会被兼容检查拒绝（peer 只到 `@deepseek-ai/dsh-tools@0.1.x`）。已经在用旧版的，先在面板卸载，重启后再装 1.7.0（装了 1.6.7 的步骤相同，只是多跨几个版本）。

完整安装说明（只有 DSH、没有系统 Python 的机器、镜像、验证、排错）见 [docs/INSTALL.md](docs/INSTALL.md)；不想自己敲命令的，把该文件里的**懒人提示词**整段贴给 DSH，点一次同意即可。

### 用 Codex 而不是 DSH？

一条命令，不用手改 `config.toml`：

```bash
npx dsh-kb-rag install --agent codex     # 依赖 → 冒烟 → 插件落盘 → 市场注册 → 校验
npx dsh-kb-rag install --agent codex --doctor
```

装完 Codex 里就有 13 个 `kb_*` 工具和 `/kb` 同款技能说明。详见 [docs/CODEX.md](docs/CODEX.md)。

### 从 DSH web 迁过来

web profile 不再是受支持的安装目标。装 DSH 桌面端，按上面装插件；知识库（`.kb`）留在原处不动。桌面端要打开同一个项目文件夹，或者调用时用 `kb_root` 指向旧路径。把 web profile 里的旧副本删掉：

```bash
dsh plugin --profile web remove dsh-kb-rag
```

完整迁移说明：[docs/MIGRATION-1.6.8.md](docs/MIGRATION-1.6.8.md)。

### 升级

面板里卸载旧版 → 重启 DSH → 安装 1.7.0。不要在同一 profile 里执行 `npm install dsh-kb-rag`：npm 与 pnpm 的目录布局会打架。

从 1.6.8 升上来：库结构 v4 → **v5**（新增 `figures` 表，纯加法，打开旧库时自动迁移，**不需要重灌**）；`PARSER_REV` 仍是 5，引擎 `VERSION` 是 3.7.0（换了 `indexed_with` 的只会提示陈旧，`kb_ingest` 重跑即回填）。老库的插图用 `kb_figures({all: true})` 补一次，或下次入库同一批 PDF 时顺手抽。库结构一次到 v5，没有分步升级这回事。细节见 [docs/UPGRADE-1.7.0.md](docs/UPGRADE-1.7.0.md)（本版唯一的升级文档）。

### 手工部署（不装插件）

1. 放引擎与下载器：把 `kb_engine.py` 和 `scripts/doi_pdf.mjs` **一起**放进工作区（引擎只在 `kb_engine.py` 同级的 `scripts/`、`tools/` 或同级目录里找 `doi_pdf.mjs`）。
2. 为什么必须成对：漏掉 `doi_pdf.mjs` **不会报错**，只会静默退化成内置 Python 兜底——裸 arXiv ID 直接失败、文件名丢标题、反爬处理与候选源都变弱。装 DSH 插件或用 Codex 一键装（`npx dsh-kb-rag install --agent codex`）的话不用管这一步，物化时会自动带上。

## 第 2 分钟 · 建库

- **文件/文件夹**：说“把 `papers/` 入库” → `kb_ingest(paths=[...])`。内容未变的文件自动跳过；同一内容（sha256 相同）在其他路径已入库的标记 duplicate。
- **Zotero**：说“同步 Zotero” → `kb_zotero()`，自动定位 `zotero.sqlite`，带 PDF 附件的条目逐篇入库。先看会迁哪些：`kb_zotero(dry_run=true)`。附件本体缺失的条目标 `missing` 跳过。
- **按标识符补库**：`kb_fetch` 按 DOI / arXiv ID 下载 PDF，优先出版商正式版（校园网/机构订阅网络可直接下订阅版），失败回退开放获取；下载后拖进 Zotero 或直接 `kb_ingest`。
  - **跳过机制**：确认拿不到的条目（付费墙无 OA / 被反爬拦）会记进 `<下载目录>/.fetch-skips.json`，
    下次直接标 `skipped` 不再白花几分钟；换网络/登录后想重试，传 `retry_skipped: true`（或设 `KB_FETCH_RETRY_SKIPPED=1`）。
  - **浏览器兜底**：纯 HTTP 被 Cloudflare/403 拦时，会自动开一个真实 Edge（持久 profile）过验证并取 PDF；
    带勾选框的验证由脚本用真实鼠标事件点（`KB_BROWSER_AUTOCLICK=0` 可关），脚本点不动的会留窗口给人点（`needs_human`）。
- **大批量**：待处理文件超过 25 个时自动转后台，返回 `job_id`，用 `kb_status` 轮询到 `done`。宿主超时不会中断。

## 第 3 分钟 · 检索与问答

1. 首次检索会问一次**查询范围**（封闭库 / 库+全网 / 仅全网）与**检索深度**（快速 / 深度）。随时可用 `kb_scope` 或 `/kb` 改。
2. 提问：“石墨烯是怎么用化学气相沉积合成的？” → `kb_rag`。默认 `quick`，只基于少量证据直接回答；要精排、引文关联与相关文献，传 `depth: "deep"` 或先 `/kb deep`。
3. 找片段：“搜 graphene CVD on copper” → `kb_search`，默认 `quick`，亚秒级；`deep` 走完整链路。
4. 命中带页码时渲染为「§章节 · p.N」，Zotero 来源的 PDF 可直接跳页。
5. 证据下方 `↳ 引文补充`：参考文献里已在库内的条目标 `[库内]`，库外的给出补库线索。
6. 证据块自带 `❝ 原句`（整句逐字）与 `↳ 定位`（`标题 · 年份 · §章节 · seq=N`）。`[数值]` / `[推断性措辞]` / `[邻近句推断]` 三个标记提醒你这句话能不能当实测引用——**数字只从原句里抄**。
7. 正文里的文献引注是**引用块**：`> **[n]** ❝ 逐字原句（§章节 · p.页码）`，句末用上标 `¹ ² ³`；回答末尾自动带 `## 参考文献`（一条一行：作者. 题目. *刊名*, 年份. DOI；条目之间空一行，原句上下文只留在引用块里）。编号与工具返回的 evidence 下标一一对应。
8. 要把数字写进结论前，先 `kb_verify(claims=[...])`：`matched` 才是原句里有这个数，`author_claim` 说明是作者表态，`mismatch` / `not_found` 表示库里没有。
9. 想要一份能发出去的成品：说“做个对比表 / 出一份报告” → `kb_rag(answer={...})` 生成自包含 HTML，页脚有检索与渲染耗时。

## 第 4 分钟 · 常用操作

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

## 第 5 分钟 · 常见坑

- **装完工具不出现**：工具在会话创建时注入 → 重启 DSH 并开**新**会话。
- **新会话里 `/kb` 不显示**：命令列表还没刷新，先随便发一条消息，再输入 `/kb`；工具调用本身不受影响。
- **插件面板装不上**：1.6.7 及更早的 peer 范围与 0.2 不兼容，装 1.7.0；已在用旧版的先卸载再装。确认 `node_modules/dsh-kb-rag/package.json` 的版本是 1.7.0。没系统 Python 的机器先把 [docs/INSTALL.md](docs/INSTALL.md) 的 DSH 自举段走一遍。
- **卡片上没有进度条**：当前会话的 agent preset 必须挂 `jobs` 服务（桌面端默认挂）；没挂时退回「已等待 Ns」计时器，入库本身照常，只是会话头部也看不到后台任务。
- **首次检索慢（约 10–15 秒）**：模型加载；守护进程只加载一次，之后热态 `quick` 0.3 s 左右、`deep` 1.5 s 左右。看 `kb_stats` 的 `models` 判断是没下载还是没加载。
- **下载被封（Cloudflare / 403 / “需真实浏览器”）**：反爬是**会话级**的。在浏览器里正常打开一次该期刊站点（需要时过一下验证/登录），把该站的 Cookie 导出成 Netscape cookies.txt（或 JSON 数组），设 `KB_FETCH_COOKIE_FILE=<文件>`；也可以直接 `KB_FETCH_COOKIE="cf_clearance=…; AWSALB=…"`。引擎启动的 Node 下载器会把这份会话带上（`KB_FETCH_DEBUG=1` 可看到每次请求的 cookie 条数/Referer）。
- **模型下载卡住（最常见）**：设 `HF_ENDPOINT=https://hf-mirror.com` 与 `KB_HF_MIRROR_FIRST=1`，或按安装段的命令预下载；`HF_HUB_DOWNLOAD_TIMEOUT` 默认 600 秒。
- **工具报缺少 Python 依赖**：按返回里的命令装，或设 `KB_AUTO_PIP=1`。
- **旧数据没有页码**：页码锚点是 schema v3 起的字段，旧行降级到章节；`kb_ingest(force=true)` 重入库后恢复。
- **Zotero 报 missing**：附件本体缺失，正常跳过，不联网下载。
- **工具输出不是卡片**：部分界面不渲染自定义卡片，不影响功能；用答复里的 DOI 链接与文件名。

按具体报错查处理：[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。提问前带上 DSH 版本、插件版本、系统、完整报错和 `kb_stats` 输出；不要贴 `.npmrc` 或 token。
