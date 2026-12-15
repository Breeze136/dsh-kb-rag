---
name: kb-fetch-browser
description: 用真实浏览器下载论文 PDF（DOI/arXiv）：过 Cloudflare、点 cookie 横幅、点红色 PDF 图标、点 View PDF 后从新标签页抓字节；含按期刊系列的实测矩阵与跳过机制
whenToUse: 需要批量或单个用 DOI/arXiv ID 下论文 PDF；纯 HTTP 被 Cloudflare/403/付费墙挡住；要判断某期刊系列能不能下；要调 kb_fetch 的浏览器通道行为
role: tool-use
enabled: true
dsh: true
---

# kb_fetch 浏览器下载通道（2026-12 实测总结）

> 改这里就够了：本文件是这套流程的**唯一说明源**。代码在 `tools/doi_pdf_browser.mjs`，
> 引擎在 `kb_engine.py` 的 `cmd_fetch`；两者改完记得 `cp kb_engine.py npm-package/kb_engine.py`
> 与 `cp tools/doi_pdf_browser.mjs npm-package/scripts/`（测试会查双份引擎哈希）。

## 0. 一句话

纯 HTTP 拿不到的 PDF，**让真实浏览器去点、去等、去开**，然后从浏览器的网络层把字节取回来。

## 1. 四条硬经验（每条都是踩坑换来的）

| # | 做法 | 为什么（反例） |
|---|---|---|
| 1 | **不要**带 `--disable-blink-features=AutomationControlled` | Edge 会弹黄条「你使用的是不受支持的命令行标志」，而且这个 flag 本身就是自动化信号 |
| 2 | 落地页先点 **cookie 同意**（`全部接受 / Accept all`），再找下载入口 | science.org、Wiley、Elsevier 的 consent 横幅会盖住下载按钮 |
| 3 | 下载入口要认 **aria-label="PDF" 的图标**，不能只看可见文字 | science.org 的红色 PDF 按钮只有图标，`innerText` 为空 → 之前匹配不到 |
| 4 | Turnstile 勾选框要**按 iframe 自己的盒模型**算坐标再点 | `DOM.getBoxModel` 对 iframe 内部节点返回的是**局部坐标**，直接用会点偏（实测在 (476,252) 连点 3 次无效）；改成「找 widget `<iframe>`（300×65）→ 点 `(x+30, y+h/2)`」后一次过 |

补充两条判定：

- **托管式验证**（“请稍候…”、“Are you a robot?”但 DOM 里没有 iframe/checkbox，只有隐藏的 `input#cf-chl-widget-*_response`）**没有可点的东西**，只能等它自己放行（实测 12–30 s）；`--timeout 60` 够用。
- **cookie 导出无效**：把 `cf_clearance` 导给 Node 脚本仍会被拒（绑定 IP+UA+TLS 指纹），所以必须由浏览器发请求。

## 2. 通道优先级（代码里就是这个顺序）

```
1) 浏览器内 fetch(credentials:'include')        → via: browser-native
2) 真实点击 “View PDF” → 新标签页抓 PDF 响应体   → via: browser-tab-capture   ← Science/Elsevier 这类只认用户手势
3) Browser.setDownloadBehavior + 点击下载按钮   → via: browser-download
4) 带浏览器 cookie 的普通 HTTP（curl 带会话）     → via: browser-cookie
5) 已下载/已入库去重（sha256）                  → deduped / skipped
```

失败三种档位：`needs_human`（要人点一次）/ `failed`（403、订阅墙）/ `skipped`（上次失败已记住）。

## 3. 环境变量（都在浏览器脚本里读）

