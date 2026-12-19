// kb-rag agent guidance framework — 声明式提示层（零依赖，纯数据 + 纯函数）
//
// 为什么有这一层：给 agent 的"调用纪律"、给用户的"摩擦提示"会越来越多，散落在
// 10 个 defineTool 的描述和渲染函数里必然失控。这里把每条提示变成一条**规则数据**，
// 由三个统一的注入点消费：
//
//   ① seat: 'description' —— 静态文本并入工具描述（agent 每轮都会读到）
//   ② seat: 'result'      —— 命中条件时并入工具结果（含 tellUser 标记，可由客户端渲染给用户）
//   ③ seat: 'session'     —— 每会话一次的引导/开场提示
//
// 加一条新规则 = 往 POLICIES 里加一个对象（见文件末的模板），不需要改宿主逻辑。
//
// 规则对象字段：
//   id        唯一标识（也用于节流记账与 /kb policy 打印）
//   seat      注入点：'description' | 'result' | 'session'
//   tools     适用范围（工具名数组；seat=description 时必填）
//   when      (resp, ctx) => boolean   命中条件（seat=result/session 用）
//   text      (resp, ctx) => string    要注入的文本
//   tellUser  true 时这条同时是"给用户看的提示"（客户端/转达消费）
//   throttle  { once?: boolean, cooldownMs?: number, maxPerSession?: number }
//   doc       一句话说明这条规则解决什么问题（给维护者看，也用于生成文档）

/** 相关性下限（与引擎侧 KB_MIN_COS / KB_MIN_RERANK 对齐；引擎落地前先用这里的阈值判定）。 */
export const RELEVANCE_FLOOR = {
  rerank: 0.10,   // 精排分：实测库外 0.004–0.038，库内 0.65–1.37
  comment: '低于此值视为"库内无相关资料"；引擎侧落地后以引擎返回的 verdict 为准',
};

/** 单次提问的检索调用上限（写进描述，用于止损）。 */
export const MAX_SEARCH_CALLS_PER_QUESTION = 3;

function maxScore(resp) {
  const list = (resp && (resp.results || resp.evidence)) || [];
  const scores = list.map((r) => Number(r && r.score)).filter((n) => Number.isFinite(n));
  return scores.length ? Math.max(...scores) : null;
}

/**
 * 这一轮检索到底跑没跑精排。
 *
 * **必须用真值判断，不能判 `!== undefined`**：引擎在没有精排时返回的是 `reranker: null`
 * （键在、值是 null），而 quick 模式就是这样。判 `!== undefined` 会让守卫失效，于是拿
 * RRF 融合分（无量纲，实测 0.03–0.05）去比**为精排分标定**的阈值 0.10（精排库外 0.004–0.038、
 * 库内 0.65–1.37），把一个高相关命中误判成"库内无相关资料"，还会叫 agent 不要再换词重试。
 * 渲染层（host 的 score 显示）用的就是真值判断，这里与它对齐。
 */
function hasReranker(resp) {
  return !!resp && typeof resp.reranker === 'string' && resp.reranker.length > 0;
}

function isEmptyResult(resp) {
  if (!resp || resp.ok !== true) return false;
  if (resp.no_hit === true || resp.verdict === '无关') return true;
  const list = resp.results || resp.evidence;
  if (Array.isArray(list) && list.length === 0) return true;
  // 引擎已经落地了地板：有 verdict 时以引擎为准（引擎在 quick 下返回 verdict=null）
  if (resp.verdict !== undefined && resp.verdict !== null) return false;
  const s = maxScore(resp);
  return s !== null && s < RELEVANCE_FLOOR.rerank && hasReranker(resp);
}

function isWeakResult(resp) {
  if (resp && resp.verdict === '弱相关') return true;
  const s = maxScore(resp);
  return s !== null && hasReranker(resp) && s >= RELEVANCE_FLOOR.rerank && s < 0.35;
}

// ---------------------------------------------------------------- 静态描述块

/** 调用纪律：拼进 kb_search / kb_rag 的描述末尾。每条都是"可执行动作"，不是泛泛要求。 */
export const SEARCH_DISCIPLINE = [
  '调用纪律（重要，违反会显著拖慢回答）：',
  `1. 一次提问最多调用本工具 ${MAX_SEARCH_CALLS_PER_QUESTION} 次，每次必须换实质策略（换术语：英文库转英文术语 / 放宽 filters / 换同义术语），不要反复改写同一句话。`,
  '2. 返回 verdict=无关（或结果分数低于阈值）时：库内确实没有 → 如实说明"库内无资料"，并按 scope 设置转 web_search；不要再反复连试。',
  '3. 返回 verdict=弱相关时：最多升一次 depth=deep；仍弱则按第 2 条处理。',
  '4. 用户说"先联网/快点/不用查库"→ 用 scope=web 或直接 web_search；用户说"库里有没有/只查库"→ scope=kb，只查一次。',
  '5. 检索语言和库内正文保持一致：英文库把中文问句转写成英文术语串（BM25 对中文空转）；中文库直接用中文术语。不确定时先按用户原话查一次，看返回的 lang_note。',
  '6. **该升级到 depth=deep 的三种情况**（其余保持 quick 直答）：① 用户明确要背景/展开/对比/"为什么"；'
    + '② 问题必须跨文献综合才答得完整（综述、路线对比、多源争议）；③ 证据不足或互相矛盾，需要说明局限。',
  '7. **正文引用格式（强制 · 引用块）**：凡取自库内文献的内容（原句、数据、结论）都放进引用块，块首挂编号：'
    + '`> **[n]** ❝ 逐字原句（<cite> · §章节 · p.页码）`；块外只写你自己的综合与推断。编号 [n] = 本次 evidence 的序号，'
    + '第二跳接续上一轮最大编号，不要在回答里另起一套号。'
    + '**`<cite>` 照抄该条 evidence 的 `cite` 字段**（形如 `Author A 2024 · Carbon`，缺项就省掉这一段）——'
    + '读者要在原句旁边就看出这条出自哪篇、哪年、哪本刊；只写 `[n]` 与章节，等于逼他翻到末尾才敢信。'
    + '（`§` 读作「节」，`§Abstract` = 摘要节、`§Methods` = 方法节。）'
    + '`cite` 里没有期刊 = 该文献元数据没抓到：**不要补写刊名**，可以提示用户跑一次元数据回填（引擎 `meta_fix` / `tools/kb_fix_meta.py`，按 DOI 走 Crossref）。'
    + '完整标题与全部作者仍**不写进正文**（长标题会把正文淹掉），它们只出现在末尾参考文献里。'
    + '`flags` 带 `[推断性措辞]` / `[邻近句推断]` 时，括注里补一段「· 原文推断表述」（那条原句只是作者的推断，不是实测）。'
    + '**上标锚点是硬要求**：每个引用块都必须在正文里指到具体那句话——上标数字（Unicode：¹ ² ³ …，多位数连写 ¹²）'
    + '紧跟在**被支持的那个词或数值后面**，例如 `Cu(111) 上石墨烯畴区在 1050 °C 成核⁷`；'
    + '把上标写在句号后面（`…是伪六方表面。⁷`）读者仍然不知道该信哪个词，等于没锚点；写成 `[7]` 也不行'
    + '（`[n]` 只留给引用块首与参考文献列表）。同一段里两句都出自同一篇，就两处各挂一个 ⁷。',
  '8. **回答末尾必须有 `## 参考文献`**（放在最后一行来源说明之前）：把工具结果里的 `reference_block` 整段粘贴过来——'
    + '它是**一行一条的标准引用条目**（`[n] 作者. 题目. 刊名, 年份. DOI: …`，条目之间空行分隔；arXiv 预印本的刊名槽位写'
    + '「arXiv 预印本」，缺项在行尾标 `〔作者未记录〕`/`〔期刊未记录〕`，作者推断的条目标 `〔原文推断表述〕`）。'
    + '**不要自己补「↳ 原文…」那种上下文行**：原句已经在上面的引用块里，参考文献只放条目——把原句搬进来会让参考文献变成正文。'
    + '正文只引用了其中几条时可以删掉未引用的条目，**但编号不得重排**（[3] 永远是第 3 条）；'
    + '本次没有任何文献内容时整块省略。',
  '9. **来源说明（必须放在回答最后一行）**：**照抄工具结果里 `source_note` 那一句**（形如「以上内容全部由 kb-rag '
    + '查询本地文献库中 318 篇文献整理：其中主题相关 12 篇，高度相关 3 篇。」）；工具没给 source_note 时写 '
    + '`以上内容全部由 kb-rag 查询反馈信息整理。`。有超出库内证据的推导/推断时，在句末加「，推断部分为模型补充」。'
    + '**数字一律照抄，不要自己改、不要省略**；里面的 `[kb-rag](仓库链接)` 原样保留，别改成纯文本。'
    + '它是用户确认「这段是检索结果、不是模型自由发挥」的唯一标志，别改位置。',
].join('\n');

