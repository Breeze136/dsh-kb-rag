// 首次准备（1.8.0）：宿主侧的行为契约 —— 全程离线。
//
// 验的是"接了后台任务之后到底发生了什么"，而不是渲染文案（那部分在 s_plugin_harness）：
//   ① 缺 embed 时 kb_search 必须降级成 keyword 并立刻返回，同时真的起一个 kb-setup 任务；
//   ② 那个任务的 run() 要读进度文件、把百分比推给任务面板，并在子进程结束后 completed；
//   ③ kb_ingest 在缺 embed 时被门挡住，返回 setup_required + job_id（不是"入库完成 0 篇"）；
//   ④ 没有 jobs 服务的部署（TUI / minimal preset）：仍然降级检索，且不假装在下载。
//
// 引擎与下载子进程都用假的（stub subprocess）：真下载要联网，属于手动验收（见 README）。
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { mkdirSync, writeFileSync, readFileSync, existsSync } from 'node:fs';
import { makeReporter, preparePkg, hostHarness, loadHostPlugin, REPO } from './_nodehelper.mjs';

const rep = makeReporter();

// 动态半边（plugin/host.js）已于 2026-12-06 退役：本套件针对的是那个已退役的实现，
// 现代码统一在 npm-package/lib/index.js（由 s_static / 其它套件覆盖）。退役期直接跳过。
if (readFileSync(join(REPO, 'plugin', 'host.js'), 'utf8').includes('动态半边已退役')) {
  rep.skip('动态半边已退役（2026-12-06）：整份动态半边套件跳过，实现统一在 npm-package/lib/index.js');
  process.exit(0);
}

const sandbox = process.cwd();
const { dir } = preparePkg(sandbox);

// 进度文件落在 DSH_HOME/kb-rag：把 DSH_HOME 指到沙箱，别污染真实用户目录
const dshHome = join(sandbox, 'dsh_home');
mkdirSync(join(dshHome, 'kb-rag'), { recursive: true });
process.env.DSH_HOME = dshHome;
const progressDir = join(dshHome, 'kb-rag');
const progressFile = join(progressDir, 'models-embed.progress.json');

const probeMissing = {
  ok: true, ready: false, first_run: true, missing_bytes: 96 * 1024 * 1024, downloading: [], docs: 0,
  roles: {
    embed: { role: 'embed', label: '嵌入模型', name: 'BAAI/bge-small-zh-v1.5', ready: false,
             partial: false, bytes: 0, bytes_hint: 96 * 1024 * 1024, total_bytes: 96 * 1024 * 1024 },
    rerank: { role: 'rerank', label: '精排模型', name: 'BAAI/bge-reranker-base', ready: true,
              partial: false, bytes: 1, bytes_hint: 1, total_bytes: 1 },
  },
};

