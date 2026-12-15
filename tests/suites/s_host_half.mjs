// 动态插件半边（plugin/host.js）：以函数体方式加载，验证与静态半边对齐后的
// 工具注册 / 描述注入 / 结果注入 / /kb 三档关闭 / 会话隔离 / 深挖模式 / 可选服务缺失兜底，
// 以及最关键的一条回归：**两半边的 13 个工具定义逐字段一致**（描述、参数、输出 schema、呈现器）。
import { join } from 'node:path';
import os from 'node:os';
import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
import { makeCtx, makeReporter, preparePkg, hostHarness, loadHostPlugin, REPO } from './_nodehelper.mjs';

const rep = makeReporter();

// 递归按 key 排序的稳定序列化：只用于"两半定义是否一致"的比对。
function stableJson(v) {
  if (Array.isArray(v)) return '[' + v.map(stableJson).join(',') + ']';
  if (v && typeof v === 'object') {
    return '{' + Object.keys(v).sort().map((k) => JSON.stringify(k) + ':' + stableJson(v[k])).join(',') + '}';
  }
  return JSON.stringify(v);
}

// plugin/ 是旧的 cordis_define 动态形态。1.6.8 只更新 npm 包（主路径），动态半边的 host
// 逻辑停在 1.6.7；两边版本不一致时跳过“逐字段一致”的检查，而不是把冻结当成回归。
// 取舍记录在 docs/BACKLOG.md §0 第 4 条（1.6.9 决定同步生成还是废弃）。
const pkgVersion = JSON.parse(readFileSync(join(REPO, 'npm-package', 'package.json'), 'utf8')).version;
const pluginVersion = JSON.parse(readFileSync(join(REPO, 'plugin', 'kbrag.plugin.json'), 'utf8')).version;
if (pkgVersion !== pluginVersion) {
  rep.skip(`plugin/ 冻结在 ${pluginVersion}，npm 包为 ${pkgVersion}：跳过动态半边一致性检查（BACKLOG §0 第 4 条）`);
  process.exit(0);
}

const harness = await hostHarness();
console.log('  ·  harness：' + harness.mode);
if (harness.mode === 'stub' && harness.tried.length > 0) console.log('  ·  ' + harness.tried.join(' ｜ '));

// ── 动态半边 ─────────────────────────────────────────────────────────────────
const dy = makeCtx();
const plugin = await loadHostPlugin(harness);
plugin.apply(dy.ctx);
const byName = Object.fromEntries(dy.registered.map((t) => [t.name, t]));
const namesNow = () => dy.registered.map((t) => t.name);

rep.check('插件名 kb-rag', plugin.name === 'kb-rag');
rep.check('inject 含 subprocess（issue #1：未声明会静默丢工具）',
  Array.isArray(plugin.inject) && plugin.inject.includes('subprocess'), JSON.stringify(plugin.inject));
rep.check('inject 不含可选服务 commands / userQuestions（未注册会让插件永远 park）',
  !plugin.inject.includes('commands') && !plugin.inject.includes('userQuestions'), JSON.stringify(plugin.inject));
rep.check('注册 13 个工具', dy.registered.length === 13, namesNow().join(' '));
rep.check('参数已按 DSL 编译成 JSON Schema（证明走的是 harness.defineTool）',
  byName.kb_search && byName.kb_search.parameters && byName.kb_search.parameters.type === 'object',
  JSON.stringify(byName.kb_search && byName.kb_search.parameters && byName.kb_search.parameters.type));

// ── 描述层（镜像块注入）─────────────────────────────────────────────────────
for (const n of ['kb_search', 'kb_rag']) {
  const d = byName[n].description || '';
  rep.check(n + ' 描述含调用纪律', d.includes('调用纪律'), d.length + ' 字符');
  rep.check(n + ' 描述含深挖指引（描述注册时定死，两档都要交代）', /thorough/.test(d));
}
rep.check('kb_stats 未被注入纪律', !(byName.kb_stats.description || '').includes('调用纪律'));

// ── 结果层（withNotes 注入）────────────────────────────────────────────────
const renderSearch = byName.kb_search.output.render;
const normal = { ok: true, depth: 'quick', mode_used: 'hybrid', ms: 320, results: [{ title: 'T', score: 1.2 }] };
rep.check('正常命中不追加提示', !/库内无相关资料|可转达给用户/.test(JSON.stringify(renderSearch({}, normal))));
const noHit = { ok: true, depth: 'deep', mode_used: 'hybrid', reranker: 'x', ms: 2400, results: [],
  no_hit: true, verdict: '无关', max_score: 0.03, floor: 0.1, floor_weak: 0.35,
  closest: [{ title: 'Alpha paper', year: 2020, section: 'Results' }] };