/** 默认值说明：让 agent 知道"不传参数会发生什么"。 */
export const DEFAULTS_NOTE = [
  '默认：深度=quick（亚秒级）。需要跨文献综合/精排时显式传 depth=deep（每次多约 1.9 s）。',
  '**两段式（默认就按这个走）**：第一跳先 quick 直答——一句话给结论（≤30 字，正文挂 [n] 引用块、末尾附参考文献），零叙述、'
    + '不复述问题、不总结检索过程；用户追问"详细说说/展开/为什么"，或命中上面第 6 条的三种情况时，'
    + '第二跳再用 depth=deep 展开。慢的不是查库（quick 实测几十毫秒），是生成——少写过渡句就是快。',
  '要交一份能打开/能分享的成品时，在同一次调用里带 `answer`：引擎按预设模板把答案渲染成自包含 HTML '
    + '并落盘，路径随结果返回（不经 LLM、无第二次往返）。`answer:{stage:"instant"}` 自动锁死字段与 '
    + '300 字符预算（只填 refs 编号与短语）；`answer:{stage:"detail", template:"review|method|compare|…", fields:{…}}` '
    + '给第二跳的完整模板。',
].join('\n');

/** 意图自审：回答前先判断"要多深"，只在真正含糊时问一次。
 *  这是"先探针、再询问"的规则层——不是每次都问，而是先自审、再决定。 */
export const INTENT_REVIEW = [
  '意图自审（回答前过一遍，决定“答多深”；不是每次都问）：',
  'A. 用户已给粒度（“一句话/简短/详细/综述/对比表/深入/别展开”）→ 照做，不问。',
  'B. 事实单点（某个值、年份、定义、有没有）→ 直接 quick 回答：一句话 + 来源链接，不问。',
  'C. 开放问题（综述、路线、对比、选型、为什么、怎么设计）且用户没说粒度 → 先探后问，只问一次：',
  '   1) 先调 kb_search({probe:true}) 或 kb_rag({probe:true})：只回标题级命中（约 0.3 s，不生成答案）；',
  '   2) 用一句话说“库里有什么”（命中数 + 2–3 篇标题/年份）+ 一句初步结论；',
  '   3) 只问一个问题：2–3 个选项、每个写清产物与代价、给默认项。例如：',
  '      “要展开成 ① 三篇对比表 ② 方法路线 ③ 详细综述（约 5 s）吗？不选就按一句话。”',
  '   4) 用户选定后调 kb_rag({depth:"deep", answer:{template:"compare|method|review", …}})；',
  '      不重新探针、不重复问，沿用用户这次的选择。',
  'D. 禁止：同一话题问第二次；探针命中 <2 篇却提供“对比”；把问题写成开放式（“你想了解什么”）；',
  '   用户已说粒度还再问。探针 0 命中 → 直接说“库里没有”并给补库/联网出口，不提问。',
  'E. 最终答复前自检五条：① 粒度与用户选择/暗示一致；② 每个取自文献的事实都在引用块里，且编号 [n] 与末尾参考文献一致、',
  '   数字能在 evidence 里找到；③ **每个引用块都能在正文里找到上标锚点**，且上标贴的是那个词/数值、不是句号；',
  '   ④ 同一话题没有重复提问；⑤ 无资料时明确说没有 + 下一步，不编造。',
].join('\n');

/** 深挖模式（用户明确要求"彻底查"时）：解除调用上限，改成"补库 → 再查"的循环。
 *  触发方式：用户明说"仔细找/慢慢来/别省时间/把相关文献都找齐/穷尽"，或用 /kb thorough /
 *  kb_scope(diligence="thorough")。这一块的目的是：**不要为了省一次调用，把困难问题答成
 *  "库里没有"**。 */
export const THOROUGH_LOOP = [
  '**深挖模式已开启**（用户明确要求彻底查找；调用次数不设上限，优先把事情查透）：',
  '1. 逐术语、逐角度检索：同一问题可以换多组术语（语言与库内正文一致）、放宽或更换 filters，直到覆盖主题各个侧面。',
  '2. 库内只有一两篇相关文献时，**不要把"就这么点"当成结论**：从结果的 citations 里取 DOI，',
  '   用 kb_fetch({ identifiers: [doi], ingest: true }) 下载并**直接入库**，再对新增文献继续检索。',
  '3. 循引文与 related 横向展开：新入库的文献再查一次引文关联，把它们的参考文献也纳入候选。',
  '4. 每轮把「新增了什么 / 还缺什么」简短告诉用户，直到收敛（没有新文献、没有新结论）或用户喊停。',
  '5. 增量入库按 sha256 自动跳过已入库文件，重复调用安全；大批量会自动转后台，用 kb_status 轮询。',
  '6. 只有在**确实把所有角度都检索完**之后，才可以说"库内无相关资料"。',
].join('\n');

// ---------------------------------------------------------------- 证据纪律（1.7.0）
//
// 为什么单独一档：620 °C 误读的真正根因不是"检索不到"，而是**证据是半句话** + 模型没区分
// 「原文陈述/作者推断/自己的推断」。引擎侧（1.7.0）已经把证据升级成 quote/context/flags/
// paragraph/neighbors/locator + 顶层 conflicts，但如果提示层不要求"只能引用 quote 逐字、
// 不许跨文献拼接、推断不挂 DOI"，模型照样会把 A 篇的 620 与 B 篇的 <622 拼成一句结论。
// 这四条是**行为约束**，不是建议：每条都写清了触发条件与替代写法。

