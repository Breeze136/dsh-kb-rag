# kb-rag 1.7.0 · 懒人安装提示词（整段复制给 DSH）

把下面整段复制到 DSH 会话里发送。DSH 会自己探测环境、建独立 Python 环境、装插件、预下载模型；你只需要在它请求执行命令时点「允许」。

```text
帮我在这台 Windows 上安装 kb-rag 1.7.0（DSH 的本地文献知识库插件）。你直接执行，不要让我手动复制命令；只有在需要管理员权限、要覆盖我已有的知识库、或找不到安装包时才停下来问我。每完成一步用一行中文报告结果，最后给一份验证清单。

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
1) 当前 DSH 桌面 0.3.x 的正式入口是插件面板：**设置 → 插件 → 添加插件** → 输入 `dsh-kb-rag@1.7.0`（或项目地址 `https://github.com/Breeze136/dsh-kb-rag`）→ 安装。这一步需要我在界面点「安装」；你告诉我该填什么、什么时候重启。
2) 如果你（当前 agent）有 `plugin_manager` 工具，也可以直接用它安装 npm 包 `dsh-kb-rag@1.7.0`，装完以返回结果为准。
3) 只有存在外部 CLI 时才走命令行：`& $CLI plugin --profile desktop add dsh-kb-rag@1.7.0`（0.2.x 桌面）；如果 profile 不是 desktop，就选唯一那个 profile，或选原来就装了 dsh-kb-rag 的那个。不要对 0.3.x 的 desktop profile 跑这条命令。
4) 如果面板、plugin_manager 与外部 CLI 都不可用：找桌面/下载目录里的 dsh-kb-rag-1.7.0.tgz，提示我在插件面板里选择本地包安装；两者都没有就停下，告诉我需要先发布 1.7.0 或提供 tgz。
5) 安装完成后确认版本是 1.7.0：有外部 CLI 时执行 `& $CLI plugin --profile desktop why dsh-kb-rag`；没有就以面板的已安装版本为准。不要猜。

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
1) 确认插件已安装 1.7.0（面板、plugin_manager 或可用的外部 CLI `why` 输出，三者按可用性择一）。
2) venv python 能 import fitz/faiss/sentence_transformers/torch。
3) "$DSH_HOME\kb-rag\python.txt" 指向存在的 venv python。
4) 报告模型缓存目录与占用（默认 %USERPROFILE%\.cache\huggingface\hub）。
5) 最后给我一张表：完成 / 跳过（含原因）/ 失败（含原因）/ 模型是否 ready。
6) 告诉我：需要完全退出并重开 DSH 一次，然后在新会话里输入 /kb status 验证；不要替我重启 DSH。

开始吧。
```

如果 `Invoke-RestMethod "https://registry.npmjs.org/dsh-kb-rag/1.7.0"` 返回 404（还没发布），先用维护者流程发布，或把 `dsh-kb-rag-1.7.0.tgz` 放到桌面后重发这段。
完整说明与排错见 [INSTALL.md](INSTALL.md)。
