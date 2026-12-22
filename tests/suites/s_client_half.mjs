// 客户端半边：npm 包（页面 bundle 协议）与动态插件（函数体 + React 闭包符号）跑**同一组断言**。
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { loadClientBundle, makeReporter, ReactStub, REPO, preparePkg } from './_nodehelper.mjs';

const rep = makeReporter();
preparePkg(process.cwd());

// ── 两种加载方式 ─────────────────────────────────────────────────────────────
const handoff = loadClientBundle(join(REPO, 'npm-package', 'lib', 'client.js'));
rep.check('bundle 通过 __ModuleLoader__.load 注册工厂', !!handoff && typeof handoff.factory === 'function');
rep.check('id 等于包名 dsh-kb-rag', handoff && handoff.id === 'dsh-kb-rag', handoff && handoff.id);
const npmHalf = handoff.factory((id) => {
  if (id === 'react') return ReactStub;
  throw new Error('unexpected require: ' + id);
});

// 动态半边：沙箱用 new Function('React', …, clientCode) 求值，这里照做
const dynHalf = new Function('React', readFileSync(join(REPO, 'plugin', 'client.js'), 'utf8'))(ReactStub);
rep.check('动态半边返回插件对象（name/inject/apply）',
  !!dynHalf && dynHalf.name === 'kb-rag-sources' && typeof dynHalf.apply === 'function');

