// agents/lib/adapter.mjs — plan / apply / uninstall / doctor 四段编排。
//
// 这一层只做"顺序 + 判定"，不碰具体实现：
//   探测 → detect.mjs    宿主命令 → hostcli.mjs    物化 → materialize.mjs    冒烟 → mcpsmoke.mjs
// 每个动作都落成一条 step（name/status/detail），人类模式逐步可见，json 模式原样进结果对象。
//
// 失败处理原则：能给出**可执行**的修复命令就给（装 python / 装 codex / 重跑 pip），
// 而不是只说"失败了"。退出码：1 环境不满足，3 宿主命令或产物失败（README §5）。
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { compareVersions, detectHost, detectNode, detectPython, whichSync } from "./detect.mjs";
import { applyFiles, doctorFiles, isFilesStrategy, planFiles, uninstallFiles } from "./files.mjs";
import { describeFailure, run as runHost, tail } from "./hostcli.mjs";
import {
  MANIFEST_NAME,
  detectManifests,
  findNamed,
  materialize,
  materializedRoot,
  planMaterialize,
  pluginNameOf,
  readJson,
  resolveRuntime,
  resolveServerPy,
  validateMaterialized,
} from "./materialize.mjs";
import { smokeMCP } from "./mcpsmoke.mjs";

/** adapter.json 缺失时的兜底定义（只在打包成员还没交付时用，行为与真实 adapter.json 一致）。 */
export const FALLBACK_ADAPTERS = {
  codex: {
    id: "codex",
    displayName: "Codex",
    status: "verified",
    version: 1,
    detect: { commands: ["codex"], versionArgs: ["--version"], minVersion: "0.160.0", features: ["plugin", "mcp"] },
    install: {
      marketplace: {
        source: "{{MARKETPLACE_DIR}}",
        name: "dsh-kb-rag",
        addArgs: ["plugin", "marketplace", "add", "{{source}}"],
        listArgs: ["plugin", "marketplace", "list"],
      },
      plugin: {
        selector: "kb-rag@dsh-kb-rag",
        addArgs: ["plugin", "add", "{{selector}}"],
        verifyArgs: ["plugin", "list"],
      },
      mcp: { serverName: "kb-rag", verifyArgs: ["mcp", "list"] },
      uninstallArgs: ["plugin", "remove", "kb-rag@dsh-kb-rag"],
      marketplaceRemoveArgs: ["plugin", "marketplace", "remove", "dsh-kb-rag"],
    },
    ui: { capabilities: ["terminal", "mcp-app"], format: "terminal", width: 100, color: true },
    env: { KB_MCP_FORMAT: "{{FORMAT}}", KB_RAG_ROOT: "{{KB_ROOT}}" },
  },
};

/** 读适配器：文件优先，缺失/坏掉时按 id 兜底（codex 有内置定义）。 */
export function loadAdapter({ agentId, agentsDir }) {
  const dir = path.join(agentsDir, agentId);
  const file = path.join(dir, "adapter.json");
  if (fs.existsSync(file)) {
    const adapter = readJson(file);
    if (adapter && adapter.id) return { adapter, dir, path: file, source: "file", error: null };
    const fallback = FALLBACK_ADAPTERS[agentId];
    return {
      adapter: fallback || null,
      dir,
      path: file,
      source: fallback ? "fallback" : "missing",
      error: `${file} 解析失败`,
    };
  }
  const fallback = FALLBACK_ADAPTERS[agentId];
  return {
    adapter: fallback || null,
    dir,
    path: file,
    source: fallback ? "fallback" : "missing",
    error: fallback ? null : `找不到 ${file}，也没有内置定义`,
  };
}

/** 统一路径对象：所有路径用 path.join 拼，Windows 反斜杠在这一层消化。 */
export function resolvePaths({ agentId, agentsDir, adapter, kbRoot, env = process.env }) {
  const packageRoot = path.dirname(agentsDir);
  const repoRoot = path.basename(packageRoot) === "npm-package" ? path.dirname(packageRoot) : packageRoot;
  const runtime = resolveRuntime(agentsDir, env);
  const serverPy = resolveServerPy(agentsDir, env);
  const templateRoot = path.join(agentsDir, agentId);
  const pluginSrc = path.join(templateRoot, "plugin");
  const pluginName = pluginNameOf(adapter, pluginSrc);
  const marketDir = materializedRoot(agentId, env);
  const manifests = detectManifests(pluginSrc, path.join(templateRoot, "marketplace"));
  // 宿主的配置文件目录跟命令名走：codex → ~/.codex/config.toml，claude → ~/.claude/settings.json。
  // 只用于"安装前备份一份"（宿主 CLI 自己写配置，我们不改它）。
  const hostCommand = (adapter?.detect?.commands || ["codex"])[0];
  // 宿主的配置目录：先看它自己的环境变量（Claude 用 CLAUDE_CONFIG_DIR），否则 ~/.<命令名>。
  // 这不是宿主分支，而是"按适配器声明的命令名推导环境变量名"的通用规则。
  const envKey = `${hostCommand.toUpperCase().replace(/[^A-Z0-9]/g, "_")}_CONFIG_DIR`;
  const hostHome = env[envKey]
    ? path.resolve(env[envKey])
    : path.join(os.homedir(), `.${hostCommand}`);
  const hostConfig = [path.join(hostHome, "config.toml"), path.join(hostHome, "settings.json")]
    .find((candidate) => {
      try {
        return fs.statSync(candidate).isFile();
      } catch {
        return false;
      }
    }) || path.join(hostHome, "config.toml");
  return {
    agentsDir,
    packageRoot,
    repoRoot,
    templateRoot,
    pluginSrc,
    pluginName,
    manifests,
    marketplaceDir: marketDir,
    pluginDir: path.join(marketDir, "plugins", pluginName),
    marketplaceJson: manifests.marketplaceManifestRel
      ? path.join(marketDir, manifests.marketplaceManifestRel)
      : path.join(marketDir, ".agents", "plugins", "marketplace.json"),
    manifest: path.join(marketDir, MANIFEST_NAME),
    runtime,
    // requirementsPath 是 MCP 运行时那份（只有 mcp 一条）；appRequirementsPath 是检索栈那份
    // （PyMuPDF/numpy/faiss-cpu/sentence-transformers）。两份都要：只装前者就是 P0 ——
    // pip 成功、工具注册成功，但一检索就 ModuleNotFoundError。
    requirementsPath: runtime.mcpDir ? path.join(runtime.mcpDir, "requirements.txt") : null,
    appRequirementsPath: [
      path.join(packageRoot, "requirements.txt"),
      path.resolve(packageRoot, "..", "requirements.txt"),
      path.join(packageRoot, "npm-package", "requirements.txt"),
    ].find((candidate) => { try { return fs.statSync(candidate).isFile(); } catch { return false; } }) || null,
    enginePath: runtime.engine,
    serverPy: serverPy.path,
    serverDir: serverPy.path ? path.dirname(serverPy.path) : null,
    registryPath: path.join(agentsDir, "registry.json"),
    hostConfig,
    hostConfigBackup: `${hostConfig}.bak-kbrag`,
    kbRoot,
  };
}

/** Windows 返回的可能是 `\\?\C:\...`；比较路径前统一瘦身（win 大小写不敏感）。 */
export function normalizePath(value) {
  if (!value) return "";
  let out = String(value).replace(/^\\\\\?\\/, "").replace(/[\\/]+$/, "");
  out = path.resolve(out);
  return process.platform === "win32" ? out.toLowerCase() : out;
}

function expandArgs(args, ctx) {
  const map = {
    source: ctx.paths.marketplaceDir,
    selector: ctx.adapter.install?.plugin?.selector || "",
    MARKETPLACE_DIR: ctx.paths.marketplaceDir,
    PLUGIN_NAME: ctx.paths.pluginName,
    MARKETPLACE_NAME: ctx.adapter.install?.marketplace?.name || "",
  };
  return (args || []).map((arg) => String(arg).replace(/\{\{(\w+)\}\}/g, (match, key) => (
    Object.prototype.hasOwnProperty.call(map, key) ? map[key] : match
  )));
}

function hostLabel(ctx) {
  return (ctx.adapter.detect?.commands || ["codex"])[0];
}

/** 装宿主的命令提示：跟 adapter.id 走（lib 层分支，不进 adapter.json 契约）。 */
function hostInstallHint(adapter, { latest = false } = {}) {
  if ((adapter?.id || "") === "claude-code") return `npm i -g @anthropic-ai/claude-code${latest ? "@latest" : ""}`;
  return `npm i -g @openai/codex${latest ? "@latest" : ""}`;
}

function hostRun(ctx, args, opts = {}) {
  return runHost(ctx.host?.executable || hostLabel(ctx), args, {
    ui: ctx.ui,
    label: hostLabel(ctx),
    timeout: 120000,
    ...opts,
  });
}

function pythonRun(ctx, args, opts = {}) {
  return runHost(ctx.python.executable, args, {
    ui: ctx.ui,
    label: "python",
    timeout: 120000,
    ...opts,
  });
}

