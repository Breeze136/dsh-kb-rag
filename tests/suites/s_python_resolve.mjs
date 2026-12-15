// 仅 DSH 环境的 Python 解析（契约 §3）：两半同一顺序、同一降级、同一结果。
//
// 契约要求的解析顺序：
//   KB_PYTHON → <DSH_HOME>/kb-rag/python.txt 首行 → <DSH_HOME>/kb-rag/venv/Scripts/python.exe
//   （POSIX bin/python）→ subprocess.resolveExecutable("python") → 裸 "python"
//
// 本套件不联网、不装任何东西、不碰真实库：静态半边用**临时目录当 DSH_HOME**（它只能走 node fs），
// 动态半边用**假 fs 服务**（服务缺失/读失败都必须静默降级），subprocess 两边都是假的。
// 每一条用例都同时验三件事：
//   ① 静态半边解析出的解释器正是契约里那一项；
//   ② 动态半边解析出同一项；
//   ③ 两半互相对齐（路径分隔符归一后逐字相同）—— 这就是"两半共用一套判定"的回归。
//
// 额外验两个"必须共用同一解析结果"的地方：
//   ④ 依赖探测（python -c <find_spec>）、守护进程（… serve）、models_download 子进程的 argv[0] 全等；
//   ⑤ fs 服务缺失/读失败不阻塞工具注册（仍是 12 个工具）。
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { makeReporter, preparePkg, hostHarness, loadHostPlugin, REPO } from './_nodehelper.mjs';

const rep = makeReporter();

// 动态半边（plugin/host.js）已于 2026-12-06 退役：本套件针对的是那个已退役的实现，
// 现代码统一在 npm-package/lib/index.js（由 s_static / 其它套件覆盖）。退役期直接跳过。
if (readFileSync(join(REPO, 'plugin', 'host.js'), 'utf8').includes('动态半边已退役')) {
  rep.skip('动态半边已退役（2026-12-06）：整份动态半边套件跳过，实现统一在 npm-package/lib/index.js');
  process.exit(0);
}

const IS_WIN = process.platform === 'win32';
const VENV_REL = IS_WIN ? ['venv', 'Scripts', 'python.exe'] : ['venv', 'bin', 'python'];

const norm = (p) => String(p === undefined || p === null ? '' : p).replace(/\\/g, '/');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 等条件成立（解析是异步的：读文件 → 解析可执行文件 → 起子进程）。 */
async function waitFor(cond, timeoutMs) {
  const until = Date.now() + (timeoutMs || 2000);
  while (Date.now() < until) {
    if (cond()) return true;
    await sleep(10);
  }
  return cond();
}

// ── 假 subprocess（两半共用一套；只记录 argv，按 argv 形态回最小响应）─────────────
// probeOut：依赖探测（`-c`）的 stdout；默认 "[]" = 依赖齐全。传 "[\"pymupdf\"]" 可以走缺依赖分支。
function makeSub(which, probeOut) {
  const spawns = [];
  const service = {
    resolveExecutable: async () => {
      if (which && which.throws === true) throw new Error('spawn resolveExecutable ENOENT');
      return which ? which.path : 'python';
    },
    spawn(spec) {
      const argv = Array.isArray(spec.argv) ? spec.argv : [];
      spawns.push(argv);
      const chunks = [];
      let doneResolve = null;
      const done = new Promise((r) => { doneResolve = r; });
      const isProbe = argv[1] === '-c';
      const isDownload = argv[2] === 'models_download';
      const isDaemon = argv.includes('serve');
      const handle = {
        done,
        terminate() { if (doneResolve !== null) doneResolve({ exitCode: 0 }); },
        wait: async () => {},
        stdin: {
          write(line) {
            if (!isDaemon) return;
            let req = null;
            try { req = JSON.parse(String(line).trim()); } catch (e) { return; }
            let response = { ok: true };
            if (req.command === 'stats') response = { ok: true, docs: 1, chunks: 2, vectors: 0, stale_docs: 0 };
            else if (req.command === 'state') response = { ok: true, state: {} };
            else if (req.command === 'search') {
              response = { ok: true, query: 'q', mode_used: 'keyword', results: [], ms: 1, depth: 'quick', reranker: null };
            }
            chunks.push(JSON.stringify({ id: req.id, ok: true, response }) + '\n');
          },
        },
        collected: {
          stdout: { readFrom(from) { const text = chunks.join(''); return { text: text, nextOffset: text.length, lossy: false }; } },
          stderr: { readFrom() { return { text: '', nextOffset: 0, lossy: false }; } },
        },
      };
      if (isProbe) { chunks.push(probeOut !== undefined ? probeOut : '[]\n'); setTimeout(() => { if (doneResolve !== null) doneResolve({ exitCode: 0 }); }, 0); }
      if (isDownload) {
        chunks.push(JSON.stringify({ ok: true, roles: { embed: { ready: true } } }) + '\n');
        setTimeout(() => { if (doneResolve !== null) doneResolve({ exitCode: 0 }); }, 0);
      }
      return handle;
    },
  };
  return { service, spawns };
}

