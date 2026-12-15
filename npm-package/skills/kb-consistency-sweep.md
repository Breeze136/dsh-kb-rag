---
name: kb-consistency-sweep
description: 改一个字段/工具/命令后，把散落在提示层、工具描述、MCP、4 份 README、7 份 docs、manifest、测试里的同一句话一次扫干净；含"哪句话会同时过期"的同步矩阵与可机械执行的 grep
whenToUse: 改了 journal/doc_type/venue 这类字段语义；改了工具参数或命令表；改了引用/输出格式；发布前顺手核对"文档有没有说旧话"
role: tool-use
enabled: true
hosts: none
dsh: true
---

# 改一处，扫一片

这个仓库的同一句事实平均有 6–8 个副本。实测过的两种翻车：
① 「期刊字段只由 Zotero 迁移填充」这句在 **6 个文件**里同时过期（改完 `journal` 抽取后）；
② 给引擎分发表加命令时把 `verify`/`figures` 挤掉，`kb_verify` 报 `unknown command: verify`，当时 25 个套件里只有 `quote` 踩到。

所以：**先查矩阵，再改；改完跑静态守卫**。

## 1. 同步矩阵（改什么 → 要动哪些面）

| 你改的是 | 必须同步的面 |
|---|---|
| 提示层规则/格式（引用块、§、cite、产出要求） | `npm-package/lib/guidance.js`（**唯一真源**）→ `node tools/sync-host-guidance.mjs`（`plugin/host.js` 已退役，只需 `--check` 绿） |
| 工具名/参数/描述/数量 | `npm-package/lib/index.js`（`defineTool` 的 `description` + `parameters`）、`mcp-server/server.py`（同名工具的 docstring）、`plugin/kbrag.plugin.json` 的 `tools` 数组、`s_static` 的工具数断言；**计数口径**：`npm-package/README.md` 的工具表（DSH 15 行、MCP 14）、`SECURITY.md`（注册工具数 + spawn 站点数）、三份 `agents/*/README.md` 与 `agents/registry.json`（14 工具 / 8 份 skill）、`agents/*/plugin/README.md`（13 个业务工具 + `kb_mcp_status`） |
| 引擎命令 | `kb_engine.py` 的两个分发表（serve 循环 / 一次性 main）+ usage 串 + `plugin/kbrag.plugin.json` 的 `engine.commands`（**双向一致**，`s_static` 有守卫） |
| 字段语义（journal / doc_type / publisher / venue / cite / locator） | `kb_engine.py` 的注释与 docstring、`docs/OUTPUT-FORMAT.md`（字段表 + 示例块）、`docs/DESIGN.md`、`docs/BACKLOG.md`（记一笔"已实现"）、4 份 README 的相关段落 |
| schema / 迁移 | `SCHEMA_VERSION` + 注释块、`_migrate()` 新块、`docs/MIGRATION.md` 的版本表 |
| skill | `docs/skills/*.md`（真源）→ `node tools/sync-skills.mjs`（作用域在 front-matter） |

## 2. 机械检查（复制即用）

```bash
# ① 上一版的"权威口径"是否还残留（换成你要淘汰的说法）
grep -rn "只由 Zotero 迁移填充\|期刊字段目前\|该字段为 NULL" \
  --include=*.js --include=*.py --include=*.md . | grep -v node_modules | grep -v tests/_sandbox

# ② 提示层与退役镜像是否一致
node tools/sync-host-guidance.mjs --check

# ③ skill 真源与副本是否一致（含 hosts:none 的多余副本）
node tools/sync-skills.mjs --check --repo-only

# ④ 命令表/工具数/版本三处
python tests/run.py --only static

# ⑤ 生成物与仓库源逐字节（npm-package/scripts、install 系）
python tests/run.py --only first_install
```

## 3. 生成物要重新物化（不是手动 cp）

```bash
node npm-package/scripts/sync-agents.mjs     # agents/ + mcp-server/ + scripts/ → npm-package/
```

改了 `scripts/*.ps1|sh` 之后**必须**跑它：`s_first_install` 会逐字节比对 `npm-package/scripts/`，
"手动改了源、忘了生成物"是本仓库最常见的红灯。

## 4. 陷阱

1. **行尾**：`ops_edit_file` 的 `oldText` 是**字面**匹配（CRLF 要写 `\r\n`）；不要用 `Path.write_text()` 整文件重写
   （默认 `newline` 会把全文改成 CRLF，diff 直接炸成整文件重写）。仓库里 `core.autocrlf=true`，工作区行尾不参与 diff，
   但**别主动制造整文件行尾变化**。
2. **不要只改一半**：字段改名时，`_cite_short` / `_ref_entry_md` / `answer` HTML / 客户端卡片（`lib/index.js` 的
   `sourcesMeta`）四处渲染都要看。
3. **旧描述比缺失更坏**：文档说"只由 Zotero 填充"时，模型会主动放弃 journal 过滤；宁可删除该限制句，不要留着。
4. 改完记得 `CHANGELOG.md` 记一条（读者靠它判断要不要升级）。

## 边界

- 只做"同步与查漏"，不在这里改行为逻辑。
- 不替作者决定"哪一份才是对的"：先读 `docs/skills/kb-metadata-repair`（字段优先级）或代码。
- 大改（schema 迁移、命令语义变化）走 `kb-release` 的完整闸门，不要只跑静态。
