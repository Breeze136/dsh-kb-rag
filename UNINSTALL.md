# 卸载 kb-rag

卸载分成几层，按需执行。**核心原则：kb-rag 从不碰你的原始 PDF / Zotero 数据；只删它自己生成的索引与专用环境。**

## 先看清 1.7.2 的文件在哪

1.7.2 起 DSH / MCP / CLI 默认共用一份配置：`%LOCALAPPDATA%\kb-rag\config.json`（其他平台为 `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`，可用 `KB_RAG_CONFIG` 覆盖）。先运行下面的命令确认实际路径，不要凭记忆猜：

```powershell
python kb_engine.py root show '{}'
```

| 内容 | 1.7.2 默认位置 | 删除建议 |
| --- | --- | --- |
| 知识库（索引） | `<data_root>\kb\`（`kb.sqlite`、`figures\`、`library\`、`downloads\`、可选 `taxonomy.json`） | 可选；删了丢索引，原 PDF 还在，可重新入库 |
| 模型缓存 | `<data_root>\models\huggingface\hub\`，或显式 `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME` | 可选；只删两个 `models--BAAI--*` 目录 |
| 专用 Python 环境 | `<DSH_HOME>\kb-rag\venv\`、`venv-offline-py312\` 等 | 建议随插件删除整个专用 venv |
| 解释器指针与安装状态 | `<DSH_HOME>\kb-rag\python.txt`、`setup-state.json`、`logs\` | 插件卸载后可选删除 |
| **用户自己的文件** | `<DSH_HOME>\kb-rag\inbox\`（收件箱 PDF）与 `offline\`（加速安装版/旧离线包解压缓存） | **不要删除**：这是你的文件/离线素材，不属于插件生成物 |

> 旧版 1.7.1 及以前可能还有 `<会话工作区>\.kb` 或 `~/.kb-rag`。1.7.2 不会自动扫描它们；只有你确认那个目录就是自己的索引时才按下面的方式清理。

## 第 1 层：停用插件（数据全保留）

**DSH 桌面端：** 设置 → 插件 → 找到 `dsh-kb-rag` 卸载/停用，然后完全退出并重开 DSH。不要对由桌面应用独占管理的 `desktop` profile 运行外部的 `dsh plugin remove`。

**MCP（Kimi Code / DeepSeek / Zcode / Claude Desktop 等）：** 在客户端的 MCP 配置里删掉 `kb-rag` 这一项即可。

## 第 2 层：删知识库索引（可选，是衍生数据）

这些是"从 PDF 抽出的分块 + 向量"，删了只是丢索引；原 PDF 还在原地，随时可 `kb_ingest` 重建。先列出内容，再按需删除单个库文件或整个库目录；**不要整目录盲删**，尤其别删到你放进去的 `downloads/` 或自定义文件。

```powershell
# 把 $dataRoot 改成 root show 返回的 data_root（或显式 kb_root 的父目录）
$dataRoot = 'D:\kb-rag-data'
$kbRoot = Join-Path $dataRoot 'kb'
Get-ChildItem -LiteralPath $kbRoot -Force | Select-Object Name, Length, LastWriteTime

# 仅删索引数据库（保留 figures / library / downloads）：先看再删
Remove-Item -LiteralPath (Join-Path $kbRoot 'kb.sqlite') -WhatIf
# 确认要把整个库根也删掉时，再逐项确认；若有自己的文件先移走
# Remove-Item -LiteralPath $kbRoot -Recurse -Force
```

如果你的库不是默认位置（例如用了 `KB_RAG_ROOT`、config 的 `kb_root`，或旧版工作区的 `.kb`），先用 `python kb_engine.py root show '{}'` 或 `Get-ChildItem -LiteralPath $kbRoot` 核对路径；只删你明确确认的那个 `kb.sqlite` 所在目录。

## 第 3 层：删专用 Python 环境与解释器指针（可选）

1.7.2 的依赖装在 `<DSH_HOME>\kb-rag\` 下的专用 venv，不装在系统 Python。**不要运行全局 `pip uninstall pymupdf faiss-cpu sentence-transformers`**——那会误伤系统 Python 或其他工具，而且删不到专用 venv 里的 numpy/torch/Pillow/mcp 等依赖。

```powershell
$kbHome = Join-Path $env:DSH_HOME 'kb-rag'   # 通常是 C:\Users\<你>\.dsh\kb-rag
Get-ChildItem -LiteralPath $kbHome -Force | Select-Object Name, LastWriteTime
# 先确认：inbox 与 offline 不能删！只删下面这些专用环境/指针（存在才删，先 -WhatIf 看一眼）
foreach ($name in @('venv', 'venv-offline-py312', 'python.txt', 'setup-state.json', 'logs')) {
  $p = Join-Path $kbHome $name
  if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force -WhatIf }
}
```

确认后再去掉 `-WhatIf` 执行。其他自定义 `-VenvDir` 目录同理，只删你明确指定的那个 venv。保留 `inbox\` 与 `offline\`。

## 第 4 层：删模型缓存（可选，省约 1.2 GB）

只删 kb-rag 用的两个模型目录；**不要删整个 huggingface 目录**（其他工具可能共用）。1.7.2 默认缓存在 `<data_root>\models\huggingface\hub`；若你设了 `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME`，用对应的路径（`python kb_engine.py root show '{}'` 会给出实际 `hf_hub_cache`）。

```powershell
# 把 $hfCache 换成 root show 的 hf_hub_cache
$hfCache = 'D:\kb-rag-data\models\huggingface\hub'
Get-ChildItem -LiteralPath $hfCache -Filter 'models--BAAI--*' -ErrorAction SilentlyContinue | Select-Object FullName
# 确认后只删这两个：
foreach ($n in @('models--BAAI--bge-small-zh-v1.5', 'models--BAAI--bge-reranker-base')) {
  $p = Join-Path $hfCache $n
  if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force -WhatIf }
}
```

## 第 5 层：删配置指针（可选）

如果不再使用 kb-rag，且不想保留数据根设置，可删除 `%LOCALAPPDATA%\kb-rag\config.json`（其他平台为 `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`）。若你还想用旧库，**不要删** `config.json` 或数据根。

## 绝不删除的清单（对照）

- 你的原始 PDF 与文献文件夹
- `Zotero/`（`zotero.sqlite` + `storage`）
- `<DSH_HOME>\kb-rag\inbox\`（收件箱）与 `offline\`（加速安装版/旧离线包）
- DSH 会话、其他插件、其他工作区
- 系统 Python 或其他工具共用环境

## 彻底卸载的最小操作

停用（第 1 层）+ 删知识库索引（第 2 层）即可，两步都碰不到原文。模型缓存、专用 venv 与配置指针可视需求清理。
