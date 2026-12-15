# Claude Code 适配器（agents/claude-code/）

把 kb-rag 交付成 **Claude Code 2.0+ 的原生插件**：一个本地市场（`dsh-kb-rag`）+ 一个插件（`kb-rag`）+
一个 `/kb` 斜杠命令。装完在 Claude Code 里直接问，或者在终端敲 `claude plugin list` 看状态。

契约在 [`../README.md`](../README.md)；第一个适配器是 [`../codex/`](../codex/) —— 本目录验证同一套
`adapter.json` schema 能复用到 Claude Code。本文件讲**和 Codex 的差异、装完长什么样、怎么自测、哪里有限制**。

---

## 1. 与 Codex 的差异表

| 维度 | Codex（`agents/codex/`） | Claude Code（本目录） |
|---|---|---|
| 插件清单 | `.codex-plugin/plugin.json` | `.claude-plugin/plugin.json`（带 `$schema`） |
| 市场清单 | `.agents/plugins/marketplace.json` | `.claude-plugin/marketplace.json`（带 `$schema`、`owner`） |
| 市场插件项 | `source:{source:"local",path} `+ `policy{installation,authentication}` + `category` | `source:"./plugins/kb-rag"`（字符串）+ `description` / `license` / `keywords` |
| 界面元数据 | `interface{displayName,brandColor,logo,defaultPrompt,…}` | **没有**：`ui.capabilities` 只声明 `["terminal"]` |
| 版本闸门 | `minVersion 0.160.0` | `minVersion 2.0.0`（本机实测 CLI 2.1.289） |
| 市场注册 | `codex plugin marketplace add <path>` | `claude plugin marketplace add <path> --json` |
| 装插件 | `codex plugin add kb-rag@dsh-kb-rag` | `claude plugin install kb-rag@dsh-kb-rag --json` |
| 卸插件 | `codex plugin remove …` | `claude plugin uninstall kb-rag@dsh-kb-rag --json` |
| 卸载市场 | `codex plugin marketplace remove dsh-kb-rag` | 同形（无 `--json`） |
| MCP 声明 | `plugin.json` 的 `mcpServers: "./.mcp.json"` | 同名字段，同形式（schema 只接受 `./*.json`、内联对象或数组） |
| 提示来源 | `skills/<8 个技能>/SKILL.md`（Codex 手动声明 `skills`） | `skills/*/SKILL.md`（八份；`skills/` 目录**自动发现**） |
| 命令 | 无 | `commands/kb.md` → `/kb <问题>` |
| 离线校验器 | 无（只能靠 `plugin add` 试） | **`claude plugin validate <path>`**，`--strict` 把警告当错误 |

`adapter.json` 的 schema 完全一致，只有 `detect` / `install.*Args` / `ui.capabilities` 的取值不同——
这就是这轮要证明的事：**新增 agent 不需要动 `agents/lib/`**。

## 2. 物化后长什么样

安装器（`agents/lib/materialize.mjs`）重建市场目录，再把插件拷进去并替换占位符：

```
<LOCALAPPDATA>/kb-rag/agents/claude-code/marketplace/     ← Windows；mac/linux 见契约 §1
├── .claude-plugin/marketplace.json                       ← 来自 agents/claude-code/marketplace/
└── plugins/kb-rag/                                       ← 来自 agents/claude-code/plugin/ + 注入的运行时
    ├── .claude-plugin/plugin.json
    ├── .mcp.json                                          ← {{PYTHON}} / {{FORMAT}} / {{KB_ROOT}} 已替换
    ├── skills/kb-rag/SKILL.md                    ← 工具路由与引用格式（手写）
    ├── skills/kb-answer-quality/SKILL.md         ← 答案格式与证据链验收
    ├── skills/kb-depth-router/SKILL.md           ← 逐题选 quick / deep
    ├── skills/kb-download-worker/SKILL.md        ← 下载卸载 + 超时「先答后补」两轮
    ├── skills/kb-fetch-browser/SKILL.md          ← 浏览器取 PDF：流程 + 按期刊系列的实测矩阵
    ├── skills/kb-fetch-manual-curation/SKILL.md  ← 自动化过不去时的人工矫正协议
    ├── skills/kb-library-diagnosis/SKILL.md      ← 库根 / 队列诊断
    ├── skills/kb-metadata-repair/SKILL.md        ← 元数据修复决策树
    ├── commands/kb.md
    ├── assets/{icon-512.png,icon-plugin.svg}
    ├── README.md
    ├── mcp/{server.py,engine_client.py,availability.py,render_terminal.py,render_app.py,requirements.txt}
    └── kb_engine.py                                        ← 仓库根的同一份引擎
```

