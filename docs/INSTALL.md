# 安装 kb-rag

## 1.7.2 首次使用

1.7.2 已正式发布。在 DSH 新会话运行 `/kb setup`，等后台任务完成后再入库；安装包含 Python 依赖、向量和重排两个模型，最后用临时 PDF 做离线验收。任务成功后可直接在该会话导入第一篇 PDF。完整步骤见 [快速上手](../QUICKSTART.md)。

- 在 DSH **设置 → 插件 → 添加插件** 安装 `dsh-kb-rag@1.7.2`，然后完全退出并重开 DSH。运行独立脚本时，请等脚本结束再完全退出并重开 DSH；若安装中断，运行同一脚本重试。
- **数据根（1.7.2 起）**：安装脚本会显示推荐的数据根（Windows 选剩余空间最大的非系统固定盘，例如 `D:\kb-rag-data`；否则 `%LOCALAPPDATA%\kb-rag\data`），首次独立运行时可直接回车接受或输入自己的绝对路径；也可传 `-DataRoot <路径>`（bash `--data-root`）。配置写到 `%LOCALAPPDATA%\kb-rag\config.json`（POSIX `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`），库在 `<data_root>\kb`，模型缓存在 `<data_root>\models\huggingface\hub`。已有配置不会被静默覆盖；改配置用安装脚本的 `-DataRoot` 或 `python kb_engine.py root set '{"data_root":"..."}'`。`/kb setup` 后台/无交互模式没有配置时会采用推荐默认并写配置。旧工作区 `.kb` 与旧 `~/.kb-rag` 不自动扫描/合并，用 `KB_RAG_ROOT` / 配置 `kb_root` / 单次 `kb_root` 显式指回。`/kb status` 显示实际数据根、库根与模型缓存及来源。
- Windows x64 的加速安装版需要 CPython 3.12 x64。解压后双击 `install.cmd`（或运行 `scripts\install.ps1 -OfflineDir <包内 offline 目录>`，参数名沿用旧称），也可提前把 `offline` 文件夹放进 `<DSH_HOME>/kb-rag/`，再在 1.7.2 内输入 `/kb setup`。目录下有 `wheelhouse/`（71 个 wheel：保留 PyTorch、NumPy、FAISS、sentence-transformers、Pillow 等共用依赖，不含 PyMuPDF 及其独占依赖共 8 个）和 `models/` 两个子目录。在线集合为 `pymupdf==2.2`、`pymupdf4llm==2.2`、`pymupdf_layout==2.2`、`onnxruntime==1.32.0`、`flatbuffers==25.12.19`、`protobuf==7.36.2`、`psutil==7.2.2`、`tabulate==0.10.0`（全部按 lock 的 SHA-256 校验）。安装器先从本地 `wheelhouse/` 装 71 个 wheel 并校验两个模型，再检查这 8 个包：都已安装锁定版本则跳过；否则优先清华镜像、失败切换官方 PyPI 下载安装（约 80 MB），前台显示下载进度、失败原因与重试状态；已下载的 wheel 缓存在 `<venv 上级目录>/pip-cache-py312`，下载失败时保留已装的本地依赖、重跑可续装。若目标机必须完全离线，先在另一台机器下载这 8 个匹配 wheel，把所在目录设为 `KB_PYMUPDF_WHEEL_DIR`，再运行安装器。`-Mirror <url>` / `PIP_INDEX_URL` 指定的自定义镜像会作为在线安装的首选来源。
- 加速安装版将依赖装到 `<DSH_HOME>/kb-rag/venv-offline-py312`。不同版本的已有同名模型不会被覆盖。未显式设置缓存时模型落到数据根的 `models\huggingface\hub`，DSH 与安装器一致；显式设置 `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME` 时仍以环境变量优先。加速安装版模式下即使传 `-NoModels` 也会按 1.7.2 规则强制校验随包模型并验收，避免出现“模型已装好却报跳过且入库被拦”。
- `/kb setup embed`、`/kb setup rerank` 和 `/kb setup all` 仅用于修复模型。首次使用请执行无参数的 `/kb setup`。
- 日志和结果位于 `<DSH_HOME>/kb-rag/logs/`。只有验收成功后才会发布完整安装的解释器路径。显式使用 `-NoModels` 或 `--no-models` 可跳过模型，与完整安装分开标示。

下文是完整的安装、升级、排障与维护说明，当前包版本为 **1.7.2**。

