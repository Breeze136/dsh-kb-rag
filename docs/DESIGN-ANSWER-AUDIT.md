# 答案审计（answer audit）：交付后的「按参考文献查表 → 回读原文」

> 状态：1.8.0 已接入引擎（`cmd_verify` 的 `answer` 分支；`tests/suites/s_answer_audit.py` 守规则与输出形状）。
> 下文保留原设计记录；原型夹具路径是历史记录，当前回归以测试套件为准。

## 1. 要解决什么

现在的答案契约有三类追问（`kb-answer-quality`）：这句是谁说的 / 数字和原文一致吗 / 这是原文还是推断。
写之前有 `kb_verify` 闸门，写完只有"靠模型自律的 8 条自检"。缺的是**交付后的一次机器回读**：

- 引用块里的「逐字原句」真的逐字吗？（模型抄的时候常删转折、换主语、拼两句）
- 这条原句真的在 `[n]` 指向的那篇文献里吗？（出处挂错、编号漂移）
- 上下文是否被曲解？原文 `expected / presumed` 有没有被写成实测？否定句有没有被写成肯定？
- 局部条件（温度 / 气氛 / 衬底 / 方法）有没有被丢成"通用结论"？
- 回答里的数字在这篇里存在吗？还是从别篇搬来的（620 °C 事故的形态）？

审计把这些变成**可判定的输出**，不再依赖"我记得检查过"。

## 2. 路线：查表优先，不做全库模糊搜索

用户口径：**按返回文献的库查表即可**。据此定主路径：

```
回答 markdown
  ├─ ## 参考文献  **[n]** …            → 引用条目（作者 / 题名 / 刊 / 年 / DOI）
  ├─ > **[n]** ❝ 原句（cite · § · p.） → 待验原句 + 引用块自述出处
  └─ 引用块外的正文句 + 上标 ¹²³      → 结论句（越界/条件/推断的判定对象）
        ↓
① 查表 resolve_ref(条目)：
     DOI 精确 → docs.doi
     题名 token 覆盖率 ≥0.6 且 ≥4 token → docs.title
     作者串 + 年份 → docs.authors/year
        ↓ doc_id
② 文档内定位 locate_in_doc：只在**这一篇**的 blocks 里找逐字原句 → seq / 章节 / 页码
   命中不了才做全库兜底，用来区分「张冠李戴（别篇有）」与「原文没有（哪都没有）」
        ↓
③ 按 depth 重读：block=邻块±1 / section=整节 / doc=全文
        ↓
④ 规则判定（12 类）→ `## 信息验证` 表 + JSON
```

**为什么不用全库模糊搜索做主路径**：13 篇时能跑（模糊搜索 190 ms），但库一大就退化成 O(全库)，
且"最像的那一段"经常落在隔壁文献上 —— 越像越静默。查表把范围先锁到一篇，剩下的查找
是"这一篇里有没有"，不存在歧义。

## 3. 读多深：四个档位与实测成本

| depth | 读什么 | 用途 | 实测（3 条引用） |
|---|---|---|---|
| `block` | 命中块 ±1 块 | 只看一句话的紧邻上下文 | ~120 ms |
| `section` | 该块所在的整节（同 section 连续块） | **默认**：条件、程序段、相邻论断都在这一节里 | 137–210 ms |
| `doc` | 该篇全部 chunks（= 全文，不重解析 PDF） | 找反证句、越界、全篇数字核对 | 640–740 ms |

全文之所以便宜：**入库时 chunks 就是全文**，按 `seq` 拼回来即可，`kb.fulltexts()` 缓存一次全库
（13 篇 ≈ 700 k 字符，几百毫秒只花一次）。不需要重新解析 PDF，也不依赖原文件还在不在。

## 4. 判定词表（12 条规则）

级别：`fail` = 必须改；`warn` = 需说明或补标注；`info` = 提示，不参与通过/存疑判定。

| # | code | 级别 | 判定依据 |
|---|---|---|---|
| 1 | `ref_unresolved` | fail | 参考文献条目在 `docs` 表查不到（DOI/题名/作者全未命中） |
| 2 | `quote_edited` | fail | 文档内覆盖率 0.85–0.999：原句被改动，附 diff（answer 侧 vs source 侧） |
| 3 | `quote_unverified` | warn | 覆盖率 <0.85：文档内无逐字命中 |
| 4 | `misattributed` | fail | 本文找不到，但别篇**逐字**有 → 出处挂错，报出真实 doc/seq |
| 5 | `quote_grafted` | fail | 原句里存在 18 字符片段（含数字或 ≥4 词）本文没有、别篇逐字有 → 两篇缝成一句 |
| 6 | `quote_spliced` | fail | 整体查无，但前后两半分属两处（跨文献 / 同篇跨段） |
| 7 | `quote_absent` | fail | 本文与其他文献都没有这条原句 |
| 8 | `cite_year_mismatch` / `cite_author_mismatch` / `section_drift` | warn | 引用块自述出处与查表结果不符（年份、作者、章节） |
| 9 | `inference_leak` | warn | 原文对应句 ±2 句内有 `presumed/expected/may…`，回答句无任何对冲词 → 推断被写成实测 |
| 10 | `polarity_flip` | fail | 原文句含否定/排除（not / no / without / 未 / 无…），回答句写成肯定，且共享主体词 |
| 11 | `condition_dropped` | warn | 原文有 temp/atm/substrate/method 槽，回答句缺 ≥2 个 → 局部结论写成通用 |
| 12 | `number_absent` | fail | 回答句里的「数值+单位」在该篇全文找不到；若别篇有 → 标"跨文献拼接嫌疑"（同主题）或"库内另有该数值"（主题不同） |
| — | `unit_unstated` | info | 数字在文中出现但单位来自表头（`Thickness (nm)`）→ 引用时不要补单位 |
| — | `claim_overreach` | warn | 回答用"最优 / 必须 / 必然 / 证明"等评价词，原文无对应表述 |
| — | `overreach` | warn | 引文主体词在全篇一次都没出现 |
| — | `unsourced_number` | warn | **无编号断言**里的数字在库内任何一篇都找不到 |

编号与格式（机械项，与 `kb-answer-quality` 的 8 条自检一一对应）：
`sup_without_ref`（上标无条目，fail）、`quote_without_ref`（引用块无条目，fail）、
`ref_not_used`（条目未使用，warn）、`bracket_citation`（正文用 `[n]` 而非上标，warn）、
`no_ref_block`（fail）、`cite_missing`（info）、`no_source_note`、`no_stats_line`。

## 5. 输出契约

### 5.1 对话里贴的表

```markdown
## 信息验证（按参考文献查表 → 回读原文）