`claude plugin install` 之后 Claude Code 会把插件放进自己的托管目录并按版本启用；
`.mcp.json` 的 `cwd: "."` 指向插件根，所以 `args` 只有相对路径 `mcp/server.py`。
唯一固化的绝对路径是解释器 `{{PYTHON}}`——Claude Code 拉 MCP 时的 PATH 与用户 shell 不保证一致。

## 3. 本地自测

在仓库根执行。**不需要**、也**不允许**跑 `claude plugin marketplace add` / `install`（真实配置由 Lead 统一验证）。

```bash
cd "<仓库根目录>"        # 例如 ~/src/kb-rag-code

# ① 全部 JSON 合法（注意用 rglob/os.walk：glob 会跳过 .claude-plugin 点目录）
python -c "import json,pathlib;[json.load(open(p,encoding='utf-8')) for p in pathlib.Path('agents/claude-code').rglob('*.json')];print('json ok')"

# ② 插件清单离线校验（含 skills / commands）
claude plugin validate agents/claude-code/plugin
claude plugin validate agents/claude-code/plugin/skills
claude plugin validate agents/claude-code/plugin/commands

# ③ 市场清单离线校验
claude plugin validate agents/claude-code/marketplace

# ④ 严格模式（未知字段 / 缺元数据都会变成错误）
claude plugin validate agents/claude-code/plugin --strict
claude plugin validate agents/claude-code/marketplace --strict
```

临时物化一份再校验（占位符替换 + 注入 `mcp/*.py` 与 `kb_engine.py`），这才是真实安装后的形态：

```bash
TMP="/tmp/cc-market"
rm -rf "$TMP" && mkdir -p "$TMP"
cp -r agents/claude-code/marketplace/.claude-plugin "$TMP/.claude-plugin"
mkdir -p "$TMP/plugins" && cp -r agents/claude-code/plugin "$TMP/plugins/kb-rag"
mkdir -p "$TMP/plugins/kb-rag/mcp"
cp mcp-server/*.py mcp-server/requirements.txt "$TMP/plugins/kb-rag/mcp/"   # server/engine_client/availability/render_terminal/render_app
cp kb_engine.py "$TMP/plugins/kb-rag/"

python - "$TMP" <<'PY'
import json, sys, pathlib
tmp = pathlib.Path(sys.argv[1]); p = tmp / "plugins/kb-rag/.mcp.json"
d = json.loads(p.read_text(encoding="utf-8")); s = d["mcpServers"]["kb-rag"]
s["command"] = sys.executable                                   # 代替 {{PYTHON}}
s["env"] = {"KB_MCP_FORMAT": "terminal", "KB_RAG_ROOT": str(tmp / "kb")}   # 代替 {{FORMAT}}/{{KB_ROOT}}
p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
PY

claude plugin validate "$TMP"                        # 市场
claude plugin validate "$TMP/plugins/kb-rag"         # 插件
claude plugin validate "$TMP/plugins/kb-rag/skills"  # 技能
claude plugin validate "$TMP/plugins/kb-rag/commands" # 命令
```

**本机实测输出**（2026-11-10，Claude Code 2.1.289 / Python 3.12.7）：

```text
# 仓库内
Validating plugin manifest: …\agents\claude-code\plugin\.claude-plugin\plugin.json
√ Validation passed
Validating marketplace manifest: …\agents\claude-code\marketplace\.claude-plugin\marketplace.json
√ Validation passed
Validating components in: …\agents\claude-code\plugin\skills
√ Validation passed
Validating components in: …\agents\claude-code\plugin\commands
√ Validation passed
# 物化后（/tmp/cc-market），严格模式同样通过
Validating marketplace manifest: …\cc-market\.claude-plugin\marketplace.json
√ Validation passed
Validating plugin manifest: …\cc-market\plugins\kb-rag\.claude-plugin\plugin.json
√ Validation passed
```