- 适用：DSH 桌面 **0.2.1 或更新**（Windows 10/11 x64；0.3.0-rc.2 实测）。macOS / Linux 见 [§7](#7-macos--linux)。
- 配置：近年的 4 核 CPU 即可；内存 8 GB 起（安装器低于 8 GB 会提示，仍可继续；16 GB 更宽裕）；不需要 GPU（CUDA、4 GB+ 显存可加速，8 GB 更宽裕）。
- 软件：Python 3.10+（DSH 桌面可用自带 Python，不需要预装）；npm 安装器另需 Node 18+（DSH 桌面自带）；只用 MCP 或命令行时不需要 DSH。
- 首次安装要联网；装完检索完全离线，文献和模型都不出本机。
- 磁盘：预留约 5 GB 可用空间（CPU 依赖约 2–3 GB；两个模型约 **1.15 GiB**，实测 1,232,404,677 B；CUDA 版 torch 另加 2–3 GB；索引随文库增长，约 90 MB / 2 万块；见 [§2](#2-它到底装了什么)）。
- 程序/日志落在 `<DSH_HOME>\kb-rag`，库与模型落在数据根（默认推荐非系统盘如 `D:\kb-rag-data`，也可指定）；卸载按 [UNINSTALL.md](../UNINSTALL.md) 只删列出的目录（[§6](#6-升级--回滚--卸载)）。

---

## 1. 懒人版（推荐）

打开 DSH，新建一个会话，把下面**整段**（从「帮我安装」到「开始吧」）复制进去发送。
DSH 会先告诉你它准备做什么，然后逐步执行；你只需要在它请求执行命令时点「允许」。

```text
帮我在这台 Windows 上安装 kb-rag 1.7.2（DSH 的本地文献知识库插件）。你直接执行，不要让我手动复制命令；只有在需要管理员权限、要覆盖我已有的知识库、或找不到安装包时才停下来问我。每完成一步用一行中文报告结果，最后给一份验证清单。

【0. 探测环境】
1) 用 PowerShell 在 HKCU/HKLM 的 Uninstall 注册表项里找 DisplayName 含 "DeepSeek Harness" 的 InstallLocation；找不到就从正在运行的 DeepSeek Harness.exe 进程的 Path 取上一级目录。记作 $DSH。
2) $DSH_HOME = $env:DSH_HOME；为空则用 "$env:USERPROFILE\.dsh"。
3) 找可选的外部 CLI：若 "$DSH\resources\runtime\cli\bin\dsh.cmd" 存在，记 $CLI 并执行 `& $CLI --version`（应为 0.2.1 或更新，0.3.x 也接受）。0.3.x 桌面可能不再随包提供这个 CLI；找不到时记录「无外部 CLI」并继续，不要停下。
4) 找基础 Python（>=3.10），按顺序：$env:KB_PYTHON → "$DSH\resources\runtime\primary-runtime\dependencies\python\python.exe" → "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" → PATH 里的 python / py -3 / python3。每个候选都用 `-c "import sys;print(sys.version)"` 验证。

【1. 建独立 Python 环境】
1) venv 目录优先复用旧位置 `%LOCALAPPDATA%\kb-rag\python`（1.7/1.8 的 Codex 安装器产物）；不存在就用 "$DSH_HOME\kb-rag\venv"。已存在且能启动就复用，否则用第 0 步的 Python 执行 `-m venv`。
2) 用 venv 里的 python 执行：
   -m pip install --disable-pip-version-check --upgrade pip
   -m pip install --disable-pip-version-check PyMuPDF numpy faiss-cpu sentence-transformers Pillow
   失败（网络/超时）就换清华源重试：加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`。
3) 装完验证：`-c "import fitz, faiss, sentence_transformers, torch; print('deps ok')"`。任一失败就贴完整报错并停。

【2. 告诉插件用这个环境】
把 venv python 的绝对路径写进 "$DSH_HOME\kb-rag\python.txt"（单行、UTF-8、不要 BOM）。目录不存在就创建。

【3. 装插件】
1) 当前 DSH 桌面 0.3.x 的正式入口是插件面板：**设置 → 插件 → 添加插件** → 输入 `dsh-kb-rag@1.7.2`（或项目地址 `https://github.com/Breeze136/dsh-kb-rag`）→ 安装。这一步需要我在界面点「安装」；你告诉我该填什么、什么时候重启。
2) 如果你（当前 agent）有 `plugin_manager` 工具，也可以直接用它安装 npm 包 `dsh-kb-rag@1.7.2`，装完以返回结果为准。
3) 只有存在外部 CLI 时才走命令行：`& $CLI plugin --profile desktop add dsh-kb-rag@1.7.2`（0.2.x 桌面）；如果 profile 不是 desktop，就选唯一那个 profile，或选原来就装了 dsh-kb-rag 的那个。不要对 0.3.x 的 desktop profile 跑这条命令。
4) 如果面板、plugin_manager 与外部 CLI 都不可用：找桌面/下载目录里的 dsh-kb-rag-1.7.2.tgz，提示我在插件面板里选择本地包安装；两者都没有就停下，告诉我需要先发布 1.7.2 或提供 tgz。
5) 安装完成后确认版本是 1.7.2：有外部 CLI 时执行 `& $CLI plugin --profile desktop why dsh-kb-rag`；没有就以面板的已安装版本为准。不要猜。

