// 入库实时进度（1.8.1）：宿主为每次 kb_ingest / kb_zotero 起一个**会话层任务**（ctx.jobs），
// 把 live_progress_path 交给引擎，再按 500 ms 读回逐篇进度：
//   job.updateProgress(line)          → 会话头部那行 + 客户端卡片里的进度条（同一份数据）
//   job.append(text, {channel:'log'}) → 展开面板的逐篇明细（对模型不可见）
// 本套件用**假引擎 + 假 jobs + 假 fs**，不拉模型、不碰真实库，验证三件事：
//   ① 同步入库（引擎直接返回 totals）也起进度任务，且进度行真的带「已处理/总数」；
//   ② 异步入库（引擎返回 job 句柄）把 progress_job 交给卡片，并在结果文件出现后收尾；
//   ③ 可选服务缺失（没 jobs / 没 fs）时入库照常，不抛错、不假装有进度。
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { makeCtx, makeReporter, preparePkg, hostHarness, loadHostPlugin, REPO } from './_nodehelper.mjs';

const rep = makeReporter();

// 动态半边（plugin/host.js）已于 2026-12-06 退役：本套件针对的是那个已退役的实现，
// 现代码统一在 npm-package/lib/index.js（由 s_static / 其它套件覆盖）。退役期直接跳过。
if (readFileSync(join(REPO, 'plugin', 'host.js'), 'utf8').includes('动态半边已退役')) {
  rep.skip('动态半边已退役（2026-12-06）：整份动态半边套件跳过，实现统一在 npm-package/lib/index.js');
  process.exit(0);
}

const sandbox = process.cwd();

// ── 假引擎（守护进程协议：stdin 一行一请求，stdout 一行一响应）──────────────────
function makeSubprocess(handlers) {
  const requests = [];
  let buf = '';
  function spawn(spec) {
    const argv = Array.isArray(spec.argv) ? spec.argv : [];
    const isDaemon = argv.includes('serve');
    const handle = {
      stdin: {
        write(line) {
          let req = null;
          try { req = JSON.parse(String(line)); } catch (e) { return; }
          requests.push(req);
          const respond = (response) => {
            buf += JSON.stringify({ id: req.id, ok: true, response }) + '\n';
          };
          const fn = handlers[req.command];
          setTimeout(() => {
            if (typeof fn === 'function') fn(req, respond, requests);
            else respond({ ok: false, error: 'no handler for ' + String(req.command) });
          }, 0);
        },
      },
      collected: {
        stdout: { readFrom(from) { const text = buf.slice(from); return { text: text, nextOffset: buf.length, lossy: false }; } },
        stderr: { readFrom() { return { text: '', nextOffset: 0, lossy: false }; } },
      },
      done: isDaemon ? new Promise(function () { /* 守护进程常驻 */ }) : Promise.resolve({ exitCode: 0, signal: null }),
      wait: async function () {},
      terminate() {},
    };
    return handle;
  }
  return { service: { resolveExecutable: async () => 'python', spawn: spawn }, requests: requests };
}

// ── 假 jobs：记录 updateProgress / append，并把 producer 的 done 暴露给测试 ──────
function makeJobs() {
  const records = [];
  const service = {
    start(spec) {
      const id = 'kb-job-' + (records.length + 1);
      const rec = { id: id, spec: spec, progress: [], logs: [], status: 'running' };
      const handle = {
        id: id,
        updateProgress(line) { rec.progress.push(String(line)); },
        append(text, options) { rec.logs.push({ text: String(text), channel: options && options.channel }); },
      };
      const hooks = spec.run(handle);
      rec.done = hooks.done;
      rec.cancel = hooks.cancel;
      records.push(rec);
      return id;
    },
    list() { return []; },
  };
  return { service: service, records: records };
}