const nhText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, noHit)));
rep.check('无命中渲染理由 + closest 列表', /库内无相关资料/.test(nhText) && /Alpha paper/.test(nhText));
rep.check('tellUser 规则折成「可转达给用户」', /可转达给用户/.test(nhText));
// 范围/严格提示：scopeWrapped 把 scope_note / strict_note 挂在响应上，渲染器必须真的把它们印出来。
// 曾经只印了 `strict` 这个布尔值（"· 严格模式"四个字），note 正文全被丢掉 —— 后果是 scope=both
// 时模型不知道还要去 web_search、scope=web 时不知道该以网络结果为准，两档范围静默失效。
const scopedText = JSON.stringify(renderSearch({}, Object.assign({}, normal, {
  scope: 'both', scope_note: '范围：知识库+全网。除本库内结果外，请再调用 web_search 检索开放网络。',
})));
rep.check('正常命中渲染 scope_note（scope=both 才可能去联网）', /请再调用 web_search/.test(scopedText),
  scopedText.slice(0, 140));
const strictText = JSON.stringify(renderSearch({}, Object.assign({}, normal, {
  strict: true, strict_note: '严格模式：答案仅允许基于本次检索返回的 evidence/results 内容。',
})));
rep.check('strict=true 渲染 strict_note 正文（不能只有"· 严格模式"标签）', /严格模式：答案仅允许/.test(strictText),
  strictText.slice(0, 140));
const nhScoped = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, noHit, {
  scope: 'web', scope_note: '范围：仅全网。本次仅给出库内命中供参考；请以 web_search 结果为准作答。',
})));
rep.check('无命中分支同样渲染 scope_note（这条路径提前 return，最易漏）', /请以 web_search 结果为准/.test(nhScoped),
  nhScoped.slice(0, 160));
const degraded = { ok: true, mode_used: 'keyword', ms: 100, embedding_error: 'ModuleNotFoundError: scipy',
  vectors_missing: 12, results: [{ title: 'A', score: 1.1 }] };
rep.check('向量降级提示', /向量链路|纯关键词/.test(JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, degraded)))));
const disabled = { ok: true, kb_rag_disabled: true, scope: 'kb', note: 'kb-rag 当前处于关闭状态' };
rep.check('软关闭载荷渲染出「已关闭」提示',
  /关闭/.test(JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, disabled)))));
const thText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X', __diligence: 'thorough' }, noHit)));
rep.check('深挖档把无命中转成补库指引', /深挖模式/.test(thText) && /kb_fetch/.test(thText));
rep.check('默认档不出现深挖指引', !/深挖模式/.test(nhText));

// P2：深挖档下"无命中"的渲染不得再喊"不要换词重试"。规则层在深挖档会跳过 stopRule 换成补库循环
// （resultNotes: thorough && p.stopRule → continue），但渲染层两种档位都会跑，曾无条件写那句话 ——
// 两段文字同时出现时模型收到"去补库"和"别重试"两条互相打架的指令。
rep.check('深挖档无命中渲染补库循环、且不含任何"不要…重试"',
  /深挖模式/.test(thText) && /kb_fetch/.test(thText) && !/不要换词|不要反复改写同一句话重试/.test(thText),
  thText.slice(0, 200));
rep.check('默认档无命中给出可执行的措辞（不要反复改写同一句话）',
  /不要反复改写同一句话重试/.test(nhText), nhText.slice(0, 200));
// 同一类矛盾还有一处**活文案**（不是注释）：kb_scope 的 diligence_note 默认档曾写
// "一次提问最多 3 次检索，每次换实质策略；无命中就如实说明，不要换词穷举"——同句里一正一反。
const dNote = String((await byName.kb_scope.execute({ diligence: 'normal' }, { agent: { id: 'SP' } })).diligence_note || '');
rep.check('kb_scope 默认纪律文案不再出现"换词"矛盾',
  !/不要换词/.test(dNote) && /不要反复重试/.test(dNote), dNote);

