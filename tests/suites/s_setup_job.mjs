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
import { makeReporter, preparePkg } from './_nodehelper.mjs';

const rep = makeReporter();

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
  const allSpawns = [];
  const requests = [];
  const probe = opts.probe || probeMissing;
  const extraSubprocessSpawns = [];
  let installed = false;
  const subprocess = {
    resolveExecutable: async () => 'python',
    spawn(spec) {
      const argv = spec.argv || [];
      allSpawns.push(argv);
      const isEngine = String(argv[1] || '').endsWith('kb_engine.py') && argv[2] === 'serve';
      const isDownload = argv[2] === 'models_download';
      const isRoot = String(argv[1] || '').endsWith('kb_engine.py') && argv[2] === 'root';
      // 1.7.2 修复流程：模型下载就绪后自动跑包内 verify_install.py 真实验收（无 --cache）。
      const isVerify = argv[1] === '-B' && String(argv[2] || '').endsWith('verify_install.py');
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
            requests.push(req);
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
          stdout: { readFrom(offset = 0) {
            const text = chunks.join('');
            return { text: text.slice(offset), nextOffset: text.length, lossy: false };
          } },
          stderr: { readFrom() { return { text: '', nextOffset: 0, lossy: false }; } },
        },
      };
      if (isDepProbe) {
        chunks.push(JSON.stringify(installed ? [] : (opts.missing || [])) + '\n');
        setTimeout(() => resolveDone({ exitCode: 0 }), 0);
      }
      if (isRoot) {
        // 1.7.2 的新数据根架构：DSH 不自行猜盘/写配置，root ensure/show 由引擎负责。
        // 假引擎返回与真实 root 命令同形的 JSON，并立即退出；否则 await handle.done 会永久挂住。
        const autoRoot = join(sandbox, 'auto-data');
        const autoKb = join(autoRoot, 'kb');
        chunks.push(JSON.stringify({
          ok: true,
          config_path: join(progressDir, 'config.json'),
          config_exists: false,
          config_error: '',
          data_root: autoRoot,
          data_root_source: 'recommended',
          kb_root: autoKb,
          kb_root_source: 'recommended',
          hf_hub_cache: join(autoRoot, 'models', 'huggingface', 'hub'),
          hf_hub_cache_source: 'recommended',
          recommended_data_root: autoRoot,
          warnings: [],
          created: argv[3] === 'ensure',
        }) + '\n');
        setTimeout(() => resolveDone({ exitCode: 0 }), 0);
      }
      if (isVerify) {
        chunks.push('PDF + embeddings + hybrid search + reranking OK\n');
        setTimeout(() => resolveDone({ exitCode: opts.verifyExitCode || 0 }), 5);
      }
      if (argv.includes("-FromDsh") || argv.includes("--from-dsh")) {
        extraSubprocessSpawns.push(argv);
        chunks.push("== 2/6 install\nCollecting torch>=2\nDownloading https://user:secret@example.invalid/file\n");
        setTimeout(() => {
          chunks.push("== 6/6 models\n== 验收\n");
          if (!opts.noMarker) {
            writeFileSync(join(progressDir, "python.txt"), "prepared-python\n");
            chunks.push("KB_RAG_SETUP_OK\n");
            installed = true;
          }
          resolveDone({exitCode: opts.exitCode || 0});
        }, 60);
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
          if (typeof opts.onDownloadReady === 'function') opts.onDownloadReady();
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
      const rec = { id, spec, progress, logs, hooks, outcome: null };
      hooks.done.then((out) => { rec.outcome = out; }, (e) => { rec.outcome = { status: 'rejected', detail: String(e) }; });
      started.push(rec);
      return id;
    },
    list() { return opts.running ? [opts.running] : []; },
    get(id) { return { id, status: 'running', label: 'stub', progress: '41%' }; },
  };

  const services = { subprocess, jobs, sandboxPolicy: {}, commands: { register(c) { commands.push(c); } }, userQuestions: opts.userQuestions };
  const ctx = {
    get: (n) => services[n],
    timeout: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 5))),
    tools: { register(t) { registered.push(t); return () => {}; } },
    commands: undefined,
    effect(fn) { const d = fn(); return typeof d === 'function' ? d : () => {}; },
    on() {},
    logger: { warn() {}, error() {}, log() {} },
  };
  return { ctx, registered, commands, started, subprocessSpawns: extraSubprocessSpawns, allSpawns, requests };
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

}