【4. 预下载模型（约 1.15 GiB，可断点续传）】
1) 先做 3 秒探针：`curl.exe -I -m 3 https://huggingface.co`（Windows 10+ 自带；没有 curl 就用 `Invoke-WebRequest -UseBasicParsing -Method Head -TimeoutSec 3`，PowerShell 5.1 先 `[Net.ServicePointManager]::SecurityProtocol='Tls12'`）。不可达就设 $env:HF_ENDPOINT="https://hf-mirror.com" 和 $env:KB_HF_MIRROR_FIRST="1"；可达就不设，让引擎先直连、失败自动切镜像。
2) 找到引擎：$ENGINE = "$DSH_HOME\profiles\desktop\node_modules\dsh-kb-rag\kb_engine.py"（profile 名按第 3 步实际值替换）。
3) 用 venv python 执行：
   $ENGINE models_download '{"roles":["embed","rerank"],"kb_root":"<临时目录>","mirror":"auto"}'
   临时目录用 "$DSH_HOME\kb-rag\setup-kb"，不要动我已有的 .kb。
4) 进度文件在 "<临时目录>\.kb-rag\models-embed.progress.json" 与 models-rerank.progress.json；下载可能 5–20 分钟，别中途杀进程。
5) 完成后再执行 `$ENGINE models '{"kb_root":"<临时目录>"}'`，确认 roles.embed.ready 与 roles.rerank.ready 都是 true。

【5. 无人值守规则（重要）】
除“模型下载”外，任何检查/安装步骤如果超过约 5 分钟没有进展、报错或超时，就跳过它并记下来（步骤名 + 原因），继续后面的步骤；不要因为一个可选检查卡住整个安装。
模型下载（第 4 步）不许跳过：失败先换 hf-mirror / KB_HF_MIRROR_FIRST=1 重试；仍未就绪就明确告诉我“模型未就绪 + 原因”，不要把没模型说成装好了。

【6. 自检并收尾】
1) 确认插件已安装 1.7.2（面板、plugin_manager 或可用的外部 CLI `why` 输出，三者按可用性择一）。
2) venv python 能 import fitz/faiss/sentence_transformers/torch。
3) "$DSH_HOME\kb-rag\python.txt" 指向存在的 venv python。
4) 报告模型缓存目录与占用（默认 %USERPROFILE%\.cache\huggingface\hub）。
5) 最后给我一张表：完成 / 跳过（含原因）/ 失败（含原因）/ 模型是否 ready。
6) 告诉我：需要完全退出并重开 DSH 一次，然后在新会话里输入 /kb status 验证；不要替我重启 DSH。

