// node suite 公共助手（下划线开头 → 不被 run.py 当作用例收集）。
//
// 职责：
//   1) 在沙箱里准备一份"可加载的插件包"：把 npm-package/lib/*.js 复制过去，并让
//      `import "@deepseek-ai/dsh-tools"` 能解析。优先用真实 DSH 安装（能发现 API 漂移），
//      找不到就写一个最小 stub（defineTool = 原样返回），保证测试不依赖本机是否装了 DSH。
//   2) 提供 stub ctx（tools/commands/effect/get/timeout）与 report()，把断言按约定格式输出。
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');

const DSH_TOOLS_CANDIDATES = [
  process.env.DSH_TOOLS_PATH,
  join(process.env.APPDATA || '', 'npm/node_modules/@deepseek-ai/dsh/node_modules/@deepseek-ai/dsh-tools'),
  join(process.env.APPDATA || '', 'dsh-desktop/harness/profiles/node_modules/@deepseek-ai/dsh-tools'),
].filter(Boolean);

/** 候选目录是不是一个"能 import 的包"：光有目录不算。
 *  2026-12-07 踩到：全局安装里出现一个**空的** dsh-tools 目录（0 个文件、无 package.json），
 *  existsSync 判真 → junction 指向它 → `import "--dsh-tools/index.js"` 报 ERR_MODULE_NOT_FOUND，
 *  整份 plugin_harness 直接 exit 1（而真实可用的是下一个候选）。判据收紧为：有 package.json，
 *  且 exports 声明了 "." 或 main 指向的文件真实存在。 */
function isLoadablePkg(dir) {
  const pj = join(dir, 'package.json');
  if (!existsSync(pj)) return false;
  try {
    const meta = JSON.parse(readFileSync(pj, 'utf8'));
    const ex = meta.exports;
    if (typeof ex === 'string') return true;
    if (ex && typeof ex === 'object' && ex['.']) return true;
    const main = typeof meta.main === 'string' ? meta.main : 'index.js';
    return existsSync(join(dir, main));
  } catch {
    return false;
  }
}

/** 在 sandbox 里准备插件包目录，返回 { dir, toolsMode }。 */
export function preparePkg(sandbox) {
  const pkgDir = join(sandbox, 'pkg');
  const libDir = join(pkgDir, 'lib');
  mkdirSync(libDir, { recursive: true });
  for (const f of ['index.js', 'guidance.js', 'bundled-skills.js', 'client.js']) {
    const src = join(REPO, 'npm-package', 'lib', f);
    if (existsSync(src)) cpSync(src, join(libDir, f));
  }
  const skillsSrc = join(REPO, 'npm-package', 'skills');
  if (existsSync(skillsSrc)) cpSync(skillsSrc, join(pkgDir, 'skills'), { recursive: true });
  writeFileSync(join(pkgDir, 'package.json'), JSON.stringify({ name: 'pkgtest', private: true, type: 'module' }), 'utf8');

  const scopeDir = join(pkgDir, 'node_modules', '@deepseek-ai');
  mkdirSync(scopeDir, { recursive: true });
  const link = join(scopeDir, 'dsh-tools');
  // 沙箱可复用（同一个 sandbox 路径会被下一轮重新 prepare）：先拆掉上一轮留下的链接/stub。
  // 否则 existsSync(link) 为真，会被误判成“已链到真包”—— 实际加载的是 stub，
  // 结果是 11 条假的“两半定义漂移”（2026-11-29 踩到：stub 缓存目录污染了后续每一轮）。
  rmSync(link, { recursive: true, force: true });
  const real = DSH_TOOLS_CANDIDATES.find(isLoadablePkg);
  if (real) {
    try { symlinkSync(real, link, 'junction'); } catch { /* 失败则落回 stub */ }
    if (existsSync(link)) return { dir: pkgDir, toolsMode: 'real:' + real };
  }
  // stub：defineTool 原样返回（本套件只验证插件自身的注册/渲染/命令逻辑）
  const stub = join(link);
  mkdirSync(stub, { recursive: true });
  writeFileSync(join(stub, 'package.json'),
    JSON.stringify({ name: '@deepseek-ai/dsh-tools', version: '0.0.0-stub', type: 'module', main: 'index.js' }), 'utf8');
  writeFileSync(join(stub, 'index.js'), 'export function defineTool(spec) { return spec; }\n', 'utf8');
  return { dir: pkgDir, toolsMode: 'stub' };
}

/** stub ctx：记录注册的工具/命令，disposer 真正从注册表移除（重新注册要能恢复）。
 *  commands 同时挂在 ctx.commands（静态半边读属性）与 ctx.get('commands')（动态半边走可选查询）；
 *  opts.commands === false 时两处都没有（测"可选服务缺失"的兜底路径）。 */
export function makeCtx(opts = {}) {
  const registered = [];
  const commands = [];
  const registry = opts.commands === false ? undefined : { register(c) { commands.push(c); return () => {}; } };
  const services = {
    subprocess: opts.subprocess || { resolveExecutable: async () => 'python', spawn() { throw new Error('stub: no engine'); } },
    sandboxPolicy: {},
    commands: registry,
    // 可选服务：不传就是"没有"（与真实宿主里 preset 未挂载时一致）。
    ...(opts.jobs !== undefined ? { jobs: opts.jobs } : {}),
    ...(opts.fs !== undefined ? { fs: opts.fs } : {}),
    ...(opts.skills !== undefined ? { skills: opts.skills } : {}),
    ...(opts.systemPrompt !== undefined ? { systemPrompt: opts.systemPrompt } : {}),
  };
  const ctx = {
    get: (n) => services[n],
    inject(deps, callback) {
      if (!Array.isArray(deps) || !deps.every((n) => services[n] !== undefined)) return () => {};
      const d = callback(ctx);
      return typeof d === 'function' ? d : () => {};
    },
    timeout: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 5))),
    tools: { register(t) { registered.push(t); return () => { const i = registered.indexOf(t); if (i >= 0) registered.splice(i, 1); }; } },
    commands: registry,
    effect(fn) { const d = fn(); return typeof d === 'function' ? d : () => {}; },
    on() {},
    logger: console,
  };
  return { ctx, registered, commands };
}

