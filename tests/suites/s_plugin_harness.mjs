// 插件载荷：stub ctx 加载 lib/index.js，验证工具注册、渲染、/kb 命令、三档关闭与会话隔离。
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { makeCtx, makeReporter, preparePkg } from './_nodehelper.mjs';

const sandbox = process.cwd();
const rep = makeReporter();
const { dir, toolsMode } = preparePkg(sandbox);
console.log('  ·  插件包：' + dir + ' ｜ dsh-tools: ' + toolsMode);

const mod = await import(pathToFileURL(join(dir, 'lib', 'index.js')).href);
const { ctx, registered, commands } = makeCtx();
mod.apply(ctx);

rep.check('inject 含 subprocess（issue #1）', mod.inject.includes('subprocess'), JSON.stringify(mod.inject));
rep.check('注册 15 个工具', registered.length === 15, registered.map((t) => t.name).join(' '));
const byName = Object.fromEntries(registered.map((t) => [t.name, t]));
const namesNow = () => registered.map((t) => t.name);

// 描述层
for (const n of ['kb_search', 'kb_rag']) {
  const d = byName[n].description || '';
  rep.check(n + ' 描述含调用纪律', d.includes('调用纪律'), d.length + ' 字符');
  rep.check(n + ' 描述含深挖指引（描述注册时定死，两档都要交代）', /thorough/.test(d));
}
rep.check('kb_stats 未被注入纪律', !(byName.kb_stats.description || '').includes('调用纪律'));
// 1.8.0 真实插图：kb_figures 的渲染必须把引擎给的 md 原样带出来 —— 少这一行，图永远进不了对话。
// （kbWrap 的 KB BEGIN/END 包裹不动 md 本体，所以直接按 JSON 文本匹配即可。）
const figText = JSON.stringify(byName.kb_figures.output.render({}, {
  ok: true, doc: { id: 12, title: 'T' },
  figures: [{ page: 6, label: 'Fig 6', w: 640, h: 480, bytes: 120 * 1024,
    md: '![Fig 6 · p.6](<C:/kb/figures/12/p006-f1.png>)', caption: 'cap' }],
}));
rep.check('kb_figures 渲染出可直接粘贴的 md（原样保留）',
  /!\[Fig 6 · p\.6\]\(<C:\/kb\/figures\/12\/p006-f1\.png>\)/.test(figText), figText.slice(0, 160));
rep.check('kb_figures 渲染图注与尺寸', /↳ 图注：cap/.test(figText) && /640×480/.test(figText));
rep.check('kb_figures 渲染结尾提示（只贴 1–2 张）', /只贴与结论直接相关的 1–2 张/.test(figText));

// 渲染层
const renderSearch = byName.kb_search.output.render;
const normal = { ok: true, depth: 'quick', mode_used: 'hybrid', ms: 320, results: [{ title: 'T', score: 1.2 }] };
rep.check('正常命中不追加停损提示', !/库内无相关资料|可转达给用户/.test(JSON.stringify(renderSearch({}, normal))));
const noHit = { ok: true, depth: 'deep', mode_used: 'hybrid', reranker: 'x', ms: 2400, results: [],
  no_hit: true, verdict: '无关', max_score: 0.03, floor: 0.1, floor_weak: 0.35,
  closest: [{ title: 'Alpha paper', year: 2020, section: 'Results' }] };
const nhText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, noHit)));
rep.check('无命中渲染理由', /库内无相关资料/.test(nhText) && /地板/.test(nhText));
rep.check('无命中渲染 closest 列表', /Alpha paper/.test(nhText));
// P2：深挖档下无命中不得再喊"不要换词重试"。规则层在深挖档会跳过 stopRule 换成补库循环
// （guidance.js resultNotes: thorough && p.stopRule → continue），但渲染层两种档位都会跑，
// 曾无条件写那句话 —— 两段文字同时出现时模型收到"去补库"和"别重试"两条互相打架的指令。
const thNhText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X', __diligence: 'thorough' }, noHit)));
rep.check('深挖档无命中渲染补库循环、且不含任何"不要…重试"',
  /深挖模式/.test(thNhText) && /kb_fetch/.test(thNhText) && !/不要换词|不要反复改写同一句话重试/.test(thNhText),
  thNhText.slice(0, 200));
rep.check('默认档无命中给出可执行的措辞（不要反复改写同一句话）',
  /不要反复改写同一句话重试/.test(nhText), nhText.slice(0, 200));