/** 依赖检查：只问 importlib，不 import（import torch 会很慢）。 */
function hasPythonModule(ctx, moduleName) {
  const code = `import importlib.util,sys;sys.exit(0 if importlib.util.find_spec(${JSON.stringify(moduleName)}) else 1)`;
  return pythonRun(ctx, ["-c", code], { timeout: 20000, quiet: true });
}

/**
 * 探测宿主解释器的 mcp 是否真的能被 server.py 使用。
 * 只看“能 import mcp”不够：mcp 2.x 把 FastMCP 改名为 MCPServer，import mcp 成功但
 * from mcp.server.fastmcp import FastMCP 会失败。此时不能 pip install -r（会把宿主
 * 环境里的 mcp 2.x 降级），应改为把 mcp<2 装进插件自带 mcp1/。
 */
export function probeMcp(ctx, extraEnv) {
  const code = [
    "import importlib.util, json",
    "from importlib import metadata as md",
    "out = {'installed': False, 'version': '', 'compatible': False, 'error': ''}",
    "try:",
    "    out['installed'] = importlib.util.find_spec('mcp') is not None",
    "except Exception as e:",
    "    out['error'] = type(e).__name__ + ': ' + str(e)[:160]",
    "if out['installed']:",
    "    try:",
    "        out['version'] = md.version('mcp')",
    "    except Exception:",
    "        pass",
    "    try:",
    "        from mcp.server.fastmcp import FastMCP",
    "        out['compatible'] = True",
    "    except Exception as e:",
    "        out['error'] = type(e).__name__ + ': ' + ' '.join(str(e).split())[:200]",
    "print(json.dumps(out))",
  ].join("\n");
  const res = pythonRun(ctx, ["-c", code], {
    timeout: 30000, quiet: true, ...(extraEnv ? { env: extraEnv } : {}),
  });
  const line = String(res.stdout || "").trim().split(/\r?\n/)
    .filter((l) => l.trim().startsWith("{")).pop() || "";
  try {
    const parsed = JSON.parse(line);
    return {
      installed: parsed.installed === true,
      compatible: parsed.compatible === true,
      version: String(parsed.version || ""),
      error: String(parsed.error || ""),
    };
  } catch {
    return {
      installed: false, compatible: false, version: "",
      error: res.stderr ? tail(res.stderr, 200) : "mcp 探测没有输出",
    };
  }
}

/** 给探针/冒烟用的 PYTHONPATH（保留调用方已有的 PYTHONPATH）。 */
export function mcpVendorEnv(vendorDir) {
  const inherited = process.env.PYTHONPATH || "";
  return { PYTHONPATH: [vendorDir, inherited].filter(Boolean).join(path.delimiter) };
}

/** 插件条目归一化：各家字段名不一样，统一成内部形状再判。
 *  - Codex：`{pluginId, name, marketplaceName, version, installed:bool, enabled:bool, source:{path}}`
 *  - Claude Code：`{id:"kb-rag@dsh-kb-rag", version, scope, enabled:bool, installPath, readFromFolder,
 *    mcpServers}` —— **没有 installed 字段**，条目存在即已安装。
 *  不归一化的话 claude 侧 `pluginEntry.installed` 恒为 undefined → 永远误报“未安装”。 */
export function normalizePluginEntry(entry) {
  if (!entry || typeof entry !== "object") return null;
  const rawId = entry.pluginId || entry.id
    || (entry.name && entry.marketplaceName ? `${entry.name}@${entry.marketplaceName}` : "");
  const [idName, idMarket] = String(rawId).includes("@") ? String(rawId).split("@") : [String(rawId), ""];
  const sourcePath = entry.source?.path || entry.installPath || entry.installLocation || entry.path || "";
  return {
    pluginId: String(rawId || ""),
    name: entry.name || idName,
    marketplaceName: entry.marketplaceName || idMarket,
    version: entry.version || entry.folderVersion || "",
    // 关键归一化：显式 installed 优先；没有这个字段（Claude）时，出现在列表里就算已安装
    installed: entry.installed === undefined ? true : Boolean(entry.installed),
    enabled: entry.enabled === true,
    scope: entry.scope || "",
    installPath: entry.installPath || "",
    readFromFolder: entry.readFromFolder || "",
    source: { source: entry.source?.source || "local", path: sourcePath },
    mcpServers: entry.mcpServers || null,
  };
}

function findPlugin(list, selector) {
  const entries = Array.isArray(list) ? list : (Array.isArray(list?.installed) ? list.installed : []);
  let hit = entries.find((item) => item && item.pluginId === selector);
  if (!hit) {
    const [name, marketplace] = String(selector).split("@");
    hit = entries.find((item) => item && item.name === name && (!marketplace || !item.marketplaceName || item.marketplaceName === marketplace));
  }
  return hit || null;
}

/** MCP 条目名两家不同：codex 是裸名（kb-rag），claude 是 `plugin:kb-rag:kb-rag`。
 *  匹配用段名包含，不用严格相等。 */
function findServerEntry(servers, serverName) {
  const list = Array.isArray(servers) ? servers : [];
  return list.find((item) => {
    if (!item || !item.name) return false;
    const name = String(item.name);
    return name === serverName || name.split(":").includes(serverName) || name.endsWith(`:${serverName}`);
  }) || null;
}

function cacheMatches(ctx, entry) {
  // JSON 输出里有 source.path；文本输出只有版本号 → 按宿主缓存布局推
  // （<hostHome>/plugins/cache/<market>/<plugin>/<version>）。推不出来就当不一致 → 重装一次。
  let dir = entry?.source?.path;
  if (!dir && entry?.version) {
    dir = path.join(path.dirname(ctx.paths.hostConfig), "plugins", "cache",
      entry.marketplaceName || ctx.adapter.install.marketplace.name, entry.name, entry.version);
  }
  if (!dir) return { ok: false, reason: "缓存路径未知" };
  const mcp = readJson(path.join(dir, ".mcp.json"));
  const servers = mcp?.mcpServers ? Object.values(mcp.mcpServers) : [];
  const server = servers[0];
  if (!server) return { ok: false, reason: "缓存里没有 .mcp.json" };
  if (normalizePath(server.command) !== normalizePath(ctx.python.executable)) {
    return { ok: false, reason: `缓存的解释器是 ${server.command}` };
  }
  const wantRoot = normalizePath(ctx.kbRoot);
  const gotRoot = normalizePath(server.env?.KB_RAG_ROOT || "");
  if (wantRoot !== gotRoot) {
    return { ok: false, reason: `缓存的 KB_RAG_ROOT 是 ${server.env?.KB_RAG_ROOT || "(空)"}` };
  }
  return { ok: true, reason: "缓存与目标一致" };
}

function pluginVersionIn(dir) {
  const rel = findNamed(dir, "plugin.json")[0];
  return rel ? readJson(path.join(dir, rel))?.version || null : null;
}

/** MCP 契约断言（版本 / kb_search.format）只发警告：不阻断安装，但要在结果里看得到。 */
function surfaceContractWarnings(ui, smoke) {
  for (const warning of smoke.contractWarnings || []) ui.warn(`MCP 契约：${warning}`);
}

/** 环境性隔离不是失败：逐条报名字与原因，并指向 kb_mcp_status（2026-11-29 修正）。 */
function noteQuarantined(step, smoke) {
  const list = Array.isArray(smoke.quarantined) ? smoke.quarantined : [];
  if (!list.length) return;
  for (const q of list) step.note(`已隔离 ${q.name}：${q.reason}`);
  step.note("隔离是设计行为（本机缺对应能力），不影响安装；kb_mcp_status 可随时复查");
}

/** 文本输出回退：不是所有宿主都有 --json（或版本老），但列表格式是稳定的。
 *  规矩（README §2）：解析失败就把原始输出贴给上层，不吞错。
 *  两种真实格式都要认：
 *   - Codex：`MARKETPLACE  ROOT` 表格，`PLUGIN  STATUS  VERSION  SOURCE` 表格，`Name Command ... Status` 表格
 *   - Claude Code：`  > dsh-kb-rag` + `    Source: Folder (路径)` 块式；
 *                  `  > kb-rag@dsh-kb-rag` + `Version:` / `Read from:` / `Status: √ enabled` 块式；
 *                  `plugin:kb-rag:kb-rag: <cmd> - √ Connected` 单行式
 */
export function parseMarketplacesText(text) {
  const rows = [];
  let cur = null;
  const flush = () => {
    if (cur && cur.name) rows.push(cur);
    cur = null;
  };
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const head = line.match(/^>\s*(\S+)\s*$/);
    if (head) {
      flush();
      cur = { name: head[1], root: "" };
      continue;
    }
    if (cur) {
      const src = line.match(/^Source:\s*(.+)$/i);
      if (src) {
        const value = src[1].trim();
        // `Source: Folder (C:\...\marketplace)` → 取括号里的路径做根目录
        const paren = value.match(/\(([^()]+)\)\s*$/);
        cur.root = paren ? paren[1].trim() : value;
      }
      continue;
    }
    if (/^MARKETPLACE\s+ROOT/i.test(line)) continue;
    if (/^Configured marketplaces:?$/i.test(line)) continue;
    const parts = line.split(/\s{2,}/);
    if (parts.length >= 2) rows.push({ name: parts[0], root: parts.slice(1).join("  ").trim() });
  }
  flush();
  return rows;
}