// ── 假 fs（动态半边专用）：只有 map 里列出的路径存在；其余一律抛错（模拟服务缺失/越界）──
// denyAll=true 时模拟"<DSH_HOME> 在工作区之外、被沙箱策略拒绝"：连 resolve 都抛 FS_SANDBOX_DENIED，
// 用来验证第 ⑩ 条 —— 策略拒绝必须与"服务缺失"同样静默降级，而不是让工具注册或调用报错。
function makeFs(files, denyAll) {
  const has = (p) => Object.prototype.hasOwnProperty.call(files, norm(p)) || Object.prototype.hasOwnProperty.call(files, String(p));
  const get = (p) => (Object.prototype.hasOwnProperty.call(files, String(p)) ? files[String(p)] : files[norm(p)]);
  const denied = () => {
    const err = new Error('cannot read "x": file access denied by sandbox policy');
    err.code = 'FS_SANDBOX_DENIED';
    return err;
  };
  return {
    async resolve(p) {
      if (denyAll === true) throw denied();
      if (!has(p)) throw new Error('FS_NOT_FOUND: ' + String(p));
      return String(p);
    },
    async stat(t) {
      if (denyAll === true) throw denied();
      if (!has(t)) throw new Error('FS_NOT_FOUND: ' + String(t));
      return { size: String(get(t) || '').length, kind: 'file' };
    },
    async readText(t) {
      if (denyAll === true) throw denied();
      if (!has(t)) throw new Error('FS_NOT_FOUND: ' + String(t));
      const v = get(t);
      if (v !== null && typeof v === 'object' && v.__isDirectory === true) throw new Error('FS_NOT_TEXT: ' + String(t));
      return String(v);
    },
  };
}
// ── 假 jobs（0.2.x 形态：start(spec) → spec.run(handle)）────────────────────────
function makeJobs() {
  const started = [];
  return {
    service: {
      start(spec) {
        const id = String(spec.kind) + '-0001';
        const handle = { id: id, updateProgress() {}, append() {} };
        const hooks = spec.run(handle);
        started.push({ spec, hooks });
        // 让生产方自然收尾，别把事件循环挂住
        Promise.resolve(hooks.done).catch(() => {});
        return id;
      },
      list() { return []; },
    },
    started,
  };
}

// ── 静态半边 ctx：只提供 subprocess / jobs / effect / timeout ───────────────────
function makeStaticCtx(sub, jobs, userQuestions) {
  const registered = [];
  const commands = [];
  const services = {
    subprocess: sub,
    jobs: jobs || undefined,
    sandboxPolicy: {},
    commands: { register(c) { commands.push(c); return () => {}; } },
    userQuestions: userQuestions,
  };
  const ctx = {
    get: (n) => services[n],
    timeout: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 5))),
    tools: { register(t) { registered.push(t); return () => { const i = registered.indexOf(t); if (i >= 0) registered.splice(i, 1); }; } },
    commands: services.commands,
    effect(fn) { const d = fn(); return typeof d === 'function' ? d : () => {}; },
    on() {},
    logger: { warn() {}, error() {}, log() {} },
  };
  return { ctx, registered, commands };
}

// ── 动态半边 ctx（用 _nodehelper 的 stub，缺省 fs/jobs 可选）────────────────────
function makeDynCtx(sub, fs, userQuestions) {
  const registered = [];
  const commands = [];
  const registry = { register(c) { commands.push(c); return () => {}; } };
  const services = { subprocess: sub, sandboxPolicy: {}, commands: registry };
  if (fs !== undefined) services.fs = fs;
  if (userQuestions !== undefined) services.userQuestions = userQuestions;
  const ctx = {
    get: (n) => services[n],
    timeout: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 5))),
    tools: { register(t) { registered.push(t); return () => { const i = registered.indexOf(t); if (i >= 0) registered.splice(i, 1); }; } },
    commands: registry,
    effect(fn) { const d = fn(); return typeof d === 'function' ? d : () => {}; },
    on() {},
    logger: { warn() {}, error() {}, log() {} },
  };
  return { ctx, registered, commands };
}

// ── 准备：静态半边现打包一次，动态半边按函数体求值一次 ─────────────────────────
// 打包目录放系统临时目录：本套件可能被人在仓库根直接跑，不能往工作树里落产物。
const PKG_ROOT = join(tmpdir(), 'kbpy-pkg-' + process.pid);
rmSync(PKG_ROOT, { recursive: true, force: true });
const { dir: pkgDir } = preparePkg(PKG_ROOT);
const staticMod = await import(pathToFileURL(join(pkgDir, 'lib', 'index.js')).href);
const harness = await hostHarness();
const dynPlugin = await loadHostPlugin(harness);

