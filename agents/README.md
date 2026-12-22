# kb-rag 多 agent 适配层（agents/）

把 kb-rag 的同一套能力（引擎 + MCP 工具 + 答案/引文格式）交付到 **DSH 之外的 agent**：
当前有 Codex 与 Claude Code 两个适配器，其它 MCP 宿主用通用配置。三件事一次解决：

1. **插件打包**：每个 agent 一个「宿主原生」插件包（Codex 用 `.codex-plugin/plugin.json` +
   `.mcp.json` + `skills/` + marketplace），不再让用户手改配置文件。
2. **降低安装难度**：一条命令完成 Python 依赖 → MCP 冒烟 → 插件落地 → 市场注册 → 插件启用 → 校验。
3. **界面适配**：插件 `interface` 元数据（图标/品牌色/默认提示词）+ MCP 侧的终端渲染层
   （`format=terminal` 带 ANSI/框线，宽度自适应；不支持富渲染的宿主自动降级为纯 Markdown）。

> 设计原则：**引擎只有一份，适配层只做“形态转换”**。`kb_engine.py` 与 `mcp-server/` 是唯一实现，
> `agents/` 里不复制任何检索逻辑，只放声明、模板、图标和安装编排。

---

## 1. 目录布局

```
agents/
├── README.md                  # 本文件：适配层契约（改代码前先读）
├── registry.json              # 适配器清单与状态（codex / claude-code = verified）
├── install.mjs                # 唯一入口：node agents/install.mjs --agent codex [...]
├── export-marketplace.mjs     # 导出一个「可直接发布」的插件市场根（git 仓库 → 远程市场安装）
├── print-mcp-config.mjs       # 给「只有 MCP、没有插件体系」的宿主生成可粘贴配置（绝对路径）
├── lib/                       # 安装编排（与具体 agent 无关）
│   ├── adapter.mjs            # 读 adapter.json、计划生成（plan）、执行（apply）、回滚
│   ├── files.mjs              # strategy:"files" 执行器（copy-runtime / copy-dir / json-merge + verify + remove）
│   ├── detect.mjs             # python / node / 宿主 CLI 探测与版本闸门
│   ├── materialize.mjs        # 由模板生成插件目录（占位符替换、图标拷贝）
│   ├── hostcli.mjs            # 调宿主命令（codex ...），统一 JSON/退出码解析
│   ├── mcpsmoke.mjs           # 起 python stdio，MCP initialize + tools/list 断言
│   └── ui.mjs                 # 终端输出（--json 时静默，人类模式带步骤符号）
├── codex/                     # ← 首个适配器（本机 0.160.1 实测）
│   ├── adapter.json           # 声明式适配器定义
│   ├── marketplace/
│   │   └── .agents/plugins/marketplace.json
│   └── plugin/                # 插件源（安装时物化成带绝对路径的副本）
│       ├── .codex-plugin/plugin.json
│       ├── .mcp.json          # 含 {{PYTHON}} / {{FORMAT}} / {{KB_ROOT}} 占位符
│       ├── skills/{kb-rag,kb-answer-quality,kb-depth-router,kb-download-worker,
│       │          kb-fetch-browser,kb-fetch-manual-curation,kb-library-diagnosis,
│       │          kb-metadata-repair}/SKILL.md          # 8 份（kb-rag 手写，其余 7 份由 docs/skills/ 物化）
│       ├── assets/{icon-512.png,icon-plugin.svg,favicon.ico}
│       └── README.md
└── claude-code/              # 第二个适配器（verified：Claude Code 2.1.289 真机）
    ├── adapter.json           # 同 schema，只有 CLI 子命令/界面面不同
    ├── marketplace/.claude-plugin/marketplace.json
    └── plugin/                # .claude-plugin/plugin.json + .mcp.json + 同样的 8 份 skills/ + commands/kb.md
```

当前两个适配器都走 `strategy: "host-cli"`（宿主自己有 marketplace/plugin 子命令）；`strategy: "files"`
保留为后续无插件 CLI 宿主的扩展点——**同一套 `install.mjs`，两种执行策略**，都不需要为某个宿主写分支。

物化目录（安装时生成，不随仓库分发）：