> 小技巧：`claude plugin validate <插件根>` 只在**有发现**时打印组件（skills/commands）行；
> 全部干净时只打一行 manifest。想确认组件本身，直接校验 `skills` / `commands` 目录
> （输出 `Validating components in: …`）。

MCP 侧从物化目录起 stdio 服务的实测（`mcp.client.stdio`，`cwd` = 插件根，`args` = `mcp/server.py`）：

```text
serverInfo: kb-rag 1.7.0 | protocol: 2025-11-25    ← 2026-11-10 实测（当时插件版本 1.7.0）
tool_count: 13
tools: kb_clear, kb_dedup, kb_fetch, kb_figures, kb_ingest, kb_mcp_status, kb_rag, kb_search, kb_stats,
       kb_status, kb_verify, kb_zotero
format_param: kb_search True / kb_rag True / kb_stats True / kb_mcp_status True
```

> 1.7.0 复测口径（历史输出是早期内部批次实测，不逐字回填）：`serverInfo.version` 随插件版本 = `1.7.0`，
> `tool_count` = **14**（新增 `kb_library`）。工具清单以 `mcp-server/availability.py` 的 `ALL_TOOLS` 为准。

不写 `~/.claude` 的真机试跑（Session 级加载，落不到配置里，由 Lead 决定是否执行）：

```bash
claude --plugin-dir /tmp/cc-market/plugins/kb-rag    # 本次会话加载插件，检查 /kb 与 mcp__kb-rag__* 工具
```

## 4. 已知限制

1. **Claude Code 没有插件 UI 面**：没有 `interface` 元数据、没有品牌色/图标位/默认提示词，
   插件在宿主里就是「技能 + 命令 + MCP 工具」。所以 `ui.capabilities` 只写 `["terminal"]`；
   图标留在 `assets/` 供 README 与将来的分发页用。
2. **`skills` 字段是冗余的**：schema 明确写 `skills` 是「additional skill directory（in addition to those
   in the `skills/` directory, if it exists）」，即 `skills/` 本来就自动发现。保留 `["./skills/"]` 是为了与
   样例 `humanizer` 的字段形态对齐；若实测发现同一技能被注册两次，删掉该字段即可（其余不受影响）。
3. **`format` 已生效，但物化要多拷两个文件**：`server.py` 现在 `import render_terminal`，
   `KB_MCP_APP=1` 时还会 `import render_app`。所以 `mcp/` 必须包含
   `server.py / engine_client.py / availability.py / render_terminal.py / render_app.py / requirements.txt`，
   漏掉 `render_terminal.py` 会 `ModuleNotFoundError` 直接起不来（本机踩过）。插件已用
   `KB_MCP_FORMAT=terminal` 注入默认值，`format` 参数出现后本目录无需改动。
4. **`serverInfo.version` 已对齐**：渲染/服务侧已把它设成插件版本（1.7.0 起是 `1.7.0`；
   更早实测是 MCP SDK 的 `1.29.1`）。若哪天又不一致，问题在 `mcp-server/server.py` 的 `FastMCP(...)` 构造，不在本目录。
5. **`allowed-tools` 用的是全名**：Claude Code 里 MCP 工具叫 `mcp__<server>__<tool>`，所以 `/kb` 命令写的是
   `mcp__kb-rag__kb_search` 等；改了 `.mcp.json` 的 serverName 就必须同步改 `commands/kb.md`。
6. **解释器是唯一的绝对路径**：`{{PYTHON}}` 装完即固化，换 python 环境要重装（`--uninstall` 再装）。
7. **mcp-server 侧的功能隔离会改变工具数量**：缺 PyMuPDF → 没有 `kb_ingest`/`kb_zotero`；缺 Zotero →
   没有 `kb_zotero`；`KB_RAG_OFFLINE=1` → 没有 `kb_fetch`。少工具时先 `kb_mcp_status`。
8. **`--json` 的覆盖范围**：`plugin marketplace add|list|remove`、`plugin install`、`plugin uninstall`、
   `plugin list` **全都支持 `--json`**（本机 `--help` 实测）。`adapter.json` 里 `verifyArgs` 与
   `marketplaceRemoveArgs` 按契约没带 `--json`（`plugin list` / `marketplace remove` 的人类输出也稳定），
   安装器想统一走机读可以自己补上——要不要改契约由 Lead 定。`marketplace add` 还支持
   `--scope user|project|local`（默认 `user`）。