| 变量 | 默认 | 作用 |
|---|---|---|
| `KB_FETCH_BROWSER` | `auto` | `0` 关、`1` 强开、`auto` 有 Edge/Chrome 才开 |
| `KB_BROWSER_PROFILE` | `%USERPROFILE%\.kb-rag\browser-profile` | 持久 profile：登录态/放行 cookie 都留在这 |
| `KB_BROWSER_TIMEOUT` | `45` | 单篇找入口的轮询上限（秒） |
| `KB_BROWSER_WAIT_HUMAN` | `60` | 遇到验证/登录时**等人**的上限（秒），窗口留着 |
| `KB_BROWSER_AUTOCLICK` | `1` | `0` 关自动点 checkbox |
| `KB_BROWSER_CLICK_ANCHOR` | `1` | 找到 PDF 链接后是否**真点**（而不是 fetch） |
| `KB_BROWSER_PATH` | 自动找 Edge/Chrome | 浏览器可执行文件 |
| `KB_BROWSER_DEBUG` / `KB_BROWSER_DUMP` / `KB_BROWSER_DUMP_HTML` | 关 | 逐步日志 / 挑战 DOM / 非 PDF 响应前 500 字符 |
| `KB_FETCH_RETRY_SKIPPED` | 关 | 忽略 `.fetch-skips.json` 重试 |
| `KB_FETCH_POLICY` | `on` | 下载策略器总开关；`off` 只用于测试/紧急 |
| `KB_FETCH_MIN_GAP_MS` | `8000` | 全局两次请求最小间隔 |
| `KB_FETCH_GAP_JITTER_MS` | `12000` | 叠加随机抖动 `[0,J]` ms |
| `KB_FETCH_HOST_GAP_MS` | `20000` | 同一 host 的最小间隔 |
| `KB_FETCH_BURST` | `4` | 连续请求多少次后进入长停顿 |
| `KB_FETCH_LONG_PAUSE_MS` | `60000` | 长停顿基准（再叠加抖动） |
| `KB_FETCH_MAX_PER_HOUR` | `30` | 每个 host 每小时硬上限 |
| `KB_FETCH_MAX_WAIT_MS` | `90000` | 超限时最多等多久；再久直接报错（严格限速） |
| `KB_FETCH_MAX_BPS` | `1200000` | 正文下载带宽上限（字节/秒） |
| `KB_FETCH_BPS_JITTER` | `0.35` | 带宽上限的随机下浮比例 |
| `KB_FETCH_POLICY_STATE` | `~/.kb-rag/fetch-policy.json` | 跨进程状态文件（Node 下载器与 Python 兜底共用） |

### 3.5 下载策略器（严格限速 + 随机抖动）

2026-12-11 实测：同一出口 IP 上 20 分钟连续下 16 篇 Wiley，会把 Cloudflare 的风险评分拉高
（AM 的 `pdfdirect` 开始 403 / 加载极慢）。`tools/fetch_policy.mjs` 把下载速率压到人类水平：

- 全局最小间隔 + 同 host 更宽间隔 + 每 `KB_FETCH_BURST` 次一次长停顿；
- 每个 host 每小时硬上限 `KB_FETCH_MAX_PER_HOUR`；超限且等待 > `KB_FETCH_MAX_WAIT_MS` 时
  **直接报错**（不自动长等），错误文本以「策略器：」开头；
- 正文按 `KB_FETCH_MAX_BPS` × `[1-BPS_JITTER, 1]` 随机上限逐块限速；
- 状态落在 `~/.kb-rag/fetch-policy.json`，**Node 下载器与 Python 兜底共用同一份** ——
  换通道不会重置计时；`doi_pdf.mjs`、`doi_pdf_browser.mjs`、`kb_engine.py` 的 Python 兜底
  与浏览器重试轮都会过闸门。

想临时放宽：调小 `KB_FETCH_MIN_GAP_MS` / `KB_FETCH_HOST_GAP_MS`，或调大
`KB_FETCH_MAX_PER_HOUR`；完全关闭用 `KB_FETCH_POLICY=off`。

### 3.6 人工兜底（验证/登录过不去时）