// 动态半边已于 2026-12-06 退役 → 只验 npm 包实现；这里跳过动态专有断言。
const __retiredGuard = Boolean(dynPlugin && dynPlugin.__retiredDynamicHalf);
if (__retiredGuard) rep.skip('动态半边已退役：跳过动态专有断言（实现统一在 npm-package/lib/index.js）');


const ROOT = mkdtempSync(join(tmpdir(), 'kbpy-'));
const savedEnv = {
  DSH_HOME: process.env.DSH_HOME,
  KB_PYTHON: process.env.KB_PYTHON,
  KB_ASK_TIMEOUT_MS: process.env.KB_ASK_TIMEOUT_MS,
};

/** 一个用例：fixture 同时物化到磁盘（静态半边读真文件）与假 fs map（动态半边）。 */
async function runCase(name, fixture) {
  const home = join(ROOT, name);
  mkdirSync(join(home, 'kb-rag'), { recursive: true });
  const files = {};
  // venv 在 <DSH_HOME>/kb-rag/venv（契约 §3：安装器把 venv 建在 DSH 自己的目录里）
  const venvPath = join(home, 'kb-rag', ...VENV_REL);
  // DSH_HOME：静态半边走 process.env（读完即用），动态半边同理
  process.env.DSH_HOME = home;
  if (fixture.kbPython === undefined) delete process.env.KB_PYTHON;
  else process.env.KB_PYTHON = fixture.kbPython;
  // python.txt
  if (fixture.pythonTxt !== undefined) {
    const p = join(home, 'kb-rag', 'python.txt');
    if (fixture.pythonTxt === 'DIR') {
      mkdirSync(p, { recursive: true });
      files[norm(p)] = { __isDirectory: true };
    } else {
      writeFileSync(p, fixture.pythonTxt, 'utf8');
      files[norm(p)] = fixture.pythonTxt;
      files[p] = fixture.pythonTxt;
    }
  }
  // venv
  if (fixture.venv === true) {
    mkdirSync(join(venvPath, '..'), { recursive: true });
    writeFileSync(venvPath, 'fake exe', 'utf8');
    files[norm(venvPath)] = 'fake exe';
    files[venvPath] = 'fake exe';
  }

  // ① 静态半边：apply() 会立刻跑依赖探测（子进程 python -c …），argv[0] 就是解析结果
  const sSub = makeSub(fixture.which);
  const s = makeStaticCtx(sSub.service, fixture.jobs ? makeJobs().service : undefined);
  staticMod.apply(s.ctx);
  await waitFor(() => sSub.spawns.length > 0, 1500);
  const sProbe = sSub.spawns.find((a) => a[1] === '-c');
  const staticPick = sProbe ? sProbe[0] : '(no spawn)';

  // ② 动态半边：checkPythonDeps 同样在 apply() 里跑一次探测
  const dSub = makeSub(fixture.which);
  const dFs = fixture.fsMissing === true ? undefined : makeFs(files, fixture.fsDenied === true);
  const d = makeDynCtx(dSub.service, dFs);
  dynPlugin.apply(d.ctx);
  await waitFor(() => dSub.spawns.length > 0, 1500);
  const dProbe = dSub.spawns.find((a) => a[1] === '-c');
  const dynPick = dProbe ? dProbe[0] : '(no spawn)';

  return { home, venvPath, staticPick, dynPick, sSub, dSub, s, d };
}

/** 一个用例的标准断言：两半各自命中期望项，且互相对齐。 */
function checkCase(label, got, expected) {
  const want = norm(expected);
  rep.check(label + ' · 静态半边', norm(got.staticPick) === want,
    'got=' + norm(got.staticPick) + ' want=' + want);
  rep.check(label + ' · 动态半边', norm(got.dynPick) === want,
    'got=' + norm(got.dynPick) + ' want=' + want);
  rep.check(label + ' · 两半一致', norm(got.staticPick) === norm(got.dynPick),
    norm(got.staticPick) + ' vs ' + norm(got.dynPick));
}

// ── ① KB_PYTHON 优先于一切 ───────────────────────────────────────────────────
{
  const r = await runCase('c1-env', {
    kbPython: join(ROOT, 'x', 'py-from-env.exe'),
    pythonTxt: join(ROOT, 'x', 'py-from-file.exe') + '\nignored-second-line\n',
    venv: true,
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
  });
  checkCase('① KB_PYTHON 最优先', r, join(ROOT, 'x', 'py-from-env.exe'));
}

