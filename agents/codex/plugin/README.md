# kb-rag（Codex 插件）

把本地 PDF / Zotero 文献库索引进一个 SQLite 文件，让 Codex 在回答文献问题时**带 DOI 引用**——
检索、嵌入、精排全部在本机完成，文献不出本机。

装好之后，直接说人话就行：`@kb-rag 查一下石墨烯在铜箔上的成核温度`、`kb 把 <你的 PDF 目录> 入库`、
`知识库综述石墨烯在铜基底上的成核机制`。

## 目录里有什么

| 路径 | 说明 |
|---|---|
| `.codex-plugin/plugin.json` | 插件清单（名称、图标、默认提示词、`mcpServers` 指向） |
| `.mcp.json` | MCP stdio 服务声明：`{{PYTHON}}` + `mcp/server.py`，`cwd` 为插件根 |
| `skills/kb-rag/SKILL.md` | 工具路由与引用格式（Codex 侧唯一的提示来源） |
| `assets/` | 图标（512 / 180 / 32 / svg / favicon） |
| `mcp/`、`kb_engine.py` | **运行时，安装时由安装器物化注入**，仓库模板里没有这两项 |

## 工具清单（13 个业务工具 + `kb_mcp_status` 自检）

| 工具 | 用途 |
|---|---|
| `kb_search` | 混合检索（BM25 + 向量，RRF 融合），默认 `depth=quick` |
| `kb_rag` | 证据 + 精排 + 引文链 + 关联文献，默认 `depth=quick` |
| `kb_figures` | 取/补某篇的插图（每项带可直接粘贴的 `md`），`all=true` 全库补 |
| `kb_library` | 把库内 PDF 按领域分类摆成文件夹树（`action=plan` 只预览 / `stats` 只看分布；默认硬链接） |
| `kb_verify` | 写关键数字前的核对闸门（matched / author_claim / mismatch / not_found） |
| `kb_ingest` | PDF/TXT/MD/DOCX 入库（支持 `metadata_only` / `rebuild` / `async_mode`） |
| `kb_zotero` | 整个 Zotero 库迁移（支持 `dry_run` / `async_mode`） |
| `kb_status` | 后台任务轮询（`running` 给进度，`done` 给 totals） |
| `kb_stats` | 文档数 / 分块数 / 向量数 / 最近入库 / 数据库位置 |
| `kb_fetch` | 按 DOI / arXiv ID 下载 PDF |
| `kb_web` | 关键词网络检索（Crossref / OpenAlex / arXiv）：找库外匹配文献，返回 DOI/摘要/开放获取 PDF；只找不下载 |
| `kb_dedup` | 清理重复文档（同 sha256 保留最早一条） |
| `kb_clear` | 清空库（必须 `confirm=true`） |
| `kb_mcp_status` | 服务自检：启用了哪些工具、哪些被隔离及原因、当前库在哪 |

工具**可能少于 13 个**：缺 PyMuPDF 时 `kb_ingest` / `kb_zotero` 不注册，缺 Zotero 时 `kb_zotero`
不注册，`KB_RAG_OFFLINE=1` 时 `kb_fetch` 不注册。少工具时先问 `kb_mcp_status`。

## 库里没有资料怎么办

1. **先确认是不是库不对**：`kb_stats` 看文档数；`kb_mcp_status` 看默认库路径。库是空的直接说没有答案。
2. **老实回答**：写「库内没有关于 X 的资料」，不要用常识填空、不要编 DOI。
3. **补库**：
   - 已知 DOI / arXiv ID → `kb_fetch(identifiers=["10.xxxx/yyyy"])` 下载，再 `kb_ingest(paths=["下载目录"])`；
   - 手上有一批 PDF → `kb_ingest(paths=["<你的 PDF 目录>"])`，文件多会自动转后台，用 `kb_status` 看进度；
   - 用 Zotero 管理文献 → `kb_zotero(dry_run=true)` 预览，再 `kb_zotero(async_mode=true)` 迁移。
4. **查错了方向**：检索词换成英文术语串（库内正文以英文为主），年份/作者放 `authors` / `year` 过滤参数。

## 卸载

```bash
codex plugin remove kb-rag@dsh-kb-rag          # 移除插件（不动知识库数据）
codex plugin marketplace remove dsh-kb-rag     # 再移除市场条目
```

或用安装器一次做完：

```bash
node agents/install.mjs --agent codex --uninstall
```

卸载只删插件与市场条目，**不删知识库**：数据仍在 `KB_RAG_ROOT` 指向的目录（默认 `~/.kb-rag`），
下次装回来直接继续用。要彻底清干净，先 `kb_clear(confirm=true)` 再卸载。

## 许可

MIT · <https://github.com/Breeze136/dsh-kb-rag>