| 平台 | 路径 |
|---|---|
| Windows | `%LOCALAPPDATA%\kb-rag\agents\<agent>\marketplace` |
| macOS/Linux | `~/.local/share/kb-rag/agents/<agent>/marketplace` |

生成目录每次安装整体重建（先写 `.tmp-<pid>` 再原子替换），所以模板里可以放心写占位符。
物化时会额外注入运行时（**不进仓库、不手写**；`mcp-server/*.py` **全量拷贝**，不做文件名白名单——
新增 `render_*.py` 时白名单会静默漏文件并让服务起不来）：

```
<marketplace>/plugins/kb-rag/
├── .codex-plugin/plugin.json        # 来自 agents/codex/plugin/
├── .mcp.json                        # 来自 agents/codex/plugin/，占位符已替换
├── skills/kb-rag/SKILL.md                    # 宿主专属：工具路由 + 引用格式（唯一提示来源）
├── skills/kb-answer-quality/SKILL.md         # 答案格式与证据链验收
├── skills/kb-depth-router/SKILL.md           # 逐题选 quick / deep
├── skills/kb-download-worker/SKILL.md        # 下载卸载 + 超时「先答后补」两轮
├── skills/kb-fetch-browser/SKILL.md          # 浏览器取 PDF 的流程 + 按期刊系列的实测矩阵
├── skills/kb-fetch-manual-curation/SKILL.md  # 自动化过不去时的人工矫正协议
├── skills/kb-library-diagnosis/SKILL.md      # 库根 / 队列诊断
├── skills/kb-metadata-repair/SKILL.md        # 元数据修复决策树
├── assets/*.png|svg
├── mcp/*.py + requirements.txt      # mcp-server/ 下全部文件（server/engine_client/availability/render_*）
└── kb_engine.py                     # 来自仓库根（单一实现，随插件走）
```

Claude Code 的物化形态与 Codex 完全同构，只把 `.codex-plugin/` 换成 `.claude-plugin/`、
市场清单换成 `.claude-plugin/marketplace.json`——`agents/lib/` 不需要任何宿主分支。

---

## 2. adapter.json 契约

```jsonc
{
  "id": "codex",                          // 目录名一致
  "displayName": "Codex",
  "status": "verified",                   // verified | experimental | planned
  "version": 1,                           // 适配器自身版本，产物里带上便于排查
  "detect": {
    "commands": ["codex"],                // PATH 里的可执行名（win 会自动试 .cmd/.exe）
    "versionArgs": ["--version"],
    "minVersion": "0.160.0",              // 语义化比较，低于此版本给“请先升级”而不是神秘失败
    "features": ["plugin", "mcp"]         // 用 `<cmd> <feature> --help` 探测是否支持
  },
  "install": {
    "marketplace": {                      // 市场注册
      "source": "{{MARKETPLACE_DIR}}",    // 物化后的本地目录
      "name": "dsh-kb-rag",
      "addArgs": ["plugin", "marketplace", "add", "{{source}}"],
      "listArgs": ["plugin", "marketplace", "list"]
    },
    "plugin": {
      "selector": "kb-rag@dsh-kb-rag",
      "addArgs": ["plugin", "add", "{{selector}}"],
      "verifyArgs": ["plugin", "list"]
    },
    "mcp": {
      "serverName": "kb-rag",
      "verifyArgs": ["mcp", "list"]
    },
    "uninstallArgs": ["plugin", "remove", "kb-rag@dsh-kb-rag"],
    "marketplaceRemoveArgs": ["plugin", "marketplace", "remove", "dsh-kb-rag"]
  },
  "ui": {
    "capabilities": ["terminal", "mcp-app"],   // 该宿主支持的界面面
    "format": "terminal",                       // 注入给 MCP 的默认 KB_MCP_FORMAT
    "width": 100,
    "color": true
  },
  "env": {                                      // 写进 .mcp.json 的 env（可被 CLI 覆盖）
    "KB_MCP_FORMAT": "{{FORMAT}}",
    "KB_RAG_ROOT": "{{KB_ROOT}}"
  }
}
```

规则：
- 适配器**只声明**命令与占位符，不做分支判断；分支逻辑只允许出现在 `lib/`。
- 所有宿主命令都要能 `--json` 或有稳定文本可解析；解析失败时给原始输出，不吞错。
- 新增 agent = 新建目录 + `adapter.json` + 插件模板，`lib/` 不动。