| # | 原句 | 查表落点（重读深度） | 判定 | 依据 |
|---|---|---|---|---|
| [1] | Ultra-thin 2D -Fe2O3 was grown on mica and … | doc8#24 §Methods · 读 8 块/6.7k 字 | ✗原句被改写 | doc 内覆盖率 0.909 |
| [2] | (verbatim) We fabricated thin films of α- and … | doc6#1 §Abstract · 读 2 块/1.4k 字 | ⚠条件丢失 ⚠评价词无原文 | 回答缺条件 atm/method（原文有）… |
| [3] | 100/24.8/13.4 Not Measured [28] CVD SrTiO3 … | doc5#20 §Results · 读 6 块/5.1k 字 | ✓ 逐字一致 | 命中原文（doi，覆盖率 1.00） |

**结论**：5 条引用 → 通过 1 / 存疑 1 / 需修正 3（FAIL）
```

`doc` 后是 `docs.id`，`#` 后是 `chunks.seq` —— 两者都写出来，读者能一条命令回到原文：

```bash
sqlite3 .kb/kb.sqlite "select seq,section,substr(text,1,400) from chunks where doc_id=8 and seq=24"
```

`depth=doc` 时另出一段「全文里读到的否定/限定表述（候选，非判定）」，最多 3 条/条引用，
要求与引文共享 ≥2 个主体词、且不是表格行（`_prose_score ≥ 0.40`）。

### 5.2 机器可读 JSON

```json
{"depth":"section",
 "checks":[{"n":1,"quote":"…","resolved":{"doc_id":8,"how":"title"},
            "locate":{"kind":"edited","ratio":0.909,"seq":24,"section":"Methods","page":[9,13]},
            "context":{"depth":"section","blocks":8,"chars":6700},
            "findings":[{"code":"quote_edited","sev":"fail","diff":[…]}]}],
 "integrity":[…], "format":[…], "uncited_claims":[…], "unsourced_numbers":[…],
 "summary":{"quotes":3,"ok":0,"warn":2,"fail":1,"by_code":{…},"verdict":"fail"},
 "ms":206}
```

## 6. 接口：挂在 `kb_verify` 上，不新增工具

`kb_verify` 已有"把回查原句变成显式调用"的语义，审计是它的第二个入口 —— 写作前查 claim、
写作后查答案。工具数不变（13 个业务工具的断言不用动）。

