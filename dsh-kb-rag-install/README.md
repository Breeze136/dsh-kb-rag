# dsh-kb-rag-install — 一行命令安装 dsh-kb-rag

```bash
npx dsh-kb-rag-install
```

就这一条命令，自动完成：

1. **定位解释器**（`KB_PYTHON` → PATH 的 `py -3`/`python`/`python3` → **DSH 桌面自带的运行时 python**）
2. **建独立 venv** 在 `<DSH_HOME>/kb-rag/venv`，依赖只装进它（不在系统 Python / DSH 运行时里 pip 安装）
3. **分步装依赖**（PyMuPDF / numpy / faiss-cpu / sentence-transformers / mcp），每步单独退出码 +
   落盘日志；失败自动换清华源重试，装完再逐模块复检（pip 退出 0 但包没落地会被抓出来）
4. **写 `<DSH_HOME>/kb-rag/python.txt`**（插件侧按它解析解释器，DSH 与 Codex 因此用同一个 python）
5. **引擎冒烟**（`kb_engine.py stats` 自检：引擎能起、依赖齐全）
6. **Node / pnpm 检查**（缺 pnpm 自动装，失败回退 corepack）
7. **DSH 插件安装激活**（profile 未指定时自动检测 `~/.dsh/profiles/`，只有一个直接用）
8. **模型预下载**（bge-small-zh-v1.5 95MB + bge-reranker-base 1.1GB；先 3 秒探针判断
   `huggingface.co` 是否可达，不可达直接走 `hf-mirror.com`，不先撞 20–60 秒超时）

不想预下载模型（等首次检索时再下）：`npx dsh-kb-rag-install --no-models`。
指定 DSH profile：`npx dsh-kb-rag-install --profile web`。
换 venv 目录：`npx dsh-kb-rag-install --venv-dir "D:\kbpy"`。
坚持装进系统 Python（旧行为）：`npx dsh-kb-rag-install --no-venv`。
只演练不安装：`npx dsh-kb-rag-install --dry-run`。

装完重启 DSH、开新会话即可使用 **15 个** `kb_*` 工具
（`kb_ingest` / `kb_status` / `kb_zotero` / `kb_search` / `kb_rag` / `kb_verify` / `kb_figures` / `kb_web` /
`kb_library` / `kb_queue` / `kb_scope` / `kb_stats` / `kb_dedup` / `kb_clear` / `kb_fetch`）。MCP 宿主使用同一引擎的 14 个工具（不含 `kb_queue` / `kb_scope`，另有 `kb_mcp_status`）。
工具会按本机能力隔离（缺 Zotero 就没有 `kb_zotero`），隔离不算安装失败；MCP 宿主可用 `kb_mcp_status` 查原因。

验证安装：

```bash
cat "$DSH_HOME/kb-rag/python.txt"          # 插件实际使用的解释器（Windows: %DSH_HOME%\kb-rag\python.txt）
ls "$DSH_HOME/kb-rag/logs"                 # pip-*.log（每步一条）与 models-download.log
dsh plugin --profile web list | grep kb-rag
```

> 本包只是安装入口（零逻辑）：定位 `dsh-kb-rag` 的 `install.mjs` 并原样转发参数，与
> `npx dsh-kb-rag install` 同一条链路。主体是
> [dsh-kb-rag](https://www.npmjs.com/package/dsh-kb-rag)，功能与文档见其仓库
> https://github.com/Breeze136/dsh-kb-rag 。
>
> 装 Codex / Claude Code 插件请用主体包的适配器入口：
> `npx dsh-kb-rag install --agent codex`（或双击 `install-codex.cmd`），见 `agents/README.md`。