// 同一类矛盾还有一处**活文案**（不是注释）：kb_scope 的 diligence_note 默认档曾写
// "一次提问最多 3 次检索，每次换实质策略；无命中就如实说明，不要换词穷举"——同句里一正一反。
const dNote = String((await byName.kb_scope.execute({ diligence: 'normal' }, { agent: { id: 'SP' } })).diligence_note || '');
rep.check('kb_scope 默认纪律文案不再出现"换词"矛盾',
  !/不要换词/.test(dNote) && /不要反复重试/.test(dNote), dNote);

// P3：来源块不得回吐绝对路径 —— 上一行已经印了"文件：<基名>"，绝对路径纯属重复，
// 还每篇来源泄露一次本机目录结构。
const withPath = { ok: true, depth: 'deep', mode_used: 'hybrid', ms: 100,
  results: [{ title: 'NoDOI paper', doi: null, file: 'x.pdf', path: 'D:/fake-lib/papers/x.pdf', score: 1.0, snippet: 's' }] };
const wpText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, withPath)));
rep.check('来源不再重复打印绝对路径', !/fake-lib/.test(wpText) && /x\.pdf/.test(wpText), wpText.slice(0, 200));

// P4：软关闭时 wrapper 只回 {ok, kb_rag_disabled, scope, note}，没有 docs/chunks/vectors。
// 以前直接落到统计行渲染成"0 文档 / 0 块 / 0 向量"——把"已关闭"谎报成"空库"。
const dsStats = JSON.stringify(byName.kb_stats.output.render({},
  { ok: true, kb_rag_disabled: true, scope: 'kb', note: 'kb-rag 当前处于关闭状态' }));
rep.check('kb_stats 软关闭渲染「已关闭」而不是 0 文档',
  /已关闭/.test(dsStats) && !/0 文档/.test(dsStats), dsStats.slice(0, 160));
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
  vectors_missing: 12, note: '向量索引缺失，降级为纯关键词；命中 5 块，返回 Top-2',
  results: [{ title: 'A', score: 1.1 }] };
const dText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X' }, degraded)));
rep.check('降级向量提示', /向量链路|纯关键词/.test(dText));
rep.check('note 透传且去掉重复尾巴', /降级为纯关键词/.test(dText) && !/命中 5 块，返回 Top-2/.test(dText));

const ingestRender = byName.kb_ingest.output.render({}, { ok: true, mode: 'ingest', ms: 10,
  totals: { added: 1, chunks: 9, vectors: 0 }, files: [], embedding_error: 'ModuleNotFoundError: scipy' });
rep.check('入库 0 向量给原因', /未建向量/.test(JSON.stringify(ingestRender)));
const statsRender = byName.kb_stats.output.render({}, { ok: true, docs: 3, chunks: 9, vectors: 9, ms: 5,
  embedding: 'BAAI/bge-small-zh-v1.5', embedding_error: null, vectors_missing: 0,
  health: { missing_vecs: 12, orphan_chunks: 0, docs_without_retrievable_chunks: 2, blind_sample: ['a.pdf'], ok: false },
  device: { requested: 'auto', torch: '2.0+cpu', cuda_available: false, embed_device: 'cpu' } });
const stText = JSON.stringify(statsRender);
rep.check('统计渲染嵌入/设备/索引不完整', /嵌入模型/.test(stText) && /计算设备/.test(stText) && /索引不完整/.test(stText));
rep.check('统计渲染整篇不可检索告警', /没有任何可检索分块/.test(stText));

// /kb 命令
rep.check('commands.register 调用 1 次', commands.length === 1, commands.length);
const kb = commands[0];
const inv = (id, raw) => ({ agent: { id }, rawInput: ' ' + raw });
const rStatus = await kb.handler(inv('S1', 'status'));
rep.check('status 返回状态卡', rStatus.kind === 'success' && /工具注册数：15/.test(rStatus.text));
const rBoth = await kb.handler(inv('S1', 'both'));
const rS1 = await kb.handler(inv('S1', 'status'));
const rS2 = await kb.handler(inv('S2', 'status'));
rep.check('会话隔离：S1=both 而 S2 仍是 kb',
  /范围 both/.test(rS1.text) && /范围 kb ·/.test(rS2.text),
  'S1=' + (rS1.text || '').split('\n')[2] + ' ｜ S2=' + (rS2.text || '').split('\n')[2]);