`kb_fetch` **任何条目没自动下成功**（`files[].status=failed`；预算 deferred / 已知 skip 不算）时，
响应会带 `fallback` 字段，note 与卡片都会提示；**agent 必须把下面三条操作原样告诉用户**：

1. **持久 profile 手动过一次（最可靠）**：`node scripts/open_kb_profile.mjs <DOI>` 用 kb-rag 的
   profile 打开真实浏览器窗口（不是自动化），手动点验证/登录，**正常关窗**让 cookie 落盘；然后
   `kb_fetch(retry_skipped=true)` 重试（失败条目已进 `.fetch-skips.json`）。
2. **手动下载 + 入库**：浏览器打开 `https://doi.org/<DOI>` 下载 PDF，再 `kb_ingest`（或 Zotero
   抓取后同步）；任何反爬/订阅问题都适用。
3. **日常浏览器 CDP**：按 §10 用 `--remote-debugging-port=9222` 启动 Edge，设
   `KB_BROWSER_CDP=127.0.0.1:9222`，让下载器 attach 到你的真实浏览器（登录态/放行 cookie 全在）。

**口径**：任何 `files[].status=failed` 都先提醒用户做第 1 步（很多 Turnstile 问题只差这一下）；
订阅/付费墙类失败仍走第 2 步（手动下载 + `kb_ingest`）。预算 deferred / 已知 skip 不算失败，不提醒。

> Science 系列（`10.1126/`）默认**不**自动点 Turnstile（CDP 合成点击过不了第二阶段，还会重置
> widget）；需要人工在这三条路里选一条。

## 4. 跳过机制（小众期刊没订阅时靠它）

- 失败条目写进 `<下载目录>/.fetch-skips.json`（`doi → {reason, at}`）；
- 下次默认 `status:"skipped"`，不再花时间（响应里有 `skipped` 计数）；
- 重试：`kb_fetch(..., retry_skipped=true)` 或 `KB_FETCH_RETRY_SKIPPED=1`；
- **不写入跳过表的**：`needs_human`（环境/风控，过一次就好）、浏览器通道自己超时的那一轮。

实测：`默认 3.4s → skipped`；`retry_skipped 90.4s → downloaded`。

## 5. 按期刊系列实测矩阵（2026-12-05，70 刊 + Science 系列）

**纯 HTTP 就能下**（`citation_pdf_url` / unpaywall / crossref）：
Nature 全家 19 个子刊（Nature / Materials / Nanotech / Chemistry / Catalysis / Synthesis / Biotechnology /
Methods / Protocols / Communications / Reviews×5 / Structural & Molecular Biology / Scientific Reports /
npj Computational Materials）、BMC、MDPI、Oxford(NAR)、CSHL(RNA)、Wiley(Angew)、Nano Research、EPJ。

**必须走浏览器**（Cloudflare）：
Science 系列（Science ×7、Science Advances ×2 全部拿下）、PNAS、NEJM、ACS 部分（ACS Nano 等）。

**浏览器也拿不到**（订阅墙 / 出版商反爬）：
Elsevier（ScienceDirect 取 PDF 返回 craft 挑战页 / 403、CPE00001）、Wiley 多数、RSC、APS、
AIP、Cell Press、Annual Reviews、World Scientific、Cambridge、ETH 仓库。

**一个坑**：同一个 `10.1038` 前缀要拆到子刊看，否则会误判「Nature 全挂」。

## 6. 批量跑的正确姿势

```bash
# 一次 5 篇以内；每篇浏览器约 2 分钟（timeout + 等人），批量大会撞引擎外层超时
KB_FETCH_BROWSER=1 python - <<'PY'
... kb_fetch(/engine fetch/) ...
PY
```

