// agents/lib/files.mjs — `install.strategy: "files"` 的文件安装策略。
//
// 为什么需要这条策略：有些宿主**没有插件 CLI**，接入面只有文件：
//   用户级 MCP 配置 + 技能目录。
// 所以这条路径不 materialize（它要求宿主 manifest），而是按 adapter.json 里
// 声明的动作清单直接改文件：
//   files[]     copy-runtime / copy-dir / json-merge
//   verify[]    json-has / file-exists / mcp-handshake
//   uninstall[] json-remove / remove-dir
//
// 三条硬规矩（都是被真机坑出来的）：
//  1) `json-merge` 只动 `path` 指的那一项：用户 mcp.json 里可能有别的 server，深合并后
//     其它键必须原样保留；`json-remove` 同理，只删叶子，父对象即使变空也保留。
//  2) `copy-runtime` 让宿主**自包含**：把 mcp-server/*.py + requirements.txt 拷到
//     <to>/mcp/、kb_engine.py 拷到 <to>/kb_engine.py，于是 engine_client 的
//     `ENGINE = server.py 的上一级 / kb_engine.py` 相对关系成立，不依赖仓库/ npm 缓存路径。
//  3) 写盘一律「先备份 .bak-kbrag（只一次）→ 写 .tmp-<pid>-<rand> → 原子 rename」；
//     解析不了的目标 JSON 一律拒绝写入（宁可什么都不做，也不破坏用户配置）。
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { detectHost, detectNode, detectPython } from "./detect.mjs";
import { describeFailure, run as runHost, tail } from "./hostcli.mjs";
import { isTextFile, readJson, walk } from "./materialize.mjs";
import { smokeMCP } from "./mcpsmoke.mjs";

/** 本策略支持的 kind —— 写错 kind 直接报错，不静默跳过。 */
export const FILE_OPS = ["copy-runtime", "copy-dir", "json-merge"];
export const VERIFY_OPS = ["json-has", "file-exists", "mcp-handshake"];
export const UNINSTALL_OPS = ["json-remove", "remove-dir"];

const SKIP_FILE_RE = /\.pyc$/i;
const BACKUP_SUFFIX = ".bak-kbrag";

export function isFilesStrategy(adapter) {
  return String(adapter?.install?.strategy || "").toLowerCase() === "files";
}

/* ───────────────────────────── 基础工具 ───────────────────────────── */

function has(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** `{{VAR}}` 文本替换；不认识的占位符原样保留（留给残留检查报错）。 */
export function substituteText(text, subs) {
  return String(text ?? "").replace(/\{\{([A-Z0-9_]+)\}\}/g, (match, key) => (has(subs, key) ? String(subs[key]) : match));
}

/** 递归替换 JSON 结构里的字符串（键也替换，方便将来做参数化）。 */
export function deepSubstitute(value, subs) {
  if (typeof value === "string") return substituteText(value, subs);
  if (Array.isArray(value)) return value.map((item) => deepSubstitute(item, subs));
  if (isPlainObject(value)) {
    const out = {};
    for (const [key, val] of Object.entries(value)) out[substituteText(key, subs)] = deepSubstitute(val, subs);
    return out;
  }
  return value;
}

/** `~` → home；`{{HOME}}` 等占位符先替换；相对路径按 cwd 解析。 */
export function expandPath(raw, subs) {
  let text = substituteText(raw, subs);
  if (!text) return "";
  if (text === "~") return os.homedir();
  if (/^~[\\/]/.test(text)) return path.join(os.homedir(), text.slice(2));
  return path.isAbsolute(text) ? path.normalize(text) : path.resolve(text);
}

function splitPath(dotted) {
  return String(dotted || "").split(".").map((part) => part.trim()).filter(Boolean);
}

export function getAt(obj, dotted) {
  let cur = obj;
  for (const key of splitPath(dotted)) {
    if (!isPlainObject(cur) && !Array.isArray(cur)) return undefined;
    cur = cur[key];
  }
  return cur;
}

export function setAt(obj, dotted, value) {
  const keys = splitPath(dotted);
  if (!keys.length) return obj;
  let cur = obj;
  for (let i = 0; i < keys.length - 1; i += 1) {
    const key = keys[i];
    if (!isPlainObject(cur[key])) cur[key] = {};
    cur = cur[key];
  }
  cur[keys[keys.length - 1]] = value;
  return obj;
}

/** 只删叶子；父对象即使变空也保留（契约要求，不替用户收拾结构）。 */
export function deleteAt(obj, dotted) {
  const keys = splitPath(dotted);
  if (!keys.length) return false;
  let cur = obj;
  for (let i = 0; i < keys.length - 1; i += 1) {
    cur = isPlainObject(cur) ? cur[keys[i]] : undefined;
    if (!isPlainObject(cur)) return false;
  }
  const leaf = keys[keys.length - 1];
  if (!isPlainObject(cur) || !has(cur, leaf)) return false;
  delete cur[leaf];
  return true;
}

/** 深合并：对象递归、数组/标量直接覆盖；patch 里没有的键全部保留。 */
export function deepMerge(base, patch) {
  if (isPlainObject(base) && isPlainObject(patch)) {
    const out = { ...base };
    for (const [key, val] of Object.entries(patch)) out[key] = deepMerge(base[key], val);
    return out;
  }
  return patch;
}

/** 语义深比较（不受键顺序影响），用于幂等判定。 */
export function deepEqual(a, b) {
  if (a === b) return true;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, index) => deepEqual(item, b[index]));
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    if (ka.length !== kb.length) return false;
    return ka.every((key) => has(b, key) && deepEqual(a[key], b[key]));
  }
  return false;
}