### 2.1 扩展点：`strategy: "files"`（后续无插件 CLI 的宿主）

Codex / Claude Code 用 `host-cli`（`plugin marketplace add` + `plugin add/install`）。`files` 给后续只能在
文件系统落地的无插件 CLI 宿主用，走同一份 `install.mjs` 的第二种策略——仍然只声明，不写宿主分支：

```jsonc
"install": {
  "strategy": "files",
  "files": [
    { "kind": "copy-runtime", "to": "~/.<host>/kb-rag-mcp" },
    { "kind": "json-merge", "target": "~/.<host>/mcp.json", "path": "mcpServers",
      "value": { "kb-rag": { "command": "{{PYTHON}}", "args": ["{{RUNTIME_SERVER_PY}}"],
                "env": { "KB_MCP_FORMAT": "{{FORMAT}}", "KB_RAG_ROOT": "{{KB_ROOT}}" } } } },
    { "kind": "copy-dir", "from": "plugin/skills/kb-rag", "to": "~/.<host>/skills/kb-rag" }
  ],
  "verify": [
    { "kind": "json-has", "target": "~/.<host>/mcp.json", "path": "mcpServers.kb-rag.command" },
    { "kind": "file-exists", "target": "~/.<host>/skills/kb-rag/SKILL.md" },
    { "kind": "mcp-handshake", "target": "~/.<host>/mcp.json", "path": "mcpServers.kb-rag" }
  ],
  "uninstall": [
    { "kind": "json-remove", "target": "~/.<host>/mcp.json", "path": "mcpServers.kb-rag" },
    { "kind": "remove-dir", "target": "~/.<host>/skills/kb-rag" },
    { "kind": "remove-dir", "target": "~/.<host>/kb-rag-mcp" }
  ]
}
```

| 动作 / 校验 | 语义 |
|---|---|
| `copy-runtime` | 把 `mcp-server/*.py`（全量）+ `requirements.txt` 拷到 `<to>/mcp/`，`kb_engine.py` 拷到 `<to>/`；自包含，不依赖 npm 包是否还在 |
| `json-merge` | 在 `path`（点号路径）处**深合并**，只动自己那一项；写前备份 `.bak-kbrag` |
| `json-remove` | 只删 `path` 指的那一项，保留文件与其它键 |
| `copy-dir` | 整体覆盖拷贝（`.tmp-*` → 原子替换），文本做占位符替换 |
| `json-has` / `file-exists` | 校验（`--doctor` 逐项报告） |
| `mcp-handshake` | 从配置里读出 server，真起 stdio 断言工具数（复用 `mcpsmoke`） |
| `remove-dir` | 卸载时删目录；不碰宿主目录本身 |

占位符：`{{PYTHON}}` / `{{SERVER_PY}}`（仓库或包里的 server.py）/ `{{RUNTIME_SERVER_PY}}`
（`copy-runtime` 目标下的 `mcp/server.py`）/ `{{KB_ROOT}}` / `{{FORMAT}}` / `{{HOME}}`。
路径支持 `~` 与 `{{HOME}}` 展开；`--dry-run` 零写入并列出全部动作。

---

## 3. Codex 产物契约

`.codex-plugin/plugin.json` 必填/建议字段（与 `openai-bundled` 里的真实插件对齐）：

| 字段 | 值 |
|---|---|
| `name` / `version` / `description` | `kb-rag` / 与 `npm-package/package.json` 同版本 / 一句话（含 “Aliases: @kb-rag, kb, 知识库”） |
| `skills` | `./skills/` |
| `interface.displayName` | `kb-rag` |
| `interface.category` | `Education & Research` |
| `interface.capabilities` | `["Read", "Write", "Interactive"]` |
| `interface.brandColor` | `#1f5fa8`（答案页 blue 预设的 accent） |
| `interface.composerIcon` / `logo` | `./assets/icon-512.png` |
| `interface.defaultPrompt` | 1–3 条真实可用的中文提示词 |
| `interface.websiteURL` / `repository` | `https://github.com/Breeze136/dsh-kb-rag` |