export function parsePluginsText(text) {
  const rows = [];
  let block = null;
  const flushBlock = () => {
    if (block && block.id) {
      const [name, marketplaceName] = block.id.split("@");
      rows.push({
        pluginId: block.id,
        name,
        marketplaceName,
        version: block.version,
        installed: true,
        enabled: /\benabled\b/i.test(block.status) && !/\bdisabled\b/i.test(block.status),
        scope: block.scope,
        readFromFolder: block.readFrom,
        source: { source: "local", path: block.readFrom },
      });
    }
    block = null;
  };
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const head = line.match(/^>\s*([A-Za-z0-9._-]+@[A-Za-z0-9._-]+)\s*$/);
    if (head) {
      flushBlock();
      block = { id: head[1], version: "", status: "", scope: "", readFrom: "" };
      continue;
    }
    if (block) {
      const version = line.match(/^Version:\s*(\S+)/i);
      if (version) { block.version = version[1]; continue; }
      const status = line.match(/^Status:\s*(.+)$/i);
      if (status) { block.status = status[1]; continue; }
      const scope = line.match(/^Scope:\s*(\S+)/i);
      if (scope) { block.scope = scope[1]; continue; }
      const readFrom = line.match(/^Read from:\s*(.+)$/i);
      if (readFrom) { block.readFrom = readFrom[1].trim(); continue; }
      continue;
    }
    // Codex 表格行
    if (/^PLUGIN\s+STATUS/i.test(line)) continue;
    if (/^Marketplace\s+/i.test(line)) continue;
    if (!/^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+/.test(line)) continue;
    const parts = line.split(/\s{2,}/);
    const pluginId = parts[0];
    const status = parts[1] || "";
    const [name, marketplaceName] = pluginId.split("@");
    const rest = parts.slice(2).join("  ").trim();
    const versionMatch = rest.match(/^\d+\.\d+\.\d+\S*/);
    // 文本行的第三列是版本（未安装的行没有），后面才是源路径 —— 去掉版本才不会把缓存路径读错。
    const sourcePath = rest.replace(/^\d+\.\d+\.\d+\S*\s+/, "").trim();
    rows.push({
      pluginId,
      name,
      marketplaceName,
      version: versionMatch ? versionMatch[0] : "",
      installed: /\binstalled\b/.test(status),
      enabled: /\benabled\b/.test(status) && !/\bdisabled\b/.test(status),
      source: { source: "local", path: sourcePath },
    });
  }
  flushBlock();
  return rows;
}

export function parseMcpText(text) {
  const rows = [];
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    if (/^Name\s+Command/i.test(line)) continue;
    // claude 会先打一行健康检查提示，不能当成服务器条目
    if (/^Checking MCP server health/i.test(line)) continue;
    // claude 行：`plugin:kb-rag:kb-rag: <cmd> ... - √ Connected`；codex 行是列对齐表格
    const head = line.includes(": ") ? line.slice(0, line.indexOf(": ")) : line.split(/\s{2,}/)[0];
    if (!head || /\s/.test(head)) continue;
    const healthy = (/Connected/i.test(line) || /\benabled\b/i.test(line))
      && !/Failed to connect/i.test(line) && !/×/.test(line) && !/\bdisabled\b/i.test(line);
    rows.push({ name: head, enabled: healthy });
  }
  return rows;
}

function readMarketplaces(ctx, step, opts = {}) {
  const res = hostRun(ctx, expandArgs(ctx.adapter.install.marketplace.listArgs, ctx), { json: true, step, timeout: 120000, ...opts });
  if (res.code !== 0) return { ok: false, res, list: null };
  // codex → {marketplaces:[{name,root}]}；claude → [{name, path, installLocation}]（数组）
  const json = Array.isArray(res.json) ? res.json : (res.json?.marketplaces || res.json?.marketplace);
  const raw = Array.isArray(json) ? json : parseMarketplacesText(res.stdout);
  const list = raw
    .map((item) => ({
      name: item?.name || "",
      root: item?.root || item?.path || item?.installLocation || item?.installPath || "",
    }))
    .filter((item) => item.name);
  return { ok: true, res, list };
}

function readPlugins(ctx, step, opts = {}) {
  const res = hostRun(ctx, expandArgs(ctx.adapter.install.plugin.verifyArgs, ctx), { json: true, step, timeout: 120000, ...opts });
  if (res.code !== 0) return { ok: false, res, installed: null };
  // codex → {installed:[...]}；claude → [...]（数组，没有 installed 字段）
  const raw = Array.isArray(res.json) ? res.json
    : (Array.isArray(res.json?.installed) ? res.json.installed : parsePluginsText(res.stdout));
  const installed = raw.map(normalizePluginEntry).filter(Boolean);
  return { ok: true, res, installed };
}

function readMcpServers(ctx, step, opts = {}) {
  // claude 的 `mcp list` 不支持 --json（会用 `error: unknown option` 退出）→ hostcli 自动回退文本
  const res = hostRun(ctx, expandArgs(ctx.adapter.install.mcp.verifyArgs, ctx), { json: true, step, timeout: 180000, ...opts });
  if (res.code !== 0) return { ok: false, res, servers: null };
  const raw = Array.isArray(res.json) ? res.json : (res.json?.servers || parseMcpText(res.stdout));
  const servers = raw
    .map((item) => (item && item.name ? { name: item.name, enabled: item.enabled === true } : null))
    .filter(Boolean);
  return { ok: true, res, servers };
}

/** 备份宿主配置文件（只做一次；宿主 CLI 自己会写它，备份是为了万一写坏能回滚）。 */
function backupHostConfig(ctx) {
  const { hostConfig, hostConfigBackup } = ctx.paths;
  if (!fs.existsSync(hostConfig)) return { status: "skip", detail: `${hostConfig} 尚不存在（首次安装时由宿主自己创建）` };
  if (fs.existsSync(hostConfigBackup)) return { status: "skip", detail: `备份已存在：${hostConfigBackup}` };
  try {
    fs.copyFileSync(hostConfig, hostConfigBackup);
    return { status: "ok", detail: `已备份 ${hostConfig} → ${hostConfigBackup}` };
  } catch (err) {
    return { status: "warn", detail: `备份宿主配置失败（不影响安装）：${err.message}` };
  }
}

/* ─────────────────────────────── plan（--dry-run） ─────────────────────────────── */

/**
 * 计划预览：**零写入、零宿主调用**。探测只用 whichSync（纯 fs），物化只算路径。
 */
