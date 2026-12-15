// agents/lib/detect.mjs — 环境探测（python / node / 宿主 CLI）。
//
// 设计要点：
//  1) **探测分两档**：`run:false` 只做文件系统 PATH 解析，绝不执行任何进程 —— `--dry-run`
//     要求"零宿主调用"，连 `codex --version` 都不能跑；`run:true` 才会真正 spawn。
//  2) Python 一律返回 `sys.executable` 的**绝对路径**：Codex 拉起 MCP 时 PATH 不保证与用户
//     shell 一致，`.mcp.json` 里写 `python` 极易在 GUI 里 ENOENT。`py -3` 也要落到具体 python.exe。
//  3) Windows 上 `codex` 名字实际匹配的是 `codex.cmd`（npm shim），直接 spawn 会 EINVAL；
//     这里只负责"找到真实文件"，怎么调用由 hostcli.mjs 统一处理。
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** 解析版本号：`codex-cli 0.160.1` / `Python 3.12.7` / `v1.7.0` 都能取出 [0,160,1]。 */
export function parseVersion(text) {
  const m = String(text || "").match(/(\d+)\.(\d+)(?:\.(\d+))?/);
  if (!m) return null;
  return [Number(m[1]), Number(m[2]), Number(m[3] || 0)];
}

/** 语义化比较（只比数字段，预发布标记忽略）：a<b → -1，a==b → 0，a>b → 1。 */
export function compareVersions(a, b) {
  const pa = Array.isArray(a) ? a : parseVersion(a);
  const pb = Array.isArray(b) ? b : parseVersion(b);
  if (!pa || !pb) return 0;
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const x = pa[i] || 0;
    const y = pb[i] || 0;
    if (x !== y) return x < y ? -1 : 1;
  }
  return 0;
}

/**
 * 在 PATH 里找一个可执行文件（纯 fs，不执行）。
 * Windows 按 PATHEXT 顺序展开，所以 `codex` 会命中 `codex.cmd` 而不是 Git Bash 的 sh 脚本。
 */
export function whichSync(command, env = process.env) {
  if (!command) return null;
  if (command.includes("/") || command.includes("\\")) {
    try {
      return fs.statSync(command).isFile() ? path.resolve(command) : null;
    } catch {
      return null;
    }
  }
  const exts = process.platform === "win32"
    ? String(env.PATHEXT || ".COM;.EXE;.BAT;.CMD").split(";").filter(Boolean)
    : [];
  const dirs = String(env.PATH || env.Path || "").split(path.delimiter).filter(Boolean);
  for (const dir of dirs) {
    for (const ext of exts) {
      const candidate = path.join(dir, command + ext);
      try {
        if (fs.statSync(candidate).isFile()) return candidate;
      } catch { /* 不存在就继续 */ }
    }
    // 无扩展名（POSIX 脚本、以及 Windows 上有的工具只放 sh shim）
    try {
      const bare = path.join(dir, command);
      if (fs.statSync(bare).isFile()) return bare;
    } catch { /* ignore */ }
  }
  return null;
}

const PY_PROBE = [
  "-c",
  'import sys,json;print("KB_PROBE="+json.dumps({"version":"%d.%d.%d"%sys.version_info[:3],"executable":sys.executable}))',
];