`.mcp.json`（物化时只替换 `{{PYTHON}}` 等少量占位符）：

```jsonc
{
  "mcpServers": {
    "kb-rag": {
      "command": "{{PYTHON}}",
      "args": ["mcp/server.py"],
      "cwd": ".",
      "env": { "KB_MCP_FORMAT": "{{FORMAT}}", "KB_RAG_ROOT": "{{KB_ROOT}}" },
      "startup_timeout_sec": 30,
      "tool_timeout_sec": 3600
    }
  }
}
```

**为什么是自包含包 + 相对路径**：本机 Codex 0.160.1 实测（探针插件）——
`codex plugin add` 会把插件整目录拷到 `~/.codex/plugins/cache/<market>/<plugin>/<version>/`，
`.mcp.json` 的 `cwd: "."` 解析到**该缓存目录**，并且自动在 `~/.codex/config.toml` 写
`[marketplaces.<name>]` + `[plugins."<id>"]`。所以：

- 插件目录必须自带运行时：`mcp/{server.py,engine_client.py,availability.py,render_terminal.py}` +
  根目录 `kb_engine.py`（`engine_client.ENGINE` 就是 `server.py` 的上一级目录找 `kb_engine.py`）。
  这样插件不依赖用户是否还装着 npm 包，也不会因路径漂移炸掉。
- 唯一需要绝对路径的是**解释器**（`{{PYTHON}}`，安装时探测到的 python 绝对路径），
  因为 Codex 拉 MCP 时的 PATH 不保证与用户 shell 一致。
- 不许在 `.mcp.json` 里写服务器绝对路径——升级插件版本会换缓存目录。

`skills/kb-rag/SKILL.md`：前端路由说明（什么时候用 `kb_search` vs `kb_rag`、`kb_verify` 前置、
证据引用格式 `[标题, 年份](DOI)`、无资料时如何回答、禁止编造 DOI），以及
「宿主不支持富渲染时用 `format=terminal`」的提示。**该文件是 Codex 侧唯一的提示来源**，
不复制 DSH 的 `lib/guidance.js` 全文。

另两份 skill 不涉及工具路由：`skills/kb-fetch-browser/SKILL.md` 是浏览器取 PDF 的流程与按期刊系列的
实测矩阵（同时是 `tools/doi_pdf_browser.mjs` 的**唯一说明源**），`skills/kb-fetch-manual-curation/SKILL.md`
是自动化过不去时的人工矫正协议（该跳过还是该问人、怎么把答复固化成 `HOST_RECIPES`）。
以上加 `kb-rag` 共 **8 份**都随适配器物化（`docs/skills/` 是真源，`node tools/sync-skills.mjs` 生成 2 个宿主副本），
Codex / Claude Code 拷整个 `plugin/` 目录。

---

## 4. 渲染契约（界面适配的协议面）

`mcp-server/server.py` 的展示类工具（`kb_search` / `kb_rag` / `kb_stats` / `kb_mcp_status`）新增
`format` 参数，取值：

| 值 | 行为 |
|---|---|
| `auto`（默认） | 非 TTY → `markdown`；TTY 且支持 ANSI → `terminal` |
| `markdown` | 现状行为，逐字不变（回归基线） |
| `terminal` | 宽度自适应（`KB_MCP_WIDTH`，默认 100）的框线卡片：标题行 + 命中/证据条目 + 分数条 + 引用脚注；无 ANSI 时自动降级为纯文本 |
| `json` | 结构化结果（便于别的宿主/脚本再渲染） |

环境变量：`KB_MCP_FORMAT`、`KB_MCP_WIDTH`、`KB_MCP_COLOR=0|1`、`KB_MCP_UNICODE=1`（强制 Unicode 框线，
Windows 控制台编码是 cp936 时默认降级 ASCII——MCP 传输本身是 UTF-8，只有渲染层受影响）。
**硬约束**：`format=markdown` 下 `kb_search` / `kb_rag` / `kb_stats` 的输出必须与 1.7.0 逐字一致
（现有 `tests/` 基线不许动；测试用 `engine_client.render_*` 原函数当 oracle 比对）。
唯一例外是 `kb_mcp_status`：它是诊断面，`format=markdown` 会多出 2–3 行 `mcp-app` 能力缺口
（如实报告未启用），其余逐字节不变。