// ── 假 fs（动态半边读进度文件走 fs 服务）────────────────────────────────────────
// removes 记录被删除的路径：C2 要求任务进终态后删掉本轮 live-*.progress.json（否则永久累积）。
// dsh-fs 服务约定里没有删除原语，所以这条由后端**可选**提供 —— 测试就按"有 remove 就会被调用"来验。
function makeFs() {
  const removes = [];
  return {
    removes,
    async resolve(p) {
      if (!existsSync(String(p))) throw new Error('FS_NOT_FOUND: ' + String(p));
      return String(p);
    },
    async readText(target) { return readFileSync(String(target), 'utf8'); },
    async remove(target) {
      removes.push(String(target));
      try { rmSync(String(target), { force: true }); } catch (e) { /* ignore */ }
    },
  };
}

function writeProgress(path, body) {
  if (typeof path !== 'string' || path.length === 0) return;
  mkdirSync(join(path, '..'), { recursive: true });
  writeFileSync(path, JSON.stringify(body), 'utf8');
}

function makeExec(sessionId) {
  return { agent: { id: sessionId }, callId: 'call-1', rootCallId: 'call-1', signal: new AbortController().signal };
}

function makeIngestDir() {
  const dir = mkdtempSync(join(tmpdir(), 'kbprog-in-'));
  writeFileSync(join(dir, 'a.txt'), 'alpha text for ingest progress test', 'utf8');
  writeFileSync(join(dir, 'b.txt'), 'beta text for ingest progress test', 'utf8');
  return dir;
}

function newKbRoot() {
  return mkdtempSync(join(tmpdir(), 'kbprog-kb-'));
}

/** 等到条件成立（假引擎的响应是异步的，轮询间隔在测试里被压到 5 ms）。 */
async function waitFor(cond, timeoutMs) {
  const until = Date.now() + (timeoutMs || 5000);
  while (Date.now() < until) {
    if (cond()) return true;
    await new Promise((r) => setTimeout(r, 20));
  }
  return cond();
}

const syncIngestHandler = (req, respond) => {
  writeProgress(req.payload.live_progress_path, { status: 'running', processed: 1, total: 2, current: 'a.txt', errors: 0, chunks: 4 });
  setTimeout(() => {
    writeProgress(req.payload.live_progress_path, { status: 'done', processed: 2, total: 2, current: 'b.txt', errors: 0, chunks: 8 });
    respond({
      ok: true, files: [], files_total: 2, mode: 'ingest', kb_root: req.payload.kb_root, ms: 900,
      totals: { added: 2, updated: 0, skipped: 0, errors: 0, duplicates: 0, chunks: 8, vectors: 8 },
    });
  }, 150);
};