/** 单行化：宿主 --version 有时是多行，日志里挤成一行。 */
function oneLine(text, max = 90) {
  const flat = String(text ?? "").replace(/\s+/g, " ").trim();
  return flat.length > max ? `${flat.slice(0, max)}…` : flat;
}

function rmrf(target) {
  try {
    fs.rmSync(target, { recursive: true, force: true, maxRetries: 3 });
  } catch { /* 尽力而为 */ }
}

/** 写前备份一次（xxx.json.bak-kbrag），已存在就不再覆盖备份。 */
function backupOnce(file) {
  if (!fs.existsSync(file)) return null;
  const backup = `${file}${BACKUP_SUFFIX}`;
  if (fs.existsSync(backup)) return backup;
  try {
    fs.copyFileSync(file, backup);
    return backup;
  } catch {
    return null;
  }
}

function readTargetJson(file) {
  if (!fs.existsSync(file)) return { exists: false, data: {} };
  const text = fs.readFileSync(file, "utf8");
  try {
    return { exists: true, data: JSON.parse(text.replace(/^\uFEFF/, "")) };
  } catch (err) {
    return { exists: true, data: null, error: err.message };
  }
}

function writeJson(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`, "utf8");
}

/* ───────────────────────────── 计划解析 ───────────────────────────── */

function collectSpecs(adapter) {
  const install = adapter?.install || {};
  return {
    files: Array.isArray(install.files) ? install.files : [],
    verify: Array.isArray(install.verify) ? install.verify : [],
    uninstall: Array.isArray(install.uninstall) ? install.uninstall : [],
  };
}

function baseSubstitutions(ctx) {
  const ui = ctx.adapter?.ui || {};
  return {
    HOME: os.homedir(),
    PYTHON: ctx.python?.executable || "",
    // SERVER_PY 保持"仓库/包里那份"的原义；files 策略的插件指向 RUNTIME_SERVER_PY。
    SERVER_PY: ctx.paths.serverPy || "",
    SERVER_DIR: ctx.paths.serverDir || "",
    RUNTIME_SERVER_PY: "",
    KB_ROOT: ctx.kbRoot || "",
    FORMAT: ctx.format || ui.format || "markdown",
    AGENT: ctx.adapter?.id || ctx.agentId || "",
    AGENT_VERSION: String(ctx.adapter?.version ?? 1),
    PLUGIN_NAME: ctx.paths.pluginName || "",
    KB_MCP_WIDTH: String(ui.width ?? 100),
    KB_MCP_COLOR: ui.color === false ? "0" : "1",
    KB_MCP_APP: ctx.withApp ? "1" : "0",
  };
}

/** MCP App 默认关：--with-app 时给每个 server 的 env 补 KB_MCP_APP=1，否则抹掉。 */
function applyAppFlagToValue(value, withApp) {
  if (!isPlainObject(value)) return value;
  for (const server of Object.values(value)) {
    if (!isPlainObject(server)) continue;
    if (withApp) {
      if (!isPlainObject(server.env)) server.env = {};
      server.env.KB_MCP_APP = "1";
    } else if (isPlainObject(server.env)) {
      delete server.env.KB_MCP_APP;
    }
  }
  return value;
}

/** 合并后对"我们拥有的 server"对齐 KB_MCP_APP 状态。
 *  必须做在合并之后：只在 patch 里删键是删不掉旧文件的（深合并会保留 base 里 patch 没有的键），
 *  不带 --with-app 重跑时会留下上次的 KB_MCP_APP=1。只动 patch 里列出的 server，不碰用户的。 */
function reconcileAppFlag(merged, ourValue, withApp) {
  if (!isPlainObject(merged) || !isPlainObject(ourValue)) return merged;
  for (const name of Object.keys(ourValue)) {
    const server = merged[name];
    if (!isPlainObject(server)) continue;
    if (withApp) {
      if (!isPlainObject(server.env)) server.env = {};
      server.env.KB_MCP_APP = "1";
    } else if (isPlainObject(server.env)) {
      delete server.env.KB_MCP_APP;
    }
  }
  return merged;
}

function resolveOp(op, action, subs, ctx) {
  const kind = String(op?.kind || "");
  const out = { kind, action, raw: op || {} };
  if (op?.target) {
    out.rawTarget = String(op.target);
    out.target = expandPath(op.target, subs);
  }
  if (op?.to) {
    out.rawTo = String(op.to);
    out.to = expandPath(op.to, subs);
  }
  if (op?.path) out.path = String(op.path);
  if (op?.from) out.from = String(op.from);
  // uninstall 的 remove-dir 用 target 声明路径；统一成 to，后续执行只看 op.to。
  if (kind === "remove-dir" && !out.to && out.target) out.to = out.target;
  if (kind === "json-merge") {
    out.value = applyAppFlagToValue(deepSubstitute(op.value || {}, subs), Boolean(ctx.withApp));
  }
  return out;
}

/**
 * 把 adapter.json 的动作清单解析成绝对路径计划（只读）。
 * `{{RUNTIME_SERVER_PY}}` 由第一个 copy-runtime 的 `to` 推出，所以先解析它再解析其它。
 */
export function resolveFileSpecs(ctx) {
  const specs = collectSpecs(ctx.adapter);
  const subs0 = baseSubstitutions(ctx);
  const runtimeOp = specs.files.find((op) => String(op?.kind || "") === "copy-runtime");
  const runtimeTo = runtimeOp?.to ? expandPath(runtimeOp.to, subs0) : "";
  const subs = { ...subs0, RUNTIME_SERVER_PY: runtimeTo ? path.join(runtimeTo, "mcp", "server.py") : "" };
  return {
    subs,
    runtimeTo,
    install: specs.files.map((op) => resolveOp(op, "install", subs, ctx)),
    verify: specs.verify.map((op) => resolveOp(op, "verify", subs, ctx)),
    uninstall: specs.uninstall.map((op) => resolveOp(op, "uninstall", subs, ctx)),
  };
}

function displayPath(op) {
  return op.rawTarget || op.rawTo || op.target || op.to || "";
}

function opLabel(op) {
  const shown = displayPath(op);
  switch (op.kind) {
    case "copy-runtime": return `拷贝运行时 → ${shown}`;
    case "copy-dir": return `拷贝技能 ${op.from} → ${shown}`;
    case "json-merge": return `合并写入 ${shown}（${op.path}）`;
    case "json-has": return `检查 ${shown} 的 ${op.path}`;
    case "file-exists": return `检查文件 ${shown}`;
    case "mcp-handshake": return `MCP 握手 ${shown}（${op.path}）`;
    case "json-remove": return `移除 ${shown} 的 ${op.path}`;
    case "remove-dir": return `删除目录 ${shown}`;
    default: return `${op.kind || "未知操作"} ${shown}`;
  }
}

function metaOf(op) {
  return {
    action: op.action,
    kind: op.kind,
    target: op.rawTarget || op.rawTo || "",
    resolved: op.target || op.to || "",
    ...(op.path ? { jsonPath: op.path } : {}),
  };
}

/** 给 CLI 汇总用的展示路径：files 策略没有物化目录，要报的是"装到哪个文件/目录"。 */
export function describeFilesPaths(ctx) {
  const specs = resolveFileSpecs(ctx);
  const runtimeOp = specs.install.find((op) => op.kind === "copy-runtime");
  const mergeOp = specs.install.find((op) => op.kind === "json-merge");
  const copyOp = specs.install.find((op) => op.kind === "copy-dir");
  return {
    runtimeDir: runtimeOp?.to || "",
    mcpConfig: mergeOp?.target || "",
    skillsDir: copyOp?.to || "",
    enginePath: ctx.paths.enginePath || "",
    kbRoot: ctx.kbRoot,
  };
}

/* ───────────────────────────── 拷贝实现 ───────────────────────────── */

/** 运行时来源：mcp-server/*.py + requirements.txt + kb_engine.py。 */
function runtimePayload(ctx) {
  const runtime = ctx.paths.runtime || {};
  const problems = [];
  const entries = [];
  if (!runtime.mcpDir) {
    problems.push(`找不到 mcp-server 目录（找过：${(runtime.mcpCandidates || []).join("、")}）`);
  } else {
    for (const name of fs.readdirSync(runtime.mcpDir)) {
      if (!/\.py$/i.test(name) && name !== "requirements.txt") continue;
      const src = path.join(runtime.mcpDir, name);
      let stat;
      try {
        stat = fs.statSync(src);
      } catch {
        continue;
      }
      if (!stat.isFile()) continue;
      entries.push({ rel: path.join("mcp", name), src });
    }
    for (const required of ["server.py", "engine_client.py", "availability.py"]) {
      if (!entries.some((e) => path.basename(e.rel) === required)) problems.push(`mcp-server 缺少 ${required}`);
    }
    if (!entries.some((e) => path.basename(e.rel) === "requirements.txt")) {
      problems.push("mcp-server 缺少 requirements.txt");
    }
  }
  if (!runtime.engine) problems.push("找不到 kb_engine.py");
  else entries.push({ rel: "kb_engine.py", src: runtime.engine });
  return { entries, problems };
}

function renderBuffer(file, subs) {
  const raw = fs.readFileSync(file);
  if (!isTextFile(file)) return raw;
  return Buffer.from(substituteText(raw.toString("utf8"), subs), "utf8");
}

function copyDirEntries(fromAbs, subs) {
  const entries = [];
  for (const rel of walk(fromAbs)) {
    if (SKIP_FILE_RE.test(rel)) continue;
    entries.push({ rel, buffer: renderBuffer(path.join(fromAbs, rel), subs) });
  }
  return entries;
}

function treeMatches(to, entries) {
  if (!fs.existsSync(to)) return false;
  const have = walk(to).filter((rel) => !SKIP_FILE_RE.test(rel)).sort();
  const want = entries.map((e) => e.rel).sort();
  if (have.length !== want.length) return false;
  for (let i = 0; i < want.length; i += 1) {
    if (have[i] !== want[i]) return false;
  }
  for (const entry of entries) {
    let buf;
    try {
      buf = fs.readFileSync(path.join(to, entry.rel));
    } catch {
      return false;
    }
    if (!buf.equals(entry.buffer)) return false;
  }
  return true;
}

/** 先写 .tmp-<pid>-<rand> 再原子替换；失败时把旧目录还原。 */
function writeTreeAndSwap(to, entries) {
  const parent = path.dirname(to);
  fs.mkdirSync(parent, { recursive: true });
  const stamp = `${process.pid}-${Date.now().toString(36)}`;
  const base = path.basename(to);
  const tmp = path.join(parent, `.${base}.tmp-${stamp}`);
  const old = path.join(parent, `.${base}.old-${stamp}`);
  rmrf(tmp);
  let movedOld = false;
  try {
    for (const entry of entries) {
      const dest = path.join(tmp, entry.rel);
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, entry.buffer);
    }
    if (fs.existsSync(to)) {
      fs.renameSync(to, old);
      movedOld = true;
    }
    fs.renameSync(tmp, to);
    rmrf(old);
    return { ok: true };
  } catch (err) {
    rmrf(tmp);
    if (movedOld && !fs.existsSync(to) && fs.existsSync(old)) {
      try {
        fs.renameSync(old, to);
      } catch { /* ignore */ }
    }
    return { ok: false, error: err.message };
  }
}

/* ───────────────────────────── 单动作执行（apply / uninstall 共用） ───────────────────────────── */

function runCopyRuntime(op, ctx, specs, force) {
  const payload = runtimePayload(ctx);
  if (payload.problems.length) return { ok: false, problems: payload.problems };
  const entries = payload.entries.map((entry) => ({
    rel: entry.rel,
    buffer: renderBuffer(entry.src, specs.subs),
  }));
  if (!force && treeMatches(op.to, entries)) return { ok: true, skipped: true, count: entries.length };
  const written = writeTreeAndSwap(op.to, entries);
  if (!written.ok) return { ok: false, error: written.error };
  return { ok: true, written: true, count: entries.length };
}

function runCopyDir(op, ctx, specs, force) {
  const fromAbs = path.resolve(ctx.agentsDir, ctx.agentId, op.from);
  if (!fs.existsSync(fromAbs)) return { ok: false, error: `找不到源目录：${fromAbs}` };
  const entries = copyDirEntries(fromAbs, specs.subs);
  if (!force && treeMatches(op.to, entries)) return { ok: true, skipped: true, count: entries.length };
  const written = writeTreeAndSwap(op.to, entries);
  if (!written.ok) return { ok: false, error: written.error };
  return { ok: true, written: true, count: entries.length };
}

function runJsonMerge(op, ctx, force) {
  const target = readTargetJson(op.target);
  if (target.error) {
    return { ok: false, error: `无法解析 ${op.target}：${target.error}（为免破坏用户配置，本次不写入）` };
  }
  const before = getAt(target.data, op.path);
  const merged = reconcileAppFlag(
    deepMerge(isPlainObject(before) ? before : {}, op.value),
    op.value,
    Boolean(ctx.withApp),
  );
  if (target.exists && !force && deepEqual(before, merged)) {
    return { ok: true, skipped: true, target: op.target, path: op.path };
  }
  const next = JSON.parse(JSON.stringify(target.data));
  setAt(next, op.path, merged);
  const backup = backupOnce(op.target);
  writeJson(op.target, next);
  return {
    ok: true,
    written: true,
    created: !target.exists,
    hadValue: before !== undefined,
    backup,
    target: op.target,
    path: op.path,
  };
}

function runJsonHas(op) {
  const target = readTargetJson(op.target);
  if (target.error) return { ok: false, error: `${op.target} 不是合法 JSON：${target.error}` };
  const value = getAt(target.data, op.path);
  if (value === undefined || value === null || value === "") {
    return { ok: false, error: `${op.target} 里没有 ${op.path}` };
  }
  return { ok: true, detail: `${op.path} = ${typeof value === "string" ? value : JSON.stringify(value)}` };
}

function runRemoveDir(op) {
  if (!fs.existsSync(op.to)) return { ok: true, skipped: true };
  rmrf(op.to);
  return { ok: true, removed: true };
}

function runJsonRemove(op) {
  if (!fs.existsSync(op.target)) return { ok: true, skipped: true, reason: "文件不存在" };
  const target = readTargetJson(op.target);
  if (target.error) return { ok: false, error: `无法解析 ${op.target}：${target.error}` };
  const removed = deleteAt(target.data, op.path);
  if (!removed) return { ok: true, skipped: true, reason: "路径不存在" };
  writeJson(op.target, target.data);
  return { ok: true, removed: true };
}

/* ───────────────────────────── MCP 握手 ───────────────────────────── */

async function runHandshake(op, ctx) {
  const target = readTargetJson(op.target);
  if (target.error) return { ok: false, error: `${op.target} 不是合法 JSON：${target.error}` };
  const server = getAt(target.data, op.path);
  if (!isPlainObject(server)) {
    return { ok: false, error: `${op.target} 里没有 ${op.path}（server 配置缺失）` };
  }
  const command = String(server.command || "");
  const args = Array.isArray(server.args) ? server.args.map(String) : [];
  if (!command) return { ok: false, error: `${op.path} 缺少 command` };
  const serverPy = args[0]
    ? (path.isAbsolute(args[0]) ? args[0] : path.resolve(path.dirname(op.target), args[0]))
    : "";
  if (!serverPy) return { ok: false, error: `${op.path} 的 args 为空，无法定位 server.py` };
  const env = isPlainObject(server.env) ? server.env : {};
  const smoke = await smokeMCP({
    python: command,
    serverPy,
    cwd: path.dirname(serverPy),
    kbRoot: env.KB_RAG_ROOT || ctx.kbRoot,
    format: env.KB_MCP_FORMAT || ctx.format,
    timeout: 60000,
    expectedVersion: ctx.expectedVersion || "",
    clientVersion: ctx.expectedVersion || "",
  });
  return { ...smoke, serverPy };
}

/* ───────────────────────────── Python / 依赖 ───────────────────────────── */

/** 与 host-cli 分支同口径：先看 import mcp，缺了才 pip install -r。 */
function hasPythonModule(ctx, moduleName) {
  const code = `import importlib.util,sys;sys.exit(0 if importlib.util.find_spec(${JSON.stringify(moduleName)}) else 1)`;
  return runHost(ctx.python.executable, ["-c", code], {
    ui: ctx.ui, label: "python", timeout: 20000, quiet: true,
  });
}

function stepPython(ctx, { run }) {
  const { ui, options } = ctx;
  const step = ui.step(run ? "Python" : "Python（未执行，仅定位）");
  const python = detectPython({ preferred: options.python, run });
  ctx.python = python;
  if (!python.found) {
    const tried = python.candidates.map((c) => `${c.command}: ${c.reason || "ok"}`).join("；");
    step.fail(`未找到 Python ≥ ${python.minVersion}（试过：${tried}）`, "winget install Python.Python.3.12  或  https://www.python.org/downloads/");
    return { ok: false, exitCode: 1 };
  }
  const label = `${[python.command, ...python.args].join(" ")} → ${python.version || "(dry-run)"} · ${python.executable}`;
  if (run) step.ok(label);
  else step.planned(label);
  return { ok: true };
}

function stepDeps(ctx) {
  const { ui, options, paths } = ctx;
  const step = ui.step("Python 依赖");
  if (options.skipPip) {
    if (hasPythonModule(ctx, "mcp").code === 0) step.skip("--skip-pip：mcp 已就绪");
    else step.warn("--skip-pip：跳过依赖安装，但 import mcp 失败 —— 握手很可能失败");
    return { ok: true };
  }
  if (hasPythonModule(ctx, "mcp").code === 0) {
    step.skip("already installed：mcp 已可导入（跳过 pip）");
    return { ok: true };
  }
  if (!paths.requirementsPath) {
    step.warn("找不到 mcp-server/requirements.txt，跳过依赖安装");
    return { ok: true };
  }
  const res = runHost(ctx.python.executable, ["-m", "pip", "install", "-r", paths.requirementsPath], {
    ui, step, label: "python", timeout: 600000,
  });
  if (res.code !== 0) {
    step.fail(`pip install 失败：${describeFailure(res, 800)}`, `${ctx.python.executable} -m pip install -r "${paths.requirementsPath}"`);
    return { ok: false, exitCode: 1 };
  }
  if (hasPythonModule(ctx, "mcp").code !== 0) {
    step.fail("pip 退出码 0，但 import mcp 仍失败（可能是多解释器）", `${ctx.python.executable} -m pip install -r "${paths.requirementsPath}"`);
    return { ok: false, exitCode: 1 };
  }
  step.ok(`pip install -r requirements.txt 完成 · ${(res.ms / 1000).toFixed(1)}s`);
  return { ok: true };
}

/* ───────────────────────────── plan ───────────────────────────── */

export function planFiles(ctx) {
  const { ui, adapter } = ctx;
  let exitCode = 0;

  const sA = ui.step("适配器");
  sA.ok(`${adapter.displayName} ${adapter.id} · 契约版本 ${adapter.version ?? "?"} · 策略 files`);

  const py = stepPython(ctx, { run: false });
  if (!py.ok) exitCode = py.exitCode;

  const specs = resolveFileSpecs(ctx);

  for (const op of specs.install) {
    const step = ui.step(opLabel(op)).meta(metaOf(op));
    if (!FILE_OPS.includes(op.kind)) {
      step.fail(`未知的 files 操作：${op.kind}`, `只支持 ${FILE_OPS.join(" / ")}`);
      exitCode = Math.max(exitCode, 3);
      continue;
    }
    if (op.kind === "copy-runtime") {
      const payload = runtimePayload(ctx);
      if (payload.problems.length) {
        step.fail(payload.problems.join("；"), "确认仓库/包里的 mcp-server 与 kb_engine.py 完整");
        exitCode = Math.max(exitCode, 3);
      } else {
        step.planned(`将拷 ${payload.entries.length} 个运行时文件（mcp/*.py + requirements.txt + kb_engine.py）→ ${op.to}`);
      }
    } else if (op.kind === "copy-dir") {
      const fromAbs = path.resolve(ctx.agentsDir, ctx.agentId, op.from);
      if (!fs.existsSync(fromAbs)) {
        step.fail(`源目录不存在：${fromAbs}`, "确认适配器模板完整");
        exitCode = Math.max(exitCode, 3);
      } else {
        step.planned(`${walk(fromAbs).length} 个文件 → ${op.to}（文本做占位符替换）`);
      }
    } else {
      const target = readTargetJson(op.target);
      step.planned(`${target.exists ? "已存在，将深合并" : "文件不存在，将新建"}：${op.target}（只动 ${op.path}，其它 server 保留）`);
    }
  }

  for (const op of specs.verify) {
    const step = ui.step(opLabel(op)).meta(metaOf(op));
    if (!VERIFY_OPS.includes(op.kind)) {
      step.fail(`未知的 verify 操作：${op.kind}`, `只支持 ${VERIFY_OPS.join(" / ")}`);
      exitCode = Math.max(exitCode, 3);
      continue;
    }
    step.planned(op.kind === "mcp-handshake"
      ? `将起 stdio 断言工具数 ≥8 且含 kb_search（${op.path}）`
      : `将校验 ${op.target}${op.path ? ` 的 ${op.path}` : ""}`);
  }

  ui.next([
    `确认无误后去掉 --dry-run 真装：node agents/install.mjs --agent ${adapter.id} --yes`,
    "files 策略不需要宿主 CLI；装好目标宿主即可在 GUI 里看到 MCP 与技能",
  ]);
  return { ok: exitCode === 0, exitCode };
}

/* ───────────────────────────── apply ───────────────────────────── */

export async function applyFiles(ctx) {
  const { ui, adapter } = ctx;

  const sA = ui.step("适配器");
  if (ctx.adapterSource === "fallback") sA.warn(`${adapter.displayName} · adapter.json 缺失，使用内置兜底定义`);
  else sA.ok(`${adapter.displayName} ${adapter.id} · 契约版本 ${adapter.version ?? "?"} · 策略 files`);

  const py = stepPython(ctx, { run: true });
  if (!py.ok) return { ok: false, exitCode: py.exitCode };

  const node = detectNode();
  const sNode = ui.step("Node");
  if (node.ok) sNode.ok(`${node.version} · ${node.executable}`);
  else sNode.warn(`Node ${node.version} < 18（npm 包要求 ≥18）`);

  const deps = stepDeps(ctx);
  if (!deps.ok) return { ok: false, exitCode: deps.exitCode };

  const specs = resolveFileSpecs(ctx);
  const force = Boolean(ctx.options.force);

  for (const op of specs.install) {
    const step = ui.step(opLabel(op)).meta(metaOf(op));
    if (op.kind === "copy-runtime") {
      const res = runCopyRuntime(op, ctx, specs, force);
      if (!res.ok) {
        step.fail(res.problems?.join("；") || res.error, "确认 mcp-server/ 与 kb_engine.py 完整后重跑");
        return { ok: false, exitCode: 3 };
      }
      if (res.skipped) step.skip(`already installed：${op.to}（内容一致）`);
      else step.ok(`${res.count} 个文件 → ${op.to}（mcp/*.py + kb_engine.py，自包含）`);
    } else if (op.kind === "copy-dir") {
      const res = runCopyDir(op, ctx, specs, force);
      if (!res.ok) {
        step.fail(res.error, "确认适配器模板完整后重跑");
        return { ok: false, exitCode: 3 };
      }
      if (res.skipped) step.skip(`already installed：${op.to}（内容一致）`);
      else step.ok(`${res.count} 个文件 → ${op.to}`);
    } else if (op.kind === "json-merge") {
      const res = runJsonMerge(op, ctx, force);
      if (!res.ok) {
        step.fail(res.error, `检查 ${op.target} 是否是合法 JSON（可先手工备份再修）`);
        return { ok: false, exitCode: 3 };
      }
      if (res.skipped) step.skip(`already installed：${op.target} 的 ${op.path} 已是目标值`);
      else {
        if (res.backup) step.note(`已备份 ${op.target} → ${res.backup}`);
        step.ok(`${res.created ? "已新建" : res.hadValue ? "已覆盖（原值不同）" : "已写入"} ${op.target} 的 ${op.path}（其它条目保留）`);
      }
    } else {
      step.fail(`未知的 files 操作：${op.kind}`, `只支持 ${FILE_OPS.join(" / ")}`);
      return { ok: false, exitCode: 3 };
    }
  }

  // 校验（json-has / file-exists / mcp-handshake）—— 每个 verify 项一条 step，带 action/kind/target
  let verified = 0;
  for (const op of specs.verify) {
    const step = ui.step(opLabel(op)).meta(metaOf(op));
    if (!VERIFY_OPS.includes(op.kind)) {
      step.fail(`未知的 verify 操作：${op.kind}`, `只支持 ${VERIFY_OPS.join(" / ")}`);
      return { ok: false, exitCode: 3 };
    }
    if (op.kind === "mcp-handshake") {
      const res = await runHandshake(op, ctx);
      if (!res.ok) {
        step.fail(`MCP 握手失败：${res.error || "未知原因"}`, `检查 ${op.target} 里 ${op.path} 的 command/args 与 python 依赖`);
        if (res.stderrTail) for (const line of String(res.stderrTail).split(/\r?\n/).slice(-10)) step.note(line);
        return { ok: false, exitCode: 3 };
      }
      step.ok(`${res.toolCount} 个工具 · 协议 ${res.protocolVersion} · ${res.elapsedMs}ms（${path.basename(res.serverPy)}）`);
      for (const warning of res.contractWarnings || []) ui.warn(`MCP 契约：${warning}`);
      verified += 1;
    } else if (op.kind === "file-exists") {
      if (!fs.existsSync(op.target)) {
        step.fail(`文件不存在：${op.target}`, `重装：node agents/install.mjs --agent ${adapter.id} --yes --force`);
        return { ok: false, exitCode: 3 };
      }
      step.ok(op.target);
      verified += 1;
    } else {
      const res = runJsonHas(op);
      if (!res.ok) {
        step.fail(`校验失败：${res.error}`, `重装：node agents/install.mjs --agent ${adapter.id} --yes --force`);
        return { ok: false, exitCode: 3 };
      }
      step.ok(res.detail);
      verified += 1;
    }
  }

  const sV = ui.step("校验汇总");
  sV.ok(`${verified} 项校验通过（json-has / file-exists / mcp-handshake）`);

  ui.next([
    `重开目标宿主（或在 MCP 设置里刷新），MCP 面板应出现 kb-rag；技能路径见 adapter.json`,
    `改了 files 动作后想强制重写：node agents/install.mjs --agent ${adapter.id} --yes --force`,
    `知识库目录：${ctx.kbRoot}`,
  ]);
  return { ok: true, exitCode: 0 };
}

/* ───────────────────────────── uninstall ───────────────────────────── */

export function uninstallFiles(ctx) {
  const { ui, adapter } = ctx;
  const specs = resolveFileSpecs(ctx);

  const sA = ui.step("适配器");
  sA.ok(`${adapter.displayName} ${adapter.id} · 策略 files`);

  for (const op of specs.uninstall) {
    const step = ui.step(opLabel(op)).meta(metaOf(op));
    if (op.kind === "json-remove") {
      const res = runJsonRemove(op);
      if (!res.ok) {
        step.fail(res.error, `检查 ${op.target}`);
        return { ok: false, exitCode: 3 };
      }
      if (res.skipped) step.skip(`already removed：${op.target}（${res.reason}）`);
      else step.ok(`已从 ${op.target} 删除 ${op.path}（其它条目保留，空对象不删）`);
    } else if (op.kind === "remove-dir") {
      const res = runRemoveDir(op);
      if (!res.ok) {
        step.fail(res.error || "删除失败", `手动删除：${op.to}`);
        return { ok: false, exitCode: 3 };
      }
      if (res.skipped) step.skip(`already removed：${op.to} 不存在`);
      else step.ok(`已删除 ${op.to}`);
    } else {
      step.fail(`未知的 uninstall 操作：${op.kind}`, `只支持 ${UNINSTALL_OPS.join(" / ")}`);
      return { ok: false, exitCode: 3 };
    }
  }

  const sKb = ui.step("知识库");
  sKb.skip(`${ctx.kbRoot}（${fs.existsSync(ctx.kbRoot) ? "保留，卸载不动知识库" : "不存在"}）`);

  ui.next([
    `核对：${adapter.install?.files?.[1]?.target || "宿主配置文件"} 里应只剩你自己的 server`,
    "知识库数据未动；宿主应用本身不在卸载范围",
  ]);
  return { ok: true, exitCode: 0 };
}

/* ───────────────────────────── doctor ───────────────────────────── */

export async function doctorFiles(ctx) {
  const { ui, adapter } = ctx;
  let failures = 0;
  const check = (name, status, detail, hint) => {
    if (status === "fail") failures += 1;
    return ui.check(name, status, detail, hint);
  };

  check("适配器", ctx.adapterSource === "file" ? "ok" : "warn",
    `${adapter.displayName} ${adapter.id} · 适配器版本 ${adapter.version ?? "?"} · 策略 files · ${ctx.adapterPath}`);

  const python = detectPython({ preferred: ctx.options.python, run: true });
  ctx.python = python;
  if (!python.found) {
    check("Python", "fail", `未找到 Python ≥ ${python.minVersion}（试过 ${python.candidates.map((c) => c.command).join("、")}）`,
      "winget install Python.Python.3.12");
  } else {
    check("Python", "ok", `${[python.command, ...python.args].join(" ")} → ${python.version} · ${python.executable}`);
  }

  if (ctx.python?.found) {
    const probe = hasPythonModule(ctx, "mcp");
    check("Python 依赖（mcp）", probe.code === 0 ? "ok" : "fail",
      probe.code === 0 ? "import mcp 可用" : "import mcp 失败（MCP 服务起不来）",
      probe.code === 0 ? undefined : `${ctx.python.executable} -m pip install -r "${ctx.paths.requirementsPath || "mcp-server/requirements.txt"}"`);
  } else {
    check("Python 依赖（mcp）", "skip", "Python 缺失，跳过");
  }

  check("引擎 kb_engine.py", ctx.paths.enginePath ? "ok" : "fail",
    ctx.paths.enginePath || `未找到（找过：${(ctx.paths.runtime?.engineCandidates || []).join("、")}）`);

  const node = detectNode();
  check("Node", node.ok ? "ok" : "warn", `${node.version} · ${node.executable}`);

  // GUI 宿主：CLI 可有可无，files 策略不依赖它
  const host = detectHost(adapter.detect || {}, { run: true });
  const hostName = (adapter.detect?.commands || ["host"])[0];
  if (!host.found) {
    check(`宿主 CLI（${hostName}）`, "warn", `未找到 ${hostName}（GUI 宿主，files 策略不依赖 CLI）`);
  } else if (!host.meetsMin) {
    check(`宿主 CLI（${hostName}）`, "warn", `${oneLine(host.rawVersion)} < ${adapter.detect?.minVersion || "—"}（仅提示）`);
  } else {
    check(`宿主 CLI（${hostName}）`, "ok", `${oneLine(host.rawVersion)} · ${host.executable}`);
  }

  const specs = resolveFileSpecs(ctx);

  // files 动作现状
  for (const op of specs.install) {
    if (op.kind === "copy-runtime" || op.kind === "copy-dir") {
      const dir = op.to;
      const exists = fs.existsSync(dir);
      const files = exists ? walk(dir).filter((rel) => !SKIP_FILE_RE.test(rel)) : [];
      const required = op.kind === "copy-runtime"
        ? ["mcp/server.py", "mcp/engine_client.py", "kb_engine.py"]
        : ["SKILL.md"];
      const missing = required.filter((rel) => !files.includes(rel.split("/").join(path.sep)));
      check(op.kind === "copy-runtime" ? "运行时目录" : "技能目录",
        !exists ? "warn" : missing.length ? "fail" : "ok",
        !exists ? `${dir} 不存在（还没装过）` : missing.length ? `缺少 ${missing.join("、")}` : `${dir}（${files.length} 个文件）`,
        !exists ? `node agents/install.mjs --agent ${adapter.id} --yes` : missing.length ? `重装：node agents/install.mjs --agent ${adapter.id} --yes --force` : undefined);
    } else if (op.kind === "json-merge") {
      const target = readTargetJson(op.target);
      const value = target.error ? undefined : getAt(target.data, op.path);
      const present = value !== undefined && value !== null;
      const serverKey = Object.keys(op.value || {})[0] || "";
      const hasServer = present && serverKey ? getAt(target.data, `${op.path}.${serverKey}`) !== undefined : present;
      check("MCP 配置", target.error ? "fail" : !target.exists ? "warn" : hasServer ? "ok" : "warn",
        target.error ? `${op.target} 不是合法 JSON：${target.error}`
          : !target.exists ? `${op.target} 不存在（还没装过）`
            : hasServer ? `${op.target} 已含 ${op.path}.${serverKey}` : `${op.target} 里没有 ${op.path}.${serverKey}`,
        hasServer ? undefined : `node agents/install.mjs --agent ${adapter.id} --yes`);
    }
  }

  // verify 项
  for (const op of specs.verify) {
    if (op.kind === "json-has") {
      const res = runJsonHas(op);
      check(`json-has ${op.path}`, res.ok ? "ok" : "warn", res.ok ? res.detail : res.error,
        res.ok ? undefined : `node agents/install.mjs --agent ${adapter.id} --yes`);
    } else if (op.kind === "file-exists") {
      const exists = fs.existsSync(op.target);
      check(`文件 ${op.rawTarget || op.target}`, exists ? "ok" : "warn",
        exists ? op.target : `${op.target} 不存在`,
        exists ? undefined : `node agents/install.mjs --agent ${adapter.id} --yes`);
    } else if (op.kind === "mcp-handshake") {
      const res = await runHandshake(op, ctx);
      check("MCP 握手", res.ok ? "ok" : "warn",
        res.ok ? `${res.toolCount} 个工具 · 协议 ${res.protocolVersion} · ${res.elapsedMs}ms`
          : `${res.error}${res.stderrTail ? ` · stderr: ${tail(res.stderrTail, 300)}` : ""}`,
        res.ok ? undefined : `检查 ${op.target} 与 python 依赖；重装：node agents/install.mjs --agent ${adapter.id} --yes --force`);
    }
  }

  // MCP App 状态（读宿主配置里的 env）
  const mergeOp = specs.install.find((op) => op.kind === "json-merge");
  if (mergeOp) {
    const target = readTargetJson(mergeOp.target);
    const servers = target.error ? {} : (getAt(target.data, mergeOp.path) || {});
    const anyApp = Object.values(servers).some((server) => String(server?.env?.KB_MCP_APP || "") === "1");
    check("MCP App", anyApp ? "ok" : "warn", anyApp ? "已启用" : "未启用（--with-app 可启用）");
  }

  check("知识库目录", fs.existsSync(ctx.kbRoot) ? "ok" : "warn",
    `${ctx.kbRoot}${fs.existsSync(ctx.kbRoot) ? "" : "（不存在，首次入库时创建）"}`);

  ui.next(failures
    ? [`按上面每条的 → 提示修复后重跑：node agents/install.mjs --agent ${adapter.id} --doctor`]
    : [
      `安装/修复：node agents/install.mjs --agent ${adapter.id} --yes`,
      `改了 files 动作后强制重写：node agents/install.mjs --agent ${adapter.id} --yes --force`,
    ]);
  return { ok: failures === 0, exitCode: failures === 0 ? 0 : 1 };
}