/** 1. 数字纪律：只引用 quote 原句逐字，禁止跨文献拼接因果。 */
export const NUMBER_DISCIPLINE = [
  '**数字纪律**（1.7.0 硬约束：温度/配比/时间/尺寸全部适用；违反即为回答错误）：',
  '· 只引用 `quote` 字段的原句**逐字**（可用 `locator` 标明出处），不改单位、不补全范围、不写成"约/左右"：'
    + '原文写「1050 °C」就写 1050 °C，不要把「1250 → 1050 °C 降温程序」改写成「1050 °C 起生长」。',
  '· **禁止跨文献拼接因果**：不得把 A 篇的一个数与 B 篇的一个数拼成一句结论'
    + '（典型错误：A 篇「退火温度 1050 °C」+ B 篇「铜箔熔点 1085 °C」→「1050 °C 开始熔化」）。'
    + '多篇数值只能并列，各自挂各自的来源。',
  '· `flags` 含 `[数值]` 的原句是唯一的数字来源；返回 `⚠ 数值分歧` 时必须在答案里并列各来源数值，'
    + '不得合并成一个数或取平均。',
  '· 数值的语义（熔点 / 慢冷终点 / 包晶温度 / 程序参数）必须来自原句本身，不能按量纲套用。',
].join('\n');

/** 2. 推断分层：[推断性措辞] 的原句只能当"作者表述"，模型自己的推断不挂 DOI。 */
export const INFERENCE_LAYERS = [
  '**推断分层**（`flags` 命中时必须照做；三个标签都要认）：',
  '· `[推断性措辞]`：原句自身含 presumed / assumed / expected / suggests / indicates / likely / 推测 / 推断 / 预期 / 假定'
    + ' → 只能写成「作者表述」「作者推断」，**不得当实测**（不许写"实测/观察到/证明/测得"）。',
  '· `[邻近句推断]`：原句自己没有推断语，但**同一窗口的相邻句**有（1050 °C 那句就是这种形态：'
    + '「an annealing temperature of 1050 °C」后面紧跟「is expected to be optimal」）—— 同样**不得当实测**，'
    + '别因为"这句本身很干净"就把它当观测结果。',
  '· 三级标注：`[原文实测]`（原文给了测量方法或观测结果）可挂 DOI；`[原文陈述]`（作者推断、预期、'
    + '依据"presumed from phase diagram"一类）可挂 DOI 但须注明"作者表述"；`[模型推断]`（你自己的综合、换算、'
    + '外推、建议）**不挂 DOI**，并明确写"模型推断"。',
  '· 原文没有的数不补：库内无数据就写「库内无数据」，不要用相邻文献的数值填空或倒推。',
].join('\n');

/** 3. 关键数字先 kb_verify：把 verdict 当"能否当实测"的开关。 */
export const VERIFY_FIRST = [
  '**写关键数字前先 `kb_verify`**：答案里将出现温度/配比/时间/尺寸时，先'
    + ' kb_verify({ claims: ["1050 °C 是退火温度"] }) 逐条核对（一次提问最多 2 次，换 claim 不换措辞）：',
  '· `matched` 原句支持 → 可当原文陈述引用（挂 DOI）；',
  '· `author_claim` 原文只是推断 → 答案里必须降级为「作者推断/预期」，不得当实测；',
  '· `mismatch` 同单位数值不符 → 写「库内数值不一致」并列出候选值与来源；',
  '· `not_found` 库内无此数 → 写「库内无数据」，不要给出该数字。',
  '· **答案写完后（尤其引用块/数字多）交付前再调 `kb_verify({answer: "<刚生成的 markdown>", depth: "section"})`**：',
  '  按引用块查参考文献 → 只在对应篇内回读原句 → 看 `summary.verdict` / `report_md`；',
  '  fail 的条目回原文重抄或降级为推断，改完再跑一次；`answer` 与 `claims` 互斥。',
].join('\n');

/** 4. 详细档回答口径：deep / detail=true 必须带原文引用（描述层先讲清要求）。 */
export const DETAIL_QUOTE_RULE = [
  '**详细档口径**（`depth=deep` 或 `detail=true`）：答案必须带**原文段落引用**——用引用块'
    + ' `> **[n]** ❝ 原句（<cite> · §章节 · p.页码）` 逐字引用，不能只给概括或自己的转述；引用块外面才是你的推断。'
    + '`paragraph` / `neighbors` 用来核对上下文（前后程序段、方法段），不要把整段原文粘进答案。',
].join('\n');

/** 描述层文本按纪律分派：默认档给纪律，深挖档给循环。
 *  注意：工具描述是**注册时定死**的（不随会话变化），所以两种档都要在描述里交代清楚，
 *  否则深挖模式下的描述还在说"最多 3 次"，与运行期行为自相矛盾。 */
export function disciplineText(diligence) {
  const pointer = '注：用户明确要求彻底查找时（"仔细找/慢慢来/别省时间/把相关文献都找齐"），'
    + '先 kb_scope({ diligence: "thorough" })（或让用户用 /kb thorough）——该模式下上述调用上限解除，'
    + '改为「反复检索 → kb_fetch(ingest=true) 补库 → 引文关联 → 增量入库 → 再查」的循环。';
  if (diligence === 'thorough') return THOROUGH_LOOP + '\n' + DEFAULTS_NOTE;
  return SEARCH_DISCIPLINE + '\n' + DEFAULTS_NOTE + '\n' + pointer;
}

// ---------------------------------------------------------------- 答案格式速查表
//
// 为什么这张表必须出现在**工具描述**里：agent 从 schema 只能看到 `fields` 是个自由对象，
// 看不到某个模板到底有哪些 section id、每个块要什么形状。于是它只有两条路 —— 猜（错一次
// 就是一次失败往返，用户等两倍），或者先去读引擎源码（更贵）。把格式表放进描述，等于每轮
// 花几百 token 换掉一整类失败往返，净赚。
//
// 省 token 的是**文字**，不是**数据**：表格/图表/数值条的轴界、刻度、条长、热度、排序、
// 单位全部由引擎算，agent 只把数字和标签填进去。
//
// 成本分档（也写进提示里，避免 agent 默认把所有格子填满）：
//   · = 几句话；⚙ = 要填结构，只在用户真的要看数据时填

/** 每个模板的字段形状。id / section id 必须与引擎 _ans_TEMPLATES 保持一致。 */
export const ANSWER_TEMPLATES = [
  { id: 'instant', label: '要点直答', secs: ['answer·结论', 'limit·限制', 'followup·待解决'] },  { id: 'review', label: '综述', secs: ['bottom_line·主要结论', 'state·研究现状', 'methods·技术路线', 'limits·分歧与局限', 'takeaway·评价'] },
  { id: 'compare', label: '对比', secs: ['bottom_line·主要结论', 'matrix·对比表 ⚙', 'numbers·数值对比 ⚙', 'reading·读表说明'] },
  { id: 'numeric', label: '数值发现', secs: ['bottom_line·主要结论', 'kpis·关键指标 ⚙', 'numbers·数值对比 ⚙', 'trend·变化趋势 ⚙', 'reading·读图说明'] },
  { id: 'method', label: '方法', secs: ['what·方法', 'when·适用范围', 'steps·工艺流程 ⚙', 'params·参数与条件 ⚙', 'figure·配图', 'caveats·局限性'] },
  { id: 'timeline', label: '时间线', secs: ['bottom_line·主要结论', 'line·研究脉络 ⚙'] },
  { id: 'concept', label: '概念速查', secs: ['cards·术语'] },
  { id: 'dispute', label: '争议清单', secs: ['bottom_line·主要结论', 'issues·分歧点'] },
  { id: 'derivation', label: '推导', secs: ['conventions·约定', 'deriv·推导 ⚙', 'figure·图', 'result·结果', 'code·代码', 'verify·验证', 'pitfalls·坑'] },
  { id: 'qa', label: '答疑', secs: ['intro·说明', 'questions·问答 ⚙', 'summary·结论'] },
];