// ── 同一组断言跑两半 ─────────────────────────────────────────────────────────
function battery(label, mod) {
  rep.check(label + '：导出 apply 与 inject', typeof mod.apply === 'function' && Array.isArray(mod.inject),
    JSON.stringify(mod.inject));
  rep.check(label + '：inject 声明 slots', Array.isArray(mod.inject) && mod.inject.includes('slots'));

  const registered = [];
  let slotsAsked = 0;
  const slots = {
    inject(target, cb) { rep.check(label + '：slots.inject(' + target + ')', typeof cb === 'function'); cb(); },
    register(spec, comp) { registered.push({ spec, comp }); },
  };
  mod.apply({ get(n) { if (n === 'slots') { slotsAsked += 1; return slots; } return undefined; } });
  rep.check(label + '：ctx.get("slots") 被调用', slotsAsked === 1);

  const toolviews = registered.filter((r) => r.spec.name === 'tool.call.toolview');
  const headers = registered.filter((r) => r.spec.name === 'conversation.session.header.actions');
  const tvKeys = toolviews.map((r) => r.spec.key);
  rep.check(label + '：注册 4 个工具卡片（rag / search / ingest / zotero）',
    toolviews.length === 4 && ['kb_rag', 'kb_search', 'kb_ingest', 'kb_zotero'].every((k) => tvKeys.includes(k)),
    tvKeys.join(','));
  // 会话栏只注册 kb 状态胶囊；聊天引用块样式与开关由独立客户端插件负责，kb-rag 不再注册「字」按钮。
  rep.check(label + '：会话栏只注册 kb-rag-chip，不注册字体开关 kb-rag-font',
    headers.length === 1 && headers[0].spec.id === 'kb-rag-chip');

  const card = toolviews.find((r) => r.spec.key === 'kb_search').comp;
  const structured = JSON.stringify(card({ block: { type: 'tool-result', isError: false, meta: {
    verdict: '相关', no_hit: false, max_score: 0.98, sources: [
      { idx: 1, title: 'Alpha paper', doi: '10.5555/12345678', authors: 'Author A; Author B', year: 2021, section: 'Results' },
      { idx: 2, title: 'Beta paper', doi: null, year: 2019, section: 'Methods' }] } } }));
  rep.check(label + '：结构化 meta 渲染标题与 DOI 链接',
    /Alpha paper/.test(structured) && /doi\.org\/10\.5555\/12345678/.test(structured));
  rep.check(label + '：无 DOI 的来源回退成纯文本',
    /Beta paper/.test(structured) && !/doi\.org\/null/.test(structured));
  rep.check(label + '：结构化路径渲染作者/年份/章节', /Author A/.test(structured) && /§Results/.test(structured));

  const fallback = JSON.stringify(card({ block: { type: 'tool-result', isError: false, content: [
    { type: 'text', text: '**知识库来源 Top-2**\n\n1. [Gamma paper](https://doi.org/10.5555/aaa)\n' }] } }));
  rep.check(label + '：无 meta 时退回解析 markdown 链接（宿主格式是 "1. [标题](链接)"）', /Gamma paper/.test(fallback),
    fallback.slice(0, 120));

  const noHit = JSON.stringify(card({ block: { type: 'tool-result', isError: false, meta: {
    verdict: '无关', no_hit: true, max_score: 0.03, sources: [], closest: [{ title: 'Nearest one', year: 2020 }] } } }));
  rep.check(label + '：无命中给出理由与最接近的一篇', /库内无相关资料/.test(noHit) && /Nearest one/.test(noHit));

  const weak = JSON.stringify(card({ block: { type: 'tool-result', isError: false, meta: {
    verdict: '弱相关', no_hit: false, max_score: 0.4, sources: [{ idx: 1, title: 'Weak one', doi: null }] } } }));
  rep.check(label + '：弱相关给出升级 depth 的提示', /相关性偏弱/.test(weak));

  rep.check(label + '：运行中显示检索中 + query',
    /检索中/.test(JSON.stringify(card({ block: { type: 'tool-call', arguments: JSON.stringify({ query: 'graphene' }) } }))));
  rep.check(label + '：出错显示失败文案', /失败/.test(JSON.stringify(card({ block: { type: 'tool-result', isError: true } }))));
  rep.check(label + '：空 props / 未知块类型不崩',
    card({}) !== null && card({}) !== undefined && card({ block: { type: 'reasoning' } }) !== undefined);

  const chip = JSON.stringify(headers[0].comp({}));
  rep.check(label + '：指示条 title 列出 /kb 命令', /\/kb thorough/.test(chip));

  // ── 实时进度（1.8.1）──────────────────────────────────────────────────────
  // 宿主为每次入库起一个会话层任务，客户端通过 slots 的 hooks 拿到 ctx.jobs 的 store，
  // 从宿主那行文本（`▰▰▱ 37% · 45/120 篇 · 3.4 篇/分 · 剩 22m · 论文A.pdf`）解析数字，
  // 画**确定**进度条。这条通道断了的话卡片会退回“已等待 Ns”，用户就看不出走到哪了。
  const ingestEntry = toolviews.find((r) => r.spec.key === 'kb_ingest');
  const ingestComp = ingestEntry.comp;
  rep.check(label + '：kb_ingest / kb_zotero 注册了 inject（会话层任务源）',
    typeof ingestEntry.spec.inject === 'function'
    && typeof toolviews.find((r) => r.spec.key === 'kb_zotero').spec.inject === 'function');
  const liveRows = [{
    id: 'kb-ingest-live', kind: 'kb-ingest', status: 'running', label: '入库 · papers',
    startedAt: Date.now() - 61000,
    progress: '▰▰▰▱▱▱▱▱ 37% · 45/120 篇 · 3.4 篇/分 · 剩 22m · 论文A.pdf',
  }];
  const liveHtml = JSON.stringify(ingestComp({
    sessionId: 's1',
    block: { phase: 'start', argsRaw: JSON.stringify({ paths: ['C:/x/papers'] }) },
    useJobs: (sel) => sel({ rows: { s1: liveRows }, observed: {} }),
  }));
  rep.check(label + '：入库进行中显示实时百分比（确定进度条）', /37%/.test(liveHtml), liveHtml.slice(0, 160));
  rep.check(label + '：入库进行中显示已处理/总数', /45\/120/.test(liveHtml));
  rep.check(label + '：入库进行中显示当前文件', /论文A\.pdf/.test(liveHtml));
  rep.check(label + '：入库进行中显示速率与 ETA', /3\.4 篇\/分/.test(liveHtml) && /剩 22m/.test(liveHtml));
  const settledHtml = JSON.stringify(ingestComp({
    sessionId: 's1',
    block: { phase: 'result', isError: false, meta: {
      background: true, job_id: 'engine123456', progress_job: 'kb-ingest-live', pending_files: 120 } },
    useJobs: (sel) => sel({ rows: { s1: [Object.assign({}, liveRows[0], {
      status: 'completed', progress: '✓ ▰▰▰▰▰▰▰▰ 完成 · 新增 5 / 更新 0 / 跳过 0 / 失败 0',
      detail: '新增 5 / 更新 0 / 跳过 0 / 失败 0 · 用时 3m10s', finishedAt: Date.now() })] } }),
  }));
  rep.check(label + '：任务结束时卡片显示终态统计（按 progress_job 对号）',
    /新增 5/.test(settledHtml) && /用时 3m10s/.test(settledHtml), settledHtml.slice(0, 200));
  // C3（engine-audit 复核）：failed 的任务以前画 100% 满格条、全文没有“失败”二字 ——
  // 满格 + 蓝条是"成功"的视觉语言，用户会把失败当跑完。终态必须按 status 分档。
  const failedHtml = JSON.stringify(ingestComp({
    sessionId: 's1',
    block: { phase: 'result', isError: false, meta: {
      background: true, job_id: 'engine123456', progress_job: 'kb-ingest-live', pending_files: 120 } },
    useJobs: (sel) => sel({ rows: { s1: [Object.assign({}, liveRows[0], {
      status: 'failed', progress: '✗ 失败 · 磁盘写满',
      detail: '磁盘写满（ENOSPC）· 网络中断可重试 /kb setup', finishedAt: Date.now() })] } }),
  }));
  rep.check(label + '：任务失败时卡片写明「失败」', /失败/.test(failedHtml), failedHtml.slice(0, 200));
  rep.check(label + '：任务失败时不画 100% 满格条',
    !/"width":"100%"/.test(failedHtml) && /"width":"0%"/.test(failedHtml), failedHtml.slice(0, 240));
  rep.check(label + '：任务失败时给出原因行（有 detail 就写一行）', /磁盘写满（ENOSPC）/.test(failedHtml),
    failedHtml.slice(0, 240));
  rep.check(label + '：任务失败时不再把失败消息当成「当前：<文件>」', !/当前：/.test(failedHtml),
    failedHtml.slice(0, 240));
  // C4（engine-audit 复核，test-runner 补）：上面几条把阶段写在 `block.phase` 里，但 phaseOf()
  // 只认 props.phase / block.kind / block.type —— 宿主的真实结果块是 `type: 'tool-result'`。
  // 少了 type 就落回 "start" 分支：断言虽然照样成立（JobProgressCard 从会话层任务行取数），
  // 但真正要在线上跑的 result 分支（title「已转入后台 · job_id …」）一条都没覆盖。
  // 这里补同一组终态断言，块形态换成宿主的真实写法。
  const jobRow = (patch) => [Object.assign({}, liveRows[0], { finishedAt: Date.now() }, patch)];
  const resultCompleted = JSON.stringify(ingestComp({
    sessionId: 's1',
    block: { type: 'tool-result', isError: false, meta: {
      background: true, job_id: 'engine123456', progress_job: 'kb-ingest-live', pending_files: 120 } },
    useJobs: (sel) => sel({ rows: { s1: jobRow({
      status: 'completed', progress: '✓ ▰▰▰▰▰▰▰▰ 完成 · 新增 5 / 更新 0 / 跳过 0 / 失败 0',
      detail: '新增 5 / 更新 0 / 跳过 0 / 失败 0 · 用时 3m10s' }) }, observed: {} }),
  }));
  rep.check(label + '：结果阶段（type=tool-result）走「已转入后台」分支，不再说「入库中」',
    /已转入后台/.test(resultCompleted) && !/入库中/.test(resultCompleted), resultCompleted.slice(0, 200));
  rep.check(label + '：结果阶段的终态统计仍按 progress_job 对号',
    /新增 5/.test(resultCompleted) && /用时 3m10s/.test(resultCompleted), resultCompleted.slice(0, 240));
  const resultFailed = JSON.stringify(ingestComp({
    sessionId: 's1',
    block: { type: 'tool-result', isError: false, meta: {
      background: true, job_id: 'engine123456', progress_job: 'kb-ingest-live', pending_files: 120 } },
    useJobs: (sel) => sel({ rows: { s1: jobRow({
      status: 'failed', progress: '✗ 失败 · 磁盘写满',
      detail: '磁盘写满（ENOSPC）· 网络中断可重试 /kb setup' }) }, observed: {} }),
  }));
  rep.check(label + '：结果阶段任务失败时写明「失败」且不画 100% 满格条',
    /失败/.test(resultFailed) && !/"width":"100%"/.test(resultFailed) && /"width":"0%"/.test(resultFailed),
    resultFailed.slice(0, 240));
  rep.check(label + '：结果阶段失败时给出原因行（detail 首行）',
    /失败：磁盘写满（ENOSPC）/.test(resultFailed), resultFailed.slice(0, 240));
  const fallbackHtml = JSON.stringify(ingestComp({ sessionId: 's1', block: { phase: 'start', argsRaw: '{"paths":["C:/x/papers"]}' } }));
  rep.check(label + '：没有会话层任务时退回计时器（不伪造成有个百分比）',
    /入库中/.test(fallbackHtml) && !/37%/.test(fallbackHtml) && !/45\/120/.test(fallbackHtml), fallbackHtml.slice(0, 160));
}