开始吧。
```

> **安装包从哪来？** 1.7.2 发布后 `Invoke-RestMethod "https://registry.npmjs.org/dsh-kb-rag/1.7.2"` 会直接成功。
> 发布前，维护者需要先执行 [§8](#8-维护者发布-172) 的发布步骤；或把 `dsh-kb-rag-1.7.2.tgz` 放到桌面，提示词会自动回退到 `file:` 安装。
> 只要提示词本身（方便单独复制/转发）：[INSTALL-PROMPT.md](INSTALL-PROMPT.md)。

### 无人值守（可选，批处理/远程装默认按这套走）

“无人值守”不是“什么错都吞掉”，而是把步骤分成三档：**能跑完优先，跳过必记录，模型不许跳**。

| 档 | 范围 | 失败 / 超时 | 影响退出码 |
|---|---|---|---|
| **MUST** | 模型下载（embed + rerank） | 直连→镜像→直连重试；仍未 ready → 明确失败 | **是**（exit 1） |
| **CORE** | Python venv / 依赖、DSH 插件安装 | 重试一次；仍失败 → 继续做完，最终 exit 1 | **是** |
| **SKIP** | 引擎冒烟、MCP 冒烟、Node/pnpm 检查、Codex CLI、doctor/校验 | `[!!] 跳过：原因` + 记入 summary，继续 | 否 |

命令：`install.ps1 -Unattended`（隐含不提问 + 确保模型）/ `install.sh --unattended`。
记录面：

```text
<DSH_HOME>\kb-rag\logs\install-<yyyyMMdd-HHmmss>.log     # 全文
<DSH_HOME>\kb-rag\logs\install-summary.json              # steps / skipped / failed / models_ready
```

运行期同样按这个原则：`kb_ingest` / `kb_fetch` / `kb_zotero` / `kb_figures` 支持 `budget_s`（秒，0=不限；默认取 `KB_BATCH_BUDGET_S`）。超预算时剩余条目逐条记 `skipped` + `reason=budget`，已完成的照常保留；模型下载**不受**预算影响。工具结果里出现跳过/失败/超时时，模型会按 guidance 记录并继续，末尾单列「跳过 / 失败」。

---

## 2. 它到底装了什么

| 落点 | 内容 | 体积 | 说明 |
|---|---|---|---|
| `<DSH_HOME>\profiles\<profile>\node_modules\dsh-kb-rag\` | 插件本体（两半 + 引擎 + MCP server + 适配器） | < 1 MB | 由 `dsh plugin add` 安装，卸载即删 |
| `<DSH_HOME>\kb-rag\venv\` | 独立 Python 环境 | 约 2–3 GB（CPU） | 从 DSH 自带 Python 复制，不污染系统；CUDA 版 torch 另加约 2–3 GB |
| `<DSH_HOME>\kb-rag\python.txt` | 一行：venv python 路径 | < 1 KB | 插件据此找到依赖；删掉即回退 PATH |
| `%USERPROFILE%\.cache\huggingface\hub\` | 两个模型 | 约 1.15 GiB | HF 标准缓存，可复制到别的机器复用 |
| `<工作区>\.kb\` | 你的知识库（首次入库时才创建） | 视文献量 | 只在你指定的目录，不动别处 |

**不需要**：管理员权限、系统级 Python、Git、Node（DSH 自带 Node 24 与 pnpm 11）。
**不会**：上传文献、把模型放到云端、改系统 PATH、改你已有的 MCP 配置。

### 为什么是 1.15 GiB 而不是 2.25 GiB

BGE 系列仓库通常同时提供 `model.safetensors`、`pytorch_model.bin` 和 `onnx/model.onnx`，权重等价。
1.7.0 的下载器在仓库有 `safetensors` 时只取它，跳过 `onnx/`、`openvino/`、`coreml/` 与 `.bin/.onnx/.h5/.msgpack/.ot/.ckpt/.pt/.pth`；没有 `safetensors` 的仓库仍然全量下载（不会把权重漏下）。

实测（2026-12-06，huggingface.co 直连不可达、走 hf-mirror.com）：3 s 探针后直接切镜像，embed **96,378,296 B / 10.8 s**，rerank **1,134,374,819 B / 93.4 s**，两篇合计墙钟 **107.7 s**，缓存 19 个文件 / 1,232,404,677 B。同一份缓存 `HF_HUB_OFFLINE=1` 下可离线加载（0.2 s，dim 512）。

如果下载器跳过了权重导致加载失败（极少数仓库的 `safetensors` 不完整），删掉该模型的缓存目录重跑即可；引擎会重新取文件清单。

---

## 3. 手动安装（想自己控制每一步）

### 3.1 先确认 DSH 版本

DSH 桌面 **0.3.x** 不再随包提供外部 `resources\runtime\cli\bin\dsh.cmd`，`desktop` profile 也由应用独占管理；装插件直接用 **设置 → 插件 → 添加插件**。只有 0.2.x 自带 CLI 的旧桌面或非 desktop 的 profile 才用后面的命令行方式。

```powershell
Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' |
  Where-Object DisplayName -like '*DeepSeek Harness*' |
  Select-Object DisplayName, DisplayVersion, InstallLocation
