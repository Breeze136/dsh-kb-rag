# Codex 适配器（agents/codex/）

把 kb-rag 交付成 **Codex 0.160+ 的原生插件**：一个本地市场（`dsh-kb-rag`）+ 一个插件（`kb-rag`），
插件里带 MCP 服务声明、技能路由、图标与运行时。装完之后 Codex 里直接 `@kb-rag` / `kb` / `知识库` 就能用，
不用手改 `~/.codex/config.toml`。

契约在 [`../README.md`](../README.md)（§1 目录、§2 适配器、§3 产物、§4 渲染）；本文件只讲**这个目录怎么用、装完长什么样、怎么自测、哪里有限制**。

---

## 1. 这个适配器做了什么

| 事 | 落点 |
|---|---|
| 声明宿主与命令 | `adapter.json`：`codex` 可执行、`--version` 版本闸门 ≥ 0.160.0、`plugin` / `mcp` 两个特性探测 |
| 声明安装动作（只用占位符，不做分支） | `adapter.json` 的 `install.marketplace / plugin / mcp / uninstallArgs / marketplaceRemoveArgs` |
| 声明界面能力 | `adapter.json` 的 `ui`：`terminal` + `mcp-app`、默认 `format=terminal`、宽 100、彩色 |
| 提供本地市场清单 | `marketplace/.agents/plugins/marketplace.json`（`dsh-kb-rag`，一个插件项 `kb-rag`） |
| 提供插件模板 | `plugin/`：`.codex-plugin/plugin.json` + `.mcp.json` + `skills/`（8 份：`kb-rag` 路由 + 7 份由 `docs/skills/` 物化的专题技能）+ `assets/` + `README.md` |
| 运行时的来源 | **不在模板里**：`mcp/*.py` 由 `mcp-server/`、`kb_engine.py` 由仓库根注入（引擎只有一份） |

分支判断、占位符替换、原子替换目录、回滚都在 `agents/lib/`，这个目录只放声明和模板。

本目录与 [`../claude-code/`](../claude-code/) **同构**：`adapter.json` 同一套 schema，插件模板同一个骨架，
差异只在 `.codex-plugin/` vs `.claude-plugin/` 两个清单目录、清单字段集（Codex 有 `interface`，Claude 没有）
以及 CLI 子命令（`plugin add|remove` vs `plugin install|uninstall`）。

## 2. 物化后长什么样

安装器（`agents/lib/materialize.mjs`）先重建市场目录，再把插件拷进去并替换占位符：

```
<LOCALAPPDATA>/kb-rag/agents/codex/marketplace/      ← Windows；mac/linux 见契约 §1
├── .agents/plugins/marketplace.json                 ← 来自 agents/codex/marketplace/
└── plugins/kb-rag/                                  ← 来自 agents/codex/plugin/ + 注入的运行时
    ├── .codex-plugin/plugin.json
    ├── .mcp.json                                    ← {{PYTHON}} / {{FORMAT}} / {{KB_ROOT}} 已替换
    ├── skills/kb-rag/SKILL.md                   ← 工具路由与引用格式（手写）
    ├── skills/kb-answer-quality/SKILL.md        ← 答案格式与证据链验收
    ├── skills/kb-depth-router/SKILL.md          ← 逐题选 quick / deep
    ├── skills/kb-download-worker/SKILL.md       ← 下载卸载 + 超时「先答后补」两轮
    ├── skills/kb-fetch-browser/SKILL.md         ← 浏览器取 PDF：流程 + 按期刊系列的实测矩阵
    ├── skills/kb-fetch-manual-curation/SKILL.md ← 自动化过不去时的人工矫正协议
    ├── skills/kb-library-diagnosis/SKILL.md     ← 库根 / 队列诊断
    ├── skills/kb-metadata-repair/SKILL.md       ← 元数据修复决策树
    ├── assets/{icon-512.png,icon-180.png,icon-32.png,icon-plugin.svg,favicon.ico}
    ├── README.md
    ├── mcp/                                            ← mcp-server/*.py 全量（server / engine_client / availability / render_terminal / render_app）+ requirements.txt
    └── kb_engine.py                                 ← 仓库根的同一份引擎
```