// ── ② KB_PYTHON 只有空白 → 视为没设，落到 python.txt 首行（第二行必须被忽略）──────
{
  const first = join(ROOT, 'x', 'py-from-file.exe');
  const r = await runCase('c2-file', {
    kbPython: '   ',
    pythonTxt: first + '\n' + join(ROOT, 'x', 'must-be-ignored.exe') + '\n',
    venv: true,
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
  });
  checkCase('② python.txt 首行（空白 KB_PYTHON 视为未设）', r, first);
  rep.check('② 第二行不参与解析', norm(r.staticPick).indexOf('must-be-ignored') < 0,
    norm(r.staticPick));
}

// ── ③ 没有 env / python.txt → venv（Windows Scripts/python.exe，POSIX bin/python）──
{
  const r = await runCase('c3-venv', {
    venv: true,
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
  });
  checkCase('③ venv 解释器', r, r.venvPath);
}

// ── ④ venv 不存在 → subprocess.resolveExecutable("python") ──────────────────────
{
  const r = await runCase('c4-which', {
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
  });
  checkCase('④ resolveExecutable 结果', r, join(ROOT, 'x', 'py-from-path.exe'));
}

// ── ⑤ 什么都解析不到 → 裸 "python"（不许抛，也不许返回空串）──────────────────────
{
  const r = await runCase('c5-bare', { which: { throws: true } });
  checkCase('⑤ 兜底裸 python', r, 'python');
}

// ── ⑥ 降级：python.txt 是个目录（读必失败）+ venv 不存在 → 继续降级到 which ────────
{
  const r = await runCase('c6-degrade', {
    pythonTxt: 'DIR',
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
  });
  checkCase('⑥ python.txt 读失败静默降级', r, join(ROOT, 'x', 'py-from-path.exe'));
}

// ── ⑦ 动态半边没有 fs 服务：不许阻塞注册，解析退到 which ─────────────────────────
{
  const r = await runCase('c7-no-fs', {
    pythonTxt: join(ROOT, 'x', 'unreadable.exe') + '\n',
    venv: true,
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
    fsMissing: true,
  });
  rep.check('⑦ 无 fs 服务：动态半边退到 resolveExecutable', norm(r.dynPick) === norm(join(ROOT, 'x', 'py-from-path.exe')),
    norm(r.dynPick));
  rep.check('⑦ 无 fs 服务：仍然注册 13 个工具（解析失败不影响注册）', r.d.registered.length === 13,
    r.d.registered.length);
  rep.check('⑦ 无 fs 服务：静态半边不受影响（它走 node fs）', norm(r.staticPick) === norm(join(ROOT, 'x', 'unreadable.exe')),
    norm(r.staticPick));
}

// ── ⑧ 同一解析结果必须贯穿：探测 / 守护进程 / models_download ────────────────────
{
  const r = await runCase('c8-same-python', {
    kbPython: join(ROOT, 'x', 'py-unified.exe'),
    venv: false,
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
    jobs: true,
  });
  const want = norm(join(ROOT, 'x', 'py-unified.exe'));
  // 守护进程：起一次引擎调用（kb_stats → runEngine('stats') → spawnDaemon）
  const stats = r.s.registered.find((t) => t.name === 'kb_stats');
  await stats.execute({}, { agent: { id: 'S1' } });
  await waitFor(() => r.sSub.spawns.some((a) => a.includes('serve')), 1500);
  const serve = r.sSub.spawns.find((a) => a.includes('serve'));
  rep.check('⑧ 守护进程用同一解释器', serve !== undefined && norm(serve[0]) === want,
    serve ? norm(serve[0]) : '(no serve spawn)');

  // models_download 子进程：/kb setup → startModelDownloadJob → 独立子进程
  const kb = r.s.commands[0];
  await kb.handler({ agent: { id: 'S1' }, rawInput: ' setup embed' });
  await waitFor(() => r.sSub.spawns.some((a) => a[2] === 'models_download'), 2000);
  const dl = r.sSub.spawns.find((a) => a[2] === 'models_download');
  rep.check('⑧ models_download 子进程用同一解释器', dl !== undefined && norm(dl[0]) === want,
    dl ? norm(dl[0]) : '(no download spawn)');
  let payload = null;
  try { payload = JSON.parse(dl[3]); } catch (e) { payload = null; }
  rep.check('⑧ models_download payload 带 roles + progress_dir',
    payload !== null && Array.isArray(payload.roles) && typeof payload.progress_dir === 'string',
    dl ? String(dl[3]).slice(0, 120) : '');

  // 动态半边：/kb setup 也必须是独立子进程 + 同一解释器（不占守护进程队列）
  const dkb = r.d.commands[0];
  await dkb.handler({ agent: { id: 'D1' }, rawInput: ' setup embed' });
  await waitFor(() => r.dSub.spawns.some((a) => a[2] === 'models_download'), 2000);
  const ddl = r.dSub.spawns.find((a) => a[2] === 'models_download');
  rep.check('⑧ 动态半边 /kb setup 走独立子进程且用同一解释器',
    ddl !== undefined && norm(ddl[0]) === want, ddl ? norm(ddl[0]) : '(no download spawn)');
  let dpayload = null;
  try { dpayload = JSON.parse(ddl[3]); } catch (e) { dpayload = null; }
  rep.check('⑧ 动态半边 setup payload 带 progress_dir（进度文件落全局目录）',
    dpayload !== null && typeof dpayload.progress_dir === 'string' && dpayload.progress_dir.indexOf('kb-rag') > 0,
    dpayload ? String(dpayload.progress_dir) : '');
}