/** 每块写什么形状：一行一条，前面是块类型。 */
export const BLOCK_SHAPES = [
  'note / text  {"text":"…","refs":[1]}',
  'list         ["…","…"] 或 [{"text":"…","refs":[1]}]',
  'table        **直接写 markdown 管道表**（推荐）；或 {"columns":[{"label":"方式"},{"label":"密度","num":true}],'
    + '"rows":[["电抛光","4×10³"]]}。列可加 num（数字右对齐）/ heat（列内热力着色）/ bar（格内条）；缺数据写"未报告"',
  'rank / bars  {"unit":"cm⁻²","log":true,"fold":true,"items":[{"label":"电抛光","value":"4×10³","tone":"hi","thr":"1e4"}]}',
  'chart        {"x":["800","900"],"x_label":"温度(°C)","y_label":"覆盖率(%)","series":[{"name":"单层","values":[61,74],"thr":90}]}',
  'flow         {"nodes":["清洗","电抛光","氧气预处理","生长"],'
    + '"edges":[{"from":4,"to":3,"kind":"fail","label":"双层>5% → 退回"}]}',
  'kpi / scalars{"items":[{"label":"单层覆盖率","value":"97","unit":"%","tone":"ok","range":"82→97","dir":"up"}]}',
  'timeline     [{"year":"2019","text":"氧气预处理把成核压 2 个数量级"}]（排事件）'
    + ' 或 {"x":["2013","…","2020"],"series":[{"values":[1e6,8e2]}]}（画曲线）',
  'figure       {"src":"data:image/jpeg;base64,…","caption":"…（支持 **粗体**、`代码`、<sub>/<sup> 上下标）","refs":[1]}；图注默认折叠（悬停/聚焦浮出、打印展开），'
    + '常显加 "caption_always":true；多图用数组或 {items:[…],"cols":N,"caption":"公共说明"}'
    + '（列数/宽度由引擎算，窄屏自动单列）；只有 method / derivation 有这一节；只收 data: 内联，'
    + '单图 base64 前 ≤200 KB，超限降级成提示；http(s)/file 会写进 warnings。'
    + '本地裁图转码（把论文里的图截成 data: URI）：仓库的 tools/kb_answer_figure.py；npm 包不带这个脚本，需要时从 GitHub 取。',
];

/** 拼成注入 kb_rag 描述的一段文本。 */
export function answerFormatText() {
  const lines = ['**answer 格式速查**（`fields` 的键就是下面每行的第一个词；⚙ = 要填结构）：'];
  for (const t of ANSWER_TEMPLATES) lines.push('· ' + t.id + ' ' + t.label + ' — ' + t.secs.join(' | '));
  lines.push('块形状：');
  for (const b of BLOCK_SHAPES) lines.push('  ' + b);
  lines.push('**引注**：`refs` 填证据序号（1 基）；页面里的上标 [n] 与底部「参考文献」同号，越界会进 warnings。');
  lines.push('**行文口径**：小节内直接陈述事实与数据，不写过渡句、不写"本文/该研究探讨了…"这类套话；结论必须是可判真假的陈述（含数值、条件或机制），不是"具有重要意义"这种评价；数字与单位/条件同现；不确定的写"未报告"或"文献间不一致"，不要含糊其辞。');
  lines.push('省时间的三条：① **别把格子填满**，只填能回答用户问题的节，未填的自动省略；'
    + '② 文字节一句话就够，超长会被渲染端截断；'
    + '③ 数字原样写（"4×10³"、"10⁶–10⁷"、"3.2 V" 都认），**不要自己算轴界、排序或百分比** —— 那是引擎的活。');
  return lines.join('\n');
}

// ---------------------------------------------------------------- 无人值守（1.7.0）
//
// 用户口径（reports/round-1.9-contract.md §8）：「让整个系统流畅运行，可以完成无人运作；
// 实际运行哪个地方过不去或者超时严重，跳过并记录就行 —— 除了模型下载。」
//
// 这一档拆成两条规则、三个注入点：
//   ① unattended-skip（seat=result）：批量结果里有跳过/失败/超时 → 记录路径或 ID + 原因、
//      继续其余条目、末尾单列汇总，**不要整批重跑**；
//   ② model-must-complete（seat=session 一次性）+ 描述层同一句话（seat=description，seat
//      是单值的，所以拆成两个规则对象）：模型准备是唯一的"不许跳"档 —— 批量预算对它不生效。
// 为什么必须写成规则而不是只写进文档：agent 看不到 CHANGELOG，它只看得到工具描述和结果尾巴。
// 没有这两条时的实测行为是"整批重跑一遍"或"没模型也当成功"。

/** 批量结果里的「跳过 / 失败 / 超时」证据；没有就返回 null（纯函数，真出异常框架会吞掉）。 */
export function unattendedEvidence(resp) {
  if (!resp || typeof resp !== 'object') return null;
  // 首次准备的响应也带 deferred:true（语义是"用户选了稍后"），那是另一档，不能算跳过
  if (resp.setup_required === true) return null;
  const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : 0);
  const totals = (resp.totals && typeof resp.totals === 'object') ? resp.totals : {};
  const prog = (resp.progress && typeof resp.progress === 'object') ? resp.progress : {};
  const extract = (resp.extract && typeof resp.extract === 'object') ? resp.extract : {};
  // 引擎顶层给 deferred 计数（number）；契约 §8.2 的 deferred[] 数组形态也认
  const deferred = Math.max(num(resp.deferred), num(totals.deferred), num(prog.deferred),
    Array.isArray(resp.deferred) ? resp.deferred.length : 0);
  const errors = num(totals.errors) + (Array.isArray(extract.errors) ? extract.errors.length : 0);
  const list = Array.isArray(resp.files) ? resp.files : [];
  // 只认"真没跑成"的：status=skipped 且没有 reason 的是"内容没变/已有图"这类正常增量，不算问题
  const bad = list.filter((f) => f && (f.status === 'error' || f.status === 'failed'
    || f.status === 'missing' || f.reason === 'budget' || f.reason === 'timeout'));
  const timedOut = resp.timeout === true || resp.timed_out === true
    || resp.progress_stale === true || resp.stalled === true;
  if (!deferred && !errors && !bad.length && !timedOut) return null;
  const samples = bad.slice(0, 6).map((f) => {
    const key = f.path || f.id || (f.doc && (f.doc.path || f.doc.id)) || '?';
    const why = f.reason === 'budget' ? '预算用尽未处理'
      : (f.error || f.reason || f.status || '未知');
    return String(key).slice(-70) + ' — ' + String(why).slice(0, 90);
  });
  return {
    deferred, errors, bad: bad.length, timedOut,
    stopped: resp.stopped_reason || prog.stopped_reason || null,
    samples,
  };
}

/** 批量结果里的跳过/失败/超时：记录 → 继续 → 末尾单列汇总，别整批重跑。 */
export const UNATTENDED_SKIP = [
  '照这个顺序处理，**不要整批重跑**：',
  '1. 先记住每条的 **路径或 ID + 原因**（结果里的 `files[]` / `deferred_files[]` 都带；预算停下是 `reason=budget`，'
    + '失败是 `error` 原文，超时也会写明哪一段），一句话复述给用户即可，不要贴整段 JSON；',
  '2. 已经成功的那些照常使用（检索、引用、整理都继续），不要因为一部分没跑就说"本次没有结果"；',
  '3. 回答末尾单列一小节「跳过 / 失败」，逐条写「路径或 ID — 原因」，并说明"重跑会从断点继续，不用从头"；',
  '4. 只有用户明确要求时才再跑一次，而且**只传没跑完的那些**（或调大 `budget_s` / 分批），不要把整批重发一遍。',
  '5. 结果里还有「在跑」的（后台 job / 队列 pending）：不要干等 —— 先把当前能答的答案交出去，把这些逐条列成「⏳ 后台下载中」；',
  '   下完补一轮**增量**（新增哪几篇、是否改变上面的结论），不要重发第一轮全文。',
].join('\n');