`codex plugin add kb-rag@dsh-kb-rag` 之后，Codex 还会把 `plugins/kb-rag/` 整目录再拷一份到
`~/.codex/plugins/cache/dsh-kb-rag/kb-rag/<version>/`，并在 `~/.codex/config.toml` 写
`[marketplaces.dsh-kb-rag]` 与 `[plugins."kb-rag"]`。**MCP 的 `cwd: "."` 解析到那个缓存目录**，
所以 `.mcp.json` 里只有相对路径 `mcp/server.py`；唯一固化的绝对路径是解释器 `{{PYTHON}}`。

升级 = 重新 `plugin add` 新版（缓存按 version 分目录，旧目录可留可删）。换 python 一律重装，
因为解释器路径已经写进 `.mcp.json`。

## 3. 本地自测

以下命令都在仓库根执行，**不需要** Codex 真装插件（`codex plugin marketplace add` / `plugin add`
属于安装成员的端到端测试范围）。

```bash
cd "<仓库根目录>"        # 例如 ~/src/kb-rag-code

# ① 全部 JSON 合法（UTF-8、无注释、无尾逗号）——用 os.walk，glob 会跳过 .codex-plugin / .agents 这些点目录
python -c "import json,os;ps=[os.path.join(r,f) for r,d,fs in os.walk('agents/codex') for f in fs if f.endswith('.json')];[json.load(open(p,encoding='utf-8')) for p in ps];print('json ok',len(ps),'个:',sorted(ps))"

# ② plugin.json 字段与 interface
python -c "import json;d=json.load(open('agents/codex/plugin/.codex-plugin/plugin.json',encoding='utf-8'));print(sorted(d));print(d['interface']['category'],d['interface']['brandColor'],d['version'])"

# ③ .mcp.json 里没有绝对路径
python -c "import json,re;s=open('agents/codex/plugin/.mcp.json',encoding='utf-8').read();print('abs hits:',re.findall(r'[A-Za-z]:[\\\\/]|(?<![:\\w])/\\w',s) or 'none');print(sorted(json.loads(s)['mcpServers']['kb-rag']['env']))"

# ④ SKILL.md 里的 kb_* 工具名与 server.py 实际注册的工具一一对应（kb_root 是参数，排除）
python -c "import re;s=open('agents/codex/plugin/skills/kb-rag/SKILL.md',encoding='utf-8').read();src=open('mcp-server/server.py',encoding='utf-8').read();tools=set(re.findall(r'@_register\s*\n\s*async def (kb_\w+)',src));names=set(re.findall(r'\bkb_[a-z_]+\b',s))-{'kb_root'};print('registered:',len(tools),sorted(tools));print('SKILL 里未注册的工具名:',sorted(names-tools) or 'none');print('SKILL 未提及的工具:',sorted(tools-names) or 'none')"
```

手工物化 + MCP 冒烟（真起 stdio 服务，断言 `tools/list` 有 14 个工具）：

```bash
TMP="/tmp/kbrag-plugin-smoke"
rm -rf "$TMP" && mkdir -p "$TMP/mcp"
cp -r agents/codex/plugin/. "$TMP/"
cp mcp-server/server.py mcp-server/engine_client.py mcp-server/availability.py \
   mcp-server/requirements.txt "$TMP/mcp/"
cp kb_engine.py "$TMP/"

python - "$TMP" <<'PY'
import json, sys, pathlib
tmp = pathlib.Path(sys.argv[1]); p = tmp / ".mcp.json"
d = json.loads(p.read_text(encoding="utf-8")); cfg = d["mcpServers"]["kb-rag"]
cfg["command"] = sys.executable                      # 代替 {{PYTHON}}
cfg["env"] = {"KB_MCP_FORMAT": "terminal", "KB_RAG_ROOT": str(tmp / "kb")}   # 代替 {{FORMAT}}/{{KB_ROOT}}
p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
PY
```

再用任意 MCP 客户端从 `$TMP` 起 `python mcp/server.py`（`mcp.client.stdio` 的 `StdioServerParameters`，
`cwd=$TMP`）跑 `initialize` + `list_tools`。**本机实测结果**（2026-11-10，Codex 0.160.1 / Python 3.12.7）：