可选 `mcp-app`：`KB_MCP_APP=1` 时把 `kb_rag` 的答案卡片注册成 `ui://kb-rag/answer.html`
资源并在工具 `_meta` 里带 `resourceUri`；宿主不支持时静默不注册（不能因缺宿主能力而失败）。

---

## 5. 安装器 CLI 契约

```bash
# 一键装（默认做全部：依赖 → 冒烟 → 物化 → 注册市场 → 装插件 → 校验）
npx dsh-kb-rag install --agent codex

# 常用组合
node agents/install.mjs --agent codex --dry-run           # 只打印计划，不改任何文件
node agents/install.mjs --agent codex --json              # 机器可读结果（CI 用）
node agents/install.mjs --agent codex --doctor            # 体检：python / 依赖 / 引擎 / 宿主 / 插件状态
node agents/install.mjs --agent codex --uninstall         # 撤销插件与市场（不动知识库）
node agents/install.mjs --list                            # 列出 registry.json 里全部适配器
```

| 选项 | 语义 |
|---|---|
| `--agent <id>` | 目标适配器（默认 `codex`） |
| `--python <path>` | 指定解释器（默认探测 `python`/`python3`/`py -3`） |
| `--kb-root <path>` | 知识库目录（默认优先 `KB_RAG_ROOT`，否则按共享 `config.json` 的 `kb_root` / `data_root/kb` 解析；首次真实安装可写推荐默认，旧 `~/.kb-rag` 仅显式指定） |
| `--skip-pip` | 跳过依赖安装（依赖已就绪时） |
| `--with-app` | 启用 MCP App 卡片（注入 `KB_MCP_APP=1`）；默认不启用——宿主渲染面未经真机验证时不默认开 |
| `--force` | 强制重装：`host-cli` 先卸市场/插件再装；`files` 强制重写全部动作并重跑握手。**改过 `agents/<agent>/**` 模板后必须用它**——宿主按版本号缓存插件、files 策略也会命中 `already installed` 而不刷新 |
| `--dry-run` / `--json` / `--yes` | 计划预览 / 机读输出 / 免交互 |
| `--uninstall` / `--doctor` / `--list` | 见上 |

退出码：`0` 成功；`1` 用户环境不满足（缺 python/依赖/宿主）；`2` 参数错误；`3` 宿主命令失败
（原样转发宿主 stderr）。所有写操作幂等：重复安装不产生重复市场/插件项。

### 5.1 插件市场分发（导出可发布的市场根）

本地安装走的是「市场根 = 物化目录」，宿主只认**市场根目录**里的清单：

| 宿主 | 清单位置（相对市场根） |
|---|---|
| Codex | `.agents/plugins/marketplace.json` |
| Claude Code | `.claude-plugin/marketplace.json` |

实测（Codex 0.160.1）：`codex plugin marketplace add /tmp`（无清单的目录）会直接报
`marketplace root does not contain a supported manifest`；`file://` 也不被接受（只认 `owner/repo`、
http(s)/ssh git URL、或本地路径）。**`--sparse` 只缩小 checkout 范围，不改变「市场根 = 仓库根」**。

所以把仓库本身当市场是行不通的（我们的清单在 `agents/<id>/marketplace/` 下，且插件模板**故意不带运行时**）。
用导出脚本生成一个自包含市场根：

```bash
node agents/export-marketplace.mjs --agent codex --out ./dist/codex-marketplace
node agents/export-marketplace.mjs --agent claude-code --out ./dist/claude-marketplace

# 产物是一个完整市场根：.agents/plugins/marketplace.json + plugins/kb-rag/{mcp/*.py,kb_engine.py,...}
codex plugin marketplace add ./dist/codex-marketplace      # 本地试装
git init && git add -A && git commit -m "kb-rag marketplace" && git push
codex plugin marketplace add <owner>/<repo> --ref main      # 远程安装
```

三条硬约束：
1. **市场名唯一**：导出产物沿用 `dsh-kb-rag`；本机已经用 npx 装过时，再 add 同一名字会报
   `marketplace 'dsh-kb-rag' is already added from a different source` —— 先 `--uninstall`，或给远端市场改名。
