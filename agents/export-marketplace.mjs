#!/usr/bin/env node
// agents/export-marketplace.mjs — 把适配器物化成一个「可以直接发布」的插件市场目录。
//
// 为什么需要它：本地装的路径（`codex plugin marketplace add <本机目录>`）已经能用了，但
// "从插件市场装"还有一层限制——宿主只认**市场根目录**里的清单：
//   · Codex  ：<root>/.agents/plugins/marketplace.json      （实测 /tmp 这种没有清单的目录会报
//              "marketplace root does not contain a supported manifest"）
//   · Claude ：<root>/.claude-plugin/marketplace.json
// 而且插件目录里必须**自带运行时**（mcp/*.py + kb_engine.py），仓库里的 agents/<id>/plugin/ 是
// 故意不带运行时的（单一实现）。所以要么手搓，要么用这个脚本：它复用安装器同一套 materialize，
// 产出一个自包含市场根，推到一个 git 仓库就能 `codex plugin marketplace add owner/repo`。
//
// 用法：
//   node agents/export-marketplace.mjs --agent codex  --out ./dist/codex-marketplace
//   node agents/export-marketplace.mjs --agent claude-code --out ./dist/claude-marketplace
//   node agents/export-marketplace.mjs --agent codex --out ./dist/mkt --format markdown --with-app
//
// 退出码：0 成功 · 1 环境不满足（无 python / 无引擎） · 2 参数错误 · 3 产物不完整
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

import { detectPython } from "./lib/detect.mjs";
import { loadAdapter, resolvePaths } from "./lib/adapter.mjs";
import { MANIFEST_NAME, materialize } from "./lib/materialize.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const AGENTS_DIR = HERE;
const PKG_ROOT = path.dirname(HERE);
const OUT_SCHEMA = 1;

const USAGE = `kb-rag · 导出插件市场目录（给 host 的 marketplace add 用）

用法:
  node agents/export-marketplace.mjs --agent codex --out <dir>
  node agents/export-marketplace.mjs --agent claude-code --out <dir>

选项:
  --agent <id>    适配器（codex / claude-code，默认 codex）
  --out <dir>     输出目录（市场根；已存在且非空时需要 --force）
  --format <fmt>  写进 .mcp.json 的 KB_MCP_FORMAT（默认取 adapter.json 的 ui.format）
  --with-app      注入 KB_MCP_APP=1（启用 MCP App 卡片，默认关）
  --python <path> 指定解释器（默认探测 py -3 / python / python3）
  --force         覆盖已存在的非空输出目录
  --json          只输出一个 JSON 对象
  -h, --help      帮助

产出后：
  本地试装   codex plugin marketplace add <dir>        # 或 claude plugin marketplace add <dir> --json
  发布       git init && git add -A && git commit && git push
             codex plugin marketplace add <owner>/<repo> [--ref main]
`;

function fail(code, message, extra = "") {
  process.stderr.write(`✗ ${message}${extra ? `\n${extra}` : ""}\n`);
  process.exitCode = code;
}

function takeValue(argv, i, flag) {
  const v = argv[i + 1];
  if (!v || v.startsWith("--")) throw new Error(`${flag} 需要一个值`);
  return v;
}

function parseArgs(argv) {
  const options = { agentId: "codex", out: "", format: "", withApp: false, python: "", force: false, json: false, help: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    switch (arg) {
      case "--agent": options.agentId = takeValue(argv, i, arg); i += 1; break;
      case "--out": case "-o": options.out = takeValue(argv, i, arg); i += 1; break;
      case "--format": options.format = takeValue(argv, i, arg); i += 1; break;
      case "--python": options.python = takeValue(argv, i, arg); i += 1; break;
      case "--with-app": options.withApp = true; break;
      case "--force": options.force = true; break;
      case "--json": options.json = true; break;
      case "-h": case "--help": options.help = true; break;
      default:
        if (arg.startsWith("-")) throw new Error(`未知选项：${arg}`);
        throw new Error(`未知位置参数：${arg}`);
    }
  }
  if (!options.help && !options.out) throw new Error("必须给 --out <dir>");
  return options;
}

/** 把 materialize 的临时产物搬到 --out，并去掉安装器自己的私有清单。 */
function publish(stagingMarket, outDir) {
  fs.mkdirSync(outDir, { recursive: true });
  fs.cpSync(stagingMarket, outDir, { recursive: true, force: true });
  for (const junk of [MANIFEST_NAME, "__pycache__"]) {
    const p = path.join(outDir, junk);
    if (fs.existsSync(p)) fs.rmSync(p, { recursive: true, force: true });
  }
  // MCP 运行时会写 __pycache__；市场包里不该有（也避免平台相关的 .pyc 混进 git）。
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name === "__pycache__") fs.rmSync(p, { recursive: true, force: true });
        else walk(p);
      } else if (entry.name.endsWith(".pyc")) {
        fs.rmSync(p, { force: true });
      }
    }
  };
  walk(outDir);
}

