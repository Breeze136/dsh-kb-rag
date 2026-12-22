#!/usr/bin/env node
// agents/install.mjs — kb-rag 多 agent 适配层的唯一入口（README §5 的 CLI 契约）。
//
//   node agents/install.mjs --agent codex --dry-run     # 只打印计划
//   node agents/install.mjs --agent codex --yes         # 真装（依赖→冒烟→物化→市场→插件→校验）
//   node agents/install.mjs --agent codex --doctor      # 体检
//   node agents/install.mjs --agent codex --uninstall   # 撤销插件与市场（不动知识库）
//   node agents/install.mjs --list                      # 列出适配器
//
// 为什么解析要"吞掉一个 install/setup 位置参数"：npm 包挂的是
//   bin: { "dsh-kb-rag": "./agents/install.mjs" }
// 用户会写 `npx dsh-kb-rag install --agent codex`，也可能写 `npx dsh-kb-rag --agent codex`。
// 两种都得能用；除了 install/setup 之外的裸参数一律当参数错误（exit 2），免得打错字静默装错东西。
//
// 退出码（契约）：0 成功 / 1 用户环境不满足 / 2 参数错误 / 3 宿主命令或产物失败。
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import readline from "node:readline";
import process from "node:process";
import { fileURLToPath } from "node:url";

import * as adapterLib from "./lib/adapter.mjs";
import { readJson } from "./lib/materialize.mjs";
import { describeFilesPaths, isFilesStrategy } from "./lib/files.mjs";
import { createUi } from "./lib/ui.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const AGENTS_DIR = HERE;
const PKG_ROOT = path.dirname(HERE);
// 仓库开发态：包根是仓库根（根 package.json 的 version 是 0.0.0），真实版本在
// npm-package/package.json；npm 安装态：包根自己就是 dsh-kb-rag（version 与产品版本一致）。
const INSTALLER_VERSION = readJson(path.join(PKG_ROOT, "npm-package", "package.json"))?.version
  || readJson(path.join(PKG_ROOT, "package.json"))?.version
  || "0.0.0";

const USAGE = `kb-rag 安装器（多 agent 适配层 · 契约见 agents/README.md §5）

用法:
  node agents/install.mjs --agent codex [--yes]        一键安装（依赖 → 冒烟 → 物化 → 市场 → 插件 → 校验）
  node agents/install.mjs --agent codex --dry-run      只打印计划：不写任何文件、不执行任何宿主命令
  node agents/install.mjs --agent codex --json         机器可读结果（stdout 只有一个 JSON 对象）
  node agents/install.mjs --agent codex --doctor       体检：python / 依赖 / 引擎 / 宿主 / 物化 / 插件状态
  node agents/install.mjs --agent codex --uninstall    撤销插件与市场（不动知识库）
  node agents/install.mjs --list                       列出 registry.json 里的适配器

选项:
  --agent <id>       目标适配器（默认 codex）
  --python <path>    指定解释器（默认探测 py -3 / python / python3，要求 ≥3.9）
  --kb-root <path>   知识库目录（默认按共享 config.json / $KB_RAG_ROOT 解析；旧 ~/.kb-rag 需显式指定）
  --skip-pip         跳过 pip install（依赖已就绪时更快）
  --with-paper       另装 kb-paper 论文流水线依赖（PyYAML + python-docx，约 4.3 MB；
                     默认不装 —— 只做检索/问答不需要。装不上只警告，不影响检索）
  --models           预下载嵌入/精排模型（embed 95MB + rerank 1.1GB；默认不预下载，
                     首次检索时自动下载。受限网络先设 KB_HF_MIRROR_FIRST=1）
  --with-app          启用 MCP App 卡片（写 KB_MCP_APP=1；默认关，因为宿主能不能渲染无法离线验证）
  --force             强制重装：插件/市场先卸再装（改了适配器模板后必须用它，宿主按版本号缓存插件）
  --format <fmt>     覆盖注入给 MCP 的 KB_MCP_FORMAT（默认取 adapter.json 的 ui.format）
  --dry-run          只打印计划
  --json             输出单个 JSON 对象
  --yes, -y          免交互（非 TTY 环境本来就不会问）
  --uninstall        卸载
  --doctor           体检
  --list             列出适配器
  -h, --help         帮助
  -v, --version      版本

退出码: 0 成功 · 1 环境不满足（python/依赖/宿主） · 2 参数错误 · 3 宿主命令或产物失败`;