const HOST_RUNNER_GUARD = [
  process.env.DSH_HOST_RUNNER_GUARD,
  join(process.env.APPDATA || '', 'npm/node_modules/@deepseek-ai/dsh/node_modules/@deepseek-ai/dsh-cordis-host-runner/lib/types/guard.js'),
  join(process.env.APPDATA || '', 'dsh-desktop/harness/profiles/node_modules/@deepseek-ai/dsh-cordis-host-runner/lib/types/guard.js'),
].filter(Boolean);

/** 动态半边用的 harness：
 *  能拿到 DSH 的 sandboxDefineTool / sandboxRegisterTool 就用真货（会真正校验 schema、
 *  渲染块、execute 返回值的 JSON 可克隆性，以及"工具必须是 harness.defineTool 的返回值"），
 *  否则退回"原样返回"的 stub —— 测试不依赖本机是否装了 DSH。
 *  返回 { defineTool, registerTool, mode, tried }。 */
export async function hostHarness() {
  const tried = [];
  for (const p of HOST_RUNNER_GUARD) {
    if (!existsSync(p)) { tried.push(p + ' :: 不存在'); continue; }
    try {
      const m = await import(pathToFileURL(p).href);
      if (typeof m.sandboxDefineTool === 'function' && typeof m.sandboxRegisterTool === 'function') {
        return {
          defineTool: (opts) => m.sandboxDefineTool(opts),
          registerTool: (ctx, tool) => m.sandboxRegisterTool(ctx, tool),
          mode: 'real:' + p,
          tried,
        };
      }
      tried.push(p + ' :: 未导出 sandboxDefineTool/sandboxRegisterTool');
    } catch (e) { tried.push(p + ' :: 导入失败 ' + String((e && e.message) || e)); }
  }
  return { defineTool: (spec) => spec, registerTool: (ctx, tool) => ctx.tools.register(tool), mode: 'stub', tried };
}

/** 加载宿主半边实现。
 *  动态半边（plugin/host.js）已于 2026-12-06 退役：那里现在只剩一个空壳 `export {}`。
 *  退役后统一用 npm 包的 cordis 插件（npm-package/lib/index.js，export { apply, inject, name }）。 */
export async function loadHostPlugin(harness) {
  const dynamicPath = join(REPO, 'plugin', 'host.js');
  const body = readFileSync(dynamicPath, 'utf8');
  const retired = /动态半边已退役/.test(body);
  if (retired) {
    const mod = await import(pathToFileURL(join(REPO, 'npm-package', 'lib', 'index.js')).href);
    return { name: mod.name || 'kb-rag', inject: mod.inject || [], apply: mod.apply, __retiredDynamicHalf: true };
  }
  return new Function('harness', body)(harness);
}

/** 收集断言并按约定输出结果行。 */
export function makeReporter() {
  const checks = [];
  return {
    check(label, ok, detail = '') {
      checks.push({ label: String(label), ok: Boolean(ok), detail: String(detail).slice(0, 300) });
      console.log((ok ? '  PASS  ' : '  FAIL  ') + label + (detail ? ' | ' + String(detail).slice(0, 180) : ''));
    },
    skip(reason) {
      console.log('__SUITE_RESULT__ ' + JSON.stringify({ skip: String(reason) }));
      process.exit(0);
    },
    finish() {
      console.log('__SUITE_RESULT__ ' + JSON.stringify({ checks }));
      process.exit(checks.every((c) => c.ok) ? 0 : 1);
    },
    readText(rel) { return readFileSync(join(REPO, rel), 'utf8'); },
  };
}

/** 客户端 bundle 的加载协议：执行脚本时只在页面全局注册工厂。 */
export function loadClientBundle(path) {
  const src = readFileSync(path, 'utf8');
  let handoff = null;
  const fakeWindow = { __ModuleLoader__: { load: (spec) => { handoff = spec; } } };
  new Function('window', src)(fakeWindow);
  return handoff;
}

/** 极简 React 桩：函数组件会被真正调用（等于一次迷你渲染）。
 *
 *  带 hooks 支持：客户端指示条要显示实时状态、要可点击，就必须用 useState/useEffect，
 *  所以桩必须提供它们，否则组件一渲染就 TypeError、整个 suite 直接退出（没有结果标记）。
 *  · useState：返回初值 + 空 setter —— 本桩没有重渲染，第二次渲染由测试自己再调一次组件模拟。
 *  · useEffect：**真的执行一次**（这样被能力检测守卫的分支也能跑到），返回的清理函数丢弃。
 */
export const ReactStub = {
  createElement(type, props, ...children) {
    const p = Object.assign({}, props || {});
    if (children.length > 0) p.children = children.length === 1 ? children[0] : children;
    if (typeof type === 'function') return type(p);
    return { type, props: p, children };
  },
  useState(init) {
    return [typeof init === 'function' ? init() : init, () => {}];
  },
  useEffect(fn) {
    if (typeof fn === 'function') fn();
    return undefined;
  },
};
