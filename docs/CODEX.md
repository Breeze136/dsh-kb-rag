# 在 Codex 里用 kb-rag

kb-rag 现在能作为 **Codex 插件**安装（Codex 0.160+ 的 plugin / marketplace 体系）。装完之后
Codex 里会多出 14 个 `kb_*` MCP 工具、三份 skill（`kb-rag`：什么时候查库、引用怎么写；
`kb-fetch-browser`：浏览器取 PDF 的流程与按期刊的实测矩阵；`kb-fetch-manual-curation`：
自动化过不去时的人工矫正协议），以及插件市场卡片（图标 / 品牌色 / 默认提示词）。

同一套引擎，三副皮：**DSH 插件**（本仓库主形态）、**MCP server**（任意 MCP 宿主）、
**Codex 插件**（本文）。三者共用 `kb_engine.py`，不存第二份检索实现。

---

## 0. 零命令行一键（Windows）

给不碰终端的人：解开 zip（或 `git clone`）后**双击 `install-codex.cmd`**，全程不需要 Node、不需要手打命令。

```text
kb-rag-code\
  install-codex.cmd            ← 双击这个
  scripts\install-codex.ps1    ← 安装器本体（六步：解释器 → Codex → 依赖 → 物化 → 冒烟 → 注册安装）
  scripts\mcp_smoke.py         ← 纯标准库 MCP stdio 冒烟客户端
```