/** 模型准备是唯一的"不许跳"档：必须下完，或者响亮报错。 */
export const MODEL_MUST_COMPLETE = [
  '**模型准备不许跳过**（与批量条目的"跳过并记录"是两档，别混）：',
  '· 首次入库/检索触发的 embedding / rerank 下载必须完成；批量预算（`budget_s` / `KB_BATCH_BUDGET_S`）'
    + '对模型下载**不生效**，不许因为"超预算/太慢"把模型标成 skipped 或说"先用关键词也能用"；',
  '· 失败了先换镜像重试一次：设 `KB_HF_MIRROR_FIRST=1`（或 `HF_ENDPOINT=https://hf-mirror.com`）'
    + '再跑一次 `kb_ingest`（或 `/kb setup`），不要原样重试第二次；',
  '· 仍未就绪就**如实报错**：贴出错误原文与你执行的命令，说明"向量检索不可用、已退化为纯关键词"，'
    + '并给出下一步（换网络/代理后重试）——不许把"没有模型"当成成功，也不许因此说"库内没资料"。',
].join('\n');

/** 描述层的那一句（工具描述每次请求都读，必须短）。 */
export const MODEL_MUST_COMPLETE_BRIEF =
  '**模型准备不许跳过**：首次入库/检索触发的 embedding / rerank 下载必须完成（`budget_s` 对它不生效）；'
  + '失败先 `KB_HF_MIRROR_FIRST=1` 走镜像重试一次，仍未就绪就如实报错——不要把"没模型"当成功。';

// ---------------------------------------------------------------- 规则表