// ── ⑨ 依赖探测用 find_spec（一次性拿完整缺失清单），与静态半边同一段代码 ──────────
{
  const r = await runCase('c9-probe-code', { which: { path: 'python' } });
  const probe = r.sSub.spawns.find((a) => a[1] === '-c');
  const dprobe = r.dSub.spawns.find((a) => a[1] === '-c');
  const codeOf = (a) => (a && typeof a[2] === 'string' ? a[2] : '');
  rep.check('⑨ 静态半边探测用 importlib.util.find_spec',
    /importlib\.util\.find_spec/.test(codeOf(probe)), codeOf(probe).slice(0, 80));
  rep.check('⑨ 动态半边探测用同一段探测代码', codeOf(probe) === codeOf(dprobe),
    codeOf(dprobe).slice(0, 80));
}

// ── ⑩ 沙箱拒绝读 <DSH_HOME>（工作区之外）：必须与"服务缺失"同样静默降级 ────────────
// 场景：动态半边走 ctx.get('fs') 读 <DSH_HOME>/kb-rag/python.txt，而 DSH_HOME 在工作区之外，
// 被策略拒绝（fs-sandbox 对**读**通常放行、但远程/受限后端可能整体拒绝）。要求：
//   · 解析继续降级到 resolveExecutable —— 不抛、不错用空串；
//   · 12 个工具照常注册（解析失败绝不能升级成"注册不了"）；
//   · 不产生 unhandledRejection（拒绝里抛出的 FsError 必须被 try/catch 吃掉）。
{
  const unhandled = [];
  const onUnhandled = (e) => unhandled.push(String(e && e.message || e));
  process.on('unhandledRejection', onUnhandled);
  const r = await runCase('c10-fs-denied', {
    pythonTxt: join(ROOT, 'x', 'denied-python.exe') + '\n',
    venv: true,
    which: { path: join(ROOT, 'x', 'py-from-path.exe') },
    fsDenied: true,
  });
  await sleep(30);                       // 给异步拒绝一个露头的机会
  process.removeListener('unhandledRejection', onUnhandled);
  rep.check('⑩ 沙箱拒绝读 DSH_HOME：动态半边静默降级到 resolveExecutable',
    norm(r.dynPick) === norm(join(ROOT, 'x', 'py-from-path.exe')), norm(r.dynPick));
  rep.check('⑩ 沙箱拒绝读 DSH_HOME：仍然注册 13 个工具（不阻塞注册）', r.d.registered.length === 13,
    r.d.registered.length);
  rep.check('⑩ 沙箱拒绝读 DSH_HOME：没有 unhandledRejection（拒绝被吃掉而不是抛出去）',
    unhandled.length === 0, unhandled.slice(0, 2).join(' | '));
  rep.check('⑩ 沙箱拒绝读 DSH_HOME：静态半边不受影响（它走 node fs，不经过策略）',
    norm(r.staticPick) === norm(join(ROOT, 'x', 'denied-python.exe')), norm(r.staticPick));
}

