---
name: kb-release
description: kb-rag 发版收口清单：版本号真源对齐、npm 包生成物自动同步、全量测试闸门、npm pack 后 133 文件核对（含 15 份 skills/）、公开仓库脱敏扫描、minimumReleaseAge 与装后四项验证
whenToUse: 准备 npm publish / 打 tag / 发 GitHub release / 给别人一套新的发行包；或"发版前先检查一遍"
role: tool-use
enabled: true
hosts: none
dsh: true
---

# 发版收口（改代码 → 可发布 → 装机可验证）

这条流程的顺序不能换：**版本对齐 → 生成物同步 → 全量测试 → 打包核对 → 脱敏 → 发布 → 装后四项验证**。
任何一步红了就回到改代码，不要「先发出去再修」。

## 1. 版本号：两处真源，其余都是占位

| 位置 | 含义 | 要不要改 |
|---|---|---|
| `npm-package/package.json` 的 `version` | **包版本**（唯一真源） | 发布时改 |
| `kb_engine.py` 的 `VERSION` | **引擎版本**（与包版本独立；行为变更才动） | 改行为时动 |
| `tests/suites/s_static.py` 的断言字符串 | 引擎版本断言（写死在字符串里） | 跟着 `VERSION` 改 |
| 仓库根 `package.json` 的 `0.0.0` | 占位，不发布 | 不动 |
| `plugin/kbrag.plugin.json` 的 `0.0.0-retired` | 退役半边 | 不动 |
| `npm-package/README.md` 首屏版本 + **所有安装命令**（Settings 里的版本、`dsh plugin … add dsh-kb-rag@<ver>`、"Already on" 段） | **用户第一入口**（README 就是 npm 首页） | 发布时改 |
| 仓库根 `README.md` / `README_CN.md` 的安装段与 "Already on …?" 段、`mcp-server/README.md` 的版本示例 | 公开仓库首页与 MCP 面文档 | 发布时改 |
| `agents/README.md` 与三份 `agents/*/README.md` 的「当前版本 / 工具数 / 技能数」 | 排障文档里的现在时口径（写「1.7.0 时实测」的历史记录不算） | 发布时改 |
| `scripts/mcp_smoke.py` 的输出示例、`agents/lib/mcpsmoke.mjs` 的 `EXPECTED_TOOL_COUNT` | 冒烟/诊断判据（每次加工具都会漏） | 加工具时改 |

```bash
grep -m1 '"version"' npm-package/package.json
grep -m1 '^VERSION' kb_engine.py
grep -n '引擎 VERSION 与 package.json 同步' tests/suites/s_static.py
grep -rn 'dsh-kb-rag@1\.' README.md README_CN.md npm-package/README.md   # 安装命令必须 = 包版本
grep -rnE '当前[^，。]*1\.[0-9]+\.[0-9]+|Tools \([0-9]+\)|个业务工具|registers [0-9]+ model tools' \
  README.md README_CN.md npm-package/README.md SECURITY.md agents/README.md agents/*/README.md   # 现在时口径
```

几条 grep 必须指向同一批次：断言字符串 == 当前 `kb_engine.VERSION`；README 里 `@<ver>` == 包版本；「当前」版本串只有一个值（历史记录要写成「1.7.0 时实测」）。

## 2. 生成物同步 + 静态守卫

```bash
node npm-package/scripts/sync-agents.mjs                     # 生成 npm-package/kb_engine.py、scripts/ 等（均已 ignored）
python tests/run.py --only static                            # 命令表/工具数/manifest 双向一致
```

`npm-package/` 下的引擎与脚本副本现在是生成物：只改仓库根的真源，然后重新生成；测试前置也会自动同步。
生成物不进 git，不要手改 `npm-package/kb_engine.py` 或 `npm-package/scripts/` 里的副本。

## 3. 全量测试（发版闸门）

```bash
python tests/run.py          # 快速档：33 套件 / 1174 断言 / 约 3.0 min
python tests/run.py --all    # 含 slow（真库数据驱动），发版前至少跑一次
```

判定只看一行：`失败 0`。`SKIP` 是动态半边退役（`host_half` / `progress_job` / `python_resolve` / `setup_job`），可接受。
`--only <子串>` 用来快速定位，**不能拿它代替全量**。

## 4. 打包并逐字节核对（别只看"打包成功"）

```bash
cd npm-package
npm pack --pack-destination "<dist>"
```