/** cmd.exe 单参数引用：含空白或 cmd 元字符才加引号。 */
function quoteForCmd(value) {
  const text = String(value);
  return /[\s"&|<>^()!]/.test(text) ? `"${text.replace(/"/g, '\\"')}"` : text;
}

/**
 * 构造实际要 spawn 的东西。Windows 的 .cmd/.bat 必须经 cmd.exe（Node ≥ 18.20 直接 spawn 会 EINVAL），
 * 而 `shell:true` 只是用空格拼参数（路径带空格就断）。所以用 windowsVerbatimArguments + 手工引号，
 * 这跟 Python subprocess 在 Windows 上的做法一致，实测带空格的路径与参数都能正确传递。
 * hostcli.mjs 复用这个函数，保证探测与真实调用走同一套引用规则。
 * @returns {{file:string, args:string[], verbatim:boolean}}
 */
export function buildInvocation(command, args = []) {
  const exe = path.isAbsolute(command) ? command : (whichSync(command) || command);
  if (process.platform === "win32" && /\.(cmd|bat)$/i.test(exe)) {
    // 外层再包一对引号：cmd /s 会剥掉最外一层，剩下的 `"程序路径" 参数...` 才能正确处理空格。
    const line = [exe, ...args].map(quoteForCmd).join(" ");
    return {
      file: process.env.ComSpec || "cmd.exe",
      args: ["/d", "/s", "/c", `"${line}"`],
      verbatim: true,
    };
  }
  return { file: exe, args: [...args], verbatim: false };
}

/** 底层 spawn（不解释 JSON、不打印）——探测阶段专用；带 UI 的调用走 hostcli.run。 */
export function spawnCommand(command, args = [], opts = {}) {
  const invocation = buildInvocation(command, args);
  return spawnSync(invocation.file, invocation.args, {
    encoding: "utf8",
    timeout: opts.timeout ?? 20000,
    windowsHide: true,
    windowsVerbatimArguments: invocation.verbatim,
    env: opts.env || process.env,
    input: opts.input,
    maxBuffer: 32 * 1024 * 1024,
  });
}

/**
 * 安装器写入的解释器（<DSH_HOME>/kb-rag/python.txt，单行绝对路径）。
 * 为什么安装器要认它：DSH 一键安装器把依赖装进 <DSH_HOME>/kb-rag/venv 并把路径写在这里，
 * 插件侧（plugin/host.js）按 KB_PYTHON → python.txt → venv 解析；agent 安装器要是只看 PATH，
 * 同一台机器上就会出现"DSH 用 venv、Codex 用系统 python"（后者常常缺 fitz/faiss）。
 */
function dshHomeOf(env = process.env) {
  return env.DSH_HOME ? path.resolve(env.DSH_HOME) : path.join(os.homedir(), ".dsh");
}

function readPythonTxt(env = process.env) {
  const file = path.join(dshHomeOf(env), "kb-rag", "python.txt");
  try {
    const line = fs.readFileSync(file, "utf8").split(/\r?\n/)[0].trim();
    if (line && fs.existsSync(line)) return line;
  } catch { /* 没有就是没有 */ }
  return null;
}

function venvPython(env = process.env) {
  const dirs = [];
  if (env.KB_RAG_VENV) dirs.push(path.resolve(env.KB_RAG_VENV));
  dirs.push(path.join(dshHomeOf(env), "kb-rag", "venv"));
  // 1.7/1.8 的 Codex 一键安装器把 venv 建在 %LOCALAPPDATA%\kb-rag\python；复用它可以少下一整套依赖。
  if (process.platform === "win32" && env.LOCALAPPDATA) dirs.push(path.join(env.LOCALAPPDATA, "kb-rag", "python"));
  for (const dir of dirs) {
    const candidates = process.platform === "win32"
      ? [path.join(dir, "Scripts", "python.exe")]
      : [path.join(dir, "bin", "python3"), path.join(dir, "bin", "python")];
    for (const candidate of candidates) {
      try {
        if (fs.statSync(candidate).isFile()) return candidate;
      } catch { /* 继续 */ }
    }
  }
  return null;
}

/** Windows 优先 py -3 再 python（py 启动器更可能指向真 CPython，而不是 Microsoft Store 别名）。 */
function pythonCandidates() {
  return process.platform === "win32"
    ? [
      { command: "py", args: ["-3"] },
      { command: "python", args: [] },
      { command: "python3", args: [] },
    ]
    : [
      { command: "python3", args: [] },
      { command: "python", args: [] },
    ];
}

function probePython(exe, baseArgs, timeout = 20000) {
  const res = spawnCommand(exe, [...baseArgs, ...PY_PROBE], {
    timeout,
    env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
  });
  if (res.error) return { ok: false, reason: res.error.code === "ETIMEDOUT" ? "探测超时" : res.error.message };
  const out = `${res.stdout || ""}`;
  const line = out.split(/\r?\n/).find((l) => l.startsWith("KB_PROBE="));
  if (!line) {
    const tail = `${res.stderr || res.stdout || ""}`.trim().split(/\r?\n/).slice(-2).join(" ");
    return { ok: false, reason: tail ? `无法解析版本输出：${tail}` : `退出码 ${res.status}` };
  }
  try {
    const info = JSON.parse(line.slice("KB_PROBE=".length));
    return { ok: true, version: info.version, executable: info.executable };
  } catch (err) {
    return { ok: false, reason: `版本输出解析失败：${err.message}` };
  }
}

/**
 * 探测 Python ≥ 3.9。
 * @param {{preferred?:string, run?:boolean, minVersion?:string}} opts
 * @returns {{found:boolean, command:string|null, args:string[], resolvedPath:string|null,
 *            executable:string|null, version:string|null, candidates:Array, minVersion:string}}
 */
export function detectPython(opts = {}) {
  const { preferred = "", run = true, minVersion = "3.9.0" } = opts;
  const candidates = [];
  const queue = [];
  if (preferred) {
    const resolvedPreferred = whichSync(preferred) || (fs.existsSync(preferred) ? path.resolve(preferred) : null);
    queue.push({ command: preferred, args: [], resolved: resolvedPreferred, from: "--python" });
  }
  // 安装器写下的解释器优先于 PATH（契约 §3 的解析链：KB_PYTHON → python.txt → venv → PATH）。
  // 这样 npx 装 Codex 插件时，用的就是 DSH 一键安装器建好的那个 venv。
  if (process.env.KB_PYTHON) {
    queue.push({ command: process.env.KB_PYTHON, args: [], resolved: whichSync(process.env.KB_PYTHON), from: "KB_PYTHON" });
  }
  const fromTxt = readPythonTxt();
  if (fromTxt) queue.push({ command: fromTxt, args: [], resolved: fromTxt, from: "python.txt" });
  const fromVenv = venvPython();
  if (fromVenv) queue.push({ command: fromVenv, args: [], resolved: fromVenv, from: "venv" });
  for (const cand of pythonCandidates()) {
    queue.push({ ...cand, resolved: whichSync(cand.command), from: "PATH" });
  }

  for (const cand of queue) {
    const label = [cand.command, ...cand.args].join(" ");
    if (!cand.resolved) {
      candidates.push({ command: label, ok: false, reason: "PATH 中未找到" });
      continue;
    }
    if (!run) {
      candidates.push({ command: label, ok: true, unverified: true, resolved: cand.resolved, reason: "dry-run 未执行版本探测" });
      return {
        found: true,
        unverified: true,
        command: cand.command,
        args: cand.args,
        resolvedPath: cand.resolved,
        executable: cand.resolved,
        version: null,
        source: cand.from,
        candidates,
        minVersion,
      };
    }
    const probe = probePython(cand.resolved, cand.args);
    if (!probe.ok) {
      candidates.push({ command: label, ok: false, resolved: cand.resolved, reason: probe.reason });
      continue;
    }
    if (compareVersions(probe.version, minVersion) < 0) {
      candidates.push({ command: label, ok: false, resolved: cand.resolved, version: probe.version, reason: `版本 ${probe.version} < ${minVersion}` });
      continue;
    }
    candidates.push({ command: label, ok: true, resolved: cand.resolved, version: probe.version });
    return {
      found: true,
      command: cand.command,
      args: cand.args,
      resolvedPath: cand.resolved,
      executable: probe.executable || cand.resolved,
      version: probe.version,
      source: cand.from,
      candidates,
      minVersion,
    };
  }

  return { found: false, command: null, args: [], resolvedPath: null, executable: null, version: null, candidates, minVersion };
}

/** Node 版本：安装器自身就跑在 node 上，直接用 process 的信息，不必再 spawn。 */
export function detectNode() {
  const version = process.versions.node || "0.0.0";
  return {
    found: true,
    version,
    executable: process.execPath,
    ok: compareVersions(version, "18.0.0") >= 0,
  };
}

/**
 * 探测宿主 CLI（如 codex）：命令、版本、最低版本闸门、feature 支持。
 * @param {{commands?:string[], versionArgs?:string[], minVersion?:string, features?:string[]}} spec
 * @param {{run?:boolean}} opts run:false 时只解析路径，不执行（dry-run）
 */
export function detectHost(spec = {}, opts = {}) {
  const { run = true } = opts;
  const commands = spec.commands && spec.commands.length ? spec.commands : ["codex"];
  const versionArgs = spec.versionArgs && spec.versionArgs.length ? spec.versionArgs : ["--version"];
  const minVersion = spec.minVersion || "0.0.0";
  const features = spec.features || [];
  const candidates = [];

  for (const command of commands) {
    const resolved = whichSync(command);
    if (!resolved) {
      candidates.push({ command, ok: false, reason: "PATH 中未找到" });
      continue;
    }
    if (!run) {
      candidates.push({ command, ok: true, unverified: true, resolved, reason: "dry-run 未执行" });
      return {
        found: true,
        unverified: true,
        command,
        executable: resolved,
        version: null,
        rawVersion: "",
        minVersion,
        meetsMin: null,
        featureStatus: Object.fromEntries(features.map((f) => [f, { ok: null, detail: "dry-run 未探测" }])),
        candidates,
      };
    }
    const res = spawnCommand(resolved, versionArgs, { timeout: 20000 });
    const rawVersion = `${res.stdout || ""}${res.stderr || ""}`.trim();
    const version = parseVersion(rawVersion);
    if (res.error || res.status !== 0 || !version) {
      candidates.push({ command, ok: false, resolved, reason: res.error ? res.error.message : `退出码 ${res.status} · 输出 ${rawVersion.slice(0, 120) || "(空)"}` });
      continue;
    }
    const meetsMin = compareVersions(version, minVersion) >= 0;
    const featureStatus = {};
    for (const feature of features) {
      const probe = spawnCommand(resolved, [feature, "--help"], { timeout: 20000 });
      featureStatus[feature] = {
        ok: !probe.error && probe.status === 0,
        detail: probe.error ? probe.error.message : `exit ${probe.status}`,
      };
    }
    candidates.push({ command, ok: true, resolved, version: version.join(".") });
    return {
      found: true,
      command,
      executable: resolved,
      version: version.join("."),
      rawVersion,
      minVersion,
      meetsMin,
      featureStatus,
      candidates,
    };
  }

  return {
    found: false,
    command: null,
    executable: null,
    version: null,
    rawVersion: "",
    minVersion,
    meetsMin: false,
    featureStatus: {},
    candidates,
  };
}
