---
name: kb-fetch-manual-curation
description: kb_fetch 遇到"自动化过不去"的期刊时的人工矫正协议：判断该跳过还是该问人、怎么问（一句话模板）、怎么把人的答复固化成 HOST_RECIPES 与技能表、怎么验证并回写
whenToUse: kb_fetch 下载失败且错误属于 人机验证/403/HTML 非 PDF/端点改写未命中；或用户反馈"某期刊其实能下"；或要给某个特殊期刊补一条配方
role: tool-use
enabled: true
dsh: true
---

# 特殊期刊的人工矫正协议（给 agent 用）

配套技能：`kb-fetch-browser`（通道机制、环境变量、逐刊步骤表）。
本文件只解决一件事：**自动化过不去时，agent 怎么判断、怎么问、怎么把人的答案变成代码**。

## 0. 总原则

1. **默认无人值守**：能跳过就跳过，不要为了一个期刊反复重试或要求人盯着。
2. **只在"人类一句话就能解决"时才问**，且**一次问清、给出默认动作**（不回答也能继续）。
3. **人的每个答复都必须落成代码**（`HOST_RECIPES` 或 URL 改写规则），否则下次还是失败。
4. **失败原文必须贴出来**：`needs_human` / 403 / HTML 三种要分清，别用一句"下不了"概括。

## 1. 先分类：决定"跳过"还是"问人"

看浏览器通道返回的 `error`（在 `.browser-results.jsonl` 或响应 `files[].error`）：

| error 关键字 | 类别 | agent 默认动作 |
|---|---|---|
| `人机验证未通过` + 页面是「请稍候…正在进行安全验证」且**无勾选框** | 托管式验证被风控 | **跳过**（记 `需人工过验证（无人值守未干预）`）。除非用户明确要求某篇必须拿到 |
| `人机验证未通过` + 页面**有勾选框**（Turnstile widget 300×65） | 交互式验证 | 先自动点（DOM 穿透 → iframe 盒模型 → `(x+30, y+h/2)`）；点了判失败 → **跳过** |
| `取 PDF 失败：HTTP 403` | 订阅墙或端点拒绝 | **跳过**，并注明"403：需订阅/端点拒绝" |
| `出版商返回 HTML 而非 PDF` | 端点没命中（需要改写规则） | **值得问人**：让他说一下"点哪个按钮" |
| `落地页没有 citation_pdf_url / PDF 链接 / 下载按钮` | 选择器没命中 / 页面结构不同 | **值得问人**：让他给按钮位置 |
| `无任何可下载源（无 OA）` | 真的没有免费版 | **跳过** |

判断"有没有复选框"只需一条 CDP 探针：

```bash
node _e2e/probe_turnstile.mjs "<落地页 URL>" _e2e/shots/probe.png
# widget: {...}  → 有框，可点
# widget: null   → 托管式，只能等/跳过
```

## 2. 问人的模板（一句话，带默认动作）

只问一句，给 2–3 个选项 + 默认值；**不问"你想怎么办"这种开放问题**：

> 「`<期刊>` 的 `<DOI>` 自动下载失败：`<error 原文截断 60 字>`。
> 麻烦你在自己浏览器里打开 `https://doi.org/<DOI>`，告诉我 PDF 是怎么点出来的（例如"先点全部接受，再点右上角 PDF 图标"）。
> 不回我就按**跳过**处理（记进 `.fetch-skips.json`，需要时 `retry_skipped=true` 重试）。"

拿到答复后**立刻**做三件事（不要只回一句"好的"）：
1. 把步骤写进 `HOST_RECIPES`（见 §3）；
2. 跑一次单篇验证（见 §4）；
3. 更新 `kb-fetch-browser.md` §9.2 的那一行（✅/○ + 位置描述）。

## 3. 把答复固化成代码

### 3.1 加/改点击配方（`tools/doi_pdf_browser.mjs` → `HOST_RECIPES`）

```js
"pubs.example.org": {
  // ① cookie 同意：优先用稳定 id，没有就用文字匹配（脚本会回落）
  consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
  // ② PDF 入口：按“人说的位置”写选择器，越宽越好（出版社改版频繁）
  pdf: ["a[aria-label='PDF']", "a[href*='/doi/pdf/']", "a[title*='PDF' i]"],
},
```

