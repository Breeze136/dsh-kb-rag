# 升级到 kb-rag 1.7.2

1.7.2 是 1.7.1 之后的正式版本。包版本 **1.7.2**，引擎 `VERSION` **3.8.0**，`SCHEMA_VERSION` 仍为 **6**，`PARSER_REV` 仍为 **5**；从 1.7.0/1.7.1（或经它们从 1.6.8 升上来）升级**不需要重灌文库**。

## 先做这三步

1. **装新插件并重启**：DSH 桌面端在 **设置 → 插件 → 添加插件** 安装/升级 `dsh-kb-rag@1.7.2`（或使用随包 tgz），完成后**完全退出并重新打开 DSH**；Codex / Claude Code 重新运行 `npx dsh-kb-rag install --agent ...`。旧进程里的工具与客户端不会热更新。
2. **确认库根**：1.7.2 起默认数据根改为共享配置（`%LOCALAPPDATA%\kb-rag\config.json`，POSIX `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`），库在 `<data_root>/kb`。**旧工作区 `.kb` 与旧 `~/.kb-rag` 不会自动扫描或合并**：要继续用旧库，把它显式指回：
   ```powershell
   # 方式 A：共享配置里写显式 kb_root（推荐老用户）
   python kb_engine.py root set '{"kb_root":"D:\\old-workspace\\.kb"}'
   # 方式 B：环境变量（DSH 需重启继承）
   $env:KB_RAG_ROOT = "D:\old-workspace\.kb"
   ```
   DSH 会话里可用 `/kb status`、CLI 用 `python kb_engine.py root show '{}'` 查看实际库根与来源。旧库目录本身不会被修改或删除。
3. **确认模型缓存**：新数据根下的模型默认在 `<data_root>/models/huggingface/hub`；若旧模型在 `~/.cache/huggingface/hub` 且不想重下，保留显式缓存变量（DSH 与安装器使用同一设置）：
   ```powershell
   $env:HF_HUB_CACHE = "$env:USERPROFILE\.cache\huggingface\hub"   # DSH 需重启继承
   ```
   或在 `config.json` 写 `"hf_hub_cache"`（如 `python kb_engine.py root set '{"hf_hub_cache":"C:\\Users\\<你>\\.cache\\huggingface\\hub"}'`）。显式 `HF_HOME` / `HUGGINGFACE_HUB_CACHE` 仍优先于配置。

第一次升级后可在新会话执行 `/kb status`：数据根、库根、模型缓存来源都有显示；若库根不对，先改配置再入库，避免在空的新默认库上误以为旧库“丢了”。

## 1.7.2 与升级有关的改动

- **首次安装 / 修复**：`/kb setup` 会准备独立 Python 环境、依赖、两个模型并用临时 PDF 验收；`/kb setup embed|rerank|all` 只修模型。完整安装失败后单独修复模型，修好两模型会清除旧错误并把 pending 状态晋升为 verified。
- **安装验收门**：安装未通过验收/尚未重启期间，`kb_ingest`、`kb_zotero`、`kb_fetch(ingest=true)`、`kb_queue(action="run", ingest=true)` 以及旧数据刷新都不会写库。
- **模型准备互斥**：完整安装与模型修复不会跨会话并发写同一模型缓存。
- **抽图续抽**：被单篇预算/张数上限截断的插图会在后续入库或 `kb_figures(force=false)` 从断点续抽；`rebuild=true` 不再对内容未变的 PDF 强制重抽图。
- **kb_library 不内置领域表**：默认所有文献进 `00-uncategorized`；只有你在库根提供自己的 `taxonomy.json`（领域/keywords/subdomains）时才自动分类。坏 JSON/字段类型不对会返回 `taxonomy_warning`，不再静默回退或逐字符拆关键词。
- **其他修复**：命名残留（空标题/超长单词/slug 大小写）、入库进度 current 滞后、离线模式 `-NoModels` 矛盾、卸载文档数据风险；详见 [`CHANGELOG.md`](../CHANGELOG.md)。

## 回滚提示

旧库与旧配置不会被删除；若需退回 1.7.1，重新安装 1.7.1 插件并重启 DSH。1.7.2 新增的 sidecar（`figures/<doc_id>/.state.json`）与共享配置对 1.7.1 无害，可保留；旧版仍按自己的工作区 `.kb` 或 `KB_RAG_ROOT` 工作。