export function plan(ctx) {
  const { ui, adapter, paths, options } = ctx;
  // 文件策略（无插件 CLI 的宿主）走单独一条链，host-cli 分支一行不改。
  if (isFilesStrategy(adapter)) return planFiles(ctx);
  let exitCode = 0;

  const sAdapter = ui.step("适配器");
  sAdapter.ok(`${adapter.displayName} ${adapter.id} · 契约版本 ${adapter.version ?? "?"} · ${ctx.adapterPath}`);

  const python = detectPython({ preferred: options.python, run: false });
  const sPy = ui.step("Python（未执行，仅定位）");
  if (python.found) {
    sPy.planned(`${python.command}${python.args.length ? ` ${python.args.join(" ")}` : ""} → ${python.resolvedPath}（版本待实际运行时确认）`);
  } else {
    sPy.fail("PATH 中没找到 python / python3 / py -3", "装一个再重跑：winget install Python.Python.3.12");
    exitCode = 1;
  }
  ctx.python = python;

  const node = detectNode();
  const sNode = ui.step("Node");
  if (node.ok) sNode.ok(`${node.version} · ${node.executable}`);
  else sNode.warn(`Node ${node.version} < 18（npm 包要求 ≥18）`);

  const host = detectHost(adapter.detect, { run: false });
  const sHost = ui.step(`宿主 CLI（${hostLabel(ctx)}）`);
  if (host.found) sHost.planned(`${host.executable}（版本待实际运行时确认，最低 ${adapter.detect?.minVersion || "—"}）`);
  else {
    sHost.fail(`${hostLabel(ctx)} 不在 PATH 里`, hostInstallHint(adapter));
    exitCode = Math.max(exitCode, 1);
  }
  ctx.host = host;

  const mat = materialize({ ...ctx, dryRun: true });
  const sMat = ui.step("物化插件目录（预览）");
  if (mat.ok) {
    sMat.planned(`${mat.plan.targetDir} · 模板 ${mat.planned.templateFiles} 个文件 + 市场 ${mat.planned.marketplaceFiles} 个 + 运行时 ${mat.planned.runtimeFiles.join("、")} + 下载器 ${(mat.planned.downloadScripts || []).join("、") || "（缺）"} + ${mat.planned.engine}`);
  } else {
    sMat.fail(mat.problems.join("；"), "等 agents/<agent>/** 交付后重跑");
    exitCode = 3;
  }

  const sDeps = ui.step("依赖（预览）");
  // 论文可选依赖并进**同一条** planned：ui 的 step 关闭后 planned() 是空操作（_close 只生效一次）
  const paperPlan = options.withPaper
    ? "；--with-paper：另装 PyYAML + python-docx（kb-paper 论文流水线依赖，可选；装不上只警告，不影响检索）"
    : "；未装论文流水线可选依赖（PyYAML + python-docx，需要时加 --with-paper）";
  sDeps.planned((options.skipPip
    ? "--skip-pip：跳过 pip install"
    : `python -m pip install -r ${paths.requirementsPath || "<缺少 mcp-server/requirements.txt>"}`
      + `；缺 fitz/numpy/faiss/sentence_transformers 时再装 ${paths.appRequirementsPath || "<内置包列表>"}`
      + "；若宿主 mcp 是 2.x 则不降级宿主环境，改为把 mcp<2 装进插件自带 mcp1/") + paperPlan);
  if (!options.skipPip) {
    sDeps.command(`python -m pip install -r "${paths.requirementsPath || "<requirements.txt>"}"`);
    sDeps.command(`python -m pip install -r "${paths.appRequirementsPath || "<requirements.txt>"}"   # 仅当检索栈缺模块`);
  }

  const sSmoke = ui.step("MCP 冒烟（预览）");
  sSmoke.planned(`python ${paths.serverPy || "<server.py>"} → initialize + tools/list：真实探测要求核心工具齐全，另以 KB_MCP_NO_PROBE=1 再跑一次校验结构集 12（环境性隔离不算失败）`);

  const sEnginePlan = ui.step("引擎自检（预览）");
  sEnginePlan.planned(`python ${paths.enginePath || "<kb_engine.py>"} stats（定向到临时 kb_root，验证引擎能起、依赖齐全）`);

  const sModelPlan = ui.step("模型（预览）");
  sModelPlan.planned(options.models
    ? `python ${paths.enginePath || "<kb_engine.py>"} models_download roles=embed+rerank mirror=${["1", "true", "yes"].includes(String(process.env.KB_HF_MIRROR_FIRST || "").toLowerCase()) ? "cn" : "auto"}（embed 95MB + rerank 1.1GB）`
    : "--models 未指定：不预下载，首次检索时自动下载（embed 95MB + rerank 1.1GB）");

  const mkArgs = expandArgs(adapter.install.marketplace.addArgs, ctx);
  const sMk = ui.step("市场注册（预览）");
  sMk.planned(`${options.force ? "--force：先 remove 再 " : ""}${hostLabel(ctx)} ${mkArgs.join(" ")}`);
  sMk.command(`${hostLabel(ctx)} ${mkArgs.join(" ")}`);

  const plArgs = expandArgs(adapter.install.plugin.addArgs, ctx);
  const sPl = ui.step("插件安装（预览）");
  sPl.planned(`${hostLabel(ctx)} ${plArgs.join(" ")}`);
  sPl.command(`${hostLabel(ctx)} ${plArgs.join(" ")}`);

  const sVerify = ui.step("校验（预览）");
  sVerify.planned(`${hostLabel(ctx)} plugin list / mcp list 断言 ${adapter.install.plugin.selector} installed, enabled 且 ${adapter.install.mcp.serverName} enabled${adapter.id === "codex" ? "；再用 debug prompt-input 验证插件技能已进模型提示" : ""}（MCP App：${options.withApp ? "已启用" : "未启用（--with-app 可启用）"}）`);

  ui.next([
    "确认无误后去掉 --dry-run 真装：node agents/install.mjs --agent " + adapter.id + " --yes",
  ]);
  return { ok: exitCode === 0, exitCode };
}

/* ─────────────────────────────── apply（真装） ─────────────────────────────── */