const pkgVersion = JSON.parse(readFileSync(join(REPO, 'npm-package', 'package.json'), 'utf8')).version;
const pluginVersion = JSON.parse(readFileSync(join(REPO, 'plugin', 'kbrag.plugin.json'), 'utf8')).version;
const sameVersion = pkgVersion === pluginVersion;

battery('npm', npmHalf);
if (sameVersion) {
  battery('动态', dynHalf);
}

// ── DSH 0.3 兼容：主题 token 与 Markdown 类名在 0.3 已改名 ─────────────────
const npmClientSource = readFileSync(join(REPO, 'npm-package', 'lib', 'client.js'), 'utf8');
rep.check('npm 客户端不再使用 0.2 的 --ds-color-* token',
  !/--ds-color-/.test(npmClientSource) && /--dsw-alias-brand-primary/.test(npmClientSource));
rep.check('内置固定蓝卡片的 Markdown 选择器用 [class*="markdown"] 兼容各版本根类名',
  /\[class\*="markdown"\]/.test(npmClientSource) && !/_markdown_/.test(npmClientSource));
const npmPackage = JSON.parse(readFileSync(join(REPO, 'npm-package', 'package.json'), 'utf8'));
rep.check('客户端入口声明 immediately=true（样式在页面启动时加载，不等 kb 工具首次出现）',
  npmPackage?.dsh?.client?.immediately === true);