/** 一个够用的假引擎 + 假下载子进程（只实现本套件走过的那几条路径）。 */
function makeCtx(opts = {}) {
  const registered = [];
  const commands = [];
  const started = [];
  const probe = opts.probe || probeMissing;
  const extraSubprocessSpawns = [];
  const subprocess = {
    resolveExecutable: async () => 'python',
    spawn(spec) {
      const argv = spec.argv || [];
      const isEngine = String(argv[1] || '').endsWith('kb_engine.py') && argv[2] === 'serve';
      const isDownload = argv[2] === 'models_download';
      // 启动期的依赖探测（python -c ... find_spec）：必须立刻返回 []，否则 depsGate 永不开闸，
      // 所有 runEngine 都会挂住（踩过：套件停在 kb_search.execute 上不动）。
      const isDepProbe = argv[1] === '-c';
      const chunks = [];
      let resolveDone;
      const done = new Promise((r) => { resolveDone = r; });
      const handle = {
        done,
        terminate() { resolveDone({ exitCode: 0 }); },
        stdin: {
          write(text) {
            if (!isEngine) return;
            let req;
            try { req = JSON.parse(String(text).trim()); } catch { return; }
            let response = { ok: true, engine: '3.6.0' };
            if (req.command === 'models') response = probe;
            else if (req.command === 'search') {
              response = { ok: true, query: req.payload.query, mode_used: req.payload.mode || 'hybrid',
                           mode_requested: 'hybrid', results: [{ title: 'Graphite paper', score: 0.42 }],
                           ms: 12, depth: 'quick', reranker: null };
            } else if (req.command === 'ingest') {
              response = { ok: true, background: true, status: 'running', job_id: 'abcdef123456',
                           pending_files: 3 };
            } else if (req.command === 'stats') {
              response = { ok: true, docs: 0, chunks: 0, vectors: 0 };
            }
            chunks.push(JSON.stringify({ id: req.id, ok: true, response }) + '\n');
          },
        },
        collected: {
          stdout: { readFrom() { const text = chunks.join(''); return { text, nextOffset: text.length, lossy: false }; } },
          stderr: { readFrom() { return { text: '', nextOffset: 0, lossy: false }; } },
        },
      };
      if (isDepProbe) {
        chunks.push('[]' + String.fromCharCode(10));
        setTimeout(() => resolveDone({ exitCode: 0 }), 0);
      }
      if (isDownload) {
        extraSubprocessSpawns.push(argv);
        if (opts.downloadFails === true) {
          // 失败路径：引擎的 models_download 失败时**顶层没有 error**，真原因在 roles.<role>.error。
          // 两半都必须把它（以及镜像开关）露到用户看得见的地方，否则"失败 exit=1"没法行动。
          writeFileSync(progressFile, JSON.stringify({
            status: 'error', role: 'embed', percent: 0, phase: 'error',
            error: 'OSError: Max retries exceeded: huggingface.co timed out',
          }), 'utf8');
          chunks.push(JSON.stringify({ ok: false, roles: { embed: {
            role: 'embed', ready: false, status: 'error',
            error: 'OSError: Max retries exceeded: huggingface.co timed out' } } }) + '\n');
          setTimeout(() => resolveDone({ exitCode: 1 }), 5);
          return handle;
        }
        // 先写一条"进行中"，再写"完成"并退出：producer 必须两次都能读到
        writeFileSync(progressFile, JSON.stringify({
          status: 'running', role: 'embed', bytes: 40 * 1024 * 1024,
          total_bytes: 96 * 1024 * 1024, percent: 41, phase: 'download',
        }), 'utf8');
        setTimeout(() => {
          writeFileSync(progressFile, JSON.stringify({
            status: 'done', role: 'embed', ready: true, bytes: 96 * 1024 * 1024,
            total_bytes: 96 * 1024 * 1024, percent: 100, phase: 'ready',
          }), 'utf8');
          chunks.push(JSON.stringify({ ok: true, roles: { embed: { ready: true } } }) + '\n');
          resolveDone({ exitCode: 0 });
        }, 30);
      }
      return handle;
    },
  };

  const jobs = opts.noJobs === true ? undefined : {
    start(spec) {
      const id = String(spec.kind) + '-0123456789abcdef';
      const progress = [];
      const logs = [];
      const handle = {
        id,
        updateProgress(line) { progress.push(String(line)); },
        append(text, options) { logs.push({ text: String(text), channel: options && options.channel }); },
      };
      const hooks = spec.run(handle);
      const rec = { id, spec, progress, logs, outcome: null };
      hooks.done.then((out) => { rec.outcome = out; }, (e) => { rec.outcome = { status: 'rejected', detail: String(e) }; });
      started.push(rec);
      return id;
    },
    list() { return opts.running ? [opts.running] : []; },
    get(id) { return { id, status: 'running', label: 'stub', progress: '41%' }; },
  };

  const services = { subprocess, jobs, sandboxPolicy: {}, commands: undefined, userQuestions: opts.userQuestions };
  const ctx = {
    get: (n) => services[n],
    timeout: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 5))),
    tools: { register(t) { registered.push(t); return () => {}; } },
    commands: undefined,
    effect(fn) { const d = fn(); return typeof d === 'function' ? d : () => {}; },
    on() {},
    logger: { warn() {}, error() {}, log() {} },
  };
  return { ctx, registered, commands, started, subprocessSpawns: extraSubprocessSpawns };
}

const mod = await import(pathToFileURL(join(dir, 'lib', 'index.js')).href);
const exec = { agent: { id: 'S1' }, callId: 'call-1', rootCallId: 'root-1' };