// ── ⑪ 提问卡超时默认深度 = quick（两半一致；显式点"深度检索"仍写 deep）────────────
// 口径来源：CHANGELOG 1.8.2 #7「会话默认深度 deep → quick」+ SESSION_DEFAULTS.depth=quick
// + 工具描述里的「quick（默认）」。1.8.2 曾把**超时默认**写成 deep（等于把"用户没答"静默升成
// 每问 +1.9 s 的精排+引文链并持久化进 state.json），1.7.0 收回 quick。
// 手法：KB_ASK_TIMEOUT_MS=1 把 3 分钟压到 1ms；userQuestions.ask 永不 resolve → 走超时回调。
{
  const home = join(ROOT, 'c11-ask-timeout');
  mkdirSync(join(home, 'kb-rag'), { recursive: true });
  process.env.DSH_HOME = home;
  delete process.env.KB_PYTHON;
  process.env.KB_ASK_TIMEOUT_MS = '1';
  const uq = { ask: () => new Promise(() => {}), askTimed: () => new Promise(() => {}) };

  // 静态半边：kb_search → scopeWrapped → loadPersistedDefaults → askScopeOnce → 超时回调
  const sSub = makeSub({ path: 'python' });
  const s = makeStaticCtx(sSub.service, undefined, uq);
  staticMod.apply(s.ctx);
  const sSearch = s.registered.find((t) => t.name === 'kb_search');
  await sSearch.execute({ query: 'q' }, { agent: { id: 'S11' } });
  await sleep(120);
  const sStatus = String((await s.commands[0].handler({ agent: { id: 'S11' }, rawInput: ' status' })).text || '');
  rep.check('⑪ 静态半边：status 不再显示会话深度', !/深度/.test(sStatus),
    (sStatus.split('\n').find((l) => l.indexOf('深度') >= 0) || '').trim());

  // 动态半边：同一条路径（applyScopeAnswer 的超时合成答案）
  const dSub = makeSub({ path: 'python' });
  const d = makeDynCtx(dSub.service, makeFs({}), uq);
  dynPlugin.apply(d.ctx);
  const dSearch = d.registered.find((t) => t.name === 'kb_search');
  await dSearch.execute({ query: 'q' }, { agent: { id: 'D11' } });
  await sleep(120);
  const dStatus = String((await d.commands[0].handler({ agent: { id: 'D11' }, rawInput: ' status' })).text || '');
  rep.check('⑪ 动态半边：status 不再显示会话深度', !/深度/.test(dStatus),
    (dStatus.split('\n').find((l) => l.indexOf('深度') >= 0) || '').trim());

  // 卡上已没有深度题：回传 kb-depth 也不会改会话状态（深度只由每次调用的参数决定）
  const uqAnswer = {
    ask: async () => ({ answers: [{ id: 'kb-depth', selected: ['深度检索（推荐）'] }] }),
    askTimed: async () => ({ answers: [{ id: 'kb-depth', selected: ['深度检索（推荐）'] }] }),
  };
  const s2 = makeStaticCtx(makeSub({ path: 'python' }).service, undefined, uqAnswer);
  staticMod.apply(s2.ctx);
  const s2Search = s2.registered.find((t) => t.name === 'kb_search');
  await s2Search.execute({ query: 'q' }, { agent: { id: 'S12' } });
  await sleep(80);
  const s2Status = String((await s2.commands[0].handler({ agent: { id: 'S12' }, rawInput: ' status' })).text || '');
  rep.check('⑪ 回传 kb-depth 不再改会话状态（status 无深度行）', !/深度/.test(s2Status),
    (s2Status.split('\n').find((l) => l.indexOf('深度') >= 0) || '').trim());

  delete process.env.KB_ASK_TIMEOUT_MS;
}

// ── ⑫ 首装时序：安装器在**会话中途**补写 python.txt，下一次起子进程就该用上 ──────────
// 为什么单独一条：①–⑦ 每个用例都重新 apply 一次插件，等于每次进程重启；真正会咬人的是
// **同一个会话里**先解析失败、随后安装器把 venv 路径写进 python.txt 的那段时间窗。
// 实现声称"裸 python 不缓存，所以补写后不必重启 DSH"（index.js / host.js 的
// pythonPick 注释），这条就是那句话的回归：起点必须是裸 python（PATH 上没有 python 的
// 机器＝真正的"只有 DSH"），补写后 kb_stats 起的守护进程必须换到 python.txt 那个解释器。
{
  const home = join(ROOT, 'c12-install-live');
  mkdirSync(join(home, 'kb-rag'), { recursive: true });
  process.env.DSH_HOME = home;
  delete process.env.KB_PYTHON;
  const files = {};                                  // 假 fs：安装器还没写 python.txt
  const want = join(ROOT, 'x', 'venv-python.exe');

  // 两半都从"裸 python"起步
  const sSub = makeSub({ throws: true });
  const s = makeStaticCtx(sSub.service);
  staticMod.apply(s.ctx);
  await waitFor(() => sSub.spawns.length > 0, 1500);
  const sFirst = (sSub.spawns.find((a) => a[1] === '-c') || [])[0] || '(no spawn)';

  const dSub = makeSub({ throws: true });
  const d = makeDynCtx(dSub.service, makeFs(files));
  dynPlugin.apply(d.ctx);
  await waitFor(() => dSub.spawns.length > 0, 1500);
  const dFirst = (dSub.spawns.find((a) => a[1] === '-c') || [])[0] || '(no spawn)';

  rep.check('⑫ 首装前（无 python.txt / 无 venv / PATH 无 python）→ 两半都是裸 python',
    sFirst === 'python' && dFirst === 'python', sFirst + ' / ' + dFirst);

  // —— 安装器落地：写 <DSH_HOME>/kb-rag/python.txt（静态半边读真文件，动态半边读 fs 服务）——
  const txtPath = join(home, 'kb-rag', 'python.txt');
  writeFileSync(txtPath, want + '\n', 'utf8');
  files[norm(txtPath)] = want + '\n';
  files[txtPath] = want + '\n';

  const sStats = s.registered.find((t) => t.name === 'kb_stats');
  await sStats.execute({}, { agent: { id: 'S13' } });
  await waitFor(() => sSub.spawns.some((a) => a.includes('serve')), 2000);
  const sServe = sSub.spawns.find((a) => a.includes('serve'));

  const dStats = d.registered.find((t) => t.name === 'kb_stats');
  await dStats.execute({}, { agent: { id: 'D13' } });
  await waitFor(() => dSub.spawns.some((a) => a.includes('serve')), 2000);
  const dServe = dSub.spawns.find((a) => a.includes('serve'));

  rep.check('⑫ 静态半边：补写 python.txt 后同一会话即生效（裸 python 不缓存）',
    sServe !== undefined && norm(sServe[0]) === norm(want), sServe ? norm(sServe[0]) : '(no spawn)');
  rep.check('⑫ 动态半边：补写 python.txt 后同一会话即生效（裸 python 不缓存）',
    dServe !== undefined && norm(dServe[0]) === norm(want), dServe ? norm(dServe[0]) : '(no spawn)');
  rep.check('⑫ 补写后两半仍指向同一个解释器',
    sServe !== undefined && dServe !== undefined && norm(sServe[0]) === norm(dServe[0]),
    (sServe ? norm(sServe[0]) : '?') + ' vs ' + (dServe ? norm(dServe[0]) : '?'));
}