rep.check('检索/入库卡片用固定蓝底与蓝色左条（不再跟随宿主 bg-layer-1 变成黑色）',
  /blueCardBg = "rgba\(74,140,247,\.06\)"/.test(npmClientSource)
  && /borderLeft: "4px solid #4a8cf7"/.test(npmClientSource)
  && !/background: "var\(--dsw-alias-bg-layer-1/.test(npmClientSource));

// 两半的实现要一致（同一份渲染逻辑，只有模块形态/引号风格不同）——
// plugin/ 冻结时（1.6.8 只更新 npm 主路径）跳过这部分，npm 侧断言的覆盖不变。
if (sameVersion) {
const npmSrc = readFileSync(join(REPO, 'npm-package', 'lib', 'client.js'), 'utf8');
const dynSrc = readFileSync(join(REPO, 'plugin', 'client.js'), 'utf8');
for (const frag of [
  '([^\\]]{2,240})',
  '库内无相关资料',
  '相关性偏弱：建议升级 depth=deep 再查一次',
  '库内最接近：',
  'conversation.session.header.actions',
  'kb-rag-chip',
  'tool.call.toolview',
]) {
  rep.check('两半都含同一实现片段：' + frag.slice(0, 40), npmSrc.includes(frag) && dynSrc.includes(frag));
}
rep.check('两半都声明 inject slots', /inject\s*=\s*\["slots"\]/.test(npmSrc) && /inject: \['slots'\]/.test(dynSrc));

// 用户可见文案逐条对齐：抽出两半的中文字符串字面量做集合比较（注释里的中文不算）
function cjkLiterals(src) {
  const out = new Set();
  const re = /(['"])((?:[^'"\\\n]|\\.)*?)\1/g;
  let m = null;
  while ((m = re.exec(src)) !== null) {
    const text = m[2];
    if (/[\u4e00-\u9fff]/.test(text)) out.add(text);
  }
  return out;
}
const npmMsgs = cjkLiterals(npmSrc);
const dynMsgs = cjkLiterals(dynSrc);
const missing = [...npmMsgs].filter((t) => !dynMsgs.has(t));
const extra = [...dynMsgs].filter((t) => !npmMsgs.has(t));
rep.check('npm 的每条中文文案都在动态半边里（' + npmMsgs.size + ' 条）', missing.length === 0,
  missing.length > 0 ? '缺：' + missing.slice(0, 3).join(' / ') : '');
rep.check('动态半边只多出「服务不可用」类兜底文案', extra.length === 0
  || extra.every((t) => /不可用|未注册/.test(t)), extra.join(' / '));
} else {
  rep.check('动态半边冻结在 ' + pluginVersion + '（npm ' + pkgVersion + '）：跳过一致性对比', true,
    '见 docs/BACKLOG.md §0 第 4 条；npm 侧卡片仍由上面的断言覆盖');
}

rep.finish();