// P3：来源块不得回吐绝对路径 —— 上一行已经印了"文件：<基名>"，绝对路径纯属重复，还每篇来源
// 泄露一次本机目录结构。
const withPath = { ok: true, depth: 'deep', mode_used: 'hybrid', ms: 100,
  results: [{ title: 'NoDOI paper', doi: null, file: 'x.pdf', path: 'D:/fake-lib/papers/x.pdf', score: 1.0, snippet: 's' }] };
const wpText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, withPath)));
rep.check('来源不再重复打印绝对路径', !/fake-lib/.test(wpText) && /x\.pdf/.test(wpText), wpText.slice(0, 200));

// P4：软关闭时 wrapper 只回 {ok, kb_rag_disabled, scope, note}，没有 docs/chunks/vectors。
// 以前直接落到统计行渲染成"0 文档 / 0 块 / 0 向量"——把"已关闭"谎报成"空库"，是最误导的一种输出。
const dsStats = JSON.stringify(byName.kb_stats.output.render({}, Object.assign({ __session: 'X' }, disabled)));
rep.check('kb_stats 软关闭渲染「已关闭」而不是 0 文档',
  /已关闭/.test(dsStats) && !/0 文档/.test(dsStats), dsStats.slice(0, 160));

// ── /kb 命令：三档关闭 + 会话隔离 + 深挖 ────────────────────────────────────
rep.check('commands.register 调用 1 次', dy.commands.length === 1, dy.commands.length);
const kb = dy.commands[0];
const inv = (id, raw) => ({ agent: { id }, rawInput: ' ' + raw });
const rStatus = await kb.handler(inv('S1', 'status'));
rep.check('status 返回状态卡', rStatus.kind === 'success' && /工具注册数：13/.test(rStatus.text));
await kb.handler(inv('S1', 'both'));
rep.check('会话隔离：S1=both 而 S2 仍是 kb',
  /范围 both/.test((await kb.handler(inv('S1', 'status'))).text) && /范围 kb ·/.test((await kb.handler(inv('S2', 'status'))).text));
const rOff = await kb.handler(inv('S1', 'off'));
rep.check('软关闭文案', /软关闭/.test(rOff.text));
// P5：状态卡的"开关"必须把四种档位分开报。以前只判 enabled 布尔 → 四态塌成两标签，
// `off hard` 把工具全卸了仍写"关（软关闭）"。档位由 enabled + 实际注册数无损推出，不新增持久化字段。
const softStatus = (await kb.handler(inv('S1', 'status'))).text;
rep.check('软关闭：状态卡写"软关闭"且不写"硬关闭"',
  /软关闭/.test(softStatus) && !/硬关闭/.test(softStatus), softStatus.split('\n')[2]);
const offResp = await byName.kb_scope.execute({}, { agent: { id: 'S1' } });
rep.check('软关闭生效：调用返回 kb_rag_disabled', offResp && offResp.kb_rag_disabled === true, JSON.stringify(offResp));
rep.check('软关闭不拉引擎（scope 随会话带出）', offResp && offResp.scope === 'both', JSON.stringify(offResp && offResp.scope));
const otherResp = await byName.kb_scope.execute({}, { agent: { id: 'S2' } });
rep.check('另一会话不受影响', otherResp && otherResp.ok === true && otherResp.kb_rag_disabled === undefined);
await kb.handler(inv('S1', 'on'));
rep.check('on 之后恢复（scope 保持 both）',
  (await byName.kb_scope.execute({}, { agent: { id: 'S1' } })).scope === 'both');

const rHard = await kb.handler(inv('S1', 'off hard'));
rep.check('硬关闭文案', /硬关闭/.test(rHard.text));
const hardStatus = (await kb.handler(inv('S1', 'status'))).text;
rep.check('硬关闭：状态卡写"硬关闭"而不是"软关闭"',
  /硬关闭/.test(hardStatus) && !/软关闭/.test(hardStatus), hardStatus.split('\n')[2]);
rep.check('硬关闭后工具数 0', namesNow().length === 0, namesNow().length);
await kb.handler(inv('S1', 'on'));
rep.check('on 后 13 个工具回来且无重名',
  namesNow().length === 13 && new Set(namesNow()).size === 13, namesNow().length);
const rHalf = await kb.handler(inv('S1', 'off search'));
rep.check('半关闭文案', /半关闭/.test(rHalf.text));
const halfStatus = (await kb.handler(inv('S1', 'status'))).text;
rep.check('半关闭：状态卡写"检索工具已卸载、入库/统计仍可用"（不再写反）',
  /半关闭：检索工具已卸载/.test(halfStatus) && /入库\/统计仍可用/.test(halfStatus),
  halfStatus.split('\n')[2]);
