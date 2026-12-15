---
description: 在 kb-rag 本地文献知识库里检索并带 DOI 引用作答（查事实用 kb_search，要综合用 kb_rag，写数字前用 kb_verify）
argument-hint: <问题，例如：石墨烯在铜箔上的成核温度是多少>
allowed-tools: mcp__kb-rag__kb_search, mcp__kb-rag__kb_rag, mcp__kb-rag__kb_verify, mcp__kb-rag__kb_stats
---

用户的问题是：$ARGUMENTS

按下面四步回答，不要跳步，也不要用常识代替检索结果。

1. **把问题转成检索词**：翻成英文术语串，3–12 个词，结构「材料/体系 + 方法/工艺 + 性质/表征」。
   例：`graphene CVD copper foil nucleation temperature`。中文整句会让 BM25 关键词路空转，不要直接用。
   年份 / 作者 / 章节放过滤参数（`authors` / `title` / `year` / `section`），不要塞进 query。
   `journal` 过滤通常零命中，别用。

2. **选一个检索工具**（二选一，别两个都跑）：
   - 只要一个事实、数值、术语 → `kb_search(query=..., depth="quick")`；
   - 要背景、要跨文献综合、要综述 → `kb_rag(query=..., depth="deep")`。
   零命中时先 `kb_stats()` 确认库里有没有东西、路径对不对，再决定是换个检索词还是告诉用户库里没有。

3. **写数字先核对**：答案里要出现温度 / 配比 / 时间 / 尺寸时，把你打算写的那句话丢进
   `kb_verify(claims=[...])`，按 verdict 落笔——`matched` 可当原文陈述引用；`author_claim` 只能写
   「作者推断 / 作者预期」；`mismatch` 并列各来源数值、不取平均；`not_found` 写「库内无数据」、不给数字。

4. **按引用格式作答**：每条事实后跟 `[文献标题, 年份](https://doi.org/DOI)`；标题超 40 字截断加「…」，
   年份缺失写「年份未记录」；**没有 DOI 就写纯文本**`（标题, 年份, 文件名）`，绝不编造 DOI、卷页、期刊名。
   来源列表放最后。库里确实没有时，明确说「库内没有关于 X 的资料」，并给出补库出口
   （`kb_fetch` 按 DOI 下载 + `kb_ingest` 入库），不要用库外常识冒充引用。
