// agents/lib/hostcli.mjs — 调宿主命令（codex ...）的唯一出口。
//
// 为什么必须集中到一个出口：
//  1) Windows 上 `codex` 的真实文件是 `codex.cmd`（npm shim）。Node ≥ 18.20 起对 .cmd/.bat
//     直接 spawn 会 EINVAL，必须经 cmd.exe。而 spawn(..., {shell:true}) 只是把参数用空格拼起来
//     （路径里有空格就会断），所以这里用 `windowsVerbatimArguments` + 手工引号，走的正是
//     Python subprocess 验证过的那条路径。实测：路径 `...\Temp\sp ace\probe.cmd` 带空格也能正确
//     收到两个带空格的参数。
//  2) 宿主命令"失败不抛"：codex 返回非 0 是正常业务结果（例如插件未安装），由上层决定是
//     跳过还是报错；这里只把 code/ stdout / stderr / json 交出去。
//  3) `--json` 支持：codex 0.160.1 的 plugin/mcp 子命令都支持 `--json`，但**远程市场告警可能
//     混进 stdout**（`Warning: failed to list remote marketplace plugins: ...`），所以解析要
//     容忍前置杂行，解析失败时保留原始输出，绝不吞错。
//
// 注：Windows .cmd/.bat 的引用（buildInvocation）住在 detect.mjs —— 探测阶段（codex --version）
// 也得走同一套规则，否则会出现"探测说没装，实际装了"的鬼影。这里直接复用，避免两份引用逻辑漂移。
import { spawnSync } from "node:child_process";
import path from "node:path";

import { buildInvocation } from "./detect.mjs";

export { buildInvocation };

/** 人类可读的命令行（用于日志与 JSON 审计，不参与执行）。 */
export function formatCommand(label, args = []) {
  const parts = args.map((a) => (/[\s"]/.test(String(a)) ? `"${a}"` : String(a)));
  return [label, ...parts].join(" ").trim();
}

function tryParse(text) {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

/**
 * 从宿主输出里取出 JSON：允许前面有杂行（远程市场告警），也允许 BOM。
 * 解析不出来返回 null —— 上层据此回退到文本匹配并把原始输出贴给用户。
 */
export function parseJsonOutput(text) {
  const raw = String(text || "").replace(/^\uFEFF/, "").trim();
  if (!raw) return null;
  const direct = tryParse(raw);
  if (direct !== undefined) return direct;
  const start = raw.search(/^[\[{]/m);
  if (start < 0) return null;
  const slice = raw.slice(start);
  const parsed = tryParse(slice);
  if (parsed !== undefined) return parsed;
  const end = Math.max(slice.lastIndexOf("}"), slice.lastIndexOf("]"));
  if (end > 0) {
    const trimmed = tryParse(slice.slice(0, end + 1));
    if (trimmed !== undefined) return trimmed;
  }
  return null;
}

/** 输出尾部（排错时最有用的是最后几行 traceback）。 */
export function tail(text, limit = 2000) {
  const raw = String(text || "").trim();
  if (!raw) return "";
  return raw.length <= limit ? raw : `…${raw.slice(-limit)}`;
}

function ensureJsonFlag(args) {
  return args.includes("--json") ? [...args] : [...args, "--json"];
}

/**
 * 执行宿主命令。
 * @param {string} command 命令名或绝对路径（传 adapter 探测到的 executable 最稳）
 * @param {string[]} args
 * @param {{json?:boolean, timeout?:number, ui?:object, step?:object, label?:string,
 *          cwd?:string, env?:object, input?:string}} opts
 * @returns {{code:number|null, signal:string|null, stdout:string, stderr:string, json:any,
 *            command:string, timedOut:boolean, spawnError:{code:string,message:string}|null, ms:number}}
 */
export function run(command, args = [], opts = {}) {
  const {
    json = false,
    timeout = 120000,
    ui = null,
    step = null,
    label = path.basename(String(command)),
    cwd = "",
    env = null,
    input = undefined,
    quiet = false,
  } = opts;

  const jsonArgs = json ? ensureJsonFlag(args) : [...args];
  const display = formatCommand(label, jsonArgs);
  if (ui) {
    if (step && typeof step.command === "function") step.command(display, { quiet });
    else if (quiet) ui.commands.push(display);
    else if (typeof ui.command === "function") ui.command(display);
  }

  const startedAt = Date.now();
  const spawnOnce = (finalArgs) => {
    const invocation = buildInvocation(command, finalArgs);
    try {
      const res = spawnSync(invocation.file, invocation.args, {
        encoding: "utf8",
        timeout,
        windowsHide: true,
        windowsVerbatimArguments: invocation.verbatim,
        cwd: cwd || undefined,
        env: env ? { ...process.env, ...env } : process.env,
        input,
        maxBuffer: 32 * 1024 * 1024,
      });
      const timedOut = Boolean(res.error && res.error.code === "ETIMEDOUT");
      return {
        code: res.status,
        signal: res.signal || null,
        stdout: `${res.stdout || ""}`,
        stderr: `${res.stderr || ""}`,
        timedOut,
        spawnError: res.error && !timedOut ? { code: res.error.code || "SPAWN_FAILED", message: res.error.message } : null,
      };
    } catch (err) {
      return {
        code: null,
        signal: null,
        stdout: "",
        stderr: "",
        timedOut: false,
        spawnError: { code: err.code || "SPAWN_FAILED", message: err.message },
      };
    }
  };

  let raw = spawnOnce(jsonArgs);
  let jsonFlagDropped = false;
  // 适配器只声明自己的命令参数（Claude 的 marketplace/install 自己带 --json，mcp list 不支持）。
  // 这里乐观地补 --json；只要输出里出现"不认识的选项"就回退到无 --json 重跑一次。
  // 注意：Claude 的 `mcp list --json` 打印 `error: unknown option '--json'` 却 **exit 0**，
  // 所以不能用退出码判定；其他失败也绝不重试（避免重复执行写操作）。
  if (json && looksLikeUnknownFlag(`${raw.stderr}\n${raw.stdout}`)) {
    jsonFlagDropped = true;
    raw = spawnOnce([...args]);
  }

  return {
    ...raw,
    json: json ? parseJsonOutput(raw.stdout) : null,
    command: display,
    jsonFlagDropped,
    ms: Date.now() - startedAt,
  };
}

/** 宿主输出里的"未知选项"指纹：只有这几种才值得回退重试。 */
function looksLikeUnknownFlag(text) {
  return /unexpected argument|unknown (option|flag|argument|subcommand)|unrecognized (option|flag|argument)|no such option|invalid option/i.test(String(text || ""));
}

/** 失败时把最关键的诊断拼成一句话：stderr 尾部优先，其次 stdout 尾部。 */
export function describeFailure(result, limit = 600) {
  if (!result) return "无输出";
  if (result.spawnError) return `无法执行命令（${result.spawnError.code}）：${result.spawnError.message}`;
  if (result.timedOut) return `命令超时（>${Math.round((result.ms || 0) / 1000)}s）`;
  const text = tail(result.stderr || result.stdout, limit);
  return text || `退出码 ${result.code}`;
}