rep.check('半关闭只撤检索工具',
  !namesNow().includes('kb_search') && !namesNow().includes('kb_web') && namesNow().includes('kb_ingest'), namesNow().join(','));
await kb.handler(inv('S1', 'on'));
rep.check('半关闭后 on 能补齐 13 个（回归过）', namesNow().length === 13, namesNow().length);

// 反复重注册不得层层套娃（动态半边是原地替换 execute，容易越包越深）
const chain = (fn) => { let n = 0; while (typeof (fn && fn.__kbInner) === 'function') { n += 1; fn = fn.__kbInner } return n };
await kb.handler(inv('S1', 'off hard'));
await kb.handler(inv('S1', 'on'));
await kb.handler(inv('S1', 'off hard'));
await kb.handler(inv('S1', 'on'));
rep.check('反复 /kb on 不套娃（包装层数恒为 1）', chain(dy.registered.find((t) => t.name === 'kb_scope').execute) === 1,
  String(chain(dy.registered.find((t) => t.name === 'kb_scope').execute)));
rep.check('反复重注册后工具仍可用',
  (await byName.kb_scope.execute({}, { agent: { id: 'S9' } })).ok === true);

const rTh = await kb.handler(inv('S3', 'thorough'));
rep.check('thorough 文案含补库循环', /深挖模式/.test(rTh.text) && /kb_fetch/.test(rTh.text));
rep.check('kb_scope 回报 diligence',
  (await byName.kb_scope.execute({}, { agent: { id: 'S3' } })).diligence === 'thorough');
rep.check('kb_scope diligence 按会话隔离',
  (await byName.kb_scope.execute({}, { agent: { id: 'S2' } })).diligence === 'normal');
const scoped = await byName.kb_scope.execute({ scope: 'web', strict: true, save: true }, { agent: { id: 'S4' } });
rep.check('kb_scope 支持 scope/strict/save（深度不做会话设置）', scoped.scope === 'web' && scoped.depth === undefined
  && scoped.strict === true && scoped.saved === true, JSON.stringify(scoped).slice(0, 160));
rep.check('kb_scope 回报会话键', scoped.session === 'S4', String(scoped.session));
const rPolicy = await kb.handler(inv('S1', 'policy'));
rep.check('policy 列出提示规则', /search-discipline/.test(rPolicy.text) && /提示规则/.test(rPolicy.text));

// /kb format / setup：1.8.1 前动态半边缺这两条命令，而 `kb_rag` 的 answer 参数描述里就写着
// 「用 `/kb format <模板>` 设定」—— 两半描述逐字相同，等于向模型承诺了一个本半边没有的命令。
rep.check('/kb 命令声明里同时有 format 与 setup',
  /format/.test(kb.description) && /setup/.test(kb.description)
  && /format/.test(String(kb.input && kb.input.hint)) && /setup/.test(String(kb.input && kb.input.hint)),
  String(kb.input && kb.input.hint));
rep.check('状态卡带「格式」字段（默认 auto）', /格式 auto/.test(rStatus.text), rStatus.text.split('\n')[3]);
const rFmtSet = await kb.handler(inv('S1', 'format compare'));
rep.check('/kb format 设定成功', /答案格式已设为 \*\*compare\*\*/.test(rFmtSet.text), rFmtSet.text);
rep.check('/kb format 写进本会话状态', /格式 compare/.test((await kb.handler(inv('S1', 'status'))).text));
rep.check('/kb format 按会话隔离', /格式 auto/.test((await kb.handler(inv('S2', 'status'))).text),
  (await kb.handler(inv('S2', 'status'))).text.split('\n')[3]);
rep.check('/kb format 未知模板给出可选值', /未知格式/.test((await kb.handler(inv('S1', 'format bogus'))).text));
const rFmtQ = await kb.handler(inv('S1', 'format'));
rep.check('/kb format 不带参数时回当前值与可选列表', /compare/.test(rFmtQ.text) && /review/.test(rFmtQ.text), rFmtQ.text);
rep.check('kb_fetch 支持 ingest=true（深挖补库少一次往返）',
  byName.kb_fetch.parameters.properties.ingest !== undefined);