const rOff = await kb.handler(inv('S1', 'off'));
rep.check('软关闭文案', /软关闭/.test(rOff.text));
// P5：状态卡的"开关"必须区分四种档位。以前只判 enabled 布尔 → 四态塌成两标签，
// `off hard` 把工具全卸了仍写"关（软关闭）"。档位由 enabled + 实际注册数无损推出，不新增持久化字段。
const softStatus = (await kb.handler(inv('S1', 'status'))).text;
rep.check('软关闭：状态卡写"软关闭"且不写"硬关闭"',
  /软关闭/.test(softStatus) && !/硬关闭/.test(softStatus), softStatus.split('\n')[2]);
const offResp = await byName.kb_scope.execute({}, { agent: { id: 'S1' } });
rep.check('软关闭生效：调用返回 kb_rag_disabled', offResp && offResp.kb_rag_disabled === true);
const otherResp = await byName.kb_scope.execute({}, { agent: { id: 'S2' } });
rep.check('另一会话不受影响', otherResp && otherResp.ok === true && otherResp.kb_rag_disabled === undefined);
await kb.handler(inv('S1', 'on'));
rep.check('on 之后恢复（scope 保持 both）',
  (await byName.kb_scope.execute({}, { agent: { id: 'S1' } })).scope === 'both');

// 硬关闭 / 半关闭 / 重新注册
const rHard = await kb.handler(inv('S1', 'off hard'));
rep.check('硬关闭文案', /硬关闭/.test(rHard.text));
const hardStatus = (await kb.handler(inv('S1', 'status'))).text;
rep.check('硬关闭：状态卡写"硬关闭"而不是"软关闭"',
  /硬关闭/.test(hardStatus) && !/软关闭/.test(hardStatus), hardStatus.split('\n')[2]);
rep.check('硬关闭后工具数 0', namesNow().length === 0, namesNow().length);
await kb.handler(inv('S1', 'on'));
rep.check('on 后 15 个工具回来且无重名',
  namesNow().length === 15 && new Set(namesNow()).size === 15, namesNow().length);
const rHalf = await kb.handler(inv('S1', 'off search'));
rep.check('半关闭文案', /半关闭/.test(rHalf.text));
const halfStatus = (await kb.handler(inv('S1', 'status'))).text;
rep.check('半关闭：状态卡写"检索工具已卸载、入库/统计仍可用"（不再写反）',
  /半关闭：检索工具已卸载/.test(halfStatus) && /入库\/统计仍可用/.test(halfStatus),
  halfStatus.split('\n')[2]);
rep.check('半关闭只撤检索工具',
  !namesNow().includes('kb_search') && namesNow().includes('kb_ingest'), namesNow().join(','));
await kb.handler(inv('S1', 'on'));
rep.check('半关闭后 on 能补齐 15 个（回归过）', namesNow().length === 15, namesNow().length);

// 深挖模式
const rTh = await kb.handler(inv('S3', 'thorough'));
rep.check('thorough 文案含补库循环', /深挖模式/.test(rTh.text) && /kb_fetch/.test(rTh.text));
rep.check('kb_scope 回报 diligence', (await byName.kb_scope.execute({}, { agent: { id: 'S3' } })).diligence === 'thorough');
const thText = JSON.stringify(renderSearch({}, Object.assign({ __session: 'X', __diligence: 'thorough' }, noHit)));
rep.check('深挖档把无命中转成补库指引', /深挖模式/.test(thText) && /kb_fetch/.test(thText));
rep.check('默认档不出现深挖指引', !/深挖模式/.test(nhText));

// ── 首次准备（1.8.0）：模型下载 + 入库进度的会话层 ─────────────────────────────
// 这一层的判定全在渲染/命令侧（真下载要联网，另见 suites/s_models.py 与 README 的
// 手动验收步骤），所以在 stub ctx（没有 jobs 服务、subprocess 一 spawn 就抛）下就能验。
const renderIngestTool = byName.kb_ingest.output.render;
const setupBlocked = { ok: true, setup_required: true, started: true, job_id: 'kb-setup-0123456789abcdef',
  note: '首次使用：已在后台开始下载 BAAI/bge-small-zh-v1.5（约 95MB）。' };