```

### 3.2 装插件

**DSH 桌面 0.3.x（当前支持的桌面路径）：** 设置 → 插件 → 添加插件 → 输入 `dsh-kb-rag@1.7.2`（或项目地址 `https://github.com/Breeze136/dsh-kb-rag`）→ 安装 **1.7.2** → 完全退出并重新打开 DSH → 新建会话。

**旧版（0.2.x 且能找到外部 CLI）：**

```powershell
$CLI = "$DSH\resources\runtime\cli\bin\dsh.cmd"
& $CLI plugin --profile desktop add dsh-kb-rag@1.7.2
& $CLI plugin --profile desktop why dsh-kb-rag     # 应显示 1.7.2
```

`desktop` 是 DSH 桌面默认 profile；如果 profile 不是 desktop，把 `desktop` 换成 `~/.dsh/profiles` 下实际那个。

> **pnpm 的 `minimumReleaseAge`**：pnpm 11 会拒绝“刚发布几分钟”的版本，表现为命令成功但装的还是旧版。
> 遇到时在 `<profile>\pnpm-workspace.yaml` 的 `minimumReleaseAgeExclude` 里加一行 `dsh-kb-rag@1.7.2`，再重跑。
> 装完一定核对版本（面板显示的版本 / `why dsh-kb-rag`），不要只看命令退出码。

### 3.3 Python 环境（没有系统 Python 也能装）

```powershell
$DSH_HOME = if ($env:DSH_HOME) { $env:DSH_HOME } else { "$env:USERPROFILE\.dsh" }
$BASE = "$DSH_HOME\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
# 若该解释器不存在，把 $BASE 换成系统 Python 3.10+ 的 python.exe
$VENV = "$DSH_HOME\kb-rag\venv"
& $BASE -m venv $VENV
$PY = "$VENV\Scripts\python.exe"
& $PY -m pip install --disable-pip-version-check PyMuPDF numpy faiss-cpu sentence-transformers Pillow
& $PY -c "import fitz, faiss, sentence_transformers, torch; print('deps ok')"
New-Item -ItemType Directory -Force "$DSH_HOME\kb-rag" | Out-Null
[System.IO.File]::WriteAllText("$DSH_HOME\kb-rag\python.txt", $PY + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
```

装依赖慢就加清华源：`-i https://pypi.tuna.tsinghua.edu.cn/simple`。
已有系统 Python 且依赖齐全的，可以跳过 venv，但**不要**把依赖装进 DSH 自带的 runtime（会和 Office 技能抢 numpy 版本）。

### 3.4 模型