// /kb setup 默认执行完整安装，修复入口仍保留。测试只使用隔离的 DSH_HOME。
delete process.env.KB_PYTHON;
for (const options of [{}, { noMarker: true }, { exitCode: 1 }, { cancel: true }]) {
  const { ctx, registered, commands, started, subprocessSpawns } = makeCtx({ ...options, missing: ["torch"] });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  const setup = () => commands[0].handler({agent: exec.agent, rawInput: " setup"});
  const first = await tools.kb_ingest.execute({paths: ["demo.pdf"]}, exec);
  rep.check("缺依赖时先提示 /kb setup", first.setup_required && /\/kb setup/.test(first.note), first.note);
  await setup();
  await setup();
  const during = await tools.kb_zotero.execute({}, exec);
  rep.check("安装中拦截 Zotero 并复用原任务", during.setup_required && started.length === 1 && during.job_id === started[0].id);
  const rec = started[0];
  if (options.cancel) rec.hooks.cancel();
  const outcome = await rec.hooks.done;
  const expected = options.cancel ? "killed" : (options.noMarker || options.exitCode ? "failed" : "completed");
  rep.check("安装进程退出码与验收标志必须同时通过 " + expected, outcome.status === expected, outcome.detail);
  if (expected === "completed") {
    rep.check("面板显示包名，隐藏下载网址及凭据", /torch/.test(rec.hooks.readOutput()) && !/secret/.test(rec.hooks.readOutput()));
    rep.check("启动随包脚本且不重复装插件", subprocessSpawns.length === 1 && /install\.(ps1|sh)/.test(subprocessSpawns[0].join(" ")));
    const status = await commands[0].handler({agent: exec.agent, rawInput: " status"});
    rep.check("会话内重新探测依赖，解除门禁", !/缺少 Python 依赖/.test(status.text));
  } else {
    const retry = await tools.kb_ingest.execute({paths: ["demo.pdf"]}, exec);
    rep.check("失败或取消后不入库", retry.setup_required && retry.deferred && /setup/.test(retry.note), retry.note);
  }
}
// 独立脚本结束前、结束后尚未重载、重载后。
{
  const ready = structuredClone(probeMissing);
  ready.roles.embed.ready = true;
  const state = join(progressDir, "setup-state.json");
  const before = makeCtx({ probe: ready });
  mod.apply(before.ctx);
  const ingest = before.registered.find(t => t.name === "kb_ingest");
  writeFileSync(state, JSON.stringify({status: "pending", at: Date.now()}));
  const blocked = await ingest.execute({ paths: ["demo.pdf"] }, exec);
  rep.check("脚本未验收不入库", blocked.setup_required && /未通过验收/.test(blocked.note));
  writeFileSync(state, JSON.stringify({status: "restart", at: Date.now()}));
  const restart = await ingest.execute({ paths: ["demo.pdf"] }, exec);
  rep.check("脚本刚完成，旧会话提示重启", restart.setup_required && /重开 DSH/.test(restart.note));
  await new Promise(r => setTimeout(r, 10));
  const after = makeCtx({ probe: ready });
  mod.apply(after.ctx);
  const result = await after.registered.find(t => t.name === "kb_ingest").execute({paths:["demo.pdf"]}, exec);
  rep.check("重载插件并复查两个模型后放行", result.background === true && !result.setup_required);
}
{
  const both = structuredClone(probeMissing);
  both.roles.rerank.ready = false;
  const agree = { askTimed: async () => ({ answers: [{ selected: ["现在下载（推荐）"] }] }) };
  const {ctx, registered, started, subprocessSpawns} = makeCtx({probe: both, userQuestions: agree});
  mod.apply(ctx);
  await registered.find(t => t.name === "kb_ingest").execute({paths:["demo.pdf"]}, exec);
  const task = started[0];
  const done = await task.hooks.done;
  rep.check("首次下载覆盖两个角色", JSON.parse(subprocessSpawns[0][3]).roles.join(",") === "embed,rerank");
  rep.check("只返回一个模型 ready 不得报成功", done.status === "failed");
}
{
  const both = structuredClone(probeMissing);
  both.roles.rerank.ready = false;
  const later = { askTimed: async () => ({ answers: [{ selected: ["先不下载"] }] }) };
  const {ctx, registered, started} = makeCtx({probe: both, userQuestions: later});
  mod.apply(ctx);
  const ingest = registered.find(t => t.name === "kb_ingest");
  const first = await ingest.execute({paths:["demo.pdf"]}, exec);
  const second = await ingest.execute({paths:["demo.pdf"]}, exec);
  rep.check("选择稍后不因再次入库静默下载", first.deferred && second.deferred && !started.length);
}