class UsageError extends Error {}

function takeValue(argv, index, flag) {
  const value = argv[index + 1];
  if (value == null || value.startsWith("--")) throw new UsageError(`${flag} 需要一个值`);
  return value;
}

/** 解析参数；返回 { mode, agentId, ... }。任何不认识的参数都抛 UsageError（→ exit 2）。 */
export function parseArgs(argv) {
  const options = {
    mode: "",
    agentId: "codex",
    python: "",
    kbRoot: "",
    skipPip: false,
    withPaper: false,
    models: false,
    withApp: false,
    force: false,
    dryRun: false,
    json: false,
    yes: false,
    format: "",
    help: false,
    version: false,
    uninstall: false,
    doctor: false,
    list: false,
  };
  const positionals = [];

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    switch (arg) {
      case "install":
      case "setup":
        // npm bin 形态：`dsh-kb-rag install ...`；与默认行为等价，只吞掉这一层词。
        positionals.push(arg);
        break;
      case "--agent": options.agentId = takeValue(argv, i, arg); i += 1; break;
      case "--python": options.python = takeValue(argv, i, arg); i += 1; break;
      case "--kb-root": options.kbRoot = takeValue(argv, i, arg); i += 1; break;
      case "--format": options.format = takeValue(argv, i, arg); i += 1; break;
      case "--skip-pip": options.skipPip = true; break;
      case "--with-paper": options.withPaper = true; break;
      case "--models": options.models = true; break;
      case "--with-app": options.withApp = true; break;
      case "--force": options.force = true; break;
      case "--dry-run": options.dryRun = true; break;
      case "--json": options.json = true; break;
      case "--yes": case "-y": options.yes = true; break;
      case "--uninstall": options.uninstall = true; break;
      case "--doctor": options.doctor = true; break;
      case "--list": options.list = true; break;
      case "-h": case "--help": options.help = true; break;
      case "-v": case "--version": options.version = true; break;
      default:
        if (arg.startsWith("-")) throw new UsageError(`未知参数：${arg}`);
        positionals.push(arg);
    }
  }

  // 只允许 install/setup 作为位置参数；其它裸词（比如把 --agent 写成 agent）应当报错而不是被忽略。
  const unknown = positionals.filter((p) => p !== "install" && p !== "setup");
  if (unknown.length) throw new UsageError(`未知位置参数：${unknown.join(" ")}（可选 install / setup）`);

  const modes = [options.list && "list", options.doctor && "doctor", options.uninstall && "uninstall"].filter(Boolean);
  if (modes.length > 1) throw new UsageError(`这些模式不能同时使用：${modes.join(" / ")}`);
  if (options.dryRun && options.uninstall) throw new UsageError("--dry-run 只用于安装预览；卸载请直接跑 --uninstall");
  if (options.dryRun && options.doctor) throw new UsageError("--doctor 本身只读，不需要 --dry-run");
  if (options.force && (options.uninstall || options.doctor || options.list)) {
    throw new UsageError("--force 只用于安装（--uninstall / --doctor / --list 不需要它）");
  }

  options.mode = options.list ? "list"
    : options.doctor ? "doctor"
      : options.uninstall ? "uninstall"
        : options.dryRun ? "dry-run"
          : "install";
  return options;
}

