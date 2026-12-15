# kb-rag 文献工具集

配合 `dsh-kb-rag` 知识库插件使用的辅助脚本,都在本目录。数据默认在 `<工作区>\.kb\kb.sqlite`(可用参数/`--db` 指定)。

## 1. doi_pdf.mjs — DOI → 下载 PDF(核心工具)

给定 DOI,自动找 PDF 并下载(**出版商正式版优先 → 开放获取兜底**)。**不依赖按钮位置**,靠标准 `citation_pdf_url` meta 标签 + Unpaywall + Crossref + 链接模式。

```powershell
# 单个(相对路径示例,请替换为你自己的目录)
node .\tools\doi_pdf.mjs --out downloads "10.5555/12345682"

# 多个
node .\tools\doi_pdf.mjs --out downloads "10.5555/12345682" "10.5555/12345683"

# 从文件批量(一行一个 DOI)
node .\tools\doi_pdf.mjs --file dois.txt
```

参数:
- `--out <目录>`:输出目录(默认 `./downloads`)
- `--file <txt>`:从文本文件读 DOI(一行一个,`#` 开头为注释)

**查找顺序(2026-09 重排,付费墙优先):**
1. arXiv 直连(裸 ID / `arXiv:ID` / `10.48550/arXiv.ID` / abs URL)
2. 落地页 `citation_pdf_url` meta(**出版商正式版**;校园网/机构 IP 可直接下订阅版 PDF)
3. 落地页内 `pdfdirect/.pdf/epdf//pdf/` 链接模式
4. Unpaywall(OA)兜底
5. Crossref 记录的 PDF 链接

已实现"手动跟随重定向 + 全程携带 cookie"(绕过 Nature 的 `cookies_not_supported`)、
MDPI 的 `bm-verify` 令牌跟随尝试、Cloudflare/Akamai 挑战页识别(明确报"需真实浏览器手动下载")。

**已知限制(实测,2026-09):**
- Cloudflare JS 挑战：Wiley(onlinelibrary)、Science(science.org)、Cambridge(cambridge.org) → 脚本 403 "Just a moment",需真实浏览器
- Akamai Bot Manager：MDPI(mdpi.com)`ak_bmsc` cookie 令牌跟随后仍 403 Access Denied,需真实浏览器
- APS（journals.aps.org，PRB/PRL）同样 403
- 以上场景请用 Zotero 浏览器插件抓取，再 `kb_zotero` 同步入库

## 2. 入库

下载到 `downloads` 目录后,在 DSH 对话里说"把 downloads 目录入库"即可(模型调用 `kb_ingest`)。
或直接给模型 DOI,让它一次性"下载 + 入库"。

## 3. 元数据修正(常用)

引擎从 PDF 内部抓的标题/年份经常是错的(如 `Microsoft Word - xxx.doc`、`untitled`、错年份),
期刊名也常常抓不到(`journal` 列为空 → 参考文献写「期刊未记录」)。用 Crossref 权威数据一键修正
(本脚本现在是引擎命令 `meta_fix` 的薄封装,只填空字段、离线不报错):

```powershell
# --db 默认 <当前目录>/.kb/kb.sqlite,可用 --db 指定
python .\tools\kb_fix_meta.py 10.5555/12345682
# 同名多版本时精确指定路径子串:
python .\tools\kb_fix_meta.py 10.5555/12345684 --like "some distinctive title fragment"
```

## 4. 其它

| 脚本 | 用途 |
|---|---|
| `kb_list.py` | 列出知识库全部文献清单(输出 `doc_list.txt`,默认读 `<当前目录>/.kb/kb.sqlite`) |
| `kb_cites.py` | 从库里文献的参考文献中抽取 Nature 系列引文(输出 `nature_cites.txt`) |
| `kb_fix_meta.py` | 按 DOI 用 Crossref 修正元数据 |
| `doi_pdf_browser.mjs` | 浏览器兜底下载:纯 HTTP 被 Cloudflare / 403 / 「需真实浏览器」拦下时开一个持久 profile 的真实 Edge 取 PDF。引擎会自动在 `tools/`、`scripts/`、同级目录找它;流程、按期刊的实测矩阵与跳过机制见 [`docs/skills/kb-fetch-browser.md`](../docs/skills/kb-fetch-browser.md) |
| `dsh-session-dump.py` | 把 DSH 会话转录（`~/.dsh/sessions/**/session-*.jsonl.zstd`）解码成人读文本：按事件配对 `tool/call` 与 `tool/result`，默认写 UTF-8 文件（绕开 GBK 控制台乱码）。`--list` 列会话、`--workspace . --latest` 取本工作区最近一个 |
| `sync-skills.mjs` | 把 `docs/skills/*.md`（skill 唯一真源）物化到 `agents/<host>/plugin/skills/<name>/SKILL.md` 与 `<DSH_HOME>/skills/`；作用域写在真源 front-matter（`hosts:` / `dsh:`）。改完 skill 跑一次；测试用 `--check --repo-only` 查漂移 |
| `sync-host-guidance.mjs` | 把 `npm-package/lib/guidance.js` 镜像进 `plugin/host.js`;改提示词只改前者,再用 `node tools/sync-host-guidance.mjs`(测试查 `--check` 漂移) |
| `kb_answer_figure.py` | 给 HTML 答案页补真实插图:从 PDF 按 `--bbox` / 自动候选裁图,压到内联上限,产出可直接 `--render` 的信封 |
| `kb_type_preview.py` | 答案页排版令牌(`_ANS_TYPE`)的样张生成器:改风格只改那张表 |

## 目录约定(示例)

```
<工作区>\
├─ tools\           ← 本目录(脚本)
├─ downloads\       ← DOI 下载的 PDF 中转站
└─ .kb\             ← 知识库(SQLite + 数据)
```
