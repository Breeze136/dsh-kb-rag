# 在各家 agent 里用 kb-rag

同一套引擎、同一份 MCP server，交付成各家宿主的**原生形态**。按宿主能力选接入方式：DSH 原生插件、Codex / Claude Code 插件适配器，以及任意 MCP 宿主的可粘贴配置。

```bash
npx dsh-kb-rag install --agent <id>        # 装插件 / 写配置
npx dsh-kb-rag install --agent <id> --doctor
npx dsh-kb-rag install --agent <id> --uninstall
npx dsh-kb-rag --list                      # 看当前支持哪些宿主
```

| 宿主 | id | 交付形态 | 状态 |
|---|---|---|---|
| DSH 桌面端（主形态） | —（原生插件） | npm 包 `dsh-kb-rag`（设置 → 插件 → 添加插件） | ✅ 主形态 |
| Codex（0.160+） | `codex` | `.codex-plugin/` 插件 + `.mcp.json` + skill + marketplace | ✅ verified（codex-cli 0.160.1） |
| Claude Code（2.0+） | `claude-code` | `.claude-plugin/` 插件 + `.mcp.json` + skill + `/kb` 命令 | ✅ verified（2.1.289） |
| 其它任何 MCP 宿主 | —（不用 id） | `node agents/print-mcp-config.mjs` 打印可粘贴的 `mcpServers` | ✅ 通用 |

> 结论先记住：**支持 stdio MCP 的宿主今天就能用**；adapter 只是把「手动贴配置」升级成「一条命令 + 模型侧会主动用」。

---

## Codex

```bash
npx dsh-kb-rag install --agent codex
codex plugin list | grep kb-rag      # installed, enabled
codex mcp list | grep kb-rag         # enabled
```

装完有 14 个 `kb_*` 工具、**8 个 skill**（`kb-rag` 路由 + 引用规则；`kb-fetch-browser` 浏览器下载通道；
`kb-fetch-manual-curation` 特殊期刊的人工矫正协议；`kb-download-worker` 下载卸载 + 下载超时「先答后补」两轮协议；`kb-metadata-repair` 元数据修复决策树；`kb-library-diagnosis` 库根/队列诊断；`kb-answer-quality` 答案格式与证据链验收；`kb-depth-router` 逐题选 quick / deep）、市场卡片（图标/品牌色/默认提示词）。
插件自包含（`mcp/*.py` + `kb_engine.py` 随插件走，`.mcp.json` 全相对路径）。完整说明见
[docs/CODEX.md](CODEX.md)。

## Claude Code

```bash
npx dsh-kb-rag install --agent claude-code
claude plugin list | head -6         # kb-rag@dsh-kb-rag  Status: √ enabled
claude mcp list | tail -3            # plugin:kb-rag:kb-rag … √ Connected
```

多一个 `/kb <问题>` 斜杠命令；skills 目录同样带上面 8 个技能。注意 Claude 认 `CLAUDE_CONFIG_DIR`（不是 `~/.claude`）：装到哪个配置目录、
哪天换了环境变量，就在那个环境下重跑安装。

## 只有 MCP、没有插件体系的宿主

Cherry Studio / ChatWise / LM Studio / Jan / Windsurf / Trae / Qoder / Cline / Continue / Zed…

```bash
node agents/print-mcp-config.mjs                    # 打印 JSON（markdown 渲染，纯文本宿主最稳）
node agents/print-mcp-config.mjs --format terminal  # TUI 类宿主
node agents/print-mcp-config.mjs --write ~/.<host>/mcp.json   # 合并写入
```

输出里的路径全是绝对的（解释器 / `mcp-server/server.py` / `KB_RAG_ROOT`），因为这些宿主按自己的 cwd 起进程。
把 JSON 贴进宿主的 `mcpServers` 即可；想要模型主动用，再把 `agents/codex/plugin/skills/kb-rag/SKILL.md`
的内容放进宿主的规则/技能入口。

---

## 再加一个宿主

见 [agents/README.md](../agents/README.md)。两种策略（其中 `files` 是扩展点）：

- `strategy: "host-cli"`：宿主自己有 `plugin marketplace` / `plugin install` 子命令（Codex、Claude Code、Gemini CLI…）。
- `strategy: "files"`：后续无插件 CLI 宿主的扩展点（Windsurf、Trae…），按 `json-merge` / `copy-dir` / `copy-runtime` 声明。

两种都只加目录、不改 `agents/lib/**`。