export const POLICIES = [
  // —— ① 描述层：每次请求都读得到，用于约束行为
  {
    id: 'search-discipline',
    seat: 'description',
    tools: ['kb_search', 'kb_rag'],
    when: () => true,
    text: (_resp, ctx) => disciplineText(ctx && ctx.diligence),
    doc: '限制 agent 的检索轮次并教它按用户意图选范围/深度（治"来回找"）；深挖模式换成补库循环',
  },
  {
    id: 'answer-format',
    seat: 'description',
    // 只挂 kb_rag：只有它接受 answer 参数，挂到 kb_search 上是白花的 token
    tools: ['kb_rag'],
    when: () => true,
    text: () => answerFormatText(),
    doc: '把答案模板与可视块的填写形状放进描述 —— 治"agent 猜字段名导致失败往返"（1.6.9 新增）',
  },
  {
    id: 'intent-review',
    seat: 'description',
    tools: ['kb_search', 'kb_rag'],
    when: () => true,
    text: () => INTENT_REVIEW,
    doc: '回答前自审粒度：事实直答、开放问题先探针再问一次（1.6.9 新增）',
  },
  // —— 证据纪律三条（1.7.0）：源起 620 °C 误读复盘（P0-A / P2-B）。
  // 三条都挂 description：这不是"偶尔提醒"，是每次作答都要遵守的口径；
  // kb_verify 也挂上——它自己就在返回数字，口径必须一致。
  {
    id: 'number-discipline',
    seat: 'description',
    tools: ['kb_search', 'kb_rag', 'kb_verify'],
    when: () => true,
    text: () => NUMBER_DISCIPLINE,
    doc: '温度/配比/时间/尺寸只引用 quote 原句逐字，禁止跨文献拼接因果（治 620 °C 误读）',
  },
  {
    id: 'inference-layering',
    seat: 'description',
    tools: ['kb_search', 'kb_rag', 'kb_verify'],
    when: () => true,
    text: () => INFERENCE_LAYERS,
    doc: '原文陈述/作者推断/模型推断三级标注；[推断性措辞] 不得当实测，模型推断不挂 DOI',
  },
  {
    id: 'verify-first',
    seat: 'description',
    tools: ['kb_search', 'kb_rag'],
    when: () => true,
    text: () => VERIFY_FIRST,
    doc: '写关键数字前先 kb_verify 逐条核对，按 verdict 降级表述（matched/author_claim/mismatch/not_found）',
  },
  {
    id: 'detail-quote-rule',
    seat: 'description',
    tools: ['kb_search', 'kb_rag'],
    when: () => true,
    text: () => DETAIL_QUOTE_RULE,
    doc: '详细档（deep / detail=true）回答必须带原文原句 + 定位，不能只给概括',
  },
  {
    // 模型准备是唯一的"不许跳"档 —— 挂在会触发首次准备的三个工具上（入库/检索/问答）。
    // **kb_status 故意不挂**：动态半边（plugin/host.js）的 kb_status 是直接
    // `harness.defineTool({...})` 注册的，不走 `tool()` 的 guidance 包装，而静态半边会包装 ——
    // 把 kb_status 放进描述层会让「两半定义一致」这条回归立刻漂移（实测 2026-12-06）。
    // 它是轮询器，本来也不会触发模型下载，不挂没有信息损失。
    // seat 是单值，所以会话层那句另立 model-must-complete（throttle once）；两条同义，改文案时一起改。
    id: 'model-must-complete-desc',
    seat: 'description',
    tools: ['kb_ingest', 'kb_search', 'kb_rag'],
    when: () => true,
    text: () => MODEL_MUST_COMPLETE_BRIEF,
    doc: '首次准备失败的修复顺序（镜像重试 → 如实报错）写进描述，避免 agent 把"没模型"当成功',
  },

  // —— ② 结果层：条件触发，其中 tellUser 的那些要能被用户看到
  {
    // 人工验证/登录（needs_human）：引擎已经给出结构化 fallback；卡片 note 用户未必看，
    // **agent 必须把三条操作原样转达**，否则用户只看到"下载失败"不知道下一步。
    // 结果里的 fallback 就是给这里用的（profile 路径 / helper 命令 / DOI 链接）。
    id: 'fetch-needs-human',
    seat: 'result',
    tools: ['kb_fetch'],
    when: (resp) => Boolean(resp && (resp.fallback
      || (Array.isArray(resp.files) && resp.files.some((f) => f && (f.needs_human === true
        || f.status === 'failed'))))),
    text: (resp) => {
      const fb = (resp && resp.fallback) || {};
      const profile = fb.profile || '（kb-rag 的持久浏览器 profile）';
      const cmd = fb.open_script
        ? 'node "' + String(fb.open_script) + '" <DOI>'
        : 'node scripts/open_kb_profile.mjs <DOI>';
      const urls = (Array.isArray(fb.doi_urls) && fb.doi_urls.length
        ? fb.doi_urls.slice(0, 3) : ['https://doi.org/<DOI>']).join(' / ');
      return '⚠ 有下载失败：**必须把下面三条兜底操作原样告诉用户**，不要只说"下载失败"'
        + '（先让用户做这一次手动点击/登录，很多验证问题只差这一步）：'
        + '① 在持久浏览器 profile（' + profile + '）里手动过一次验证并登录（可运行 `' + cmd
        + '` 打开同一 profile），然后 kb_fetch(retry_skipped=true) 重试（失败条目已进 .fetch-skips.json）；'
        + '② 仍不行就手动下载 ' + urls + ' 的 PDF，再用 kb_ingest 入库（或 Zotero 抓取后同步）；'
        + '③ 想用日常浏览器：按 kb-fetch-browser §10 用 KB_BROWSER_CDP 接进来。'
        + '不要反复自动重试同一条（会继续拉低 Cloudflare 评分）。';
    },
    tellUser: true,
    userText: (resp) => {
      const fb = (resp && resp.fallback) || {};
      const urls = (Array.isArray(fb.doi_urls) && fb.doi_urls.length
        ? fb.doi_urls : ['https://doi.org/<DOI>']).join(' / ');
      return '有论文没自动下下来：请先在 kb-rag 的持久浏览器 profile 里手动过一次验证/登录'
        + '（我可以给你打开命令），再重试；仍不行就手动下载 ' + urls + ' 的 PDF，我来帮你 kb_ingest 入库。';
    },
    throttle: { maxPerSession: 3 },
    doc: '把"人工验证/登录"的三条兜底操作交给 agent 转达给用户（治"只报失败、不告诉用户怎么办"）',
  },
  {
    id: 'no-hit',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    stopRule: true,          // 深挖模式下不适用（用户要求"查透"，不该在这里叫停）
    when: (resp) => isEmptyResult(resp),
    text: (resp) => {
      const s = maxScore(resp);
      return '⚠ 库内无相关资料' + (s !== null ? '（最高相似度 ' + s.toFixed(2) + '，低于阈值 ' + RELEVANCE_FLOOR.rerank + '）' : '')
        + '：不要再反复重试。请如实说明库内无资料，并按 scope 设置转 kb_web（找库外文献）或 web_search（非文献事实）。';
    },
    tellUser: true,
    userText: () => '库内没有找到相关资料 —— 你可以用 /kb both 开启联网兜底，或 /kb web 直接联网快答。',
    throttle: { maxPerSession: 2 },
    doc: '把"没有"变成不可误读的信号，并给用户一条可执行的出口（引擎 verdict=无关 时最准）',
  },
  {
    id: 'no-hit-thorough',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    thoroughOnly: true,      // 只在深挖模式生效：把"没有"转成"下一步补库"
    when: (resp) => isEmptyResult(resp),
    text: (resp) => {
      const close = Array.isArray(resp && resp.closest) ? resp.closest : [];
      const hint = close.length > 0
        ? '库内最接近的是「' + String(close[0].title || '').slice(0, 40) + '」，可据其主题/作者再试一组术语。'
        : '';
      return '深挖模式：本轮没命中，**不要收尾**。下一步按顺序做：① 换术语或放宽 filters 再检索；'
        + '② 从已命中结果的 citations 里取 DOI，用 kb_fetch({ identifiers: [doi], ingest: true }) 补库后重查；'
        + '③ 用 related 列表横向扩展。' + hint;
    },
    throttle: { maxPerSession: 3 },
    doc: '深挖模式下把"无命中"变成"继续补库"的动作指令（用户明确要求查透时用）',
  },
  {
    id: 'weak-hit',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    stopRule: true,
    when: (resp) => isWeakResult(resp),
    text: () => '提示：本次结果相关性偏弱。最多再升一次 depth=deep；仍弱则按"库内无资料"处理，不要连环换词。',
    throttle: { maxPerSession: 2 },
    doc: '弱命中时给一次明确的升级机会，避免 agent 自由发挥式重试（深挖模式不设限）',
  },
  {
    // 网络入口（1.9.0）：库内没命中/太弱 + 当前范围允许联网 → 下一步是 kb_web（找"库外匹配文献"），
    // 拿到 DOI 用 kb_fetch 补库再查；不是把 web_search 当文献检索反复换词（契约 §10.5）。
    // 只在 scope 允许联网时触发：scope=kb 的用户明确要求"只用库内"，这时叫他上网是违背意图。
    id: 'web-search-entry',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    when: (resp) => Boolean(resp) && (resp.scope === 'both' || resp.scope === 'web')
      && (isEmptyResult(resp) || isWeakResult(resp)),
    text: (resp) => '网络入口（当前范围 ' + String(resp.scope) + '）：库里没有/太弱，下一步用 '
      + 'kb_web({query: <关键词>}) 在 Crossref / OpenAlex / arXiv 找库外匹配文献；'
      + '拿到 DOI 后用 kb_fetch({identifiers:[doi], ingest:true}) 补库再查。'
      + '不要只换词反复重试 web_search —— 它是给非文献事实用的。',
    throttle: { maxPerSession: 3 },
    doc: '库内无命中/弱相关且允许联网时，把模型引到 kb_web → kb_fetch 这条补库链，而不是换词重试',
  },
  {
    id: 'degraded-vectors',
    seat: 'result',
    // 只对检索类工具：kb_ingest / kb_zotero 也有 embedding_error 字段，但那里的文案由
    // renderIngest 自己给（"未建向量（原因）…"），用检索的口径会说成"本次检索已退化"，误导。
    tools: ['kb_search', 'kb_rag'],
    // 显式传 mode:"keyword" 时 mode_used 也是 keyword，但这不是降级 —— 只有"要 hybrid
    // 却被迫退成 keyword"才提示。请求模式由引擎放在 mode_requested 里（旧引擎没有该字段，
    // 按 hybrid 处理，保持原来的告警行为，不会漏报）。
    // 首次准备降级（模型还没下载，宿主主动改走关键词）不重复告警：
    // 那条原因已经由宿主的"首次准备"提示写清楚了，两条一起出会让人以为出了两个故障。
    when: (resp) => resp && resp.setup_degraded !== true && (Boolean(resp.embedding_error
      || (resp.mode_used === 'keyword' && (resp.mode_requested || 'hybrid') !== 'keyword'))
      || resp.vectors_missing > 0),
    text: (resp) => {
      const why = resp.embedding_error ? '（' + String(resp.embedding_error).slice(0, 120) + '）' : '';
      return '注意：向量链路当前不可用' + why + '，本次检索已退化为纯关键词，跨语言/同义检索会明显变差。'
        + '请在回答中说明这一点，并提示用户修好环境后重跑 kb_ingest 可补齐缺失向量。';
    },
    tellUser: true,
    userText: () => '当前向量索引不可用，检索已退化为关键词匹配（/kb 可查看状态；修好环境后重跑入库可补齐）。',
    throttle: { cooldownMs: 600000 },
    doc: '把 issue #2 的静默降级变成显式告知（引擎 embedding_error/mode_used 落地后自动生效）',
  },
  {
    id: 'cjk-query',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    when: (resp) => typeof (resp && resp.lang_note) === 'string' && resp.lang_note.length > 0,
    text: () => '中文查询在英文库上关键词路基本空转：请用英文术语重查一次；若仍不满意，按 scope 转联网。',
    throttle: { cooldownMs: 300000 },
    doc: '中文提问命中差时给出一次明确的转写动作（不再由 agent 自己反复翻译）',
  },
  {
    id: 'slow-call',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    when: (resp) => Number(resp && resp.ms) > 5000,
    text: (resp) => '本次检索耗时 ' + Math.round(resp.ms / 1000) + ' s（deep 会跑精排）。快速问答可用 depth=quick；只有需要综述时才用 deep。',
    throttle: { cooldownMs: 600000 },
    doc: '把"慢"归因讲清楚，引导 agent 在有需要时才用 deep',
  },
  {
    id: 'detail-needs-quote',
    seat: 'result',
    // 只在**详细档**命中：deep 或显式 detail=true。这两档引擎会附 quote/paragraph/neighbors，
    // 回答若仍只给概括，就等于把升级过的证据又扔掉（620 °C 那次正是这样答的）。
    // 无命中时不提醒：那时一条证据都没有，要求"带原句引用"只会自相矛盾。
    tools: ['kb_search', 'kb_rag'],
    when: (resp) => {
      if (!resp || !(resp.detail === true || resp.depth === 'deep')) return false;
      // 判"无关"的那一轮不提醒：没有可用证据时要求"带原句引用"只会与无命中口径打架。
      if (resp.no_hit === true || resp.verdict === '无关') return false;
      const list = resp.results || resp.evidence;
      return Array.isArray(list) && list.length > 0;
    },
    text: (resp) => '**详细档口径**：本次' + (resp.detail === true ? ' detail=true' : ' depth=deep')
      + '（引擎已附原句/上下文/定位）——答案必须带原文引用块（`> **[n]** ❝ 原句（<cite> · §章节 · p.页码）`），不能只给概括；'
      + '`⚠ 数值分歧` 出现时并列写出各来源数值与来源，不得合并成一个数。',
    throttle: { cooldownMs: 900000 },
    doc: '详细档回答必须带原句 + 定位（不刷屏：15 分钟内只提醒一次）',
  },
  {
    // 引用块 + 参考文献：引擎已把 [1..N] 与元数据拼成 reference_block，模型照抄即可。
    // 不节流：这是**输出格式**，漏一次用户就少一次参考文献块；每次检索都提醒一遍。
    id: 'reference-block',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    when: (resp) => typeof (resp && resp.reference_block) === 'string' && resp.reference_block.trim().length > 0,
    text: () => '**输出格式（本次证据已编号）**：① 正文每句结论/每个数值后面挂上标锚点（¹ ² ³ …，同一个号可挂多处），'
      + '上标要贴在被支持的那个词后面，不是句号后面；② 取自文献的内容进引用块 `> **[n]** ❝ 原句（<cite> · §章节 · p.页码）`'
      + '——`<cite>` 抄该条的 `cite`，没有就别硬编；'
      + '③ 回答末尾放 `## 参考文献`，把本结果里的 `reference_block` 整段粘贴过去（它是一行一条的纯引用条目，**不要自己重排编号**，'
      + '也不要补「↳ 原文…」行）；④ 最后一行写来源说明。',
    doc: '把「引用块 + 参考文献」的成品格式交给模型（引擎已按 [n] 拼好，模型只需粘贴）',
  },

  {
    // 首次准备（模型下载中）：把"立刻重试"换成"等后台任务"。没有这条时，agent 会
    // 反复调 kb_ingest / kb_search，每次都撞同一道门，还把同一句话追问用户两三遍。
    id: 'setup-wait',
    seat: 'result',
    tools: ['kb_ingest', 'kb_search', 'kb_rag'],
    when: (resp) => Boolean(resp && resp.setup_required === true && resp.job_id),
    text: (resp) => '首次准备：本地模型正在后台下载（job ' + resp.job_id + '）。**不要立刻重试**——'
      + '先 job_output({ job_id: "' + resp.job_id + '", wait: true }) 等它结束（超时会返回 running，可再等一次），'
      + '再重试原调用；期间告诉用户"正在下载本地模型，进度见会话头部后台任务面板"即可，不用反复询问。',
    throttle: { maxPerSession: 2 },
    doc: '首次准备期间把"立刻重试"改成"等后台任务"，避免空转与重复追问',
  },
  {
    id: 'disabled',
    seat: 'result',
    when: (resp) => Boolean(resp && resp.kb_rag_disabled),
    text: () => 'kb-rag 当前处于关闭状态，本次调用未检索。请直接使用 web_search 或告知用户可用 /kb on 开启库内检索。',
    tellUser: true,
    userText: () => 'kb-rag 已关闭 —— 输入 /kb on 可开启库内检索。',
    doc: '软关闭状态下给 agent 与用户各一条明确指令（配合三档关闭语义）',
  },
  {
    id: 'figures-missing',
    seat: 'result',
    tools: ['kb_search', 'kb_rag'],
    when: (resp) => {
      if (!resp || typeof resp !== 'object') return false;
      const list = resp.evidence || resp.results;
      return Array.isArray(list) && list.some((r) => r && typeof r.figures_hint === 'string');
    },
    text: () => '有些命中标了「这篇还没有插图」：只有当答案确实需要图（用户要看图、对比形貌、要示意图）时，'
      + '才对那一篇调 kb_figures({doc: <id>}) 现场生成（单篇 0.2–3 s）；纯文字结论不必为此多花时间。'
      + '写着「源 PDF 已不在原路径」的不要调 —— 调了也抽不出来，要先把文件找回再 kb_ingest。',
    throttle: { maxPerSession: 4 },
    doc: '命中篇目没有插图时给出「可现场生成 / 源文件已丢」的可执行指引，避免模型以为库内无图',
  },
  {
    id: 'figures-paste',
    seat: 'result',
    tools: ['kb_search', 'kb_rag', 'kb_figures'],
    when: (resp) => {
      if (!resp || typeof resp !== 'object') return false;
      if (Array.isArray(resp.figures) && resp.figures.length > 0) return true;
      const list = resp.evidence || resp.results;
      return Array.isArray(list) && list.some((r) => r && Array.isArray(r.figures) && r.figures.length > 0);
    },
    text: () => '真实插图：结果里那些 `![..](<路径>)` 行是给**你直接粘进回复**的图片语法（客户端按路径取图）——'
      + '把与结论直接相关的那 1–2 行原样写进答案相应位置，图片就会显示在对话里；'
      + '不要改写成“见图 xxx.png”这类纯文字，也不要一次贴四张以上。'
      + '每张图下面固定两行：① `Fig N · p.X — 期刊 · 年份`（figures[].cite 现成可抄，没期刊只写年份）；'
      + '② 紧接着贴**原文图注**（figures[].caption 的原文，取首句或前 ~200 字，可截断，'
      + '**不改写、不编造、不抄论文标题**）；caption 为空时只写第 ① 行。',
    throttle: { maxPerSession: 6 },
    doc: '结果里带 figures 时教 agent 把 md 原样贴进回复（少了这条，图片永远进不了对话）',
  },
  {
    // 无人值守第一档：结果里出现"跳过/失败/超时"时的处理顺序（记录 → 继续 → 单列汇总）。
    // 不节流：这是**事实告知**，漏一次用户就会以为整批都跑完了（与 reference-block 同口径）。
    // 首批准备响应（setup_required）不归它管，unattendedEvidence 里已排除。
    id: 'unattended-skip',
    seat: 'result',
    tools: ['kb_ingest', 'kb_fetch', 'kb_figures', 'kb_zotero', 'kb_status'],
    when: (resp) => unattendedEvidence(resp) !== null,
    text: (resp) => {
      const ev = unattendedEvidence(resp) || {};
      const head = ev.stopped === 'budget'
        ? '无人值守：这一批**被总预算停住了**（stopped_reason=budget，deferred=' + ev.deferred
          + (ev.errors ? '，另有 ' + ev.errors + ' 条失败' : '') + '）'
        : '无人值守：这一批有跳过/失败项（失败 ' + ev.errors + ' 条、跳过 ' + ev.bad + ' 条'
          + (ev.timedOut ? '、含超时' : '') + '）';
      const lines = [head + '。' + UNATTENDED_SKIP];
      if (ev.samples.length) {
        lines.push('已知的几条：' + ev.samples.join('；')
          + (ev.bad + ev.deferred > ev.samples.length ? '（其余同理，逐条见 files[]）' : ''));
      }
      return lines.join('\n');
    },
    doc: '批量结果里的跳过/失败/超时：记录路径或 ID + 原因、继续其余、末尾单列汇总，不要整批重跑',
  },

  // —— ③ 会话层：每会话一次的开场/引导
  {
    id: 'session-intro',
    seat: 'session',
    when: () => true,
    text: () => [
      'kb-rag 已启用（默认库内快查）。可选范围与深度如下，选项后括号内是等价命令：',
      '· 库内快查（推荐）/kb quick · 只查本地文献库，亚秒级',
      '· 库内 + 联网兜底 /kb both · 库里没有就用 kb_web 找库外文献，再 kb_fetch 补库',
      '· 只联网快答 /kb web · 不查库，用 kb_web 找文献（非文献事实才用 web_search）',
      '· 本次不用 /kb off · 需要时再开',
    ].join('\n'),
    throttle: { once: true },
    doc: '首次会话边问边教：把命令写在选项里，用户不用先学命令',
  },
  {
    // 无人值守第二档（唯一的"不许跳"）：模型准备必须完成。once=一个会话只提醒一次，
    // 避免每次下载进度更新都重复同一段话；措辞与描述层 model-must-complete-desc 同义。
    id: 'model-must-complete',
    seat: 'session',
    when: () => true,
    text: () => MODEL_MUST_COMPLETE,
    throttle: { once: true },
    doc: '模型准备不许跳过：下载必须完成，失败先镜像重试、仍不行就如实报错（批量预算对它不生效）',
  },
  // —— 技能路由（2026-12-10）：新用户装完也得"想得起来"用技能 ——
  // 为什么写在描述层：技能要先被"想起"才会载入，而工具描述每轮都在上下文里。
  // 这是"技能默认不调用"最便宜的兜底——用一句话把四个最常见入口指到具体技能。
  {
    id: 'skills-router',
    seat: 'description',
    tools: ['kb_fetch', 'kb_search'],
    when: () => true,
    text: () => '技能路由（kb-rag 随包提供 15 份技能，插件装载后即可用）：批量下载/补库 >=3 篇先用 kb_queue add 投递（细则 skill kb-download-worker；kb_queue 仅 DSH 面可用）；'
      + '下载屡次失败看 skill kb-fetch-browser / kb-fetch-manual-curation；'
      + '该不该用 deep 看 skill kb-depth-router；要交付带引用的答案看 skill kb-answer-quality。'
      + '拿不准先调用 skill 工具加载 00-index。',
    doc: '把"什么时候该用哪个技能"写进工具描述，解决技能默认不被调用',
  },
  // 原来的 skills-present（seat=session）没有接入点：sessionNotes 从未被宿主调用，
  // 新用户根本收不到。现在由 index.js 的 systemPrompt.section 常驻注入首轮技能路由，
  // 文案与开关在 lib/bundled-skills.js；不要再把技能首轮引导放回 session 规则。
];