// ── ① npm 半边：同步入库也起进度任务 ────────────────────────────────────────────
const { dir: pkgDir, toolsMode } = preparePkg(sandbox);
const npmMod = await import(pathToFileURL(join(pkgDir, 'lib', 'index.js')).href);
{
  const jobs = makeJobs();
  const sub = makeSubprocess({
    models: (req, respond) => respond({ ok: true, roles: { embed: { ready: true, name: 'stub-embed' }, rerank: { ready: true } }, docs: 0 }),
    ingest: syncIngestHandler,
  });
  const c = makeCtx({ subprocess: sub.service, jobs: jobs.service, fs: makeFs() });
  npmMod.apply(c.ctx);
  const ingest = c.registered.find((t) => t.name === 'kb_ingest');
  const kbRoot = newKbRoot();
  const resp = await ingest.execute({ paths: [makeIngestDir()], kb_root: kbRoot }, makeExec('S1'));

  rep.check('npm：入库结果照常返回 totals', resp && resp.ok === true && resp.totals && resp.totals.added === 2,
    JSON.stringify(resp && resp.totals));
  const ingestReq = sub.requests.find((r) => r.command === 'ingest');
  rep.check('npm：入库请求带上 live_progress_path（引擎据此写实时进度）',
    !!ingestReq && typeof ingestReq.payload.live_progress_path === 'string'
      && ingestReq.payload.live_progress_path.indexOf('.kb-jobs') > 0,
    ingestReq && ingestReq.payload.live_progress_path);
  rep.check('npm：起了一个会话层任务（kind=kb-ingest）',
    jobs.records.length === 1 && jobs.records[0].spec.kind === 'kb-ingest',
    jobs.records.map((r) => r.spec.kind).join(','));
  rep.check('npm：任务带上 toolCall（卡片能按调用对号）',
    jobs.records[0].spec.toolCall && jobs.records[0].spec.toolCall.callId === 'call-1',
    JSON.stringify(jobs.records[0].spec.toolCall));
  rep.check('npm：任务归属当前会话（owner=exec.agent.id）', jobs.records[0].spec.owner === 'S1', String(jobs.records[0].spec.owner));
  const progress = jobs.records[0].progress;
  rep.check('npm：进度行带「已处理/总数 篇」', progress.some((l) => /1\/2 篇/.test(l)),
    progress.slice(0, 3).join(' | '));
  rep.check('npm：进度行带百分比', progress.some((l) => /\d+%/.test(l)), progress.slice(-2).join(' | '));
  rep.check('npm：明细走 log 通道（expand 面板看，模型不可见）',
    jobs.records[0].logs.some((l) => l.channel === 'log' && /a\.txt/.test(l.text)),
    jobs.records[0].logs.map((l) => l.channel).join(','));
  const outcome = await Promise.race([jobs.records[0].done, waitFor(() => false, 3000).then(() => null)]);
  rep.check('npm：任务收尾为 completed，且 detail 带统计', !!outcome && outcome.status === 'completed'
    && /新增 2/.test(String(outcome.detail)), JSON.stringify(outcome && outcome.detail));
  rep.check('npm：完成时进度行是 ✓ 100%（不是停在 99%）', progress.some((l) => /✓/.test(l)),
    progress.slice(-1).join(''));
  // C2（engine-audit 复核）：终态后删掉本轮 live 进度文件，否则每次入库留一个、永久累积。
  rep.check('npm：终态后删掉本轮 live 进度文件（node fs.unlink）',
    !!ingestReq && !existsSync(ingestReq.payload.live_progress_path),
    ingestReq && ingestReq.payload.live_progress_path);
  rmSync(kbRoot, { recursive: true, force: true });
}

// ── ② npm 半边：异步入库 → progress_job + 结果文件收尾 ─────────────────────────
{
  const jobs = makeJobs();
  let engineJobId = 'abcdef123456';
  const sub = makeSubprocess({
    models: (req, respond) => respond({ ok: true, roles: { embed: { ready: true } }, docs: 0 }),
    ingest: (req, respond) => {
      writeProgress(req.payload.live_progress_path, { status: 'running', processed: 3, total: 40, current: 'c.pdf' });
      respond({
        ok: true, background: true, job_id: engineJobId, status: 'running', pending_files: 40,
        note: '后台任务已启动（job_id=' + engineJobId + '）',
      });
    },
  });
  const c = makeCtx({ subprocess: sub.service, jobs: jobs.service, fs: makeFs() });
  npmMod.apply(c.ctx);
  const ingest = c.registered.find((t) => t.name === 'kb_ingest');
  const kbRoot = newKbRoot();
  const resp = await ingest.execute({ paths: [makeIngestDir()], kb_root: kbRoot }, makeExec('S2'));
  rep.check('npm 后台：结果里带 progress_job（卡片据此精确对上任务）',
    resp && typeof resp.progress_job === 'string' && resp.progress_job === 'kb-job-1', JSON.stringify(resp && resp.progress_job));
  rep.check('npm 后台：任务仍在跑（引擎结果文件还没出现）',
    jobs.records[0].progress.some((l) => /3\/40 篇/.test(l)), jobs.records[0].progress.join(' | '));
  // 引擎写完结果文件 → 进度桥应当收尾
  mkdirSync(join(kbRoot, '.kb-jobs'), { recursive: true });
  writeFileSync(join(kbRoot, '.kb-jobs', engineJobId + '.result.json'), JSON.stringify({
    status: 'done', job_id: engineJobId,
    result: { ok: true, totals: { added: 40, updated: 0, skipped: 1, errors: 0, chunks: 400, vectors: 400 } },
  }), 'utf8');
  const outcome = await Promise.race([jobs.records[0].done, waitFor(() => false, 4000).then(() => null)]);
  rep.check('npm 后台：结果文件出现后任务收尾（completed + 统计）', !!outcome && outcome.status === 'completed'
    && /新增 40/.test(String(outcome.detail)), JSON.stringify(outcome && outcome.detail));
  const bgReq = sub.requests.find((r) => r.command === 'ingest');
  rep.check('npm 后台：终态后同样删掉 live 进度文件',
    !!bgReq && !existsSync(bgReq.payload.live_progress_path), bgReq && bgReq.payload.live_progress_path);
  rmSync(kbRoot, { recursive: true, force: true });
}