export async function apply(ctx) {
  const { ui, adapter, paths, options } = ctx;
  if (isFilesStrategy(adapter)) return applyFiles(ctx);
  let exitCode = 0;

  const sAdapter = ui.step("适配器");
  if (ctx.adapterSource === "fallback") {
    sAdapter.warn(`${adapter.displayName} · adapter.json 缺失，使用内置兜底定义（建议等 ${paths.templateRoot} 就位后重跑）`);
  } else {
    sAdapter.ok(`${adapter.displayName} ${adapter.id} · 适配器版本 ${adapter.version ?? "?"} · ${ctx.adapterPath}`);
  }

  // 1) Python 解释器
  const sPy = ui.step("Python");
  const python = detectPython({ preferred: options.python, run: true });
  ctx.python = python;
  if (!python.found) {
    const tried = python.candidates.map((c) => `${c.command}: ${c.reason || "ok"}`).join("；");
    sPy.fail(`未找到 Python ≥ ${python.minVersion}（试过：${tried}）`, "winget install Python.Python.3.12  或  https://www.python.org/downloads/");
    return { ok: false, exitCode: 1 };
  }
  sPy.ok(`${[python.command, ...python.args].join(" ")} → ${python.version} · ${python.executable}`);

  // 2) Node（宿主 CLI 是 npm 装的 shim，版本过低会在这里就暴露）
  const sNode = ui.step("Node");
  const node = detectNode();
  ctx.node = node;
  if (node.ok) sNode.ok(`${node.version} · ${node.executable}`);
  else sNode.warn(`Node ${node.version} < 18（npm 包要求 ≥18，建议升级）`);

  // 3) 宿主 CLI + 版本闸门 + 子命令特性
  const sHost = ui.step(`宿主 CLI（${hostLabel(ctx)}）`);
  const host = detectHost(adapter.detect, { run: true });
  ctx.host = host;
  if (!host.found) {
    sHost.fail(`${hostLabel(ctx)} 不在 PATH 里`, hostInstallHint(adapter));
    return { ok: false, exitCode: 1 };
  }
  if (!host.meetsMin) {
    sHost.fail(`${host.rawVersion || host.version} 低于最低要求 ${host.minVersion}`, hostInstallHint(adapter, { latest: true }));
    return { ok: false, exitCode: 1 };
  }
  const badFeatures = Object.entries(host.featureStatus || {}).filter(([, val]) => !val.ok).map(([key]) => key);
  if (badFeatures.length) {
    sHost.fail(`${host.rawVersion} 缺少子命令：${badFeatures.join("、")}`, hostInstallHint(adapter, { latest: true }));
    return { ok: false, exitCode: 1 };
  }
  sHost.ok(`${host.rawVersion} · ${host.executable} · 特性 ${Object.keys(host.featureStatus || {}).join(" + ")}`);

  // 4) Python 依赖：**两份**清单都要满足
  //    · mcp-server/requirements.txt → MCP 运行时（只有 mcp 一条）
  //    · 仓库根 requirements.txt    → 检索栈（PyMuPDF / numpy / faiss-cpu / sentence-transformers）
  //    只装前者的后果就是 P0：工具全部注册成功，一检索 ModuleNotFoundError。
  const sDeps = ui.step("Python 依赖");
  const HEAVY_MODULES = ["fitz", "numpy", "faiss", "sentence_transformers"];
  const missingHeavy = () => HEAVY_MODULES.filter((name) => hasPythonModule(ctx, name).code !== 0);
  let mcpInfo = probeMcp(ctx);
  let mcpVendorDir = null;
  const mcpReady = () => mcpInfo.compatible;
  const vendorEnv = () => (mcpVendorDir ? mcpVendorEnv(mcpVendorDir) : null);
  const pipInstall = (args, label, hint) => {
    const res = pythonRun(ctx, ["-m", "pip", "install", ...args], { step: sDeps, timeout: 1800000 });
    if (res.code !== 0) {
      sDeps.fail(`${label} 失败：${describeFailure(res, 800)}`, hint);
      return { ok: false, res };
    }
    return { ok: true, res };
  };

  if (options.skipPip) {
    const lacking = [...(mcpReady() ? []
      : [mcpInfo.installed ? `mcp（宿主 ${mcpInfo.version || "版本不兼容"}，需要插件自带 mcp1/）` : "mcp"]),
    ...missingHeavy()];
    if (!lacking.length) sDeps.skip("--skip-pip：mcp 与检索栈已就绪");
    else sDeps.warn(`--skip-pip：跳过依赖安装，但缺 ${lacking.join("、")} —— 冒烟与检索很可能失败`);
  } else {
    // 4a) MCP 运行时
    if (mcpReady()) {
      sDeps.note(`mcp ${mcpInfo.version || ""} 已可导入（宿主解释器，跳过 MCP 运行时安装）`);
    } else if (mcpInfo.installed) {
      // 宿主已有 mcp 但不兼容（通常是 2.x 把 FastMCP 改名）：不降级宿主环境，
      // 把 mcp<2 装进临时 mcp1/；预冒烟经 PYTHONPATH 使用，物化后再复制进插件。
      mcpVendorDir = fs.mkdtempSync(path.join(os.tmpdir(), "kbrag-mcp1-"));
      process.once("exit", () => {
        try { fs.rmSync(mcpVendorDir, { recursive: true, force: true }); } catch { /* 已清理 */ }
      });
      sDeps.note(`宿主 mcp ${mcpInfo.version || ""} 与 server.py 不兼容 → 安装 mcp<2 到插件自带 mcp1/（不降级宿主环境）`);
      const vendorRes = pythonRun(ctx, [
        "-m", "pip", "install", "--target", mcpVendorDir, "--no-warn-script-location", "mcp>=1.2.0,<2",
      ], { step: sDeps, timeout: 1800000 });
      if (vendorRes.code !== 0 || !fs.existsSync(path.join(mcpVendorDir, "mcp"))) {
        sDeps.fail(`插件自带 mcp<2 安装失败：${describeFailure(vendorRes, 800)}`,
          `${python.executable} -m pip install --target "${mcpVendorDir}" "mcp>=1.2.0,<2"`);
        return { ok: false, exitCode: 1 };
      }
      mcpInfo = probeMcp(ctx, vendorEnv());
      if (!mcpInfo.compatible) {
        sDeps.fail(`插件自带 mcp1 仍无法导入：${mcpInfo.error || "unknown"}`,
          `${python.executable} -m pip install --target "${mcpVendorDir}" "mcp>=1.2.0,<2"`);
        return { ok: false, exitCode: 1 };
      }
      sDeps.note(`插件自带 mcp<2 运行时就绪（${mcpInfo.version || "1.x"}）· ${(vendorRes.ms / 1000).toFixed(1)}s`);
    } else if (!paths.requirementsPath) {
      sDeps.warn("找不到 mcp-server/requirements.txt，跳过 MCP 运行时安装");
    } else {
      const done = pipInstall(["-r", paths.requirementsPath], "pip install -r mcp-server/requirements.txt",
        `${python.executable} -m pip install -r "${paths.requirementsPath}"`);
      if (!done.ok) return { ok: false, exitCode: 1 };
      mcpInfo = probeMcp(ctx);
      if (!mcpInfo.compatible) {
        sDeps.fail("pip 退出码为 0，但仍无法导入可用的 MCP 运行时（多半是装进了别的解释器）",
          `${python.executable} -m pip install -r "${paths.requirementsPath}"`);
        return { ok: false, exitCode: 1 };
      }
      sDeps.note(`MCP 运行时就绪 · ${(done.res.ms / 1000).toFixed(1)}s`);
    }

    // 4b) 检索栈（缺了不会让安装"失败"，但会让每次检索都失败 —— 所以这里必须补齐）
    let heavyMissing = missingHeavy();
    if (!heavyMissing.length) {
      sDeps.note("检索栈已就绪（fitz / numpy / faiss / sentence_transformers）");
    } else {
      sDeps.note(`检索栈缺 ${heavyMissing.join("、")} → 安装依赖`);
      const spec = paths.appRequirementsPath
        ? ["-r", paths.appRequirementsPath]
        : ["PyMuPDF>=1.24", "numpy>=1.24", "faiss-cpu>=1.8", "sentence-transformers>=3.0"];
      const hint = `${python.executable} -m pip install ${spec.join(" ")}`;
      const done = pipInstall(spec, "pip install 检索栈", hint);
      if (!done.ok) return { ok: false, exitCode: 1 };
      heavyMissing = missingHeavy();
      if (heavyMissing.length) {
        sDeps.fail(`装完仍缺：${heavyMissing.join("、")}（pip 成功但模块导入失败，见下面冒烟的 stderr）`, hint);
        return { ok: false, exitCode: 1 };
      }
      sDeps.note(`检索栈已补齐 · ${(done.res.ms / 1000).toFixed(1)}s`);
    }

    // 4c) 可选：kb-paper 论文流水线依赖（PyYAML + python-docx）。默认不装。
    //     与检索栈**分开算账**：装不上只警告，不影响本步结论（检索能跑就算装成功）。
    //     与 PS 侧 scripts/lib/kbrag-common.ps1 的 $script:KbragPaperDepPlan 保持一致；
    //     模块名必须是 import 名（PyYAML → yaml，python-docx → docx）。
    const PAPER_MODULES = [["docx", "python-docx>=1.1"], ["yaml", "PyYAML>=6.0"]];
    if (options.withPaper) {
      const paperMissing = () => PAPER_MODULES.filter(([mod]) => hasPythonModule(ctx, mod).code !== 0);
      let lack = paperMissing();
      if (!lack.length) {
        sDeps.note("可选论文依赖已就绪（python-docx / PyYAML）");
      } else {
        const specs = lack.map(([, spec]) => spec);
        const hint = `${python.executable} -m pip install ${specs.join(" ")}`;
        // 故意不用 pipInstall()：它会 sDeps.fail()，而可选依赖失败不该把「依赖」这一步判红
        const res = pythonRun(ctx, ["-m", "pip", "install", ...specs], { step: sDeps, timeout: 1800000 });
        lack = paperMissing();
        if (res.code !== 0) {
          // 用 ui.warn（全局警告）而不是 sDeps.warn：后者会 close 掉「依赖」这一步，
          // 让本来齐全的检索栈在报告里显示成 warn —— 可选依赖失败不该改变主结论。
          ui.warn(`可选论文依赖装不上（不影响检索）：${specs.join(" ")}｜手工：${hint}`);
        } else if (lack.length) {
          ui.warn(`可选论文依赖仍缺：${lack.map(([mod]) => mod).join("、")}｜手工：${hint}`);
        } else {
          sDeps.note(`可选论文依赖已补齐 · ${(res.ms / 1000).toFixed(1)}s`);
        }
      }
    } else {
      sDeps.note("未装论文流水线可选依赖（PyYAML + python-docx）；需要时加 --with-paper");
    }

    if (mcpReady() && !missingHeavy().length) {
      sDeps.ok(`依赖齐全（${python.executable}）：${mcpVendorDir ? "插件自带 mcp1/" : "mcp"} + fitz/numpy/faiss/sentence_transformers`);
    }
  }

  // 5) MCP 冒烟（仓库/包内的 server.py）
  const sSmoke = ui.step("MCP 冒烟");
  if (!paths.serverPy) {
    sSmoke.fail("找不到 mcp-server/server.py", "确认仓库完整，或在包目录内提供 mcp-server/");
    return { ok: false, exitCode: 3 };
  }
  const mcpSmokeEnv = vendorEnv();
  const smoke = await smokeMCP({
    python: python.executable,
    serverPy: paths.serverPy,
    cwd: paths.serverDir,
    kbRoot: ctx.kbRoot,
    format: ctx.format,
    timeout: 60000,
    expectedVersion: ctx.expectedVersion || "",
    clientVersion: ctx.expectedVersion || "",
    ...(mcpSmokeEnv ? { env: mcpSmokeEnv } : {}),
  });
  if (!smoke.ok) {
    sSmoke.fail(smoke.error || "MCP 冒烟失败", `${python.executable} -m pip install -r "${paths.requirementsPath || "mcp-server/requirements.txt"}"`);
    if (smoke.stderrTail) for (const line of smoke.stderrTail.split(/\r?\n/).slice(-10)) sSmoke.note(line);
    return { ok: false, exitCode: 1 };
  }
  sSmoke.ok(`${smoke.toolCount} 个可用工具（结构集 ${smoke.structuralCount}/${smoke.structuralExpected}）· 协议 ${smoke.protocolVersion} · ${smoke.elapsedMs}ms`);
  noteQuarantined(sSmoke, smoke);
  surfaceContractWarnings(ui, smoke);

  // 6) 物化（自包含插件目录）
  const sMat = ui.step("物化插件目录");
  const mat = materialize({ ...ctx, dryRun: false });
  if (!mat.ok) {
    sMat.fail(mat.error || (mat.problems || []).join("；"), "检查 agents/<agent>/plugin 与 mcp-server/ 是否完整");
    for (const problem of mat.problems || []) sMat.note(problem);
    return { ok: false, exitCode: 3 };
  }
  sMat.ok(`${mat.files} 个文件 → ${mat.targetDir}（注入 ${mat.runtimeFiles.join("、")} + kb_engine.py）`);
  if (mcpVendorDir) {
    try {
      const dest = path.join(mat.pluginDir, "mcp1");
      fs.rmSync(dest, { recursive: true, force: true });
      fs.cpSync(mcpVendorDir, dest, { recursive: true });
      if (!fs.existsSync(path.join(dest, "mcp"))) throw new Error("复制后找不到 mcp/");
      sMat.note(`插件自带 mcp<2 运行时就绪：${dest}`);
      try { fs.rmSync(mcpVendorDir, { recursive: true, force: true }); } catch { /* 退出钩子兜底 */ }
    } catch (err) {
      sMat.fail(`复制插件自带 mcp<2 运行时失败：${err.message}`, "检查临时目录与磁盘空间后重跑");
      return { ok: false, exitCode: 3 };
    }
  }

  // 7) 物化后冒烟：这时 kb_engine.py 的相对位置才算真正被验证（缺它工具会被隔离到 <8 个）
  const sSmoke2 = ui.step("物化后冒烟");
  const smoke2 = await smokeMCP({
    python: python.executable,
    serverPy: path.join(mat.pluginDir, "mcp", "server.py"),
    cwd: mat.pluginDir,
    kbRoot: ctx.kbRoot,
    format: ctx.format,
    timeout: 60000,
    expectedVersion: ctx.expectedVersion || "",
    clientVersion: ctx.expectedVersion || "",
  });
  if (!smoke2.ok) {
    sSmoke2.fail(smoke2.error || "物化后的 MCP 冒烟失败", "重新物化：node agents/install.mjs --agent " + adapter.id);
    if (smoke2.stderrTail) for (const line of smoke2.stderrTail.split(/\r?\n/).slice(-10)) sSmoke2.note(line);
    return { ok: false, exitCode: 3 };
  }
  sSmoke2.ok(`${smoke2.toolCount} 个可用工具（结构集 ${smoke2.structuralCount}/${smoke2.structuralExpected}）· 原生形态可启动（cwd=插件目录）`);
  noteQuarantined(sSmoke2, smoke2);
  surfaceContractWarnings(ui, smoke2);

  // 7b) 引擎自检：冒烟只验 MCP 协议（tools/list 不拉引擎），这里真跑一次 stats（临时库），
  //     验证引擎能起、依赖齐全。缺 faiss / sentence-transformers / 模型不能让安装报“成功”。
  const sEngine = ui.step("引擎自检");
  const enginePy = path.join(mat.pluginDir, "kb_engine.py");
  const probeRoot = path.join(os.tmpdir(), `kbrag-selfcheck-${process.pid}-${Date.now().toString(36)}`);
  try {
    const res = pythonRun(ctx, [enginePy, "stats"], {
      step: sEngine, input: JSON.stringify({ kb_root: probeRoot }), timeout: 180000,
    });
    const line = `${res.stdout}`.trim().split(/\r?\n/).filter((l) => l.trim().startsWith("{")).pop() || "";
    let engineResp = null;
    try { engineResp = line ? JSON.parse(line) : null; } catch { engineResp = null; }
    if (!engineResp || engineResp.ok !== true) {
      const why = res.spawnError
        ? `无法执行 python：${res.spawnError.message}`
        : (engineResp && engineResp.error) || tail(res.stderr || res.stdout, 400) || `退出码 ${res.code}`;
      sEngine.fail(`引擎自检失败：${why}`, `${python.executable} ${enginePy} stats（stdin: {"kb_root":"<临时目录>"}）`);
      return { ok: false, exitCode: 3 };
    }
    sEngine.ok(`引擎可运行 · schema ${engineResp.schema_version} · parser_rev ${engineResp.parser_rev}`);
  } finally {
    fs.rmSync(probeRoot, { recursive: true, force: true });
  }

  // 7c) 模型：默认不预下载（npx 安装不该默默下 100 MB），但要把代价说清楚；--models 时现在下。
  const sModels = ui.step("嵌入/精排模型");
  if (options.models) {
    // roles 必须显式给 embed + rerank：引擎默认只下 embed（BAAI/bge-small-zh-v1.5，95MB），
    // 精排（BAAI/bge-reranker-base，1.1GB）留到首次 deep 检索时才下 —— 用户会以为"已经下好了"。
    // mirror：KB_HF_MIRROR_FIRST=1 时直接 cn，否则 auto（直连→失败转镜像）。
    const mirrorFirst = ["1", "true", "yes"].includes(String(process.env.KB_HF_MIRROR_FIRST || "").toLowerCase());
    const payload = { kb_root: ctx.kbRoot, roles: ["embed", "rerank"], mirror: mirrorFirst ? "cn" : "auto" };
    sModels.note(`roles=embed+rerank · mirror=${payload.mirror}（embed 95MB + rerank 1.1GB）`);
    const res = pythonRun(ctx, [enginePy, "models_download", JSON.stringify(payload)], {
      step: sModels, timeout: 3600000,
    });
    const line = `${res.stdout}`.trim().split(/\r?\n/).filter((l) => l.trim().startsWith("{")).pop() || "";
    let dl = null;
    try { dl = line ? JSON.parse(line) : null; } catch { dl = null; }
    if (dl && dl.ok === true) sModels.ok("模型已就绪（嵌入 bge-small-zh-v1.5 / 精排 bge-reranker-base）");
    else {
      const why = (dl && dl.error) || tail(res.stderr, 300) || "稍后首次检索会再试";
      sModels.warn(`模型预下载未完成：${why}`, "受限网络：设 KB_HF_MIRROR_FIRST=1 或 HF_ENDPOINT=https://hf-mirror.com 后重跑");
    }
  } else {
    sModels.skip("未预下载：首次检索会自动下载（embed 95MB + rerank 1.1GB）；要现在下就加 --models");
  }

  // 8) 市场注册（幂等：同路径已注册就跳过，路径变了先 remove 再 add）
  const sMk = ui.step("注册本地市场");
  const backup = backupHostConfig(ctx);
  if (backup.status === "ok") sMk.note(backup.detail);
  else if (backup.status === "warn") ui.warn(backup.detail);

  const marketName = adapter.install.marketplace.name;
  const force = Boolean(options.force);
  const listed = readMarketplaces(ctx, sMk);
  const existing = listed.ok ? listed.list.find((item) => item && item.name === marketName) : null;
  const targetDir = paths.marketplaceDir;
  if (force) sMk.note("--force：重新注册市场并重装插件（宿主按 version 缓存插件，同版本改模板只有 force 才能刷新）");
  if (existing && normalizePath(existing.root) === normalizePath(targetDir) && !force) {
    sMk.skip(`already installed：市场 ${marketName} → ${targetDir}`);
  } else {
    if (existing) {
      const rm = hostRun(ctx, expandedRemoveArgs(adapter, marketName), { step: sMk, timeout: 120000 });
      if (rm.code !== 0) {
        sMk.fail(`旧市场 ${marketName} 指向 ${existing.root}，移除失败：${describeFailure(rm)}`, `${hostLabel(ctx)} plugin marketplace remove ${marketName}`);
        return { ok: false, exitCode: 3 };
      }
    }
    const addArgs = expandArgs(adapter.install.marketplace.addArgs, ctx);
    const add = hostRun(ctx, addArgs, { json: true, step: sMk, timeout: 180000 });
    if (add.code !== 0) {
      sMk.fail(`marketplace add 失败：${describeFailure(add)}`, `${hostLabel(ctx)} ${addArgs.join(" ")}`);
      return { ok: false, exitCode: 3 };
    }
    const addedName = add.json?.marketplaceName || add.json?.name || marketName;
    sMk.ok(`${existing ? "已重新注册" : "已注册"}市场 ${addedName} → ${targetDir}`);
  }

  // 9) 插件安装（幂等：已装且缓存与目标一致 → already installed；--force 一律重装）
  const sPl = ui.step("安装插件");
  const selector = adapter.install.plugin.selector;
  const templateVersion = pluginVersionIn(paths.pluginDir);
  const plugins = readPlugins(ctx, sPl);
  const installed = plugins.ok ? findPlugin(plugins.installed, selector) : null;
  const alreadyOk = Boolean(installed && installed.installed && installed.enabled
    && String(installed.version || "") === String(templateVersion || "")
    && !force
    && cacheMatches(ctx, installed).ok);

  if (alreadyOk) {
    sPl.skip(`already installed：${selector} v${installed.version}（enabled）`);
  } else {
    if (installed) {
      const rm = hostRun(ctx, expandArgs(adapter.install.uninstallArgs, ctx), { step: sPl, timeout: 180000 });
      if (rm.code !== 0) {
        sPl.fail(`移除旧版 ${selector} 失败：${describeFailure(rm)}`, `${hostLabel(ctx)} plugin remove ${selector}`);
        return { ok: false, exitCode: 3 };
      }
    }
    const addArgs = expandArgs(adapter.install.plugin.addArgs, ctx);
    const add = hostRun(ctx, addArgs, { json: true, step: sPl, timeout: 240000 });
    if (add.code !== 0) {
      sPl.fail(`plugin add 失败：${describeFailure(add)}`, `${hostLabel(ctx)} ${addArgs.join(" ")}`);
      return { ok: false, exitCode: 3 };
    }
    // 安装位置：不写死 ~/.codex。两家缓存布局都是 <hostHome>/plugins/cache/<market>/<plugin>/<version>，
    // 先看实际目录是否存在，其次用宿主返回的 installPath，最后退到来源目录。
    // （不为了这句话再跑一次 `plugin list`：Codex 那一步要 ~20s。）
    const cacheDir = path.join(path.dirname(paths.hostConfig), "plugins", "cache",
      marketName, paths.pluginName, String(templateVersion || ""));
    let where = "";
    if (templateVersion && fs.existsSync(cacheDir)) where = `安装于 ${cacheDir}`;
    else if (add.json?.installPath) where = `安装于 ${add.json.installPath}`;
    sPl.ok(`已安装 ${selector}${templateVersion ? ` v${templateVersion}` : ""}${where ? `（${where}）` : ""}`);
  }

  // 10) 校验：插件 enabled + MCP server healthy + 工具真进模型提示
  const sV = ui.step("校验安装结果");
  const after = readPlugins(ctx, sV);
  const pluginEntry = after.ok ? findPlugin(after.installed, selector) : null;
  const pluginOk = Boolean(pluginEntry && pluginEntry.installed && pluginEntry.enabled);
  const mcpRead = readMcpServers(ctx, sV);
  const serverName = adapter.install.mcp.serverName;
  const mcpEntry = mcpRead.ok ? findServerEntry(mcpRead.servers, serverName) : null;
  const mcpOk = Boolean(mcpEntry && mcpEntry.enabled);

  if (!pluginOk) {
    sV.fail(`plugin list 里没有 ${selector} 的 installed, enabled`, `${hostLabel(ctx)} plugin list  然后  ${hostLabel(ctx)} plugin add ${selector}`);
    return { ok: false, exitCode: 3 };
  }
  if (!mcpOk) {
    sV.fail(`mcp list 里找不到 ${serverName} 或未连接`, `${hostLabel(ctx)} mcp list  检查 .mcp.json（${path.join(paths.pluginDir, ".mcp.json")}）`);
    return { ok: false, exitCode: 3 };
  }

  // 真链路证明（不花模型 token，仅 Codex 把技能/路径编进 prompt-input）：
  // 输出里应出现 kb-rag 的插件缓存路径 —— 说明 Codex 真读到了这份插件，而不只是"登记为 enabled"。
  // 其他宿主没有等价子命令，跳过（这是 lib 层的能力判断，不污染 adapter.json 契约）。
  let skillInjected = null;
  if (adapter.id === "codex") {
    const promptProbe = hostRun(ctx, ["debug", "prompt-input", "用 kb-rag 查一下"], { step: sV, timeout: 120000 });
    const promptText = `${promptProbe.stdout || ""}${promptProbe.stderr || ""}`;
    skillInjected = /dsh-kb-rag[\\/]kb-rag/.test(promptText) || /kb-rag[\\/]SKILL\.md/.test(promptText);
  }
  sV.ok(`${selector} installed, enabled · ${serverName} ${mcpEntry && mcpEntry.enabled ? "已连接" : "enabled"}${skillInjected ? " · 插件技能已进模型提示" : ""}`);
  if (skillInjected === false) {
    ui.warn(`${hostLabel(ctx)} debug prompt-input 里没看到 kb-rag 插件路径（技能可能需要重启 ${adapter.displayName || adapter.id} 后才注入）`);
  }

  ui.next([
    `重启 ${adapter.displayName || adapter.id}（或新开会话），用 @kb-rag / kb / 知识库 唤起`,
    `核对：${hostLabel(ctx)} plugin list | grep kb-rag   与   ${hostLabel(ctx)} mcp list | grep kb-rag`,
    `知识库目录：${ctx.kbRoot}（首次用 kb_ingest 入库）`,
  ]);
  return { ok: true, exitCode: 0 };
}