// ---------------------------------------------------------------- 三个注入点

/**
 * ① 描述注入：把 seat='description' 的规则拼进工具描述。
 * @param {string} toolName 工具名
 * @param {string} description 原描述
 * @returns {string} 注入后的描述
 */
export function guidedDescription(toolName, description) {
  const blocks = POLICIES
    .filter((p) => p.seat === 'description' && (!p.tools || p.tools.indexOf(toolName) >= 0))
    .filter((p) => (typeof p.when !== 'function' ? true : p.when({}, { tool: toolName })))
    .map((p) => p.text({}, { tool: toolName }))
    .filter(Boolean);
  return blocks.length ? description + '\n\n' + blocks.join('\n\n') : description;
}

/**
 * ② 结果注入：返回命中规则产出的提示行。
 * @param {string} toolName 工具名
 * @param {object} resp 引擎响应
 * @param {object} [state] 节流状态适配器（见 makeThrottle）
 * @returns {{lines: string[], userHints: string[], fired: string[]}}
 */
export function resultNotes(toolName, resp, state, ctx) {
  const lines = [];
  const userHints = [];
  const fired = [];
  const thorough = Boolean(ctx && ctx.diligence === 'thorough');
  for (const p of POLICIES) {
    if (p.seat !== 'result') continue;
    if (p.tools && p.tools.indexOf(toolName) < 0) continue;
    // 纪律分档：深挖模式下**不适用**"叫停类"规则（用户明确要求查透），
    // 只保留 thoroughOnly 的补库指引；默认档反之（不出现深挖指引，避免无谓地催着补库）。
    if (thorough && p.stopRule) continue;
    if (!thorough && p.thoroughOnly) continue;
    let hit = false;
    try {
      hit = typeof p.when === 'function' ? p.when(resp, { tool: toolName, diligence: thorough ? 'thorough' : 'normal' }) === true : false;
    } catch (e) {
      hit = false;   // 规则本身出错绝不能影响检索结果
    }
    if (!hit) continue;
    if (state && !state.allow(p.id, p.throttle)) continue;
    const text = p.text(resp, { tool: toolName });
    if (text) lines.push(text);
    if (p.tellUser && typeof p.userText === 'function') {
      const u = p.userText(resp, { tool: toolName });
      if (u) userHints.push(u);
    }
    fired.push(p.id);
  }
  return { lines, userHints, fired };
}