- 引擎会按 `--results` 增量回收：浏览器被外层 timeout 杀掉时，**已下完的条目不丢**（日志里 `已回收已完成条目`）；
- 先跑一遍 HTTP（`KB_FETCH_BROWSER=0`）把能下的拿完，剩的进 `.fetch-skips.json`，再按需 `retry_skipped`；
- 预计超过 90 s 或用户在等答案：不要在同步调用里干等 —— 走 `kb-download-worker` §6「超时先答」：第一轮只给当前库能答的 + 下载状态表，第二轮补增量；要硬死线用 `kb_fetch(budget_s=…)`（`kb_queue run` 是 DSH 面工具、且不转发 `budget_s`，队列只当后台；MCP 宿主没有 `kb_queue`，就用 `kb_fetch` 分批）；
- 遇到 `needs_human`：把窗口留着让人点一次，同一 profile 之后无人值守。

## 7. 排错对照表

| 现象 | 含义 | 处理 |
|---|---|---|
| 黄色条「不受支持的命令行标志」 | 带了 `--disable-blink-features` | 已从启动参数删除，不要加回来 |
| `Are you a robot?` + 有勾选框 | Turnstile 交互式 | 自动点（DOM 穿透 + iframe 盒模型）；点不动就让窗口留着 |
| 「请稍候…」+ 无勾选框 | 托管式验证 | 等 12–30 s，别点 |
| `CPE00001` / `There was a problem providing the content` | Elsevier 反爬 | 换 profile / 登录，或跳过 |
| `/pdfft` 返回 52 KB HTML | craft 挑战页，不是 PDF | 必须「真点 View PDF + 新标签页抓取」 |
| `HTTP 403` | 订阅墙 | 登录一次或接受跳过 |
| 浏览器窗口残留几十个进程 | 老版本没发 `Browser.close` | 已修；`Get-Process msedge` 里找测试 profile 的进程清掉 |

## 8. 复现用数据

- 期刊矩阵：`_e2e/fetch_by_journal_series.json`（70 刊）、`_e2e/log-fetch-series-http.txt`
- Science 系列：`_e2e/log-science-family2.txt`、`_e2e/fetch_science_family2/`
- 浏览器通道：`_e2e/log-browser-subset.txt`、探针 `_e2e/probes/p10_ask_timeout.mjs`
- 总报告：`reports/CONSOLIDATION-REPORT.md` §12–§16

## 9. 按期刊的点击步骤（每刊一条：① cookie → ② PDF）

> 这一节就是"每个期刊写一条"的清单；代码里同名配方表在 `tools/doi_pdf_browser.mjs` 的
> `HOST_RECIPES`（域名 → consent 选择器 → pdf 选择器），改这里的同时改那边。
> 图例：✅ 已在本机实测点通；○ 选择器按版式推定，未逐条点过。

### 9.1 通用（所有出版商都适用的兜底）

1. **点 cookie 同意**：横幅多在**页面最底部**，按钮文字是 `全部接受 / 接受全部 / Accept all / Accept cookies`，位置通常在**右下角**或整条横幅的右端。
2. **点 PDF 入口**：依次找 ① `aria-label="PDF"` 的图标 ② 文字 `Download PDF / View PDF / PDF` ③ `href` 里带 `.pdf / /pdf/ / pdfft` 的链接 ④ class/id 里带 `pdf` 的元素。
3. 如果点了之后**新开一个标签页**：在新标签页的网络层抓 `application/pdf` 响应（`browser-tab-capture`）；如果触发下载，由下载行为落盘（`browser-download`）。

### 9.2 逐刊配方