// ── 可选服务缺失的兜底：没有 commands 也要照常给 13 个工具 ────────────────
const dy2 = makeCtx({ commands: false });
const plugin2 = await loadHostPlugin(harness);
let threw = null;
try { plugin2.apply(dy2.ctx); } catch (e) { threw = e; }
rep.check('commands 服务缺失时不抛异常', threw === null, threw ? String(threw.message) : '');
rep.check('commands 缺失仍注册 13 个工具', dy2.registered.length === 13, dy2.registered.length);

// ── 半边对齐：两半的 13 个工具定义逐字段一致 ──────────────────────────────
// 静态半边：**在同一轮里现生成**（preparePkg 从 npm-package/lib/ 复制），不读仓库里任何
// 预先落盘的副本 —— 早先这里指向 `hosthalf/`，而那个目录是某次在仓库根跑用例留下的产物，
// 内容停在 1.6.8（缺首次准备层），比对的却是动态半边的旧快照，等于拿过期 oracle 判"两半一致"。
const { dir, toolsMode } = preparePkg(join(os.tmpdir(), 'kbrag-statichalf'));
const staticMod = await import(pathToFileURL(join(dir, 'lib', 'index.js')).href);
const st = makeCtx();
staticMod.apply(st.ctx);
const stByName = Object.fromEntries(st.registered.map((t) => [t.name, t]));
const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
rep.check('两半注册的工具名集合一致',
  JSON.stringify(namesNow().sort()) === JSON.stringify(Object.keys(stByName).sort()),
  namesNow().sort().join(','));
// 逐字段比对的**前提**：两半用同一套 DSL 实现。静态半边走 preparePkg 的 junction，
// 动态半边走 sandboxDefineTool；一边真实、一边 stub 时（junction 失败/缓存目录污染）
// schema 表示本来就不同，硬比会报 11 条假漂移（2026-11-29 踩到）。
const realStatic = String(toolsMode).startsWith('real:');
const realDynamic = String(harness.mode).startsWith('real:');
// 即使两边都真实，两种 DSL 的**表示规范**也不同（不是漂移，不能当回归报）：
//  · 静态（dsh-tools.defineTool）保留 spec：参数是 props 映射，required 写在属性里（required:true）；
//  · 动态（sandboxDefineTool）编译成 JSON Schema：{type:"object",properties} + 顶层 required 数组；
//  · output.schema 静态写 {type:"json"}，动态编译成 {}。
// 所以比对前统一投影：参数 → {props, required[]}；输出 schema → 'json' 或稳定序列化。
const projectParams = (p) => {
  const isSchema = Boolean(p && p.type === 'object' && p.properties);
  const src = isSchema ? p.properties : (p || {});
  const required = new Set(Array.isArray(p && p.required) ? p.required : []);
  const props = {};
  for (const k of Object.keys(src).sort()) {
    const v = Object.assign({}, src[k]);
    if (v.required === true) { required.add(k); delete v.required; }
    props[k] = v;
  }
  return stableJson({ props, required: [...required].sort() });
};
const projectOutput = (s) => {
  if (!s || Object.keys(s).length === 0) return 'json';
  if (s.type === 'json') return 'json';
  return stableJson(s);
};
if (realStatic !== realDynamic) {
  console.log('  SKIP  两半 DSL 实现不同（静态 ' + toolsMode + ' / 动态 ' + harness.mode
    + '）：schema 表示不可比，跳过逐字段比对（先查 preparePkg 的 junction）');
} else {
  for (const name of Object.keys(stByName).sort()) {
    const a = stByName[name];
    const b = byName[name];
    if (b === undefined) { rep.check(name + ' 在动态半边存在', false); continue; }
    const diff = [];
    if (norm(a.description) !== norm(b.description)) diff.push('描述');
    if (projectParams(a.parameters) !== projectParams(b.parameters)) diff.push('参数');
    if (projectOutput(a.output.schema) !== projectOutput(b.output.schema)) diff.push('输出 schema');
    if (a.timeoutMs !== b.timeoutMs) diff.push('timeoutMs');
    if ((typeof a.presentCall) !== (typeof b.presentCall)) diff.push('presentCall');
    if ((typeof a.output.presentationMeta) !== (typeof b.output.presentationMeta)) diff.push('presentationMeta');
    rep.check(name + ' 两半定义一致', diff.length === 0, diff.join('/'));
  }
}