// ── ③ 动态半边：同一套行为（fs 服务读进度文件）─────────────────────────────────
{
  const harness = await hostHarness();
  const plugin = await loadHostPlugin(harness);
  const jobs = makeJobs();
  const sub = makeSubprocess({
    models: (req, respond) => respond({ ok: true, roles: { embed: { ready: true } }, docs: 0 }),
    ingest: syncIngestHandler,
  });
  const dynFs = makeFs();
  const c = makeCtx({ subprocess: sub.service, jobs: jobs.service, fs: dynFs });
  plugin.apply(c.ctx);
  const ingest = c.registered.find((t) => t.name === 'kb_ingest');
  const kbRoot = newKbRoot();
  const resp = await ingest.execute({ paths: [makeIngestDir()], kb_root: kbRoot }, makeExec('S3'));
  rep.check('dyn：入库结果照常返回 totals', resp && resp.ok === true && resp.totals && resp.totals.added === 2);
  rep.check('dyn：起了一个会话层任务（kind=kb-ingest）',
    jobs.records.length === 1 && jobs.records[0].spec.kind === 'kb-ingest',
    jobs.records.map((r) => r.spec.kind).join(','));
  rep.check('dyn：进度行带「已处理/总数 篇」（走 fs 服务读文件）',
    jobs.records[0].progress.some((l) => /1\/2 篇|2\/2 篇/.test(l)),
    jobs.records[0].progress.slice(0, 3).join(' | '));
  const outcome = await Promise.race([jobs.records[0].done, waitFor(() => false, 3000).then(() => null)]);
  rep.check('dyn：任务收尾为 completed', !!outcome && outcome.status === 'completed', JSON.stringify(outcome && outcome.status));
  // C2：fs 服务若提供删除原语，终态后必须调用它清掉本轮 live 文件（没有原语就静默跳过）。
  rep.check('dyn：终态后经 fs 服务删除本轮 live 进度文件（假 fs 记录 remove）',
    dynFs.removes.some((p) => /live-.*\.progress\.json$/.test(p)) && dynFs.removes.length === 1,
    dynFs.removes.join(','));
  rmSync(kbRoot, { recursive: true, force: true });
}

// ── ④ 可选服务缺失：没有 jobs / 没有 fs，入库照常、不假装有进度 ────────────────
{
  const harness = await hostHarness();
  const plugin = await loadHostPlugin(harness);
  const sub = makeSubprocess({
    models: (req, respond) => respond({ ok: true, roles: { embed: { ready: true } }, docs: 0 }),
    ingest: syncIngestHandler,
  });
  const c = makeCtx({ subprocess: sub.service });   // 不传 jobs / fs
  plugin.apply(c.ctx);
  const ingest = c.registered.find((t) => t.name === 'kb_ingest');
  const kbRoot = newKbRoot();
  const resp = await ingest.execute({ paths: [makeIngestDir()], kb_root: kbRoot }, makeExec('S4'));
  rep.check('无 jobs/fs：入库照常返回 totals（退化路径不抛错）', resp && resp.ok === true && resp.totals.added === 2);
  rep.check('无 jobs/fs：结果里没有 progress_job（不假装有进度）', resp.progress_job === undefined,
    JSON.stringify(resp.progress_job));
  rmSync(kbRoot, { recursive: true, force: true });
}