const blockedText = JSON.stringify(renderIngestTool({}, setupBlocked));
rep.check('首次准备：被门挡住时渲染成"首次准备"而不是"入库完成 0 篇"',
  /首次准备/.test(blockedText) && !/入库完成/.test(blockedText), blockedText.slice(0, 120));
rep.check('首次准备：给出进度任务 id', /kb-setup-0123456789abcdef/.test(blockedText));

const deferredText = JSON.stringify(renderIngestTool({}, Object.assign({}, setupBlocked, { deferred: true, started: false })));
rep.check('首次准备：用户选"稍后"时说明本次未入库', /没有入库/.test(deferredText), deferredText.slice(0, 120));

const bgText = JSON.stringify(renderIngestTool({}, { ok: true, background: true, job_id: 'abcdef123456',
  pending_files: 12, progress_job: 'kb-ingest-0123456789abcdef' }));
rep.check('后台入库：指向会话头部任务面板', /实时进度/.test(bgText) && /后台任务/.test(bgText), bgText.slice(0, 160));

// 检索侧：缺模型时"降级 + 下载中"的提示必须跟到结果里（withNotes 的统一出口）
const degradedSetup = { ok: true, __session: 'X', depth: 'quick', mode_used: 'keyword', ms: 90,
  results: [{ title: 'T', score: 0.4 }],
  __setup: ['**首次准备** · BAAI/bge-small-zh-v1.5（约 95MB）未下载 → 本次按纯关键词检索返回（不阻塞）。'],
  __setupJob: 'kb-setup-0123456789abcdef' };
const degradedText = JSON.stringify(renderSearch({}, degradedSetup));
rep.check('检索降级：结果里带首次准备说明', /首次准备/.test(degradedText) && /纯关键词/.test(degradedText));
rep.check('检索降级：结果里给出进度任务 id', /kb-setup-0123456789abcdef/.test(degradedText));

// kb_stats：体检结论（还缺什么/多大/是否在下载）
const statsSetup = Object.assign({}, {
  ok: true, docs: 0, chunks: 0, vectors: 0,
  models_setup: { ready: false, first_run: true, missing_bytes: 95 * 1024 * 1024, downloading: [],
    roles: { embed: { label: '嵌入模型', name: 'BAAI/bge-small-zh-v1.5', ready: false, bytes_hint: 95 * 1024 * 1024 },
             rerank: { label: '精排模型', name: 'BAAI/bge-reranker-base', ready: true, bytes_hint: 1100 * 1024 * 1024 } } },
});
const statsText = JSON.stringify(byName.kb_stats.output.render({}, statsSetup));
rep.check('kb_stats：首次准备一节写出缺哪个模型与体积',
  /首次准备/.test(statsText) && /95MB/.test(statsText), statsText.slice(0, 160));

// /kb setup：没有 jobs 服务时必须如实说明"后台通道不可用"，而不是假装开始了
const rSetup = await kb.handler(inv('S9', 'setup embed'));
rep.check('/kb setup 在无 jobs 时如实降级', /后台任务通道不可用/.test(rSetup.text), rSetup.text.slice(0, 120));
const rSetupStatus = await kb.handler(inv('S9', 'status'));
rep.check('/kb status 提示 /kb setup 入口', /\/kb setup/.test(rSetupStatus.text), rSetupStatus.text.slice(0, 200));

// 提示层：首次准备期间把"立刻重试"换成"等后台任务"（规则在 guidance.js 的 setup-wait）
const g = await import(pathToFileURL(join(dir, 'lib', 'guidance.js')).href);
const notes = g.resultNotes('kb_ingest', { ok: true, setup_required: true, job_id: 'kb-setup-0123456789abcdef' },
  g.makeThrottle(() => undefined, () => undefined), { diligence: 'normal' });
rep.check('提示层：首次准备触发 setup-wait', notes.fired.includes('setup-wait'), JSON.stringify(notes.fired));
rep.check('提示层：setup-wait 要求先 job_output 等待而不是立刻重试',
  notes.lines.some((l) => /job_output/.test(l) && /不要立刻重试/.test(l)), notes.lines.join(' / '));

// 进度条组件：客户端半边必须有确定/不确定两种形态（npm 半边由 s_client_half 覆盖）
const clientSrc = rep.readText('npm-package/lib/client.js');
rep.check('客户端：进度条组件存在且两种形态都在',
  /function Bar\(props\)/.test(clientSrc) && /kbRagBar/.test(clientSrc), clientSrc.length);