| 期刊 / 域 | ① cookie 同意（位置） | ② PDF 入口（位置） | 状态 |
|---|---|---|---|
| **Nature** `nature.com` | 底部条约「Accept all」 | 「Download PDF」按钮，**标题右侧/文章工具条** | ✅ |
| **Science / Science Advances / Science Translational Medicine** `science.org` | 底部横幅「全部接受」，在**右下** | 工具栏**最右那个红色 PDF 图标**（引号图标右侧，只有图标没有文字，`aria-label="PDF"`） | ✅（Science/Advances 全下成；STM 风控更严。**Science 系列先手动登录一次**：持久 profile 打开 www.science.org → Sign in → 机构登录，再重试；失败信息里也会提示） |
| **ScienceDirect / Elsevier** `sciencedirect.com` | 底部「全部接受」 | 右侧栏「**View PDF**」；点完常跳到 `/pdfft?...` 的 craft 挑战页 → 需要真点+新标签页抓取 | ✅ 能拿到直链；取 PDF 需真点，仍 403 说明没订阅 |
| **Wiley** `*.onlinelibrary.wiley.com` | 底部横幅「全部接受」，**右下**（`设定偏好/全部接受/全部拒绝` 三连按钮的中间那个） | 作者行下面的工具条最左：「**PDF**」（Adobe 红图标 + 文字），右边依次是 CITE / TOOLS / SHARE。点完进 `/doi/epdf/<doi>` 阅读器（PDF 是 JS 画的、无 iframe）→ 再用**当前页面 origin** 拼 `/doi/pdfdirect/<doi>?download=true` 取字节 | ✅ 实测 4.82 MB |
| **ACS** `pubs.acs.org` | 底部「Accept」 | 工具条的「PDF」图标 | ○（ACS Nano 走的是 unpaywall 通道） |
| **RSC** `pubs.rsc.org` | 底部「Accept all」 | 右侧「Download PDF」 | ○ |
| **APS** `journals.aps.org` | 底部「Accept」 | 右侧栏「PDF」 | ○ |
| **AIP** `pubs.aip.org` | 底部「Accept」 | 右侧栏「PDF」 | ○ |
| **Cell Press** `cell.com` | 底部「Accept All」 | 右上「Download PDF」 | ○ |
| **MDPI** `mdpi.com` | 一般没有横幅 | 顶部「Download PDF」 | ✅ |
| **Frontiers** `frontiersin.org` | 无/内联 | 「Download PDF」 | ✅ |
| **IOP** `iopscience.iop.org` | 底部 | 右侧「PDF」 | ✅ |
| **PNAS** `pnas.org` | 底部 | 「PDF」 | ✅ |
| **NEJM** `nejm.org` | 底部 | 工具栏「PDF」 | ✅ |
| **IEEE** `ieeexplore.ieee.org` | 底部 | 右侧「PDF」 | ○ |
| **Cambridge / Oxford / T&F / SAGE** | 底部「Accept」 | 工具条「PDF」 | ○ |

### 9.2.1 Wiley 的两个坑（实测）

1. **域名不能换**：`advanced.onlinelibrary.wiley.com/doi/pdfdirect/<doi>?download=true` → 200 + `application/pdf`；
   换成 `onlinelibrary.wiley.com/doi/pdfdirect/...` → **403**。所以拼 pdfdirect 必须用**当前页面的 `location.origin`**。
2. **不要点 `a[href*='/doi/pdf/']`**：那是 403 的旧端点；要点工具条里的 `PDF`（指向 `/doi/epdf/`）。

### 9.3 风控与节奏（今天实测的新情况）

- 同一 IP 短时间内反复自动化访问 **science.org** 会被判风险升高：同样的代码，前几次 12–30 s 自动放行，后来就一直停在「正在进行安全验证」。
  处理：① 让窗口留着人工点一次（profile 会记住 `cf_clearance`）；② 隔一段时间再跑；③ 换 `KB_BROWSER_PROFILE`。
- Nature / MDPI / Frontiers / IOP / BMC 这类不依赖人工，随时可跑。
- 批量建议 **≤5 篇/次**，每篇 60–120 s；跑完先看 `.fetch-skips.json` 再决定要不要 `retry_skipped`。

## 10. 两种运行模式（2026-12-05 收尾）

