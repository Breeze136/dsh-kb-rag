---
name: kb-host-adapter
description: 给 kb-rag 再加一个宿主适配（Cherry Studio / Windsurf / Trae / Zed…）：判 host-cli 还是 files（后续无插件 CLI 宿主的扩展点）、写 adapter.json、登记 registry、dry-run→装→doctor 的验证顺序，以及"按条目枚举的适配器"必须三处齐改
whenToUse: 要把 kb-rag 接进一个新宿主；现有适配器在某宿主上装不上；改了 adapter 模板后宿主没更新
role: tool-use
enabled: true
hosts: none
dsh: true
---

# 加一个宿主，不改内核

原则（`agents/README.md`）：**两种策略（`files` 是后续无插件 CLI 宿主的扩展点），只加目录，不改 `agents/lib/**`**。

| 策略 | 判据 | 你交付的形态 |
|---|---|---|
| `host-cli` | 宿主自己有 `plugin marketplace` / `plugin install` 子命令（Codex、Claude Code、Gemini CLI…） | 插件清单 + `.mcp.json` + skills，用宿主的 CLI 装 |
| `files` | 后续无插件 CLI 宿主的扩展点（Windsurf、Trae、Cherry Studio…） | 按 `json-merge` / `copy-dir` / `copy-runtime` 声明落点 |

## 1. 先看有没有可截的样本

```bash
node agents/install.mjs --list           # registry.json 里已有适配器
ls agents/                               # codex / claude-code = host-cli 的样板
sed -n '1,80p' agents/codex/adapter.json   # 声明式 adapter.json 样板
```

`files` 策略目前没有内置适配器，是给后续无插件 CLI 宿主的扩展点；动作语义见 `agents/README.md` §2.1。

## 2. 落三个文件（顺序不能反）

1. `agents/<id>/adapter.json`：`id` / `displayName` / `status`（`experimental` 起步）/ `version` /
   `detect`（命令 + `--version` + `minVersion`）/ `install`（`strategy` + `files[]` + `verify[]` + `uninstall[]`）/ `ui`（format/width）/ `env`；
2. `agents/<id>/plugin/`：清单 + `skills/` + 需要的运行时文件（skill 走真源：`docs/skills/*.md`，别手抄）；
3. `agents/registry.json`：加一条（`id` / `displayName` / `status` / `dir` / `capabilities` / `install` / `notes`）。

## 3. 三种 file 操作（按 capability 选）

```jsonc
{ "kind": "json-merge", "target": "~/.<host>/mcp.json", "path": "mcpServers", "value": { "kb-rag": { ... } } }
{ "kind": "copy-dir",   "from": "plugin/skills/kb-metadata-repair", "to": "~/.<host>/skills/kb-metadata-repair" }
{ "kind": "copy-runtime","to": "~/.<host>/kb-rag-mcp" }
```

`json-merge` **只加自己那一项**，不覆盖用户已有的 `mcpServers`；路径用绝对占位（`{{PYTHON}}` / `{{RUNTIME_SERVER_PY}}` / `{{KB_ROOT}}`）。

## 4. 验证顺序（别跳）

```bash
node agents/install.mjs --agent <id> --dry-run      # 打印计划：不写文件、不执行宿主命令
node agents/install.mjs --agent <id> --yes
node agents/install.mjs --agent <id> --doctor       # python / 依赖 / 引擎 / 宿主 / 物化 / 插件状态
```

- 改过 adapter 模板后重装必须带 `--force`：宿主按**版本号**缓存插件，不 force 会继续跑旧模板。
- `--models` 只在受限网络/想预下载时加（1.15 GiB）。
- 真实宿主侧的 UI 渲染无法离线验证：在 `registry.json` 的 `notes` 里写清"装/卸/握手通过，GUI 未验"。

## 5. 陷阱

1. **按条目枚举的 `files` 适配器要三处齐改**：每个 skill 各有一条 `copy-dir`，`verify` 与 `uninstall` 也各有一条。
   只加 `copy-dir` → 安装"成功"但 `--doctor` 报缺；只加 `verify` → 撤销时留垃圾。
2. **skill 不要手抄进 `agents/<id>/plugin/skills/`**：真源是 `docs/skills/*.md`，用 `node tools/sync-skills.mjs --host <id>`
   物化（作用域写在 skill 的 front-matter：`hosts:` / `dsh:`）。
3. **别改 `agents/lib/**`**：那是两种策略（`host-cli` 与 `files` 扩展点）的共享实现；新宿主应当能用现有策略组合出来。
4. 新增文件后跑一遍静态守卫：`python tests/run.py --only static`（skill 副本一致性也在里面）。

## 边界

- 不替宿主决定 MCP 传输方式（stdio 是默认；宿主不支持就别硬接）。
- 不为某个宿主改引擎语义（要改就改 `mcp-server/` 的适配层）。
- 不在没有 `--dry-run` 的情况下首次安装（`json-merge` 会动用户配置）。
