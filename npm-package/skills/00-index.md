---
name: 00-index
description: 技能索引（随 kb-rag 一起安装）。任何任务开始前先扫这张表：命中左列名字就 skill(<名字>) 载入它，再动手。
---

# 技能索引（先扫表，再动手）

**规则**：任务开始前扫这张表；命中就 `skill(<名字>)` 载入，不要凭记忆复述里面的规则。
这张表由 `tools/sync-skills.mjs` 从 `docs/skills/` 的 front-matter 生成——不要手改。

| skill | 什么时候读它 |
|---|---|
| `dsh-session-forensics` | 从 DSH 会话转录里查"那次到底调了什么/为什么结果不一样"：zstd JSONL 的位置与事件类型、工具调用与返回配对、父子会话关联、GBK 控制台乱码坑；配 tools/ds… |
| `kb-answer-quality` | kb-rag 答案的验收契约：引用块（[n] + ❝ + <cite> + §）、正文上标引注、参考文献块与来源说明逐字照抄、关键数字只引原文句、推断三层标注、quick/deep… |
| `kb-consistency-sweep` | 改一个字段/工具/命令后，把散落在提示层、工具描述、MCP、4 份 README、7 份 docs、manifest、测试里的同一句话一次扫干净；含"哪句话会同时过期"的同步矩阵与… |
| `kb-depth-router` | 检索深度的逐题路由：quick 与 deep 不是会话开关，而是每次调用自己选；按问题类型给判据表（定位 / 事实单点 / 数值判据 / 综述对比 / 冲突排查），含 quick→… |
| `kb-download-worker` | 把论文下载从主 agent 卸载到子代理的协议：主 agent 用 kb_queue add 投递（立即返回）继续干活，子代理用 kb_queue run 排干并入库，回主 age… |
| `kb-fetch-browser` | 用真实浏览器下载论文 PDF（DOI/arXiv）：过 Cloudflare、点 cookie 横幅、点红色 PDF 图标、点 View PDF 后从新标签页抓字节；含按期刊系列的… |
| `kb-fetch-manual-curation` | kb_fetch 遇到"自动化过不去"的期刊时的人工矫正协议：判断该跳过还是该问人、怎么问（一句话模板）、怎么把人的答复固化成 HOST_RECIPES 与技能表、怎么验证并回写 |
| `kb-host-adapter` | 给 kb-rag 再加一个宿主适配（Cherry Studio / Windsurf / Trae / Zed…）：判 host-cli 还是 files（后续无插件 CLI 宿主… |
| `kb-library-diagnosis` | 诊断「入库报新增 N 但 kb_stats 没变 / kb_stats 一直转圈 / 两个会话库内容不同 / 入库成功却搜不到」：先对齐库根，再判队列阻塞，最后才动数据；含禁用 t… |
| `kb-metadata-repair` | 修「期刊未记录 / 年份未记录 / 书被当成论文 / filters.journal 零命中」的元数据决策树：classify（离线）→ meta_fix（Crossref）→ m… |
| `kb-onboarding-only-dsh` | 只有 DSH、没有现成 Python 环境的机器上把 kb-rag 跑起来：解释器解析顺序、专用 venv、python.txt、模型下载（1.15 GiB，镜像优先）、/kb s… |
| `kb-paper` | 以本地 kb-rag 知识库为唯一文献证据源，把一篇稿子从立项推进到交付的分阶段流水线： 立项 → 文献底座 → 证据卡 → 论证结构 → 起草 → 润色 → 审计 → 交付。每条… |
| `kb-release` | kb-rag 发版收口清单：版本号真源对齐、双份引擎逐字节、全量测试闸门、npm pack 后 143 文件核对（含 15 份 skills/）、公开仓库脱敏扫描、minimumR… |
| `kb-test-contribution` | 给 kb-rag 加断言/加套件的规矩：SUITE 元信息、ctx API、免模型夹具、五条守卫、跑法与报告落点；含 EOL/联网/改工作树三个实测坑 |