// ── ⑦ 交接 P2-1：安装验收门前，fetch/queue 的 ingest=true 也不得写库 ─────────
{
  const state = join(progressDir, "setup-state.json");
  const ready = structuredClone(probeMissing);
  ready.roles.embed.ready = true;
  ready.ready = true;
  writeFileSync(state, JSON.stringify({ status: "restart", at: Date.now() + 60000 }));
  const { ctx, registered, allSpawns } = makeCtx({ probe: ready });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  let errFetch = "";
  try { await tools.kb_fetch.execute({ identifiers: ["10.5555/12345678"], ingest: true }, exec); }
  catch (e) { errFetch = String(e && e.message || e); }
  rep.check("P2-1 restart：kb_fetch(ingest=true) 被安装门拦截",
    /重开 DSH/.test(errFetch), errFetch);
  rep.check("P2-1 restart：kb_fetch(ingest=true) 没有被送到引擎",
    !allSpawns.some((argv) => argv.some((x, i) => String(x).endsWith("kb_engine.py") && argv[i + 1] === "fetch")),
    JSON.stringify(allSpawns.filter((a) => a.some((x) => String(x).endsWith("kb_engine.py")))));
  writeFileSync(state, JSON.stringify({ status: "pending", at: Date.now() }));
  let errQueue = "";
  try { await tools.kb_queue.execute({ action: "run", ingest: true }, exec); }
  catch (e) { errQueue = String(e && e.message || e); }
  rep.check("P2-1 pending：kb_queue(run, ingest=true) 被安装门拦截",
    /未通过验收/.test(errQueue), errQueue);
  rep.check("P2-1 pending：kb_queue(run, ingest=true) 没有被送到引擎",
    !allSpawns.some((argv) => argv.some((x, i) => String(x).endsWith("kb_engine.py") && argv[i + 1] === "queue_run")),
    JSON.stringify(allSpawns.filter((a) => a.some((x) => String(x).endsWith("kb_engine.py")))));
}

// ── ⑧ 交接 P2-2：完整安装失败 → /kb setup embed 修复成功 → 旧 setupError 被清除且入库恢复 ──
{
  const state = join(progressDir, "setup-state.json");
  writeFileSync(state, JSON.stringify({ status: "pending", at: Date.now() }));
  const probe = structuredClone(probeMissing);
  probe.roles.embed.ready = false;
  probe.roles.rerank.ready = false;
  probe.ready = false;
  const { ctx, registered, commands, started, allSpawns } = makeCtx({
    probe, noMarker: true, missing: [],
    onDownloadReady() { probe.roles.embed.ready = true; probe.roles.rerank.ready = true; probe.ready = true; },
  });
  mod.apply(ctx);
  const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
  await commands[0].handler({ agent: exec.agent, rawInput: " setup" });
  const full = started.find((r) => r.spec.kind === "kb-setup");
  const fullOutcome = await full.hooks.done;
  rep.check("P2-2 完整安装失败先留下 old setupError", fullOutcome.status === "failed");
  let oldError = "";
  try { await tools.kb_search.execute({ query: "graphene" }, exec); }
  catch (e) { oldError = String(e && e.message || e); }
  rep.check("P2-2 失败后工具被旧错误拦截", oldError.length > 0, oldError.slice(0, 120));
  await commands[0].handler({ agent: exec.agent, rawInput: " setup embed" });
  const repair = started.filter((r) => r.spec.kind === "kb-setup")[1];
  const repairOutcome = await repair.hooks.done;
  rep.check("P2-2 /kb setup embed 修复成功", repairOutcome.status === "completed",
    JSON.stringify(repairOutcome));
  let searchAfter = null, searchErr = "";
  try { searchAfter = await tools.kb_search.execute({ query: "graphene" }, exec); }
  catch (e) { searchErr = String(e && e.message || e); }
  rep.check("P2-2 修复成功后旧 setupError 不再拦截检索",
    searchErr === "" && searchAfter && Array.isArray(searchAfter.results), searchErr || JSON.stringify(searchAfter || {}).slice(0, 120));
  const ingestAfter = await tools.kb_ingest.execute({ paths: ["demo.pdf"] }, exec);
  rep.check("P2-2 两模型就绪后 pending 门放行入库（不是再次返回旧错误）",
    ingestAfter && ingestAfter.job_id === "abcdef123456" && !ingestAfter.setup_required,
    JSON.stringify(ingestAfter).slice(0, 160));
  const rec = JSON.parse(readFileSync(state, "utf8"));
  rep.check("P2-2 修复成功把 pending 晋升为 verified（来源 model-repair）",
    rec.status === "verified" && rec.source === "model-repair", JSON.stringify(rec));
  const status = await commands[0].handler({ agent: exec.agent, rawInput: " status" });
  rep.check("/kb status 显示数据根、库根与模型缓存",
    /数据根：/.test(status.text) && /库根：/.test(status.text) && /模型缓存：/.test(status.text),
    status.text.split("\n").filter((l) => /数据根|模型缓存/.test(l)).join(" | "));
}