function resolveKbRoot(options) {
  const fromOption = options.kbRoot ? path.resolve(options.kbRoot) : "";
  if (fromOption) return fromOption;
  const fromEnv = process.env.KB_RAG_ROOT ? path.resolve(process.env.KB_RAG_ROOT) : "";
  if (fromEnv) return fromEnv;
  // 1.7.2 起与 DSH/MCP/CLI 共用 config.json；只有真实安装（非 dry-run/doctor）才允许首次写推荐默认。
  let cfgPath = "";
  if (process.env.KB_RAG_CONFIG) cfgPath = path.resolve(process.env.KB_RAG_CONFIG);
  else if (process.platform === "win32") {
    const base = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    cfgPath = path.join(base, "kb-rag", "config.json");
  } else {
    const base = process.env.XDG_CONFIG_HOME ? path.resolve(process.env.XDG_CONFIG_HOME) : path.join(os.homedir(), ".config");
    cfgPath = path.join(base, "kb-rag", "config.json");
  }
  const readCfg = () => {
    try {
      const raw = JSON.parse(String(fs.readFileSync(cfgPath, "utf8")).replace(/^\uFEFF/, ""));
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
      if (raw.version !== undefined && raw.version !== 1) return null;
      return raw;
    } catch { return null; }
  };
  let cfg = readCfg();
  if (cfg && typeof cfg.kb_root === "string" && cfg.kb_root.trim()) return path.resolve(path.dirname(cfgPath), cfg.kb_root.trim());
  if (cfg && typeof cfg.data_root === "string" && cfg.data_root.trim()) return path.join(path.resolve(path.dirname(cfgPath), cfg.data_root.trim()), "kb");
  if (options.mode === "install") {
    const engine = path.join(PKG_ROOT, "kb_engine.py");
    const pythons = [options.python, process.env.KB_PYTHON, "python", "python3"].filter((x) => typeof x === "string" && x.trim());
    for (const py of pythons) {
      try {
        const out = spawnSync(py, [engine, "root", "ensure", "{}"], {
          encoding: "utf8", env: process.env, cwd: os.tmpdir(), windowsHide: true, timeout: 60000,
        });
        if (out.status === 0 && out.stdout) {
          const j = JSON.parse(String(out.stdout).trim().split(/\r?\n/).pop());
          if (j && j.ok && typeof j.kb_root === "string" && j.kb_root) return j.kb_root;
        }
      } catch { /* try next interpreter / legacy fallback */ }
    }
  }
  return path.join(os.homedir(), ".kb-rag");
}

async function confirm(question) {
  if (!process.stdin.isTTY) return { ok: true, note: "非交互环境（stdin 不是 TTY），直接继续" };
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
  const answer = await new Promise((resolve) => rl.question(question, resolve));
  rl.close();
  return { ok: /^y(es)?$/i.test(answer.trim()), note: answer.trim() || "(空)" };
}

function versionsOf(ctx, loaded, pluginVersion) {
  return {
    installer: INSTALLER_VERSION,
    node: process.versions.node,
    python: ctx.python?.version || null,
    host: ctx.host?.rawVersion || null,
    adapter: loaded.adapter?.version != null ? String(loaded.adapter.version) : null,
    plugin: pluginVersion || null,
  };
}