```
kb_verify({ answer: "<刚生成的回答 markdown>", depth: "section"|"block"|"doc", refs?: {n:{doc_id,seq}} })
→ { ok, mode:"answer", checks[], integrity[], format[], summary{…}, report_md }
```

- `refs` 可选：宿主若把本轮 evidence 的 `n→{doc_id,seq}` 一并传进来，可加做「编号是否指向同一篇」的硬校验
  （`ref_mismatch`）。不传也能跑 —— 锚点是原句本身，隔一轮、换会话、别人给的回答一样能审。
- `answer` 与 `claims` 互斥：给了 `answer` 走审计，给了 `claims` 走原闸门。
- 与 `kb_rag` 的关系：**不在 rag 里自动跑**（那是每次检索都付审计成本，且多数答案不需要）。
  由 skill 层要求"交付前调一次"，用户说"不用审"就跳过。

触发话术（写进 `kb-answer-quality` 第六节）：

> 交付前跑一次 `kb_verify({answer: <本次回答>})`；`verdict=fail` 的条目回原文重抄或降级为推断，
> 改完再跑一次确认。用户明确说"不用核"才跳过。

## 7. 与现有契约的关系

| 现有契约 | 审计怎么接 |
|---|---|
| 8 条自检 | 机械项全部可判（cite/上标/参考文献/来源说明/stats_line），省掉人工核对 |
| 数字纪律（只引 `quote` 逐字） | `quote_edited` + `number_absent` 直接抓"改单位/补范围/取别篇" |
| 推断三层 | `inference_leak` 判"原文推断被写成实测"；原文侧的 `[推断性措辞]/[邻近句推断]` 与 `quote_flags` 同源 |
| 7.3 基线指纹 | 审计 JSON 可直接当指纹（每条引用挂了 doc/seq/覆盖率/判定），下次库变了做 diff |
| 7.4 翻案变更单 | `misattributed` / `number_absent` 给出"旧依据在哪篇、新依据在哪篇" |

## 8. 实测（本机，13 篇 / 1202 块，CPU）

| 夹具 | 注入的缺陷 | 结果 | 耗时 |
|---|---|---|---|
| `case_a.md` | 无（引用块逐字复制，正文带条件与上标） | 3 条全过，`PASS` | 137 ms（section）/ 639 ms（doc） |
| `case_b.md` | ①原句改写 ②"最优生长温度" ③条件丢失 ④两篇缝一句 ⑤编造原句+620 °C ⑥章节漂移 ⑦缺 stats_line | 7/7 命中：`quote_edited`、`claim_overreach`+`condition_dropped`、`quote_grafted`、`quote_absent`+`number_absent`、`section_drift`、`no_stats_line` | 206 ms（section）/ 737 ms（doc） |

审出来的东西长什么样（`case_b` 实跑节选）：

```
| [1] | Ultra-thin 2D -Fe2O3 was grown on mica and … | doc8#24 §Methods | ✗原句被改写 | 覆盖率 0.909 |
| [4] | (verbatim) We fabricated … conditions，并用 CVD mica 1.95/4.2/15 样品验证 | doc6#1 §Abstract | ⚠难以定位 ✗片段来自他篇 | 原句有一部分来自《Chemical Vapor Deposition of F》（doc=5 seq=20） |
| [5] | The films were annealed at 620 °C in air for 2 h. | doc5#- | ✗原文无此句 ✗数字不在原文 | 620 °C 在本文全文都找不到；库内另有该数值（《Structural and magnetic…》，主题不同） |
```

## 9. 接入清单（改哪些文件）

| 层 | 文件 | 改动 |
|---|---|---|
| 引擎 | `kb_engine.py` | 新增一节（约 500 行）：`parse_answer` / `resolve_ref` / `locate_in_doc` / `graft` / `read_context` / 12 条规则 / `_audit_md`；`cmd_verify` 加 `answer` 分支；`VERSION` 升位 |
| 引擎副本 | `npm-package/` 里的 `kb_engine.py` | 与根目录**逐字节一致**（发版闸门会校验） |
| MCP | `mcp-server/server.py` | `kb_verify` schema 加 `answer` / `depth` / `refs`；`render_terminal.py` 加表格渲染 |
| 插件 Host | `plugin/host.js` / `npm-package/lib/index.js` | 工具描述补新参数；结果里的 `report_md` 直接透传 |
| 技能 | `docs/skills/kb-answer-quality.md` + `agents/*/plugin/skills/kb-answer-quality/SKILL.md`（4 份） | 加第六节「交付后审计」 |
| 文档 | `docs/OUTPUT-FORMAT.md`（§11 后）+ 本文件 + `README(run)` 工具表 | 输出契约与工具清单各补一行 |
| 测试 | `tests/suites/s_answer_audit.py` | 免模型夹具：两条 case（合规/缺陷）断言 verdict 与 `by_code`；`tests/run.py` 登记 SUITE |
| 发版 | `CHANGELOG.md`、`docs/UPGRADE-<ver>.md` | 行为变更是"新增可选参数"，不动默认路径 |