// ── ⑨ DSH 插件无 kb_root 时走共享 config.json；显式 kb_root 仍优先 ──
{
  const cfg = join(sandbox, "rootcfg", "config.json");
  mkdirSync(join(sandbox, "rootcfg"), { recursive: true });
  writeFileSync(cfg, JSON.stringify({ version: 1, data_root: join(sandbox, "shared-data") }), "utf8");
  const prevCfg = process.env.KB_RAG_CONFIG;
  process.env.KB_RAG_CONFIG = cfg;
  try {
    const ready = structuredClone(probeMissing);
    ready.roles.embed.ready = true;
    ready.ready = true;
    const { ctx, registered, requests, allSpawns } = makeCtx({ probe: ready });
    mod.apply(ctx);
    const tools = Object.fromEntries(registered.map((t) => [t.name, t]));
    await tools.kb_ingest.execute({ paths: ["demo.pdf"] }, exec);
    const engineReqs = requests.filter((r) => r.command === "ingest");
    rep.check("DSH 未传 kb_root 时按共享 config.json 的 data_root/kb 写库",
      engineReqs.length > 0 && engineReqs[0].payload.kb_root === join(sandbox, "shared-data", "kb"),
      engineReqs[0] && engineReqs[0].payload.kb_root);
    await tools.kb_ingest.execute({ paths: ["demo.pdf"], kb_root: join(sandbox, "explicit-kb") }, exec);
    const engineReqs2 = requests.filter((r) => r.command === "ingest");
    rep.check("DSH 显式 kb_root 仍优先于共享配置",
      engineReqs2.length > 1 && engineReqs2[engineReqs2.length - 1].payload.kb_root === join(sandbox, "explicit-kb"),
      engineReqs2[engineReqs2.length - 1] && engineReqs2[engineReqs2.length - 1].payload.kb_root);
  } finally {
    if (prevCfg === undefined) delete process.env.KB_RAG_CONFIG; else process.env.KB_RAG_CONFIG = prevCfg;
  }
}

// ── ⑩ P3-3 跨会话互斥：模型准备任务与完整安装不能并发写同一模型缓存 ──
{
  const probe = structuredClone(probeMissing);
  probe.roles.embed.ready = false;
  probe.roles.rerank.ready = false;
  probe.ready = false;
  const { ctx, commands, started } = makeCtx({
    probe,
    onDownloadReady() { probe.roles.embed.ready = true; probe.roles.rerank.ready = true; probe.ready = true; },
  });
  mod.apply(ctx);
  const execA = { agent: { id: "SA" }, callId: "ca", rootCallId: "ra" };
  const execB = { agent: { id: "SB" }, callId: "cb", rootCallId: "rb" };
  await commands[0].handler({ agent: execA.agent, rawInput: " setup embed" });
  const aCount = started.length;
  const b = await commands[0].handler({ agent: execB.agent, rawInput: " setup" });
  rep.check("P3-3 会话 A 修模型时会话 B 的 /kb setup 被挡住（不并发写共享缓存）",
    aCount === 1 && started.length === 1 && /已有准备任务/.test(b.text),
    JSON.stringify({ aCount, started: started.length, b: b.text.slice(0, 120) }));
  await started[0].hooks.done;
  await new Promise((r) => setTimeout(r, 5));
  await commands[0].handler({ agent: execB.agent, rawInput: " setup" });
  rep.check("P3-3 模型准备任务完成后跨会话锁释放，/kb setup 可继续",
    started.length === 2, started.length);
  await started[1].hooks.done;
}
rep.finish();