规则：
- 域名用**后缀匹配**（`advanced.onlinelibrary.wiley.com` 会命中 `onlinelibrary.wiley.com`）。
- 选择器要**宽**：id 变了还有 aria-label 兜底；别只写一个 class。
- 千万不要把「会 403 的端点」写进 `pdf`（Wiley 的 `/doi/pdf/` 就是坑，要 `/doi/epdf/`）。

### 3.2 加 URL 改写（同文件，`pdfUrl` 决定后的 rewrite 段）

适用于"点进去是阅读器/中间页，真文件在另一个地址"：

```js
// Wiley 例子：epdf 阅读器 → pdfdirect
if (/wiley\.com$/.test(new URL(origin).hostname)) {
  pdfUrl = `${origin}/doi/pdfdirect/${d}?download=true`;   // 必须用当前页面 origin
}
```

先用探针确认真实端点（**不要猜**）：

```bash
node _e2e/try_pdf_candidates.mjs epdf      # 对当前打开的页面试几个候选地址，报 status/ct/bytes
```

### 3.3 更新技能表

`docs/skills/kb-fetch-browser.md` §9.2 对应行改成：

```
| **期刊名** `host` | ① cookie：位置+文字 | ② PDF：位置+文字（aria-label/文字/图标） | ✅ 实测 N B |
```

改完同步生效副本：`cp docs/skills/kb-fetch-browser.md ~/.dsh/skills/kb-fetch-browser.md`。

## 4. 验证（必须做，别口头结案）

```bash
# 单篇、开调试、看每一步
KB_BROWSER_DEBUG=1 node tools/doi_pdf_browser.mjs --out _e2e/fetch_verify --timeout 60 <DOI>
```

合格标准：`{"ok":true, "bytes":<合理大小>, "via":"browser-native|browser-tab-capture|browser-download"}`，
并且 `%PDF-` 开头（脚本已校验）。落盘后 `kb_ingest` 能解析出标题/页数才算真通。

## 5. 记录与回滚

- 每次矫正都写进 `reports/CONSOLIDATION-REPORT.md` 的对应小节（含时间、DOI、字节数、错误原文）；
- 配方改动只影响该域名，出问题就把那条 `HOST_RECIPES` 删掉即可回滚（通用匹配仍在）；
- 跳过表 `<下载目录>/.fetch-skips.json` 可按 DOI 删除单条，或用 `retry_skipped=true` 无视。

## 6. 已知需要人工矫正的期刊（持续更新）

| 期刊/域 | 现状 | 人工能解决吗 | 备注 |
|---|---|---|---|
| RSC `pubs.rsc.org` | 托管式验证，点也判失败 | ❌ 换 IP/冷却后可能自己过 | 别反复重试，会拉低评分 |
| APS `journals.aps.org` | 验证过了但 PDF 403 | ⚠️ 有订阅才行 | 改写 `/pdf/<doi>` 已实现 |
| AIP `pubs.aip.org` | 同 RSC | ❌ | — |
| Cell Press `cell.com` | 返回 HTML | ✅ **需要**：让人说"Download PDF 在哪" | 已加 `/action/showPdf?pii=` 改写，待验证 |
| Elsevier `sciencedirect.com` | `/pdfft` 返回 craft 挑战页 | ✅ **需要**：订阅 + 人工过一次 | 见 `kb-fetch-browser` §15.6/§16 |
| Wiley `*.onlinelibrary.wiley.com` | 已通 | — | `pdfdirect` + 页面 origin |
| Science 系列 `science.org` | Cloudflare 挑战 / 403 | ✅ **需要**：先在持久浏览器 profile 手动登录一次（www.science.org → Sign in → 机构登录） | 同一 profile 记住会话；失败信息里会提示 |
| Cambridge `cambridge.org` | 库内是书籍 DOI（`10.5555/12345682`） | ⚠️ 书没有 PDF | 换期刊文章 DOI 再测 |

## 7. 一句话总结

**能自动就自动，不能自动就跳过；只有当"人说一句就能补上选择器"时才问，问完必须落成代码并验证。**