function countFiles(dir) {
  let n = 0;
  const walk = (d) => {
    for (const entry of fs.readdirSync(d, { withFileTypes: true })) {
      if (entry.isDirectory()) walk(path.join(d, entry.name));
      else n += 1;
    }
  };
  walk(dir);
  return n;
}

async function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (err) {
    fail(2, err.message, USAGE.trimEnd());
    return;
  }
  if (options.help) {
    process.stdout.write(USAGE);
    return;
  }

  const outDir = path.resolve(options.out);
  if (fs.existsSync(outDir) && fs.readdirSync(outDir).length && !options.force) {
    fail(2, `输出目录非空：${outDir}`, "换个 --out，或加 --force 覆盖");
    return;
  }

  const loaded = loadAdapter({ agentId: options.agentId, agentsDir: AGENTS_DIR });
  if (!loaded.adapter) {
    fail(2, `未知适配器：${options.agentId}`, `可用：${fs.readdirSync(AGENTS_DIR, { withFileTypes: true }).filter((e) => e.isDirectory() && fs.existsSync(path.join(AGENTS_DIR, e.name, "adapter.json"))).map((e) => e.name).join(" / ")}`);
    return;
  }
  const adapter = loaded.adapter;

  const python = detectPython({ preferred: options.python, run: true });
  if (!python.found) {
    fail(1, "找不到可用的 Python（需要 3.9+）", python.candidates.map((c) => `  · ${c.command || c.resolved || "?"}：${c.reason}`).join("\n"));
    return;
  }

  // 用 KB_RAG_AGENT_HOME 把物化重定向到临时目录，产物再搬到 --out：
  // 这样既复用安装器唯一那套 materialize，又不会碰用户真实的安装目录。
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "kbrag-market-"));
  const env = { ...process.env, KB_RAG_AGENT_HOME: base };
  const paths = resolvePaths({ agentId: adapter.id, agentsDir: AGENTS_DIR, adapter, kbRoot: "", env });
  const ctx = {
    agentId: adapter.id,
    agentsDir: AGENTS_DIR,
    adapter,
    env,
    python,
    serverPy: { path: paths.serverPy },
    format: options.format || "",
    withApp: options.withApp,
    dryRun: false,
  };

  let result;
  try {
    result = materialize(ctx);
  } finally {
    /* materialize 失败时也要清理临时根，放在下面统一做 */
  }
  if (!result?.ok) {
    fs.rmSync(base, { recursive: true, force: true });
    fail(3, "物化失败（产物不完整，未导出）", (result?.problems || ["未知原因"]).map((p) => `  · ${p}`).join("\n"));
    return;
  }

  try {
    publish(paths.marketplaceDir, outDir);
  } finally {
    fs.rmSync(base, { recursive: true, force: true });
  }

  const manifestRel = path.relative(paths.marketplaceDir, paths.marketplaceJson);
  // 宿主命令跟着 adapter.detect.commands 走（files 策略宿主没有 plugin 子命令，
  // 早先硬写 codex / claude 会给错命令）。
  const hostCmd = (adapter.detect?.commands || ["codex"])[0];
  const summary = {
    ok: true,
    agent: adapter.id,
    displayName: adapter.displayName,
    out: outDir,
    marketplaceManifest: manifestRel,
    pluginDir: path.join("plugins", paths.pluginName),
    files: countFiles(outDir),
    python: python.executable,
    format: options.format || adapter?.ui?.format || "terminal",
    withApp: Boolean(options.withApp),
    schema: OUT_SCHEMA,
    next: [
      `本地试装：${hostCmd} plugin marketplace add "${outDir}"`,
      "发布：git init && git add -A && git commit -m \"kb-rag marketplace\" && git push",
      `远程安装：${hostCmd} plugin marketplace add <owner>/<repo> --ref main`,
    ],
  };

  if (options.json) {
    process.stdout.write(`${JSON.stringify(summary, null, 2)}\n`);
  } else {
    process.stdout.write([
      `✓ 已导出 ${adapter.displayName} 插件市场 · ${summary.files} 个文件`,
      `  市场根：${outDir}`,
      `  清单：${manifestRel}`,
      `  插件：plugins/${paths.pluginName}（含 mcp/*.py 与 kb_engine.py，自包含）`,
      `  解释器：${python.executable}`,
      `  渲染：${summary.format}${summary.withApp ? " · MCP App 已启用" : " · MCP App 未启用"}`,
      "",
      "下一步：",
      ...summary.next.map((line, i) => `  ${i + 1}) ${line}`),
      "",
    ].join("\n"));
  }
}

main().catch((err) => fail(3, `导出失败：${err?.stack || err}`));