// 镜像块本体：host.js 里的 KBG 必须来自 guidance.js（guards.py 另有逐字节 --check）
const hostSrc = rep.readText(join('plugin', 'host.js'));
rep.check('镜像块标记存在', hostSrc.includes('kb-guidance-mirror（由 tools/sync-host-guidance.mjs'));
rep.check('镜像块导出完整 API（与 guidance.js 同 8 项）',
  /return \{ guidedDescription, resultNotes, sessionNotes, makeThrottle, policyInventory, disciplineText, RELEVANCE_FLOOR, MAX_SEARCH_CALLS_PER_QUESTION \};/.test(hostSrc));
rep.check('host.js 不直接读 ctx.commands / ctx.userQuestions 属性（必须走 ctx.get 可选查询）',
  !/ctx\.userQuestions|ctx\.commands/.test(hostSrc));

// ── 2026-11-30 批 3：两半漂移里最容易静默失效的几项 ─────────────────────────
// 1) 软关闭壳必须被每个引擎工具认出来（静态 9 处、动态旧版只 2 处）
const closedPayload = { ok: true, kb_rag_disabled: true, scope: 'kb', note: 'x' };
for (const n of ['kb_ingest', 'kb_status', 'kb_search', 'kb_rag', 'kb_fetch', 'kb_dedup',
  'kb_clear', 'kb_stats', 'kb_verify', 'kb_zotero', 'kb_figures']) {
  const rendered = JSON.stringify(byName[n].output.render({}, closedPayload));
  rep.check('关闭态：' + n + ' 渲染出「已关闭」', rendered.includes('已关闭'), rendered.slice(0, 80));
}
// 2) 深度不再是会话状态：kb_scope 不再回报 depth
const scopeNow = await byName.kb_scope.execute({});
rep.check('kb_scope 不再回报会话深度', scopeNow && scopeNow.depth === undefined, scopeNow && scopeNow.depth);
// 3) answer_file 落盘路径必须回到结果里
const afValue = { ok: true, depth: 'quick', results: [{ title: 'T' }],
  answer_file: { ok: true, path: 'C:/x/a.html', bytes: 1024, template: 'compare' } };
rep.check('answer_file 路径回显',
  JSON.stringify(byName.kb_search.output.render({}, afValue)).includes('HTML 答案已生成'));
// 4) 意图探针 / 卡片头部字段（静态半边有，动态旧版缺）
const pm = byName.kb_search.output.presentationMeta({},
  { probe: true, hits: [{ title: 'A', year: 2020 }], ms: 5, depth: 'quick',
    relevance_rule: 'missing>=1', missing: 2 });
rep.check('presentationMeta 带探针字段（probe/count/hits/ms/rule/missing）',
  pm.probe === true && pm.count === 1 && pm.ms === 5 && pm.relevance_rule === 'missing>=1'
  && pm.missing === 2 && Array.isArray(pm.hits) && pm.hits.length === 1,
  JSON.stringify(pm).slice(0, 120));
// 5) 首次准备层字段（客户端“首次准备”卡片依赖）
const im = byName.kb_ingest.output.presentationMeta({},
  // 引擎真实契约（不是实现自己编的键名）：下载中用 started，用户选稍后用 deferred；
  // setup_required 时 progress_job 回落成 job_id。早期用例喂的是 setup_started，
  // 测试和实现互相自证，两半漂了一整轮也没被发现（P1，见 reports/feature-bugs.md C1）。
  { setup_required: true, started: true, note: 'n', progress_job: 'j1', totals: {} });
rep.check('ingestMeta 带首次准备字段（setup_required/note/progress_job）',
  im.setup_required === true && im.setup_started === true && im.note === 'n' && im.progress_job === 'j1',
  JSON.stringify(im).slice(0, 120));
const imDeferred = byName.kb_ingest.output.presentationMeta({},
  { setup_required: true, deferred: true, job_id: 'dl-1', totals: {} });
rep.check('ingestMeta 区分「用户选了稍后」（deferred）',
  imDeferred.setup_deferred === true && imDeferred.setup_started === false, JSON.stringify(imDeferred).slice(0, 120));
rep.check('ingestMeta 在 setup_required 时把 job_id 回落成 progress_job',
  imDeferred.progress_job === 'dl-1', String(imDeferred.progress_job));