期望 `total files: 133`（其中 `skills/` **15 份**：14 单文件 + `kb-paper/` 目录）。解包后逐文件对比已装包（这一步抓到过"版本号对了、文件还是旧的"）：

```bash
TMP=$(mktemp -d); tar -xzf <dist>/dsh-kb-rag-<ver>.tgz -C "$TMP"
INST=~/.dsh/profiles/desktop/node_modules/dsh-kb-rag
cd "$TMP/package"
while IFS= read -r f; do cmp -s "$f" "$INST/$f" || echo "DIFF $f"; done \
  < <(find . -type f | sed 's|^\./||' | sort)
```

## 5. 公开仓库脱敏（硬要求，别跳）

**边界是打包产物，不是 `git ls-files`。** 新文件（`agents/**`、`docs/skills/**`、`npm-package/skills/**`、
部分 install 脚本）常常还没 `git add`，只扫 tracked 会**假绿**——这次发版就是在这个盲区里把个人盘路径、
设备型号和别人的论文案例放进了包。正确做法是把包**解出来全量扫**（133 文件）：

```bash
cd npm-package
npm pack --pack-destination <dist>      # prepack 会同步 agents/ + mcp-server/，工作树出现改动属预期
TMP=$(mktemp -d); tar -xzf <dist>/dsh-kb-rag-<ver>.tgz -C "$TMP"
cd "$TMP/package"
find . -type f -print0 | xargs -0 grep -nEi \
  'C:\\\\Users\\\\[A-Za-z0-9_.-]+|/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+|[A-Z]:/(papers|pdfs|Documents)|RTX [0-9]' \
  -e 'zotero://open-pdf/library/items/(?!EXAMPLEKEY)' \
  -e '10\.[0-9]{4,9}/' | grep -v '10\.5555/\|10\.0000/'
```

**关键词扫不到的东西才是大头**：维护者自己的研究领域词、真实论文的作者/年份/书名、设备型号、个人盘路径
都不会命中上面的正则。把最近一次评审报过的敏感词列成一张表，对**解包目录**再扫一遍（期望 0 命中；
只保留公开约定里的石墨烯占位题材，不含任何人的真实研究领域词表）：

```bash
cd "$TMP/package"
grep -rniE '<评审报过的敏感词，用 | 连接>' . | grep -v '__pycache__'
```

最后肉眼过示例块：真实论文标题/作者/DOI、本机绝对路径、真实期刊名、终端回显，都要换成
石墨烯题材或 `Author A · 2024 · Carbon` 这类占位。

## 6. 发布

```bash
cd npm-package
npm publish --access public
npm view dsh-kb-rag@<ver> version        # registry 可查
```

- pnpm 11 的 `minimumReleaseAge` 会拒绝"刚发布几分钟"的版本：**安装时必须写显式版本**，命令返回成功也可能装的还是旧版。
- npm 页面读的是顶层 packument（`/dsh-kb-rag`），不是 per-version 的 `readme` 字段；发布后 1–2 min `dist-tags.latest` 才更新。

## 7. 装到 profile 后的验证（1.7.0 起是四项）

1. `node_modules/dsh-kb-rag/package.json` 的 `version`
2. profile `package.json` 的 `dsh.profile.bundles` 里有 `dsh-kb-rag`
3. 包内 `kb_engine.py` 与仓库根真源 `cmp` 通过（prepack 自动生成）；
4. `<DSH_HOME>/skills/` 里有 **15 份**（14 单文件 + `kb-paper/` 目录）—— 少一份就说明 5.5/6 步骤没跑（`install.ps1 -ForceSkills` / `FORCE_SKILLS=1` 可强制覆盖本地已改版本）

> `desktop` profile 不接受 `dsh plugin add`（报 `profile "desktop" is managed exclusively by the Electron application`）。
> 本地验证只能走文件级替换：`npm pack` → 备份 `node_modules/dsh-kb-rag` → 拷差异文件 → 133 文件复核 → 重启 DSH。

## 8. 回滚

保留两样东西就够回滚：`_dist/dsh-kb-rag-<ver>.tgz` 与 `_dist/backup-<profile>-dsh-kb-rag-<ts>/`。
回滚 = 把它们反向拷回 `node_modules/dsh-kb-rag/` + 重启 DSH。

## 边界

- 不替你决定包版本/引擎版本号。
- 不碰 npm 登录态、不代你点发布。
- 这一步不改代码：红了就回到改代码 + 重跑第 2–3 步。