function expandedRemoveArgs(adapter, marketName) {
  const args = adapter.install.marketplaceRemoveArgs || ["plugin", "marketplace", "remove", marketName];
  return args.map((arg) => String(arg).replace(/\{\{MARKETPLACE_NAME\}\}/g, marketName));
}

/* ─────────────────────────────── uninstall ─────────────────────────────── */

export function uninstall(ctx) {
  const { ui, adapter, paths } = ctx;
  if (isFilesStrategy(adapter)) return uninstallFiles(ctx);
  const selector = adapter.install.plugin.selector;
  const marketName = adapter.install.marketplace.name;

  const sHost = ui.step(`宿主 CLI（${hostLabel(ctx)}）`);
  const host = detectHost(adapter.detect, { run: true });
  ctx.host = host;
  if (!host.found) {
    sHost.fail(`${hostLabel(ctx)} 不在 PATH 里`, hostInstallHint(adapter));
    return { ok: false, exitCode: 1 };
  }
  sHost.ok(`${host.rawVersion} · ${host.executable}`);

  const sPl = ui.step("卸载插件");
  const plugins = readPlugins(ctx, sPl);
  const installed = plugins.ok ? findPlugin(plugins.installed, selector) : null;
  if (!installed) {
    sPl.skip(`already removed：${selector} 未安装`);
  } else {
    const rm = hostRun(ctx, expandArgs(adapter.install.uninstallArgs, ctx), { step: sPl, timeout: 120000 });
    if (rm.code !== 0) {
      sPl.fail(`plugin remove 失败：${describeFailure(rm)}`, `${hostLabel(ctx)} plugin remove ${selector}`);
      return { ok: false, exitCode: 3 };
    }
    sPl.ok(`已卸载 ${selector}`);
  }

  const sMk = ui.step("移除本地市场");
  const listed = readMarketplaces(ctx, sMk);
  const exists = listed.ok ? listed.list.some((item) => item && item.name === marketName) : false;
  if (!exists) {
    sMk.skip(`already removed：市场 ${marketName} 未注册`);
  } else {
    const rm = hostRun(ctx, expandedRemoveArgs(adapter, marketName), { step: sMk, timeout: 60000 });
    if (rm.code !== 0) {
      sMk.fail(`marketplace remove 失败：${describeFailure(rm)}`, `${hostLabel(ctx)} plugin marketplace remove ${marketName}`);
      return { ok: false, exitCode: 3 };
    }
    sMk.ok(`已移除市场 ${marketName}`);
  }

  const sDir = ui.step("清理物化目录");
  if (!fs.existsSync(paths.marketplaceDir)) {
    sDir.skip(`already removed：${paths.marketplaceDir} 不存在`);
  } else {
    try {
      fs.rmSync(paths.marketplaceDir, { recursive: true, force: true });
      sDir.ok(`已删除 ${paths.marketplaceDir}`);
    } catch (err) {
      sDir.fail(`删除失败：${err.message}`, `手动删除：${paths.marketplaceDir}`);
      return { ok: false, exitCode: 3 };
    }
  }

  const sKb = ui.step("知识库");
  const kbExists = fs.existsSync(ctx.kbRoot);
  sKb.skip(`${ctx.kbRoot}（${kbExists ? "保留，卸载不动知识库" : "不存在"}）`);

  ui.next([
    `如要彻底清干净：${hostLabel(ctx)} plugin list | grep kb-rag（应无输出）`,
    "知识库数据未动；需要删除时手动删目录",
  ]);
  return { ok: true, exitCode: 0 };
}