// ── kb_web（1.9.0 第 13 个工具）：schema 两半一致 + 渲染契约（契约 §10.1 / §10.4）──────
// 引擎侧 websearch 可能尚未落地，但 schema 与渲染不依赖引擎 —— 这里只喂 fixture。
// 逐字段一致性由上面的通用循环覆盖（kb_web 在 13 个工具里），这里补的是**这个工具自己的契约**：
// 参数集合 / 只有 query 必填 / sources 与 format 的取值范围 / 描述必须写清"下一步用 kb_fetch" /
// 两条渲染路径输出逐字相同（两半不能各写一套文案）。
{
  const webDyn = byName.kb_web;
  const webStatic = stByName.kb_web;
  rep.check('两半都注册了第 13 个工具 kb_web', Boolean(webDyn) && Boolean(webStatic),
    (webDyn ? 'dyn✓' : 'dyn✗') + ' ' + (webStatic ? 'static✓' : 'static✗'));

  const props = (webDyn && webDyn.parameters && webDyn.parameters.properties) || {};
  rep.check('kb_web 参数齐全（query/limit/sources/year_min/open_access_only/format）',
    ['query', 'limit', 'sources', 'year_min', 'open_access_only', 'format']
      .every((k) => props[k] !== undefined), Object.keys(props).join(','));
  rep.check('kb_web 只把 query 标为必填（其余可选）',
    JSON.stringify((webDyn.parameters.required || []).slice().sort()) === JSON.stringify(['query']),
    JSON.stringify(webDyn.parameters.required));
  rep.check('kb_web 的 sources 是字符串数组、format 是三档枚举',
    props.sources.type === 'array' && props.sources.items && props.sources.items.type === 'string'
      && JSON.stringify(props.format.enum) === JSON.stringify(['auto', 'markdown', 'terminal']),
    JSON.stringify({ sources: props.sources, format: props.format }).slice(0, 160));
  const webDesc = String(webDyn.description || '');
  rep.check('kb_web 描述写清「只做匹配」与下一步（kb_fetch 补库）',
    /只做匹配/.test(webDesc) && /kb_fetch/.test(webDesc)
      && /Crossref \/ OpenAlex \/ arXiv/.test(webDesc), webDesc.slice(0, 120));

  const webFixture = {
    ok: true, query: 'graphene CVD copper', ms: 820, sources: ['crossref', 'arxiv'],
    results: [{
      title: 'Graphene nucleation on copper', authors: ['Author A', 'Author B', 'Author C', 'Author D'],
      year: 2024, venue: 'Carbon', doi: '10.5555/12345678', citations: 42, source: 'crossref',
      oa_pdf: 'https://example.org/x.pdf', abstract: 'A'.repeat(400),
    }],
    errors: [{ source: 'openalex', error: 'timed out' }],
    search_urls: { scholar: 'https://scholar.example/q', arxiv: 'https://arxiv.example/q' },
  };
  const webText = JSON.stringify(webDyn.output.render({}, Object.assign({ __session: 'W' }, webFixture)));
  rep.check('kb_web 渲染标题行 `**网络匹配 · N 条**`', /\*\*网络匹配 · 1 条\*\*/.test(webText), webText.slice(0, 100));
  rep.check('kb_web 渲染 DOI 链接 + 被引 + OA PDF',
    /https:\/\/doi\.org\/10\.5555\/12345678/.test(webText) && /被引 42/.test(webText)
      && /OA PDF：\[PDF\]\(https:\/\/example\.org\/x\.pdf\)/.test(webText), webText.slice(0, 200));
  rep.check('kb_web 摘要截到 180 字（不整段灌进上下文）',
    /摘要：A{180}(?!A)/.test(webText), (webText.match(/摘要：A*/) || [''])[0].length);
  rep.check('kb_web 渲染搜索入口与人话链接', /搜索入口：/.test(webText) && /\[Scholar\]\(https:\/\/scholar\.example\/q\)/.test(webText));
  rep.check('部分源失败单独一行（不影响已拿到的条目）', /部分来源失败：openalex（timed out）/.test(webText));
  rep.check('两半 kb_web 渲染逐字相同',
    JSON.stringify(webStatic.output.render({}, Object.assign({ __session: 'W' }, webFixture))) === webText);

  const webEmpty = JSON.stringify(webDyn.output.render({}, { ok: true, query: 'zzz', results: [], errors: [], search_urls: {} }));
  rep.check('无结果时给「网络检索没有匹配到文献」+ 搜索入口',
    /网络检索没有匹配到文献/.test(webEmpty) && /搜索入口：/.test(webEmpty), webEmpty.slice(0, 140));
  const webFail = JSON.stringify(webDyn.output.render({}, { ok: false, error: '所有来源都失败了' }));
  rep.check('ok=false 渲染成「网络检索失败」而不是空清单',
    /网络检索失败/.test(webFail) && /所有来源都失败了/.test(webFail), webFail.slice(0, 140));
  // 引擎已冻结：ok 只说"调用执行了没"，web_ok 才是"网上有没有东西"。离线/全失败是 ok:true + web_ok:false。
  const webOffline = JSON.stringify(webDyn.output.render({}, {
    ok: true, web_ok: false, query: 'graphene', results: [], sources: ['crossref', 'openalex', 'arxiv'],
    errors: [{ source: 'crossref', error: '离线模式（KB_WEB_OFFLINE=1）：未发起任何网络检索' }],
    error: '离线模式（KB_WEB_OFFLINE=1）：未发起任何网络检索；关闭该变量可重试，或用 search_urls 手动检索',
    search_urls: { scholar: 'https://scholar.example/q' },
  }));
  rep.check('web_ok=false（离线/全失败）渲染「网络检索未完成」+ errors 摘要 + 搜索入口',
    /网络检索未完成/.test(webOffline) && /离线模式/.test(webOffline)
      && /· crossref：离线模式/.test(webOffline) && /搜索入口：/.test(webOffline), webOffline.slice(0, 220));
  rep.check('web_ok=false 不冒充「没有匹配到文献」（两个结论不能混）',
    !/没有匹配到文献/.test(webOffline), webOffline.slice(0, 160));
  const webPartial = JSON.stringify(webDyn.output.render({}, {
    ok: true, web_ok: true, query: 'graphene', results: [], sources: ['crossref'],
    errors: [], search_urls: {},
  }));
  rep.check('web_ok=true + 空结果才走「没有匹配到文献」',
    /网络检索没有匹配到文献/.test(webPartial) && !/网络检索未完成/.test(webPartial), webPartial.slice(0, 160));
  // 旧引擎没有 websearch：execute 的 catch 必须回可读信封（不把异常冒给模型），并自带手工入口。
  const webFallback = await webStatic.execute({ query: 'graphene copper' }, { agent: { id: 'W1' } });
  rep.check('引擎不可用时不抛异常，回可读错误 + 手工搜索入口',
    webFallback && webFallback.ok === false && webFallback.web_ok === false
      && /网络检索没跑起来/.test(String(webFallback.error))
      && typeof webFallback.search_urls === 'object' && /graphene/.test(String(webFallback.search_urls.scholar)),
    JSON.stringify(webFallback).slice(0, 200));
  const webFallbackHtml = JSON.stringify(webStatic.output.render({}, webFallback));
  rep.check('兜底信封渲染成「网络检索失败」+ 可点的搜索入口',
    /网络检索失败/.test(webFallbackHtml) && /\[Scholar\]\(https:\/\/scholar\.google\.com/.test(webFallbackHtml),
    webFallbackHtml.slice(0, 200));
  const webClosed = JSON.stringify(webDyn.output.render({}, { ok: true, kb_rag_disabled: true, scope: 'kb', note: 'x' }));
  rep.check('关闭态：kb_web 渲染出「已关闭」', /已关闭/.test(webClosed), webClosed.slice(0, 80));

  // guidance：新的 web-search-entry 只在允许联网的范围触发，且指向 kb_web → kb_fetch
  const g = await import(pathToFileURL(join(dir, 'lib', 'guidance.js')).href);
  const mkThrottle = () => { const store = new Map(); return g.makeThrottle((id) => store.get(id), (id, v) => store.set(id, v)); };
  const noHitBoth = { ok: true, scope: 'both', no_hit: true, max_score: 0.03, floor: 0.1, results: [], verdict: '无关' };
  const firedBoth = g.resultNotes('kb_search', noHitBoth, mkThrottle(), { diligence: 'normal' });
  rep.check('guidance：scope=both 无命中触发 web-search-entry（kb_web → kb_fetch）',
    firedBoth.fired.includes('web-search-entry')
      && firedBoth.lines.some((l) => /kb_web/.test(l) && /kb_fetch/.test(l)),
    JSON.stringify(firedBoth.fired));
  const noHitKb = Object.assign({}, noHitBoth, { scope: 'kb' });
  const firedKb = g.resultNotes('kb_search', noHitKb, mkThrottle(), { diligence: 'normal' });
  rep.check('guidance：scope=kb 不触发（用户明确只查库内）', !firedKb.fired.includes('web-search-entry'),
    JSON.stringify(firedKb.fired));
}

rep.finish();
