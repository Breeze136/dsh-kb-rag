# 智能体 kb-rag 输出格式建议（v3）

> 变更目标：**去掉回答末尾的"点击原文打开"区块**；将"补充建议"升级为**引文关联建议**——
> 从回答所用证据的**正文引文标记 [n]** 出发，回溯该文献的参考文献列表，把被引文献推荐给用户，
> 并明确标注**出自哪一篇文献的哪一条引文**；同时**证据引用精确到文献中的第几段**。
> 状态：**已按方案 A + 段落列 + 页码锚点实施并通过引擎级实测**（schema v3：段落列 + PDF 页码列；
> References 保留、检索透传、引文解析、页码跳页）；**Nature 上标角标识别 + 三级 References
> 检测 + 引文关联库内匹配已实施**，三层渲染（MCP / DSH 插件 / npm 包）统一输出引文块与
> 「[库内]」标记行。检测局限见 §5/§7。

---

## 1. 变更点一览

| 项 | 现状（v1） | 建议（v2） |
|---|---|---|
| 回答末尾 | 1) "关联文献（可作补充建议）"（元数据相似）2) "点击原文打开"链接区块 | **删除"点击原文打开"区块**；"补充建议"改为**引文关联建议** |
| 补充建议来源 | 库内同作者/同期刊/近年代/主题相似的**库内文献** | 检索证据**正文中实际引用的文献**（含库内与库外） |
| 出处标注 | 推荐理由（同作者/同期刊…） | **"出自 <证据文献名> 的引文 [n]"**，精确到条 |
| **证据位置（段落号）** | 无 | **隐式元数据**：`section` + `para_start/para_end` 只进工具 JSON，**正常回答不显示**；仅在"点开文献细看 / 用户追问'这句在文献哪里'"时按需暴露或用于定位 |
| 打开方式 | 末尾堆叠 zotero:// 桥接链接 | 不堆叠；需要时在单条建议上保留一个可点击入口（可选） |

保留不变：证据引用格式（DOI markdown 链接 / 无 DOI 文件名）、[n] 标注、严格模式、库外常识标注、检索说明。

**设计原则：平时不打扰，需要时精准。** 段落号/章节是"打开文献"时才用的辅助信息，默认不进入回答正文，避免引用噪音。

---

## 2. 查询/详细双模式（depth）

两个检索入口的默认深度不同，显式传参永远优先：

| | quick（查询模式·快查） | deep（详细模式） |
|---|---|---|
| 场景 | 用户就是要查个信息：文献数据、术语、事实 | 用户不了解领域、要背景与跨文献综合 |
| 默认入口 | `kb_search`（查信息入口） | `kb_rag`（问答入口） |
| 精排（bge-reranker） | 关 | 开 |
| 引文链 / 关联文献 | 关 | 开 |
| top_k / snippet | 3 / 300 | 5（search）3（rag）/ 400–600 |
| guidance | 直接给答案并标来源，不展开背景 | 综合多篇展开说明，给出背景与脉络 |
| 实测时延 | ~34ms（无模型推理） | ~4.3s（首次精排含模型加载） |

- 深度不做会话设置（2026-12-07 起）：每次调用用 `depth=quick|deep` 自己选，缺省 quick；
  会话开场只询问范围，没有「回答深度」这一题。
- quick 的渲染尾注提示："已省略精排与引文链/关联文献；需要深入背景时用 depth=deep 重查"——
  给 agent 一个升级路径，而不是死胡同。
- 缓存 key 已含 depth 相关参数（top_k/snippet/rerank/related），quick/deep 自动隔离。

## 3. 新输出结构（模板）

```
## <回答正文>

每句事实后标注证据编号 [n]（对应 evidence 下标）；**正文不带段落号**。
多源冲突分别列出；资料不足明确说"根据现有资料无法回答"。

*（可选一行）检索说明：混合检索 · 精排 BAAI/bge-reranker-base · 命中 N 块*

**补充建议（按来源分三列，哪列为空就整列省略，全空整块省略）**
**库内可查（循引文找到）**
- <《被引文献标题》(作者, 年份)> —— 被 [证据编号] 的引文 Ref k 引用；已在库内，可直接对其提问
**建议补库（循引文发现）**
- <被引文献作者, 年份, 标题/期刊> —— 被 [证据编号] 的 Ref k 引用，尚不在库内（可用 Ref k 定位下载）
**相关文献**
- <相关文献>(作者, 年份, 期刊) —— 同作者/同期刊/主题相似（元数据相似，无引文关系）

规则：每条推荐的理由必须写明属于哪种；引文关联的两列必须带关系链（谁引谁、Ref 编号），
不得与元数据相似的相关文献混列；若全部证据均无可用引文，前两列省略。

*（严格模式）仅基于证据作答；证据不足不补充库外知识。
（非严格模式）库外常识补充处标注"非库内知识"。*
```

### 定位锚点：页码优先（隐式，按需暴露）

- **页码 = 首选锚点**（PDF 物理页码，1 基）：两栏/扫描排版 PDF 也可靠，用于
  `zotero://open-pdf/library/items/<key>?page=N` 一键跳页。段落号仅作降级辅助
  （两栏 PDF 文本层段落被合并时段号不可靠，实测 Nature 类论文全文仅 ~8 段）。
- **平时**：回答正文不显示页码/段号——零噪音。
- **打开文献细看时**：证据卡片携带 `§<section> · p.<页码>`（可折叠/悬浮），或直接
  Zotero 跳页（`?page=N`，Zotero 7 支持）。
- **追问时**：用户问"这句话在文献哪里？"→ agent 读证据 JSON 的 `page` 字段回答，
  例如："出自 [3]（Author A et al. 2024, Carbon）的 §Results · p.4"。
- **数据支持**：`chunks` 表 `page_start/page_end`（schema v3），来自 read_document
  的 `meta['_paras']` 段落→页码映射；检索结果/evidence 带 `page` 字段。
  txt/md/docx 与旧数据无页码（NULL）→ 降级为仅章节。

### 示例（完整推演，v2 页码版）