// ── ⑤ kb_zotero 也走同一条通道（kind=kb-zotero）────────────────────────────────
{
  const harness = await hostHarness();
  const plugin = await loadHostPlugin(harness);
  const jobs = makeJobs();
  const sub = makeSubprocess({
    zotero: (req, respond) => {
      writeProgress(req.payload.live_progress_path, { status: 'running', processed: 1, total: 3, current: 'x.pdf' });
      respond({ ok: true, zotero_db: 'z', candidates: 3, dry_run: false, files: [], files_total: 3,
        totals: { added: 3, updated: 0, skipped: 0, errors: 0, missing: 0, chunks: 30, vectors: 30 }, ms: 500 });
    },
  });
  const c = makeCtx({ subprocess: sub.service, jobs: jobs.service, fs: makeFs() });
  plugin.apply(c.ctx);
  const zot = c.registered.find((t) => t.name === 'kb_zotero');
  const kbRoot = newKbRoot();
  const resp = await zot.execute({ kb_root: kbRoot }, makeExec('S5'));
  rep.check('zotero：起了一个会话层任务（kind=kb-zotero）',
    jobs.records.length === 1 && jobs.records[0].spec.kind === 'kb-zotero',
    jobs.records.map((r) => r.spec.kind).join(','));
  rep.check('zotero：进度行带「1/3 篇」', jobs.records[0].progress.some((l) => /1\/3 篇/.test(l)),
    jobs.records[0].progress.slice(0, 3).join(' | '));
  rep.check('zotero：结果照常返回 totals', resp && resp.totals && resp.totals.added === 3);
  rmSync(kbRoot, { recursive: true, force: true });
}

// ── ⑥ 失败终态也要清理 live 进度文件（C2 的失败分支）───────────────────────────
// 引擎报错 → runEngine 抛 → tracker.fail(err) → 生产方收尾为 failed；live 文件同样必须删掉。
{
  const jobs = makeJobs();
  const sub = makeSubprocess({
    models: (req, respond) => respond({ ok: true, roles: { embed: { ready: true } }, docs: 0 }),
    ingest: (req, respond) => {
      writeProgress(req.payload.live_progress_path, { status: 'running', processed: 1, total: 2, current: 'a.txt' });
      respond({ ok: false, error: 'stub: 磁盘写满（ENOSPC）' });
    },
  });
  const c = makeCtx({ subprocess: sub.service, jobs: jobs.service, fs: makeFs() });
  npmMod.apply(c.ctx);
  const ingest = c.registered.find((t) => t.name === 'kb_ingest');
  const kbRoot = newKbRoot();
  let threw = null;
  try { await ingest.execute({ paths: [makeIngestDir()], kb_root: kbRoot }, makeExec('S6')); } catch (e) { threw = e; }
  const failReq = sub.requests.find((r) => r.command === 'ingest');
  const outcome = await Promise.race([jobs.records[0].done, waitFor(() => false, 3000).then(() => null)]);
  rep.check('npm 失败：引擎报错时任务终态是 failed', !!outcome && outcome.status === 'failed',
    JSON.stringify(outcome && outcome.status));
  rep.check('npm 失败：调用方拿到错误（不伪装成功）', threw !== null && /磁盘写满/.test(String(threw && threw.message)),
    String(threw && threw.message).slice(0, 120));
  rep.check('npm 失败：终态后同样删掉 live 进度文件',
    !!failReq && !existsSync(failReq.payload.live_progress_path), failReq && failReq.payload.live_progress_path);
  rmSync(kbRoot, { recursive: true, force: true });
}

console.log('  ·  tools: ' + toolsMode);
rep.finish();