// ── ⑫b which 起点：PATH 上有个没装依赖的 python，安装器补写 python.txt 后**下一次 spawn 就要生效** ──
// 这是 test-runner 报告 §7-1 的负向对照换向：缓存条件曾经是 `source !== 'bare'`，于是 `which` 的结果
// 会被缓存 —— 首装时 PATH 上那个"半残" python 会一直用到重启 DSH，安装器写的 python.txt 当次会话白写。
// 现在只缓存 env / python.txt / venv 三种；which / bare 每次重新解析。这条断言就是那个条件的回归。
{
  const home = join(ROOT, 'c12b-which-install');
  mkdirSync(join(home, 'kb-rag'), { recursive: true });
  process.env.DSH_HOME = home;
  delete process.env.KB_PYTHON;
  const pathPython = join(ROOT, 'x', 'path-python.exe');   // PATH 上的"半残"解释器
  const txtPython = join(ROOT, 'x', 'venv-python-late.exe'); // 安装器随后写入 python.txt 的那个
  const files = {};

  const sSub = makeSub({ path: pathPython });
  const s = makeStaticCtx(sSub.service);
  staticMod.apply(s.ctx);
  await waitFor(() => sSub.spawns.length > 0, 1500);
  const sFirst = (sSub.spawns.find((a) => a[1] === '-c') || [])[0] || '(no spawn)';

  const dSub = makeSub({ path: pathPython });
  const d = makeDynCtx(dSub.service, makeFs(files));
  dynPlugin.apply(d.ctx);
  await waitFor(() => dSub.spawns.length > 0, 1500);
  const dFirst = (dSub.spawns.find((a) => a[1] === '-c') || [])[0] || '(no spawn)';

  rep.check('⑫b 起点是 PATH 上的 python（which 命中，不是裸名）',
    norm(sFirst) === norm(pathPython) && norm(dFirst) === norm(pathPython), norm(sFirst) + ' / ' + norm(dFirst));

  // 安装器落地 → 同一会话里再起一次守护进程
  const txtPath = join(home, 'kb-rag', 'python.txt');
  writeFileSync(txtPath, txtPython + '\n', 'utf8');
  files[norm(txtPath)] = txtPython + '\n';
  files[txtPath] = txtPython + '\n';

  const sStats = s.registered.find((t) => t.name === 'kb_stats');
  await sStats.execute({}, { agent: { id: 'S14' } });
  await waitFor(() => sSub.spawns.some((a) => a.includes('serve')), 2000);
  const sServe = sSub.spawns.find((a) => a.includes('serve'));

  const dStats = d.registered.find((t) => t.name === 'kb_stats');
  await dStats.execute({}, { agent: { id: 'D14' } });
  await waitFor(() => dSub.spawns.some((a) => a.includes('serve')), 2000);
  const dServe = dSub.spawns.find((a) => a.includes('serve'));

  rep.check('⑫b 静态半边：which 起点下补写 python.txt，下一次 spawn 即生效（which 不缓存）',
    sServe !== undefined && norm(sServe[0]) === norm(txtPython), sServe ? norm(sServe[0]) : '(no serve spawn)');
  rep.check('⑫b 动态半边：which 起点下补写 python.txt，下一次 spawn 即生效（which 不缓存）',
    dServe !== undefined && norm(dServe[0]) === norm(txtPython), dServe ? norm(dServe[0]) : '(no serve spawn)');
  rep.check('⑫b 两半在同一个 which 起点上仍取到同一个解释器',
    sServe !== undefined && dServe !== undefined && norm(sServe[0]) === norm(dServe[0]),
    (sServe ? norm(sServe[0]) : '?') + ' vs ' + (dServe ? norm(dServe[0]) : '?'));
}