async function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (err) {
    process.stderr.write(`✗ ${err.message}\n\n${USAGE}\n`);
    process.exitCode = 2;
    return;
  }

  if (options.help) {
    process.stdout.write(`${USAGE}\n`);
    process.exitCode = 0;
    return;
  }
  if (options.version) {
    process.stdout.write(`${INSTALLER_VERSION}\n`);
    process.exitCode = 0;
    return;
  }

  const ui = createUi({ json: options.json, dryRun: options.mode === "dry-run", mode: options.mode, agent: options.agentId });

  // --list：不需要适配器上下文，读 registry.json（缺失时按 codex 单条兜底）
  if (options.mode === "list") {
    if (!options.json) ui.head("kb-rag · 适配器清单", `installer ${INSTALLER_VERSION}`);
    const result = adapterLib.listAdapters({ ui, agentsDir: AGENTS_DIR });
    const versions = { installer: INSTALLER_VERSION, node: process.versions.node };
    const output = ui.finish({
      ok: result.ok,
      agent: null,
      paths: { registry: path.join(AGENTS_DIR, "registry.json"), agents: AGENTS_DIR },
      versions,
      extra: { adapters: result.adapters, registry: result.registry },
    });
    process.exitCode = result.exitCode;
    void output;
    return;
  }

  const loaded = adapterLib.loadAdapter({ agentId: options.agentId, agentsDir: AGENTS_DIR });
  if (!loaded.adapter) {
    process.stderr.write(`✗ 未知适配器：${options.agentId}（可用：node agents/install.mjs --list）\n`);
    process.exitCode = 2;
    return;
  }

  const kbRoot = resolveKbRoot(options);
  const paths = adapterLib.resolvePaths({
    agentId: options.agentId,
    agentsDir: AGENTS_DIR,
    adapter: loaded.adapter,
    kbRoot,
  });
  const format = options.format || loaded.adapter.ui?.format || "terminal";
  const ctx = {
    agentId: options.agentId,
    agentsDir: AGENTS_DIR,
    adapter: loaded.adapter,
    adapterSource: loaded.source,
    adapterPath: loaded.path,
    paths,
    options,
    kbRoot,
    format,
    env: process.env,
    withApp: options.withApp,
    force: options.force,
    expectedVersion: INSTALLER_VERSION,
    ui,
    python: null,
    host: null,
    serverPy: { path: paths.serverPy },
  };

  if (!options.json) {
    ui.head(`kb-rag · ${loaded.adapter.displayName || loaded.adapter.id} 安装器`, `installer ${INSTALLER_VERSION} · ${options.mode}`);
    if (loaded.source !== "file") ui.note(`提示：${loaded.path} 不存在，使用内置兜底定义`);
  }

  const pluginVersion = readJson(path.join(paths.pluginDir, ".codex-plugin", "plugin.json"))?.version
    || readJson(path.join(paths.pluginSrc, ".codex-plugin", "plugin.json"))?.version
    || null;

  let result;
  try {
    if (options.mode === "install" || options.mode === "dry-run") {
      if (options.mode === "install" && !options.yes) {
        const answer = await confirm("  即将安装（会 pip install / 写 ~/.codex 配置 / 复制插件目录），继续？[Y/n] ");
        if (!answer.ok) {
          ui.note(`已取消（输入：${answer.note}）`);
          result = { ok: true, exitCode: 0 };
          ui.finish({ ok: true, agent: options.agentId, paths: pathsOf(paths, kbRoot, ctx), versions: versionsOf(ctx, loaded, pluginVersion) });
          process.exitCode = 0;
          return;
        }
        if (!process.stdin.isTTY) ui.note(answer.note);
      }
      result = options.mode === "dry-run" ? adapterLib.plan(ctx) : await adapterLib.apply(ctx);
    } else if (options.mode === "uninstall") {
      result = adapterLib.uninstall(ctx);
    } else {
      result = await adapterLib.doctor(ctx);
    }
  } catch (err) {
    const step = ui.step("未预期的错误");
    step.fail(err && err.message ? err.message : String(err), "把这条错误连同 --json 输出一起反馈");
    result = { ok: false, exitCode: 3 };
  }

  ui.finish({
    ok: Boolean(result && result.ok),
    agent: options.agentId,
    paths: pathsOf(paths, kbRoot, ctx),
    versions: versionsOf(ctx, loaded, pluginVersion),
  });
  process.exitCode = result ? result.exitCode : 3;
}

function pathsOf(paths, kbRoot, ctx) {
  // files 策略没有物化目录/插件目录：报真正落地的那个 mcp.json 与服务运行时目录。
  if (ctx && isFilesStrategy(ctx.adapter)) {
    try {
      return describeFilesPaths(ctx);
    } catch {
      return { kbRoot };
    }
  }
  return {
    materializedDir: paths.marketplaceDir,
    pluginDir: paths.pluginDir,
    serverPy: paths.serverPy || "",
    runtimeDir: paths.runtime?.mcpDir || "",
    enginePath: paths.enginePath || "",
    kbRoot,
    hostConfig: paths.hostConfig,
  };
}

main().catch((err) => {
  process.stderr.write(`✗ 安装器崩溃：${err && err.stack ? err.stack : err}\n`);
  process.exitCode = 3;
});