双击后的六步（**前置**：宿主 python 的 `mcp` 必须是 1.x —— 2.x 把 `FastMCP` 改名成了
`MCPServer`。脚本会自动识别这种情况，把 `mcp<2` 装进插件自带的 `mcp1\`，不改你的系统环境；代价是
插件多约 60 MB）：

1. **定位 Python**（≥3.9；`py -3` / `python` / `python3` 依次尝试，可用 `-Python` 指定）
2. **定位 Codex CLI**（≥0.160；缺失时可按 `-InstallCodex` 自动 `npm i -g @openai/codex`）
3. **依赖体检**（`mcp` / `fitz` / `numpy` / `faiss` / `sentence_transformers`，缺则按 `requirements.txt` 装）
4. **物化自包含插件**（`.mcp.json` / skills / `mcp\*.py` / `kb_engine.py` 全落进插件目录）
5. **MCP 冒烟**（真起一次 stdio：`initialize → initialized → tools/list`，断言 14 个 `kb_*` 工具）
6. **市场注册 + `codex plugin add` + 校验**

常用参数（都可直接接在 `.cmd` 后面）：

| 参数 | 作用 |
|---|---|
| `-DryRun` | 全流程只打印计划，不落任何文件、不调 codex |
| `-Doctor` | 只读体检：解释器 / 依赖 / 引擎 / 宿主 / 插件状态 |
| `-Force` | 备份 `~/.codex/config.toml` → 卸插件/市场 → 重装（改过 `agents\codex\**` 模板后必须带） |
| `-Uninstall` | 卸插件 + 卸市场 + 删物化目录，**不动**知识库 |
| `-Python <exe>` | 指定解释器（系统 Python 的 numpy/scipy 打架时用） |
| `-KbRoot <dir>` | 显式知识库目录；未传时按 1.7.2 共享 `config.json` 解析，首次真实安装可写推荐默认。`scripts/install-codex.ps1` 与 `npx dsh-kb-rag install --agent codex` 一致 |
| `-Unattended` | 不提问 + 可选步骤失败/超时跳过并记录（`install-summary.json`）；CORE 重试后 exit 1；**模型 MUST 不跳** |
| `-Venv` / `-VenvDir <dir>` | 建独立 venv 再装依赖（默认 `<DSH_HOME>\kb-rag\venv`；已有旧 `%LOCALAPPDATA%\kb-rag\python` 则复用） |
| `-SkipPip` / `-SkipSmoke` | 跳过依赖安装 / 跳过冒烟（排障用） |
| `-Format <mode>` / `-Mirror` / `-HfEndpoint <url>` | 注入 `KB_MCP_FORMAT` / 用 pip 镜像 / 指定 `HF_ENDPOINT` |

回滚：

```powershell
install-codex.cmd -Uninstall
```

等价于 `npx dsh-kb-rag install --agent codex --uninstall`：卸插件、卸市场、删物化目录，知识库与模型缓存原样保留。

> 这条路径与 `npx` 那条**跑的是同一套物化与冒烟逻辑**，区别只是入口：`.cmd` 走 PowerShell，不依赖 Node。
> npm 包里也带这三个文件（`install-codex.cmd` + `scripts/install-codex.ps1` + `scripts/mcp_smoke.py`），
> 所以 `npm pack` 出来解压即可用。

---

## 1. 一条命令

```bash
# 全自动：Python 依赖 → MCP 冒烟 → 插件物化 → 市场注册 → 插件安装 → 校验
npx dsh-kb-rag install --agent codex
```

等价于：

```bash
node agents/install.mjs --agent codex
```

装完会打印三段验证结果（市场、插件、MCP server）与下一步提示。**重复执行安全**：
已经装过就只做校验，不会重复登记市场。

前置条件：Python 3.9+、Node 18+、`codex` CLI（`codex --version` 能跑）。缺什么它会直接告诉你
可执行的修复命令（例如 `npm i -g @openai/codex`、`pip install -r mcp-server/requirements.txt`）。

### 常用变体

```bash
npx dsh-kb-rag install --agent codex --dry-run     # 只看计划，不改任何文件、不调 codex
npx dsh-kb-rag install --agent codex --doctor      # 体检：python / 依赖 / 引擎 / 宿主 / 插件状态
npx dsh-kb-rag install --agent codex --json        # CI 用：整段 JSON 结果
npx dsh-kb-rag install --agent codex --uninstall   # 卸插件（不删知识库）
npx dsh-kb-rag --list                              # 看当前支持哪些 agent
```

指定解释器 / 知识库目录：

```bash
npx dsh-kb-rag install --agent codex --python "C:/python312/python.exe" --kb-root "D:/kb"
```

不传 `--kb-root` 时优先 `KB_RAG_ROOT`；否则按共享 `%LOCALAPPDATA%\kb-rag\config.json`（POSIX `${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`）的 `kb_root` / `data_root/kb` 解析，首次真实安装时可写入推荐默认。旧脚本 `scripts/install-codex.ps1` 的 `-KbRoot` 也走同一解析（dry-run/doctor 只读，不写配置）。

---

## 2. 装完长什么样

物化目录（安装器生成，可随时重建）：

| 平台 | 路径 |
|---|---|
| Windows | `%LOCALAPPDATA%\kb-rag\agents\codex\marketplace` |
| macOS / Linux | `~/.local/share/kb-rag/agents/codex/marketplace` |

```
marketplace/
├── .agents/plugins/marketplace.json          # 市场：dsh-kb-rag
└── plugins/kb-rag/                            # 插件本体（自包含）
    ├── .codex-plugin/plugin.json              # 名称/版本/interface（图标、品牌色、默认提示词）
    ├── .mcp.json                              # 只含一个 mcpServers 项，相对路径启动
    ├── skills/kb-rag/SKILL.md                 # 模型侧唯一提示来源
    ├── skills/kb-fetch-browser/SKILL.md       # 浏览器取 PDF：流程 + 按期刊系列的实测矩阵
    ├── skills/kb-fetch-manual-curation/SKILL.md  # 自动化过不去时的人工矫正协议
    ├── assets/                                # 图标
    ├── mcp/{server.py,engine_client.py,availability.py,render_terminal.py}
    └── kb_engine.py                           # 引擎随插件走，不依赖 npm 包是否还在
```

`codex plugin add` 会把这个目录拷到 `~/.codex/plugins/cache/dsh-kb-rag/kb-rag/1.7.2/` 并在
`~/.codex/config.toml` 自动写两条：

```toml
[marketplaces.dsh-kb-rag]
source_type = "local"
source = '<物化目录>'

[plugins."kb-rag@dsh-kb-rag"]
enabled = true
```

**为什么插件要自包含**：`.mcp.json` 的 `cwd: "."` 解析到插件缓存目录，引擎与 server 都在里面，
所以升级插件版本、换缓存路径、甚至卸掉 npm 包，都不会让工具失效。

---

## 3. 验证

```bash
codex plugin list | grep kb-rag      # kb-rag@dsh-kb-rag  installed, enabled  1.7.2
codex mcp list | grep kb-rag         # 能看到 kb-rag，Status=enabled，Env 里有 KB_MCP_FORMAT/KB_RAG_ROOT
npx dsh-kb-rag install --agent codex --doctor
```

想确认 Codex 真读到了插件（不花模型额度）：

```bash
codex debug prompt-input "用 kb-rag 查一下" | grep -c "dsh-kb-rag"   # >0 即插件内容进了模型提示
```

注意 `codex debug prompt-input` **只渲染技能/路径类上下文，不含 MCP 工具清单**（实测 `grep kb_search` 为 0），
所以工具可见性看两条：`codex mcp list` 里 `kb-rag` 是 `enabled`，以及安装器自己的 MCP 冒烟
（它会在物化目录里真起一次 stdio，断言结构集 14 个工具 + 核心工具齐全；缺 Zotero 时实际可用 12 个，
隔离不算失败，`kb_mcp_status` 可查原因）。

正式跑一次：

```bash
codex exec "用 kb_search 查 graphene CVD copper 的成核抑制，按引用格式给出处"
```

第一次检索会下载嵌入/精排模型（`BAAI/bge-small-zh-v1.5`、`BAAI/bge-reranker-base`）；网络受限时
先 `set HF_ENDPOINT=https://hf-mirror.com` 再装。

---

## 4. 界面适配（Codex 侧到底多了什么）

| 面 | Codex 侧 |
|---|---|
| 插件市场卡片 | `.codex-plugin/plugin.json` 的 `interface`：图标 `assets/icon-512.png`、`brandColor #1f5fa8`、分类 `Education & Research`、能力 `Read/Write/Interactive` |
| 输入框默认提示 | `interface.defaultPrompt` 三条中文提示词，用户在 Codex 里能直接点 |
| 模型侧行为 | `skills/kb-rag/SKILL.md`：工具路由（`kb_search` 查事实 / `kb_rag` 综合 / `kb_verify` 核数字）、引用格式 `[标题, 年份](DOI)`、无资料话术、禁止编 DOI |
| 工具输出 | MCP 侧 `format` 参数：`terminal`（框线卡片 + 分数条 + 宽度自适应，默认由插件 env 注入）、`markdown`（纯文本，跨宿主最稳）、`json`（二次渲染用） |
| 富卡片（可选） | 加 `--with-app` 安装时注入 `KB_MCP_APP=1`，注册 `ui://kb-rag/answer.html`（MCP Apps）；不启用就只走终端渲染，不影响任何工具 |

`format` 优先级：**工具参数 > `KB_MCP_FORMAT` > 自动探测**。插件默认写 `terminal`；
如果你用的宿主把工具输出当纯文本贴（比如某些终端管道），把它改成 `markdown`：

```bash
# 直接改物化后的 .mcp.json 里 env.KB_MCP_FORMAT，或装的时候覆盖
KB_MCP_FORMAT=markdown npx dsh-kb-rag install --agent codex
```

Windows 上还有一个渲染细节：Python 的 `sys.stdout.encoding` 常是 cp936，渲染层检测到就直接降级成
ASCII 框线（`+-|`），卡片会变朴素但不乱码。MCP 传输本身是 UTF-8，只是渲染层保守；想要 Unicode
框线就设 `KB_MCP_UNICODE=1`（或 `PYTHONUTF8=1`）再启动宿主。

---

## 5. 排错

| 现象 | 原因 / 处理 |
|---|---|
| 冒烟报 `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` | 宿主 python 的 `mcp` 是 2.x（`FastMCP` 已改名 `MCPServer`）。重跑安装器：它会检测主版本并把 `mcp<2` 装进插件自带 `mcp1\`；或手工 `pip install 'mcp<2'`。装完 `-Doctor` 会显示「自带 mcp 运行时：已安装」 |
| 改了插件代码、重装后行为没变 | `codex plugin add` 同版本是 no-op，运行跑的是 `~\.codex\plugins\cache\...` 的副本。安装器会比对缓存里的 `mcp/server.py` 与 `mcp1` 并自动重登记；手工兜底是 `install-codex.cmd -Force` |
| 依赖明明装了却报「缺失（ ）」 | 老版本的探针把 JSON 打在 stdout，被第三方库的 import 警告污染。已修为走临时文件；遇到就更新脚本 |
| `codex: command not found` | 先装 Codex：`npm i -g @openai/codex`，再重跑安装 |
| `codex plugin list` 里没有 kb-rag | 市场没登记成功。跑 `--doctor`；或手动 `codex plugin marketplace list` 看 `dsh-kb-rag` 在不在 |
| 插件在，但 `codex mcp list` 没有 `kb-rag` | `.mcp.json` 没被加载：确认插件目录里有 `.mcp.json`，且 `plugin.json` 的 `mcpServers` 指向它 |
| 工具都在，调用报 Python 错 | 解释器选错了（如系统 3.8）。用 `--python` 指定 3.9+ 的解释器重装；`--doctor` 会打印实际使用的解释器 |
| 首次检索卡住很久 | 正在下载模型。设 `HF_ENDPOINT=https://hf-mirror.com` 后重试 |
| 检索全部零命中 | 库是空的或没入库：`kb_stats` 看文档数，`kb_ingest(paths=[...])` 先入库 |
| 想彻底回滚 | `npx dsh-kb-rag install --agent codex --uninstall`，知识库数据不动 |
| 改了 `agents/codex/**` 模板后，装完还是老行为 | 宿主按 `<market>/<plugin>/<version>` 缓存插件，同版本重装命中 `already installed` 不会刷新 → 加 `--force` 重装 |

**一键安装脚本（`install-codex.cmd`）踩过的三个真坑**，改它的人会再遇到：

| 现象 | 原因 | 处理 |
|---|---|---|
| 报「无法将 `PSCustomObject` 类型的值转换为 `SwitchParameter` 类型」 | PowerShell 变量名**大小写不敏感**：局部 `$codex` / `$venv` 与参数 `[string]$Codex` / `[switch]$Venv` 是同一个变量，赋值被类型约束强转 | 局部变量改名（脚本里用 `$codexInfo` / `$venvInfo`） |
| `.mcp.json` 里的解释器路径反斜杠被翻倍（`\` 变 `\\`），MCP 起不来 | PowerShell 的 `-replace` 走**正则**，字面写 `'\\\\'` 表示"四个反斜杠"，不是转义 | 用字符串方法 `.Replace('\','\\')`，不要用 `-replace` |
| `-Force` 卸完就跳过安装，或明明没装却报 `installed` | `codex plugin list` **会把未安装的插件也列一行**（STATUS=`not installed`），只按名字匹配必然误判 | 解析 STATUS 列（`installed` / `not installed`），不要只 grep 插件名 |

排错时需要原始证据：

```bash
npx dsh-kb-rag install --agent codex --doctor --json
codex plugin list --json 2>/dev/null || codex plugin list
```

---

## 6. 卸载

```bash
npx dsh-kb-rag install --agent codex --uninstall
```

做三件事：`codex plugin remove kb-rag@dsh-kb-rag`、`codex plugin marketplace remove dsh-kb-rag`、
删掉物化目录。**不删**知识库与模型缓存（1.7.2 默认在共享数据根；旧环境可能是 `~/.kb-rag` 或工作区 `.kb`，用 `python kb_engine.py root show '{}'` 查实际路径）。

---

## 7. 再加一个 agent 要改什么

见 `agents/README.md`。一句话：**只加目录，不改代码**——
`agents/<id>/{adapter.json, marketplace 清单, plugin 模板, skills}`；安装编排、物化、冒烟、
`--doctor` 全在 `agents/lib/` 里复用。

### 已经做好的第二个：Claude Code（verified）

```bash
npx dsh-kb-rag install --agent claude-code       # 同一条命令，不同 adapter
claude plugin list | head -6                     # kb-rag@dsh-kb-rag  Status: √ enabled
claude mcp list | tail -3                        # plugin:kb-rag:kb-rag ... √ Connected
```

形态差异（都在 `adapter.json` + 模板里，`lib/` 零改动）：

| 维度 | Codex | Claude Code |
|---|---|---|
| 清单 | `.codex-plugin/plugin.json` | `.claude-plugin/plugin.json`（带 `$schema`） |
| 市场 | `.agents/plugins/marketplace.json` | `.claude-plugin/marketplace.json`（`owner` 必填） |
| 安装 | `codex plugin add <p>@<m>` | `claude plugin install <p>@<m> --json` |
| MCP 启动 | `args:["mcp/server.py"]` + `cwd:"."`（解析到插件缓存目录） | `args:["${CLAUDE_PLUGIN_ROOT}/mcp/server.py"]` + `cwd:"${CLAUDE_PLUGIN_ROOT}"`（Claude 不切工作目录，相对路径会 CONNECTION_CLOSED） |
| 界面面 | `interface`（图标/品牌色/默认提示词） | 无插件 UI 元数据，多一个 `/kb` 斜杠命令 |
| 离线校验 | 无 | `claude plugin validate <path> --strict` |

**改过插件模板（任何 `agents/<id>/**`）之后要 `--force` 重装**：两个宿主都按版本号缓存插件
（`cache/<market>/<plugin>/<version>/`），同版本再装会命中 `already installed` 而不会刷新缓存。

各家宿主对照（含纯 MCP 宿主的一行配置）：[docs/AGENTS.md](AGENTS.md)。


---

## 8. 插件市场：本地目录 / 自己的 git 市场

`npx dsh-kb-rag install` 走的是「市场根 = 本机物化目录」，开箱即用。要**从市场装**（团队共享、CI、
离线分发）就先导出市场根：

```bash
node agents/export-marketplace.mjs --agent codex --out ./dist/codex-marketplace
# 产物：.agents/plugins/marketplace.json + plugins/kb-rag/{.codex-plugin,.mcp.json,skills,assets,mcp/*.py,kb_engine.py}
codex plugin marketplace add ./dist/codex-marketplace      # 本地试装
```

推成 git 仓库后就是远程市场：

```bash
git init && git add -A && git commit -m "kb-rag marketplace"
git remote add origin <YOUR_REPO> && git push -u origin main
codex plugin marketplace add <owner>/<repo> --ref main
codex plugin add kb-rag@dsh-kb-rag
```

三条实测出来的坑：

| 现象 | 原因 / 处理 |
|---|---|
| `marketplace root does not contain a supported manifest` | 清单必须在**市场根**：Codex 是 `.agents/plugins/marketplace.json`，Claude 是 `.claude-plugin/marketplace.json`。把仓库根直接当市场不行（我们的清单在 `agents/<id>/marketplace/` 下） |
| `file://` 源被拒 | 只接受 `owner/repo`、http(s)/ssh git URL、本地路径三种 |
| `marketplace 'dsh-kb-rag' is already added from a different source` | 市场名唯一。本机已用 npx 装过就先 `--uninstall`，或给远端市场改名（改 `name` 与插件 selector） |

导出的插件**自带运行时**（`mcp/*.py` + `kb_engine.py`），所以从市场装完即使不装 npm 包也能跑；
`.pyc`、`__pycache__`、安装器私有清单已在导出时清掉。Claude Code 同一条命令换 `--agent claude-code`，
导出结果可先 `claude plugin validate ./dist/claude-marketplace --strict` 自检。