// ── ① 检索侧：缺 embed → keyword 降级 + 真的起了下载任务 ──────────────────────
{
  const { ctx, registered, started, subprocessSpawns } = makeCtx();
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  const resp = await tools.kb_search.execute({ query: 'graphene copper' }, exec);
  rep.check('检索降级为纯关键词', String(resp.__session) === 'S1' && /纯关键词/.test(JSON.stringify(resp.__setup || [])),
    JSON.stringify(resp.__setup || []));
  rep.check('检索结果贴上进度任务 id', typeof resp.__setupJob === 'string' && resp.__setupJob.startsWith('kb-setup-'),
    resp.__setupJob);
  rep.check('起了一个 kb-setup 后台任务', started.length === 1 && started[0].spec.kind === 'kb-setup',
    started.length);
  rep.check('任务标签写清模型与体积', /bge-small-zh-v1\.5/.test(started[0].spec.label) && /9\dMB/.test(started[0].spec.label),
    started[0].spec.label);
  rep.check('任务 owner 是本会话', started[0].spec.owner === 'S1', started[0].spec.owner);
  rep.check('下载子进程用 argv 传 payload（不依赖 stdin）',
    subprocessSpawns.length === 1 && subprocessSpawns[0][2] === 'models_download'
    && JSON.parse(subprocessSpawns[0][3]).roles[0] === 'embed', subprocessSpawns[0] && subprocessSpawns[0].slice(2, 4));

  // 进度行：读进度文件 → 面板那一行；明细走 log 通道
  await new Promise((r) => setTimeout(r, 120));
  const rec = started[0];
  rep.check('把不确定/确定进度推给任务面板', rec.progress.some((l) => /▰/.test(l) && /%/.test(l)),
    rec.progress.join(' | '));
  rep.check('明细走 log 通道（对模型不可见）', rec.logs.length > 0 && rec.logs.every((x) => x.channel === 'log'),
    JSON.stringify(rec.logs.slice(0, 2)));
  rep.check('子进程退出后任务 completed', rec.outcome && rec.outcome.status === 'completed',
    JSON.stringify(rec.outcome));
  rep.check('完成时带 detail（模型名 + 用时）', rec.outcome && /就绪/.test(String(rec.outcome.detail)),
    rec.outcome && rec.outcome.detail);
  rep.check('进度文件落在 DSH_HOME/kb-rag', existsSync(progressFile), progressFile);
  rep.check('进度文件最终是 done', JSON.parse(readFileSync(progressFile, 'utf8')).status === 'done');
}

// ── ② 已经有一个在跑的下载任务 → 不重复起，复用它的 id ───────────────────────
{
  const running = { id: 'kb-setup-ffffffffffffffff', kind: 'kb-setup', status: 'running', label: '下载中' };
  const { ctx, registered, started } = makeCtx({ running });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  const resp = await tools.kb_search.execute({ query: 'x' }, exec);
  rep.check('复用进行中的下载任务（不重复起）',
    started.length === 0 && resp.__setupJob === 'kb-setup-ffffffffffffffff', resp.__setupJob);
}

// ── ③ 入库侧：被门挡住 → setup_required + job_id ────────────────────────────
{
  const { ctx, registered, started } = makeCtx();
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  const resp = await tools.kb_ingest.execute({ paths: ['whatever'] }, exec);
  rep.check('缺模型时入库返回 setup_required', resp.setup_required === true, JSON.stringify(resp).slice(0, 120));
  rep.check('入库没有真的调用引擎（没有 totals/job_id 结果）',
    resp.totals === undefined && /kb-setup-/.test(String(resp.job_id)), resp.job_id);
  rep.check('入库同时起了下载任务', started.length === 1 && started[0].spec.kind === 'kb-setup', started.length);
  const rendered = JSON.stringify(tools.kb_ingest.output.render({}, resp));
  rep.check('渲染成"首次准备"而不是"入库完成"', /首次准备/.test(rendered) && !/入库完成/.test(rendered),
    rendered.slice(0, 120));
}

// ── ④ 没有 jobs 服务：仍然降级检索，但不假装在下载 ───────────────────────────
{
  const { ctx, registered } = makeCtx({ noJobs: true });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  const resp = await tools.kb_search.execute({ query: 'x' }, exec);
  rep.check('无 jobs 时检索仍降级为关键词', /纯关键词/.test(JSON.stringify(resp.__setup || [])),
    JSON.stringify(resp.__setup || []));
  rep.check('无 jobs 时如实说"可用 /kb setup"，不编造任务 id',
    resp.__setupJob === undefined && /\/kb setup/.test(JSON.stringify(resp.__setup || [])), resp.__setupJob);
  const ingestResp = await tools.kb_ingest.execute({ paths: ['whatever'] }, exec);
  rep.check('无 jobs 时入库返回 fallback 说明（不假装在下载）',
    ingestResp.setup_required === true && ingestResp.fallback === true, JSON.stringify(ingestResp).slice(0, 160));
}

// ── ⑤ 模型就绪：不拦截、不提示、不起任务 ────────────────────────────────────
{
  const ready = JSON.parse(JSON.stringify(probeMissing));
  ready.ready = true; ready.first_run = false; ready.missing_bytes = 0;
  ready.roles.embed.ready = true;
  const { ctx, registered, started } = makeCtx({ probe: ready });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  const search = await tools.kb_search.execute({ query: 'x' }, exec);
  rep.check('模型就绪：检索不降级、无首次准备提示',
    search.__setup === undefined && search.__setupJob === undefined, JSON.stringify(search).slice(0, 120));
  const ingest = await tools.kb_ingest.execute({ paths: ['whatever'] }, exec);
  rep.check('模型就绪：入库放行（拿到引擎的 job_id）', ingest.job_id === 'abcdef123456', JSON.stringify(ingest).slice(0, 120));
  rep.check('模型就绪：没有起任何下载任务', started.filter((r) => r.spec.kind === 'kb-setup').length === 0,
    started.map((r) => r.spec.kind).join(','));
  rep.check('后台入库挂了进度桥', /^kb-ingest-/.test(String(ingest.progress_job)), ingest.progress_job);
}