> 下面用一组**中性示例数据**演示输出形态（作者/期刊/DOI 均为占位，非真实文献）。
>
> 问：化学气相沉积中石墨烯在铜基底上如何生长？这个结论能在原文哪里找到？
>
> **工具返回（MCP 渲染，agent 可见）：**
>
> ```
> **知识库来源 Top-2**
> 混合检索 · 精排 BAAI/bge-reranker-base · 386ms
>
> 1. [Chemical vapour deposition of graphene on copper substrates](https://doi.org/10.0000/example.2024.001) — Author A; Author B · 2024 · Carbon · §Results · p.4
> > graphene domains nucleate on the copper surface and coalesce into a continuous film ... at a growth rate of ~2 um/min
> ↳ 引文补充（本证据的参考文献；[库内]=已在库内，可检索引用）
>   · [Ref 4] Author C, et al. Carbon 48, 1234 (2010)
>     [库内] [Nucleation and growth of graphene on transition metals](https://doi.org/10.0000/example.2010.004)（Author C · 2010 · Carbon）（即本证据的 Ref 4，可检索引用）· [Zotero 打开](zotero://open-pdf/library/items/EXAMPLEKEY1)
>   · [Ref 9] Author D, et al. — 生长动力学模型
>   ↳ 另有 3 条库外引文未展开（Ref 6–8），补库时可按编号定位
> [DOI 10.0000/example.2024.001](https://doi.org/10.0000/example.2024.001) · score 0.98
>
> 2. [Raman spectroscopy of graphene layers on copper](https://doi.org/10.0000/example.2005.002) — Author E; Author F · 2005 · Carbon · §Body · p.2
> > the 2D band shifts with the number of layers, which makes Raman spectroscopy a reliable thickness probe…
> [DOI 10.0000/example.2005.002](https://doi.org/10.0000/example.2005.002) · score 0.87
>
> **关联文献（可作补充建议）**
> - [A Practical Guide to Raman Spectroscopy of Graphene](https://doi.org/10.0000/example.2020.003) — Author G et al. · 2020（同作者·主题相似 · score 4.4）
> ```
>
> **Agent 回答：**
>
> 该体系的核心是铜表面石墨烯的成核与长大过程：
> - 甲烷在高温下裂解，碳原子在铜表面成核并形成石墨烯畴[2]；
> - 随生长时间推移，畴逐渐连成连续薄膜，生长速率约 2 μm/min，
>   可由表面反应动力学描述[1]。
>
> **引文补充建议（出自本次证据的参考文献）**
> - [Author C et al., 2010, Carbon](https://doi.org/10.0000/example.2010.004)（出自证据 1 的引文 Ref 4：石墨烯在过渡金属表面生长的早期研究）
> - [Author D 生长动力学模型](https://doi.org/10.0000/example.2024.001)（出自证据 1 的引文 Ref 9）
>
> **追问示例** —— "这个结论原文在哪？" → agent 读 `page` 字段：
> > 出自 [1]（Author A et al. 2024, Carbon）**§Results · 第 4 页**，点击直达：
> > **[在 Zotero 打开到 p.4](zotero://open-pdf/library/items/EXAMPLEKEY1?page=4)**
> > [2] 出自 Author E & Author F 2005, Carbon **§Body · 第 2 页**：[跳转 p.2](zotero://open-pdf/library/items/EXAMPLEKEY2?page=2)
> 说明：`§Results · p.4` 中 p = **PDF 物理页码**（1 基），对两栏/扫描排版同样可靠（实测两栏
> PDF 全部块均带页码）；段落号仅作降级辅助。DSH 侧页码是工具 JSON 的隐式字段，平时正文不显示；
> MCP 侧因 agent 只读文本而显式呈现。txt/md/docx 与旧数据无页码（NULL）→ 自动退化为仅章节。

---

## 4. 引擎数据支持（实施前提，重点）

### 4.1 现状缺口：References 被丢弃

`kb_engine.py` 的 `chunk_document()`：

```python
if len(text) < 40 or w <= 0:
    continue          # ← References（weight 0）整块丢弃，库内无参考文献数据
```

因此当前**无法**做 [n] → 引文文本的映射。引文关联必须先把参考文献数据保留下来。

### 4.2 建议方案 A：References 分块入库但排除检索（改动最小）

1. `chunk_document()`：`w <= 0` 的分块**改为入库但标记 `weight = 0`**，不再 `continue`；
   检索侧 `keyword_ranking` / `vector_ranking` 的 SQL 已按 `weight` 加权，权重 0 天然不参与召回（验证 WHERE 不含 `weight>0` 时补上，或查询时显式 `weight > 0`）。
2. 新增 `_doc_references(db, doc_id)`：返回该文献 References 全文（按 seq 拼接）。
3. 新增引文解析 `_cite_map(ref_text)`：正则切分 `[n]` 条目（`^\s*\[?(\d{1,3})\]?\s*(.+)$` 或 `n. ` 序号行），得到 `{n: "Author, Year, Title, Journal..."}`。
4. 命中证据正文的 `[n]`（`re.findall(r"\[(\d{1,3})(?:[–-]\d{1,3})?\]", snippet)`，跳过参考文献编号错位/无条目）→ `_doc_references` → `_cite_map` → 取第 n 条。

### 4.3 建议方案 B：独立 citations 映射表（更强，适合后续做引文网络）

```sql
CREATE TABLE IF NOT EXISTS refs (
  id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
  ref_no INTEGER NOT NULL,        -- 引文编号 [n]
  text TEXT NOT NULL              -- 该条引文全文
);
```

入库时对 References 分块逐条解析写入；`_doc_references` 直接查表（更快、可建索引、可去重）。
优点：为 ROADMAP 的"引文网络 / related-document"（P3-9）打基础；缺点：入库逻辑多一步解析。

> 建议先做方案 A（改动小、风险低），引文网络需求明确后再演进到 B。

### 4.4 库内/库外判定

- 被引文献若在库内：可用现有 `_search_core` 的标题/作者匹配（或直接查 docs.title LIKE）标记"库内，可点击"。
- 不在库内：仅文本展示（这正是"建议补充"的价值——提示用户补哪些文献）。

### 4.5 段落定位的数据支持（隐式元数据，实现前提）

**目标**：每条证据在**工具 JSON 层**携带 `section` + `para_start/para_end`（§章节 + 全局段落区间）；
渲染层默认不显示，仅在打开文献细看或用户追问时按需暴露（见 §2）。段落序号为**全局计数**
（从文献全文第一个段落到最后一个，References 除外），跨章节不重置。

1. **chunks 表新增两列**（`SCHEMA_VERSION` 1 → 2，走 `_migrate()` 的 `if cur < 2` 块）：

```sql
ALTER TABLE chunks ADD COLUMN para_start INTEGER;   -- 该块起始段落序号（全局）
ALTER TABLE chunks ADD COLUMN para_end INTEGER;     -- 该块结束段落序号（含）
```

2. **`chunk_document()` 记录段号**：段落切分处给每个 paragraph 一个全局序号 `para_no`；
   每个输出块记录 `(para_start, para_end)`：
   - 单段长文被 `split_long` 拆成多块 → 各块 `para_start == para_end`（同一段）；
   - 多段合并的块 → 记 `[首段, 末段]` 区间（如"第 8–10 段"）。
   - References 分块若保留（见 3.2），其段号照常记录，但检索与引用均不面向它。

3. **工具层透传，渲染层按需**：`_search_core` 结果 entry 携带 `section`/`para` 字段；
   渲染层**默认不展示**，挂到证据卡片的可折叠/悬浮位；模型在用户追问"这句在文献哪里"时
   直接读该字段回答。段落号不进回答正文（§2 设计原则）。

4. **旧数据降级（重要，与 zotero_key 不同）**：已有 chunks 的段号**无法回填**（入库时段落边界已
   合并进文本，无法重建精确段号）。因此：新列对旧块为 NULL → 追问时只能答"§章节"，无段落号；
   **重新入库（force）后才有段落号**。文档与 README 需说明此降级。

5. 可选增强：图注坐标（`_doc_captions`）与段落号可合并输出，如"§Results 第 8 段 · Fig. 3"；
   Zotero 定位（段落→页码映射就绪后）用 `zotero://open-pdf/library/items/<key>?page=N`。

---

## 5. 边界与降级

| 场景 | 行为 |
|---|---|
| 证据正文无 `[n]` 标记 | 引文建议区留空，提示"证据未含可引出的参考文献" |
| `[n]` 超出 References 条数 / 编号错位 | 跳过该条，不猜测；宁缺勿错 |
| 证据文献为书籍/无 References | 同上降级 |
| 库内匹配到被引文献 | 建议条目附「[库内]」标记：：命中文献标题为 DOI 链接 + （作者 · 年份 · 期刊）+（即本证据的 Ref n，可检索引用）+ Zotero 打开（有 zotero_key 时）；命中条目排在引文块最前 |
| 证据来自**旧库**（page/para 为 NULL） | 页码/段号不可用：追问时只答"§章节"；重新入库（force）后恢复（隐式字段，不影响平时回答） |
| 同段信息被拆成多块 / 多段合并一块 | 段区间仅在被追问/展开时展示；页码区间同理（如 p.4–5） |
| 证据为 txt/md/docx（无 PDF 页） | `page` 为 NULL → 定位降级为章节 |
| 严格模式 | 引文建议也仅来自 evidence 文献的 References（仍属"基于证据"），不引入库外知识 |

## 6. 与相关文档的关系

- 落地情况：README「Citation Style」表已同步（去掉"End of answer: append a suggested additions note"，改为引文关联建议）；CHANGELOG 记于 [1.6.0]（方案 A 已实施，实测见第 7 节）。
- 依赖：`docs/MIGRATION.md` 的 schema 版本化（当前 `SCHEMA_VERSION = 4`；若将来走方案 B 需新增 `refs` 表 → 版本号再 +1，并在 `_migrate()` 新增对应迁移块）。

## 7. 实施记录与已知局限（引擎实测）

### 已实施（引擎 `kb_engine.py` / mcp-server / plugin 渲染）
- **查询/详细双模式（depth=quick|deep）**：`cmd_search` 默认 quick（无精排/关联文献，top_k 3、snippet 300），`cmd_rag` 默认 deep（精排+引文链+关联文献，guidance 分流：快查直给答案 / 详细展开背景）；显式传参优先，`kb_scope` 可设会话默认；渲染层 quick 压缩输出（无引文链/关联、短片段、尾注提示升级路径），实测 34ms vs 4.3s；
- `chunks` 表新增 `para_start`/`para_end`（SCHEMA v2）与 **`page_start`/`page_end`（SCHEMA v3，
  PDF 物理页码锚点）**；`_migrate()` 逐级自动迁移；
- `read_document` 产出 `meta['_paras'] = [(PDF页码, 段文本)]`（段落归属其起始页）；
  `chunk_document`/`fallback_chunks` 贯穿页码，返回 7 元组；
- References（weight 0）**保留入库**供引文关联，检索 SQL 显式 `c.weight > 0` 排除；
- References 检测**三级**：① 行首标题（references/bibliography/参考文献）+ 后半段 + 序号条目；
  ② 无标题时文末【真正连续】序号段（每段 ≥2 条目 + 过半条目带年份/et al 信号，挡住
  末页图注/坐标轴数字误报；≤1 个无条目尾段可跳过）；③ **递增条目链**（Nature 无标题
  References：标题是图形，且正文 refs 与 Methods refs 分两段离散出现；Science '1. Author'
  行首风格同理）——编号从 1 递增或续接上一条链、条目过半含文献信号、链尾在
  Acknowledgements/©/图注等停止行截止，边界段落自动切分；
- **Nature 系上标角标识别**：PDF 文本层把上标压平成 'graphene1,2'，引擎在 `read_document`
  按**字体度量**（字号 ≤ 行内正文 80% + 基线抬高 ≥ 12%）检测上标数字簇，转写为
  'graphene[1,2]' 方括号形式入库；宁缺勿错跳过作者行（≥3 个上标簇）、指数
  （锚点以数字结尾，如 10¹²）、单位标记（'1*' 等非纯数字簇）；
- `_INCITE_RE` 支持 `[n]` / `[n-m]` / **`[n,m]` 逗号列表**（ACS 风格与上标转写共用）；
  `_expand_incite_nums` 统一展开；
- References 长块按**行边界**切分（`split_refs`，保留 'N.' 行首锚点；原 `split_long`
  句边界拼接会把 2、3 号条目挤到行中间，导致长引文列表只能解析第 1 条）；
- `_parse_references` 多风格同时命中时取**编号链最完整**的模式（避免换行噪声风格劫持）；
- `_doc_references`/`_parse_references`/`_cited_refs`：正文 `[n]`（含区间/逗号列表）→
  该文献引文条目；
- **引文关联深挖（库内匹配）**：`_match_cite_lib` 把引文条目对到库内文献——① 引文文本
  中 DOI 精确命中；② 库内标题（归一化 ≥30 字符）整串出现在引文文本中；③ 首作者姓
  （≥6 字符，避开 Wang/Li 类大姓）+ 括号年份双命中。命中条目带 `lib` 字段
  （title/authors/year/journal/doi/zotero_key），三层渲染（MCP `engine_client.py` /
  DSH `plugin/host.js` / npm `lib/index.js`）统一输出
  「[库内] <被引文献（DOI 链接）>（作者 · 年份 · 期刊）（即本证据的 Ref n，可检索引用）· Zotero 打开」；未命中引文折叠：命中条目（≤5）优先，未命中只展开前 3 条 + 一行「另有 N 条引文未展开（Ref x–y）」汇总
  + Zotero 打开链接（有 zotero_key 时）；
- 检索结果 entry 新增 `para`、**`page`**（[起,止]）与 `citations`（[{n,text,lib?}]）；
- MCP 渲染：`§<章节> · p.<页码>`（有页显页，无页退段号）；引文补充建议块；
- Zotero 跳页：`zotero://open-pdf/library/items/<key>?page=N`（数据已就绪，宿主渲染可选加参）。

### 已知局限（如实记录）
1. **References 检出率取决于 PDF 文本层**：三级检测（标题 / 文末连续段 / 递增链）后，
   实测 11 篇各出版商 PDF：Wiley 综述 0→399 条、Nature Letter 8→37 条、中文期刊 0→90 条、
   Science 0→29 条全部可解析；仍有个别扫描版（无文本层）无法解析 → `citations` 为空。
   噪声残留：极少数被换行拆开的数字会被当成一条多余引文（如 Science 论文出现编号 673），
   不影响真实编号的映射。
2. ~~**Nature 系上标数字引用**（正文 "…text¹²" 无方括号）暂不解析~~ **已支持**（字体度量
   检测 + 方括号转写，见上）；残留风险：字母锚点的上标指数（如 x²）仍会当成引文编号，
   出现率低，且仅当该编号恰好在 References 中存在才暴露——宁缺勿错优先保真。
3. **合并大段的段落区间偏粗**：多段并入一节后按 1200 字符拆分，各块 `para` 为该节整段区间
   （如 [2,52]）；单段/少段块区间精确。段落号是隐式字段，偏粗不影响平时回答。
4. **旧库需 force 重灌才有角标与全新 References 切分**（上标转写发生在入库时的
   `read_document`；旧 chunks 无 `[n]` 标记与新增 References 切分）。
5. 渲染层（lib/index.js / host.js）已实现引文块（含库内命中行）；宿主侧可视化
   （折叠/悬浮/Zotero 定位）为后续项。
6. **引文关联库内匹配**：三种规则（DOI / 标题 / 姓+年份）均要求高置信，无标题且无 DOI
   的引文条目（部分 PRB 数字风格）可能不命中——宁缺勿错。

## 8. HTML 答案页（1.6.8）

工具文本之外，`kb_rag` 的 `answer` 参数会生成一份自包含 HTML。这一层不改变上面的文本格式，
只是同一份证据的另一种呈现。

### 8.1 信封

```jsonc
{ "template": "compare", "query": "…", "depth": "deep", "layout": "card",
  "fields": { "bottom_line": {"text": "…", "refs": [1]},
              "matrix": {"columns": [{"label": "处理方式"}, {"label": "密度", "num": true}],
                         "rows": [["机械抛光", "10⁶–10⁷"]]} },
  "theme": {"palette": "green"},
  "budget": {"max_total_chars": 6000} }
```

- `fields` 的键是模板的 section id；未填的节自动省略。
- `refs` 是本次 `evidence` 的 1 基下标；越界会写进返回的 `warnings`，页面上留一个没有来源的编号。
- `budget` 是整封上限；每个字段另有模板级上限（`max_chars`）。截断会写进返回的 `warnings`。
- `theme` 只影响这一份；不传时读工作区 `.kb-rag/answer-theme.json`。

### 8.2 模板与块

| 模板 | 适用 | 主要块 |
|---|---|---|
| `instant` | 一屏直答，300 字符预算 | note/text |
| `review` | 跨文献综述 | note / list / cards |
| `method` | 单方法拆解 | text / flow / table / figure / list |
| `compare` | 横向对比 | table（`num` / `heat` / `bar` 列）/ rank / list |
| `numeric` | 数值发现 | scalars（KPI 卡）/ rank / chart / list |
| `timeline` | 时间线 | timeline（有 `x`+`series` 画曲线，有 `year`+`text` 排事件） |
| `concept` | 术语速查 | cards |
| `dispute` | 争议清单 | note / dispute |
| `derivation` | 推导 | text / deriv / figure / key / code / math |
| `qa` | 概念答疑 | qa |

图由渲染器算：轴范围、刻度、条长、热力档位、数字格式都不需要模型先算。同一信封两次渲染
字节相同；页脚里的 `渲染 N ms` 是先量后写的，文件名摘要不包含它。

#### 8.2.1 配图（真实文献插图）

`figure` 块放**真实图片**：文献原图、仪器照片、截图。单图字段形状：

```jsonc
"figure": { "src": "data:image/jpeg;base64,…",   // 或 {"fmt":"png","b64":"…"}
            "caption": "**Fig. 1** …（支持 **粗体** 与 `代码`）",
            "alt": "无障碍描述",
            "refs": [1] }                          // 图注末尾的引注上标
```

多图（组图）两种写法，等价：

```jsonc
"figure": [ {"src": "data:…", "caption": "A …"}, {"src": "data:…", "caption": "B …"} ]

"figure": { "items": [ {"src": "data:…", "label": "A", "w": 2.2},
                       {"src": "data:…", "label": "B", "w": 1} ],
            "cols": 2,                      // 缺省按张数/权重自动
            "labels": true,                 // 自动 A/B/C… 角标（默认开）
            "caption": "**Fig. 2** 三组对照（公共说明）",
            "refs": [1] }
```

缩放与排版全部由渲染器算，调用方不写百分比宽度：

| 张数 | 列数 | 说明 |
|---|---|---|
| 1 | 单列 | 宽度 ≤ 栏宽，高度 ≤ `min(78vh,760px)`，比例不变 |
| 2 | 2 列等分 | 每格宽度 = 栏宽 / 2 − 间距，图片按自身比例缩到格内 |
| 3 | 3 列 | ≤1100px 视口回落 2 列 |
| ≥4 | 自动 | `auto-fit, minmax(min(100%,240px), 1fr)`，随栏宽增减列 |
| 任意 | 显式 `cols` | 1–6 列强制；显式列数同样受窄屏回落约束 |
| 任意 | 权重 `w` | 每张图的 `w` 变成 `fr` 配比（如 `2.2` + `1` = 宽窄并排） |

- 窄屏（≤820px）**一律单列**，等比缩放，不出现横向滚动。
- 组图里每张图**各自**受 200 KB 内联上限约束：超限的那一格降级成提示框，其余照常显示。
- 整套图共用一个 `.figcap`：公共说明写在块级 `caption` 里；每张图的 `caption` 写它自己的
  A/B 说明（角标也可以显式给 `label`，否则按顺序自动标 A/B/C…）。

**图注默认折叠**：文献图注三四百字，常显会把一张图撑成半屏小字墙；但它又是溯源必需的信息。
所以 `figcaption` 默认**藏起来**，鼠标移到图上（或键盘聚焦）在图底浮出半透明面板，面板
`max-height:min(52%,320px)` 内部可滚动；图右下角留一个「图注」小角标提示可展开。

| 想怎样 | 写法 |
|---|---|
| 默认（折叠，悬停展开） | 给 `caption` 即可 |
| 常显 | 图里加 `"caption_always": true`；组图用块级 `"hover": false` |
| 不要图注 | 不给 `caption`（不生成面板，也不占位） |

- 触屏（`@media (hover:none)`）自动退回常显——不让图注变成"永远打不开"的隐藏内容；
  **打印 / 导出 PDF 自动展开**，纸面上不会丢图注。
- 折叠图注的字符上限放宽到 600（`_ANSWER_KIND_LIMITS["figure"]`），因为浮层不占版面；
  原图注常在 300–500 字符，按原来的 300 截会把半句留在面板里。

**原图注放哪里**——默认识别图注并转录成浮层文字，图形本体保持干净：

| 情况 | 做法 | 理由 |
|---|---|---|
| 图注印在图正下方、字号正常（多数情况） | **只裁图**，把原图注转录进 `caption` | 图干净、图注按需出现；不会出现"图里一段小字 + 页面又一段小字"的双份 |
| 图注含大量上下标、希腊字母、化学式 | 图注**裁进图里**（`--caption-mode auto`） | 纯文本转录必然失真（下标变正体、特殊符号丢字） |
| 图注跨页 / 被图号打断 / 扫描件字太小 | 只裁图，把能取到的文本转录进 `caption` | 图里读不到，只能在文字里补 |

图注开头的图号（`Fig. 3.` / `Figure 2A:` / `Fig. 2–4` / `图 4` / `表 1`）由渲染器**自动加粗**，
扫读时先看到图号再看说明；已经自己写了 `**Fig. 3**` 的不会叠两层粗体。

转录文本**不加前缀**：图注以 `Fig. 3.` 这类原文图号开头，本身就是最清楚的出处标记；
再加一句"原文图注："只会把面板第一行占掉。要署名出自哪篇，写在块级 `caption` 或 `refs` 引注里。

转录保留**上下标与斜体**：PDF 里化学式的下标是独立的小字号 span（`C` + `2` + `H` + `4`），
按纯文本抽出来会变成平排数字 `C2H4`，读者会当成正体字符。工具按「字号 ≤ 正文 86%
且基线下移 → `<sub>`、基线上移 → `<sup>`」还原，斜体 span 包 `<i>`（物种名/基因名）；
页边行号（贴着号码列的纯数字 span）会被剔掉。粗体**不转**——图注的 "Fig. 3." 多为粗体，
转出来是一串 `<b>` 噪声。

渲染端的 `_md_inline` 为此放行一组**无属性**行内标签 `<sub> <sup> <i> <em> <b> <strong>`：
只认「标签名 + 立即闭合」的形态，带属性的写法仍被转义成字面文本（见 8.5 转义规则）。

- **只有 `method` 与 `derivation` 有 figure 节**。别的模板给了这个键会被静默丢弃（不报错、
  不警告），别以为放上了。
- **单图内联上限 200 KB**（`_ans_FIGURE_MAX_KB`，按 base64 前的原始字节算，base64 后约
  273,066 字符）。超限不内联，降级成「配图未内联」的提示框 + 图注——不留破图，也不静默丢。
- **只接受 `data:` 内联**。渲染完的自检会扫 `src=`：`http(s)://`、`file:///` 会原样写进
  `<img>`，但会在返回的 `warnings` 里记 `外部资源 src=…`（http(s) 再记一条 `出现外部依赖`）。
  意思很明确：产物是自包含单文件，按钮点开就该看到图，不依赖网络和本机路径。
- 渲染器**不读本地文件**，`src` 只当字符串用。所以「把一张 pdf 里的图放进去」必须先在本地
  转 base64。

本地一条命令搞定（裁图 → 压到上限内 → 写信封 → 渲染）：

```bash
# 单图：自动挑该 PDF 里面积最大的内嵌图；原图注转录成折叠图注
python tools/kb_answer_figure.py paper.pdf --caption "**Fig. 1** p.8" --refs 1 --render

# 指定页与裁切框（pt，左上角为原点）
python tools/kb_answer_figure.py paper.pdf --page 3 --bbox 60,120,540,520 \
    --template derivation --max-kb 120 --render

# 组图：每张一个 --spec（pdf|page|bbox|label|w），跨 PDF 也行
python tools/kb_answer_figure.py --spec "paper.pdf|4|" --spec "paper.pdf|6|" \
    --spec "paper.pdf|8|" --cols 3 --max-kb 90 \
    --caption "**Fig. 2–4** 三组对照" --refs 1 --render
```

**裁切会自动剪掉上下多出来的那一点**。内嵌位图的 bbox 常比可见图形大一圈：上方带进
上一张图的子图角标（半个 `B`），下方带进下一张图的角标和它的图注首行。`trim_edges` 按
**行墨量**切带：间隙 < 1.5% 图高的带先合并（图内面板间距、分割线都在这之内），再从上下
两端逐层剥掉墨量不到最大带 6% 的边角带，剥到墨量达标的带就停 —— **绝不在中间切**，
所以多面板图里的细分割线不会被误伤。`--caption-mode auto` 时底部不剥（印刷图注本身就可能
被当成边角带），横向还会卡到正文列上，避免把页边行号裁进来。不想要这套就用 `--no-trim`。

`--caption-mode` 决定图注去向：`text`（默认，转录成折叠图注）｜`image`（只裁图、不写图注）｜
`auto`（把印刷图注一起裁进图里）；`--caption-shown` 让图注常显不折叠。压不进上限时脚本**先降分辨率、后降质量**（同体积下
"小一点但 q=86" 比 "大而脏" 清楚），输出里会打印每张的实际尺寸/质量/字符数。
**不要把 base64 塞进工具调用的 `answer.fields`**：一张 150 KB 的图就是 20 万字符的模型输出，
又贵又容易被截断；查库和出图拆成两步——`kb_rag` 出结论与证据，本地脚本把图补进同一份信封，
再用 `kb_engine.py answer`（只渲染、不查库）重渲一次。

#### 8.2.2 版式：没有左侧栏

答案页早先有一条 190 px 的左侧栏（目录 / 已读百分比 / 检索·证据·渲染信息）。短答案里它只装
三四行字，却把正文挤窄了 234 px。现在：

- **左栏整条撤掉**，正文直接铺满 `.wrap`（1080 px）；原来 `.layout` 的两列网格保留在 CSS 里
  但不再使用。
- 目录改成标题区之下的**一行折叠条**（`<details class="tocbox">目录 · N 节 / 展开`），点开是
  一排跳转胶囊；**少于 3 节不生成**，免得为两条链接占一行。
- 已读进度由顶部那条细进度条承担；检索/证据/渲染数字页脚本来就有，不再重复。
- 段落与列表限宽 46–48em（栏宽变宽后一行太长），表格 / 图 / 流程链 / 卡片仍占满栏宽。

### 8.3 页脚

最后一行固定是本次成本：

```text
检索 1.6 s · 渲染 12 ms
```

`检索` 来自本次查询的 `ms`（MCP / CLI 直接渲染时可缺省），`渲染` 由引擎测量。打印或导出
PDF 时这一行会一起保留。

### 8.4 探针（probe）

`probe=true` 不是答案，是标题级预览：Top-5 的标题、作者、年份、章节，约 0.3 s，另带
`scope_note` / `strict_note` / `lang_note`。0 命中时渲染层明确说“库里没有”，并让 agent
直接收尾或按 scope 转 `web_search`，不再追问答案粒度。

## 9. 证据块（1.7.0）：原句 + 上下文 + 措辞标记

1.6.x 的证据只有 `snippet`（命中词居中的窗口）与 `section` / `page`。1.7.0 在它旁边追加
`quote` / `context` / `flags` / `paragraph` / `neighbors` / `locator`，响应顶层追加
`conflicts`。`snippet` 保留，旧读取路径不变。

本节输出是引擎 3.6.0 的**真实返回**：9.2–9.4 跑在 3 篇合成 fixture 上（Author A & Author B 2024
§Methods 的干净转写、Author C 2025 Methods、一篇含 1020/1050/1080 的铜膜去润湿摘要），查询
`initial growth temperature 900 C copper graphene`；9.5 用的是本机 195 篇真实库（原因见那节）。

### 9.1 字段与档位

| 字段 | 什么时候有 | 内容 | 上限 / 默认 |
|---|---|---|---|
| `snippet` | 始终（1.6.x 起） | 命中词居中的固定窗口 | `snippet` 参数 100–2000；quick 300、deep 600 |
| `quote` | `quote=true`（默认） | 命中句**逐字整句** | `KB_QUOTE_MAX` 1200 |
| `context` | 同上 | 含 `quote` 的连续原文窗口（前后各 `context` 句） | `KB_QUOTE_MAX`×2；`context` 默认 quick 1 / deep 2，夹在 0–5 |
| `flags` | 同上 | `[数值]` / `[推断性措辞]` / `[邻近句推断]` | — |
| `paragraph` | `detail=true` 或 `depth=deep` 或 `paragraph=true` | 命中块原文整段 | `KB_PARAGRAPH_MAX` 2000，超出按句/词边界截断并以 `…` 结尾 |
| `neighbors` | 同上；quick 下命中句带 `[数值]` 时短回填 | 同文档 `seq±1` 的正文块 | 显式 `KB_NEIGHBOR_MAX` 600 / 回填 `KB_NUM_NEIGHBOR_MAX` 240 |
| `locator` | 始终 | `标题 · 年份 · §章节 · p.页码 · seq=N`，缺项省略，标题截 60 字 | — |
| `cite` | 始终 | `首作者 · 年份 · 期刊`（如 `Author A · 2024 · Carbon`）；缺项省略，无作者写「未署名」。正文引用块**照抄这一行**当出处，不再由模型自己拼 title/authors | — |
| `doc_type` | 书/书章时 | `book` / `book_chapter`；论文为 `article` 或 `null` | 入库判据：Z-Library 文件名 / 版权页 ISBN / 页跨度 ≥120 且无刊名无 DOI |
| `publisher` | 书/书章时 | 出版社（`Springer` / `Wiley-VCH` / `McGraw-Hill`…） | 品牌名白名单 + 版权行 `© YYYY <Xxx> Verlag/Press` |
| `venue` | 始终 | 「期刊槽位」：论文=刊名；书=出版社（无出版社写「图书」/「图书章节」）；都没有=`null` | 渲染层用 `venue`，书因此不会再显示「期刊未记录」；arXiv 预印本由 DOI 前缀 `10.48550/arXiv.` 识别，槽位写「arXiv 预印本」 |
| `conflicts` | 顶层，检测到分歧时 | 见 9.5 | `KB_CONFLICT_MAX` 5 条 |
| `§` | 定位串里 | 节号（U+00A7，读作「节」）：`§Abstract` = 摘要节、`§Methods` = 方法节；期刊名由入库抽取 / `meta_fix` 回填，缺了才在参考文献行尾标 `〔期刊未记录〕` | — |

### 9.2 `detail=true` 的实际返回（石墨烯 fixture 的 900 °C）

```jsonc
{
  "title": "Nucleation and coalescence of graphene domains grown by chemical vapour deposition on copper",
  "year": 2024, "section": "Methods", "para": [2, 5], "page": null,
  "snippet": "…CH4 was introduced into the H2/Ar flow. This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm. As a consequence, the growth of graphene domains with a single orientation is expected to be favoured. For different runs the…",
  "quote": "This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm.",
  "context": "By lowering the CH4 partial pressure, the nucleation density can be substantially decreased as can be presumed from classical nucleation theory. In the present work, CH4 was introduced into the H2/Ar flow. This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm. As a consequence, the growth of graphene domains with a single orientation is expected to be favoured. For different runs the cooling rate was varied between about 1 and 10 °C/min, starting from the soaking temperature (1050 °C for approximately 4 h) down to 900 °C.",
  "flags": ["[数值]", "[邻近句推断]"],
  "paragraph": "al Graphene domains were grown on copper foil by chemical vapour deposition. By lowering the CH4 partial pressure, the nucleation density can be substantially decreased as can be presumed from classical nucleation theory. … Slow cooling rate (1 °C/min) yields domains with dimensions up to 50 µm × 50 µm.",
  "neighbors": [
    {"seq": 0, "section": "Front matter", "page": null,
     "text": "Nucleation and coalescence of graphene domains grown by chemical vapour deposition on copper Author A, Author B Carbon 412 (2024) 100-108"}
  ],
  "locator": "Nucleation and coalescence of graphene domains grown by chem · 2024 · §Methods · seq=1"
}
```

读到这条证据时能直接判断的东西：

- `quote` 里的 900 °C 出现在 `initial growth temperature` 这个**程序参数**位置上，句子本身不含推断语；
- 推断语 `presumed` / `expected` 在 `context` 里，所以 `flags` 给的是 `[邻近句推断]` 而不是 `[推断性措辞]`；
- `context` 与 `paragraph` 都带着 `soaking temperature (1050 °C …) down to 900 °C`，900 是降温程序的**终点**，不是成核温度。

### 9.3 渲染层的样子（MCP / DSH 插件 / npm 包同一套）

```text
2. [Nucleation and coalescence of graphene domains grown by chemical vapour deposition on copper…] — 期刊未记录 · 2024 · §Methods
> …CH4 was introduced into the H2/Ar flow. This allowed us to use an initial growth temperature of 900 °C…（snippet，quick 截 200 字）
❝ 原句：This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm. [数值] [邻近句推断]
↳ 上下文：By lowering the CH4 partial pressure, the nucleation density can be substantially decreased as can be presumed… down to 900 °C.
¶ 原文段落：al Graphene domains were grown on copper foil by chemical vapour deposition. …（截 700 字）
↳ 相邻段：§Front matter — Nucleation and coalescence of graphene domains … 100-108（seq=0）
↳ 定位：Nucleation and coalescence of graphene domains grown by chem · 2024 · §Methods · seq=1
```

- `❝ 原句`（+ 同行的 flags）是回答里**唯一可以逐字引用**的数字来源；`↳ 上下文`、`¶ 原文段落`、
  `↳ 相邻段` 用来核对，不粘进答案；`↳ 定位` 供"这句在哪"的追问。
- `context` 与 `quote` 相同时不再重复打印；`paragraph` / `neighbors` 缺省（quick 且未开
  `detail`）时整行不出现，行为与 1.6.x 一致。

### 9.4 三个 flags 的判定

| 标签 | 判定 | 900 这条为什么是它 |
|---|---|---|
| `[数值]` | 本句含数字+单位（`°C` / `℃` / `◦C` / `K` / `wt%` / `mm` …） | 900 °C |
| `[推断性措辞]` | 本句含 presumed / assumed / expected / suggests / indicates / likely / 推测 / 推断 / 预期 / 假定 … | 本句没有 |
| `[邻近句推断]` | 本句没有推断措辞，但同一 `context` 窗口的相邻句有 | `is expected to be favoured` 在下一句 |

第一条给"这是个数、要逐字引"，后两条给"这是作者预期、不能当实测"。

### 9.5 `conflicts`：同单位、跨来源、对不上的数值

四条判定同时成立才输出：
① 单位相同，且在可比量白名单里（`°C` / `K` / `wt%` / `mol%` / `at%` / `MPa` / `GPa` / `kPa` /
`nm` / `µm` / `mm`；`min` / `h` / `V` 这类同单位不同义的量不参与）；
② 区间互不重叠（按 `KB_CONFLICT_MIN_REL` 5% 容差合并后仍是两簇以上，`1020–1080` 与 `1050`
属于同一件事，不报）；
③ 两个数字**前置的量名短语**（数字前 70 字符）共享具体实词（≥3 字符、去通用词）——
用整句共享会把同一段里的"保温 1050 °C"和"降温终点 900 °C"凑成分歧，那正是本次事故本身；
④ 两簇的来源**必须不同**：同一篇内部的多个温度是升温程序，不是分歧。
速率（`10 °C/h`、`5 K/min`）与不确定度（`825 ± 5 °C` 里的 5）都不算独立温度点。

本机 195 篇真实库，查询 `graphene growth temperature copper 900`（`detail=true`，`top_k=5`）：

```json
"conflicts": [
  {"unit": "°C",
   "values": ["760", "830"],
   "sources": ["Supplementary Information (2026)",
               "Nucleation and growth of graphene domains on coppe… (2025)"],
   "spread_pct": 9.2}
]
```

渲染层把它印在来源列表**之前**：

```text
⚠ 数值分歧（同单位多来源不一致，回答中必须并列说明，不得合并成一个数）
- °C：760（Supplementary Information (2026)）| 830（Nucleation and growth of graphene domains on coppe… (2025)） · 相差 9%
```

字段：`unit` / `values`（字符串数组，区间写成 `"1020–1080"`）/ `sources`（`<标题> (<年份>)`，
标题截 50 字）/ `spread_pct`（簇间最大相对间隙，百分比一位小数）；无分歧时整个字段缺省。

口径：**提示，不是判决**。它只说"这些数不能互相替代"，不做量纲以外的语义归属——熔点、生长
温度、烧结温度同为 `°C`，是否为同一被测量靠第 ③ 道闸的实词相交近似判断，仍会漏判/误判。
看到 `conflicts` 先回读对应原句，再决定答案里怎么写。

### 9.6 `kb_verify`：四档 verdict

引擎 `verify` / 工具 `kb_verify({claims: [...]})`。fixture 上三条 claim 的真实返回：

```json
{"ok": true, "claims": [
  {"claim": "石墨烯在 900 °C 开始成核", "verdict": "author_claim",
   "best_quote": "This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm.",
   "context": "In the present work, CH4 was introduced into the H2/Ar flow. This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm. As a consequence, the growth of graphene domains with a single orientation is expected to be favoured.",
   "flags": ["[数值]"],
   "locator": "Nucleation and coalescence of graphene domains grown by chem · 2024 · §Methods · seq=1"},
  {"claim": "铜膜的去润湿温度为 1050 °C", "verdict": "matched",
   "best_quote": "Another study places the dewetting temperature of copper films at 1050 °C for the same thickness [25].",
   "flags": ["[数值]"],
   "locator": "Dewetting of copper films and its effect on graphene growth · 2025 · §Abstract · seq=1"},
  {"claim": "铜膜的去润湿温度为 1200 °C", "verdict": "mismatch",
   "best_quote": "Similarly, the onset temperature of copper dewetting has been observed to vary between 1020 °C and 1080 °C [21], while the dewetting temperature of copper films is cited in a wide range, from 1000 °C to 1050 °C [23].",
   "flags": ["[数值]"],
   "locator": "Dewetting of copper films and its effect on graphene growth · 2025 · §Abstract · seq=1"},
  {"claim": "石墨烯在 600 °C 开始成核", "verdict": "not_found", "best_quote": null, "flags": [], "locator": null}
]}
```

第一条是这套机制的核心：`best_quote` 自己不带 presumed / expected，`flags` 只有 `[数值]`，
但 `context` 里紧跟着 `is expected to be favoured` —— `author_claim` 就是这么判出来的（推断语
在相邻句也算，否则这次事故的形态会被漏掉）。

| verdict | 含义 | 答案里怎么写 |
|---|---|---|
| `matched` | 原句含这个数（同单位，误差 ≤0.5%），原句与同窗口邻近句都不带推断措辞 | 可当原文陈述引用，挂 DOI |
| `author_claim` | 命中原句或同窗口邻近句带推断措辞 | 只能写"作者推断/预期"，不得写实测 |
| `mismatch` | 语境词在库内，这个数找不到（含数与语境词分处不同句） | 并列候选值，不取平均 |
| `not_found` | 语境与数字都没有 | 写"库内无数据"，不要给数字 |

选句顺序是「与 claim 数值的相对误差 → 实词命中数 → 句长」：`1050 °C` 那条 claim 拿到的是真写
1050 的短句，而不是同段里 1020/1080 的长句。

渲染层把 verdict 译成中文口径再交给模型（避免 `author_claim` 被读成"差不多对"）：

```text
**数字核对 · kb_verify**（4 条 claim · 394ms）

1. 石墨烯在 900 °C 开始成核 → **原文只是推断·不得当实测** [数值]
   ❝ 原句：This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper melting point, Tm.
   ↳ 定位：Nucleation and coalescence of graphene domains grown by chem · 2024 · §Methods · seq=1
```

参数：`claims`（字符串或数组，一次最多 `KB_VERIFY_MAX_CLAIMS` 10 条）、`top_k`（默认 3，1–5）、
`filters`；候选扫描 `KB_VERIFY_SCAN_LIMIT` 300 块。逐条返回 `claim` / `verdict` / `best_quote` /
`context` / `flags` / `locator` / `matches[]`。

## 10. 证据里的真实插图（figures，1.7.0）

1.7.0 之前，图只能当文字用：图注可以检索，图形本身得自己打开 PDF 才看得到。1.7.0 把图带进对话，
但**不把图塞进工具结果**：引擎在入库时把图裁出来落盘，检索结果里给一条现成的 markdown 图片语法，
模型原样贴进回复，客户端按路径取图。

### 10.1 字段表

每条 evidence 的 `figures` 是数组，最多 `KB_FIG_LIMIT`（默认 2）条：

| 字段 | 内容 | 说明 |
|---|---|---|
| `page` | PDF 物理页码（1 基） | 与 `chunks.page_start`、`§章节 · p.N` 同一套编号 |
| `label` | 图号，如 `Fig 2` / `Table 1` / `图 3`；没图注时为 `null` | 从图注首词归一，`Fig.` / `Figure` 都收成 `Fig` |
| `caption` | 转录的图注（清软连字符与零宽字符、空白压平，≤600 字） | 原样转录，不做总结 |
| `path` | 本地绝对路径 | 拼自「库根 + 表里的相对路径」（如 `<库根>/figures/12/p004-f1.png`） |
| `url` | 同上，正斜杠形式 | markdown 里最稳，Windows 反斜杠不用自己转 |
| `md` | `![图注](<路径>)` | **直接用这个**，不要自己拼 |
| `w` / `h` | 像素宽高 | 已按 `KB_FIG_MAX_PX` 缩过 |
| `bytes` | 落盘字节数 | PNG 超 `KB_FIG_PNG_MAX` 时是转 JPEG 后的大小 |

### 10.2 字段形状（fixture 实测，路径与图注为占位）

合成 fixture（4 页，石墨烯 CVD 题材：带图注的位图、页眉小 logo + 无图注矢量图、无图注大位图、
噪点位图）上的实测：`extract_figures` 一轮 **3 张 / 约 0.24 s**，幂等重跑 `added=0, skipped=3`。
一条证据挂上去后长这样：

```json
[{"page": 4, "label": "Fig 2",
  "caption": "Fig. 2 | Graphene domains coalesce on the Cu(111) surface as growth time increases.",
  "path": "<库根>/figures/12/p004-f1.png",
  "url":  "<库根>/figures/12/p004-f1.png",
  "md":   "![Fig 2 · p.4](<…/figures/12/p004-f1.png>)",
  "w": 1018, "h": 719, "bytes": 96241}]
```

`md` 的 alt 部分是 `label · p.页码`（没 label 时只有 `p.页码`）——图加载不出来时它就是读者唯一
能看到的说明，所以**不要自己改写**。

### 10.3 模型该怎么用

1. **把 `md` 原样写进回复**。不要重写成 `![](…)`、不要换成相对路径、不要转成 base64——
   客户端认的是这条现成语法，自己拼十有八九断图。
2. **只在图与结论直接相关时贴**。证据讲畴合并，就贴那张畴合并的图；“这一页里最大的图”贴出去
   只会让人误读。检索只挂「图号命中」或「页码落在这张图上」的图，两条都不中时整字段省略。
3. **一次最多 2 张**。一张图在小屏上就是半屏，三张以上会把正文挤没；要看更多，用
   `kb_figures({doc: <id>, limit: 30})` 单独取。
4. **图注跟着图走**。`caption` 是原文转录，不要压缩成一句、也不要翻译后当原文引用。
5. **图不替代引文**。`figures` 是展示层补充，事实来源仍然是 `quote` + `locator`。

### 10.4 与 HTML 答案页的 `figure` 块的区别

§8.2.1 的 `figure` 块是给 **HTML 报告**用的，`src` 要 `data:image/…;base64`——报告是自包含
单文件，得能单独发出去。对话里的 `figures` 走**路径**：客户端与库同机，按路径取图零 token、可缓存。
两者不共用字段，别把 `path` 塞进 `figure.src`（渲染器只认 `data:`，超限或非 `data:` 会降级成提示框）。

---

## 11. 引用块 + 参考文献（引用格式 v4）

### 11.1 契约

| 项 | 规则 |
|---|---|
| 编号 | 只有一套：本次 `evidence` 的 1 基下标。正文引用块 `[n]`、末尾参考文献 `[n]`、HTML 页上标 `[n]` 指向同一条；第二跳接续上一轮最大编号，不重新从 1 排 |
| 正文 | 取自库内文献的内容（原句、数据、结论）进引用块：`> **[n]** ❝ 逐字原句（<cite> · §章节 · p.页码）`，`<cite>` 照抄 evidence 的 `cite` 字段（`首作者 · 年份 · 期刊`）——只写 `[n]` 与章节时读者必须翻到末尾才知道这条是谁，等于没标出处；引用块**外面**才是模型自己的综合与推断。正文句末的引注写**上标数字**（Unicode `¹ ² ³`，多位数连写 `¹²`），不写 `[1]` —— `[n]` 只留给引用块首与参考文献列表，两边对照才找得到 |
| 参考文献 | 回答末尾固定 `## 参考文献`；每条**一行**标准引用：`**[n]** 作者. 题目. *刊名*, 年份. DOI: [10.xxxx/…](https://doi.org/…)`（GB/T 7714 的骨架，字段之间是句号不是间隔号），条目之间空一行分隔。**不再有三行结构**：题目行 + 元信息行 + `↳ 上下文` 行，靠的是行尾两个空格维持 markdown 硬换行 —— 模型整段照抄时尾随空格十有八九被吃掉，三行并成一行，渲染出来是 `…chemical vapour deposition on copper Carbon · 2024 · Author A… ↳ However, growing…` 一堵墙 |
| 缺项 | 缺哪样就在行尾方括号标哪样：`〔作者未记录〕〔期刊未记录〕`——不猜、不拿文件名顶替，也不装作齐全。**书不算缺期刊**：`doc_type=book/book_chapter` 时刊名槽位写出版社（`*Springer*, 2016.`）；**arXiv 预印本也不算缺期刊**：槽位写「arXiv 预印本」，DOI 显示成 `arXiv:2401.00001` 链到 arxiv.org/abs |
| 高亮 / 推断标记 | 参考文献条目**不贴原句**（原句在正文引用块里），因此也没有数值加粗；`flags` 含 `[推断性措辞]` / `[邻近句推断]` 的条目在行尾标 `〔原文推断表述〕`。HTML 答案页仍按原口径：上下文数值 `<span class="hl">`、推断标记 chip |
| 物理量 | **HTML 答案页**里按排版惯例处理：变量斜体、角标正体 —— `Tc` → `<i>T</i><sub>c</sub>`（白名单：Tc/Tg/Tm/Tf/Eg/Ef/Ec/Ev/Hc/Ps/Ms/Bc；不做通用识别，否则 `It`/`In`/`At` 这类常用词会被误伤）。markdown 侧的 `_quant_md()`（`Tc` → `*T*c`）保留能力但暂无落点：引用格式 v4 起参考文献不再贴原句 |
| 化学式 | **HTML 答案页**里的化学式自动转下标：`C2H4` → `C₂H₄`（`_chem_subscripts()`，只认「元素符号+数字」重复 ≥2 组的 token；`900 °C`、`Fig. 2`、`Cu(111)` 不动）。用 Unicode 下标而非 `<sub>`：聊天 markdown 没有下标语法，内联 HTML 依赖宿主渲染器 |
| 无证据 | 本次没有任何文献内容时整块省略，不造空的「参考文献」标题 |

为什么不让模型自己重排编号：错号是溯源链最容易断的一环（`_ans_validate` 只在 HTML 这一层拦越界，
文本层拦不住）。引擎按 evidence 下标拼好、渲染器原样打印、模型整段粘贴，三处天然对得上。

### 11.2 工具结果的形态

`search` / `rag` 的响应新增字符串字段 `reference_block`（无证据时为空串）：

```text
## 参考文献

**[1]** Author A; Author B. Example title of a graphene CVD study. *Carbon*, 2024. DOI: [10.5555/12345678](https://doi.org/10.5555/12345678)
```

- 条目之间是**空行**（markdown 段落），不是尾随空格硬换行 —— 空行是唯一不依赖渲染器脾气的换行。
- 挂在 `_search_core` 里、**写缓存之前**：缓存存的是整份响应，晚一步就会出现「第一次有、缓存命中没有」。
- 三层渲染器各有一个入口，行为一致：DSH 静态半边 `pushRefBlock()`（`npm-package/lib/index.js`）、
  DSH 动态半边 `withRefs()`（`plugin/host.js`）、MCP `_push_refs()`（`mcp-server/engine_client.py`）。
  quick / deep 两条返回路径都覆盖 —— 静态半边曾经在 quick 分支上提前 `return`，所以两处都要挂。
- 拼接逻辑集中在引擎的 `_refs_block_md()` / `_ref_entry_md()`：`authors / title / journal / year / doi / flags`
  全部取自证据元数据，只做「清洗 + 拼标点」，不改写、不补全；缺项与推断标记以方括号缀在行尾。

### 11.3 HTML 答案页

「知识库来源」小节改为 **参考文献**（`<section id="refs">`），每条 `<li id="ref-N">`：

```html
<li id="ref-1">
  <div class="ev-t"><a href="https://doi.org/…">题目</a></div>
  <div class="ev-m">期刊 · 年份 · 作者 · §Methods · p.4<span class="evflag">[数值] [邻近句推断]</span></div>
  <div class="ev-q">上下文… <span class="hl">900 °C</span> …</div>
  <div class="ev-f">DOI … · score … · Zotero 打开</div>
</li>
```

`<ol class="ev">` 的计数器就是编号，与正文 `<sup class="c">[n]</sup>` 同源；`_answer_evidence()`
因此把 `quote` / `context` / `flags` 一并透传（以前只传 `snippet`，页面上看不到原句与推断标记）。

### 11.4 提示层

`npm-package/lib/guidance.js`（`plugin/host.js` 由 `tools/sync-host-guidance.mjs` 生成镜像）：

- 调用纪律第 7 条：文献内容进引用块、编号＝evidence 序号、标题不进正文；
- 第 8 条：回答末尾必须有 `## 参考文献`，粘贴 `reference_block`，**编号不得重排**；
- `reference-block` 结果规则：每次检索都提示一次（这是输出格式，不是偶发告警）；
- `DETAIL_QUOTE_RULE` 与意图自检第 ② 项同步成引用块口径。

### 11.5 测试

`tests/suites/s_cite_block.py`（fast，无模型，100+ 条断言）：纯函数（区间合并、markdown 转义、
作者收口、题目清洗、DOI/arXiv 链接、缺项标注）、search / rag 的 `reference_block` 形态
（一条一行、空行分段、不贴原句）、无命中不造空标题、HTML 小节与上标同号、
渲染器漂移守卫（`pushRefBlock` / `_push_refs` / `guidance.js` + `reference_block` 字样）。

### 11.5.1 排版框架（改字体看这里）

引用块的**字体/字号/行高/对齐**不在各条 CSS 里，收敛成 `kb_engine.py` 的 `_ANS_TYPE` 令牌表：

```python
_ANS_TYPE = {
    "serif": '"Times New Roman","Nimbus Roman",Galaxy,Georgia,"Songti SC","SimSun",serif',
    "quote_size": "14.6px", "quote_lh": "1.78", "quote_align": "justify",
    "meta_size": "12.6px", "refn_size": "13px", "title_size": "14.2px", "note_size": "12.6px",
    ...
}
```

- `_ans_type_css()` 把令牌渲染成 `:root{--kb-serif:…;--kb-quote-size:…}` + 规则，**排在样式表最后一层**，
  所以能压过 compat 层的老 `.ev-q`（sans 字体栈）。
- 改风格只改这张表；想看效果跑 `python tools/kb_type_preview.py [--open]`——样张与真实条目同构，
  不再需要开一份真实答案页去比对字号层级。
- 卡片（DSH 侧）不进这套：它的字号由宿主 UI 决定，`styles` 里只管颜色与间距。
- **聊天里的引用块**另走一条窄规则：宿主 markdown 不接受内联 HTML（bundle 里没有
  `rehype-raw` / `allowDangerousHtml`），所以 `client.js` 在 `apply()` 里注入
  `[class*="_markdown"] blockquote{…}` —— 字体 + 下面这张卡片（这个子串同时匹配 0.2 的
  `_markdown_` 与 0.3 的 `<hash>_markdown`）。

**引用块的卡片样式（用户 2026-12-07 从五版草样里选定 D 版）**：左侧强调色条 + 浅色底 + 编号徽章。
`npm-package/lib/client.js` 的 `CHAT_TYPE.card` / `CHAT_TYPE.badge` 两条字符串就是全部实现：

| 部位 | 取值 | 为什么这么写 |
|---|---|---|
| 左条 | `4px solid var(--dsw-alias-brand-primary, #4a8cf7)` | DSH 0.3+ 的主题变量；宿主没给变量就回退蓝 |
| 底色 | `color-mix(in srgb, var(--dsw-alias-brand-primary, #4a8cf7) 6%, transparent)`，前置一条 `rgba(74,140,247,.055)` 兜底 | 半透明洗色，深浅主题都成立 |
| 边框 / 圆角 | `1px color-mix(… 16%, transparent)`（前置 `rgba(74,140,247,.16)` 兜底） + `0 9px 9px 0` | 右侧圆角，左侧留直角——引文从左边"挂"在正文上 |
| 徽章 | `blockquote>p:first-child>strong:first-child` | 首行 `**[n]**` 在 DOM 里就是这个位置，不用额外标记、也不用模型改写；选择器落空时退化成普通加粗 |
| 盒子属性 | 一律 `!important` | 宿主的 `.markdown blockquote` 自带 padding / border-left，权重同级；靠"后注入"赢不稳，盒子属性必须硬压 |

四种观感备选（当时用来选型的草样，留在 `_tmp/styles/variants.png` 那份对照图的说明里）：
A 现状只有左灰线、B 灰底圆角、C 无竖线整块卡片、E 真代码围栏（链接/斜体/上标全丢，不可取）。
**没有选 E 的技术原因**：代码围栏是纯文本，`[DOI](…)` 链接、`*刊名*` 斜体、`¹²` 上标全部失效，
`**[7]**` 会原样漏出——"看起来像代码块"要的是底色，不是等宽字体。

**开关**：会话标题栏 `kb` 胶囊旁边的「**字**」按钮，点一下立刻切换（不必重载插件），选择写
`localStorage['kb-rag.chatFont']`（`on` / `off`），刷新后保持；默认开。关掉 = 回到宿主默认的纯竖线。
代价不变：它作用于**所有 markdown 引用块**，不只 kb-rag 的答案——CSS 没法按内容挑段落
（宿主会剥掉内联 HTML，没有可挂的 class）；正文/代码/表格不受影响。

**参考文献块里不放原句**（2026-12-07 修正，引用格式 v4）：`_ref_entry_md()` 只拼一行引用条目
（`作者. 题目. 刊名, 年份. DOI`），原句与 `§章节 · p.页码` 留在回答正文的引用块里
（`> **[n]** ❝ 原句（<cite> · § · p.）`）。三条理由：

1. **三行结构靠不住**。旧版是「题目 + 行尾两个空格硬换行 / NBSP 缩进元信息行 / `↳ 上下文`」，
   而硬换行在 markdown 里就是**行尾两个空格** —— 模型整段照抄时尾随空格十有八九被吃掉，
   三行并成一行：`…chemical vapour deposition on copper Carbon · 2024 · Author A… ↳ However, growing…`
   （用户实测原话：「文献格式还是不对」）。只有**空行分段**是各家渲染器都认的换行。
2. **语义不同**。参考文献回答「这条引自哪篇」，要能整段复制进论文；原句回答「这条说了什么」，
   已经在正文引用块里逐字给出、还带 `§` 与页码。搬进参考文献只是把正文再抄一遍。
3. **噪声一起消失**。旧版上下文里会带 PDF 行号残留（`could be 15 of interest`）、跑到一半的
   参考文献条目（`[44] V.`）这类东西 —— 不贴，就没有这个问题。

顺带作废 2026-12-06 那条「参考文献里不用 `>` 引用块」的顾虑：参考文献里已经没有需要区分字体的段落了。

### 11.6 工具调用卡片：看得见在查什么

`kb_search` / `kb_rag` 的 `presentationMeta.sourcesMeta` 新增 `query`、`library_docs`（引擎每次检索
带一次 `SELECT COUNT(*) FROM docs`）、`n_docs`（本次命中的不同文献数）；`sources[]` 每条多
`journal` 与 `page`（`p.4` / `p.4–5`）。客户端卡片（`plugin/client.js` 与 `npm-package/lib/client.js`，
两半同实现）据此渲染：

- 标题：`kb-rag 访问文献 · N 篇`（没有结构化数据时退回「知识库来源」）；
- 第二行：`检索：<query> · 库内 318 篇 · 本次访问 N 篇`；
- 每条来源：`[n] 标题` + **期刊斜体、年份加粗**（学术引用习惯），首作者 / §章节 / p.页码保持灰字
  （`styles.strong`：`fontWeight:700` + 正常字色，从 `.rest` 的 muted 里拎出来）；
- **本地 PDF 优先**：`sources[]` 带上文档的绝对 `path`（只走 presentationMeta，不进模型读到的文本）；
  标题在 `props.openFile` 可用时变成按钮 —— 点它调宿主的 `openFile(path)`，在**右侧文档预览**里打开，
  DOI 退成标题旁的小链接；没有本地文件（或旧宿主没有 `openFile`）时标题才直接是 DOI 网页链接；
- 调用进行中：`检索中：<query>` + 阶段（混合召回 / 精排 + 引文链）+ 已等待秒数。

文本通道同步：来源列表的元信息行追加 `库内 N 篇`（DSH 两半与 MCP 一致），不展开卡片也能看到库规模。
卡片只是**投影**：拿不到 `presentationMeta` 的旧宿主会退回解析结果文本里的 `N. [标题](DOI)`——
所以两条通道都要保留，不能只做卡片。

`kb_verify` 同样有卡片投影（`verifyMeta`）：把每条 claim 的 `locator`（`标题 · 1993 · §Methods · seq=1`）
按标题去重成 sources，`kind="verify"` 让标题变成「kb-rag 核对原文 · N 篇」、说明行变成
「核对 M 条 claim · 涉及 N 篇原文」——核对不是检索，措辞不能混。

**边界（实测源码，不是猜测）**：DSH 的 markdown 链接只放行 `http:` / `https:` / `mailto:`
（`dsh-web-frontend` 里 `cw()` 的白名单，其余 scheme 直接渲染成纯文本）。所以**回答正文里的
「参考文献」条目无法自己唤起侧栏**——`file:///…`、`dsh-resource://…` 写进 markdown 都会变成不可点的
文字。侧栏入口只做在工具卡片上（`props.openFile`）；正文条目保留 DOI 网页链接与 Zotero 打开，
两侧同号，读者从卡片跳原文、从正文看结论。

### 11.7 最后一行的来源声明（`source_note`）

回答最后一行不再是一句固定文案：引擎按本次检索拼好，模型照抄。

| 场景 | 句子 |
|---|---|
| 深度检索（跑了精排） | `以上内容全部由 [kb-rag](…) 查询本地 318 篇文献整理：本轮第 2 次检索 · 扫描 23,680 块 · 精排 1 轮；主题相关 12 篇（高度相关 3 篇），耗时 1.2 s。` |
| 快速检索（无精排） | `……整理：检索 1 次 · 扫描 2,340 块 · 未精排；主题相关 3 篇，耗时 18 ms。` |
| 无命中 | `……整理：检索 1 次 · 扫描 120 块 · 未精排；本次未命中，耗时 12 ms。` |
| 库规模未知 | `以上内容全部由 kb-rag 查询本地文献库整理：……` |

计数口径：`related_docs` = 最佳块分 ≥ `KB_MIN_RERANK`（0.10）的**文档数**；`highly_related_docs`
= 最佳块分 ≥ `KB_MIN_RERANK_HIGH`（0.65；实测库内 0.65–1.37、库外 0.004–0.038，落在两簇之间）。
两者都是**文档级**（同一篇多块只算一篇）。quick 模式的 RRF 融合分没有绝对含义，所以只报
`len(results)` 并注明"未拆分高度相关"——**编一个分层数字比不写更糟**。

三层渲染器都把这句打在工具结果最后（DSH 两半 `pushLastLineNote` / `pushSourceNote`、
MCP `_push_source_note`），模型不需要自己数篇数。

句子里的检索规模来自引擎的 `stats`：`scanned`（扫描块数）、`reranked`（是否真跑了精排）。
**凝练口径**：召回通道（`channels`/`channel_label`）与精排候选池（`pool`）留在 `stats` 里给
卡片/页面用，不塞进句子——一行里四个数（次数、扫描、精排、相关+耗时）足够判断“这次查得值不值”。
「本轮第 N 次检索」的 N 由宿主数（`bumpQueryNo(exec)`，会话内 `kbCalls` 计数，随请求的
`query_no` 传给引擎）；引擎自己不猜次数，宿主没传就写 `检索 1 次`。
检索耗时（`total_ms`）拼在同一句末尾——回答生成完之后，用户最后看到的一行里就有
「查得有多深 + 多少篇相关 + 花了多久」；缓存命中时写 `检索耗时 0 ms（缓存命中）`。

句子里的 `kb-rag` 是**指向仓库的 markdown 链接**：`[kb-rag](https://github.com/Breeze136/dsh-kb-rag)`
（引擎常量 `KB_REPO_URL`）。聊天里渲染成可点的高亮链接；HTML 答案页由 `_ans_note_html()`
把同一条 markdown 转成 `<a>`（只放行 http(s)），所以两个面都点得动。

### 11.8 耗时拆分（`timing`）

响应新增 `timing`：`{"load_ms", "recall_ms", "rerank_ms", "total_ms"}`。

| 字段 | 含义 | 口径 |
|---|---|---|
| `load_ms` | 语料载入 | 从 `_search_core` 打开连接读到行集合为止（含内存缓存命中，命中时接近 0） |
| `recall_ms` | **召回**：嵌入 + 关键词 + RRF 融合 | 从模式分派前到精排前，含嵌入模型的**推理**时间 |
| `rerank_ms` | **精排**：cross-encoder 推理 | 只包 `rerank(query, texts)`；没跑精排（quick / keyword / 候选不足）时为 **null**，不是 0 |
| `total_ms` | 本次检索总耗时 | 与响应顶层的 `ms` 同一个值（不再两次取时钟） |

显示位置：卡片元信息 `深度检索 · 混合检索 · 检索 412ms · 精排 280ms`；工具文本的元信息行追加
`召回 Xms · 精排 Yms`（MCP 同）；HTML 答案页页脚 `检索 1.2 s · 召回 120 ms · 精排 280 ms · 渲染 9 ms`。

**边界**：这里没有「LLM 生成本身」的耗时。工具在模型开始写答案**之前**就返回了，引擎与插件都
观察不到生成过程；DSH 自己在消息/轮次上显示时长。要把 LLM 耗时写进回答末尾，只能由宿主侧按轮次
计时后回填（属宿主改动，不在本仓库）。"推理耗时"在本仓库里指**精排/嵌入模型的推理**，与 LLM 生成分开算。