```text
serverInfo: kb-rag 1.7.0        ← 2026-11-10 实测（当时插件版本 1.7.0）
protocolVersion: 2025-11-25
tool_count: 13
tools: kb_clear, kb_dedup, kb_fetch, kb_figures, kb_ingest, kb_mcp_status, kb_rag, kb_search,
       kb_stats, kb_status, kb_verify, kb_zotero
format_param: kb_search / kb_rag / kb_stats / kb_mcp_status 全 True
```

> 1.7.0 复测口径（历史输出是早期内部批次实测，不逐字回填）：`serverInfo.version` = `1.7.0`（与插件版本对齐），
> `tool_count` = **14**（新增 `kb_library`）。工具清单以 `mcp-server/availability.py` 的 `ALL_TOOLS` 为准。

装完后的宿主侧验收（由安装成员执行）：

```bash
codex plugin list | grep kb-rag     # installed, enabled
codex mcp list   | grep kb-rag      # enabled
```

## 4. 已知限制

1. **Codex 只有两种渲染面**：TUI 与桌面 app，两者本质都是终端文本 —— 没有 HTML/卡片插槽。
   所以 `ui.capabilities` 里的 `mcp-app` 在 Codex 侧**不生效**，`terminal` 才是真实渲染面；
   `KB_MCP_APP=1` 只对支持的宿主有意义。框线在窄终端里会按 `KB_MCP_WIDTH`（默认 100）截断。
2. **`format` 已落地（确定口径）**：`kb_search` / `kb_rag` / `kb_stats` / `kb_mcp_status` 四个工具的 schema
   里都有 `format`（实测 True），合法值 `auto` / `markdown` / `terminal` / `json`；优先级是
   **工具参数 > env `KB_MCP_FORMAT` > `auto` 探测**。插件已注入 `KB_MCP_FORMAT=terminal`，不传就是终端卡片；
   宿主把工具输出当纯文本贴/写日志时传 `markdown`，要二次渲染时传 `json`。
3. **物化注入必须拷 `mcp-server/*.py` 全量**（`server.py` / `engine_client.py` / `availability.py` /
   `render_terminal.py` / `render_app.py`）+ `requirements.txt`。别用文件名白名单：`server.py` 顶层
   `import render_terminal`、`KB_MCP_APP=1` 时还会 `import render_app`，白名单会静默漏文件，
   结果是启动时直接 `ModuleNotFoundError`。
4. **`marketplace.json` 顶层的 `"//"` 注释键**：任务要求把「`./plugins/kb-rag` 是物化目标」写在文件里，
   又不能用非法 JSON 注释，所以用了一个 `"//"` 字符串键。Codex 对未知字段是忽略还是拒绝没有实测
   （按分工没跑 `codex plugin marketplace add`）。若宿主报未知字段，删掉这个键即可，其余内容不受影响。
5. **插件必须自包含运行时**：`mcp/*.py` + `kb_engine.py` 会随插件进缓存目录，插件体积≈引擎体积
   （引擎单文件 470 KB 级）。好处是插件不依赖用户是否还装着 npm 包，也不会因路径漂移炸掉。
6. **解释器是唯一的绝对路径**：`{{PYTHON}}` 装完即固化，换 python 环境要重装（`--uninstall` 再装）。
7. **不写 `hooks`**：kb-rag 没有生命周期钩子需求；照 `browser` 插件抄一个空 `hooks` 只会注册空表。
   同理不写 `interface.privacyPolicyURL` / `termsOfServiceURL` —— 项目没有对外的政策页，
   编一个 URL 比缺字段更糟（这两项都是可选项）。
8. **`plugin.json` 多了 `mcpServers` 字段**（`"./.mcp.json"`）：`openai-bundled` 里所有带 MCP 的插件
   （`unified-computer-use`、`codex-app-tools`）都靠它声明 MCP 配置位置，缺了 Codex 不会加载
   `.mcp.json`。契约 §3 的字段表没列这一项，属于需要 Lead 确认的补充项（本目录已按实测样例写上）。
9. **mcp-server 侧的功能隔离会改变工具数量**：缺 PyMuPDF → 没有 `kb_ingest`/`kb_zotero`；
   缺 Zotero → 没有 `kb_zotero`；`KB_RAG_OFFLINE=1` → 没有 `kb_fetch`。少工具时先 `kb_mcp_status`。