// ── ⑥ 下载失败：两半都要把「原因」与「镜像开关」露到用户看得见的地方（test-runner §7-2b）──
// 背景：utils 里的下载失败信封在引擎侧（roles.<role>.error 带 KB_HF_MIRROR_FIRST / hf-mirror），
// 但插件侧曾经把它丢掉——静态半边的任务 detail 只写"网络中断可重试"，动态半边只打"失败 exit=1；embed=false"。
// 首装最常见的失败就是直连 huggingface 不通，这两句是唯一能让人自己救的信息。
{
  const { ctx, registered, started } = makeCtx({ downloadFails: true });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  await tools.kb_search.execute({ query: 'x' }, exec);
  await new Promise((r) => setTimeout(r, 220));
  const rec = started.find((r) => r.spec.kind === 'kb-setup');
  const detail = String((rec && rec.outcome && rec.outcome.detail) || '');
  rep.check('静态半边：下载失败 → 任务 failed（不是 completed）',
    rec !== undefined && rec.outcome !== null && rec.outcome.status === 'failed',
    JSON.stringify(rec && rec.outcome));
  rep.check('静态半边：任务的 detail 带出引擎给的原因（roles.<role>.error）',
    /timed out/.test(detail), detail.slice(0, 200));
  rep.check('静态半边：任务的 detail 给镜像开关',
    /HF_ENDPOINT=https:\/\/hf-mirror\.com|KB_HF_MIRROR_FIRST=1/.test(detail), detail.slice(0, 240));

  // —— 动态半边：/kb setup 的失败输出（宿主控制台 + 命令返回文本）——
  const harness = await hostHarness();
  const dyn = await loadHostPlugin(harness);
  const sub = {
    resolveExecutable: async () => 'python',
    spawn(spec) {
      const argv = spec.argv || [];
      const chunks = [];
      let finish = null;
      const done = new Promise((r) => { finish = r; });
      const isProbe = argv[1] === '-c';
      const isDownload = argv[2] === 'models_download';
      if (isProbe) { chunks.push('[]\n'); setTimeout(() => finish({ exitCode: 0 }), 0); }
      if (isDownload) {
        chunks.push(JSON.stringify({ ok: false, roles: { embed: {
          role: 'embed', ready: false, status: 'error',
          error: 'OSError: Max retries exceeded: huggingface.co timed out' } } }) + '\n');
        setTimeout(() => finish({ exitCode: 1 }), 5);
      }
      return {
        done,
        terminate() {},
        wait: async () => {},
        stdin: { write() {} },
        collected: {
          stdout: { readFrom() { const t = chunks.join(''); return { text: t, nextOffset: t.length, lossy: false }; } },
          stderr: { readFrom() { return { text: '', nextOffset: 0, lossy: false }; } },
        },
      };
    },
  };
  const captured = [];
  const origLog = console.log;
  const origErr = console.error;
  const spy = (...a) => { captured.push(a.map(String).join(' ')); };
  let out = null;
  console.log = spy;
  console.error = spy;
  try {
    const cmds = [];
    const services = { subprocess: sub, sandboxPolicy: {}, commands: { register(c) { cmds.push(c); return () => {}; } } };
    const dctx = {
      get: (n) => services[n],
      timeout: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 5))),
      tools: { register() { return () => {}; } },
      commands: services.commands,
      effect(fn) { const d = fn(); return typeof d === 'function' ? d : () => {}; },
      on() {},
      logger: { warn() {}, error() {}, log() {} },
    };
    dyn.apply(dctx);
    out = await cmds[0].handler({ agent: { id: 'D9' }, rawInput: ' setup embed' });
    await new Promise((r) => setTimeout(r, 220));
  } finally {
    console.log = origLog;
    console.error = origErr;
  }
  const consoleText = captured.join('\n');
  const outText = String((out && out.text) || '');
  const setupLine = consoleText.split('\n').filter((l) => l.indexOf('/kb setup') >= 0).slice(-1)[0] || '';
  rep.check('动态半边：/kb setup 失败时控制台带出 roles.<role>.error 的原因',
    /timed out/.test(setupLine), setupLine.slice(0, 220));
  rep.check('动态半边：失败输出给镜像开关（KB_HF_MIRROR_FIRST / hf-mirror）',
    /KB_HF_MIRROR_FIRST=1/.test(setupLine) && /hf-mirror\.com/.test(setupLine), setupLine.slice(0, 240));
  rep.check('动态半边：/kb setup 的命令返回文本也给镜像开关',
    /KB_HF_MIRROR_FIRST=1/.test(outText) && /hf-mirror\.com/.test(outText), outText.slice(-160));
}

rep.finish();