/** ③ 会话注入：返回本会话该发的一次性提示（无则空数组）。 */
export function sessionNotes(state) {
  const out = [];
  for (const p of POLICIES) {
    if (p.seat !== 'session') continue;
    if (state && !state.allow(p.id, p.throttle)) continue;
    const text = p.text({}, {});
    if (text) out.push({ id: p.id, text, tellUser: p.tellUser === true });
  }
  return out;
}

/**
 * 节流记账器：按会话隔离；宿主把状态存哪由宿主决定（内存 Map / state.json / 二者叠加）。
 * @param {(id: string) => object} read
 * @param {(id: string, value: object) => void} write
 */
export function makeThrottle(read, write) {
  return {
    allow(id, throttle) {
      if (!throttle) return true;
      const rec = read(id) || {};
      const now = Date.now();
      if (throttle.once && rec.once) return false;
      if (throttle.maxPerSession !== undefined && (rec.count || 0) >= throttle.maxPerSession) return false;
      if (throttle.cooldownMs !== undefined && rec.at && now - rec.at < throttle.cooldownMs) return false;
      rec.count = (rec.count || 0) + 1;
      rec.at = now;
      if (throttle.once) rec.once = true;
      write(id, rec);
      return true;
    },
  };
}

/** 维护者视图：/kb policy 用，列出当前生效规则，便于确认"到底会说什么"。 */
export function policyInventory() {
  return POLICIES.map((p) => ({ id: p.id, seat: p.seat, tools: p.tools || null, tellUser: p.tellUser === true, throttle: p.throttle || null, doc: p.doc || '' }));
}

// ---------------------------------------------------------------- 加一条新规则（模板）
//
// {
//   id: 'my-rule',                 // 唯一；节流记账与 /kb policy 都用它
//   seat: 'result',                // 'description' | 'result' | 'session'
//   tools: ['kb_search'],          // 可选：限定工具
//   when: (resp) => resp.foo > 0,  // 命中条件（纯函数，出异常会被框架吞掉）
//   text: (resp) => '……',          // 给 agent 的文本
//   tellUser: true,                // 可选：同时给用户一句
//   userText: () => '……',
//   throttle: { cooldownMs: 600000 },   // once / cooldownMs / maxPerSession
//   doc: '一句话说明这条解决什么问题',
// }
