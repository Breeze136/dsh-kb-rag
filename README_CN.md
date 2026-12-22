<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/cover-zh-dark.png">
    <img src="docs/assets/brand/cover-zh-light.png" width="880"
         alt="kb-rag 封面：本地文献知识库，段落级溯源">
  </picture>
</p>

# kb-rag：本地文献 RAG 系统 —— 答案保留章节、页码与 DOI，来源含图时返回原始插图

[![npm version](https://img.shields.io/npm/v/dsh-kb-rag)](https://www.npmjs.com/package/dsh-kb-rag)
[![npm downloads](https://img.shields.io/npm/dm/dsh-kb-rag)](https://www.npmjs.com/package/dsh-kb-rag)
[![GitHub release](https://img.shields.io/github/v/release/Breeze136/dsh-kb-rag)](https://github.com/Breeze136/dsh-kb-rag/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](./README.md) | **中文**

kb-rag 是一个本地运行、离线优先的文献检索增强生成（RAG）系统。

它把 PDF 文件夹或 Zotero 文库转换成私有、可检索的本地知识库，可作为 **DSH** 插件或 **MCP**
服务器使用。每条答案都会标注来源文献、期刊、年份、DOI、章节与 PDF 页码，并给出对应的原句与上下文段落；
来源文献有插图时，答案会直接附上原图（需要某篇全部插图可用 `kb_figures`）。

整个流程都在本机完成：文献不上传，检索时不调用模型 API，文库副本也不会保存到远端。首次运行需下载约 **1.15 GiB** 的本地模型；此后检索与入库均可离线进行。

---

## 演示

下面演示三个典型流程。示例语料为石墨烯文献；界面里显示的数值是示意数据。

<p align="center">
  <img src="docs/assets/promo/motion/quick-deep-zh.svg" width="1000"
       alt="动画：同一个问题，左侧 quick 快速给一句话，右侧 deep 增加精排、引文链与关联文献，最后收束到同一句结论。">
</p>
<p align="center"><sub><b>图 1.</b> 同一查询的两种深度。<code>quick</code> 快速给出一句答案；<code>deep</code> 增加精排、引文链与关联文献；两者可交替使用，前一轮的结果决定下一轮的问题与检索词（图中答案与数值为示意；耗时为 CPU、模型已缓存、库内 248 篇 / 20,760 块下的本机实测）。</sub></p>

<p align="center">
  <img src="docs/assets/promo/motion/evidence-quote-zh.svg" width="1000"
       alt="动画：答案里的数字与来源原句、上下文及章节页码的对应关系。">
</p>
<p align="center"><sub><b>图 2.</b> 数值答案的出处。所报数值可追溯到来源原句，并附上下文段落、章节、页码与 DOI。</sub></p>

<p align="center">
  <img src="docs/assets/promo/motion/gap-fill-zh.svg" width="1000"
       alt="动画：库内无命中，转去公开网络找库外候选，下载并入库一篇，再检索命中并作答。">
</p>
<p align="center"><sub><b>图 3.</b> 文献库扩展。库内没有的文献，经公开书目源检索、下载、入库后参与检索。</sub></p>

---

## 为什么需要 kb-rag

写综述时，你记得某篇论文里有一个具体数字，却往往说不清是哪一篇、在第几页，以及它是作者实测还是推断。把这个句子写进稿子时，该保留「约」「可达」还是「平均」？这些边界，正是通用模型最容易含糊过去的地方。

通用模型不索引你的文库，也不跨会话保留内容；云端 PDF 助手把文献送到远端。kb-rag 把文库留在本机，检索不调用模型 API；引文、页码、DOI 与插图取自来源文献，模型只负责生成正文。

---

## 核心能力

kb-rag 的流程分三步，每一步都能单独用，也可以连起来：

| 工作流 | 你做什么 | 得到什么 |
|---|---|---|
| **01　建立本地文库** | 导入 PDF 文件夹或 Zotero 附件，增量更新 | 一份可在本机检索的索引 |
| **02　回到原文核证据** | 跨论文比较数值、单位、条件与限定词 | 带出处的原句与文献对照表 |
| **03　把证据写进稿子** | 补库、整理文献，按需用 `kb-paper` 关联论断与证据 | 证据卡、提纲与可复核的分节草稿 |

另外还能做这些：

- **全库检索**：一次查询覆盖整个索引文库，而不是只看单篇文档。
- **论断核验**：每条答案保留所依据的原句；核验步骤给出四种判定：数值命中、作者推断、数值不一致、库内缺失。
- **插图获取**：来源文献有插图时，答案会带回原图及图注。
- **文献库扩展**：库里没有的文献，可以从公开文献源检索、下载、入库，再用于查询。
- **本地保存**：文库保存在本机目录（SQLite 索引与插图文件），可复制、备份或删除。

---

## 系统概览

<p align="center">
  <img src="docs/assets/promo/github/pipeline-zh.svg" width="1000"
       alt="kb-rag 流程示意：PDF 与 Zotero 在本机建库，混合检索取证据，模型据证据作答，最后交付到 DSH、MCP 或自包含 HTML。">
</p>
<p align="center"><sub><b>图 4.</b> 建库与检索流程。文献在本机完成解析与嵌入；检索阶段结合词法与稠密表示；答案由检索到的段落生成。</sub></p>

建库只需执行一次，之后查询都在本机完成。检索时先做词法与稠密混合召回，再对候选段落重排，最后由语言模型根据检索到的段落生成正文。

`deep` 的耗时主要在本地精排，随精排候选数增长；上述耗时数字来自本机实测的固定文库规模，不宜
据此外推更大的文库。

---

## 它会自动做什么

把目标说出来就行，比如「把这个方向的文献补齐，数字核一遍，写成开题报告」。在 DSH、Codex 或 Claude Code 里，它会自己往下走：先查库，库里缺的就去找、去补，补完再核对，最后成稿；中间用哪些 `kb_*` 工具，由它自己挑。

| 它会自动做 | 用到的工具 | 卡住时会怎样 |
|---|---|---|
| 判断库里有没有 | `kb_search` / `kb_rag` | 判定为无关就明说「库内无」，进入下一步 |
| 找库外候选 | `kb_web` | 只返回元数据；连不上就报是哪个源失败 |
| 取全文 | `kb_fetch` | 付费墙、无 OA、反爬 → 报原因并跳过 |
| 入库 | `kb_ingest` | 解析失败记 `error`，空壳文件记 `rejected`；超过阈值（默认 25 篇，首次入库为 1 篇）自动转后台并给 `job_id` |
| 再查一次 | `kb_search` / `kb_rag` | 仍无命中就写「库内无」，不拿相邻文献凑 |
| 核数字 | `kb_verify` | `author_claim` 降级表述，`mismatch` 并列两个值 |
| 成稿 | `kb_rag`（`answer`）/ `kb-paper` | 证据不足的论断留在草稿里标「待补」 |

> `kb-paper` 是随包安装的会话 skill，不是 `kb_*` 工具。

---

## 证据核验

<p align="center">
  <img src="docs/assets/promo/github/verify-zh.svg" width="1000"
       alt="一条论断对照四种判定：数值命中、作者推断、数值不一致、库内缺失；下面给出作为依据的原句和位置。">
</p>
<p align="center"><sub><b>图 5.</b> 证据核验。一条论断会得到四种判定之一，并附上判定所依据的原句。</sub></p>

把一条论断交给 `kb_verify`，它会给出四种判定之一：数值命中、作者推断、数值不一致、库内缺失；同时给出判定所依据的原句。写进论文、基金申请书或演示文稿之前，先用它核一遍。

下面三个例子：

| 传给 `kb_verify` 的 claim | 返回 | 判定说明 |
|---|---|---|
| 石墨烯薄膜尺寸 `up to 10 µm` | `matched` | 数值命中；限定词不参与判定 |
| 石墨烯薄膜尺寸 `averaged 10 µm` | `matched` | 原句没有给出平均值 |
| 石墨烯薄膜尺寸 `up to 11 µm` | `mismatch` | 与原句数值不符 |

`matched` 只说明数值对上了，不能证明整句成立——它不判断限定词、条件与语境。
写进论文前，请回到 PDF 核对页码、章节与限定词。

<sub>示意 · 占位数据（`Author A; Author B · Carbon · 2024 · 10.5555/12345678`）。</sub>

---

## 文库组织

<p align="center">
  <img src="docs/assets/promo/motion/library-tree-zh.svg" width="1000"
       alt="动画：未归类文献飞进四个领域目录，右侧生成 index.csv 与可搜索的 catalog 页面。">
</p>
<p align="center"><sub><b>图 6.</b> 文库组织。文献被归入领域目录，并生成 CSV 索引与可检索目录页。</sub></p>

一条命令可以把同一批文献归入领域目录，并生成 CSV 索引与可检索目录页。

---

## 怎么问，答案更准

问的时候，把这三件事说一下：

1. **需求类型**：实验方法查询、查阅陌生方向的文献、写开题报告，还是准备组会。
2. **范围**：全库、某个文件夹还是单篇；库内没有时要不要去库外找。如果已知库里没有，直接说。
3. **判据**：什么算合格，例如「只要 `matched` 的数」「必须给页码」「引文要带原句和上下文」「要跨论文对照」。

工具层对应 `kb_search` / `kb_rag` 的 `filters.path_prefix`（文件夹/文件）与 `filters.doc_id`
（单篇）；检索结果现在带 `doc_id` / `seq`，下一轮可以只在这几篇里回读。

> `kb_search`、`kb_verify` 这些名字写不写都行：装了 skill 之后，它会按任务自己选工具；写出来只是省得它多试一步。

---

## 典型使用场景

kb-rag 用来处理研究中的常见任务：在大批文献里找段落、数值或插图，并核对出处。

| 场景 | 可以这样问 | 会得到什么 |
|---|---|---|
| 文献综述 | 「库内哪些研究比较了铜基底 CVD 石墨烯的预处理？」 | 相关段落与已报告的分歧，便于确定精读范围。 |
| 论文写作 | 「这一段里的三个数值，逐条找出来源，并确认原文是实测还是推断。」 | 每个数字带判定、章节、页码与 DOI。 |
| 插图复用 | 「请提供该论文 Fig. 2 的原始图像及其图注。」 | 原图与图注，可直接复用。 |
| 审稿答复 | 「找出三篇支持或反驳该结论的文献段落。」 | 带页码和原文段落的引文。 |

另外四类长一点的任务：

- **文献库扩展（库里没有的，先补再答）**：先试 `kb_search` / `kb_rag`。库里答不上来，就明确说「库内无」；再用 `kb_web` 找候选、`kb_fetch` 取全文、`kb_ingest` 入库，然后重新查一次。需要归档时再用 `kb_library`。
- **方案与参数（把文献里的条件整理成能排实验的表）**：用 `kb_rag(depth="deep", template="compare")` 出一张对比表，再用 `kb_verify` 逐条核对。只有 `matched`、且限定词和条件都核对过的数，才放进「推荐起点」；`author_claim` 单独列为参考。数值冲突就并列写出来，不取平均；文献没覆盖到的条件标成「待验证」。
- **开题（时间不够时先要一份站得住的方案）**：先用 `review` 模板整理一份带引文的现状，再往下接技术路线、关键参数表和缺口清单。预实验、跨体系外推都标「待验证」；库里没有的文献不引用。
- **组会（半小时内把可能被问到的过一遍）**：用 `review` 搭主线，用 `kb_verify` 核对要报的数字，用 `dispute` 找分歧；再自己拟三个最可能被问到的问题，把答不上来的问题记成缺口。

---

## 方案对比

| 维度 | 通用聊天 | 云端 PDF 助手 | kb-rag |
|---|---|---|---|
| 全库检索 | 否 | 每次上传 | 是，单一本地索引 |
| 页码与 DOI 引用 | 缺失或编造 | 部分支持 | 由解析后的 PDF 生成 |
| 证据与作者论断的区分 | 否 | 否 | 给出判定和所依据的原句 |
| 响应中的原始插图 | 否 | 部分支持 | 从本地存储读取 |
| 文献是否保留在本机 | — | 否 | **是** |

---

## 写作流水线

随 kb-rag 安装的 `kb-paper` skill（`<DSH_HOME>/skills/kb-paper/`）负责下面的写作流程：

| 阶段 | 产出 |
|---|---|
| 证据 | 论断级证据卡，每条附核验判定 |
| 论证 | claim 映射表与逐节提纲 |
| 起草 | 仅使用映射内 claim 的分节草稿 |
| 审计 | 引文、统计、审阅与一致性检查 |
| 交付 | 带 Zotero 域的 Word 成稿（需 `--with-paper` 安装 `python-docx`） |

流水线与闸门见 [docs/PAPER_CN.md](docs/PAPER_CN.md)；其 Python 依赖（闸门用 `PyYAML`，Word 交付用
`python-docx`）通过 `--with-paper` 装入：

```bash
npx dsh-kb-rag install --agent codex --with-paper
```

默认安装不包含这些依赖；检索与问答不受影响。

---

## 配置要求

没有硬性下限；能用 Python 的机器都能跑，区别主要在速度。下面按日常使用给一组参考：

| 项目 | 最低 / 可用 | 建议 |
|---|---|---|
| 系统 | Windows 10/11 x64 | — |
| 宿主 | DSH 桌面 0.2.1+（0.3.0-rc.2 实测）；走 MCP 或命令行时只需要 Python | — |
| CPU | 近年的 4 核 | — |
| 内存 | 8 GB（安装器低于 8 GB 会提示，但仍可继续） | 16 GB |
| 磁盘 | 约 5 GB 可用空间（模型约 1.2 GB；CPU 依赖约 2–3 GB；CUDA 版 torch 另加 2–3 GB；索引随文库增长，约 90 MB / 2 万块） | 按文献库另留 |
| GPU | 不需要 | CUDA、4 GB+ 显存（8 GB 更宽裕） |

- Python 3.10+；Node 18+ 只有安装器需要，引擎本身不需要。只用 MCP 或命令行时不需要 DSH。
- `quick` 只需嵌入模型（约 95 MB）；`deep` 才会加载重排模型（约 1.1 GB）。
- 通过网络安装时需要下载依赖和两个模型。Windows 加速安装版预置 71 个 wheel（PyTorch、NumPy、FAISS、sentence-transformers、Pillow 等）和两个模型；首次安装只需联网下载 PyMuPDF 及其独占依赖共 8 个 wheel（约 80 MB），优先走国内镜像。说明见 [快速上手](QUICKSTART.md)。

---

## 安装

**DSH 桌面端。** 1.7.2 的安装流程见 [快速上手](QUICKSTART.md)。安装并启用 `dsh-kb-rag@1.7.2` 插件，重启 DSH，在新会话输入 `/kb setup`。后台任务会一次装齐依赖和两个模型，验收通过后再导入第一篇 PDF；完整说明见 [安装文档](docs/INSTALL.md)。

**数据放在哪。** 1.7.2 起默认一台电脑一个数据根：库在 `<data_root>/kb`，模型缓存在 `<data_root>/models/huggingface/hub`；Windows 优先推荐剩余空间最大的非系统固定盘（如 `D:\kb-rag-data`），否则 `%LOCALAPPDATA%\kb-rag\data`。指针是 `%LOCALAPPDATA%\kb-rag\config.json`，DSH / MCP / CLI 共用；可用 `python kb_engine.py root show '{}'` 或 DSH 的 `/kb status` 查看。旧工作区 `.kb` 与旧 `~/.kb-rag` 不自动扫描/合并：用 `KB_RAG_ROOT`、`config.json` 的 `kb_root` 或单次 `kb_root` 显式指回即可；`HF_HUB_CACHE` / `HF_HOME` 仍优先于配置的模型缓存。
升级前请先读 [升级到 1.7.2](docs/UPGRADE-1.7.2.md)：旧库与旧模型缓存不会自动沿用，升级后先确认库根与缓存再入库。

**Codex / Claude Code。**

```bash
npx dsh-kb-rag install --agent codex        # 或 claude-code
```

**懒人自动化安装。** 把 [docs/INSTALL-PROMPT.md](docs/INSTALL-PROMPT.md) 中的提示词整段发给宿主，让它照做，并告诉你跳过了哪些组件。已使用 1.6.8 的文库无需重新入库（升级只做 schema 加法）；插图不在升级时自动抽取，可用 `kb_figures({all: true})` 或对同一路径重跑 `kb_ingest` 补齐，详见 [docs/UPGRADE-1.7.0.md](docs/UPGRADE-1.7.0.md) §5。

---

## 使用指南

日常用的时候，直接说任务就行。想试一个新方法又不知道从哪下手时，把课题背景和当前进展说清楚，再告诉它你要什么：

> [我在做 <课题>，研究内容是……，研究策略是……。现在要尝试一个新方法，还没有头绪：帮我检索哪些条件靠谱，附上具体实验参数和相关插图；最后定下实验参数的那篇文献，我要亲自核对。]

- **记录当前进展**：把非涉密的实验进展写进工作区里你自己创建的 Markdown 文件（名称随意，例如 `PROGRESS.md`），需要时让模型读这个文件。
- **命令**：`/kb setup` 执行完整安装和检索验收，`/kb status` 查看状态；`/kb on`、`/kb off`、`/kb policy`、`/kb format`、`/kb scope`、`/kb strict`、`/kb thorough`、`/kb save` 这些日常基本用不到。
- **本地调用日志（可选）**：设置 `KB_CALL_LOG=1` 后，引擎把每条顶层命令记录为一行紧凑 CSV（约 25 B，只含时间/来源/命令/状态/耗时），写入用户本地目录；默认关闭，不记录查询、参数或文档内容。路径、容量与隐私边界见 [docs/TECHNICAL.md](docs/TECHNICAL.md) §9.7。

---

## 技术附录

工具接口、测试、性能实测、库结构、限制、输出规范与检索用词记录于
[docs/APPENDIX_CN.md](docs/APPENDIX_CN.md)。安装、架构与排障文档：
[docs/INSTALL.md](docs/INSTALL.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

实测条件：Windows 10/11 x64，DSH 桌面 0.2.1+（0.3.0-rc.2 实测），CPU 推理（GPU 可加速）；248 篇 / 20,760 块下 quick 0.33–0.38 s、deep 1.4–1.9 s。关键字匹配在内存，几十万块以上需要扩展（见 [docs/TECHNICAL.md](docs/TECHNICAL.md) §14）。

---

## 联系与许可

缺陷报告与功能请求：[GitHub Issues](https://github.com/Breeze136/dsh-kb-rag/issues)。
安全问题：见 [SECURITY.md](SECURITY.md)。

项目采用 [MIT 许可](LICENSE)。运行时下载的 `BAAI/bge-*` 模型遵循各自的许可协议。