| 模式 | 开关 | 行为 |
|---|---|---|
| **自己开窗口**（默认） | 无 env | 用持久 profile（`%USERPROFILE%\.kb-rag\browser-profile`）开一个 Edge；**已经在跑就复用**（读 `DevToolsActivePort`），不重复开；跑完不关（`--keep-open`） |
| **接用户真实浏览器** | `KB_BROWSER_CDP=127.0.0.1:9222` | 只在别人已经用 `--remote-debugging-port=9222` 启动的浏览器里新开一个标签页（等于把链接粘进地址栏回车），下完关掉这个标签页，**不关你的浏览器** |

接真实浏览器的两条前提（踩过）：

1. Edge 必须**启动时**就带 `--remote-debugging-port=9222`；已经开着的实例再加参数无效（会 handoff 给老进程）。
2. Edge 的「启动加速 / startup boost」会把带参启动的新进程直接接管掉 → 端口仍然不监听。
   绕法：把 `%LOCALAPPDATA%\Microsoft\Edge\User Data` 复制一份（约 1.1 GB）到
   `%USERPROFILE%\.kb-rag\edge-real`，然后
   `msedge.exe --user-data-dir="%USERPROFILE%\.kb-rag\edge-real" --profile-directory=Default --remote-debugging-port=9222`。
   这份副本带着真实 cookie（同一 Windows 账户可解 DPAPI），实测端口正常监听（Edg/158），
   用完删掉即可（里面有你的登录态）。

## 11. 无人值守原则（2026-12-05 收尾，优先级最高）

**默认不需要任何人参与，也不要人盯着。** 具体落法：

1. `KB_BROWSER_WAIT_HUMAN` 默认改成 **0**：不再为“等人点一下”空转（原来每篇会白等 60 s）。
2. 需要人工过验证的条目（`needs_human`）也**写进 `.fetch-skips.json`**，reason 前缀 `需人工过验证（无人值守未干预）`；
   下一轮直接 `skipped`，不会反复停在那里。
3. 想人工介入时才显式开：`KB_FETCH_RETRY_SKIPPED=1` 或 `retry_skipped=true`，并可设 `KB_BROWSER_WAIT_HUMAN=120`。
4. 批量建议：`KB_FETCH_BROWSER_ATTEMPTS=2`（默认），单次 ≤5 篇，跑完看 `.fetch-skips.json` 与响应里的 `skipped` 计数。

已知结果（诚实记录）：即使用户日常 profile 的 cookie 副本（1.5 GB，含 cf_clearance）去跑，
RSC / APS / AIP / Cell Press 仍然 0/4 —— 说明这几家不是“缺 cookie”，是 Cloudflare 对**这个 IP + 自动化会话**的评分问题。
无人值守的正确姿势是：**接受它们进跳过表**，不要在每轮里反复重试。

## 12. 可通过期刊清单（快照 2026-12-06）

> 数据源：真实下载记录（DOI + 字节数），生成脚本见本节末尾。共 **42 条 / 36 个刊**：HTTP 29、浏览器 13。

### 12.1 纯 HTTP（无需浏览器）

> 下表 DOI 列只保留**出版商前缀**（真实论文标识已在公开发布前脱敏）：前缀决定走哪条解析链，具体哪一篇不影响结论。