// ── ⑬ 缺依赖信封（契约 §3 第 4 条）：只有 DSH 的机器要知道"用哪个解释器、怎么补、看哪份文档" ──
// 首装最常见的失败不是"找不到 python"，而是"python 在，但没装检索栈"。两半在启动探测时
// 都会打一段信封；用户（和替用户排障的人）只能靠它知道下一步。要求三件事都在：
//   ① 本次实际用的解释器绝对路径（可能来自 KB_PYTHON / python.txt / venv / PATH，用户不知道是哪个）；
//   ② 只有 DSH 的机器的修法：venv + <DSH_HOME>/kb-rag/python.txt（插件优先读它）；
//   ③ 文档落点 docs/INSTALL.md（npm 包里不带 docs/，所以 pip 命令与 venv 两步必须自带可执行）。
{
  const home = join(ROOT, 'c13-deps-envelope');
  mkdirSync(join(home, 'kb-rag'), { recursive: true });
  process.env.DSH_HOME = home;
  const kbPy = join(ROOT, 'x', 'dsh-venv-python.exe');
  process.env.KB_PYTHON = kbPy;                       // 让信封里的解释器是"可辨认的那个"

  const captured = [];
  const origLog = console.log;
  const origErr = console.error;
  const spy = (...a) => { captured.push(a.map(String).join(' ')); };
  let sCount = 0;
  let dCount = 0;
  console.log = spy;
  console.error = spy;
  try {
    const sSub = makeSub({ path: kbPy }, '["pymupdf","faiss-cpu"]\n');
    staticMod.apply(makeStaticCtx(sSub.service).ctx);
    await waitFor(() => captured.some((l) => l.indexOf('dependencies') >= 0), 2500);
    sCount = captured.length;
    const dSub = makeSub({ path: kbPy }, '["pymupdf","faiss-cpu"]\n');
    dynPlugin.apply(makeDynCtx(dSub.service, makeFs({})).ctx);
    await waitFor(() => captured.slice(sCount).some((l) => l.indexOf('dependencies') >= 0), 2500);
    dCount = captured.length;
  } finally {
    console.log = origLog;
    console.error = origErr;
  }

  const halves = [['静态', captured.slice(0, sCount).join('\n')], ['动态', captured.slice(sCount, dCount).join('\n')]];
  for (const [tag, text] of halves) {
    // 每半边各判三件事：解释器路径 / venv+python.txt / 文档落点。合成一段看会互相顶包。
    rep.check('⑬ ' + tag + '半边：缺依赖信封写出本次实际用的解释器',
      norm(text).indexOf(norm(kbPy)) >= 0,
      (text.split('\n').find((l) => l.indexOf('pip install') >= 0) || '').slice(0, 160));
    rep.check('⑬ ' + tag + '半边：缺依赖信封给出只有 DSH 的修法（venv + python.txt）',
      text.indexOf('python.txt') >= 0 && text.indexOf('venv') >= 0, '');
    rep.check('⑬ ' + tag + '半边：缺依赖信封指到 docs/INSTALL.md',
      text.indexOf('docs/INSTALL.md') >= 0, '');
  }
  delete process.env.KB_PYTHON;
}

// ── 收尾：恢复环境变量，删临时目录 ─────────────────────────────────────────────
try {
  if (savedEnv.DSH_HOME === undefined) delete process.env.DSH_HOME; else process.env.DSH_HOME = savedEnv.DSH_HOME;
  if (savedEnv.KB_PYTHON === undefined) delete process.env.KB_PYTHON; else process.env.KB_PYTHON = savedEnv.KB_PYTHON;
  if (savedEnv.KB_ASK_TIMEOUT_MS === undefined) delete process.env.KB_ASK_TIMEOUT_MS;
  else process.env.KB_ASK_TIMEOUT_MS = savedEnv.KB_ASK_TIMEOUT_MS;
  rmSync(ROOT, { recursive: true, force: true });
  rmSync(PKG_ROOT, { recursive: true, force: true });
} catch (e) { /* 清理失败不影响结论 */ }

rep.finish();