```powershell
$ENGINE = "$DSH_HOME\profiles\desktop\node_modules\dsh-kb-rag\kb_engine.py"
$KB = "$DSH_HOME\kb-rag\setup-kb"

# 直连 huggingface.co 不通（国内常见）时，先走镜像
$env:HF_ENDPOINT = "https://hf-mirror.com"
$env:KB_HF_MIRROR_FIRST = "1"

& $PY $ENGINE models_download "{`"roles`":[`"embed`",`"rerank`"],`"kb_root`":`"$($KB -replace '\\','\\')`",`"mirror`":`"auto`"}"
& $PY $ENGINE models "{`"kb_root`":`"$($KB -replace '\\','\\')`"}"
```

`models` 里 `roles.embed.ready` 与 `roles.rerank.ready` 都为 `true` 即完成。
下载可中断，重跑会续传（HF 的 `blobs/*.incomplete` 机制），不会从头再来。

### 3.5 重启并验证

完全退出 DSH（托盘也要退），重新打开，新建会话：

```text
/kb status
```

应看到 `工具注册数：15 / 15`、模型 `embed` / `rerank` 均就绪、库路径指向当前工作区 `.kb`。

---

## 4. 第一次使用

1. 把 PDF 放进一个目录（或直接用 Zotero）。
2. 在会话里说：`把 D:\your-papers 入库`（模型会调 `kb_ingest`）。
3. 卡片上会出现实时进度条：`37% · 45/120 篇 · 3.4 篇/分 · 剩 22m`。
4. 入库完成后直接提问；回答自带 `[n]` 引用块与文末参考文献，命中插图时会贴图。

不想让模型自己选路径时，直接在 `/kb` 面板里操作也可以（`/kb setup`、`/kb status`、`/kb off` 等）。

---

## 5. 验证清单

| 检查 | 命令 / 位置 | 期望 |
|---|---|---|
| 插件版本 | 插件面板，或旧版 CLI `why dsh-kb-rag` | `dsh-kb-rag@1.7.2` |
| 工具数 | 会话里 `/kb status` | `15 / 15` |
| Python 依赖 | `& $PY -c "import fitz, faiss, sentence_transformers, torch"` | 无输出、退出码 0 |
| 插件用对了解释器 | 看 `<DSH_HOME>\kb-rag\python.txt`，再在会话里 `kb_stats` | 与 venv 路径一致；`models.embed.ready=true` |
| 模型 | `& $PY $ENGINE models "{...}"` | embed / rerank 都 `ready` |
| 首次检索 | `kb_search` 任意词 | 有 evidence 或明确「库内无资料」，不报依赖错误 |

---

## 6. 升级 / 回滚 / 卸载

**升级**（1.7.0 → 以后版本）：

DSH 桌面 0.3.x 在 **设置 → 插件** 里更新版本（或在插件面板卸载旧版后安装新版）；旧版 0.2.x 才用 `& $CLI plugin --profile desktop add dsh-kb-rag@<新版本>`。

库结构不动就不需要重灌；跨 schema 的升级看 `docs/UPGRADE-*.md`。升级后核对已安装版本。

**回滚**：在插件面板安装 1.6.8（旧版 CLI 才用 `& $CLI plugin --profile desktop add dsh-kb-rag@1.6.8`）。

旧引擎会忽略多出来的 `figures` 表，库仍可用（见 `docs/UPGRADE-1.7.0.md`）。

**卸载**：在插件面板卸载 `dsh-kb-rag`（旧版 CLI 才用 `& $CLI plugin --profile desktop remove dsh-kb-rag`），然后：

```powershell
Remove-Item -Recurse -Force "$DSH_HOME\kb-rag"          # venv + python.txt + 设置
# 模型缓存（可选，删了下次要重下）
Remove-Item -Recurse -Force "$env:USERPROFILE\.cache\huggingface\hub\models--BAAI--bge-small-zh-v1.5"
Remove-Item -Recurse -Force "$env:USERPROFILE\.cache\huggingface\hub\models--BAAI--bge-reranker-base"
```

知识库 `.kb` 不会被卸载删掉；要删自己删对应工作区目录。

---

## 7. macOS / Linux

DSH 桌面 0.3+ 同样在插件面板里安装插件（§3.2）；下面是旧版桌面/CLI 环境的命令行方式，先 `which dsh`。Python 依赖与模型逻辑相同：

```bash
python3 -m venv ~/.dsh/kb-rag/venv
~/.dsh/kb-rag/venv/bin/python -m pip install PyMuPDF numpy faiss-cpu sentence-transformers Pillow
printf '%s\n' "$HOME/.dsh/kb-rag/venv/bin/python" > ~/.dsh/kb-rag/python.txt
dsh plugin --profile desktop add dsh-kb-rag@1.7.2
```

`scripts/install.sh` 封装了同样的流程，可 `bash scripts/install.sh --models`。没有 sudo 也能装（全部在用户目录）。

---

## 8. 维护者：发布 1.7.2

发布前先跑完 `python tests/run.py`（全绿）与 `docs/INSTALL.md` 的两条路径。然后在**有 npm 登录态的终端**：

```bash
cd npm-package
npm version 1.7.2 --no-git-tag-version   # 只在还没改时用；正常由仓库清单统一改
npm publish --access public
npm view dsh-kb-rag@1.7.2 version        # 确认 registry 可查
```

pnpm 11 的 `minimumReleaseAge` 会让“发布几分钟内”的安装解析到旧版；发布后等一会儿，或在用户 profile 的
`pnpm-workspace.yaml` 里加 `dsh-kb-rag@1.7.2` 到 `minimumReleaseAgeExclude`。

想要离线分发，先 `npm pack` 得到 `dsh-kb-rag-1.7.2.tgz`：DSH 桌面 0.3+ 在 **设置 → 插件 → 添加插件**
里选择本地包安装；旧版（0.2.x 外部 CLI）才用 `& $CLI plugin --profile desktop add file:<tgz>`。

---

## 9. 其他宿主

同一套引擎与 MCP server，装成各家的原生形态：

| 宿主 | 命令 | 形态 |
|---|---|---|
| Codex 0.160+ | `npx dsh-kb-rag install --agent codex` | `.codex-plugin/` + `.mcp.json` + 8 个 skill |
| Claude Code 2.0+ | `npx dsh-kb-rag install --agent claude-code` | `.claude-plugin/` + `/kb` 命令 + skill |
| 任意 MCP 宿主 | `node agents/print-mcp-config.mjs` | 打印可粘贴的 `mcpServers` |

细节与排错见 [docs/CODEX.md](CODEX.md) 与 [docs/AGENTS.md](AGENTS.md)。Codex 侧没有界面，安装完就是 13 个 `kb_*` 工具 + 8 个 skill。

---

## 10. 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| `npm view dsh-kb-rag@1.7.2` 404 | 还没发布 | 用 `dsh-kb-rag-1.7.2.tgz` 走 `file:` 安装，或先按 §8 发布 |
| `plugin add` 成功但 `why` 还是 1.6.8 | pnpm `minimumReleaseAge` 拦了新版本 | profile 的 `pnpm-workspace.yaml` 加 `minimumReleaseAgeExclude: [dsh-kb-rag@1.7.2]`，重跑 |
| 会话里工具没出现 | 装完没重启，或装错 profile | 完全退出 DSH 重开；`why dsh-kb-rag` 看 profile 是否一致 |
| `kb_rag` 报缺 Python 依赖 | 没用 `python.txt` 指向的 venv，或 venv 没装全 | 删 `python.txt` 重跑安装器；或 `& $PY -m pip install ...` |
| 模型下载卡在 0% | 直连 huggingface.co 在墙外 | 设 `HF_ENDPOINT=https://hf-mirror.com`、`KB_HF_MIRROR_FIRST=1` 后重试 |
| 下载中断/报超时 | 网络抖动 | 直接重跑 `models_download`，会断点续传 |
| `WinError 10061` / `LocalEntryNotFoundError` | 同上，且没走镜像 | 同上；错误信封里也会给镜像提示 |
| Windows 提示不支持 symlink | HF 缓存退化（占双份空间） | 忽略即可；或开开发者模式；或设 `HF_HUB_DISABLE_SYMLINKS_WARNING=1` |
| 首次入库没进度条 | 旧版本（<1.7.0）或宿主没给 jobs 服务 | 升到 1.7.0；进度也会退化到会话头「后台任务」面板 |
| 卡片显示「12 / 11」之类的分母 | 旧客户端半边 | 升到 1.7.0（分母已改为 `TOTAL_TOOLS`） |

模型缓存与库的位置：

```text
%USERPROFILE%\.cache\huggingface\hub\models--BAAI--bge-small-zh-v1.5
%USERPROFILE%\.cache\huggingface\hub\models--BAAI--bge-reranker-base
<工作区>\.kb\kb.sqlite
```

---

## 11. English TL;DR

**Recommended (Windows, no terminal):** paste the prompt in [§1](#1-懒人版推荐) into a DSH conversation and approve the commands. It locates the DSH desktop runtime, creates a private venv at `%USERPROFILE%\.dsh\kb-rag\venv`, installs `PyMuPDF numpy faiss-cpu sentence-transformers Pillow`, writes `python.txt`, prepares both BGE models (mirror fallback included), and on DSH desktop 0.3+ tells you to add `dsh-kb-rag@1.7.2` from **Settings → Plugins → Add plugin** (the `desktop` profile is owned by the app).

**Manual:**

DSH desktop 0.3+: **Settings → Plugins → Add plugin**, enter `dsh-kb-rag@1.7.2`; then follow §3.3–§3.5 for the venv, `python.txt` and models. Only an older 0.2.x desktop with its bundled CLI uses `& $CLI plugin --profile desktop add dsh-kb-rag@1.7.2`.

Requires DSH desktop 0.2.1+; no admin rights, no system Python, no Git. Search and embedding stay local. Uninstall the plugin and follow [UNINSTALL.md](../UNINSTALL.md) (data root, `<DSH_HOME>\kb-rag`, and model caches are listed separately).

---

以上流程在 2026-12-06 的 1.7.0 整合轮里真机跑过：只有 DSH 的模拟环境（DSH 自带 Python + 空 HF 缓存 + huggingface.co 不可达）与已有 Python 的机器各一条路径。实测数字：venv 7.9 s / 依赖 446 s / 首次下载 107.7 s、1,232,404,677 B / 离线入库 21.0 s / 检索 11.3 s；完整条目见 [CHANGELOG 1.7.0](../CHANGELOG.md)。