| 期刊 | DOI 前缀（占位） | 大小 | 通道 |
|---|---|---|---|
| Angew. Chem. Int. Ed. | `10.1002/…` | 有（未记字节） | crossref |
| Angewandte Chemie | `10.1002/…` | 有（未记字节） | crossref |
| Current Protocols in Nucleic Acid Chemistry | `10.1002/…` | 有（未记字节） | crossref |
| Genome Biology | `10.1186/…` | 388 KB | citation_pdf_url |
| IEEE | `10.1109/…` | 4.94 MB | - |
| Molecules | `10.3390/…` | 1.96 MB | citation_pdf_url |
| Nano Research | `10.1007/…` | 有（未记字节） | citation_pdf_url |
| Nature | `10.1038/…` | 3.99 MB | citation_pdf_url |
| Nature Biotechnology | `10.1038/…` | 10.98 MB | citation_pdf_url |
| Nature Catalysis | `10.1038/…` | 6.94 MB | citation_pdf_url |
| Nature Chemistry | `10.1038/…` | 2.08 MB | citation_pdf_url |
| Nature Communications | `10.1038/…` | 1.80 MB | citation_pdf_url |
| Nature Communications | `10.1038/…` | 2.40 MB | citation_pdf_url |
| Nature Materials | `10.1038/…` | 1.90 MB | citation_pdf_url |
| Nature Methods | `10.1038/…` | 269 KB | citation_pdf_url |
| Nature Nanotechnology | `10.1038/…` | 4.68 MB | citation_pdf_url |
| Nature Protocols | `10.1038/…` | 2.60 MB | citation_pdf_url |
| Nature Reviews Drug Discovery | `10.1038/…` | 2.26 MB | citation_pdf_url |
| Nature Reviews Materials | `10.1038/…` | 5.32 MB | citation_pdf_url |
| Nature Reviews Methods Primers | `10.1038/…` | 5.71 MB | citation_pdf_url |
| Nature Reviews Molecular Cell Biology | `10.1038/…` | 3.30 MB | citation_pdf_url |
| Nature Reviews Neurology | `10.1038/…` | 681 KB | citation_pdf_url |
| Nature Structural & Molecular Biology | `10.1038/…` | 2.21 MB | citation_pdf_url |
| Nature Synthesis | `10.1038/…` | 2.82 MB | citation_pdf_url |
| npj Computational Materials | `10.5555/…` | 6.03 MB | citation_pdf_url |
| Nucleic Acids Research | `10.5555/…` | 51 KB | unpaywall |
| RNA | `10.5555/…` | 892 KB | citation_pdf_url |
| Scientific Reports | `10.5555/…` | 1.33 MB | citation_pdf_url |
| The European Physical Journal Special Topics | `10.5555/…` | 1.49 MB | citation_pdf_url |

### 12.2 必须走浏览器

| 期刊 | 实测 DOI | 大小 | 通道 |
|---|---|---|---|
| Advanced Functional Materials | `10.1002/…` | 3.29 MB | browser |
| Advanced Materials | `10.1002/…` | 4.65 MB | browser |
| Advanced Science | `10.1126/…` | 29.84 MB | browser-native |
| JACS | `10.1021/…` | — | browser-native |
| New England Journal of Medicine | `10.5555/…` | 821 KB | browser |
| PNAS | `10.1073/…` | 821 KB | browser |
| Science | `10.1126/…` | 1.18 MB | browser-native |
| Science | `10.1126/…` | 1.06 MB | browser-native |
| Science | `10.1126/…` | 3.28 MB | browser-native |
| Science | `10.1126/…` | 1.75 MB | browser-native |
| Science | `10.1126/…` | 4.81 MB | browser-native |
| Science Advances | `10.1126/…` | 10.18 MB | browser-native |
| Science Advances | `10.1126/…` | 4.17 MB | browser-native |

### 12.3 仍不通（自动跳过，不阻塞）

Elsevier/ScienceDirect（订阅墙 403 + craft 挑战页）、RSC、APS、AIP、Cell Press（端点需改写）、Cambridge（库内为书籍 DOI）。
这些条目会写进 `<下载目录>/.fetch-skips.json`，reason 前缀 `需人工过验证（无人值守未干预）` 或 `HTTP 403`。

### 12.4 复现

```bash
# 机器可读快照：_e2e/passable_journals.json
# 来源：_e2e/fetch_by_journal_series.json（70 刊）、family_b1.json、log-science-family2.txt、
#       fetch_wiley_engine2/manifest.json、log-repeat-advs.txt（Advanced Science 连跑 4/4）
```