2. **插件必须自包含**：导出走的就是 `materialize`，所以 `mcp/*.py` 与 `kb_engine.py` 都在包里；
   否则 `codex plugin add` 拷过去的目录缺运行时，工具会被 availability 隔离掉。
3. **浏览器/CI 生成**：`.pyc`、`__pycache__`、安装器私有清单（`.kb-rag-install.json`）已在导出时清掉；
   体积约 600 KB（引擎 480 KB + 渲染/服务 100 KB + 图标）。

`npm publish` 走的是另一条路线（`prepack` 把 `agents/`+`mcp-server/` 同步进包，DSH 插件市场读 npm 包的
`dsh.bundle`），两者互不依赖。

### 5.2 纯 MCP 宿主（没有插件体系）

Cherry Studio / ChatWise / LM Studio / Jan / Windsurf / Trae / Qoder / Cline 这类宿主只有一份
`mcpServers` JSON（或 GUI 里粘贴），没有"装插件"这个概念——给它们造 adapter 不如直接给配置：

```bash
node agents/print-mcp-config.mjs                      # 打印可直接粘贴的 JSON（markdown 渲染）
node agents/print-mcp-config.mjs --format terminal    # TUI 类宿主
node agents/print-mcp-config.mjs --write ~/.<host>/mcp.json   # 合并写入（保留已有 server）
```

要点（为什么不是相对路径）：这些宿主按**自己的** cwd 起进程，所以脚本一律输出绝对路径
（解释器 / `mcp-server/server.py` / `KB_RAG_ROOT`）。实测从任意 cwd 起这份配置：
`serverInfo kb-rag 1.7.2`（版本串跟插件版本走，即当前发布版本 1.7.2）、14 工具、`kb_search` 正常出卡片。
`--agent <id>` 只是借用某个适配器的默认 `ui.format`，纯 MCP 宿主不需要它。

---

## 6. registry.json

```jsonc
{
  "version": 1,
  "adapters": [
    { "id": "codex", "displayName": "Codex", "status": "verified", "dir": "codex",
      "verifiedWith": "codex-cli 0.160.1", "since": "1.7.0" },
    { "id": "claude-code", "displayName": "Claude Code", "status": "verified", "dir": "claude-code",
      "verifiedWith": "Claude Code 2.1.289", "since": "1.7.0" }
  ]
}
```

上例是节选：以 `agents/registry.json` 为准（status 只有 verified / experimental / planned 三种；
`since` 记首次发布的批次，历史值不回填）。

---

## 7. 验收标准（改完必须真跑）

```bash
node agents/install.mjs --list
node agents/install.mjs --agent codex --dry-run                 # 计划完整、无占位符残留
node agents/install.mjs --agent codex --yes                     # 真装
codex plugin list | grep kb-rag                                 # installed, enabled
codex mcp list | grep kb-rag                                    # enabled
node agents/install.mjs --agent codex --doctor                  # 全绿
node agents/install.mjs --agent claude-code --yes --force        # 第二个宿主，改过模板要用 --force
claude plugin list | head -6                                    # Status: √ enabled
claude mcp list | tail -3                                       # plugin:kb-rag:kb-rag … √ Connected
python tests/run.py --only mcp                                  # 现有 MCP 套件不回归
python tests/run.py --only render                               # 渲染层套件
python tests/run.py --only static                               # 文档/注入契约
```

`format=terminal` 的验收：同一 query 在 `markdown` 与 `terminal` 下都产出相同事实集合，
`terminal` 额外有框线与分数条，且宽度不超过 `KB_MCP_WIDTH`。

---

## 8. 并行写作用域（多人同时改时遵守）

| 作用域 | 归属 |
|---|---|
| `agents/codex/**` | 打包（Codex） |
| `agents/claude-code/**` | 打包（Claude Code） |
| `agents/lib/**`、`agents/install.mjs`、`npm-package/package.json`、`npm-package/scripts/sync-agents.mjs` | 安装 |
| `mcp-server/**`、`tests/suites/**` | 渲染 |
| `agents/README.md`、`agents/registry.json`、`docs/**`、集成与最终验收 | Lead |

跨作用域改动先在群里说一声；公共契约只由 Lead 修改（本文件即契约）。