/* ─────────────────────────────── doctor ─────────────────────────────── */

export async function doctor(ctx) {
  const { ui, adapter, paths } = ctx;
  if (isFilesStrategy(adapter)) return doctorFiles(ctx);
  let failures = 0;

  const check = (name, status, detail, hint) => {
    if (status === "fail") failures += 1;
    return ui.check(name, status, detail, hint);
  };

  check("适配器", ctx.adapterSource === "file" ? "ok" : "warn",
    `${adapter.displayName} ${adapter.id} · 适配器版本 ${adapter.version ?? "?"} · ${ctx.adapterPath}`,
    ctx.adapterSource === "file" ? undefined : `缺少 ${paths.templateRoot}/adapter.json（用的是内置兜底定义）`);

  // Python
  const python = detectPython({ preferred: ctx.options.python, run: true });
  ctx.python = python;
  if (!python.found) {
    check("Python", "fail", `未找到 Python ≥ ${python.minVersion}（试过 ${python.candidates.map((c) => c.command).join("、")}）`,
      "winget install Python.Python.3.12");
  } else {
    check("Python", "ok", `${[python.command, ...python.args].join(" ")} → ${python.version} · ${python.executable}`);
  }

  let doctorMcpEnv = null;
  // 依赖
  if (python.found) {
    const hostMcp = probeMcp(ctx);
    const vendorDir = path.join(paths.pluginDir, "mcp1");
    const vendorPrefix = fs.existsSync(path.join(vendorDir, "mcp")) ? mcpVendorEnv(vendorDir) : null;
    const vendorMcp = vendorPrefix ? probeMcp(ctx, vendorPrefix) : null;
    const usingVendor = !hostMcp.compatible && vendorMcp && vendorMcp.compatible;
    if (hostMcp.compatible) {
      check("Python 依赖（mcp）", "ok", `mcp ${hostMcp.version || ""} 可用（宿主解释器）`);
    } else if (usingVendor) {
      doctorMcpEnv = vendorPrefix;
      check("Python 依赖（mcp）", "ok",
        `宿主 mcp ${hostMcp.version || "?"} 不兼容；使用插件自带 mcp1/（${vendorMcp.version || "1.x"}）`);
    } else if (!hostMcp.installed) {
      check("Python 依赖（mcp）", "fail", "import mcp 失败（MCP 服务起不来）",
        `${python.executable} -m pip install -r "${paths.requirementsPath || "mcp-server/requirements.txt"}"`);
    } else {
      check("Python 依赖（mcp）", "fail",
        `宿主 mcp ${hostMcp.version || "?"} 与 server.py 不兼容，且插件没有自带 mcp1/`,
        `重装：node agents/install.mjs --agent ${adapter.id} --yes --force（会把 mcp<2 装进插件 mcp1/，不降级宿主环境）`);
    }
  } else {
    check("Python 依赖（mcp）", "skip", "Python 缺失，跳过");
  }

  // 引擎
  check("引擎 kb_engine.py", paths.enginePath ? "ok" : "fail",
    paths.enginePath || `未找到（找过：${paths.runtime.engineCandidates.join("、")}）`,
    paths.enginePath ? undefined : "确认仓库/包完整（kb_engine.py 是唯一实现）");

  // Node
  const node = detectNode();
  check("Node", node.ok ? "ok" : "warn", `${node.version} · ${node.executable}`,
    node.ok ? undefined : "npm 包要求 Node ≥18：升级 Node 后再装");

  // 宿主 CLI
  const host = detectHost(adapter.detect, { run: true });
  ctx.host = host;
  if (!host.found) {
    check(`宿主 CLI（${hostLabel(ctx)}）`, "fail", `${hostLabel(ctx)} 不在 PATH 里`, hostInstallHint(adapter));
  } else if (!host.meetsMin) {
    check(`宿主 CLI（${hostLabel(ctx)}）`, "fail", `${host.rawVersion} < ${host.minVersion}`, hostInstallHint(adapter, { latest: true }));
  } else {
    const bad = Object.entries(host.featureStatus || {}).filter(([, v]) => !v.ok).map(([k]) => k);
    check(`宿主 CLI（${hostLabel(ctx)}）`, bad.length ? "warn" : "ok",
      `${host.rawVersion} · ${host.executable}${bad.length ? ` · 缺子命令 ${bad.join("、")}` : ""}`,
      bad.length ? hostInstallHint(adapter, { latest: true }) : undefined);
  }

  // MCP 冒烟：优先物化后的原生形态，没有则用仓库/包内 server.py
  if (python.found) {
    const materialized = validateMaterialized({ ...ctx, pluginName: paths.pluginName });
    const useMaterialized = materialized.exists && materialized.missing.length === 0;
    const serverPy = useMaterialized
      ? path.join(materialized.pluginDir, "mcp", "server.py")
      : paths.serverPy;
    if (!serverPy) {
      check("MCP 冒烟", "warn", "找不到 server.py，跳过冒烟");
    } else {
      const smoke = await smokeMCP({
        python: python.executable,
        serverPy,
        cwd: useMaterialized ? materialized.pluginDir : paths.serverDir,
        kbRoot: ctx.kbRoot,
        format: ctx.format,
        timeout: 60000,
        expectedVersion: ctx.expectedVersion || "",
        clientVersion: ctx.expectedVersion || "",
        ...(doctorMcpEnv ? { env: doctorMcpEnv } : {}),
      });
      const contractNote = (smoke.contractWarnings || []).length ? ` · ${smoke.contractWarnings[0]}` : "";
      check("MCP 冒烟", smoke.ok ? "ok" : "warn",
        smoke.ok
          ? `${smoke.toolCount} 个工具 · 协议 ${smoke.protocolVersion} · ${useMaterialized ? "物化形态" : "仓库形态"} · ${smoke.elapsedMs}ms${contractNote}`
          : `${smoke.error}${smoke.stderrTail ? ` · stderr: ${tail(smoke.stderrTail, 300)}` : ""}`,
        smoke.ok ? undefined : `${python.executable} -m pip install -r "${paths.requirementsPath || "mcp-server/requirements.txt"}"`);
    }
  }

  // 物化目录
  const mat = validateMaterialized({ ...ctx, pluginName: paths.pluginName });
  if (!mat.exists) {
    check("物化目录", "warn", `${mat.targetDir} 不存在（还没装过）`, `node agents/install.mjs --agent ${adapter.id} --yes`);
  } else if (mat.missing.length) {
    check("物化目录", "fail", `缺少 ${mat.missing.map((m) => m.label).join("、")}`,
      `重新物化：node agents/install.mjs --agent ${adapter.id} --yes`);
  } else {
    const manifest = mat.manifest || {};
    check("物化目录", "ok",
      `${mat.targetDir}（mcp/server.py + kb_engine.py 齐备${manifest.python ? ` · python=${manifest.python}` : ""}）`);
    const optionalMissing = mat.optionalMissing || [];
    if (optionalMissing.length) {
      check("下载器（可选）", "warn", `缺 ${optionalMissing.map((m) => m.label).join("、")}`,
        `重装即补：node agents/install.mjs --agent ${adapter.id} --yes --force（缺它时 kb_fetch 退化为 Python urllib）`);
    } else {
      check("下载器（可选）", "ok", "doi_pdf.mjs / doi_pdf_browser.mjs 随插件");
    }
  }

  if (host.found && host.meetsMin) {
    // 市场
    const mk = readMarketplaces(ctx, null, { quiet: true });
    const marketName = adapter.install.marketplace.name;
    const entry = mk.ok ? mk.list.find((item) => item && item.name === marketName) : null;
    check("市场注册", mk.ok ? (entry ? "ok" : "warn") : "warn",
      entry ? `${marketName} → ${entry.root}` : `${marketName} 未注册`,
      entry ? undefined : `${hostLabel(ctx)} plugin marketplace add "${paths.marketplaceDir}"`);

    // 插件
    const pl = readPlugins(ctx, null, { quiet: true });
    const selector = adapter.install.plugin.selector;
    const plugin = pl.ok ? findPlugin(pl.installed, selector) : null;
    check("插件状态", !pl.ok ? "warn" : (plugin && plugin.installed && plugin.enabled ? "ok" : "warn"),
      !pl.ok ? `${hostLabel(ctx)} plugin list 解析失败：${describeFailure(pl.res, 200)}`
        : plugin
          ? `${selector} ${plugin.installed ? "installed" : "not installed"}, ${plugin.enabled ? "enabled" : "disabled"}${plugin.version ? ` · v${plugin.version}` : ""}${plugin.scope ? ` · ${plugin.scope} scope` : ""}`
          : `${selector} 未安装`,
      plugin && plugin.installed && plugin.enabled ? undefined : `${hostLabel(ctx)} plugin add ${selector}`);

    // MCP 服务
    const mcp = readMcpServers(ctx, null, { quiet: true });
    const serverName = adapter.install.mcp.serverName;
    const server = mcp.ok ? findServerEntry(mcp.servers, serverName) : null;
    check("MCP 服务", !mcp.ok ? "warn" : (server && server.enabled ? "ok" : "warn"),
      !mcp.ok ? `${hostLabel(ctx)} mcp list 解析失败：${describeFailure(mcp.res, 200)}`
        : server ? `${serverName} ${server.enabled ? "已连接" : "未连接"}` : `${serverName} 未注册`,
      server && server.enabled ? undefined : `${hostLabel(ctx)} mcp list  检查 ${path.join(paths.pluginDir, ".mcp.json")}`);

    // MCP App 卡片默认关（--with-app 才写 KB_MCP_APP=1）：这里报当前生效状态，不报"应该是什么"
    const appEnv = readJson(path.join(paths.pluginDir, ".mcp.json"))?.mcpServers?.[serverName]?.env || {};
    const appOn = String(appEnv.KB_MCP_APP || "") === "1";
    check("MCP App", appOn ? "ok" : "warn", appOn ? "已启用" : "未启用（--with-app 可启用）");
  }

  // 知识库目录
  const kbExists = fs.existsSync(ctx.kbRoot);
  check("知识库目录", kbExists ? "ok" : "warn",
    `${ctx.kbRoot}${kbExists ? "" : "（不存在，首次入库时创建）"}`,
    kbExists ? undefined : "如与 DSH 侧不是同一个库，用 --kb-root 指定或设 KB_RAG_ROOT");

  ui.next(failures
    ? [`按上面每条的 → 提示修复后重跑：node agents/install.mjs --agent ${adapter.id} --doctor`]
    : [
      `安装/修复：node agents/install.mjs --agent ${adapter.id} --yes`,
      `改了适配器模板（agents/${adapter.id}/**）后必须加 --force 重装：宿主按版本号缓存插件，同版本不会刷新`,
    ]);
  return { ok: failures === 0, exitCode: failures === 0 ? 0 : 1 };
}