rep.check('客户端：首次准备卡片指向会话头部任务面板', /后台任务/.test(clientSrc));

// ── 随包技能：新用户首轮自动可见并触发 skill ──────────────────────────────────
// 场景回归：用户装完插件第一次用（未提 skill）时，模型根本看不到技能——因为 DSH「添加插件」
// 只装 npm 包，不运行 install.ps1 的技能复制步骤；而只靠 session 规则时它又从未被宿主调用。
// 这组用带 skills/systemPrompt 服务的 ctx 重跑一次 apply，验证：
//   · 包内技能直接注册成 bundled provider（不依赖 <DSH_HOME>/skills 有副本）；
//   · 第一次模型调用前的 system prompt 就带“先调用 skill(00-index)”的强规则；
//   · provider 的 list/get 形状符合 DSH，正文去掉 frontmatter。
const skillProviders = [];
const promptSections = [];
const skillPkg = JSON.parse(rep.readText('npm-package/package.json'));
rep.check('首轮技能：bundled-skills.js 在 npm files[] 中（否则装完 import 就会失败）',
  (skillPkg.files || []).includes('lib/bundled-skills.js'), skillPkg.files);
const skillCtx = makeCtx({
  skills: {
    registerProvider(create) {
      const provider = create({ signal: new AbortController().signal, invalidate() {} });
      skillProviders.push(provider);
      return () => {};
    },
  },
  systemPrompt: {
    section(def) { promptSections.push(def); return () => {}; },
  },
});
mod.apply(skillCtx.ctx);
rep.check('首轮技能：插件装载即注册 bundled skill provider', skillProviders.length === 1, skillProviders.length);
rep.check('首轮技能：同时注册系统提示节（不是等工具结果才出现）',
  promptSections.length === 1 && promptSections[0].name === 'plugin:kb-rag:skills',
  JSON.stringify(promptSections.map((s) => s.name)));
if (promptSections.length === 1) {
  const rawText = promptSections[0].text;
  const text = String(typeof rawText === 'function' ? rawText({ scope: undefined }) : (rawText || ''));
  rep.check('首轮技能：提示节写明未提 skill 也必须先调 skill(00-index)',
    /skill/.test(text) && /00-index/.test(text) && /即使使用者没有提到 skill/.test(text)
      && /必须先调用/.test(text), text.slice(0, 220));
  rep.check('首轮技能：提示节把范围限定在 kb-rag 相关任务', /涉及本地文献库或论文流程/.test(text), text.slice(0, 220));
}
if (skillProviders.length === 1) {
  const provider = skillProviders[0];
  const list = await provider.list();
  const bySkill = Object.fromEntries(list.map((s) => [s.name, s]));
  rep.check('首轮技能：包内 15 个 skill 全部列出（含 00-index）',
    list.length === 15 && !!bySkill['00-index'] && !!bySkill['kb-answer-quality'] && !!bySkill['kb-paper'],
    list.length);
  rep.check('首轮技能：provider 符合 DSH 约定（bundled / rank 600 / 模型可调用）',
    list.length > 0 && list.every((s) => s.provider === 'kb-rag-bundled' && s.source === 'bundled'
      && s.rank === 600 && s.invocation && s.invocation.modelInvocable === true
      && s.invocation.userInvocable === true),
    list.slice(0, 2).map((s) => JSON.stringify({ name: s.name, provider: s.provider, rank: s.rank })).join(' '));
  rep.check('首轮技能：目录型 kb-paper 的 resourceBase 指向自身目录',
    !!bySkill['kb-paper'] && /[\\/]kb-paper$/.test(bySkill['kb-paper'].resourceBase.path),
    bySkill['kb-paper'] && bySkill['kb-paper'].resourceBase.path);
  if (bySkill['kb-paper']) {
    const def = await provider.get(bySkill['kb-paper']);
    rep.check('首轮技能：get() 返回正文且剥掉 frontmatter / 折叠 description 已展开',
      !!def && /^# kb-paper/.test(def.content) && !def.content.startsWith('---')
        && /论文写作/.test(def.description),
      def && def.content.slice(0, 40));
  }
  if (bySkill['00-index']) {
    const def = await provider.get(bySkill['00-index']);
    rep.check('首轮技能：00-index 可读取、正文含路由表', !!def && /技能索引/.test(def.content),
      def && def.content.slice(0, 60));
  }
}

rep.finish();