## 10. 实测暴露并修掉的缺陷（2026-12-07 一轮真实问答）

按"真实提问 → 真实检索 → 真写答案 → 审计"的顺序跑了两类问题（库外领域：PostgreSQL MVCC；
库内：Kan 2019 的 mist CVD 条件），下面 12 条是这一轮**被自己的答案撞出来**的，均已修：

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 改写过的原句被判"原文没有"（覆盖率 0.227） | 拿 200 字符的 quote 去和 2 000 字符的整块比 ratio，被长度稀释 | 探针粗筛 + `get_matching_blocks` 覆盖率 |
| 2 | 每条引用都报"推断当实测" | 按整节/全文搜 modal 词，6.7 k 字里必有一个 `may` | 窗口收到"本句 + 前一句" |
| 3 | 表格里的 `15 nm` 判"数字不在原文" | 单位写在表头（`Thickness (nm)`），不在句子里 | `_number_where` 返回 `unit`/`bare`，后者记 `unit_unstated`(info) |
| 4 | 回答标题被当成一条断言 | 解析不分标题与正文 | `^\s*#{1,6}\s` 跳过 |
| 5 | 中英混排的拼接句（`…conditions，并用 CVD mica 1.95/4.2/15 样品验证`）检测不到 | 22 字符等长窗口被中文打断；diff 的 answer 侧只剩 `,并用` 三个字 | 18 字符短窗口 + 词首作起点，命中片段须含数字或 ≥4 词 |
| 6 | `~10⁻⁶ Torr` 被当成上标引注 `[6]`，报"上标无条目" | 上标正则不区分指数与引注 | 前接 `⁻⁺ˉ` 或后接量纲单位 → 丢弃 |
| 7 | 合规的"库内无资料"答案被判 fail（缺参考文献） | 没有"无资料"这条合法形态 | `NO_DATA` 声明 + 无引用块 → `no_data_declared`(info)，并禁止贴无关条目凑数 |
| 8 | `section` 深度读了 257 块 / 236 k 字（878 ms） | 一本书的 `§Introduction` 横跨整本 | 本节 >40 块 → 退到命中块 ±20 |
| 9 | "生长条件"那句被配到"磁化"那个引用块上 | `claims_by_n` 只按编号配对，同编号多引用块时串位 | 按文档位置配：结论句 → 其后最近的同号引用块 |
| 10 | 一条完整条件断言被切成 4 段，逐段"缺条件" | 中文分号被当句末 | 只按 `。！？.!?` 切句 |
| 11 | 每条引用都报"推断当实测"（第二形态） | 相邻句是整节总结 `These results indicate that … is a nice technique` | 排除以 These results / Therefore / 因此 开头的总结句 |
| 12 | 推断窗口的主题交集恒为真 | 窗口包含被检句自身，自比 | 判主题前先剔掉 `src_sent` |

**未被规则覆盖、只能靠模型的**：`case_d` 里"相选择由什么决定"——本次检索只返回 Table I 与摘要前半，
判据段没返回。审计看不出来（引用都逐字、数字都在），所以答案必须自己声明"证据不完整、不做推断"。
这条写进了 §10 边界第 1 条。

## 11. 已知边界

1. **规则判不了语义**：`polarity_flip` / `condition_dropped` 是"否定词与条件槽的机械对照"，
   抓的是**漏写**，不是"理解错了"。真正曲解仍需模型读 `context` 后自行判断 —— 审计给的是证据与判据，
   不是终审。
2. **中文 claim 对英文原文**：`topic_terms` 抽不到中文主体词，相互主题校验会退化（相抵句、拼接嫌疑偏保守）。
3. **表格型原文**：单位在表头，`15 nm` 只能判成 `unit_unstated`（info）。
4. **编号只在当轮有效**：不给 `refs` 时，"编号是否指向同一篇"只能靠引用块自述的 `cite` 反查。
5. **分母**：库里没有原文的条目（元数据在、PDF 缺失）无法审，会落到 `ref_unresolved`。