/* ─────────────────────────────── --list ─────────────────────────────── */

export function listAdapters(ctx) {
  const { ui, agentsDir } = ctx;
  const registryPath = path.join(agentsDir, "registry.json");
  const registry = readJson(registryPath);
  let adapters;
  let source;
  if (registry && Array.isArray(registry.adapters) && registry.adapters.length) {
    adapters = registry.adapters;
    source = registryPath;
  } else {
    adapters = [{
      id: "codex",
      displayName: "Codex",
      status: "verified",
      dir: "codex",
      install: "npx dsh-kb-rag install --agent codex",
      notes: "registry.json 缺失时的内置兜底条目",
    }];
    source = null;
  }

  for (const adapter of adapters) {
    const dir = path.join(agentsDir, adapter.dir || adapter.id || "");
    const hasAdapter = fs.existsSync(path.join(dir, "adapter.json"));
    const hasPlugin = fs.existsSync(path.join(dir, "plugin"));
    const implemented = hasAdapter && hasPlugin;
    const status = adapter.status === "verified" ? "ok" : "planned";
    ui.check(
      `${adapter.id}${adapter.displayName && adapter.displayName !== adapter.id ? `（${adapter.displayName}）` : ""}`,
      status,
      `${adapter.status || "unknown"} · ${implemented ? "已实现" : "未实现（缺 adapter.json 或 plugin/）"}${adapter.verifiedWith ? ` · ${adapter.verifiedWith}` : ""}${adapter.install ? ` · ${adapter.install}` : ""}`,
    );
  }
  ui.next([
    "装 Codex 插件：node agents/install.mjs --agent codex --yes",
    "只预览：node agents/install.mjs --agent codex --dry-run",
  ]);
  return { ok: true, exitCode: 0, adapters, registry: source };
}
